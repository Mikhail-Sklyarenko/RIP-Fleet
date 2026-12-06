"""Saved-account launch. Fixtures and stubs only: no real Steam, vault, or working database."""
from __future__ import annotations

import json
import threading
from dataclasses import replace
from core.wingman_fleet.account_launch import LaunchMailbox
from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.models import Observation, to_dict
from core.wingman_fleet.store import FleetStore
from modules.fleet_accounts.catalog import AccountCatalog
from modules.fleet_agent.account_launch import SteamView, run_saved_account
from modules.fleet_agent.journal import CommandJournal
from modules.fleet_agent.service import AgentService
from modules.fleet_agent.transport import InProcessTransport
from modules.launcher.options import get_steam_launch_argv
from tests.test_fleet_acceptance import _Quiet

TOKEN = "t" * 32
LOGIN = "saved_login"
OTHER = "other_login"
PASSWORD = "not-a-real-password"


def _view(**kwargs) -> SteamView:
    base = dict(
        steam=False, cs2=False, identity="unconfirmed", steam_id64="", account_name="",
        age=None, session_interactive=True, vault_code="ok", vault_has_login=True,
        catalog_found=True, catalog_steam_id64="", remembered_known=True, remembered_login="",
        auto_login="",
    )
    base.update(kwargs)
    return SteamView(**base)


def _ready(**kwargs) -> SteamView:
    return _view(remembered_login=LOGIN, password_saved=True, **kwargs)


def _run(script: list[SteamView], *, sign=None, attempts: int = 4, menu="ready", cs2_appears: bool = True,
         game_attempts: int | None = None, client_size=None):
    started = []
    signed = []
    launched = {"cs2": False}

    def start_steam():
        started.append(("steam.exe",))

    def start_cs2():
        launched["cs2"] = True
        started.append(("cs2.exe",))

    def sign_in(login):
        signed.append(login)
        return sign

    cursor = {"n": 0}

    def view():
        item = script[min(cursor["n"], len(script) - 1)]
        cursor["n"] += 1
        if launched["cs2"] and cs2_appears and item.cs2 is False:
            item = replace(item, cs2=True)
        return item

    result = run_saved_account(
        LOGIN, view=view, start_steam=start_steam, start_cs2=start_cs2,
        menu=lambda: menu, game_attempts=game_attempts,
        sign_in=sign_in if sign is not None else None,
        pause=lambda _delay: None, attempts=attempts, client_size=client_size,
    )
    return result, started, signed


def test_launch_uses_the_local_saved_account_without_a_password_argument():
    result, started, signed = _run([_ready(), _ready(), _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main")])
    assert result["status"] == "ready"
    assert started == [("steam.exe",), ("cs2.exe",)]
    assert signed == []
    assert "-login" not in [item.lower() for item in get_steam_launch_argv()]
    assert PASSWORD not in json.dumps(result)


def test_remote_pc2_receives_the_launch_and_pc1_does_not(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, operator_token="o" * 32, clock=lambda: 20.0)
    book = AssignmentBook(store, clock=lambda: 20.0)
    coord.assignments = book
    book.register_agent("pc2", "agent-secret")
    agent = AgentService(
        "pc2", _Quiet(), InProcessTransport(coord), CommandJournal(tmp_path / "journal.db"),
        token=TOKEN, build_version="b", resource_manifest="m", inline=True,
        agent_token="agent-secret", registration_generation=1,
    )
    agent.launch_log_root = tmp_path / "logs"
    seen = []
    agent._launch_runner = lambda login, operation: seen.append((login, operation)) or {
        "status": "started", "error": "", "login": login,
    }
    try:
        assert agent.tick() is True and coord.agent_reachable("pc2")
        held = {}

        def wait() -> None:
            held["body"] = coord.launches.request(
                {"operation_id": "op-pc2", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=2,
            )

        thread = threading.Thread(target=wait)
        thread.start()
        thread.join(0.05)
        assert coord.launches.offer("pc1") is None
        assert agent.tick() is True
        for _ in range(30):
            if seen:
                break
            thread.join(0.02)
        assert seen == [(LOGIN, "op-pc2")]
        for _ in range(30):
            if agent._launch_desk_unsent():
                break
            thread.join(0.02)
        assert agent.tick() is True
        thread.join(2)
        assert held["body"]["status"] == "started"
        assert held["body"]["agent_id"] == "pc2"
        assert "password" not in held["body"]
    finally:
        store.close()


def test_the_same_login_on_two_computers_stays_on_the_requested_one(tmp_path):
    left = AccountCatalog(tmp_path / "pc1.db", agent_id="pc1")
    right = AccountCatalog(tmp_path / "pc2.db", agent_id="pc2")
    try:
        left.sync_logins([LOGIN], [LOGIN])
        right.sync_logins([LOGIN], [LOGIN])
        assert left.by_login(LOGIN)["local_account_id"] != right.by_login(LOGIN)["local_account_id"]
    finally:
        left.close()
        right.close()
    box = LaunchMailbox()
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "same", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=1,
    )))
    thread.start()
    thread.join(0.05)
    assert box.offer("pc1") is None
    offer = box.offer("pc2")
    assert offer["login"] == LOGIN
    box.complete("pc2", {"operation_id": "same", "login": LOGIN, "status": "started", "error": ""})
    thread.join(1)
    assert held["body"]["agent_id"] == "pc2"


