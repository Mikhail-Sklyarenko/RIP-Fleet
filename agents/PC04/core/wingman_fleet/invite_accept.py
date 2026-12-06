"""Arm PC-01 only after a sent invite for one operation.

The time window limits how long that arm stays open. It does not prove the
sender. Reading the mailbox job does not change the invite itself.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

WINDOW_SEC = 20.0

# Kept in step with modules.fleet_agent.invite_accept.TEMPORARY_REASONS.
# A reported temporary reason must not close the 20 second window.
TEMPORARY_REASONS = frozenset({
    "needs_second_frame",
    "button_uncertain",
    "button_moved",
    "decline_overlap",
    "card_absent",
    "no_invite_card",
    "uncalibrated_resolution",
    "capture_unusable",
    "empty_or_corrupt",
    "unreadable_frame",
    "ambiguous_invite_shape",
    "unrecognized_green_panel",
    "window_unavailable",
    "bad_frame",
    "stale_frame",
    "cursor_mismatch",
    "focus_lost",
    "bad_client_size",
    "layout_unknown",
})

_STEPS = frozenset({
    "",
    "ACCEPT_READY",
    "ACCEPT_CLICKED",
    "ACCEPT_BLOCKED",
    "ACCEPT_EXPIRED",
    "ACCEPT_CANCELLED",
    "ACCEPT_ALREADY",
})


@dataclass
class _Permit:
    operation_id: str
    follower_agent_id: str
    follower_steam_id64: str
    opened_at: float
    expires_at: float
    cancelled: bool = False
    step: str = ""
    reason: str = ""
    point: tuple[int, int] | None = None
    mode: str = "DRY_RUN"
    reported_at: float = 0.0


class AcceptPermits:
    def __init__(self, *, window_sec: float = WINDOW_SEC, clock=time.time) -> None:
        self.window_sec = window_sec
        self.clock = clock
        self._lock = threading.Lock()
        self._items: dict[str, _Permit] = {}

    def note_sent(self, mailbox, agent_id: str, result: dict, now: float) -> None:
        operation_id = _clean(result.get("operation_id"), 80)
        if not operation_id:
            return
        step = str(result.get("invite_step") or "")
        jobs = getattr(mailbox, "_jobs", None)
        job = jobs.get(operation_id) if isinstance(jobs, dict) else None
        if step != "INVITE_SENT" or job is None or getattr(job, "state", "") != "done":
            self.cancel(operation_id)
            return
        if getattr(job, "agent_id", "") != agent_id or getattr(job, "invite_step", "") != "INVITE_SENT":
            return
        follower = str(getattr(job, "follower_agent_id", "") or "")
        steam = str(getattr(job, "follower_steam_id64", "") or "")
        if not follower or not (steam.isdigit() and len(steam) == 17):
            self.cancel(operation_id)
            return
        with self._lock:
            for item in self._items.values():
                if item.follower_agent_id == follower and item.operation_id != operation_id and not item.step:
                    item.cancelled = True
            self._items[operation_id] = _Permit(
                operation_id, follower, steam, now, now + self.window_sec,
            )

    def cancel(self, operation_id: str) -> None:
        with self._lock:
            item = self._items.get(operation_id)
            if item is not None and item.step != "ACCEPT_CLICKED":
                item.cancelled = True
                item.step = "ACCEPT_CANCELLED"
                item.reason = "cancelled"
                item.reported_at = self.clock()

    def offer(self, agent_id: str, now: float) -> dict | None:
        with self._lock:
            open_items = [
                item for item in self._items.values()
                if item.follower_agent_id == agent_id and not item.cancelled and not item.step
            ]
        if not open_items:
            return None
        item = open_items[-1]
        if now < item.opened_at or now > item.expires_at:
            with self._lock:
                if not item.step:
                    item.step = "ACCEPT_EXPIRED"
                    item.reason = "window_elapsed"
                    item.reported_at = now
            return None
        return {
            "operation_id": item.operation_id,
            "follower_steam_id64": item.follower_steam_id64,
            "opened_at": item.opened_at,
            "expires_at": item.expires_at,
        }

    def complete(self, agent_id: str, result: dict, now: float) -> None:
        operation_id = _clean(result.get("operation_id"), 80)
        step = str(result.get("step") or "")
        if step not in _STEPS or not operation_id:
            return
        reason = _clean(result.get("reason"), 80)
        if step == "ACCEPT_BLOCKED" and reason in TEMPORARY_REASONS:
            return
        if result.get("terminal") is False:
            return
        with self._lock:
            item = self._items.get(operation_id)
            if item is None or item.follower_agent_id != agent_id:
                return
            if item.step == "ACCEPT_CLICKED":
                return
            item.step = step
            item.reason = _clean(result.get("reason"), 80)
            item.mode = "ACTIVE" if result.get("mode") == "ACTIVE" else "DRY_RUN"
            point = result.get("point")
            if isinstance(point, (list, tuple)) and len(point) == 2:
                item.point = (int(point[0]), int(point[1]))
            item.reported_at = now

    def status(self, agent_id: str, now: float) -> dict:
        with self._lock:
            rows = [item for item in self._items.values() if item.follower_agent_id == agent_id and item.step]
        if not rows:
            return _public("")
        item = max(rows, key=lambda row: row.reported_at or row.opened_at)
        if item.reported_at and now - item.reported_at > 6:
            return _public("")
        return _public(item.step, item.reason, item.point, item.mode)


def _public(step: str, reason: str = "", point: tuple[int, int] | None = None, mode: str = "") -> dict:
    return {
        "step": step,
        "reason": reason,
        "point": list(point or ()),
        "mode": mode if mode in {"DRY_RUN", "ACTIVE"} else "",
        "sender_verified": False,
        "same_lobby_verified": False,
    }


def _clean(value: object, limit: int) -> str:
    text = "".join(ch for ch in str(value or "") if ch.isalnum() or ch in "-_")
    return text[:limit]
