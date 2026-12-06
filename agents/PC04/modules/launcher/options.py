"""Парсинг resources/launch_options.txt (defaults из FSM settings.json)."""

from __future__ import annotations

import shlex
from pathlib import Path

from config.paths import get_resources_dir


def _options_file() -> Path:
    return get_resources_dir() / "launch_options.txt"


def _parse_launch_options_file() -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for raw in _options_file().read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().lower()
            sections[current] = []
            continue
        if current:
            sections[current].append(line)
    return {key: " ".join(lines) for key, lines in sections.items()}


def get_steam_launch_argv(*, classic_ui: bool = False) -> list[str]:
    raw = _parse_launch_options_file().get("steam", "")
    argv = shlex.split(raw, posix=False) if raw else []
    if classic_ui:
        argv = [a for a in argv if a.lower() != "-noreactlogin"]
    return argv


def get_cs2_launch_argv(*, vac_safe: bool = False) -> list[str]:
    if vac_safe:
        # Dev console for in-game `exec farm_panel.cfg` / buy commands when binds drift.
        return ["-console"]
    raw = _parse_launch_options_file().get("cs2", "")
    return shlex.split(raw, posix=False) if raw else []


_FULLSCREEN_FLAGS = {"-fullscreen", "-full"}
_SIZE_FLAGS = {"-w", "-h", "-width", "-height"}


def with_windowed_client(argv: list[str], *, width: int = 1280, height: int = 720) -> list[str]:
    """Keep unrelated options and force one windowed 1280×720 client request."""
    kept: list[str] = []
    skip_value = False
    for arg in argv:
        if skip_value:
            skip_value = False
            continue
        text = str(arg)
        low = text.lower()
        if low in _FULLSCREEN_FLAGS:
            continue
        if low in _SIZE_FLAGS:
            skip_value = True
            continue
        if len(low) > 2 and low[:2] in {"-w", "-h"} and low[2:].isdigit():
            continue
        kept.append(text)
    if not any(item.lower() == "-windowed" for item in kept):
        kept.append("-windowed")
    kept.extend(["-w", str(int(width)), "-h", str(int(height))])
    return kept
