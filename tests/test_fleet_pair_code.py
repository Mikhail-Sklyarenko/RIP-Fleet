"""Addressed party-code decisions. These tests do not create a CS2 lobby."""
from __future__ import annotations

import threading

import pytest

from core.wingman_fleet.models import (
    AccountProfile, Command, CommandResult, CommandType, Identity, LobbyView, Observation,
    ResultStatus, Role, Screen,
)
from core.wingman_fleet.pair_fsm import PairMachine, PairState, _invite_cmds
from core.wingman_fleet.reasons import MANUAL_ONLY, Reason
from core.wingman_fleet.roster import FleetRoster
from modules.fleet_agent.identity import steam64_to_friend_code
from modules.fleet_agent.live import decide_accept_invite, decide_party_invite, party_code_error
from modules.fleet_agent.observe import MenuObserver

LEADER = "76561197960265729"
FOLLOWER = "76561197960265730"
OTHER = "76561197960265731"


def _obs(**kwargs) -> Observation:
    data = dict(
        steam_running=True, cs2_running=True, steam_id64=LEADER, identity=Identity.STEAM_LOCAL,
        screen=Screen.MAIN_MENU, input_owner="none",
    )
    data.update(kwargs)
    return Observation("pc1", 1, **data)


def _invite(code: str = "AB12CD", **kw):
    params = {"party_code": code, "steam_id64": FOLLOWER, "expected_party_code": code}
    obs = kw.pop("obs", _obs())
    options = dict(local_steam=LEADER, window_ok=True, input_busy=False, cancelled=False,
                   ui_verified=True, already=False, search={"steam_id64": FOLLOWER})
    options.update(kw)
    return decide_party_invite(obs, params, **options)


def test_party_code_format_and_legacy_friend_code():
    assert party_code_error("AB12-CD") == ""
    assert "не задан" in party_code_error("")
    assert party_code_error("bad code")
    assert party_code_error("!!!")
    stored = AccountProfile.from_dict({
        "account_id": "a", "steam_id64": LEADER, "display_name": "Alpha",
        "friend_code": "12345", "agent_id": "pc1", "pair_id": "pair-1", "role": "leader",
    })
    assert stored.friend_code == "12345"
    assert stored.party_code == ""
    assert stored.party_code != steam64_to_friend_code(LEADER)


def test_other_participants_code_is_rejected():
    action = decide_party_invite(
        _obs(), {"party_code": "LEADER1", "expected_party_code": "FOLLOW2", "steam_id64": FOLLOWER},
        local_steam=LEADER, window_ok=True, input_busy=False, cancelled=False,
        ui_verified=True, already=False, search={"steam_id64": FOLLOWER},
    )
    assert action.clicks == ()
    assert action.reason == Reason.PARTY_CODE_INVALID.value
    assert "другого" in action.detail


@pytest.mark.parametrize("search,reason", [
    ({"steam_id64": FOLLOWER}, ""),
    ({"steam_id64": OTHER}, Reason.TARGET_UNCONFIRMED.value),
    ({"ambiguous": True, "steam_id64": FOLLOWER}, Reason.TARGET_UNCONFIRMED.value),
    ({"empty": True}, Reason.SEARCH_EMPTY.value),
])
def test_search_result_never_invites_the_wrong_profile(search, reason):
    action = _invite(search=search)
    assert "invite_first" not in action.clicks
    if search.get("steam_id64") == FOLLOWER and not search.get("ambiguous") and not search.get("empty"):
        assert action.event == "INVITE_ACTION_ISSUED"
        assert action.status is ResultStatus.UNCONFIRMED
        assert action.clicks[0] == "invite_code_search"
    else:
        assert action.clicks == ()
        assert action.reason == reason
        assert action.event == "FAILED"


def test_closed_window_unknown_screen_busy_input_and_cancel():
    assert _invite(window_ok=False).reason == Reason.CS2_NOT_RUNNING.value
    assert _invite(obs=_obs(screen=Screen.UNKNOWN)).reason == Reason.UNKNOWN_SCREEN.value
    assert _invite(input_busy=True).clicks == ()
    before = _invite(cancelled=True, search=None)
    during = _invite(cancelled=True, search={"steam_id64": FOLLOWER})
    assert before.clicks == () and "до отправки" in before.detail
    assert during.clicks == () and "во время" in during.detail


def test_same_command_is_not_repeated():
    action = _invite(already=True)
    assert action.status is ResultStatus.ALREADY_APPLIED
    assert action.clicks == ()


def test_unverified_ui_forbids_clicks_even_with_a_matching_code():
    action = _invite(ui_verified=False)
    assert action.reason == Reason.CALIBRATION_MISSING.value
    assert action.clicks == ()
    assert MenuObserver().click_point("invite_code_field") is None


