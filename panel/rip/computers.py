"""Computers page model. It only formats a snapshot already read by the panel."""
from __future__ import annotations

from dataclasses import dataclass

from panel.rip.commands import PHASE_TEXT
from panel.rip.fleet import (
    DANGEROUS_COMMANDS, OPERATOR_COMMANDS, AgentFact, SlotFact, agent_slots, command_confirm,
    command_decision, command_label, identity_matches, interpret_command, registered_agents,
    slots_of, steam_known, steam_source_age, unassigned_agent_ids,
)

_ROLE = {"leader": "лидер", "follower": "участник"}
_LINK = {"healthy": "на связи", "suspect": "heartbeat устарел", "offline": "нет связи"}
_IDENTITY = {
    "steam_local": "локальный Steam",
    "gsi": "GSI",
    "unconfirmed": "не подтверждена",
    "mismatch": "не совпадает",
}


@dataclass(frozen=True)
class CommandOffer:
    command: str
    label: str
    enabled: bool
    reason: str
    dangerous: bool
    confirm: str


@dataclass(frozen=True)
class ComputerCardModel:
    key: str
    title: str
    role: str
    status: str
    status_tone: str
    agent_id: str
    link: str
    link_tone: str
    steam: str
    steam_tone: str
    cs2: str
    cs2_tone: str
    account: str
    operation: str
    problem: str
    problem_tone: str
    detail: str
    commands: tuple[CommandOffer, ...]
    historical: bool


@dataclass(frozen=True)
class ComputersView:
    summary: str
    coordinator: str
    coordinator_tone: str
    metrics: tuple[tuple[str, str], ...]
    slots: tuple[ComputerCardModel, ...]
    unassigned: tuple[ComputerCardModel, ...]


def build_computers(source: dict) -> ComputersView:
    facts = slots_of(source)
    agents = registered_agents(source)
    links = agent_slots(source)
    coordinator = bool(source.get("coordinator_running"))
    cards = tuple(
        _slot_card(facts[slot], agents, links, source, coordinator) for slot in (1, 2, 3, 4)
    )
    extra = tuple(
        _agent_card(agents[agent_id], source, coordinator)
        for agent_id in unassigned_agent_ids(source)
    )
    on_link = sum(1 for agent in agents.values() if agent.fresh)
    assigned = sum(1 for fact in facts.values() if fact.agent_id)
    attention = sum(1 for card in cards + extra if card.problem_tone in {"warn", "danger"})
    if coordinator:
        state, tone = "Coordinator доступен", "ok"
    else:
        state, tone = "Coordinator недоступен", "warn"
    return ComputersView(
        summary="Зарегистрированные агенты, назначения и команды текущей операции.",
        coordinator=state,
        coordinator_tone=tone,
        metrics=(
            (str(len(agents)), "Зарегистрировано"),
            (str(on_link), "На связи"),
            (str(assigned), "Назначено в слоты"),
            (str(attention), "Требуют внимания"),
        ),
        slots=cards,
        unassigned=extra,
    )


def _slot_card(fact: SlotFact, agents: dict[str, AgentFact], links: dict[str, tuple[int, ...]],
               source: dict, coordinator: bool) -> ComputerCardModel:
    observed = _observed(source, fact.agent_id)
    ambiguous = len(links.get(fact.agent_id, ())) > 1 if fact.agent_id else False
    pair = "Пара 1" if fact.slot <= 2 else "Пара 2"
    role = _ROLE.get(fact.role, fact.role)
    problem, problem_tone = _slot_problem(fact, observed, coordinator, ambiguous)
    historical = _historical(observed)
    status, status_tone = _status(problem, problem_tone, observed, coordinator, fact.agent_id)
    return _card(
        key=f"slot-{fact.slot}",
        title=f"PC-0{fact.slot}",
        role=f"{pair} · {role}",
        status=status,
        status_tone=status_tone,
        agent_id=fact.agent_id,
        observed=observed,
        coordinator=coordinator,
        account=_account(fact),
        problem=problem,
        problem_tone=problem_tone,
        historical=historical,
        source=source,
        assignment=_assignment(fact, ambiguous),
        expected_steam=fact.steam_id64,
    )


