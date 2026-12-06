"""Lobby evidence stays unknown until a verified shared identity exists."""
from __future__ import annotations

import json
from dataclasses import dataclass

import pytest
from PIL import Image

from core.wingman_fleet.lobby_evidence import (
    LOBBY_EVIDENCE_TTL_SEC, VERIFIED_LOBBY_KEY, LobbyEvidence, analyze_lobby_frame,
    assess_shared_lobby, fold_lobby_evidence,
)
from core.wingman_fleet.models import Identity, LobbyView, Observation, Role, Screen
from core.wingman_fleet.pair_fsm import PairMachine
from core.wingman_fleet.roster import FleetRoster
from modules.fleet_agent.lobby_diag import collect_diagnostic, save_diagnostic
from modules.fleet_agent.observe import read_lobby

LEADER = "76561197960265729"
FOLLOWER = "76561197960265730"


def _plan():
    roster = FleetRoster(token="t" * 32)
    roster.set_slot(1, agent_id="pc1", steam_id64=LEADER, display_name="Alpha")
    roster.set_slot(2, agent_id="pc2", steam_id64=FOLLOWER, display_name="Bravo")
    roster.set_slot(3, agent_id="pc3", steam_id64="76561197960265732", display_name="Charlie")
    roster.set_slot(4, agent_id="pc4", steam_id64="76561197960265733", display_name="Delta")
    return roster.build_plan(build_version="b", resource_manifest="m", now=1)


def _side(steam: str, token: str = "10|start", **kwargs) -> LobbyEvidence:
    data = dict(local_steam_id64=steam, process_token=token, observed_age_sec=0.0, source_ok=True)
    data.update(kwargs)
    return LobbyEvidence(**data)


def test_empty_black_stale_covered_and_restarted_frames_stay_unknown():
    bright = Image.new("RGB", (1280, 720), (180, 180, 180))
    black = Image.new("RGB", (1280, 720), (0, 0, 0))
    empty = analyze_lobby_frame(None)
    assert empty.level == "unknown" and empty.reason == "no_frame"
    assert analyze_lobby_frame(black).reason == "capture_unusable"
    assert analyze_lobby_frame(bright, capture_age_sec=9).reason == "stale_frame"
    assert analyze_lobby_frame(bright, window_reason="window_occluded").reason == "window_occluded"
    changed = analyze_lobby_frame(bright, process_token="20|new", previous_token="10|old")
    assert changed.reason == "process_changed"
    usable = analyze_lobby_frame(bright, process_token="10|old", local_steam_id64=LEADER)
    assert usable.level == "unknown" and usable.reason == "lobby_ui_not_calibrated"
    assert usable.member_hints == () and usable.lobby_key == ""
    assert read_lobby({"lobby_sensor": {"verified": True, "regions": ["members"]}}, bright).members == ()


def test_a_process_change_drops_a_previous_hint():
    held = _side(LEADER, member_hints=("Alpha", "Bravo"), level="member_hint", reason="names")
    nxt = analyze_lobby_frame(Image.new("RGB", (1280, 720), (20, 20, 20)), process_token="20|new")
    folded = fold_lobby_evidence(held, nxt, process_token="20|new", previous_token="10|start")
    assert folded.level == "unknown" and folded.reason == "process_changed"
    assert folded.member_hints == ()


def test_matching_names_do_not_verify_one_lobby():
    left = _side(LEADER, member_hints=("Alpha", "Bravo"))
    right = _side(FOLLOWER, token="11|start", member_hints=("alpha", "bravo"))
    same_names = assess_shared_lobby(left, right)
    assert same_names.same_lobby is False
    assert same_names.level == "member_hint"
    assert same_names.reason == "display_names_are_not_a_lobby_identity"
    other_lobby = assess_shared_lobby(
        _side(LEADER, member_hints=("Alpha", "Bravo"), lobby_key="LOBBY-ONE", source=VERIFIED_LOBBY_KEY),
        _side(FOLLOWER, token="11|start", member_hints=("Alpha", "Bravo"), lobby_key="LOBBY-TWO",
              source=VERIFIED_LOBBY_KEY),
    )
    assert other_lobby.same_lobby is False and other_lobby.reason == "lobby_key_mismatch"
    partial = assess_shared_lobby(
        _side(LEADER, member_hints=("Alpha",)),
        _side(FOLLOWER, token="11|start", member_hints=("Bravo",)),
    )
    assert partial.same_lobby is False and partial.reason == "incomplete_roster"


