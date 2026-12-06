"""One left click that opens the CS2 friends panel. It never searches or invites.

The button events are the same Win32 flags ``click_client`` uses:
``MOUSEEVENTF_LEFTDOWN`` then ``MOUSEEVENTF_LEFTUP``. This module does not
change that function and does not click a second time.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

SETTLE_SEC = 1.0
HOLD_SEC = 0.20
AFTER_SEC = 0.8
CONFIRM_GAP_SEC = 0.25
STAGES = frozenset({
    "CURSOR_MOVED",
    "MOUSE_DOWN",
    "MOUSE_UP",
    "SIDEBAR_OPEN",
    "SIDEBAR_UNCONFIRMED",
    "SIDEBAR_FAILED",
    "SEARCH_CLICKED",
    "SEARCH_OPEN",
    "CODE_ENTERED",
    "TARGET_FOUND",
    "CARD_OPEN",
    "INVITE_CLICKED",
    "INVITE_SENT",
    "INVITE_UNCONFIRMED",
    "AIM_MEASURED",
    "HOVER_POPUP_DISMISSED",
})
# Top-right strip: the icon and the panel edge. The rest of the client stays out.
SAFE_BOX = (1100, 0, 1280, 200)
_TRUE = {"1", "true", "yes", "on"}


def sidebar_open_only_enabled() -> bool:
    """True when this process must stop after the friends panel, before any invite."""
    return os.environ.get("TEST_SIDEBAR_OPEN_ONLY", "").strip().lower() in _TRUE


def clicks_share_a_control(left: tuple[int, int], right: tuple[int, int], limit: int = 8) -> bool:
    """True when two client points sit on the same small top-bar control."""
    return abs(int(left[0]) - int(right[0])) <= limit and abs(int(left[1]) - int(right[1])) <= limit


def send_left_button(kind: str) -> None:
    """Press or release the left button at the cursor. No move, no right button."""
    if kind not in {"down", "up"}:
        raise ValueError("left button")
    import win32api
    import win32con

    flag = win32con.MOUSEEVENTF_LEFTDOWN if kind == "down" else win32con.MOUSEEVENTF_LEFTUP
    win32api.mouse_event(flag, 0, 0)


def sidebar_log_path(agent_id: str, logs_dir: Path | None = None) -> Path:
    """``get_logs_dir()/fleet/<agent>/sidebar_open.jsonl``."""
    if logs_dir is None:
        from config.paths import get_logs_dir
        logs_dir = get_logs_dir()
    safe = "".join(char if char.isalnum() or char in "-_" else "_" for char in str(agent_id or "")) or "agent"
    return Path(logs_dir) / "fleet" / safe / "sidebar_open.jsonl"


class SidebarJournal:
    """Stage times only. No window handles, account names, or friend codes."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.monotonic) -> None:
        self.path = Path(path)
        self.clock = clock
        self.t0: float | None = None

    def event(self, stage: str) -> None:
        if stage not in STAGES:
            return
        now = float(self.clock())
        if self.t0 is None:
            self.t0 = now
        row = {
            "stage": stage,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "elapsed_sec": round(now - self.t0, 3),
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            return


def save_sidebar_frame(image, folder: Path) -> None:
    """Save the top-right crop after the click. A full client frame is not written."""
    try:
        if tuple(getattr(image, "size", ())) != (1280, 720):
            return
        crop = image.crop(SAFE_BOX)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        crop.save(folder / f"{stamp}_sidebar.png")
    except Exception:
        return


def open_friends_sidebar(
    *,
    hwnd: int,
    activate: Callable[[int], None],
    focused: Callable[[int], bool],
    move: Callable[[int, int, int], None],
    mouse_down: Callable[[], None],
    mouse_up: Callable[[], None],
    capture: Callable[[], object],
    is_open: Callable[[object], bool],
    point: tuple[int, int],
    sleep: Callable[[float], None] | None = None,
    trace: Callable[[str], None] | None = None,
    save_frame: Callable[[object], None] | None = None,
    require_open: bool = True,
) -> dict:
    """Focus, hover one second, and send one left click. No second click.

    require_open is for the isolated sidebar test. The invite continues when the
    brightness sample stays closed after that click.
    """
    pause = sleep or time.sleep
    mark = trace or (lambda _stage: None)

    def failed(error: str, image=None) -> dict:
        mark("SIDEBAR_FAILED")
        return {"ok": False, "error": error, "image": image, "clicked": False}

    try:
        activate(hwnd)
    except Exception:
        return failed("Окно CS2 не удалось активировать.")
    try:
        has_focus = focused(hwnd) is True
    except Exception:
        has_focus = False
    if not has_focus:
        return failed("Окно CS2 не в фокусе.")
    try:
        move(hwnd, int(point[0]), int(point[1]))
    except Exception:
        return failed("Клик не выполнен.")
    mark("CURSOR_MOVED")
    pause(SETTLE_SEC)
    try:
        mark("MOUSE_DOWN")
        mouse_down()
    except Exception:
        mark("SIDEBAR_FAILED")
        return {"ok": False, "error": "Клик не выполнен.", "image": None, "clicked": False}
    pause(HOLD_SEC)
    try:
        mark("MOUSE_UP")
        mouse_up()
    except Exception:
        mark("SIDEBAR_FAILED")
        return {"ok": False, "error": "Клик не выполнен.", "image": None, "clicked": True}
    pause(AFTER_SEC)
    image = _grab(capture)
    if image is not None and save_frame is not None:
        try:
            save_frame(image)
        except Exception:
            pass
    if not require_open:
        if image is not None and is_open(image) is True:
            mark("SIDEBAR_OPEN")
            return {"ok": True, "error": "", "image": image, "clicked": True, "confirmed": True}
        mark("SIDEBAR_UNCONFIRMED")
        return {"ok": True, "error": "", "image": image, "clicked": True, "confirmed": False}
    if image is None or is_open(image) is not True:
        mark("SIDEBAR_FAILED")
        return {"ok": False, "error": "Панель друзей не открылась.", "image": image, "clicked": True}
    pause(CONFIRM_GAP_SEC)
    second = _grab(capture)
    if second is None or is_open(second) is not True:
        mark("SIDEBAR_FAILED")
        return {
            "ok": False,
            "error": "Панель друзей не открылась.",
            "image": second if second is not None else image,
            "clicked": True,
        }
    mark("SIDEBAR_OPEN")
    return {"ok": True, "error": "", "image": second, "clicked": True}


def _grab(capture: Callable[[], object]):
    try:
        return capture()
    except Exception:
        return None


def run_sidebar_open_once(*, agent_id: str = "pc2", logs_dir: Path | None = None) -> dict:
    """Attach to the CS2 window that is already open. Does not start Steam or CS2."""
    from modules.fleet_agent.lobby_coords import CLIENT_SIZE
    from modules.fleet_agent.lobby_invite import (
        FRIENDS_SIDEBAR_CLOSED,
        FRIENDS_SIDEBAR_OPEN,
        SIDEBAR_CLICK,
        friends_sidebar_state,
    )
    from modules.fleet_agent.processes import probe_cs2_process
    from modules.ui_nav.actions import focus_window, move_client
    from modules.ui_nav.capture import capture_client_with_black_retry
    from modules.ui_nav.coords import Point
    from modules.ui_nav.window import client_size, find_cs2_hwnd

    journal = SidebarJournal(sidebar_log_path(agent_id, logs_dir))

    def finish(step: str, error: str = "", clicked: bool = False) -> dict:
        return {"step": step, "error": error, "clicked": clicked}

    if probe_cs2_process().running is False:
        journal.event("SIDEBAR_FAILED")
        return finish("FAILED", "Процесс CS2 не найден.")
    try:
        hwnd = int(find_cs2_hwnd() or 0)
    except Exception:
        hwnd = 0
    if hwnd <= 0:
        journal.event("SIDEBAR_FAILED")
        return finish("FAILED", "Окно CS2 не найдено.")
    try:
        size = tuple(client_size(hwnd))
    except Exception:
        size = ()
    if size != CLIENT_SIZE:
        journal.event("SIDEBAR_FAILED")
        return finish("FAILED", "Клиент CS2 не 1280×720. Клики отменены.")
    try:
        image = capture_client_with_black_retry(hwnd)
    except Exception:
        image = None
    state = friends_sidebar_state(image) if image is not None else None
    if state is None:
        journal.event("SIDEBAR_FAILED")
        return finish("FAILED", "Панель друзей не разобрана. Клики отменены.")
    if state == FRIENDS_SIDEBAR_OPEN:
        journal.event("SIDEBAR_OPEN")
        return finish(FRIENDS_SIDEBAR_OPEN)

    def focused(handle: int) -> bool:
        import win32gui
        try:
            return int(win32gui.GetForegroundWindow()) == int(handle)
        except Exception:
            return False

    def move(handle: int, x: int, y: int) -> None:
        move_client(handle, Point(int(x), int(y)))

    if state != FRIENDS_SIDEBAR_CLOSED:
        journal.event("SIDEBAR_FAILED")
        return finish("FAILED", "Панель друзей не разобрана. Клики отменены.")
    opened = open_friends_sidebar(
        hwnd=hwnd,
        activate=focus_window,
        focused=focused,
        move=move,
        mouse_down=lambda: send_left_button("down"),
        mouse_up=lambda: send_left_button("up"),
        capture=lambda: capture_client_with_black_retry(hwnd),
        is_open=lambda frame: friends_sidebar_state(frame) == FRIENDS_SIDEBAR_OPEN,
        point=SIDEBAR_CLICK,
        trace=journal.event,
        save_frame=lambda frame: save_sidebar_frame(frame, journal.path.parent),
    )
    if opened["ok"]:
        return finish(FRIENDS_SIDEBAR_OPEN, clicked=True)
    return finish("FAILED", str(opened.get("error") or "Панель друзей не открылась."), clicked=bool(opened.get("clicked")))


def main(argv: list[str] | None = None) -> int:
    """One sidebar-open test. Search, the friend code, and Invite are not reached."""
    parser = argparse.ArgumentParser(description="Open the CS2 friends panel once, then stop.")
    parser.add_argument("--agent", default="pc2")
    args = parser.parse_args(argv)
    result = run_sidebar_open_once(agent_id=str(args.agent or "pc2"))
    print(f"step={result['step']}")
    if result.get("error"):
        print(f"error={result['error']}")
    return 0 if result["step"] == "FRIENDS_SIDEBAR_OPEN" else 1


if __name__ == "__main__":
    raise SystemExit(main())
