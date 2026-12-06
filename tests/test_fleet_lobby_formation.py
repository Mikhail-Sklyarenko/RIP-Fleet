"""Lobby formation decisions. Live CS2 is not started, and synthetic trust is not the default."""
from __future__ import annotations

import inspect

from PIL import Image, ImageDraw

from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.lobby_formation import LobbyFormation, LobbyStep, SearchAttempt
from core.wingman_fleet.models import (
    AccountProfile, Identity, InviteSight, InviteStatus, Observation, Role, Screen,
)
from core.wingman_fleet.pair_formation import PairFormation
from core.wingman_fleet.reasons import Reason
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.cs2_friend_code import encode_cs2_friend_code
from modules.fleet_agent.live import WindowsBackend
from modules.fleet_agent.observe import TRUSTED_INVITE_SOURCES
from modules.fleet_agent.search_watch import (
    TARGET_IDENTITY_UNCONFIRMED, TRUSTED_SEARCH_IDENTITY_SOURCES, SearchSubject, read_search_watch,
)

LEADER = "76561198000000010"
FOLLOWER = "76561198000000011"
OTHER = "76561198000000012"
PARTY = "PC02-CODE"
IDENTITY = frozenset({"test_fixture"})
SENDER = frozenset({"test_sender"})


def _accounts():
    leader = AccountProfile("leader-account", LEADER, "Alpha", "11112222", "pc1", "pair-1", Role.LEADER, "")
    follower = AccountProfile(
        "follower-account", FOLLOWER, "Bravo", "33334444", "pc2", "pair-1", Role.FOLLOWER, PARTY,
    )
    return leader, follower


def _obs(agent: str, steam: str, token: str, *, invite: InviteSight | None = None,
         invite_from: str = "", visual=None) -> Observation:
    return Observation(
        agent, 1, steam_running=True, cs2_running=True, steam_id64=steam,
        identity=Identity.STEAM_LOCAL, screen=Screen.MAIN_MENU, input_owner="none",
        lobby_visual=visual, invite_from=invite_from,
        invite=invite or InviteSight(
            status=InviteStatus.NOT_OBSERVED, agent_id=agent, local_steam_id64=steam,
            process_token=token, observed_age_sec=0.0, event="not_observed",
        ),
    )


def _sides(follower_invite=None, invite_from: str = ""):
    return (
        _obs("pc1", LEADER, "7156"),
        _obs("pc2", FOLLOWER, "4242", invite=follower_invite, invite_from=invite_from),
    )


def _op(**kwargs) -> LobbyFormation:
    leader, follower = _accounts()
    return LobbyFormation("run-lobby-1", leader, follower, timeout_sec=kwargs.get("timeout_sec", 100.0),
                          permit_live_input=kwargs.get("permit_live_input", False))


def _attempt(op: LobbyFormation, **kwargs) -> SearchAttempt:
    code = kwargs.pop("entered_code", op.cs2_friend_code)
    return SearchAttempt(
        watch_state=kwargs.pop("watch_state", "TARGET_IDENTITY_VERIFIED"),
        reason=kwargs.pop("reason", "test"),
        capture_usable=kwargs.pop("capture_usable", True),
        frame_age_sec=kwargs.pop("frame_age_sec", 0.2),
        process_token=kwargs.pop("process_token", "7156"),
        entered_code=code,
        operation_id=kwargs.pop("operation_id", op.operation_id),
        observed_at=kwargs.pop("observed_at", 2.0),
        result_count=kwargs.pop("result_count", 1),
        attestation_steam=kwargs.pop("attestation_steam", FOLLOWER),
        attestation_source=kwargs.pop("attestation_source", "test_fixture"),
        attestation_ok=kwargs.pop("attestation_ok", True),
        **kwargs,
    )


def _drive(op: LobbyFormation, executor, leader, follower, **kwargs):
    op.tick(1.0, leader, follower, executor=executor, permit_live_input=True, ui_verified=True, **kwargs)


def test_code_is_computed_and_live_input_stays_off(monkeypatch):
    clicks = []
    monkeypatch.setattr("modules.ui_nav.actions.click_client", lambda *args, **kwargs: clicks.append(args))
    op = _op()
    leader, follower = _sides()
    op.tick(1.0, leader, follower)
    view = op.status()
    assert op.step is LobbyStep.CODE_RESOLVED
    assert view["cs2_friend_code"] == encode_cs2_friend_code(FOLLOWER) == "A2LQQ-ELBJ"
    assert view["party_code"] == PARTY
    assert view["numeric_friend_code"] == "33334444"
    assert view["cs2_friend_code"] not in {view["party_code"], view["numeric_friend_code"]}
    assert view["performed"] == []
    assert view["pair_ready"] is False
    assert view["same_lobby_verified"] is False
    assert view["reason"] == "live_input_not_permitted"
    assert clicks == []
    assert TRUSTED_SEARCH_IDENTITY_SOURCES == frozenset()
    assert TRUSTED_INVITE_SOURCES == frozenset()
    assert "search=None" in inspect.getsource(WindowsBackend._party_invite)


