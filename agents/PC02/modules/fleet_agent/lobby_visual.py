"""Passive party-panel reader for one CS2 client frame.

Several features have to agree. The older client uses a narrow blue rail on the
right. The current client uses a wider blue card in the top-right corner: a
solid header band, two stacked portraits in its left column, and a hard bottom
edge above the friends list. The guest card is taller because of the waiting
line; the portraits sit lower, and the card still has to stop before the
friends list. A green invite card, a friends column, and a social
counter are not a party. A crown mark is only a leader hint. This module never
emits a SteamID64, a lobby key, or a shared-lobby verdict, and it does not fill
LobbyView.
"""
from __future__ import annotations

from dataclasses import dataclass

UNKNOWN = "UNKNOWN"
LOBBY_UI_VISIBLE = "LOBBY_UI_VISIBLE"
PARTY_ONE_VISIBLE = "PARTY_ONE_VISIBLE"
PARTY_TWO_VISIBLE = "PARTY_TWO_VISIBLE"
LEADER_HINT = "LEADER_HINT"

_NOMINAL = (1280, 720)
_MAX_AGE_SEC = 2.0
_UNUSABLE_WINDOWS = frozenset({
    "window_occluded", "window_minimized", "window_hidden", "window_missing",
})


@dataclass(frozen=True)
class VisualRegion:
    name: str
    box: tuple[int, int, int, int]


@dataclass(frozen=True)
class LobbyVisual:
    state: str = UNKNOWN
    confidence: float = 0.0
    reason: str = "no_frame"
    features: tuple[str, ...] = ()
    regions: tuple[VisualRegion, ...] = ()
    frame_age_sec: float = float("inf")
    process_token: str = ""
    capture_usable: bool = False
    member_count: int | None = None
    leader: str = ""
    width: int = 0
    height: int = 0

    def to_dict(self) -> dict:
        """Diagnostic payload. It cannot carry a lobby identity."""
        return {
            "schema": "lobby-visual-1",
            "state": self.state,
            "confidence": round(float(self.confidence), 3),
            "reason": self.reason,
            "features": list(self.features),
            "regions": [
                {"name": region.name, "box": list(region.box)} for region in self.regions
            ],
            "frame_age_sec": None if self.frame_age_sec == float("inf") else self.frame_age_sec,
            "process_token": self.process_token,
            "capture_usable": self.capture_usable,
            "member_count": self.member_count,
            "leader": self.leader,
            "width": self.width,
            "height": self.height,
            "visual_hint_only": True,
            "same_lobby_verified": False,
        }


def read_lobby_visual(image, *, frame_age_sec: float = 0.0, process_token: str = "",
                      previous_token: str = "", window_reason: str = "") -> LobbyVisual:
    """Classify party chrome on one finished frame. Insufficient agreement is UNKNOWN."""
    age = frame_age_sec if frame_age_sec == float("inf") else max(0.0, float(frame_age_sec))
    base = dict(frame_age_sec=age, process_token=process_token)
    if previous_token and process_token != previous_token:
        return LobbyVisual(reason="process_changed", **base)
    if window_reason in _UNUSABLE_WINDOWS:
        return LobbyVisual(reason=window_reason, **base)
    if age > _MAX_AGE_SEC:
        return LobbyVisual(reason="stale_frame", **base)
    if image is None:
        return LobbyVisual(reason=window_reason or "no_frame", **base)
    try:
        rgb = image.convert("RGB")
        width, height = rgb.size
        pixels = rgb.load()
    except Exception:
        return LobbyVisual(reason="unreadable_frame", **base)
    sized = dict(base, width=width, height=height)
    failure = _capture_failure(rgb)
    if failure:
        return LobbyVisual(reason=failure, **sized)
    scale = _scale(width, height)
    if scale is None:
        return LobbyVisual(reason="uncalibrated_resolution", **sized)
    try:
        return _classify(pixels, width, height, scale, sized)
    except Exception:
        return LobbyVisual(reason="unreadable_frame", capture_usable=True, **sized)


def explain(result: LobbyVisual) -> str:
    """One paragraph a person can check against the picture."""
    where = ", ".join(
        f"{region.name} ({region.box[0]},{region.box[1]})-({region.box[2]},{region.box[3]})"
        for region in result.regions
    ) or "no region"
    count = "unknown" if result.member_count is None else str(result.member_count)
    usable = "usable" if result.capture_usable else "not usable"
    leader = result.leader or "no leader mark"
    return (
        f"{result.state} ({result.reason}, confidence {result.confidence:.2f}). "
        f"Visible slots: {count}. {leader}. Frame {result.width}x{result.height} is {usable}. "
        f"Features: {', '.join(result.features) or 'none'}. Regions: {where}."
    )


