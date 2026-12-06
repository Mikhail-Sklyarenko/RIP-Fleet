"""InviteAim stays off the normal invite. The live click is the upper button."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from modules.fleet_agent.cs2_friend_code import encode_cs2_friend_code
from modules.fleet_agent.invite_aim import diagnose_invite_aim, invite_aim_diag_enabled, measure_popup
from modules.fleet_agent.lobby_invite import (
    INVITE_CLICK,
    ROW_ANCHOR,
    SEARCH_CLICK,
    send_lobby_invite,
)
from tests.test_fleet_lobby_invite import FOLLOWER, _png

ROOT = Path(__file__).resolve().parents[1] / "invite_reference" / "screenshots"
GO = (1125, 691)


def _panel(left: int, top: int, right: int, bottom: int) -> Image.Image:
    image = Image.new("RGB", (1280, 720), (92, 78, 64))
    draw = ImageDraw.Draw(image)
    bar = bottom - 42
    draw.rectangle((left, top, right - 1, bar - 1), fill=(39, 39, 39))
    draw.rectangle((left, bar, right - 1, bottom - 1), fill=(27, 27, 27))
    draw.rectangle((left + 40, bar + 8, left + 70, bar + 28), fill=(230, 230, 230))
    return image


def _run(frames: list[Image.Image], folder: Path):
    holder = {"image": frames[0], "rest": list(frames[1:])}
    clicks = []
    moves = []

    def capture(_hwnd):
        return holder["image"]

    def click(_hwnd, x, y):
        clicks.append((x, y))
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
        move=lambda _hwnd, x, y: moves.append((x, y)),
        mouse_down=lambda: None,
        mouse_up=lambda: None,
        select_all=lambda _hwnd: None,
        paste=lambda _hwnd, _text: None,
        maps_ready=lambda _image: True,
        sleep=lambda _seconds: None,
        attempts=4,
        read_cursor=lambda _hwnd: clicks[-1],
        cursor_log=folder / "invite_click.jsonl",
    )
    return result, clicks, moves


def test_reference_card_measures_the_higher_invite_point():
    found = measure_popup(_png("04_player_popup_invite.png"))
    assert found is not None
    assert found["calculated_invite_point"] == (615, 441)
    assert found["popup_bounds"][0] == 567
    assert found["popup_bounds"][2] == 823
    assert found["popup_bounds"][3] == 466
    assert found["reference"] == "ref1"
    assert found["calculated_invite_point"] != INVITE_CLICK


def test_formula_follows_the_card_instead_of_either_reference():
    higher = _panel(567, 258, 823, 466)
    lower = _panel(561, 304, 817, 512)
    other = _panel(500, 360, 756, 560)
    assert measure_popup(higher)["calculated_invite_point"] == (615, 441)
    assert measure_popup(lower)["calculated_invite_point"] == (609, 487)
    assert measure_popup(lower)["reference"] == "ref2"
    assert measure_popup(other)["calculated_invite_point"] == (548, 535)
    assert measure_popup(other)["reference"] == "other"
    assert measure_popup(higher.resize((1281, 721))) is None


def test_normal_invite_clicks_the_upper_button_once(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_INVITE_AIM_ONLY", "0")

    def blocked(*_args, **_kwargs):
        raise AssertionError("InviteAim перехватил штатный вызов")

    monkeypatch.setattr("modules.fleet_agent.invite_aim.diagnose_invite_aim", blocked)
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _png("04_player_popup_invite.png"),
        _png("05_invite_sent_confirmation.png"),
    ]
    result, clicks, moves = _run(frames, tmp_path)
    assert result["invite_step"] == "INVITE_SENT"
    assert result["invite_clicked"] is True
    assert clicks == [SEARCH_CLICK, (566, 350), ROW_ANCHOR, (615, 440)]
    assert clicks.count((615, 440)) == 1
    assert moves == []
    assert GO not in clicks
    assert not list(tmp_path.glob("*_before.png"))
    row = json.loads((tmp_path / "invite_click.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert row["client_point"] == [615, 440]
    assert row["cursor_client_position"] == [615, 440]
    assert row["match"] is True
    assert "popup_bounds" not in row
    assert "calculated_invite_point" not in row


def test_closed_card_after_the_hover_is_recorded(tmp_path):
    card = _png("04_player_popup_invite.png")
    plain = Image.new("RGB", (1280, 720), (20, 20, 20))
    frames = {"n": 0}

    def shot():
        frames["n"] += 1
        return (card if frames["n"] == 1 else plain), ""

    moves = []
    outcome = diagnose_invite_aim(
        shot=shot,
        move=lambda _hwnd, x, y: moves.append((x, y)),
        hwnd=7,
        read_cursor=lambda _hwnd: moves[-1],
        folder=tmp_path,
    )
    assert moves == [(615, 441)]
    assert outcome["stage"] == "HOVER_POPUP_DISMISSED"
    assert outcome["invite_clicked"] is False
    row = json.loads((tmp_path / "invite_aim.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert row["popup_visible_before_move"] is True
    assert row["popup_visible_after_move"] is False
    assert row["hover_popup_dismissed"] is True


def test_aim_flag_does_not_intercept_the_normal_invite(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_INVITE_AIM_ONLY", raising=False)
    monkeypatch.setenv("TEST_INVITE_AIM_ONLY", "1")

    def blocked(*_args, **_kwargs):
        raise AssertionError("InviteAim перехватил штатный вызов")

    monkeypatch.setattr("modules.fleet_agent.invite_aim.diagnose_invite_aim", blocked)
    frames = [
        _png("01_friends_sidebar.png"),
        _png("02_find_by_friend_code_empty.png"),
        _png("03_player_found.png"),
        _png("04_player_popup_invite.png"),
        _png("05_invite_sent_confirmation.png"),
    ]
    result, clicks, moves = _run(frames, tmp_path)
    assert invite_aim_diag_enabled() is True
    assert result["invite_step"] == "INVITE_SENT"
    assert clicks[-1] == INVITE_CLICK == (615, 440)
    assert moves == []
    lobby = (ROOT.parents[1] / "modules" / "fleet_agent" / "lobby_invite.py").read_text(encoding="utf-8")
    service = (ROOT.parents[1] / "modules" / "fleet_agent" / "service.py").read_text(encoding="utf-8")
    assert "diagnose_invite_aim" not in lobby
    assert "aim_only" not in lobby
    assert "invite_aim_diag_enabled" not in service


def test_click_client_converts_the_invite_point(monkeypatch):
    pytest = __import__("pytest")
    from modules.ui_nav.actions import click_client
    from modules.ui_nav.coords import Point
    from tests.test_friends_sidebar_click import _patch_win32

    events = []
    win32con = _patch_win32(monkeypatch, events)
    click_client(7, Point(*INVITE_CLICK))
    assert ("client", (615, 440)) in events
    assert ("pos", (715, 490)) in events
    down = ("button", int(win32con.MOUSEEVENTF_LEFTDOWN))
    up = ("button", int(win32con.MOUSEEVENTF_LEFTUP))
    assert events.count(down) == 1
    assert events.count(up) == 1
    assert events.index(("client", (615, 440))) < events.index(down) < events.index(up)
    assert pytest.importorskip("win32gui") is not None


def test_cursor_readback_uses_getcursorpos_and_screentoclient(monkeypatch):
    import win32gui
    from modules.fleet_agent.lobby_invite import read_client_cursor

    seen = []

    def get_cursor():
        seen.append("GetCursorPos")
        return (715, 490)

    def to_client(hwnd, point):
        seen.append(("ScreenToClient", int(hwnd), tuple(point)))
        return (615, 440)

    monkeypatch.setattr(win32gui, "GetCursorPos", get_cursor)
    monkeypatch.setattr(win32gui, "ScreenToClient", to_client)
    assert read_client_cursor(7) == (615, 440)
    assert seen == ["GetCursorPos", ("ScreenToClient", 7, (715, 490))]
