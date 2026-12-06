"""Passive invite-card reader for one 1280×720 CS2 client frame.

The decision uses the shape of a green panel on the right edge. One pixel is
not enough. Nothing in this module can produce a SteamID64.
"""
from __future__ import annotations

from dataclasses import dataclass

REQUIRED = (1280, 720)
_SCAN = (1040, 0, 1280, 150)


@dataclass(frozen=True)
class InviteVisual:
    state: str
    source: str
    width: int
    height: int
    box: tuple[int, int, int, int] | None
    evidence: tuple[str, ...]
    confidence: float
    reason: str
    sender_name: str = ""
    sender_steam_id64: str = ""


def detect_invite_frame(image, *, source: str = "") -> InviteVisual:
    """Classify one finished frame. A display name is never a SteamID64."""
    blank = InviteVisual("UNKNOWN", source, 0, 0, None, (), 0.0, "empty_or_corrupt")
    if image is None:
        return blank
    try:
        rgb = image.convert("RGB")
        width, height = rgb.size
        pixels = rgb.load()
    except Exception:
        return blank
    if (width, height) != REQUIRED:
        return InviteVisual(
            "UNKNOWN", source, width, height, None, (f"{width}x{height}",), 0.0,
            "uncalibrated_resolution",
        )
    failure = _capture_failure(rgb)
    if failure:
        return InviteVisual("UNKNOWN", source, width, height, None, (failure,), 0.0, failure)
    try:
        components = _green_components(pixels, width)
    except Exception:
        return InviteVisual("UNKNOWN", source, width, height, None, (), 0.0, "unreadable_frame")
    hints: list[tuple[str, tuple[int, int, int, int], int]] = []
    unrecognized = False
    for area, box in components:
        kind = _shape(box, area, width, _fill(pixels, box, area))
        if kind in {"COMPACT_INVITE_HINT", "EXPANDED_INVITE_HINT"}:
            hints.append((kind, box, area))
        elif kind == "UNRECOGNIZED":
            unrecognized = True
    if len({item[0] for item in hints}) > 1 or (hints and unrecognized):
        return InviteVisual(
            "UNKNOWN", source, width, height, None, ("ambiguous_green",), 0.0,
            "ambiguous_invite_shape",
        )
    if unrecognized and not hints:
        return InviteVisual(
            "UNKNOWN", source, width, height, None, ("unrecognized_green_panel",), 0.0,
            "unrecognized_green_panel",
        )
    if not hints:
        return InviteVisual(
            "NO_INVITE_OBSERVED", source, width, height, None,
            ("right_rail_scanned", "no_invite_card"), 0.66, "no_invite_card",
        )
    kind, box, area = hints[0]
    evidence = (kind.lower(), f"box={box[0]},{box[1]},{box[2]},{box[3]}", f"area={area}")
    confidence = 0.74 if kind == "COMPACT_INVITE_HINT" else 0.78
    return InviteVisual(
        kind, source, width, height, box, evidence, confidence, "green_panel_shape",
        sender_name="", sender_steam_id64="",
    )


def _capture_failure(rgb) -> str:
    """A black or flat grab is a failed picture, not proof that the invite is gone."""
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


def _green(pixel: tuple[int, ...]) -> bool:
    red, green, blue = pixel[:3]
    if green < 48 or red + green + blue < 90:
        return False
    return green > red + 18 and green > blue + 8 and green > red * 1.12


def _green_components(pixels, width: int) -> list[tuple[int, tuple[int, int, int, int]]]:
    x0, y0, x1, y1 = _SCAN
    x1 = min(x1, width)
    seen: set[tuple[int, int]] = set()
    found: list[tuple[int, tuple[int, int, int, int]]] = []
    for y in range(y0, y1):
        for x in range(x0, x1):
            if (x, y) in seen or not _green(pixels[x, y]):
                continue
            stack = [(x, y)]
            seen.add((x, y))
            xs: list[int] = []
            ys: list[int] = []
            while stack:
                cx, cy = stack.pop()
                xs.append(cx)
                ys.append(cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if x0 <= nx < x1 and y0 <= ny < y1 and (nx, ny) not in seen and _green(pixels[nx, ny]):
                        seen.add((nx, ny))
                        stack.append((nx, ny))
            if len(xs) < 80:
                continue
            found.append((len(xs), (min(xs), min(ys), max(xs), max(ys))))
    return found


def _fill(pixels, box: tuple[int, int, int, int], area: int) -> float:
    left, top, right, bottom = box
    span = (right - left + 1) * (bottom - top + 1)
    return area / span if span else 0.0


def _shape(box: tuple[int, int, int, int], area: int, width: int, fill: float) -> str | None:
    left, top, right, bottom = box
    box_w = right - left + 1
    box_h = bottom - top + 1
    if box_h <= 22:
        return None
    if box_w < 26 or box_h < 45 or area < 500:
        return None
    shaped = 0.45 <= fill <= 0.94 and top <= 6 and 70 <= box_h <= 115
    if shaped and right >= width - 12 and 30 <= box_w <= 90 and left >= width - 80:
        return "COMPACT_INVITE_HINT"
    if shaped and box_w >= 110 and left <= 1140:
        return "EXPANDED_INVITE_HINT"
    if area >= 800:
        return "UNRECOGNIZED"
    return None
