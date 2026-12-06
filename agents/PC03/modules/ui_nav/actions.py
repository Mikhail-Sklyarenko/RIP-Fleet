"""Клики и клавиши в окне CS2 (Windows SendInput / win32api)."""

from __future__ import annotations

import logging
import sys
import time

from modules.ui_nav.coords import Point
from modules.ui_nav.errors import UiNavError, UiNavPlatformError
from modules.ui_nav.window import is_valid_hwnd

_log = logging.getLogger(__name__)
_attach_thread_input_warned = False


def _require_live_hwnd(hwnd: int) -> None:
    if not is_valid_hwnd(hwnd):
        raise UiNavError(f"window closed or invalid (hwnd={hwnd})")


def _win32_ui_call(hwnd: int, action: str, fn) -> None:
    _require_live_hwnd(hwnd)
    try:
        fn()
    except UiNavError:
        raise
    except Exception as exc:
        raise UiNavError(f"{action} failed: {exc}") from exc


def focus_window(hwnd: int) -> None:
    if sys.platform != "win32":
        raise UiNavPlatformError("focus_window is Windows-only")
    import win32api
    import win32con
    import win32gui
    import win32process

    def _do() -> None:
        global _attach_thread_input_warned
        if not is_valid_hwnd(hwnd):
            raise UiNavError(f"window closed or invalid (hwnd={hwnd})")
        foreground = win32gui.GetForegroundWindow()
        if foreground == hwnd:
            return
        foreground_thread = win32process.GetWindowThreadProcessId(foreground)[0]
        target_thread = win32process.GetWindowThreadProcessId(hwnd)[0]
        attached = False
        attach_fn = getattr(win32process, "AttachThreadInput", None)
        if (
            attach_fn is not None
            and foreground_thread
            and foreground_thread != target_thread
        ):
            try:
                attach_fn(foreground_thread, target_thread, True)
                attached = True
            except Exception as exc:
                # ERROR_ACCESS_DENIED (5) when foreground is elevated/other desktop.
                if getattr(exc, "winerror", None) != 5:
                    raise
                if not _attach_thread_input_warned:
                    _log.warning(
                        "focus_window: AttachThreadInput denied (winerror 5), "
                        "using fallback"
                    )
                    _attach_thread_input_warned = True
        elif (
            attach_fn is None
            and foreground_thread
            and foreground_thread != target_thread
        ):
            if not _attach_thread_input_warned:
                _log.warning(
                    "focus_window: AttachThreadInput unavailable, using fallback"
                )
                _attach_thread_input_warned = True
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached and attach_fn is not None:
                attach_fn(foreground_thread, target_thread, False)
        time.sleep(0.15)

    _win32_ui_call(hwnd, "focus_window", _do)


def move_client(hwnd: int, point: Point) -> None:
    """Move the pointer to a client point. Does not press a button."""
    if sys.platform != "win32":
        raise UiNavPlatformError("move is Windows-only")
    import win32api
    import win32gui

    def _do() -> None:
        sx, sy = win32gui.ClientToScreen(hwnd, (int(point.x), int(point.y)))
        win32api.SetCursorPos((sx, sy))

    _win32_ui_call(hwnd, "move_client", _do)


def click_client(hwnd: int, point: Point, *, hold_sec: float = 0.0) -> None:
    """Left click at a client point. hold_sec 0 keeps the existing instant release."""
    if sys.platform != "win32":
        raise UiNavPlatformError("click is Windows-only")
    import win32api
    import win32con
    import win32gui

    def _do() -> None:
        focus_window(hwnd)
        sx, sy = win32gui.ClientToScreen(hwnd, (point.x, point.y))
        win32api.SetCursorPos((sx, sy))
        time.sleep(0.05)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
        if hold_sec > 0:
            time.sleep(hold_sec)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)
        time.sleep(0.1)

    _win32_ui_call(hwnd, "click_client", _do)


def hover_client(hwnd: int, point: Point) -> None:
    """Move the pointer onto a client point. Does not press a button."""
    if sys.platform != "win32":
        raise UiNavPlatformError("hover is Windows-only")
    import win32api
    import win32gui

    def _do() -> None:
        focus_window(hwnd)
        sx, sy = win32gui.ClientToScreen(hwnd, (int(point.x), int(point.y)))
        win32api.SetCursorPos((sx, sy))

    _win32_ui_call(hwnd, "hover_client", _do)


def click_at_cursor(hwnd: int) -> None:
    """Press the left button where the pointer already is. Does not move it."""
    if sys.platform != "win32":
        raise UiNavPlatformError("click at cursor is Windows-only")
    import win32api
    import win32con
    import win32gui

    from modules.ui_nav.window import client_size

    def _do() -> None:
        if int(win32gui.GetForegroundWindow()) != int(hwnd):
            raise UiNavError("CS2 is not the foreground window")
        if client_size(hwnd) != (1280, 720):
            raise UiNavError("CS2 client is not 1280x720")
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0)

    _win32_ui_call(hwnd, "click_at_cursor", _do)


