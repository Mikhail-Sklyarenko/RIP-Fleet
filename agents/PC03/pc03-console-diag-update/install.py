"""Install the PC-03 console diagnostic tail. Does not start the agent.

service.py is patched only at two anchors. A different AgentService is left
untouched and reported. console_diag.py is added, or kept when it already
matches this package. An existing different console_diag.py is not replaced.
"""
from __future__ import annotations

import hashlib
import sys
from datetime import datetime
from pathlib import Path

APP = Path(r"C:\CS2_Agent_PC03")
HERE = Path(__file__).resolve().parent
PAYLOAD = HERE / "payload" / "console_diag.py"
REL_LOG = Path("core") / "wingman_fleet" / "console_diag.py"
REL_SERVICE = Path("modules") / "fleet_agent" / "service.py"
BACKUP_PREFIX = "backup-pc03-console-diag-"

OBSERVE_ANCHOR = """\
    # ----- observation ---------------------------------------------------------------
    def observe(self) -> Observation:
"""

METHOD_BLOCK = """\
    # ----- observation ---------------------------------------------------------------
    def _follow_console(self, obs: Observation) -> None:
        \"\"\"Tail console.log after the search timer confirms. No match commands.\"\"\"
        from core.wingman_fleet.console_diag import ConsoleTail, console_log_beside, follow_observation
        tail = getattr(self, "_console_tail", None)
        if tail is None:
            tail = ConsoleTail(clock=self.wall, log=self.log)
            self._console_tail = tail
        timer = obs.search_timer
        if timer.usable:
            searching = bool(timer.present and timer.confirmed)
        else:
            searching = tail.searching
        path = None
        config = getattr(self.backend, "config", None)
        raw = str(getattr(config, "cs2_path", "") or "").strip().strip('"')
        if raw:
            path = console_log_beside(raw)
        follow_observation(tail, searching=searching, screen=obs.screen.value, path=path)

    def observe(self) -> Observation:
"""

CALL_OLD = """\
        obs = self.observe()
        results = self.journal.unacked()
"""

CALL_NEW = """\
        obs = self.observe()
        try:
            self._follow_console(obs)
        except Exception as exc:
            self.log(f"console diag: {exc!r}")
        results = self.journal.unacked()
"""

