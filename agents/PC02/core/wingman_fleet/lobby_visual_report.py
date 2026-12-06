"""Wire format for a party-panel hint.

A client may describe what it saw. It cannot turn that description into a
SteamID64, a verified leader, or a shared lobby. Unknown and malformed fields
become an unknown hint instead of failing the heartbeat.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

_STATES = frozenset({
    "UNKNOWN", "LOBBY_UI_VISIBLE", "PARTY_ONE_VISIBLE", "PARTY_TWO_VISIBLE",
})
_LEADER = "LEADER_HINT"
_COUNT_FOR_STATE = {
    "UNKNOWN": None,
    "LOBBY_UI_VISIBLE": None,
    "PARTY_ONE_VISIBLE": 1,
    "PARTY_TWO_VISIBLE": 2,
}
_POSITIVE = frozenset({"LOBBY_UI_VISIBLE", "PARTY_ONE_VISIBLE", "PARTY_TWO_VISIBLE"})
_MAX_AGE_SEC = 2.0
_MAX_FEATURES = 12
_MAX_REGIONS = 8
_MAX_TEXT = 80


@dataclass(frozen=True)
class LobbyVisualReport:
    state: str = "UNKNOWN"
    reason: str = "no_evidence"
    confidence: float = 0.0
    member_count: int | None = None
    leader: str = ""
    frame_age_sec: float = float("inf")
    capture_usable: bool = False
    features: tuple[str, ...] = ()
    regions: tuple[tuple[str, int, int, int, int], ...] = ()
    width: int = 0
    height: int = 0
    process_token: str = ""

    def __post_init__(self) -> None:
        """A positive hint that lacks a usable frame or a process token is unknown."""
        if self.state == "UNKNOWN" and self.leader:
            object.__setattr__(self, "leader", "")
        if self.state not in _POSITIVE:
            return
        reason = _positive_failure(
            self.state, self.capture_usable is True, self.process_token, self.frame_age_sec, self.member_count,
        )
        if not reason:
            return
        object.__setattr__(self, "state", "UNKNOWN")
        object.__setattr__(self, "reason", reason)
        object.__setattr__(self, "confidence", 0.0)
        object.__setattr__(self, "member_count", None)
        object.__setattr__(self, "leader", "")
        object.__setattr__(self, "capture_usable", False)

    def aged(self, extra: float) -> "LobbyVisualReport":
        """A hint older than the capture window is not a current party."""
        extra = max(0.0, float(extra))
        if self.frame_age_sec == float("inf"):
            age = float("inf")
        else:
            age = self.frame_age_sec + extra
        if age > _MAX_AGE_SEC and self.state != "UNKNOWN":
            return replace(
                self, state="UNKNOWN", reason="stale_frame", confidence=0.0,
                member_count=None, leader="", capture_usable=False, frame_age_sec=age,
            )
        return replace(self, frame_age_sec=age)

    def public_dict(self) -> dict:
        """Status view. The safety flags are fixed by the server."""
        age = None if self.frame_age_sec == float("inf") else round(self.frame_age_sec, 3)
        return {
            "state": self.state,
            "reason": self.reason,
            "confidence": round(self.confidence, 3),
            "member_count": self.member_count,
            "leader": self.leader,
            "frame_age_sec": age,
            "capture_usable": self.capture_usable,
            "features": list(self.features),
            "regions": [
                {"name": name, "box": [x0, y0, x1, y1]}
                for name, x0, y0, x1, y1 in self.regions
            ],
            "width": self.width,
            "height": self.height,
            "process_token": self.process_token,
            "visual_hint_only": True,
            "same_lobby_verified": False,
        }


def accept_client_visual(raw) -> LobbyVisualReport:
    """Normalize one client object. Extra keys are ignored and cannot add trust."""
    if isinstance(raw, LobbyVisualReport):
        raw = _report_dict(raw)
    if not isinstance(raw, dict):
        reason = "no_evidence" if raw is None else "invalid_visual"
        return LobbyVisualReport(reason=reason)
    state = _text(raw.get("state"), default="UNKNOWN")
    if state not in _STATES:
        return _unknown("unrecognized_state", raw)
    confidence = _confidence(raw.get("confidence", 0.0))
    if confidence is None:
        return _unknown("invalid_confidence", raw)
    count = _count(raw.get("member_count"))
    if count == "bad":
        return _unknown("invalid_member_count", raw)
    expected = _COUNT_FOR_STATE[state]
    if expected is None:
        count = None
    elif count != expected:
        return _unknown("inconsistent_visual", raw)
    leader = _text(raw.get("leader"), default="")
    if leader != _LEADER:
        leader = ""
    if state == "UNKNOWN":
        leader = ""
    age = _age(raw.get("frame_age_sec"))
    if age == "bad":
        return _unknown("invalid_frame_age", raw)
    if state != "UNKNOWN" and age > _MAX_AGE_SEC:
        return _unknown("stale_frame", raw)
    if state in _POSITIVE and raw.get("capture_usable") is not True:
        return _unknown("capture_unusable", raw)
    token = _token(raw.get("process_token"))
    if state in _POSITIVE and not token:
        return _unknown("process_unobserved", raw)
    usable = state in _POSITIVE
    width = _extent(raw.get("width"))
    height = _extent(raw.get("height"))
    return LobbyVisualReport(
        state=state,
        reason=_text(raw.get("reason"), default="no_evidence") or "no_evidence",
        confidence=confidence,
        member_count=count,
        leader=leader,
        frame_age_sec=age,
        capture_usable=usable,
        features=_features(raw.get("features")),
        regions=_regions(raw.get("regions")),
        width=width,
        height=height,
        process_token=token,
    )


def _positive_failure(state: str, usable: bool, token: str, age: float, count) -> str:
    if not isinstance(age, (int, float)) or age != age or age < 0.0 or age == float("inf") or age > _MAX_AGE_SEC:
        return "stale_frame" if isinstance(age, (int, float)) and (age == float("inf") or age > _MAX_AGE_SEC) else "invalid_frame_age"
    if usable is not True:
        return "capture_unusable"
    if not token:
        return "process_unobserved"
    if count != _COUNT_FOR_STATE[state]:
        return "inconsistent_visual"
    return ""


def _report_dict(report: LobbyVisualReport) -> dict:
    return {
        "state": report.state,
        "reason": report.reason,
        "confidence": report.confidence,
        "member_count": report.member_count,
        "leader": report.leader,
        "frame_age_sec": None if report.frame_age_sec == float("inf") else report.frame_age_sec,
        "capture_usable": report.capture_usable,
        "features": list(report.features),
        "regions": [
            {"name": name, "box": [x0, y0, x1, y1]}
            for name, x0, y0, x1, y1 in report.regions
        ],
        "width": report.width,
        "height": report.height,
        "process_token": report.process_token,
    }


def _unknown(reason: str, raw: dict) -> LobbyVisualReport:
    age = _age(raw.get("frame_age_sec"))
    if age == "bad":
        age = float("inf")
    return LobbyVisualReport(
        reason=reason,
        frame_age_sec=age,
        width=_extent(raw.get("width")),
        height=_extent(raw.get("height")),
        process_token=_token(raw.get("process_token")),
    )


def _text(value, *, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        return default
    cleaned = "".join(ch for ch in value if ch.isprintable())
    cleaned = " ".join(cleaned.split())
    if _steamish(cleaned):
        return ""
    return cleaned[:_MAX_TEXT]


def _steamish(value: str) -> bool:
    digits = "".join(ch for ch in value if ch.isdigit())
    return len(digits) >= 17


def _confidence(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    if number < 0.0 or number > 1.0:
        return None
    return number


def _count(value):
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "bad"
    if isinstance(value, bool) or number not in {0, 1, 2}:
        return "bad"
    return number


def _age(value):
    if value is None or value == "":
        return float("inf")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "bad"
    if number != number or number in {float("inf"), float("-inf")}:
        return float("inf") if number == float("inf") else "bad"
    if number < 0.0:
        return "bad"
    return number


def _extent(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    if isinstance(value, bool) or number < 0 or number > 10000:
        return 0
    return number


def _token(value) -> str:
    text = _text(value)
    if not text or _steamish(text) or len(text) > 64:
        return ""
    return text


def _features(value) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    found = []
    for item in list(value)[:_MAX_FEATURES]:
        text = _text(item)
        if text:
            found.append(text)
    return tuple(found)


def _regions(value) -> tuple[tuple[str, int, int, int, int], ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    found = []
    for item in list(value)[:_MAX_REGIONS]:
        if isinstance(item, dict):
            name = _text(item.get("name"))
            box = item.get("box")
        elif isinstance(item, (list, tuple)) and len(item) == 5:
            name = _text(item[0])
            box = item[1:]
        else:
            continue
        coords = _box(box)
        if name and coords is not None:
            found.append((name, *coords))
    return tuple(found)


def _box(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    coords = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            return None
        if isinstance(item, bool) or number < 0 or number > 10000:
            return None
        coords.append(number)
    return tuple(coords)
