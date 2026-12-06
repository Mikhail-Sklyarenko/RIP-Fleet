"""Catalog binding and the first pair. Every database here is temporary."""
from __future__ import annotations

import pytest

from core.wingman_fleet import PROTOCOL_VERSION
from core.wingman_fleet.account_api import catalog_commands_for_agent, handle_account_request, publish_pair_slots
from core.wingman_fleet.account_bind import bind_decision, perform_catalog_command, register_decision
from core.wingman_fleet.accounts import CatalogError
from core.wingman_fleet.assignments import AssignmentBook, AssignmentError
from core.wingman_fleet.models import Identity
from core.wingman_fleet.roster import FleetRoster
from core.wingman_fleet.store import FleetStore
from modules.fleet_accounts.catalog import AccountCatalog
from modules.fleet_agent.identity import SteamIdentity

STEAM = "76561198000000010"
OTHER = "76561198000000011"


def _book(tmp_path) -> AssignmentBook:
    store = FleetStore(tmp_path / "c.db")
    book = AssignmentBook(store, clock=lambda: 100.0)
    for index, steam in ((1, STEAM), (2, OTHER)):
        agent = f"pc{index}"
        book.register_agent(agent, f"token-{agent}")
        book.remember_catalog(agent, {
            "agent_id": agent, "catalog_revision": 3,
            "accounts": [{
                "local_account_id": f"acc-{index}", "steam_id64": steam, "display_name": agent,
                "enabled": True, "binding_status": "manually_bound", "availability_status": "available",
            }],
        })
        book.note_presence(agent, protocol=PROTOCOL_VERSION, seen_at=100.0)
    return book


def _pair():
    return [
        {"slot_id": 1, "agent_id": "pc1", "local_account_id": "acc-1", "steam_id64": STEAM, "expected_catalog_revision": 3},
        {"slot_id": 2, "agent_id": "pc2", "local_account_id": "acc-2", "steam_id64": OTHER, "expected_catalog_revision": 3},
    ]


def test_stale_wrong_source_and_ambiguous_rows_are_refused():
    rows = [{"local_account_id": "a", "steam_id64": ""}, {"local_account_id": "b", "steam_id64": ""}]
    assert bind_decision(rows, "", STEAM, "steam_local", 0.2)[0] is False
    assert bind_decision(rows, "missing", STEAM, "steam_local", 0.2)[0] is False
    assert bind_decision(rows, "a", STEAM, "loginusers", 0.2)[0] is False
    assert bind_decision(rows, "a", STEAM, "steam_local", 41032)[0] is False
    assert bind_decision(rows, "a", STEAM, "steam_local", None)[0] is False
    allowed, _reason = bind_decision(rows, "a", STEAM, "gsi", 0.4)
    assert allowed is True
    assert register_decision(rows, STEAM, "steam_local", 0.2)[0] is False
    assert register_decision([], STEAM, "steam_local", 41032)[0] is False
    assert register_decision([], STEAM, "steam_local", 0.2)[0] is True


def test_register_and_rebind_write_only_the_temp_catalog(tmp_path):
    catalog = AccountCatalog(tmp_path / "catalog.db", agent_id="pc2")
    try:
        measured = SteamIdentity(Identity.STEAM_LOCAL, STEAM)
        assert perform_catalog_command(catalog, measured, "register_account", {"steam_id64": STEAM}) == "registered"
        row = catalog.accounts()[0]
        assert row["steam_id64"] == STEAM
        assert row["binding_status"] == "verified"
        assert perform_catalog_command(catalog, measured, "register_account", {"steam_id64": STEAM}) == "registered"
        assert len(catalog.accounts()) == 1
        with pytest.raises(CatalogError):
            perform_catalog_command(catalog, SteamIdentity(Identity.STEAM_LOCAL, OTHER), "bind_account", {
                "local_account_id": row["local_account_id"], "steam_id64": OTHER,
            })
        assert perform_catalog_command(catalog, SteamIdentity(Identity.STEAM_LOCAL, OTHER), "bind_account", {
            "local_account_id": row["local_account_id"], "steam_id64": OTHER, "confirm_rebind": True,
        }) == "bound"
        again = SteamIdentity(Identity.STEAM_LOCAL, OTHER)
        assert perform_catalog_command(catalog, again, "bind_account", {
            "local_account_id": row["local_account_id"], "steam_id64": OTHER,
        }) == "bound"
    finally:
        catalog.close()


