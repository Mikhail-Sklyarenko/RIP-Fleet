"""One accept click for a coordinator operation. DRY_RUN is the default.

The check mark is measured on the real PC-01 card. A cross to its right is
the decline control and is never the click. The picture does not prove who
sent the invite; only an open coordinator operation may arm the click.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DRY_RUN = "DRY_RUN"
ACTIVE = "ACTIVE"

ACCEPT_READY = "ACCEPT_READY"
ACCEPT_CLICKED = "ACCEPT_CLICKED"
ACCEPT_BLOCKED = "ACCEPT_BLOCKED"
ACCEPT_EXPIRED = "ACCEPT_EXPIRED"
ACCEPT_CANCELLED = "ACCEPT_CANCELLED"
ACCEPT_ALREADY = "ACCEPT_ALREADY"

WINDOW_SEC = 20.0

# A bad or missing picture can clear before the window ends. These reasons
# stay open. A wrong account, a finished lobby, a lost card, or a click does not.
TEMPORARY_REASONS = frozenset({
    "needs_second_frame",
    "button_uncertain",
    "button_moved",
    "decline_overlap",
    "card_absent",
    "no_invite_card",
    "uncalibrated_resolution",
    "capture_unusable",
    "empty_or_corrupt",
    "unreadable_frame",
    "ambiguous_invite_shape",
    "unrecognized_green_panel",
    "window_unavailable",
    "bad_frame",
    "stale_frame",
    "cursor_mismatch",
    "focus_lost",
    "bad_client_size",
    "layout_unknown",
})
_ABSENT = frozenset({"card_absent", "no_invite_card"})
_VISIBLE = frozenset({"check_mark", "button_uncertain", "decline_overlap"})


def current_mode() -> str:
    """ACTIVE only when the environment value is exactly ACTIVE."""
    return ACTIVE if os.environ.get("RIP_INVITE_ACCEPT", "") == "ACTIVE" else DRY_RUN


@dataclass(frozen=True)
class AcceptPermit:
    operation_id: str
    follower_steam_id64: str
    opened_at: float
    expires_at: float
    cancelled: bool = False


def locate_accept_button(image) -> dict:
    """Find the accept check inside the incoming card. No click."""
    from modules.fleet_agent.incoming_invite import (
        INVITE_FRAME_INVALID,
        INVITE_NOT_VISIBLE,
        classify_incoming,
    )

    card = classify_incoming(image)
    # The live PC04 client may show the compact green strip even when the
    # general invite_visual detector says NO_INVITE_OBSERVED. A tightly bounded
    # fallback is allowed only in that case, never for an invalid capture.
    if card["step"] == INVITE_FRAME_INVALID:
        return _button(card["step"], card["reason"])
    if card["step"] == INVITE_NOT_VISIBLE:
        compact = _compact_green_check(image)
        return compact if compact is not None else _button(card["step"], card["reason"])
    from modules.fleet_agent.invite_visual import detect_invite_frame
    visual = detect_invite_frame(image, source="accept")
    if visual.box is None:
        return _button(ACCEPT_BLOCKED, "button_uncertain")
    checks, declines, other = _glyphs(image, visual.box)
    if other or len(checks) != 1:
        return _button(ACCEPT_BLOCKED, "button_uncertain")
    check = checks[0]
    point = _centroid(check.points)
    if not _inside(point, check.box):
        return _button(ACCEPT_BLOCKED, "button_uncertain")
    for decline in declines:
        if _inside(point, decline.box) or decline.box[0] <= check.box[0]:
            return _button(ACCEPT_BLOCKED, "decline_overlap")
    return _button("BUTTON_FOUND", "check_mark", point=point, box=check.box, decline=_decline_point(declines))


def invite_layout(image) -> str:
    """Compact card, expanded side panel, or neither. No click."""
    from modules.fleet_agent.invite_visual import detect_invite_frame
    visual = detect_invite_frame(image, source="accept-layout")
    if visual.state == "COMPACT_INVITE_HINT":
        return "compact"
    if visual.state == "EXPANDED_INVITE_HINT":
        return "expanded"
    if visual.state == "NO_INVITE_OBSERVED":
        return "compact" if _compact_green_check(image) is not None else "absent"
    return "unknown"


def follow_accept_panel(permit: AcceptPermit | None, *, grab, move, read_cursor, click_here, sleep,
                        clock, mode: str, local_steam_id64: str, party_step: str, window_reason: str,
                        clicked: bool, seen_card: bool = False, settle_sec: float = 0.45,
                        recheck_sec: float = 0.20, window_probe=None) -> dict:
    """Hover, wait for the side panel, then click only on the fresh check.

    The first point is not the click. A later frame and the cursor must still
    agree. The click callable receives no point and must not move the pointer.
    """
    def _window() -> str:
        if not callable(window_probe):
            return window_reason or ""
        try:
            return str(window_probe() or "")
        except Exception:
            return "window_unavailable"

    early = evaluate_accept(
        permit, [], now=clock(), mode=mode, local_steam_id64=local_steam_id64,
        party_step=party_step, window_reason=_window(), clicked=clicked, seen_card=seen_card,
    )
    if early["reason"] != "needs_second_frame":
        return _geometry(early)
    before = grab()
    before_button = locate_accept_button(before)
    layout_before = invite_layout(before) if before is not None else "unknown"
    point_before = list(before_button.get("point") or [])
    if before_button.get("reason") != "check_mark" or layout_before not in {"compact", "expanded"}:
        reason = before_button.get("reason") or "button_uncertain"
        if layout_before == "unknown" and reason == "check_mark":
            reason = "layout_unknown"
        held = _hold(ACCEPT_BLOCKED, reason, permit.operation_id if permit else "", before_button.get("reason") in _VISIBLE)
        return _geometry(held, layout_before, point_before)
    try:
        move(tuple(point_before))
        sleep(settle_sec)
    except Exception:
        held = _hold(ACCEPT_BLOCKED, "window_unavailable", permit.operation_id, True)
        return _geometry(held, layout_before, point_before)
    if _closed(permit, clock()):
        return _geometry(_decision(ACCEPT_EXPIRED, "window_elapsed", permit.operation_id), layout_before, point_before)
    first, second = grab(), grab()
    pair = evaluate_accept(
        permit, [first, second], now=clock(), mode=mode, local_steam_id64=local_steam_id64,
        party_step=party_step, window_reason=_window(), clicked=False, seen_card=True,
    )
    layout_after = invite_layout(first) if first is not None else "unknown"
    point_after = list(pair.get("point") or [])
    if pair.get("step") not in {ACCEPT_READY, ACCEPT_CLICKED}:
        return _geometry(pair, layout_before, point_before, layout_after, point_after)
    if layout_after not in {"compact", "expanded"}:
        held = _hold(ACCEPT_BLOCKED, "layout_unknown", permit.operation_id, True)
        return _geometry(held, layout_before, point_before, layout_after, point_after)
    confirmed = tuple(point_after)
    try:
        move(confirmed)
        sleep(recheck_sec)
    except Exception:
        held = _hold(ACCEPT_BLOCKED, "window_unavailable", permit.operation_id, True)
        return _geometry(held, layout_before, point_before, layout_after, point_after)
    if _closed(permit, clock()):
        return _geometry(
            _decision(ACCEPT_EXPIRED, "window_elapsed", permit.operation_id),
            layout_before, point_before, layout_after, point_after,
        )
    fresh = grab()
    fresh_button = locate_accept_button(fresh)
    fresh_layout = invite_layout(fresh) if fresh is not None else "unknown"
    fresh_point = list(fresh_button.get("point") or [])
    cursor = _cursor(read_cursor)
    if fresh_button.get("reason") != "check_mark" or fresh_layout != layout_after or _apart(fresh_point, point_after):
        held = _hold(ACCEPT_BLOCKED, "button_moved", permit.operation_id, True)
        return _geometry(held, layout_before, point_before, fresh_layout, fresh_point, cursor)
    if cursor is None or _apart(cursor, fresh_point):
        held = _hold(ACCEPT_BLOCKED, "cursor_mismatch", permit.operation_id, True)
        return _geometry(held, layout_before, point_before, fresh_layout, fresh_point, cursor)
    again = _window()
    if again:
        reason = again if again in TEMPORARY_REASONS else "window_unavailable"
        held = _hold(ACCEPT_BLOCKED, reason, permit.operation_id, True)
        return _geometry(held, layout_before, point_before, fresh_layout, fresh_point, cursor)
    ready = _decision(
        ACCEPT_READY, "dry_run", permit.operation_id, fresh_point, click=False, card_visible=True,
    )
    ready = _geometry(ready, layout_before, point_before, fresh_layout, fresh_point, cursor)
    if mode != ACTIVE:
        return ready
    try:
        click_here()
    except Exception:
        failed = _decision(ACCEPT_BLOCKED, "click_failed", permit.operation_id, fresh_point, card_visible=True)
        failed["consumed"] = True
        return _geometry(failed, layout_before, point_before, fresh_layout, fresh_point, cursor, click_sent=False)
    clicked_now = _decision(
        ACCEPT_CLICKED, "one_click", permit.operation_id, fresh_point, click=False, card_visible=True,
    )
    clicked_now["consumed"] = True
    return _geometry(
        clicked_now, layout_before, point_before, fresh_layout, fresh_point, cursor, click_sent=True,
    )


def evaluate_accept(permit: AcceptPermit | None, frames: list, *, now: float, mode: str,
                    local_steam_id64: str, party_step: str, window_reason: str,
                    clicked: bool, seen_card: bool = False) -> dict:
    """Decide one operation. A positive result still does not click by itself."""
    if permit is None or not permit.operation_id:
        return _decision(ACCEPT_BLOCKED, "no_operation")
    if permit.cancelled or window_reason == "cancelled":
        return _decision(ACCEPT_CANCELLED, "cancelled", permit.operation_id)
    if clicked:
        return _decision(ACCEPT_ALREADY, "already_clicked", permit.operation_id)
    if now < permit.opened_at or now > permit.expires_at:
        return _decision(ACCEPT_EXPIRED, "window_elapsed", permit.operation_id)
    if not _steam(local_steam_id64) or local_steam_id64 != permit.follower_steam_id64:
        return _decision(ACCEPT_BLOCKED, "recipient_mismatch", permit.operation_id)
    if party_step == "LOBBY_2_OF_2_VISIBLE":
        return _decision(ACCEPT_BLOCKED, "lobby_already_visible", permit.operation_id)
    if window_reason:
        reason = window_reason if window_reason in TEMPORARY_REASONS else "window_unavailable"
        return _hold(ACCEPT_BLOCKED, reason, permit.operation_id)
    if len(frames) < 2 or any(frame is None for frame in frames[:2]):
        return _hold(ACCEPT_BLOCKED, "needs_second_frame", permit.operation_id, seen_card)
    found = [locate_accept_button(frame) for frame in frames[:2]]
    visible = seen_card or any(item["reason"] in _VISIBLE for item in found)
    if any(item["reason"] != "check_mark" for item in found):
        reason = found[0]["reason"] if found[0]["reason"] != "check_mark" else found[1]["reason"]
        if visible and all(item["reason"] in _ABSENT for item in found):
            return _decision(ACCEPT_BLOCKED, "card_gone", permit.operation_id, card_visible=True)
        return _hold(ACCEPT_BLOCKED, reason or "button_uncertain", permit.operation_id, visible)
    first, second = found[0]["point"], found[1]["point"]
    if abs(first[0] - second[0]) > 2 or abs(first[1] - second[1]) > 2:
        return _hold(ACCEPT_BLOCKED, "button_moved", permit.operation_id, True)
    if mode == DRY_RUN:
        return _decision(ACCEPT_READY, "dry_run", permit.operation_id, first, click=False, card_visible=True)
    if mode == ACTIVE:
        return _decision(ACCEPT_CLICKED, "one_click", permit.operation_id, first, click=True, card_visible=True)
    return _decision(ACCEPT_BLOCKED, "mode_disabled", permit.operation_id)


class AcceptDesk:
    """Remembers an operation after the single click. DRY_RUN does not consume it."""

    def __init__(self) -> None:
        self._clicked: set[str] = set()
        self._seen: set[str] = set()
        self._attempts: dict[str, int] = {}

    def run(self, permit: AcceptPermit | None, frames: list, click, *, now: float, mode: str,
            local_steam_id64: str, party_step: str, window_reason: str) -> dict:
        operation_id = permit.operation_id if permit is not None else ""
        self._attempts[operation_id] = self._attempts.get(operation_id, 0) + 1
        opened = permit.opened_at if permit is not None else now
        decision = evaluate_accept(
            permit, frames, now=now, mode=mode, local_steam_id64=local_steam_id64,
            party_step=party_step, window_reason=window_reason,
            clicked=operation_id in self._clicked, seen_card=operation_id in self._seen,
        )
        if decision.get("card_visible") and operation_id:
            self._seen.add(operation_id)
        decision["attempt"] = self._attempts[operation_id]
        decision["elapsed_seconds"] = round(max(0.0, now - opened), 3)
        if not decision.get("click"):
            return decision
        point = tuple(decision.get("point") or ())
        self._clicked.add(operation_id)
        try:
            click(point)
        except Exception:
            decision["step"] = ACCEPT_BLOCKED
            decision["reason"] = "click_failed"
            decision["click"] = False
            return decision
        return decision


@dataclass(frozen=True)
class _Glyph:
    kind: str
    box: tuple[int, int, int, int]
    points: tuple[tuple[int, int], ...]


def _glyphs(image, box: tuple[int, int, int, int]) -> tuple[list[_Glyph], list[_Glyph], list[_Glyph]]:
    rgb = image.convert("RGB")
    pixels = rgb.load()
    x0, y0, x1, y1 = box
    band = max(y0, y1 - 20)
    seen: set[tuple[int, int]] = set()
    checks: list[_Glyph] = []
    declines: list[_Glyph] = []
    other: list[_Glyph] = []
    for y in range(band, y1 + 1):
        for x in range(x0, x1 + 1):
            if (x, y) in seen or not _white(pixels[x, y]):
                continue
            stack = [(x, y)]
            seen.add((x, y))
            points: list[tuple[int, int]] = []
            while stack:
                cx, cy = stack.pop()
                points.append((cx, cy))
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if nx < x0 or nx > x1 or ny < band or ny > y1 or (nx, ny) in seen:
                        continue
                    if _white(pixels[nx, ny]):
                        seen.add((nx, ny))
                        stack.append((nx, ny))
            glyph = _classify(points)
            if glyph.kind == "check":
                checks.append(glyph)
            elif glyph.kind == "decline":
                declines.append(glyph)
            else:
                other.append(glyph)
    return checks, declines, other


def _classify(points: list[tuple[int, int]]) -> _Glyph:
    xs = [item[0] for item in points]
    ys = [item[1] for item in points]
    box = (min(xs), min(ys), max(xs), max(ys))
    width = box[2] - box[0] + 1
    height = box[3] - box[1] + 1
    mid = (box[0] + box[2]) / 2
    top_cut = box[1] + max(1, int(height * 0.34))
    bot_cut = box[3] - max(1, int(height * 0.34))
    top = [item for item in points if item[1] <= top_cut]
    bottom = [item for item in points if item[1] >= bot_cut]
    top_left = sum(item[0] < mid for item in top)
    top_right = sum(item[0] >= mid for item in top)
    bottom_left = sum(item[0] < mid for item in bottom)
    bottom_right = sum(item[0] >= mid for item in bottom)
    kind = "other"
    count = len(points)
    if (8 <= width <= 14 and 7 <= height <= 10 and 24 <= count <= 40
            and top_left == 0 and top_right >= 6 and bottom_left >= 6 and bottom_right <= 4):
        kind = "check"
    elif (top_left >= 4 and top_right >= 4 and bottom_left >= 4 and bottom_right >= 4 and count >= 50):
        kind = "decline"
    return _Glyph(kind, box, tuple(points))


def _compact_green_check(image) -> dict | None:
    """Conservative PC04 1280x720 fallback for the *compact* right-edge invite.

    No image-only action is authorized by this function. follow_accept_panel
    separately requires an unexpired coordinator permit, matching recipient,
    two stable frames, intact focus, a matching cursor, and ACTIVE mode.

    This recognizes the small green card with one white check near (1258, 82).
    It never guesses a button from green fill alone and it cannot accept a
    different invitation on its own.
    """
    if getattr(image, "size", None) != (1280, 720):
        return None
    try:
        rgb = image.convert("RGB")
        pixels = rgb.load()
        # The compact card is anchored to the right client edge. The avatar
        # occupies its top, so sample the solid green body below the avatar.
        hits = 0
        total = 0
        for y in range(40, 75, 2):
            for x in range(1238, 1278, 2):
                red, green, blue = pixels[x, y][:3]
                total += 1
                hits += (green >= 65 and green >= red + 25 and green >= blue + 20)
        if total == 0 or hits / total < 0.60:
            return None
        box = (1237, 0, 1278, 95)
        checks, declines, other = _glyphs(rgb, box)
        if declines:
            return None
        candidates = list(checks)
        # Rescaled screenshots occasionally turn the same narrow 24-pixel
        # check into 21 bright pixels. Retain its strict diagonal geometry.
        for glyph in other:
            if _compact_check_shape(glyph):
                candidates.append(glyph)
        if len(candidates) != 1:
            return None
        glyph = candidates[0]
        x0, y0, x1, y1 = glyph.box
        if not (1249 <= x0 <= 1260 and 1257 <= x1 <= 1269
                and 74 <= y0 <= 83 and 82 <= y1 <= 91):
            return None
        # Additional white components in the accept band make the target
        # ambiguous. The check itself must be the only classified component.
        if len(checks) + len(declines) + len(other) != 1:
            return None
        point = _centroid(glyph.points)
        return _button("BUTTON_FOUND", "check_mark", point=point, box=glyph.box)
    except Exception:
        return None


def _compact_check_shape(glyph: _Glyph) -> bool:
    if glyph.kind == "decline":
        return False
    x0, y0, x1, y1 = glyph.box
    width, height = x1 - x0 + 1, y1 - y0 + 1
    n = len(glyph.points)
    if not (8 <= width <= 14 and 7 <= height <= 11 and 18 <= n <= 42):
        return False
    mid = (x0 + x1) / 2
    top_cut = y0 + max(1, int(height * 0.34))
    bottom_cut = y1 - max(1, int(height * 0.34))
    tl = sum(x < mid and y <= top_cut for x, y in glyph.points)
    tr = sum(x >= mid and y <= top_cut for x, y in glyph.points)
    bl = sum(x < mid and y >= bottom_cut for x, y in glyph.points)
    br = sum(x >= mid and y >= bottom_cut for x, y in glyph.points)
    return tl <= 1 and tr >= 5 and bl >= 5 and br <= 4


def _white(pixel: tuple[int, ...]) -> bool:
    red, green, blue = pixel[:3]
    return min(red, green, blue) >= 210 and (max(red, green, blue) - min(red, green, blue)) <= 40


def _centroid(points: tuple[tuple[int, int], ...]) -> tuple[int, int]:
    count = len(points)
    x = int(sum(item[0] for item in points) / count + 0.5)
    y = int(sum(item[1] for item in points) / count + 0.5)
    return x, y


def _inside(point: tuple[int, int], box: tuple[int, int, int, int]) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def _steam(value: str) -> bool:
    return bool(value) and value.isdigit() and len(value) == 17


def _decline_point(declines: list) -> list:
    if len(declines) != 1:
        return []
    return list(_centroid(declines[0].points))


def _button(step: str, reason: str, point=None, box=None, decline=None) -> dict:
    return {
        "step": step, "reason": reason, "point": list(point or ()),
        "box": list(box or ()), "decline": list(decline or ()),
    }


def _closed(permit: AcceptPermit, now: float) -> bool:
    return now < permit.opened_at or now > permit.expires_at


def _apart(left, right) -> bool:
    if not isinstance(left, (list, tuple)) or not isinstance(right, (list, tuple)):
        return True
    if len(left) != 2 or len(right) != 2:
        return True
    return abs(int(left[0]) - int(right[0])) > 2 or abs(int(left[1]) - int(right[1])) > 2


def _cursor(read_cursor) -> list | None:
    try:
        raw = read_cursor()
    except Exception:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    return [int(raw[0]), int(raw[1])]


def _geometry(decision: dict, layout_before: str = "", point_before=None, layout_after: str = "",
              point_after=None, cursor=None, click_sent: bool = False) -> dict:
    decision["layout_before_hover"] = layout_before
    decision["point_before_hover"] = list(point_before or [])
    decision["layout_after_hover"] = layout_after
    decision["point_after_hover"] = list(point_after or decision.get("point") or [])
    decision["cursor_position"] = list(cursor or [])
    decision["click_sent"] = click_sent
    decision["lobby_confirmed"] = False
    return decision


def _journal_point(value) -> list:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return [int(value[0]), int(value[1])]
    return []


def accept_log_path(agent_id: str, logs_dir: Path | None = None) -> Path:
    """``get_logs_dir()/fleet/<agent>/invite_accept.jsonl``."""
    if logs_dir is None:
        from config.paths import get_logs_dir
        logs_dir = get_logs_dir()
    safe = "".join(char if char.isalnum() or char in "-_" else "_" for char in str(agent_id or "")) or "agent"
    return Path(logs_dir) / "fleet" / safe / "invite_accept.jsonl"


def append_accept_journal(path: Path, record: dict) -> None:
    """One diagnostic line. Access tokens are dropped before the file is opened."""
    point = record.get("point") if isinstance(record.get("point"), (list, tuple)) else ()
    safe_point = [int(point[0]), int(point[1])] if len(point) == 2 else []
    mode = str(record.get("mode") or "")
    payload = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "operation_id": _journal_text(record.get("operation_id"), 80),
        "agent_id": _journal_text(record.get("agent_id"), 64),
        "mode": mode if mode in {DRY_RUN, ACTIVE} else DRY_RUN,
        "step": _journal_text(record.get("step"), 40),
        "reason": _journal_text(record.get("reason"), 80),
        "point": safe_point,
        "attempt": max(0, int(record.get("attempt") or 0)),
        "elapsed_seconds": round(max(0.0, float(record.get("elapsed_seconds") or 0.0)), 3),
        "layout_before_hover": _journal_text(record.get("layout_before_hover"), 24),
        "point_before_hover": _journal_point(record.get("point_before_hover")),
        "layout_after_hover": _journal_text(record.get("layout_after_hover"), 24),
        "point_after_hover": _journal_point(record.get("point_after_hover")),
        "cursor_position": _journal_point(record.get("cursor_position")),
        "click_sent": record.get("click_sent") is True,
        "lobby_confirmed": False,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=True) + "\n")


def _journal_text(value: object, limit: int) -> str:
    return "".join(ch for ch in str(value or "") if ch.isalnum() or ch in "-_")[:limit]


def _hold(step: str, reason: str, operation_id: str = "", card_visible: bool = False) -> dict:
    decision = _decision(step, reason, operation_id, card_visible=card_visible)
    decision["terminal"] = False
    return decision


def _decision(step: str, reason: str, operation_id: str = "", point=None, click: bool = False,
              card_visible: bool = False) -> dict:
    return {
        "operation_id": operation_id,
        "step": step,
        "reason": reason,
        "point": list(point or ()),
        "click": click,
        "terminal": True,
        "card_visible": card_visible,
        "sender_verified": False,
        "same_lobby_verified": False,
    }
