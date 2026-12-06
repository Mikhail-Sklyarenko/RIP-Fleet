"""Track operator commands that the panel itself has sent.

The coordinator's HTTP response does not prove the agent finished the command.
A lost request is not sent again by itself.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from panel.rip.fleet import COMMAND_DEADLINE_SEC, interpret_command

PHASE_TEXT = {
    "prepared": "Команда подготовлена",
    "sending": "Отправляется",
    "waiting": "Ожидает выполнения",
    "completed": "Выполнена",
    "rejected": "Отклонена",
    "failed": "Завершилась ошибкой",
    "timeout": "Истекло время ожидания",
    "unknown": "Результат неизвестен",
}
_OPEN = frozenset({"prepared", "sending", "waiting"})
_TERMINAL = frozenset({"completed", "rejected", "failed", "timeout", "unknown"})


@dataclass
class TrackedCommand:
    local_id: str
    agent_id: str
    command: str
    phase: str = "prepared"
    command_id: str = ""
    detail: str = ""
    started_at: float = 0.0
    sent: bool = False


@dataclass
class CommandDesk:
    clock: callable = time.time
    tracks: dict[str, TrackedCommand] = field(default_factory=dict)

    def blocking(self, agent_id: str, command: str) -> TrackedCommand | None:
        for track in self.tracks.values():
            if track.agent_id == agent_id and track.command == command and track.phase in _OPEN:
                return track
        return None

    def latest(self, agent_id: str) -> TrackedCommand | None:
        found = [track for track in self.tracks.values() if track.agent_id == agent_id]
        if not found:
            return None
        return max(found, key=lambda track: track.started_at)

    def prepare(self, agent_id: str, command: str) -> TrackedCommand:
        track = TrackedCommand(uuid.uuid4().hex, agent_id, command, started_at=self.clock())
        self.tracks[track.local_id] = track
        return track

    def mark_sending(self, local_id: str) -> None:
        track = self.tracks.get(local_id)
        if track is not None and track.phase == "prepared":
            track.phase = "sending"
            track.sent = True

    def accept(self, local_id: str, command_id: str = "") -> None:
        track = self.tracks.get(local_id)
        if track is None or track.phase not in _OPEN:
            return
        track.phase = "waiting"
        track.sent = True
        track.command_id = command_id or track.command_id
        track.detail = ""

    def reject(self, local_id: str, detail: str) -> None:
        self._close(local_id, "rejected", detail)

    def fail(self, local_id: str, detail: str) -> None:
        self._close(local_id, "failed", detail)

    def unknown(self, local_id: str, detail: str) -> None:
        self._close(local_id, "unknown", detail)

    def observe(self, rows: list[dict], *, lost_agents: set[str] | None = None) -> None:
        """Fold coordinator command rows into tracks. A dropped link does not resend."""
        now = self.clock()
        lost = lost_agents or set()
        claimed = {track.command_id for track in self.tracks.values() if track.command_id}
        by_id = {str(row.get("command_id") or ""): row for row in rows if isinstance(row, dict)}
        for track in self.tracks.values():
            if track.phase not in {"sending", "waiting"}:
                continue
            row = by_id.get(track.command_id) if track.command_id else None
            if row is None and track.phase == "waiting" and not track.command_id:
                row = self._match(track, rows, claimed)
                if row is not None:
                    track.command_id = str(row.get("command_id") or "")
                    claimed.add(track.command_id)
            if row is None:
                if track.phase == "waiting" and now - track.started_at >= COMMAND_DEADLINE_SEC:
                    track.phase = "timeout"
                    track.detail = "Агент не прислал результат. Повторно команда не отправлена."
                elif track.agent_id in lost and track.phase == "waiting":
                    track.detail = "Связь пропала. Прежняя команда не отправляется повторно."
                continue
            phase, reason = interpret_command(row)
            if phase in _TERMINAL:
                track.phase = phase
                track.detail = reason
            elif phase == "waiting":
                track.phase = "waiting"

    def text(self, track: TrackedCommand | None) -> str:
        if track is None:
            return "Команд из этой панели ещё не было."
        label = PHASE_TEXT.get(track.phase, "Результат неизвестен")
        if track.detail:
            return f"{label}. {track.detail}"
        return label

    def _close(self, local_id: str, phase: str, detail: str) -> None:
        track = self.tracks.get(local_id)
        if track is None or track.phase not in _OPEN:
            return
        track.phase = phase
        track.detail = detail

    def _match(self, track: TrackedCommand, rows: list[dict], claimed: set[str]) -> dict | None:
        candidates = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            command_id = str(row.get("command_id") or "")
            if command_id in claimed:
                continue
            if str(row.get("agent_id") or "") != track.agent_id or str(row.get("type") or "") != track.command:
                continue
            try:
                issued = float(row.get("issued_at") or 0)
            except (TypeError, ValueError):
                issued = 0
            if issued and issued + 2 < track.started_at:
                continue
            candidates.append(row)
        if not candidates:
            return None
        return max(candidates, key=lambda row: float(row.get("issued_at") or 0))
