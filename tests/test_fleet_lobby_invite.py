"""Coordinate invite send. Win32, Steam, and CS2 stay mocked. Reference PNGs only."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.lobby_invite import InviteMailbox
from core.wingman_fleet.models import Observation, to_dict
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.cs2_friend_code import encode_cs2_friend_code
from modules.fleet_agent.journal import CommandJournal
from modules.fleet_agent.lobby_invite import (
    FAILED,
    INVITE_CLICK,
    INVITE_SENT,
    INVITE_UNCONFIRMED,
    ROW_ANCHOR,
    FRIENDS_SIDEBAR_CLOSED,
    FRIENDS_SIDEBAR_OPEN,
    SEARCH_CLICK,
    SIDEBAR_CLICK,
    InviteDesk,
    friends_sidebar_state,
    card_at_anchor,
    friends_sidebar_open,
    invite_toast_visible,
    search_dialog_open,
    search_field_empty,
    send_lobby_invite,
    single_search_result,
)
from modules.fleet_agent.service import AgentService
from modules.fleet_agent.transport import InProcessTransport
from panel.rip.accounts import AccountListLine, choose_invite_partner
from panel.rip.computers_page import ComputersPage
from tests.test_fleet_acceptance import _Quiet

TOKEN = "t" * 32
LEADER = "76561198000000011"
FOLLOWER = "76561197960287930"
LEADER_LOGIN = "leader"
FOLLOWER_LOGIN = "follower"
ROOT = Path(__file__).resolve().parents[1] / "invite_reference" / "screenshots"
GO = (1125, 691)
ACCEPT = (1258, 83)


def _png(name: str) -> Image.Image:
    return Image.open(ROOT / name).convert("RGB")


def _closed_sidebar() -> Image.Image:
    """Lobby from screenshot 01 with the closed right edge taken from screenshot 02."""
    frame = _png("01_friends_sidebar.png").copy()
    closed = _png("02_find_by_friend_code_empty.png")
    frame.paste(closed.crop((1000, 0, 1280, 48)), (1000, 0))
    frame.paste(closed.crop((1200, 70, 1270, 160)), (1200, 70))
    return frame


def _measured_card() -> Image.Image:
    """1280×720 client with the lower card glyph. The live click is the upper button."""
    from PIL import ImageDraw

    image = Image.new("RGB", (1280, 720), (92, 88, 82))
    draw = ImageDraw.Draw(image)
    draw.rectangle((561, 320, 816, 511), fill=(46, 48, 50))
    draw.rectangle((599, 476, 618, 495), fill=(236, 236, 236))
    return image


def _shift_card(image: Image.Image) -> Image.Image:
    copy = image.copy()
    crop = copy.crop((500, 270, 820, 500))
    copy.paste(copy.crop((500, 500, 820, 560)).resize((320, 230)), (500, 270))
    copy.paste(crop, (500, 390))
    return copy


def _run(frames: list[Image.Image], *, code: str | None = None, steam: str = FOLLOWER,
         leader_ok: bool = True, size=(1280, 720), size_of=None, alive=None, focused=None,
         maps_ready=True, prepare=None, menu_ok=None, die_after: int | None = None,
         order: list | None = None):
    holder = {"image": frames[0], "rest": list(frames[1:])}
    clicks = []
    pasted = []
    selected = []
    prepared = []

    def capture(_hwnd):
        return holder["image"]

    def click(_hwnd, x, y):
        if order is not None:
            order.append(("click", (x, y)))
        clicks.append((x, y))
        if holder["rest"]:
            holder["image"] = holder["rest"].pop(0)

    def pause(seconds):
        if order is not None:
            order.append(("sleep", seconds))

    def mouse_down():
        clicks.append((1260, 22))

    def mouse_up():
        if holder["rest"]:
            holder["image"] = holder["rest"].pop(0)

    def paste(_hwnd, text):
        pasted.append(text)

    def read_cursor(_hwnd):
        return clicks[-1]

    def ready(_image):
        return maps_ready

    def do_prepare():
        prepared.append("prep")
        if prepare is not None:
            return prepare()
        return {"step": "WINGMAN_MAP_READY", "error": "панель не подтверждена"}

    result = send_lobby_invite(
        friend_code=encode_cs2_friend_code(steam) if code is None else code,
        follower_steam_id64=steam,
        leader_ok=leader_ok,
        process_alive=alive or (lambda: die_after is None or len(clicks) < die_after),
        find_hwnd=lambda: 7,
        client_size=lambda _hwnd: size_of() if size_of is not None else size,
        activate=lambda _hwnd: None,
        focused=focused or (lambda _hwnd: True),
        capture=capture,
        click=click,
        move=lambda _hwnd, _x, _y: None,
        mouse_down=mouse_down,
        mouse_up=mouse_up,
        select_all=lambda _hwnd: selected.append("all"),
        paste=paste,
        prepare=do_prepare,
        maps_ready=ready,
        menu_ok=menu_ok,
        sleep=pause,
        attempts=4,
        read_cursor=read_cursor,
    )
    return result, clicks, pasted, selected, prepared


def test_reference_frames_match_the_invite_stages():
    sidebar, empty, found, legacy, sent = (
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _png("04_player_popup_invite.png"),
        _png("05_invite_sent_confirmation.png"),
    )
    assert friends_sidebar_open(sidebar) is True
    assert friends_sidebar_state(sidebar) == FRIENDS_SIDEBAR_OPEN
    assert friends_sidebar_open(empty) is False
    assert friends_sidebar_state(empty) == FRIENDS_SIDEBAR_CLOSED
    assert friends_sidebar_state(found) == FRIENDS_SIDEBAR_CLOSED
    assert friends_sidebar_state(legacy) == FRIENDS_SIDEBAR_CLOSED
    assert friends_sidebar_state(sent) == FRIENDS_SIDEBAR_CLOSED
    assert SIDEBAR_CLICK == (1260, 22)
    assert ROW_ANCHOR == (535, 366)
    assert INVITE_CLICK == (615, 440)
    assert empty.getpixel(SIDEBAR_CLICK)[0] > empty.getpixel((1090, 22))[0]
    assert search_dialog_open(empty) and search_dialog_open(found) and search_dialog_open(legacy)
    assert search_dialog_open(sidebar) is False
    assert search_field_empty(empty) is True
    assert search_field_empty(found) is False
    assert single_search_result(found) is True
    assert single_search_result(sent) is True
    assert single_search_result(empty) is False
    assert single_search_result(legacy) is False
    assert legacy.getpixel((615, 440))[0] > legacy.getpixel((609, 486))[0] + 80
    assert card_at_anchor(legacy) is False
    measured = _measured_card()
    assert measured.size == (1280, 720)
    assert card_at_anchor(measured) is True
    assert card_at_anchor(measured.resize((1281, 721))) is False
    blank = measured.copy()
    blank.paste(blank.getpixel((570, 400)), (594, 470, 624, 502))
    assert card_at_anchor(blank) is False
    assert card_at_anchor(found) is False
    assert invite_toast_visible(sent) is True
    assert invite_toast_visible(legacy) is False
    assert invite_toast_visible(found) is False
    assert card_at_anchor(_shift_card(measured)) is False


def test_happy_path_clicks_the_anchor_once_and_confirms_from_the_toast():
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
        _png("05_invite_sent_confirmation.png"),
    ]
    result, clicks, pasted, selected, prepared = _run(frames)
    code = encode_cs2_friend_code(FOLLOWER)
    assert result["invite_step"] == INVITE_SENT
    assert result["invite_error"] == ""
    assert result["invite_clicked"] is True
    assert "lobby_step" not in result
    assert result["invite_step"] != "LOBBY_READY"
    assert clicks == [SEARCH_CLICK, (566, 350), ROW_ANCHOR, INVITE_CLICK]
    assert clicks.count(INVITE_CLICK) == 1
    assert clicks[-1] == (615, 440)
    assert (609, 486) not in clicks
    assert result["cursor_client_position"] == (615, 440)
    assert result["cursor_match"] is True
    assert SIDEBAR_CLICK not in clicks
    assert (1090, 22) not in clicks
    assert GO not in clicks
    assert ACCEPT not in clicks
    assert pasted == [code]
    assert selected == ["all"]
    assert prepared == []
    assert code not in json.dumps({key: value for key, value in result.items() if key != "clicks"})


def test_closed_sidebar_is_opened_once():
    closed = _closed_sidebar()
    assert friends_sidebar_state(closed) == FRIENDS_SIDEBAR_CLOSED
    assert search_dialog_open(closed) is False
    frames = [
        closed,
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
        _png("05_invite_sent_confirmation.png"),
    ]
    result, clicks, _pasted, _selected, _prepared = _run(frames)
    assert result["invite_step"] == INVITE_SENT
    assert clicks[0] == SIDEBAR_CLICK == (1260, 22)
    assert clicks[1] == SEARCH_CLICK
    assert clicks.count(SIDEBAR_CLICK) == 1
    assert (1090, 22) not in clicks
    assert clicks.count(INVITE_CLICK) == 1


def test_closed_sidebar_stops_when_the_panel_stays_closed():
    result, clicks, pasted, _selected, _prepared = _run([_closed_sidebar()])
    assert result["invite_step"] == FAILED
    assert result["invite_error"] == "Окно поиска по коду друга не открылось."
    assert result["invite_clicked"] is False
    assert clicks == [SIDEBAR_CLICK, SEARCH_CLICK]
    assert pasted == []
    assert INVITE_CLICK not in clicks
    assert (1090, 22) not in clicks


def test_false_closed_reading_still_invites_the_single_result():
    closed = _closed_sidebar()
    frames = [
        closed,
        closed,
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
        _png("05_invite_sent_confirmation.png"),
    ]
    result, clicks, pasted, _selected, _prepared = _run(frames)
    code = encode_cs2_friend_code(FOLLOWER)
    assert result["invite_step"] == INVITE_SENT
    assert result["invite_clicked"] is True
    assert clicks[0] == SIDEBAR_CLICK
    assert clicks.count(SIDEBAR_CLICK) == 1
    assert clicks[1] == SEARCH_CLICK
    assert clicks.count(INVITE_CLICK) == 1
    assert pasted == [code]
    assert GO not in clicks


def test_unrecognized_card_is_clicked_once_and_stays_unconfirmed():
    legacy = _png("04_player_popup_invite.png")
    assert card_at_anchor(legacy) is False
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        legacy,
        legacy,
    ]
    order = []
    result, clicks, _pasted, _selected, _prepared = _run(frames, order=order)
    row = order.index(("click", ROW_ANCHOR))
    assert order[row + 1] == ("sleep", 1.0)
    assert order[row + 2] == ("click", INVITE_CLICK)
    assert result["invite_step"] == INVITE_UNCONFIRMED
    assert result["invite_clicked"] is True
    assert clicks.count(INVITE_CLICK) == 1
    assert clicks[-1] == (615, 440)
    assert (609, 486) not in clicks
    assert result["invite_step"] != "LOBBY_READY"


def test_false_card_reading_still_sends_when_the_toast_appears():
    legacy = _png("04_player_popup_invite.png")
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        legacy,
        _png("05_invite_sent_confirmation.png"),
    ]
    result, clicks, _pasted, _selected, _prepared = _run(frames)
    assert card_at_anchor(legacy) is False
    assert result["invite_step"] == INVITE_SENT
    assert result["invite_clicked"] is True
    assert clicks.count(INVITE_CLICK) == 1
    assert clicks[-1] == (615, 440)


def test_window_lost_after_the_row_does_not_click_invite():
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
    ]
    order = []
    result, clicks, _pasted, _selected, _prepared = _run(
        frames,
        order=order,
        size_of=lambda: (1281, 721) if ("click", ROW_ANCHOR) in order else (1280, 720),
    )
    assert result["invite_step"] == FAILED
    assert "1280×720" in result["invite_error"]
    assert result["invite_clicked"] is False
    assert ROW_ANCHOR in clicks
    assert INVITE_CLICK not in clicks
    assert order[order.index(("click", ROW_ANCHOR)) + 1] == ("sleep", 1.0)

    focused_order = []

    def focused(_hwnd):
        return ("click", ROW_ANCHOR) not in focused_order

    lost, lost_clicks, _pasted, _selected, _prepared = _run(
        frames, order=focused_order, focused=focused,
    )
    assert lost["invite_step"] == FAILED
    assert "фокусе" in lost["invite_error"]
    assert lost["invite_clicked"] is False
    assert INVITE_CLICK not in lost_clicks


def test_missing_toast_is_unconfirmed_and_not_repeated():
    card = _measured_card()
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        card,
        card,
    ]
    result, clicks, _pasted, _selected, _prepared = _run(frames)
    assert result["invite_step"] == INVITE_UNCONFIRMED
    assert result["invite_clicked"] is True
    assert clicks.count(INVITE_CLICK) == 1
    assert result["invite_step"] != "LOBBY_READY"
    desk = InviteDesk()
    calls = []

    def runner(bundle):
        calls.append(bundle["operation_id"])
        return result

    desk.accept({
        "operation_id": "once", "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
        "follower_steam_id64": FOLLOWER,
    }, runner)
    for _ in range(30):
        if desk.unsent():
            break
        threading.Event().wait(0.01)
    desk.accept({
        "operation_id": "again", "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
        "follower_steam_id64": FOLLOWER,
    }, runner)
    for _ in range(30):
        if calls == ["once", "again"] and desk.unsent() and desk.unsent().get("operation_id") == "again":
            break
        threading.Event().wait(0.01)
    assert calls == ["once", "again"]
    assert desk.unsent()["operation_id"] == "again"
    assert desk.unsent()["invite_step"] == INVITE_UNCONFIRMED
    assert desk._done["once"]["invite_step"] == INVITE_UNCONFIRMED


def test_existing_result_is_not_accepted_as_the_search():
    result, clicks, pasted, _selected, _prepared = _run([_png("03_player_found.png")])
    assert result["invite_step"] == FAILED
    assert pasted == []
    assert clicks == []
    assert ROW_ANCHOR not in clicks


def test_wrong_code_wrong_leader_and_wrong_size_do_not_click():
    menu = [_png("01_friends_sidebar.png")]
    bad_code, clicks, pasted, _selected, _prepared = _run(menu, code="ZZZZZ-ZZZZ")
    assert bad_code["invite_step"] == FAILED
    assert clicks == [] and pasted == []
    bad_leader, clicks, _pasted, _selected, _prepared = _run(menu, leader_ok=False)
    assert "лидера" in bad_leader["invite_error"]
    assert clicks == []
    bad_size, clicks, _pasted, _selected, prepared = _run(menu, size=(1281, 721))
    assert "1280×720" in bad_size["invite_error"]
    assert clicks == [] and prepared == []
    incoming = [_png("06_invite_received_pc01.png")]
    refused, clicks, _pasted, _selected, _prepared = _run(incoming)
    assert refused["invite_step"] == FAILED
    assert clicks == []
    assert ACCEPT not in clicks

    def never(_hwnd):
        raise AssertionError("focus")

    unfocused, clicks, _pasted, _selected, _prepared = _run(menu, focused=never)
    assert "фокусе" in unfocused["invite_error"]
    assert clicks == []


def test_unknown_screen_does_not_call_prepare_or_click():
    black = Image.new("RGB", (1280, 720), (0, 0, 0))
    result, clicks, _pasted, _selected, prepared = _run([black], maps_ready=False)
    assert result["invite_step"] == FAILED
    assert "не разобран" in result["invite_error"]
    assert clicks == []
    assert prepared == []


def test_unprepared_map_uses_the_existing_scenario_and_does_not_report_lobby_ready():
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
        _png("05_invite_sent_confirmation.png"),
    ]

    def prepare():
        return {"step": "LOBBY_READY", "error": "", "ready": True}

    result, clicks, _pasted, _selected, prepared = _run(frames, maps_ready=False, prepare=prepare)
    assert prepared == ["prep"]
    assert result["invite_step"] == INVITE_SENT
    assert "LOBBY_READY" not in result.values()
    assert GO not in clicks


def test_lost_process_stops_before_another_click():
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
    ]
    result, clicks, pasted, _selected, _prepared = _run(frames, die_after=2)
    assert result["invite_step"] == FAILED
    assert "Процесс CS2" in result["invite_error"]
    assert pasted == [encode_cs2_friend_code(FOLLOWER)]
    assert INVITE_CLICK not in clicks
    assert ROW_ANCHOR not in clicks
    assert result["invite_clicked"] is False


def test_failed_prepare_stops_before_the_search():
    def prepare():
        return {"step": "STOPPED", "error": "Экран CS2 не разобран."}

    result, clicks, _pasted, _selected, prepared = _run(
        [_png("01_friends_sidebar.png")], maps_ready=False, prepare=prepare,
    )
    assert prepared == ["prep"]
    assert result["invite_step"] == FAILED
    assert clicks == []


def test_coordinator_sends_the_catalog_code_once(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    AssignmentBook(store, clock=lambda: 20.0)
    _cache(store, "pc2", "leader-row", LEADER, LEADER_LOGIN)
    _cache(store, "pc1", "follower-row", FOLLOWER, FOLLOWER_LOGIN)
    coord = Coordinator(store, token=TOKEN, operator_token="o" * 32, clock=lambda: 20.0)
    book = AssignmentBook(store, clock=lambda: 20.0)
    coord.assignments = book
    book.register_agent("pc2", "agent-secret")
    agent = AgentService(
        "pc2", _Quiet(), InProcessTransport(coord), CommandJournal(tmp_path / "journal.db"),
        token=TOKEN, build_version="b", resource_manifest="m", inline=True,
        agent_token="agent-secret", registration_generation=1,
    )
    seen = []

    def runner(bundle):
        seen.append(dict(bundle))
        return {
            "invite_step": INVITE_SENT, "invite_error": "", "invite_clicked": True,
        }

    agent._invite_runner = runner
    agent._start_steam_client = lambda: seen.append("steam")
    agent._start_cs2_client = lambda: seen.append("cs2")
    code = encode_cs2_friend_code(FOLLOWER)
    try:
        assert agent.tick() is True
        held = {}

        def wait() -> None:
            held["body"] = coord.invites.request({
                "operation_id": "invite-1", "agent_id": "pc2", "leader_login": LEADER_LOGIN,
                "follower_agent_id": "pc1", "follower_login": FOLLOWER_LOGIN,
                "friend_code": "ZZZZZ-ZZZZ",
            }, reachable=True, wait_sec=2)

        thread = threading.Thread(target=wait)
        thread.start()
        thread.join(0.05)
        assert coord.invites.offer("pc1") is None
        assert agent.tick() is True
        for _ in range(40):
            if seen:
                break
            thread.join(0.02)
        assert seen[0]["friend_code"] == code
        assert seen[0]["leader_steam_id64"] == LEADER
        assert seen[0]["follower_steam_id64"] == FOLLOWER
        assert "steam" not in seen and "cs2" not in seen
        for _ in range(40):
            if agent._invite_desk_unsent():
                break
            thread.join(0.02)
        assert agent.tick() is True
        thread.join(2)
        body = held["body"]
        assert body["ok"] is True
        assert body["invite_step"] == INVITE_SENT
        assert body["invite_step"] != "LOBBY_READY"
        dumped = json.dumps(body)
        assert code not in dumped
        assert FOLLOWER not in dumped
        assert LEADER not in dumped
        second = coord.invites.request({
            "operation_id": "invite-2", "agent_id": "pc2", "leader_login": LEADER_LOGIN,
            "follower_agent_id": "pc1", "follower_login": FOLLOWER_LOGIN,
        }, reachable=True, wait_sec=0.05)
        assert second["operation_id"] == "invite-2"
        assert second["invite_step"] == FAILED
        assert second["invite_error"] != "Повторное приглашение отменено."
        assert body["invite_step"] == INVITE_SENT
        assert coord.invites.offer("pc2") is None
    finally:
        store.close()


def test_unconfirmed_leader_is_not_offered(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    AssignmentBook(store, clock=lambda: 20.0)
    _cache(store, "pc2", "leader-row", LEADER, LEADER_LOGIN, binding="unbound")
    _cache(store, "pc1", "follower-row", FOLLOWER, FOLLOWER_LOGIN)
    coord = Coordinator(store, token=TOKEN, operator_token="o" * 32, clock=lambda: 20.0)
    try:
        body = coord.invites.request({
            "operation_id": "invite-1", "agent_id": "pc2", "leader_login": LEADER_LOGIN,
            "follower_agent_id": "pc1", "follower_login": FOLLOWER_LOGIN,
        }, reachable=True, wait_sec=0.1)
        assert body["invite_step"] == FAILED
        assert "лидера" in body["invite_error"]
        assert coord.invites.offer("pc2") is None
        assert "friend_code" not in body
    finally:
        store.close()


def test_agent_stops_when_the_signed_in_leader_does_not_match():
    agent = AgentService.__new__(AgentService)
    agent.offline = False
    agent.cancel = SimpleNamespace(is_set=lambda: False)
    agent.launch_identity = SimpleNamespace(
        probe=lambda **_kwargs: SimpleNamespace(
            identity=SimpleNamespace(value="unconfirmed"), steam_id64="", account_name="",
        )
    )
    agent._gsi_steam = lambda: ("", False)
    from unittest.mock import patch
    with patch("modules.fleet_agent.lobby_invite.send_lobby_invite", side_effect=AssertionError("no clicks")):
        result = agent._send_saved_invite({
            "leader_login": LEADER_LOGIN, "leader_steam_id64": LEADER,
            "follower_login": FOLLOWER_LOGIN, "follower_steam_id64": FOLLOWER,
            "friend_code": encode_cs2_friend_code(FOLLOWER),
        })
    assert result["invite_step"] == FAILED
    assert result["invite_clicked"] is False


def _invite_payload(operation_id: str) -> dict:
    return {
        "operation_id": operation_id, "agent_id": "pc2", "leader_login": LEADER_LOGIN,
        "follower_agent_id": "pc1", "follower_login": FOLLOWER_LOGIN,
    }


def _start_invite(box: InviteMailbox, operation_id: str) -> tuple[threading.Thread, dict]:
    held: dict = {}

    def wait() -> None:
        held["body"] = box.request(_invite_payload(operation_id), reachable=True, wait_sec=2)

    thread = threading.Thread(target=wait)
    thread.start()
    offer = None
    for _ in range(50):
        offer = box.offer("pc2")
        if offer and offer.get("operation_id") == operation_id:
            break
        thread.join(0.02)
    held["offer"] = offer
    return thread, held


def test_each_finished_result_allows_a_new_manual_invite(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    AssignmentBook(store, clock=lambda: 20.0)
    _cache(store, "pc2", "leader-row", LEADER, LEADER_LOGIN)
    _cache(store, "pc1", "follower-row", FOLLOWER, FOLLOWER_LOGIN)
    box = InviteMailbox(store, wait_sec=2)
    try:
        for index, step in enumerate((FAILED, INVITE_UNCONFIRMED, INVITE_SENT)):
            first = f"old-{index}"
            second = f"new-{index}"
            thread, held = _start_invite(box, first)
            assert held["offer"]["operation_id"] == first
            box.complete("pc2", {
                "operation_id": first, "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
                "invite_step": step, "invite_error": "" if step == INVITE_SENT else "нет",
            })
            thread.join(2)
            assert held["body"]["operation_id"] == first
            assert held["body"]["invite_step"] == step
            again, fresh = _start_invite(box, second)
            assert fresh["offer"]["operation_id"] == second
            follow = INVITE_UNCONFIRMED if step == INVITE_SENT else INVITE_SENT
            box.complete("pc2", {
                "operation_id": second, "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
                "invite_step": follow, "invite_error": "" if follow == INVITE_SENT else "позже",
            })
            again.join(2)
            assert fresh["body"]["operation_id"] == second
            assert fresh["body"]["invite_step"] == follow
            box.complete("pc2", {
                "operation_id": first, "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
                "invite_step": FAILED, "invite_error": "старый результат",
            })
            replay_old = box.request(_invite_payload(first), reachable=True, wait_sec=0.05)
            replay_new = box.request(_invite_payload(second), reachable=True, wait_sec=0.05)
            assert replay_old["operation_id"] == first and replay_old["invite_step"] == step
            assert replay_new["operation_id"] == second and replay_new["invite_step"] == follow
            assert first in box._jobs and second in box._jobs
    finally:
        store.close()


def test_overlapping_invite_requests_start_only_one(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    AssignmentBook(store, clock=lambda: 20.0)
    _cache(store, "pc2", "leader-row", LEADER, LEADER_LOGIN)
    _cache(store, "pc1", "follower-row", FOLLOWER, FOLLOWER_LOGIN)
    box = InviteMailbox(store, wait_sec=2)
    try:
        thread, held = _start_invite(box, "one")
        assert held["offer"]["operation_id"] == "one"
        second = box.request(_invite_payload("two"), reachable=True, wait_sec=0.05)
        assert second["operation_id"] == "two"
        assert second["invite_step"] == FAILED
        assert second["invite_error"] == "На этом компьютере уже отправляется приглашение."
        assert box.offer("pc2")["operation_id"] == "one"
        box.complete("pc2", {
            "operation_id": "one", "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
            "invite_step": INVITE_SENT, "invite_error": "",
        })
        thread.join(2)
        follow, fresh = _start_invite(box, "three")
        assert fresh["offer"]["operation_id"] == "three"
        box.complete("pc2", {
            "operation_id": "three", "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
            "invite_step": FAILED, "invite_error": "окно",
        })
        follow.join(2)
        assert held["body"]["invite_step"] == INVITE_SENT
        assert fresh["body"]["invite_step"] == FAILED
    finally:
        store.close()


def test_agent_desk_rejects_only_the_attempt_already_running():
    started = threading.Event()
    release = threading.Event()
    calls = []

    def runner(bundle):
        calls.append(bundle["operation_id"])
        started.set()
        assert release.wait(2)
        return {"invite_step": INVITE_SENT, "invite_error": "", "invite_clicked": True}

    desk = InviteDesk()
    bundle = {
        "leader_login": LEADER_LOGIN, "follower_login": FOLLOWER_LOGIN,
        "follower_steam_id64": FOLLOWER,
    }
    desk.accept({**bundle, "operation_id": "once"}, runner)
    assert started.wait(1)
    desk.accept({**bundle, "operation_id": "busy"}, runner)
    pending = None
    for _ in range(30):
        pending = desk.unsent()
        if pending and pending.get("operation_id") == "busy":
            break
        threading.Event().wait(0.01)
    assert pending["invite_step"] == FAILED
    assert pending["invite_error"] == "На этом компьютере уже отправляется приглашение."
    assert calls == ["once"]
    release.set()
    for _ in range(30):
        if desk._running == "" and desk._done.get("once", {}).get("invite_step") == INVITE_SENT:
            break
        threading.Event().wait(0.01)
    desk.accept({**bundle, "operation_id": "again"}, runner)
    for _ in range(30):
        if calls == ["once", "again"]:
            break
        threading.Event().wait(0.01)
    assert calls == ["once", "again"]
    assert desk._done["once"]["invite_step"] == INVITE_SENT


def test_panel_shows_the_latest_invite_attempt_only():
    page = ComputersPage.__new__(ComputersPage)
    page._invite_overlay = {}
    page._invite_ops = {"pc2:leader": "new"}
    page._invite_latest = {"pc2:leader": "new"}
    page._inviting = "pc2:leader"
    page._built = False
    page.directory = None
    page.show_invite_result("pc2", {
        "leader_login": "leader", "operation_id": "old",
        "invite_step": FAILED, "invite_error": "старая попытка",
    })
    assert page._invite_overlay == {}
    assert page._inviting == "pc2:leader"
    page.show_invite_result("pc2", {
        "leader_login": "leader", "operation_id": "new",
        "invite_step": INVITE_SENT, "invite_error": "",
    })
    assert page._invite_overlay["pc2:leader"][0] == "Приглашение отправлено"
    assert page._inviting == ""
    page._invite_latest["pc2:leader"] = "newer"
    page._inviting = "pc2:leader"
    page.show_invite_result("pc2", {
        "leader_login": "leader", "operation_id": "new",
        "invite_step": INVITE_UNCONFIRMED, "invite_error": "старая",
    })
    assert page._invite_overlay["pc2:leader"][0] == "Приглашение отправлено"
    assert page._inviting == "pc2:leader"


def test_partner_must_be_the_single_confirmed_account_in_the_fixed_pair():
    leader = _line("pc2", LEADER_LOGIN, LEADER, encode_cs2_friend_code(LEADER))
    follower = _line("pc1", FOLLOWER_LOGIN, FOLLOWER, encode_cs2_friend_code(FOLLOWER))
    extra = _line("pc3", "other", "76561198000000010", encode_cs2_friend_code("76561198000000010"))
    chosen, error = choose_invite_partner((leader, follower), "pc2", LEADER_LOGIN)
    assert error == ""
    assert chosen is not None and chosen.login == FOLLOWER_LOGIN and chosen.agent_id == "pc1"
    same, error = choose_invite_partner((leader, follower, extra), "pc2", LEADER_LOGIN)
    assert chosen is not None
    assert same == follower
    assert error == ""
    missing, error = choose_invite_partner((leader,), "pc2", LEADER_LOGIN)
    assert missing is None
    assert "напарника" in error


def _line(agent: str, login: str, steam: str, code: str) -> AccountListLine:
    return AccountListLine(
        f"{agent}:{login}", agent, login, agent, "Сохранён", "muted",
        "Привязка подтверждена", steam, code, f"SteamID64: {steam}", code,
    )


def _cache(store, agent: str, local_id: str, steam: str, login: str, binding: str = "verified") -> None:
    store.db.execute(
        "INSERT INTO catalog_cache(agent_id, local_account_id, steam_id64, display_name, enabled, "
        "binding_status, availability_status, catalog_revision, received_at, login) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (agent, local_id, steam, login, 1, binding, "available", 1, 1.0, login),
    )