def _classify(pixels, width: int, height: int, scale: float, sized: dict) -> LobbyVisual:
    invite = _invite_rail(pixels, width, height, scale)
    if invite is not None:
        return LobbyVisual(
            state=UNKNOWN, confidence=0.0, reason="invite_panel_not_party",
            features=("invite_panel", "right_edge"),
            regions=(VisualRegion("invite_panel", invite),),
            capture_usable=True, member_count=None, **sized,
        )
    rail = _party_rail(pixels, width, height, scale)
    wide = False
    if rail is None:
        rail = _wide_party_card(pixels, width, height, scale)
        wide = rail is not None
    if rail is None:
        return LobbyVisual(
            state=UNKNOWN, confidence=0.0, reason="no_party_rail",
            features=("right_edge_scanned",), capture_usable=True, **sized,
        )
    x0, y0, x1, y1 = rail
    slot_x1 = min(x1, x0 + int(48 * scale)) if wide else x1
    slots = _slots(pixels, x0, slot_x1, y0, y1, scale)
    if len(slots) > 2:
        return LobbyVisual(
            state=UNKNOWN, confidence=0.0, reason="ambiguous_member_slots",
            features=("blue_party_rail",),
            regions=(VisualRegion("party_rail", rail),),
            capture_usable=True, **sized,
        )
    header = _header_box(pixels, x0, slot_x1, y0, slots, scale)
    features = ["blue_party_rail"]
    if wide:
        features.append("wide_party_card")
    regions = [VisualRegion("party_rail", rail)]
    if header is not None:
        features.append("party_header")
        regions.append(VisualRegion("party_header", header))
    for index, box in enumerate(slots, start=1):
        features.append("member_slot")
        regions.append(VisualRegion(f"member_slot_{index}", box))
    if wide and (header is None or len(slots) != 2):
        if len(slots) > 2:
            reason = "ambiguous_member_slots"
        elif slots and header is None:
            reason = "party_slots_without_header"
        else:
            reason = "party_rail_without_members"
        return LobbyVisual(
            state=UNKNOWN, confidence=0.0, reason=reason,
            features=tuple(features), regions=tuple(regions),
            capture_usable=True, member_count=None, **sized,
        )
    if header is None or not slots:
        state = LOBBY_UI_VISIBLE if header is not None else UNKNOWN
        reason = "party_rail_without_members" if header is not None else "party_slots_without_header"
        if not slots and header is None:
            reason = "party_rail_without_header"
        return LobbyVisual(
            state=state, confidence=0.42 if state == LOBBY_UI_VISIBLE else 0.0,
            reason=reason, features=tuple(features), regions=tuple(regions),
            capture_usable=True, member_count=len(slots) or None, **sized,
        )
    leader = ""
    crown = _crown(pixels, slots[0], scale)
    if crown is not None:
        leader = LEADER_HINT
        features.append(LEADER_HINT)
        regions.append(VisualRegion("leader_crown", crown))
    if len(slots) == 1:
        return LobbyVisual(
            state=PARTY_ONE_VISIBLE, confidence=0.6, reason="party_rail_one_slot",
            features=tuple(features), regions=tuple(regions), capture_usable=True,
            member_count=1, leader=leader, **sized,
        )
    confidence = 0.74 if leader else 0.68
    return LobbyVisual(
        state=PARTY_TWO_VISIBLE, confidence=confidence, reason="party_rail_two_slots",
        features=tuple(features), regions=tuple(regions), capture_usable=True,
        member_count=2, leader=leader, **sized,
    )


def _scale(width: int, height: int) -> float | None:
    if width < 32 or height < 32:
        return None
    sx = width / _NOMINAL[0]
    sy = height / _NOMINAL[1]
    if abs(sx - sy) > 0.04:
        return None
    scale = (sx + sy) / 2.0
    if scale < 0.90 or scale > 1.10:
        return None
    return scale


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


def _edge_blue(pixel: tuple[int, ...]) -> bool:
    red, green, blue = pixel[:3]
    if blue < 18 or red > 90 or green > 170:
        return False
    return blue > red + 12 and blue + 10 > green


def _green(pixel: tuple[int, ...]) -> bool:
    red, green, blue = pixel[:3]
    return green > 70 and green > red + 25 and green > blue + 10


