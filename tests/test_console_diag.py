"""Saved CS2 console excerpts and synthetic gaps for the diagnostic log reader."""
from __future__ import annotations

from pathlib import Path

from core.wingman_fleet.console_diag import ClientMark, analyze, format_report

ROOT = Path(__file__).resolve().parent / "fixtures" / "console_diag"
FIRST = (ROOT / "experiment_154026.txt").read_text(encoding="utf-8")
SECOND = (ROOT / "experiment_160803.txt").read_text(encoding="utf-8")


def test_first_real_excerpt_reads_one_valve_session():
    report = analyze(FIRST)
    assert len(report.sessions) == 1
    session = report.sessions[0]
    assert session.match_id == "3800000000000001001"
    assert session.server_steamid == "90000000000001001"
    assert session.steam3 == "A:1:1001:52696"
    assert session.ticket_at == "11/26 15:40:26"
    assert session.loading_at == "11/26 15:40:41"
    assert session.ingame_at == "11/26 15:40:46"
    assert session.load_delay_sec == 15
    assert session.ticket_repeats == 1
    assert session.contradictory == ()
    assert any("match_id=3800000000000001001" in source.text for source in session.lines)


def test_second_real_excerpt_is_a_different_session():
    report = analyze(SECOND)
    assert len(report.sessions) == 1
    session = report.sessions[0]
    assert session.match_id == "3800000000000001002"
    assert session.server_steamid == "90000000000001002"
    assert session.steam3 == "A:1:1002:52696"
    assert session.ticket_at == "11/26 16:08:03"
    assert session.loading_at == "11/26 16:08:18"
    assert session.load_delay_sec == 15


def test_the_two_real_excerpts_stay_separate():
    report = analyze(FIRST + SECOND)
    assert [item.match_id for item in report.sessions] == [
        "3800000000000001001", "3800000000000001002",
    ]
    assert report.sessions[0].server_steamid != report.sessions[1].server_steamid
    assert report.sessions[0].steam3 != report.sessions[1].steam3


def test_a_repeated_ticket_does_not_open_a_second_session():
    line = (
        "11/26 15:40:26 [SteamNetSockets] Received Steam datagram ticket "
        "for server steamid:90000000000001001 vport 0. match_id=3800000000000001001"
    )
    report = analyze(line + "\n" + line + "\n")
    assert len(report.sessions) == 1
    assert report.sessions[0].ticket_repeats == 2


def test_missing_and_damaged_fields_are_not_sessions():
    text = "\n".join((
        "11/26 15:40:26 [Client] CheckServerReservation: 1 @ =[A:1:1001:52696] (1 conn)",
        "11/26 15:40:27 [SteamNetSockets] Received Steam datagram ticket for server steamid:nope vport 0. match_id=3800000000000001001",
        "11/26 15:40:28 [SteamNetSockets] Received Steam datagram ticket for server steamid:90000000000001001 vport 0. match_id=",
        "11/26 15:40:29 [SteamNetSockets] Received Steam datagram ticket for server steamid:90000000000001001 vport 0. match_id=12",
    ))
    report = analyze(text)
    assert report.sessions == []
    assert len(report.incomplete) == 1
    assert len(report.damaged) == 3


def test_project_match_ids_are_not_valve_sessions():
    text = "\n".join((
        "11/26 15:40:26 [SteamNetSockets] Received Steam datagram ticket for server steamid:90000000000001001 vport 0. match_id=gsi-4",
        "11/26 15:40:27 [SteamNetSockets] Received Steam datagram ticket for server steamid:90000000000001001 vport 0. match_id=search-abc123",
    ))
    report = analyze(text)
    assert report.sessions == []
    assert len(report.local_ids) == 2


def test_the_same_match_id_with_two_server_ids_is_contradictory():
    text = "\n".join((
        "11/26 15:40:26 [SteamNetSockets] Received Steam datagram ticket for server steamid:90000000000001001 vport 0. match_id=3800000000000001001",
        "11/26 15:40:30 [SteamNetSockets] Received Steam datagram ticket for server steamid:90000000000001002 vport 0. match_id=3800000000000001001",
    ))
    report = analyze(text)
    assert len(report.sessions) == 1
    assert report.sessions[0].server_steamid == "90000000000001001"
    assert report.sessions[0].contradictory == ("90000000000001002",)


def test_a_cycle_starts_at_search_and_keeps_a_later_confirm():
    report = analyze(FIRST, (
        ClientMark("confirm", "11/26 15:40:10"),
        ClientMark("search_started", "11/26 15:40:00"),
        ClientMark("confirm", "11/26 15:40:30"),
        ClientMark("in_game", "11/26 15:40:46"),
        ClientMark("cancelled", "11/26 15:50:00"),
        ClientMark("error", "11/26 15:50:01", "status failed"),
    ))
    assert [mark.kind for mark in report.before_cycle] == ["confirm"]
    assert len(report.cycles) == 1
    start, marks = report.cycles[0]
    assert start.at == "11/26 15:40:00"
    assert [mark.kind for mark in marks] == ["confirm", "in_game", "cancelled", "error"]
    text = format_report(report)
    assert "match_id=3800000000000001001" in text
    assert "cycle search_started at=11/26 15:40:00" in text


def test_only_a_logged_return_to_the_main_menu_ends_the_session():
    played = "\n".join((
        "12/01 12:17:28 [SteamNetSockets] Received Steam datagram ticket "
        "for server steamid:90000000000001003 vport 0. match_id=3800000000000001003",
        "12/01 12:17:43 ChangeGameUIState: CSGO_GAME_UI_STATE_MAINMENU -> CSGO_GAME_UI_STATE_LOADINGSCREEN",
        "12/01 12:17:45 [Client] Disconnecting from server: NETWORK_DISCONNECT_LOOPDEACTIVATE",
        "12/01 12:17:45 [BuildSparseShadowTree] CSparseShadowTreeGameSystem::GameShutdown",
        "12/01 12:17:49 ChangeGameUIState: CSGO_GAME_UI_STATE_LOADINGSCREEN -> CSGO_GAME_UI_STATE_INGAME",
        "12/01 12:23:42 ChangeGameUIState: CSGO_GAME_UI_STATE_INGAME -> CSGO_GAME_UI_STATE_PAUSEMENU",
        "12/01 12:23:43 ChangeGameUIState: CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_INGAME",
        "12/01 12:28:25 [Client] Disconnected from server: NETWORK_DISCONNECT_DISCONNECT_BY_USER",
        "12/01 12:28:25 ChangeGameUIState: CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_MAINMENU",
        "12/01 12:28:26 ChangeGameUIState: CSGO_GAME_UI_STATE_MAINMENU -> CSGO_GAME_UI_STATE_INGAME",
        "12/01 12:28:26 ChangeGameUIState: CSGO_GAME_UI_STATE_INGAME -> CSGO_GAME_UI_STATE_MAINMENU",
    ))
    session = analyze(played).sessions[0]
    assert session.loading_at == "12/01 12:17:43"
    assert session.ingame_at == "12/01 12:17:49"
    assert session.main_menu_at == "12/01 12:28:25"
    expired = "\n".join((
        "12/01 11:52:41 [SteamNetSockets] Received Steam datagram ticket "
        "for server steamid:90000000000001003 vport 0. match_id=3800000000000001003",
        "12/01 11:53:04 [SteamNetSockets] [#2672061360 SDR server steamid:90000000000001003 vport 0] "
        "closed by peer (1000): ReservationExpired",
    ))
    assert analyze(expired).sessions[0].main_menu_at == ""
