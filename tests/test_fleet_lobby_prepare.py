"""Separate lobby-prepare action for already-open CS2. No Steam relaunch, no second CS2."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.lobby_prepare import LobbyMailbox
from core.wingman_fleet.models import Observation, to_dict
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.journal import CommandJournal
from modules.fleet_agent.lobby_create import (
    LOBBY_READY,
    PLAY_PAGE_READY,
    STOPPED,
    UNKNOWN,
    VIEW_LOADING,
    VIEW_LOBBY,
    VIEW_MAIN_MENU,
    VIEW_PLAY_PAGE,
    VIEW_SEARCHING,
    VIEW_UNKNOWN,
    classify_lobby_frame,
    prepare_open_cs2_lobby,
)
from modules.ui_nav.menu_labels import wingman_label_present
from modules.fleet_agent.service import AgentService
from modules.fleet_agent.transport import InProcessTransport
from tests.test_fleet_acceptance import _Quiet
from tests.test_fleet_account_launch import LOGIN

TOKEN = "t" * 32


def _prepare(views, *, alive=True, hwnd=11, timeout=3.0, play=(663, 20)):
    clicks = []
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

    def find_hwnd():
        if hwnd in {None, 0}:
            raise RuntimeError("no window")
        return hwnd

    result = prepare_open_cs2_lobby(
        timeout_sec=timeout,
        process_alive=lambda: alive,
        find_hwnd=find_hwnd,
        capture=lambda _handle: image,
        classify=classify,
        focused=lambda _handle: True,
        click=lambda handle, x, y: clicks.append((handle, x, y)),
        dismiss=lambda *_args, **_kwargs: 0,
        play_point=lambda _image: play,
        sleep=lambda _delay: None,
        clock=clock,
    )
    return result, clicks, cursor["n"]


def test_missing_process_stops_without_creating_lobby():
    result, clicks, seen = _prepare([VIEW_MAIN_MENU], alive=False)
    assert result["step"] == STOPPED
    assert "процесс" in result["error"].lower()
    assert clicks == []
    assert seen == 0
    assert result["ready"] is False


def test_missing_window_stops_without_creating_lobby():
    result, clicks, seen = _prepare([VIEW_MAIN_MENU], hwnd=None)
    assert result["step"] == STOPPED
    assert "окно" in result["error"].lower()
    assert clicks == []
    assert seen == 0


def test_loading_screen_is_not_main_menu():
    result, clicks, _seen = _prepare([VIEW_LOADING])
    assert result["step"] == STOPPED
    assert "загружается" in result["error"].lower()
    assert clicks == []
    assert result["ready"] is False


def test_unknown_screen_does_not_open_play():
    result, clicks, _seen = _prepare([VIEW_UNKNOWN])
    assert result["step"] == UNKNOWN
    assert "главное меню" in result["error"].lower()
    assert clicks == []


def test_searching_does_not_start_or_keep_search():
    result, clicks, _seen = _prepare([VIEW_SEARCHING, VIEW_MAIN_MENU, VIEW_LOBBY, VIEW_LOBBY])
    assert result["step"] == STOPPED
    assert "ищет матч" in result["error"].lower()
    assert clicks == []
    assert result["ready"] is False


def test_main_menu_uses_existing_lobby_create():
    result, clicks, seen = _prepare([VIEW_MAIN_MENU, VIEW_PLAY_PAGE, VIEW_LOBBY, VIEW_LOBBY])
    assert clicks == [(11, 663, 20)]
    assert result["step"] == LOBBY_READY
    assert result["ready"] is True
    assert seen >= 3


def test_launch_does_not_start_lobby_create():
    agent = AgentService.__new__(AgentService)
    agent.backend = SimpleNamespace(config=SimpleNamespace(
        steam_login_timeout_sec=1, cs2_window_wait_timeout_sec=1,
    ))
    with (
        patch("modules.fleet_agent.account_launch.run_saved_account", return_value={
            "login": LOGIN, "status": "error", "error": "Состояние Steam неизвестно. Запуск отменён.",
        }),
        patch.object(agent, "_create_lobby_now") as create,
        patch.object(agent, "_start_steam_client") as steam,
        patch.object(agent, "_start_cs2_client") as cs2,
    ):
        result = agent._run_saved_account(LOGIN, "op-launch")
    create.assert_not_called()
    steam.assert_not_called()
    cs2.assert_not_called()
    assert result["status"] == "error"
    assert "неизвестно" in result["error"].lower()
    assert "lobby_step" not in result


def test_lobby_prepare_does_not_start_steam_or_cs2():
    agent = AgentService.__new__(AgentService)
    started = []
    agent._start_steam_client = lambda: started.append("steam")
    agent._start_cs2_client = lambda: started.append("cs2")
    agent._sign_in_saved = lambda _login: started.append("sign")
    with (
        patch.object(agent, "_prepare_lobby_coords", return_value={
            "step": LOBBY_READY, "error": "", "ready": True,
        }) as prepare,
        patch.object(agent, "_create_lobby_now") as visual,
    ):
        result = agent._prepare_saved_lobby(LOGIN, "op-lobby")
    prepare.assert_called_once()
    visual.assert_not_called()
    assert started == []
    assert result["lobby_step"] == LOBBY_READY
    assert result["lobby_error"] == ""
    assert "status" not in result


def test_mailbox_offer_complete_and_ignores_steam_launch_result():
    box = LobbyMailbox()
    launches = __import__("core.wingman_fleet.account_launch", fromlist=["LaunchMailbox"]).LaunchMailbox()
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "lobby1", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=1,
    )))
    thread.start()
    for _ in range(20):
        if box.offer("pc2"):
            break
    assert box.offer("pc1") is None
    launches.complete("pc2", {
        "operation_id": "lobby1", "login": LOGIN, "status": "error",
        "error": "Состояние Steam неизвестно. Запуск отменён.",
    })
    assert box.offer("pc2") is not None
    box.complete("pc2", {
        "operation_id": "lobby1", "login": LOGIN,
        "lobby_step": LOBBY_READY, "lobby_error": "",
    })
    thread.join(1)
    body = held["body"]
    assert body["ok"] is True
    assert body["lobby_step"] == LOBBY_READY
    assert body["lobby_error"] == ""
    assert "status" not in body
    assert "неизвестно" not in body.get("lobby_error", "").lower()


def test_coordinator_delivers_lobby_prepare_to_the_named_agent(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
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
    started = []
    agent._start_steam_client = lambda: started.append("steam")
    agent._start_cs2_client = lambda: started.append("cs2")
    agent._lobby_runner = lambda login, operation: seen.append((login, operation)) or {
        "lobby_step": LOBBY_READY, "lobby_error": "", "login": login,
    }
    try:
        assert agent.tick() is True and coord.agent_reachable("pc2")
        held = {}

        def wait() -> None:
            held["body"] = coord.lobbies.request(
                {"operation_id": "op-lobby", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=2,
            )

        thread = threading.Thread(target=wait)
        thread.start()
        thread.join(0.05)
        assert coord.lobbies.offer("pc1") is None
        assert agent.tick() is True
        for _ in range(30):
            if seen:
                break
            thread.join(0.02)
        assert seen == [(LOGIN, "op-lobby")]
        for _ in range(30):
            if agent._lobby_desk_unsent():
                break
            thread.join(0.02)
        assert agent.tick() is True
        thread.join(2)
        assert held["body"]["lobby_step"] == LOBBY_READY
        assert held["body"]["ok"] is True
        assert started == []
        assert "password" not in held["body"]
    finally:
        store.close()


def test_steam_unknown_launch_does_not_complete_lobby_mailbox(tmp_path):
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, operator_token="o" * 32, clock=lambda: 20.0)
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=coord.lobbies.request(
        {"operation_id": "op-lobby", "agent_id": "pc2", "login": LOGIN}, reachable=True, wait_sec=0.4,
    )))
    thread.start()
    for _ in range(20):
        if coord.lobbies.offer("pc2"):
            break
    coord.handle_heartbeat({
        "token": TOKEN, "boot_id": "b", "computer": "PC-02",
        "observation": to_dict(Observation("pc2", 1)),
        "account_launch": True,
        "launch_result": {
            "operation_id": "op-lobby", "login": LOGIN, "status": "error",
            "error": "Состояние Steam неизвестно. Запуск отменён.",
        },
    })
    assert coord.lobbies.offer("pc2") is not None
    thread.join(1)
    store.close()
    assert held["body"]["lobby_step"] == "TIMEOUT"
    assert held["body"]["ok"] is False


def _pixels(image, box, color, step):
    left, top, right, bottom = box
    for y in range(top, bottom):
        for x in range(left, right):
            if (x + y) % step == 0:
                image.putpixel((x, y), color)


def _sparse_search_box():
    """Bright enough for the old 8% ink test, not a search banner."""
    image = Image.new("RGB", (1280, 720), (16, 18, 22))
    _pixels(image, (560, 240, 720, 290), (210, 210, 210), 8)
    return image


def _menu_scene():
    """Colored center art on a visible menu. It is not a search title."""
    image = Image.new("RGB", (1280, 720), (90, 92, 96))
    _pixels(image, (560, 240, 720, 290), (255, 140, 40), 4)
    return image


def _search_title():
    """White title on a dark field, the shape of an active search banner."""
    image = Image.new("RGB", (1280, 720), (12, 14, 18))
    for y in range(256, 272):
        for x in range(590, 690):
            image.putpixel((x, y), (236, 236, 236))
    return image


def _open(image, *, timeout=1.4):
    clicks = []
    ticks = {"t": 0.0}

    def clock():
        ticks["t"] += 0.2
        return ticks["t"]

    result = prepare_open_cs2_lobby(
        timeout_sec=timeout,
        process_alive=lambda: True,
        find_hwnd=lambda: 11,
        capture=lambda _hwnd: image,
        focused=lambda _hwnd: True,
        click=lambda hwnd, x, y: clicks.append((hwnd, x, y)),
        dismiss=lambda *_args, **_kwargs: 0,
        sleep=lambda _delay: None,
        clock=clock,
    )
    return result, clicks


def test_main_menu_with_bright_center_is_not_search():
    image = _sparse_search_box()
    assert wingman_label_present(image, "searching") is True
    with patch("modules.fleet_agent.lobby_create.play_button", return_value=(663, 20)):
        assert classify_lobby_frame(image) == VIEW_MAIN_MENU
        result, clicks = _open(image)
    assert "ищет матч" not in result["error"]
    assert clicks == [(11, 663, 20)]


def test_stale_search_ink_does_not_cancel_lobby_prepare():
    image = _sparse_search_box()
    stale = {"screen": "searching", "gsi_phase": "live"}
    assert wingman_label_present(image, "searching") is True
    with patch("modules.fleet_agent.lobby_create.play_button", return_value=(663, 20)):
        assert classify_lobby_frame(image) == VIEW_MAIN_MENU
        result, clicks = _open(image)
    assert stale["screen"] == "searching"
    assert "ищет матч" not in result["error"]
    assert clicks


def test_real_search_banner_blocks_lobby_prepare():
    from pathlib import Path

    recorded = Image.open(Path("tests/fixtures/wingman_fleet/searching.png"))
    assert classify_lobby_frame(recorded) == VIEW_SEARCHING
    recorded_result, recorded_clicks = _open(recorded)
    assert recorded_result["step"] == STOPPED
    assert recorded_result["error"] == "CS2 уже ищет матч. Подготовка лобби отменена."
    assert recorded_clicks == []

    title = _search_title()
    assert classify_lobby_frame(title) == VIEW_SEARCHING
    result, clicks = _open(title)
    assert result["step"] == STOPPED
    assert "ищет матч" in result["error"]
    assert clicks == []


def test_unknown_center_is_not_reported_as_search():
    image = _menu_scene()
    assert wingman_label_present(image, "searching") is True
    assert classify_lobby_frame(image) == VIEW_UNKNOWN
    result, clicks = _open(image)
    assert result["step"] == UNKNOWN
    assert result["error"] == "Главное меню CS2 не подтверждено."
    assert "ищет" not in result["error"]
    assert clicks == []


def test_panel_lobby_button_does_not_fire_launcher():
    import customtkinter as ctk
    from panel.rip.computers import build_computers
    from panel.rip.overview import build_overview
    from panel.rip.shell import RipShell

    source = {
        "coordinator_running": True, "run_id": "", "run_state": "idle", "run_reason": "",
        "agents": {
            "pc1": {"link": "healthy", "seen_ago": 0.2, "steam_running": True, "cs2_running": True},
        },
        "pairs": [], "local_agent": "", "commands": [],
        "slots": [],
        "catalogs": {"pc1": [{"login": LOGIN}]},
    }
    launches = []
    lobbies = []

    def launcher(plan):
        launches.append(dict(plan))
        return {"ok": False, "status": "error", "error": "Состояние Steam неизвестно. Запуск отменён.", "login": plan["login"]}

    def lobby(plan):
        lobbies.append(dict(plan))
        return {"ok": True, "lobby_step": LOBBY_READY, "lobby_error": "", "login": plan["login"], "agent_id": plan["agent_id"]}

    root = ctk.CTk()
    root.geometry("1280x800")
    shell = RipShell(root, lambda: dict(source), lambda focus="": None, launcher=launcher, lobby=lobby)
    try:
        shell.build()
        shell._apply(build_overview(source), "", build_computers(source), source)
        shell.show("computers")
        root.update()
        page = shell._computers_page
        page.open_agent("pc1")
        root.update()
        row = next(iter(page._rows.values()))
        assert row.button.cget("text") == "Запустить"
        assert row.lobby_button.cget("text") == "Подготовить лобби"
        row.lobby_button.invoke()
        row.lobby_button.invoke()
        for _ in range(40):
            root.update()
            if lobbies:
                break
            time.sleep(0.02)
        assert len(lobbies) == 1
        assert launches == []
        assert lobbies[0]["agent_id"] == "pc1" and lobbies[0]["login"] == LOGIN
        assert "password" not in lobbies[0]
        for _ in range(40):
            root.update()
            if page._lobby_overlay.get(f"pc1:{LOGIN.lower()}", ("", ""))[0] == "Лобби готово":
                break
            time.sleep(0.02)
        assert next(iter(page._rows.values())).lobby.cget("text") == "Лобби готово"
        page.show_launch_result("pc1", {
            "status": "error", "login": LOGIN,
            "error": "Состояние Steam неизвестно. Запуск отменён.",
        })
        root.update()
        row = next(iter(page._rows.values()))
        assert "неизвестно" in row.status.cget("text").lower() or row.status.cget("text") == "Состояние неизвестно"
        assert row.lobby.cget("text") == "Лобби готово"
    finally:
        shell.shutdown()
        if root.winfo_exists():
            root.destroy()
