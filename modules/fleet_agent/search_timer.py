"""Top-right search timer. Light digits on the green bar, compared as a mask.

The box is the 1280x720 client area. On the attached frames, scaled back from
1024x576, the glyphs sit at x=1248-1272 and y=60-65, inside x=1244-1277, y=56-71.
A green-bar brightness change is not a digit change. The same mask does not
confirm and does not clear. Screen.SEARCHING stays the center banner.
"""
from __future__ import annotations

from core.wingman_fleet.models import SearchTimer

TIMER_BOX = (1244, 56, 1278, 72)
MIN_GREEN = 0.45
MIN_INK = 24
MIN_CHANGE = 16


def _pixels(image):
    crop = image.crop(TIMER_BOX)
    raw = crop.tobytes()
    return [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 3)]


def _light(pixel: tuple[int, int, int]) -> bool:
    red, green, _blue = pixel
    return min(pixel) >= 165 and max(pixel) - min(pixel) <= 55 and green - red < 40


def _green(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return green > red + 20 and green > blue


def digit_mask(image) -> tuple[int, ...] | None:
    """None when the frame cannot be read. An empty mask means the timer is absent."""
    if image is None or getattr(image, "size", None) != (1280, 720):
        return None
    pixels = _pixels(image)
    if not pixels or sum(_green(pixel) for pixel in pixels) / len(pixels) < MIN_GREEN:
        return ()
    mask = tuple(1 if _light(pixel) else 0 for pixel in pixels)
    if sum(mask) < MIN_INK:
        return ()
    return mask


def mask_distance(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    return sum(one != other for one, other in zip(left, right))


class SearchTimerWatch:
    """Remembers the last digit mask. One agent, one screen."""

    def __init__(self) -> None:
        self._mask: tuple[int, ...] | None = None
        self.confirmed = False

    def read(self, image) -> SearchTimer:
        mask = digit_mask(image)
        if mask is None:
            return SearchTimer(usable=False, present=False, confirmed=self.confirmed)
        if not mask:
            self._mask = None
            self.confirmed = False
            return SearchTimer(usable=True, present=False, confirmed=False)
        if self._mask is not None and mask_distance(self._mask, mask) >= MIN_CHANGE:
            self.confirmed = True
        self._mask = mask
        return SearchTimer(usable=True, present=True, confirmed=self.confirmed)
