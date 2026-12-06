"""Friends-panel open click. Win32 is mocked; nothing is sent to a real cursor."""
from __future__ import annotations

import pytest

from modules.fleet_agent.cs2_friend_code import encode_cs2_friend_code
from modules.fleet_agent.lobby_invite import (
    FAILED,
    FRIENDS_SIDEBAR_OPEN,
    INVITE_SENT,
    SEARCH_CLICK,
    SEARCH_SETTLE_SEC,
    SIDEBAR_CLICK,
    send_lobby_invite,
)
from modules.fleet_agent.sidebar_open import (
    AFTER_SEC,
    HOLD_SEC,
    SAFE_BOX,
    SETTLE_SEC,
    SidebarJournal,
    clicks_share_a_control,
    open_friends_sidebar,
    run_sidebar_open_once,
    save_sidebar_frame,
    send_left_button,
    sidebar_open_only_enabled,
)
from modules.ui_nav.actions import click_client, move_client
from modules.ui_nav.coords import Point
from tests.test_fleet_lobby_invite import FOLLOWER, _closed_sidebar, _measured_card, _png

pytestmark = pytest.mark.filterwarnings("ignore")


def _events_run(frames, events, *, focused=None, move=None, click_error=False, sidebar_only=False):
    holder = {"image": frames[0], "rest": list(frames[1:])}

    def capture(_hwnd):
        return holder["image"]

    def click(_hwnd, x, y):
        events.append(("click", x, y))
        if click_error:
            raise RuntimeError("blocked")
        if holder["rest"]:
            holder["image"] = holder["rest"].pop(0)

    def move_pointer(_hwnd, x, y):
        events.append(("move", x, y))

    def mouse_down():
        events.append(("down",))

    def mouse_up():
        events.append(("up",))
        if holder["rest"]:
            holder["image"] = holder["rest"].pop(0)

    def sleep(seconds):
        events.append(("sleep", seconds))

    return send_lobby_invite(
        friend_code=encode_cs2_friend_code(FOLLOWER),
        follower_steam_id64=FOLLOWER,
        leader_ok=True,
        process_alive=lambda: True,
        find_hwnd=lambda: 7,
        client_size=lambda _hwnd: (1280, 720),
        activate=lambda _hwnd: events.append(("focus", 7)),
        focused=focused or (lambda _hwnd: True),
        capture=capture,
        click=click,
        move=move_pointer if move is None else move,
        mouse_down=mouse_down,
        mouse_up=mouse_up,
        sidebar_only=sidebar_only,
        select_all=lambda _hwnd: None,
        paste=lambda _hwnd, _text: None,
        prepare=lambda: {"step": "WINGMAN_MAP_READY", "error": ""},
        maps_ready=lambda _image: True,
        sleep=sleep,
        attempts=4,
    )


def test_sidebar_timing_and_nearby_search_click():
    assert SIDEBAR_CLICK == (1260, 22)
    assert SEARCH_CLICK == (1265, 22)
    assert SETTLE_SEC == 1.0 and HOLD_SEC == 0.20 and AFTER_SEC == 0.8
    assert clicks_share_a_control(SIDEBAR_CLICK, SEARCH_CLICK) is True
    assert abs(SIDEBAR_CLICK[0] - SEARCH_CLICK[0]) == 5
    assert SIDEBAR_CLICK[1] == SEARCH_CLICK[1]


def test_closed_sidebar_holds_then_stops_when_the_search_does_not_open():
    events = []
    result = _events_run([_closed_sidebar()], events)
    assert result["invite_step"] == FAILED
    assert result["invite_error"] == "Окно поиска по коду друга не открылось."
    assert result["invite_clicked"] is False
    assert [item for item in events if item[0] == "down"] == [("down",)]
    assert [item for item in events if item[0] == "up"] == [("up",)]
    assert [item for item in events if item[0] == "click"] == [
        ("click", SEARCH_CLICK[0], SEARCH_CLICK[1]),
    ]
    sleeps = [item[1] for item in events if item[0] == "sleep"]
    assert sleeps[:4] == [1.0, 0.20, 0.8, SEARCH_SETTLE_SEC]


