"""CS2 main-menu overlay dismiss (Escape)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from modules.ui_nav.cs2_modal_dismiss import dismiss_cs2_modals


@pytest.fixture(autouse=True)
def _win32(monkeypatch):
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr("modules.ui_nav.cs2_modal_dismiss._cs2_is_foreground", lambda _hwnd: True)


def test_dismiss_cs2_modals_sends_escape_burst() -> None:
    hwnd = 4242
    with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=True):
        with patch("modules.ui_nav.actions.press_escape") as esc:
            sent = dismiss_cs2_modals(hwnd, bursts=3, interval_sec=0.0)
    assert sent == 3
    assert esc.call_count == 3


def test_dismiss_cs2_modals_invalid_hwnd() -> None:
    with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=False):
        assert dismiss_cs2_modals(0) == 0


def test_dismiss_cs2_modals_reports_progress() -> None:
    progress: list[str] = []
    with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=True):
        with patch("modules.ui_nav.actions.press_escape"):
            dismiss_cs2_modals(1, bursts=2, interval_sec=0.0, on_progress=progress.append)
    assert any("Esc x2" in line for line in progress)


def test_dismiss_stops_when_the_main_menu_is_ready() -> None:
    from modules.ui_nav.cs2_modal_dismiss import prepare_cs2_main_menu

    seen = {"n": 0}

    def ready() -> bool:
        seen["n"] += 1
        return seen["n"] >= 3

    with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=True):
        with patch("modules.ui_nav.actions.press_escape") as esc:
            with patch("modules.ui_nav.cs2_modal_dismiss.time.sleep"):
                sent = dismiss_cs2_modals(7, bursts=8, interval_sec=0.0, should_stop=ready)
    assert sent == 2
    assert esc.call_count == 2

    seen["n"] = 0
    with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=True):
        with patch("modules.ui_nav.actions.press_escape") as esc:
            with patch("modules.ui_nav.cs2_modal_dismiss.time.sleep"):
                assert prepare_cs2_main_menu(7, menu_ready=ready, bursts=8, interval_sec=0.0) is True
    assert esc.call_count == 1


def test_dismiss_does_not_press_escape_if_the_menu_is_already_ready() -> None:
    from modules.ui_nav.cs2_modal_dismiss import prepare_cs2_main_menu

    with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=True):
        with patch("modules.ui_nav.actions.press_escape") as esc:
            sent = dismiss_cs2_modals(7, bursts=5, should_stop=lambda: True)
            assert prepare_cs2_main_menu(7, menu_ready=lambda: True) is True
    assert sent == 0
    esc.assert_not_called()


def test_dismiss_stops_after_the_limited_burst_if_the_menu_never_appears() -> None:
    from modules.ui_nav.cs2_modal_dismiss import prepare_cs2_main_menu

    with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=True):
        with patch("modules.ui_nav.actions.press_escape") as esc:
            with patch("modules.ui_nav.cs2_modal_dismiss.time.sleep"):
                sent = dismiss_cs2_modals(7, bursts=5, interval_sec=0.0, should_stop=lambda: False)
                ready = prepare_cs2_main_menu(7, menu_ready=lambda: False, bursts=5, interval_sec=0.0)
    assert sent == 5
    assert ready is False
    assert esc.call_count == 10


def test_cs2_boot_frame_classes() -> None:
    from PIL import Image
    from modules.ui_nav.menu_labels import (
        CS2_LOADING,
        CS2_MENU_READY,
        CS2_MENU_SHELL,
        CS2_UNKNOWN,
        classify_cs2_boot_frame,
    )

    black = Image.new("RGB", (1280, 720), (0, 0, 0))
    dark = Image.new("RGB", (1280, 720), (20, 20, 24))
    bright = Image.new("RGB", (1280, 720), (180, 180, 180))
    chrome = Image.new("RGB", (1280, 720), (90, 90, 90))
    assert classify_cs2_boot_frame(black) == CS2_LOADING
    assert classify_cs2_boot_frame(dark) == CS2_LOADING
    assert classify_cs2_boot_frame(bright) == CS2_UNKNOWN
    with patch("modules.ui_nav.menu_labels.play_button", return_value=(663, 20)):
        assert classify_cs2_boot_frame(chrome) == CS2_MENU_READY
    with (
        patch("modules.ui_nav.menu_labels.play_button", return_value=None),
        patch("modules.ui_nav.menu_labels._chrome_score", return_value=0.62),
    ):
        assert classify_cs2_boot_frame(chrome) == CS2_MENU_SHELL


def _boot_run(views: list[str], *, alive=True, timeout=2.0, focused=True):
    from modules.ui_nav.cs2_modal_dismiss import wait_cs2_after_launch
    from PIL import Image

    events = []
    clicks = []
    cursor = {"n": 0}
    image = Image.new("RGB", (64, 64), (10, 10, 10))

    def capture(_hwnd):
        return image

    def classify(_image):
        index = min(cursor["n"], len(views) - 1)
        cursor["n"] += 1
        return views[index]

    def dismiss(_hwnd, **_kwargs):
        clicks.append("esc")
        return 1

    def log(event, **fields):
        events.append(event)

    ticks = {"t": 0.0}

    def clock():
        ticks["t"] += 0.2
        return ticks["t"]

    state = wait_cs2_after_launch(
        11,
        timeout_sec=timeout,
        capture=capture,
        classify=classify,
        process_alive=lambda: alive,
        dismiss=dismiss,
        sleep=lambda _delay: None,
        clock=clock,
        log=log,
    )
    return state, clicks, events


def test_loading_cs2_does_not_send_escape() -> None:
    state, clicks, events = _boot_run(["loading"] * 8, timeout=1.0)
    assert clicks == []
    assert "CS2_ESC_SENT" not in events
    assert "CS2_LOADING" in events
    assert state == "loading"


def test_long_loading_keeps_waiting_without_ready() -> None:
    state, clicks, _events = _boot_run(["loading"] * 20, timeout=3.0)
    assert clicks == []
    assert state != "ready"


def test_ready_menu_does_not_send_escape() -> None:
    state, clicks, events = _boot_run(["menu_ready"])
    assert state == "ready"
    assert clicks == []
    assert events[-1] == "CS2_MENU_CONFIRMED"


def test_overlay_on_menu_sends_escape_then_confirms() -> None:
    state, clicks, events = _boot_run(["loading", "menu_shell", "menu_ready", "menu_ready"])
    assert clicks == ["esc"]
    assert "CS2_MENU_SHELL_FOUND" in events
    assert "CS2_ESC_SENT" in events
    assert state == "ready"


def test_loading_window_is_not_ready() -> None:
    state, clicks, _events = _boot_run(["loading", "loading"], timeout=1.0)
    assert state == "loading"
    assert clicks == []


def test_cs2_process_exit_is_an_error() -> None:
    state, clicks, events = _boot_run(["loading"], alive=False)
    assert state == "exited"
    assert clicks == []
    assert "CS2_PROCESS_EXITED" in events


def test_unknown_screen_does_not_send_escape() -> None:
    state, clicks, events = _boot_run(["unknown"] * 6, timeout=1.0)
    assert clicks == []
    assert "CS2_ESC_SENT" not in events
    assert state == "loading"
    assert events[-1] == "CS2_MENU_TIMEOUT"


def test_timeout_is_not_ready() -> None:
    state, _clicks, events = _boot_run(["menu_shell"], timeout=0.5)
    assert state == "loading"
    assert state != "ready"
    assert "CS2_MENU_TIMEOUT" in events


def test_escape_is_not_sent_when_cs2_is_not_focused() -> None:
    with patch("modules.ui_nav.cs2_modal_dismiss._cs2_is_foreground", return_value=False):
        with patch("modules.ui_nav.cs2_modal_dismiss.is_valid_hwnd", return_value=True):
            with patch("modules.ui_nav.actions.press_escape") as esc:
                sent = dismiss_cs2_modals(7, bursts=4, interval_sec=0.0)
    assert sent == 0
    esc.assert_not_called()
