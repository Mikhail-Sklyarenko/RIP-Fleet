"""SteamID64 binding after an account launch. Temporary catalogs only."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from core.wingman_fleet.models import Identity
from modules.fleet_accounts.catalog import AccountCatalog
from modules.fleet_agent.cs2_friend_code import decode_cs2_friend_code, encode_cs2_friend_code
from modules.fleet_agent.identity import SteamIdentity
from modules.fleet_agent.service import AgentService
from modules.fleet_agent.steam_id_bind import confirm_launched_steam

LOGIN = "zoigf09g"
STEAM = "76561197960287930"
OTHER = "76561198000000011"
CODE = "SUCVS-FADA"


def _catalog(tmp_path, login: str = LOGIN) -> AccountCatalog:
    catalog = AccountCatalog(tmp_path / "catalog.db", agent_id="pc1")
    catalog.sync_logins([login])
    return catalog


def _remembered(*pairs: tuple[str, str]) -> list[SteamIdentity]:
    return [SteamIdentity(Identity.UNCONFIRMED, steam, "", name) for steam, name in pairs]


def _steam_of(catalog: AccountCatalog, login: str = LOGIN) -> str:
    row = catalog.by_login(login)
    return "" if row is None else str(row["steam_id64"] or "")


def test_active_user_match_stores_and_verifies_the_steam_id(tmp_path):
    catalog = _catalog(tmp_path)
    error = confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=STEAM,
    )
    row = catalog.by_login(LOGIN)
    assert error == ""
    assert row["steam_id64"] == STEAM
    assert row["binding_status"] == "verified"
    assert len(catalog.history(row["local_account_id"])) == 1
    code = encode_cs2_friend_code(row["steam_id64"])
    assert code == CODE
    assert decode_cs2_friend_code(code) == STEAM


def test_missing_loginusers_entry_does_not_write(tmp_path):
    catalog = _catalog(tmp_path)
    error = confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, "other_login")), active_steam=STEAM,
    )
    assert "не найден в loginusers.vdf" in error
    assert _steam_of(catalog) == ""
    assert catalog.history(catalog.by_login(LOGIN)["local_account_id"]) == []


def test_duplicate_account_names_do_not_write(tmp_path):
    catalog = _catalog(tmp_path)
    remembered = _remembered((STEAM, LOGIN), (OTHER, LOGIN))
    error = confirm_launched_steam(catalog, LOGIN, remembered, active_steam=STEAM)
    assert "несколько записей" in error
    assert _steam_of(catalog) == ""


def test_active_user_mismatch_does_not_write(tmp_path):
    catalog = _catalog(tmp_path)
    error = confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=OTHER,
    )
    assert "ActiveUser не совпадает" in error
    assert _steam_of(catalog) == ""


def test_loginusers_alone_is_not_confirmation(tmp_path):
    catalog = _catalog(tmp_path)
    error = confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam="",
    )
    assert "loginusers.vdf недостаточен" in error
    assert _steam_of(catalog) == ""
    assert catalog.by_login(LOGIN)["binding_status"] == "unbound"


def test_stored_steam_id_conflict_is_left_unchanged(tmp_path):
    catalog = _catalog(tmp_path)
    row = catalog.by_login(LOGIN)
    catalog.bind(row["local_account_id"], OTHER, source="steam_local")
    error = confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=STEAM,
    )
    saved = catalog.by_login(LOGIN)
    assert "другой SteamID64" in error
    assert saved["steam_id64"] == OTHER
    assert saved["binding_status"] != "verified"
    assert len(catalog.history(row["local_account_id"])) == 1


def test_repeat_launch_does_not_bind_again(tmp_path):
    catalog = _catalog(tmp_path)
    assert confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=STEAM,
    ) == ""
    local_id = catalog.by_login(LOGIN)["local_account_id"]
    assert confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=STEAM,
    ) == ""
    saved = catalog.by_login(LOGIN)
    assert saved["steam_id64"] == STEAM
    assert saved["binding_status"] == "verified"
    assert len(catalog.history(local_id)) == 1
    assert encode_cs2_friend_code(saved["steam_id64"]) == CODE


def test_fresh_gsi_must_match_and_a_stale_reading_does_not_block(tmp_path):
    catalog = _catalog(tmp_path)
    rejected = confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=STEAM,
        gsi_steam=OTHER, gsi_fresh=True,
    )
    assert "GSI" in rejected
    assert _steam_of(catalog) == ""
    accepted = confirm_launched_steam(
        catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=STEAM,
        gsi_steam=OTHER, gsi_fresh=False,
    )
    assert accepted == ""
    assert catalog.by_login(LOGIN)["binding_status"] == "verified"
    assert catalog.history(catalog.by_login(LOGIN)["local_account_id"])[0]["source"] == "steam_local"


def test_launch_hook_stores_a_match_and_reports_a_conflict(tmp_path):
    catalog = _catalog(tmp_path)

    class Reader:
        def remembered_accounts(self):
            return _remembered((STEAM, LOGIN))

        def probe(self):
            return SteamIdentity(Identity.STEAM_LOCAL, STEAM, "", LOGIN)

    agent = AgentService.__new__(AgentService)
    agent.catalog = catalog
    agent.launch_identity = Reader()
    agent.backend = SimpleNamespace(
        config=SimpleNamespace(steam_login_timeout_sec=1, cs2_window_wait_timeout_sec=1),
        gsi=SimpleNamespace(view=lambda: SimpleNamespace(steam_id64=STEAM, fresh=True)),
    )
    with patch("modules.fleet_agent.account_launch.run_saved_account", return_value={
        "login": LOGIN, "status": "ready", "error": "",
    }):
        ready = agent._run_saved_account(LOGIN, "op")
    assert ready["status"] == "ready"
    assert catalog.by_login(LOGIN)["steam_id64"] == STEAM
    assert catalog.by_login(LOGIN)["binding_status"] == "verified"
    assert encode_cs2_friend_code(catalog.by_login(LOGIN)["steam_id64"]) == CODE
    assert catalog.history(catalog.by_login(LOGIN)["local_account_id"])[0]["source"] == "gsi"

    Reader.probe = lambda self: SteamIdentity(Identity.STEAM_LOCAL, OTHER, "", LOGIN)
    with patch("modules.fleet_agent.account_launch.run_saved_account", return_value={
        "login": LOGIN, "status": "ready", "error": "",
    }):
        rejected = agent._run_saved_account(LOGIN, "op")
    assert rejected["status"] == "steam"
    assert "ActiveUser не совпадает" in rejected["error"]
    assert catalog.by_login(LOGIN)["steam_id64"] == STEAM
    assert len(catalog.history(catalog.by_login(LOGIN)["local_account_id"])) == 1
