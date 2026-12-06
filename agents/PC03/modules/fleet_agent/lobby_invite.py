"""Send one CS2 lobby invite from the leader's open 1280×720 window.

Reference points come from invite_reference. They match those screenshots and
are not a live-client calibration. This module does not accept an invite, does
not press GO, and does not report a party of two.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from modules.fleet_agent.cs2_friend_code import decode_cs2_friend_code, encode_cs2_friend_code
from modules.fleet_agent.sidebar_open import CONFIRM_GAP_SEC, open_friends_sidebar
from modules.fleet_agent.lobby_coords import (
    CLIENT_SIZE,
    INFERNO,
    map_checked,
    wingman_tab_selected,
)
from modules.ui_nav.menu_labels import (
    CS2_MENU_READY,
    CS2_MENU_SHELL,
    classify_cs2_boot_frame,
    play_page,
)

WINGMAN_MAP_READY = "WINGMAN_MAP_READY"
INVITE_SEARCH_OPEN = "INVITE_SEARCH_OPEN"
TARGET_FOUND = "TARGET_FOUND"
TARGET_CARD_OPEN = "TARGET_CARD_OPEN"
INVITE_SENT = "INVITE_SENT"
INVITE_UNCONFIRMED = "INVITE_UNCONFIRMED"
FAILED = "FAILED"
LOBBY_READY = "LOBBY_READY"
FRIENDS_SIDEBAR_CLOSED = "FRIENDS_SIDEBAR_CLOSED"
FRIENDS_SIDEBAR_OPEN = "FRIENDS_SIDEBAR_OPEN"

# Closed-panel person icon, measured on invite_reference screenshots 02–05.
# (1090, 22) is the person glyph on the already open header in screenshot 01.
SIDEBAR_CLICK = (1260, 22)
SEARCH_CLICK = (1265, 22)
# After the long open click, let the panel animation finish before the plus icon.
SEARCH_SETTLE_SEC = 1.0
FIELD_CLICK = (566, 350)
ROW_ANCHOR = (576, 368)
# After the result row, let the card open before the Invite control is clicked.
INVITE_SETTLE_SEC = 1.0
# PC03: calibrated on the expanded Loran card (2026-11-07).
INVITE_CLICK = (648, 446)
_ALLOWED = frozenset({SIDEBAR_CLICK, SEARCH_CLICK, FIELD_CLICK, ROW_ANCHOR, INVITE_CLICK})
_GO_BOX = (1022, 667, 1222, 703)
_GO_CLICK = (1125, 691)

_SIDEBAR_BOX = (1200, 70, 1270, 160)
_DIALOG_BOX = (520, 300, 780, 360)
_RESULT_BOX = (520, 390, 740, 420)
_RESULT_BELOW = (520, 425, 740, 455)
# Live 1280×720 client: the card opened from the fixed row anchor.
_CARD_BOX = (561, 320, 817, 512)
# Tight calibrated PC03 sample around the Invite glyph.
_INVITE_BUTTON = (634, 434, 662, 458)
_TOAST_BOX = (1040, 0, 1270, 28)

_PREPARED = frozenset({WINGMAN_MAP_READY, LOBBY_READY})


def leader_account_confirmed(
    *,
    login: str,
    expected_steam: str,
    active_identity: str,
    active_steam: str,
    account_name: str,
    gsi_steam: str = "",
    gsi_fresh: bool = False,
) -> str:
    """Empty when the signed-in account is the selected leader. No identifiers in the text."""
    identity = str(active_identity or "").strip().lower()
    if identity not in {"steam_local", "gsi"}:
        return "Текущий аккаунт лидера не подтверждён."
    if not expected_steam or str(active_steam or "") != str(expected_steam):
        return "Текущий аккаунт лидера не подтверждён."
    if gsi_fresh and gsi_steam and str(gsi_steam) != str(expected_steam):
        return "Текущий аккаунт лидера не подтверждён."
    wanted = str(login or "").strip().lower()
    current = str(account_name or "").strip().lower()
    if not wanted or current != wanted:
        return "Текущий аккаунт лидера не подтверждён."
    return ""


def friend_code_matches(code: str, steam_id64: str) -> bool:
    """True only when the supplied code is the existing encoder's code for this SteamID64."""
    steam = str(steam_id64 or "")
    supplied = str(code or "").strip().upper()
    if not supplied or encode_cs2_friend_code(steam) != supplied:
        return False
    return decode_cs2_friend_code(supplied) == steam


