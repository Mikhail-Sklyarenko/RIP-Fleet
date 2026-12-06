"""First-account measurement and unreadable frames. Catalogs and captures are temporary."""
from __future__ import annotations

import pytest
from PIL import Image

from core.wingman_fleet.account_bind import perform_catalog_command
from core.wingman_fleet.accounts import CatalogError
from core.wingman_fleet.lobby_evidence import analyze_lobby_frame
from core.wingman_fleet.models import Identity, Screen
from modules.fleet_accounts.catalog import AccountCatalog
from modules.fleet_agent.identity import STEAMID64_BASE, IdentityProbe
from modules.fleet_agent.observe import _black_frame, read_lobby
from modules.fleet_agent.processes import Cs2ProcessProbe
from modules.fleet_agent.service import AgentService

LOCAL = "76561198000000010"
OTHER = "76561198000000011"
LOCAL_ACCOUNT = int(LOCAL) - STEAMID64_BASE
OTHER_ACCOUNT = int(OTHER) - STEAMID64_BASE


class _Backend:
    """The real probe, with a stand-in registry. No production stub is installed."""

    def __init__(self, expected: str, account_id: int):
        self.expected = expected
        self.identity = IdentityProbe(registry=lambda: (account_id, ""))
        self.calls = 0

    def measure_identity(self):
        self.calls += 1
        return self.identity.probe(expected_steam_id64=self.expected)


def _agent(expected: str, account_id: int) -> tuple[AgentService, _Backend]:
    backend = _Backend(expected, account_id)
    agent = AgentService.__new__(AgentService)
    agent.backend = backend
    agent.cached_steam_id64 = OTHER
    return agent, backend


class _NullExtrema:
    size = (1280, 720)

    def convert(self, _mode):
        return self

    def getextrema(self):
        return None


def test_empty_expected_still_measures_the_local_account():
    agent, backend = _agent("", LOCAL_ACCOUNT)
    found = agent._measure_identity()
    assert backend.calls == 1
    assert found.identity is Identity.STEAM_LOCAL
    assert found.steam_id64 == LOCAL
    assert found.steam_id64 != agent.cached_steam_id64


def test_matching_expected_keeps_the_local_measurement():
    agent, backend = _agent(LOCAL, LOCAL_ACCOUNT)
    found = agent._measure_identity()
    assert backend.calls == 1
    assert found.identity is Identity.STEAM_LOCAL
    assert found.steam_id64 == LOCAL


def test_different_expected_is_a_mismatch_and_not_replaced_by_the_request():
    agent, _backend = _agent(OTHER, LOCAL_ACCOUNT)
    found = agent._measure_identity()
    assert found.identity is Identity.MISMATCH
    assert found.steam_id64 == LOCAL
    assert found.steam_id64 != OTHER


def test_missing_and_malformed_steam_cannot_register(tmp_path):
    agent, backend = _agent("", 0)
    found = agent._measure_identity()
    assert backend.calls == 1
    assert found.identity is Identity.UNCONFIRMED
    assert found.steam_id64 == ""
    catalog = AccountCatalog(tmp_path / "catalog.db", agent_id="pc2")
    try:
        with pytest.raises(CatalogError):
            perform_catalog_command(catalog, found, "register_account", {"steam_id64": LOCAL})
        with pytest.raises(CatalogError):
            perform_catalog_command(
                catalog, type(found)(Identity.STEAM_LOCAL, "12345"), "register_account",
                {"steam_id64": "12345"},
            )
        assert catalog.accounts() == []
    finally:
        catalog.close()