def _party_rail(pixels, width: int, height: int, scale: float):
    scan_y = min(height, int(90 * scale))
    need = int(scan_y * 0.42)
    x_from = max(0, width - int(110 * scale))
    columns = []
    for x in range(x_from, width):
        hits = sum(1 for y in range(scan_y) if _edge_blue(pixels[x, y]))
        if hits >= need:
            columns.append(x)
    cluster = _right_cluster(columns, scale, width)
    if cluster is None:
        return None
    x0, x1 = cluster
    limit = min(height - 1, int(220 * scale))
    rows = []
    for y in range(limit + 1):
        left = sum(1 for x in range(x0, min(x0 + 4, x1 + 1)) if _edge_blue(pixels[x, y]))
        right = sum(1 for x in range(max(x0, x1 - 3), x1 + 1) if _edge_blue(pixels[x, y]))
        if left >= 3 and right >= 3:
            rows.append(y)
    if not rows or rows[0] > int(24 * scale):
        return None
    end = rows[0]
    previous = rows[0]
    gap = int(12 * scale)
    for y in rows[1:]:
        if y - previous > gap:
            break
        end = y
        previous = y
    if end - rows[0] < int(70 * scale) or end - rows[0] > int(200 * scale):
        return None
    return (x0, rows[0], x1, end)


def _wide_party_card(pixels, width: int, height: int, scale: float):
    """Top-right party card. The header band is solid blue; portraits sit below it."""
    top = max(12, int(16 * scale))
    if top >= height:
        return None
    need = int(top * 0.8)
    x_from = max(0, width - int(280 * scale))
    columns = []
    for x in range(x_from, width):
        hits = sum(1 for y in range(top) if _edge_blue(pixels[x, y]))
        if hits >= need:
            columns.append(x)
    groups: list[tuple[int, int]] = []
    if columns:
        start = previous = columns[0]
        gap = max(2, int(4 * scale))
        for x in columns[1:]:
            if x - previous <= gap:
                previous = x
                continue
            groups.append((start, previous))
            start = previous = x
        groups.append((start, previous))
    minimum = int(180 * scale)
    maximum = int(240 * scale)
    # The blue card may stop 1-3 px before the image edge. A light client
    # border there is not part of the panel.
    gutter = max(3, int(3 * scale))
    edge = (width - 1) - gutter
    fitting = [(a, b) for a, b in groups if minimum <= (b - a + 1) <= maximum and b >= edge]
    if len(fitting) != 1:
        return None
    x0, x1 = fitting[0]
    if x0 > 0:
        outside = sum(1 for y in range(top) if _edge_blue(pixels[x0 - 1, y]))
        if outside >= need:
            return None
    limit = min(height - 1, int(170 * scale))
    rows = []
    span_need = int((x1 - x0 + 1) * 0.50)
    for y in range(limit + 1):
        right = sum(1 for x in range(max(x0, x1 - 3), x1 + 1) if _edge_blue(pixels[x, y]))
        span = sum(1 for x in range(x0, x1 + 1) if _edge_blue(pixels[x, y]))
        if right >= 3 and span >= span_need:
            rows.append(y)
    if not rows or rows[0] > int(8 * scale):
        return None
    end = previous = rows[0]
    row_gap = max(2, int(6 * scale))
    for y in rows[1:]:
        if y - previous > row_gap:
            break
        end = previous = y
    card_height = end - rows[0]
    # Leader cards end near 120 px. A guest card keeps a waiting line and
    # reaches about 165 px, then stops above the friends list.
    if card_height < int(90 * scale) or card_height > int(180 * scale):
        return None
    tail_rows = max(8, int(18 * scale))
    tail = 0
    for y in range(end + 1, min(height, end + 1 + tail_rows)):
        right = sum(1 for x in range(max(x0, x1 - 3), x1 + 1) if _edge_blue(pixels[x, y]))
        if right >= 3:
            tail += 1
    if tail > tail_rows // 3:
        return None
    return (x0, rows[0], x1, end)


def _invite_rail(pixels, width: int, height: int, scale: float):
    scan_y = min(height, int(100 * scale))
    need = int(scan_y * 0.45)
    x_from = max(0, width - int(80 * scale))
    columns = []
    for x in range(x_from, width):
        hits = sum(1 for y in range(scan_y) if _green(pixels[x, y]))
        if hits >= need:
            columns.append(x)
    cluster = _right_cluster(columns, scale, width)
    if cluster is None:
        return None
    x0, x1 = cluster
    rows = [
        y for y in range(min(height, int(140 * scale)))
        if sum(1 for x in range(x0, x1 + 1) if _green(pixels[x, y])) >= max(8, int((x1 - x0) * 0.45))
    ]
    if not rows:
        return None
    if rows[-1] - rows[0] < int(60 * scale):
        return None
    return (x0, rows[0], x1, rows[-1])


