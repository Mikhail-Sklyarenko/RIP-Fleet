"""Prepare an account assignment without writing the roster or the catalog.

The live coordinator has no remote prepare/commit/release call. The in-process
book also demands four slots and opens the production database. This desk keeps
the operator's choice and reports that limit instead of editing files.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from panel.rip.accounts import AccountRow, assess_assignment
from panel.rip.fleet import COMMAND_DEADLINE_SEC

ASSIGNMENT_BLOCKER = (
    "Назначение не отправлено. Протокол PREPARE, COMMIT и RELEASE записывает AssignmentBook "
    "только у координатора в этом процессе и требует четыре слота. "
    "Удалённый Coordinator не принимает такое назначение. "
    "Прямая запись roster и баз отключена. "
    "Для пары PC-01 и PC-02 слоты PC-03 и PC-04 не обязательны, но действующий протокол их требует."
)


def refuse_assignment(_action: str, _plan: dict) -> dict:
    """Do not queue a write. A refused call is not a completed assignment."""
    return {"ok": False, "queued": False, "error": ASSIGNMENT_BLOCKER}


@dataclass
class AssignmentTrack:
    local_id: str
    action: str
    account_key: str
    slot: int
    phase: str = "prepared"
    detail: str = ""
    started_at: float = 0.0


@dataclass
class AssignmentDesk:
    clock: callable = time.time
    tracks: dict[str, AssignmentTrack] = field(default_factory=dict)

    def latest(self) -> AssignmentTrack | None:
        if not self.tracks:
            return None
        return max(self.tracks.values(), key=lambda track: track.started_at)

    def current(self) -> AssignmentTrack | None:
        open_phases = {"prepared", "sending", "waiting"}
        found = [track for track in self.tracks.values() if track.phase in open_phases]
        if not found:
            return None
        return max(found, key=lambda track: track.started_at)

    def blocking(self) -> bool:
        return any(track.phase in {"sending", "waiting"} for track in self.tracks.values())

    def prepare(self, source: dict, row: AccountRow, slot: int) -> AssignmentTrack:
        if self.blocking():
            return self.current()
        allowed, reason = assess_assignment(source, row, slot)
        track = AssignmentTrack(uuid.uuid4().hex, "prepare", row.key, slot, started_at=self.clock())
        self.tracks[track.local_id] = track
        if not allowed:
            track.phase = "rejected"
            track.detail = reason
            return track
        track.phase = "prepared"
        track.detail = f"{row.name} подготовлен для PC-0{slot}. Запись ещё не выполнена."
        return track

    def cancel_local(self) -> None:
        track = self.current()
        if track is not None and track.phase == "prepared":
            track.phase = "rejected"
            track.detail = "Подготовка отменена. Запись не выполнялась."

    def begin(self, action: str) -> AssignmentTrack | None:
        track = self.current()
        if track is None or track.phase != "prepared" or self.blocking():
            return None
        track.action = action
        track.phase = "sending"
        track.started_at = self.clock()
        return track

    def accept(self, local_id: str) -> None:
        track = self.tracks.get(local_id)
        if track is not None and track.phase in {"sending", "prepared"}:
            track.phase = "waiting"
            track.detail = "Ожидает выполнения. Ответ о приёме ещё не означает, что назначение сохранено."

    def reject(self, local_id: str, detail: str) -> None:
        self._close(local_id, "rejected", detail)

    def fail(self, local_id: str, detail: str) -> None:
        self._close(local_id, "failed", detail)

    def unknown(self, local_id: str, detail: str) -> None:
        self._close(local_id, "unknown", detail)

    def finish(self, local_id: str, phase: str, detail: str = "") -> None:
        if phase in {"completed", "failed", "rejected", "timeout", "unknown"}:
            self._close(local_id, phase, detail)

    def poll(self) -> None:
        now = self.clock()
        for track in self.tracks.values():
            if track.phase == "waiting" and now - track.started_at >= COMMAND_DEADLINE_SEC:
                track.phase = "timeout"
                track.detail = "Истекло время ожидания. Повторно назначение не отправлено."

    def text(self, track: AssignmentTrack | None) -> str:
        if track is None:
            return "Назначение из этой панели ещё не готовилось."
        labels = {
            "prepared": "Команда подготовлена",
            "sending": "Отправляется",
            "waiting": "Ожидает выполнения",
            "completed": "Выполнена",
            "rejected": "Отклонена",
            "failed": "Завершилась ошибкой",
            "timeout": "Истекло время ожидания",
            "unknown": "Результат неизвестен",
        }
        label = labels.get(track.phase, "Результат неизвестен")
        return f"{label}. {track.detail}" if track.detail else label

    def _close(self, local_id: str, phase: str, detail: str) -> None:
        track = self.tracks.get(local_id)
        if track is None or track.phase not in {"prepared", "sending", "waiting"}:
            return
        track.phase = phase
        track.detail = detail