def test_absent_steam_is_allowed_to_start_only_after_a_definite_reading():
    result, started, _signed = _run([
        _ready(), _ready(), _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main"),
    ])
    assert result["status"] == "ready" and ("steam.exe",) in started and ("cs2.exe",) in started


def test_the_requested_account_already_running_does_not_start_steam_again():
    current = _view(steam=True, cs2=True, identity="steam_local", account_name=LOGIN, age=0.4, auth_window="main")
    result, started, signed = _run([current, current])
    assert result["status"] == "already"
    assert result["error"] == ""
    assert started == [] and signed == []


def test_another_running_account_is_left_untouched():
    current = _view(steam=True, identity="steam_local", account_name=OTHER, age=0.2, auth_window="main")
    result, started, signed = _run([current])
    assert result["status"] == "other"
    assert result["error"] == "На компьютере уже запущен другой аккаунт"
    assert started == [] and signed == []


def test_running_cs2_blocks_a_new_launch():
    result, started, _signed = _run([_ready(cs2=True)])
    assert result["status"] == "error"
    assert "CS2" in result["error"]
    assert started == []


def test_unknown_steam_is_not_treated_as_stopped():
    result, started, _signed = _run([_ready(steam=None)])
    assert result["status"] == "error"
    assert "неизвестно" in result["error"]
    assert started == []
    unknown_cs2, started_cs2, _signed = _run([_ready(cs2=None)])
    assert unknown_cs2["status"] == "error" and started_cs2 == []


def test_a_stale_observation_is_not_a_successful_login():
    stale = _view(steam=True, identity="steam_local", account_name=LOGIN, age=30)
    result, started, _signed = _run([stale])
    assert result["status"] == "error"
    assert started == []
    unrelated = _view(steam=True, identity="steam_local", steam_id64="76561198000000010", account_name="", age=0)
    refused, started_again, _signed = _run([unrelated])
    assert refused["status"] == "error"
    assert "неизвестно" in refused["error"]
    assert started_again == []
    conflict = _view(
        steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main",
        steam_id64="76561198000000010", catalog_steam_id64="76561198000000011",
    )
    ambiguous, started_conflict, _signed = _run([conflict])
    assert ambiguous["status"] == "error" and started_conflict == []


