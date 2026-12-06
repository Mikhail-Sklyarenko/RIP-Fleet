"""Prepare a CS2 lobby with fixed 1280×720 clicks.

This path does not use the searching ink detector, does not start matchmaking,
and does not invite players. The older visual lobby sequence stays untouched.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Callable

from modules.ui_nav.menu_labels import (
    CS2_LOADING,
    CS2_MENU_READY,
    CS2_MENU_SHELL,
    CS2_UNKNOWN,
)

CLIENT_SIZE = (1280, 720)
PLAY = (657, 21)
WINGMAN = (487, 89)
NEUTRAL = (150, 450)
WINGMAN_TAB = (457, 79, 519, 99)
MAPS = (
    ("Cobblestone", 422, 130),
    ("Inferno", 639, 130),
    ("Nuke", 857, 130),
    ("Overpass", 1075, 130),
    ("Vertigo", 422, 399),
    ("Debris", 639, 399),
    ("El Dorado", 857, 399),
    ("Poseidon", 1075, 399),
)
INFERNO = "Inferno"
# A selected Wingman tab measured about 0.73, so a cutoff of 0.73 can reject 0.728.
# A selected Inferno check measured about 0.46, so a cutoff of 0.46 can reject 0.458.
# Empty checks on real 1280×720 menu frames measure 0. Values between the two
# cutoffs are ambiguous and are not clicked.
_BLUE_SELECTED = 0.45
_BLUE_CLEAR = 0.10
_WHITE_SELECTED = 0.25
_WHITE_CLEAR = 0.08
SELECTED = "selected"
UNSELECTED = "unselected"
AMBIGUOUS = "ambiguous"
_GO_BOX = (1022, 667, 1222, 703)
_SEARCH_CLICK = (1125, 691)
_MAX_ESC = 2
_SWITCH_SEC = 3.0
_SWITCH_POLL = 0.2
_HOVER_PAUSE = 0.25
_MAX_POLLS = 16

WINGMAN_MAP_READY = "WINGMAN_MAP_READY"
LOBBY_READY = "LOBBY_READY"
STOPPED = "STOPPED"
UNKNOWN = "UNKNOWN"


def check_box(x: int, y: int) -> tuple[int, int, int, int]:
    """17×18 rectangle centered on a map checkbox."""
    return (x - 8, y - 9, x + 9, y + 9)


def _crop_ratio(image, box: tuple[int, int, int, int], match) -> float | None:
    if image is None:
        return None
    try:
        width, height = image.size
    except Exception:
        return None
    left, top, right, bottom = box
    if left < 0 or top < 0 or right > width or bottom > height or right <= left or bottom <= top:
        return None
    data = image.convert("RGB").crop(box).tobytes()
    total = len(data) // 3
    if total < 1:
        return None
    hits = 0
    for index in range(0, len(data), 3):
        if match(data[index], data[index + 1], data[index + 2]):
            hits += 1
    return hits / total


def _blue(red: int, green: int, blue: int) -> bool:
    return blue >= 80 and (blue - red) >= 18 and (blue - green) >= 6 and red < 160


def _near_white(red: int, green: int, blue: int) -> bool:
    return min(red, green, blue) >= 210 and (max(red, green, blue) - min(red, green, blue)) <= 35


def classify_ratio(ratio: float | None, selected: float, clear: float) -> str:
    """Map one measured share onto selected, unselected, or ambiguous."""
    if ratio is None or clear < ratio < selected:
        return AMBIGUOUS
    if ratio >= selected:
        return SELECTED
    return UNSELECTED


def _as_bool(mark: str) -> bool | None:
    if mark == SELECTED:
        return True
    if mark == UNSELECTED:
        return False
    return None


def _named(value) -> str:
    if value is True:
        return SELECTED
    if value is False:
        return UNSELECTED
    return AMBIGUOUS


def _round(value) -> float | None:
    if value is None:
        return None
    return round(float(value), 4)


def wingman_tab_ratio(image) -> float | None:
    return _crop_ratio(image, WINGMAN_TAB, _blue)


def map_check_ratio(image, name: str) -> float | None:
    found = next((item for item in MAPS if item[0] == name), None)
    if found is None:
        return None
    _title, x, y = found
    return _crop_ratio(image, check_box(x, y), _near_white)


def wingman_tab_selected(image) -> bool | None:
    """True when the Напарники tab shows its blue highlight. None is ambiguous."""
    return _as_bool(classify_ratio(wingman_tab_ratio(image), _BLUE_SELECTED, _BLUE_CLEAR))


def map_checked(image, name: str) -> bool | None:
    """True when that map's checkbox is filled white. None is ambiguous."""
    return _as_bool(classify_ratio(map_check_ratio(image, name), _WHITE_SELECTED, _WHITE_CLEAR))


