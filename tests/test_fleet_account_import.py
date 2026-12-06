"""Account import stays on the selected computer. Every secret here is a fixture."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from core.wingman_fleet.account_import import ImportMailbox
from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.models import Observation, to_dict
from core.wingman_fleet.store import FleetStore
from modules.fleet_accounts.catalog import AccountCatalog
from modules.fleet_agent.account_import import apply_account_import
from modules.vault.crypto import decrypt
from modules.vault.mafile import parse_mafile
from panel.rip.directory import build_directory

FIXTURE = Path(__file__).parent / "fixtures" / "sample_mafile.json"
TOKEN = "t" * 32
PASSWORD = "not-a-real-password"
OTHER_PASSWORD = "second-fixture-password"


def _bundle(operation: str, login: str = "test_user") -> dict:
    account_name, shared, identity = parse_mafile(FIXTURE)
    return {
        "operation_id": operation,
        "login": login,
        "password": PASSWORD,
        "shared_secret": shared,
        "identity_secret": identity,
        "account_name": account_name if login == account_name else login,
    }


def _paths(root: Path) -> dict:
    return {
        "vault_path": root / "vault.enc",
        "index_path": root / "accounts.index.json",
        "key_path": root / ".vault_key",
    }


def _catalog(root: Path, agent_id: str) -> AccountCatalog:
    return AccountCatalog(root / "catalog.db", agent_id=agent_id)


def _saved(root: Path, agent_id: str, operation: str, login: str = "test_user") -> dict:
    catalog = _catalog(root, agent_id)
    try:
        return apply_account_import(catalog, _bundle(operation, login), **_paths(root))
    finally:
        catalog.close()


def test_two_accounts_stay_on_their_own_computers_and_survive_reopen(tmp_path):
    pc1, pc2 = tmp_path / "pc1", tmp_path / "pc2"
    first = _saved(pc2, "pc2", "op-pc2-a")
    assert first["saved"] is True and first["login"] == "test_user"
    second_bundle = _bundle("op-pc2-b", "test_user")
    second_bundle["login"] = "other_login"
    second_bundle["account_name"] = "other_login"
    second_bundle["password"] = OTHER_PASSWORD
    catalog = _catalog(pc2, "pc2")
    try:
        refused = apply_account_import(catalog, _bundle("op-pc2-a"), **_paths(pc2))
        assert refused["saved"] is True and len(catalog.accounts()) == 1
        other = apply_account_import(catalog, second_bundle, **_paths(pc2))
        assert other["saved"] is True
        assert [row["login"] for row in catalog.accounts()] == ["other_login", "test_user"]
    finally:
        catalog.close()
    again = _catalog(pc2, "pc2")
    try:
        assert [row["login"] for row in again.accounts()] == ["other_login", "test_user"]
        assert again.import_login("op-pc2-a") == "test_user"
    finally:
        again.close()
    pc1_result = _saved(pc1, "pc1", "op-pc1")
    assert pc1_result["saved"] is True
    left = _catalog(pc1, "pc1")
    right = _catalog(pc2, "pc2")
    try:
        assert [row["login"] for row in left.accounts()] == ["test_user"]
        assert "other_login" not in {row["login"] for row in left.accounts()}
        assert "other_login" in {row["login"] for row in right.accounts()}
    finally:
        left.close()
        right.close()
    text = (pc2 / "catalog.db").read_bytes().decode("latin1", errors="ignore")
    assert PASSWORD not in text and "shared_secret" not in text
    encrypted = (pc2 / "vault.enc").read_bytes()
    assert PASSWORD.encode() not in encrypted
    opened = decrypt(encrypted, key_path=pc2 / ".vault_key").decode()
    assert PASSWORD in opened and OTHER_PASSWORD in opened


def test_duplicate_login_is_not_a_second_row(tmp_path):
    root = tmp_path / "pc2"
    assert _saved(root, "pc2", "op-1")["saved"] is True
    catalog = _catalog(root, "pc2")
    try:
        again = apply_account_import(catalog, _bundle("op-2"), **_paths(root))
        assert again["saved"] is False
        assert "уже сохранён" in again["error"]
        assert len(catalog.accounts()) == 1
    finally:
        catalog.close()


def test_missing_vault_is_created_and_a_bad_key_is_refused(tmp_path):
    root = tmp_path / "new"
    result = _saved(root, "pc2", "op-new")
    assert result["saved"] is True
    assert (root / "vault.enc").is_file() and (root / ".vault_key").is_file()
    broken = tmp_path / "broken"
    assert _saved(broken, "pc2", "op-broken")["saved"] is True
    (broken / ".vault_key").write_bytes(b"not-the-original-key")
    catalog = _catalog(broken, "pc2")
    try:
        refused = apply_account_import(catalog, _bundle("op-other", "test_user"), **_paths(broken))
        assert refused["saved"] is False
        assert refused["error"] == "Защищённое хранилище недоступно."
        assert [row["login"] for row in catalog.accounts()] == ["test_user"]
    finally:
        catalog.close()


def test_mailbox_reaches_only_the_selected_agent_and_hides_secrets():
    box = ImportMailbox()
    offline = box.request({**_bundle("off"), "agent_id": "pc2"}, reachable=False, wait_sec=0.01)
    assert offline["saved"] is False and offline["error"] == "Компьютер не в сети."
    assert "password" not in offline
    held = {}

    def wait() -> None:
        held["body"] = box.request({**_bundle("op-1"), "agent_id": "pc2"}, reachable=True, wait_sec=1)

    thread = threading.Thread(target=wait)
    thread.start()
    for _ in range(50):
        bundle = box.offer("pc2")
        if bundle:
            break
        thread.join(0.02)
    assert bundle["password"] == PASSWORD
    assert box.offer("pc1") is None
    box.complete("pc1", {"operation_id": "op-1", "saved": True, "login": "test_user"})
    box.complete("pc2", {"operation_id": "op-1", "saved": False, "error": "disk failed", "password": PASSWORD})
    thread.join(1)
    assert held["body"]["saved"] is False
    assert PASSWORD not in json.dumps(held["body"])
    replay = box.request({**_bundle("op-1"), "agent_id": "pc2"}, reachable=True, wait_sec=0.05)
    assert replay["saved"] is False


def test_timeout_and_link_loss_do_not_count_as_saved():
    box = ImportMailbox()
    missed = box.request({**_bundle("slow"), "agent_id": "pc2"}, reachable=True, wait_sec=0.05)
    assert missed["saved"] is False
    assert missed["error"] == "Компьютер не подтвердил сохранение."
    assert box.offer("pc2") is None


def test_coordinator_delivers_the_import_without_storing_the_secret(tmp_path):
    logs = []
    store = FleetStore(tmp_path / "coordinator.db")
    coord = Coordinator(store, token=TOKEN, operator_token="o" * 32, clock=lambda: 10.0, log=logs.append)
    book = AssignmentBook(store, clock=lambda: 10.0)
    coord.assignments = book
    book.register_agent("pc2", "agent-secret")
    root = tmp_path / "pc2"
    catalog = _catalog(root, "pc2")
    beat = {
        "token": TOKEN, "boot_id": "boot", "agent_token": "agent-secret",
        "process_generation": 1, "registration_generation": 1, "account_import": True,
    }
    try:
        code, _resp = coord.handle_heartbeat({**beat, "observation": to_dict(Observation("pc2", 1))})
        assert code == 200 and coord.agent_reachable("pc2")
        held = {}

        def wait() -> None:
            held["body"] = coord.imports.request(
                {**_bundle("op-live"), "agent_id": "pc2"}, reachable=True, wait_sec=2,
            )

        thread = threading.Thread(target=wait)
        thread.start()
        thread.join(0.1)
        bundle = None
        for sequence in (2, 3, 4):
            code, resp = coord.handle_heartbeat({
                **beat, "observation": to_dict(Observation("pc2", sequence)),
            })
            assert code == 200
            if resp.get("account_import"):
                bundle = resp["account_import"]
                break
            thread.join(0.05)
        assert bundle is not None and bundle["login"] == "test_user" and bundle["password"] == PASSWORD
        code, other = coord.handle_heartbeat({
            **beat, "agent_token": "agent-secret",
            "observation": to_dict(Observation("pc1", 1)),
        })
        assert code in {200, 403}
        if code == 200:
            assert "account_import" not in other or other.get("account_import", {}).get("login") != "test_user"
        result = apply_account_import(catalog, bundle, **_paths(root))
        code, resp = coord.handle_heartbeat({
            **beat, "observation": to_dict(Observation("pc2", 5)), "import_result": result,
        })
        assert code == 200 and resp.get("import_accepted") == "op-live"
        plain = json.dumps({key: value for key, value in resp.items() if key != "account_import"})
        assert PASSWORD not in plain
        thread.join(2)
        assert held["body"]["saved"] is True
        assert PASSWORD not in json.dumps(held["body"])
        stored = store.db.execute("SELECT command_json FROM commands").fetchall()
        events = store.db.execute("SELECT detail, data_json FROM events").fetchall()
        assert PASSWORD not in str(stored) and PASSWORD not in str(events) and PASSWORD not in str(logs)
    finally:
        catalog.close()
        store.close()


def test_directory_uses_logins_and_drops_secrets():
    source = {
        "coordinator_running": True,
        "agents": {
            "pc1": {"link": "healthy", "steam_running": True, "cs2_running": False},
            "pc2": {"link": "offline", "steam_running": True, "cs2_running": True},
        },
        "slots": [],
        "catalogs": {
            "pc1": [{"login": "alpha", "display_name": "alpha", "password": PASSWORD}],
            "pc2": [{"login": "bravo", "display_name": "bravo"}],
        },
        "catalog_state": {"pc2": {"vault": "bad_key"}},
    }
    view = build_directory(source)
    assert [card.title for card in view.computers] == ["PC-01", "PC-02"]
    assert view.computers[0].link == "На связи" and view.computers[0].steam == "Steam запущен"
    assert view.computers[0].cs2 == "CS2 не запущен"
    assert view.computers[1].link == "Не в сети" and view.computers[1].steam == ""
    assert view.computers[1].stale is True and view.computers[1].vault == "bad_key"
    assert [(row.login, row.computer, row.status) for row in view.accounts] == [
        ("alpha", "PC-01", "Сохранён"),
        ("bravo", "PC-02", "Данные не обновлены"),
    ]
    assert PASSWORD not in str(view)
