"""Account view. A stored SteamID64 is not a confirmed assignment.

Observed identifiers are shown and never written back into the catalog here.
"""
from __future__ import annotations

from dataclasses import dataclass

from modules.fleet_agent.cs2_friend_code import encode_cs2_friend_code
from panel.rip.directory import build_directory
from panel.rip.fleet import (
    heartbeat_age, identity_is_current, identity_matches, registered_agents, slots_of,
    steam_known, steam_source_age,
)

UNBOUND_STEAM = "SteamID64 пока не определён"
MISSING_FRIEND_CODE = "Код друга CS2 не вычислен"
_BINDING_TEXT = {
    "verified": "Привязка подтверждена",
    "unbound": "Не привязан",
    "unconfirmed": "Привязка не подтверждена",
    "manually_bound": "Привязан вручную",
    "mismatch": "Привязка не совпадает",
}
_TRUSTED = frozenset({"steam_local", "gsi"})
_IDENTITY = {
    "steam_local": "локальный Steam",
    "gsi": "GSI",
    "unconfirmed": "не подтверждена",
    "mismatch": "не совпадает",
}


@dataclass(frozen=True)
class AccountRow:
    key: str
    name: str
    agent_id: str
    local_id: str
    steam_id64: str
    steam_origin: str
    observed_steam: str
    identity: str
    binding: str
    assigned: str
    status: str
    status_tone: str
    problem: str
    problem_tone: str
    confirmed: bool
    ready: bool
    friend_code: str
    friend_note: str
    detail: str
    searchable: str


@dataclass(frozen=True)
class AccountListLine:
    """One saved login on one computer. The same login on another PC is another line."""
    key: str
    agent_id: str
    login: str
    computer: str
    status: str
    status_tone: str
    binding: str
    steam_id64: str
    friend_code: str
    steam_text: str
    code_text: str

    @property
    def copyable(self) -> bool:
        return bool(self.friend_code)

    def identity_text(self) -> str:
        lines = [self.binding, self.steam_text]
        if self.friend_code:
            lines.append(f"Код друга: {self.friend_code}")
        elif self.code_text:
            lines.append(self.code_text)
        return "\n".join(line for line in lines if line)


@dataclass(frozen=True)
class AccountsView:
    summary: str
    notice: str
    metrics: tuple[tuple[str, str], ...]
    rows: tuple[AccountRow, ...]


def build_accounts(source: dict) -> AccountsView:
    rows = tuple(_catalog_rows(source) + _observed_only(source))
    with_steam = sum(1 for row in rows if row.steam_origin == "catalog" and steam_known(row.steam_id64))
    confirmed = sum(1 for row in rows if row.confirmed)
    assigned = sum(1 for row in rows if row.assigned)
    attention = sum(1 for row in rows if row.problem_tone in {"warn", "danger"})
    return AccountsView(
        summary="Каталог, обнаруженные SteamID64 и назначения. Запись каталога отсюда не меняется.",
        notice=_pair_notice(source),
        metrics=(
            (str(len(rows)), "Всего"),
            (str(with_steam), "Со SteamID64"),
            (str(confirmed), "Подтверждено"),
            (str(assigned), "Назначено"),
            (str(attention), "Требуют внимания"),
        ),
        rows=rows,
    )


def account_list_lines(source: dict, accounts: AccountsView | None = None) -> tuple[AccountListLine, ...]:
    """Saved logins, each joined to the catalog row of that same computer."""
    directory = build_directory(source or {})
    view = accounts if accounts is not None else build_accounts(source or {})
    by_key = {row.key: row for row in view.rows if row.steam_origin != "observation"}
    catalogs = source.get("catalogs") if isinstance(source.get("catalogs"), dict) else {}
    lines = []
    for saved in directory.accounts:
        account = _catalog_match(saved.agent_id, saved.login, catalogs.get(saved.agent_id), by_key)
        lines.append(_list_line(saved, account))
    return tuple(lines)