def friends_sidebar_open(image) -> bool | None:
    """True when the right friends panel is open. None when the sample is unusable."""
    luma = _luma(image, _SIDEBAR_BOX)
    if luma is None:
        return None
    if luma >= 100:
        return True
    if luma <= 85:
        return False
    return None


def friends_sidebar_state(image) -> str | None:
    """Closed and open are separate. The band between them is not a click."""
    opened = friends_sidebar_open(image)
    if opened is True:
        return FRIENDS_SIDEBAR_OPEN
    if opened is False:
        return FRIENDS_SIDEBAR_CLOSED
    return None


def search_dialog_open(image) -> bool:
    """The find-by-code panel is a dark gray dialog, not a black loading frame."""
    luma = _luma(image, _DIALOG_BOX)
    return luma is not None and 35 <= luma < 70


def search_field_empty(image) -> bool:
    """The find-by-code dialog is up and no result row is showing."""
    if not search_dialog_open(image):
        return False
    row = _bright(image, _RESULT_BOX)
    below = _bright(image, _RESULT_BELOW)
    return row is not None and below is not None and row > 100 and below < 50


def single_search_result(image) -> bool:
    """Detect one result in the search dialog, independent of the invite-card glyph.

    The calibrated invite glyph box overlaps text in the *search dialog* on
    this client. Calling card_at_anchor here can therefore reject a real single
    search result before the user-card has even been opened.
    """
    if not search_dialog_open(image):
        return False
    row = _bright(image, _RESULT_BOX)
    below = _bright(image, _RESULT_BELOW)
    return row is not None and below is not None and row < 20 and below > 500


def card_at_anchor(image) -> bool:
    """The card opened by the fixed row anchor, with its Invite control in place.

    Identity is not read from the displayed name. A capture that is not
    1280×720, a missing panel, or a missing glyph is not a card.
    """
    if getattr(image, "size", None) != CLIENT_SIZE:
        return False
    panel = _luma(image, _CARD_BOX)
    if panel is None or not 28 <= panel <= 90:
        return False
    glyph = _bright(image, _INVITE_BUTTON, limit=180)
    return glyph is not None and glyph >= 40


def _card_transition(before, after) -> bool:
    """Require a substantial new overlay, not cursor motion or row highlighting.

    A bright glyph alone is insufficient: the ordinary search dialog can show
    bright lettering in the same calibrated position as the Invite glyph.
    """
    if getattr(before, "size", None) != CLIENT_SIZE or getattr(after, "size", None) != CLIENT_SIZE:
        return False
    previous = _crop(before, _CARD_BOX)
    current = _crop(after, _CARD_BOX)
    if not previous or not current or len(previous) != len(current):
        return False
    total = len(previous) // 3
    changed = 0
    # Every fourth RGB pixel is sufficient for a large overlay transition.
    for i in range(0, len(previous), 12):
        if (abs(previous[i] - current[i]) +
                abs(previous[i + 1] - current[i + 1]) +
                abs(previous[i + 2] - current[i + 2])) >= 45:
            changed += 1
    sampled = (total + 3) // 4
    return sampled > 0 and changed / sampled >= 0.18


# PC03 1280x720: the expanded profile shows a separate, colorful portrait above
# the result row. The search dialog alone has no portrait in this rectangle.
_CARD_AVATAR_BOX = (610, 282, 675, 342)


