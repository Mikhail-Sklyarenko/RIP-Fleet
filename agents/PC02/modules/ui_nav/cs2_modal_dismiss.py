"""Dismiss CS2 Panorama overlays (news, tournament promos) via Escape."""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from typing import Callable

from modules.ui_nav.errors import UiNavError, UiNavPlatformError
from modules.ui_nav.window import is_valid_hwnd

_DEFAULT_BURSTS = 3
_DEFAULT_INTERVAL_SEC = 0.3
_BOOT_EVENTS = frozenset({
    "CS2_LAUNCH_SENT",
    "CS2_PROCESS_FOUND",
    "CS2_WINDOW_FOUND",
    "CS2_LOADING",
    "CS2_MENU_SHELL_FOUND",
    "CS2_MODAL_DISMISS",
    "CS2_ESC_SENT",
    "CS2_MENU_CONFIRMED",
    "CS2_PROCESS_EXITED",
    "CS2_MENU_TIMEOUT",
})


def log_cs2_boot(event: str, **fields) -> None:
    """Append one boot event. Never write secrets."""
    if event not in _BOOT_EVENTS:
        return
    try:
        from config.paths import get_logs_dir
        path = get_logs_dir() / "fleet" / "cs2_boot.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "event": event,
        }
        for key in ("hwnd", "view", "sent", "reason", "focused"):
            if key in fields:
                record[key] = fields[key]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=True) + "\n")
    except OSError:
        return


def _cs2_is_foreground(hwnd: int) -> bool:
    import win32gui
    from modules.ui_nav.actions import focus_window

    try:
        focus_window(hwnd)
    except Exception:
        return False
    try:
        return int(win32gui.GetForegroundWindow()) == int(hwnd)
    except Exception:
        return False


def dismiss_cs2_modals(
    hwnd: int,
    *,
    bursts: int = _DEFAULT_BURSTS,
    interval_sec: float = _DEFAULT_INTERVAL_SEC,
    on_progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    """
    Press Escape in CS2 to close blocking main-menu overlays.

    Stops early when ``should_stop`` reports the main menu. Returns the number
    of Esc bursts sent (0 if hwnd invalid or the menu was already ready).
    """
    if sys.platform != "win32":
        raise UiNavPlatformError("dismiss_cs2_modals is Windows-only")
    if not is_valid_hwnd(hwnd):
        return 0

    from modules.ui_nav.actions import press_escape

    def _ready() -> bool:
        if should_stop is None:
            return False
        try:
            return bool(should_stop())
        except Exception:
            return False

    if _ready():
        return 0

    count = max(1, bursts)
    sent = 0
    for i in range(count):
        if not _cs2_is_foreground(hwnd):
            if on_progress:
                on_progress("cs2 modal dismiss: skipped, CS2 not focused")
            break
        try:
            press_escape(hwnd)
            sent += 1
        except UiNavError as exc:
            if on_progress:
                on_progress(f"cs2 modal dismiss: esc failed ({exc})")
            break
        if _ready():
            break
        if i + 1 < count:
            time.sleep(max(0.1, interval_sec))
    if sent and on_progress:
        on_progress(f"cs2 modal dismiss: sent Esc x{sent}")
    return sent


def prepare_cs2_main_menu(
    hwnd: int,
    *,
    menu_ready: Callable[[], bool],
    bursts: int = 5,
    interval_sec: float = 0.45,
    on_progress: Callable[[str], None] | None = None,
) -> bool:
    """Limited Esc until the CS2 main menu is visible. Does not start CS2."""
    try:
        if menu_ready():
            return True
    except Exception:
        pass
    dismiss_cs2_modals(
        hwnd,
        bursts=bursts,
        interval_sec=interval_sec,
        on_progress=on_progress,
        should_stop=menu_ready,
    )
    try:
        return bool(menu_ready())
    except Exception:
        return False


def wait_cs2_after_launch(
    hwnd: int,
    *,
    timeout_sec: float,
    capture: Callable[[int], object],
    classify: Callable[[object], str],
    process_alive: Callable[[], bool],
    dismiss: Callable[..., int] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Callable[..., None] | None = None,
    bursts: int = 5,
    interval_sec: float = 0.45,
) -> str:
    """Wait out CS2 loading, then dismiss a menu overlay. Esc is not sent while loading."""
    from modules.ui_nav.menu_labels import CS2_LOADING, CS2_MENU_READY, CS2_MENU_SHELL, CS2_UNKNOWN

    write = log or log_cs2_boot
    send = dismiss or dismiss_cs2_modals
    deadline = clock() + max(1.0, timeout_sec)
    last_view = ""
    dismissed = False
    write("CS2_WINDOW_FOUND", hwnd=int(hwnd))
    while clock() < deadline:
        if not process_alive():
            write("CS2_PROCESS_EXITED", hwnd=int(hwnd))
            return "exited"
        try:
            image = capture(hwnd)
        except Exception:
            sleep(0.4)
            continue
        view = classify(image)
        if view != last_view:
            if view == CS2_LOADING:
                write("CS2_LOADING", hwnd=int(hwnd), view=view)
            elif view == CS2_MENU_SHELL:
                write("CS2_MENU_SHELL_FOUND", hwnd=int(hwnd), view=view)
            elif view == CS2_MENU_READY:
                write("CS2_MENU_CONFIRMED", hwnd=int(hwnd), view=view)
            last_view = view
        if view == CS2_MENU_READY:
            return "ready"
        if view == CS2_LOADING:
            sleep(0.4)
            continue
        if view == CS2_MENU_SHELL and not dismissed:
            write("CS2_MODAL_DISMISS", hwnd=int(hwnd), view=view)
            sent = send(
                hwnd,
                bursts=bursts,
                interval_sec=interval_sec,
                should_stop=lambda: classify(capture(hwnd)) == CS2_MENU_READY,
            )
            if sent:
                write("CS2_ESC_SENT", hwnd=int(hwnd), sent=int(sent))
                dismissed = True
            try:
                if classify(capture(hwnd)) == CS2_MENU_READY:
                    write("CS2_MENU_CONFIRMED", hwnd=int(hwnd), view=CS2_MENU_READY)
                    return "ready"
            except Exception:
                pass
            sleep(0.4)
            continue
        if view == CS2_UNKNOWN:
            sleep(0.4)
            continue
        sleep(0.4)
    write("CS2_MENU_TIMEOUT", hwnd=int(hwnd), view=last_view or CS2_UNKNOWN)
    return "loading"
