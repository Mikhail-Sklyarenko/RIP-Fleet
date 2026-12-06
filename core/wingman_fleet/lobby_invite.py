"""One lobby-invite request. The friend code is computed here and is not logged."""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field

from modules.fleet_agent.cs2_friend_code import decode_cs2_friend_code, encode_cs2_friend_code

FAILED = "FAILED"
INVITE_SENT = "INVITE_SENT"
INVITE_UNCONFIRMED = "INVITE_UNCONFIRMED"

_STEPS = frozenset({
    "WINGMAN_MAP_READY",
    "INVITE_SEARCH_OPEN",
    "TARGET_FOUND",
    "TARGET_CARD_OPEN",
    INVITE_SENT,
    INVITE_UNCONFIRMED,
    FAILED,
})
_CODE = re.compile(r"[A-Z0-9]{5}-[A-Z0-9]{4}")
_STEAM = re.compile(r"\d{17}")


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
        return "Не удалось отправить приглашение."
    if _CODE.search(text.upper()) or _STEAM.search(text):
        return "Не удалось отправить приглашение."
    lowered = text.lower()
    if any(word in lowered for word in ("password", "secret", "shared_secret", "identity_secret", "mafile")):
        return "Не удалось отправить приглашение."
    return text


def resolve_invite(store, payload: dict) -> dict:
    """Build the agent payload from verified catalog rows. A supplied code is ignored."""
    agent_id = _clean(payload.get("agent_id"), 64)
    operation_id = _clean(payload.get("operation_id"), 80)
    leader_login = _clean(payload.get("leader_login") or payload.get("login"), 64)
    follower_agent = _clean(payload.get("follower_agent_id"), 64)
    follower_login = _clean(payload.get("follower_login"), 64)
    base = {
        "agent_id": agent_id,
        "operation_id": operation_id,
        "leader_login": leader_login,
        "follower_agent_id": follower_agent,
        "follower_login": follower_login,
    }
    if not agent_id or not operation_id or not leader_login or not follower_agent or not follower_login:
        return {**base, "error": "Приглашение не принято."}
    if agent_id == follower_agent and leader_login.lower() == follower_login.lower():
        return {**base, "error": "Нельзя пригласить тот же аккаунт."}
    try:
        leader = _verified(store, agent_id, leader_login)
        follower = _verified(store, follower_agent, follower_login)
    except sqlite3.Error:
        return {**base, "error": "Каталог аккаунтов недоступен."}
    if leader is None:
        return {**base, "error": "Аккаунт лидера не подтверждён."}
    if follower is None:
        return {**base, "error": "Аккаунт напарника не подтверждён."}
    code = encode_cs2_friend_code(follower)
    if not _code_matches(code, follower):
        return {**base, "error": "Код друга напарника не вычислен."}
    return {
        **base,
        "leader_steam_id64": leader,
        "follower_steam_id64": follower,
        "friend_code": code,
    }


def _code_matches(code: str, steam: str) -> bool:
    supplied = str(code or "").strip().upper()
    if not supplied or encode_cs2_friend_code(steam) != supplied:
        return False
    return decode_cs2_friend_code(supplied) == steam


def _verified(store, agent_id: str, login: str) -> str | None:
    rows = store.db.execute(
        "SELECT steam_id64, binding_status, login, display_name FROM catalog_cache "
        "WHERE agent_id=?",
        (agent_id,),
    ).fetchall()
    wanted = login.strip().lower()
    found: list[str] = []
    for row in rows:
        steam = str(row[0] or "")
        binding = str(row[1] or "")
        stored_login = str(row[2] or "").strip().lower()
        display = str(row[3] or "").strip().lower()
        name = stored_login or display
        if name != wanted or binding != "verified":
            continue
        if _code_matches(encode_cs2_friend_code(steam), steam) and steam not in found:
            found.append(steam)
    if len(found) != 1:
        return None
    return found[0]


@dataclass
class _Job:
    operation_id: str
    agent_id: str
    leader_login: str
    follower_agent_id: str
    follower_login: str
    leader_steam_id64: str
    follower_steam_id64: str
    friend_code: str
    created: float
    event: threading.Event = field(default_factory=threading.Event)
    state: str = "waiting"
    invite_step: str = ""
    invite_error: str = ""