def _avatar_chroma_fraction(image) -> float | None:
    """Fraction of clearly colored pixels in the profile portrait region."""
    data = _crop(image, _CARD_AVATAR_BOX)
    if not data:
        return None
    total = len(data) // 3
    if total < 1:
        return None
    colored = 0
    for i in range(0, len(data), 3):
        red, green, blue = data[i], data[i + 1], data[i + 2]
        if max(red, green, blue) >= 100 and max(red, green, blue) - min(red, green, blue) >= 55:
            colored += 1
    return colored / total


def _expanded_card_confirmed(before, after) -> bool:
    """Require the new profile portrait AND Invite glyph; no speculative click.

    The previous gate demanded 18% RGB change in a large mostly-gray area.
    This can fail when a gray user card overlays a gray search dialog. A new,
    colorful avatar at the top of the expanded Loran card provides a second
    independent signal that is absent from the original search dialog.
    """
    if getattr(before, "size", None) != CLIENT_SIZE or getattr(after, "size", None) != CLIENT_SIZE:
        return False
    panel = _luma(after, _CARD_BOX)
    glyph = _bright(after, _INVITE_BUTTON, limit=180)
    if panel is None or not (20 <= panel <= 135) or glyph is None or glyph < 12:
        return False
    earlier = _avatar_chroma_fraction(before)
    later = _avatar_chroma_fraction(after)
    avatar_appeared = (
        earlier is not None and later is not None
        and later >= 0.13 and later - earlier >= 0.10
    )
    # Retain the original transition path for other valid card appearances.
    return avatar_appeared or (_card_transition(before, after) and card_at_anchor(after))


def _card_gate_diagnostics(before, after) -> str:
    """Non-sensitive numeric diagnostics when the gate fails; no Steam identity."""
    if after is None:
        return "frame=missing"
    b = _avatar_chroma_fraction(before)
    a = _avatar_chroma_fraction(after)
    panel = _luma(after, _CARD_BOX)
    glyph = _bright(after, _INVITE_BUTTON, limit=180)
    def number(value):
        return "?" if value is None else f"{value:.3f}"
    return (
        f"avatar_before={number(b)}, avatar_after={number(a)}, "
        f"panel={number(panel)}, glyph={glyph if glyph is not None else '?'}, "
        f"old_transition={_card_transition(before, after)}"
    )


# Actual PC03 CS2 invite notification uses a blue strip below the lobby-chat
# banner. The older green-ratio test mistakenly accepted *both* cyan strips and
# the unrelated green "Lobby created" notification as INVITE_SENT.
_INVITE_NOTICE_BOX = (1040, 14, 1230, 28)


def _blue_invite_ratio(image) -> float | None:
    data = _crop(image, _INVITE_NOTICE_BOX)
    if not data:
        return None
    total = len(data) // 3
    if total == 0:
        return None
    hits = 0
    for idx in range(0, len(data), 3):
        red, green, blue = data[idx], data[idx + 1], data[idx + 2]
        if blue >= 100 and blue > green + 15 and blue > red + 35:
            hits += 1
    return hits / total


def invite_toast_visible(image) -> bool:
    """PC03: blue invitation banner, NOT the unrelated green lobby-chat banner."""
    ratio = _blue_invite_ratio(image)
    return ratio is not None and ratio >= 0.52


