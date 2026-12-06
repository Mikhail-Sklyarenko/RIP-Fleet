"""Bind a launched login to the SteamID64 this computer is actually using.

loginusers.vdf can name the SteamID64 of a remembered login. It is not proof
that this login is the account signed in now. The write goes through the
existing catalog bind and note_identity path only after ActiveUser matches,
and after a fresh GSI steam id matches when one is available.
"""
from __future__ import annotations

import time

from core.wingman_fleet.account_bind import bind_decision
from core.wingman_fleet.accounts import BindingStatus, CatalogError, parse_steam_id64
from modules.fleet_agent.identity import SteamIdentity

_PREFIX = "SteamID64 не подтверждён. "


def remembered_steam_for_login(remembered: list[SteamIdentity], login: str) -> tuple[str, str]:
    """Return the single SteamID64 whose AccountName is this login.

    The result is only a candidate. An empty ActiveUser still leaves it unconfirmed.
    """
    wanted = str(login or "").strip().lower()
    found: list[str] = []
    for item in remembered:
        name = str(getattr(item, "account_name", "") or "").strip().lower()
        if not wanted or name != wanted:
            continue
        try:
            steam = parse_steam_id64(getattr(item, "steam_id64", ""))
        except CatalogError:
            continue
        if steam not in found:
            found.append(steam)
    if not found:
        return "", _PREFIX + "Аккаунт не найден в loginusers.vdf."
    if len(found) > 1:
        return "", _PREFIX + "В loginusers.vdf несколько записей с этим логином."
    return found[0], ""


def confirm_launched_steam(
    catalog, login: str, remembered: list[SteamIdentity], *, active_steam: str,
    gsi_steam: str = "", gsi_fresh: bool = False,
) -> str:
    """Save the confirmed SteamID64. Return "" or a reason. A rejection writes nothing."""
    candidate, reason = remembered_steam_for_login(remembered, login)
    if reason:
        return reason
    try:
        active = parse_steam_id64(active_steam)
    except CatalogError:
        return _PREFIX + "Текущий аккаунт Steam не подтверждён. loginusers.vdf недостаточен."
    if active != candidate:
        return _PREFIX + "ActiveUser не совпадает с записью loginusers.vdf."
    source = "steam_local"
    if gsi_fresh:
        try:
            observed_gsi = parse_steam_id64(gsi_steam)
        except CatalogError:
            return _PREFIX + "GSI сообщил другой SteamID64."
        if observed_gsi != candidate:
            return _PREFIX + "GSI сообщил другой SteamID64."
        source = "gsi"
    return _store_confirmed(catalog, login, candidate, source)


def _store_confirmed(catalog, login: str, steam_id: str, source: str) -> str:
    row = catalog.by_login(login)
    if row is None:
        return _PREFIX + "Аккаунт не найден в каталоге."
    local_id = str(row["local_account_id"])
    rows = [dict(item) for item in catalog.accounts()]
    allowed, reason = bind_decision(rows, local_id, steam_id, source, 0.0)
    if not allowed:
        if "другой SteamID64" in reason:
            return _PREFIX + "В каталоге уже сохранён другой SteamID64."
        return _PREFIX + (reason or "Привязка отклонена.")
    current = str(row["steam_id64"] or "")
    if current != steam_id:
        catalog.bind(local_id, steam_id, source=source)
    catalog.note_identity(
        local_id, steam_id, source=source, identity_status=source, now=time.time(),
    )
    saved = catalog.by_login(login)
    if saved is None or str(saved["steam_id64"] or "") != steam_id:
        return _PREFIX + "Каталог не сохранил SteamID64."
    if str(saved["binding_status"] or "") != BindingStatus.VERIFIED.value:
        return _PREFIX + "Каталог не подтвердил SteamID64."
    return ""
