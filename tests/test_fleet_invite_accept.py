"""Accept stays dry by default. Real PC-01 frames locate the check, never the cross."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.invite_accept import WINDOW_SEC, AcceptPermits
from core.wingman_fleet.models import LobbyParty, Observation, to_dict
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.invite_accept import (
    ACCEPT_ALREADY,
    ACCEPT_BLOCKED,
    ACCEPT_CLICKED,
    ACCEPT_EXPIRED,
    ACCEPT_READY,
    WINDOW_SEC as AGENT_WINDOW,
    AcceptDesk,
    AcceptPermit,
    current_mode,
    evaluate_accept,
    follow_accept_panel,
    invite_layout,
    locate_accept_button,
)
from modules.fleet_agent.lobby_invite import INVITE_CLICK
from modules.fleet_agent.lobby_party import party_block_visible
from modules.fleet_agent.service import AgentService
from panel.rip.overview import ACCEPT_CLICKED_TEXT, ACCEPT_READY_TEXT, build_overview
from tests.test_fleet_lobby_invite import (
    FOLLOWER,
    FOLLOWER_LOGIN,
    LEADER,
    LEADER_LOGIN,
    TOKEN,
    _cache,
    _start_invite,
)
from tests.test_panel_overview import OTHER, STEAM, _agent, _slot, _source

ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "data" / "logs" / "fleet" / "pc1" / "20261104T095010Z_invite_obs.png"
GONE = ROOT / "data" / "logs" / "fleet" / "pc1" / "20261104T094942Z_invite_obs.png"
PARTIAL = ROOT / "data" / "logs" / "fleet" / "pc1" / "20261103T101617Z_invite_obs.png"
PARTY = Path(r"C:\FSM_Research\LOBBY_OBSERVABILITY\PC02\D_20261018T163857.888209Z.png")
SHOT = ROOT / "invite_reference" / "screenshots" / "06_invite_received_pc01.png"
CHECK = (1253, 79, 1263, 87)
DECLINE = (1110, 78, 1120, 88)


def _png(path: Path):
    with Image.open(path) as image:
        return image.convert("RGB")


def _permit(now: float = 100.0) -> AcceptPermit:
    return AcceptPermit("op-1", FOLLOWER, now, now + AGENT_WINDOW)


def test_real_cards_place_the_check_and_avoid_the_decline():
    standard = locate_accept_button(_png(CARD))
    partial = locate_accept_button(_png(PARTIAL))
    assert standard["point"] == [1258, 83]
    assert CHECK[0] <= standard["point"][0] <= CHECK[2]
    assert CHECK[1] <= standard["point"][1] <= CHECK[3]
    assert not (DECLINE[0] <= standard["point"][0] <= DECLINE[2])
    assert standard["reason"] == "check_mark"
    assert partial["reason"] == "unrecognized_green_panel"
    assert invite_layout(_png(CARD)) == "compact"
    assert invite_layout(_png(GONE)) == "absent"


def test_other_screens_have_no_accept_button():
    party = _png(PARTY)
    assert party_block_visible(party) is True
    assert locate_accept_button(party)["reason"] != "check_mark"
    assert locate_accept_button(_png(GONE))["reason"] != "check_mark"
    assert locate_accept_button(_png(SHOT))["reason"] == "uncalibrated_resolution"
    assert locate_accept_button(Image.new("RGB", (1280, 720)))["reason"] != "check_mark"
    toast = ROOT / "invite_reference" / "screenshots" / "05_invite_sent_confirmation.png"
    assert locate_accept_button(_png(toast))["reason"] != "check_mark"


def test_dry_run_is_the_default_and_does_not_click():
    assert current_mode() == "DRY_RUN"
    assert AGENT_WINDOW == WINDOW_SEC == 20.0
    frame = _png(CARD)
    clicks = []
    decision = AcceptDesk().run(
        _permit(), [frame, frame], clicks.append, now=110.0, mode="DRY_RUN",
        local_steam_id64=FOLLOWER, party_step="", window_reason="",
    )
    assert decision["step"] == ACCEPT_READY
    assert decision["click"] is False
    assert decision["sender_verified"] is False
    assert decision["point"] == [1258, 83]
    assert clicks == []


def test_active_clicks_the_measured_check_once(monkeypatch):
    monkeypatch.setenv("RIP_INVITE_ACCEPT", "ACTIVE")
    assert current_mode() == "ACTIVE"
    frame = _png(CARD)
    clicks = []
    desk = AcceptDesk()
    permit = _permit()
    first = desk.run(
        permit, [frame, frame], clicks.append, now=110.0, mode="ACTIVE",
        local_steam_id64=FOLLOWER, party_step="", window_reason="",
    )
    second = desk.run(
        permit, [frame, frame], clicks.append, now=111.0, mode="ACTIVE",
        local_steam_id64=FOLLOWER, party_step="", window_reason="",
    )
    assert first["step"] == ACCEPT_CLICKED and clicks == [(1258, 83)]
    assert second["step"] == ACCEPT_ALREADY and clicks == [(1258, 83)]
    dry = AcceptDesk().run(
        permit, [frame, frame], clicks.append, now=110.0, mode="1",
        local_steam_id64=FOLLOWER, party_step="", window_reason="",
    )
    assert dry["step"] == ACCEPT_BLOCKED and dry["reason"] == "mode_disabled"


def test_gates_block_without_a_click():
    frame = _png(CARD)
    gone = _png(GONE)
    partial = _png(PARTIAL)
    clicks = []

    def run(**kwargs):
        base = dict(
            permit=_permit(), frames=[frame, frame], now=110.0, mode="ACTIVE",
            local_steam_id64=FOLLOWER, party_step="", window_reason="", clicked=False,
        )
        base.update(kwargs)
        return evaluate_accept(**base)

    assert run(permit=None)["reason"] == "no_operation"
    assert run(permit=AcceptPermit("op-1", FOLLOWER, 100.0, 120.0, cancelled=True))["step"] == "ACCEPT_CANCELLED"
    assert run(now=130.0)["step"] == ACCEPT_EXPIRED
    assert run(local_steam_id64=LEADER)["reason"] == "recipient_mismatch"
    assert run(party_step="LOBBY_2_OF_2_VISIBLE")["reason"] == "lobby_already_visible"
    held = run(window_reason="window_occluded")
    assert held["reason"] == "window_unavailable" and held["terminal"] is False
    assert run(frames=[frame])["terminal"] is False
    assert run(frames=[frame, gone])["terminal"] is False
    moved = run(frames=[frame, partial])
    assert moved["reason"] == "unrecognized_green_panel" and moved["terminal"] is False
    assert run(local_steam_id64=LEADER)["terminal"] is True
    assert run(clicked=True)["step"] == ACCEPT_ALREADY
    assert clicks == []


def _bind_pointer(service, *, cursor=None, window=""):
    moved = []
    clicks = []
    sleeps = []
    state = {"cursor": None}

    def move(point):
        moved.append((int(point[0]), int(point[1])))
        state["cursor"] = [int(point[0]), int(point[1])]

    def read():
        if callable(cursor):
            return cursor()
        if cursor is not None:
            return cursor
        return state["cursor"]

    def press():
        clicks.append("click")

    service._accept_move = move
    service._accept_cursor = read
    service._accept_click = press
    service._accept_sleep = sleeps.append
    service._accept_window_probe = window if callable(window) else (lambda: window)
    return moved, clicks, sleeps


def test_service_dry_run_uses_the_real_frame_and_does_not_press(monkeypatch):
    frame = _png(CARD)
    calls = []
    monkeypatch.setattr(
        "modules.ui_nav.actions.click_client",
        lambda *args, **kwargs: calls.append(args),
    )
    service = AgentService.__new__(AgentService)
    service.backend = type("Backend", (), {
        "_last_image": Image.new("RGB", (1280, 720)),
        "_grab": staticmethod(lambda: frame),
        "expected": FOLLOWER,
    })()
    service.wall = lambda: 110.0
    service.clock_offset = 0.0
    service._accept_desk = None
    service._invite_session_open = lambda: True
    moved, clicks, _sleeps = _bind_pointer(service)
    obs = Observation("pc1", 1, steam_id64=FOLLOWER)
    service._consider_accept({
        "operation_id": "op-1", "follower_steam_id64": FOLLOWER,
        "opened_at": 100.0, "expires_at": 120.0,
    }, obs)
    assert service._accept_unsent["step"] == ACCEPT_READY
    assert service._accept_unsent["mode"] == "DRY_RUN"
    assert service._accept_unsent["point"] == [1258, 83]
    assert service._accept_unsent["layout_before_hover"] == "compact"
    assert service._accept_unsent["layout_after_hover"] == "compact"
    assert service._accept_unsent["click_sent"] is False
    assert service._accept_unsent["lobby_confirmed"] is False
    assert moved == [(1258, 83), (1258, 83)]
    assert clicks == []
    assert calls == []


def test_service_active_presses_once_and_a_stopped_session_does_not(monkeypatch):
    frame = _png(CARD)
    calls = []
    monkeypatch.setenv("RIP_INVITE_ACCEPT", "ACTIVE")
    monkeypatch.setattr(
        "modules.ui_nav.actions.click_client",
        lambda *args, **kwargs: calls.append(args),
    )
    service = AgentService.__new__(AgentService)
    service.backend = type("Backend", (), {
        "_last_image": frame, "_grab": staticmethod(lambda: frame), "expected": FOLLOWER,
    })()
    service.wall = lambda: 110.0
    service.clock_offset = 0.0
    service._accept_desk = None
    service._invite_session_open = lambda: True
    moved, clicks, _sleeps = _bind_pointer(service)
    obs = Observation("pc1", 1, steam_id64=FOLLOWER)
    permit = {
        "operation_id": "op-1", "follower_steam_id64": FOLLOWER,
        "opened_at": 100.0, "expires_at": 120.0,
    }
    service._consider_accept(permit, obs)
    assert clicks == ["click"]
    assert moved == [(1258, 83), (1258, 83)]
    assert service._accept_unsent["step"] == ACCEPT_CLICKED
    assert service._accept_unsent["click_sent"] is True
    assert service._accept_unsent["lobby_confirmed"] is False
    service._consider_accept(permit, obs)
    assert clicks == ["click"]
    assert service._accept_unsent["step"] == ACCEPT_ALREADY
    assert service._accept_unsent["click_sent"] is False
    busy = Observation("pc1", 2, steam_id64=FOLLOWER, lobby_party=LobbyParty("LOBBY_2_OF_2_VISIBLE", "visible"))
    service._accept_desk = AcceptDesk()
    service._consider_accept(permit, busy)
    assert clicks == ["click"]
    assert service._accept_unsent["reason"] == "lobby_already_visible"
    service._invite_session_open = lambda: False
    service._consider_accept({**permit, "operation_id": "op-2"}, obs)
    assert service._accept_unsent["step"] == "ACCEPT_CANCELLED"
    assert clicks == ["click"]
    assert calls == []


def test_sent_invite_arms_only_the_recipient(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    AssignmentBook(store, clock=lambda: 20.0)
    _cache(store, "pc2", "leader-row", LEADER, LEADER_LOGIN)
    _cache(store, "pc1", "follower-row", FOLLOWER, FOLLOWER_LOGIN)
    coord = Coordinator(store, token=TOKEN, operator_token="o" * 32, clock=lambda: 50.0)
    try:
        thread, held = _start_invite(coord.invites, "op-1")
        code, body = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "leader", "computer": "PC-02",
            "observation": to_dict(Observation("pc2", 1)),
            "invite_result": {
                "operation_id": "op-1", "leader_login": LEADER_LOGIN,
                "follower_login": FOLLOWER_LOGIN, "invite_step": "INVITE_SENT", "invite_error": "",
            },
        })
        thread.join(2)
        assert code == 200
        assert held["body"]["invite_step"] == "INVITE_SENT"
        assert "invite_accept" not in body
        leader = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "leader", "computer": "PC-02",
            "observation": to_dict(Observation("pc2", 2)), "invite_accept": True,
        })
        assert "invite_accept" not in leader[1]
        follower = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "follower", "computer": "PC-01",
            "observation": to_dict(Observation("pc1", 1)), "invite_accept": True,
        })
        armed = follower[1]["invite_accept"]
        assert armed["operation_id"] == "op-1"
        assert armed["follower_steam_id64"] == FOLLOWER
        assert "friend_code" not in armed
        assert "leader_steam_id64" not in armed
        follower[1]  # the offer stays available until a result or the window ends
        reported = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "follower", "computer": "PC-01",
            "observation": to_dict(Observation("pc1", 2)),
            "invite_accept": True,
            "accept_result": {
                "operation_id": "op-1", "step": "ACCEPT_READY", "reason": "dry_run",
                "point": [1258, 83], "mode": "DRY_RUN",
            },
        })
        assert reported[1]["accept_accepted"] == "op-1"
        view = coord.status()["agents"]["pc1"]["invite_accept"]
        assert view["step"] == "ACCEPT_READY"
        assert view["sender_verified"] is False
        assert view["same_lobby_verified"] is False
        failed, failed_held = _start_invite(coord.invites, "op-2")
        coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "leader", "computer": "PC-02",
            "observation": to_dict(Observation("pc2", 3)),
            "invite_result": {
                "operation_id": "op-2", "leader_login": LEADER_LOGIN,
                "follower_login": FOLLOWER_LOGIN, "invite_step": "FAILED", "invite_error": "окно",
            },
        })
        failed.join(2)
        assert failed_held["body"]["invite_step"] == "FAILED"
        later = coord.handle_heartbeat({
            "token": TOKEN, "boot_id": "follower", "computer": "PC-01",
            "observation": to_dict(Observation("pc1", 3)), "invite_accept": True,
        })
        assert later[1].get("invite_accept", {}).get("operation_id") != "op-2"
    finally:
        store.close()


def _service(grab, *, now=110.0, journal=None):
    service = AgentService.__new__(AgentService)
    service.agent_id = "pc1"
    service.backend = type("Backend", (), {
        "_last_image": Image.new("RGB", (10, 10)),
        "_grab": staticmethod(grab),
        "expected": FOLLOWER,
    })()
    service.wall = lambda: now
    service.clock_offset = 0.0
    service._accept_desk = None
    service._accept_unsent = None
    service._accept_journal = journal
    service._invite_session_open = lambda: True
    _bind_pointer(service)
    return service


def test_temporary_frames_keep_the_same_window_until_the_card_is_ready(tmp_path):
    card = _png(CARD)
    blank = Image.new("RGB", (1280, 720))
    gone = _png(GONE)
    plan = [blank, gone, card, card, card, card]
    calls = []

    def grab():
        calls.append("grab")
        return plan.pop(0)

    service = _service(grab, journal=tmp_path / "invite_accept.jsonl")
    permit = {
        "operation_id": "op-1", "follower_steam_id64": FOLLOWER,
        "opened_at": 100.0, "expires_at": 120.0,
    }
    obs = Observation("pc1", 1, steam_id64=FOLLOWER)
    service._consider_accept(permit, obs)
    service.wall = lambda: 108.0
    service._consider_accept(permit, obs)
    assert service._accept_unsent is None
    assert permit["expires_at"] == 120.0
    service.wall = lambda: 112.0
    service._consider_accept(permit, obs)
    assert service._accept_unsent["step"] == ACCEPT_READY
    assert service._accept_unsent["reason"] == "dry_run"
    assert service._accept_unsent["point"] == [1258, 83]
    assert calls == ["grab"] * 6
    assert permit["expires_at"] == 120.0
    lines = (tmp_path / "invite_accept.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert "token" not in lines[-1]
    assert '"step": "ACCEPT_READY"' in lines[-1]
    assert '"attempt": 3' in lines[-1]
    assert '"layout_before_hover": "compact"' in lines[-1]
    assert '"click_sent": false' in lines[-1]
    assert '"lobby_confirmed": false' in lines[-1]


def test_missing_card_expires_without_extending_the_window():
    gone = _png(GONE)
    clicks = []
    desk = AcceptDesk()
    permit = _permit()
    for moment in (101.0, 110.0, 119.0):
        decision = desk.run(
            permit, [gone, gone], clicks.append, now=moment, mode="DRY_RUN",
            local_steam_id64=FOLLOWER, party_step="", window_reason="",
        )
        assert decision["terminal"] is False
        assert decision["reason"] == "card_absent"
    expired = desk.run(
        permit, [gone, gone], clicks.append, now=121.0, mode="ACTIVE",
        local_steam_id64=FOLLOWER, party_step="", window_reason="",
    )
    assert expired["step"] == ACCEPT_EXPIRED and expired["terminal"] is True
    assert permit.expires_at == 120.0
    assert clicks == []


def test_a_card_that_disappears_ends_the_operation_without_a_click():
    card = _png(CARD)
    gone = _png(GONE)
    clicks = []
    desk = AcceptDesk()
    permit = _permit()
    partial = desk.run(
        permit, [card, gone], clicks.append, now=105.0, mode="ACTIVE",
        local_steam_id64=FOLLOWER, party_step="", window_reason="",
    )
    assert partial["terminal"] is False
    gone_now = desk.run(
        permit, [gone, gone], clicks.append, now=108.0, mode="ACTIVE",
        local_steam_id64=FOLLOWER, party_step="", window_reason="",
    )
    assert gone_now["reason"] == "card_gone" and gone_now["terminal"] is True
    assert clicks == []


def test_cancel_and_lost_coordinator_finish_without_a_click(tmp_path):
    card = _png(CARD)
    clicks = []
    cancelled = evaluate_accept(
        AcceptPermit("op-1", FOLLOWER, 100.0, 120.0, cancelled=True), [card, card],
        now=110.0, mode="ACTIVE", local_steam_id64=FOLLOWER, party_step="",
        window_reason="", clicked=False,
    )
    assert cancelled["step"] == "ACCEPT_CANCELLED" and cancelled["terminal"] is True
    service = _service(lambda: card, journal=tmp_path / "invite_accept.jsonl")
    service._invite_session_open = lambda: False
    service._consider_accept({
        "operation_id": "op-9", "follower_steam_id64": FOLLOWER,
        "opened_at": 100.0, "expires_at": 120.0,
    }, Observation("pc1", 1, steam_id64=FOLLOWER))
    assert service._accept_unsent["step"] == "ACCEPT_CANCELLED"
    assert service._accept_unsent["reason"] == "session_stopped"
    text = (tmp_path / "invite_accept.jsonl").read_text(encoding="utf-8")
    assert "session_stopped" in text
    assert clicks == []


def test_temporary_report_does_not_stop_the_offer_and_the_journal_outlives_the_gui(tmp_path):
    from core.wingman_fleet.invite_accept import TEMPORARY_REASONS as COORDINATOR_REASONS
    from modules.fleet_agent.invite_accept import TEMPORARY_REASONS, append_accept_journal
    from types import SimpleNamespace

    assert TEMPORARY_REASONS == COORDINATOR_REASONS
    job = SimpleNamespace(
        agent_id="pc2", state="done", invite_step="INVITE_SENT",
        follower_agent_id="pc1", follower_steam_id64=FOLLOWER,
    )
    permits = AcceptPermits(clock=lambda: 50.0)
    permits.note_sent(SimpleNamespace(_jobs={"op-1": job}), "pc2", {
        "operation_id": "op-1", "invite_step": "INVITE_SENT",
    }, 50.0)
    first = permits.offer("pc1", 51.0)
    permits.complete("pc1", {
        "operation_id": "op-1", "step": "ACCEPT_BLOCKED", "reason": "card_absent",
        "terminal": False, "token": "secret-token",
    }, 52.0)
    second = permits.offer("pc1", 55.0)
    assert first["expires_at"] == second["expires_at"] == 70.0
    assert second["operation_id"] == "op-1"
    permits.complete("pc1", {
        "operation_id": "op-1", "step": "ACCEPT_READY", "reason": "dry_run",
        "point": [1258, 83], "mode": "DRY_RUN",
    }, 56.0)
    assert permits.offer("pc1", 57.0) is None
    assert permits.status("pc1", 70.0)["step"] == ""
    path = tmp_path / "invite_accept.jsonl"
    append_accept_journal(path, {
        "operation_id": "op-1", "agent_id": "pc1", "mode": "DRY_RUN",
        "step": "ACCEPT_READY", "reason": "dry_run", "point": [1258, 83],
        "attempt": 4, "elapsed_seconds": 6.2, "token": "secret-token",
        "follower_steam_id64": FOLLOWER,
    })
    stored = path.read_text(encoding="utf-8")
    assert "secret-token" not in stored
    assert FOLLOWER not in stored
    assert '"attempt": 4' in stored
    assert '"elapsed_seconds": 6.2' in stored


def test_panel_shows_the_check_mode_apart_from_the_lobby():
    ready = {"step": "ACCEPT_READY", "reason": "dry_run", "sender_verified": False, "same_lobby_verified": False}
    view = build_overview(_source(
        slots=[_slot(1, "pc2", STEAM, "Alpha"), _slot(2, "pc1", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=OTHER, invite_accept=ready, seen_ago=0.4)},
        pairs=[{"pair_id": "pair-1", "state": "lobby_accept", "reason": ""}],
    ))
    assert ACCEPT_READY_TEXT in view.lobby
    assert "Лобби собрано: 2/2" not in view.lobby
    assert "не подтверждает отправителя" in view.lobby_detail
    clicked = dict(ready, step="ACCEPT_CLICKED")
    shown = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(invite_accept=clicked, seen_ago=1)},
    ))
    assert ACCEPT_CLICKED_TEXT in shown.lobby
    stale = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(invite_accept=ready, seen_ago=30)},
    ))
    assert ACCEPT_READY_TEXT not in stale.lobby


def test_hover_follows_the_later_check_and_does_not_press_the_cross(monkeypatch):
    """The first compact point is only a hover. The click uses the later point."""
    from modules.fleet_agent import invite_accept as accept_mod

    monkeypatch.setenv("RIP_INVITE_ACCEPT", "ACTIVE")
    compact = _png(CARD)
    original = accept_mod.locate_accept_button
    original_layout = accept_mod.invite_layout
    state = {"moved": False}

    def locate(image):
        found = original(image)
        if found.get("reason") != "check_mark" or not state["moved"]:
            return found
        moved = dict(found)
        moved["point"] = [1087, 83]
        moved["decline"] = [1115, 83]
        return moved

    def layout(image):
        seen = original_layout(image)
        if state["moved"] and seen == "compact":
            return "expanded"
        return seen

    def move(point):
        moved_points.append((int(point[0]), int(point[1])))
        state["moved"] = True
        state["cursor"] = [int(point[0]), int(point[1])]

    monkeypatch.setattr(accept_mod, "locate_accept_button", locate)
    monkeypatch.setattr(accept_mod, "invite_layout", layout)
    service = _service(lambda: compact)
    moved_points, clicks, sleeps = _bind_pointer(service)
    service._accept_move = move
    service._accept_cursor = lambda: state.get("cursor")
    permit = {
        "operation_id": "op-1", "follower_steam_id64": FOLLOWER,
        "opened_at": 100.0, "expires_at": 120.0,
    }
    obs = Observation("pc1", 1, steam_id64=FOLLOWER)
    service._consider_accept(permit, obs)
    assert moved_points == [(1258, 83), (1087, 83)]
    assert clicks == ["click"]
    assert sleeps == [0.45, 0.20]
    report = service._accept_unsent
    assert report["point"] == [1087, 83]
    assert report["point_before_hover"] == [1258, 83]
    assert report["layout_before_hover"] == "compact"
    assert report["layout_after_hover"] == "expanded"
    assert report["cursor_position"] == [1087, 83]
    assert report["click_sent"] is True
    assert report["lobby_confirmed"] is False
    assert not (DECLINE[0] <= report["point"][0] <= DECLINE[2])
    service._consider_accept(permit, obs)
    assert clicks == ["click"]
    assert service._accept_unsent["step"] == ACCEPT_ALREADY


def test_unstable_geometry_wrong_cursor_focus_and_expiry_do_not_click(tmp_path):
    compact = _png(CARD)
    partial = _png(PARTIAL)
    gone = _png(GONE)
    permit = {
        "operation_id": "op-1", "follower_steam_id64": FOLLOWER,
        "opened_at": 100.0, "expires_at": 120.0,
    }
    obs = Observation("pc1", 1, steam_id64=FOLLOWER)

    shifted = [compact, compact, partial]
    moving = _service(lambda: shifted.pop(0), journal=tmp_path / "moved.jsonl")
    _moved, clicks, _sleeps = _bind_pointer(moving)
    moving._consider_accept(permit, obs)
    assert moving._accept_unsent is None
    assert clicks == []
    assert "unrecognized_green_panel" in (tmp_path / "moved.jsonl").read_text(encoding="utf-8")

    aimed = [compact, compact, compact, compact]
    missed = _service(lambda: aimed.pop(0), journal=tmp_path / "cursor.jsonl")
    _bind_pointer(missed, cursor=[1115, 83])
    missed._consider_accept(permit, obs)
    assert missed._accept_unsent is None
    assert "cursor_mismatch" in (tmp_path / "cursor.jsonl").read_text(encoding="utf-8")
    assert "[1115, 83]" in (tmp_path / "cursor.jsonl").read_text(encoding="utf-8")

    hidden = _service(lambda: compact, journal=tmp_path / "focus.jsonl")
    _bind_pointer(hidden, window="focus_lost")
    hidden._consider_accept(permit, obs)
    assert hidden._accept_unsent is None
    assert "focus_lost" in (tmp_path / "focus.jsonl").read_text(encoding="utf-8")

    sized = _service(lambda: compact, journal=tmp_path / "size.jsonl")
    _bind_pointer(sized, window="bad_client_size")
    sized._consider_accept(permit, obs)
    assert sized._accept_unsent is None
    assert "bad_client_size" in (tmp_path / "size.jsonl").read_text(encoding="utf-8")

    late = _service(lambda: compact, now=119.6, journal=tmp_path / "late.jsonl")
    _moves, late_clicks, _sleeps = _bind_pointer(late)

    def expire(seconds):
        late.wall = lambda: 121.0

    late._accept_sleep = expire
    late._consider_accept(permit, obs)
    assert late._accept_unsent["step"] == ACCEPT_EXPIRED
    assert late_clicks == []
    assert permit["expires_at"] == 120.0

    vanished = [compact, gone, gone]
    lost = _service(lambda: vanished.pop(0))
    _bind_pointer(lost)
    lost._consider_accept(permit, obs)
    assert lost._accept_unsent["reason"] == "card_gone"
    assert lost._accept_unsent["click_sent"] is False

    odd = _service(lambda: _png(SHOT))
    _bind_pointer(odd)
    odd._consider_accept(permit, obs)
    assert odd._accept_unsent is None


def test_pointer_helpers_leave_the_global_click_unchanged():
    import inspect

    from modules.ui_nav.actions import click_at_cursor, click_client, hover_client

    click = inspect.getsource(click_client)
    hover = inspect.getsource(hover_client)
    parked = inspect.getsource(click_at_cursor)
    press = inspect.getsource(AgentService._accept_press)
    move = inspect.getsource(AgentService._accept_move_pointer)
    assert "SetCursorPos" in click and "mouse_event" in click and "focus_window" in click
    assert "SetCursorPos" in hover and "mouse_event" not in hover
    assert "SetCursorPos" not in parked and "mouse_event" in parked
    assert "1280" in parked
    assert "click_at_cursor" in press and "click_client" not in press
    assert "hover_client" in move and "click_client" not in move
    decision = follow_accept_panel(
        _permit(), grab=lambda: _png(CARD), move=lambda point: None, read_cursor=lambda: [1258, 83],
        click_here=lambda: (_ for _ in ()).throw(AssertionError("dry run clicked")),
        sleep=lambda _seconds: None, clock=lambda: 110.0, mode="DRY_RUN",
        local_steam_id64=FOLLOWER, party_step="", window_reason="", clicked=False,
    )
    assert decision["step"] == ACCEPT_READY
    assert decision["click_sent"] is False
    assert decision["point"] == [1258, 83]


def test_existing_invite_and_party_modules_are_not_the_accept_path():
    invite = (ROOT / "modules" / "fleet_agent" / "lobby_invite.py").read_text(encoding="utf-8")
    party = (ROOT / "modules" / "fleet_agent" / "lobby_party.py").read_text(encoding="utf-8")
    incoming = (ROOT / "modules" / "fleet_agent" / "incoming_invite.py").read_text(encoding="utf-8")
    accept = (ROOT / "modules" / "fleet_agent" / "invite_accept.py").read_text(encoding="utf-8")
    assert INVITE_CLICK == (615, 440)
    assert "locate_accept_button" not in invite
    assert "ACCEPT_CLICKED" not in party
    assert "ACCEPT_CLICKED" not in incoming
    assert "click_client" not in accept
    assert "press_escape" not in accept
    assert "mouse_event" not in accept
