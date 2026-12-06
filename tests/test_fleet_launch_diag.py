"""Launch diagnostics. Stubs only: no Steam, CS2, vault, or live coordinator."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

from core.wingman_fleet.account_launch import LaunchMailbox
from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.account_launch import LaunchDesk, SteamView, run_saved_account
from modules.fleet_agent.journal import CommandJournal
from modules.fleet_agent.launch_trace import LaunchJournal
from modules.fleet_agent.service import AgentService
from modules.fleet_agent.transport import InProcessTransport
from modules.launcher.errors import LauncherError
from tests.test_fleet_acceptance import _Quiet
from tests.test_fleet_account_launch import LOGIN, PASSWORD, _ready, _view

TOKEN = "t" * 32


def _journal(tmp_path, name: str = "account_launch.jsonl") -> LaunchJournal:
    return LaunchJournal(tmp_path / name)


def _desk(tmp_path, journal: LaunchJournal | None = None) -> LaunchDesk:
    return LaunchDesk(agent_id="pc2", journal=journal or _journal(tmp_path))


def _wait(desk: LaunchDesk, operation_id: str) -> dict:
    for _ in range(100):
        with desk._lock:
            found = desk._done.get(operation_id)
            if found is not None:
                return dict(found)
        time.sleep(0.02)
    raise AssertionError(operation_id)


def _stages(journal: LaunchJournal, operation_id: str) -> list[str]:
    return [row["stage"] for row in journal.read(operation_id)]


def _text(journal: LaunchJournal) -> str:
    if not journal.path.is_file():
        return ""
    return journal.path.read_text(encoding="utf-8")


def _accept(desk: LaunchDesk, operation_id: str, runner) -> dict:
    desk.accept({"operation_id": operation_id, "login": LOGIN}, runner)
    return _wait(desk, operation_id)


def test_undelivered_launch_has_no_agent_or_coordinator_record(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    box = LaunchMailbox(store=store)
    journal = _journal(tmp_path)
    try:
        result = box.request(
            {"operation_id": "missing", "agent_id": "pc2", "login": LOGIN}, reachable=False,
        )
        assert result["error"] == "Компьютер не в сети."
        assert box.offer("pc2") is None
        assert store.account_launch_result("missing") is None
        assert journal.read("missing") == []
    finally:
        store.close()


def test_delivered_launch_is_recorded_once_and_not_run_again(tmp_path):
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
        assert agent.tick() is True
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
        for _ in range(50):
            if seen:
                break
            time.sleep(0.02)
        assert seen == [(LOGIN, "op-pc2")]
        for _ in range(50):
            if agent._launch_desk_unsent():
                break
            time.sleep(0.02)
        assert agent.tick() is True
        thread.join(2)
        assert held["body"]["status"] == "started"
        assert held["body"]["agent_id"] == "pc2"
        journal = LaunchJournal(tmp_path / "logs" / "fleet" / "pc2" / "account_launch.jsonl")
        assert _stages(journal, "op-pc2")[:3] == ["LAUNCH_RECEIVED", "LAUNCH_ACCEPTED", "RUN_STARTED"]
        assert _stages(journal, "op-pc2").count("LAUNCH_ACCEPTED") == 1
        assert journal.read("op-pc2")[-1]["stage"] == "LAUNCH_COMPLETED"
        before = journal.read("op-pc2")
        agent._launch_desk().accept({"operation_id": "op-pc2", "login": LOGIN}, agent._launch_runner)
        time.sleep(0.05)
        assert journal.read("op-pc2") == before
        assert seen == [(LOGIN, "op-pc2")]
        stored = store.account_launch_result("op-pc2")
        assert stored["status"] == "started"
        assert stored["operation_id"] == "op-pc2"
        assert stored["stage"] == "LAUNCH_COMPLETED"
        assert "password" not in json.dumps(stored)
    finally:
        store.close()


def test_precheck_failure_stops_before_steam(tmp_path):
    journal = _journal(tmp_path)
    started = []

    def runner(login, _operation):
        return run_saved_account(
            login, view=lambda: _view(catalog_found=False), start_steam=lambda: started.append("steam"),
            sign_in=None, pause=lambda _delay: None,
        )

    result = _accept(_desk(tmp_path, journal), "precheck", runner)
    assert started == []
    assert result["error"] == "Аккаунт не найден на этом компьютере."
    assert result["error_code"] == "ACCOUNT_NOT_IN_CATALOG"
    assert result["stage"] == "PRECHECK"
    assert _stages(journal, "precheck") == [
        "LAUNCH_RECEIVED", "LAUNCH_ACCEPTED", "RUN_STARTED", "PRECHECK", "LAUNCH_FAILED",
    ]
    failed = journal.read("precheck")[-1]
    assert failed["at"] == "PRECHECK"
    assert failed["error_code"] == "ACCOUNT_NOT_IN_CATALOG"
    assert failed["exc_type"] == ""
    assert "STEAM_START_REQUESTED" not in _stages(journal, "precheck")


def test_exception_before_steam_keeps_type_and_drops_secret(tmp_path):
    journal = _journal(tmp_path)
    calls = {"n": 0}

    def view():
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError(f"password={PASSWORD} shared_secret=abc")
        return _ready()

    def runner(login, _operation):
        return run_saved_account(
            login, view=view, start_steam=lambda: (_ for _ in ()).throw(AssertionError("steam")),
            sign_in=None, pause=lambda _delay: None,
        )

    result = _accept(_desk(tmp_path, journal), "before", runner)
    assert result["error"] == "Не удалось запустить аккаунт."
    assert result["error_code"] == "LAUNCH_EXCEPTION"
    assert result["stage"] == "PRECHECK"
    failed = journal.read("before")[-1]
    assert failed["stage"] == "LAUNCH_FAILED"
    assert failed["at"] == "PRECHECK"
    assert failed["exc_type"] == "RuntimeError"
    assert "STEAM_START_REQUESTED" not in _stages(journal, "before")
    assert PASSWORD not in _text(journal)
    assert "shared_secret" not in _text(journal)


def test_launch_steam_errors_are_codes_without_a_path(tmp_path):
    journal = _journal(tmp_path)
    cases = (
        ("empty", LauncherError("steam_path is empty — set in Config #1"), "STEAM_PATH_EMPTY"),
        ("missing", LauncherError(r"steam.exe not found: C:\Secret\steam.exe"), "STEAM_PATH_NOT_FOUND"),
        ("died", LauncherError("Steam process exited immediately"), "STEAM_START_FAILED"),
    )
    for operation_id, exc, code in cases:
        calls = {"n": 0}

        def view(calls=calls):
            calls["n"] += 1
            return _ready()

        def runner(login, _operation, view=view, exc=exc):
            def start():
                raise exc
            return run_saved_account(
                login, view=view, start_steam=start, sign_in=None, pause=lambda _delay: None, attempts=1,
            )

        result = _accept(_desk(tmp_path, journal), operation_id, runner)
        assert result["error"] == "Не удалось запустить Steam."
        assert result["error_code"] == code
        assert result["stage"] == "STEAM_START_REQUESTED"
        stages = _stages(journal, operation_id)
        assert "STEAM_START_REQUESTED" in stages
        assert "STEAM_START_RETURNED" not in stages
        assert "STEAM_PROCESS_DETECTED" not in stages
        failed = journal.read(operation_id)[-1]
        assert failed["error_code"] == code
        assert failed["exc_type"] == "LauncherError"
        assert failed["at"] == "STEAM_START_REQUESTED"
    text = _text(journal)
    assert "Secret" not in text
    assert PASSWORD not in text
    assert "steam.exe not found" not in text


def test_successful_launch_records_only_stages_that_ran(tmp_path):
    journal = _journal(tmp_path)
    script = [
        _ready(),
        _ready(),
        _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main"),
    ]
    cursor = {"n": 0}
    launched = {"cs2": False}

    def view():
        item = script[min(cursor["n"], len(script) - 1)]
        cursor["n"] += 1
        if launched["cs2"] and item.cs2 is False:
            item = replace(item, cs2=True)
        return item

    agent = AgentService.__new__(AgentService)
    agent.catalog = SimpleNamespace()
    agent._confirm_launched_steam = lambda _login: ""

    def runner(login, _operation):
        result = run_saved_account(
            login, view=view,
            start_steam=lambda: None,
            start_cs2=lambda: launched.__setitem__("cs2", True),
            menu=lambda: "ready",
            sign_in=None, pause=lambda _delay: None, attempts=2,
        )
        return agent._bind_launched_steam(login, result)

    result = _accept(_desk(tmp_path, journal), "ok", runner)
    assert result["status"] == "ready"
    assert result["error"] == ""
    assert result["stage"] == "LAUNCH_COMPLETED"
    assert _stages(journal, "ok") == [
        "LAUNCH_RECEIVED", "LAUNCH_ACCEPTED", "RUN_STARTED", "PRECHECK",
        "STEAM_START_REQUESTED", "STEAM_START_RETURNED", "STEAM_PROCESS_DETECTED",
        "CS2_START_REQUESTED", "CS2_READY", "BIND_STARTED", "BIND_COMPLETED",
        "LAUNCH_COMPLETED",
    ]
    assert "LOGIN_STARTED" not in _stages(journal, "ok")


def test_bind_exception_is_recorded_without_the_secret(tmp_path):
    journal = _journal(tmp_path)
    agent = AgentService.__new__(AgentService)
    agent.catalog = SimpleNamespace()

    def explode(_login):
        raise RuntimeError(f"password={PASSWORD} shared_secret=abc maFile token=hidden")

    agent._confirm_launched_steam = explode

    def runner(login, _operation):
        return agent._bind_launched_steam(login, {"login": login, "status": "ready", "error": ""})

    result = _accept(_desk(tmp_path, journal), "bind", runner)
    assert result["status"] == "steam"
    assert result["error"] == "SteamID64 не подтверждён. Не удалось сохранить привязку."
    assert result["error_code"] == "BIND_FAILED"
    assert result["stage"] == "BIND_STARTED"
    assert _stages(journal, "bind") == [
        "LAUNCH_RECEIVED", "LAUNCH_ACCEPTED", "RUN_STARTED", "BIND_STARTED", "LAUNCH_FAILED",
    ]
    failed = journal.read("bind")[-1]
    assert failed["exc_type"] == "RuntimeError"
    assert failed["at"] == "BIND_STARTED"
    text = _text(journal)
    assert PASSWORD not in text
    assert "shared_secret" not in text
    assert "maFile" not in text
    assert "hidden" not in text


def test_launch_result_survives_coordinator_and_journal_restart(tmp_path):
    path = tmp_path / "coordinator.db"
    log = tmp_path / "account_launch.jsonl"
    store = FleetStore(path)
    box = LaunchMailbox(store=store)
    journal = LaunchJournal(log)
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "kept", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=1,
    )))
    thread.start()
    thread.join(0.05)

    def runner(login, _operation):
        raise RuntimeError(f"password={PASSWORD} shared_secret=abc")

    result = _accept(_desk(tmp_path, journal), "kept", runner)
    box.complete("pc2", result)
    thread.join(1)
    assert held["body"]["status"] == "error"
    assert held["body"]["stage"] == "RUN_STARTED"
    assert held["body"]["error_code"] == "LAUNCH_EXCEPTION"
    store.close()
    opened = FleetStore(path)
    try:
        saved = opened.account_launch_result("kept")
        assert saved["operation_id"] == "kept"
        assert saved["status"] == "error"
        assert saved["agent_id"] == "pc2"
        assert saved["stage"] == "RUN_STARTED"
        assert saved["error_code"] == "LAUNCH_EXCEPTION"
        raw = opened.db.execute(
            "SELECT data_json FROM events WHERE kind='account_launch' AND detail='kept'"
        ).fetchone()[0]
        assert PASSWORD not in raw
        assert "shared_secret" not in raw
    finally:
        opened.close()
    reread = LaunchJournal(log).read("kept")
    assert [row["stage"] for row in reread][-1] == "LAUNCH_FAILED"
    assert reread[-1]["exc_type"] == "RuntimeError"
    assert reread[-1]["at"] == "RUN_STARTED"
    assert reread[-1]["error_code"] == "LAUNCH_EXCEPTION"
    assert PASSWORD not in log.read_text(encoding="utf-8")