def test_first_register_and_same_account_replay_use_only_the_temp_catalog(tmp_path):
    agent, _backend = _agent("", LOCAL_ACCOUNT)
    found = agent._measure_identity()
    catalog = AccountCatalog(tmp_path / "catalog.db", agent_id="pc2")
    try:
        with pytest.raises(CatalogError):
            perform_catalog_command(catalog, found, "register_account", {"steam_id64": OTHER})
        assert catalog.accounts() == []
        assert perform_catalog_command(
            catalog, found, "register_account", {"steam_id64": found.steam_id64},
        ) == "registered"
        assert perform_catalog_command(
            catalog, found, "register_account", {"steam_id64": LOCAL},
        ) == "registered"
        rows = catalog.accounts()
        assert len(rows) == 1 and rows[0]["steam_id64"] == LOCAL
        with pytest.raises(CatalogError):
            perform_catalog_command(
                catalog, type(found)(Identity.STEAM_LOCAL, OTHER), "register_account",
                {"steam_id64": OTHER},
            )
        assert len(catalog.accounts()) == 1
    finally:
        catalog.close()


def test_zero_frame_and_null_extrema_are_not_black_and_not_a_lobby():
    blank = Image.new("RGB", (0, 0))
    black = Image.new("RGB", (1280, 720), (0, 0, 0))
    assert _black_frame(blank) is False
    assert _black_frame(_NullExtrema()) is False
    assert _black_frame(black) is True
    spec = {"lobby_sensor": {"verified": True, "regions": ["members"]}}
    for image in (blank, _NullExtrema()):
        assert read_lobby(spec, image).members == ()
        evidence = analyze_lobby_frame(image, local_steam_id64=LOCAL, process_token="4242")
        assert evidence.level == "unknown"
        assert evidence.reason == "invalid_frame"
        assert evidence.capture_usable is False
        assert evidence.lobby_key == ""
        assert evidence.member_hints == ()
        assert evidence.source_ok is False


def _backend(tmp_path, monkeypatch, image):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    from config.loader import ensure_config
    ensure_config()
    monkeypatch.setattr("modules.fleet_agent.live.WindowsBackend._install_gsi", lambda self: None)
    monkeypatch.setattr("modules.fleet_agent.live.steam_running", lambda: True)
    monkeypatch.setattr(
        "modules.fleet_agent.live.probe_cs2_process", lambda: Cs2ProcessProbe(True, "4242"),
    )
    from modules.fleet_agent.live import WindowsBackend
    backend = WindowsBackend(agent_id="pc2", capture=lambda: image, clock=lambda: 10.0)
    backend.identity = IdentityProbe(registry=lambda: (LOCAL_ACCOUNT, ""))
    backend.expected = ""
    return backend


def test_a_capture_failure_keeps_the_measured_identity_and_an_unknown_lobby(tmp_path, monkeypatch):
    backend = _backend(tmp_path, monkeypatch, Image.new("RGB", (0, 0)))
    seen = backend.observe()
    assert seen.steam_id64 == LOCAL
    assert seen.identity is Identity.STEAM_LOCAL
    assert seen.screen is Screen.UNKNOWN
    assert seen.lobby.members == ()
    assert seen.lobby_evidence.level == "unknown"
    assert seen.lobby_evidence.capture_usable is False
    assert seen.lobby_evidence.lobby_key == ""
    assert seen.lobby_visual.state == "UNKNOWN"
    assert seen.lobby_visual.capture_usable is False

    def explode(*_args, **_kwargs):
        raise TypeError("cannot unpack non-iterable NoneType object")

    monkeypatch.setattr("modules.fleet_agent.observe.read_lobby", explode)
    failed = backend.observe()
    assert failed.steam_id64 == LOCAL
    assert failed.identity is Identity.STEAM_LOCAL
    assert failed.lobby.members == ()
    assert failed.lobby_evidence.level == "unknown"
    assert failed.lobby_evidence.capture_usable is False


def test_a_raising_capture_still_returns_the_local_measurement(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError("capture failed")

    backend = _backend(tmp_path, monkeypatch, None)
    backend._capture = broken
    seen = backend.observe()
    assert seen.steam_id64 == LOCAL
    assert seen.identity is Identity.STEAM_LOCAL
    assert seen.lobby.members == ()
    assert seen.lobby_evidence.level == "unknown"
    assert seen.lobby_evidence.capture_usable is False