def test_registry_active_user_with_the_login_window_open_is_not_a_completed_login():
    from modules.fleet_agent.account_launch import classify_auth_window
    open_login = _view(
        steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="login",
    )
    result, started, signed = _run([open_login])
    assert result["status"] == "error"
    assert result["status"] not in {"ready", "already", "started"}
    assert "недоступен" in result["error"]
    assert result.get("error_code") != "OTHER_ACCOUNT"
    assert started == [] and signed == []
    unknown = _view(
        steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="unknown",
    )
    refused, started_again, _signed = _run([unknown])
    assert refused["status"] == "error" and started_again == []
    assert classify_auth_window(LOGIN, login_open=lambda: True, main_visible=lambda _login: object()) == "login"
    assert classify_auth_window(LOGIN, login_open=lambda: False, main_visible=lambda _login: object()) == "main"

    def broken():
        raise RuntimeError("window query failed")

    assert classify_auth_window(LOGIN, login_open=broken, main_visible=lambda _login: object()) == "unknown"


def test_a_missing_local_account_does_not_start_steam():
    result, started, _signed = _run([_ready(catalog_found=False)])
    assert result["error"] == "Аккаунт не найден на этом компьютере."
    assert started == []


def test_an_unavailable_vault_stops_the_operation():
    for code in ("missing", "bad_key", "corrupt", "unreadable"):
        result, started, _signed = _run([_ready(vault_code=code, vault_has_login=False)])
        assert result["error"] == "Защищённое хранилище недоступно."
        assert started == []
    absent, started, _signed = _run([_ready(vault_has_login=False)])
    assert "хранилищ" in absent["error"] and started == []


def test_steam_guard_confirmation_is_shown_and_not_called_success():
    waiting = _view(steam=True, identity="unconfirmed", age=None)
    result, started, signed = _run([_ready(), _ready(), waiting], sign="guard", attempts=1)
    assert started == [("steam.exe",)] and signed == []
    assert result["status"] == "guard"
    assert result["error"] == "Требуется подтверждение"
    assert result["status"] != "started"


def test_closed_steam_signs_in_from_the_local_vault_then_waits_for_identity():
    from modules.fleet_agent.account_launch import _remembered
    assert _remembered({"76561198000000010": {
        "MostRecent": "1", "AccountName": LOGIN, "RememberPassword": "0",
    }}) == (True, LOGIN, False)
    assert _remembered({"76561198000000010": {
        "MostRecent": "1", "AccountName": LOGIN, "RememberPassword": "1", "AllowAutoLogin": "0",
    }}) == (True, LOGIN, False)
    assert _remembered({"76561198000000010": {
        "MostRecent": "1", "AccountName": LOGIN, "RememberPassword": "1",
    }}) == (True, LOGIN, True)
    waiting = _view()
    entered = _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main")
    result, started, signed = _run([waiting, waiting, entered], sign="ok")
    assert signed == [LOGIN]
    assert started[0] == ("steam.exe",)
    assert result["status"] == "ready"
    assert PASSWORD not in json.dumps(result)
    refused, started_named, signed_named = _run([_view(remembered_login=LOGIN, password_saved=False)])
    assert started_named == [] and signed_named == []
    assert refused["status"] == "error"
    assert "недоступен" in refused["error"]


def test_unconfirmed_sign_in_is_not_reported_as_started():
    waiting = _view(steam=True, identity="unconfirmed", age=None)
    result, started, signed = _run([_ready(), _ready(), waiting], sign="failed", attempts=1)
    assert started == [("steam.exe",)] and signed == []
    assert result["status"] == "guard"
    assert result["error"] == "Требуется подтверждение"


def test_agent_disconnect_does_not_offer_the_launch():
    box = LaunchMailbox()
    result = box.request({"operation_id": "off", "agent_id": "pc2", "login": LOGIN}, reachable=False)
    assert result["status"] == "error"
    assert result["error"] == "Компьютер не в сети."
    assert box.offer("pc2") is None


