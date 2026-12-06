"""Client-area grab for the invite sensor. No focus, clicks, or resizing.

``GetClientRect`` plus ``ClientToScreen`` is the client area. The window
rectangle is larger because it includes the frame, so it is not used.

``ImageGrab`` copies whatever is on the screen at those pixels. Five sample
points reject a minimized, hidden, or covered window. A small overlay that
misses every sample point is not detected. That frame is not treated as proof
the invite is absent. A size mismatch is not scaled back to 1280×720.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime, timezone

from modules.fleet_agent.processes import probe_cs2_process

_OFFSCREEN = -30000
_GA_ROOT = 2


@dataclass(frozen=True)
class ProcessIdentity:
    running: bool | None
    pid: str = ""
    started: str = ""
    reliable: bool = False

    @property
    def token(self) -> str:
        if not self.pid:
            return ""
        if self.started:
            return f"{self.pid}|{self.started}"
        return self.pid


@dataclass(frozen=True)
class ClientGrab:
    image: object
    reason: str
    width: int
    height: int
    source: str = "cs2_client_area"


def visibility_reason(*, iconic: bool, visible: bool, width: int, height: int,
                      origin_x: int, covered: bool) -> str:
    """Empty string means the client area is large enough to photograph."""
    if iconic or origin_x <= _OFFSCREEN:
        return "window_minimized"
    if not visible:
        return "window_hidden"
    if width <= 0 or height <= 0:
        return "client_unavailable"
    if covered:
        return "window_occluded"
    return ""


def _covered(gui, hwnd: int, origin_x: int, origin_y: int, width: int, height: int) -> bool:
    points = (
        (origin_x + width // 2, origin_y + height // 2),
        (origin_x + 8, origin_y + 8),
        (origin_x + width - 9, origin_y + 8),
        (origin_x + 8, origin_y + height - 9),
        (origin_x + width - 9, origin_y + height - 9),
    )
    for point in points:
        try:
            top = gui.WindowFromPoint(point)
            root = gui.GetAncestor(top, _GA_ROOT)
        except Exception:
            return True
        if top != hwnd and root != hwnd:
            return True
    return False


def capture_client_area(hwnd: int, *, gui, grab) -> ClientGrab:
    """Photograph one client area. ``grab`` receives a screen bbox and must not resize."""
    try:
        iconic = bool(gui.IsIconic(hwnd))
        visible = bool(gui.IsWindowVisible(hwnd))
        left, top, right, bottom = gui.GetClientRect(hwnd)
        width, height = int(right - left), int(bottom - top)
        origin_x, origin_y = gui.ClientToScreen(hwnd, (0, 0))
        origin_x, origin_y = int(origin_x), int(origin_y)
    except Exception:
        return ClientGrab(None, "client_unavailable", 0, 0)
    covered = False
    reason = visibility_reason(
        iconic=iconic, visible=visible, width=width, height=height, origin_x=origin_x, covered=False,
    )
    if not reason:
        try:
            covered = _covered(gui, hwnd, origin_x, origin_y, width, height)
        except Exception:
            return ClientGrab(None, "visibility_unknown", width, height)
        reason = visibility_reason(
            iconic=iconic, visible=visible, width=width, height=height,
            origin_x=origin_x, covered=covered,
        )
    if reason:
        return ClientGrab(None, reason, width, height)
    try:
        image = grab(bbox=(origin_x, origin_y, origin_x + width, origin_y + height))
        size = image.size
    except Exception:
        return ClientGrab(None, "capture_failed", width, height)
    if tuple(size) != (width, height):
        return ClientGrab(None, "scale_mismatch", int(size[0]), int(size[1]))
    return ClientGrab(image, "", width, height)


def client_window_reason(hwnd: int, *, gui) -> str:
    """Visibility of one client area. This does not copy pixels."""
    try:
        iconic = bool(gui.IsIconic(hwnd))
        visible = bool(gui.IsWindowVisible(hwnd))
        left, top, right, bottom = gui.GetClientRect(hwnd)
        width, height = int(right - left), int(bottom - top)
        origin_x, origin_y = gui.ClientToScreen(hwnd, (0, 0))
        origin_x, origin_y = int(origin_x), int(origin_y)
    except Exception:
        return "client_unavailable"
    reason = visibility_reason(
        iconic=iconic, visible=visible, width=width, height=height, origin_x=origin_x, covered=False,
    )
    if reason:
        return reason
    try:
        covered = _covered(gui, hwnd, origin_x, origin_y, width, height)
    except Exception:
        return "visibility_unknown"
    return visibility_reason(
        iconic=iconic, visible=visible, width=width, height=height, origin_x=origin_x, covered=covered,
    )


def current_cs2_window_reason() -> str:
    """Live window state. No image is taken."""
    if sys.platform != "win32":
        return "capture_unsupported"
    import win32gui

    from modules.ui_nav.window import find_cs2_hwnd

    try:
        hwnd = find_cs2_hwnd()
    except Exception:
        return "window_missing"
    return client_window_reason(hwnd, gui=win32gui)


def capture_cs2_client() -> ClientGrab:
    """Live Windows grab. Missing, minimized, and covered windows stay unusable."""
    if sys.platform != "win32":
        return ClientGrab(None, "capture_unsupported", 0, 0)
    import win32gui
    from PIL import ImageGrab

    from modules.ui_nav.window import find_cs2_hwnd

    try:
        hwnd = find_cs2_hwnd()
    except Exception:
        return ClientGrab(None, "window_missing", 0, 0)
    return capture_client_area(hwnd, gui=win32gui, grab=ImageGrab.grab)


def read_cs2_identity() -> ProcessIdentity:
    """PID plus creation time. A failed query is not a confirmed exit."""
    probe = probe_cs2_process()
    if probe.running is not True:
        return ProcessIdentity(running=probe.running, reliable=probe.running is not None)
    pid = (probe.token or "").split(",")[0].strip()
    if not pid.isdigit():
        return ProcessIdentity(running=True, reliable=False)
    return ProcessIdentity(running=True, pid=pid, started=_process_start_iso(int(pid)), reliable=True)


def _process_start_iso(pid: int) -> str:
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        class FILETIME(ctypes.Structure):
            _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

        created, exit_time, kernel_time, user_time = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        ok = kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exit_time),
            ctypes.byref(kernel_time), ctypes.byref(user_time),
        )
        if not ok:
            return ""
        ticks = (int(created.high) << 32) + int(created.low)
    finally:
        kernel32.CloseHandle(handle)
    unix = ticks / 10_000_000 - 11644473600
    return datetime.fromtimestamp(unix, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