def send_lobby_invite(
    *,
    friend_code: str,
    follower_steam_id64: str,
    leader_ok: bool,
    process_alive: Callable[[], bool],
    find_hwnd: Callable[[], int],
    client_size: Callable[[int], tuple[int, int]],
    activate: Callable[[int], None],
    focused: Callable[[int], bool],
    capture: Callable[[int], object],
    click: Callable[[int, int, int], None],
    move: Callable[[int, int, int], None] | None = None,
    mouse_down: Callable[[], None] | None = None,
    mouse_up: Callable[[], None] | None = None,
    trace: Callable[[str], None] | None = None,
    save_frame: Callable[[object], None] | None = None,
    sidebar_only: bool = False,
    select_all: Callable[[int], None],
    paste: Callable[[int, str], None],
    prepare: Callable[[], dict] | None = None,
    maps_ready: Callable[[object], bool | None] | None = None,
    menu_ok: Callable[[object], bool] | None = None,
    cancelled: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    attempts: int = 8,
    read_cursor: Callable[[int], tuple[int, int]] | None = None,
    cursor_log: Path | None = None,
) -> dict:
    """Open the code search, paste the supplied code, and click Invite once.

    After the single result, the row is clicked and the window is checked again.
    The card picture is not a gate. INVITE_SENT requires the corner confirmation.
    A click without that confirmation is INVITE_UNCONFIRMED and is not repeated.
    """
    clicks: list[tuple[int, int]] = []
    sent = {"clicked": False}
    cursor_check = {"checked": False, "actual": None, "match": None}
    read_maps = maps_ready or _maps_ready
    read_menu = menu_ok or _menu_ok
    mark = trace or (lambda _stage: None)

    def finish(step: str, error: str = "") -> dict:
        confirmed = step == INVITE_SENT
        body = {
            "invite_step": step,
            "invite_error": "" if confirmed else error,
            "clicks": tuple(clicks),
            "invite_clicked": sent["clicked"],
        }
        if cursor_check["checked"]:
            body["cursor_client_position"] = cursor_check["actual"]
            body["cursor_match"] = cursor_check["match"]
        return body

    def stopped() -> bool:
        return cancelled is not None and cancelled()

    if stopped():
        return finish(FAILED, "Отправка приглашения остановлена.")
    if not leader_ok:
        return finish(FAILED, "Текущий аккаунт лидера не подтверждён.")
    if not friend_code_matches(friend_code, follower_steam_id64):
        return finish(FAILED, "Код друга не совпадает с выбранным напарником.")

    hwnd = {"value": 0}

    def ready() -> str:
        if stopped():
            return "Отправка приглашения остановлена."
        try:
            alive = process_alive()
        except Exception:
            return "Процесс CS2 не найден."
        if alive is False:
            return "Процесс CS2 не найден."
        try:
            handle = int(find_hwnd() or 0)
        except Exception:
            return "Окно CS2 не найдено."
        if handle <= 0:
            return "Окно CS2 не найдено."
        try:
            size = client_size(handle)
        except Exception:
            return "Размер окна CS2 не получен."
        if tuple(size) != CLIENT_SIZE:
            return "Клиент CS2 не 1280×720. Клики отменены."
        try:
            activate(handle)
        except Exception:
            return "Окно CS2 не удалось активировать."
        try:
            has_focus = focused(handle) is True
        except Exception:
            has_focus = False
        if not has_focus:
            return "Окно CS2 не в фокусе."
        hwnd["value"] = handle
        return ""

    def shot():
        problem = ready()
        if problem:
            return None, problem
        try:
            image = capture(hwnd["value"])
        except Exception:
            return None, "Кадр CS2 не получен."
        size = getattr(image, "size", None)
        if size != CLIENT_SIZE:
            return None, "Кадр CS2 не 1280×720."
        return image, ""

    def press(point: tuple[int, int]) -> str:
        if point == SIDEBAR_CLICK or point not in _ALLOWED or _blocked(point):
            return "Клик вне сценария приглашения отменён."
        problem = ready()
        if problem:
            return problem
        try:
            click(hwnd["value"], point[0], point[1])
        except Exception:
            return "Клик не выполнен."
        clicks.append(point)
        if point == INVITE_CLICK:
            _remember_cursor(hwnd["value"], point, read_cursor, cursor_log, cursor_check)
        return ""

    def open_sidebar(*, require_open: bool) -> dict:
        if move is None or mouse_down is None or mouse_up is None:
            return {"ok": False, "error": "Клик не выполнен.", "clicked": False, "image": None}

        def grab():
            image, problem = shot()
            grab.problem = problem
            return None if problem else image

        grab.problem = ""
        opened = open_friends_sidebar(
            hwnd=hwnd["value"],
            activate=activate,
            focused=focused,
            move=move,
            mouse_down=mouse_down,
            mouse_up=mouse_up,
            capture=grab,
            is_open=lambda frame: friends_sidebar_state(frame) == FRIENDS_SIDEBAR_OPEN,
            point=SIDEBAR_CLICK,
            sleep=sleep,
            trace=trace,
            save_frame=save_frame,
            require_open=require_open,
        )
        if grab.problem and not opened["ok"]:
            opened["error"] = grab.problem
        return opened

    def sidebar_result(opened: dict) -> dict | None:
        if opened.get("clicked"):
            clicks.append(SIDEBAR_CLICK)
        if not opened.get("ok"):
            return finish(FAILED, str(opened.get("error") or "Клик не выполнен."))
        return None

    problem = ready()
    if problem:
        return finish(FAILED, problem)
    image, problem = shot()
    if problem:
        return finish(FAILED, problem)
    if sidebar_only:
        state = friends_sidebar_state(image)
        if state is None:
            return finish(FAILED, "Панель друзей не разобрана. Клики отменены.")
        if state == FRIENDS_SIDEBAR_CLOSED:
            failed = sidebar_result(open_sidebar(require_open=True))
            if failed is not None:
                return failed
        else:
            sleep(CONFIRM_GAP_SEC)
            image, problem = shot()
            if problem:
                return finish(FAILED, problem)
            if friends_sidebar_state(image) != FRIENDS_SIDEBAR_OPEN:
                return finish(FAILED, "Панель друзей не открылась.")
        return finish(FRIENDS_SIDEBAR_OPEN)
    dialog = search_dialog_open(image)
    if not dialog:
        if read_menu(image) is not True:
            return finish(FAILED, "Экран CS2 не разобран. Клики отменены.")
        try:
            prepared = read_maps(image) is True
        except Exception:
            prepared = False
        if not prepared:
            if prepare is None:
                return finish(FAILED, "Wingman и Inferno не подтверждены.")
            try:
                report = prepare()
            except Exception:
                return finish(FAILED, "Не удалось подготовить лобби.")
            if not isinstance(report, dict) or str(report.get("step") or "") not in _PREPARED:
                text = str((report or {}).get("error") or "") if isinstance(report, dict) else ""
                return finish(FAILED, text or "Не удалось подготовить лобби.")
            image, problem = shot()
            if problem:
                return finish(FAILED, problem)
            dialog = search_dialog_open(image)

    if not dialog:
        state = friends_sidebar_state(image)
        if state is None:
            return finish(FAILED, "Панель друзей не разобрана. Клики отменены.")
        if state == FRIENDS_SIDEBAR_CLOSED:
            failed = sidebar_result(open_sidebar(require_open=False))
            if failed is not None:
                return failed
        sleep(SEARCH_SETTLE_SEC)
        problem = press(SEARCH_CLICK)
        if problem:
            return finish(FAILED, problem)
        mark("SEARCH_CLICKED")
        image, problem = _until(shot, search_dialog_open, attempts, sleep, lambda _frame: "")
        if problem:
            return finish(FAILED, problem)
        if not search_dialog_open(image):
            return finish(FAILED, "Окно поиска по коду друга не открылось.")
    if not search_dialog_open(image):
        return finish(FAILED, "Окно поиска по коду друга не открылось.")
    mark("SEARCH_OPEN")

    if not search_field_empty(image):
        return finish(FAILED, "В окне поиска уже есть результат.")
    problem = press(FIELD_CLICK)
    if problem:
        return finish(FAILED, problem)
    try:
        select_all(hwnd["value"])
        paste(hwnd["value"], friend_code)
    except Exception:
        return finish(FAILED, "Код друга не введён.")
    mark("CODE_ENTERED")

    def result_ready(frame) -> bool:
        return single_search_result(frame) is True

    def result_bad(frame) -> str:
        # Steam updates the result asynchronously after the code is pasted.
        # An intermediate frame is not evidence of multiple matches.
        if not search_dialog_open(frame):
            return "Окно поиска закрылось."
        return ""

    image, problem = _until(shot, result_ready, max(attempts, 20), sleep, result_bad)
    if problem:
        return finish(FAILED, problem)
    if not single_search_result(image):
        return finish(FAILED, "Единственный результат поиска не подтверждён.")
    mark("TARGET_FOUND")
    result_frame = image
    problem = press(ROW_ANCHOR)
    if problem:
        return finish(FAILED, problem)
    sleep(INVITE_SETTLE_SEC)

    def card_ready(frame) -> bool:
        return _expanded_card_confirmed(result_frame, frame)

    image, problem = _until(shot, card_ready, max(attempts, 12), sleep, lambda frame: "")
    if problem:
        return finish(FAILED, problem)
    if not card_ready(image):
        mark("TARGET_CARD_UNCONFIRMED")
        if save_frame is not None and image is not None:
            try:
                save_frame(image)
            except Exception:
                pass
        return finish(FAILED, "Карточка игрока не подтверждена; клик не выполнялся. " +
                      _card_gate_diagnostics(result_frame, image))
    # Require one more live image confirming the same expanded profile. This
    # prevents a transient animation or single inaccurate frame from clicking.
    stable_image, problem = shot()
    if problem:
        return finish(FAILED, problem)
    if not card_ready(stable_image):
        mark("TARGET_CARD_UNCONFIRMED")
        return finish(FAILED, "Карточка нестабильна; клик не выполнялся. " +
                      _card_gate_diagnostics(result_frame, stable_image))
    image = stable_image
    mark("TARGET_CARD_OPEN")

    # A pre-existing *blue invite* banner may be a previous operation. Never
    # count it as confirmation of this invite or click again while it is visible.
    previous_invite = invite_toast_visible(image)
    if previous_invite:
        mark("INVITE_ALREADY_VISIBLE")
        return finish(INVITE_UNCONFIRMED,
                      "До нового клика уже отображается синее уведомление о приглашении. "
                      "Проверь получение на PC04; повторный клик запрещён.")
    problem = press(INVITE_CLICK)
    if problem:
        return finish(FAILED, problem)
    sent["clicked"] = True
    mark("INVITE_CLICKED")

    image, problem = _until(shot, invite_toast_visible, max(attempts, 16), sleep,
                            lambda frame: "")
    if problem or not invite_toast_visible(image):
        mark("INVITE_UNCONFIRMED")
        return finish(INVITE_UNCONFIRMED,
                      problem or "После клика не появилось новое синее уведомление о приглашении.")
    mark("INVITE_SENT")
    return finish(INVITE_SENT)