def test_timeout_does_not_launch_again_for_the_same_operation():
    box = LaunchMailbox()
    first = box.request({"operation_id": "slow", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=0.05)
    assert first["error"] == "Компьютер не подтвердил запуск."
    assert box.offer("pc2") is None
    replay = box.request({"operation_id": "slow", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=0.05)
    assert replay["error"] == "Компьютер не подтвердил запуск."
    assert box.offer("pc2") is None


def test_the_same_operation_id_returns_the_first_result_without_a_second_offer():
    box = LaunchMailbox()
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "once", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=1,
    )))
    thread.start()
    thread.join(0.05)
    assert box.offer("pc2")["operation_id"] == "once"
    box.complete("pc2", {"operation_id": "once", "login": LOGIN, "status": "already", "error": ""})
    thread.join(1)
    assert held["body"]["status"] == "already"
    again = box.request({"operation_id": "once", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=0.05)
    assert again["status"] == "already"
    assert box.offer("pc2") is None


def test_a_second_launch_on_the_same_computer_is_refused_while_the_first_runs():
    box = LaunchMailbox()
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "first", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=1,
    )))
    thread.start()
    thread.join(0.05)
    busy = box.request({"operation_id": "second", "agent_id": "pc2", "login": OTHER}, reachable=True, wait_sec=0.05)
    assert busy["error"] == "На этом компьютере уже выполняется запуск."
    assert box.offer("pc2")["operation_id"] == "first"
    box.complete("pc2", {"operation_id": "first", "login": LOGIN, "status": "started", "error": ""})
    thread.join(1)
    assert held["body"]["status"] == "started"


def test_results_and_errors_do_not_contain_secrets():
    def explode():
        raise RuntimeError(f"password={PASSWORD} shared_secret=abc")

    result = run_saved_account(
        LOGIN, view=lambda: _ready(), start_steam=explode, sign_in=lambda _login: PASSWORD,
        pause=lambda _delay: None, attempts=1,
    )
    encoded = json.dumps(result)
    assert PASSWORD not in encoded and "shared_secret" not in encoded
    box = LaunchMailbox()
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "secret", "agent_id": "pc2", "login": LOGIN, "password": PASSWORD},
        reachable=True, wait_sec=1,
    )))
    thread.start()
    thread.join(0.05)
    box.complete("pc2", {
        "operation_id": "secret", "login": LOGIN, "status": "error",
        "error": f"password {PASSWORD} shared_secret leaked",
    })
    thread.join(1)
    assert PASSWORD not in json.dumps(held["body"])
    assert "secret" not in held["body"]["error"].lower()


def test_a_launch_does_not_change_the_import_catalog(tmp_path):
    catalog = AccountCatalog(tmp_path / "catalog.db", agent_id="pc2")
    try:
        catalog.sync_logins([LOGIN], [LOGIN])
        catalog.finish_import("import-op", LOGIN)
        before = [row["login"] for row in catalog.accounts()]
        result, started, _signed = _run([_view(steam=True, identity="gsi", account_name=LOGIN, age=1)])
        assert result["status"] == "ready" and started == [("cs2.exe",)]
        assert [row["login"] for row in catalog.accounts()] == before
        assert catalog.import_login("import-op") == LOGIN
    finally:
        catalog.close()


def test_a_locked_session_does_not_start_and_a_remembered_account_can_sign_in():
    locked, started, _signed = _run([_ready(session_interactive=False)])
    assert locked["error"] == "Сеанс Windows недоступен." and started == []
    remembered = _view(auto_login=OTHER, remembered_login=OTHER, password_saved=True)
    entered = _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main")
    other, started, signed = _run([remembered, remembered, entered], sign="ok")
    assert signed == [LOGIN]
    assert started[0] == ("steam.exe",)
    assert other["status"] != "other"
    assert other.get("error_code") != "OTHER_ACCOUNT"
    unknown, started, _signed = _run([_view(remembered_known=False, auto_login="")])
    assert unknown["status"] == "error" and started == []


