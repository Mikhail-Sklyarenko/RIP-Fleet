"""Read-only view model for the overview. It does not read files or start services."""
from __future__ import annotations

from dataclasses import dataclass

from panel.rip.directory import diagnostic_lines
from panel.rip.fleet import identity_is_current, unassigned_agent_ids

_CONFIRMED = frozenset({"steam_local", "gsi"})
_PAIR_RU = {
    "waiting": "ожидание агентов",
    "identity": "проверка личности",
    "preflight": "проверка готовности",
    "friendship": "проверка дружбы",
    "lobby_reset": "сброс лобби",
    "lobby_configure": "настройка лобби",
    "lobby_invite": "этап приглашения",
    "lobby_accept": "этап принятия",
    "lobby_verify": "проверка состава",
    "ready": "машина пары дошла до READY",
    "match": "этап матча",
    "recover_cs2": "восстановление CS2",
    "recover_steam": "восстановление Steam",
    "paused": "пауза",
    "manual": "нужно ручное действие",
    "stopped": "остановлено",
}
_IDENTITY_RU = {
    "steam_local": "локальный Steam",
    "gsi": "GSI",
    "unconfirmed": "не подтверждена",
    "mismatch": "не совпадает",
}
_LINK_RU = {
    "healthy": "на связи",
    "suspect": "heartbeat устарел",
    "offline": "нет связи",
}


@dataclass(frozen=True)
class ComputerView:
    title: str
    role: str
    connection: str
    connection_tone: str
    seen: str
    agent: str
    agent_tone: str
    steam: str
    steam_tone: str
    cs2: str
    cs2_tone: str
    account: str
    account_tone: str
    check: str
    check_tone: str
    problem: str
    problem_tone: str
    details: str
    operation: str


@dataclass(frozen=True)
class OverviewView:
    summary: str
    notice_title: str
    notice: str
    notice_action: str
    notice_focus: str
    metrics: tuple[tuple[str, str], ...]
    computers: tuple[ComputerView, ...]
    accounts: str
    accounts_detail: str
    lobby: str
    lobby_detail: str
    operation: str
    operation_detail: str


def build_overview(source: dict) -> OverviewView:
    """Turn one already-read snapshot into labels. Missing fields stay unknown."""
    slots = {int(item["slot"]): item for item in source.get("slots") or []}
    agents = source.get("agents") or {}
    pairs = {item.get("pair_id"): item for item in source.get("pairs") or []}
    catalogs = source.get("catalogs") or {}
    coordinator = bool(source.get("coordinator_running"))
    local_agent = str(source.get("local_agent") or "")
    computers = tuple(
        _computer(slot, slots.get(slot, {}), agents, pairs, catalogs, coordinator, local_agent)
        for slot in (1, 2, 3, 4)
    )
    linked = sum(1 for card in computers if card.connection_tone == "ok")
    drafted = sum(1 for slot in (1, 2, 3, 4) if _steam_ok(str(slots.get(slot, {}).get("steam_id64") or "")))
    confirmed = sum(1 for slot in (1, 2, 3, 4) if _shown_confirmed(slots.get(slot, {}), agents))
    run_id = str(source.get("run_id") or "")
    run_state = str(source.get("run_state") or "")
    active = 1 if run_id and run_state not in {"", "idle"} else 0
    title, body, action, focus = _notice(coordinator, slots, catalogs, active)
    title, body = _with_unassigned(title, body, source)
    accounts, accounts_detail = _accounts(slots, catalogs, coordinator, confirmed)
    lobby, lobby_detail = _lobby(slots, agents, pairs)
    operation, operation_detail = _operation(source, pairs)
    return OverviewView(
        summary="Компьютеры, назначения и текущая операция. Команды отсюда не отправляются.",
        notice_title=title,
        notice=body,
        notice_action=action,
        notice_focus=focus,
        metrics=(
            (str(linked), "На связи"),
            (str(drafted), "Слоты с ID"),
            (str(confirmed), "Подтверждено"),
            (str(active), "Активные операции"),
        ),
        computers=computers,
        accounts=accounts,
        accounts_detail=accounts_detail,
        lobby=lobby,
        lobby_detail=lobby_detail,
        operation=operation,
        operation_detail=operation_detail,
    )