def choose_invite_partner(
    lines: tuple[AccountListLine, ...], leader_agent: str, leader_login: str,
    *, source: dict | None = None,
) -> tuple[AccountListLine | None, str]:
    """The one other computer whose friend code is already confirmed."""
    wanted = str(leader_login or "").strip().lower()
    pair_agents = {
        "pc1": "pc2",
        "pc2": "pc1",
        "pc3": "pc4",
        "pc4": "pc3",
    }
    target_agent = pair_agents.get(str(leader_agent).strip().lower())
    if target_agent is None:
        return None, "No configured partner for this agent."
    others = [
        line for line in lines
        if str(line.agent_id).strip().lower() == target_agent
        and line.friend_code and line.steam_id64
    ]
    if len(others) == 1:
        return others[0], ""
    if not others:
        return None, "Нет подтверждённого напарника."
    # Several accounts exist on the paired PC. Never pick an arbitrary login.
    if isinstance(source, dict):
        agents = source.get("agents")
        observed = agents.get(target_agent) if isinstance(agents, dict) else None
        if identity_is_current(observed):
            active_steam = str(observed.get("steam_id64") or "")
            active = [line for line in others if line.steam_id64 == active_steam]
            if len(active) == 1:
                return active[0], ""
            return None, "Активный Steam-аккаунт напарника не совпадает с каталогом."
        # A specifically assigned fleet slot is a safe fallback when no
        # contradictory Steam identity was observed on the paired PC.
        observed_steam = (
            str(observed.get("steam_id64") or "")
            if isinstance(observed, dict) else ""
        )
        if not steam_known(observed_steam):
            slots = source.get("slots")
            assigned_ids = {
                str(slot.get("steam_id64") or "")
                for slot in (slots if isinstance(slots, list) else [])
                if isinstance(slot, dict)
                and str(slot.get("agent_id") or "").strip().lower() == target_agent
                and steam_known(str(slot.get("steam_id64") or ""))
            }
            assigned = [line for line in others if line.steam_id64 in assigned_ids]
            if len(assigned) == 1 and len(assigned_ids) == 1:
                return assigned[0], ""
    return None, "Не удалось определить активный аккаунт напарника."


def _catalog_match(agent_id: str, login: str, items, by_key: dict[str, AccountRow]) -> AccountRow | None:
    if not isinstance(items, list):
        return None
    wanted = login.strip().lower()
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("login") or item.get("display_name") or "").strip().lower()
        if name != wanted:
            continue
        local_id = str(item.get("local_account_id") or "")
        return by_key.get(f"{agent_id}:{local_id}")
    return None


def _list_line(saved, account: AccountRow | None) -> AccountListLine:
    raw = str(account.binding if account is not None else "") or ""
    binding = _BINDING_TEXT.get(raw, raw or "Неизвестно")
    steam = account.steam_id64 if account is not None and steam_known(account.steam_id64) else ""
    verified = raw == "verified" and bool(steam)
    code = account.friend_code if verified and account is not None else ""
    if not verified:
        return AccountListLine(
            saved.key, saved.agent_id, saved.login, saved.computer, saved.status, saved.status_tone,
            binding, "", "", UNBOUND_STEAM, "",
        )
    return AccountListLine(
        saved.key, saved.agent_id, saved.login, saved.computer, saved.status, saved.status_tone,
        binding, steam, code, f"SteamID64: {steam}", code or MISSING_FRIEND_CODE,
    )


def assess_assignment(source: dict, row: AccountRow, slot: int) -> tuple[bool, str]:
    """Whether a later prepare could target this account and slot. This does not write."""
    if row.steam_origin != "catalog":
        return False, "Обнаруженный SteamID64 не записан в каталог. Сначала нужна отдельная привязка."
    if not steam_known(row.steam_id64):
        return False, "В каталоге нет SteamID64. Обнаруженное значение само не записывается."
    if slot not in {1, 2, 3, 4}:
        return False, "Компьютер слота неизвестен."
    facts = slots_of(source)
    same = [
        fact for fact in facts.values()
        if steam_known(fact.steam_id64) and fact.steam_id64 == row.steam_id64
    ]
    others = [fact for fact in same if fact.slot != slot]
    if others:
        names = ", ".join(f"PC-0{fact.slot}" for fact in others)
        return False, f"Этот SteamID64 уже указан в {names}."
    target = facts[slot]
    if steam_known(target.steam_id64) and target.steam_id64 != row.steam_id64:
        return False, f"PC-0{slot} уже содержит другой аккаунт."
    if target.agent_id and row.agent_id and target.agent_id != row.agent_id:
        return False, "Агент слота и компьютер каталога не совпадают."
    observed = _observed(source, row.agent_id)
    if not identity_is_current(observed):
        return False, "Наблюдение SteamID64 устарело или источник не подтверждён. Старое значение не привязывается."
    found = str(observed.get("steam_id64") or "")
    if steam_known(found) and found != row.steam_id64:
        return False, "На компьютере сейчас другой SteamID64."
    if not steam_known(found) or str(observed.get("identity") or "") not in _TRUSTED:
        return False, "Личность ещё не подтверждена."
    return True, ""


