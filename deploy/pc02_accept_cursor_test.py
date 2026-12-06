"""One real cursor click inside a local 1280x720 match-confirm window.

Uses the same client-to-screen call as click_client: ClientToScreen, then
SetCursorPos. Does not import R.I.P.-Panel and does not send input to CS2.
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

CLIENT_W = 1280
CLIENT_H = 720
BUTTON = (572, 271, 705, 326)
CLICK = ((BUTTON[0] + BUTTON[2] - 1) // 2, (BUTTON[1] + BUTTON[3] - 1) // 2)
TITLE = "R.I.P. match confirm test"

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
LRESULT = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wintypes.HANDLE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.mouse_event.argtypes = [
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t,
]
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WS_OVERLAPPED = 0x00000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_VISIBLE = 0x10000000
SW_SHOW = 5
PM_REMOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", wintypes.BYTE * 32),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


def _enable_dpi() -> None:
    user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    if not user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
        user32.SetProcessDPIAware()


def _title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _cs2_hwnds() -> list[int]:
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        title = _title(hwnd).lower()
        if "counter-strike" in title:
            found.append(int(hwnd))
        return True

    user32.EnumWindows(visit, 0)
    return found


def _inside(rect: tuple[int, int, int, int], x: int, y: int) -> bool:
    left, top, right, bottom = rect
    return left <= x < right and top <= y < bottom


def _client_to_screen(hwnd: int, x: int, y: int) -> tuple[int, int]:
    point = wintypes.POINT(int(x), int(y))
    if not user32.ClientToScreen(hwnd, ctypes.byref(point)):
        raise OSError("ClientToScreen failed")
    return int(point.x), int(point.y)


def _screen_to_client(hwnd: int, x: int, y: int) -> tuple[int, int]:
    point = wintypes.POINT(int(x), int(y))
    if not user32.ScreenToClient(hwnd, ctypes.byref(point)):
        raise OSError("ScreenToClient failed")
    return int(point.x), int(point.y)


def _cursor() -> tuple[int, int]:
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise OSError("GetCursorPos failed")
    return int(point.x), int(point.y)


def _scale_percent(hwnd: int) -> int:
    user32.GetDpiForWindow.restype = wintypes.UINT
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    dpi = int(user32.GetDpiForWindow(hwnd) or 96)
    return round(dpi * 100 / 96)


def _paint(hwnd: int) -> None:
    ps = PAINTSTRUCT()
    hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
    full = wintypes.RECT(0, 0, CLIENT_W, CLIENT_H)
    back = gdi32.CreateSolidBrush(0x00201812)
    gdi32.FillRect(hdc, ctypes.byref(full), back)
    gdi32.DeleteObject(back)
    plate = wintypes.RECT(*BUTTON)
    green = gdi32.CreateSolidBrush(0x0055B83A)
    gdi32.FillRect(hdc, ctypes.byref(plate), green)
    gdi32.DeleteObject(green)
    user32.EndPaint(hwnd, ctypes.byref(ps))


def _make_window() -> tuple[int, WNDPROC]:
    def wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            _paint(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    callback = WNDPROC(wndproc)
    instance = kernel32.GetModuleHandleW(None)
    klass = WNDCLASSW()
    klass.lpfnWndProc = callback
    klass.hInstance = instance
    klass.lpszClassName = "RipMatchConfirmTest"
    klass.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
    if not user32.RegisterClassW(ctypes.byref(klass)) and ctypes.get_last_error() not in (0, 1410):
        raise OSError("RegisterClassW failed")
    style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU
    rect = wintypes.RECT(0, 0, CLIENT_W, CLIENT_H)
    user32.AdjustWindowRectEx(ctypes.byref(rect), style, False, 0)
    hwnd = user32.CreateWindowExW(
        0, "RipMatchConfirmTest", TITLE, style | WS_VISIBLE,
        40, 40, rect.right - rect.left, rect.bottom - rect.top,
        None, None, instance, None,
    )
    if not hwnd:
        raise OSError("CreateWindowExW failed")
    user32.ShowWindow(hwnd, SW_SHOW)
    user32.UpdateWindow(hwnd)
    client = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(client))
    if client.right != CLIENT_W or client.bottom != CLIENT_H:
        outer_w = (rect.right - rect.left) + (CLIENT_W - client.right)
        outer_h = (rect.bottom - rect.top) + (CLIENT_H - client.bottom)
        user32.MoveWindow(hwnd, 40, 40, outer_w, outer_h, True)
    return int(hwnd), callback


def _pump(seconds: float) -> None:
    msg = MSG()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.01)


def _report(scale: int, screen: tuple[int, int] | None, cursor: tuple[int, int] | None,
            client: tuple[int, int] | None, ok: bool) -> None:
    print(f"scale_percent={scale}")
    print(f"client={CLICK[0]},{CLICK[1]}")
    print(f"screen={'' if screen is None else f'{screen[0]},{screen[1]}'}")
    print(f"cursor={'' if cursor is None else f'{cursor[0]},{cursor[1]}'}")
    print(f"cursor_client={'' if client is None else f'{client[0]},{client[1]}'}")
    print("PASS" if ok else "FAIL")


def main() -> int:
    if sys.platform != "win32":
        print("FAIL")
        return 1
    _enable_dpi()
    held: list[WNDPROC] = []
    hwnd = 0
    try:
        hwnd, callback = _make_window()
        held.append(callback)
        user32.SetForegroundWindow(hwnd)
        _pump(0.35)
        scale = _scale_percent(hwnd)
        client_rect = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(client_rect))
        if (client_rect.right, client_rect.bottom) != (CLIENT_W, CLIENT_H):
            _report(scale, None, None, None, False)
            return 1
        screen = _client_to_screen(hwnd, *CLICK)
        origin = _client_to_screen(hwnd, 0, 0)
        far = _client_to_screen(hwnd, CLIENT_W, CLIENT_H)
        window_screen = (origin[0], origin[1], far[0], far[1])
        over_cs2 = any(_inside(_window_rect(other), *screen) for other in _cs2_hwnds())
        if not _inside(window_screen, *screen) or over_cs2:
            _report(scale, screen, None, None, False)
            return 1
        if int(user32.GetForegroundWindow()) != hwnd:
            user32.SetForegroundWindow(hwnd)
            _pump(0.2)
        if int(user32.GetForegroundWindow()) != hwnd:
            _report(scale, screen, None, None, False)
            return 1
        user32.SetCursorPos(screen[0], screen[1])
        time.sleep(0.05)
        cursor = _cursor()
        back = _screen_to_client(hwnd, *cursor)
        under = int(user32.WindowFromPoint(wintypes.POINT(*cursor)))
        on_button = _inside(BUTTON, *back)
        on_window = under == hwnd and _inside((0, 0, CLIENT_W, CLIENT_H), *back)
        if not (on_button and on_window):
            _report(scale, screen, cursor, back, False)
            return 1
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(0.05)
        cursor = _cursor()
        back = _screen_to_client(hwnd, *cursor)
        ok = _inside(BUTTON, *back) and int(user32.WindowFromPoint(wintypes.POINT(*cursor))) == hwnd
        _report(scale, screen, cursor, back, ok)
        return 0 if ok else 1
    except OSError:
        print("FAIL")
        return 1
    finally:
        if hwnd:
            user32.DestroyWindow(hwnd)


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


if __name__ == "__main__":
    raise SystemExit(main())
