"""Synthetic observations and in-process Coordinator only; no game/network I/O."""
from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest

from core.wingman_fleet.coordinator import AgentLinkState, Coordinator
from core.wingman_fleet.lobby_snapshot import snapshot_lobbies
from core.wingman_fleet.models import LobbyParty, Observation, to_dict
from core.wingman_fleet.store import FleetStore
from panel.rip.lobbies_page import build_pairs

TOKEN = "snapshot-test-token-" + "x" * 32
NOW = 100.0


def observation(agent="pc1", *, party=True, visual="PARTY_TWO_VISIBLE", **changes):
    raw = to_dict(Observation(agent, 1, cs2_running=True, capture_age_sec=0.1))
    raw["lobby_party"] = {"step": "LOBBY_2_OF_2_VISIBLE" if party else "LOBBY_NOT_CONFIRMED",
                          "reason": "visible_three_frames" if party else "block_absent"}
    raw["lobby_evidence"] = {"process_token": f"{agent}-process", "observed_age_sec": 0.1}
    raw["lobby_visual"] = {
        "state": visual, "member_count": 2 if visual == "PARTY_TWO_VISIBLE" else
        1 if visual == "PARTY_ONE_VISIBLE" else None, "confidence": 0.8,
        "frame_age_sec": 0.1, "capture_usable": True, "process_token": f"{agent}-process",
    }
    raw.update(changes)
    return Observation.from_dict(raw)


def state(agent="pc1", *, elapsed=0.0, **changes):
    return AgentLinkState(agent, last_seen=NOW - elapsed, received_at=NOW - elapsed,
                          observation=observation(agent, **changes))


def snapshot(agents, *, now=NOW):
    return snapshot_lobbies(agents, now=now, suspect_after=1.5, offline_after=3.0)


def test_both_fixed_pairs_are_independent_and_json_safe():
    agents = {a: state(a) for a in ("pc1", "pc2", "pc3", "pc4")}
    before = copy.deepcopy(agents)
    pairs = snapshot(agents)
    assert [p["agent_ids"] for p in pairs] == [["pc1", "pc2"], ["pc3", "pc4"]]
    assert [p["pc_ids"] for p in pairs] == [["PC01", "PC02"], ["PC03", "PC04"]]
    for p in pairs:
        assert p["state"] == "VISUAL_BOTH"
        assert p["visual_confirmation"] == "BOTH"
        assert p["connectivity"] == "BOTH_ONLINE" and p["freshness"] == "FRESH"
        assert p["visual_ready"] is True and p["ready_for_next_stage"] is False
        assert p["steam_lobby_id"]["status"] == "UNVERIFIED"
        assert p["steam_lobby_id"]["value"] is None
        assert all(m["confirmation_sources"] == ["lobby_party", "lobby_visual"] for m in p["members"])
    assert agents == before
    json.dumps(pairs, allow_nan=False)


@pytest.mark.parametrize("party,visual,sources", [
    (True, "UNKNOWN", ["lobby_party"]),
    (False, "PARTY_TWO_VISIBLE", ["lobby_visual"]),
    (True, "PARTY_TWO_VISIBLE", ["lobby_party", "lobby_visual"]),
])
def test_either_existing_reader_can_confirm_one_side(party, visual, sources):
    pairs = snapshot({"pc1": state(party=party, visual=visual),
                      "pc2": state("pc2", party=False, visual="UNKNOWN")})
    p = pairs[0]
    assert p["state"] == "VISUAL_ONE" and p["confirmed_by"] == ["pc1"]
    assert p["members"][0]["confirmation_sources"] == sources
    assert p["visual_ready"] is False
    assert pairs[1]["state"] == "AGENT_UNAVAILABLE"


@pytest.mark.parametrize("visual", ["UNKNOWN", "PARTY_ONE_VISIBLE", "LOBBY_UI_VISIBLE"])
def test_no_two_player_evidence_never_means_empty(visual):
    p = snapshot({a: state(a, party=False, visual=visual) for a in ("pc1", "pc2")})[0]
    assert p["state"] == "UNKNOWN"
    assert p["visual_confirmation"] == "NONE"
    assert "empty" not in json.dumps(p).lower()
    assert p["ready_for_next_stage"] is False


