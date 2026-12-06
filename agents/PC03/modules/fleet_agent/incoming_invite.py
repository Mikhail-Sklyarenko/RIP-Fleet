"""Passive incoming-invite read for one 1280x720 CS2 client.

The green card on the right edge is the only signal. This module does not
press Accept, Decline, or Escape, and it does not read a SteamID64 out of
the picture. A visible card whose sender cannot be read stays unverified.
"""
from __future__ import annotations

INVITE_FROM_EXPECTED_SENDER = "INVITE_FROM_EXPECTED_SENDER"
INVITE_SENDER_UNVERIFIED = "INVITE_SENDER_UNVERIFIED"
INVITE_NOT_VISIBLE = "INVITE_NOT_VISIBLE"
INVITE_FRAME_INVALID = "INVITE_FRAME_INVALID"

_HINTS = frozenset({"COMPACT_INVITE_HINT", "EXPANDED_INVITE_HINT"})
_UNUSABLE = frozenset({
    "window_occluded", "window_minimized", "window_hidden", "window_missing",
    "no_frame", "cs2_not_running", "process_unobserved", "visibility_unknown",
    "client_unavailable", "capture_unsupported", "capture_failed", "scale_mismatch",
    "capture_unusable",
})


def classify_incoming(image, *, window_reason: str = "", expected_steam_id64: str = "") -> dict:
    """One frame, one status. The previous frame is not remembered."""
    if window_reason in _UNUSABLE:
        return _result(INVITE_FRAME_INVALID, window_reason or "window_lost")
    from modules.fleet_agent.invite_visual import detect_invite_frame
    visual = detect_invite_frame(image, source="incoming")
    if visual.state == "UNKNOWN":
        return _result(INVITE_FRAME_INVALID, visual.reason or "bad_frame")
    if visual.state == "NO_INVITE_OBSERVED":
        return _result(INVITE_NOT_VISIBLE, "card_absent")
    if visual.state not in _HINTS:
        return _result(INVITE_FRAME_INVALID, "unrecognized_card")
    return _result(*_sender_step(visual.sender_steam_id64, expected_steam_id64), box=visual.box)


def _sender_step(sender: str, expected: str) -> tuple[str, str]:
    sender = str(sender or "")
    expected = str(expected or "")
    if _steam(sender) and _steam(expected) and sender == expected:
        return INVITE_FROM_EXPECTED_SENDER, "sender_matched"
    if _steam(sender) and _steam(expected) and sender != expected:
        return INVITE_SENDER_UNVERIFIED, "sender_differs"
    return INVITE_SENDER_UNVERIFIED, "sender_not_readable"


def _steam(value: str) -> bool:
    return bool(value) and value.isdigit() and len(value) == 17


def _result(step: str, reason: str, box=None) -> dict:
    return {
        "step": step,
        "reason": reason,
        "box": list(box) if box else [],
        "sender_verified": step == INVITE_FROM_EXPECTED_SENDER,
        "same_lobby_verified": False,
    }
