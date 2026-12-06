"""Install the passive diagnostic sync. Does not start the agent.

console_diag.py is patched only at the lifecycle anchors installed on this
agent. The watch then ends from the console log, as on PC01. The identity
check already matches PC01 and is not changed.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

APP = Path(r"C:\CS2_Agent_PC03")
PC = "PC03"
REL_LOG = Path("core") / "wingman_fleet" / "console_diag.py"
BACKUP_PREFIX = "backup-pc03-console-sync-"
FILES = (REL_LOG,)

CONST_OLD = "\n".join((
    '_LOADING = "-> CSGO_GAME_UI_STATE_LOADINGSCREEN"',
    '_INGAME = "-> CSGO_GAME_UI_STATE_INGAME"',
    '_MARKS = frozenset({"search_started", "confirm", "cancelled", "error", "in_game"})',
    '_LIVE_SCREENS = frozenset({"match_confirm", "loading", "in_match"})',
)) + "\n"
CONST_NEW = "\n".join((
    '_LOADING = "-> CSGO_GAME_UI_STATE_LOADINGSCREEN"',
    '_INGAME = "-> CSGO_GAME_UI_STATE_INGAME"',
    '_LEFT_FOR_MENU = (',
    '    "CSGO_GAME_UI_STATE_INGAME -> CSGO_GAME_UI_STATE_MAINMENU",',
    '    "CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_MAINMENU",',
    ')',
    '_MARKS = frozenset({"search_started", "confirm", "cancelled", "error", "in_game"})',
)) + "\n"
SESSION_OLD = "\n".join((
    '    ingame_at: str = ""',
    '    ticket_repeats: int = 1',
)) + "\n"
SESSION_NEW = "\n".join((
    '    ingame_at: str = ""',
    '    main_menu_at: str = ""',
    '    ticket_repeats: int = 1',
)) + "\n"
ANALYZE_OLD = "\n".join((
    '        elif _INGAME in line and not current.ingame_at:',
    '            current.ingame_at = _stamp_text(line)',
    '            current.lines.append(source)',
    '    _flush_pending(sessions, order, pending, report.incomplete)',
)) + "\n"
ANALYZE_NEW = "\n".join((
    '        elif _INGAME in line and not current.ingame_at:',
    '            current.ingame_at = _stamp_text(line)',
    '            current.lines.append(source)',
    '        elif any(item in line for item in _LEFT_FOR_MENU) and not current.main_menu_at:',
    '            current.main_menu_at = _stamp_text(line)',
    '            current.lines.append(source)',
    '    _flush_pending(sessions, order, pending, report.incomplete)',
)) + "\n"
FOLLOW_OLD = "\n".join((
    'def follow_observation(tail: ConsoleTail, *, searching: bool, screen: str, path: Path | str | None) -> Report:',
    '    """Start a tail on the rising edge of an already confirmed search timer.',
    '',
    '    The watch stays open when the timer disappears on a match screen. It closes',
    '    on any other screen. The parsed session remains stored and is not published.',
    '    """',
    '    was = tail.searching',
    '    if searching and not was:',
    '        tail.begin(path)',
    '    if tail.active and was and not searching and screen not in _LIVE_SCREENS:',
    '        tail.mark("cancelled")',
    '    tail.searching = searching',
    '    if tail.active and screen == "match_confirm":',
    '        tail.mark("confirm")',
    '    elif tail.active and screen == "in_match":',
    '        tail.mark("in_game")',
    '    report = tail.poll()',
    '    if tail.active and not searching and screen not in _LIVE_SCREENS:',
    '        tail.active = False',
    '    return report',
)) + "\n"
FOLLOW_NEW = "\n".join((
    'def follow_observation(tail: ConsoleTail, *, searching: bool, screen: str, path: Path | str | None) -> Report:',
    '    """Start a tail on the rising edge of an already confirmed search timer.',
    '',
    '    The picture does not end the watch. It closes when the log records a return',
    '    to the main menu. The parsed session remains stored and is not published.',
    '    """',
    '    was = tail.searching',
    '    if searching and not was:',
    '        tail.begin(path)',
    '    tail.searching = searching',
    '    if tail.active and screen == "match_confirm":',
    '        tail.mark("confirm")',
    '    elif tail.active and screen == "in_match":',
    '        tail.mark("in_game")',
    '    report = tail.poll()',
    '    if tail.active and report.sessions and report.sessions[-1].main_menu_at:',
    '        tail.active = False',
    '    return report',
)) + "\n"