def _catalog_rows(source: dict) -> list[AccountRow]:
    rows = []
    catalogs = source.get("catalogs") or {}
    if not isinstance(catalogs, dict):
        return rows
    for agent_id, items in catalogs.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                rows.append(_catalog_row(str(agent_id), item, source))
    return rows


def _catalog_row(agent_id: str, item: dict, source: dict) -> AccountRow:
    local_id = str(item.get("local_account_id") or "")
    steam = str(item.get("steam_id64") or "")
    name = " ".join(str(item.get("display_name") or "").split()) or (local_id[:8] or "без имени")
    binding = str(item.get("binding_status") or "") or "Неизвестно"
    observed = _observed(source, agent_id)
    found = str(observed.get("steam_id64") or "") if isinstance(observed, dict) else ""
    historical = _stale(observed)
    slots = _matching_slots(source, steam, agent_id)
    assigned = ""
    if len(slots) == 1:
        assigned = f"PC-0{slots[0]}"
    confirmed = _confirmed(source, agent_id, steam, observed, slots)
    ready = confirmed and isinstance(observed, dict) and observed.get("cs2_running") is True
    problem, tone = _problem(steam, observed, historical, slots, confirmed, found)
    status, status_tone = (problem, tone) if problem else ("Готов к операции" if ready else "Подтверждён", "ok" if ready else "muted")
    code = encode_cs2_friend_code(steam) if steam_known(steam) else ""
    note = _friend_note(code, steam)
    return AccountRow(
        key=f"{agent_id}:{local_id}",
        name=name,
        agent_id=agent_id,
        local_id=local_id or "Неизвестно",
        steam_id64=steam if steam_known(steam) else "",
        steam_origin="catalog" if steam_known(steam) else "none",
        observed_steam=found if steam_known(found) else "",
        identity=_identity_text(observed, historical),
        binding=binding,
        assigned=assigned,
        status=status,
        status_tone=status_tone,
        problem=problem,
        problem_tone=tone,
        confirmed=confirmed,
        ready=ready,
        friend_code=code,
        friend_note=note,
        detail=_detail(agent_id, local_id, steam, found, observed, binding, assigned, historical, code, note),
        searchable=" ".join((name, agent_id, local_id, steam, found, code, assigned)).lower(),
    )


def _observed_only(source: dict) -> list[AccountRow]:
    known = set()
    catalogs = source.get("catalogs") or {}
    if isinstance(catalogs, dict):
        for agent_id, items in catalogs.items():
            for item in items or []:
                if isinstance(item, dict) and steam_known(str(item.get("steam_id64") or "")):
                    known.add((str(agent_id), str(item.get("steam_id64"))))
    rows = []
    for agent in registered_agents(source).values():
        observed = _observed(source, agent.agent_id)
        found = str(observed.get("steam_id64") or "") if isinstance(observed, dict) else ""
        if not steam_known(found) or (agent.agent_id, found) in known:
            continue
        historical = _stale(observed)
        code = "" if historical else encode_cs2_friend_code(found)
        note = "Вычислен из наблюдения. В каталог не записан и в CS2 не проверен." if code else "Код не вычислен: наблюдение не подтверждено."
        slots = _matching_slots(source, found, agent.agent_id)
        assigned = f"PC-0{slots[0]}" if len(slots) == 1 else ""
        if len(slots) > 1:
            problem, tone = "Назначение неоднозначно", "danger"
        elif historical:
            problem, tone = "Наблюдение устарело", "warn"
        else:
            problem, tone = "В каталоге нет записи. Регистрацию выполняет агент этого компьютера.", "warn"
        rows.append(AccountRow(
            key=f"observed:{agent.agent_id}",
            name=f"Обнаружен на {agent.agent_id}",
            agent_id=agent.agent_id,
            local_id="Нет в каталоге",
            steam_id64=found,
            steam_origin="observation",
            observed_steam=found,
            identity=_identity_text(observed, historical),
            binding="Не привязан",
            assigned=assigned,
            status=problem,
            status_tone=tone,
            problem=problem,
            problem_tone=tone,
            confirmed=False,
            ready=False,
            friend_code=code,
            friend_note=note,
            detail=_detail(agent.agent_id, "", "", found, observed, "Не привязан", assigned, historical, code, note),
            searchable=f"{agent.agent_id} {found} {code} {assigned}".lower(),
        ))
    return rows


