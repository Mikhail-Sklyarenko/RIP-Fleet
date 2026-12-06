"""Local Steam/CS2 process presence without touching account secrets."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Cs2Instance:
    pid: int
    created: int
    exe: Path

    @property
    def token(self) -> str:
        return f"{self.pid}:{self.created}"


def cs2_instance(pid: int) -> Cs2Instance | None:
    """Query the executable and creation time, without reading process memory.

    Keep the old PID-only probe unchanged: invitation watches use that format.
    Failure (including access denied) cannot bind server evidence to a process.
    """
    if sys.platform != "win32" or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        created, exited, cpu, user = (wintypes.FILETIME() for _ in range(4))
        size = wintypes.DWORD(32768)
        name = ctypes.create_unicode_buffer(size.value)
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                      ctypes.byref(cpu), ctypes.byref(user)):
            return None
        if not kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            return None
        exe = Path(name.value)
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return Cs2Instance(pid, ticks, exe) if ticks and exe.name.lower() == "cs2.exe" else None
    finally:
        kernel.CloseHandle(handle)


@dataclass(frozen=True)
class Cs2ProcessProbe:
    """``running`` is None when tasklist did not answer. That is not a confirmed exit."""
    running: bool | None
    token: str = ""


def interpret_cs2_tasklist(stdout: str, returncode: int) -> Cs2ProcessProbe:
    """Split a tasklist answer from a failed query. An empty reply is not an exit."""
    text = stdout or ""
    pids: list[str] = []
    for line in text.splitlines():
        parts = [part.strip().strip('"') for part in line.split(",")]
        if len(parts) >= 2 and parts[0].lower() == "cs2.exe" and parts[1].isdigit():
            pids.append(parts[1])
    if pids:
        return Cs2ProcessProbe(True, ",".join(pids))
    if "cs2.exe" in text.lower() or not text.strip() or returncode != 0:
        return Cs2ProcessProbe(None, "")
    return Cs2ProcessProbe(False, "")


def probe_cs2_process() -> Cs2ProcessProbe:
    """One tasklist query. Failure stays unknown; a real answer can say stopped."""
    if sys.platform != "win32":
        return Cs2ProcessProbe(None, "")
    import subprocess
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq cs2.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, check=False, creationflags=flags,
        )
    except Exception:
        return Cs2ProcessProbe(None, "")
    return interpret_cs2_tasklist(result.stdout or "", result.returncode)


def _running(image: str) -> bool:
    if sys.platform != "win32":
        return False
    import subprocess
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH"],
        capture_output=True, text=True, check=False, creationflags=flags,
    )
    return image.lower() in (result.stdout or "").lower()


def probe_image(image: str) -> bool | None:
    """True, False, or None when the process list cannot be trusted."""
    if sys.platform != "win32":
        return None
    import subprocess
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {image}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, check=False, creationflags=flags,
        )
    except Exception:
        return None
    text = result.stdout or ""
    if image.lower() in text.lower():
        return True
    if not text.strip() or result.returncode != 0:
        return None
    return False


def steam_running() -> bool:
    return _running("steam.exe")


def cs2_running() -> bool:
    return probe_cs2_process().running is True or _running("csgo.exe")


def cs2_process_token() -> str:
    """PID list for cs2.exe. Empty means unknown or stopped, not a new process id."""
    probe = probe_cs2_process()
    return probe.token if probe.running is True else ""
