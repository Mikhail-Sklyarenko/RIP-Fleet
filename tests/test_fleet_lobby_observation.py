"""Lobby evidence stays empty until a verified sensor exists. Not a formed lobby."""
from __future__ import annotations

from PIL import Image

from core.wingman_fleet.models import Identity, LobbyView, Observation, Role, Screen
from core.wingman_fleet.pair_fsm import PairMachine, PairState
from core.wingman_fleet.roster import FleetRoster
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


def _view(agent: str, steam: str, members, leader: bool, mode="wingman", map_id="de_inferno") -> Observation:
    return Observation(
        agent, 1, steam_running=True, cs2_running=True, steam_id64=steam, identity=Identity.STEAM_LOCAL,
        screen=Screen.MAIN_MENU, preflight_ok=True, build_version="b", resource_manifest="m",
        lobby=LobbyView(tuple(members), leader, mode, map_id),
    )


def test_composition_rules_do_not_promote_a_bad_lobby():
    plan = _plan()
    machine = PairMachine(plan, plan.pairs[0])
    good_l = _view("pc1", LEADER, ("Alpha", "Bravo"), True)
    good_f = _view("pc2", FOLLOWER, ("Alpha", "Bravo"), False)
    assert machine.lobby_complete(good_l, good_f)
    assert not machine.lobby_complete(_view("pc1", LEADER, ("Alpha",), True), good_f)
    assert not machine.lobby_complete(_view("pc1", LEADER, ("Alpha", "Stranger"), True), good_f)
    assert not machine.roster_ok(_view("pc1", LEADER, ("Alpha", "Bravo"), False), Role.LEADER)
    assert not machine.lobby_complete(_view("pc1", LEADER, ("Alpha", "Bravo"), True, mode="deathmatch"), good_f)
    assert not machine.lobby_complete(_view("pc1", LEADER, ("Alpha", "Bravo"), True, map_id="de_dust2"), good_f)
    assert not machine.lobby_complete(good_l, _view("pc2", FOLLOWER, ("Alpha",), False))
    machine.ctx.state = PairState.LOBBY_VERIFY
    machine._verify(1, _view("pc1", LEADER, ("Alpha", "Bravo"), True, mode=""), good_f)
    assert machine.state is not PairState.READY


def test_sensor_does_not_invent_members_from_a_stale_black_or_restarted_frame():
    bright = Image.new("RGB", (8, 8), (180, 180, 180))
    black = Image.new("RGB", (8, 8), (0, 0, 0))
    verified = {"lobby_sensor": {"verified": True, "regions": ["members"]}}
    assert read_lobby(verified, bright).members == ()
    assert read_lobby({}, bright, capture_age_sec=9).members == ()
    assert read_lobby(verified, black).members == ()
    assert read_lobby(verified, bright, process_token="20", previous_token="10").members == ()
    assert read_lobby({"lobby_sensor": {"verified": False, "regions": ["members"]}}, bright).members == ()
