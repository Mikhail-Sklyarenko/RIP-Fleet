"""Certificate files, SAN checks, and headless enrollment. No live coordinator."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.roster import FleetRoster
from core.wingman_fleet.server import FleetServer
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.credentials import CredentialError, claim_enrollment
from modules.fleet_agent.tls_cert import (
    certificate_ip_sans, issue_lan_certificate, validate_server_material,
)
from main import build_parser

SECRET = "one-time-code-not-for-argv"


def _sids(path: Path) -> set[str]:
    import win32security
    descriptor = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
    dacl = descriptor.GetSecurityDescriptorDacl()
    found = set()
    for index in range(dacl.GetAceCount()):
        sid = dacl.GetAce(index)[2]
        found.add(win32security.ConvertSidToStringSid(sid))
    return found


def test_certificate_is_private_and_is_not_replaced(tmp_path):
    folder = tmp_path / "tls"
    files = issue_lan_certificate(folder, "192.0.2.10")
    validate_server_material(files["cert"], files["key"], files["ca"], "https://192.0.2.10:8790")
    before = files["key"].read_bytes()
    with pytest.raises(FileExistsError):
        issue_lan_certificate(folder, "192.0.2.10")
    assert files["key"].read_bytes() == before
    import win32security
    user, _, _ = win32security.LookupAccountName(None, os.environ["USERNAME"])
    allowed = {win32security.ConvertSidToStringSid(user), "S-1-5-18"}
    for path in (files["key"], files["ca_key"], folder):
        present = _sids(path)
        assert present <= allowed
        assert "S-1-5-18" in present


def test_a_failed_write_leaves_no_partial_pair(tmp_path, monkeypatch):
    real = Path.write_bytes
    calls = {"n": 0}

    def fail(self, data):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", fail)
    with pytest.raises(OSError):
        issue_lan_certificate(tmp_path / "tls", "192.0.2.10")
    left = list((tmp_path / "tls").rglob("*"))
    assert left == []


def test_wrong_ip_key_and_ca_are_rejected(tmp_path):
    good = issue_lan_certificate(tmp_path / "good", "127.0.0.1")
    other = issue_lan_certificate(tmp_path / "other", "192.0.2.10")
    with pytest.raises(ValueError, match="coordinator address"):
        validate_server_material(good["cert"], good["key"], good["ca"], "https://192.0.2.10:8790")
    with pytest.raises(ValueError, match="private key"):
        validate_server_material(good["cert"], other["key"], good["ca"], "https://127.0.0.1:8790")
    with pytest.raises(ValueError, match="configured CA"):
        validate_server_material(good["cert"], good["key"], other["ca"], "https://127.0.0.1:8790")
    assert certificate_ip_sans(other["cert"]) == {"192.0.2.10"}


def test_enrollment_code_is_one_time_and_not_an_argument(tmp_path):
    parser = build_parser()
    args = parser.parse_args(["--fleet-enroll"])
    assert args.fleet_enroll is True and args.fleet_issue_code is False
    with pytest.raises(SystemExit):
        parser.parse_args(["--fleet-enroll", SECRET])
    files = issue_lan_certificate(tmp_path / "tls", "127.0.0.1")
    store = FleetStore(tmp_path / "c.db")
    coord = Coordinator(store, token="t" * 32, operator_token="o" * 32, clock=lambda: 10.0)
    book = AssignmentBook(store, clock=lambda: 10.0)
    coord.assignments = book
    server = FleetServer(coord, host="127.0.0.1", port=0)
    server.enable_tls(str(files["cert"]), str(files["key"]))
    server.start()
    url = f"https://127.0.0.1:{server.port}"
    try:
        code = book.open_enrollment("pc2")
        with pytest.raises(CredentialError) as bad:
            claim_enrollment(url, "pc2", SECRET, ca_file=str(files["ca"]))
        assert SECRET not in str(bad.value)
        token, generation = claim_enrollment(url, "pc2", code, ca_file=str(files["ca"]))
        assert generation == 1 and token
        with pytest.raises(CredentialError):
            claim_enrollment(url, "pc2", code, ca_file=str(files["ca"]))
        book.revoke_agent("pc2")
        replacement = book.open_enrollment("pc2")
        second, generation = claim_enrollment(url, "pc2", replacement, ca_file=str(files["ca"]))
        assert second != token and generation == 2
        with pytest.raises(CredentialError):
            claim_enrollment(url, "pc2", code, ca_file=str(files["ca"]))
    finally:
        server.stop()
        store.close()


def test_coordinator_rejects_the_wrong_address_and_advertises_the_san(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    files = issue_lan_certificate(tmp_path / "tls", "127.0.0.1")
    other = issue_lan_certificate(tmp_path / "other", "192.0.2.10")
    cfg = SimpleNamespace(
        wingman_fleet_transport="secure_lan", wingman_fleet_token="t" * 32,
        wingman_fleet_url="https://127.0.0.1:8790", wingman_fleet_port=8790,
        wingman_fleet_tls_cert=str(files["cert"]), wingman_fleet_tls_key=str(files["key"]),
        wingman_fleet_tls_ca=str(other["ca"]),
    )
    monkeypatch.setattr("modules.fleet_agent.host.load_config", lambda: cfg)
    from modules.fleet_agent.host import FleetHost
    with pytest.raises(RuntimeError, match="configured CA"):
        FleetHost().start_coordinator()
    cfg.wingman_fleet_tls_ca = str(files["ca"])
    cfg.wingman_fleet_url = "https://192.0.2.10:8790"
    with pytest.raises(RuntimeError, match="coordinator address"):
        FleetHost().start_coordinator()
    cfg.wingman_fleet_url = "https://127.0.0.1:8790"
    seen: dict[str, str] = {}

    class _Server:
        def __init__(self, *_args, **_kwargs):
            self.port = 8790
            self.tls = True

        def start(self, certfile="", keyfile=""):
            seen["cert"] = certfile
            return self

    monkeypatch.setattr("modules.fleet_agent.host.FleetServer", _Server)
    started = FleetHost().start_coordinator()
    assert started["url"] == "https://127.0.0.1:8790"
    assert "token" not in started
    assert seen["cert"] == str(files["cert"])


def test_slot_code_is_returned_and_not_logged(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    from modules.fleet_agent.host import FleetHost
    roster = FleetRoster(token="t" * 32)
    roster.set_slot(2, agent_id="pc2", steam_id64="76561197960265730", display_name="Bravo")
    roster.save(tmp_path / "wingman_fleet.json")
    logs: list[str] = []
    host = FleetHost(log=logs.append)
    code = host.issue_enrollment_code(2)
    assert code and all(code not in line for line in logs)
    assert any("не записан" in line for line in logs)