def test_search_failures_do_not_invite(monkeypatch):
    clicks = []
    monkeypatch.setattr("modules.ui_nav.actions.click_client", lambda *args, **kwargs: clicks.append(1))
    calls: list[str] = []
    op = _op(permit_live_input=True)
    leader, follower = _sides()
    _drive(op, lambda step, text: calls.append(step), leader, follower)
    assert op.code_entered_at == 1.0
    typed = list(calls)

    def check(attempt, reason):
        formed = _op(permit_live_input=True)
        formed.tick(1.0, leader, follower, executor=lambda step, text: None,
                    permit_live_input=True, ui_verified=True)
        formed.tick(2.0, leader, follower, attempt=attempt, executor=lambda step, text: None,
                    permit_live_input=True, ui_verified=True, trusted_identity=IDENTITY)
        assert formed.step is LobbyStep.STOPPED
        assert formed.reason == reason
        assert "press_invite" not in formed.performed

    check(_attempt(op, entered_code=encode_cs2_friend_code(OTHER)), "friend_code_mismatch")
    check(_attempt(op, result_count=0, watch_state="SEARCH_INPUT_VISIBLE"), Reason.SEARCH_EMPTY.value)
    check(_attempt(op, result_count=3, watch_state="UNKNOWN"), Reason.TARGET_UNCONFIRMED.value)
    check(_attempt(op, operation_id="older-search"), "stale_search_result")
    check(_attempt(op, frame_age_sec=5.0), Reason.CAPTURE_STALE.value)
    check(_attempt(op, capture_usable=False), Reason.CAPTURE_STALE.value)
    check(_attempt(op, window_reason="window_occluded"), "window_occluded")
    assert calls == typed
    assert clicks == []


def test_visible_profile_without_trusted_steam_does_not_invite():
    op = _op(permit_live_input=True)
    leader, follower = _sides()
    op.tick(1.0, leader, follower, executor=lambda step, text: None, permit_live_input=True, ui_verified=True)
    image = Image.new("RGB", (1280, 720), (16, 20, 26))
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 30, 180, 140), fill=(90, 40, 30))
    draw.rectangle((384, 144, 896, 432), fill=(28, 32, 40))
    draw.rectangle((422, 202, 858, 238), fill=(226, 228, 232))
    draw.rectangle((460, 288, 496, 324), fill=(190, 70, 40))
    watch = read_search_watch(
        image, subject=SearchSubject(FOLLOWER, friend_code="33334444", party_code=PARTY),
        frame_age_sec=0.2, process_token="7156",
    )
    assert watch.state == TARGET_IDENTITY_UNCONFIRMED
    op.tick(
        2.0, leader, follower, permit_live_input=True, ui_verified=True,
        executor=lambda step, text: None, trusted_identity=IDENTITY,
        attempt=SearchAttempt(
            watch.state, watch.reason, True, 0.2, "7156", op.cs2_friend_code, op.operation_id, 2.0, 1,
            attestation_source="synthetic_fixture", attestation_ok=True, attestation_steam=FOLLOWER,
        ),
    )
    assert op.step is LobbyStep.CODE_RESOLVED
    assert op.reason == Reason.TARGET_UNCONFIRMED.value
    assert "press_invite" not in op.performed
    assert op.pair_ready is False


def test_invited_pair_stops_before_accept_and_does_not_become_ready(monkeypatch):
    clicks = []
    monkeypatch.setattr("modules.ui_nav.actions.click_client", lambda *args, **kwargs: clicks.append(args))
    calls: list[tuple[str, str]] = []
    op = _op(permit_live_input=True)
    leader, follower = _sides()
    executor = lambda step, text: calls.append((step, text))
    _drive(op, executor, leader, follower)
    op.tick(
        2.0, leader, follower, attempt=_attempt(op), executor=executor, permit_live_input=True,
        ui_verified=True, trusted_identity=IDENTITY,
    )
    assert op.step is LobbyStep.INVITE_SENT
    assert op.invite_delivery_assumed is False
    assert calls[-1][0] == "press_invite"
    assert any(item[0] == "enter_assigned_code" and item[1] == op.cs2_friend_code for item in calls)
    assert op._commands[0].params["cs2_friend_code"] == op.cs2_friend_code
    assert "party_code" not in op._commands[0].params
    issued = list(calls)
    op.tick(3.0, leader, follower, executor=executor, permit_live_input=True, ui_verified=True)
    assert calls == issued

    hinted = InviteSight(
        status=InviteStatus.UI_HINT, agent_id="pc2", local_steam_id64=FOLLOWER, process_token="4242",
        observed_age_sec=0.2, sender_name="Alpha", source="invite_sensor", source_ok=False, event="ui_hint",
    )
    op.tick(4.0, leader, _obs("pc2", FOLLOWER, "4242", invite=hinted), executor=executor,
            permit_live_input=True, ui_verified=True, trusted_senders=SENDER)
    assert op.step is LobbyStep.INVITE_SENT
    assert op.reason == Reason.INVITE_NOT_RECEIVED.value
    assert calls == issued

    verified = InviteSight(
        status=InviteStatus.INVITE_VERIFIED, agent_id="pc2", local_steam_id64=FOLLOWER, process_token="4242",
        observed_age_sec=0.2, source="test_sender", source_ok=True, event="test_fixture",
        sender_steam_id64=LEADER,
    )
    op.tick(
        5.0, leader, _obs("pc2", FOLLOWER, "4242", invite=verified, invite_from=LEADER),
        executor=executor, permit_live_input=True, ui_verified=True, trusted_senders=SENDER,
    )
    assert op.step is LobbyStep.INVITE_RECEIVED
    assert op.pair_ready is False
    assert op.same_lobby_verified is False
    assert "accept_blocked" in op.status()["events"]
    assert not any(step == "press_accept" for step, _text in calls)
    assert clicks == []


