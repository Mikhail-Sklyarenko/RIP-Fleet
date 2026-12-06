"""Read the fleet objects the panel already owns. This module does not start them."""
from __future__ import annotations

import json
import sqlite3
import urllib.error
import urllib.request
from typing import Any

from core.wingman_fleet.roster import SLOT_LAYOUT
from panel.rip.fleet import public_commands


def collect_overview(controller) -> dict:
    """One read-only snapshot. Opening this does not enroll, assign, or click."""
    host = controller._fleet()
    roster = host.roster()
    status = host.status()
    if not status.get("coordinator"):
        remote = read_remote_status()
        if remote:
            status = {**status, **remote, "coordinator": True}
    slots = []
    for slot, pair_id, role in SLOT_LAYOUT:
        entry = roster.slots.get(slot) or {}
        slots.append({
            "slot": slot,
            "pair_id": pair_id,
            "role": getattr(role, "value", str(role)),
            "agent_id": str(entry.get("agent_id") or ""),
            "steam_id64": str(entry.get("steam_id64") or ""),
            "display_name": str(entry.get("display_name") or ""),
        })
    desk_rows = []
    catalogs: dict[str, list] = {}
    desk = controller.fleet_desk()
    coordinator = getattr(host, "coordinator", None)
    if desk is not None and coordinator is not None:
        links = {agent_id: link.value for agent_id, link in coordinator.links().items()}
        desk_rows = desk.rows(links)
        for row in desk_rows:
            agent_id = str(row.get("agent_id") or "")
            if not agent_id or agent_id in catalogs:
                continue
            catalogs[agent_id] = [
                {
                    "local_account_id": str(item.get("local_account_id") or ""),
                    "login": str(item.get("login") or ""),
                    "steam_id64": str(item.get("steam_id64") or ""),
                    "binding_status": str(item.get("binding_status") or ""),
                    "display_name": str(item.get("display_name") or ""),
                }
                for item in desk.diagnostic_accounts(agent_id)
            ]
    elif status.get("coordinator"):
        catalogs = read_catalog_cache()
    local = status.get("agent") or {}
    return {
        "coordinator_running": bool(status.get("coordinator")),
        "run_id": str(status.get("run_id") or ""),
        "run_state": str(status.get("run_state") or ""),
        "run_reason": str(status.get("run_reason") or ""),
        "diag_relation": str(status.get("diag_relation") or ""),
        "agents": status.get("agents") or {},
        "pairs": status.get("pairs") or [],
        "lobby_pairs": status.get("lobby_pairs") or [],
        "cycle": status.get("cycle") or {},
        "leader_search": status.get("leader_search") or {},
        "local_agent": str(local.get("agent_id") or ""),
        "slots": slots,
        "desk": desk_rows,
        "catalogs": catalogs,
        "catalog_state": read_catalog_state(),
        "commands": public_commands(status.get("commands")),
        "registrations": list(status.get("registrations") or []),
    }


def read_remote_status() -> dict[str, Any] | None:
    """GET /v1/status from the coordinator named in config. Does not listen or enroll."""
    opened = _open_operator("/v1/status", None)
    if opened is None:
        return None
    code, body, ambiguous = opened
    if ambiguous or code != 200 or not isinstance(body, dict) or body.get("ok") is not True:
        return None
    body.pop("ok", None)
    return body


def submit_operator_command(controller, agent_id: str, command: str) -> dict[str, Any]:
    """Queue one existing operator command. This does not start a coordinator or an agent."""
    if command not in {"screenshot", "restart_cs2", "restart_steam", "safe_stop"}:
        return {"ok": False, "queued": False, "command_id": "", "error": "команда не поддерживается"}
    host = controller._fleet()
    coordinator = getattr(host, "coordinator", None)
    if coordinator is not None:
        from core.wingman_fleet.models import CommandType
        try:
            stored = coordinator.agent_command(agent_id, CommandType(command))
        except (ValueError, RuntimeError) as exc:
            return {"ok": False, "queued": False, "command_id": "", "error": str(exc)}
        return {"ok": True, "queued": True, "command_id": stored.command_id, "error": ""}
    return post_remote_operator(agent_id, command)


