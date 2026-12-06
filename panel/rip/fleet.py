"""One reading of a fleet snapshot: who is registered, who is reachable, who is assigned.

An agent id is never treated as a computer number. This module does not read
files, open a coordinator, or send a command.
"""
from __future__ import annotations

from dataclasses import dataclass

OPERATOR_COMMANDS = ("screenshot", "restart_cs2", "restart_steam", "safe_stop")
DANGEROUS_COMMANDS = frozenset({"restart_cs2", "restart_steam", "safe_stop"})
COMMAND_DEADLINE_SEC = 240.0
_CONFIRMED = frozenset({"steam_local", "gsi"})
_COMMAND_LABELS = {
    "screenshot": "Скриншот",
    "restart_cs2": "Перезапуск CS2",
    "restart_steam": "Перезапуск Steam",
    "safe_stop": "Безопасная остановка операции",
}


@dataclass(frozen=True)
class SlotFact:
    slot: int
    agent_id: str
    steam_id64: str
    display_name: str
    pair_id: str
    role: str


@dataclass(frozen=True)
class AgentFact:
    agent_id: str
    link: str
    slots: tuple[int, ...]
    ambiguous: bool

    @property
    def assigned(self) -> bool:
        return bool(self.slots) and not self.ambiguous

    @property
    def fresh(self) -> bool:
        return self.link == "healthy"


def slots_of(source: dict) -> dict[int, SlotFact]:
    found = {}
    for item in source.get("slots") or []:
        try:
            slot = int(item.get("slot"))
        except (TypeError, ValueError, AttributeError):
            continue
        if slot not in {1, 2, 3, 4}:
            continue
        found[slot] = SlotFact(
            slot,
            str(item.get("agent_id") or ""),
            str(item.get("steam_id64") or ""),
            str(item.get("display_name") or ""),
            str(item.get("pair_id") or ("pair-1" if slot <= 2 else "pair-2")),
            str(item.get("role") or ("leader" if slot in {1, 3} else "follower")),
        )
    for slot in (1, 2, 3, 4):
        found.setdefault(slot, SlotFact(slot, "", "", "", "pair-1" if slot <= 2 else "pair-2",
                                         "leader" if slot in {1, 3} else "follower"))
    return found


def agent_slots(source: dict) -> dict[str, tuple[int, ...]]:
    """Roster links only. The same id in two slots is a conflict, not a guess."""
    grouped: dict[str, list[int]] = {}
    for fact in slots_of(source).values():
        if fact.agent_id:
            grouped.setdefault(fact.agent_id, []).append(fact.slot)
    return {agent_id: tuple(sorted(slots)) for agent_id, slots in grouped.items()}


def registered_agents(source: dict) -> dict[str, AgentFact]:
    """Agents the coordinator has actually reported. Empty slots do not hide them."""
    links = agent_slots(source)
    agents = source.get("agents") or {}
    out = {}
    if not isinstance(agents, dict):
        return out
    for agent_id, observed in agents.items():
        name = str(agent_id or "")
        if not name or not isinstance(observed, dict):
            continue
        slots = links.get(name, ())
        out[name] = AgentFact(name, str(observed.get("link") or ""), slots, len(slots) > 1)
    return out


def unassigned_agent_ids(source: dict) -> tuple[str, ...]:
    return tuple(
        agent.agent_id for agent in registered_agents(source).values() if not agent.slots
    )


def run_agent_ids(source: dict) -> set[str] | None:
    """Agents of the active run, or None when the snapshot has no run membership."""
    run_id = str(source.get("run_id") or "")
    state = str(source.get("run_state") or "")
    if not run_id or state in {"", "idle"}:
        return set()
    found: set[str] = set()
    for pair in source.get("pairs") or []:
        if not isinstance(pair, dict):
            continue
        for side in ("leader", "follower"):
            item = pair.get(side) or {}
            if isinstance(item, dict) and item.get("agent_id"):
                found.add(str(item["agent_id"]))
    return found if found else None


def command_decision(source: dict, agent_id: str, command: str) -> tuple[bool, str]:
    """Whether the existing operator API can accept this command for this agent."""
    if command not in OPERATOR_COMMANDS:
        return False, "Такой команды у Coordinator нет."
    if not agent_id:
        return False, "Нет агента, которому можно отправить команду."
    if not source.get("coordinator_running"):
        return False, "Coordinator недоступен."
    agents = registered_agents(source)
    fact = agents.get(agent_id)
    if fact is None:
        return False, "Агент не зарегистрирован."
    if fact.ambiguous:
        return False, "Назначение неоднозначно: агент указан в нескольких слотах."
    if fact.link != "healthy":
        return False, "Нет свежей связи с агентом."
    members = run_agent_ids(source)
    if members is None:
        return False, "Состав текущей операции неизвестен. Команда не отправляется."
    if not members:
        return False, "Нет активной операции. Coordinator принимает команду только для агента текущего запуска."
    if agent_id not in members:
        return False, "Агент не входит в текущую операцию."
    if command in {"restart_cs2", "restart_steam"} and str(source.get("run_state") or "") == "in_match":
        return False, "Перезапуск во время матча запрещён. Сначала нужна безопасная остановка."
    return True, ""


