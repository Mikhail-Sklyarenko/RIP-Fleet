"""Operator requests for catalog binding and the first pair.

These calls use the existing assignment book. They do not open a roster file.
A full four-computer run still goes through AssignmentBook.draft.
"""
from __future__ import annotations

from core.wingman_fleet.assignments import AssignmentError
from core.wingman_fleet.models import Command, CommandType


def handle_account_request(book, payload: dict) -> tuple[int, dict]:
    action = str(payload.get("action") or "")
    try:
        if action == "prepare_pair":
            return _prepare_pair(book, payload)
        if action == "commit_pair":
            return _commit_pair(book, payload)
        if action == "release_pair":
            return _release_pair(book, payload)
        if action in {"bind", "register"}:
            return _enqueue_catalog(book, payload, action)
        if action == "status":
            return 200, operation_status(book, str(payload.get("operation_id") or ""))
        if action == "expire":
            state = book.expire_operation(
                str(payload.get("operation_id") or ""),
                now=float(payload.get("now") or book.clock()),
                deadline_sec=float(payload.get("deadline_sec") or 240.0),
            )
            return 200, {"ok": True, "queued": False, "saved": False, "status": state}
    except AssignmentError as exc:
        return 400, {"ok": False, "queued": False, "saved": False, "error": str(exc)}
    return 400, {"ok": False, "queued": False, "saved": False, "error": "действие не поддерживается"}


def operation_status(book, operation_id: str) -> dict:
    """Saved means both pair agents stored the commit. A coordinator decision alone is not enough."""
    row = book.store.db.execute(
        "SELECT preparation_id, scope FROM preparations WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if row is None:
        return {"ok": False, "queued": False, "saved": False, "error": "операция не найдена"}
    detail = book.status(row["preparation_id"])
    status = str(detail["status"])
    slots = detail["slots"]
    acked = [slot for slot in slots if str(slot["reservation_status"]) == "committed"]
    saved = str(row["scope"] or "") == "pair" and status == "committed" and len(slots) == 2 and len(acked) == 2
    failed = status in {"failed", "aborting", "reconcile_required"}
    waiting = status in {"draft", "validating", "preparing", "committing"} or (status == "committed" and not saved)
    return {
        "ok": True,
        "queued": waiting and not failed,
        "saved": saved,
        "status": status,
        "acknowledged": len(acked),
        "error": "" if not failed else str(detail.get("last_error") or status),
        "preparation_id": row["preparation_id"],
    }


def catalog_commands_for_agent(store, agent_id: str, *, advertised: bool) -> list:
    """Old agents do not advertise catalog_ops, so they never receive an unknown command."""
    if not advertised:
        return []
    return store.pending_catalog_commands(agent_id)


def publish_pair_slots(roster, rows: list[dict]) -> None:
    """Write PC-01 and PC-02 on a roster object. The caller chooses where it is saved."""
    by_slot = {int(row["slot_id"]): row for row in rows}
    if set(by_slot) != {1, 2}:
        raise ValueError("pair publication needs PC-01 and PC-02")
    for slot in (1, 2):
        row = by_slot[slot]
        roster.set_slot(
            slot,
            agent_id=str(row["agent_id"]),
            steam_id64=str(row["steam_id64"]),
            display_name=str(row.get("display_name") or ""),
            friend_code=str(row.get("friend_code") or ""),
            party_code=str(row.get("party_code") or ""),
        )


def _prepare_pair(book, payload: dict) -> tuple[int, dict]:
    operation_id = str(payload.get("operation_id") or "")
    links = payload.get("links") or {}
    preparation_id = book.draft_pair(payload.get("selections") or [], links=links, operation_id=operation_id)
    state = book.status(preparation_id)["status"]
    if state == "draft":
        book.begin_prepare(preparation_id, links)
        book.enqueue(preparation_id, "prepare")
    view = operation_status(book, operation_id)
    view["queued"] = True
    view["saved"] = False
    return 200, view


def _commit_pair(book, payload: dict) -> tuple[int, dict]:
    preparation_id = str(payload.get("preparation_id") or "")
    if not preparation_id:
        operation = operation_status(book, str(payload.get("operation_id") or ""))
        preparation_id = str(operation.get("preparation_id") or "")
    run_id = str(payload.get("run_id") or payload.get("operation_id") or "")
    book.decide_commit(preparation_id, run_id=run_id)
    book.enqueue(preparation_id, "commit")
    return 200, operation_status(book, str(payload.get("operation_id") or ""))


def _release_pair(book, payload: dict) -> tuple[int, dict]:
    preparation_id = str(payload.get("preparation_id") or "")
    state = book.begin_release(preparation_id)
    if state != "released":
        book.enqueue(preparation_id, "release")
    return 200, {"ok": True, "queued": True, "saved": False, "status": state, "error": ""}


def _enqueue_catalog(book, payload: dict, action: str) -> tuple[int, dict]:
    agent_id = str(payload.get("agent_id") or "")
    operation_id = str(payload.get("operation_id") or "")
    steam_id64 = str(payload.get("steam_id64") or "")
    if not agent_id or not operation_id or not steam_id64:
        raise AssignmentError("agent, operation and SteamID64 are required")
    command_type = CommandType.BIND_ACCOUNT if action == "bind" else CommandType.REGISTER_ACCOUNT
    command_id = f"{operation_id}/{command_type.value}/{agent_id}"
    command = Command(
        command_id, operation_id, agent_id, command_type,
        {
            "local_account_id": str(payload.get("local_account_id") or ""),
            "steam_id64": steam_id64,
            "display_name": str(payload.get("display_name") or ""),
            "confirm_rebind": bool(payload.get("confirm_rebind")),
            "operation_id": operation_id,
        },
        "", 1, 240.0, book.clock(),
    )
    book.store.add_commands([command])
    return 200, {
        "ok": True, "queued": True, "saved": False, "command_id": command_id, "error": "",
    }
