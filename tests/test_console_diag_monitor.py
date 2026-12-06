"""Console diagnostic state rides the existing heartbeat and panel cards."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from core.wingman_fleet.console_diag import ConsoleTail
from core.wingman_fleet.coordinator import OFFLINE_AFTER_SEC, SUSPECT_AFTER_SEC, Coordinator
from core.wingman_fleet.models import ConsoleDiagView, Observation, Screen, SearchTimer, to_dict
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.service import AgentService
from panel.rip.directory import build_directory, diagnostic_lines
from panel.rip.overview import build_overview

TOKEN = "m" * 32
TICKET = (
    "11/26 16:08:03 [SteamNetSockets] Received Steam datagram ticket "
    "for server steamid:90000000000001002 vport 0. match_id=3800000000000001002\n"
)
MENU = (
    "12/01 12:28:25 ChangeGameUIState: "
    "CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_MAINMENU\n"
)


def test_tail_view_reports_availability_activity_and_network_events(tmp_path):
    log = tmp_path / "console.log"
    tail = ConsoleTail(clock=lambda: 1_700_000_000.0)
    assert tail.view() == {"watching": False, "log": "", "last_event": "", "network": False, "error": ""}
    tail.begin(log)
    missing = tail.view()
    assert missing["watching"] is True
    assert missing["log"] == "unavailable"
    assert missing["error"] == "log_unavailable"
    assert missing["network"] is False
    assert missing["last_event"]
    log.write_text(TICKET, encoding="utf-8", newline="\n")
    tail.poll()
    ready = tail.view()
    assert ready["log"] == "available"
    assert ready["network"] is False
    assert ready["error"] == ""
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TICKET)
    tail.poll()
    seen = tail.view()
    assert seen["network"] is True
    assert seen["watching"] is True
    assert seen["log"] == "available"


def test_a_read_error_keeps_the_log_available(tmp_path):
    log = tmp_path / "console.log"
    log.write_text("old\n", encoding="utf-8", newline="\n")
    tail = ConsoleTail(clock=lambda: 1_700_000_000.0)
    tail.begin(log)
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("more\n")

    class Broken:
        def stat(self):
            return log.stat()

        def open(self, *args, **kwargs):
            raise OSError("denied")

    tail.path = Broken()
    tail.poll()
    shown = tail.view()
    assert shown["log"] == "available"
    assert shown["error"] == "log_read"


def test_observation_accepts_a_heartbeat_without_the_new_field():
    raw = to_dict(Observation("pc1", 1))
    del raw["console_diag"]
    parsed = Observation.from_dict(raw)
    assert parsed.console_diag == ConsoleDiagView()
    carried = Observation.from_dict(to_dict(Observation(
        "pc1", 2, console_diag=ConsoleDiagView(True, "available", "11/27 22:10:01", True, "log_read"),
    )))
    assert carried.console_diag == ConsoleDiagView(True, "available", "11/27 22:10:01", True, "log_read")


def test_agent_view_is_attached_from_the_tail(tmp_path):
    log = tmp_path / "game" / "csgo" / "console.log"
    log.parent.mkdir(parents=True)
    exe = tmp_path / "game" / "bin" / "win64" / "cs2.exe"
    service = SimpleNamespace(
        backend=SimpleNamespace(config=SimpleNamespace(cs2_path=str(exe))),
        wall=lambda: 1_700_000_000.0, log=lambda _message: None,
    )
    quiet = Observation("pc1", 1, screen=Screen.PLAY_MENU, search_timer=SearchTimer(True, False, False))
    AgentService._follow_console(service, quiet)
    assert AgentService._console_diag_view(service) == ConsoleDiagView()
    started = Observation("pc1", 2, screen=Screen.PLAY_MENU, search_timer=SearchTimer(True, True, True))
    AgentService._follow_console(service, started)
    shown = AgentService._console_diag_view(service)
    assert shown.watching is True
    assert shown.log == "unavailable"
    assert shown.error == "log_unavailable"
    assert shown.network is False


def test_coordinator_stores_the_report_and_issues_no_command(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, clock=lambda: 50.0)
    obs = Observation(
        "pc1", 1, console_diag=ConsoleDiagView(True, "available", "11/27 22:10:01", True, ""),
    )
    code, response = coord.handle_heartbeat({
        "token": TOKEN, "boot_id": "boot", "computer": "PC-01",
        "observation": to_dict(obs), "results": [],
    })
    assert code == 200 and response["ok"] is True and response["commands"] == []
    assert coord.status()["agents"]["pc1"]["console_diag"] == {
        "watching": True, "log": "available", "last_event": "11/27 22:10:01",
        "network": True, "error": "",
        "match_id": "", "server_steamid": "", "identified_at": "",
    }
    store.close()


def test_panel_shows_the_five_diagnostic_facts():
    source = {
        "coordinator_running": True,
        "agents": {"pc1": {
            "link": "healthy", "seen_ago": 0.4, "computer": "pc-01",
            "steam_running": True, "cs2_running": True,
            "console_diag": {
                "watching": True, "log": "available", "last_event": "11/27 22:10:01",
                "network": True, "error": "log_read",
            },
        }},
        "registrations": [{"agent_id": "pc1", "registration": "registered"}],
        "slots": [{"slot": 1, "agent_id": "pc1", "steam_id64": "", "display_name": ""}],
        "catalogs": {},
    }
    card = next(item for item in build_directory(source).computers if item.agent_id == "pc1")
    assert card.diag == (
        "Журнал доступен · Наблюдение идёт · Событие 11/27 22:10:01 · Сеть есть · Ошибка ошибка чтения"
        " · Match нет · Server нет · Регистрация нет"
    )
    details = build_overview(source).computers[0].details
    for line in diagnostic_lines(source["agents"]["pc1"]):
        assert line in details
    empty = diagnostic_lines({})
    assert empty == (
        "Журнал: нет данных",
        "Наблюдение: не начато",
        "Последнее событие: нет",
        "Сетевые события: нет",
        "Ошибка: нет",
        "Match ID: нет",
        "Server SteamID: нет",
        "Регистрация: нет",
    )


def _watch(folder, prior: str, appended: str) -> ConsoleDiagView:
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "console.log"
    log.write_text(prior, encoding="utf-8", newline="\n")
    tail = ConsoleTail(clock=lambda: 1_700_000_000.0)
    tail.begin(log)
    if appended:
        with log.open("ab") as handle:
            handle.write(appended.encode("utf-8"))
        tail.poll()
    return AgentService._console_diag_view(SimpleNamespace(_console_tail=tail))


def _deliver(tmp_path, view: ConsoleDiagView) -> dict:
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, clock=lambda: 80.0)
    code, response = coord.handle_heartbeat({
        "token": TOKEN, "boot_id": "boot", "computer": "PC-01",
        "observation": to_dict(Observation("pc1", 1, console_diag=view)), "results": [],
    })
    assert code == 200 and response["ok"] is True and response["commands"] == []
    received = coord.status()["agents"]["pc1"]["console_diag"]
    store.close()
    return received


def test_controlled_sessions_arrive_as_strings(tmp_path):
    first = Path("tests/fixtures/console_diag/experiment_154026.txt").read_text(encoding="utf-8")
    second = Path("tests/fixtures/console_diag/experiment_160803.txt").read_text(encoding="utf-8")
    stale = _watch(tmp_path / "stale", first, "")
    assert stale.match_id == "" and stale.server_steamid == ""
    current = _watch(tmp_path / "current", "already logged\n", second)
    assert current.match_id == "3800000000000001002"
    assert current.server_steamid == "90000000000001002"
    assert current.identified_at == "11/26 16:08:03"
    assert isinstance(current.match_id, str) and isinstance(current.server_steamid, str)
    received = _deliver(tmp_path / "coord", current)
    assert received["match_id"] == "3800000000000001002"
    assert received["server_steamid"] == "90000000000001002"
    assert received["identified_at"] == "11/26 16:08:03"
    assert received["watching"] is True and received["network"] is True
    earlier = _watch(tmp_path / "first", "already logged\n", first)
    assert earlier.match_id == "3800000000000001001"
    assert earlier.server_steamid == "90000000000001001"
    assert earlier.identified_at == "11/26 15:40:26"


def test_missing_and_contradictory_identifiers_are_not_sent(tmp_path):
    missing = _watch(tmp_path / "missing", "", "11/26 16:08:03 no ticket here\n")
    assert (missing.match_id, missing.server_steamid, missing.identified_at) == ("", "", "")
    assert missing.watching is True
    conflict = (
        "11/26 16:08:03 [SteamNetSockets] Received Steam datagram ticket "
        "for server steamid:90000000000001002 vport 0. match_id=3800000000000001002\n"
        "11/26 16:08:04 [SteamNetSockets] Received Steam datagram ticket "
        "for server steamid:90000000000001001 vport 0. match_id=3800000000000001002\n"
    )
    shown = _watch(tmp_path / "conflict", "", conflict)
    assert shown.network is True
    assert (shown.match_id, shown.server_steamid, shown.identified_at) == ("", "", "")
    received = _deliver(tmp_path / "coord", shown)
    assert received["match_id"] == "" and received["server_steamid"] == ""
    assert received["network"] is True and received["error"] == ""


def test_old_heartbeat_and_numeric_ids_stay_empty():
    raw = to_dict(Observation("pc1", 1, console_diag=ConsoleDiagView(True, "available", "11/27 22:10:01", True, "")))
    del raw["console_diag"]["match_id"]
    del raw["console_diag"]["server_steamid"]
    del raw["console_diag"]["identified_at"]
    parsed = Observation.from_dict(raw)
    assert parsed.console_diag.watching is True
    assert (parsed.console_diag.match_id, parsed.console_diag.server_steamid) == ("", "")
    numeric = dict(raw["console_diag"])
    numeric["match_id"] = 3800000000000001002
    numeric["server_steamid"] = "90000000000001002"
    rejected = Observation.from_dict({"agent_id": "pc1", "sequence": 2, "console_diag": numeric})
    assert rejected.console_diag.match_id == ""
    assert rejected.console_diag.server_steamid == ""


LATER = (
    "11/29 14:10:00 [SteamNetSockets] Received Steam datagram ticket "
    "for server steamid:90298000000000002 vport 0. match_id=3856000000000000002\n"
    "11/29 14:10:15 ChangeGameUIState: CSGO_GAME_UI_STATE_MAINMENU -> CSGO_GAME_UI_STATE_LOADINGSCREEN\n"
)
ENTRY = (
    "11/26 16:08:18 ChangeGameUIState: CSGO_GAME_UI_STATE_MAINMENU -> CSGO_GAME_UI_STATE_LOADINGSCREEN\n"
)


def _agent(folder):
    log = folder / "game" / "csgo" / "console.log"
    log.parent.mkdir(parents=True)
    log.write_text("prior\n", encoding="utf-8", newline="\n")
    exe = folder / "game" / "bin" / "win64" / "cs2.exe"
    service = SimpleNamespace(
        backend=SimpleNamespace(config=SimpleNamespace(cs2_path=str(exe))),
        wall=lambda: 1_700_000_000.0, log=lambda _message: None,
    )
    return log, service


def _beat(service, searching: bool, screen: Screen) -> ConsoleDiagView:
    obs = Observation("pc", 1, screen=screen, search_timer=SearchTimer(True, searching, searching))
    AgentService._follow_console(service, obs)
    return AgentService._console_diag_view(service)


def test_a_closed_watch_keeps_the_session_out_of_the_heartbeat(tmp_path):
    log, service = _agent(tmp_path / "pc1")
    assert _beat(service, True, Screen.PLAY_MENU).match_id == ""
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TICKET)
    registered = _beat(service, True, Screen.PLAY_MENU)
    assert registered.match_id == "3800000000000001002"
    assert registered.server_steamid == "90000000000001002"
    assert registered.watching is True and registered.network is True
    assert service._console_tail.report.sessions[0].loading_at == ""
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(ENTRY)
    live = _beat(service, True, Screen.PLAY_MENU)
    assert live.match_id == registered.match_id
    assert service._console_tail.report.sessions[0].loading_at == "11/26 16:08:18"
    assert live.server_steamid == "90000000000001002"
    assert live.watching is True and live.network is True
    held = _beat(service, False, Screen.MATCH_CONFIRM)
    assert held.match_id == live.match_id and held.watching is True
    assert _beat(service, False, Screen.LOADING).match_id == live.match_id
    assert _beat(service, False, Screen.IN_MATCH).watching is True
    assert _beat(service, False, Screen.PLAY_MENU).match_id == live.match_id
    assert _beat(service, False, Screen.MODAL).match_id == live.match_id
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(MENU)
    ended = _beat(service, False, Screen.MODAL)
    stored = service._console_tail.report.sessions[0]
    assert stored.match_id == live.match_id
    assert stored.loading_at == "11/26 16:08:18" and stored.main_menu_at == "12/01 12:28:25"
    assert ended == ConsoleDiagView()
    assert _beat(service, False, Screen.PLAY_MENU) == ConsoleDiagView()
    restarted = _beat(service, True, Screen.PLAY_MENU)
    assert restarted.watching is True and restarted.match_id == ""
    assert service._console_tail.report.sessions == []
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(LATER)
    updated = _beat(service, True, Screen.PLAY_MENU)
    assert updated.match_id == "3856000000000000002"
    assert updated.identified_at == "11/29 14:10:00"
    assert updated.watching is True


def test_entry_without_a_menu_return_remains_the_current_session(tmp_path):
    log, service = _agent(tmp_path / "pc1")
    _beat(service, True, Screen.PLAY_MENU)
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TICKET)
        handle.write(
            "11/26 16:08:26 ChangeGameUIState: "
            "CSGO_GAME_UI_STATE_LOADINGSCREEN -> CSGO_GAME_UI_STATE_INGAME\n"
        )
    current = _beat(service, False, Screen.MODAL)
    assert current.match_id == "3800000000000001002" and current.watching is True
    again = _beat(service, False, Screen.PLAY_MENU)
    assert again.match_id == current.match_id and again.watching is True
    assert service._console_tail.report.sessions[0].main_menu_at == ""
    assert service._console_tail.report.sessions[0].ingame_at == "11/26 16:08:26"


def test_unknown_screen_keeps_the_watch_until_a_recognized_screen(tmp_path):
    log, service = _agent(tmp_path / "pc1")
    _beat(service, True, Screen.PLAY_MENU)
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TICKET)
    registered = _beat(service, True, Screen.SEARCHING)
    assert registered.match_id == "3800000000000001002" and registered.watching is True
    assert service._console_tail.report.sessions[0].loading_at == ""
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(ENTRY)
    live = _beat(service, True, Screen.SEARCHING)
    assert live.match_id == registered.match_id and live.watching is True
    assert service._console_tail.report.sessions[0].loading_at == "11/26 16:08:18"
    gap = _beat(service, False, Screen.UNKNOWN)
    assert gap.match_id == live.match_id and gap.watching is True
    assert not any(mark.kind == "cancelled" for mark in service._console_tail.marks)
    held = _beat(service, False, Screen.MATCH_CONFIRM)
    assert held.match_id == live.match_id and held.watching is True
    assert any(mark.kind == "confirm" for mark in service._console_tail.marks)
    for _ in range(8):
        still = _beat(service, False, Screen.UNKNOWN)
        assert still.match_id == live.match_id and still.watching is True
    assert _beat(service, False, Screen.PLAY_MENU).match_id == live.match_id
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(MENU)
    ended = _beat(service, False, Screen.PLAY_MENU)
    assert service._console_tail.report.sessions[0].match_id == live.match_id
    assert ended == ConsoleDiagView()
    assert _beat(service, False, Screen.PLAY_MENU) == ConsoleDiagView()
    restarted = _beat(service, True, Screen.PLAY_MENU)
    assert restarted.watching is True and restarted.match_id == ""
    assert service._console_tail.report.sessions == []


def test_four_agents_publish_only_an_open_watch(tmp_path):
    finished_log, finished = _agent(tmp_path / "pc1")
    live_log, live = _agent(tmp_path / "pc2")
    _idle_log, idle = _agent(tmp_path / "pc3")
    cancelled_log, cancelled = _agent(tmp_path / "pc4")
    _beat(finished, True, Screen.PLAY_MENU)
    _beat(live, True, Screen.PLAY_MENU)
    _beat(cancelled, True, Screen.PLAY_MENU)
    with finished_log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TICKET + ENTRY)
    with live_log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(LATER)
    with cancelled_log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TICKET + ENTRY)
    _beat(finished, True, Screen.PLAY_MENU)
    _beat(live, True, Screen.PLAY_MENU)
    _beat(cancelled, True, Screen.PLAY_MENU)
    _beat(finished, False, Screen.IN_MATCH)
    current = _beat(live, False, Screen.IN_MATCH)
    with finished_log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(MENU)
    with cancelled_log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(MENU)
    _beat(finished, False, Screen.MODAL)
    closed = _beat(cancelled, False, Screen.PLAY_MENU)
    quiet = _beat(idle, False, Screen.PLAY_MENU)
    assert finished._console_tail.report.sessions[0].match_id == "3800000000000001002"
    assert cancelled._console_tail.report.sessions[0].match_id == "3800000000000001002"
    assert _beat(finished, False, Screen.PLAY_MENU) == ConsoleDiagView()
    assert closed == ConsoleDiagView() and quiet == ConsoleDiagView()
    assert current.match_id == "3856000000000000002" and current.watching is True
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, clock=lambda: 90.0)
    views = {"pc1": _beat(finished, False, Screen.PLAY_MENU), "pc2": current, "pc3": quiet, "pc4": closed}
    for index, agent_id in enumerate(("pc1", "pc2", "pc3", "pc4"), 1):
        code, response = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "boot-" + agent_id, "computer": agent_id,
            "observation": to_dict(Observation(agent_id, index, console_diag=views[agent_id])),
            "results": [],
        })
        assert code == 200 and response["commands"] == []
        code, response = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "boot-" + agent_id, "computer": agent_id,
            "observation": to_dict(Observation(agent_id, index + 4, console_diag=views[agent_id])),
            "results": [],
        })
        assert code == 200 and response["commands"] == []
    status = coord.status()["agents"]
    assert status["pc2"]["console_diag"]["match_id"] == "3856000000000000002"
    assert status["pc2"]["console_diag"]["identified_at"] == "11/29 14:10:00"
    for agent_id in ("pc1", "pc3", "pc4"):
        item = status[agent_id]["console_diag"]
        assert item["watching"] is False
        assert item["match_id"] == "" and item["server_steamid"] == "" and item["network"] is False
    store.close()


def _shown(match_id: str, server_steamid: str, *, watching: bool = True, network: bool = True) -> ConsoleDiagView:
    return ConsoleDiagView(
        watching, "available", "11/26 15:40:26", network, "",
        match_id, server_steamid, "11/26 15:40:26" if match_id and server_steamid else "",
    )


def test_diag_relation_uses_reachable_current_pairs_and_issues_no_command(tmp_path):
    same = _shown("3800000000000001001", "90000000000001001")
    other = _shown("3800000000000001002", "90000000000001002")
    clock = {"now": 100.0}
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, clock=lambda: clock["now"])

    def publish(views: dict[str, ConsoleDiagView], seq: int) -> None:
        for index, agent_id in enumerate(("pc1", "pc2", "pc3", "pc4"), seq):
            if agent_id not in views:
                continue
            code, response = coord.handle_heartbeat({
                "token": TOKEN, "boot_id": "boot-" + agent_id, "computer": agent_id,
                "observation": to_dict(Observation(agent_id, index, console_diag=views[agent_id])),
                "results": [],
            })
            assert code == 200 and response["commands"] == []

    assert coord.status()["diag_relation"] == "UNKNOWN"
    publish({agent: same for agent in ("pc1", "pc2", "pc3")}, 1)
    assert coord.status()["diag_relation"] == "UNKNOWN"
    publish({"pc4": same}, 1)
    assert coord.status()["diag_relation"] == "SAME"
    assert "commands" not in coord.status()
    publish({"pc4": other}, 2)
    assert coord.status()["diag_relation"] == "DIFFERENT"
    publish({"pc4": _shown("3800000000000001002", "90000000000001002", watching=False)}, 3)
    assert coord.status()["diag_relation"] == "UNKNOWN"
    publish({"pc4": _shown("", "", network=True)}, 4)
    assert coord.status()["diag_relation"] == "UNKNOWN"
    publish({"pc4": same}, 5)
    clock["now"] = 100.0 + SUSPECT_AFTER_SEC + 0.2
    assert coord.status()["diag_relation"] == "SAME"
    clock["now"] = 100.0 + OFFLINE_AFTER_SEC + 0.1
    assert coord.status()["diag_relation"] == "UNKNOWN"
    store.close()


def test_diagnostic_identifier_changes_are_logged_once(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, clock=lambda: 100.0)

    def beat(view: ConsoleDiagView, seq: int) -> None:
        code, response = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "boot", "computer": "PC-01",
            "observation": to_dict(Observation("pc1", seq, console_diag=view)), "results": [],
        })
        assert code == 200 and response["commands"] == []

    beat(ConsoleDiagView(), 1)
    first = _shown("3857131131480571948", "90298639414592536")
    beat(first, 2)
    beat(first, 3)
    beat(_shown("3800000000000001003", "90000000000001003"), 4)
    beat(ConsoleDiagView(), 5)
    beat(ConsoleDiagView(), 6)
    rows = store.db.execute(
        "SELECT agent_id, data_json FROM events WHERE kind='console_diag' ORDER BY id"
    ).fetchall()
    assert [row[0] for row in rows] == ["pc1", "pc1", "pc1"]
    parsed = [json.loads(row[1]) for row in rows]
    assert parsed == [
        {"match_id": "3857131131480571948", "server_steamid": "90298639414592536", "identified_at": "11/26 15:40:26"},
        {"match_id": "3800000000000001003", "server_steamid": "90000000000001003", "identified_at": "11/26 15:40:26"},
        {"match_id": "", "server_steamid": "", "identified_at": ""},
    ]
    assert coord.status()["diag_relation"] == "UNKNOWN"

    def fail_event(*_args, **_kwargs):
        raise RuntimeError("log full")

    coord.store.event = fail_event
    beat(first, 7)
    assert coord.status()["agents"]["pc1"]["console_diag"]["match_id"] == "3857131131480571948"
    store.close()
