"""Computers and saved accounts for the panel. Secrets are not copied into these models."""
from __future__ import annotations

import re
from dataclasses import dataclass

from panel.rip.fleet import registered_agents, steam_known

_PC = re.compile(r"pc0*(\d+)$", re.IGNORECASE)
_SECRET = frozenset({"password", "shared_secret", "identity_secret", "mafile"})


@dataclass(frozen=True)
class ComputerCard:
    agent_id: str
    title: str
    link: str
    link_tone: str
    accounts: str
    account_count: int | None
    steam: str
    cs2: str
    stale: bool
    vault: str
    reachable: bool
    registration: str = ""
    computer_name: str = ""
    heartbeat: str = ""
    account_assigned: str = ""
    diag: str = ""


@dataclass(frozen=True)
class SavedAccount:
    key: str
    agent_id: str
    computer: str
    login: str
    status: str
    status_tone: str
    detail: str
    stale: bool


@dataclass(frozen=True)
class Directory:
    computers: tuple[ComputerCard, ...]
    accounts: tuple[SavedAccount, ...]
    notice: str


def computer_title(agent_id: str) -> str:
    match = _PC.fullmatch(agent_id.strip())
    if match:
        return f"PC-{int(match.group(1)):02d}"
    return agent_id


def build_directory(source: dict, confirmed: dict[str, tuple[str, ...]] | None = None) -> Directory:
    agents = registered_agents(source)
    recorded = _registration_rows(source)
    catalogs = source.get("catalogs") if isinstance(source.get("catalogs"), dict) else {}
    state = source.get("catalog_state") if isinstance(source.get("catalog_state"), dict) else {}
    coordinator = bool(source.get("coordinator_running"))
    cards = []
    rows = []
    agent_ids = list(agents)
    for agent_id in recorded:
        if agent_id not in agents:
            agent_ids.append(agent_id)
    for agent_id in agent_ids:
        agent = agents.get(agent_id)
        observed = _observed(source, agent_id)
        fresh = coordinator and agent is not None and agent.fresh and isinstance(observed, dict)
        stale = not fresh
        items = catalogs.get(agent_id) if isinstance(catalogs, dict) else None
        known = _logins(items)
        for login in (confirmed or {}).get(agent_id, ()):
            if login and login.lower() not in {item.lower() for item in known}:
                known.append(login)
        count = None if items is None and not known else len(known)
        vault = str((state.get(agent_id) or {}).get("vault") or "") if isinstance(state.get(agent_id), dict) else ""
        title = computer_title(agent_id)
        link, link_tone = _link(coordinator, observed if agent is not None else None, agent.link if agent else "offline")
        cards.append(ComputerCard(
            agent_id, title, link, link_tone, _count_text(count), count,
            _program("Steam", observed, fresh), _program("CS2", observed, fresh),
            stale, vault, link == "На связи",
            _registration_text(recorded, agent_id, agent is not None),
            _computer_name(observed), _heartbeat_text(observed), _account_assigned(source, agent_id),
            diag=diagnostic_summary(observed),
        ))
        for login in known:
            status, tone, detail = _account_status(stale)
            rows.append(SavedAccount(
                f"{agent_id}:{login.lower()}", agent_id, title, login, status, tone, detail, stale,
            ))
    cards.sort(key=lambda card: card.title)
    rows.sort(key=lambda row: (row.computer, row.login.lower()))
    if not coordinator:
        notice = "Coordinator недоступен. Список не обновлён."
    elif not cards:
        notice = "Подключённых компьютеров нет."
    else:
        notice = ""
    return Directory(tuple(cards), tuple(rows), notice)


def accounts_for(directory: Directory, agent_id: str) -> tuple[SavedAccount, ...]:
    return tuple(row for row in directory.accounts if row.agent_id == agent_id)


def _logins(items) -> list[str]:
    found = []
    if not isinstance(items, list):
        return found
    for item in items:
        if not isinstance(item, dict):
            continue
        if any(key in item for key in _SECRET):
            item = {key: value for key, value in item.items() if key not in _SECRET}
        login = str(item.get("login") or item.get("display_name") or "").strip()
        if login and login.lower() not in {value.lower() for value in found}:
            found.append(login)
    return found


_REGISTRATION = {
    "registered": "Зарегистрирован",
    "pending": "Ожидает код",
    "revoked": "Регистрация отозвана",
}


def _registration_rows(source: dict) -> dict[str, str]:
    found = {}
    rows = source.get("registrations")
    if not isinstance(rows, list):
        return found
    for item in rows:
        if isinstance(item, dict) and item.get("agent_id"):
            found[str(item["agent_id"])] = str(item.get("registration") or "")
    return found


