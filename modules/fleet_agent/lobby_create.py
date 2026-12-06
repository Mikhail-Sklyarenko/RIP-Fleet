"""Create one CS2 lobby from a confirmed main menu.

Clicks only follow a visual confirmation. This module does not invite, search,
accept a match, or change Steam. YAML click maps are not used.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from modules.ui_nav.menu_labels import (
    CS2_LOADING,
    CS2_MENU_SHELL,
    CS2_UNKNOWN,
    classify_cs2_boot_frame,
    play_button,
    play_page,
)

MAIN_MENU_READY = "MAIN_MENU_READY"
PREPARE_MAIN_MENU = "PREPARE_MAIN_MENU"
OPEN_PLAY = "OPEN_PLAY"
PLAY_PAGE_READY = "PLAY_PAGE_READY"
LOBBY_INTERFACE = "LOBBY_INTERFACE"
CONFIRM_LOBBY = "CONFIRM_LOBBY"
LOBBY_READY = "LOBBY_READY"
WINGMAN_CONFIRMED = "WINGMAN_CONFIRMED"
UNKNOWN = "UNKNOWN"
TIMEOUT = "TIMEOUT"
STOPPED = "STOPPED"

VIEW_LOADING = "loading"
VIEW_UNKNOWN = "unknown"
VIEW_MENU_SHELL = "menu_shell"
VIEW_MAIN_MENU = "main_menu"
VIEW_PLAY_PAGE = "play_page"
VIEW_LOBBY = "lobby"
VIEW_SEARCHING = "searching"
VIEW_CONFIRM = "match_confirm"

_STEPS = frozenset({
    MAIN_MENU_READY, PREPARE_MAIN_MENU, OPEN_PLAY, PLAY_PAGE_READY, LOBBY_INTERFACE,
    CONFIRM_LOBBY, LOBBY_READY, WINGMAN_CONFIRMED, UNKNOWN, TIMEOUT, STOPPED,
})
_EVENTS = frozenset({
    "LOBBY_MAIN_MENU_READY",
    "LOBBY_PREPARE",
    "LOBBY_ESC_SENT",
    "LOBBY_OPEN_PLAY",
    "LOBBY_PLAY_CLICK",
    "LOBBY_PLAY_PAGE_READY",
    "LOBBY_INTERFACE",
    "LOBBY_CONFIRM",
    "LOBBY_READY",
    "LOBBY_UNKNOWN",
    "LOBBY_TIMEOUT",
    "LOBBY_STOPPED",
})
_MAX_ESC = 3
_MAX_PLAY_CLICKS = 1
_CONFIRM_HITS = 2
_FORBIDDEN_CLICKS = frozenset({
    "start_search", "accept_match", "cancel_search", "invite_open", "invite_search",
    "invite_first", "accept_invite", "leave_lobby", "map_inferno",
})


def log_lobby_create(event: str, **fields) -> None:
    """Append one lobby-create event. Never write secrets."""
    if event not in _EVENTS:
        return
    try:
        from config.paths import get_logs_dir
        path = get_logs_dir() / "fleet" / "lobby_create.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "event": event,
        }
        for key in ("hwnd", "view", "step", "sent", "reason", "focused"):
            if key in fields:
                record[key] = fields[key]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=True) + "\n")
    except OSError:
        return


def classify_lobby_frame(image) -> str:
    """Name the current CS2 menu using existing lettering and party sensors."""
    if image is None or min(getattr(image, "size", (0, 0))) < 8:
        return VIEW_UNKNOWN
    if _flat_frame(image):
        boot = classify_cs2_boot_frame(image)
        if boot == CS2_LOADING:
            return VIEW_LOADING
        return VIEW_UNKNOWN
    try:
        if _label_banner(image, "searching"):
            return VIEW_SEARCHING
        if _label_banner(image, "confirm"):
            return VIEW_CONFIRM
    except Exception:
        pass
    page = False
    play = None
    try:
        page = bool(play_page(image))
        play = play_button(image)
    except Exception:
        pass
    if _party_panel(image):
        return VIEW_LOBBY
    if page:
        return VIEW_PLAY_PAGE
    if play is not None:
        return VIEW_MAIN_MENU
    boot = classify_cs2_boot_frame(image)
    if boot == CS2_LOADING:
        return VIEW_LOADING
    if boot == CS2_MENU_SHELL:
        return VIEW_MENU_SHELL
    if boot == CS2_UNKNOWN:
        return VIEW_UNKNOWN
    return VIEW_UNKNOWN


_OPEN_MENU = frozenset({VIEW_MAIN_MENU, VIEW_PLAY_PAGE, VIEW_LOBBY, VIEW_MENU_SHELL})


def prepare_open_cs2_lobby(
    *,
    process_alive: Callable[[], bool],
    find_hwnd: Callable[[], int],
    capture: Callable[[int], object],
    classify: Callable[[object], str] | None = None,
    focused: Callable[[int], bool],
    click: Callable[[int, int, int], None],
    dismiss: Callable[..., int] | None = None,
    play_point: Callable[[object], tuple[int, int] | None] | None = None,
    save_frame: Callable[[object, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Callable[..., None] | None = None,
    timeout_sec: float = 45.0,
) -> dict:
    """Prepare a lobby in an already-open CS2. Does not start Steam or a second game."""
    read = classify or classify_lobby_frame
    try:
        if process_alive() is False:
            return _result(STOPPED, "Процесс CS2 не найден.", VIEW_UNKNOWN)
    except Exception:
        return _result(STOPPED, "Процесс CS2 не найден.", VIEW_UNKNOWN)
    try:
        hwnd = int(find_hwnd())
    except Exception:
        return _result(STOPPED, "Окно CS2 не найдено.", VIEW_UNKNOWN)
    if hwnd <= 0:
        return _result(STOPPED, "Окно CS2 не найдено.", VIEW_UNKNOWN)
    try:
        view = read(capture(hwnd))
    except Exception:
        return _result(UNKNOWN, "Главное меню CS2 не подтверждено.", VIEW_UNKNOWN)
    if view == VIEW_LOADING:
        return _result(STOPPED, "CS2 ещё загружается.", view)
    if view == VIEW_SEARCHING:
        return _result(STOPPED, "CS2 уже ищет матч. Подготовка лобби отменена.", view)
    if view == VIEW_CONFIRM:
        return _result(STOPPED, "На экране подтверждение матча. Подготовка лобби отменена.", view)
    if view not in _OPEN_MENU:
        return _result(UNKNOWN, "Главное меню CS2 не подтверждено.", view)
    first = {"used": False, "view": view}

    def replay(image):
        if not first["used"]:
            first["used"] = True
            return first["view"]
        return read(image)

    return create_cs2_lobby(
        hwnd,
        timeout_sec=timeout_sec,
        capture=capture,
        classify=replay,
        process_alive=process_alive,
        focused=focused,
        click=click,
        dismiss=dismiss,
        play_point=play_point,
        save_frame=save_frame,
        cancelled=cancelled,
        sleep=sleep,
        clock=clock,
        log=log,
    )


def create_cs2_lobby(
    hwnd: int,
    *,
    timeout_sec: float = 45.0,
    capture: Callable[[int], object],
    classify: Callable[[object], str] | None = None,
    process_alive: Callable[[], bool],
    focused: Callable[[int], bool],
    click: Callable[[int, int, int], None],
    dismiss: Callable[..., int] | None = None,
    play_point: Callable[[object], tuple[int, int] | None] | None = None,
    save_frame: Callable[[object, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Callable[..., None] | None = None,
) -> dict:
    """Walk MAIN_MENU_READY → LOBBY_READY. Esc only while preparing the menu."""
    from modules.ui_nav.cs2_modal_dismiss import dismiss_cs2_modals

    read = classify or classify_lobby_frame
    write = log or log_lobby_create
    send = dismiss or dismiss_cs2_modals
    find_play = play_point or play_button
    deadline = clock() + max(5.0, timeout_sec)
    step = UNKNOWN
    view = VIEW_UNKNOWN
    play_clicks = 0
    esc_sent = 0
    lobby_hits = 0
    play_page_seen = False
    seen = set()
    reason = ""

    def _stop(next_step: str, why: str, event: str) -> dict:
        write(event, hwnd=int(hwnd), view=view, step=next_step, reason=why)
        return _result(next_step, why, view, play_page_ready=play_page_seen)

    while clock() < deadline:
        if cancelled is not None and cancelled():
            return _stop(STOPPED, "операция остановлена", "LOBBY_STOPPED")
        if not process_alive():
            return _stop(STOPPED, "Процесс CS2 завершился.", "LOBBY_STOPPED")
        try:
            image = capture(hwnd)
        except Exception:
            sleep(0.4)
            continue
        view = read(image)
        if view == VIEW_SEARCHING:
            _save(save_frame, image, "searching")
            return _stop(STOPPED, "Обнаружен поиск матча. Создание лобби остановлено.", "LOBBY_STOPPED")
        if view == VIEW_CONFIRM:
            _save(save_frame, image, "match_confirm")
            return _stop(STOPPED, "Обнаружено подтверждение матча. Создание лобби остановлено.", "LOBBY_STOPPED")
        if view == VIEW_LOADING:
            sleep(0.4)
            continue
        if view == VIEW_LOBBY:
            lobby_hits += 1
            if lobby_hits == 1:
                step = LOBBY_INTERFACE
                if "LOBBY_INTERFACE" not in seen:
                    write("LOBBY_INTERFACE", hwnd=int(hwnd), view=view, step=step)
                    seen.add("LOBBY_INTERFACE")
            if lobby_hits >= _CONFIRM_HITS:
                step = CONFIRM_LOBBY
                write("LOBBY_CONFIRM", hwnd=int(hwnd), view=view, step=step)
                write("LOBBY_READY", hwnd=int(hwnd), view=view, step=LOBBY_READY)
                return _result(LOBBY_READY, "", view, play_page_ready=play_page_seen)
            sleep(0.35)
            continue
        lobby_hits = 0
        if view == VIEW_UNKNOWN:
            if play_clicks:
                _save(save_frame, image, "unknown_after_click")
                return _stop(UNKNOWN, "Неизвестный экран после действия. Создание лобби остановлено.", "LOBBY_UNKNOWN")
            _save(save_frame, image, "unknown")
            return _stop(UNKNOWN, "Неизвестный экран. Подготовка остановлена.", "LOBBY_UNKNOWN")
        if view == VIEW_MENU_SHELL:
            if play_clicks:
                return _stop(STOPPED, "После открытия «Играть» Esc больше не отправляется.", "LOBBY_STOPPED")
            if esc_sent >= _MAX_ESC:
                return _stop(STOPPED, "Стартовое уведомление не закрылось.", "LOBBY_STOPPED")
            if not focused(hwnd):
                sleep(0.4)
                continue
            step = PREPARE_MAIN_MENU
            if "LOBBY_PREPARE" not in seen:
                write("LOBBY_PREPARE", hwnd=int(hwnd), view=view, step=step)
                seen.add("LOBBY_PREPARE")
            sent = send(hwnd, bursts=1, interval_sec=0.3, should_stop=lambda: read(capture(hwnd)) == VIEW_MAIN_MENU)
            esc_sent += max(0, int(sent or 0))
            write("LOBBY_ESC_SENT", hwnd=int(hwnd), view=view, sent=int(sent or 0))
            sleep(0.35)
            continue
        if view == VIEW_MAIN_MENU:
            if play_clicks >= _MAX_PLAY_CLICKS:
                return _stop(STOPPED, "Клик «Играть» не открыл раздел. Повтор запрещён.", "LOBBY_STOPPED")
            point = find_play(image)
            if not point:
                return _stop(UNKNOWN, "Кнопка «Играть» не найдена.", "LOBBY_UNKNOWN")
            if not focused(hwnd):
                sleep(0.4)
                continue
            step = MAIN_MENU_READY
            write("LOBBY_MAIN_MENU_READY", hwnd=int(hwnd), view=view, step=step)
            step = OPEN_PLAY
            write("LOBBY_OPEN_PLAY", hwnd=int(hwnd), view=view, step=step)
            seen.add("LOBBY_OPEN_PLAY")
            click(hwnd, int(point[0]), int(point[1]))
            play_clicks += 1
            write("LOBBY_PLAY_CLICK", hwnd=int(hwnd), view=view, step=step)
            sleep(0.55)
            continue
        if view == VIEW_PLAY_PAGE:
            play_page_seen = True
            step = PLAY_PAGE_READY
            if "LOBBY_PLAY_PAGE_READY" not in seen:
                write("LOBBY_PLAY_PAGE_READY", hwnd=int(hwnd), view=view, step=step)
                seen.add("LOBBY_PLAY_PAGE_READY")
            sleep(0.4)
            continue
        sleep(0.4)
    _save(save_frame, None, "timeout")
    if play_page_seen or view == VIEW_PLAY_PAGE:
        write("LOBBY_TIMEOUT", hwnd=int(hwnd), view=view, step=PLAY_PAGE_READY, reason=reason or view)
        return _result(PLAY_PAGE_READY, "Открыт раздел «Играть», лобби не подтверждено.", view, play_page_ready=True)
    write("LOBBY_TIMEOUT", hwnd=int(hwnd), view=view, step=TIMEOUT, reason=reason or view)
    return _result(TIMEOUT, "Время ожидания лобби истекло.", view)


def _label_banner(image, name: str) -> bool:
    """Confirm a search or accept banner. An 8% ink hit in the same box is not enough.

    The recorded fixtures are a light plate. A live search title is white text on a
    dark field. Colored menu art in that box is neither.
    """
    from modules.ui_nav.menu_labels import WINGMAN_BOXES, _normalized

    box = WINGMAN_BOXES.get(name)
    if box is None or image is None:
        return False
    rgb = _normalized(image).convert("RGB").crop(box)
    width, height = rgb.size
    if width < 8 or height < 8:
        return False
    data = rgb.tobytes()
    total = len(data) // 3
    if total < 1:
        return False
    lums = []
    bright_chroma = []
    dark = 0
    for red, green, blue in zip(data[0::3], data[1::3], data[2::3]):
        lum = (red * 299 + green * 587 + blue * 114) // 1000
        lums.append(lum)
        if lum >= 180:
            bright_chroma.append(max(red, green, blue) - min(red, green, blue))
        elif lum < 48:
            dark += 1
    if not bright_chroma:
        return False
    ratio = len(bright_chroma) / total
    chroma = sum(bright_chroma) / len(bright_chroma)
    if chroma > 28:
        return False
    if ratio >= 0.70 and dark / total <= 0.08:
        return True
    if dark / total < 0.40 or not (0.12 <= ratio <= 0.65):
        return False
    band = 0
    for row_index in range(height):
        row = lums[row_index * width:(row_index + 1) * width]
        if sum(value >= 180 for value in row) / width >= 0.18:
            band += 1
    return 2 <= band <= int(height * 0.55)


def _flat_frame(image) -> bool:
    try:
        low, high = image.convert("L").getextrema()
    except Exception:
        return True
    return (high - low) < 12


def _party_panel(image) -> bool:
    """True only for a party rail with member slots. GO and play_page are not enough."""
    try:
        from modules.fleet_agent.lobby_visual import (
            PARTY_ONE_VISIBLE, PARTY_TWO_VISIBLE, read_lobby_visual,
        )
        visual = read_lobby_visual(image, frame_age_sec=0.0)
    except Exception:
        return False
    return visual.state in {PARTY_ONE_VISIBLE, PARTY_TWO_VISIBLE} and visual.member_count in {1, 2}


def _save(save_frame, image, reason: str) -> None:
    if save_frame is None or image is None:
        return
    try:
        save_frame(image, reason)
    except Exception:
        return


def _result(step: str, error: str, view: str, *, play_page_ready: bool = False) -> dict:
    ready = step == LOBBY_READY
    return {
        "step": step if step in _STEPS else UNKNOWN,
        "error": "" if ready else error,
        "view": view,
        "ready": ready,
        "play_page_ready": bool(play_page_ready) or step == PLAY_PAGE_READY,
        "wingman_confirmed": False,
    }


def save_lobby_create_frame(image, reason: str) -> None:
    """Write one diagnostic PNG. No secrets, no clipboard."""
    try:
        from config.paths import get_logs_dir
        folder = get_logs_dir() / "fleet" / "lobby_create"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in reason)[:40]
        image.save(folder / f"{stamp}_{safe}.png")
    except Exception:
        return


class LobbyDesk:
    """One lobby-prepare at a time. It does not launch Steam or CS2."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done: dict[str, dict] = {}
        self._running = ""
        self._pending: dict | None = None

    def accept(self, bundle: dict, runner) -> None:
        operation_id = str(bundle.get("operation_id") or "").strip()
        login = str(bundle.get("login") or "").strip()
        if not operation_id or not login or any(ord(char) < 32 for char in operation_id + login):
            return
        with self._lock:
            remembered = self._done.get(operation_id)
            if remembered is not None:
                self._pending = dict(remembered)
                return
            if self._running:
                if self._running == operation_id:
                    return
                busy = {
                    "operation_id": operation_id,
                    "login": login,
                    "lobby_step": STOPPED,
                    "lobby_error": "На этом компьютере уже готовится лобби.",
                }
                self._done[operation_id] = busy
                self._pending = dict(busy)
                return
            self._running = operation_id

        def work() -> None:
            try:
                result = runner(login, operation_id)
                if not isinstance(result, dict):
                    raise TypeError("lobby result")
                stored = {
                    "operation_id": operation_id,
                    "login": login,
                    "lobby_step": str(result.get("lobby_step") or result.get("step") or STOPPED),
                    "lobby_error": str(result.get("lobby_error") or result.get("error") or ""),
                }
            except Exception:
                stored = {
                    "operation_id": operation_id,
                    "login": login,
                    "lobby_step": STOPPED,
                    "lobby_error": "Не удалось подготовить лобби.",
                }
            with self._lock:
                self._done[operation_id] = stored
                self._pending = dict(stored)
                if self._running == operation_id:
                    self._running = ""

        threading.Thread(target=work, daemon=True).start()

    def unsent(self) -> dict | None:
        with self._lock:
            return dict(self._pending) if self._pending else None

    def ack(self, operation_id: str) -> None:
        with self._lock:
            if self._pending and self._pending.get("operation_id") == operation_id:
                self._pending = None
