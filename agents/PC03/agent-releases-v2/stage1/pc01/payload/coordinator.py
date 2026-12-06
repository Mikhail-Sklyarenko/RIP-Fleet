"""Coordinator: links, observations, durable command outbox and FSM ticking.

Thread-safe; the HTTP server calls `handle_heartbeat`, a background loop calls
`tick`. Time is wall clock so persisted timers survive a coordinator restart.
"""
from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from core.wingman_fleet import PROTOCOL_VERSION
from core.wingman_fleet.models import (
    ASSIGNMENT_COMMANDS, AccountProfile, Command, CommandResult, CommandType, ConsoleDiagView, Link, Observation,
    PairProfile, ResultStatus, RetryPolicy, Role, RunPlan, Screen, steam_id64_ok, to_dict,
)
from core.wingman_fleet.pair_fsm import HALTED, PairCtx, PairMachine
from core.wingman_fleet.reasons import describe
from core.wingman_fleet.run_fsm import RunCtx, RunMachine, RunState
from core.wingman_fleet.assignments import AssignmentError
from core.wingman_fleet.store import FleetStore
from core.wingman_fleet.lobby_snapshot import VISUAL_TTL_SEC, snapshot_lobbies
from core.wingman_fleet.match_proof import Verdict, judge
from core.wingman_fleet.session_compare import SessionRelation, compare_diag

def _console_diag_status(obs: Observation | None) -> dict[str, Any]:
    item = obs.console_diag if obs is not None else ConsoleDiagView()
    return {
        "watching": bool(item.watching),
        "log": item.log,
        "last_event": item.last_event,
        "network": bool(item.network),
        "error": item.error,
        "match_id": item.match_id,
        "server_steamid": item.server_steamid,
        "identified_at": item.identified_at,
    }


def _diag_ids(obs: Observation | None) -> tuple[str, str, str]:
    item = obs.console_diag if obs is not None else None
    if item is None:
        return "", "", ""
    return str(item.match_id or ""), str(item.server_steamid or ""), str(item.identified_at or "")


def _timer_bits(timer) -> tuple[bool, bool, bool]:
    if timer is None:
        return False, False, False
    return bool(timer.usable), bool(timer.present), bool(timer.confirmed)


SUSPECT_AFTER_SEC = 1.5
OFFLINE_AFTER_SEC = 3.0
GAMEPLAY_TTL_SEC = 1.5
LEADER_SEARCH_RUN = "leader-search"
LEADER_SEARCH_AGENTS = ("pc2", "pc3")
RESULT_WINDOW_SEC = 3600.0
OPERATOR_COMMANDS = frozenset({CommandType.RESTART_CS2, CommandType.RESTART_STEAM,
                               CommandType.SCREENSHOT, CommandType.SAFE_STOP})
# Safety and operator commands are delivered until they expire by deadline.
ALWAYS_DELIVER = {CommandType.SAFE_STOP.value, CommandType.STOP_GAMEPLAY.value,
                  CommandType.SCREENSHOT.value}


@dataclass
class AgentLinkState:
    agent_id: str
    computer: str = ""
    last_seen: float = 0.0
    observation: Observation | None = None
    received_at: float = 0.0
    protocol: int = 0
    boot_id: str = ""
    cycle_protocol: int = 0