@pytest.mark.parametrize("elapsed,link,state_name,online", [
    (1.5, "healthy", "VISUAL_BOTH", "BOTH_ONLINE"),
    (1.5001, "suspect", "STALE", "BOTH_ONLINE"),
    (3.0, "suspect", "STALE", "BOTH_ONLINE"),
    (3.0001, "offline", "AGENT_UNAVAILABLE", "ONE_UNAVAILABLE"),
    (30, "offline", "AGENT_UNAVAILABLE", "ONE_UNAVAILABLE"),
])
def test_stale_heartbeat_and_link_loss_thresholds(elapsed, link, state_name, online):
    p = snapshot({"pc1": state(), "pc2": state("pc2", elapsed=elapsed)})[0]
    assert p["members"][1]["link"] == link
    assert p["members"][1]["heartbeat_age_sec"] == pytest.approx(elapsed)
    assert p["state"] == state_name and p["connectivity"] == online
    assert p["visual_ready"] is (link == "healthy")
    if link != "healthy":
        assert p["confirmed_by"] == ["pc1"]


def test_fresh_heartbeat_cannot_refresh_an_old_observation():
    second = state("pc2")
    second.received_at = NOW - 5
    p = snapshot({"pc1": state(), "pc2": second})[0]
    assert p["members"][1]["heartbeat_age_sec"] == 0
    assert p["members"][1]["observation_age_sec"] == 5
    assert p["state"] == "STALE" and p["confirmed_by"] == ["pc1"]


@pytest.mark.parametrize("age", [2.0, 2.00001, 10])
def test_capture_age_includes_client_age_and_coordinator_hold(age):
    second = state("pc2", elapsed=0.5, capture_age_sec=age - 0.75, age_sec=0.25,
                   lobby_visual={"state": "UNKNOWN", "frame_age_sec": age - 0.75,
                                 "process_token": "pc2-process"})
    p = snapshot({"pc1": state(), "pc2": second})[0]
    assert p["members"][1]["capture_age_sec"] == pytest.approx(age)
    assert p["members"][1]["visual_age_sec"] == pytest.approx(age)
    assert p["members"][1]["visual_2of2"] is (age <= 2)
    assert p["state"] == ("VISUAL_BOTH" if age <= 2 else "STALE")


@pytest.mark.parametrize("age", [float("nan"), float("inf"), -1.0])
def test_invalid_ages_do_not_produce_success_or_nonstandard_json(age):
    bad = state("pc2")
    bad.observation = replace(bad.observation, age_sec=age)
    p = snapshot({"pc1": state(), "pc2": bad})[0]
    assert p["members"][1]["observation_age_sec"] is None
    assert p["members"][1]["visual_2of2"] is False
    assert p["visual_ready"] is False
    json.dumps(p, allow_nan=False)


def test_wall_clock_rollback_is_unknown_instead_of_fresh():
    p = snapshot({"pc1": state(), "pc2": state("pc2")}, now=NOW - 1)[0]
    assert p["connectivity"] == "BOTH_UNAVAILABLE"
    assert p["visual_confirmation"] == "NONE"
    assert p["members"][0]["heartbeat_age_sec"] is None


def test_conflicting_readers_are_explicit():
    p = snapshot({"pc1": state(visual="PARTY_ONE_VISIBLE"), "pc2": state("pc2")})[0]
    assert p["state"] == "INCONSISTENT"
    assert p["confirmed_by"] == ["pc2"]
    assert "pc1:visual_sources_disagree" in p["reasons"]


@pytest.mark.parametrize("reason", ["window_occluded", "process_changed", "process_unobserved",
                                    "window_minimized", "no_frame", "capture_failed"])
def test_bad_frame_and_changed_process_cannot_reuse_party_signal(reason):
    p = snapshot({"pc1": state(lobby_visual={"state": "UNKNOWN", "reason": reason,
                                             "frame_age_sec": 0.1, "process_token": "pc1-process"}),
                  "pc2": state("pc2")})[0]
    assert p["confirmed_by"] == ["pc2"]
    assert f"pc1:{reason}" in p["reasons"]


def test_cs2_stopped_and_process_token_mismatch():
    p = snapshot({"pc1": state(cs2_running=False), "pc2": state("pc2")})[0]
    assert p["confirmed_by"] == ["pc2"]
    p = snapshot({"pc1": state(lobby_evidence={"process_token": "another-process"}),
                  "pc2": state("pc2")})[0]
    assert p["confirmed_by"] == ["pc2"]
    assert "pc1:process_token_mismatch" in p["reasons"]


def test_legacy_no_evidence_and_missing_agent_have_explicit_uncertainty():
    p = snapshot({"pc1": AgentLinkState("pc1", last_seen=NOW, received_at=NOW,
                                       observation=Observation("pc1", 1))})[0]
    assert p["state"] == "AGENT_UNAVAILABLE"
    assert p["members"][1]["link"] == "missing"
    assert p["members"][1]["heartbeat_age_sec"] is None
    assert p["visual_confirmation"] == "NONE"
    json.dumps(p, allow_nan=False)