def test_pair_saves_without_pc3_and_the_fleet_rule_stays(tmp_path):
    book = _book(tmp_path)
    links = {"pc1": "healthy", "pc2": "healthy"}
    code, body = handle_account_request(book, {
        "action": "prepare_pair", "operation_id": "op-1", "selections": _pair(), "links": links,
    })
    assert code == 200 and body["saved"] is False
    prep = body["preparation_id"]
    assert handle_account_request(book, {
        "action": "prepare_pair", "operation_id": "op-1", "selections": _pair(), "links": links,
    })[1]["preparation_id"] == prep
    with pytest.raises(AssignmentError):
        book.draft_pair([{**_pair()[0], "steam_id64": OTHER}, _pair()[1]], links=links, operation_id="op-1")
    book.note_prepare(prep, "pc1", ok=True)
    assert book.note_prepare(prep, "pc2", ok=True) == "prepared"
    committed = handle_account_request(book, {"action": "commit_pair", "operation_id": "op-1", "preparation_id": prep})
    assert committed[1]["saved"] is False
    assert committed[1]["queued"] is True
    book.note_commit(prep, "pc1", ok=True, generation=1)
    assert handle_account_request(book, {"action": "status", "operation_id": "op-1"})[1]["saved"] is False
    book.note_commit(prep, "pc2", ok=True, generation=1)
    assert handle_account_request(book, {"action": "status", "operation_id": "op-1"})[1]["saved"] is True
    for agent, steam in (("pc1", STEAM), ("pc2", OTHER)):
        book.note_identity(prep, agent, steam, now=100.0, fresh=True, source="steam_local")
    assert book.ready(prep) is False
    with pytest.raises(AssignmentError, match="four"):
        book.draft(_pair(), links=links)
    roster = FleetRoster(token="temp")
    publish_pair_slots(roster, [
        {"slot_id": 1, "agent_id": "pc1", "steam_id64": STEAM, "display_name": "pc1", "friend_code": "", "party_code": ""},
        {"slot_id": 2, "agent_id": "pc2", "steam_id64": OTHER, "display_name": "pc2", "friend_code": "", "party_code": ""},
    ])
    roster.save(tmp_path / "roster.json")
    loaded = FleetRoster.load(tmp_path / "roster.json")
    assert loaded.slots[1]["agent_id"] == "pc1"
    assert loaded.slots[2]["steam_id64"] == OTHER
    assert 3 not in loaded.slots and 4 not in loaded.slots
    failed = handle_account_request(book, {"action": "commit_pair", "operation_id": "missing", "preparation_id": "nope"})
    assert failed[1]["saved"] is False
    assert book.expire_operation("op-1", now=1000.0, deadline_sec=240.0) == "committed"
    book.store.close()
    restored = AssignmentBook(FleetStore(tmp_path / "c.db"), clock=lambda: 100.0)
    assert handle_account_request(restored, {"action": "status", "operation_id": "op-1"})[1]["saved"] is True
    restored.store.close()


def test_timeout_can_be_replaced_and_release_waits_for_both(tmp_path):
    book = _book(tmp_path)
    links = {"pc1": "healthy", "pc2": "healthy"}
    prep = book.draft_pair(_pair(), links=links, operation_id="slow")
    assert book.expire_operation("slow", now=100.0, deadline_sec=240.0) == "draft"
    assert book.expire_operation("slow", now=400.0, deadline_sec=240.0) == "failed"
    replacement = book.draft_pair(_pair(), links=links, operation_id="again")
    assert replacement != prep
    book.begin_prepare(replacement, links)
    book.note_prepare(replacement, "pc1", ok=True)
    book.note_prepare(replacement, "pc2", ok=True)
    book.decide_commit(replacement, run_id="again")
    state = book.begin_release(replacement)
    assert state == "aborting"
    book.note_release(replacement, "pc1", ok=True)
    assert book.note_release(replacement, "pc2", ok=True) == "released"
    book.store.close()


def test_one_agent_ack_is_not_saved_and_survives_reopen(tmp_path):
    book = _book(tmp_path)
    links = {"pc1": "healthy", "pc2": "healthy"}
    prep = book.draft_pair(_pair(), links=links, operation_id="live")
    book.begin_prepare(prep, links)
    book.note_prepare(prep, "pc1", ok=True)
    book.note_prepare(prep, "pc2", ok=True)
    book.decide_commit(prep, run_id="live")
    book.note_commit(prep, "pc1", ok=True, generation=1)
    book.note_commit(prep, "pc2", ok=False, generation=1, detail="disk full")
    failed = handle_account_request(book, {"action": "status", "operation_id": "live"})[1]
    assert failed["saved"] is False
    assert failed["status"] == "reconcile_required"
    path = tmp_path / "c.db"
    book.store.close()
    restored = AssignmentBook(FleetStore(path), clock=lambda: 100.0)
    again = handle_account_request(restored, {"action": "status", "operation_id": "live"})[1]
    assert again["saved"] is False
    assert again["status"] == "reconcile_required"
    restored.store.close()


def test_catalog_commands_stay_on_their_agent_until_it_advertises(tmp_path):
    book = _book(tmp_path)
    code, body = handle_account_request(book, {
        "action": "register", "operation_id": "reg-1", "agent_id": "pc2", "steam_id64": OTHER,
    })
    assert code == 200 and body["saved"] is False
    assert catalog_commands_for_agent(book.store, "pc1", advertised=True) == []
    assert catalog_commands_for_agent(book.store, "pc2", advertised=False) == []
    delivered = catalog_commands_for_agent(book.store, "pc2", advertised=True)
    assert [item.agent_id for item in delivered] == ["pc2"]
    assert delivered[0].type.value == "register_account"
    book.store.close()


def test_repeating_registration_of_the_same_steam_is_idempotent(tmp_path):
    catalog = AccountCatalog(tmp_path / "catalog.db", agent_id="pc2")
    try:
        measured = SteamIdentity(Identity.STEAM_LOCAL, STEAM)
        assert perform_catalog_command(catalog, measured, "register_account", {"steam_id64": STEAM}) == "registered"
        assert perform_catalog_command(catalog, measured, "register_account", {"steam_id64": STEAM}) == "registered"
        assert len(catalog.accounts()) == 1
    finally:
        catalog.close()