class InviteMailbox:
    """Delivers one invite to the leader's computer.

    One operation id sends at most once. A finished attempt, whatever its
    result, does not block a later operation. A computer runs only one at a time.
    """

    def __init__(self, store, *, wait_sec: float = 120.0) -> None:
        self.store = store
        self.wait_sec = wait_sec
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        self._busy: dict[str, str] = {}

    def request(self, payload: dict, *, reachable: bool, wait_sec: float | None = None,
                defer: bool = False) -> dict:
        resolved = resolve_invite(self.store, payload)
        agent_id = str(resolved.get("agent_id") or "")
        operation_id = str(resolved.get("operation_id") or "")
        leader = str(resolved.get("leader_login") or "")
        follower = str(resolved.get("follower_login") or "")
        if resolved.get("error"):
            return _public(FAILED, str(resolved["error"]), agent_id, leader, follower, operation_id)
        if not reachable:
            return _public(FAILED, "Компьютер не в сети.", agent_id, leader, follower, operation_id)
        steam = str(resolved.get("follower_steam_id64") or "")
        with self._lock:
            current = self._jobs.get(operation_id)
            if current is not None and (
                current.agent_id != agent_id or current.leader_login.lower() != leader.lower()
                or current.follower_login.lower() != follower.lower()
            ):
                return _public(FAILED, "Эта операция уже используется.", agent_id, leader, follower, operation_id)
            if current is not None and current.state != "waiting":
                return _public(
                    current.invite_step, current.invite_error, current.agent_id,
                    current.leader_login, current.follower_login, operation_id,
                )
            if current is not None:
                job = current
            else:
                owner = self._busy.get(agent_id)
                if owner and owner != operation_id:
                    return _public(FAILED, "На этом компьютере уже отправляется приглашение.", agent_id, leader, follower, operation_id)
                job = _Job(
                    operation_id, agent_id, leader, str(resolved["follower_agent_id"]), follower,
                    str(resolved["leader_steam_id64"]), steam, str(resolved["friend_code"]),
                    time.monotonic(),
                )
                self._jobs[operation_id] = job
                self._busy[agent_id] = operation_id
        if defer:
            return {"ok": True, "queued": True, "operation_id": operation_id}
        job.event.wait(self.wait_sec if wait_sec is None else wait_sec)
        with self._lock:
            if job.state == "waiting":
                job.state = "expired"
                job.invite_step = FAILED
                job.invite_error = "Компьютер не подтвердил отправку приглашения."
                if self._busy.get(job.agent_id) == job.operation_id:
                    self._busy.pop(job.agent_id, None)
            return _public(
                job.invite_step, job.invite_error, job.agent_id,
                job.leader_login, job.follower_login, job.operation_id,
            )

    def poll(self, operation_id: str) -> dict | None:
        """Nonblocking view for the existing Coordinator tick."""
        with self._lock:
            job = self._jobs.get(operation_id)
            if job is None:
                return None
            if job.state == "waiting":
                return {"ok": True, "queued": True, "operation_id": operation_id}
            return _public(job.invite_step, job.invite_error, job.agent_id,
                           job.leader_login, job.follower_login, operation_id)

    def cancel(self, operation_id: str) -> None:
        with self._lock:
            job = self._jobs.get(operation_id)
            if job is not None:
                job.state, job.invite_step = "cancelled", FAILED
                job.invite_error = "Отправка приглашения остановлена."
                if self._busy.get(job.agent_id) == operation_id:
                    self._busy.pop(job.agent_id, None)
                job.event.set()

    def offer(self, agent_id: str) -> dict | None:
        with self._lock:
            waiting = [
                job for job in self._jobs.values()
                if job.agent_id == agent_id and job.state == "waiting"
            ]
        if not waiting:
            return None
        job = waiting[0]
        return {
            "operation_id": job.operation_id,
            "leader_login": job.leader_login,
            "leader_steam_id64": job.leader_steam_id64,
            "follower_agent_id": job.follower_agent_id,
            "follower_login": job.follower_login,
            "follower_steam_id64": job.follower_steam_id64,
            "friend_code": job.friend_code,
        }

    def complete(self, agent_id: str, result: dict) -> None:
        operation_id = _clean(result.get("operation_id"), 80)
        with self._lock:
            job = self._jobs.get(operation_id)
            if job is None or job.agent_id != agent_id or job.state not in {"waiting", "expired"}:
                return
            leader = str(result.get("leader_login") or "")
            follower = str(result.get("follower_login") or "")
            if leader.lower() != job.leader_login.lower() or follower.lower() != job.follower_login.lower():
                job.invite_step = FAILED
                job.invite_error = "Приглашение не совпало с выбранной парой."
            else:
                job.invite_step = _step(result.get("invite_step")) or FAILED
                raw = str(result.get("invite_error") or "").strip()
                if job.invite_step == INVITE_SENT or not raw:
                    job.invite_error = ""
                else:
                    job.invite_error = _safe_error(raw)
            job.state = "done"
            if self._busy.get(agent_id) == operation_id:
                self._busy.pop(agent_id, None)
            job.event.set()


def _public(step: str, error: str, agent_id: str, leader: str, follower: str, operation_id: str) -> dict:
    named = _step(step)
    sent = named == INVITE_SENT
    return {
        "ok": sent,
        "invite_step": named or FAILED,
        "invite_error": "" if sent else (error or "Не удалось отправить приглашение."),
        "agent_id": agent_id,
        "leader_login": leader,
        "follower_login": follower,
        "operation_id": operation_id,
    }