def read_client_cursor(hwnd: int) -> tuple[int, int]:
    """Cursor position in the CS2 client after the click. No window handle is stored."""
    import win32gui
    origin = win32gui.ScreenToClient(int(hwnd), win32gui.GetCursorPos())
    return (int(origin[0]), int(origin[1]))


def _remember_cursor(hwnd, point, read_cursor, cursor_log, cursor_check) -> None:
    actual = None
    if read_cursor is not None:
        try:
            raw = read_cursor(int(hwnd))
            if raw is not None and len(raw) == 2:
                actual = (int(raw[0]), int(raw[1]))
        except Exception:
            actual = None
    cursor_check["checked"] = True
    cursor_check["actual"] = actual
    cursor_check["match"] = actual == point
    if cursor_log is None:
        return
    row = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "client_point": [int(point[0]), int(point[1])],
        "cursor_client_position": list(actual) if actual is not None else None,
        "match": actual == point,
    }
    try:
        path = Path(cursor_log)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        return


def _maps_ready(image) -> bool:
    return wingman_tab_selected(image) is True and map_checked(image, INFERNO) is True


def _menu_ok(image) -> bool:
    kind = classify_cs2_boot_frame(image)
    if kind in {CS2_MENU_READY, CS2_MENU_SHELL}:
        return True
    try:
        if play_page(image):
            return True
    except Exception:
        return False
    return wingman_tab_selected(image) is True


