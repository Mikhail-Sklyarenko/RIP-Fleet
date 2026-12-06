"""Read a one-time enrollment code without placing it on the command line.

The clipboard mode copies the text into process memory, empties the current
clipboard, and checks the format before any network call. Clipboard history
is a separate Windows feature and is left untouched.
"""
from __future__ import annotations

import sys

_HEX = frozenset("0123456789abcdef")


class EnrollmentCodeError(RuntimeError):
    """A safe message. It never contains the code."""


def normalize_enrollment_code(raw: str) -> str:
    """Accept only the 32-character hex code the coordinator issues."""
    text = "" if raw is None else str(raw).strip()
    if len(text) != 32 or any(ch not in _HEX for ch in text):
        raise EnrollmentCodeError("код регистрации не подходит")
    return text


def read_clipboard_text() -> str:
    """Copy the current Unicode or ANSI clipboard text into this process."""
    if sys.platform != "win32":
        raise EnrollmentCodeError("буфер обмена доступен только в Windows")
    user32, kernel32 = _clipboard_api()
    if not _open_clipboard(user32):
        raise EnrollmentCodeError("буфер обмена недоступен")
    try:
        handle = user32.GetClipboardData(13)
        if handle:
            return _locked_text(kernel32, handle, wide=True)
        handle = user32.GetClipboardData(1)
        if handle:
            return _locked_text(kernel32, handle, wide=False)
        return ""
    finally:
        user32.CloseClipboard()


def clear_clipboard_text() -> None:
    """Empty the current clipboard. This does not clear clipboard history."""
    if sys.platform != "win32":
        raise EnrollmentCodeError("буфер обмена доступен только в Windows")
    user32, _kernel32 = _clipboard_api()
    if not _open_clipboard(user32):
        raise EnrollmentCodeError("буфер обмена не очищен")
    try:
        if not user32.EmptyClipboard():
            raise EnrollmentCodeError("буфер обмена не очищен")
    finally:
        user32.CloseClipboard()


def enroll_from_clipboard(host, *, read_text=None, clear_text=None) -> str:
    """Validate a clipboard code, then use the existing HTTPS enrollment."""
    reader = read_text or read_clipboard_text
    clearer = clear_text or clear_clipboard_text
    raw = reader()
    text = raw.strip() if isinstance(raw, str) else ""
    del raw
    if not text:
        _clear_quietly(clearer)
        raise EnrollmentCodeError("буфер обмена пуст")
    try:
        code = normalize_enrollment_code(text)
    except EnrollmentCodeError:
        _clear_quietly(clearer)
        raise
    finally:
        text = ""
    try:
        clearer()
    except EnrollmentCodeError:
        raise
    except Exception:
        raise EnrollmentCodeError("буфер обмена не очищен") from None
    return host.claim_agent(code)


def main_check() -> int:
    """Print only whether this agent is ready. The token and the code stay hidden."""
    try:
        require_agent_config()
    except EnrollmentCodeError as exc:
        print(exc)
        return 2
    print("конфигурация подходит")
    return 0


def require_agent_config() -> str:
    """Refuse enrollment when this PC is not the configured HTTPS agent."""
    from pathlib import Path

    from config.loader import load_config

    cfg = load_config()
    agent_id = (cfg.wingman_fleet_agent_id or "").strip()
    url = (cfg.wingman_fleet_url or "").strip()
    ca = (cfg.wingman_fleet_tls_ca or "").strip()
    if agent_id != "pc2":
        raise EnrollmentCodeError("agent id должен быть pc2")
    if not url.startswith("https://"):
        raise EnrollmentCodeError("адрес координатора должен быть https")
    if not ca or not Path(ca).is_file():
        raise EnrollmentCodeError("файл CA не найден")
    if not (cfg.wingman_fleet_token or "").strip():
        raise EnrollmentCodeError("общий токен не задан")
    if (cfg.wingman_fleet_tls_cert or "").strip() or (cfg.wingman_fleet_tls_key or "").strip():
        raise EnrollmentCodeError("на агенте не должно быть закрытого ключа")
    return agent_id


def _clear_quietly(clearer) -> None:
    try:
        clearer()
    except Exception:
        return


def _open_clipboard(user32) -> bool:
    import time
    for _attempt in range(10):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def _locked_text(kernel32, handle, *, wide: bool) -> str:
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        return ""
    try:
        import ctypes
        if wide:
            return ctypes.wstring_at(pointer)
        return ctypes.string_at(pointer).decode("mbcs", errors="ignore")
    finally:
        kernel32.GlobalUnlock(handle)


def _clipboard_api():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    return user32, kernel32