def _agent_card(agent: AgentFact, source: dict, coordinator: bool) -> ComputerCardModel:
    observed = _observed(source, agent.agent_id)
    historical = _historical(observed)
    if not coordinator:
        problem, tone = "Coordinator недоступен", "warn"
    elif agent.link == "offline":
        problem, tone = "Нет связи с агентом", "danger"
    elif historical:
        problem, tone = "Наблюдение устарело", "warn"
    else:
        problem, tone = "Агент обнаружен, назначение отсутствует", "warn"
    status, status_tone = problem, tone
    return _card(
        key=f"agent:{agent.agent_id}",
        title=agent.agent_id,
        role="Обнаружен, не назначен",
        status=status,
        status_tone=status_tone,
        agent_id=agent.agent_id,
        observed=observed,
        coordinator=coordinator,
        account="Аккаунт в слот не назначен",
        problem=problem,
        problem_tone=tone,
        historical=historical,
        source=source,
        assignment="Назначение отсутствует",
        expected_steam="",
    )


def _card(*, key: str, title: str, role: str, status: str, status_tone: str, agent_id: str,
          observed, coordinator: bool, account: str, problem: str, problem_tone: str,
          historical: bool, source: dict, assignment: str, expected_steam: str) -> ComputerCardModel:
    link, link_tone = _link_line(observed, coordinator, agent_id)
    steam, steam_tone = _steam_line(observed, coordinator, historical)
    cs2, cs2_tone = _cs2_line(observed, coordinator, historical)
    offers = tuple(_offer(source, agent_id, command) for command in OPERATOR_COMMANDS)
    return ComputerCardModel(
        key, title, role, status, status_tone, agent_id or "Не назначен",
        link, link_tone, steam, steam_tone, cs2, cs2_tone, account,
        _operation(observed, source), problem, problem_tone,
        _detail(agent_id, observed, assignment, expected_steam, historical, source),
        offers, historical,
    )


def _offer(source: dict, agent_id: str, command: str) -> CommandOffer:
    enabled, reason = command_decision(source, agent_id, command)
    return CommandOffer(
        command, command_label(command), enabled, reason,
        command in DANGEROUS_COMMANDS, command_confirm(command, agent_id) if enabled else "",
    )


def _slot_problem(fact: SlotFact, observed, coordinator: bool, ambiguous: bool) -> tuple[str, str]:
    if not coordinator:
        return "Coordinator недоступен", "warn"
    if ambiguous:
        return "Назначение неоднозначно", "danger"
    if not fact.agent_id:
        return "Компьютер не назначен", "muted"
    if not isinstance(observed, dict):
        return "Агент не зарегистрирован", "warn"
    link = str(observed.get("link") or "")
    if link == "offline":
        return "Нет связи с агентом", "danger"
    if link == "suspect":
        return "Наблюдение устарело", "warn"
    matched = identity_matches(fact.steam_id64, observed)
    if matched is False:
        return "Аккаунт не подтверждён", "danger"
    if observed.get("cs2_running") is False:
        return "CS2 не обнаружена", "warn"
    if str(observed.get("screen") or "") == "no_steam":
        return "Steam не обнаружен", "warn"
    if matched is None and steam_known(fact.steam_id64):
        return "Аккаунт не подтверждён", "warn"
    return "", "muted"


def _status(problem: str, problem_tone: str, observed, coordinator: bool, agent_id: str) -> tuple[str, str]:
    if problem:
        return problem, problem_tone
    if isinstance(observed, dict) and str(observed.get("link") or "") == "healthy":
        return "На связи", "ok"
    if not coordinator:
        return "Coordinator недоступен", "warn"
    if not agent_id:
        return "Компьютер не назначен", "muted"
    return "Состояние неизвестно", "muted"


def _historical(observed) -> bool:
    return isinstance(observed, dict) and str(observed.get("link") or "") in {"suspect", "offline"}


def _observed(source: dict, agent_id: str):
    if not agent_id:
        return None
    observed = (source.get("agents") or {}).get(agent_id)
    return observed if isinstance(observed, dict) else None


def _account(fact: SlotFact) -> str:
    if not fact.agent_id and not steam_known(fact.steam_id64):
        return "Аккаунт не назначен"
    if steam_known(fact.steam_id64):
        name = " ".join(fact.display_name.split())
        return f"Черновик: {name}" if name else "Черновик без имени"
    return "Аккаунт в слоте не задан"


def _assignment(fact: SlotFact, ambiguous: bool) -> str:
    if ambiguous:
        return f"PC-0{fact.slot}: агент указан в нескольких слотах"
    if not fact.agent_id:
        return "Назначение отсутствует"
    role = _ROLE.get(fact.role, fact.role)
    return f"PC-0{fact.slot}, {role}"


