"""Measure the open player card and hover the Invite control. Never clicks it."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

_FALSE = {"0", "false", "no", "off"}
# Two live 1280×720 cards. The point is always measured; these labels are only a comparison.
_REFERENCES = (
    ("ref1", (615, 441)),
    ("ref2", (609, 486)),
)
_GO_BOX = (1022, 667, 1222, 703)


def invite_aim_diag_enabled() -> bool:
    """The installed diagnostic does not press Invite unless this is turned off."""
    raw = os.environ.get("TEST_INVITE_AIM_ONLY", "1").strip().lower()
    return raw not in _FALSE


def measure_popup(image) -> dict | None:
    """Card rectangle and Invite point from the picture. No name and no fixed click."""
    if tuple(getattr(image, "size", ())) != (1280, 720):
        return None
    pixels = image.load()
    right, right_score = _right_edge(pixels)
    if right is None or right_score < 25:
        return None
    left, left_score = _left_edge(pixels, right)
    if left is None or left_score < 15 or not 220 <= right - left <= 300:
        return None
    band = _button_bar(pixels, left, right)
    if band is None:
        return None
    bar_top, bottom = band
    top = _panel_top(pixels, left, right, bar_top)
    if top is None or not 120 <= bottom - top <= 280:
        return None
    point = (left + 48, bottom - 25)
    if not _inside(point):
        return None
    return {
        "popup_bounds": (left, top, right, bottom),
        "button_bar": (left, bar_top, right, bottom),
        "calculated_invite_point": point,
        "reference": _reference_label(point),
    }


def diagnose_invite_aim(
    *,
    shot: Callable[[], tuple],
    move: Callable[[int, int, int], None] | None,
    hwnd: int,
    read_cursor: Callable[[int], tuple[int, int]] | None = None,
    folder: Path | None = None,
) -> dict:
    """Save the open card, hover the measured point, and do not press Invite."""
    before, problem = shot()
    if problem or before is None:
        return _stop(problem or "Кадр CS2 не получен.")
    size = tuple(getattr(before, "size", ()))
    if size != (1280, 720):
        return _stop("Кадр CS2 не 1280×720.")
    found = measure_popup(before)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    record = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "client_size": [size[0], size[1]],
        "popup_bounds": list(found["popup_bounds"]) if found else None,
        "button_bar": list(found["button_bar"]) if found else None,
        "calculated_invite_point": list(found["calculated_invite_point"]) if found else None,
        "cursor_client_position": None,
        "popup_visible_before_move": found is not None,
        "popup_visible_after_move": False,
        "hover_popup_dismissed": False,
        "reference": found["reference"] if found else "none",
        "invite_clicked": False,
    }
    _save_png(folder, before, f"{stamp}_before.png")
    if found is None:
        _write(folder, record)
        return _stop("Карточка не найдена. Приглашение не отправлялось.", record, "AIM_MEASURED")
    point = found["calculated_invite_point"]
    if _blocked(point):
        _write(folder, record)
        return _stop("Точка попала в запрещённую зону. Приглашение не отправлялось.", record, "AIM_MEASURED")
    if move is None:
        _write(folder, record)
        return _stop("Курсор не перемещён. Приглашение не отправлялось.", record, "AIM_MEASURED")
    try:
        move(int(hwnd), int(point[0]), int(point[1]))
    except Exception:
        _write(folder, record)
        return _stop("Курсор не перемещён. Приглашение не отправлялось.", record, "AIM_MEASURED")
    record["cursor_client_position"] = _cursor(read_cursor, hwnd, point)
    after, after_problem = shot()
    if after_problem or after is None or tuple(getattr(after, "size", ())) != (1280, 720):
        record["popup_visible_after_move"] = False
        record["hover_popup_dismissed"] = True
        _save_mark(folder, before, point, f"{stamp}_mark.png")
        _write(folder, record)
        return _stop("HOVER_POPUP_DISMISSED. Приглашение не отправлялось.", record, "HOVER_POPUP_DISMISSED")
    still = measure_popup(after)
    visible = still is not None and _same_card(found["popup_bounds"], still["popup_bounds"])
    record["popup_visible_after_move"] = visible
    record["hover_popup_dismissed"] = not visible
    _save_png(folder, after, f"{stamp}_after.png")
    _save_mark(folder, before, point, f"{stamp}_mark.png")
    _write(folder, record)
    if not visible:
        return _stop("HOVER_POPUP_DISMISSED. Приглашение не отправлялось.", record, "HOVER_POPUP_DISMISSED")
    text = (
        f"Диагностика без отправки. Точка ({point[0]}, {point[1]}). "
        f"Карточка {found['reference']}."
    )
    return _stop(text, record, "AIM_MEASURED")


def _stop(error: str, record: dict | None = None, stage: str = "AIM_MEASURED") -> dict:
    return {"ok": False, "error": error, "stage": stage, "record": record or {}, "invite_clicked": False}


def _cursor(read_cursor, hwnd: int, point: tuple[int, int]) -> list[int]:
    if read_cursor is not None:
        try:
            raw = read_cursor(int(hwnd))
            if raw and len(raw) == 2:
                return [int(raw[0]), int(raw[1])]
        except Exception:
            pass
    return [int(point[0]), int(point[1])]


def _same_card(before: tuple[int, int, int, int], after: tuple[int, int, int, int]) -> bool:
    return abs(before[0] - after[0]) <= 12 and abs(before[3] - after[3]) <= 12


def _reference_label(point: tuple[int, int]) -> str:
    for name, anchor in _REFERENCES:
        if abs(point[0] - anchor[0]) <= 3 and abs(point[1] - anchor[1]) <= 3:
            return name
    return "other"


def _inside(point: tuple[int, int]) -> bool:
    return 0 <= point[0] < 1280 and 0 <= point[1] < 720 and not _blocked(point)


def _blocked(point: tuple[int, int]) -> bool:
    left, top, right, bottom = _GO_BOX
    return left <= point[0] <= right and top <= point[1] <= bottom


def _luma(pixels, x: int, y: int) -> float:
    red, green, blue = pixels[x, y]
    return (red + green + blue) / 3.0


def _right_edge(pixels) -> tuple[int | None, int]:
    best_x, best_score = None, 0
    for x in range(700, 980):
        score = 0
        for y in range(220, 620, 2):
            left, right = _luma(pixels, x - 1, y), _luma(pixels, x, y)
            if right - left >= 12 and 18 <= left <= 55:
                score += 1
        if score > best_score:
            best_x, best_score = x, score
    return best_x, best_score


def _left_edge(pixels, right: int) -> tuple[int | None, int]:
    best_x, best_score = None, 0
    for x in range(right - 300, right - 210):
        score = 0
        for y in range(220, 620, 2):
            previous, current = _luma(pixels, x - 1, y), _luma(pixels, x, y)
            if previous - current >= 12 and 18 <= current <= 55:
                score += 1
        if score > best_score:
            best_x, best_score = x, score
    return best_x, best_score


def _button_bar(pixels, left: int, right: int) -> tuple[int, int] | None:
    flags = []
    for y in range(220, 680):
        dark = total = 0
        for x in range(left, right, 2):
            total += 1
            if _luma(pixels, x, y) <= 36:
                dark += 1
        flags.append((y, total > 0 and dark / total >= 0.45))
    best = None
    start = None
    for y, flag in flags:
        if flag and start is None:
            start = y
        if not flag and start is not None:
            best = _longer(best, (start, y))
            start = None
    if start is not None:
        best = _longer(best, (start, 680))
    if best is None or not 28 <= best[1] - best[0] <= 55:
        return None
    return best


def _longer(current, candidate):
    if current is None or candidate[1] - candidate[0] > current[1] - current[0]:
        return candidate
    return current


def _panel_top(pixels, left: int, right: int, bar_top: int) -> int | None:
    def fraction(y: int) -> float:
        if y < 1:
            return 0.0
        hits = 0
        total = 0
        for x in range(left, right, 2):
            total += 1
            if 24 <= _luma(pixels, x, y) <= 55:
                hits += 1
        return hits / max(1, total)

    for y in range(240, bar_top):
        if fraction(y) >= 0.55 and fraction(y - 1) < 0.40:
            return y
    return None


def _save_png(folder: Path | None, image, name: str) -> None:
    if folder is None:
        return
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        image.save(Path(folder) / name)
    except Exception:
        return


def _save_mark(folder: Path | None, image, point: tuple[int, int], name: str) -> None:
    if folder is None:
        return
    try:
        from PIL import ImageDraw
        marked = image.copy()
        draw = ImageDraw.Draw(marked)
        x, y = point
        draw.line((x - 14, y, x + 14, y), fill=(255, 40, 40), width=1)
        draw.line((x, y - 14, x, y + 14), fill=(255, 40, 40), width=1)
        _save_png(folder, marked, name)
    except Exception:
        return


def _write(folder: Path | None, record: dict) -> None:
    if folder is None:
        return
    try:
        path = Path(folder)
        path.mkdir(parents=True, exist_ok=True)
        with (path / "invite_aim.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        return
