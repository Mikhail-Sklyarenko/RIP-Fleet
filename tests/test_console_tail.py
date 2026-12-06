"""Incremental console.log tail started at search confirmation."""
from __future__ import annotations

from types import SimpleNamespace

from core.wingman_fleet.console_diag import ConsoleTail, console_log_beside, follow_observation
from core.wingman_fleet.models import Observation, Screen, SearchTimer
from modules.fleet_agent.service import AgentService

OLD = (
    "11/26 15:40:26 [SteamNetSockets] Received Steam datagram ticket "
    "for server steamid:90000000000001001 vport 0. match_id=3800000000000001001\n"
)
NEW = (
    "11/26 16:08:03 [SteamNetSockets] Received Steam datagram ticket "
    "for server steamid:90000000000001002 vport 0. match_id=3800000000000001002\n"
)


def _tail(path):
    tail = ConsoleTail(clock=lambda: 1_700_000_000.0)
    tail.begin(path)
    return tail


def test_bytes_already_in_the_log_are_not_read(tmp_path):
    log = tmp_path / "console.log"
    log.write_text(OLD, encoding="utf-8", newline="\n")
    tail = _tail(log)
    assert tail.offset == log.stat().st_size
    assert tail.report.sessions == []
    assert tail.events[0][1] == "search_started"


def test_only_appended_bytes_are_parsed(tmp_path):
    log = tmp_path / "console.log"
    log.write_text(OLD, encoding="utf-8", newline="\n")
    tail = _tail(log)
    start = tail.offset
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(NEW[:20])
    tail.poll()
    assert tail.report.sessions == []
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(NEW[20:])
    tail.poll()
    assert tail.offset - start == len(NEW.encode("utf-8"))
    assert [item.match_id for item in tail.report.sessions] == ["3800000000000001002"]


def test_a_missing_log_is_reported_once(tmp_path):
    missing = tmp_path / "absent.log"
    tail = _tail(missing)
    tail.poll()
    errors = [item for item in tail.events if item[1] == "error"]
    assert errors == [(tail.events[1][0], "error", "log_unavailable")]
    log = tmp_path / "absent.log"
    log.write_text(OLD, encoding="utf-8")
    tail.poll()
    assert tail.report.sessions == []
    assert any(item[1] == "log_ready" for item in tail.events)


def test_a_read_error_keeps_the_offset(tmp_path):
    log = tmp_path / "console.log"
    log.write_text(OLD, encoding="utf-8")
    tail = _tail(log)
    held = tail.offset
    log.write_text(OLD + NEW, encoding="utf-8")

    class Broken:
        def stat(self):
            return log.stat()

        def open(self, *args, **kwargs):
            raise OSError("denied")

    tail.path = Broken()
    tail.poll()
    assert tail.offset == held
    assert tail.events[-1][2] == "log_read"
    assert tail.report.sessions == []


def test_a_truncated_log_drops_the_previous_session(tmp_path):
    log = tmp_path / "console.log"
    log.write_text(OLD, encoding="utf-8")
    tail = _tail(log)
    log.write_text(OLD + NEW, encoding="utf-8")
    tail.poll()
    assert tail.report.sessions[0].match_id == "3800000000000001002"
    log.write_text(OLD, encoding="utf-8")
    tail.poll()
    assert [item.match_id for item in tail.report.sessions] == ["3800000000000001001"]
    assert any(item[2] == "cs2_log_restart" for item in tail.events)


