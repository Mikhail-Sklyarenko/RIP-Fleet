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
    ASSIGNMENT_COMMANDS, Command, CommandResult, CommandType, Link, Observation, ResultStatus, RunPlan, to_dict,
)
from core.wingman_fleet.pair_fsm import HALTED, PairCtx, PairMachine
from core.wingman_fleet.reasons import describe
from core.wingman_fleet.run_fsm import RunCtx, RunMachine, RunState
from core.wingman_fleet.assignments import AssignmentError
from core.wingman_fleet.store import FleetStore

SUSPECT_AFTER_SEC = 1.5
OFFLINE_AFTER_SEC = 3.0
GAMEPLAY_TTL_SEC = 1.5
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
        self.log(f"fleet: resumed run {plan.run_id} in {self.run.state.value}")

    def _install(self, plan: RunPlan, state: dict[str, Any] | None) -> None:
        state = state or {}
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
            st.boot_id = boot_id
            st.computer = str(payload.get("computer", ""))
            st.protocol = obs.protocol
            st.last_seen, st.observation, st.received_at = now, obs, now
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
            commands, gameplay, run_id = [], None, ""
            if self.plan is not None and agent_id in self.plan.agent_ids:
                run_id = self.plan.run_id
                commands = [to_dict(c) for c in self._commands_for(agent_id, run_id)]
                attempt = self.run.gameplay_admitted(agent_id, self.links(now)) if self.run else ""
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
            body = {"ok": True, "server_time": now, "run_id": run_id, "commands": commands,
                    "gameplay": gameplay, "protocol": PROTOCOL_VERSION,
                    "accepted_results": accepted}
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
            for m in self.pairs.values():
                issued += m.step(now, obs, links, results)
                self._remember_friendship(m, obs)
            issued += self.run.step(now, obs, links, results, now)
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
            for agent_id, st in sorted(self.agents.items()):
                o = st.observation
                out["agents"][agent_id] = {
                    "computer": st.computer, "link": links[agent_id].value,
                    "seen_ago": round(now - st.last_seen, 1),
                    "steam_id64": o.steam_id64 if o else "", "identity": o.identity.value if o else "",
                    "cs2_running": bool(o.cs2_running) if o else False,
                    "screen": o.screen.value if o else "", "lobby": list(o.lobby.members) if o else [],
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
            return out