EDITS = (
    (REL_LOG, (
        (CONST_OLD, CONST_NEW),
        (SESSION_OLD, SESSION_NEW),
        (ANALYZE_OLD, ANALYZE_NEW),
        (FOLLOW_OLD, FOLLOW_NEW),
    )),
)


def _newline(data: bytes) -> str:
    return "\r\n" if b"\r\n" in data else "\n"


def _block(text: str, newline: str) -> bytes:
    return text.replace("\n", newline).encode("utf-8")


def _syntax(path: Path, source: bytes) -> str:
    try:
        compile(source.decode("utf-8"), str(path), "exec")
    except (SyntaxError, UnicodeDecodeError) as exc:
        line = getattr(exc, "lineno", "?")
        return f"{path.name}:{line}: {exc}"
    return ""


def _splice(data: bytes, old: str, new: str, label: str) -> tuple[bytes, bool] | str:
    newline = _newline(data)
    old_b = _block(old, newline)
    new_b = _block(new, newline)
    if data.count(new_b) == 1 and data.count(old_b) == 0:
        return data, False
    if data.count(new_b) == 0 and data.count(old_b) == 1:
        return data.replace(old_b, new_b, 1), True
    return f"MISMATCH {label} old={data.count(old_b)} new={data.count(new_b)}"


def _plan(root: Path) -> tuple[list[tuple[Path, bytes, bool]], bool] | str:
    planned = []
    changed = False
    for relative, edits in EDITS:
        path = root / relative
        if not path.is_file():
            return f"MISSING {path}"
        data = path.read_bytes()
        file_changed = False
        for index, (old, new) in enumerate(edits, 1):
            result = _splice(data, old, new, f"{relative.as_posix()} #{index}")
            if isinstance(result, str):
                return result
            data, step = result
            file_changed = file_changed or step
        error = _syntax(path, data)
        if error:
            return f"SYNTAX {error}"
        planned.append((path, data, file_changed))
        changed = changed or file_changed
    return planned, changed


def _root(argv: list[str]) -> tuple[Path, bool]:
    rollback = False
    root = APP
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--rollback":
            rollback = True
        elif item == "--root":
            index += 1
            if index >= len(argv):
                raise SystemExit("usage: install.py [--rollback] [--root APP]")
            root = Path(argv[index])
        else:
            raise SystemExit("usage: install.py [--rollback] [--root APP]")
        index += 1
    return root, rollback


def _latest_backup(root: Path) -> Path | None:
    found = [path for path in root.glob(BACKUP_PREFIX + "*") if path.is_dir()]
    return max(found, key=lambda path: path.name) if found else None


def _write(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".updating")
    temporary.write_bytes(data)
    temporary.replace(path)


def _restore_backup(root: Path, backup: Path) -> None:
    for relative in FILES:
        stored = backup / relative
        if stored.is_file():
            _write(root / relative, stored.read_bytes())


def _install(root: Path) -> int:
    planned = _plan(root)
    if isinstance(planned, str):
        print(planned)
        return 1
    updates, changed = planned
    if not changed:
        print(f"ALREADY_PATCHED_{PC}_CONSOLE_SYNC")
        return 0
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = root / f"{BACKUP_PREFIX}{stamp}"
    try:
        for path, _data, _file_changed in updates:
            relative = path.relative_to(root)
            destination = backup / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(path.read_bytes())
        for path, data, file_changed in updates:
            if file_changed:
                _write(path, data)
        for path, data, _file_changed in updates:
            error = _syntax(path, path.read_bytes())
            if error:
                raise RuntimeError(error)
            if path.read_bytes() != data:
                raise RuntimeError(f"copy mismatch {path.name}")
    except Exception as exc:
        _restore_backup(root, backup)
        print(f"RESTORED {exc}")
        return 1
    print(f"backup {backup}")
    print(f"PATCH_OK_{PC}_CONSOLE_SYNC")
    return 0


def _rollback(root: Path) -> int:
    backup = _latest_backup(root)
    if backup is None:
        print(f"MISSING {BACKUP_PREFIX}")
        return 1
    for relative in FILES:
        if not (backup / relative).is_file():
            print(f"MISSING {backup / relative}")
            return 1
    _restore_backup(root, backup)
    for relative in FILES:
        path = root / relative
        error = _syntax(path, path.read_bytes())
        if error:
            print(f"SYNTAX {error}")
            return 1
    print(f"RESTORED {backup}")
    print(f"ROLLBACK_OK_{PC}_CONSOLE_SYNC")
    return 0


def main() -> int:
    root, rollback = _root(sys.argv[1:])
    if rollback:
        return _rollback(root)
    return _install(root)


if __name__ == "__main__":
    sys.exit(main())