def test_closed_sidebar_does_not_click_when_focus_is_missing():
    events = []
    result = _events_run([_closed_sidebar()], events, focused=lambda _hwnd: False)
    assert result["invite_step"] == FAILED
    assert result["invite_error"] == "Окно CS2 не в фокусе."
    assert [item for item in events if item[0] in {"move", "down", "up", "click"}] == []


def test_closed_sidebar_opens_once_after_the_settle():
    events = []
    frames = [
        _closed_sidebar(),
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
        _png("05_invite_sent_confirmation.png"),
    ]
    result = _events_run(frames, events)
    clicks = [item for item in events if item[0] == "click"]
    assert result["invite_step"] == INVITE_SENT
    assert [item for item in events if item[0] == "move"] == [("move", 1260, 22)]
    assert [item for item in events if item[0] == "down"] == [("down",)]
    assert events.index(("down",)) < events.index(("up",))
    assert [item[1] for item in events if item[0] == "sleep"][:4] == [1.0, 0.20, 0.8, SEARCH_SETTLE_SEC]
    assert clicks[0] == ("click", SEARCH_CLICK[0], SEARCH_CLICK[1])
    assert ("click", 1260, 22) not in events


def test_already_open_sidebar_is_not_settled():
    events = []
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
        _png("05_invite_sent_confirmation.png"),
    ]
    result = _events_run(frames, events)
    assert result["invite_step"] == INVITE_SENT
    assert [item for item in events if item[0] == "move"] == []
    clicks = [item for item in events if item[0] == "click"]
    assert clicks[0] == ("click", SEARCH_CLICK[0], SEARCH_CLICK[1])


def _patch_win32(monkeypatch, events):
    win32con = pytest.importorskip("win32con")
    win32api = pytest.importorskip("win32api")
    win32gui = pytest.importorskip("win32gui")
    monkeypatch.setattr("modules.ui_nav.actions.is_valid_hwnd", lambda _hwnd: True)
    monkeypatch.setattr(
        "modules.ui_nav.actions.focus_window",
        lambda hwnd: events.append(("focus", hwnd)),
    )
    monkeypatch.setattr(
        win32gui,
        "ClientToScreen",
        lambda _hwnd, pt: events.append(("client", tuple(pt))) or (pt[0] + 100, pt[1] + 50),
    )
    monkeypatch.setattr(win32api, "SetCursorPos", lambda pos: events.append(("pos", tuple(pos))))
    monkeypatch.setattr(
        win32api,
        "mouse_event",
        lambda flag, *rest: events.append(("button", int(flag))),
    )
    monkeypatch.setattr(
        "modules.ui_nav.actions.time.sleep",
        lambda seconds: events.append(("sleep", seconds)),
    )
    return win32con


def test_click_client_sends_left_down_then_up_without_a_real_cursor(monkeypatch):
    events = []
    win32con = _patch_win32(monkeypatch, events)
    click_client(7, Point(1260, 22))
    assert events == [
        ("focus", 7),
        ("client", (1260, 22)),
        ("pos", (1360, 72)),
        ("sleep", 0.05),
        ("button", int(win32con.MOUSEEVENTF_LEFTDOWN)),
        ("button", int(win32con.MOUSEEVENTF_LEFTUP)),
        ("sleep", 0.1),
    ]
    assert int(win32con.MOUSEEVENTF_LEFTDOWN) != int(win32con.MOUSEEVENTF_RIGHTDOWN)


def test_sidebar_uses_the_same_left_button_flags_as_click_client(monkeypatch):
    import inspect

    from modules.ui_nav.actions import click_client as client_click

    events = []
    win32con = _patch_win32(monkeypatch, events)
    send_left_button("down")
    send_left_button("up")
    assert events == [
        ("button", int(win32con.MOUSEEVENTF_LEFTDOWN)),
        ("button", int(win32con.MOUSEEVENTF_LEFTUP)),
    ]
    source = inspect.getsource(client_click)
    opener = inspect.getsource(open_friends_sidebar)
    assert "MOUSEEVENTF_LEFTDOWN" in source and "MOUSEEVENTF_LEFTUP" in source
    assert "MOUSEEVENTF_RIGHTDOWN" not in source
    assert "click_client" not in opener


