"""Passive look at a search panel the operator already opened.

The CS2 party-code screen is not calibrated, and a result row does not carry a
SteamID64. Pixels may show that a field or one result is on screen. They never
prove who that result is. This module does not click, type, move the pointer,
or save the frame.

friend_code and party_code stay separate. Neither is copied into the other.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.wingman_fleet.models import steam_id64_ok

SEARCH_NOT_OPEN = "SEARCH_NOT_OPEN"
SEARCH_INPUT_VISIBLE = "SEARCH_INPUT_VISIBLE"
SEARCH_RESULT_VISIBLE = "SEARCH_RESULT_VISIBLE"
TARGET_IDENTITY_UNCONFIRMED = "TARGET_IDENTITY_UNCONFIRMED"
TARGET_IDENTITY_VERIFIED = "TARGET_IDENTITY_VERIFIED"
TARGET_MISMATCH = "TARGET_MISMATCH"
CAPTURE_UNUSABLE = "CAPTURE_UNUSABLE"
UNKNOWN = "UNKNOWN"

# Live calls keep this empty. A test may pass its own set; that set is not a CS2 source.
TRUSTED_SEARCH_IDENTITY_SOURCES: frozenset[str] = frozenset()

_UNUSABLE_WINDOWS = frozenset({
    "window_occluded", "window_minimized", "window_hidden", "window_missing",
})
_MAX_AGE_SEC = 2.0


@dataclass(frozen=True)
class SearchSubject:
    """Who the operator was asked to look up. The two codes are not interchangeable."""
    steam_id64: str
    friend_code: str = ""
    party_code: str = ""


@dataclass(frozen=True)
class IdentityAttestation:
    """A SteamID64 from a named source. Pixels are not a source."""
    steam_id64: str
    source: str
    source_ok: bool = False


@dataclass(frozen=True)
class SearchWatch:
    state: str = UNKNOWN
    reason: str = "no_frame"
    capture_usable: bool = False
    frame_age_sec: float = float("inf")
    process_token: str = ""
    assigned_steam_id64: str = ""
    friend_code: str = ""
    party_code: str = ""
    attested_steam_id64: str = ""
    attestation_source: str = ""
    identity_trusted: bool = False
    clicks: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "reason": self.reason,
            "capture_usable": self.capture_usable,
            "process_token": self.process_token,
            "assigned_steam_id64": self.assigned_steam_id64,
            "friend_code": self.friend_code,
            "party_code": self.party_code,
            "attested_steam_id64": self.attested_steam_id64,
            "attestation_source": self.attestation_source,
            "identity_trusted": self.identity_trusted,
            "clicks": list(self.clicks),
            "same_lobby_verified": False,
            "pair_ready": False,
        }


class SearchWatchSession:
    """One explicit diagnostic look. Cancel stops it. Frames are not stored."""

    def __init__(self, subject: SearchSubject):
        self.subject = subject
        self.cancelled = False
        self._token = ""

    def cancel(self) -> None:
        self.cancelled = True

    def update(self, image, *, frame_age_sec: float = 0.0, process_token: str = "",
               window_reason: str = "", attestation: IdentityAttestation | None = None,
               trusted_sources: frozenset[str] | None = None) -> SearchWatch:
        if self.cancelled:
            return _report(self.subject, UNKNOWN, "cancelled", process_token, frame_age_sec, attestation)
        token = str(process_token or "")
        if self._token and token and token != self._token:
            self._token = token
            return _report(self.subject, UNKNOWN, "process_changed", token, frame_age_sec, attestation)
        if token:
            self._token = token
        elif self._token and not token:
            return _report(self.subject, UNKNOWN, "process_unobserved", "", frame_age_sec, attestation)
        return read_search_watch(
            image, subject=self.subject, frame_age_sec=frame_age_sec, process_token=token,
            window_reason=window_reason, attestation=attestation, trusted_sources=trusted_sources,
        )


def read_search_watch(image, *, subject: SearchSubject, frame_age_sec: float = 0.0,
                      process_token: str = "", window_reason: str = "",
                      attestation: IdentityAttestation | None = None,
                      trusted_sources: frozenset[str] | None = None) -> SearchWatch:
    """Classify one finished frame. The default trusted set is empty."""
    age = frame_age_sec if frame_age_sec == float("inf") else max(0.0, float(frame_age_sec))
    trusted = TRUSTED_SEARCH_IDENTITY_SOURCES if trusted_sources is None else trusted_sources
    if window_reason in _UNUSABLE_WINDOWS:
        return _report(subject, UNKNOWN, window_reason, process_token, age, attestation)
    if age > _MAX_AGE_SEC:
        return _report(subject, UNKNOWN, "stale_frame", process_token, age, attestation)
    if image is None:
        return _report(subject, CAPTURE_UNUSABLE, "no_frame", process_token, age, attestation)
    try:
        rgb = image.convert("RGB")
        width, height = rgb.size
        pixels = rgb.load()
    except Exception:
        return _report(subject, CAPTURE_UNUSABLE, "unreadable_frame", process_token, age, attestation)
    if width < 320 or height < 180:
        return _report(subject, UNKNOWN, "uncalibrated_resolution", process_token, age, attestation, usable=False)
    failure = _capture_failure(rgb)
    if failure:
        return _report(subject, CAPTURE_UNUSABLE, failure, process_token, age, attestation)
    visual = _chrome(pixels, width, height)
    state = _identity(visual, subject.steam_id64, attestation, trusted)
    reason = {
        SEARCH_NOT_OPEN: "no_search_chrome",
        SEARCH_INPUT_VISIBLE: "search_field_visible",
        SEARCH_RESULT_VISIBLE: "result_row_visible",
        TARGET_IDENTITY_UNCONFIRMED: "result_without_steam_id64",
        TARGET_IDENTITY_VERIFIED: "attested_steam_id64",
        TARGET_MISMATCH: "attested_other_steam_id64",
        UNKNOWN: "ambiguous_results",
    }[state]
    return _report(subject, state, reason, process_token, age, attestation, usable=True, trusted=trusted)


def _identity(visual: str, assigned: str, attestation: IdentityAttestation | None,
              trusted: frozenset[str]) -> str:
    if visual != SEARCH_RESULT_VISIBLE:
        return visual
    if attestation is None or not attestation.source_ok or attestation.source not in trusted:
        return TARGET_IDENTITY_UNCONFIRMED
    if not steam_id64_ok(attestation.steam_id64) or not steam_id64_ok(assigned):
        return TARGET_IDENTITY_UNCONFIRMED
    if attestation.steam_id64 == assigned:
        return TARGET_IDENTITY_VERIFIED
    return TARGET_MISMATCH


def _report(subject: SearchSubject, state: str, reason: str, process_token: str, age: float,
            attestation: IdentityAttestation | None, *, usable: bool = False,
            trusted: frozenset[str] = TRUSTED_SEARCH_IDENTITY_SOURCES) -> SearchWatch:
    source = attestation.source if attestation is not None else ""
    attested = attestation.steam_id64 if attestation is not None and attestation.source_ok else ""
    return SearchWatch(
        state=state, reason=reason, capture_usable=usable, frame_age_sec=age,
        process_token=process_token, assigned_steam_id64=subject.steam_id64,
        friend_code=subject.friend_code, party_code=subject.party_code,
        attested_steam_id64=attested, attestation_source=source,
        identity_trusted=bool(
            attestation and attestation.source_ok and attestation.source in trusted
            and state == TARGET_IDENTITY_VERIFIED
        ),
    )


def _chrome(pixels, width: int, height: int) -> str:
    x0, x1 = int(width * 0.30), int(width * 0.70)
    y_from, y_to = int(height * 0.18), int(height * 0.46)
    span = max(1, x1 - x0)
    rows = [
        y for y in range(y_from, y_to)
        if sum(1 for x in range(x0, x1) if _gray_bright(pixels[x, y])) >= int(span * 0.55)
    ]
    band = _run(rows, max(2, int(height * 0.012)), int(height * 0.07))
    if band is None:
        return SEARCH_NOT_OPEN
    top, bottom = band
    above = range(max(0, top - int(height * 0.04)), top)
    if above and sum(1 for y in above if _dark_row(pixels, x0, x1, y)) < max(1, len(above) // 2):
        return SEARCH_NOT_OPEN
    portraits = _portraits(pixels, x0, x1, bottom + 2, int(height * 0.68), width, height)
    if len(portraits) > 1:
        return UNKNOWN
    if len(portraits) == 1:
        return SEARCH_RESULT_VISIBLE
    return SEARCH_INPUT_VISIBLE


def _run(rows: list[int], minimum: int, maximum: int):
    if not rows:
        return None
    start = previous = rows[0]
    best = None
    for y in rows[1:] + [rows[-1] + 99]:
        if y == previous + 1:
            previous = y
            continue
        height = previous - start + 1
        if minimum <= height <= maximum:
            best = (start, previous)
        start = previous = y
    return best


def _portraits(pixels, x0: int, x1: int, y0: int, y1: int, width: int, height: int):
    if y1 <= y0:
        return []
    mask = {
        (x, y)
        for y in range(y0, min(y1, height))
        for x in range(x0, min(x1, width))
        if _saturated(pixels[x, y])
    }
    low = int(height * 0.035)
    high = int(height * 0.09)
    found = []
    for comp in _components(mask):
        xs = [point[0] for point in comp]
        ys = [point[1] for point in comp]
        bw, bh = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if low <= bw <= high and low <= bh <= high and 0.6 <= bw / bh <= 1.6:
            found.append((min(xs), min(ys), max(xs), max(ys)))
    return found


def _components(mask: set[tuple[int, int]]):
    seen: set[tuple[int, int]] = set()
    found = []
    for origin in mask:
        if origin in seen:
            continue
        stack = [origin]
        seen.add(origin)
        comp = []
        while stack:
            x, y = stack.pop()
            comp.append((x, y))
            for nxt in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if nxt in mask and nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        if len(comp) >= 20:
            found.append(comp)
    return found


def _gray_bright(pixel) -> bool:
    red, green, blue = pixel[:3]
    return min(red, green, blue) > 170 and max(red, green, blue) - min(red, green, blue) < 36


def _dark_row(pixels, x0: int, x1: int, y: int) -> bool:
    total = max(1, x1 - x0)
    dark = sum(1 for x in range(x0, x1) if sum(pixels[x, y][:3]) < 180)
    return dark >= int(total * 0.7)


def _saturated(pixel) -> bool:
    red, green, blue = pixel[:3]
    return max(red, green, blue) - min(red, green, blue) > 40 and max(red, green, blue) > 80 and not _gray_bright(pixel)


def _capture_failure(rgb) -> str:
    try:
        extrema = rgb.getextrema()
    except Exception:
        return "unreadable_frame"
    if len(extrema) < 3 or any(not isinstance(pair, tuple) or len(pair) != 2 for pair in extrema[:3]):
        return "unreadable_frame"
    if all(high <= 8 for _low, high in extrema[:3]):
        return "capture_unusable"
    if all((high - low) < 12 for low, high in extrema[:3]):
        return "capture_unusable"
    return ""