def _link_line(observed, coordinator: bool, agent_id: str) -> tuple[str, str]:
    if not coordinator:
        return "Связь неизвестна", "muted"
    if not agent_id:
        return "Агент не назначен", "muted"
    if not isinstance(observed, dict):
        return "Наблюдения нет", "warn"
    link = str(observed.get("link") or "")
    text = _LINK.get(link, "неизвестна")
    tone = {"healthy": "ok", "suspect": "warn", "offline": "danger"}.get(link, "muted")
    return text, tone


def _steam_line(observed, coordinator: bool, historical: bool) -> tuple[str, str]:
    if historical:
        return "Последнее: Steam", "warn"
    if not coordinator or not isinstance(observed, dict):
        return "Неизвестно", "muted"
    screen = str(observed.get("screen") or "")
    if screen in {"", "unknown"}:
        return "Неизвестно", "muted"
    if screen == "no_steam":
        return "Не запущен", "warn"
    return "Запущен", "ok"


def _cs2_line(observed, coordinator: bool, historical: bool) -> tuple[str, str]:
    if historical:
        return "Последнее: CS2", "warn"
    if not coordinator or not isinstance(observed, dict):
        return "Неизвестно", "muted"
    if observed.get("cs2_running") is True:
        return "Запущена", "ok"
    if observed.get("cs2_running") is False:
        return "Не запущена", "warn"
    return "Неизвестно", "muted"


def _operation(observed, source: dict) -> str:
    state = str(source.get("run_state") or "")
    if source.get("run_id") and state not in {"", "idle"}:
        if isinstance(observed, dict) and observed.get("active_command"):
            return "Операция выполняется, у агента есть команда"
        return "Операция выполняется"
    return "Операции нет"


def _detail(agent_id: str, observed, assignment: str, expected_steam: str,
            historical: bool, source: dict) -> str:
    if isinstance(observed, dict):
        age = _age(observed.get("seen_ago"))
        found = str(observed.get("steam_id64") or "") or "Неизвестно"
        identity = _IDENTITY.get(str(observed.get("identity") or ""), "Неизвестно")
        screen = str(observed.get("screen") or "") or "Неизвестно"
        reported = str(observed.get("computer") or "") or "Неизвестно"
    else:
        age, found, identity, screen, reported = ("Неизвестно",) * 5
    matched = identity_matches(expected_steam, observed)
    match_text = {True: "совпадает с назначением", False: "не совпадает с назначением", None: "Неизвестно"}[matched]
    if not expected_steam:
        match_text = "сравнивать не с чем" if isinstance(observed, dict) else "Неизвестно"
    prefix = "Последнее наблюдение. Текущая готовность по этим данным не подтверждена.\n" if historical else ""
    commands = _recent(source, agent_id)
    lines = [
        f"Агент: {agent_id or 'Неизвестно'}",
        f"Назначение: {assignment}",
        f"Имя в наблюдении: {reported}",
        f"Связь: {_link_line(observed, bool(source.get('coordinator_running')), agent_id)[0]}",
        f"Heartbeat: {age}",
        f"Возраст источника SteamID64: {_source_age(observed)}",
        f"Steam: {_steam_line(observed, bool(source.get('coordinator_running')), historical)[0]}",
        f"Экран: {screen}",
        f"CS2: {_cs2_line(observed, bool(source.get('coordinator_running')), historical)[0]}",
        f"Наблюдаемый SteamID64: {found}",
        f"Источник SteamID64: {identity}",
        f"Сверка: {match_text}",
        f"Операция: {_operation(observed, source)}",
        "Последние команды: " + (commands or "нет"),
        "Завершение AgentService недоступно: Coordinator такой команды не принимает.",
    ]
    return prefix + "\n".join(lines)


def _recent(source: dict, agent_id: str) -> str:
    rows = [
        row for row in source.get("commands") or []
        if isinstance(row, dict) and str(row.get("agent_id") or "") == agent_id
    ]
    if not rows:
        return ""
    parts = []
    for row in rows[:3]:
        phase, reason = interpret_command(row)
        label = command_label(str(row.get("type") or ""))
        text = PHASE_TEXT.get(phase, phase)
        if reason:
            text = f"{text}, {reason}"
        parts.append(f"{label}: {text}")
    return "; ".join(parts)


def _source_age(observed) -> str:
    value = steam_source_age(observed) if isinstance(observed, dict) else None
    if value is None:
        return "неизвестен"
    return f"{value:.1f} с"


def _age(value) -> str:
    if value is None or value == "":
        return "Неизвестно"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "Неизвестно"
    if abs(number - round(number)) < 0.05:
        return f"{int(round(number))} с"
    return f"{number:.1f} с"