def _computer(slot: int, entry: dict, agents: dict, pairs: dict, catalogs: dict,
              coordinator: bool, local_agent: str) -> ComputerView:
    title = f"PC-0{slot}"
    role = "лидер" if slot in {1, 3} else "участник"
    pair = "Пара 1" if slot <= 2 else "Пара 2"
    agent_id = str(entry.get("agent_id") or "")
    observed = agents.get(agent_id) if agent_id else None
    catalog = catalogs.get(agent_id) or []
    if not coordinator:
        connection, tone = "Координатор не запущен", "warn"
        seen = "Heartbeat: координатор не запущен"
    elif not agent_id:
        connection, tone = "Компьютер не назначен", "muted"
        seen = "Heartbeat: нет наблюдения"
    elif not isinstance(observed, dict):
        connection, tone = "Нет наблюдения", "muted"
        seen = "Heartbeat: не поступал"
    else:
        link = str(observed.get("link") or "offline")
        connection, tone = {
            "healthy": ("На связи", "ok"),
            "suspect": ("Heartbeat устарел", "warn"),
            "offline": ("Нет связи", "danger"),
        }.get(link, ("Связь неизвестна", "muted"))
        seen = _heartbeat(observed.get("seen_ago"))
    agent, agent_tone = _agent_line(agent_id, observed, coordinator, local_agent)
    steam, steam_tone = _steam_line(observed, coordinator)
    cs2, cs2_tone = _cs2_line(observed, coordinator)
    account, account_tone, check, check_tone, problem, problem_tone = _account_block(entry, observed, catalog)
    stale = isinstance(observed, dict) and str(observed.get("link") or "") == "suspect"
    last_note = ""
    quoted_steam, quoted_cs2 = steam, cs2
    if stale:
        last_note = f"Последнее наблюдение. {agent}. {quoted_steam} {quoted_cs2} Проверка: {check}."
        agent, agent_tone = "Устарело", "warn"
        steam, steam_tone = "Steam: устарело", "warn"
        cs2, cs2_tone = "CS2: устарело", "warn"
        check, check_tone = "Данные устарели", "warn"
    elif isinstance(observed, dict) and str(observed.get("link") or "") == "offline":
        if steam_tone == "ok":
            steam, steam_tone = "Последнее: Steam запущен", "warn"
        if cs2_tone == "ok":
            cs2, cs2_tone = "Последнее: CS2 запущена", "warn"
        check, check_tone = "Данные устарели", "warn"
    pair_id = "pair-1" if slot <= 2 else "pair-2"
    pair_state = str((pairs.get(pair_id) or {}).get("state") or "")
    if pair_state:
        operation = "Пара: " + _PAIR_RU.get(pair_state, pair_state)
    elif isinstance(observed, dict) and observed.get("active_command"):
        operation = "Есть команда агента"
    else:
        operation = "Операции нет"
    details = _details(entry, observed, catalog, seen, agent_id, local_agent, operation)
    if last_note:
        details = last_note + "\n" + details
    return ComputerView(
        title, f"{pair} · {role}", connection, tone, seen, agent, agent_tone,
        steam, steam_tone, cs2, cs2_tone, account, account_tone,
        check, check_tone, problem, problem_tone, details, operation,
    )


def _agent_line(agent_id: str, observed, coordinator: bool, local_agent: str) -> tuple[str, str]:
    if not agent_id:
        return "Не назначен", "muted"
    if isinstance(observed, dict):
        return "Отвечает", "muted"
    if local_agent and local_agent == agent_id:
        return "В этом окне", "muted"
    if coordinator:
        return "Нет ответа", "warn"
    return "Неизвестно", "muted"


def _heartbeat(age) -> str:
    if age is None:
        return "Heartbeat: время неизвестно"
    try:
        value = float(age)
    except (TypeError, ValueError):
        return "Heartbeat: время неизвестно"
    if abs(value - round(value)) < 0.05:
        text = str(int(round(value)))
    else:
        text = f"{value:.1f}"
    return f"Heartbeat: {text} с назад"


def _steam_line(observed, coordinator: bool) -> tuple[str, str]:
    if not coordinator or not isinstance(observed, dict):
        return "Steam: неизвестно", "muted"
    screen = str(observed.get("screen") or "")
    if screen in {"", "unknown"}:
        return "Steam: неизвестно", "muted"
    if screen == "no_steam":
        return "Steam: не запущен", "warn"
    return "Steam: запущен", "ok"