def test_follow_starts_at_search_and_records_later_client_states(tmp_path):
    log = tmp_path / "game" / "csgo" / "console.log"
    log.parent.mkdir(parents=True)
    log.write_text(OLD, encoding="utf-8")
    exe = tmp_path / "game" / "bin" / "win64" / "cs2.exe"
    assert console_log_beside(exe) == log
    tail = ConsoleTail(clock=lambda: 1_700_000_000.0)
    follow_observation(tail, searching=False, screen="play_menu", path=log)
    assert tail.active is False
    follow_observation(tail, searching=True, screen="play_menu", path=log)
    assert tail.active is True
    assert tail.report.sessions == []
    offset = tail.offset
    follow_observation(tail, searching=True, screen="match_confirm", path=log)
    assert tail.offset == offset
    assert any(mark.kind == "confirm" for mark in tail.marks)
    log.write_text(OLD + NEW, encoding="utf-8")
    follow_observation(tail, searching=False, screen="play_menu", path=log)
    assert [item.match_id for item in tail.report.sessions] == ["3800000000000001002"]
    assert tail.active is True
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(
            "12/01 12:28:25 ChangeGameUIState: "
            "CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_MAINMENU\n"
        )
    follow_observation(tail, searching=False, screen="modal", path=log)
    assert [item.match_id for item in tail.report.sessions] == ["3800000000000001002"]
    assert tail.report.sessions[0].main_menu_at == "12/01 12:28:25"
    assert tail.active is False


def test_loading_noise_does_not_end_the_watch_and_a_menu_bounce_does_not_reopen_it(tmp_path):
    log = tmp_path / "console.log"
    log.write_text(OLD, encoding="utf-8", newline="\n")
    tail = ConsoleTail(clock=lambda: 1_700_000_000.0)
    follow_observation(tail, searching=True, screen="play_menu", path=log)
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(NEW)
        handle.write("12/01 12:17:45 [Client] Disconnecting from server: NETWORK_DISCONNECT_LOOPDEACTIVATE\n")
        handle.write("12/01 12:17:45 [BuildSparseShadowTree] CSparseShadowTreeGameSystem::GameShutdown\n")
        handle.write("12/01 12:23:42 ChangeGameUIState: CSGO_GAME_UI_STATE_INGAME -> CSGO_GAME_UI_STATE_PAUSEMENU\n")
        handle.write("12/01 12:23:43 ChangeGameUIState: CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_INGAME\n")
        handle.write(
            "12/01 11:53:04 [SteamNetSockets] [#2672061360 SDR server steamid:90000000000001002 vport 0] "
            "closed by peer (1000): ReservationExpired\n"
        )
    follow_observation(tail, searching=False, screen="modal", path=log)
    assert tail.active is True
    assert tail.report.sessions[0].match_id == "3800000000000001002"
    assert tail.report.sessions[0].main_menu_at == ""
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(
            "12/01 12:28:25 ChangeGameUIState: "
            "CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_MAINMENU\n"
        )
    follow_observation(tail, searching=False, screen="play_menu", path=log)
    assert tail.active is False
    with log.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("12/01 12:28:26 ChangeGameUIState: CSGO_GAME_UI_STATE_MAINMENU -> CSGO_GAME_UI_STATE_INGAME\n")
        handle.write("12/01 12:28:26 ChangeGameUIState: CSGO_GAME_UI_STATE_INGAME -> CSGO_GAME_UI_STATE_MAINMENU\n")
    follow_observation(tail, searching=False, screen="in_match", path=log)
    assert tail.active is False
    assert tail.report.sessions[0].main_menu_at == "12/01 12:28:25"


def test_agent_follow_uses_the_confirmed_timer_and_ignores_an_unusable_frame(tmp_path):
    log = tmp_path / "game" / "csgo" / "console.log"
    log.parent.mkdir(parents=True)
    log.write_text(OLD, encoding="utf-8")
    exe = tmp_path / "game" / "bin" / "win64" / "cs2.exe"
    service = SimpleNamespace(
        backend=SimpleNamespace(config=SimpleNamespace(cs2_path=str(exe))),
        wall=lambda: 1_700_000_000.0, log=lambda _message: None,
    )
    quiet = Observation("pc1", 1, search_timer=SearchTimer(False, False, False))
    AgentService._follow_console(service, quiet)
    assert service._console_tail.active is False
    started = Observation("pc1", 2, search_timer=SearchTimer(True, True, True))
    AgentService._follow_console(service, started)
    assert service._console_tail.report.sessions == []
    dark = Observation("pc1", 3, search_timer=SearchTimer(False, False, False))
    AgentService._follow_console(service, dark)
    assert service._console_tail.searching is True
    log.write_text(OLD + NEW, encoding="utf-8")
    AgentService._follow_console(service, dark)
    assert service._console_tail.report.sessions[0].match_id == "3800000000000001002"
