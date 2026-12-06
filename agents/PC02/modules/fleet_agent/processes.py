"""Local Steam/CS2 process presence without touching account secrets."""
from __future__ import annotations

import sys
from dataclasses import dataclass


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


def steam_running() -> bool:
    return _running("steam.exe")


def cs2_running() -> bool:
    return probe_cs2_process().running is True or _running("csgo.exe")


def cs2_process_token() -> str:
    """PID list for cs2.exe. Empty means unknown or stopped, not a new process id."""
    probe = probe_cs2_process()
    return probe.token if probe.running is True else ""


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