def _cs2_line(observed, coordinator: bool) -> tuple[str, str]:
    if not coordinator or not isinstance(observed, dict):
        return "CS2: неизвестно", "muted"
    if observed.get("cs2_running") is True:
        return "CS2: запущена", "ok"
    if observed.get("cs2_running") is False:
        return "CS2: не запущена", "warn"
    return "CS2: неизвестно", "muted"


def _account_block(entry: dict, observed, catalog: list) -> tuple[str, str, str, str, str, str]:
    drafted = str(entry.get("steam_id64") or "")
    name = " ".join(str(entry.get("display_name") or "").split())
    agent_id = str(entry.get("agent_id") or "")
    if not agent_id and not _steam_ok(drafted):
        account, account_tone = "Аккаунт не назначен", "muted"
    elif _steam_ok(drafted):
        account, account_tone = (f"Черновик: {name}" if name else "Черновик без имени"), "muted"
    else:
        account, account_tone = "Аккаунт в слоте не задан", "warn"
    check, check_tone = _check_line(entry, observed)
    problem, problem_tone = _problem(entry, observed, catalog, check)
    return account, account_tone, check, check_tone, problem, problem_tone


def _check_line(entry: dict, observed) -> tuple[str, str]:
    if not isinstance(observed, dict):
        return "Проверка личности недоступна", "muted"
    identity = str(observed.get("identity") or "")
    steam = str(observed.get("steam_id64") or "")
    expected = str(entry.get("steam_id64") or "")
    if identity == "mismatch" or (identity in _CONFIRMED and _steam_ok(steam) and _steam_ok(expected) and steam != expected):
        return "Сверка с черновиком не пройдена", "danger"
    if _confirmed(entry, _agent_map(entry, observed)):
        return "Личность совпадает с черновиком", "ok"
    return "Личность не подтверждена", "warn"


def _problem(entry: dict, observed, catalog: list, check: str) -> tuple[str, str]:
    """One extra issue. Connection, Steam and CS2 stay in their own places."""
    if isinstance(observed, dict):
        identity = str(observed.get("identity") or "")
        steam = str(observed.get("steam_id64") or "")
        expected = str(entry.get("steam_id64") or "")
        if identity == "mismatch" or (
            identity in _CONFIRMED and _steam_ok(steam) and _steam_ok(expected) and steam != expected
        ):
            return "Обнаружен другой SteamID64", "danger"
    if entry.get("agent_id") and not _steam_ok(str(entry.get("steam_id64") or "")):
        return "В слоте нет SteamID64", "warn"
    if catalog and any(not _steam_ok(str(item.get("steam_id64") or "")) for item in catalog):
        return "В каталоге есть записи без SteamID64", "warn"
    if check == "Личность не подтверждена":
        return "", "muted"
    return "", "muted"


def _details(entry: dict, observed, catalog: list, seen: str, agent_id: str,
             local_agent: str, operation: str) -> str:
    identity = str(observed.get("identity") or "") if isinstance(observed, dict) else ""
    link = str(observed.get("link") or "") if isinstance(observed, dict) else ""
    draft = str(entry.get("steam_id64") or "")
    found = str(observed.get("steam_id64") or "") if isinstance(observed, dict) else ""
    if local_agent and agent_id and local_agent == agent_id:
        service = "AgentService: это окно, статус " + ("получен" if isinstance(observed, dict) else "ещё не получен")
    elif isinstance(observed, dict):
        service = "AgentService: статус получен"
    elif agent_id:
        service = "AgentService: ответа нет"
    else:
        service = "AgentService: не назначен"
    lines = [
        seen,
        "Связь: " + (_LINK_RU.get(link, "неизвестна") if link else "неизвестна"),
        service,
        "Источник личности: " + (_IDENTITY_RU.get(identity, "неизвестен") if identity else "неизвестен"),
        "Черновик SteamID64: " + (draft if draft else "нет"),
        "Наблюдаемый SteamID64: " + (found if found else "нет"),
        "Каталог: " + _catalog_note(catalog),
        "Операция: " + operation,
    ]
    lines.extend(diagnostic_lines(observed if isinstance(observed, dict) else None))
    return "\n".join(lines)


