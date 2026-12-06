"""Dry-run pair formation. Synthetic events are fixtures, not a CS2 proof."""
from __future__ import annotations

from core.wingman_fleet.lobby_visual_report import accept_client_visual
from core.wingman_fleet.models import (
    AccountProfile, CommandType, Identity, InviteSight, InviteStatus, Observation, Role, Screen,
)
from core.wingman_fleet.pair_formation import (
    FormationPhase, PairFormation, SearchEvent, SenderProof,
)
from core.wingman_fleet.pair_fsm import PairMachine, PairState
from core.wingman_fleet.reasons import Reason
from core.wingman_fleet.roster import FleetRoster

LEADER = "76561198000000010"
FOLLOWER = "76561198000000011"
OTHER = "76561198000000012"
PARTY = "PC02-CODE"


def _accounts():
    leader = AccountProfile(
        "leader-account", LEADER, "Alpha", "11112222", "pc1", "pair-1", Role.LEADER, "",
    )
    follower = AccountProfile(
        "follower-account", FOLLOWER, "Bravo", "33334444", "pc2", "pair-1", Role.FOLLOWER, PARTY,
    )
    return leader, follower


def _party(token: str):
    return accept_client_visual({
        "state": "PARTY_TWO_VISIBLE", "confidence": 0.68, "member_count": 2,
        "frame_age_sec": 0.2, "capture_usable": True, "process_token": token,
    })


def _obs(agent: str, steam: str, token: str, visual=None, invite: InviteSight | None = None) -> Observation:
    return Observation(
        agent, 1, steam_running=True, cs2_running=True, steam_id64=steam,
        identity=Identity.STEAM_LOCAL, screen=Screen.MAIN_MENU, input_owner="none",
        lobby_visual=visual if visual is not None else accept_client_visual(None),
        invite=invite or InviteSight(
            status=InviteStatus.NOT_OBSERVED, agent_id=agent, local_steam_id64=steam,
            process_token=token, observed_age_sec=0.0, event="not_observed",
        ),
    )


def _op(**kwargs) -> PairFormation:
    leader, follower = _accounts()
    return PairFormation("run-dry-1", leader, follower, timeout_sec=kwargs.get("timeout_sec", 100.0))


def _sides(leader_visual=None, follower_visual=None, follower_invite=None):
    return (
        _obs("pc1", LEADER, "7156", leader_visual),
        _obs("pc2", FOLLOWER, "4242", follower_visual, follower_invite),
    )


def test_dry_run_completes_only_the_whole_synthetic_sequence(monkeypatch):
    clicks = []
    monkeypatch.setattr("modules.ui_nav.actions.click_client", lambda *args, **kwargs: clicks.append(args))
    op = _op()
    leader, follower = _sides(_party("7156"), _party("4242"))
    op.start(0.0)
    op.tick(
        1.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=True),
        sender_proof=SenderProof(LEADER, synthetic=True, origin="synthetic_fixture"),
        ui_verified=True,
    )
    op.tick(
        2.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=True),
        sender_proof=SenderProof(LEADER, synthetic=True, origin="synthetic_fixture"),
        ui_verified=True,
    )
    view = op.status()
    assert view["outcome"] == "PAIR_READY"
    assert view["pair_ready"] is True
    assert view["pair_visual_2of2"] is True
    assert view["same_lobby_verified"] is False
    assert view["dry_run"] is True
    assert view["synthetic"] is True
    assert view["executed_clicks"] == []
    assert clicks == []
    assert len(op.intents) == 2
    invite, accept = op.intents
    assert invite.command.type is CommandType.INVITE
    assert invite.command.command_id == "run-dry-1/pair-1/formation/invite"
    assert invite.command.params["party_code"] == PARTY
    assert invite.command.params["steam_id64"] == FOLLOWER
    assert "friend_code" not in invite.command.params
    assert invite.command.params["party_code"] != "33334444"
    assert invite.executed_clicks == ()
    assert invite.withheld_clicks
    assert invite.synthetic is True
    assert accept.command.type is CommandType.ACCEPT_INVITE
    assert accept.executed_clicks == ()
    assert accept.synthetic is True
    roster = FleetRoster("t" * 32)
    roster.set_slot(1, agent_id="pc1", steam_id64=LEADER, display_name="Alpha")
    roster.set_slot(2, agent_id="pc2", steam_id64=FOLLOWER, display_name="Bravo")
    roster.set_slot(3, agent_id="pc3", steam_id64="76561198000000013", display_name="Charlie")
    roster.set_slot(4, agent_id="pc4", steam_id64="76561198000000014", display_name="Delta")
    machine = PairMachine(roster.build_plan(build_version="b", resource_manifest="m", now=1), roster.build_plan(
        build_version="b", resource_manifest="m", now=1).pairs[0])
    assert machine.roster_ok(leader, Role.LEADER) is False
    assert machine.state is not PairState.READY


def test_wrong_search_steam_never_invites():
    op = _op()
    leader, follower = _sides()
    op.start(0.0)
    op.tick(1.0, leader, follower, search=SearchEvent(OTHER, synthetic=True), ui_verified=True)
    assert op.phase is FormationPhase.STOPPED
    assert op.reason == Reason.TARGET_UNCONFIRMED.value
    assert op.intents == []
    assert op.pair_ready is False
    assert op.executed_clicks == ()