def _right_cluster(columns: list[int], scale: float, width: int):
    if not columns:
        return None
    groups: list[tuple[int, int]] = []
    start = previous = columns[0]
    for x in columns[1:]:
        if x - previous <= int(6 * scale):
            previous = x
            continue
        groups.append((start, previous))
        start = previous = x
    groups.append((start, previous))
    minimum = int(30 * scale)
    maximum = int(56 * scale)
    fitting = [(a, b) for a, b in groups if minimum <= (b - a + 1) <= maximum]
    if len(fitting) != 1:
        return None
    x0, x1 = fitting[0]
    if x0 < width - int(110 * scale):
        return None
    return x0, x1


def _slots(pixels, x0: int, x1: int, y0: int, y1: int, scale: float):
    mask: set[tuple[int, int]] = set()
    for y in range(y0, y1 + 1):
        for x in range(x0 + 3, x1 - 1):
            pixel = pixels[x, y]
            if _saturated(pixel) and not _edge_blue(pixel):
                mask.add((x, y))
    components = _components(mask)
    minimum = int(120 * scale * scale)
    low = int(16 * scale)
    high = int(44 * scale)
    found = []
    for comp in components:
        if len(comp) < minimum:
            continue
        xs = [point[0] for point in comp]
        ys = [point[1] for point in comp]
        box = (min(xs), min(ys), max(xs), max(ys))
        bw = box[2] - box[0] + 1
        bh = box[3] - box[1] + 1
        if bw < low or bh < low or bw > high or bh > high:
            continue
        if not 0.65 <= bw / bh <= 1.5:
            continue
        found.append(box)
    found.sort(key=lambda box: box[1])
    if len(found) == 2:
        gap = found[1][1] - found[0][3]
        overlap = min(found[0][2], found[1][2]) - max(found[0][0], found[1][0])
        narrow = min(found[0][2] - found[0][0], found[1][2] - found[1][0]) + 1
        if gap < 0 or gap > int(40 * scale) or overlap < narrow * 0.5:
            return found[:3]
    return found


def _header_box(pixels, x0: int, x1: int, y0: int, slots, scale: float):
    y1 = slots[0][1] - 2 if slots else y0 + int(40 * scale)
    if y1 - y0 < int(10 * scale):
        return None
    rail = pixels[x0, min(y0 + 4, y1)]
    bright = []
    for y in range(y0, y1 + 1):
        for x in range(x0 + 4, x1 - 2):
            pixel = pixels[x, y]
            if _brighter(pixel, rail):
                bright.append((x, y))
    low = int(40 * scale * scale)
    high = int(380 * scale * scale)
    if not low <= len(bright) <= high:
        return None
    xs = [point[0] for point in bright]
    ys = [point[1] for point in bright]
    return (min(xs), min(ys), max(xs), max(ys))


def _crown(pixels, slot: tuple[int, int, int, int], scale: float):
    x0, y0, x1, y1 = slot
    sw = x1 - x0 + 1
    sh = y1 - y0 + 1
    left = max(0, x0 - int(4 * scale))
    yellow = []
    for y in range(y0, y0 + max(1, int(sh * 0.75))):
        for x in range(left, x0 + max(1, int(sw * 0.45))):
            if _crown_yellow(pixels[x, y]):
                yellow.append((x, y))
    if len(yellow) < int(8 * scale * scale):
        return None
    xs = [point[0] for point in yellow]
    ys = [point[1] for point in yellow]
    box = (min(xs), min(ys), max(xs), max(ys))
    if box[2] - box[0] + 1 > sw * 0.7:
        return None
    if box[3] - box[1] + 1 > sh * 0.55:
        return None
    if len(yellow) > sw * sh * 0.35:
        return None
    return box


def _saturated(pixel: tuple[int, ...]) -> bool:
    red, green, blue = pixel[:3]
    return max(red, green, blue) - min(red, green, blue) > 28 and max(red, green, blue) > 60


def _brighter(pixel: tuple[int, ...], rail: tuple[int, ...]) -> bool:
    red, green, blue = pixel[:3]
    return (red + green + blue) > (rail[0] + rail[1] + rail[2]) + 90 and red > rail[0] + 50


def _crown_yellow(pixel: tuple[int, ...]) -> bool:
    red, green, blue = pixel[:3]
    return red > 180 and green > 140 and blue < 50 and red > blue + 120 and green > blue + 90


def _components(mask: set[tuple[int, int]]) -> list[list[tuple[int, int]]]:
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
        found.append(comp)
    return found
