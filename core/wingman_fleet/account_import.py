"""One in-memory account import. Secrets are never written to the coordinator database."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field


def _clean(value: object, limit: int) -> str:
    text = str(value or "")
    if any(ord(char) < 32 for char in text):
        return ""
    text = text.strip()
    if not text or len(text) > limit:
        return ""
    return text


@dataclass
class _Import:
    operation_id: str
    agent_id: str
    login: str
    password: str
    shared_secret: str
    identity_secret: str
    account_name: str
    event: threading.Event = field(default_factory=threading.Event)
    state: str = "waiting"
    error: str = ""


class ImportMailbox:
    """Holds a secret only until the target agent answers or the wait expires."""

    def __init__(self, *, wait_sec: float = 8.0) -> None:
        self.wait_sec = wait_sec
        self._lock = threading.Lock()
        self._jobs: dict[str, _Import] = {}

    def request(self, payload: dict, *, reachable: bool, wait_sec: float | None = None) -> dict:
        agent_id = _clean(payload.get("agent_id"), 64)
        operation_id = _clean(payload.get("operation_id"), 80)
        login = _clean(payload.get("login"), 64)
        password = str(payload.get("password") or "")
        shared = str(payload.get("shared_secret") or "")
        identity = str(payload.get("identity_secret") or "")
        account_name = _clean(payload.get("account_name"), 64)
        if not agent_id or not operation_id or not login or not password or not shared or not identity:
            return _public(False, "Заполните логин, пароль и файл .maFile.", agent_id, login)
        if any(ord(char) < 32 for char in password + shared + identity):
            return _public(False, "Файл .maFile или пароль имеет неверный формат.", agent_id, login)
        if account_name.lower() != login.lower():
            return _public(False, "Файл .maFile относится к другому логину.", agent_id, login)
        if not reachable:
            return _public(False, "Компьютер не в сети.", agent_id, login)
        with self._lock:
            current = self._jobs.get(operation_id)
            if current is not None and (current.agent_id != agent_id or current.login.lower() != login.lower()):
                return _public(False, "Эта операция уже используется.", agent_id, login)
            if current is not None and current.state == "saved":
                return _public(True, "", agent_id, current.login)
            if current is not None and current.state == "waiting":
                job = current
            else:
                job = _Import(operation_id, agent_id, login, password, shared, identity, account_name)
                self._jobs[operation_id] = job
        job.event.wait(self.wait_sec if wait_sec is None else wait_sec)
        with self._lock:
            saved = job.state == "saved"
            error = job.error
            if job.state == "waiting":
                job.state = "expired"
                job.password = ""
                job.shared_secret = ""
                job.identity_secret = ""
                error = "Компьютер не подтвердил сохранение."
            else:
                job.password = ""
                job.shared_secret = ""
                job.identity_secret = ""
        return _public(saved, "" if saved else error or "Не удалось сохранить аккаунт.", agent_id, login)

    def offer(self, agent_id: str) -> dict | None:
        """The next secret for this agent only. Another computer cannot collect it."""
        with self._lock:
            waiting = [
                job for job in self._jobs.values()
                if job.agent_id == agent_id and job.state == "waiting" and job.password
            ]
        if not waiting:
            return None
        job = waiting[0]
        return {
            "operation_id": job.operation_id,
            "login": job.login,
            "password": job.password,
            "shared_secret": job.shared_secret,
            "identity_secret": job.identity_secret,
            "account_name": job.account_name,
        }

    def complete(self, agent_id: str, result: dict) -> None:
        operation_id = _clean(result.get("operation_id"), 80)
        with self._lock:
            job = self._jobs.get(operation_id)
            if job is None or job.agent_id != agent_id or job.state != "waiting":
                return
            job.password = ""
            job.shared_secret = ""
            job.identity_secret = ""
            if result.get("saved") is True and str(result.get("login") or "").lower() == job.login.lower():
                job.state = "saved"
                job.error = ""
            else:
                job.state = "failed"
                job.error = _safe_error(result.get("error"))
            job.event.set()


def _safe_error(value: object) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > 180:
        return "Не удалось сохранить аккаунт."
    lowered = text.lower()
    if any(word in lowered for word in ("password", "secret", "shared_secret", "identity_secret")):
        return "Не удалось сохранить аккаунт."
    return text


def _public(saved: bool, error: str, agent_id: str, login: str) -> dict:
    return {
        "ok": saved,
        "saved": saved,
        "queued": False,
        "error": error,
        "agent_id": agent_id,
        "login": login,
    }
