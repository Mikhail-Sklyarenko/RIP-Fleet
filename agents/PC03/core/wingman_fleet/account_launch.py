"""One in-memory Steam launch request. The coordinator never receives a password."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

_OK = frozenset({"ready", "already", "started"})
_STATUS = frozenset({"ready", "steam", "started", "already", "other", "guard", "error"})
_STAGE = frozenset({
    "LAUNCH_RECEIVED", "LAUNCH_ACCEPTED", "RUN_STARTED", "PRECHECK",
    "STEAM_START_REQUESTED", "STEAM_START_RETURNED", "STEAM_PROCESS_DETECTED",
    "LOGIN_STARTED", "LOGIN_CONFIRMED", "CS2_START_REQUESTED", "CS2_READY",
    "BIND_STARTED", "BIND_COMPLETED", "LAUNCH_FAILED", "LAUNCH_COMPLETED",
})
_CODE = frozenset({
    "ACCOUNT_NOT_IN_CATALOG", "VAULT_UNAVAILABLE", "ACCOUNT_NOT_IN_VAULT",
    "STEAM_STATE_UNKNOWN", "OTHER_ACCOUNT", "CS2_ALREADY_RUNNING",
    "WINDOWS_SESSION_UNAVAILABLE", "SIGN_IN_UNAVAILABLE",
    "STEAM_PATH_EMPTY", "STEAM_PATH_NOT_FOUND", "STEAM_START_FAILED",
    "STEAM_CONFIG_MISSING", "STEAM_COMMAND_REFUSED",
    "LOGIN_FAILED", "LOGIN_NOT_CONFIRMED",
    "CS2_NOT_RUNNING", "CS2_START_FAILED", "CS2_PROCESS_MISSING",
    "CS2_WINDOW_OCCLUDED", "CS2_PROCESS_EXITED", "CS2_MENU_UNCONFIRMED",
    "CS2_RESOLUTION_UNCONFIRMED", "BIND_FAILED", "BIND_UNCONFIRMED",
    "LAUNCH_BUSY", "LAUNCH_EXCEPTION", "LAUNCH_FAILED",
})


def _clean(value: object, limit: int) -> str:
    text = str(value or "")
    if any(ord(char) < 32 for char in text):
        return ""
    text = text.strip()
    if not text or len(text) > limit:
        return ""
    return text


def _safe_error(value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > 180:
        return "Не удалось запустить аккаунт."
    lowered = text.lower()
    if any(word in lowered for word in ("password", "secret", "shared_secret", "identity_secret", "mafile")):
        return "Не удалось запустить аккаунт."
    return text


_LOBBY_STEPS = frozenset({
    "MAIN_MENU_READY", "PREPARE_MAIN_MENU", "OPEN_PLAY", "PLAY_PAGE_READY",
    "LOBBY_INTERFACE", "CONFIRM_LOBBY", "LOBBY_READY", "WINGMAN_CONFIRMED", "WINGMAN_MAP_READY",
    "UNKNOWN", "TIMEOUT", "STOPPED",
})


def safe_launch_stage(value: object) -> str:
    text = str(value or "").strip()
    return text if text in _STAGE else ""


def safe_launch_code(value: object) -> str:
    text = str(value or "").strip()
    return text if text in _CODE else ""


def _lobby_step(value: object) -> str:
    text = str(value or "").strip()
    return text if text in _LOBBY_STEPS else ""


@dataclass
class _Launch:
    operation_id: str
    agent_id: str
    login: str
    created: float
    event: threading.Event = field(default_factory=threading.Event)
    state: str = "waiting"
    status: str = ""
    error: str = ""
    lobby_step: str = ""
    lobby_error: str = ""
    stage: str = ""
    error_code: str = ""


class LaunchMailbox:
    """Delivers a login name to one agent and waits for the observed result."""

    def __init__(self, *, wait_sec: float = 510.0, store=None) -> None:
        # 2x steam_login_timeout_sec + one identity wait + cs2 window + main menu.
        # Schema defaults: 120, 120, 90, 60. A short HTTP wait is not a failed login.
        self.wait_sec = wait_sec
        self._store = store
        self._lock = threading.Lock()
        self._jobs: dict[str, _Launch] = {}
        self._busy: dict[str, str] = {}

    def request(self, payload: dict, *, reachable: bool, wait_sec: float | None = None) -> dict:
        agent_id = _clean(payload.get("agent_id"), 64)
        operation_id = _clean(payload.get("operation_id"), 80)
        login = _clean(payload.get("login"), 64)
        if not agent_id or not operation_id or not login:
            return _public("error", "Запуск не принят.", agent_id, login, operation_id)
        if not reachable:
            return _public("error", "Компьютер не в сети.", agent_id, login, operation_id)
        with self._lock:
            current = self._jobs.get(operation_id)
            if current is not None and (current.agent_id != agent_id or current.login.lower() != login.lower()):
                return _public("error", "Эта операция уже используется.", agent_id, login, operation_id)
            if current is not None and current.state != "waiting":
                return _public(
                    current.status or "error", current.error, current.agent_id, current.login, operation_id,
                    lobby_step=current.lobby_step, lobby_error=current.lobby_error,
                    stage=current.stage, error_code=current.error_code,
                )
            if current is not None:
                job = current
            else:
                owner = self._busy.get(agent_id)
                if owner and owner != operation_id:
                    return _public("error", "На этом компьютере уже выполняется запуск.", agent_id, login, operation_id)
                job = _Launch(operation_id, agent_id, login, time.monotonic())
                self._jobs[operation_id] = job
                self._busy[agent_id] = operation_id
        job.event.wait(self.wait_sec if wait_sec is None else wait_sec)
        with self._lock:
            if job.state == "waiting":
                job.state = "expired"
                job.status = "error"
                job.error = "Компьютер не подтвердил запуск."
                if self._busy.get(job.agent_id) == job.operation_id:
                    self._busy.pop(job.agent_id, None)
            return _public(
                job.status or "error", job.error, job.agent_id, job.login, job.operation_id,
                lobby_step=job.lobby_step, lobby_error=job.lobby_error,
                stage=job.stage, error_code=job.error_code,
            )

    def offer(self, agent_id: str) -> dict | None:
        """The waiting login for this agent only. An expired request is not offered again."""
        with self._lock:
            waiting = [
                job for job in self._jobs.values()
                if job.agent_id == agent_id and job.state == "waiting"
            ]
        if not waiting:
            return None
        job = waiting[0]
        return {"operation_id": job.operation_id, "login": job.login}

    def complete(self, agent_id: str, result: dict) -> None:
        operation_id = _clean(result.get("operation_id"), 80)
        saved = None
        with self._lock:
            job = self._jobs.get(operation_id)
            if job is None or job.agent_id != agent_id or job.state not in {"waiting", "expired"}:
                return
            status = str(result.get("status") or "")
            if status not in _STATUS:
                status = "error"
            login = str(result.get("login") or "")
            if login.lower() != job.login.lower():
                status = "error"
            job.status = status
            job.error = "" if status in _OK else _safe_error(result.get("error"))
            job.stage = safe_launch_stage(result.get("stage"))
            job.error_code = "" if status in _OK else safe_launch_code(result.get("error_code"))
            job.lobby_step = _lobby_step(result.get("lobby_step"))
            raw_lobby = str(result.get("lobby_error") or "").strip()
            if job.lobby_step == "LOBBY_READY" or not raw_lobby:
                job.lobby_error = ""
            else:
                job.lobby_error = _safe_error(raw_lobby)
            job.state = "done"
            if self._busy.get(agent_id) == operation_id:
                self._busy.pop(agent_id, None)
            job.event.set()
            saved = (job.agent_id, job.operation_id, job.status, job.stage, job.error_code)
        self._remember(saved)


    def _remember(self, saved: tuple[str, str, str, str, str] | None) -> None:
        store = getattr(self, "_store", None)
        writer = getattr(store, "remember_account_launch", None)
        if saved is None or not callable(writer):
            return
        agent_id, operation_id, status, stage, error_code = saved
        writer(agent_id, operation_id, status, stage, error_code)


def _public(status: str, error: str, agent_id: str, login: str, operation_id: str,
            lobby_step: str = "", lobby_error: str = "", stage: str = "", error_code: str = "") -> dict:
    if status not in _STATUS:
        status = "error"
    confirmed = status in _OK
    step = _lobby_step(lobby_step)
    return {
        "ok": confirmed,
        "status": status,
        "error": "" if confirmed else (error or "Не удалось запустить аккаунт."),
        "agent_id": agent_id,
        "login": login,
        "operation_id": operation_id,
        "stage": "" if confirmed else safe_launch_stage(stage),
        "error_code": "" if confirmed else safe_launch_code(error_code),
        "lobby_step": step,
        "lobby_error": "" if step == "LOBBY_READY" else (lobby_error or ""),
    }