@pytest.fixture
def coordinator(tmp_path):
    store = FleetStore(tmp_path / "snapshot.db")
    clock = [NOW]
    coord = Coordinator(store, token=TOKEN, clock=lambda: clock[0])
    yield coord, clock
    store.close()


def heartbeat(coord, agent, **changes):
    return coord.handle_heartbeat({"token": TOKEN, "boot_id": agent,
                                   "observation": to_dict(observation(agent, **changes))})


def test_coordinator_status_without_run_is_passive_and_decays(coordinator):
    coord, clock = coordinator
    assert len(coord.status()["lobby_pairs"]) == 2
    for a in ("pc1", "pc2", "pc3", "pc4"):
        code, body = heartbeat(coord, a)
        assert code == 200 and body["commands"] == []
    before = coord.store.db.total_changes
    view = coord.status()
    assert coord.store.db.total_changes == before
    assert all(p["state"] == "VISUAL_BOTH" for p in view["lobby_pairs"])
    assert view["run_state"] == "idle" and view["pairs"] == []
    assert not coord.invites.__dict__.get("jobs")
    clock[0] += 1.6
    assert coord.status()["lobby_pairs"][0]["state"] == "STALE"
    clock[0] += 2
    assert coord.status()["lobby_pairs"][0]["state"] == "AGENT_UNAVAILABLE"
    assert all(m["reported_party_step"] == "LOBBY_2_OF_2_VISIBLE"
               and not m["visual_2of2"] for m in coord.status()["lobby_pairs"][0]["members"])
    heartbeat(coord, "pc1", sequence=2)
    heartbeat(coord, "pc2", sequence=2)
    assert coord.status()["lobby_pairs"][0]["state"] == "VISUAL_BOTH"
    assert coord.status()["lobby_pairs"][1]["state"] == "AGENT_UNAVAILABLE"


def test_forged_lobby_id_is_unverified_and_rejected_heartbeat_cannot_refresh(coordinator):
    coord, clock = coordinator
    forged = {"source": "verified_lobby_key", "source_ok": True, "level": "same_lobby_verified",
              "lobby_key": "pretend-shared-id", "observed_age_sec": 0.1, "process_token": ""}
    for a in ("pc1", "pc2"):
        assert heartbeat(coord, a, lobby_evidence=forged)[0] == 200
    assert coord.status()["lobby_pairs"][0]["steam_lobby_id"]["status"] == "UNVERIFIED"
    clock[0] += 4
    assert heartbeat(coord, "pc1")[0] == 409
    code, _ = coord.handle_heartbeat({"token": "wrong", "observation": to_dict(observation())})
    assert code == 403
    assert coord.status()["lobby_pairs"][0]["state"] == "AGENT_UNAVAILABLE"
    assert "pretend-shared-id" not in json.dumps(coord.status()["lobby_pairs"])


def test_panel_uses_aggregate_and_drops_cached_success_on_error():
    source = {"coordinator_running": True, "lobby_pairs": snapshot({
        "pc1": state(), "pc2": state("pc2"), "pc3": state("pc3")})}
    first, second = build_pairs(source)
    assert first.state == "2/2 видно на обоих ПК"
    assert second.state == "Ожидание подключения"
    assert first.note == "Группа готова"
    assert first.left == "группа 2/2 видна"
    assert all(p.state == "Нет данных Coordinator" for p in build_pairs(source, error="timeout"))
    assert all("2/2" not in p.left for p in build_pairs(source, error="timeout"))


def test_panel_old_coordinator_cannot_promote_unaged_party_fields():
    source = {"coordinator_running": True, "agents": {
        a: {"link": "healthy", "seen_ago": 0, "cs2_running": True,
            "lobby_party": {"step": "LOBBY_2_OF_2_VISIBLE"}} for a in ("pc1", "pc2")}}
    assert build_pairs(source)[0].state == "Нет данных агрегатора"
    assert "UNVERIFIED" in build_pairs(source)[0].note


def test_panel_accepts_working_invite_direction_and_rejects_wrong_pair():
    source = {"coordinator_running": True, "lobby_pairs": snapshot({"pc1": state(), "pc2": state("pc2")}),
              "pairs": [{"pair_id": "pair-1", "leader": {"agent_id": "pc2"},
                         "follower": {"agent_id": "pc1"}}]}
    assert build_pairs(source)[0].state == "2/2 видно на обоих ПК"
    source["pairs"][0]["follower"]["agent_id"] = "pc3"
    assert build_pairs(source)[0].state == "Назначения пары не совпадают"
