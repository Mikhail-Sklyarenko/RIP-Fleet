"""Agent service loop: heartbeat, exactly-once command execution, gameplay lease.

Safety rules enforced locally, independent of the coordinator:
* gameplay runs only while a lease from a recent heartbeat is valid (TTL);
* coordinator unreachable for OFFLINE_AFTER_SEC -> cancel automation, release inputs;
* SAFE_STOP / STOP_GAMEPLAY pre-empt whatever command is running.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from collections import deque
from dataclasses import replace
from typing import Any, Callable

from core.wingman_fleet import PROTOCOL_VERSION
from core.wingman_fleet.accounts import CatalogError
from core.wingman_fleet.models import (
    ASSIGNMENT_COMMANDS, Command, CommandResult, CommandType, Identity, Observation, ResultStatus, Screen, to_dict,
)
from core.wingman_fleet.reasons import Reason
from modules.fleet_agent.backend import ExecContext, GameBackend
from modules.fleet_agent.journal import CommandJournal, JournalCorrupt
from modules.fleet_agent.transport import Transport, TransportError

HEARTBEAT_SEC = 0.5
OFFLINE_AFTER_SEC = 3.0
URGENT = frozenset({CommandType.SAFE_STOP, CommandType.STOP_GAMEPLAY})
_OBSERVER_ALLOWED = frozenset({CommandType.SAFE_STOP, CommandType.STOP_GAMEPLAY})


def observer_test_enabled() -> bool:
    """True only for the manual read-only invite trial. The normal agent stays unchanged."""
    return os.environ.get("CS2_INVITE_OBSERVER_TEST", "").strip().lower() in {"1", "true", "yes", "on"}


class _CommandCancel:
    """Cancel flag captured by one command. A later clear cannot revive it."""

    def __init__(self, source: threading.Event, epoch: int, service: "AgentService"):
        self._source = source
        self._epoch = epoch
        self._service = service
        self._stuck = False

    def is_set(self) -> bool:
        if (self._stuck or self._source.is_set() or self._service.epoch != self._epoch
                or self._service.session_stopped):
            self._stuck = True
        return self._stuck


class _LeaderSearchCancel:
    """Cancel for one leader-search operation. The session latch does not set it."""

    def __init__(self, service: "AgentService", operation_id: str):
        self._service = service
        self._operation_id = operation_id
        self._stuck = False

    def is_set(self) -> bool:
        if (self._stuck or self._service._stop.is_set()
                or self._operation_id in self._service._cancelled_leader_searches):
            self._stuck = True
        return self._stuck


class AgentService:
    def __init__(self, agent_id: str, backend: GameBackend, transport: Transport, journal: CommandJournal, *,
                 token: str, build_version: str, resource_manifest: str, computer: str = "", inline: bool = False,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 log: Callable[[str], None] | None = None, catalog: Any = None, agent_token: str = "",
                 registration_generation: int = 0):
        self.agent_id, self.backend, self.transport, self.journal = agent_id, backend, transport, journal
        self.token = token
        self.catalog = catalog
        self.agent_token = agent_token
        self.registration_generation = int(registration_generation or 0)
        self.build_version, self.resource_manifest = build_version, resource_manifest
        self.computer = computer
        self.inline, self.clock, self.wall = inline, clock, wall
        self.log = log or (lambda _m: None)
        self.boot_id = uuid.uuid4().hex
        self.process_generation = 0
        self.sequence = 0
        self.clock_offset = 0.0
        self.lease_attempt = ""
        self.lease_until = 0.0
        self.last_ok = clock()
        self.offline = False
        self.queue: deque[Command] = deque()
        self.current: Command | None = None
        self.cancel = threading.Event()
        self._cancelled_leader_searches: set[str] = set()
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.last_error = ""
        self.run_id = ""
        self.epoch = 0
        self.session_stopped = False
        self._run_released = False
        self._session_generation = 0
        self._lease_generation = 0
        self._fail_closed = False
        self._shut_down = False
        self._draining = False
        self._expected_generation = 0
        self._restore_session()
        self._claim_process()
        self._restore_expected_identity()

    def _claim_process(self) -> None:
        from modules.fleet_agent.journal import JournalCorrupt
        try:
            self.process_generation = self.journal.claim_process_generation()
            if self.registration_generation <= 0:
                self.registration_generation = self.journal.load_registration()
        except JournalCorrupt as exc:
            self.process_generation = 0
            self._fail_closed = True
            self.session_stopped = True
            self.cancel.set()
            self.last_error = f"journal corrupt: {exc}"

    def _restore_session(self) -> None:
        try:
            run_id, stopped, generation = self.journal.load_session()
        except JournalCorrupt as exc:
            self._fail_closed = True
            self.session_stopped = True
            self.cancel.set()
            self.last_error = f"journal corrupt: {exc}"
            return
        self.run_id = run_id
        self._session_generation = generation
        if stopped and run_id:
            self.session_stopped = True
            self.cancel.set()
            self._run_released = False

    def _restore_expected_identity(self) -> None:
        """Reapply a committed expected SteamID64. This does not mark the account verified."""
        catalog = self.catalog
        if catalog is None or not hasattr(catalog, "active_committed"):
            return
        row = catalog.active_committed()
        if row is None:
            return
        steam = str(row["steam_id64"] or "")
        if not steam:
            return
        try:
            self._install_expected(steam, int(row["generation"] or 0))
        except Exception:
            self.last_error = "expected identity was not restored"

    def _install_expected(self, steam_id64: str, generation: int) -> None:
        if int(generation) < int(self._expected_generation):
            return
        apply = getattr(self.backend, "apply_identity_assignment", None)
        if apply is None:
            return
        apply(steam_id64)
        self._expected_generation = int(generation)

    def _identity_locked(self) -> bool:
        if self.lease_attempt:
            return True
        return bool(getattr(self.backend, "_lease", ""))

    def _persist_session(self) -> None:
        if self._fail_closed:
            return
        self.journal.save_session(self.run_id, self.session_stopped, self._session_generation)

    # ----- clocks / lease ------------------------------------------------------------
    def coordinator_time(self) -> float:
        return self.wall() + self.clock_offset

    def _gameplay_blocked(self) -> bool:
        return self.session_stopped or self._stop.is_set()

    def _set_lease(self, gameplay: dict[str, Any] | None, now: float) -> None:
        with self._lock:
            if self._gameplay_blocked():
                self.lease_attempt, self.lease_until = "", 0.0
            elif gameplay and gameplay.get("attempt_id"):
                self.lease_attempt = str(gameplay["attempt_id"])
                self.lease_until = now + float(gameplay.get("ttl_sec", 1.5))
            else:
                self.lease_attempt, self.lease_until = "", 0.0
            grant = self.lease_attempt
            self._lease_generation += 1
            generation = self._lease_generation
        self._push_lease(generation)
        with self._lock:
            # The apply above can return after SAFE_STOP already wrote a newer decision.
            superseded = (
                generation != self._lease_generation
                or self._gameplay_blocked()
                or self.lease_attempt != grant
            )
            if superseded and generation == self._lease_generation:
                self.lease_attempt, self.lease_until = "", 0.0
                self._lease_generation += 1
            follow = self._lease_generation if superseded else 0
        if follow:
            self._push_lease(follow)

    def enforce_lease(self) -> None:
        with self._lock:
            if self.lease_attempt and self.clock() > self.lease_until:
                self.log("agent: gameplay lease expired — revoking inputs")
                self.lease_attempt, self.lease_until = "", 0.0
            else:
                return
        self._push_lease(self._lease_generation)

    def _push_lease(self, generation: int | None = None) -> None:
        try:
            attempt = self.lease_attempt
            setter = self.backend.set_gameplay
            names = getattr(getattr(setter, "__code__", None), "co_varnames", ())
            if generation is not None and "generation" in names:
                setter(attempt, generation)
            else:
                setter(attempt)
        except Exception as exc:
            self.log(f"agent: set_gameplay failed: {exc!r}")
            self.backend.safe_stop("lease update failed")

    # ----- observation ---------------------------------------------------------------
    def _follow_console(self, obs: Observation) -> None:
        """Tail console.log after the search timer confirms. No match commands."""
        from core.wingman_fleet.console_diag import ConsoleTail, console_log_beside, follow_observation
        tail = getattr(self, "_console_tail", None)
        if tail is None:
            tail = ConsoleTail(clock=self.wall, log=self.log)
            self._console_tail = tail
        timer = obs.search_timer
        if timer.usable:
            searching = bool(timer.present and timer.confirmed)
        else:
            searching = tail.searching
        path = None
        config = getattr(self.backend, "config", None)
        raw = str(getattr(config, "cs2_path", "") or "").strip().strip('"')
        if raw:
            path = console_log_beside(raw)
        follow_observation(tail, searching=searching, screen=obs.screen.value, path=path)

    def _console_diag_view(self) -> "ConsoleDiagView":
        from core.wingman_fleet.models import ConsoleDiagView

        def identity(tail) -> tuple[str, str, str]:
            if not getattr(tail, "active", False):
                return "", "", ""
            sessions = [
                item for item in tail.report.sessions
                if isinstance(item.match_id, str) and item.match_id.isdigit() and len(item.match_id) >= 16
                and isinstance(item.server_steamid, str) and item.server_steamid.isdigit()
                and len(item.server_steamid) == 17
            ]
            if not sessions:
                return "", "", ""
            current = sessions[-1]
            if current.contradictory:
                return "", "", ""
            return current.match_id, current.server_steamid, str(current.ticket_at or "")

        tail = getattr(self, "_console_tail", None)
        if tail is None:
            return ConsoleDiagView()
        raw = tail.view()
        match_id, server_steamid, identified_at = identity(tail)
        return ConsoleDiagView(
            watching=bool(raw.get("watching")),
            log=str(raw.get("log") or ""),
            last_event=str(raw.get("last_event") or "")[:32],
            network=bool(raw.get("network")),
            error=str(raw.get("error") or "")[:80],
            match_id=match_id,
            server_steamid=server_steamid,
            identified_at=identified_at,
        )

    def observe(self) -> Observation:
        try:
            base = self.backend.observe()
        except Exception as exc:  # no evidence is never success
            self.last_error = f"observe failed: {exc!r}"
            if getattr(self, "_last_observe_logged", None) != self.last_error:
                self.log(f"agent: {self.last_error}")
                self._last_observe_logged = self.last_error
            base = Observation(self.agent_id, 0, screen=Screen.UNKNOWN)
        self.sequence += 1
        return replace(base, agent_id=self.agent_id, sequence=self.sequence, protocol=PROTOCOL_VERSION,
                       build_version=self.build_version, resource_manifest=self.resource_manifest,
                       active_command=self.current.command_id if self.current else "")

    # ----- heartbeat -----------------------------------------------------------------
    def tick(self) -> bool:
        if self._fail_closed or self.process_generation < 1:
            self.last_error = self.last_error or "process generation is not available"
            return False
        now = self.clock()
        self.enforce_lease()
        obs = self.observe()
        try:
            self._follow_console(obs)
            reported = self._console_diag_view()
        except Exception as exc:
            self.log(f"console diag: {exc!r}")
            from core.wingman_fleet.models import ConsoleDiagView
            reported = ConsoleDiagView(error="diag_failed")
        from dataclasses import replace as _replace_diag
        obs = _replace_diag(obs, console_diag=reported)
        results = self.journal.unacked()
        # START_GAMEPLAY is a long-running command. Acknowledge ownership while
        # the existing executor is inside the worker, without running it twice.
        current = self.current
        if current is not None and current.type is CommandType.START_GAMEPLAY:
            known = self.journal.known(current.command_id)
            if known is not None and known[0] == "running":
                results.append(CommandResult(current.command_id, ResultStatus.ACCEPTED))
        payload = {
            "boot_id": self.boot_id, "computer": self.computer, "token": self.token,
            "process_generation": self.process_generation,
            "registration_generation": self.registration_generation,
            "observation": to_dict(obs), "results": [to_dict(r) for r in results],
            "catalog_ops": True,
            "account_import": True,
            "account_launch": True,
            "lobby_prepare": True,
            "invite_send": True,
            "invite_accept": True,
            "cycle_protocol": 3,
        }
        pending_import = getattr(self, "_import_result", None)
        if isinstance(pending_import, dict):
            payload["import_result"] = {
                "operation_id": str(pending_import.get("operation_id") or ""),
                "saved": pending_import.get("saved") is True,
                "login": str(pending_import.get("login") or ""),
                "error": str(pending_import.get("error") or ""),
            }
        pending_launch = self._launch_desk_unsent()
        if isinstance(pending_launch, dict):
            payload["launch_result"] = {
                "operation_id": str(pending_launch.get("operation_id") or ""),
                "login": str(pending_launch.get("login") or ""),
                "status": str(pending_launch.get("status") or ""),
                "error": str(pending_launch.get("error") or ""),
                "stage": str(pending_launch.get("stage") or ""),
                "error_code": str(pending_launch.get("error_code") or ""),
                "lobby_step": str(pending_launch.get("lobby_step") or ""),
                "lobby_error": str(pending_launch.get("lobby_error") or ""),
            }
        pending_lobby = self._lobby_desk_unsent()
        if isinstance(pending_lobby, dict):
            payload["lobby_result"] = {
                "operation_id": str(pending_lobby.get("operation_id") or ""),
                "login": str(pending_lobby.get("login") or ""),
                "lobby_step": str(pending_lobby.get("lobby_step") or ""),
                "lobby_error": str(pending_lobby.get("lobby_error") or ""),
            }
        pending_invite = self._invite_desk_unsent()
        if isinstance(pending_invite, dict):
            payload["invite_result"] = {
                "operation_id": str(pending_invite.get("operation_id") or ""),
                "leader_login": str(pending_invite.get("leader_login") or ""),
                "follower_login": str(pending_invite.get("follower_login") or ""),
                "invite_step": str(pending_invite.get("invite_step") or ""),
                "invite_error": str(pending_invite.get("invite_error") or ""),
            }
        pending_accept = getattr(self, "_accept_unsent", None)
        if isinstance(pending_accept, dict):
            payload["accept_result"] = {
                "operation_id": str(pending_accept.get("operation_id") or ""),
                "step": str(pending_accept.get("step") or ""),
                "reason": str(pending_accept.get("reason") or ""),
                "point": list(pending_accept.get("point") or []),
                "mode": "ACTIVE" if pending_accept.get("mode") == "ACTIVE" else "DRY_RUN",
            }
        if self.agent_token:
            payload["agent_token"] = self.agent_token
        if self.catalog is not None:
            snapshot = self.catalog.snapshot(boot_id=self.boot_id, sequence=self.sequence).as_dict()
            snapshot["process_generation"] = self.process_generation
            snapshot["registration_generation"] = self.registration_generation
            payload["catalog"] = snapshot
        t0 = self.wall()
        try:
            resp = self.transport.heartbeat(payload)
        except TransportError as exc:
            self._link_down(now, str(exc))
            return False
        t1 = self.wall()
        accepted = resp.get("accepted_results")
        if isinstance(accepted, list):
            sent = {r.command_id for r in results}
            self.journal.ack([str(cid) for cid in accepted if str(cid) in sent])
        if "server_time" in resp:
            self.clock_offset = float(resp["server_time"]) - (t0 + t1) / 2.0
        if not resp.get("ok"):
            self.last_error = str(resp.get("error"))
            self._link_down(now, self.last_error, hard=True)
            return False
        # Admit manual STOP before optional heartbeat callbacks can interrupt the response.
        early_stop_ids = self._receive_operator_stops(resp)
        if isinstance(pending_import, dict) and resp.get("import_accepted") == pending_import.get("operation_id"):
            self._import_result = None
        if isinstance(pending_launch, dict) and resp.get("launch_accepted") == pending_launch.get("operation_id"):
            self._launch_desk().ack(str(pending_launch.get("operation_id") or ""))
        if isinstance(pending_lobby, dict) and resp.get("lobby_accepted") == pending_lobby.get("operation_id"):
            self._lobby_desk().ack(str(pending_lobby.get("operation_id") or ""))
        if isinstance(pending_invite, dict) and resp.get("invite_accepted") == pending_invite.get("operation_id"):
            self._invite_desk().ack(str(pending_invite.get("operation_id") or ""))
        pending_accept = getattr(self, "_accept_unsent", None)
        if isinstance(pending_accept, dict) and resp.get("accept_accepted") == pending_accept.get("operation_id"):
            self._accept_unsent = None
        bundle = resp.get("account_import")
        if isinstance(bundle, dict):
            from modules.fleet_agent.account_import import apply_account_import
            try:
                self._import_result = apply_account_import(self.catalog, bundle)
            except Exception:
                self._import_result = {
                    "operation_id": str(bundle.get("operation_id") or ""),
                    "saved": False,
                    "login": str(bundle.get("login") or ""),
                    "error": "Не удалось сохранить аккаунт.",
                }
        launch = resp.get("account_launch")
        if isinstance(launch, dict):
            runner = getattr(self, "_launch_runner", None) or self._run_saved_account
            self._launch_desk().accept(launch, runner)
        lobby = resp.get("lobby_prepare")
        if isinstance(lobby, dict):
            runner = getattr(self, "_lobby_runner", None) or self._prepare_saved_lobby
            self._lobby_desk().accept(lobby, runner)
        invite = resp.get("invite_send")
        if self.offline:
            self.log("agent: coordinator link restored")
        self.offline, self.last_ok, self.last_error = False, now, ""
        self._rotate_run(str(resp.get("run_id", "")))
        if not self.session_stopped and not self._fail_closed and not self._stop.is_set():
            self.cancel.clear()
        cancel_search = str(resp.get("leader_search_cancel") or "")
        if cancel_search:
            self._cancelled_leader_searches.add(cancel_search)
        commands = tuple(Command.from_dict(raw) for raw in resp.get("commands") or ())
        if isinstance(invite, dict):
            self._start_invite(invite, allow_stopped=not any(cmd.type in URGENT for cmd in commands))
        accept = resp.get("invite_accept")
        if isinstance(accept, dict):
            self._consider_accept(accept, obs)
        self._set_lease(resp.get("gameplay"), now)
        server_time = float(resp.get("server_time", self.wall()))
        for cmd in commands:
            if cmd.command_id not in early_stop_ids:
                self._accept(cmd, server_time)
        if self.inline:
            self.drain()
        return True

    def _link_down(self, now: float, why: str, hard: bool = False) -> None:
        self.last_error = why
        if hard or now - self.last_ok > OFFLINE_AFTER_SEC:
            self._set_lease(None, now)
            if not self.offline:
                self.offline = True
                self.log(f"agent: coordinator unreachable ({why}) — automation cancelled, inputs released")
                self._invalidate_queue(Reason.AGENT_OFFLINE.value, why, latch=False)
                self.backend.safe_stop("coordinator offline")
        else:
            self.enforce_lease()

    # ----- commands ------------------------------------------------------------------
    def _rotate_run(self, run_id: str) -> None:
        """A new run_id drops the previous session. The first bind does not."""
        with self._lock:
            if run_id == self.run_id:
                return
            previous = self.run_id
            self.run_id = run_id
            # The first bind has no session to drop. An empty gap after a real run does.
            if not previous and not (run_id and self._run_released):
                return
            pending = list(self.queue)
            self.queue.clear()
            self.epoch += 1
            self._run_released = not bool(run_id)
            if run_id:
                if self._fail_closed:
                    self.session_stopped = True
                else:
                    self.session_stopped = False
                    self.cancel.clear()
            self._session_generation += 1
        detail = f"run changed to {run_id}" if run_id else "coordinator has no run"
        self._fail_queued(pending, Reason.OPERATOR_STOP.value, detail)
        self._persist_session()

    def _receive_operator_stops(self, resp: dict[str, Any]) -> set[str]:
        """Admit an explicit operator cancel from a successful heartbeat before optional tasks."""
        handled: set[str] = set()
        raw_commands = resp.get("commands") or ()
        if not isinstance(raw_commands, (list, tuple)):
            return handled
        # Do not change the precedence of emergency/global stop commands.
        if any(isinstance(raw, dict) and raw.get("type") in
               {kind.value for kind in URGENT} for raw in raw_commands):
            return handled
        for raw in raw_commands:
            if not isinstance(raw, dict) or raw.get("type") != CommandType.CANCEL_SEARCH.value:
                continue
            try:
                cmd = Command.from_dict(raw)
                if not self._is_search_cancel(cmd) or cmd.agent_id != self.agent_id:
                    continue
                self.log(f"STOP_TRACE received {cmd.command_id}")
                self._rotate_run(str(resp.get("run_id", "")))
                self._cancelled_leader_searches.add(str(cmd.params["operation_id"]))
                self._accept(cmd, float(resp.get("server_time", self.wall())))
                known = self.journal.known(cmd.command_id)
                if known is not None:
                    handled.add(cmd.command_id)
                self.log(f"STOP_TRACE journal {cmd.command_id}: {known[0] if known else 'not_admitted'}")
            except Exception as exc:
                self.log(f"STOP_TRACE admission failed: {type(exc).__name__}")
        return handled

    def _accept(self, cmd: Command, server_time: float) -> None:
        if self._fail_closed or cmd.agent_id != self.agent_id:
            return
        known = self.journal.known(cmd.command_id)
        if known is not None:
            if known[0] == "done":
                self.journal.requeue_result(cmd.command_id)
            return
        if not self.journal.begin(cmd):
            return
        if server_time > cmd.issued_at + cmd.deadline_sec:
            self.journal.finish(CommandResult(cmd.command_id, ResultStatus.EXPIRED, Reason.COMMAND_TIMEOUT.value,
                                              "received after its deadline"))
            return
        if self._is_search_cancel(cmd):
            with self._lock:
                if self._stop.is_set():
                    rejected = True
                else:
                    rejected = False
                    self.queue.append((cmd, self.epoch))
                    self._wake.set()
            if rejected:
                self._fail(cmd, Reason.OPERATOR_STOP.value, "cancelled")
            return
        leader_search = self._search_bound(cmd)
        if (not leader_search and cmd.type not in ASSIGNMENT_COMMANDS and self.run_id and cmd.run_id
                and cmd.run_id != self.run_id):
            self._fail(cmd, Reason.OPERATOR_STOP.value, "stale run")
            return
        if leader_search:
            operation = str(cmd.params.get("operation_id") or "")
            with self._lock:
                rejected = self._stop.is_set() or operation in self._cancelled_leader_searches
                if not rejected:
                    self.queue.append((cmd, self.epoch))
                    self._wake.set()
            if rejected:
                detail = "отменено до клика" if operation in self._cancelled_leader_searches else "cancelled"
                self._fail(cmd, Reason.OPERATOR_STOP.value, detail)
            return
        if cmd.type in ASSIGNMENT_COMMANDS:
            self._run(cmd)
            return
        if cmd.type in URGENT:
            # SAFE_STOP latches the session. STOP_GAMEPLAY only drops the queue.
            self._invalidate_queue(Reason.OPERATOR_STOP.value, cmd.type.value,
                                   latch=cmd.type is CommandType.SAFE_STOP)
            self._run(cmd)
            return
        with self._lock:
            if self.session_stopped or self.cancel.is_set() or self._stop.is_set():
                rejected = True
            else:
                rejected = False
                self.queue.append((cmd, self.epoch))
                self._wake.set()
        if rejected:
            self._fail(cmd, Reason.OPERATOR_STOP.value, "cancelled")

    def _invalidate_queue(self, reason: str, detail: str, *, latch: bool) -> None:
        with self._lock:
            self.epoch += 1
            self.cancel.set()
            if latch:
                self.session_stopped = True
                self.lease_attempt, self.lease_until = "", 0.0
                self._lease_generation += 1
                self._session_generation += 1
            pending = list(self.queue)
            self.queue.clear()
            generation = self._lease_generation if latch else None
        self._fail_queued(pending, reason, detail)
        if latch:
            self._persist_session()
            self._push_lease(generation)

    def _fail_queued(self, pending: list, reason: str, detail: str) -> None:
        for item in pending:
            cmd = item[0] if isinstance(item, tuple) else item
            self._fail(cmd, reason, detail)

    def _fail(self, cmd: Command, reason: str, detail: str) -> None:
        known = self.journal.known(cmd.command_id)
        if known is None or known[0] != "running":
            return
        self.journal.finish(CommandResult(cmd.command_id, ResultStatus.FAILED, reason, detail))

    def _cancel_view(self, epoch: int) -> _CommandCancel:
        return _CommandCancel(self.cancel, epoch, self)

    def _is_leader_search(self, cmd: Command) -> bool:
        return cmd.type is CommandType.START_SEARCH and cmd.params.get("leader_search") is True

    def _search_bound(self, cmd: Command) -> bool:
        """Search click, or the accept issued for that same search. A stop latch does not block either."""
        if self._is_leader_search(cmd):
            return True
        return (cmd.type is CommandType.ACCEPT_MATCH and cmd.run_id == "leader-search"
                and bool(cmd.params.get("operation_id")))

    def _is_search_cancel(self, cmd: Command) -> bool:
        """The cancel click for a search whose GO click was already sent."""
        return (cmd.type is CommandType.CANCEL_SEARCH and cmd.run_id == "leader-search"
                and bool(cmd.params.get("operation_id")))

    def _run(self, cmd: Command, epoch: int | None = None) -> None:
        if self._is_search_cancel(cmd):
            if self._stop.is_set() or self._fail_closed:
                self._fail(cmd, Reason.OPERATOR_STOP.value, "cancelled")
                return
            if self.coordinator_time() > cmd.issued_at + cmd.deadline_sec:
                self.journal.finish(CommandResult(cmd.command_id, ResultStatus.EXPIRED,
                                                  Reason.COMMAND_TIMEOUT.value,
                                                  "expired before execution"))
                return
            view = threading.Event()
            leader_search = False
        else:
            leader_search = self._search_bound(cmd)
        if cmd.type in ASSIGNMENT_COMMANDS and (self._stop.is_set() or self._fail_closed):
            self._fail(cmd, Reason.OPERATOR_STOP.value, "agent is stopped")
            return
        if leader_search:
            operation = str(cmd.params.get("operation_id") or "")
            bound = self.epoch if epoch is None else epoch
            if self._stop.is_set() or bound != self.epoch or operation in self._cancelled_leader_searches:
                detail = "отменено до клика" if operation in self._cancelled_leader_searches else "cancelled"
                self._fail(cmd, Reason.OPERATOR_STOP.value, detail)
                return
            view = _LeaderSearchCancel(self, operation)
        elif not self._is_search_cancel(cmd) and cmd.type not in URGENT and cmd.type not in ASSIGNMENT_COMMANDS:
            with self._lock:
                bound = self.epoch if epoch is None else epoch
                stale = self.cancel.is_set() or self.session_stopped or bound != self.epoch
            if stale:
                self._fail(cmd, Reason.OPERATOR_STOP.value, "cancelled")
                return
            view = self._cancel_view(bound)
        elif not self._is_search_cancel(cmd):
            bound = self.epoch
            view = self._cancel_view(bound)
        if observer_test_enabled() and cmd.type not in _OBSERVER_ALLOWED:
            self.log(f"agent: refused {cmd.type.value} in the read-only invite observer")
            self.journal.finish(CommandResult(
                cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value,
                "read-only invite observer does not control CS2",
            ))
            return
        cancelled_before = view.is_set()
        ctx = ExecContext(view, self.coordinator_time, lambda: self.lease_attempt)
        try:
            if cmd.type in (CommandType.BIND_ACCOUNT, CommandType.REGISTER_ACCOUNT):
                result = self._apply_catalog_command(cmd)
            elif cmd.type is CommandType.CREATE_LOBBY:
                result = self._execute_create_lobby(cmd, ctx)
            elif cmd.type in ASSIGNMENT_COMMANDS:
                result = self._apply_assignment(cmd)
            else:
                result = self.backend.execute(cmd, ctx)
        except Exception as exc:
            self.log(f"agent: {cmd.type.value} crashed: {exc!r}")
            self.backend.safe_stop(f"{cmd.type.value} crashed")
            result = CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, repr(exc))
        if result.command_id != cmd.command_id:
            result = replace(result, command_id=cmd.command_id)
        if result.succeeded and view.is_set() and not cancelled_before and not leader_search:
            detail = "effect not confirmed after cancel"
            if result.detail:
                detail = f"{detail}: {result.detail}"
            result = replace(result, status=ResultStatus.UNCONFIRMED, reason=Reason.EFFECT_UNCONFIRMED.value,
                             detail=detail)
        if cmd.type is CommandType.VERIFY_ASSIGNMENT and result.status is not ResultStatus.COMPLETED:
            self._invalidate_local_identity(cmd)
        self.journal.finish(result)

    def _identity_evidence(self, found, params: dict) -> dict[str, Any]:
        identity = found.identity
        kind = str(getattr(identity, "value", "") or "")
        observed = str(getattr(found, "steam_id64", "") or "")
        expected = str(params.get("steam_id64") or "")
        if kind == Identity.MISMATCH.value:
            status, source, fresh = "mismatch", "conflict", True
        elif kind in (Identity.GSI.value, Identity.STEAM_LOCAL.value) and observed and observed == expected:
            status, source, fresh = "verified", kind, True
        else:
            status, source, fresh = "unconfirmed", "unconfirmed", False
        return {
            "identity_status": kind,
            "status": status,
            "observed_steam_id64": observed,
            "source": source,
            "fresh": fresh,
            "verification_id": str(params.get("verification_id") or ""),
            "boot_id": self.boot_id,
            "process_generation": self.process_generation,
        }

    def _launch_desk(self):
        from modules.fleet_agent.account_launch import LaunchDesk
        from modules.fleet_agent.launch_trace import LaunchJournal, launch_log_path
        desk = getattr(self, "_launches", None)
        if not isinstance(desk, LaunchDesk):
            desk = LaunchDesk(
                agent_id=self.agent_id,
                journal=LaunchJournal(launch_log_path(
                    self.agent_id, getattr(self, "launch_log_root", None),
                )),
            )
            self._launches = desk
        return desk

    def _launch_desk_unsent(self) -> dict | None:
        desk = getattr(self, "_launches", None)
        unsent = getattr(desk, "unsent", None)
        return unsent() if callable(unsent) else None

    def _run_saved_account(self, login: str, _operation_id: str) -> dict:
        from modules.fleet_agent.account_launch import run_saved_account
        config = getattr(self.backend, "config", None)
        login_timeout = 120
        window_timeout = 90
        if config is not None:
            login_timeout = max(30, int(getattr(config, "steam_login_timeout_sec", 120) or 120))
            window_timeout = max(15, int(getattr(config, "cs2_window_wait_timeout_sec", 90) or 90))
        result = run_saved_account(
            login,
            view=lambda: self._steam_view(login),
            start_steam=self._start_steam_client,
            sign_in=self._sign_in_saved,
            start_cs2=self._start_cs2_client,
            menu=self._cs2_menu_state,
            pause=time.sleep,
            attempts=max(1, int(login_timeout / 0.2)),
            game_attempts=max(1, int(window_timeout / 0.2)),
            client_size=self._cs2_client_size,
        )
        return self._bind_launched_steam(login, result)

    def _bind_launched_steam(self, login: str, result: dict) -> dict:
        """Confirm the signed-in SteamID64 after a launch. A rejected reading is not stored."""
        from modules.fleet_agent.launch_trace import active_trace
        trace = active_trace()
        if result.get("status") not in {"ready", "already", "steam"}:
            return result
        catalog = getattr(self, "catalog", None)
        if catalog is None:
            return result
        if trace is not None:
            trace.event("BIND_STARTED")
        try:
            problem = self._confirm_launched_steam(str(result.get("login") or login))
        except Exception as exc:
            if trace is not None:
                trace.event("LAUNCH_FAILED", error_code="BIND_FAILED", exc_type=type(exc).__name__)
            problem = "SteamID64 не подтверждён. Не удалось сохранить привязку."
            code = "BIND_FAILED"
        else:
            code = ""
        if not problem:
            if trace is not None:
                trace.event("BIND_COMPLETED")
            return result
        if trace is not None and code != "BIND_FAILED":
            trace.event("LAUNCH_FAILED", error_code="BIND_UNCONFIRMED")
            code = "BIND_UNCONFIRMED"
        updated = dict(result)
        previous = str(updated.get("error") or "")
        if updated.get("status") in {"ready", "already"}:
            updated["status"] = "steam"
            updated["error"] = problem
        else:
            updated["error"] = problem if not previous else f"{problem} {previous}"
        if code:
            updated["error_code"] = code
        return updated

    def _confirm_launched_steam(self, login: str) -> str:
        from modules.fleet_agent.identity import Identity, IdentityProbe
        from modules.fleet_agent.steam_id_bind import confirm_launched_steam
        reader = getattr(self, "launch_identity", None) or IdentityProbe()
        remembered = reader.remembered_accounts()
        active = reader.probe()
        active_steam = active.steam_id64 if active.identity is Identity.STEAM_LOCAL else ""
        gsi_steam, gsi_fresh = self._gsi_steam()
        return confirm_launched_steam(
            self.catalog, login, remembered, active_steam=active_steam,
            gsi_steam=gsi_steam, gsi_fresh=gsi_fresh,
        )

    def _gsi_steam(self) -> tuple[str, bool]:
        gsi = getattr(getattr(self, "backend", None), "gsi", None)
        if gsi is None or not hasattr(gsi, "view"):
            return "", False
        try:
            view = gsi.view()
        except Exception:
            return "", False
        if view is None:
            return "", False
        return str(getattr(view, "steam_id64", "") or ""), bool(getattr(view, "fresh", False))

    def _lobby_desk(self):
        from modules.fleet_agent.lobby_create import LobbyDesk
        desk = getattr(self, "_lobbies", None)
        if not isinstance(desk, LobbyDesk):
            desk = LobbyDesk()
            self._lobbies = desk
        return desk

    def _lobby_desk_unsent(self) -> dict | None:
        desk = getattr(self, "_lobbies", None)
        unsent = getattr(desk, "unsent", None)
        return unsent() if callable(unsent) else None

    def _invite_desk(self):
        from modules.fleet_agent.lobby_invite import InviteDesk
        desk = getattr(self, "_invites", None)
        if not isinstance(desk, InviteDesk):
            desk = InviteDesk()
            self._invites = desk
        return desk

    def _invite_desk_unsent(self) -> dict | None:
        desk = getattr(self, "_invites", None)
        unsent = getattr(desk, "unsent", None)
        return unsent() if callable(unsent) else None

    def _invite_session_open(self) -> bool:
        """True when a new manual invite may start. A latched stop is left latched."""
        return bool(
            not self.offline
            and not self.session_stopped
            and not self.cancel.is_set()
            and not self._stop.is_set()
            and not self._fail_closed
        )

    def _invite_binding_cancelled(
        self, operation_id: str, generation: int, run_id: str, *, stopped_epoch: int | None = None
    ) -> bool:
        """Cancel on a lost connection, a new stop, or a session change."""
        del operation_id
        if self.offline or self._stop.is_set() or self._fail_closed:
            return True
        if stopped_epoch is None:
            if self.session_stopped or self.cancel.is_set():
                return True
        elif self.epoch != stopped_epoch:
            return True
        return self.run_id != run_id or self._session_generation != generation

    def _log_invite_cancel(self, operation_id: str, *, generation: int | None = None, run_id: str | None = None) -> None:
        """Flags only. No tokens, account ids, friend codes, or run ids."""
        safe = "".join(char for char in str(operation_id) if char.isalnum() or char in "-_")[:80] or "-"
        with self._lock:
            logged = getattr(self, "_invite_cancel_logged", None)
            if not isinstance(logged, set):
                logged = set()
                self._invite_cancel_logged = logged
            if safe in logged:
                return
            logged.add(safe)
        session_changed = 0
        if generation is not None and run_id is not None:
            if self._session_generation != generation or self.run_id != run_id:
                session_changed = 1
        self.log(
            "agent: invite cancelled "
            f"offline={int(bool(self.offline))} "
            f"cancel_set={int(self.cancel.is_set())} "
            f"session_stopped={int(bool(self.session_stopped))} "
            f"run_id_present={int(bool(self.run_id))} "
            f"session_changed={session_changed} "
            f"operation_id={safe}"
        )

    def _invite_cancelled(
        self, operation_id: str, generation: int | None = None, run_id: str | None = None,
        *, stopped_epoch: int | None = None,
    ):
        """Cancel probe for the click sequence. Bound to the session that started it."""
        binding = getattr(self, "_invite_binding", None)
        if generation is None or run_id is None:
            if binding and binding[0] == operation_id:
                generation, run_id = binding[1], binding[2]
            else:
                generation, run_id = self._session_generation, self.run_id

        def cancelled() -> bool:
            if not self._invite_binding_cancelled(operation_id, generation, run_id, stopped_epoch=stopped_epoch):
                return False
            self._log_invite_cancel(operation_id, generation=generation, run_id=run_id)
            return True

        return cancelled

    def _invite_stopped_result(self) -> dict:
        return {
            "invite_step": "FAILED",
            "invite_error": "Отправка приглашения остановлена.",
            "invite_clicked": False,
        }

    def _consider_accept(self, permit: dict, obs) -> None:
        """Check the armed invite. The default mode records the button and does not press it."""
        from modules.fleet_agent.invite_accept import AcceptDesk, AcceptPermit, current_mode

        operation_id = str(permit.get("operation_id") or "")
        try:
            opened = float(permit.get("opened_at"))
            expires = float(permit.get("expires_at"))
        except (TypeError, ValueError):
            return
        mode = current_mode()
        armed = AcceptPermit(operation_id, str(permit.get("follower_steam_id64") or ""), opened, expires)
        if not self._invite_session_open():
            self._accept_unsent = {
                "operation_id": operation_id, "step": "ACCEPT_CANCELLED",
                "reason": "session_stopped", "point": [], "mode": mode,
            }
            self._write_accept_journal(self._accept_unsent, attempt=0, elapsed=0.0)
            return
        party = obs.lobby_party.step if obs is not None and obs.lobby_party else ""
        local = str(getattr(self.backend, "expected", "") or "")
        seen = str(getattr(obs, "steam_id64", "") or "")
        if local and seen and local != seen:
            local = ""
        elif not local:
            local = seen
        desk = getattr(self, "_accept_desk", None)
        if not isinstance(desk, AcceptDesk):
            desk = AcceptDesk()
            self._accept_desk = desk

        from modules.fleet_agent.invite_accept import follow_accept_panel

        desk._attempts[operation_id] = desk._attempts.get(operation_id, 0) + 1
        decision = follow_accept_panel(
            armed, grab=self._accept_grab, move=self._accept_move_pointer,
            read_cursor=self._accept_read_cursor, click_here=self._accept_press,
            sleep=self._accept_pause, clock=lambda: self.wall() + float(self.clock_offset or 0.0),
            mode=mode, local_steam_id64=local, party_step=party, window_reason="",
            clicked=operation_id in desk._clicked, seen_card=operation_id in desk._seen,
            window_probe=self._accept_window_reason,
        )
        if decision.get("card_visible"):
            desk._seen.add(operation_id)
        if decision.get("consumed"):
            desk._clicked.add(operation_id)
        decision["attempt"] = desk._attempts[operation_id]
        decision["elapsed_seconds"] = round(max(0.0, self.wall() + float(self.clock_offset or 0.0) - opened), 3)
        report = {
            "operation_id": str(decision.get("operation_id") or operation_id),
            "step": str(decision.get("step") or ""),
            "reason": str(decision.get("reason") or ""),
            "point": list(decision.get("point") or []),
            "mode": mode,
            "layout_before_hover": str(decision.get("layout_before_hover") or ""),
            "point_before_hover": list(decision.get("point_before_hover") or []),
            "layout_after_hover": str(decision.get("layout_after_hover") or ""),
            "point_after_hover": list(decision.get("point_after_hover") or []),
            "cursor_position": list(decision.get("cursor_position") or []),
            "click_sent": decision.get("click_sent") is True,
            "lobby_confirmed": False,
        }
        self._write_accept_journal(
            report, attempt=int(decision.get("attempt") or 0),
            elapsed=float(decision.get("elapsed_seconds") or 0.0),
        )
        if decision.get("terminal") is False:
            return
        self._accept_unsent = report

    def _accept_grab(self):
        grab = getattr(self.backend, "_grab", None)
        if not callable(grab):
            return None
        try:
            return grab()
        except Exception:
            return None

    def _accept_window_reason(self) -> str:
        probe = getattr(self, "_accept_window_probe", None)
        if callable(probe):
            return str(probe() or "")
        try:
            import win32gui

            from modules.fleet_agent.invite_capture import current_cs2_window_reason
            from modules.ui_nav.window import client_size, find_cs2_hwnd
            hwnd = find_cs2_hwnd()
            if int(win32gui.GetForegroundWindow()) != int(hwnd):
                return "focus_lost"
            if client_size(hwnd) != (1280, 720):
                return "bad_client_size"
            return current_cs2_window_reason() or ""
        except Exception:
            return "window_unavailable"

    def _accept_move_pointer(self, point) -> None:
        hook = getattr(self, "_accept_move", None)
        if callable(hook):
            hook(point)
            return
        from modules.ui_nav.actions import hover_client
        from modules.ui_nav.coords import Point
        from modules.ui_nav.window import find_cs2_hwnd
        hover_client(find_cs2_hwnd(), Point(int(point[0]), int(point[1])))

    def _accept_read_cursor(self):
        hook = getattr(self, "_accept_cursor", None)
        if callable(hook):
            return hook()
        from modules.fleet_agent.lobby_invite import read_client_cursor
        from modules.ui_nav.window import find_cs2_hwnd
        return read_client_cursor(find_cs2_hwnd())

    def _accept_press(self) -> None:
        hook = getattr(self, "_accept_click", None)
        if callable(hook):
            hook()
            return
        from modules.ui_nav.actions import click_at_cursor
        from modules.ui_nav.window import find_cs2_hwnd
        click_at_cursor(find_cs2_hwnd())

    def _accept_pause(self, seconds: float) -> None:
        hook = getattr(self, "_accept_sleep", None)
        if callable(hook):
            hook(seconds)
            return
        import time
        time.sleep(max(0.0, float(seconds)))

    def _write_accept_journal(self, report: dict, *, attempt: int, elapsed: float) -> None:
        from pathlib import Path

        from modules.fleet_agent.invite_accept import accept_log_path, append_accept_journal

        override = getattr(self, "_accept_journal", None)
        if override:
            path = Path(override)
        else:
            shots = getattr(self.backend, "shots", None)
            if shots is not None:
                path = Path(shots) / "invite_accept.jsonl"
            elif getattr(self, "agent_id", ""):
                path = accept_log_path(self.agent_id)
            else:
                return
        try:
            append_accept_journal(path, {
                **report,
                "agent_id": getattr(self, "agent_id", ""),
                "attempt": attempt,
                "elapsed_seconds": elapsed,
            })
        except Exception:
            return

    def _start_invite(self, invite: dict, *, allow_stopped: bool = False) -> None:
        """Start one invite after the heartbeat state is already applied."""
        operation_id = str(invite.get("operation_id") or "").strip()
        if not operation_id:
            return
        with self._lock:
            generation, run_id = self._session_generation, self.run_id
            stopped_epoch = self.epoch if allow_stopped and self.session_stopped else None

        cancelled = self._invite_cancelled(operation_id, generation, run_id, stopped_epoch=stopped_epoch)
        if cancelled():
            self._invite_desk().accept(invite, lambda _bundle: self._invite_stopped_result())
            return
        runner = getattr(self, "_invite_runner", None)

        def guarded(bundle: dict) -> dict:
            self._invite_binding = (operation_id, generation, run_id)
            if cancelled():
                return self._invite_stopped_result()
            result = runner(bundle) if runner else self._send_saved_invite(bundle, cancelled=cancelled)
            return self._invite_stopped_result() if cancelled() else result

        self._invite_desk().accept(invite, guarded)

    def _send_saved_invite(self, bundle: dict, *, cancelled=None) -> dict:
        """Coordinate invite for an already open CS2. Does not start Steam or CS2."""
        from modules.fleet_agent.identity import Identity, IdentityProbe
        from modules.fleet_agent.lobby_invite import (
            FAILED,
            leader_account_confirmed,
            read_client_cursor,
            send_lobby_invite,
        )
        from modules.fleet_agent.processes import probe_cs2_process
        from modules.fleet_agent.sidebar_open import (
            SidebarJournal,
            save_sidebar_frame,
            send_left_button,
            sidebar_log_path,
            sidebar_open_only_enabled,
        )
        from modules.ui_nav.actions import click_client, focus_window, move_client, paste_text, select_all
        from modules.ui_nav.capture import capture_client_with_black_retry
        from modules.ui_nav.coords import Point
        from modules.ui_nav.window import client_size, find_cs2_hwnd

        leader = str(bundle.get("leader_login") or "")
        steam = str(bundle.get("leader_steam_id64") or "")
        reader = getattr(self, "launch_identity", None) or IdentityProbe()
        gsi_steam, gsi_fresh = self._gsi_steam()
        try:
            active = reader.probe(gsi_steam_id64=gsi_steam, gsi_fresh=gsi_fresh)
        except Exception:
            active = None
        identity = getattr(getattr(active, "identity", None), "value", "")
        if identity == Identity.GSI.value or (gsi_fresh and gsi_steam):
            identity = identity or Identity.GSI.value
        problem = leader_account_confirmed(
            login=leader,
            expected_steam=steam,
            active_identity=identity,
            active_steam=str(getattr(active, "steam_id64", "") or ""),
            account_name=str(getattr(active, "account_name", "") or ""),
            gsi_steam=gsi_steam,
            gsi_fresh=gsi_fresh,
        )
        if problem:
            return {"invite_step": FAILED, "invite_error": problem, "invite_clicked": False}

        def focused(handle: int) -> bool:
            import win32gui
            try:
                return int(win32gui.GetForegroundWindow()) == int(handle)
            except Exception:
                return False

        journal = SidebarJournal(sidebar_log_path(
            getattr(self, "agent_id", ""),
            getattr(self, "sidebar_log_root", None),
        ))

        def click(handle: int, x: int, y: int) -> None:
            click_client(handle, Point(int(x), int(y)))

        def move(handle: int, x: int, y: int) -> None:
            move_client(handle, Point(int(x), int(y)))

        return send_lobby_invite(
            friend_code=str(bundle.get("friend_code") or ""),
            follower_steam_id64=str(bundle.get("follower_steam_id64") or ""),
            leader_ok=True,
            process_alive=lambda: probe_cs2_process().running is not False,
            find_hwnd=find_cs2_hwnd,
            client_size=client_size,
            activate=focus_window,
            focused=focused,
            capture=lambda handle: capture_client_with_black_retry(handle),
            click=click,
            move=move,
            mouse_down=lambda: send_left_button("down"),
            mouse_up=lambda: send_left_button("up"),
            trace=journal.event,
            save_frame=lambda image: save_sidebar_frame(image, journal.path.parent),
            sidebar_only=sidebar_open_only_enabled(),
            select_all=select_all,
            paste=paste_text,
            prepare=self._prepare_lobby_coords,
            cancelled=cancelled or self._invite_cancelled(str(bundle.get("operation_id") or "")),
            read_cursor=read_client_cursor,
            cursor_log=sidebar_log_path(
                getattr(self, "agent_id", ""), getattr(self, "sidebar_log_root", None),
            ).parent / "invite_click.jsonl",
        )

    def _prepare_saved_lobby(self, login: str, _operation_id: str) -> dict:
        lobby = self._prepare_lobby_coords()
        return {
            "login": login,
            "lobby_step": str(lobby.get("step") or ""),
            "lobby_error": str(lobby.get("error") or ""),
        }

    def _prepare_lobby_coords(self, cancelled=None) -> dict:
        """Coordinate lobby prep for an already open CS2. Does not start Steam or CS2."""
        from modules.fleet_agent.lobby_coords import prepare_lobby_at_coords
        from modules.fleet_agent.lobby_create import save_lobby_create_frame
        from modules.fleet_agent.processes import probe_cs2_process
        from modules.ui_nav.actions import click_client, focus_window, move_client, press_escape
        from modules.ui_nav.capture import capture_client_with_black_retry
        from modules.ui_nav.coords import Point
        from modules.ui_nav.menu_labels import (
            classify_cs2_boot_frame, play_page, start_button_available,
        )
        from modules.ui_nav.window import client_size, find_cs2_hwnd

        def focused(handle: int) -> bool:
            import win32gui
            try:
                return int(win32gui.GetForegroundWindow()) == int(handle)
            except Exception:
                return False

        def click(handle: int, x: int, y: int) -> None:
            click_client(handle, Point(int(x), int(y)))

        def move(handle: int, x: int, y: int) -> None:
            move_client(handle, Point(int(x), int(y)))

        return prepare_lobby_at_coords(
            process_alive=lambda: probe_cs2_process().running is not False,
            find_hwnd=find_cs2_hwnd,
            client_size=client_size,
            activate=focus_window,
            focused=focused,
            capture=lambda handle: capture_client_with_black_retry(handle),
            click=click,
            press_escape=press_escape,
            move=move,
            boot=classify_cs2_boot_frame,
            play_open=play_page,
            go_visible=start_button_available,
            save_frame=save_lobby_create_frame,
            cancelled=cancelled,
        )

    def _create_lobby_now(self, cancelled=None) -> dict:
        """Open Play and confirm a party panel. Does not start Steam or CS2."""
        from modules.fleet_agent.lobby_create import prepare_open_cs2_lobby, save_lobby_create_frame
        from modules.fleet_agent.processes import probe_cs2_process
        from modules.ui_nav.actions import click_client
        from modules.ui_nav.capture import capture_client_with_black_retry
        from modules.ui_nav.coords import Point
        from modules.ui_nav.cs2_modal_dismiss import _cs2_is_foreground
        from modules.ui_nav.window import find_cs2_hwnd

        def click(handle: int, x: int, y: int) -> None:
            click_client(handle, Point(int(x), int(y)))

        return prepare_open_cs2_lobby(
            timeout_sec=45.0,
            process_alive=lambda: probe_cs2_process().running is not False,
            find_hwnd=find_cs2_hwnd,
            capture=lambda handle: capture_client_with_black_retry(handle),
            focused=_cs2_is_foreground,
            click=click,
            save_frame=save_lobby_create_frame,
            cancelled=cancelled,
        )

    def _execute_create_lobby(self, cmd: Command, ctx: ExecContext) -> CommandResult:
        lobby = self._create_lobby_now(cancelled=ctx.cancel.is_set)
        detail = str(lobby.get("step") or "")
        error = str(lobby.get("error") or "")
        if lobby.get("ready") is True:
            return CommandResult(cmd.command_id, ResultStatus.COMPLETED, "", detail)
        if str(lobby.get("step") or "") in {"TIMEOUT", "PLAY_PAGE_READY"}:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_TIMEOUT.value, error)
        if str(lobby.get("step") or "") == "UNKNOWN":
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.UNKNOWN_SCREEN.value, error)
        return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, error or detail)

    def _sign_in_saved(self, login: str) -> dict:
        from modules.fleet_agent.account_launch import gui_sign_in
        from modules.launcher.steam_gui_login import login_steam_gui
        return gui_sign_in(login, getattr(self.backend, "config", None), login_steam_gui)

    def _cs2_client_size(self) -> tuple[int, int] | None:
        """Client rect of the CS2 window. The outer frame is not the game resolution."""
        from modules.ui_nav.window import client_size, find_cs2_hwnd
        try:
            hwnd = int(find_cs2_hwnd())
        except Exception:
            return None
        if hwnd <= 0:
            return None
        try:
            width, height = client_size(hwnd)
        except Exception:
            return None
        return int(width), int(height)

    def _start_cs2_client(self) -> None:
        config = getattr(self.backend, "config", None)
        if config is None:
            raise RuntimeError("steam config is missing")
        from modules.launcher.cs2 import launch_cs2_attached
        from modules.ui_nav.cs2_modal_dismiss import log_cs2_boot
        launch_cs2_attached(config)
        log_cs2_boot("CS2_LAUNCH_SENT")

    def _cs2_menu_state(self) -> str:
        """Main menu only. A visible process or a covered window is not readiness."""
        config = getattr(self.backend, "config", None)
        if config is None:
            return "unknown"
        from modules.fleet_agent.invite_capture import current_cs2_window_reason
        from modules.fleet_agent.processes import probe_cs2_process
        from modules.ui_nav.capture import capture_client_with_black_retry
        from modules.ui_nav.cs2_modal_dismiss import log_cs2_boot, wait_cs2_after_launch
        from modules.ui_nav.menu_labels import classify_cs2_boot_frame
        from modules.ui_nav.window import find_cs2_hwnd, wait_for_cs2_hwnd
        reason = current_cs2_window_reason()
        if reason == "window_occluded":
            return "occluded"
        timeout = float(max(15, int(getattr(config, "cs2_main_menu_wait_timeout_sec", 60) or 60)))
        try:
            probe = probe_cs2_process()
            if probe.running is True:
                log_cs2_boot("CS2_PROCESS_FOUND")
            elif probe.running is False:
                log_cs2_boot("CS2_PROCESS_EXITED")
                return "exited"
            if reason == "window_missing":
                hwnd = wait_for_cs2_hwnd(timeout_sec=timeout)
            else:
                hwnd = find_cs2_hwnd()
            return wait_cs2_after_launch(
                hwnd,
                timeout_sec=timeout,
                capture=lambda handle: capture_client_with_black_retry(handle),
                classify=classify_cs2_boot_frame,
                process_alive=lambda: probe_cs2_process().running is not False,
            )
        except Exception:
            return "unknown"

    def _steam_view(self, login: str):
        from modules.fleet_agent.account_launch import (
            SteamView, classify_auth_window, interactive_session, read_auto_login_user,
            read_remembered_login,
        )
        from modules.fleet_agent.identity import Identity, IdentityProbe
        from modules.fleet_agent.processes import probe_cs2_process, probe_image
        from modules.vault.store import vault_login_names
        try:
            row = self.catalog.by_login(login) if self.catalog is not None else None
            names, code = vault_login_names()
            steam = probe_image("steam.exe")
            cs2_probe = probe_cs2_process().running
            if cs2_probe is True:
                cs2 = True
            elif cs2_probe is None:
                cs2 = None
            else:
                legacy = probe_image("csgo.exe")
                cs2 = True if legacy is True else None if legacy is None else False
            found = IdentityProbe().probe()
            fresh = found.identity in {Identity.STEAM_LOCAL, Identity.GSI}
            remembered_known, remembered_login, password_saved = read_remembered_login()
            from modules.ui_nav.steam_window import logged_in_main_visible, login_window_open
            auth_window = classify_auth_window(
                login, login_open=login_window_open, main_visible=logged_in_main_visible,
            )
            return SteamView(
                steam, cs2, identity=str(found.identity), steam_id64=found.steam_id64,
                account_name=found.account_name, age=0.0 if fresh else None,
                session_interactive=interactive_session(), vault_code=code,
                vault_has_login=login.lower() in {item.lower() for item in names},
                catalog_found=row is not None, catalog_steam_id64=str(row["steam_id64"] or "") if row is not None else "",
                remembered_known=remembered_known, remembered_login=remembered_login,
                auto_login=read_auto_login_user(), password_saved=password_saved,
                auth_window=auth_window,
            )
        except Exception:
            return SteamView(None, None)

    def _start_steam_client(self) -> None:
        config = getattr(self.backend, "config", None)
        if config is None:
            raise RuntimeError("steam config is missing")
        from modules.launcher.steam import build_steam_command, launch_steam
        command = build_steam_command(config)
        if any(str(arg).lower() == "-login" for arg in command):
            raise RuntimeError("steam command was refused")
        launch_steam(config)

    def _measure_identity(self) -> SteamIdentity:
        """Measure the account signed in on this PC. The request body is not a measurement.

        An empty expected id does not skip the probe. A set expected id remains a
        mismatch check inside that probe, and a cached observation is not consulted.
        """
        from modules.fleet_agent.identity import SteamIdentity
        probe = getattr(self, "identity_probe", None)
        if probe is None and hasattr(self.backend, "measure_identity"):
            probe = self.backend.measure_identity
        elif probe is None and hasattr(self.backend, "verify_active_identity"):
            probe = self.backend.verify_active_identity
        if probe is None:
            return SteamIdentity(Identity.UNCONFIRMED, detail="no identity probe")
        found = probe()
        if getattr(found, "identity", None) is None:
            return SteamIdentity(Identity.UNCONFIRMED, detail="probe returned no status")
        return found

    def _invalidate_local_identity(self, cmd: Command) -> None:
        if self.catalog is None:
            return
        local = str(cmd.params.get("local_account_id") or "")
        if not local:
            return
        try:
            self.catalog.note_identity(local, "", source="unconfirmed", identity_status="unconfirmed", now=self.wall())
        except (CatalogError, KeyError, TypeError, ValueError):
            return

    def _apply_catalog_command(self, cmd: Command) -> CommandResult:
        """Store a measured SteamID64 in this computer's catalog. No gameplay."""
        from core.wingman_fleet.account_bind import perform_catalog_command
        from core.wingman_fleet.accounts import CatalogError
        if self.catalog is None:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, "no_catalog", "local catalog is not configured")
        try:
            status = perform_catalog_command(self.catalog, self._measure_identity(), cmd.type.value, cmd.params)
        except (CatalogError, KeyError, TypeError, ValueError) as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, "catalog_rejected", str(exc))
        return CommandResult(cmd.command_id, ResultStatus.COMPLETED, evidence={"status": status})

    def _apply_assignment(self, cmd: Command) -> CommandResult:
        """Local catalog only. This never starts Steam, CS2, or a gameplay lease."""
        if self.catalog is None:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, "no_catalog", "local catalog is not configured")
        params = cmd.params
        try:
            if cmd.type is CommandType.PREPARE_ASSIGNMENT:
                status = self.catalog.prepare(
                    preparation_id=str(params["preparation_id"]),
                    local_account_id=str(params["local_account_id"]),
                    steam_id64=str(params["steam_id64"]),
                    catalog_revision=int(params["catalog_revision"]),
                    generation=int(params["generation"]),
                    coordinator_generation=int(params.get("coordinator_generation") or params["generation"]),
                )
            elif cmd.type is CommandType.COMMIT_ASSIGNMENT:
                if self._identity_locked():
                    return CommandResult(
                        cmd.command_id, ResultStatus.FAILED, "assignment_rejected",
                        "identity cannot change during an active session",
                    )
                status = self.catalog.commit(
                    preparation_id=str(params["preparation_id"]),
                    generation=int(params["generation"]),
                    run_id=str(params["run_id"]),
                )
                steam = str(params.get("steam_id64") or "")
                if steam:
                    try:
                        self._install_expected(steam, int(params["generation"]))
                    except RuntimeError as exc:
                        return CommandResult(
                            cmd.command_id, ResultStatus.FAILED, "assignment_rejected", str(exc),
                        )
            elif cmd.type is CommandType.RELEASE_ASSIGNMENT:
                status = self.catalog.release(str(params["preparation_id"]))
            elif cmd.type is CommandType.RECONCILE_ASSIGNMENT:
                self.catalog.mark_reconcile(str(params["preparation_id"]))
                status = "reconcile_required"
            elif cmd.type is CommandType.VERIFY_ASSIGNMENT:
                found = self._measure_identity()
                evidence = self._identity_evidence(found, params)
                self.catalog.note_identity(
                    str(params["local_account_id"]), evidence["observed_steam_id64"],
                    source=evidence["source"], identity_status=evidence["identity_status"], now=self.wall(),
                )
                return CommandResult(cmd.command_id, ResultStatus.COMPLETED, evidence=evidence)
            else:
                return CommandResult(cmd.command_id, ResultStatus.FAILED, "bad_command", cmd.type.value)
        except (CatalogError, KeyError, TypeError, ValueError) as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, "assignment_rejected", str(exc))
        return CommandResult(cmd.command_id, ResultStatus.COMPLETED, evidence={"status": status})

    def drain(self) -> None:
        with self._lock:
            if self._draining:
                return
            self._draining = True
        try:
            while not self._stop.is_set():
                with self._lock:
                    if not self.queue:
                        return
                    cmd, cmd_epoch = self.queue.popleft()
                    leader_search = self._search_bound(cmd)
                    operation = str(cmd.params.get("operation_id") or "")
                    if cmd_epoch != self.epoch or self._stop.is_set():
                        stale = True
                    elif self._is_search_cancel(cmd):
                        stale = False
                    elif leader_search:
                        stale = operation in self._cancelled_leader_searches
                    else:
                        stale = self.cancel.is_set() or self.session_stopped
                    if stale:
                        self.current = None
                    else:
                        self.current = cmd
                if stale:
                    detail = "отменено до клика" if leader_search and operation in self._cancelled_leader_searches else "cancelled"
                    self._fail(cmd, Reason.OPERATOR_STOP.value, detail)
                    continue
                try:
                    self._run(cmd, cmd_epoch)
                finally:
                    with self._lock:
                        if self.current is cmd:
                            self.current = None
        finally:
            with self._lock:
                self._draining = False

    # ----- threads -------------------------------------------------------------------
    def _executor(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(0.2)
            self._wake.clear()
            self.drain()

    def _watchdog(self) -> None:
        while not self._stop.wait(0.1):
            self.enforce_lease()

    def run_forever(self, heartbeat_sec: float = HEARTBEAT_SEC) -> None:
        start_watch = getattr(self.backend, "start_invite_watch", None)
        if start_watch is not None:
            try:
                start_watch()
            except Exception as exc:
                self.log(f"agent: invite watch did not start: {exc!r}")
        threads = [threading.Thread(target=self._executor, daemon=True, name="fleet-exec"),
                   threading.Thread(target=self._watchdog, daemon=True, name="fleet-lease")]
        for t in threads:
            t.start()
        try:
            while not self._stop.is_set():
                started = self.clock()
                try:
                    self.tick()
                except Exception as exc:
                    self.log(f"agent: heartbeat crashed: {exc!r}")
                self._stop.wait(max(0.05, heartbeat_sec - (self.clock() - started)))
        finally:
            self.shutdown()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def shutdown(self) -> None:
        with self._lock:
            if self._shut_down:
                return
            self._shut_down = True
        self._stop.set()
        self._wake.set()
        stop_watch = getattr(self.backend, "stop_invite_watch", None)
        if stop_watch is not None:
            try:
                stop_watch()
            except Exception as exc:
                self.log(f"agent: invite watch did not stop: {exc!r}")
        self._invalidate_queue(Reason.OPERATOR_STOP.value, "agent shutting down", latch=True)
        self._set_lease(None, self.clock())
        try:
            self.backend.safe_stop("agent shutdown")
        except Exception as exc:
            self.log(f"agent: safe_stop during shutdown failed: {exc!r}")

    def snapshot(self) -> dict[str, Any]:
        return {"agent_id": self.agent_id, "run_id": self.run_id, "offline": self.offline,
                "last_error": self.last_error, "lease": self.lease_attempt,
                "current": self.current.command_id if self.current else "", "queued": len(self.queue),
                "clock_offset": round(self.clock_offset, 3)}
