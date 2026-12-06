"""Clipboard enrollment stays off the command line and off the network until the code fits."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.server import FleetServer
from core.wingman_fleet.store import FleetStore
from main import build_parser
from modules.fleet_agent.credentials import load_agent_token
from modules.fleet_agent.enroll_code import (
    EnrollmentCodeError, enroll_from_clipboard, main_check, normalize_enrollment_code,
)
from modules.fleet_agent.host import FleetHost
from modules.fleet_agent.tls_cert import issue_lan_certificate

GOOD = "0123456789abcdef0123456789abcdef"
SECRET_TOKEN = "fleet-token-not-for-enrollment-logs"


def test_only_a_32_character_hex_code_is_accepted():
    assert normalize_enrollment_code(GOOD) == GOOD
    assert normalize_enrollment_code(f"  {GOOD}\r\n") == GOOD
    for bad in ("a", GOOD[:30], GOOD + "a", GOOD[:-1] + "g", "G" * 32, "код-не-из-hex-символов-32симв", ""):
        with pytest.raises(EnrollmentCodeError) as caught:
            normalize_enrollment_code(bad)
        if bad:
            assert bad not in str(caught.value)
        assert GOOD not in str(caught.value)


def test_bad_clipboard_never_calls_the_agent_or_the_network():
    calls: list[str] = []

    class Host:
        def claim_agent(self, code: str) -> str:
            calls.append(code)
            return "pc2"

    cleared: list[str] = []

    def clear() -> None:
        cleared.append("cleared")

    with pytest.raises(EnrollmentCodeError, match="пуст"):
        enroll_from_clipboard(Host(), read_text=lambda: "", clear_text=clear)
    with pytest.raises(EnrollmentCodeError, match="не подходит"):
        enroll_from_clipboard(Host(), read_text=lambda: "zz", clear_text=clear)
    with pytest.raises(EnrollmentCodeError, match="не подходит"):
        enroll_from_clipboard(Host(), read_text=lambda: GOOD[:30], clear_text=clear)
    assert calls == []
    assert cleared == ["cleared", "cleared", "cleared"]


def test_claim_refuses_a_bad_code_before_the_network(monkeypatch):
    calls: list[str] = []

    def explode(*_args, **_kwargs):
        calls.append("network")
        raise AssertionError("network")

    monkeypatch.setattr("modules.fleet_agent.credentials.claim_enrollment", explode)
    host = FleetHost(log=calls.append)
    for bad in ("a", GOOD[:30], GOOD + "a", GOOD[:-1] + "g", ""):
        with pytest.raises(EnrollmentCodeError):
            host.claim_agent(bad)
    assert "network" not in calls
    assert all(GOOD not in line for line in calls)


def test_parser_has_no_place_for_the_code():
    args = build_parser().parse_args(["--fleet-enroll-clipboard"])
    assert args.fleet_enroll_clipboard is True
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--fleet-enroll-clipboard", GOOD])
    command = [sys.executable, "main.py", "--fleet-enroll-clipboard"]
    assert GOOD not in command
    assert all(not item.startswith("http") for item in command)
    assert "FLEET_ENROLL_CODE" not in os.environ


def test_successful_clipboard_enrollment_stores_dpapi_and_hides_the_code(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    files = issue_lan_certificate(tmp_path / "tls", "127.0.0.1")
    store = FleetStore(tmp_path / "c.db")
    coord = Coordinator(store, token=SECRET_TOKEN, operator_token="o" * 32, clock=lambda: 10.0)
    book = AssignmentBook(store, clock=lambda: 10.0)
    coord.assignments = book
    server = FleetServer(coord, host="127.0.0.1", port=0)
    server.enable_tls(str(files["cert"]), str(files["key"]))
    server.start()
    try:
        code = book.open_enrollment("pc2")
        from config.loader import ensure_config, save_config
        from config.schema import FleetRole, FleetTransportMode
        cfg = ensure_config()
        save_config(cfg.model_copy(update={
            "wingman_fleet_role": FleetRole.AGENT,
            "wingman_fleet_transport": FleetTransportMode.SECURE_LAN,
            "wingman_fleet_url": f"https://127.0.0.1:{server.port}",
            "wingman_fleet_agent_id": "pc2",
            "wingman_fleet_token": SECRET_TOKEN,
            "wingman_fleet_tls_ca": str(files["ca"]),
            "wingman_fleet_tls_cert": "",
            "wingman_fleet_tls_key": "",
        }))
        assert main_check() == 0
        visible = capsys.readouterr().out
        assert SECRET_TOKEN not in visible and code not in visible
        logs: list[str] = []
        cleared: list[bool] = []
        host = FleetHost(log=logs.append)
        agent_id = enroll_from_clipboard(
            host, read_text=lambda: code + "\n", clear_text=lambda: cleared.append(True),
        )
        assert agent_id == "pc2" and cleared == [True]
        assert all(code not in line and SECRET_TOKEN not in line for line in logs)
        from config.paths import get_agent_token_path
        path = get_agent_token_path("pc2")
        stored = path.read_bytes()
        assert code.encode() not in stored and SECRET_TOKEN.encode() not in stored
        token = load_agent_token(path)
        assert token and code not in token and SECRET_TOKEN not in token
    finally:
        server.stop()
        store.close()


def test_windows_clipboard_roundtrip_clears_only_the_current_contents():
    from modules.fleet_agent.enroll_code import clear_clipboard_text, read_clipboard_text
    previous = read_clipboard_text()
    try:
        _write_clipboard(GOOD)
        seen: dict[str, str] = {}

        class Host:
            def claim_agent(self, code: str) -> str:
                seen["code"] = code
                return "pc2"

        assert enroll_from_clipboard(Host()) == "pc2"
        assert seen["code"] == GOOD
        assert read_clipboard_text() == ""
    finally:
        if previous:
            _write_clipboard(previous)
        else:
            clear_clipboard_text()


def _write_clipboard(text: str) -> None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    assert user32.OpenClipboard(None)
    try:
        assert user32.EmptyClipboard()
        encoded = (text + "\0").encode("utf-16-le")
        handle = kernel32.GlobalAlloc(0x0002, len(encoded))
        assert handle
        locked = kernel32.GlobalLock(handle)
        ctypes.memmove(locked, encoded, len(encoded))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(13, handle):
            kernel32.GlobalFree(handle)
            raise AssertionError("clipboard write failed")
    finally:
        user32.CloseClipboard()


def test_script_does_not_pass_the_code():
    script = Path(__file__).resolve().parents[1] / "scripts" / "pc02" / "Enroll-PC02.ps1"
    text = script.read_text(encoding="utf-8-sig")
    assert "--fleet-enroll-clipboard" in text
    assert "Get-Clipboard" not in text
    assert "Set-Clipboard" not in text
    assert GOOD not in text
    assert "$env:" not in text