def test_cs2_process_wait_uses_the_game_budget_and_does_not_write_files(monkeypatch):
    from pathlib import Path
    from modules.launcher.cs2 import build_cs2_attach_command

    waiting = _ready()
    matched = _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, cs2=False, auth_window="main")
    missing, started, _signed = _run(
        [waiting, waiting, matched], cs2_appears=False, game_attempts=2,
    )
    assert started == [("steam.exe",), ("cs2.exe",)]
    assert missing["status"] == "steam"
    assert missing["error"] == "Процесс CS2 не появился."
    assert missing["status"] != "ready"
    ready, started_ready, _signed = _run([waiting, waiting, matched], game_attempts=2)
    assert ready["status"] == "ready" and ("cs2.exe",) in started_ready

    def forbid_write(*_args, **_kwargs):
        raise AssertionError("game files were written")

    monkeypatch.setattr("modules.launcher.cs2.deploy_cs2_configs", forbid_write)
    monkeypatch.setattr(
        "modules.launcher.cs2.resolve_steam_exe", lambda _config: Path(r"C:\Steam\steam.exe"),
    )

    class Config:
        cs2_vac_safe_launch = True
        cs2_path = ""

    command = build_cs2_attach_command(Config())
    assert command[1:3] == ["-applaunch", "730"]
    assert "+exec" not in command and "farm_panel.cfg" not in command
    assert "cs2_path" not in " ".join(command)


def test_guard_timeout_and_a_missing_code_are_not_a_successful_login():
    from modules.fleet_agent.account_launch import gui_sign_in
    from modules.launcher.errors import LauncherError

    waiting = _view()
    expired, started, signed = _run([waiting, waiting, waiting], sign="expired", attempts=1)
    assert signed == [LOGIN] and started == [("steam.exe",)]
    assert expired["status"] == "guard"
    assert expired["error"] == "Время подтверждения Steam Guard истекло."
    assert PASSWORD not in json.dumps(expired)

    class Config:
        steam_auto_login = False
        steam_login_mode = "gui"

        def model_copy(self, update):
            copied = Config()
            copied.steam_auto_login = update["steam_auto_login"]
            return copied

    def missing(_login, _config, switch_account=True):
        assert switch_account is False
        raise LauncherError("maFile secrets required for steam GUI login (shared_secret missing)")

    report = gui_sign_in(LOGIN, Config(), missing)
    assert report == {"ok": False, "guard": "missing"}
    assert "shared_secret" not in json.dumps(report)

    def unavailable(_login, _config, switch_account=True):
        raise LauncherError("steam guard TOTP: node not on PATH")

    missing_code = gui_sign_in(LOGIN, Config(), unavailable)
    assert missing_code == {"ok": False, "guard": "code"}
    failed, started, _signed = _run([waiting, waiting, waiting], sign="code", attempts=1)
    assert failed["status"] == "guard"
    assert failed["error"] == "Не удалось получить код Steam Guard."
    assert "node" not in failed["error"]
    assert started == [("steam.exe",)]

    class Timed:
        ok = False
        detail = "steam guard field timeout (30s)"

    assert gui_sign_in(LOGIN, Config(), lambda *_args, **_kwargs: Timed())["guard"] == "expired"