def post_leader_search(controller, action: str) -> dict:
    """Arm or cancel the two-leader Esc-then-GO click. This does not start a cycle."""
    coordinator = getattr(controller._fleet(), "coordinator", None)
    if coordinator is not None:
        try:
            if action == "stop":
                return coordinator.cancel_leader_search()
            if action == "search":
                return coordinator.arm_leader_search()
            raise RuntimeError("Некорректная команда поиска")
        except (ValueError, RuntimeError) as exc:
            return {"ok": False, "error": str(exc)}
    opened = _open_operator("/v1/operator", json.dumps({"leader_search": action}).encode("utf-8"))
    if opened is None:
        return {"ok": False, "error": "Coordinator недоступен"}
    code, body, ambiguous = opened
    if ambiguous or not isinstance(body, dict):
        return {"ok": False, "unknown": True, "error": "Результат неизвестен; повторная команда не отправлена"}
    return body


def post_cycle(controller, action: str, operation_id: str = "", run_id: str = "") -> dict:
    """Use the authenticated operator route; never starts local services."""
    coordinator = getattr(controller._fleet(), "coordinator", None)
    if coordinator is not None:
        try:
            return coordinator.cycle_action(action, operation_id, run_id)
        except (ValueError, RuntimeError) as exc:
            return {"ok": False, "error": str(exc)}
    opened = _open_operator("/v1/operator", json.dumps({
        "cycle_action": action, "operation_id": operation_id, "run_id": run_id,
    }).encode("utf-8"))
    if opened is None:
        return {"ok": False, "error": "Coordinator недоступен"}
    code, body, ambiguous = opened
    if ambiguous or not isinstance(body, dict):
        return {"ok": False, "unknown": True, "error": "Результат неизвестен; повторная команда не отправлена"}
    return body


def post_account_operation(controller, action: str, plan: dict) -> dict[str, Any]:
    """Send a catalog or pair request. A missing route is not a saved assignment."""
    host = controller._fleet()
    coordinator = getattr(host, "coordinator", None)
    book = getattr(coordinator, "assignments", None) if coordinator is not None else None
    if book is not None:
        from core.wingman_fleet.account_api import handle_account_request
        _code, body = handle_account_request(book, {"action": action, **plan})
        return body
    payload = json.dumps({"action": action, **_public_plan(plan)}).encode("utf-8")
    opened = _open_operator("/v1/accounts", payload)
    if opened is None:
        return {"ok": False, "queued": False, "saved": False, "error": "Coordinator недоступен"}
    code, body, ambiguous = opened
    if code == 404:
        return {
            "ok": False, "queued": False, "saved": False,
            "error": "Работающий Coordinator ещё не получил этот маршрут. Перезапуск не выполнялся.",
        }
    if ambiguous or body is None:
        return {"ok": False, "queued": None, "saved": False, "error": "результат неизвестен"}
    body.setdefault("saved", False)
    body.setdefault("queued", code == 200 and body.get("ok") is True and body.get("saved") is not True)
    return body


def _public_plan(plan: dict) -> dict:
    allowed = ("operation_id", "agent_id", "local_account_id", "local_id", "steam_id64", "slot",
               "preparation_id", "run_id", "selections", "links", "display_name", "confirm_rebind", "now", "deadline_sec")
    return {key: plan.get(key) for key in allowed if key in plan}


def post_remote_operator(agent_id: str, command: str) -> dict[str, Any]:
    """POST /v1/operator. HTTP success only means the coordinator accepted the call."""
    payload = json.dumps({"agent_id": agent_id, "command": command}).encode("utf-8")
    opened = _open_operator("/v1/operator", payload)
    if opened is None:
        return {"ok": False, "queued": False, "command_id": "", "error": "Coordinator недоступен"}
    code, body, ambiguous = opened
    if ambiguous or body is None:
        return {"ok": False, "queued": None, "command_id": "", "error": "результат неизвестен"}
    if code == 200 and body.get("ok") is True:
        return {"ok": True, "queued": True, "command_id": "", "error": ""}
    return {"ok": False, "queued": False, "command_id": "", "error": str(body.get("error") or "команда отклонена")}