def _until(shot, ready, attempts: int, sleep, problem_of):
    seen = None
    last = "Кадр CS2 не получен."
    for _ in range(max(1, attempts)):
        seen, last = shot()
        if last:
            return seen, last
        try:
            done = ready(seen) is True
        except Exception:
            return seen, "Экран CS2 не разобран. Клики отменены."
        if done:
            return seen, ""
        try:
            reason = problem_of(seen)
        except Exception:
            return seen, "Экран CS2 не разобран. Клики отменены."
        if reason:
            return seen, reason
        sleep(0.25)
    return seen, ""


def _blocked(point: tuple[int, int]) -> bool:
    if point == _GO_CLICK:
        return True
    left, top, right, bottom = _GO_BOX
    return left <= point[0] <= right and top <= point[1] <= bottom


def _crop(image, box: tuple[int, int, int, int]):
    if image is None:
        return None
    try:
        width, height = image.size
    except Exception:
        return None
    left, top, right, bottom = box
    if left < 0 or top < 0 or right > width or bottom > height or right <= left or bottom <= top:
        return None
    try:
        return image.convert("RGB").crop(box).tobytes()
    except Exception:
        return None


def _luma(image, box: tuple[int, int, int, int]) -> float | None:
    data = _crop(image, box)
    if not data:
        return None
    total = len(data) // 3
    if total < 1:
        return None
    return sum(data) / (total * 3)