def _catalog_note(catalog: list) -> str:
    if not catalog:
        return "здесь не виден"
    bound = [item for item in catalog if _steam_ok(str(item.get("steam_id64") or ""))]
    if not bound:
        return f"{len(catalog)} зап. без SteamID64"
    return f"со SteamID64: {len(bound)}"


def _agent_map(entry: dict, observed) -> dict:
    agent_id = str(entry.get("agent_id") or "")
    return {agent_id: observed} if agent_id and isinstance(observed, dict) else {}


def _shown_confirmed(entry: dict, agents: dict) -> bool:
    """Fresh identity match only. A stale heartbeat does not count as current."""
    if not _confirmed(entry, agents):
        return False
    observed = agents.get(str(entry.get("agent_id") or ""))
    return identity_is_current(observed)


def _confirmed(entry: dict, agents: dict) -> bool:
    agent_id = str(entry.get("agent_id") or "")
    observed = agents.get(agent_id)
    if not isinstance(observed, dict):
        return False
    identity = str(observed.get("identity") or "")
    steam = str(observed.get("steam_id64") or "")
    expected = str(entry.get("steam_id64") or "")
    return identity in _CONFIRMED and _steam_ok(steam) and (not _steam_ok(expected) or steam == expected)


def _accounts(slots: dict, catalogs: dict, coordinator: bool, confirmed_now: int) -> tuple[str, str]:
    drafted = sum(1 for slot in (1, 2, 3, 4) if _steam_ok(str(slots.get(slot, {}).get("steam_id64") or "")))
    flat = [item for rows in catalogs.values() for item in rows]
    missing = sum(1 for item in flat if not _steam_ok(str(item.get("steam_id64") or "")))
    if not coordinator:
        catalog_line = "Без SteamID64: каталог недоступен"
        reason = "координатор не запущен"
    elif missing:
        catalog_line = f"Без SteamID64: {missing}"
        reason = "в каталоге есть записи без SteamID64"
    elif drafted < 2:
        catalog_line = "Без SteamID64: 0"
        reason = "в черновике пары PC-01 и PC-02 не хватает SteamID64"
    elif confirmed_now < drafted:
        catalog_line = "Без SteamID64: 0"
        reason = "не каждая личность черновика подтверждена сейчас"
    else:
        catalog_line = "Без SteamID64: 0"
        reason = "блокера по аккаунтам нет"
    summary = "\n".join((
        f"В черновике: {drafted}",
        f"Личность совпала сейчас: {confirmed_now}",
        catalog_line,
        f"Неготово: {reason}",
    ))
    detail_lines = [
        "«Слоты с ID» и «В черновике» — SteamID64 в черновике слота, не подтверждение.",
        "«Подтверждено» и «Личность совпала сейчас» — свежее совпадение личности с черновиком.",
        "Устаревший heartbeat в это число не входит.",
    ]
    for slot in (1, 2, 3, 4):
        entry = slots.get(slot, {})
        steam = str(entry.get("steam_id64") or "")
        if not entry.get("agent_id") and not _steam_ok(steam):
            detail_lines.append(f"PC-0{slot}: назначение отсутствует.")
            continue
        state = "SteamID64 записан в черновик слота" if _steam_ok(steam) else "SteamID64 в слоте отсутствует"
        detail_lines.append(f"PC-0{slot}: {state}.")
    if not coordinator:
        detail_lines.append("Каталог координатора недоступен, пока координатор не запущен.")
    elif not flat:
        detail_lines.append("Каталог координатора не содержит видимых записей.")
    else:
        detail_lines.append(f"Записей каталога: {len(flat)}. Без SteamID64: {missing}.")
    detail_lines.append("Запись в каталоге без SteamID64 не считается назначенным аккаунтом.")
    return summary, "\n".join(detail_lines)