def post_account_launch(controller, plan: dict) -> dict[str, Any]:
    """Ask one computer to start a saved account. The body carries no password."""
    host = controller._fleet()
    coordinator = getattr(host, "coordinator", None)
    mailbox = getattr(coordinator, "launches", None) if coordinator is not None else None
    if mailbox is not None:
        return mailbox.request(plan, reachable=coordinator.agent_reachable(str(plan.get("agent_id") or "")))
    payload = json.dumps({
        "action": "launch_account",
        "operation_id": plan.get("operation_id") or "",
        "agent_id": plan.get("agent_id") or "",
        "login": plan.get("login") or "",
    }).encode("utf-8")
    opened = _open_operator("/v1/accounts", payload, timeout=520.0)
    if opened is None:
        return {"ok": False, "status": "error", "error": "Coordinator недоступен", "login": str(plan.get("login") or "")}
    code, body, ambiguous = opened
    login = str(plan.get("login") or "")
    if ambiguous or body is None or not isinstance(body, dict):
        return {"ok": False, "status": "error", "error": "Компьютер не подтвердил запуск.", "login": login}
    status = str(body.get("status") or "")
    if code != 200 or status not in {"ready", "steam", "started", "already", "other", "guard", "error"}:
        return {"ok": False, "status": "error", "error": "Компьютер не подтвердил запуск.", "login": login}
    confirmed = status in {"ready", "already", "started"}
    from core.wingman_fleet.account_launch import safe_launch_code, safe_launch_stage
    return {
        "ok": confirmed,
        "status": status,
        "error": "" if confirmed else str(body.get("error") or "Не удалось запустить аккаунт."),
        "login": str(body.get("login") or login),
        "agent_id": str(body.get("agent_id") or ""),
        "stage": "" if confirmed else safe_launch_stage(body.get("stage")),
        "error_code": "" if confirmed else safe_launch_code(body.get("error_code")),
    }


def post_lobby_prepare(controller, plan: dict) -> dict[str, Any]:
    """Ask one computer to prepare a lobby in already-open CS2. No Steam relaunch."""
    host = controller._fleet()
    coordinator = getattr(host, "coordinator", None)
    mailbox = getattr(coordinator, "lobbies", None) if coordinator is not None else None
    if mailbox is not None:
        return mailbox.request(plan, reachable=coordinator.agent_reachable(str(plan.get("agent_id") or "")))
    payload = json.dumps({
        "action": "prepare_lobby",
        "operation_id": plan.get("operation_id") or "",
        "agent_id": plan.get("agent_id") or "",
        "login": plan.get("login") or "",
    }).encode("utf-8")
    opened = _open_operator("/v1/accounts", payload, timeout=100.0)
    login = str(plan.get("login") or "")
    if opened is None:
        return {
            "ok": False, "lobby_step": "STOPPED",
            "lobby_error": "Coordinator недоступен", "login": login,
        }
    code, body, ambiguous = opened
    if ambiguous or body is None or not isinstance(body, dict):
        return {
            "ok": False, "lobby_step": "STOPPED",
            "lobby_error": "Компьютер не подтвердил подготовку лобби.", "login": login,
        }
    step = str(body.get("lobby_step") or "")
    if code != 200:
        return {
            "ok": False, "lobby_step": step or "STOPPED",
            "lobby_error": "Компьютер не подтвердил подготовку лобби.", "login": login,
        }
    ready = body.get("ok") is True and step == "LOBBY_READY"
    return {
        "ok": ready,
        "lobby_step": step,
        "lobby_error": "" if ready else str(body.get("lobby_error") or "Не удалось подготовить лобби."),
        "login": str(body.get("login") or login),
        "agent_id": str(body.get("agent_id") or ""),
        "operation_id": str(body.get("operation_id") or plan.get("operation_id") or ""),
    }