METHOD_MARK = "    def _follow_console(self, obs: Observation) -> None:\n"
IMPORT_MARK = (
    "        from core.wingman_fleet.console_diag import "
    "ConsoleTail, console_log_beside, follow_observation\n"
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _syntax(path: Path, source: bytes | None = None) -> str:
    raw = path.read_bytes() if source is None else source
    try:
        text = raw.decode("utf-8")
        compile(text, str(path), "exec")
    except (SyntaxError, UnicodeDecodeError) as exc:
        line = getattr(exc, "lineno", "?")
        return f"{path.name}:{line}: {exc}"
    return ""


def _newline(data: bytes) -> str:
    return "\r\n" if b"\r\n" in data else "\n"


def _block(text: str, newline: str) -> bytes:
    return text.replace("\n", newline).encode("utf-8")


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


def _plan_service(original: bytes) -> tuple[bytes, bool] | str:
    newline = _newline(original)
    observe = _block(OBSERVE_ANCHOR, newline)
    method = _block(METHOD_BLOCK, newline)
    call_old = _block(CALL_OLD, newline)
    call_new = _block(CALL_NEW, newline)
    method_mark = _block(METHOD_MARK, newline)
    import_mark = _block(IMPORT_MARK, newline)
    updated = original
    changed = False
    if updated.count(method_mark) == 0:
        if updated.count(observe) != 1:
            return f"MISMATCH service.py observation anchor count={updated.count(observe)}"
        updated = updated.replace(observe, method, 1)
        changed = True
    elif updated.count(method_mark) != 1 or updated.count(import_mark) != 1:
        return "MISMATCH service.py _follow_console differs from this package"
    if updated.count(call_new) == 0:
        if updated.count(call_old) != 1:
            return f"MISMATCH service.py tick anchor count={updated.count(call_old)}"
        updated = updated.replace(call_old, call_new, 1)
        changed = True
    elif updated.count(call_new) != 1:
        return "MISMATCH service.py console diag call is not unique"
    if updated.count(method_mark) != 1 or updated.count(call_new) != 1:
        return "MISMATCH service.py patch did not land once"
    return updated, changed


def _install(root: Path) -> int:
    service = root / REL_SERVICE
    destination = root / REL_LOG
    package = root / "core" / "wingman_fleet"
    if not service.is_file():
        print(f"MISSING {service}")
        return 1
    if not package.is_dir():
        print(f"MISSING {package}")
        return 1
    if not PAYLOAD.is_file():
        print(f"MISSING package file {PAYLOAD}")
        return 1
    payload = PAYLOAD.read_bytes()
    error = _syntax(PAYLOAD, payload)
    if error:
        print(f"SYNTAX {error}")
        return 1
    payload_hash = hashlib.sha256(payload).hexdigest()
    if destination.exists() and _sha256(destination) != payload_hash:
        print(
            "MISMATCH console_diag.py\n"
            f"package_sha256 {payload_hash}\n"
            f"actual_sha256  {_sha256(destination)}"
        )
        return 1
    planned = _plan_service(service.read_bytes())
    if isinstance(planned, str):
        print(planned)
        return 1
    updated, service_changed = planned
    error = _syntax(service, updated)
    if error:
        print(f"SYNTAX {error}")
        return 1
    log_missing = not destination.exists()
    if not service_changed and not log_missing:
        print("ALREADY_PATCHED_PC03_CONSOLE_DIAG")
        return 0
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = root / f"{BACKUP_PREFIX}{stamp}"
    try:
        (backup / REL_SERVICE).parent.mkdir(parents=True, exist_ok=False)
        (backup / REL_SERVICE).write_bytes(service.read_bytes())
        if log_missing:
            (backup / "CREATED_CONSOLE_DIAG").write_text(REL_LOG.as_posix() + "\n", encoding="utf-8")
        else:
            stored = backup / REL_LOG
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_bytes(destination.read_bytes())
        if log_missing:
            destination.parent.mkdir(parents=True, exist_ok=True)
            _write(destination, payload)
        if service_changed:
            _write(service, updated)
        if _syntax(service) or _syntax(destination):
            raise RuntimeError("syntax check failed after write")
        if service_changed and service.read_bytes() != updated:
            raise RuntimeError("service.py copy mismatch")
        if _sha256(destination) != payload_hash:
            raise RuntimeError("console_diag.py copy mismatch")
    except Exception as exc:
        _restore_backup(root, backup)
        print(f"RESTORED {exc}")
        return 1
    print(f"backup {backup}")
    print("PATCH_OK_PC03_CONSOLE_DIAG")
    return 0


def _restore_backup(root: Path, backup: Path) -> None:
    stored = backup / REL_SERVICE
    if stored.is_file():
        _write(root / REL_SERVICE, stored.read_bytes())
    created = backup / "CREATED_CONSOLE_DIAG"
    target = root / REL_LOG
    if created.is_file():
        if target.exists():
            target.unlink()
        return
    previous = backup / REL_LOG
    if previous.is_file():
        _write(target, previous.read_bytes())


def _rollback(root: Path) -> int:
    backup = _latest_backup(root)
    if backup is None:
        print("MISSING backup-pc03-console-diag")
        return 1
    if not (backup / REL_SERVICE).is_file():
        print(f"MISSING {backup / REL_SERVICE}")
        return 1
    target = root / REL_LOG
    created = backup / "CREATED_CONSOLE_DIAG"
    payload_hash = hashlib.sha256(PAYLOAD.read_bytes()).hexdigest() if PAYLOAD.is_file() else ""
    if created.is_file() and target.exists() and _sha256(target) != payload_hash:
        print(
            "MISMATCH console_diag.py changed after install\n"
            f"package_sha256 {payload_hash}\n"
            f"actual_sha256  {_sha256(target)}"
        )
        return 1
    _restore_backup(root, backup)
    error = _syntax(root / REL_SERVICE)
    if error:
        print(f"SYNTAX {error}")
        return 1
    print(f"RESTORED {backup}")
    print("ROLLBACK_OK_PC03_CONSOLE_DIAG")
    return 0


def main() -> int:
    root, rollback = _root(sys.argv[1:])
    if rollback:
        return _rollback(root)
    return _install(root)


if __name__ == "__main__":
    sys.exit(main())
