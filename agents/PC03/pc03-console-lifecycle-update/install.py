"""Install the PC03 diagnostic watch lifecycle. Does not start the agent.

console_diag.py is patched only at the watch anchors from the working PC-01
version. The console.log reader is not replaced. A different file is left
untouched.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

APP = Path(r"C:\CS2_Agent_PC03")
REL_LOG = Path("core") / "wingman_fleet" / "console_diag.py"
BACKUP_PREFIX = "backup-pc03-console-lifecycle-"
FILES = (REL_LOG,)

MARKS_OLD = """\
_MARKS = frozenset({"search_started", "confirm", "cancelled", "error", "in_game"})


@dataclass(frozen=True)
class SourceLine:
"""

MARKS_NEW = """\
_MARKS = frozenset({"search_started", "confirm", "cancelled", "error", "in_game"})
_LIVE_SCREENS = frozenset({"match_confirm", "loading", "in_match"})


@dataclass(frozen=True)
class SourceLine:
"""

VIEW_OLD = """\
        return self.report

    def view(self) -> dict:
        \"\"\"Technical state already held in memory. The log file is not read here.\"\"\"
        error = self._last_error
        if not self.active and not error:
            log = ""
        elif error == "log_unavailable" or self.offset is None:
            log = "unavailable"
        else:
            log = "available"
        network = False
        if self._text:
            network = any(item.match_id for item in self.report.sessions)
        return {
            "watching": self.active,
            "log": log,
            "last_event": self.events[-1][0] if self.events else "",
            "network": network,
            "error": error,
        }

    @property
    def report(self) -> Report:
"""

VIEW_NEW = """\
        return self.report

    def view(self) -> dict:
        \"\"\"Technical state of the open watch. The log file is not read here.\"\"\"
        if not self.active:
            return {"watching": False, "log": "", "last_event": "", "network": False, "error": ""}
        error = self._last_error
        if error == "log_unavailable" or self.offset is None:
            log = "unavailable"
        else:
            log = "available"
        network = False
        if self._text:
            network = any(item.match_id for item in self.report.sessions)
        return {
            "watching": self.active,
            "log": log,
            "last_event": self.events[-1][0] if self.events else "",
            "network": network,
            "error": error,
        }

    @property
    def report(self) -> Report:
"""

FOLLOW_OLD = """\
def follow_observation(tail: ConsoleTail, *, searching: bool, screen: str, path: Path | str | None) -> Report:
    \"\"\"Start a tail on the rising edge of an already confirmed search timer.\"\"\"
    was = tail.searching
    if searching and not was:
        tail.begin(path)
    if tail.active and was and not searching and screen not in {"match_confirm", "loading", "in_match"}:
        tail.mark("cancelled")
    tail.searching = searching
    if tail.active and screen == "match_confirm":
        tail.mark("confirm")
    elif tail.active and screen == "in_match":
        tail.mark("in_game")
    return tail.poll()
"""

FOLLOW_NEW = """\
def follow_observation(tail: ConsoleTail, *, searching: bool, screen: str, path: Path | str | None) -> Report:
    \"\"\"Start a tail on the rising edge of an already confirmed search timer.

    The watch stays open when the timer disappears on a match screen. It closes
    on any other screen. The parsed session remains stored and is not published.
    \"\"\"
    was = tail.searching
    if searching and not was:
        tail.begin(path)
    if tail.active and was and not searching and screen not in _LIVE_SCREENS:
        tail.mark("cancelled")
    tail.searching = searching
    if tail.active and screen == "match_confirm":
        tail.mark("confirm")
    elif tail.active and screen == "in_match":
        tail.mark("in_game")
    report = tail.poll()
    if tail.active and not searching and screen not in _LIVE_SCREENS:
        tail.active = False
    return report
"""

EDITS = (
    (REL_LOG, ((MARKS_OLD, MARKS_NEW), (VIEW_OLD, VIEW_NEW), (FOLLOW_OLD, FOLLOW_NEW))),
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
        print("ALREADY_PATCHED_PC03_CONSOLE_LIFECYCLE")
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
    print("PATCH_OK_PC03_CONSOLE_LIFECYCLE")
    return 0


def _rollback(root: Path) -> int:
    backup = _latest_backup(root)
    if backup is None:
        print("MISSING backup-pc03-console-lifecycle")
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
    print("ROLLBACK_OK_PC03_CONSOLE_LIFECYCLE")
    return 0


def main() -> int:
    root, rollback = _root(sys.argv[1:])
    if rollback:
        return _rollback(root)
    return _install(root)


if __name__ == "__main__":
    sys.exit(main())