def post_lobby_invite(controller, plan: dict) -> dict[str, Any]:
    """Ask the leader's computer to send one lobby invite. The code is not in this plan."""
    host = controller._fleet()
    coordinator = getattr(host, "coordinator", None)
    mailbox = getattr(coordinator, "invites", None) if coordinator is not None else None
    leader = str(plan.get("leader_login") or plan.get("login") or "")
    follower = str(plan.get("follower_login") or "")
    if mailbox is not None:
        return mailbox.request(plan, reachable=coordinator.agent_reachable(str(plan.get("agent_id") or "")))
    payload = json.dumps({
        "action": "send_invite",
        "operation_id": plan.get("operation_id") or "",
        "agent_id": plan.get("agent_id") or "",
        "leader_login": leader,
        "follower_agent_id": plan.get("follower_agent_id") or "",
        "follower_login": follower,
    }).encode("utf-8")
    opened = _open_operator("/v1/accounts", payload, timeout=130.0)
    if opened is None:
        return {
            "ok": False, "invite_step": "FAILED",
            "invite_error": "Coordinator недоступен", "leader_login": leader, "follower_login": follower,
        }
    code, body, ambiguous = opened
    if ambiguous or body is None or not isinstance(body, dict) or code != 200:
        return {
            "ok": False, "invite_step": "FAILED",
            "invite_error": "Компьютер не подтвердил отправку приглашения.",
            "leader_login": leader, "follower_login": follower,
        }
    step = str(body.get("invite_step") or "")
    sent = body.get("ok") is True and step == "INVITE_SENT"
    return {
        "ok": sent,
        "invite_step": step or "FAILED",
        "invite_error": "" if sent else str(body.get("invite_error") or "Не удалось отправить приглашение."),
        "leader_login": str(body.get("leader_login") or leader),
        "follower_login": str(body.get("follower_login") or follower),
        "agent_id": str(body.get("agent_id") or ""),
        "operation_id": str(body.get("operation_id") or plan.get("operation_id") or ""),
    }


def post_account_import(controller, plan: dict) -> dict[str, Any]:
    """Ask the selected computer to store an account. HTTP success alone is not saved."""
    host = controller._fleet()
    coordinator = getattr(host, "coordinator", None)
    mailbox = getattr(coordinator, "imports", None) if coordinator is not None else None
    if mailbox is not None:
        return mailbox.request(plan, reachable=coordinator.agent_reachable(str(plan.get("agent_id") or "")))
    payload = json.dumps({
        "action": "import_account",
        "operation_id": plan.get("operation_id") or "",
        "agent_id": plan.get("agent_id") or "",
        "login": plan.get("login") or "",
        "password": plan.get("password") or "",
        "shared_secret": plan.get("shared_secret") or "",
        "identity_secret": plan.get("identity_secret") or "",
        "account_name": plan.get("account_name") or "",
    }).encode("utf-8")
    opened = _open_operator("/v1/accounts", payload, timeout=12.0)
    if opened is None:
        return {"ok": False, "saved": False, "error": "Coordinator недоступен"}
    code, body, ambiguous = opened
    if ambiguous or body is None:
        return {"ok": False, "saved": False, "error": "Компьютер не подтвердил сохранение."}
    if not isinstance(body, dict):
        return {"ok": False, "saved": False, "error": "Не удалось сохранить аккаунт."}
    saved = body.get("saved") is True
    return {
        "ok": saved,
        "saved": saved,
        "error": "" if saved else str(body.get("error") or "Не удалось сохранить аккаунт."),
        "login": str(body.get("login") or ""),
        "agent_id": str(body.get("agent_id") or ""),
    }