def test_a_rejected_guard_code_and_a_covered_game_window_are_not_ready():
    waiting = _view()
    result, started, signed = _run([waiting, waiting, waiting], sign="rejected", attempts=1)
    assert signed == [LOGIN] and started == [("steam.exe",)]
    assert result["status"] == "guard"
    assert result["error"] == "Код Steam Guard не принят."
    assert result["status"] != "ready"
    push, _started, _signed = _run([waiting, waiting, waiting], sign="push", attempts=1)
    assert push["error"] == "Подтвердите вход в приложении Steam."
    email, _started, _signed = _run([waiting, waiting, waiting], sign="email", attempts=1)
    assert "почты" in email["error"] and email["status"] == "guard"
    current = _view(steam=True, cs2=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main")
    covered, started_game, _signed = _run([current], menu="occluded")
    assert covered["status"] == "steam" and "перекрыто" in covered["error"] and started_game == []
    loading, _started, _signed = _run([current], menu="loading")
    assert loading["status"] == "steam" and loading["status"] != "ready"
    assert "меню" in loading["error"]


def test_gui_login_is_the_only_credential_entry_and_it_does_not_switch_accounts():
    from modules.fleet_agent.account_launch import gui_sign_in

    seen = []

    class Config:
        steam_auto_login = True
        steam_login_mode = "gui"

    class Result:
        ok = True
        detail = "steam GUI login ok"

    def login_fn(login, config, switch_account=True):
        seen.append((login, switch_account, config.steam_login_mode))
        return Result()

    report = gui_sign_in(LOGIN, Config(), login_fn)
    assert seen == [(LOGIN, False, "gui")]
    assert report == {"ok": True, "guard": ""}
    assert PASSWORD not in json.dumps(report)

    class Api:
        steam_auto_login = True
        steam_login_mode = "api"

    refused = gui_sign_in(LOGIN, Api(), login_fn)
    assert refused == {"ok": False, "guard": "manual"}
    assert len(seen) == 1

    def leak(_login):
        raise RuntimeError(f"password={PASSWORD} shared_secret=abc")

    hidden, started, signed = _run([_view(), _view()], sign="ok", menu="loading")
    assert signed == [LOGIN]
    assert ("cs2.exe",) in started
    leaked = run_saved_account(
        LOGIN, view=lambda: _view(), start_steam=lambda: None, sign_in=leak,
        pause=lambda _delay: None, attempts=1,
    )
    encoded = json.dumps(leaked)
    assert PASSWORD not in encoded and "shared_secret" not in encoded
    assert leaked["error"] == "Не удалось ввести данные входа."
    assert hidden["status"] == "steam"
    assert hidden["status"] != "ready"


def test_a_completed_gui_sign_in_starts_cs2_without_a_registry_match():
    waiting = _view()
    result, started, signed = _run([waiting, waiting, waiting], sign="ok")
    assert signed == [LOGIN]
    assert started == [("steam.exe",), ("cs2.exe",)]
    assert result["status"] == "ready"


def test_a_failed_gui_sign_in_does_not_start_cs2():
    waiting = _view()
    result, started, signed = _run([waiting, waiting, waiting], sign="failed", attempts=1)
    assert signed == [LOGIN]
    assert started == [("steam.exe",)]
    assert result["status"] == "guard"
    assert result["status"] != "ready"


def test_an_unfinished_steam_guard_does_not_start_cs2():
    waiting = _view()
    for kind in ("guard", "push", "expired", "unknown"):
        result, started, signed = _run([waiting, waiting, waiting], sign=kind, attempts=1)
        assert signed == [LOGIN]
        assert started == [("steam.exe",)]
        assert result["status"] == "guard"
        assert result["status"] != "ready"


def test_an_existing_session_still_requires_the_identity_match():
    open_login = _view(
        steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="login",
    )
    current = _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main")
    signed_in, started, signed = _run([open_login, open_login, current], sign="ok")
    assert signed == [LOGIN]
    assert started[0] == ("steam.exe",)
    assert signed_in["status"] != "other"
    assert signed_in.get("error_code") != "OTHER_ACCOUNT"
    result, started_ok, signed_ok = _run([current, current], sign="ok")
    assert signed_ok == []
    assert started_ok == [("cs2.exe",)]
    assert result["status"] == "ready"


def test_cs2_menu_uses_existing_escape_and_does_not_claim_ready_without_the_menu():
    from types import SimpleNamespace
    from unittest.mock import patch

    agent = AgentService.__new__(AgentService)
    agent.backend = SimpleNamespace(
        config=SimpleNamespace(cs_resolution="1280x720", cs2_main_menu_wait_timeout_sec=15),
    )
    with (
        patch("modules.fleet_agent.invite_capture.current_cs2_window_reason", return_value=""),
        patch("modules.ui_nav.window.find_cs2_hwnd", return_value=11),
        patch("modules.fleet_agent.processes.probe_cs2_process", return_value=SimpleNamespace(running=True)),
        patch("modules.ui_nav.cs2_modal_dismiss.wait_cs2_after_launch", return_value="ready") as wait_boot,
        patch("modules.ui_nav.cs2_modal_dismiss.log_cs2_boot"),
    ):
        assert agent._cs2_menu_state() == "ready"
    wait_boot.assert_called_once()

    with (
        patch("modules.fleet_agent.invite_capture.current_cs2_window_reason", return_value=""),
        patch("modules.ui_nav.window.find_cs2_hwnd", return_value=11),
        patch("modules.fleet_agent.processes.probe_cs2_process", return_value=SimpleNamespace(running=True)),
        patch("modules.ui_nav.cs2_modal_dismiss.wait_cs2_after_launch", return_value="loading"),
        patch("modules.ui_nav.cs2_modal_dismiss.log_cs2_boot"),
    ):
        assert agent._cs2_menu_state() == "loading"

    with patch("modules.fleet_agent.invite_capture.current_cs2_window_reason", return_value="window_occluded"):
        assert agent._cs2_menu_state() == "occluded"


def test_cs2_menu_waits_for_the_window_instead_of_aborting():
    from types import SimpleNamespace
    from unittest.mock import patch

    agent = AgentService.__new__(AgentService)
    agent.backend = SimpleNamespace(
        config=SimpleNamespace(cs_resolution="1280x720", cs2_main_menu_wait_timeout_sec=15),
    )
    with (
        patch("modules.fleet_agent.invite_capture.current_cs2_window_reason", return_value="window_missing"),
        patch("modules.fleet_agent.processes.probe_cs2_process", return_value=SimpleNamespace(running=True)),
        patch("modules.ui_nav.window.wait_for_cs2_hwnd", return_value=11) as wait_hwnd,
        patch("modules.ui_nav.cs2_modal_dismiss.wait_cs2_after_launch", return_value="loading") as wait_boot,
        patch("modules.ui_nav.cs2_modal_dismiss.log_cs2_boot"),
    ):
        assert agent._cs2_menu_state() == "loading"
    wait_hwnd.assert_called_once()
    wait_boot.assert_called_once()


def test_cs2_menu_stopped_process_is_exited_before_escape():
    from types import SimpleNamespace
    from unittest.mock import patch

    agent = AgentService.__new__(AgentService)
    agent.backend = SimpleNamespace(
        config=SimpleNamespace(cs_resolution="1280x720", cs2_main_menu_wait_timeout_sec=15),
    )
    with (
        patch("modules.fleet_agent.invite_capture.current_cs2_window_reason", return_value=""),
        patch("modules.fleet_agent.processes.probe_cs2_process", return_value=SimpleNamespace(running=False)),
        patch("modules.ui_nav.cs2_modal_dismiss.wait_cs2_after_launch") as wait_boot,
        patch("modules.ui_nav.cs2_modal_dismiss.log_cs2_boot"),
    ):
        assert agent._cs2_menu_state() == "exited"
    wait_boot.assert_not_called()


def test_cs2_exit_during_menu_wait_is_not_ready():
    waiting = _view()
    result, started, signed = _run([waiting, waiting, waiting], sign="ok", menu="exited")
    assert signed == [LOGIN]
    assert ("cs2.exe",) in started
    assert result["status"] == "steam"
    assert result["status"] != "ready"
    assert "завершился" in result["error"]


def test_starting_cs2_is_not_the_ready_status():
    waiting = _view()
    result, started, signed = _run([waiting, waiting, waiting], sign="ok", menu="loading")
    assert signed == [LOGIN]
    assert ("cs2.exe",) in started
    assert result["status"] == "steam"
    assert result["status"] != "ready"
    assert "меню" in result["error"]


def test_the_launch_button_sends_one_request_and_shows_the_confirmed_state():
    import time
    import customtkinter as ctk
    from panel.rip.computers import build_computers
    from panel.rip.overview import build_overview
    from panel.rip.shell import RipShell

    source = {
        "coordinator_running": True, "run_id": "", "run_state": "idle", "run_reason": "",
        "agents": {
            "pc1": {"link": "healthy", "seen_ago": 0.2, "steam_running": False, "cs2_running": False},
            "pc2": {"link": "offline", "seen_ago": 30, "steam_running": False, "cs2_running": True},
        },
        "pairs": [], "local_agent": "", "commands": [],
        "slots": [],
        "catalogs": {"pc1": [{"login": LOGIN}], "pc2": [{"login": LOGIN}]},
    }
    gate = threading.Event()
    seen = []

    def launcher(plan):
        seen.append(dict(plan))
        gate.wait(2)
        return {"ok": True, "status": "started", "error": "", "login": plan["login"], "agent_id": plan["agent_id"]}

    root = ctk.CTk()
    root.geometry("1280x800")
    shell = RipShell(root, lambda: dict(source), lambda focus="": None, launcher=launcher)
    try:
        shell.build()
        shell._apply(build_overview(source), "", build_computers(source), source)
        shell.show("computers")
        root.update()
        page = shell._computers_page
        page.open_agent("pc2")
        root.update()
        row = next(iter(page._rows.values()))
        assert row.button.cget("state") == "disabled"
        row.button.invoke()
        assert seen == []
        page.open_agent("pc1")
        root.update()
        row = next(iter(page._rows.values()))
        assert row.button.cget("text") == "Запустить"
        row.button.invoke()
        row.button.invoke()
        for _ in range(30):
            if seen:
                break
            time.sleep(0.02)
        assert len(seen) == 1
        assert seen[0]["agent_id"] == "pc1" and seen[0]["login"] == LOGIN
        assert "password" not in seen[0] and seen[0]["operation_id"]
        gate.set()
        for _ in range(40):
            root.update()
            if page.result.cget("text") == "Запущен":
                break
            time.sleep(0.02)
        assert page.result.cget("text") == "Запущен"
        assert next(iter(page._rows.values())).status.cget("text") == "Запущен"
        assert len(seen) == 1
        page.show_launch_result("pc1", {"status": "ready", "login": LOGIN, "error": ""})
        root.update()
        assert page.result.cget("text") == "Готов"
        assert next(iter(page._rows.values())).status.cget("text") == "Готов"
        page.show_launch_result("pc1", {
            "status": "steam", "login": LOGIN,
            "error": "CS2 запущена, главное меню не подтверждено.",
        })
        root.update()
        assert page.result.cget("text").startswith("CS2 запущена")
        assert next(iter(page._rows.values())).status.cget("text") == "Steam авторизован"
        page.show_launch_result("pc1", {
            "status": "steam", "login": LOGIN,
            "error": "Разрешение не подтверждено. Клиент CS2 1920×1080, нужно 1280×720.",
        })
        root.update()
        assert page.result.cget("text").startswith("Разрешение не подтверждено")
        assert "1920×1080" in page.result.cget("text")
        assert next(iter(page._rows.values())).status.cget("text") == "Разрешение"
        page.show_launch_result("pc1", {
            "status": "steam", "login": LOGIN,
            "error": "SteamID64 не подтверждён. ActiveUser не совпадает с записью loginusers.vdf.",
        })
        root.update()
        assert page.result.cget("text").startswith("SteamID64 не подтверждён")
        assert next(iter(page._rows.values())).status.cget("text") == "SteamID64"
        page.show_launch_result("pc1", {
            "status": "guard", "login": LOGIN,
            "error": "Этот аккаунт не запомнен в Steam. Войдите в него на этом компьютере один раз.",
        })
        root.update()
        assert page.result.cget("text").startswith("Этот аккаунт не запомнен")
        assert next(iter(page._rows.values())).status.cget("text") == "Требуется подтверждение"
        page.show_launch_result("pc1", {
            "status": "error", "login": LOGIN,
            "error": "Не удалось запустить аккаунт.",
            "stage": "STEAM_START_REQUESTED", "error_code": "STEAM_PATH_EMPTY",
        })
        root.update()
        assert page.result.cget("text") == "Не удалось запустить аккаунт. [STEAM_START_REQUESTED STEAM_PATH_EMPTY]"
    finally:
        gate.set()
        shell.shutdown()
        if root.winfo_exists():
            root.destroy()