def test_timeout_process_account_cancel_and_stop():
    leader, follower = _sides()
    expired = _op(timeout_sec=1.0, permit_live_input=True)
    expired.tick(0.0, leader, follower, executor=lambda step, text: None, permit_live_input=True, ui_verified=True)
    expired.tick(5.0, leader, follower, attempt=_attempt(expired, observed_at=5.0),
                 executor=lambda step, text: None, permit_live_input=True, ui_verified=True,
                 trusted_identity=IDENTITY)
    assert expired.step is LobbyStep.TIMED_OUT
    assert "press_invite" not in expired.performed

    changed = _op(permit_live_input=True)
    changed.tick(1.0, leader, follower, executor=lambda step, text: None, permit_live_input=True, ui_verified=True)
    changed.tick(2.0, _obs("pc1", LEADER, "9999"), follower, attempt=_attempt(changed),
                 executor=lambda step, text: None, permit_live_input=True, ui_verified=True,
                 trusted_identity=IDENTITY)
    assert changed.step is LobbyStep.STOPPED and changed.reason == "process_changed"

    switched = _op(permit_live_input=True)
    switched.tick(1.0, leader, follower, executor=lambda step, text: None, permit_live_input=True, ui_verified=True)
    switched.tick(2.0, leader, _obs("pc2", OTHER, "4242"), executor=lambda step, text: None,
                  permit_live_input=True, ui_verified=True)
    assert switched.reason == Reason.ACCOUNT_MISMATCH.value

    cancelled = _op(permit_live_input=True)
    calls: list[str] = []
    cancelled.tick(1.0, leader, follower, executor=lambda step, text: calls.append(step),
                   permit_live_input=True, ui_verified=True)
    cancelled.cancel(1.5)
    cancelled.tick(2.0, leader, follower, attempt=_attempt(cancelled),
                   executor=lambda step, text: calls.append(step), permit_live_input=True, ui_verified=True,
                   trusted_identity=IDENTITY)
    assert cancelled.step is LobbyStep.CANCELLED
    assert calls.count("press_invite") == 0

    stopped = _op(permit_live_input=True)
    stopped.tick(1.0, leader, follower)
    stopped.safe_stop(1.5)
    stopped.tick(2.0, leader, follower, attempt=_attempt(stopped), permit_live_input=True, ui_verified=True,
                 trusted_identity=IDENTITY, executor=lambda step, text: calls.append("after-stop"))
    assert stopped.step is LobbyStep.STOPPED and stopped.reason == "safe_stop"
    assert "after-stop" not in calls


def test_unverified_ui_and_missing_permission_perform_nothing():
    calls: list[str] = []
    op = _op(permit_live_input=True)
    leader, follower = _sides()
    op.tick(1.0, leader, follower, executor=lambda step, text: calls.append(step),
            permit_live_input=True, ui_verified=False)
    assert calls == []
    assert op.reason == Reason.CALIBRATION_MISSING.value
    denied = _op(permit_live_input=False)
    denied.tick(1.0, leader, follower, executor=lambda step, text: calls.append(step),
                permit_live_input=True, ui_verified=True)
    assert calls == []


def test_coordinator_and_pair_formation_do_not_take_this_operation():
    store = FleetStore(":memory:")
    coordinator = Coordinator(store, token="t" * 32, operator_token="o" * 32, clock=lambda: 1000.0)
    assert coordinator.tick() == []
    assert coordinator.pairs == {}
    assert "LobbyFormation" not in inspect.getsource(Coordinator.tick)
    leader_obs, follower_obs = _sides()
    dry = PairFormation("run-lobby-1", *_accounts(), timeout_sec=100.0)
    dry.start(0.0)
    dry.tick(1.0, leader_obs, follower_obs, search=None)
    live = _op()
    live.tick(1.0, leader_obs, follower_obs)
    assert dry.pair_ready is False
    assert live.pair_ready is False
    assert live.same_lobby_verified is False
    assert coordinator.plan is None