def test_accept_uses_only_an_observed_invite():
    bare = decide_accept_invite(
        _obs(invite_from=LEADER, steam_id64=FOLLOWER), {"steam_id64": LEADER},
        local_steam=FOLLOWER, window_ok=True, input_busy=False, cancelled=False,
        ui_verified=True, already=False, lobby_changed=False,
    )
    wrong = decide_accept_invite(
        _obs(invite_from=OTHER, steam_id64=FOLLOWER), {"steam_id64": LEADER},
        local_steam=FOLLOWER, window_ok=True, input_busy=False, cancelled=False,
        ui_verified=True, already=False,
    )
    gone = decide_accept_invite(
        _obs(steam_id64=FOLLOWER), {"steam_id64": LEADER},
        local_steam=FOLLOWER, window_ok=True, input_busy=False, cancelled=False,
        ui_verified=True, already=False,
    )
    done = decide_accept_invite(
        _obs(invite_from=LEADER, steam_id64=FOLLOWER), {"steam_id64": LEADER},
        local_steam=FOLLOWER, window_ok=True, input_busy=False, cancelled=False,
        ui_verified=True, already=True,
    )
    assert bare.clicks == () and bare.reason == Reason.INVITE_NOT_RECEIVED.value
    assert wrong.clicks == () and gone.clicks == () and done.clicks == ()
    assert done.status is ResultStatus.ALREADY_APPLIED
    assert Reason.TARGET_UNCONFIRMED in MANUAL_ONLY


def test_party_code_plan_does_not_send_friend_requests_or_mark_ready():
    roster = FleetRoster(token="t" * 32, invite_method="cs2_party_code")
    roster.set_slot(1, agent_id="pc1", steam_id64=LEADER, display_name="Alpha", friend_code="1", party_code="AAAAAA")
    roster.set_slot(2, agent_id="pc2", steam_id64=FOLLOWER, display_name="Bravo", friend_code="2", party_code="BBBBBB")
    roster.set_slot(3, agent_id="pc3", steam_id64="76561197960265732", display_name="Charlie")
    roster.set_slot(4, agent_id="pc4", steam_id64="76561197960265733", display_name="Delta")
    plan = roster.build_plan(build_version="b", resource_manifest="m", now=1)
    machine = PairMachine(plan, plan.pairs[0])
    assert machine._entry_state() is PairState.LOBBY_RESET
    params = _invite_cmds(machine, None, None)[0][2]
    assert params["party_code"] == "BBBBBB"
    assert params["party_code"] != steam64_to_friend_code(FOLLOWER)
    machine.ctx.state = PairState.LOBBY_INVITE
    machine.ctx.active = None
    leader = _menu("pc1", LEADER, "Alpha")
    follower = _menu("pc2", FOLLOWER, "Bravo")
    from core.wingman_fleet.models import Link
    links = {"pc1": Link.HEALTHY, "pc2": Link.HEALTHY}
    commands = machine.step(1, {"pc1": leader, "pc2": follower}, links, {})
    assert commands and commands[0].type is CommandType.INVITE
    assert machine.state is not PairState.READY


def _menu(agent: str, steam: str, name: str) -> Observation:
    return Observation(
        agent, 1, steam_running=True, cs2_running=True, steam_id64=steam, identity=Identity.STEAM_LOCAL,
        screen=Screen.MAIN_MENU, preflight_ok=True, build_version="b", resource_manifest="m",
        lobby=LobbyView((name,), agent == "pc1", "", ""),
    )


def test_backend_does_not_treat_the_command_as_an_observed_invite(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    from config.loader import ensure_config
    ensure_config()
    from modules.fleet_agent.backend import ExecContext
    from modules.fleet_agent.live import WindowsBackend
    from PIL import Image
    backend = WindowsBackend(agent_id="pc1", expected_steam_id64=LEADER, capture=lambda: Image.new("RGB", (8, 8)))
    try:
        clicked = []
        monkeypatch.setattr("modules.ui_nav.actions.click_client", lambda *a, **k: clicked.append(a))
        obs = _obs()
        cmd = Command("c1", "run", "pc1", CommandType.ACCEPT_INVITE, {"steam_id64": LEADER}, "pair-1")
        result = backend._party_accept(cmd, ExecContext(threading.Event(), lambda: 0.0, lambda: ""), obs)
        assert backend._invite_from == ""
        assert backend._lobby.members == ()
        assert clicked == []
        assert result.status is not ResultStatus.COMPLETED
        assert "Лобби создано" not in result.detail
    finally:
        backend.close()