def _lobby(slots: dict, agents: dict, pairs: dict) -> tuple[str, str]:
    short = []
    detail = []
    for pair_id, title, left, right in (
        ("pair-1", "Пара 1", 1, 2),
        ("pair-2", "Пара 2", 3, 4),
    ):
        ready_slots = all(_steam_ok(str(slots.get(slot, {}).get("steam_id64") or "")) for slot in (left, right))
        state = str((pairs.get(pair_id) or {}).get("state") or "")
        phase = _PAIR_RU.get(state, "") if state else ""
        visual = _visual(slots, agents, left, right)
        bits = []
        if not ready_slots:
            bits.append("назначение неполное")
        elif phase:
            bits.append(phase)
        else:
            bits.append("черновик есть, операция не запущена")
        if "Визуально группа 2/2" in visual:
            bits.append("визуально 2/2, состав не подтверждён")
        elif state == "ready":
            bits.append("READY машины не подтверждает состав")
        assembled = _assembled(slots, agents, left, right)
        verified = "Состав лобби не подтверждён."
        if state == "ready":
            verified = "Машина пары в READY. Визуальная группа сама по себе состав не подтверждает."
        if assembled:
            bits.append(ASSEMBLED)
            verified = "Лобби собрано: 2/2. Аватары не подтверждают SteamID64 обоих участников."
        incoming = _incoming(slots, agents, left, right)
        if incoming:
            bits.append(incoming)
            verified += " Входящее приглашение не является лобби 2/2."
        accepted = _accept_notice(slots, agents, left, right)
        if accepted:
            bits.append(accepted)
            verified += " Автоматическое принятие не подтверждает отправителя и не является лобби 2/2."
        short.append(f"{title}: " + ", ".join(bits))
        full_title = f"{title} · PC-0{left} и PC-0{right}"
        assignment = "оба слота содержат SteamID64 в черновике" if ready_slots else "назначение неполное"
        phase_text = phase or "операция не запущена"
        detail.append(f"{full_title}: {assignment}. Этап: {phase_text}. {visual} {verified}")
    return "\n".join(short), "\n\n".join(detail)


ASSEMBLED = "Лобби собрано: 2/2"
INCOMING_EXPECTED = "Входящее приглашение от ожидаемого PC-02"
INCOMING_UNVERIFIED = "Входящее приглашение, отправитель не подтверждён"
ACCEPT_READY_TEXT = "Принятие не нажато: кнопка найдена, режим проверки"
ACCEPT_CLICKED_TEXT = "Принятие нажато один раз"


def incoming_label(observed) -> str:
    """Fresh incoming card. An unverified card is not the expected sender."""
    if not isinstance(observed, dict):
        return ""
    card = observed.get("incoming_invite")
    if not isinstance(card, dict):
        return ""
    try:
        age = observed.get("seen_ago")
        fresh = float(99 if age is None else age) <= 6
    except (TypeError, ValueError):
        return ""
    if not fresh:
        return ""
    step = str(card.get("step") or "")
    if step == "INVITE_FROM_EXPECTED_SENDER" and card.get("sender_verified") is True:
        return INCOMING_EXPECTED
    if step == "INVITE_SENDER_UNVERIFIED":
        return INCOMING_UNVERIFIED
    return ""


def accept_label(observed) -> str:
    """Fresh accept diagnostic. Neither phrase claims the sender or the lobby."""
    if not isinstance(observed, dict):
        return ""
    card = observed.get("invite_accept")
    if not isinstance(card, dict) or card.get("sender_verified") is True:
        return ""
    try:
        age = observed.get("seen_ago")
        fresh = float(99 if age is None else age) <= 6
    except (TypeError, ValueError):
        return ""
    if not fresh or card.get("same_lobby_verified") is True:
        return ""
    step = str(card.get("step") or "")
    if step == "ACCEPT_READY":
        return ACCEPT_READY_TEXT
    if step == "ACCEPT_CLICKED":
        return ACCEPT_CLICKED_TEXT
    return ""


def _accept_notice(slots: dict, agents: dict, left: int, right: int) -> str:
    for slot in (left, right):
        agent_id = str(slots.get(slot, {}).get("agent_id") or "")
        label = accept_label(agents.get(agent_id) if agent_id else None)
        if label:
            return label
    return ""


def _incoming(slots: dict, agents: dict, left: int, right: int) -> str:
    for slot in (left, right):
        agent_id = str(slots.get(slot, {}).get("agent_id") or "")
        observed = agents.get(agent_id) if agent_id else None
        label = incoming_label(observed)
        if label:
            return label
    return ""


def lobby_assembled(observed) -> bool:
    """Fresh passive 2/2 rail. A true same_lobby flag is ignored and never required."""
    if not isinstance(observed, dict):
        return False
    party = observed.get("lobby_party")
    if not isinstance(party, dict) or party.get("step") != "LOBBY_2_OF_2_VISIBLE":
        return False
    try:
        age = observed.get("seen_ago")
        return float(99 if age is None else age) <= 6
    except (TypeError, ValueError):
        return False


