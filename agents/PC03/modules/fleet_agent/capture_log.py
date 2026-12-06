"""Names and hashes for read-only invite frames. Wall time is not a shared clock."""
from __future__ import annotations

import hashlib
from pathlib import Path


def unique_frame_name(role: str, state: str, stamp: str, taken: set[str]) -> str:
    """A new file name. ``taken`` stops a second shot from replacing the first."""
    stem = f"{role.lower()}_state_{state}_{stamp}"
    name = stem + ".png"
    suffix = 2
    while name in taken:
        name = f"{stem}_{suffix}.png"
        suffix += 1
    return name


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def process_observation_event(*, previous_token: str, token: str, running: bool | None) -> str:
    """PID plus start time, when present, form the token. Clocks are not compared."""
    if running is False:
        return "session_closed"
    if running is None or not token:
        return "process_unobserved"
    if previous_token and previous_token != token:
        return "process_changed"
    return "sensor_unavailable"
