"""SECURE_LAN carries an invite hint and does not turn it into a command."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.wingman_fleet import PROTOCOL_VERSION
from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.models import (
    INVITE_TTL_SEC, Identity, InviteSight, InviteStatus, Observation, Screen, to_dict,
)
from core.wingman_fleet.pair_fsm import PairMachine
from core.wingman_fleet.roster import FleetRoster
from core.wingman_fleet.server import FleetServer
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.tls_cert import certificate_ip_sans, issue_lan_certificate
from modules.fleet_agent.transport import HttpTransport, TransportError, https_context

FLEET = "fleet-token-not-for-logs-01"
AGENT = "agent-token-not-for-logs-01"
LEADER = "76561197960265729"
FOLLOWER = "76561197960265730"


def _hint(state: str = "COMPACT_INVITE_HINT") -> Observation:
    sight = InviteSight(
        status=InviteStatus.UI_HINT, agent_id="pc2", source="cs2_invite_visual", source_ok=False,
        event="ui_hint", visual_state=state, visual_box=(1238, 1, 1279, 95),
        visual_evidence=("compact_invite_hint",), visual_reason="green_panel_shape",
        process_token="12608|2026-10-16T12:14:55.006161Z", observed_age_sec=0.0,
    )
    return Observation(
        "pc2", 1, cs2_running=True, steam_id64=FOLLOWER, identity=Identity.UNCONFIRMED,
        screen=Screen.MAIN_MENU, invite=sight,
    )


def _serve(tmp_path, ip: str):
    files = issue_lan_certificate(tmp_path / "tls", ip)
    store = FleetStore(tmp_path / "c.db")
    logs: list[str] = []
    coord = Coordinator(store, token=FLEET, operator_token="o" * 32, clock=lambda: 20.0, log=logs.append)
    server = FleetServer(coord, host="127.0.0.1", port=0)
    server.enable_tls(str(files["cert"]), str(files["key"]))
    server.start()
    return files, store, coord, server, logs


def test_issued_certificate_matches_only_its_ip(tmp_path):
    files = issue_lan_certificate(tmp_path, "192.0.2.10")
    assert certificate_ip_sans(files["cert"]) == {"192.0.2.10"}
    assert certificate_ip_sans(files["ca"]) == set()
    assert "PRIVATE" in files["key"].read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        issue_lan_certificate(Path(__file__).resolve().parent / "_tls_should_not_exist", "192.0.2.10")
    context = https_context(str(files["ca"]))
    import ssl
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_tls_accepts_the_matching_name_and_rejects_the_others(tmp_path):
    files, store, coord, server, logs = _serve(tmp_path, "127.0.0.1")
    url = f"https://127.0.0.1:{server.port}"
    try:
        body = HttpTransport(url, ca_file=str(files["ca"])).heartbeat({
            "token": FLEET, "boot_id": "boot", "computer": "PC-02",
            "observation": to_dict(_hint()),
        })
        assert body["ok"] is True and body["commands"] == []
        with pytest.raises(TransportError):
            HttpTransport(url, ca_file=str(files["ca"])).heartbeat({
                "token": "wrong-token-not-for-logs-01", "boot_id": "boot",
                "observation": to_dict(_hint()),
            })
        other = issue_lan_certificate(tmp_path / "other", "127.0.0.1")
        with pytest.raises(TransportError):
            HttpTransport(url, ca_file=str(other["ca"])).heartbeat({
                "token": FLEET, "boot_id": "boot2", "observation": to_dict(_hint()),
            })
        mismatch = issue_lan_certificate(tmp_path / "lan", "192.0.2.10")
        named = FleetServer(coord, host="127.0.0.1", port=0)
        named.enable_tls(str(mismatch["cert"]), str(mismatch["key"]))
        named.start()
        try:
            with pytest.raises(TransportError):
                HttpTransport(f"https://127.0.0.1:{named.port}", ca_file=str(mismatch["ca"])).heartbeat({
                    "token": FLEET, "boot_id": "boot3", "observation": to_dict(_hint()),
                })
        finally:
            named.stop()
        again = HttpTransport(url, ca_file=str(files["ca"])).heartbeat({
            "token": FLEET, "boot_id": "boot", "computer": "PC-02",
            "observation": to_dict(Observation("pc2", 2, invite=_hint().invite)),
        })
        assert again["ok"] is True
        dumped = json.dumps(coord.status(), ensure_ascii=False)
        assert "COMPACT_INVITE_HINT" in dumped
        assert FLEET not in dumped and AGENT not in dumped
        assert "png" not in dumped and "screenshot" not in dumped
        assert all(FLEET not in line and AGENT not in line for line in logs)
    finally:
        server.stop()
        store.close()


def test_registered_agent_hint_expires_and_does_not_authorize_a_click(tmp_path):
    files, store, coord, server, _logs = _serve(tmp_path, "127.0.0.1")
    book = AssignmentBook(store, clock=lambda: 20.0)
    coord.assignments = book
    book.register_agent("pc2", AGENT)
    generation = book.registration_generation("pc2")
    url = f"https://127.0.0.1:{server.port}"
    payload = {
        "token": FLEET, "agent_token": AGENT, "boot_id": "boot-pc2", "computer": "PC-02",
        "process_generation": 1, "registration_generation": generation,
        "observation": to_dict(_hint("EXPANDED_INVITE_HINT")),
    }
    try:
        with pytest.raises(TransportError) as denied:
            HttpTransport(url, ca_file=str(files["ca"])).heartbeat({**payload, "agent_token": "nope"})
        assert "unauthorized" in str(denied.value)
        assert "nope" not in str(denied.value)
        body = HttpTransport(url, ca_file=str(files["ca"])).heartbeat(payload)
        assert body["ok"] is True and body["commands"] == []
        agent = coord.status()["agents"]["pc2"]
        assert agent["invite_visual_state"] == "EXPANDED_INVITE_HINT"
        assert agent["invite_from"] == ""
        assert agent["invite_visual_box"] == [1238, 1, 1279, 95]
        assert agent["invite_process"].startswith("12608|")
        roster = FleetRoster(token=FLEET)
        roster.set_slot(1, agent_id="pc1", steam_id64=LEADER, display_name="Alpha")
        roster.set_slot(2, agent_id="pc2", steam_id64=FOLLOWER, display_name="Bravo")
        roster.set_slot(3, agent_id="pc3", steam_id64="76561197960265732", display_name="Charlie")
        roster.set_slot(4, agent_id="pc4", steam_id64="76561197960265733", display_name="Delta")
        plan = roster.build_plan(build_version="b", resource_manifest="m", now=1)
        machine = PairMachine(plan, plan.pairs[0])
        assert machine.invite_seen(coord.observations(20.0)["pc2"]) is False
        aged = coord.observations(20.0 + INVITE_TTL_SEC + 1)["pc2"]
        assert aged.invite.observed_age_sec > INVITE_TTL_SEC
        assert aged.invite.verified_sender == ""
        server.stop()
        with pytest.raises(TransportError):
            HttpTransport(url, ca_file=str(files["ca"])).heartbeat(payload)
        server2 = FleetServer(coord, host="127.0.0.1", port=0)
        server2.enable_tls(str(files["cert"]), str(files["key"]))
        server2.start()
        try:
            payload["observation"] = to_dict(Observation("pc2", 2, invite=_hint().invite))
            restored = HttpTransport(
                f"https://127.0.0.1:{server2.port}", ca_file=str(files["ca"]),
            ).heartbeat(payload)
            assert restored["ok"] is True and restored["commands"] == []
        finally:
            server2.stop()
    finally:
        if not server._stop.is_set():
            server.stop()
        store.close()