def test_a_shared_key_can_match_without_declaring_the_leader():
    proven = assess_shared_lobby(
        _side(LEADER, lobby_key="PARTY-1", source=VERIFIED_LOBBY_KEY, leader_hint="Alpha"),
        _side(FOLLOWER, token="11|start", lobby_key="PARTY-1", source=VERIFIED_LOBBY_KEY),
    )
    assert proven.same_lobby is True and proven.level == "same_lobby_verified"
    assert proven.leader_verified is False and proven.identity_verified is False
    visual_key = assess_shared_lobby(
        _side(LEADER, lobby_key="PARTY-1", source="lobby_ui", source_ok=True),
        _side(FOLLOWER, token="11|start", lobby_key="PARTY-1", source="lobby_ui", source_ok=True),
    )
    assert visual_key.same_lobby is False
    leader = assess_shared_lobby(
        _side(LEADER, leader_hint="Alpha", level="leader_hint"),
        _side(FOLLOWER, token="11|start"),
    )
    assert leader.level == "leader_hint" and leader.leader_verified is False


def test_stale_evidence_and_a_lost_link_stay_unknown():
    left = _side(LEADER, lobby_key="PARTY-1", source=VERIFIED_LOBBY_KEY, observed_age_sec=LOBBY_EVIDENCE_TTL_SEC + 1)
    right = _side(FOLLOWER, token="11|start", lobby_key="PARTY-1", source=VERIFIED_LOBBY_KEY)
    assert assess_shared_lobby(left, right).reason == "stale"
    fresh = _side(LEADER, lobby_key="PARTY-1", source=VERIFIED_LOBBY_KEY)
    assert assess_shared_lobby(fresh, right, right_link_ok=False).reason == "link_lost"


def test_a_client_cannot_declare_a_verified_lobby_or_fill_the_roster():
    forged = {
        "agent_id": "pc2", "sequence": 1,
        "lobby": {"members": ["Alpha", "Bravo"], "self_is_leader": True, "mode": "wingman", "map_id": "de_inferno"},
        "lobby_evidence": {
            "level": "same_lobby_verified", "reason": "claimed", "lobby_key": "PARTY-1",
            "source": VERIFIED_LOBBY_KEY, "source_ok": True,
            "verified_member_ids": [FOLLOWER], "member_hints": [LEADER, "Bravo"],
            "leader_hint": "Alpha", "local_steam_id64": FOLLOWER, "process_token": "10|start",
            "observed_age_sec": 0,
        },
    }
    seen = Observation.from_dict(forged)
    assert seen.lobby_evidence.level == "unknown"
    assert seen.lobby_evidence.reason == "client_cannot_self_verify"
    assert seen.lobby_evidence.lobby_key == ""
    assert seen.lobby_evidence.verified_member_ids == ()
    assert LEADER not in seen.lobby_evidence.member_hints
    plan = _plan()
    machine = PairMachine(plan, plan.pairs[0])
    empty = Observation(
        "pc1", 1, steam_running=True, cs2_running=True, steam_id64=LEADER, identity=Identity.STEAM_LOCAL,
        screen=Screen.MAIN_MENU, preflight_ok=True, build_version="b", resource_manifest="m",
        lobby=LobbyView(), lobby_evidence=seen.lobby_evidence,
    )
    other = Observation(
        "pc2", 1, steam_running=True, cs2_running=True, steam_id64=FOLLOWER, identity=Identity.STEAM_LOCAL,
        screen=Screen.MAIN_MENU, preflight_ok=True, build_version="b", resource_manifest="m",
    )
    assert machine.roster_ok(empty, Role.LEADER) is False
    assert machine.lobby_complete(empty, other) is False


def test_diagnostic_capture_keeps_secrets_and_pixels_out_of_the_record(tmp_path):
    @dataclass
    class Shot:
        image: object
        reason: str
        width: int
        height: int

    @dataclass
    class Who:
        running: bool
        token: str

    @dataclass
    class Steam:
        steam_id64: str
        identity: str

    frame = Image.new("RGB", (1280, 720), (30, 30, 30))
    record, image = collect_diagnostic(
        label="A", grab=lambda: Shot(frame, "", 1280, 720), identity=lambda: Who(True, "10|start"),
        steam=lambda: Steam(FOLLOWER, "steam_local"),
    )
    text = json.dumps(record)
    assert "password" not in text and "clipboard" not in text and "agent_token" not in text
    assert record["evidence"]["level"] == "unknown"
    assert "frame" not in record
    path = save_diagnostic(tmp_path, record, image)
    assert path.suffix == ".json"
    assert list(tmp_path.glob("*.png"))
    with pytest.raises(ValueError):
        save_diagnostic(tmp_path, {**record, "note": "password"}, None)
    with pytest.raises(ValueError):
        collect_diagnostic(label="Z", grab=lambda: Shot(None, "", 0, 0), identity=lambda: Who(False, ""),
                           steam=lambda: Steam("", ""))