def _bright(image, box: tuple[int, int, int, int], limit: int = 180) -> int | None:
    data = _crop(image, box)
    if not data:
        return None
    hits = 0
    for index in range(0, len(data), 3):
        if min(data[index:index + 3]) >= limit:
            hits += 1
    return hits


class InviteDesk:
    """One invite at a time. A finished operation does not block the next one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done: dict[str, dict] = {}
        self._running = ""
        self._pending: dict | None = None

    def accept(self, bundle: dict, runner) -> None:
        operation_id = str(bundle.get("operation_id") or "").strip()
        leader = str(bundle.get("leader_login") or "").strip()
        follower = str(bundle.get("follower_login") or "").strip()
        if not operation_id or not leader or not follower:
            return
        if any(ord(char) < 32 for char in operation_id + leader + follower):
            return
        with self._lock:
            remembered = self._done.get(operation_id)
            if remembered is not None:
                self._pending = dict(remembered)
                return
            if self._running:
                if self._running == operation_id:
                    return
                busy = _desk_result(
                    operation_id, leader, follower, FAILED, "На этом компьютере уже отправляется приглашение.",
                )
                self._done[operation_id] = busy
                self._pending = dict(busy)
                return
            self._running = operation_id

        def work() -> None:
            try:
                result = runner(bundle)
                if not isinstance(result, dict):
                    raise TypeError("invite result")
                stored = _desk_result(
                    operation_id, leader, follower,
                    str(result.get("invite_step") or FAILED),
                    str(result.get("invite_error") or ""),
                )
            except Exception:
                stored = _desk_result(operation_id, leader, follower, FAILED, "Не удалось отправить приглашение.")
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


def _desk_result(operation_id: str, leader: str, follower: str, step: str, error: str) -> dict:
    named = step if step in {
        WINGMAN_MAP_READY, INVITE_SEARCH_OPEN, TARGET_FOUND, TARGET_CARD_OPEN,
        INVITE_SENT, INVITE_UNCONFIRMED, FAILED,
    } else FAILED
    return {
        "operation_id": operation_id,
        "leader_login": leader,
        "follower_login": follower,
        "invite_step": named,
        "invite_error": "" if named == INVITE_SENT else error,
    }


def _green_ratio(image, box: tuple[int, int, int, int]) -> float | None:
    data = _crop(image, box)
    if not data:
        return None
    total = len(data) // 3
    if total < 1:
        return None
    hits = 0
    for index in range(0, len(data), 3):
        red, green, blue = data[index], data[index + 1], data[index + 2]
        if green > red + 12 and green > 50:
            hits += 1
    return hits / total