def command_label(command: str) -> str:
    return _COMMAND_LABELS.get(command, command)


def command_confirm(command: str, agent_id: str) -> str:
    who = agent_id or "выбранный агент"
    if command == "restart_cs2":
        return f"Перезапустить CS2 на {who}? CS2 будет закрыта и запущена снова. Текущая игра прервётся."
    if command == "restart_steam":
        return f"Перезапустить Steam на {who}? Steam и CS2 будут закрыты и запущены снова."
    if command == "safe_stop":
        return (
            f"Безопасно остановить операцию на {who}? AgentService, Steam и CS2 не завершаются. "
            "Повторный допуск к игре в этом запуске для этого агента блокируется."
        )
    return ""


def public_commands(rows) -> list[dict]:
    """Keep command status. Drop paths, evidence and anything that could carry a secret."""
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        result = row.get("result") if isinstance(row.get("result"), dict) else None
        public = None
        if result is not None:
            public = {
                "status": str(result.get("status") or ""),
                "reason": _public_text(result.get("reason")),
            }
        out.append({
            "command_id": str(row.get("command_id") or ""),
            "agent_id": str(row.get("agent_id") or ""),
            "type": str(row.get("type") or ""),
            "status": str(row.get("status") or ""),
            "issued_at": _number(row.get("issued_at")),
            "result": public,
        })
    return out


def interpret_command(row: dict) -> tuple[str, str]:
    """Map one stored command row to a panel phase. Pending is not completion."""
    status = str(row.get("status") or "")
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    result_status = str((result or {}).get("status") or status)
    reason = _public_text((result or {}).get("reason"))
    phase = {
        "pending": "waiting",
        "accepted": "waiting",
        "completed": "completed",
        "already_applied": "completed",
        "rejected": "rejected",
        "failed": "failed",
        "expired": "timeout",
        "unconfirmed": "unknown",
    }.get(result_status, "")
    if not phase:
        return "unknown", "Результат неизвестен"
    return phase, reason


def steam_known(value: str) -> bool:
    return bool(value) and str(value).isdigit() and len(str(value)) == 17


def heartbeat_age(observed: dict | None) -> float | None:
    """Age of the last accepted heartbeat. This is not the age of the Steam proof."""
    if not isinstance(observed, dict) or observed.get("seen_ago") is None:
        return None
    try:
        return float(observed.get("seen_ago"))
    except (TypeError, ValueError):
        return None


def steam_source_age(observed: dict | None) -> float | None:
    """How old the SteamID64 measurement is.

    A local Steam reading travels inside the heartbeat, so its age is the heartbeat age.
    A GSI reading also carries its own packet age. An unknown age is not a fresh proof.
    """
    beat = heartbeat_age(observed)
    if beat is None or not isinstance(observed, dict):
        return None
    identity = str(observed.get("identity") or "")
    if identity == "steam_local":
        return beat
    if identity == "gsi":
        if observed.get("gsi_age") is None:
            return None
        try:
            return beat + float(observed.get("gsi_age"))
        except (TypeError, ValueError):
            return None
    return None


def identity_is_current(observed: dict | None) -> bool:
    """A SteamID64 confirms an account only while the heartbeat and the source are fresh."""
    if not isinstance(observed, dict) or str(observed.get("link") or "") != "healthy":
        return False
    if str(observed.get("identity") or "") not in _CONFIRMED:
        return False
    if not steam_known(str(observed.get("steam_id64") or "")):
        return False
    age = steam_source_age(observed)
    return age is not None and 0 <= age <= 3.0


def identity_matches(entry_steam: str, observed: dict | None) -> bool | None:
    """True, False, or None when the snapshot cannot decide."""
    if not isinstance(observed, dict):
        return None
    identity = str(observed.get("identity") or "")
    found = str(observed.get("steam_id64") or "")
    if identity == "mismatch":
        return False
    if identity in _CONFIRMED and steam_known(found) and steam_known(entry_steam) and found != entry_steam:
        return False
    if identity in _CONFIRMED and steam_known(found) and (not steam_known(entry_steam) or found == entry_steam):
        return True
    return None


def _public_text(value) -> str:
    text = " ".join(str(value or "").split())
    lowered = text.lower()
    if not text or any(mark in lowered for mark in ("token", "secret", "password", "bearer")):
        return ""
    if "\\" in text or "/" in text:
        return ""
    return text[:180]


def _number(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
