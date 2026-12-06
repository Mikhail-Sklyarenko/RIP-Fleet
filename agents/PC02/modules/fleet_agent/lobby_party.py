"""Passive 2/2 block on one 1280x720 CS2 client.

The block is the blue rail measured on the leader frame with two players:
x 1238..1279 and y 0..163. It holds the 2/2 mark and two portraits. A leader
who is alone does not have this rail. The search dialog sits in the centre
and is left untouched. This module never clicks, never sends Escape, and
never reads a SteamID64 from an avatar.
"""
from __future__ import annotations

LOBBY_2_OF_2_VISIBLE = "LOBBY_2_OF_2_VISIBLE"
LOBBY_NOT_CONFIRMED = "LOBBY_NOT_CONFIRMED"
LOBBY_FRAME_INVALID = "LOBBY_FRAME_INVALID"

# Half-open box on the 1280x720 client. Inclusive pixels are x 1238..1279, y 0..163.
PARTY_BOX = (1238, 0, 1280, 164)
_AVATAR_BANDS = ((1244, 36, 1276, 78), (1244, 88, 1276, 130))
_CONFIRM_FRAMES = 3
_CLIENT = (1280, 720)
_BLUE_MIN = 1200
_GREEN_MAX = 400
_AVATAR_MIN = 400
_BLUE_ROWS_MIN = 70

_UNUSABLE = frozenset({
    "window_occluded", "window_minimized", "window_hidden", "window_missing",
    "no_frame", "cs2_not_running", "process_unobserved", "visibility_unknown",
    "client_unavailable", "capture_unsupported", "capture_failed", "scale_mismatch",
    "capture_unusable",
})


def party_block_visible(image) -> bool | None:
    """True when the measured rail shows 2/2. None when the frame cannot be judged."""
    if image is None:
        return None
    try:
        rgb = image.convert("RGB")
        width, height = rgb.size
        pixels = rgb.load()
    except Exception:
        return None
    if (width, height) != _CLIENT:
        return None
    if _flat(rgb):
        return None
    x0, y0, x1, y1 = PARTY_BOX
    blue = green = 0
    rows = 0
    for y in range(y0, y1):
        row_blue = 0
        for x in range(x0, x1):
            red, green_ch, blue_ch = pixels[x, y][:3]
            if _blue(red, green_ch, blue_ch):
                blue += 1
                row_blue += 1
            elif _green(red, green_ch, blue_ch):
                green += 1
        if row_blue >= 8:
            rows += 1
    if blue < _BLUE_MIN or green > _GREEN_MAX or rows < _BLUE_ROWS_MIN:
        return False
    return all(_saturated_count(pixels, band) >= _AVATAR_MIN for band in _AVATAR_BANDS)


class PartyWatch:
    """Three consecutive usable frames with the rail. A bad frame is not an empty lobby."""

    def __init__(self) -> None:
        self._streak = 0

    def see(self, image, *, window_reason: str = "") -> dict:
        if window_reason in _UNUSABLE:
            self._streak = 0
            return _result(LOBBY_FRAME_INVALID, window_reason or "window_lost", 0)
        visible = party_block_visible(image)
        if visible is None:
            self._streak = 0
            reason = "bad_frame" if image is not None else "no_frame"
            return _result(LOBBY_FRAME_INVALID, reason, 0)
        if not visible:
            self._streak = 0
            return _result(LOBBY_NOT_CONFIRMED, "block_absent", 0)
        self._streak += 1
        if self._streak < _CONFIRM_FRAMES:
            return _result(LOBBY_NOT_CONFIRMED, "waiting_for_frames", self._streak)
        self._streak = _CONFIRM_FRAMES
        return _result(LOBBY_2_OF_2_VISIBLE, "visible_three_frames", self._streak)


def _result(step: str, reason: str, streak: int) -> dict:
    return {
        "step": step,
        "reason": reason,
        "region": list(PARTY_BOX),
        "streak": streak,
        "same_lobby_verified": False,
    }


def _blue(red: int, green: int, blue: int) -> bool:
    return blue >= 70 and blue > red + 20 and blue + 8 > green and red < 100


def _green(red: int, green: int, blue: int) -> bool:
    return green > 70 and green > red + 25 and green > blue + 10


def _saturated_count(pixels, band: tuple[int, int, int, int]) -> int:
    x0, y0, x1, y1 = band
    count = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            red, green, blue = pixels[x, y][:3]
            if max(red, green, blue) - min(red, green, blue) >= 35 and max(red, green, blue) >= 70:
                count += 1
    return count


def _flat(rgb) -> bool:
    try:
        extrema = rgb.getextrema()
    except Exception:
        return True
    if len(extrema) < 3:
        return True
    if all(high <= 8 for _low, high in extrema[:3]):
        return True
    return all((high - low) < 12 for low, high in extrema[:3])
