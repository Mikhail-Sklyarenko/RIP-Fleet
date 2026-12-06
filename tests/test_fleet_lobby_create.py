"""CS2 lobby create: visual gates, no search, no invite, no false Ready."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from modules.fleet_agent.lobby_create import (
    LOBBY_READY,
    PLAY_PAGE_READY,
    STOPPED,
    TIMEOUT,
    UNKNOWN,
    VIEW_LOADING,
    VIEW_LOBBY,
    VIEW_MAIN_MENU,
    VIEW_MENU_SHELL,
    VIEW_PLAY_PAGE,
    VIEW_SEARCHING,
    VIEW_UNKNOWN,
    classify_lobby_frame,
    create_cs2_lobby,
)
from modules.fleet_agent.service import AgentService
from modules.ui_nav.menu_labels import play_button, play_page


def _run(views, *, alive=True, focused=True, timeout=3.0, play=(663, 20)):
    clicks = []
    esc = []
    events = []
    cursor = {"n": 0}
    image = Image.new("RGB", (1280, 720), (20, 20, 24))

    def classify(_image):
        index = min(cursor["n"], len(views) - 1)
        cursor["n"] += 1
        return views[index]

    ticks = {"t": 0.0}

    def clock():
        ticks["t"] += 0.2
        return ticks["t"]

    result = create_cs2_lobby(
        11,
        timeout_sec=timeout,
        capture=lambda _hwnd: image,
        classify=classify,
        process_alive=lambda: alive,
        focused=lambda _hwnd: focused,
        click=lambda hwnd, x, y: clicks.append((hwnd, x, y)),
        dismiss=lambda hwnd, **_kwargs: esc.append("esc") or 1,
        play_point=lambda _image: play,
        sleep=lambda _delay: None,
        clock=clock,
        log=lambda event, **fields: events.append(event),
    )
    return result, clicks, esc, events


def test_loading_does_not_send_escape_or_clicks():
    result, clicks, esc, events = _run([VIEW_LOADING] * 8, timeout=1.0)
    assert clicks == []
    assert esc == []
    assert result["ready"] is False
    assert result["step"] == TIMEOUT
    assert result["wingman_confirmed"] is False


def test_overlay_uses_limited_escape_then_opens_play():
    result, clicks, esc, events = _run(
        [VIEW_MENU_SHELL, VIEW_MENU_SHELL, VIEW_MAIN_MENU, VIEW_PLAY_PAGE, VIEW_LOBBY, VIEW_LOBBY],
    )
    assert 1 <= len(esc) <= 3
    assert clicks == [(11, 663, 20)]
    assert "LOBBY_ESC_SENT" in events
    assert "LOBBY_PLAY_CLICK" in events
    assert result["step"] == LOBBY_READY
    assert result["play_page_ready"] is True


def test_ready_menu_does_not_press_escape():
    result, clicks, esc, _events = _run([VIEW_MAIN_MENU, VIEW_PLAY_PAGE, VIEW_LOBBY, VIEW_LOBBY])
    assert esc == []
    assert clicks == [(11, 663, 20)]
    assert result["step"] == LOBBY_READY


def test_play_page_without_party_panel_is_play_page_ready_not_lobby():
    result, clicks, esc, events = _run([VIEW_PLAY_PAGE] * 12, timeout=1.5)
    assert result["ready"] is False
    assert result["step"] == PLAY_PAGE_READY
    assert result["play_page_ready"] is True
    assert result["wingman_confirmed"] is False
    assert "Играть" in result["error"]
    assert clicks == []
    assert esc == []
    assert "LOBBY_PLAY_PAGE_READY" in events


def test_already_visible_party_panel_is_confirmed_without_clicks():
    result, clicks, esc, events = _run([VIEW_LOBBY, VIEW_LOBBY])
    assert clicks == []
    assert esc == []
    assert result["step"] == LOBBY_READY
    assert "LOBBY_CONFIRM" in events


def test_one_party_frame_is_not_lobby_ready():
    result, _clicks, _esc, _events = _run(
        [VIEW_LOBBY, VIEW_PLAY_PAGE, VIEW_LOBBY, VIEW_PLAY_PAGE], timeout=1.5,
    )
    assert result["ready"] is False
    assert result["step"] != LOBBY_READY
    assert result["step"] == PLAY_PAGE_READY


def test_process_exit_stops_without_false_success():
    result, clicks, esc, events = _run([VIEW_MAIN_MENU], alive=False)
    assert result["step"] == STOPPED
    assert "завершился" in result["error"]
    assert clicks == []
    assert "LOBBY_STOPPED" in events


def test_unfocused_window_does_not_click_or_escape():
    result, clicks, esc, _events = _run(
        [VIEW_MENU_SHELL, VIEW_MAIN_MENU, VIEW_MAIN_MENU], focused=False, timeout=1.0,
    )
    assert clicks == []
    assert esc == []
    assert result["ready"] is False


def test_unknown_screen_stops_without_blind_clicks():
    result, clicks, esc, events = _run([VIEW_UNKNOWN])
    assert clicks == []
    assert esc == []
    assert result["step"] == UNKNOWN
    assert result["ready"] is False
    assert "LOBBY_UNKNOWN" in events


def test_searching_stops_and_does_not_keep_clicking():
    result, clicks, esc, events = _run([VIEW_MAIN_MENU, VIEW_SEARCHING])
    assert result["step"] == STOPPED
    assert "поиск" in result["error"].lower()
    assert result["ready"] is False
    assert clicks == [(11, 663, 20)]
    assert esc == []


def test_escape_stops_after_play_is_opened():
    result, clicks, esc, _events = _run(
        [VIEW_MAIN_MENU, VIEW_MENU_SHELL, VIEW_MENU_SHELL], timeout=1.5,
    )
    assert clicks == [(11, 663, 20)]
    assert esc == []
    assert result["step"] == STOPPED


def test_play_is_clicked_only_once():
    result, clicks, _esc, _events = _run([VIEW_MAIN_MENU, VIEW_MAIN_MENU, VIEW_MAIN_MENU], timeout=1.5)
    assert clicks == [(11, 663, 20)]
    assert result["step"] == STOPPED
    assert "Повтор запрещён" in result["error"]


def test_no_automatic_wingman_click_on_play_page():
    result, clicks, esc, events = _run(
        [VIEW_MAIN_MENU, VIEW_PLAY_PAGE, VIEW_PLAY_PAGE, VIEW_PLAY_PAGE], timeout=1.5,
    )
    assert clicks == [(11, 663, 20)]
    assert esc == []
    assert "LOBBY_WINGMAN_CLICK" not in events
    assert result["ready"] is False
    assert result["wingman_confirmed"] is False
    assert result["step"] == PLAY_PAGE_READY


def _contrast_frame():
    image = Image.new("RGB", (1280, 720), (40, 42, 48))
    image.putpixel((0, 0), (255, 255, 255))
    image.putpixel((1, 1), (0, 0, 0))
    return image


def test_play_page_plus_go_is_not_lobby():
    image = _contrast_frame()
    with (
        patch("modules.fleet_agent.lobby_create.play_page", return_value=True),
        patch("modules.fleet_agent.lobby_create.play_button", return_value=(663, 20)),
        patch("modules.fleet_agent.lobby_create._party_panel", return_value=False),
        patch("modules.ui_nav.menu_labels.start_button_available", return_value=True),
    ):
        assert classify_lobby_frame(image) == VIEW_PLAY_PAGE
        assert classify_lobby_frame(image) != VIEW_LOBBY
    result, _clicks, _esc, _events = _run([VIEW_PLAY_PAGE] * 10, timeout=1.2)
    assert result["step"] == PLAY_PAGE_READY
    assert result["ready"] is False
    assert result["wingman_confirmed"] is False


def test_header_without_member_slots_is_not_lobby_ready():
    from modules.fleet_agent.lobby_visual import LOBBY_UI_VISIBLE, LobbyVisual

    image = _contrast_frame()
    header_only = LobbyVisual(state=LOBBY_UI_VISIBLE, member_count=None, capture_usable=True)
    with (
        patch("modules.fleet_agent.lobby_create.play_page", return_value=True),
        patch("modules.fleet_agent.lobby_create.play_button", return_value=(663, 20)),
        patch("modules.fleet_agent.lobby_visual.read_lobby_visual", return_value=header_only),
    ):
        assert classify_lobby_frame(image) == VIEW_PLAY_PAGE
        assert classify_lobby_frame(image) != VIEW_LOBBY


def test_party_one_visible_is_lobby_view():
    from modules.fleet_agent.lobby_visual import PARTY_ONE_VISIBLE, LobbyVisual

    image = _contrast_frame()
    party = LobbyVisual(state=PARTY_ONE_VISIBLE, member_count=1, capture_usable=True)
    with (
        patch("modules.fleet_agent.lobby_create.play_page", return_value=True),
        patch("modules.fleet_agent.lobby_visual.read_lobby_visual", return_value=party),
    ):
        assert classify_lobby_frame(image) == VIEW_LOBBY


def test_wingman_ink_does_not_confirm_mode_or_lobby():
    image = _contrast_frame()
    with (
        patch("modules.fleet_agent.lobby_create.play_page", return_value=True),
        patch("modules.fleet_agent.lobby_create.play_button", return_value=(663, 20)),
        patch("modules.fleet_agent.lobby_create._party_panel", return_value=False),
    ):
        assert classify_lobby_frame(image) == VIEW_PLAY_PAGE
    result, clicks, _esc, events = _run([VIEW_PLAY_PAGE] * 8, timeout=1.2)
    assert clicks == []
    assert result["wingman_confirmed"] is False
    assert result["ready"] is False
    assert result["step"] != LOBBY_READY
    assert "LOBBY_WINGMAN_CLICK" not in events


def test_classify_uses_existing_menu_templates():
    from pathlib import Path

    searching = Image.open(Path("tests/fixtures/wingman_fleet/searching.png"))
    assert classify_lobby_frame(Image.new("RGB", (1280, 720), (0, 0, 0))) == VIEW_LOADING
    assert classify_lobby_frame(searching) == VIEW_SEARCHING
    dark = Image.new("RGB", (1280, 720), (180, 180, 180))
    assert classify_lobby_frame(dark) == VIEW_UNKNOWN
    assert play_page(Image.new("RGB", (64, 64), (10, 10, 10))) is False
    assert play_button(Image.new("RGB", (64, 64), (10, 10, 10))) is None


def test_launch_ready_does_not_auto_prepare_lobby():
    agent = AgentService.__new__(AgentService)
    agent.backend = SimpleNamespace(config=SimpleNamespace(
        steam_login_timeout_sec=1, cs2_window_wait_timeout_sec=1, cs2_main_menu_wait_timeout_sec=1,
    ))
    with (
        patch("modules.fleet_agent.account_launch.run_saved_account", return_value={
            "login": "saved_login", "status": "ready", "error": "",
        }),
        patch.object(agent, "_create_lobby_now") as create,
    ):
        result = agent._run_saved_account("saved_login", "op1")
    create.assert_not_called()
    assert result["status"] == "ready"
    assert "lobby_step" not in result


def test_steam_status_does_not_start_lobby_create():
    agent = AgentService.__new__(AgentService)
    agent.backend = SimpleNamespace(config=SimpleNamespace(
        steam_login_timeout_sec=1, cs2_window_wait_timeout_sec=1,
    ))
    with (
        patch("modules.fleet_agent.account_launch.run_saved_account", return_value={
            "login": "saved_login", "status": "steam", "error": "CS2 запущена, главное меню не подтверждено.",
        }),
        patch.object(agent, "_create_lobby_now") as create,
    ):
        result = agent._run_saved_account("saved_login", "op1")
    create.assert_not_called()
    assert result["status"] == "steam"
    assert "lobby_step" not in result


def test_panel_keeps_steam_status_when_lobby_is_ready():
    from tests.test_fleet_account_launch import LOGIN
    from panel.rip.computers_page import ComputersPage

    class Dummy(ComputersPage):
        def __init__(self):
            self._launching = ""
            self._launch_ops = {}
            self._overlay = {}
            self._lobbying = ""
            self._lobby_ops = {}
            self._lobby_overlay = {}
            self._built = False
            self.directory = None
            self.result = SimpleNamespace(configure=lambda **kwargs: None)

    page = Dummy()
    key = f"pc1:{LOGIN.lower()}"
    page._overlay[key] = ("Состояние неизвестно", "warn")
    page.show_lobby_result("pc1", {"login": LOGIN, "lobby_step": LOBBY_READY, "lobby_error": ""})
    assert page._overlay[key][0] == "Состояние неизвестно"
    assert page._lobby_overlay[key][0] == "Лобби готово"
    page.show_lobby_result("pc1", {
        "login": LOGIN, "lobby_step": PLAY_PAGE_READY,
        "lobby_error": "Открыт раздел «Играть», лобби не подтверждено.",
    })
    assert page._overlay[key][0] == "Состояние неизвестно"
    assert page._lobby_overlay[key][0] == "Раздел «Играть»"
    page.show_launch_result("pc1", {"status": "ready", "login": LOGIN, "lobby_step": LOBBY_READY, "error": ""})
    assert page._overlay[key][0] == "Готов"
    assert page._lobby_overlay[key][0] == "Раздел «Играть»"


def test_mailbox_keeps_cs2_ready_and_returns_lobby_step():
    import threading
    from core.wingman_fleet.account_launch import LaunchMailbox

    box = LaunchMailbox()
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "lobby1", "agent_id": "pc2", "login": "saved_login"}, reachable=True, wait_sec=1,
    )))
    thread.start()
    for _ in range(20):
        if box.offer("pc2"):
            break
    box.complete("pc2", {
        "operation_id": "lobby1", "login": "saved_login", "status": "ready",
        "lobby_step": LOBBY_READY, "lobby_error": "",
    })
    thread.join(1)
    body = held["body"]
    assert body["status"] == "ready"
    assert body["ok"] is True
    assert body["lobby_step"] == LOBBY_READY