def test_a_later_closed_sample_does_not_press_invite_without_a_dialog():
    events = []
    closed = _closed_sidebar()
    opened = _png("01_friends_sidebar.png")
    frames = [closed, opened, closed]
    cursor = {"n": 0}

    def capture(_hwnd):
        image = frames[min(cursor["n"], len(frames) - 1)]
        cursor["n"] += 1
        return image

    holder = {"image": closed}
    result = send_lobby_invite(
        friend_code=encode_cs2_friend_code(FOLLOWER),
        follower_steam_id64=FOLLOWER,
        leader_ok=True,
        process_alive=lambda: True,
        find_hwnd=lambda: 7,
        client_size=lambda _hwnd: (1280, 720),
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=capture,
        click=lambda _hwnd, x, y: events.append(("click", x, y)),
        move=lambda _hwnd, x, y: events.append(("move", x, y)),
        mouse_down=lambda: events.append(("down",)),
        mouse_up=lambda: events.append(("up",)),
        select_all=lambda _hwnd: None,
        paste=lambda _hwnd, _text: None,
        maps_ready=lambda _image: True,
        sleep=lambda _seconds: None,
        attempts=4,
    )
    assert result["invite_step"] == FAILED
    assert result["invite_error"] == "Окно поиска по коду друга не открылось."
    assert result["invite_clicked"] is False
    assert events.count(("down",)) == 1
    assert events.count(("up",)) == 1
    assert events.count(("click", SEARCH_CLICK[0], SEARCH_CLICK[1])) == 1
    assert ("click", 615, 440) not in events
    assert holder["image"] is closed


def test_unconfirmed_sidebar_is_a_journal_stage_not_a_sent_invite():
    stages = []
    closed = _closed_sidebar()
    frames = [
        closed,
        closed,
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _measured_card(),
        _png("05_invite_sent_confirmation.png"),
    ]
    holder = {"image": frames[0], "rest": list(frames[1:])}

    def capture(_hwnd):
        return holder["image"]

    def click(_hwnd, x, y):
        if holder["rest"]:
            holder["image"] = holder["rest"].pop(0)

    def mouse_up():
        if holder["rest"]:
            holder["image"] = holder["rest"].pop(0)

    result = send_lobby_invite(
        friend_code=encode_cs2_friend_code(FOLLOWER),
        follower_steam_id64=FOLLOWER,
        leader_ok=True,
        process_alive=lambda: True,
        find_hwnd=lambda: 7,
        client_size=lambda _hwnd: (1280, 720),
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        capture=capture,
        click=click,
        move=lambda _hwnd, _x, _y: None,
        mouse_down=lambda: None,
        mouse_up=mouse_up,
        trace=stages.append,
        select_all=lambda _hwnd: None,
        paste=lambda _hwnd, _text: None,
        maps_ready=lambda _image: True,
        sleep=lambda _seconds: None,
        attempts=4,
    )
    assert result["invite_step"] == INVITE_SENT
    assert "SIDEBAR_UNCONFIRMED" in stages
    assert stages.index("SIDEBAR_UNCONFIRMED") < stages.index("SEARCH_OPEN")
    assert stages.index("INVITE_CLICKED") < stages.index("INVITE_SENT")
    assert stages[0] != "INVITE_SENT"


def test_sidebar_only_stops_after_two_open_frames():
    events = []
    frames = [
        _closed_sidebar(),
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
    ]
    result = _events_run(frames, events, sidebar_only=True)
    assert result["invite_step"] == FRIENDS_SIDEBAR_OPEN
    assert result["invite_clicked"] is False
    assert [item for item in events if item[0] == "click"] == []
    assert [item for item in events if item[0] == "down"] == [("down",)]