def _assembled(slots: dict, agents: dict, left: int, right: int) -> bool:
    for slot in (left, right):
        agent_id = str(slots.get(slot, {}).get("agent_id") or "")
        observed = agents.get(agent_id) if agent_id else None
        if lobby_assembled(observed):
            return True
    return False


def _visual(slots: dict, agents: dict, left: int, right: int) -> str:
    hints = []
    for slot in (left, right):
        agent_id = str(slots.get(slot, {}).get("agent_id") or "")
        observed = agents.get(agent_id) if agent_id else None
        visual = observed.get("lobby_visual") if isinstance(observed, dict) else None
        if isinstance(visual, dict) and visual.get("state") == "PARTY_TWO_VISIBLE":
            hints.append(f"PC-0{slot}")
            if visual.get("same_lobby_verified") is True:
                hints.append("флаг состава встретился и не принимается как подтверждение")
    if not hints:
        return "Визуальной группы 2/2 нет."
    return "Визуально группа 2/2 на " + " и ".join(hints) + ". Состав лобби этим не подтверждён."


def _diag_note(value) -> str:
    text = {
        "SAME": "записи совпадают",
        "DIFFERENT": "записи различаются",
        "UNKNOWN": "недостаточно данных",
    }.get(str(value or ""), "недостаточно данных")
    return f"Диагностика: {text}."


def _operation(source: dict, pairs: dict) -> tuple[str, str]:
    run_id = str(source.get("run_id") or "")
    state = str(source.get("run_state") or "")
    note = _diag_note(source.get("diag_relation"))
    if not run_id or state in {"", "idle"}:
        text = "Активной операции нет. Панель не создаёт запуск сама. " + note
        return text, text
    reason = str(source.get("run_reason") or "").strip()
    phases = []
    for pair_id, title in (("pair-1", "Пара 1"), ("pair-2", "Пара 2")):
        pair = pairs.get(pair_id) or {}
        if pair.get("state"):
            phases.append(f"{title}: {_PAIR_RU.get(pair['state'], pair['state'])}")
    body = f"Запуск идёт, состояние «{state}»."
    if reason:
        body += f" Причина: {reason}."
    if phases:
        body += " " + " ".join(phases) + "."
    body += " Длительность в этом статусе не передаётся. " + note
    short = f"Запуск идёт, состояние «{state}». Длительность в этом статусе не передаётся. " + note
    return short, body


def _with_unassigned(title: str, body: str, source: dict) -> tuple[str, str]:
    names = unassigned_agent_ids(source)
    if not names or not source.get("coordinator_running"):
        return title, body
    note = (
        "Обнаружены агенты без назначения: " + ", ".join(names) + ". "
        "Назначение отсутствует. Идентификатор агента не становится номером компьютера."
    )
    if title:
        return title, (body + " " + note).strip()
    return "Агенты без назначения", note


def _notice(coordinator: bool, slots: dict, catalogs: dict, active: int) -> tuple[str, str, str, str]:
    if not coordinator:
        return (
            "Координатор не запущен",
            "Живых наблюдений нет.",
            "Запуск во вкладке Wingman",
            "Wingman",
        )
    if not all(_steam_ok(str(slots.get(slot, {}).get("steam_id64") or "")) for slot in (1, 2)):
        return (
            "Назначение неполное",
            "Пара PC-01 и PC-02 назначена не полностью: в черновике не хватает SteamID64.",
            "Слоты во вкладке Wingman",
            "Wingman",
        )
    flat = [item for rows in catalogs.values() for item in rows]
    if flat and any(not _steam_ok(str(item.get("steam_id64") or "")) for item in flat):
        return (
            "В каталоге нет SteamID64",
            "Запись без SteamID64 не подтверждает аккаунт.",
            "Каталог во вкладке Wingman",
            "Wingman",
        )
    if active:
        return (
            "Операция выполняется",
            "Длительность этого запуска сюда не передаётся.",
            "Операция во вкладке Wingman",
            "Wingman",
        )
    return "", "", "", ""


def _steam_ok(value: str) -> bool:
    return value.isdigit() and len(value) == 17
