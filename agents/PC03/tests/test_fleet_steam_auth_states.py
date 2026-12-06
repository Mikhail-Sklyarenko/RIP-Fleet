"""Five Steam authorization states for a saved-account launch. Stubs only."""
from __future__ import annotations

from modules.fleet_agent.account_launch import decide
from modules.fleet_agent.steam_id_bind import confirm_launched_steam
from tests.test_fleet_account_launch import LOGIN, OTHER, _ready, _run, _view
from tests.test_steam_id_bind import STEAM, _catalog, _remembered

FOREIGN = "76561198000000010"


def _main(name: str, steam_id: str = "", catalog_id: str = "") -> object:
    return _view(
        steam=True, cs2=False, identity="steam_local", account_name=name, age=0,
        auth_window="main", steam_id64=steam_id, catalog_steam_id64=catalog_id,
    )


def test_closed_steam_remembering_another_account_signs_in_the_assigned_one():
    remembered = _view(remembered_login=OTHER, auto_login=OTHER, password_saved=True)
    assert decide(LOGIN, remembered).action == "sign_in"
    empty_auto = _view(remembered_login=OTHER, auto_login="", password_saved=True)
    assert decide(LOGIN, empty_auto).action == "sign_in"
    result, started, signed = _run([remembered, remembered, _main(LOGIN)], sign="ok")
    assert signed == [LOGIN]
    assert started[0] == ("steam.exe",)
    assert result["status"] != "other"
    assert result.get("error_code") != "OTHER_ACCOUNT"


def test_login_window_signs_in_when_no_active_session_is_proven():
    blank = _view(steam=True, cs2=False, auth_window="login", identity="unconfirmed", age=None)
    named = _view(
        steam=True, cs2=False, auth_window="login", identity="steam_local",
        account_name=OTHER, age=0,
    )
    assert decide(LOGIN, blank).action == "sign_in"
    assert decide(LOGIN, named).action == "sign_in"
    result, started, signed = _run([blank, blank, _main(LOGIN)], sign="ok")
    assert signed == [LOGIN]
    assert started[0] == ("steam.exe",)
    assert result.get("error_code") != "OTHER_ACCOUNT"


def test_confirmed_assigned_session_is_reused():
    current = _main(LOGIN, STEAM, STEAM)
    assert decide(LOGIN, current).action == "use"
    result, started, signed = _run([current, current], sign="ok")
    assert signed == []
    assert started == [("cs2.exe",)]
    assert result["status"] == "ready"


def test_confirmed_other_account_stays_blocked():
    foreign = _main(OTHER, FOREIGN, STEAM)
    assert decide(LOGIN, foreign).action == "other"
    result, started, signed = _run([foreign], sign="ok")
    assert result["status"] == "other"
    assert result["error_code"] == "OTHER_ACCOUNT"
    assert started == [] and signed == []


def test_unconfirmed_state_blocks_without_starting_or_closing_steam():
    cases = [
        _view(steam=True, auth_window="unknown", identity="unconfirmed", age=None),
        _view(steam=True, auth_window="login", cs2=True, identity="unconfirmed", age=None),
        _view(steam=True, auth_window="login", session_interactive=None, identity="unconfirmed", age=None),
        _view(steam=True, auth_window="login", session_interactive=False, identity="unconfirmed", age=None),
        _view(remembered_known=False),
        _view(auto_login=None),
        _view(auto_login=OTHER, remembered_login=LOGIN, password_saved=True),
        _view(steam=None),
        _view(steam=True, identity="steam_local", account_name=LOGIN, age=30, auth_window="main"),
        _main(LOGIN, FOREIGN, STEAM),
    ]
    for view in cases:
        assert decide(LOGIN, view).action not in {"launch", "sign_in", "use"}
        result, started, signed = _run([view], sign="ok")
        assert started == [] and signed == []
        assert result["status"] in {"error", "other"}


def test_matching_saved_password_still_launches_without_typing():
    saved = _ready()
    assert decide(LOGIN, saved).action == "launch"
    result, started, signed = _run([saved, saved, _main(LOGIN)], sign="ok")
    assert signed == []
    assert started == [("steam.exe",), ("cs2.exe",)]
    assert result["status"] == "ready"


def test_after_authorization_a_different_steam_id_is_not_stored(tmp_path):
    catalog = _catalog(tmp_path, LOGIN)
    try:
        error = confirm_launched_steam(
            catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=FOREIGN,
        )
        assert "не совпадает" in error
        assert catalog.by_login(LOGIN)["steam_id64"] == ""
        assert confirm_launched_steam(
            catalog, LOGIN, _remembered((STEAM, LOGIN)), active_steam=STEAM,
        ) == ""
        assert catalog.by_login(LOGIN)["steam_id64"] == STEAM
    finally:
        catalog.close()