def test_sidebar_journal_records_elapsed_stages_without_secrets(tmp_path):
    now = {"t": 10.0}

    def clock():
        return now["t"]

    def sleep(seconds):
        now["t"] += seconds

    journal = SidebarJournal(tmp_path / "fleet" / "pc2" / "sidebar_open.jsonl", clock=clock)
    saved = []

    def save(image):
        saved.append(tuple(image.size))

    opened_frame = _png("01_friends_sidebar.png")
    frames = [opened_frame, opened_frame]
    cursor = {"n": 0}

    def capture():
        image = frames[cursor["n"]]
        cursor["n"] += 1
        return image

    opened = open_friends_sidebar(
        hwnd=7,
        activate=lambda _hwnd: None,
        focused=lambda _hwnd: True,
        move=lambda _hwnd, _x, _y: None,
        mouse_down=lambda: None,
        mouse_up=lambda: None,
        capture=capture,
        is_open=lambda frame: frame is opened_frame,
        point=SIDEBAR_CLICK,
        sleep=sleep,
        trace=journal.event,
        save_frame=save,
    )
    assert opened["ok"] is True
    rows = [
        __import__("json").loads(line)
        for line in journal.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [row["stage"] for row in rows] == [
        "CURSOR_MOVED", "MOUSE_DOWN", "MOUSE_UP", "SIDEBAR_OPEN",
    ]
    assert rows[1]["elapsed_sec"] == 1.0
    assert rows[2]["elapsed_sec"] == 1.2
    text = journal.path.read_text(encoding="utf-8").lower()
    assert "password" not in text and "7656" not in text
    assert saved == [(1280, 720)]


def test_diagnostic_frame_is_only_the_top_right_crop(tmp_path):
    from PIL import Image

    image = Image.new("RGB", (1280, 720), (1, 2, 3))
    image.putpixel((100, 100), (255, 0, 0))
    image.putpixel((1200, 20), (0, 0, 255))
    save_sidebar_frame(image, tmp_path)
    saved = list(tmp_path.glob("*_sidebar.png"))
    assert len(saved) == 1
    crop = Image.open(saved[0])
    assert crop.size == (SAFE_BOX[2] - SAFE_BOX[0], SAFE_BOX[3] - SAFE_BOX[1])
    assert crop.getpixel((100, 20)) == (0, 0, 255)
    assert (255, 0, 0) not in crop.getdata()


def test_isolated_run_does_not_click_when_cs2_is_absent(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "modules.fleet_agent.processes.probe_cs2_process",
        lambda: SimpleNamespace(running=False),
    )
    monkeypatch.setattr(
        "modules.fleet_agent.sidebar_open.send_left_button",
        lambda _kind: (_ for _ in ()).throw(AssertionError("clicked")),
    )
    result = run_sidebar_open_once(agent_id="pc2", logs_dir=tmp_path)
    assert result["step"] == FAILED
    assert result["clicked"] is False
    rows = (tmp_path / "fleet" / "pc2" / "sidebar_open.jsonl").read_text(encoding="utf-8")
    assert "SIDEBAR_FAILED" in rows
    assert "CURSOR_MOVED" not in rows


def test_isolated_run_sends_one_left_click_and_stops(monkeypatch, tmp_path):
    from types import SimpleNamespace

    closed = _closed_sidebar()
    opened = _png("01_friends_sidebar.png")
    shots = [closed, opened, opened]
    buttons = []
    monkeypatch.setattr(
        "modules.fleet_agent.processes.probe_cs2_process",
        lambda: SimpleNamespace(running=True),
    )
    monkeypatch.setattr("modules.ui_nav.window.find_cs2_hwnd", lambda: 7)
    monkeypatch.setattr("modules.ui_nav.window.client_size", lambda _hwnd: (1280, 720))
    monkeypatch.setattr(
        "modules.ui_nav.capture.capture_client_with_black_retry",
        lambda _hwnd: shots.pop(0),
    )
    monkeypatch.setattr("modules.ui_nav.actions.focus_window", lambda _hwnd: None)
    monkeypatch.setattr("modules.ui_nav.actions.move_client", lambda _hwnd, _point: None)
    monkeypatch.setattr(
        "modules.fleet_agent.sidebar_open.send_left_button",
        lambda kind: buttons.append(kind),
    )
    monkeypatch.setattr("modules.fleet_agent.sidebar_open.time.sleep", lambda _seconds: None)
    win32gui = pytest.importorskip("win32gui")
    monkeypatch.setattr(win32gui, "GetForegroundWindow", lambda: 7)
    result = run_sidebar_open_once(agent_id="pc2", logs_dir=tmp_path)
    assert result["step"] == FRIENDS_SIDEBAR_OPEN
    assert result["clicked"] is True
    assert buttons == ["down", "up"]
    assert sidebar_open_only_enabled() is False


def test_move_client_does_not_press_a_button(monkeypatch):
    events = []
    _patch_win32(monkeypatch, events)
    move_client(7, Point(1260, 22))
    assert ("button",) not in [(item[0],) for item in events]
    assert events == [("client", (1260, 22)), ("pos", (1360, 72))]