def _log_coord_stop(item: dict) -> None:
    """Append one stopped coordinate step. Ratios and decisions only, no account data."""
    try:
        from config.paths import get_logs_dir
        path = get_logs_dir() / "fleet" / "lobby_create.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "event": "LOBBY_COORD_STOP",
            "step": item.get("step") or "",
            "value": item.get("value"),
            "decision": item.get("decision") or "",
            "reason": item.get("reason") or "",
        }
        if item.get("detail"):
            record["detail"] = item["detail"]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=True) + "\n")
    except OSError:
        return


def _party_confirmed(image) -> bool:
    try:
        from modules.fleet_agent.lobby_visual import (
            PARTY_ONE_VISIBLE, PARTY_TWO_VISIBLE, read_lobby_visual,
        )
        visual = read_lobby_visual(image, frame_age_sec=0.0)
    except Exception:
        return False
    return visual.state in {PARTY_ONE_VISIBLE, PARTY_TWO_VISIBLE} and visual.member_count in {1, 2}


def _allowed_click(x: int, y: int) -> bool:
    left, top, right, bottom = _GO_BOX
    if left <= x <= right and top <= y <= bottom:
        return False
    return (x, y) != _SEARCH_CLICK


def prepare_lobby_at_coords(
    *,
    process_alive: Callable[[], bool],
    find_hwnd: Callable[[], int],
    client_size: Callable[[int], tuple[int, int]],
    activate: Callable[[int], None],
    focused: Callable[[int], bool],
    capture: Callable[[int], object],
    click: Callable[[int, int, int], None],
    press_escape: Callable[[int], None],
    move: Callable[[int, int, int], None] | None = None,
    boot,
    play_open: Callable[[object], bool],
    wingman_open: Callable[[object], bool | None] | None = None,
    map_open: Callable[[object, str], bool | None] | None = None,
    party_open: Callable[[object], bool] | None = None,
    go_visible: Callable[[object], bool] | None = None,
    search_active: Callable[[object], bool] | None = None,
    save_frame: Callable[[object, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    record: Callable[[dict], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Activate the open CS2 window and select Wingman / Inferno. Does not press GO.

    play_open is accepted so older callers keep working. The transition into
    the mode screen is the green Start button from go_visible, not play_page.
    """
    read_wingman = wingman_open or wingman_tab_selected
    read_map = map_open or map_checked
    read_party = party_open or _party_confirmed
    read_go = go_visible or _no_go
    clicks: list[tuple[int, int]] = []
    readings: list[dict] = []
    write = record or _log_coord_stop

    def fail(step: str, error: str, image=None, *, value=None, decision: str = "", detail=None) -> dict:
        if save_frame is not None and image is not None:
            try:
                save_frame(image, step)
            except Exception:
                pass
        item = {
            "step": step,
            "value": _round(value),
            "decision": decision,
            "reason": error,
        }
        if detail:
            item["detail"] = detail
        readings.append(item)
        try:
            write(item)
        except Exception:
            pass
        return {
            "step": step,
            "error": error,
            "ready": False,
            "clicks": tuple(clicks),
            "readings": tuple(readings),
        }

    def stopped(why: str) -> bool:
        return cancelled is not None and cancelled()

    if stopped(""):
        return fail(STOPPED, "Подготовка лобби остановлена.")
    try:
        if process_alive() is False:
            return fail(STOPPED, "Процесс CS2 не найден.")
    except Exception:
        return fail(STOPPED, "Процесс CS2 не найден.")
    try:
        hwnd = int(find_hwnd())
    except Exception:
        return fail(STOPPED, "Окно CS2 не найдено.")
    if hwnd <= 0:
        return fail(STOPPED, "Окно CS2 не найдено.")
    try:
        size = tuple(client_size(hwnd))
    except Exception:
        return fail(STOPPED, "Не удалось прочитать размер окна CS2.")
    if size != CLIENT_SIZE:
        return fail(STOPPED, "Клиент CS2 не 1280×720. Клики отменены.")
    if not _focus(hwnd, activate, focused):
        return fail(STOPPED, "Окно CS2 не в фокусе. Клики отменены.")

    try:
        image = capture(hwnd)
    except Exception:
        return fail(UNKNOWN, "Кадр CS2 не получен.")
    if search_active is not None:
        try:
            active = search_active(image) is True
        except Exception:
            active = False
        if active:
            return fail(STOPPED, "CS2 уже ищет матч. Подготовка лобби отменена.", image)

    view = _boot(boot, image)
    if view == CS2_LOADING:
        return fail(STOPPED, "CS2 ещё загружается.", image)
    if view == CS2_UNKNOWN:
        return fail(UNKNOWN, "Главное меню CS2 не подтверждено.", image)
    if view == CS2_MENU_SHELL:
        image, view, error = _clear_shell(
            hwnd, image, boot, capture, press_escape, focused, sleep, stopped,
        )
        if error:
            return fail(STOPPED if view != CS2_UNKNOWN else UNKNOWN, error, image)
    if view != CS2_MENU_READY:
        return fail(UNKNOWN, "Главное меню CS2 не подтверждено.", image)

    def section_open(frame) -> bool:
        try:
            return read_go(frame) is True
        except Exception:
            return False

    if not focused(hwnd):
        return fail(STOPPED, "Окно CS2 не в фокусе. Клики отменены.", image)
    sent = _click(hwnd, PLAY, click, clicks)
    if sent is not None:
        return fail(STOPPED, sent, image)
    sleep(0.6)
    image, opened = _wait_play(hwnd, capture, section_open, sleep, clock, stopped)
    if not opened or image is None:
        return fail(STOPPED, "Раздел «Играть» не открылся.", image)

    def measured(frame):
        rows = []
        for name, _x, _y in MAPS:
            rows.append({
                "name": name,
                "value": _round(map_check_ratio(frame, name)),
                "decision": _named(read_map(frame, name)),
            })
        return _round(wingman_tab_ratio(frame)), _named(read_wingman(frame)), rows

    parked = _park(hwnd, move)
    if parked:
        return fail(STOPPED, parked, image)
    sleep(_HOVER_PAUSE)
    try:
        image = capture(hwnd)
    except Exception:
        return fail(STOPPED, "Кадр CS2 не получен.")
    choice = read_wingman(image)
    if choice is None:
        return fail(
            STOPPED, "Не удалось определить вкладку «Напарники».", image,
            value=wingman_tab_ratio(image), decision=AMBIGUOUS,
        )
    if choice is False:
        if not focused(hwnd):
            return fail(STOPPED, "Окно CS2 не в фокусе. Клики отменены.", image)
        sent = _click(hwnd, WINGMAN, click, clicks)
        if sent is not None:
            return fail(STOPPED, sent, image)
        parked = _park(hwnd, move)
        if parked:
            return fail(STOPPED, parked, image)
        sleep(_HOVER_PAUSE)
        try:
            image = capture(hwnd)
        except Exception:
            return fail(STOPPED, "Кадр после выбора «Напарники» не получен.")
        image, error = _poll_until(
            hwnd, image, lambda frame: read_wingman(frame) is True,
            "Вкладка «Напарники» не подтвердилась.",
            process_alive, find_hwnd, client_size, focused, capture, sleep, clock, stopped,
        )
        if error:
            return fail(
                STOPPED, error, image,
                value=wingman_tab_ratio(image), decision=_named(read_wingman(image)),
            )

    image, error = _poll_until(
        hwnd, image, lambda frame: all(read_map(frame, name) is not None for name, _x, _y in MAPS),
        "Не удалось определить выделение карты.",
        process_alive, find_hwnd, client_size, focused, capture, sleep, clock, stopped,
    )
    if error:
        if error != "Не удалось определить выделение карты.":
            return fail(
                STOPPED, error, image,
                value=wingman_tab_ratio(image), decision=_named(read_wingman(image)),
            )
        _wing_value, _wing_decision, detail = measured(image)
        pending = next((row for row in detail if row["decision"] == AMBIGUOUS), None)
        return fail(
            STOPPED, error, image,
            value=None if pending is None else pending["value"],
            decision=AMBIGUOUS, detail=detail,
        )
    states = {name: read_map(image, name) for name, _x, _y in MAPS}
    if any(value is None for value in states.values()):
        _wing_value, _wing_decision, detail = measured(image)
        pending = next((row for row in detail if row["decision"] == AMBIGUOUS), None)
        return fail(
            STOPPED, "Не удалось определить выделение карты.", image,
            value=None if pending is None else pending["value"],
            decision=AMBIGUOUS, detail=detail,
        )
    for name, x, y in MAPS:
        if name == INFERNO or states[name] is not True:
            continue
        if not focused(hwnd):
            return fail(STOPPED, "Окно CS2 не в фокусе. Клики отменены.", image)
        sent = _click(hwnd, (x, y), click, clicks)
        if sent is not None:
            return fail(STOPPED, sent, image)
    if states[INFERNO] is not True:
        if not focused(hwnd):
            return fail(STOPPED, "Окно CS2 не в фокусе. Клики отменены.", image)
        _inferno_x, inferno_y = next((x, y) for name, x, y in MAPS if name == INFERNO)
        sent = _click(hwnd, (_inferno_x, inferno_y), click, clicks)
        if sent is not None:
            return fail(STOPPED, sent, image)
    parked = _park(hwnd, move)
    if parked:
        return fail(STOPPED, parked, image)
    sleep(0.4)
    try:
        image = capture(hwnd)
    except Exception:
        return fail(STOPPED, "Итоговый кадр CS2 не получен.")
    if not section_open(image):
        return fail(STOPPED, "Раздел «Играть» не подтверждён.", image)
    if read_wingman(image) is not True:
        return fail(
            STOPPED, "Вкладка «Напарники» не подтверждена.", image,
            value=wingman_tab_ratio(image), decision=_named(read_wingman(image)),
        )
    final_maps = {name: read_map(image, name) for name, _x, _y in MAPS}
    if any(value is None for value in final_maps.values()):
        _wing_value, _wing_decision, detail = measured(image)
        pending = next((row for row in detail if row["decision"] == AMBIGUOUS), None)
        return fail(
            STOPPED, "Не удалось определить выделение карты.", image,
            value=None if pending is None else pending["value"],
            decision=AMBIGUOUS, detail=detail,
        )
    if final_maps.get(INFERNO) is not True or any(
        final_maps[name] is True for name, _x, _y in MAPS if name != INFERNO
    ):
        wing_value, wing_decision, detail = measured(image)
        return fail(
            STOPPED, "Выбрана не только Inferno.", image,
            value=wing_value, decision=wing_decision, detail=detail,
        )
    party = read_party(image) is True
    go = read_go(image) is True
    wing_value, wing_decision, detail = measured(image)
    # RIP_PC03_INVITE_PREFLIGHT_20261106_V1
    # A collapsed party card must not prevent a *safe invitation attempt*.
    # This is a preflight for InviteUpper, NOT proof of party membership.
    invite_ready_without_rail = False
    if go and not party:
        try:
            sleep(0.35)
            if not focused(hwnd):
                return fail(STOPPED, "Окно CS2 потеряло фокус перед приглашением.", image)
            confirm = capture(hwnd)
            confirm_maps = {name: read_map(confirm, name) for name, _x, _y in MAPS}
            invite_ready_without_rail = (
                read_wingman(confirm) is True
                and read_go(confirm) is True
                and confirm_maps.get(INFERNO) is True
                and all(
                    confirm_maps[name] is False
                    for name, _x, _y in MAPS if name != INFERNO
                )
            )
            if search_active is not None and search_active(confirm) is not False:
                invite_ready_without_rail = False
            if invite_ready_without_rail:
                image = confirm
                wing_value, wing_decision, detail = measured(image)
                try:
                    write({
                        "step": "INVITE_PREFLIGHT_MODE_ONLY",
                        "reason": "Wingman/Inferno/GO stable; party panel collapsed; "
                                  "membership remains unverified",
                        "decision": "SAFE_INVITE_ONLY",
                    })
                except Exception:
                    pass
        except Exception:
            invite_ready_without_rail = False
    if (party and go) or invite_ready_without_rail:
        return {
            "step": LOBBY_READY,
            "error": "",
            "ready": True,
            "clicks": tuple(clicks),
            "readings": ({
                "step": LOBBY_READY,
                "value": wing_value,
                "decision": wing_decision,
                "reason": "",
                "detail": detail,
            },),
        }
    missing = []
    if not party:
        missing.append("панель партии")
    if not go:
        missing.append("кнопка начала")
    return fail(
        WINGMAN_MAP_READY,
        "Напарники и Inferno выбраны. Не подтверждено: " + ", ".join(missing) + ".",
        image, value=wing_value, decision=wing_decision, detail=detail,
    )


def _guard_window(hwnd, process_alive, find_hwnd, client_size, focused) -> str:
    """Reject a poll when CS2 is gone, unfocused, or not 1280×720."""
    try:
        if process_alive() is False:
            return "Процесс CS2 не найден."
    except Exception:
        return "Процесс CS2 не найден."
    try:
        current = int(find_hwnd())
    except Exception:
        return "Окно CS2 не найдено."
    if current <= 0 or current != int(hwnd):
        return "Окно CS2 не найдено."
    try:
        if focused(hwnd) is not True:
            return "Окно CS2 не в фокусе. Клики отменены."
    except Exception:
        return "Окно CS2 не в фокусе. Клики отменены."
    try:
        size = tuple(client_size(hwnd))
    except Exception:
        return "Не удалось прочитать размер окна CS2."
    if size != CLIENT_SIZE:
        return "Клиент CS2 не 1280×720. Клики отменены."
    return ""


def _poll_until(
    hwnd, image, ready, timeout_error,
    process_alive, find_hwnd, client_size, focused, capture, sleep, clock, stopped,
):
    """Poll a fresh frame every 0.2s for at most 3s. Does not click."""
    if ready(image):
        return image, ""
    deadline = clock() + _SWITCH_SEC
    last = image
    for _poll in range(_MAX_POLLS):
        if stopped(""):
            return last, "Подготовка лобби остановлена."
        now = clock()
        if now >= deadline:
            break
        problem = _guard_window(hwnd, process_alive, find_hwnd, client_size, focused)
        if problem:
            return last, problem
        try:
            frame = capture(hwnd)
        except Exception:
            return last, "Кадр после выбора «Напарники» не получен."
        if frame is None:
            return last, "Кадр после выбора «Напарники» не получен."
        last = frame
        if ready(frame):
            return frame, ""
        remain = deadline - now
        if remain <= 0:
            break
        sleep(_SWITCH_POLL if remain > _SWITCH_POLL else remain)
    return last, timeout_error


def _park(hwnd: int, move) -> str | None:
    """Move the pointer off the mode tabs. Does not click."""
    if move is None:
        return None
    try:
        move(hwnd, NEUTRAL[0], NEUTRAL[1])
    except Exception:
        return "Не удалось убрать курсор."
    return None


def _no_go(_image) -> bool:
    return False


def _boot(boot, image) -> str:
    try:
        return str(boot(image) or CS2_UNKNOWN)
    except Exception:
        return CS2_UNKNOWN


def _focus(hwnd: int, activate, focused) -> bool:
    try:
        activate(hwnd)
    except Exception:
        return False
    try:
        return focused(hwnd) is True
    except Exception:
        return False


def _click(hwnd: int, point: tuple[int, int], click, clicks: list) -> str | None:
    x, y = int(point[0]), int(point[1])
    if not _allowed_click(x, y):
        return "Запрещённый клик отменён."
    click(hwnd, x, y)
    clicks.append((x, y))
    return None


def _wait_play(hwnd, capture, play_open, sleep, clock, stopped):
    deadline = clock() + 3.0
    image = None
    for _poll in range(12):
        if clock() >= deadline or stopped(""):
            break
        try:
            image = capture(hwnd)
        except Exception:
            image = None
        if image is not None and play_open(image) is True:
            return image, True
        sleep(0.3)
    return image, False


def _clear_shell(hwnd, image, boot, capture, press_escape, focused, sleep, stopped):
    sent = 0
    view = CS2_MENU_SHELL
    while sent < _MAX_ESC and view == CS2_MENU_SHELL:
        if stopped(""):
            return image, view, "Подготовка лобби остановлена."
        if focused(hwnd) is not True:
            return image, view, "Окно CS2 не в фокусе. Esc не отправлен."
        try:
            press_escape(hwnd)
        except Exception:
            return image, view, "Не удалось закрыть стартовое уведомление."
        sent += 1
        sleep(0.3)
        try:
            image = capture(hwnd)
        except Exception:
            return image, CS2_UNKNOWN, "Кадр CS2 не получен."
        view = _boot(boot, image)
        if view == CS2_LOADING:
            return image, view, "CS2 ещё загружается."
        if view == CS2_UNKNOWN:
            return image, view, "Главное меню CS2 не подтверждено."
    if view != CS2_MENU_READY:
        return image, view, "Стартовое уведомление не закрылось."
    return image, view, ""
