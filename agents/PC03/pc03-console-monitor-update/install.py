"""Install the PC-03 diagnostic heartbeat fields. Does not start the agent.

Three existing files are patched only at anchors from the working PC-01 version.
A different file is left untouched. The console.log reader is not replaced.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

APP = Path(r"C:\CS2_Agent_PC03")
REL_MODELS = Path("core") / "wingman_fleet" / "models.py"
REL_LOG = Path("core") / "wingman_fleet" / "console_diag.py"
REL_SERVICE = Path("modules") / "fleet_agent" / "service.py"
BACKUP_PREFIX = "backup-pc03-console-monitor-"
FILES = (REL_MODELS, REL_LOG, REL_SERVICE)

CLASS_OLD = """\
        confirmed=bool(raw.get("confirmed")),
    )


def steam_id64_ok(value: str) -> bool:
"""

CLASS_NEW = """\
        confirmed=bool(raw.get("confirmed")),
    )


@dataclass(frozen=True)
class ConsoleDiagView:
    \"\"\"Technical state of one agent's console tail. It does not start a command.\"\"\"

    watching: bool = False
    log: str = ""
    last_event: str = ""
    network: bool = False
    error: str = ""
    match_id: str = ""
    server_steamid: str = ""
    identified_at: str = ""


def _diag_stamp(raw: Any) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit() or ch in "/: ")[:32].strip()


def _diag_digits(raw: Any, *, exact: int = 0, minimum: int = 0) -> str:
    if not isinstance(raw, str) or not raw.isdigit():
        return ""
    if exact and len(raw) != exact:
        return ""
    if minimum and len(raw) < minimum:
        return ""
    return raw


def _console_diag(raw: Any) -> ConsoleDiagView:
    if isinstance(raw, ConsoleDiagView):
        return raw
    if not isinstance(raw, dict):
        return ConsoleDiagView()
    log = str(raw.get("log") or "")
    if log not in {"available", "unavailable"}:
        log = ""
    error = "".join(ch for ch in str(raw.get("error") or "") if ch.isalnum() or ch in "_-")[:80]
    match_id = _diag_digits(raw.get("match_id"), minimum=16)
    server_steamid = _diag_digits(raw.get("server_steamid"), exact=17)
    identified_at = _diag_stamp(raw.get("identified_at")) if match_id and server_steamid else ""
    if not match_id or not server_steamid:
        match_id = server_steamid = ""
    return ConsoleDiagView(
        watching=bool(raw.get("watching")),
        log=log,
        last_event=_diag_stamp(raw.get("last_event")),
        network=bool(raw.get("network")),
        error=error,
        match_id=match_id,
        server_steamid=server_steamid,
        identified_at=identified_at,
    )


def steam_id64_ok(value: str) -> bool:
"""

FIELD_OLD = """\
    search_timer: SearchTimer = field(default_factory=SearchTimer)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Observation":
"""

FIELD_NEW = """\
    search_timer: SearchTimer = field(default_factory=SearchTimer)
    console_diag: ConsoleDiagView = field(default_factory=ConsoleDiagView)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Observation":
"""

PARSE_OLD = """\
            search_timer=_search_timer(f("search_timer", None)),
        )
"""

PARSE_NEW = """\
            search_timer=_search_timer(f("search_timer", None)),
            console_diag=_console_diag(f("console_diag", None)),
        )
"""

VIEW_OLD = """\
        return self.report

    @property
    def report(self) -> Report:
"""

VIEW_NEW = """\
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

METHOD_OLD = """\
        follow_observation(tail, searching=searching, screen=obs.screen.value, path=path)

    def observe(self) -> Observation:
"""

METHOD_NEW = """\
        follow_observation(tail, searching=searching, screen=obs.screen.value, path=path)

    def _console_diag_view(self) -> "ConsoleDiagView":
        from core.wingman_fleet.models import ConsoleDiagView

        def identity(tail) -> tuple[str, str, str]:
            if not getattr(tail, "active", False):
                return "", "", ""
            sessions = [
                item for item in tail.report.sessions
                if isinstance(item.match_id, str) and item.match_id.isdigit() and len(item.match_id) >= 16
                and isinstance(item.server_steamid, str) and item.server_steamid.isdigit()
                and len(item.server_steamid) == 17
            ]
            if not sessions:
                return "", "", ""
            current = sessions[-1]
            if current.contradictory:
                return "", "", ""
            return current.match_id, current.server_steamid, str(current.ticket_at or "")

        tail = getattr(self, "_console_tail", None)
        if tail is None:
            return ConsoleDiagView()
        raw = tail.view()
        match_id, server_steamid, identified_at = identity(tail)
        return ConsoleDiagView(
            watching=bool(raw.get("watching")),
            log=str(raw.get("log") or ""),
            last_event=str(raw.get("last_event") or "")[:32],
            network=bool(raw.get("network")),
            error=str(raw.get("error") or "")[:80],
            match_id=match_id,
            server_steamid=server_steamid,
            identified_at=identified_at,
        )

    def observe(self) -> Observation:
"""

CALL_OLD = """\
        obs = self.observe()
        try:
            self._follow_console(obs)
        except Exception as exc:
            self.log(f"console diag: {exc!r}")
        results = self.journal.unacked()
"""

CALL_NEW = """\
        obs = self.observe()
        try:
            self._follow_console(obs)
            reported = self._console_diag_view()
        except Exception as exc:
            self.log(f"console diag: {exc!r}")
            from core.wingman_fleet.models import ConsoleDiagView
            reported = ConsoleDiagView(error="diag_failed")
        from dataclasses import replace as _replace_diag
        obs = _replace_diag(obs, console_diag=reported)
        results = self.journal.unacked()
"""

EDITS = (
    (REL_MODELS, ((CLASS_OLD, CLASS_NEW), (FIELD_OLD, FIELD_NEW), (PARSE_OLD, PARSE_NEW))),
    (REL_LOG, ((VIEW_OLD, VIEW_NEW),)),
    (REL_SERVICE, ((METHOD_OLD, METHOD_NEW), (CALL_OLD, CALL_NEW))),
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
        print("ALREADY_PATCHED_PC03_CONSOLE_MONITOR")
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
    print("PATCH_OK_PC03_CONSOLE_MONITOR")
    return 0


def _rollback(root: Path) -> int:
    backup = _latest_backup(root)
    if backup is None:
        print("MISSING backup-pc03-console-monitor")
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
    print("ROLLBACK_OK_PC03_CONSOLE_MONITOR")
    return 0


def main() -> int:
    root, rollback = _root(sys.argv[1:])
    if rollback:
        return _rollback(root)
    return _install(root)


if __name__ == "__main__":
    sys.exit(main())
