"""CS2 windowed 1280×720 on the account-launch command. No real Steam or CS2."""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from config.schema import AppConfig
from core.wingman_fleet.account_launch import LaunchMailbox
from modules.fleet_agent.service import AgentService
from modules.launcher.cs2 import build_cs2_attach_command, build_cs2_command, launch_cs2_attached
from modules.launcher.options import get_cs2_launch_argv, with_windowed_client
from modules.ui_nav import window as ui_window
from tests.test_fleet_account_launch import LOGIN, OTHER, _ready, _run, _view
from tests.test_fleet_lobby_coords import _ready as lobby_ready
from tests.test_fleet_lobby_coords import _run as lobby_run


def _steam(tmp_path: Path) -> AppConfig:
    steam = tmp_path / "steam.exe"
    steam.write_bytes(b"")
    return AppConfig(steam_path=str(steam), cs2_vac_safe_launch=True)


def test_attach_launch_passes_windowed_1280x720_to_cs2(tmp_path, monkeypatch):
    cfg = _steam(tmp_path)
    command = build_cs2_attach_command(cfg)
    assert command[1:3] == ["-applaunch", "730"]
    assert command[3:] == ["-console", "-windowed", "-w", "1280", "-h", "720"]
    monkeypatch.setattr("modules.launcher.cs2._require_windows", lambda: None)
    with patch("modules.launcher.cs2.subprocess.Popen") as popen:
        popen.return_value.poll.return_value = None
        launch_cs2_attached(cfg)
    assert popen.call_count == 1
    assert popen.call_args.args[0] == command


def test_existing_launch_options_stay_and_are_not_duplicated():
    existing = get_cs2_launch_argv(vac_safe=False)
    merged = with_windowed_client(existing)
    assert "-novid" in merged and "-swapcores" in merged and "-console" not in existing
    assert merged.count("-windowed") == 1
    assert merged.count("-w") == 1 and merged.count("-h") == 1
    assert merged[merged.index("-w") + 1] == "1280"
    assert merged[merged.index("-h") + 1] == "720"
    crowded = with_windowed_client([
        "-console", "-windowed", "-w", "1920", "-h", "1080", "-fullscreen",
        "-w1280", "-h720", "-width", "800", "-height", "600", "-novid",
    ])
    assert crowded == ["-console", "-windowed", "-novid", "-w", "1280", "-h", "720"]


def test_account_identity_is_not_placed_on_the_cs2_command(tmp_path):
    command = build_cs2_attach_command(_steam(tmp_path))
    text = " ".join(command).lower()
    assert LOGIN not in text and "-login" not in command
    other, started, signed = _run([
        _view(steam=True, identity="steam_local", account_name=OTHER, age=0, auth_window="main"),
    ])
    assert started == [] and signed == []
    assert other["status"] == "other"
    matched, started_ok, _signed = _run([
        _ready(),
        _ready(),
        _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main"),
    ], client_size=lambda: (1280, 720))
    assert ("cs2.exe",) in started_ok
    assert matched["login"] == LOGIN
    assert matched["status"] == "ready"


def test_client_area_1280x720_is_ready_and_other_sizes_are_not(monkeypatch):
    monkeypatch.setattr(ui_window, "_require_windows", lambda: None)
    fake = SimpleNamespace(
        IsWindow=lambda _hwnd: True,
        GetClientRect=lambda _hwnd: (0, 0, 1280, 720),
        GetWindowRect=lambda _hwnd: (_ for _ in ()).throw(AssertionError("outer frame")),
    )
    monkeypatch.setitem(sys.modules, "win32gui", fake)
    assert ui_window.client_size(42) == (1280, 720)
    monkeypatch.setattr(ui_window, "find_cs2_hwnd", lambda: 42)
    assert AgentService._cs2_client_size(SimpleNamespace()) == (1280, 720)

    waiting = _ready()
    matched = _view(steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main")
    ready, started, _signed = _run([waiting, waiting, matched], client_size=lambda: (1280, 720))
    assert ready["status"] == "ready" and ready["error"] == ""
    assert started.count(("cs2.exe",)) == 1

    wide, _started, _signed = _run([waiting, waiting, matched], client_size=lambda: (1920, 1080))
    assert wide["status"] == "steam" and wide["status"] != "error"
    assert wide["error"] == "Разрешение не подтверждено. Клиент CS2 1920×1080, нужно 1280×720."

    short, _started, _signed = _run([waiting, waiting, matched], client_size=lambda: (1280, 719))
    assert short["status"] == "steam"
    assert short["error"] == "Разрешение не подтверждено. Клиент CS2 1280×719, нужно 1280×720."

    missing, _started, _signed = _run([waiting, waiting, matched], client_size=lambda: None)
    assert missing["status"] == "steam"
    assert missing["error"] == "Разрешение не подтверждено. Размер окна CS2 не получен."


def test_wrong_client_size_does_not_click_lobby_coordinates():
    for size in ((1920, 1080), (1280, 719)):
        result, clicks, esc, _found = lobby_run(lobby_ready(size=size))
        assert clicks == []
        assert esc == []
        assert result["ready"] is False
        assert "1280×720" in result["error"]


def test_repeat_launch_does_not_start_a_second_cs2_process():
    running = _view(
        steam=True, identity="steam_local", account_name=LOGIN, age=0, auth_window="main", cs2=True,
    )
    first, started, _signed = _run([running], client_size=lambda: (1280, 720))
    assert started == []
    assert first["status"] == "already"
    second, started_again, _signed = _run([running], client_size=lambda: (1920, 1080))
    assert started_again == []
    assert second["status"] == "steam"
    assert "1920×1080" in second["error"]


def test_resolution_result_stays_separate_in_the_launch_status():
    box = LaunchMailbox()
    held = {}
    thread = threading.Thread(target=lambda: held.update(body=box.request(
        {"operation_id": "size", "agent_id": "pc1", "login": LOGIN}, reachable=True, wait_sec=1,
    )))
    thread.start()
    thread.join(0.05)
    message = "Разрешение не подтверждено. Клиент CS2 1920×1080, нужно 1280×720."
    box.complete("pc1", {"operation_id": "size", "login": LOGIN, "status": "steam", "error": message})
    thread.join(1)
    assert held["body"]["status"] == "steam"
    assert held["body"]["ok"] is False
    assert held["body"]["error"] == message


def test_farm_launch_command_does_not_gain_the_account_window_size(tmp_path):
    win64 = tmp_path / "CS2" / "game" / "bin" / "win64"
    cfg_dir = tmp_path / "CS2" / "game" / "csgo" / "cfg"
    win64.mkdir(parents=True)
    cfg_dir.mkdir(parents=True)
    exe = win64 / "cs2.exe"
    exe.write_bytes(b"")
    steam = tmp_path / "steam.exe"
    steam.write_bytes(b"")
    cfg = AppConfig(
        steam_path=str(steam), cs2_path=str(exe), cs_resolution="360x270", cs2_vac_safe_launch=True,
    )
    command = build_cs2_command(cfg)
    assert "-w" not in command and "-windowed" not in command
    assert "+exec" in command
