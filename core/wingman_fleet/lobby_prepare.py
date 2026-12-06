"""One in-memory lobby-prepare request. It does not start Steam or CS2."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

_STEPS = frozenset({
    "MAIN_MENU_READY", "PREPARE_MAIN_MENU", "OPEN_PLAY", "PLAY_PAGE_READY",
    "LOBBY_INTERFACE", "CONFIRM_LOBBY", "LOBBY_READY", "WINGMAN_CONFIRMED", "WINGMAN_MAP_READY",
    "UNKNOWN", "TIMEOUT", "STOPPED",
})


def _clean(value: object, limit: int) -> str:
    text = str(value or "")
    if any(ord(char) < 32 for char in text):
        return ""
    text = text.strip()
    if not text or len(text) > limit:
        return ""
    return text


def _step(value: object) -> str:
    text = str(value or "").strip()
    return text if text in _STEPS else ""


def _safe_error(value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > 180:
        return "Не удалось подготовить лобби."
    lowered = text.lower()
    if any(word in lowered for word in ("password", "secret", "shared_secret", "identity_secret", "mafile")):
        return "Не удалось подготовить лобби."
    return text


@dataclass
class _Job:
    operation_id: str
    agent_id: str
    login: str
    created: float
    event: threading.Event = field(default_factory=threading.Event)
    state: str = "waiting"
    lobby_step: str = ""
    lobby_error: str = ""


class LobbyMailbox:
    """Delivers a lobby-prepare request to one agent and waits for the visual result."""

    def __init__(self, *, wait_sec: float = 90.0) -> None:
        self.wait_sec = wait_sec
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        self._busy: dict[str, str] = {}

    def request(self, payload: dict, *, reachable: bool, wait_sec: float | None = None) -> dict:
        agent_id = _clean(payload.get("agent_id"), 64)
        operation_id = _clean(payload.get("operation_id"), 80)
        login = _clean(payload.get("login"), 64)
        if not agent_id or not operation_id or not login:
            return _public("", "Подготовка лобби не принята.", agent_id, login, operation_id)
        if not reachable:
            return _public("", "Компьютер не в сети.", agent_id, login, operation_id)
        with self._lock:
            current = self._jobs.get(operation_id)
            if current is not None and (current.agent_id != agent_id or current.login.lower() != login.lower()):
                return _public("", "Эта операция уже используется.", agent_id, login, operation_id)
            if current is not None and current.state != "waiting":
                return _public(current.lobby_step, current.lobby_error, current.agent_id, current.login, operation_id)
            if current is not None:
                job = current
            else:
                owner = self._busy.get(agent_id)
                if owner and owner != operation_id:
                    return _public("", "На этом компьютере уже готовится лобби.", agent_id, login, operation_id)
                job = _Job(operation_id, agent_id, login, time.monotonic())
                self._jobs[operation_id] = job
                self._busy[agent_id] = operation_id
        job.event.wait(self.wait_sec if wait_sec is None else wait_sec)
        with self._lock:
            if job.state == "waiting":
                job.state = "expired"
                job.lobby_step = "TIMEOUT"
                job.lobby_error = "Компьютер не подтвердил подготовку лобби."
                if self._busy.get(job.agent_id) == job.operation_id:
                    self._busy.pop(job.agent_id, None)
            return _public(job.lobby_step, job.lobby_error, job.agent_id, job.login, job.operation_id)

    def offer(self, agent_id: str) -> dict | None:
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
        with self._lock:
            job = self._jobs.get(operation_id)
            if job is None or job.agent_id != agent_id or job.state not in {"waiting", "expired"}:
                return
            login = str(result.get("login") or "")
            if login.lower() != job.login.lower():
                job.lobby_step = "STOPPED"
                job.lobby_error = "Не удалось подготовить лобби."
            else:
                job.lobby_step = _step(result.get("lobby_step")) or "STOPPED"
                raw = str(result.get("lobby_error") or "").strip()
                if job.lobby_step == "LOBBY_READY" or not raw:
                    job.lobby_error = ""
                else:
                    job.lobby_error = _safe_error(raw)
            job.state = "done"
            if self._busy.get(agent_id) == operation_id:
                self._busy.pop(agent_id, None)
            job.event.set()


def _public(step: str, error: str, agent_id: str, login: str, operation_id: str) -> dict:
    named = _step(step)
    ready = named == "LOBBY_READY"
    return {
        "ok": ready,
        "lobby_step": named,
        "lobby_error": "" if ready else (error or "Не удалось подготовить лобби."),
        "agent_id": agent_id,
        "login": login,
        "operation_id": operation_id,
    }
