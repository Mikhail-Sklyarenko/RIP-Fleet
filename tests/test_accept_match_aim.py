"""Dry aim of ACCEPT_MATCH on the saved match dialog. No cursor and no CS2 window."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from modules.ui_nav.actions import click_client, hover_client
from modules.ui_nav.coords import Point
from modules.ui_nav.menu_labels import ACCEPT_BUTTON, match_accept_button
from tests.test_friends_sidebar_click import _patch_win32

ROOT = Path(__file__).resolve().parent / "fixtures"
DIALOG = ROOT / "wingman_fleet" / "match_ready_real.png"
MENU = ROOT / "lobby_coords" / "wingman_grid_inferno_only_real.png"
_LEFT, _TOP, _RIGHT, _BOTTOM = ACCEPT_BUTTON
TEST_ACCEPT_CLICK = ((_LEFT + _RIGHT - 1) // 2, (_TOP + _BOTTOM - 1) // 2)


def _frame(path):
    return Image.open(path).convert("RGB")


def _presses(events, down):
    return sum(item == ("button", int(down)) for item in events)


def _aim_once(image, events, pressed, down):
    if pressed[0] or not match_accept_button(image):
        return
    point = TEST_ACCEPT_CLICK
    hover_client(7, Point(*point))
    click_client(7, Point(*point))
    pressed[0] = True
    events.append(("aimed", point))


def test_accept_match_aim_on_the_saved_dialog(monkeypatch):
    events = []
    win32con = _patch_win32(monkeypatch, events)
    down = int(win32con.MOUSEEVENTF_LEFTDOWN)
    dialog = _frame(DIALOG)
    menu = _frame(MENU)
    pressed = [False]
    _aim_once(dialog, events, pressed, down)
    first = _presses(events, down)
    aimed = next(item[1] for item in events if item[0] == "aimed")
    _aim_once(dialog, events, pressed, down)
    repeated = _presses(events, down)
    _aim_once(menu, events, [False], down)
    without_button = _presses(events, down) - repeated
    left, top, right, bottom = ACCEPT_BUTTON
    report = {
        "point": aimed,
        "lands_on_button": left <= aimed[0] < right and top <= aimed[1] < bottom,
        "presses": first,
        "presses_without_button": without_button,
        "presses_after_repeat": repeated,
    }
    assert report == {
        "point": TEST_ACCEPT_CLICK,
        "lands_on_button": True,
        "presses": 1,
        "presses_without_button": 0,
        "presses_after_repeat": 1,
    }