class Coordinator:
    def __init__(self, store: FleetStore, *, token: str, operator_token: str = "",
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] | None = None):
        if len(token) < 24:
            raise ValueError("fleet token must contain at least 24 characters")
        if not operator_token:
            operator_token = secrets.token_hex(24)
        if len(operator_token) < 24 or hmac.compare_digest(operator_token, token):
            raise ValueError("operator token must be distinct from the fleet token")
        self.store, self.token, self.operator_token, self.clock = store, token, operator_token, clock
        self.log = log or (lambda _msg: None)
        self.lock = threading.RLock()
        self.agents: dict[str, AgentLinkState] = {}
        self.plan: RunPlan | None = None
        self.pairs: dict[str, PairMachine] = {}
        self.run: RunMachine | None = None
        self._saved_state = ""
        self.operator_ids: set[str] = set()
        # A finished cycle keeps its RunPlan. This id is a later manual session,
        # advertised by heartbeat, and is never installed as a RunMachine.
        self._session_run_id = ""
        self._leader_search: dict[str, Any] | None = None
        self._cancelled_searches: set[str] = set()
        self._search_operation = ""
        self._search_acked: set[str] = set()
        self._search_fresh_at: dict[str, float] = {}
        from core.wingman_fleet.account_import import ImportMailbox
        from core.wingman_fleet.account_launch import LaunchMailbox
        from core.wingman_fleet.lobby_prepare import LobbyMailbox
        from core.wingman_fleet.lobby_invite import InviteMailbox
        self.imports = ImportMailbox()
        self.launches = LaunchMailbox(store=store)
        self.lobbies = LobbyMailbox()
        self.invites = InviteMailbox(store)
        from core.wingman_fleet.invite_accept import AcceptPermits
        self.accepts = AcceptPermits(clock=clock)
        self._resume()

    # ----- lifecycle -----------------------------------------------------------------
    def _resume(self) -> None:
        active = self.store.active_run()
        if active is None:
            return
        plan, state = active
        self._install(plan, state)
        if plan.single_cycle:
            # A process restart must not replay a search or an invitation.
            self.run.stop(self.clock())
            self.run.ctx.detail = "Цикл прерван перезапуском Coordinator"
            self.tick()
        self.log(f"fleet: resumed run {plan.run_id} in {self.run.state.value}")

    def _install(self, plan: RunPlan, state: dict[str, Any] | None) -> None:
        state = state or {}
        self._session_run_id = ""
        self.plan = plan
        self.pairs = {}
        for p in plan.pairs:
            ctx = PairCtx.from_dict(state["pairs"][p.pair_id]) if p.pair_id in state.get("pairs", {}) else None
            m = PairMachine(plan, p, ctx, on_transition=self._transition)
            m.known_friends = self.store.friendship_known(p.leader.steam_id64, p.follower.steam_id64)
            self.pairs[p.pair_id] = m
        run_ctx = RunCtx.from_dict(state["run"]) if "run" in state else None
        self.run = RunMachine(plan, self.pairs, run_ctx, on_transition=self._transition)
        for agent_id in self.store.operator_stopped_agents(plan.run_id):
            self.run.note_operator_stop(agent_id)

    def start_run(self, plan: RunPlan) -> None:
        with self.lock:
            if self.run is not None and self.run.state not in (RunState.STOPPED, RunState.IDLE):
                raise RuntimeError(f"run {self.plan.run_id} is still {self.run.state.value}")
            self.store.save_run(plan)
            self._install(plan, None)
            self.store.event("run_started", run_id=plan.run_id, detail=plan.to_json())
            self.run.start(self.clock())
            self._persist(force=True)

    def stop_run(self) -> None:
        with self.lock:
            if self.run is not None:
                self.run.stop(self.clock())
                self._persist(force=True)

    def release_stopped_session(self) -> dict[str, Any]:
        """Advertise a new manual session after a stopped cycle.

        The agent clears its own stop latch only when heartbeat carries a new
        non-empty run id. This does not call ``start_run`` or ``run.start``.
        """
        with self.lock:
            if (self.plan is None or self.run is None or not self.plan.single_cycle
                    or self.run.state is not RunState.STOPPED):
                raise RuntimeError("Ручное восстановление доступно только после остановленного цикла")
            if self._session_busy(self.plan.run_id):
                raise RuntimeError("Есть незавершённая управляемая операция")
            session_id = "manual-" + uuid.uuid4().hex
            previous = self.plan.run_id
            self.store.event("session_released", run_id=previous, detail=session_id)
            self._session_run_id = session_id
            return {"ok": True, "run_id": session_id, "released_run_id": previous}

    def _session_busy(self, run_id: str) -> bool:
        if self.store.has_open_commands(run_id):
            return True
        for mailbox in (self.invites, self.lobbies, self.launches):
            if getattr(mailbox, "_busy", {}):
                return True
        imports = getattr(self.imports, "_jobs", {})
        if any(getattr(job, "state", "") == "waiting" for job in imports.values()):
            return True
        accepts = getattr(self.accepts, "_items", {})
        return any(not item.cancelled and not item.step for item in accepts.values())

    def _transition(self, *, pair_id: str, before: str, after: str, reason: str, detail: str) -> None:
        run_id = self.plan.run_id if self.plan else ""
        self.store.event("transition", run_id=run_id, pair_id=pair_id, before=before, after=after,
                         reason=reason, detail=detail)
        who = pair_id or "run"
        self.log(f"fleet[{who}]: {before} → {after} — {describe(reason, detail)}")

    def _persist(self, force: bool = False) -> None:
        if self.plan is None or self.run is None:
            return
        state = {"pairs": {pid: m.snapshot() for pid, m in self.pairs.items()}, "run": self.run.snapshot()}
        raw = json.dumps(state, sort_keys=True, ensure_ascii=False)
        if force or raw != self._saved_state:
            self.store.save_state(self.plan.run_id, state)
            self._saved_state = raw
        if self.run.state is RunState.STOPPED:
            self.store.deactivate_run(self.plan.run_id)

    # ----- operator ------------------------------------------------------------------
    def cycle_action(self, action: str, operation_id: str = "", run_id: str = "") -> dict:
        """One operator request; all progress runs on the existing tick thread."""
        with self.lock:
            if action == "stop":
                if self.plan is None or not self.plan.single_cycle or (run_id and run_id != self.plan.run_id):
                    raise RuntimeError("Этот однократный цикл уже не активен")
                if self.run.state is RunState.STOPPED:
                    return {"ok": True, "run_id": self.plan.run_id}
                self.run.stop(self.clock())
                self.run.ctx.detail = "Остановлено пользователем"
                self.tick()  # revoke pending/scheduled actions before returning
                return {"ok": True, "run_id": self.plan.run_id}
            if action != "start" or len(operation_id) != 32 or any(c not in "0123456789abcdef" for c in operation_id):
                raise ValueError("Некорректная команда цикла")
            if self.run and self.run.state not in (RunState.IDLE, RunState.STOPPED):
                if self.plan.single_cycle:
                    return {"ok": True, "run_id": self.plan.run_id}
                raise RuntimeError("Уже выполняется другой сценарий")
            cycle_id = "cycle-" + operation_id
            if self.store.db.execute("SELECT 1 FROM runs WHERE run_id=?", (cycle_id,)).fetchone():
                raise RuntimeError("Этот запуск уже завершён; повтор команды не создаёт новый цикл")
            now, links = self.clock(), self.links()
            for agent in ("pc1", "pc2", "pc3", "pc4"):
                st = self.agents.get(agent)
                if links.get(agent) is not Link.HEALTHY or st is None or st.observation is None:
                    raise RuntimeError(f"{agent}: нет свежего подключения к Coordinator")
                if not st.observation.cs2_running:
                    raise RuntimeError(f"{agent}: CS2 не работает")
                if st.cycle_protocol != 3:
                    raise RuntimeError(f"{agent}: требуется обновление AgentService для полного цикла")
                if st.observation.screen in {Screen.SEARCHING, Screen.MATCH_CONFIRM, Screen.LOADING,
                                              Screen.IN_MATCH, Screen.MATCH_RESULT}:
                    raise RuntimeError(f"{agent}: уже выполняется поиск или матч")
                if st.observation.active_command or st.observation.worker_running:
                    raise RuntimeError(f"{agent}: выполняется другое управляемое действие")
                if (self.accepts.offer(agent, now) is not None or
                        st.observation.incoming_invite.step in {"INVITE_FROM_EXPECTED_SENDER", "INVITE_SENDER_UNVERIFIED"}):
                    raise RuntimeError(f"{agent}: дождитесь завершения текущего приглашения")
            for mailbox in (self.invites, self.lobbies, self.launches):
                if any(a in getattr(mailbox, "_busy", {}) for a in ("pc1", "pc2", "pc3", "pc4")):
                    raise RuntimeError("Дождитесь завершения текущего приглашения или подготовки")
            profiles = {}
            for agent in ("pc1", "pc2", "pc3", "pc4"):
                steam = self.agents[agent].observation.steam_id64
                steam = steam if steam_id64_ok(steam) else ""
                try:
                    rows = self.store.db.execute(
                        "SELECT login, display_name FROM catalog_cache WHERE agent_id=? AND steam_id64=?",
                        (agent, steam),
                    ).fetchall() if steam else []
                except sqlite3.OperationalError:
                    rows = []
                login, name = (str(rows[0][0] or ""), str(rows[0][1] or "")) if len(rows) == 1 else ("", "")
                pair_id = "pair-1" if agent in {"pc1", "pc2"} else "pair-2"
                role = Role.LEADER if agent in {"pc2", "pc3"} else Role.FOLLOWER
                profiles[agent] = AccountProfile(login, steam, name, "", agent, pair_id, role)
            pairs = (PairProfile("pair-1", 1, profiles["pc2"], profiles["pc1"]),
                     PairProfile("pair-2", 2, profiles["pc3"], profiles["pc4"]))
            retry = RetryPolicy(max_cycles=1, command_timeout_sec=30, search_timeout_sec=90,
                                match_load_timeout_sec=60, match_proof_timeout_sec=15)
            self.start_run(RunPlan(cycle_id, now, pairs, "", "", retry, single_cycle=True))
            self.tick()
            return {"ok": True, "run_id": cycle_id}

    def _cycle_invite(self, pair: PairProfile, operation: str) -> dict:
        response = self.invites.poll(operation)
        if response is not None:
            return response
        return self.invites.request({
            "operation_id": operation, "agent_id": pair.leader.agent_id,
            "leader_login": pair.leader.account_id, "follower_agent_id": pair.follower.agent_id,
            "follower_login": pair.follower.account_id,
        }, reachable=self.agent_reachable(pair.leader.agent_id), defer=True)

    def pair_action(self, pair_id: str, action: str) -> None:
        with self.lock:
            m = self.pairs[pair_id]
            now = self.clock()
            {"pause": m.pause, "resume": m.resume, "retry": m.retry_stage,
             "recreate": m.force_recreate}[action](now)
            if action == "resume" and self.run is not None and self.run.state is RunState.PAUSED:
                self.run.start(now)
            self.store.event("operator", run_id=self.plan.run_id, pair_id=pair_id, detail=action)
            self._persist(force=True)

    def agent_command(self, agent_id: str, ctype: CommandType, *, request_key: str = "") -> Command:
        """Operator-issued command. SAFE_STOP is durable before this method returns."""
        with self.lock:
            if ctype not in OPERATOR_COMMANDS:
                raise ValueError(f"{ctype.value} is not an operator command")
            if self.plan is None or agent_id not in self.plan.agent_ids:
                raise ValueError(f"{agent_id} is not part of the active run")
            if (ctype in (CommandType.RESTART_CS2, CommandType.RESTART_STEAM) and self.run
                    and self.run.state is RunState.IN_MATCH):
                raise RuntimeError("перезапуск во время матча запрещён — сначала безопасная остановка")
            now = self.clock()
            key = request_key or uuid.uuid4().hex
            cmd = Command(
                f"{self.plan.run_id}/operator/{uuid.uuid4().hex}/{agent_id}/{ctype.value}",
                self.plan.run_id, agent_id, ctype, {}, "", 1, 240.0, now,
            )
            # Durable write first. A failed transaction leaves memory and the caller unchanged.
            stored = self.store.accept_operator_command(
                cmd, key, latch_stop=ctype is CommandType.SAFE_STOP and self.run is not None,
            )
            if ctype is CommandType.SAFE_STOP and self.run is not None:
                self.run.note_operator_stop(agent_id)
            self.operator_ids.add(stored.command_id)
            if stored.command_id == cmd.command_id:
                self.store.event("operator", run_id=self.plan.run_id, agent_id=agent_id, detail=ctype.value)
            return stored

    # ----- network -------------------------------------------------------------------
    def links(self, now: float | None = None) -> dict[str, Link]:
        now = self.clock() if now is None else now
        out = {}
        for agent_id, st in self.agents.items():
            age = now - st.last_seen
            out[agent_id] = (Link.HEALTHY if age <= SUSPECT_AFTER_SEC
                             else Link.SUSPECT if age <= OFFLINE_AFTER_SEC else Link.OFFLINE)
        return out

    def observations(self, now: float) -> dict[str, Observation]:
        return {a: st.observation.aged(now - st.received_at)
                for a, st in self.agents.items() if st.observation is not None}

    def agent_reachable(self, agent_id: str) -> bool:
        state = self.agents.get(agent_id)
        if state is None:
            return False
        age = self.clock() - float(state.last_seen or 0)
        return 0 <= age <= OFFLINE_AFTER_SEC

    def _diag_pairs(self) -> tuple[tuple[str, str] | None, ...]:
        """Current diagnostic pairs for the four computers. Unavailable records are empty."""
        records = []
        for agent_id in ("pc1", "pc2", "pc3", "pc4"):
            state = self.agents.get(agent_id)
            item = state.observation.console_diag if state is not None and state.observation is not None else None
            if not self.agent_reachable(agent_id) or item is None or not item.watching or not item.match_id or not item.server_steamid:
                records.append(None)
            else:
                records.append((item.match_id, item.server_steamid))
        return tuple(records)

    def handle_heartbeat(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        import hmac
        token = payload.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token, self.token):
            return 403, {"ok": False, "error": "unauthorized"}
        try:
            obs = Observation.from_dict(payload["observation"])
            results = [CommandResult.from_dict(r) for r in payload.get("results") or ()]
        except (KeyError, TypeError, ValueError) as exc:
            return 400, {"ok": False, "error": f"bad payload: {exc}"}
        agent_id = obs.agent_id
        book = getattr(self, "assignments", None)
        if book is not None:
            try:
                book.authorize(agent_id, str(payload.get("agent_token") or ""))
            except Exception:
                return 403, {"ok": False, "error": "unauthorized"}
        with self.lock:
            now = self.clock()
            boot_id = str(payload.get("boot_id", ""))
            if obs.protocol != PROTOCOL_VERSION:
                return 200, {"ok": False, "error": "protocol_mismatch", "server_time": now,
                             "protocol": PROTOCOL_VERSION, "commands": [], "gameplay": None,
                             "accepted_results": []}
            if book is not None:
                try:
                    process_generation = int(payload["process_generation"])
                    registration_generation = int(payload["registration_generation"])
                except (KeyError, TypeError, ValueError):
                    return 400, {"ok": False, "error": "session_rejected", "commands": []}
                decision = book.session_decision(
                    agent_id, registration_generation=registration_generation,
                    process_generation=process_generation, boot_id=boot_id,
                )
                if decision == "registration_rejected":
                    return 403, {"ok": False, "error": "unauthorized", "commands": []}
                if decision:
                    return 409, {"ok": False, "error": decision, "commands": []}
            current = self.agents.get(agent_id)
            registration_reset = False
            if book is not None:
                presence = book.store.db.execute(
                    "SELECT process_generation, boot_id FROM agent_presence WHERE agent_id=?", (agent_id,)
                ).fetchone()
                registration_reset = presence is None or int(presence["process_generation"] or 0) == 0
            if (not registration_reset and current is not None and current.observation is not None
                    and obs.sequence <= current.observation.sequence and boot_id == current.boot_id):
                return 409, {"ok": False, "error": "out-of-order heartbeat", "commands": []}
            if book is not None and not book.heartbeat_sequence_allowed(
                agent_id, process_generation=process_generation, boot_id=boot_id, sequence=obs.sequence,
            ):
                return 409, {"ok": False, "error": "out-of-order heartbeat", "commands": []}
            active_run = self.plan.run_id if self.plan else ""
            catalog = payload.get("catalog")
            if book is not None:
                try:
                    with self.store.transaction():
                        book.install_session(
                            agent_id, process_generation=process_generation,
                            registration_generation=registration_generation, boot_id=boot_id,
                            protocol=int(obs.protocol), seen_at=now, sequence=obs.sequence,
                        )
                        if isinstance(catalog, dict):
                            catalog = dict(catalog)
                            catalog.setdefault("registration_generation", registration_generation)
                            book.remember_catalog(agent_id, catalog)
                except sqlite3.Error:
                    return 500, {"ok": False, "error": "store_failed", "commands": []}
            st = self.agents.setdefault(agent_id, AgentLinkState(agent_id))
            previous_obs = current.observation if current is not None else None
            previous_timer = previous_obs.search_timer if previous_obs is not None else None
            st.boot_id = boot_id
            st.computer = str(payload.get("computer", ""))
            st.protocol = obs.protocol
            st.last_seen, st.observation, st.received_at = now, obs, now
            self._note_search_timer(agent_id, previous_timer, obs.search_timer)
            self._note_diag(agent_id, previous_obs, obs)
            st.cycle_protocol = 3 if type(payload.get("cycle_protocol")) is int and payload["cycle_protocol"] == 3 else 0
            accepted: list[str] = []
            for r in results:
                result_run = self._result_run(r, agent_id, active_run)
                owner = self.store.command_owner(r.command_id)
                assignment = (
                    book is not None and owner is not None
                    and owner[2] in {item.value for item in ASSIGNMENT_COMMANDS}
                )
                try:
                    if assignment:
                        with self.store.transaction():
                            stored = self.store.record_result(r, agent_id=agent_id, run_id=result_run)
                            if stored and r.terminal:
                                self._fold_assignment_result(r, agent_id)
                            elif stored:
                                pass
                            elif self.store.terminal_result_matches(r, agent_id=agent_id, run_id=result_run):
                                stored = False
                            elif self.store.result_is_stored(r, agent_id=agent_id, run_id=result_run):
                                self.store.event(
                                    "result_conflict", run_id=result_run, agent_id=agent_id,
                                    detail=r.command_id,
                                )
                                raise AssignmentError("result content does not match the stored result")
                    else:
                        stored = self.store.record_result(r, agent_id=agent_id, run_id=result_run)
                except Exception as exc:
                    self.store.event("assignment", run_id=result_run, agent_id=agent_id, detail=str(exc)[:240])
                    continue
                duplicate = (
                    not stored and assignment
                    and self.store.terminal_result_matches(r, agent_id=agent_id, run_id=result_run)
                )
                if stored and r.terminal and not r.succeeded:
                    self.store.event("command_result", run_id=result_run,
                                     agent_id=agent_id, reason=r.reason, detail=f"{r.command_id}: {r.detail}",
                                     data=r.evidence or None)
                if (stored and r.terminal) or duplicate or (
                    stored and not assignment and r.terminal
                ) or (not assignment and self.store.result_is_stored(r, agent_id=agent_id, run_id=result_run)):
                    accepted.append(r.command_id)
            fresh_accept = self._queue_search_accept(agent_id, obs, now)
            commands, gameplay, run_id = [], None, ""
            if self.plan is not None and agent_id in self.plan.agent_ids:
                # A released session must not replay the stopped cycle's commands.
                run_id = self._session_run_id or self.plan.run_id
                if not self._session_run_id:
                    commands = [to_dict(c) for c in self._commands_for(agent_id, self.plan.run_id)]
                attempt = "" if self._session_run_id else (
                    self.run.gameplay_admitted(agent_id, self.links(now)) if self.run else ""
                )
                if attempt and self.plan.single_cycle:
                    current = self.observations(now)
                    verdict, _ = judge({a: current[a].fingerprint for a in self.plan.agent_ids if a in current},
                                       self.run._expected_names())
                    if verdict is not Verdict.SAME or not all(
                        a in current and self.agents[a].cycle_protocol == 3
                        and self.run._in_correct_match(current[a]) for a in self.plan.agent_ids
                    ):
                        attempt = ""
                if self.plan.single_cycle and not attempt:
                    commands = [c for c in commands if c["type"] != CommandType.START_GAMEPLAY.value]
                if attempt:
                    gameplay = {"attempt_id": attempt, "ttl_sec": GAMEPLAY_TTL_SEC}
            if not commands:
                commands = [to_dict(c) for c in self.store.pending_assignments(agent_id)]
            from core.wingman_fleet.account_api import catalog_commands_for_agent
            known = {item.get("command_id") for item in commands if isinstance(item, dict)}
            advertised = payload.get("catalog_ops") is True
            for command in catalog_commands_for_agent(self.store, agent_id, advertised=advertised):
                if command.command_id not in known:
                    commands.append(to_dict(command))
            for command in self._pending_leader_commands(agent_id):
                if command.command_id not in known:
                    commands.append(to_dict(command))
            for command in self.store.pending_for(agent_id, LEADER_SEARCH_RUN):
                if command.command_id in known:
                    continue
                if command.type is CommandType.ACCEPT_MATCH and command.command_id != fresh_accept:
                    commands.append(to_dict(command))
                elif command.type is CommandType.CANCEL_SEARCH:
                    commands.append(to_dict(command))
            body = {"ok": True, "server_time": now, "run_id": run_id, "commands": commands,
                    "gameplay": gameplay, "protocol": PROTOCOL_VERSION,
                    "accepted_results": accepted}
            cancel_search = self._leader_search_cancel_for(agent_id)
            if cancel_search:
                body["leader_search_cancel"] = cancel_search
            mailbox = getattr(self, "imports", None)
            if mailbox is not None and payload.get("account_import") is True:
                bundle = mailbox.offer(agent_id)
                if bundle is not None:
                    body["account_import"] = bundle
            result = payload.get("import_result")
            if mailbox is not None and isinstance(result, dict):
                mailbox.complete(agent_id, result)
                body["import_accepted"] = str(result.get("operation_id") or "")
            launches = getattr(self, "launches", None)
            launch_result = payload.get("launch_result")
            if launches is not None and isinstance(launch_result, dict):
                launches.complete(agent_id, launch_result)
                body["launch_accepted"] = str(launch_result.get("operation_id") or "")
            if launches is not None and payload.get("account_launch") is True:
                offer = launches.offer(agent_id)
                if offer is not None:
                    body["account_launch"] = offer
            lobbies = getattr(self, "lobbies", None)
            lobby_result = payload.get("lobby_result")
            if lobbies is not None and isinstance(lobby_result, dict):
                lobbies.complete(agent_id, lobby_result)
                body["lobby_accepted"] = str(lobby_result.get("operation_id") or "")
            if lobbies is not None and payload.get("lobby_prepare") is True:
                offer = lobbies.offer(agent_id)
                if offer is not None:
                    body["lobby_prepare"] = offer
            invites = getattr(self, "invites", None)
            invite_result = payload.get("invite_result")
            if invites is not None and isinstance(invite_result, dict):
                invites.complete(agent_id, invite_result)
                body["invite_accepted"] = str(invite_result.get("operation_id") or "")
                accepts = getattr(self, "accepts", None)
                if accepts is not None:
                    accepts.note_sent(invites, agent_id, invite_result, now)
            if invites is not None and payload.get("invite_send") is True:
                offer = invites.offer(agent_id)
                if offer is not None:
                    body["invite_send"] = offer
            accepts = getattr(self, "accepts", None)
            accept_result = payload.get("accept_result")
            if accepts is not None and isinstance(accept_result, dict):
                accepts.complete(agent_id, accept_result, now)
                body["accept_accepted"] = str(accept_result.get("operation_id") or "")
            if accepts is not None and payload.get("invite_accept") is True:
                armed = accepts.offer(agent_id, now)
                if armed is not None:
                    body["invite_accept"] = armed
            return 200, body

    def _fold_assignment_result(self, result: CommandResult, agent_id: str) -> None:
        book = getattr(self, "assignments", None)
        if book is None:
            return
        row = self.store.command_owner(result.command_id)
        if row is None or row[0] != agent_id or row[2] not in {item.value for item in ASSIGNMENT_COMMANDS}:
            return
        raw = self.store.db.execute(
            "SELECT command_json FROM commands WHERE command_id=?", (result.command_id,)
        ).fetchone()
        if raw is None:
            return
        cmd = Command.from_dict(json.loads(raw[0]))
        preparation_id = str(cmd.params.get("preparation_id") or cmd.run_id)
        if cmd.type is CommandType.PREPARE_ASSIGNMENT:
            book.note_prepare(preparation_id, agent_id, ok=result.succeeded, detail=result.detail)
        elif cmd.type is CommandType.COMMIT_ASSIGNMENT:
            book.note_commit(
                preparation_id, agent_id, ok=result.succeeded,
                generation=int(cmd.params.get("generation") or 0), detail=result.detail,
            )
        elif cmd.type is CommandType.RELEASE_ASSIGNMENT:
            raw_generation = cmd.params.get("generation")
            book.note_release(
                preparation_id, agent_id, ok=result.succeeded, detail=result.detail,
                generation=int(raw_generation) if raw_generation not in (None, "") else None,
            )
        elif cmd.type is CommandType.VERIFY_ASSIGNMENT:
            evidence = result.evidence or {}
            expected_id = str(cmd.params.get("verification_id") or "")
            if not expected_id or str(evidence.get("verification_id") or "") != expected_id:
                raise AssignmentError("verification_id does not match the command")
            slot = book._slot_for_agent(preparation_id, agent_id)
            if int(cmd.params.get("generation") or 0) != int(slot["assignment_generation"]):
                raise AssignmentError("assignment generation does not match")
            if not book.evidence_matches_session(agent_id, evidence):
                return
            identity_status = str(evidence.get("identity_status") or "")
            source = str(evidence.get("source") or "")
            observed = str(evidence.get("observed_steam_id64") or "")
            status_text = str(evidence.get("status") or "")
            fresh = evidence.get("fresh") is True
            expected = str(slot["steam_id64"])
            positive = (
                result.status is ResultStatus.COMPLETED
                and identity_status in ("steam_local", "gsi")
                and status_text == "verified"
                and fresh
                and observed == expected
                and source in ("steam_local", "gsi")
            )
            conflict = result.status is ResultStatus.COMPLETED and (
                identity_status == "mismatch"
                or status_text == "mismatch"
                or source == "conflict"
                or (fresh and observed and observed != expected and source in ("steam_local", "gsi"))
            )
            if result.status is ResultStatus.ALREADY_APPLIED:
                return
            if conflict:
                recorded_status, recorded_source, recorded_fresh = "mismatch", source or "conflict", True
            elif positive:
                recorded_status, recorded_source, recorded_fresh = identity_status, source, True
            elif result.terminal:
                recorded_status, recorded_source, recorded_fresh = "unconfirmed", "unconfirmed", False
            else:
                return
            book.note_identity(
                preparation_id, agent_id, observed,
                now=self.clock(),
                fresh=recorded_fresh,
                source=recorded_source,
                generation=int(cmd.params.get("generation") or 0),
                boot_id=str(evidence.get("boot_id") or ""),
                verification_id=str(evidence.get("verification_id") or ""),
                seq=int(cmd.params.get("seq") or 0),
                identity_status=recorded_status,
            )

    def _result_run(self, result: CommandResult, agent_id: str, active_run: str) -> str:
        row = self.store.command_owner(result.command_id)
        if row is not None and row[0] == agent_id and row[2] in {item.value for item in ASSIGNMENT_COMMANDS}:
            return str(row[1])
        if row is not None and row[0] == agent_id and str(row[1]) == LEADER_SEARCH_RUN:
            return LEADER_SEARCH_RUN
        return active_run

    def _commands_for(self, agent_id: str, run_id: str) -> list[Command]:
        gameplay = self.store.pending_for(agent_id, run_id)
        seen = {cmd.command_id for cmd in gameplay}
        extra = [cmd for cmd in self.store.pending_assignments(agent_id) if cmd.command_id not in seen]
        return gameplay + extra

    # ----- FSM tick ------------------------------------------------------------------
    def tick(self) -> list[Command]:
        with self.lock:
            if self.plan is None or self.run is None:
                return []
            now = self.clock()
            links = self.links(now)
            obs = self.observations(now)
            results = self.store.results(self.plan.run_id, since=now - RESULT_WINDOW_SEC)
            issued: list[Command] = []
            if not self.plan.single_cycle:
                for m in self.pairs.values():
                    issued += m.step(now, obs, links, results)
                    self._remember_friendship(m, obs)
            issued += self.run.step(now, obs, links, results, now, lobby_pairs=snapshot_lobbies(
                self.agents, now=now, suspect_after=SUSPECT_AFTER_SEC, offline_after=OFFLINE_AFTER_SEC,
            ), invite=self._cycle_invite)
            if self.plan.single_cycle and self.run.state in (RunState.STOPPING, RunState.STOPPED):
                for operation in self.run.ctx.cycle_invites.values():
                    self.invites.cancel(operation)
                    self.accepts.cancel(operation)
            added = self.store.add_commands(issued)
            for c in added:
                self.store.event("command", run_id=self.plan.run_id, pair_id=c.pair_id, agent_id=c.agent_id,
                                 detail=f"{c.type.value} {c.command_id}", data=c.params or None)
            wanted = {c.command_id for c in issued}
            wanted |= {m.ctx.active.command_id for m in self.pairs.values() if m.ctx.active}
            wanted |= set(self.run.ctx.issued.values()) | self.operator_ids
            self.store.supersede(self.plan.run_id, wanted, ALWAYS_DELIVER)
            self.store.expire_pending(self.plan.run_id, now, now - 2 * self.plan.retry.command_timeout_sec)
            self._persist()
            return added

    def _remember_friendship(self, m: PairMachine, obs: dict[str, Observation]) -> None:
        if m.known_friends:
            return
        L, F = obs.get(m.pair.leader.agent_id), obs.get(m.pair.follower.agent_id)
        if L is not None and F is not None and m.friends(L, F):
            self.store.confirm_friendship(m.pair.leader.steam_id64, m.pair.follower.steam_id64)
            m.known_friends = True

    # ----- panel view ----------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        with self.lock:
            now = self.clock()
            links = self.links(now)
            out: dict[str, Any] = {"run_id": self.plan.run_id if self.plan else "",
                                   "run_state": self.run.state.value if self.run else "idle",
                                   "run_reason": describe(self.run.ctx.reason, self.run.ctx.detail)
                                   if self.run and self.run.ctx.reason else "",
                                   "cycles": self.run.ctx.cycles if self.run else 0,
                                   "failed_cycles": self.run.ctx.failed_cycles if self.run else 0,
                                   "wave": self.run.ctx.wave if self.run else 0,
                                   "pairs": [], "agents": {}}
            self._sync_search_timer(now)
            for agent_id, st in sorted(self.agents.items()):
                o = st.observation
                out["agents"][agent_id] = {
                    "computer": st.computer, "link": links[agent_id].value,
                    "seen_ago": round(now - st.last_seen, 1),
                    "cycle_protocol": st.cycle_protocol,
                    "steam_id64": o.steam_id64 if o else "", "identity": o.identity.value if o else "",
                    "cs2_running": bool(o.cs2_running) if o else False,
                    "screen": o.screen.value if o else "",
                    "console_diag": _console_diag_status(o),
                    "search_phase": self._search_phase(agent_id, now),
                    "lobby": list(o.lobby.members) if o else [],
                    "lobby_mode": o.lobby.mode if o else "", "lobby_map": o.lobby.map_id if o else "",
                    "self_is_leader": bool(o.lobby.self_is_leader) if o else False,
                    "lobby_evidence_level": o.lobby_evidence.level if o and o.lobby_evidence else "unknown",
                    "lobby_evidence_reason": o.lobby_evidence.reason if o and o.lobby_evidence else "no_evidence",
                    "invite_accept": self.accepts.status(agent_id, now) if getattr(self, "accepts", None) else {
                        "step": "", "reason": "", "point": [], "mode": "",
                        "sender_verified": False, "same_lobby_verified": False,
                    },
                    "incoming_invite": {
                        "step": o.incoming_invite.step if o and o.incoming_invite else "",
                        "reason": o.incoming_invite.reason if o and o.incoming_invite else "",
                        "sender_verified": bool(
                            o and o.incoming_invite and o.incoming_invite.step == "INVITE_FROM_EXPECTED_SENDER"
                        ),
                        "same_lobby_verified": False,
                    },
                    "lobby_party": {
                        "step": o.lobby_party.step if o and o.lobby_party else "",
                        "reason": o.lobby_party.reason if o and o.lobby_party else "",
                        "same_lobby_verified": False,
                    },
                    "lobby_visual": (
                        o.lobby_visual.aged(max(0.0, now - st.last_seen)).public_dict()
                        if o and o.lobby_visual else {
                            "state": "UNKNOWN", "reason": "no_evidence", "confidence": 0.0,
                            "member_count": None, "leader": "", "frame_age_sec": None,
                            "capture_usable": False, "features": [], "regions": [],
                            "width": 0, "height": 0, "process_token": "",
                            "visual_hint_only": True, "same_lobby_verified": False,
                        }
                    ),
                    "invite_from": o.invite.verified_sender if o else "",
                    "invite_status": o.invite.status.value if o else "unknown",
                    "invite_sender_name": o.invite.sender_name if o else "",
                    "invite_source": o.invite.source if o else "",
                    "invite_source_ok": bool(o.invite.source_ok) if o else False,
                    "invite_age_sec": None if not o or o.invite.observed_age_sec == float("inf")
                    else round(o.invite.observed_age_sec, 3),
                    "invite_process": o.invite.process_token if o else "",
                    "invite_visual_state": o.invite.visual_state if o else "",
                    "invite_visual_box": list(o.invite.visual_box) if o else [],
                    "invite_visual_evidence": list(o.invite.visual_evidence) if o else [],
                    "invite_visual_reason": o.invite.visual_reason if o else "",
                    "gsi_age": round(o.gsi.age_sec, 1) if o and o.gsi.age_sec != float("inf") else None,
                    "input_owner": o.input_owner if o else "", "worker": o.worker_running if o else False,
                    "preflight": "ok" if o and o.preflight_ok else ", ".join(o.preflight_failures) if o else "",
                    "active_command": o.active_command if o else "",
                }
            if self.plan:
                for p in self.plan.pairs:
                    m = self.pairs[p.pair_id]
                    out["pairs"].append({
                        "pair_id": p.pair_id, "state": m.state.value,
                        "reason": describe(m.ctx.reason, m.ctx.detail),
                        "halted": m.state in HALTED, "attempt": m.ctx.stage_attempts,
                        "leader": {"agent_id": p.leader.agent_id, "name": p.leader.display_name},
                        "follower": {"agent_id": p.follower.agent_id, "name": p.follower.display_name},
                    })
                out["events"] = self.store.events(self.plan.run_id, 40)
                out["commands"] = self.store.command_rows(self.plan.run_id, 30)
            book = getattr(self, "assignments", None)
            out["registrations"] = book.registration_public() if book is not None else []
            out["lobby_pairs"] = snapshot_lobbies(
                self.agents, now=now, suspect_after=SUSPECT_AFTER_SEC, offline_after=OFFLINE_AFTER_SEC,
            )
            out["diag_relation"] = compare_diag(self._diag_pairs()).value
            cycle_run = bool(self.plan and self.plan.single_cycle)
            message = {
                RunState.PREPARING: "Сборка лобби" if cycle_run and self.run.ctx.cycle_invites else "Подготовка",
                RunState.SEARCH_ARMED: "Поиск", RunState.SEARCHING: "Поиск", RunState.CONFIRMING: "Поиск",
                RunState.LOADING: "Проверка сервера", RunState.VERIFYING: "Проверка сервера",
                RunState.IN_MATCH: "Игровой этап", RunState.POST_MATCH: "Завершение", RunState.STOPPING: "Остановка",
                RunState.STOPPED: "Завершено" if cycle_run and self.run.ctx.reason in {"ok", "operator_stop"} else "Ошибка",
            }.get(self.run.state, "Подготовка") if cycle_run else "Подготовка"
            if cycle_run and self.run.state is RunState.STOPPED and self.run.ctx.reason == "match_proof_unavailable":
                message = "Ошибка: сервер UNVERIFIED"
            out["cycle"] = {
                "available": True, "active": bool(self.plan and self.plan.single_cycle
                                                  and self.run.state not in (RunState.IDLE, RunState.STOPPED)),
                "run_id": self.plan.run_id if self.plan and self.plan.single_cycle else "",
                "phase": self.run.state.value if self.plan and self.plan.single_cycle else "idle",
                "message": message,
                "server_status": "VERIFIED" if cycle_run and self.run.ctx.verdict == "same_match_confirmed" else
                "DIFFERENT" if cycle_run and self.run.ctx.verdict == "different_match_confirmed" else "UNVERIFIED",
            }
            out["leader_search"] = self._leader_search_view(now)
            return out

    def _note_diag(self, agent_id: str, previous: Observation | None, current: Observation | None) -> None:
        """Record an identifier change. A failed write does not change the heartbeat."""
        before = _diag_ids(previous)
        after = _diag_ids(current)
        if before == after or not any(before + after):
            return
        try:
            self.store.event(
                "console_diag",
                agent_id=agent_id,
                data={"match_id": after[0], "server_steamid": after[1], "identified_at": after[2]},
            )
        except Exception:
            return

    def _note_search_timer(self, agent_id: str, previous, current) -> None:
        """Record a timer change. A failed write does not change the heartbeat."""
        before = _timer_bits(previous)
        after = _timer_bits(current)
        if before == after:
            return
        try:
            self.store.event(
                "search_timer",
                agent_id=agent_id,
                data={
                    "usable": [before[0], after[0]],
                    "present": [before[1], after[1]],
                    "confirmed": [before[2], after[2]],
                },
            )
        except Exception:
            return

    def _sync_search_timer(self, now: float) -> None:
        """A usable frame updates the timer. A missed frame only ages out."""
        operation = str((self._leader_search or {}).get("operation_id") or "")
        if operation != self._search_operation:
            self._search_operation = operation
            self._search_acked = set()
            self._search_fresh_at = {}
        for agent_id, st in self.agents.items():
            obs = st.observation
            timer = obs.search_timer if obs is not None else None
            if timer is None or not timer.usable:
                continue
            held = max(0.0, now - st.last_seen) + obs.age_sec
            if held > VISUAL_TTL_SEC or obs.capture_age_sec > VISUAL_TTL_SEC:
                continue
            if timer.present and timer.confirmed:
                self._search_fresh_at[agent_id] = now
                self._search_acked.add(agent_id)
            else:
                self._search_fresh_at.pop(agent_id, None)

    def _search_phase(self, agent_id: str, now: float) -> str:
        fresh_at = self._search_fresh_at.get(agent_id)
        if fresh_at is not None and now - fresh_at <= VISUAL_TTL_SEC:
            return "Поиск идёт"
        launched = bool(self._leader_search) and not self._leader_search.get("cancel")
        if launched and agent_id not in self._search_acked:
            return "Ожидаем подтверждения"
        return ""

    def arm_leader_search(self) -> dict[str, Any]:
        """Schedule one Esc-then-GO click on both leaders. Does not start a run."""
        with self.lock:
            now = self.clock()
            pending = [
                command for command in self._pending_leader_commands()
                if str(command.params.get("operation_id") or "") not in self._cancelled_searches
            ]
            if pending:
                first = pending[0]
                return {
                    "ok": True, "duplicate": True,
                    "operation_id": str(first.params.get("operation_id") or ""),
                    "start_at_coordinator": float(first.params.get("start_at_coordinator") or 0),
                    "leaders": list(LEADER_SEARCH_AGENTS),
                }
            refusal = self._leader_search_refusal(now)
            if refusal:
                raise RuntimeError(refusal)
            operation_id = "search-" + uuid.uuid4().hex
            start_at = now + RetryPolicy().search_start_lead_sec
            commands = [
                Command(
                    f"{operation_id}-{agent_id}", LEADER_SEARCH_RUN, agent_id, CommandType.START_SEARCH,
                    {
                        "leader_search": True,
                        "operation_id": operation_id,
                        "start_at_coordinator": start_at,
                    },
                    "", 1, 12.0, now,
                )
                for agent_id in LEADER_SEARCH_AGENTS
            ]
            added = self.store.add_commands(commands)
            if len(added) != len(LEADER_SEARCH_AGENTS):
                raise RuntimeError("Команда поиска уже существует")
            self._leader_search = {
                "operation_id": operation_id, "start_at": start_at, "cancel": False,
            }
            self.store.event("leader_search", run_id=LEADER_SEARCH_RUN, detail=operation_id)
            return {
                "ok": True, "duplicate": False, "operation_id": operation_id,
                "start_at_coordinator": start_at, "leaders": list(LEADER_SEARCH_AGENTS),
            }

    def cancel_leader_search(self) -> dict[str, Any]:
        """Cancel this search. A click that already happened stays recorded."""
        with self.lock:
            state = self._leader_search
            operation_id = str((state or {}).get("operation_id") or "")
            if not operation_id:
                pending = self._pending_leader_commands()
                if not pending:
                    return {"ok": True, "cancelled": False}
                operation_id = str(pending[0].params.get("operation_id") or "")
            if operation_id in self._cancelled_searches:
                return {"ok": True, "cancelled": True, "operation_id": operation_id}
            self._cancelled_searches.add(operation_id)
            start_at = float((state or {}).get("start_at") or 0)
            if state is None:
                pending = self._pending_leader_commands()
                if pending:
                    start_at = float(pending[0].params.get("start_at_coordinator") or 0)
            self._leader_search = {
                "operation_id": operation_id, "start_at": start_at, "cancel": True,
            }
            self.store.event("leader_search_cancel", run_id=LEADER_SEARCH_RUN, detail=operation_id)
            self._queue_search_cancel(operation_id, self.clock())
            return {"ok": True, "cancelled": True, "operation_id": operation_id}

    def _queue_search_cancel(self, operation_id: str, now: float) -> None:
        """One cancel click for a leader whose search click was already sent."""
        rows = {
            row["command_id"]: row
            for row in self.store.command_rows(LEADER_SEARCH_RUN, 50)
        }
        commands = []
        for agent_id in LEADER_SEARCH_AGENTS:
            command_id = f"{operation_id}-cancel-{agent_id}"
            if self.store.command_owner(command_id) is not None:
                continue
            started = rows.get(f"{operation_id}-{agent_id}") or {}
            if str((started.get("result") or {}).get("detail") or "") != "click_sent":
                continue
            commands.append(Command(
                command_id, LEADER_SEARCH_RUN, agent_id, CommandType.CANCEL_SEARCH,
                {"operation_id": operation_id}, "", 1, 12.0, now,
            ))
        if commands:
            self.store.add_commands(commands)

    def _pending_leader_commands(self, agent_id: str | None = None) -> list[Command]:
        agents = (agent_id,) if agent_id else LEADER_SEARCH_AGENTS
        found: list[Command] = []
        for candidate in agents:
            for command in self.store.pending_for(candidate, LEADER_SEARCH_RUN):
                if command.type is CommandType.START_SEARCH and command.params.get("leader_search") is True:
                    found.append(command)
        return found

    def _queue_search_accept(self, agent_id: str, obs: Observation, now: float) -> str:
        """One accept when this search shows the same ticket, the confirm window and the green button.

        The frame must still be fresh. The new command is returned so this heartbeat can
        hold it. The next heartbeat delivers it, and a stop that lands in between still wins.
        """
        state = self._leader_search
        if not state or state.get("cancel") or obs.screen is not Screen.MATCH_CONFIRM:
            return ""
        if not getattr(obs, "accept_button", False):
            return ""
        if obs.capture_age_sec > VISUAL_TTL_SEC or obs.age_sec > VISUAL_TTL_SEC:
            return ""
        if compare_diag(self._diag_pairs()) is not SessionRelation.SAME:
            return ""
        operation_id = str(state.get("operation_id") or "")
        if not operation_id:
            return ""
        command_id = f"{operation_id}-accept-{agent_id}"
        if self.store.command_owner(command_id) is not None:
            return ""
        self.store.add_commands([
            Command(
                command_id, LEADER_SEARCH_RUN, agent_id, CommandType.ACCEPT_MATCH,
                {"operation_id": operation_id}, "", 1, 12.0, now,
            )
        ])
        return command_id

    def _leader_search_cancel_for(self, agent_id: str) -> str:
        for command in self.store.pending_for(agent_id, LEADER_SEARCH_RUN):
            if command.type is CommandType.START_SEARCH and command.params.get("leader_search") is not True:
                continue
            if command.type not in (CommandType.START_SEARCH, CommandType.ACCEPT_MATCH):
                continue
            operation_id = str(command.params.get("operation_id") or "")
            if operation_id in self._cancelled_searches:
                return operation_id
        return ""

    def _leader_search_refusal(self, now: float) -> str:
        links = self.links(now)
        for agent_id, title in (("pc2", "PC-02"), ("pc3", "PC-03")):
            if links.get(agent_id) is not Link.HEALTHY:
                return f"{title} не на связи"
        pairs = {
            item["pair_id"]: item for item in snapshot_lobbies(
                self.agents, now=now, suspect_after=SUSPECT_AFTER_SEC, offline_after=OFFLINE_AFTER_SEC,
            )
        }
        for pair_id, title in (("pair-1", "Лобби PC-02"), ("pair-2", "Лобби PC-03")):
            if not (pairs.get(pair_id) or {}).get("visual_ready"):
                return f"{title} не подтверждено 2/2"
        if (self.plan is not None and self.plan.single_cycle and self.run is not None
                and self.run.state not in (RunState.IDLE, RunState.STOPPED)):
            return "Однократный цикл ещё выполняется"
        return ""

    def _leader_search_view(self, now: float) -> dict[str, Any]:
        refusal = self._leader_search_refusal(now)
        latest: dict[str, dict[str, Any]] = {}
        for row in self.store.command_rows(LEADER_SEARCH_RUN, 20):
            if row["type"] == CommandType.START_SEARCH.value and row["agent_id"] not in latest:
                latest[row["agent_id"]] = row
        cancel = bool(self._leader_search and self._leader_search.get("cancel"))
        armed = self._leader_search is not None and not cancel
        leaders = {
            agent_id: self._leader_result_text(latest.get(agent_id), cancel=cancel)
            for agent_id in LEADER_SEARCH_AGENTS
        }
        if armed or any(item["state"] != "idle" for item in leaders.values()):
            message = " · ".join(
                f"{title}: {leaders[agent_id]['text']}"
                for agent_id, title in (("pc2", "PC-02"), ("pc3", "PC-03"))
            )
        else:
            message = refusal or "Готов к поиску"
        start_at = None
        if self._leader_search is not None:
            start_at = self._leader_search.get("start_at")
        return {
            "ready": refusal == "" and not armed,
            "armed": armed,
            "reason": refusal,
            "message": message,
            "start_at_coordinator": start_at,
            "leaders": leaders,
        }

    def _leader_result_text(self, row: dict[str, Any] | None, *, cancel: bool) -> dict[str, str]:
        if row is None:
            return {"state": "idle", "text": "нет команды"}
        result = row.get("result") or {}
        detail = str(result.get("detail") or "")
        reason = str(result.get("reason") or "")
        if row["status"] in ("pending", "accepted"):
            if cancel:
                return {"state": "cancel_requested", "text": "отмена запрошена"}
            return {"state": "scheduled", "text": "клик запланирован"}
        if detail == "click_sent":
            return {"state": "clicked", "text": "Клик отправлен"}
        if reason == "operator_stop":
            return {"state": "cancelled", "text": "отменено до клика"}
        if "после времени Esc" in detail:
            return {"state": "late", "text": detail}
        return {"state": "failed", "text": detail or reason or str(row["status"])}
