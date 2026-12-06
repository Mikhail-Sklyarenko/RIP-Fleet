"""Durable launch stages. Exception text, paths, and secrets are not written."""
from __future__ import annotations

import json
import threading
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from pathlib import Path

STAGES = frozenset({
    "LAUNCH_RECEIVED",
    "LAUNCH_ACCEPTED",
    "RUN_STARTED",
    "PRECHECK",
    "STEAM_START_REQUESTED",
    "STEAM_START_RETURNED",
    "STEAM_PROCESS_DETECTED",
    "LOGIN_STARTED",
    "LOGIN_CONFIRMED",
    "CS2_START_REQUESTED",
    "CS2_READY",
    "BIND_STARTED",
    "BIND_COMPLETED",
    "LAUNCH_FAILED",
    "LAUNCH_COMPLETED",
})

ERROR_CODES = frozenset({
    "ACCOUNT_NOT_IN_CATALOG",
    "VAULT_UNAVAILABLE",
    "ACCOUNT_NOT_IN_VAULT",
    "STEAM_STATE_UNKNOWN",
    "OTHER_ACCOUNT",
    "CS2_ALREADY_RUNNING",
    "WINDOWS_SESSION_UNAVAILABLE",
    "SIGN_IN_UNAVAILABLE",
    "STEAM_PATH_EMPTY",
    "STEAM_PATH_NOT_FOUND",
    "STEAM_START_FAILED",
    "STEAM_CONFIG_MISSING",
    "STEAM_COMMAND_REFUSED",
    "LOGIN_FAILED",
    "LOGIN_NOT_CONFIRMED",
    "CS2_NOT_RUNNING",
    "CS2_START_FAILED",
    "CS2_PROCESS_MISSING",
    "CS2_WINDOW_OCCLUDED",
    "CS2_PROCESS_EXITED",
    "CS2_MENU_UNCONFIRMED",
    "CS2_RESOLUTION_UNCONFIRMED",
    "BIND_FAILED",
    "BIND_UNCONFIRMED",
    "LAUNCH_BUSY",
    "LAUNCH_EXCEPTION",
    "LAUNCH_FAILED",
})

_SECRET = ("password", "secret", "mafile", "token")
_ACTIVE: ContextVar["LaunchTrace | None"] = ContextVar("rip_launch_trace", default=None)


def launch_log_path(agent_id: str, logs_dir: Path | None = None) -> Path:
    """``get_logs_dir()/fleet/<agent>/account_launch.jsonl``."""
    if logs_dir is None:
        from config.paths import get_logs_dir
        logs_dir = get_logs_dir()
    safe = "".join(char if char.isalnum() or char in "-_" else "_" for char in str(agent_id or "")) or "agent"
    return Path(logs_dir) / "fleet" / safe / "account_launch.jsonl"


def steam_error_code(exc: BaseException) -> str:
    """Map a Steam start failure to a code. The exception text is not returned."""
    text = " ".join(str(exc).split()).lower()
    if "steam_path is empty" in text:
        return "STEAM_PATH_EMPTY"
    if "steam.exe not found" in text or "steam executable not found" in text:
        return "STEAM_PATH_NOT_FOUND"
    if "failed to start steam" in text or "exited immediately" in text:
        return "STEAM_START_FAILED"
    if "steam config is missing" in text:
        return "STEAM_CONFIG_MISSING"
    if "steam command was refused" in text:
        return "STEAM_COMMAND_REFUSED"
    return "LAUNCH_EXCEPTION"


def activate_trace(trace: "LaunchTrace") -> Token:
    return _ACTIVE.set(trace)


def reset_trace(token: Token) -> None:
    _ACTIVE.reset(token)


def active_trace() -> "LaunchTrace | None":
    return _ACTIVE.get()


def _token(value: object, allowed: frozenset[str]) -> str:
    text = str(value or "").strip()
    return text if text in allowed else ""


def _piece(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > limit or any(ord(char) < 32 for char in text):
        return ""
    lowered = text.lower()
    if any(word in lowered for word in _SECRET):
        return ""
    return text


def _exc_type(value: object) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 40:
        return ""
    if not text[0].isalpha() or any(not (char.isalnum() or char == "_") for char in text):
        return ""
    return text


class LaunchJournal:
    """One JSON line per stage. A new process reads the same file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def append(self, record: dict) -> None:
        stage = _token(record.get("stage"), STAGES)
        operation_id = _piece(record.get("operation_id"), 80)
        if not stage or not operation_id:
            return
        safe = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "operation_id": operation_id,
            "agent_id": _piece(record.get("agent_id"), 64),
            "login": _piece(record.get("login"), 64),
            "stage": stage,
            "at": _token(record.get("at"), STAGES),
            "exc_type": _exc_type(record.get("exc_type")),
            "error_code": _token(record.get("error_code"), ERROR_CODES),
        }
        if safe["stage"] != "LAUNCH_FAILED":
            safe["at"] = ""
        line = json.dumps(safe, ensure_ascii=False, sort_keys=True)
        if any(word in line.lower() for word in _SECRET):
            safe["login"] = ""
            safe["error_code"] = "LAUNCH_EXCEPTION" if safe["error_code"] else ""
            line = json.dumps(safe, ensure_ascii=False, sort_keys=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(line + "\n")
                    handle.flush()
        except OSError:
            return

    def read(self, operation_id: str) -> list[dict]:
        if not self.path.is_file():
            return []
        wanted = _piece(operation_id, 80)
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and item.get("operation_id") == wanted:
                rows.append(item)
        return rows


class LaunchTrace:
    """Stages for one operation. A terminal stage is recorded once."""

    def __init__(self, journal: LaunchJournal, operation_id: str, agent_id: str, login: str) -> None:
        self.journal = journal
        self.operation_id = operation_id
        self.agent_id = agent_id
        self.login = login
        self.last_stage = ""
        self.failed_stage = ""
        self.error_code = ""
        self.terminal = False
        self.steam_seen = False
        self.precheck_done = False

    def event(self, stage: str, *, error_code: str = "", exc_type: str = "") -> None:
        if stage not in STAGES:
            return
        if stage in {"LAUNCH_FAILED", "LAUNCH_COMPLETED"}:
            if self.terminal:
                return
            self.terminal = True
            if stage == "LAUNCH_FAILED":
                self.failed_stage = self.last_stage
        at = self.failed_stage if stage == "LAUNCH_FAILED" else ""
        if error_code in ERROR_CODES:
            self.error_code = error_code
        self.last_stage = stage
        self.journal.append({
            "operation_id": self.operation_id,
            "agent_id": self.agent_id,
            "login": self.login,
            "stage": stage,
            "at": at,
            "exc_type": exc_type,
            "error_code": error_code,
        })

    def diagnostic_stage(self) -> str:
        if self.failed_stage:
            return self.failed_stage
        return self.last_stage
