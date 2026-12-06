"""Diagnostic read of the saved LAN host status and client disconnect log."""
from __future__ import annotations

from pathlib import Path

from core.wingman_fleet.session_compare import SessionRelation, compare_status, session_from_status

ROOT = Path(__file__).resolve().parent / "fixtures" / "lan_server"
HOST = (ROOT / "pc02_status.txt").read_text(encoding="utf-8")
ACTIVE = (ROOT / "pc01_status.txt").read_text(encoding="utf-8")
INDEPENDENT = (ROOT / "pc01_independent_status.txt").read_text(encoding="utf-8")
CLIENT = (ROOT / "pc01_disconnect.txt").read_text(encoding="utf-8")


def test_host_status_reads_the_running_server_and_player_table():
    host = session_from_status(HOST)
    assert host is not None
    assert host.server_token == "192.0.2.20:27015"
    assert host.players == ("Helper", "Hastings", "Mayer", "Walt")


def test_disconnect_log_is_not_a_current_session():
    assert "192.0.2.20:27015" in CLIENT
    assert session_from_status(CLIENT) is None


def test_loopback_is_not_a_remote_server():
    assert session_from_status("Client:  Connected [loopback:1] [last packet 0.048 sec ago]") is None
    assert session_from_status("Server:  Running [loopback:1]") is None


def test_closed_connection_line_is_not_current_proof():
    closed = (
        "[NetSteamConn] Closing Steam Net Connection on socket 'client' "
        "to 192.0.2.20:27015, handle #304946806 "
        "(1002 NETWORK_DISCONNECT_DISCONNECT_BY_USER)"
    )
    assert session_from_status(closed) is None


def test_real_lan_pair_stays_unknown_without_a_second_current_token():
    relation, detail = compare_status((HOST, CLIENT))
    assert relation is SessionRelation.UNKNOWN
    assert detail == "usable server tokens: 1/2"


def test_active_client_status_reads_the_connected_server_and_skips_empty_names():
    client = session_from_status(ACTIVE)
    assert client is not None
    assert client.server_token == "192.0.2.20:27015"
    assert client.players == ("Helper", "Anders")
    assert "" not in client.players


def test_saved_active_statuses_have_the_same_server_token():
    relation, detail = compare_status((ACTIVE, HOST))
    assert relation is SessionRelation.SAME
    assert detail == "current server tokens match"


def test_disconnect_log_still_is_not_the_active_client_session():
    assert session_from_status(CLIENT) is None
    relation, detail = compare_status((ACTIVE, CLIENT))
    assert relation is SessionRelation.UNKNOWN
    assert detail == "usable server tokens: 1/2"


def test_independent_listen_server_is_not_the_host_server():
    own = session_from_status(INDEPENDENT)
    assert own is not None
    assert own.server_token == "192.0.2.10:27015"
    assert own.players == ("Anders", "Conleth", "Opie", "Telsen")
    assert "de_inferno" in INDEPENDENT and "de_inferno" in HOST
    assert "loopback:1" in INDEPENDENT and "loopback:1" in HOST
    relation, detail = compare_status((INDEPENDENT, HOST))
    assert relation is SessionRelation.DIFFERENT
    assert detail == "different server tokens: ['192.0.2.10:27015', '192.0.2.20:27015']"


def test_two_current_running_servers_compare_by_address():
    one = "Server:  Running [192.0.2.20:27015]"
    same = "Server:  Running [192.0.2.20:27015]"
    other = "Server:  Running [192.0.2.30:27015]"
    assert compare_status((one, same))[0] is SessionRelation.SAME
    assert compare_status((one, other))[0] is SessionRelation.DIFFERENT