def select_all(hwnd: int) -> None:
    """Ctrl+A в активном окне (очистка поля перед paste)."""
    if sys.platform != "win32":
        raise UiNavPlatformError("select_all is Windows-only")
    import win32api
    import win32con

    def _do() -> None:
        focus_window(hwnd)
        VK_CONTROL = 0x11
        VK_A = 0x41
        win32api.keybd_event(VK_CONTROL, 0, 0, 0)
        win32api.keybd_event(VK_A, 0, 0, 0)
        win32api.keybd_event(VK_A, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32api.keybd_event(VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.05)

    _win32_ui_call(hwnd, "select_all", _do)


def paste_text(hwnd: int, text: str) -> None:
    """Вставка через буфер обмена + Ctrl+V (без логирования text)."""
    if sys.platform != "win32":
        raise UiNavPlatformError("paste_text is Windows-only")
    import win32api
    import win32clipboard
    import win32con

    def _do() -> None:
        focus_window(hwnd)
        old_clip: str | None = None
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    old_clip = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            except Exception:
                old_clip = None
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()

        VK_CONTROL = 0x11
        VK_V = 0x56
        win32api.keybd_event(VK_CONTROL, 0, 0, 0)
        win32api.keybd_event(VK_V, 0, 0, 0)
        win32api.keybd_event(VK_V, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32api.keybd_event(VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.12)

        if old_clip is not None:
            try:
                win32clipboard.OpenClipboard()
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, old_clip)
            finally:
                win32clipboard.CloseClipboard()

    _win32_ui_call(hwnd, "paste_text", _do)


def press_return(hwnd: int) -> None:
    """Enter — отправка формы (Steam Sign in / Guard submit)."""
    if sys.platform != "win32":
        raise UiNavPlatformError("press_return is Windows-only")
    import win32api
    import win32con

    def _do() -> None:
        focus_window(hwnd)
        VK_RETURN = 0x0D
        win32api.keybd_event(VK_RETURN, 0, 0, 0)
        win32api.keybd_event(VK_RETURN, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.15)

    _win32_ui_call(hwnd, "press_return", _do)


def press_escape(hwnd: int) -> None:
    """Escape — dismiss modal dialogs (Steam promo)."""
    if sys.platform != "win32":
        raise UiNavPlatformError("press_escape is Windows-only")
    import win32api
    import win32con

    def _do() -> None:
        focus_window(hwnd)
        VK_ESCAPE = 0x1B
        win32api.keybd_event(VK_ESCAPE, 0, 0, 0)
        win32api.keybd_event(VK_ESCAPE, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.15)

    _win32_ui_call(hwnd, "press_escape", _do)


def close_window(hwnd: int) -> None:
    """WM_CLOSE — close top-level window without killing process."""
    if sys.platform != "win32":
        raise UiNavPlatformError("close_window is Windows-only")
    import win32con
    import win32gui

    def _do() -> None:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        time.sleep(0.2)

    _win32_ui_call(hwnd, "close_window", _do)


def press_function_key(hwnd: int, key: str) -> None:
    """Function keys for CS2 binds (e.g. f5 → buy_rifle_dm)."""
    if sys.platform != "win32":
        raise UiNavPlatformError("press_function_key is Windows-only")
    import win32api
    import win32con

    vk_by_key = {
        "f1": 0x70,
        "f2": 0x71,
        "f3": 0x72,
        "f4": 0x73,
        "f5": 0x74,
        "f6": 0x75,
        "f7": 0x76,
        "f8": 0x77,
        "f9": 0x78,
        "f10": 0x79,
        "f11": 0x7A,
        "f12": 0x7B,
    }
    vk = vk_by_key.get(key.lower().strip())
    if vk is None:
        raise UiNavError(f"unsupported function key: {key}")

    def _do() -> None:
        focus_window(hwnd)
        win32api.keybd_event(vk, 0, 0, 0)
        win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.12)

    _win32_ui_call(hwnd, f"press_{key.lower()}", _do)


def press_key(hwnd: int, key: str) -> None:
    """key: single char e.g. 'j' for disconnect bind."""
    if sys.platform != "win32":
        raise UiNavPlatformError("press_key is Windows-only")
    import win32api
    import win32con
    import win32gui

    focus_window(hwnd)
    vk = win32api.VkKeyScan(key)
    if vk == -1:
        return
    vk_code = vk & 0xFF
    win32api.keybd_event(vk_code, 0, 0, 0)
    win32api.keybd_event(vk_code, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.1)


_RELEASE_VKS = (
    *(ord(c) for c in "WASDEQRFGBCXZ12345"), 0x09, 0x10, 0x11, 0x12, 0x1B, 0x20,
    0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,
)


def release_all_inputs() -> None:
    """Unconditional key-up/button-up for every bind the bot may hold (fleet safe stop).

    Key-up events for keys that are not down are harmless in any window, so this
    does not depend on focus and never raises.
    """
    if sys.platform != "win32":
        return
    try:
        import win32api
        import win32con
    except ImportError:
        return
    for vk in _RELEASE_VKS:
        try:
            win32api.keybd_event(vk, win32api.MapVirtualKey(vk, 0), win32con.KEYEVENTF_KEYUP, 0)
        except Exception:
            _log.exception("release_all_inputs: key %s", vk)
    for flag in (win32con.MOUSEEVENTF_LEFTUP, win32con.MOUSEEVENTF_RIGHTUP, win32con.MOUSEEVENTF_MIDDLEUP):
        try:
            win32api.mouse_event(flag, 0, 0, 0, 0)
        except Exception:
            _log.exception("release_all_inputs: mouse %s", flag)


def release_combat_inputs() -> None:
    """Clear held bot inputs after child termination. Never depends on CS2 focus."""
    release_all_inputs()
