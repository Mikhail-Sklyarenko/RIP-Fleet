"""Steam Guard screen markers from the captured 700x440 client frames."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from modules.launcher.steam_coords import load_steam_login_coords
from modules.launcher.steam_gui_login import (
    SteamLoginView,
    _await_login_form,
    _enter_guard_code,
    classify_steam_login_image,
)
from modules.ui_nav.errors import UiNavError
from modules.ui_nav.steam_window import SteamWindowKind, SteamWindowMatch

_ROOT = Path(r"C:\FSM_Research\STEAM_GUARD_REFERENCES")
_FRAMES = {
    SteamLoginView.LOGIN_LOADING: _ROOT / "image(20261023-184828).png",
    SteamLoginView.LOGIN_READY: _ROOT / "image(20261023-185629).png",
    SteamLoginView.GUARD_PUSH: _ROOT / "image(20261023-184338).png",
    SteamLoginView.GUARD_CODE: _ROOT / "image(20261023-184334).png",
}


def _frame(kind: SteamLoginView) -> Image.Image:
    path = _FRAMES[kind]
    assert path.is_file(), path
    with Image.open(path) as image:
        return image.convert("RGB")


def test_loading_qr_frame_is_login_loading() -> None:
    assert classify_steam_login_image(_frame(SteamLoginView.LOGIN_LOADING)) is SteamLoginView.LOGIN_LOADING


def test_finished_qr_frame_is_login_ready() -> None:
    assert classify_steam_login_image(_frame(SteamLoginView.LOGIN_READY)) is SteamLoginView.LOGIN_READY


def test_mobile_confirm_frame_is_guard_push() -> None:
    assert classify_steam_login_image(_frame(SteamLoginView.GUARD_PUSH)) is SteamLoginView.GUARD_PUSH


def test_five_boxes_frame_is_guard_code() -> None:
    assert classify_steam_login_image(_frame(SteamLoginView.GUARD_CODE)) is SteamLoginView.GUARD_CODE


def _run_guard(frames: list[Image.Image], *, complete_after_type: bool = False):
    clicks: list[str] = []
    typed: list[str] = []
    generated: list[int] = []
    cursor = {"n": 0, "typed": False}

    def capture(_hwnd: int) -> Image.Image:
        index = min(cursor["n"], len(frames) - 1)
        cursor["n"] += 1
        return frames[index]

    def click(_hwnd, _coords, name: str) -> None:
        clicks.append(name)

    def type_field(_hwnd, _coords, field: str, text: str, clear_first: bool = False) -> None:
        typed.append(field)
        cursor["typed"] = True

    def complete(_login: str) -> bool:
        return complete_after_type and cursor["typed"]

    coords = load_steam_login_coords(700, 440)
    login_win = SteamWindowMatch(42, "Sign in to Steam", SteamWindowKind.LOGIN)
    with (
        patch("modules.launcher.steam_gui_login._capture_login_image", side_effect=capture),
        patch("modules.launcher.steam_gui_login._click_named", side_effect=click),
        patch("modules.launcher.steam_gui_login._type_field", side_effect=type_field),
        patch("modules.launcher.steam_gui_login._client_coords", return_value=coords),
        patch("modules.launcher.steam_gui_login._guard_phase_complete", side_effect=complete),
        patch("modules.launcher.steam_gui_login._detect_email_guard", return_value=False),
        patch("modules.launcher.steam_gui_login.is_valid_hwnd", return_value=True),
        patch("modules.launcher.steam_gui_login.find_steam_hwnd", return_value=login_win),
        patch("modules.launcher.steam_gui_login.actions.focus_window"),
        patch("modules.launcher.steam_gui_login.actions.press_return"),
        patch("modules.launcher.steam_gui_login.time.sleep"),
        patch(
            "modules.launcher.steam_gui_login.generate_steam_guard_code",
            side_effect=lambda _secret: generated.append(1) or "23456",
        ),
    ):
        _enter_guard_code(42, coords, "not-a-real-secret", login="saved_login")
    return clicks, typed, generated


def test_guard_code_frame_is_not_clicked() -> None:
    clicks, typed, generated = _run_guard(
        [_frame(SteamLoginView.GUARD_CODE)],
        complete_after_type=True,
    )
    assert clicks == []
    assert typed == ["guard_field"]
    assert generated == [1]


def test_guard_push_frame_is_clicked_once() -> None:
    frames = [
        _frame(SteamLoginView.GUARD_PUSH),
        _frame(SteamLoginView.GUARD_PUSH),
        _frame(SteamLoginView.GUARD_CODE),
    ]
    clicks, typed, generated = _run_guard(frames, complete_after_type=True)
    assert clicks == ["enter_code_instead"]
    assert typed == ["guard_field"]
    assert generated == [1]


def test_code_is_not_entered_until_the_code_form_is_visible() -> None:
    frames = [_frame(SteamLoginView.GUARD_PUSH)] * 4
    clicks: list[str] = []
    generated: list[int] = []

    def capture(_hwnd: int):
        return frames[0]

    coords = load_steam_login_coords(700, 440)
    with (
        patch("modules.launcher.steam_gui_login._capture_login_image", side_effect=capture),
        patch("modules.launcher.steam_gui_login._click_named", side_effect=lambda *args: clicks.append(args[2])),
        patch("modules.launcher.steam_gui_login._type_field") as typed,
        patch("modules.launcher.steam_gui_login._client_coords", return_value=coords),
        patch("modules.launcher.steam_gui_login._guard_phase_complete", return_value=False),
        patch("modules.launcher.steam_gui_login._detect_email_guard", return_value=False),
        patch("modules.launcher.steam_gui_login.is_valid_hwnd", return_value=True),
        patch("modules.launcher.steam_gui_login.find_steam_hwnd", return_value=SteamWindowMatch(42, "Sign in", SteamWindowKind.LOGIN)),
        patch("modules.launcher.steam_gui_login.time.sleep"),
        patch("modules.launcher.steam_gui_login._GUARD_POLL_SEC", 1.2),
        patch("modules.launcher.steam_gui_login.generate_steam_guard_code", side_effect=lambda _secret: generated.append(1) or "23456"),
    ):
        with pytest.raises(UiNavError, match="did not appear"):
            _enter_guard_code(42, coords, "not-a-real-secret", login="saved_login")
    assert clicks == ["enter_code_instead"]
    typed.assert_not_called()
    assert generated == []


def test_unknown_frame_is_not_clicked_or_typed() -> None:
    blank = Image.new("RGB", (700, 440), (23, 26, 33))
    assert classify_steam_login_image(blank) is SteamLoginView.UNKNOWN
    coords = load_steam_login_coords(700, 440)
    with (
        patch("modules.launcher.steam_gui_login._capture_login_image", return_value=blank),
        patch("modules.launcher.steam_gui_login._click_named") as click,
        patch("modules.launcher.steam_gui_login._type_field") as typed,
        patch("modules.launcher.steam_gui_login._guard_phase_complete", return_value=False),
        patch("modules.launcher.steam_gui_login._detect_email_guard", return_value=False),
        patch("modules.launcher.steam_gui_login.is_valid_hwnd", return_value=True),
        patch("modules.launcher.steam_gui_login.find_steam_hwnd", return_value=SteamWindowMatch(42, "Sign in", SteamWindowKind.LOGIN)),
        patch("modules.launcher.steam_gui_login.time.sleep"),
        patch("modules.launcher.steam_gui_login._GUARD_POLL_SEC", 0.8),
        patch("modules.launcher.steam_gui_login.generate_steam_guard_code") as generated,
    ):
        with pytest.raises(UiNavError, match="unknown"):
            _enter_guard_code(42, coords, "not-a-real-secret", login="saved_login")
    click.assert_not_called()
    typed.assert_not_called()
    generated.assert_not_called()


def test_guard_code_is_generated_only_after_the_code_form() -> None:
    order: list[str] = []
    frames = [_frame(SteamLoginView.GUARD_PUSH), _frame(SteamLoginView.GUARD_CODE)]

    def capture(_hwnd: int):
        order.append("see")
        return frames[min(len(order) - 1, 1)]

    def generate(_secret: str) -> str:
        order.append("generate")
        return "23456"

    coords = load_steam_login_coords(700, 440)
    with (
        patch("modules.launcher.steam_gui_login._capture_login_image", side_effect=capture),
        patch("modules.launcher.steam_gui_login._click_named", side_effect=lambda *a: order.append("click")),
        patch("modules.launcher.steam_gui_login._type_field", side_effect=lambda *a, **k: order.append("type")),
        patch("modules.launcher.steam_gui_login._client_coords", return_value=coords),
        patch("modules.launcher.steam_gui_login._guard_phase_complete", side_effect=lambda _login: order.count("type") > 0),
        patch("modules.launcher.steam_gui_login._detect_email_guard", return_value=False),
        patch("modules.launcher.steam_gui_login.is_valid_hwnd", return_value=True),
        patch("modules.launcher.steam_gui_login.find_steam_hwnd", return_value=SteamWindowMatch(42, "Sign in", SteamWindowKind.LOGIN)),
        patch("modules.launcher.steam_gui_login.actions.focus_window"),
        patch("modules.launcher.steam_gui_login.actions.press_return"),
        patch("modules.launcher.steam_gui_login.time.sleep"),
        patch("modules.launcher.steam_gui_login.generate_steam_guard_code", side_effect=generate),
    ):
        _enter_guard_code(42, coords, "not-a-real-secret", login="saved_login")
    assert order.index("click") < order.index("generate")
    assert order.index("generate") < order.index("type")


def test_a_guard_failure_is_not_reported_as_success() -> None:
    from modules.fleet_agent.account_launch import gui_sign_in
    from modules.ui_nav.errors import UiNavError as NavError

    class Config:
        steam_auto_login = True
        steam_login_mode = "gui"

    def fail(_login, _config, switch_account=True):
        assert switch_account is False
        raise NavError("steam guard screen unknown")

    report = gui_sign_in("saved_login", Config(), fail)
    assert report == {"ok": False, "guard": "unknown"}

    class Rejected:
        ok = False
        detail = "steam guard code was not accepted"

    accepted = gui_sign_in("saved_login", Config(), lambda *_a, **_k: Rejected())
    assert accepted["ok"] is False
    assert accepted["guard"] == "rejected"


def test_login_ready_must_stay_stable_before_typing() -> None:
    ready = _frame(SteamLoginView.LOGIN_READY)
    loading = _frame(SteamLoginView.LOGIN_LOADING)
    frames = [loading, ready, loading, ready, ready, ready]
    seen = {"n": 0}

    def capture(_hwnd: int):
        image = frames[min(seen["n"], len(frames) - 1)]
        seen["n"] += 1
        return image

    with (
        patch("modules.launcher.steam_gui_login._capture_login_image", side_effect=capture),
        patch("modules.launcher.steam_gui_login.is_valid_hwnd", return_value=True),
        patch("modules.launcher.steam_gui_login.time.sleep"),
    ):
        assert _await_login_form(7) == 7
    assert seen["n"] == 6