def _open_operator(path: str, payload: bytes | None, timeout: float = 2.0):
    """Returns (status, body, ambiguous). Ambiguous means the request may have arrived."""
    from config.loader import load_config
    from config.paths import get_operator_token_path
    from modules.fleet_agent.credentials import CredentialError, load_agent_token
    from modules.fleet_agent.transport import https_context

    cfg = load_config()
    base = (cfg.wingman_fleet_url or "").strip().rstrip("/")
    if base.startswith("https://"):
        context = https_context(cfg.wingman_fleet_tls_ca.strip())
    elif base.startswith("http://127.0.0.1") or base.startswith("http://localhost"):
        context = None
    else:
        return None
    token_path = get_operator_token_path()
    if not token_path.is_file():
        return None
    try:
        token = load_agent_token(token_path)
    except CredentialError:
        return None
    if not token:
        return None
    request = urllib.request.Request(
        base + path,
        data=payload,
        headers={"X-Operator-Token": token},
        method="GET" if payload is None else "POST",
    )
    if payload is not None:
        request.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
            code = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, ValueError):
            body = {"ok": False, "error": "команда отклонена"}
        if not isinstance(body, dict):
            body = {"ok": False, "error": "команда отклонена"}
        return exc.code, body, False
    except (TimeoutError, json.JSONDecodeError, OSError, ValueError):
        return 0, None, payload is not None
    except urllib.error.URLError:
        return 0, None, payload is not None
    if not isinstance(body, dict):
        return code, None, payload is not None
    return code, body, False


def request_enrollment_code(agent_id: str) -> dict[str, Any]:
    """Ask the coordinator that is already listening. This process does not open its database."""
    from core.wingman_fleet.assignments import AssignmentError
    from panel.rip.registration import normalize_agent_id

    try:
        agent_id = normalize_agent_id(agent_id)
    except AssignmentError as exc:
        return {"ok": False, "error": str(exc)}
    opened = _open_operator("/v1/enrollment", json.dumps({"agent_id": agent_id}).encode("utf-8"))
    if opened is None:
        return {"ok": False, "error": "Coordinator недоступен"}
    status, body, ambiguous = opened
    if ambiguous or not isinstance(body, dict):
        return {"ok": False, "error": "Результат выдачи неизвестен"}
    if status == 404:
        return {"ok": False, "error": "Coordinator ещё не принимает выдачу кода"}
    if status != 200 or body.get("ok") is not True:
        return {"ok": False, "error": "Регистрация отклонена"}
    issued = str(body.get("code") or "")
    if str(body.get("agent_id") or "") != agent_id or not issued:
        return {"ok": False, "error": "Регистрация отклонена"}
    return {"ok": True, "agent_id": agent_id, "code": issued}


def read_catalog_cache() -> dict[str, list]:
    """Read catalog_cache without opening AssignmentBook, which migrates the database."""
    from config.paths import get_wingman_fleet_db_path

    path = get_wingman_fleet_db_path()
    if not path.is_file():
        return {}
    uri = "file:" + path.resolve().as_posix() + "?mode=ro"
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=1.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        try:
            rows = connection.execute(
                "SELECT agent_id, local_account_id, steam_id64, binding_status, display_name, login "
                "FROM catalog_cache ORDER BY agent_id, display_name"
            ).fetchall()
        except sqlite3.OperationalError:
            rows = connection.execute(
                "SELECT agent_id, local_account_id, steam_id64, binding_status, display_name "
                "FROM catalog_cache ORDER BY agent_id, display_name"
            ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        if connection is not None:
            connection.close()
    catalogs: dict[str, list] = {}
    for row in rows:
        agent_id = str(row["agent_id"] or "")
        if not agent_id:
            continue
        catalogs.setdefault(agent_id, []).append({
            "local_account_id": str(row["local_account_id"] or ""),
            "login": str(row["login"] or "") if "login" in row.keys() else "",
            "steam_id64": str(row["steam_id64"] or ""),
            "binding_status": str(row["binding_status"] or ""),
            "display_name": str(row["display_name"] or ""),
        })
    return catalogs


def read_catalog_state() -> dict[str, dict]:
    """Vault health already stored by the agent. It never includes a secret."""
    from config.paths import get_wingman_fleet_db_path

    path = get_wingman_fleet_db_path()
    if not path.is_file():
        return {}
    uri = "file:" + path.resolve().as_posix() + "?mode=ro"
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=1.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        rows = connection.execute(
            "SELECT agent_id, vault_status FROM catalog_heads"
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        if connection is not None:
            connection.close()
    return {
        str(row["agent_id"]): {"vault": str(row["vault_status"] or "")}
        for row in rows if row["agent_id"]
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