def test_missing_or_unmarked_search_stays_blocked():
    op = _op()
    leader, follower = _sides()
    op.start(0.0)
    op.tick(1.0, leader, follower, search=None, ui_verified=True)
    assert op.phase is FormationPhase.IDENTITY_OK
    assert op.reason == "search_unconfirmed"
    assert op.intents == []
    unmarked = _op()
    unmarked.start(0.0)
    unmarked.tick(1.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=False), ui_verified=True)
    assert unmarked.phase is FormationPhase.STOPPED
    assert unmarked.reason == "real_search_source_not_connected"
    assert unmarked.intents == []


def test_ui_hint_and_wrong_sender_do_not_authorize_accept():
    hint = InviteSight(
        status=InviteStatus.UI_HINT, agent_id="pc2", local_steam_id64=FOLLOWER,
        process_token="4242", observed_age_sec=0.2, source="invite_sensor", source_ok=True,
        event="ui_hint", sender_name="Alpha",
    )
    op = _op()
    leader, follower = _sides(follower_invite=hint)
    op.start(0.0)
    op.tick(1.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=True), ui_verified=True)
    assert op.phase is FormationPhase.INVITE_WITHHELD
    assert op.reason == Reason.INVITE_NOT_RECEIVED.value
    assert op.pair_ready is False
    assert all(item.command.type is not CommandType.ACCEPT_INVITE for item in op.intents)
    op.tick(
        2.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=True),
        sender_proof=SenderProof(OTHER, synthetic=True), ui_verified=True,
    )
    assert op.phase is FormationPhase.STOPPED
    assert op.reason == Reason.TARGET_UNCONFIRMED.value
    assert op.pair_ready is False


def test_two_visuals_without_an_invite_are_not_pair_ready():
    op = _op()
    leader, follower = _sides(_party("7156"), _party("4242"))
    op.start(0.0)
    op.tick(1.0, leader, follower, search=None)
    view = op.status()
    assert view["outcome"] == "PAIR_VISUAL_2OF2"
    assert view["pair_visual_2of2"] is True
    assert view["pair_ready"] is False
    assert view["same_lobby_verified"] is False
    assert view["commands"] == []


def test_stale_frames_and_a_new_process_stop_the_sequence():
    stale_leader = accept_client_visual({
        "state": "PARTY_TWO_VISIBLE", "member_count": 2, "frame_age_sec": 5.0,
        "capture_usable": True, "process_token": "7156",
    })
    stale_follower = accept_client_visual({
        "state": "PARTY_TWO_VISIBLE", "member_count": 2, "frame_age_sec": 5.0,
        "capture_usable": True, "process_token": "4242",
    })
    op = _op()
    leader, follower = _sides(stale_leader, stale_follower)
    op.start(0.0)
    op.tick(
        1.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=True),
        sender_proof=SenderProof(LEADER, synthetic=True), ui_verified=True,
    )
    assert op.phase is FormationPhase.ACCEPT_WITHHELD
    assert op.pair_ready is False
    assert op.outcome != "PAIR_READY"
    assert leader.lobby_visual.state == "UNKNOWN"
    restarted = _obs("pc2", FOLLOWER, "9999")
    changed = _op()
    first_leader, first_follower = _sides()
    changed.start(0.0)
    changed.tick(1.0, first_leader, first_follower, search=SearchEvent(FOLLOWER, synthetic=True), ui_verified=True)
    changed.tick(2.0, first_leader, restarted, search=SearchEvent(FOLLOWER, synthetic=True), ui_verified=True)
    assert changed.phase is FormationPhase.STOPPED
    assert changed.reason == "process_changed"
    assert changed.pair_ready is False


def test_cancel_and_timeout_end_the_operation_without_a_second_invite():
    op = _op()
    leader, follower = _sides(_party("7156"), _party("4242"))
    op.start(0.0)
    op.cancel(0.5)
    op.tick(
        1.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=True),
        sender_proof=SenderProof(LEADER, synthetic=True), ui_verified=True,
    )
    assert op.phase is FormationPhase.CANCELLED
    assert op.reason == Reason.OPERATOR_STOP.value
    assert op.intents == []
    assert op.pair_ready is False
    expired = _op(timeout_sec=5.0)
    plain_leader, plain_follower = _sides()
    expired.start(0.0)
    expired.tick(6.0, plain_leader, plain_follower, search=SearchEvent(FOLLOWER, synthetic=True), ui_verified=True)
    assert expired.phase is FormationPhase.TIMED_OUT
    assert expired.intents == []
    repeated = _op()
    repeated.start(0.0)
    for moment in (1.0, 2.0, 3.0):
        repeated.tick(
            moment, plain_leader, plain_follower,
            search=SearchEvent(FOLLOWER, synthetic=True), ui_verified=True,
        )
    assert len(repeated.intents) == 1
    assert repeated.intents[0].command.command_id.endswith("/formation/invite")
    assert repeated.pair_ready is False


def test_active_account_mismatch_stops_before_any_command():
    op = _op()
    leader = _obs("pc1", OTHER, "7156")
    _leader, follower = _sides()
    op.start(0.0)
    op.tick(1.0, leader, follower, search=SearchEvent(FOLLOWER, synthetic=True), ui_verified=True)
    assert op.phase is FormationPhase.STOPPED
    assert op.reason == Reason.ACCOUNT_MISMATCH.value
    assert op.intents == []
