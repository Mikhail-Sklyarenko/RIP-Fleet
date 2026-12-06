"""Decide whether this computer may store a SteamID64 it just measured.

The decision never matches a row by display name, computer name, or list order.
Applying it requires the catalog object that belongs to the measuring agent.
"""
from __future__ import annotations

from core.wingman_fleet.accounts import CatalogError, parse_steam_id64

FRESH_SEC = 3.0
_TRUSTED = frozenset({"steam_local", "gsi"})


def bind_decision(rows: list[dict], local_account_id: str, steam_id64: str, identity: str,
                  steam_age: float | None, *, confirm_rebind: bool = False) -> tuple[bool, str]:
    fresh, reason = _fresh(steam_id64, identity, steam_age)
    if not fresh:
        return False, reason
    if not str(local_account_id or "").strip():
        return False, "Запись каталога не выбрана."
    matches = [row for row in rows if str(row.get("local_account_id") or "") == local_account_id]
    if len(matches) != 1:
        return False, "Запись каталога не найдена на этом компьютере."
    others = [
        row for row in rows
        if str(row.get("steam_id64") or "") == steam_id64 and str(row.get("local_account_id") or "") != local_account_id
    ]
    if others:
        return False, "Этот SteamID64 уже привязан к другой записи этого компьютера."
    current = str(matches[0].get("steam_id64") or "")
    if current and current != steam_id64:
        if not confirm_rebind:
            return False, "У записи уже другой SteamID64. Повторная привязка требует отдельного подтверждения."
        return True, ""
    if current == steam_id64:
        return True, "Эта запись уже хранит тот же SteamID64."
    return True, ""


def register_decision(rows: list[dict], steam_id64: str, identity: str,
                      steam_age: float | None) -> tuple[bool, str]:
    fresh, reason = _fresh(steam_id64, identity, steam_age)
    if not fresh:
        return False, reason
    if rows:
        return False, "На компьютере уже есть записи каталога. Выберите одну для привязки."
    return True, ""


def perform_catalog_command(catalog, measured, command_type: str, params: dict) -> str:
    """Apply a bind or registration after a measurement taken on this computer."""
    identity = str(getattr(getattr(measured, "identity", None), "value", "") or "")
    observed = str(getattr(measured, "steam_id64", "") or "")
    requested = str(params.get("steam_id64") or "")
    if not observed or observed != requested:
        raise CatalogError("измеренный SteamID64 не совпадает с запросом")
    rows = [dict(row) for row in catalog.accounts()]
    if command_type == "bind_account":
        allowed, reason = bind_decision(
            rows, str(params.get("local_account_id") or ""), observed, identity, 0.0,
            confirm_rebind=bool(params.get("confirm_rebind")),
        )
        if not allowed:
            raise CatalogError(reason)
        catalog.bind(
            str(params["local_account_id"]), observed, source=identity,
            confirm_rebind=bool(params.get("confirm_rebind")),
        )
        catalog.note_identity(str(params["local_account_id"]), observed, source=identity,
                              identity_status=identity, now=catalog_now(catalog))
        return "bound"
    if command_type == "register_account":
        allowed, reason = register_decision(rows, observed, identity, 0.0)
        if not allowed:
            if len(rows) == 1 and str(rows[0].get("steam_id64") or "") == observed:
                return "registered"
            raise CatalogError(reason)
        catalog.register_observed(observed, display_name=str(params.get("display_name") or ""), source=identity)
        return "registered"
    raise CatalogError("команда каталога не поддерживается")


def catalog_now(catalog) -> float:
    import time
    return float(getattr(catalog, "clock", time.time)())


def _fresh(steam_id64: str, identity: str, steam_age: float | None) -> tuple[bool, str]:
    try:
        parse_steam_id64(steam_id64)
    except CatalogError:
        return False, "SteamID64 непригоден."
    if identity not in _TRUSTED:
        return False, "Источник SteamID64 не является доказательством."
    if steam_age is None or steam_age < 0 or steam_age > FRESH_SEC:
        return False, "Наблюдение SteamID64 устарело."
    return True, ""