def _registration_text(recorded: dict[str, str], agent_id: str, seen: bool) -> str:
    if agent_id in recorded:
        return _REGISTRATION.get(recorded[agent_id], "Состояние неизвестно")
    if seen:
        return _REGISTRATION["registered"]
    return "Не зарегистрирован"


def _computer_name(observed) -> str:
    if not isinstance(observed, dict):
        return "Имя неизвестно"
    name = str(observed.get("computer") or "").strip()
    if not name or len(name) > 64:
        return "Имя неизвестно"
    return name


def _diag_parts(observed) -> tuple[str, str, str, str, str, str, str, str]:
    raw = {}
    if isinstance(observed, dict) and isinstance(observed.get("console_diag"), dict):
        raw = observed["console_diag"]
    journal = {"available": "доступен", "unavailable": "недоступен"}.get(str(raw.get("log") or ""), "нет данных")
    watch = "идёт" if raw.get("watching") is True else "не начато"
    last = str(raw.get("last_event") or "").strip() or "нет"
    network = "есть" if raw.get("network") is True else "нет"
    code = str(raw.get("error") or "").strip()
    error = {
        "log_unavailable": "журнал недоступен",
        "log_read": "ошибка чтения",
        "cs2_log_restart": "журнал пересоздан",
        "diag_failed": "сбой наблюдения",
    }.get(code, code or "нет")
    match_id = raw.get("match_id")
    server_steamid = raw.get("server_steamid")
    match_text = match_id if isinstance(match_id, str) and match_id.isdigit() else "нет"
    server_text = server_steamid if isinstance(server_steamid, str) and server_steamid.isdigit() else "нет"
    identified = str(raw.get("identified_at") or "").strip() if match_text != "нет" and server_text != "нет" else ""
    return journal, watch, last, network, error, match_text, server_text, identified or "нет"


def diagnostic_lines(observed) -> tuple[str, ...]:
    journal, watch, last, network, error, match_id, server_steamid, identified = _diag_parts(observed)
    return (
        f"Журнал: {journal}",
        f"Наблюдение: {watch}",
        f"Последнее событие: {last}",
        f"Сетевые события: {network}",
        f"Ошибка: {error}",
        f"Match ID: {match_id}",
        f"Server SteamID: {server_steamid}",
        f"Регистрация: {identified}",
    )


def diagnostic_summary(observed) -> str:
    journal, watch, last, network, error, match_id, server_steamid, identified = _diag_parts(observed)
    return (
        f"Журнал {journal} · Наблюдение {watch} · Событие {last} · Сеть {network} · Ошибка {error}"
        f" · Match {match_id} · Server {server_steamid} · Регистрация {identified}"
    )


def _heartbeat_text(observed) -> str:
    if not isinstance(observed, dict) or observed.get("seen_ago") is None:
        return "Heartbeat нет"
    try:
        age = float(observed.get("seen_ago"))
    except (TypeError, ValueError):
        return "Heartbeat нет"
    if age < 0:
        return "Heartbeat нет"
    return f"Heartbeat {age:.0f} с назад"


def _account_assigned(source: dict, agent_id: str) -> str:
    for item in source.get("slots") or []:
        if not isinstance(item, dict) or str(item.get("agent_id") or "") != agent_id:
            continue
        if steam_known(str(item.get("steam_id64") or "")):
            name = str(item.get("display_name") or "").strip()
            return name or "Аккаунт назначен"
    return "Аккаунт не назначен"


def _observed(source: dict, agent_id: str):
    agents = source.get("agents")
    if not isinstance(agents, dict):
        return None
    observed = agents.get(agent_id)
    return observed if isinstance(observed, dict) else None


def _link(coordinator: bool, observed, link: str) -> tuple[str, str]:
    if not coordinator or not isinstance(observed, dict):
        return "Не в сети", "danger"
    if link == "healthy":
        return "На связи", "ok"
    return "Не в сети", "danger"


def _program(name: str, observed, fresh: bool) -> str:
    if not fresh or not isinstance(observed, dict):
        return ""
    key = "steam_running" if name == "Steam" else "cs2_running"
    if key not in observed or not isinstance(observed.get(key), bool):
        return ""
    return f"{name} запущен" if observed[key] else f"{name} не запущен"


def _count_text(count: int | None) -> str:
    if count is None:
        return "Количество неизвестно"
    if count == 0:
        return "0 аккаунтов"
    tail = count % 100
    if 11 <= tail <= 14:
        word = "аккаунтов"
    elif tail % 10 == 1:
        word = "аккаунт"
    elif tail % 10 in {2, 3, 4}:
        word = "аккаунта"
    else:
        word = "аккаунтов"
    return f"{count} {word}"


def _account_status(stale: bool) -> tuple[str, str, str]:
    if stale:
        return "Данные не обновлены", "warn", "Показан последний полученный список."
    return "Сохранён", "ok", "Учётные данные сохранены на этом компьютере."