def _problem(steam: str, observed, historical: bool, slots: list[int], confirmed: bool, found: str) -> tuple[str, str]:
    if not steam_known(steam):
        return "В каталоге нет SteamID64", "warn"
    if len(slots) > 1:
        return "Назначение неоднозначно", "danger"
    if historical:
        return "Наблюдение устарело", "warn"
    if steam_known(found) and found != steam:
        return "Обнаружен другой аккаунт", "danger"
    if not isinstance(observed, dict) or str(observed.get("link") or "") == "offline":
        return "Нет свежего наблюдения", "warn"
    if not confirmed and not slots:
        return "Назначение отсутствует", "warn"
    if not confirmed:
        return "Личность не подтверждена", "warn"
    return "", "muted"


def _confirmed(source: dict, agent_id: str, steam: str, observed, slots: list[int]) -> bool:
    if len(slots) != 1 or not steam_known(steam) or not isinstance(observed, dict):
        return False
    if not identity_is_current(observed):
        return False
    if str(observed.get("identity") or "") not in _TRUSTED:
        return False
    fact = slots_of(source)[slots[0]]
    if fact.agent_id and fact.agent_id != agent_id:
        return False
    if fact.steam_id64 != steam:
        return False
    return identity_matches(steam, observed) is True and str(observed.get("steam_id64") or "") == steam


def _matching_slots(source: dict, steam: str, agent_id: str) -> list[int]:
    if not steam_known(steam):
        return []
    found = []
    for fact in slots_of(source).values():
        if fact.steam_id64 == steam and (not fact.agent_id or fact.agent_id == agent_id):
            found.append(fact.slot)
    return found


def _pair_notice(source: dict) -> str:
    facts = slots_of(source)
    first = facts[1]
    second = facts[2]
    missing = []
    if not first.agent_id or not steam_known(first.steam_id64):
        missing.append("PC-01")
    if not second.agent_id or not steam_known(second.steam_id64):
        missing.append("PC-02")
    if missing:
        return (
            "Для пары PC-01 и PC-02 не назначено: " + ", ".join(missing) + ". "
            "PC-03 и PC-04 для этой пары не нужны. Обнаруженный SteamID64 в каталог сам не записывается."
        )
    return "Черновик пары PC-01 и PC-02 заполнен. Это ещё не подтверждённая готовность."


def _stale(observed) -> bool:
    """A lost heartbeat or an old Steam source is not a current account."""
    if not isinstance(observed, dict):
        return False
    if str(observed.get("link") or "") != "healthy":
        return True
    if steam_known(str(observed.get("steam_id64") or "")) and not identity_is_current(observed):
        return True
    return False


def _age_text(value: float | None) -> str:
    if value is None:
        return "неизвестен"
    return f"{value:.1f} с"


def _observed(source: dict, agent_id: str):
    observed = (source.get("agents") or {}).get(agent_id)
    return observed if isinstance(observed, dict) else None


def _identity_text(observed, historical: bool) -> str:
    if not isinstance(observed, dict):
        return "Неизвестно"
    if historical:
        return "Последнее наблюдение"
    return _IDENTITY.get(str(observed.get("identity") or ""), "Неизвестно")


def _friend_note(code: str, steam: str) -> str:
    if not steam_known(steam):
        return "Код друга CS2 не вычислен: в каталоге нет SteamID64."
    if not code:
        return "SteamID64 не даёт код друга CS2."
    return "Вычислен из SteamID64 каталога. В интерфейсе CS2 не проверен. Это не party_code."


def _detail(agent_id: str, local_id: str, steam: str, found: str, observed, binding: str,
            assigned: str, historical: bool, code: str, note: str) -> str:
    prefix = "Последнее наблюдение не подтверждает аккаунт.\n" if historical else ""
    lines = [
        f"Компьютер каталога: {agent_id or 'Неизвестно'}",
        f"Локальный идентификатор: {local_id or 'Неизвестно'}",
        f"SteamID64 каталога: {steam if steam_known(steam) else 'нет'}",
        f"Наблюдаемый SteamID64: {found if steam_known(found) else 'нет'}",
        f"Источник: {_identity_text(observed, historical)}",
        f"Heartbeat: {_age_text(heartbeat_age(observed))}",
        f"Возраст источника SteamID64: {_age_text(steam_source_age(observed))}",
        f"Привязка: {binding or 'Неизвестно'}",
        f"Назначение: {assigned or 'отсутствует'}",
        f"Код друга CS2: {code or 'нет'}",
        note,
        "party_code не вычисляется и этим кодом не заменяется.",
    ]
    return prefix + "\n".join(lines)
