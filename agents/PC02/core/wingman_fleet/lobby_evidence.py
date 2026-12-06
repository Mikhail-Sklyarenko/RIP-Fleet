"""Lobby evidence that cannot promote itself to a verified shared lobby.

A client frame may be unknown or, later, a visual hint. It cannot prove another
account's SteamID64, the lobby leader, or that two PCs share one private lobby.
Display names are hints. A shared lobby key is accepted only when both sides
carry the same key from a verified reader. No such reader exists yet.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from core.wingman_fleet.models import steam_id64_ok
from core.wingman_fleet.pair_fsm import norm

LOBBY_EVIDENCE_TTL_SEC = 15.0
VERIFIED_LOBBY_KEY = "verified_lobby_key"
_CLIENT_CANNOT_CLAIM = frozenset({
    "member_identity_verified", "leader_verified", "same_lobby_verified",
})


@dataclass(frozen=True)
class LobbyEvidence:
    level: str = "unknown"
    reason: str = "no_evidence"
    local_steam_id64: str = ""
    process_token: str = ""
    observed_age_sec: float = float("inf")
    member_hints: tuple[str, ...] = ()
    leader_hint: str = ""
    verified_member_ids: tuple[str, ...] = ()
    lobby_key: str = ""
    source: str = ""
    source_ok: bool = False
    capture_usable: bool = False

    @classmethod
    def from_dict(cls, raw: dict | None) -> "LobbyEvidence":
        """Client payloads may not declare a verified lobby, leader, or member id."""
        data = raw or {}
        evidence = cls(
            level=str(data.get("level") or "unknown"),
            reason=str(data.get("reason") or "no_evidence"),
            local_steam_id64=str(data.get("local_steam_id64") or ""),
            process_token=str(data.get("process_token") or ""),
            observed_age_sec=_age(data.get("observed_age_sec")),
            member_hints=tuple(_hint(item) for item in (data.get("member_hints") or ()) if _hint(item)),
            leader_hint=_hint(data.get("leader_hint") or ""),
            verified_member_ids=tuple(str(item) for item in (data.get("verified_member_ids") or ())),
            lobby_key=str(data.get("lobby_key") or ""),
            source=str(data.get("source") or ""),
            source_ok=bool(data.get("source_ok")),
            capture_usable=bool(data.get("capture_usable")),
        )
        return sanitize_client_evidence(evidence)


@dataclass(frozen=True)
class LobbyPairAssessment:
    level: str = "unknown"
    reason: str = "no_shared_lobby_identity"
    same_lobby: bool = False
    leader_verified: bool = False
    identity_verified: bool = False


def analyze_lobby_frame(image, *, capture_age_sec: float = 0.0, process_token: str = "",
                        previous_token: str = "", local_steam_id64: str = "",
                        window_reason: str = "", width: int = 0, height: int = 0) -> LobbyEvidence:
    """Classify one capture. Pixels never become a SteamID64 or a shared lobby."""
    local = local_steam_id64 if steam_id64_ok(local_steam_id64) else ""
    base = dict(local_steam_id64=local, process_token=process_token, observed_age_sec=max(0.0, capture_age_sec))
    if previous_token and process_token != previous_token:
        return LobbyEvidence(reason="process_changed", **base)
    if window_reason in {"window_occluded", "window_minimized", "window_hidden", "window_missing"}:
        return LobbyEvidence(reason=window_reason, **base)
    if capture_age_sec > 2.0:
        return LobbyEvidence(reason="stale_frame", **base)
    if image is None:
        return LobbyEvidence(reason=window_reason or "no_frame", **base)
    if _channel_extrema(image) is None:
        return LobbyEvidence(reason="invalid_frame", **base)
    if _black_frame(image):
        return LobbyEvidence(reason="capture_unusable", **base)
    if width and height and (width, height) != (1280, 720):
        return LobbyEvidence(reason="size_mismatch", **base)
    return LobbyEvidence(reason="lobby_ui_not_calibrated", capture_usable=True, **base)


def fold_lobby_evidence(current: LobbyEvidence, nxt: LobbyEvidence, *, process_token: str,
                        previous_token: str) -> LobbyEvidence:
    """A new CS2 process drops the previous hint immediately."""
    if previous_token and process_token and previous_token != process_token:
        return LobbyEvidence(reason="process_changed", process_token=process_token,
                             local_steam_id64=nxt.local_steam_id64)
    if nxt.observed_age_sec > LOBBY_EVIDENCE_TTL_SEC and current.level != "unknown":
        return replace(current, level="unknown", reason="stale", observed_age_sec=nxt.observed_age_sec)
    return nxt


def assess_shared_lobby(left: LobbyEvidence, right: LobbyEvidence, *, left_link_ok: bool = True,
                        right_link_ok: bool = True) -> LobbyPairAssessment:
    """Match two independent observations. Names alone never verify one lobby."""
    if not left_link_ok or not right_link_ok:
        return LobbyPairAssessment(reason="link_lost")
    if left.observed_age_sec > LOBBY_EVIDENCE_TTL_SEC or right.observed_age_sec > LOBBY_EVIDENCE_TTL_SEC:
        return LobbyPairAssessment(reason="stale")
    if not left.process_token or not right.process_token:
        return LobbyPairAssessment(reason="process_unobserved")
    if left.lobby_key and right.lobby_key and left.lobby_key != right.lobby_key:
        return LobbyPairAssessment(reason="lobby_key_mismatch")
    matched = _verified_same_lobby(left, right)
    if matched is not None:
        return matched
    if _names_overlap(left, right):
        return LobbyPairAssessment(
            level="member_hint", reason="display_names_are_not_a_lobby_identity",
        )
    if left.leader_hint or right.leader_hint:
        return LobbyPairAssessment(level="leader_hint", reason="leader_not_verified")
    if left.member_hints or right.member_hints:
        return LobbyPairAssessment(level="member_hint", reason="incomplete_roster")
    return LobbyPairAssessment()


def sanitize_client_evidence(evidence: LobbyEvidence) -> LobbyEvidence:
    """A heartbeat cannot prove another account, the leader, or a shared lobby."""
    level, reason = evidence.level, evidence.reason
    if level in _CLIENT_CANNOT_CLAIM:
        level, reason = "unknown", "client_cannot_self_verify"
    return replace(
        evidence, level=level, reason=reason,
        member_hints=tuple(item for item in (_hint(value) for value in evidence.member_hints) if item),
        leader_hint=_hint(evidence.leader_hint),
        verified_member_ids=(), lobby_key="", source_ok=False,
    )


def _verified_same_lobby(left: LobbyEvidence, right: LobbyEvidence) -> LobbyPairAssessment | None:
    if left.source != VERIFIED_LOBBY_KEY or right.source != VERIFIED_LOBBY_KEY:
        return None
    if not left.source_ok or not right.source_ok or not left.lobby_key or left.lobby_key != right.lobby_key:
        return None
    if not steam_id64_ok(left.local_steam_id64) or not steam_id64_ok(right.local_steam_id64):
        return None
    if left.local_steam_id64 == right.local_steam_id64:
        return None
    return LobbyPairAssessment(
        level="same_lobby_verified", reason="shared_lobby_key", same_lobby=True,
        leader_verified=False, identity_verified=False,
    )


def _names_overlap(left: LobbyEvidence, right: LobbyEvidence) -> bool:
    first = {norm(item) for item in left.member_hints if item}
    second = {norm(item) for item in right.member_hints if item}
    return bool(first and second and first & second)


def _hint(value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text or steam_id64_ok(text):
        return ""
    return text[:64]


def _age(value: object) -> float:
    if value is None:
        return float("inf")
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("inf")


def _black_frame(image) -> bool:
    """A dark readable frame. An empty or unreadable frame is not a black screen."""
    extrema = _channel_extrema(image)
    if extrema is None:
        return False
    return all(high <= 8 for _low, high in extrema)


def _channel_extrema(image):
    """Three numeric channel ranges, or None when the frame cannot be judged."""
    try:
        width, height = image.size
        if width <= 0 or height <= 0:
            return None
        pairs = tuple(image.convert("RGB").getextrema())
    except Exception:
        return None
    if len(pairs) < 3:
        return None
    usable = []
    for pair in pairs[:3]:
        if not isinstance(pair, tuple) or len(pair) != 2:
            return None
        low, high = pair
        if isinstance(low, bool) or isinstance(high, bool):
            return None
        if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
            return None
        usable.append((low, high))
    return tuple(usable)
