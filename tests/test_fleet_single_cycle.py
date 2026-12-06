"""One-cycle control against four in-process agent stand-ins. No OS/network I/O."""
from __future__ import annotations

import json
import queue
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.models import (
    Command, CommandResult, CommandType, GsiView, Identity, MatchFingerprint, ResultStatus, RunPlan, Screen, to_dict,
)
from core.wingman_fleet.run_fsm import RunState
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.backend import ExecContext
from modules.fleet_agent.live import WindowsBackend
from panel.rip.source import post_cycle
from tests.test_fleet_lobby_snapshot import observation

TOKEN = "one-cycle-test-" + "x" * 32
AGENTS = ("pc1", "pc2", "pc3", "pc4")


class FourAgents:
    def __init__(self, path):
        self.now = 100.0
        self.store = FleetStore(path / "cycle.db")
        AssignmentBook(self.store)  # schema only; the auth path remains unchanged
        self.coord = Coordinator(self.store, token=TOKEN, clock=lambda: self.now)
        self.party = {a: 2 for a in AGENTS}
        self.screens = {a: Screen.PLAY_MENU for a in AGENTS}
        self.seq = {a: 0 for a in AGENTS}
        self.sid = {a: f"7656119800000000{i}" for i, a in enumerate(AGENTS, 1)}
        self.names = {a: f"Player{i}" for i, a in enumerate(AGENTS, 1)}
        self.offline = set()
        self.results = {a: [] for a in AGENTS}
        self.commands = []
        self.executed = set()
        self.fingerprints = {}
        self.workers = {a: False for a in AGENTS}
        self.worker_exit = {a: "" for a in AGENTS}
        self.ended = set()
        self.fail_config = False
        for a in AGENTS:
            self.store.db.execute(
                "INSERT INTO catalog_cache(agent_id,local_account_id,steam_id64,display_name,enabled,"
                "binding_status,availability_status,catalog_revision,received_at,login) VALUES(?,?,?,?,1,"
                "'verified','ready',1,?,?)", (a, a, self.sid[a], self.names[a], self.now, "login_" + a))
        self.beat_all()

    def obs(self, a):
        count = self.party[a]
        self.seq[a] += 1
        return observation(a, party=count == 2, visual="PARTY_TWO_VISIBLE" if count == 2 else
                           "PARTY_ONE_VISIBLE" if count == 1 else "UNKNOWN",
                           sequence=self.seq[a], steam_id64=self.sid[a], identity=(Identity.STEAM_LOCAL.value
                           if self.sid[a] else Identity.UNCONFIRMED.value),
                           screen=self.screens[a].value, steam_running=True,
                           gsi=to_dict(GsiView(0.1, self.sid[a], "scrimcomp2v2", "de_inferno",
                               "gameover" if a in self.ended else "live")),
                           worker_running=self.workers[a], worker_exit=self.worker_exit[a],
                           fingerprint=to_dict(self.fingerprints[a]) if a in self.fingerprints else None)

    def beat(self, a, **payload):
        if a in self.offline:
            return {}
        code, body = self.coord.handle_heartbeat({"token": TOKEN, "boot_id": a,
            "cycle_protocol": 3, "observation": to_dict(self.obs(a)), "results": [to_dict(r) for r in self.results[a]], **payload})
        assert code == 200
        if body["gameplay"]:
            assert self.coord.run.state is RunState.IN_MATCH and self.coord.run.ctx.verdict == "same_match_confirmed"
        self.results[a] = []
        for raw in body["commands"]:
            c = Command.from_dict(raw)
            if c.command_id in self.executed:
                continue
            self.executed.add(c.command_id)
            self.commands.append(c)
            if c.type is CommandType.CONFIGURE_LOBBY:
                status = ResultStatus.FAILED if self.fail_config else ResultStatus.COMPLETED
            elif c.type is CommandType.START_SEARCH:
                for member in (("pc1", "pc2") if a == "pc2" else ("pc3", "pc4")):
                    self.screens[member] = Screen.SEARCHING
                status = ResultStatus.UNCONFIRMED
            elif c.type is CommandType.ACCEPT_MATCH:
                self.screens[a] = Screen.IN_MATCH
                status = ResultStatus.UNCONFIRMED
            elif c.type is CommandType.SAFE_STOP:
                self.workers[a] = False
                if self.screens[a] is Screen.SEARCHING:
                    self.screens[a] = Screen.PLAY_MENU
                status = ResultStatus.COMPLETED
            elif c.type is CommandType.PROBE_MATCH:
                status = ResultStatus.COMPLETED
            elif c.type is CommandType.START_GAMEPLAY:
                assert body["gameplay"] and body["gameplay"]["attempt_id"] == c.params["attempt_id"]
                self.workers[a] = True
                status = ResultStatus.ACCEPTED
            elif c.type is CommandType.STOP_GAMEPLAY:
                self.workers[a] = False
                status = ResultStatus.COMPLETED
            else:
                pytest.fail(f"unexpected command: {c.type}")
            self.results[a].append(CommandResult(c.command_id, status))
        return body

    def beat_all(self):
        for a in AGENTS:
            self.beat(a)

    def step(self, dt=0.2):
        self.now += dt
        self.beat_all()
        self.coord.tick()

    def until(self, predicate, limit=100):
        for _ in range(limit):
            if predicate():
                return
            self.step()
        pytest.fail(str(self.coord.status()["cycle"]))

    def start(self):
        return self.coord.cycle_action("start", "a" * 32)


@pytest.fixture
def fleet(tmp_path):
    h = FourAgents(tmp_path)
    yield h
    h.store.close()


def test_assembled_lobbies_go_straight_to_one_synchronized_search(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    assert not h.coord.run.ctx.cycle_invites
    starts = [c for c in h.commands if c.type is CommandType.START_SEARCH]
    assert {c.agent_id for c in starts} == {"pc2", "pc3"} and len(starts) == 2
    assert len({c.params["start_at_coordinator"] for c in starts}) == 1
    assert all(c.params["single_cycle"] for c in starts)
    assert not any(c.type in {CommandType.INVITE, CommandType.LEAVE_LOBBY, CommandType.START_GAMEPLAY} for c in h.commands)
    h.step()
    assert len([c for c in h.commands if c.type is CommandType.START_SEARCH]) == 2


@pytest.mark.parametrize("agent", AGENTS)
def test_no_start_when_any_agent_missing_or_cs2_down(fleet, agent):
    fleet.coord.agents.pop(agent)
    with pytest.raises(RuntimeError, match="подключения"):
        fleet.start()
    assert fleet.coord.plan is None


def test_cs2_down_is_a_precondition(fleet):
    st = fleet.coord.agents["pc4"]
    st.observation = replace(st.observation, cs2_running=False)
    with pytest.raises(RuntimeError, match="CS2"):
        fleet.start()


def test_unknown_other_pair_prevents_even_a_valid_solo_invitation(fleet):
    fleet.party.update(pc1=1, pc2=1, pc3=0, pc4=0)
    fleet.beat_all()
    fleet.start()
    assert fleet.coord.run.state is RunState.STOPPED
    assert not fleet.coord.run.ctx.cycle_invites
    assert not fleet.commands and not fleet.coord.invites._jobs


def test_one_sided_or_conflicting_party_does_not_trigger_invites(fleet):
    fleet.party["pc1"] = 1
    fleet.beat_all()
    fleet.start()
    assert fleet.coord.run.state is RunState.STOPPED
    assert not fleet.coord.invites._jobs


def test_solo_pairs_reuse_exact_invite_directions_once_and_wait_for_acceptance(fleet):
    h = fleet
    h.party = {a: 1 for a in AGENTS}
    h.beat_all()
    h.start()
    offers = {a: h.coord.invites.offer(a) for a in AGENTS}
    assert offers["pc1"] is None and offers["pc4"] is None
    assert offers["pc2"]["follower_agent_id"] == "pc1"
    assert offers["pc3"]["follower_agent_id"] == "pc4"
    for _ in range(3):
        h.step()
    assert len(h.coord.invites._jobs) == 2
    for sender, target in (("pc2", "pc1"), ("pc3", "pc4")):
        bundle = offers[sender]
        h.beat(sender, invite_result={**bundle, "invite_step": "INVITE_SENT", "invite_error": ""})
        permit = h.coord.accepts.offer(target, h.now)
        assert permit and permit["follower_steam_id64"] == h.sid[target]
        h.beat(target, accept_result={"operation_id": permit["operation_id"], "step": "ACCEPT_CLICKED", "mode": "ACTIVE"})
    h.party = {a: 2 for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    assert len(h.coord.invites._jobs) == 2


def test_missing_catalog_is_only_required_when_an_invitation_is_needed(fleet):
    h = fleet
    h.store.db.execute("DELETE FROM catalog_cache")
    h.sid = {a: "" for a in AGENTS}
    h.beat_all()
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    assert h.coord.plan.single_cycle
    assert RunPlan.from_json(h.coord.plan.to_json()).single_cycle


def test_pending_invite_timeout_never_reinvites(fleet):
    h = fleet
    h.party.update(pc1=1, pc2=1)
    h.beat_all()
    h.start()
    h.step(31)
    assert h.coord.run.state is RunState.STOPPING
    assert len(h.coord.invites._jobs) == 1
    assert h.coord.invites.offer("pc2") is None
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert not any(c.type is CommandType.START_SEARCH for c in h.commands)


def test_duplicate_start_and_stop_are_idempotent(fleet):
    first = fleet.start()
    assert fleet.coord.cycle_action("start", "b" * 32) == first
    fleet.coord.cycle_action("stop", run_id=first["run_id"])
    fleet.until(lambda: fleet.coord.run.state is RunState.STOPPED)
    before = len(fleet.commands)
    fleet.coord.cycle_action("stop", run_id=first["run_id"])
    fleet.step()
    assert len(fleet.commands) == before
    with pytest.raises(RuntimeError, match="завершён"):
        fleet.start()


def test_stop_revokes_scheduled_start_before_delivery(fleet):
    h = fleet
    rid = h.start()["run_id"]
    h.until(lambda: h.coord.run.state is RunState.SEARCH_ARMED)
    assert not any(c.type is CommandType.START_SEARCH for c in h.commands)
    h.coord.cycle_action("stop", run_id=rid)
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert not any(c.type is CommandType.START_SEARCH for c in h.commands)
    stops = [c for c in h.commands if c.type is CommandType.SAFE_STOP]
    assert len(stops) == 4 and all(c.params["cancel_search"] for c in stops)


def test_stop_in_search_preserves_parties_and_next_cycle_can_start(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.coord.cycle_action("stop", run_id=h.coord.plan.run_id)
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert all(p == 2 for p in h.party.values())
    assert all(s is Screen.PLAY_MENU for s in h.screens.values())
    h.coord.cycle_action("start", "b" * 32)
    assert h.coord.run.state is RunState.PREPARING


def test_late_invite_result_cannot_rearm_after_stop(fleet):
    h = fleet
    h.party.update(pc1=1, pc2=1)
    h.beat_all()
    rid = h.start()["run_id"]
    offer = h.coord.invites.offer("pc2")
    h.coord.cycle_action("stop", run_id=rid)
    h.beat("pc2", invite_result={**offer, "invite_step": "INVITE_SENT"})
    assert h.coord.accepts.offer("pc1", h.now) is None


def test_configure_failure_cancels_without_search(fleet):
    h = fleet
    h.fail_config = True
    h.start()
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert not any(c.type is CommandType.START_SEARCH for c in h.commands)


@pytest.mark.parametrize("mode", ["same", "different", "insufficient", "stale"])
def test_match_result_starts_gameplay_only_after_server_proof_and_completes_once(fleet, mode):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.screens = {a: Screen.MATCH_CONFIRM for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.VERIFYING)
    if mode != "insufficient":
        h.fingerprints = {a: MatchFingerprint("server-b" if mode == "different" and a == "pc4" else "server-a",
                                              tuple(h.names.values()), 31 if mode == "stale" else 0) for a in AGENTS}
    if mode == "same":
        h.until(lambda: all(h.workers.values()))
        assert h.coord.run.state is RunState.IN_MATCH
        h.ended = set(AGENTS)
        h.until(lambda: h.coord.run.state is RunState.STOPPED)
        assert h.coord.run.ctx.cycles == 1 and not any(h.workers.values())
    else:
        h.until(lambda: h.coord.run.state is RunState.STOPPED)
    verdict = h.coord.run.ctx.verdict
    assert verdict == {"same": "same_match_confirmed", "different": "different_match_confirmed",
                       "insufficient": "insufficient_evidence", "stale": "insufficient_evidence"}[mode]
    assert len([c for c in h.commands if c.type is CommandType.START_SEARCH]) == 2
    assert len([c for c in h.commands if c.type is CommandType.START_GAMEPLAY]) == (4 if mode == "same" else 0)
    assert not any(c.type is CommandType.LEAVE_MATCH for c in h.commands)


def test_single_pair_match_is_not_accepted_and_unknown_search_still_times_out(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.screens["pc1"] = h.screens["pc2"] = Screen.MATCH_CONFIRM
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert not any(c.type is CommandType.ACCEPT_MATCH for c in h.commands)
    assert "разное время" in h.coord.run.ctx.detail


def test_unknown_frames_cannot_extend_search_timeout(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.screens = {a: Screen.UNKNOWN for a in AGENTS}
    h.step(91)
    assert h.coord.run.state is RunState.STOPPING


def test_link_loss_stops_cycle_and_offline_stop_is_not_reported_confirmed(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.offline.add("pc4")
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert "не всеми" in h.coord.run.ctx.detail
    assert len([c for c in h.commands if c.type is CommandType.START_SEARCH]) == 2


def test_coordinator_restart_revokes_old_search_without_replay(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCH_ARMED)
    h.coord = Coordinator(h.store, token=TOKEN, clock=lambda: h.now)
    assert h.coord.run.state is RunState.STOPPING
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert not any(c.type is CommandType.START_SEARCH for c in h.commands)


@pytest.mark.parametrize("screen,clicks", [(Screen.SEARCHING, ["cancel_search"]), (Screen.PLAY_MENU, []), (Screen.IN_MATCH, [])])
def test_safe_stop_only_cancels_visible_search_and_keeps_stop_latched(screen, clicks):
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.safe_stop = lambda why: None
    backend.observe = lambda: SimpleNamespace(screen=screen)
    issued = []
    backend._click_seq = lambda c, ctx, names: (issued.extend(names) or CommandResult(c.command_id, ResultStatus.UNCONFIRMED))
    stop = threading.Event(); stop.set()
    cmd = Command("stop", "cycle", "pc2", CommandType.SAFE_STOP, {"cancel_search": True})
    backend.execute(cmd, ExecContext(stop, lambda: 100, lambda: ""))
    assert issued == clicks and stop.is_set()


def test_panel_cycle_route_uses_existing_coordinator_without_starting_services(fleet):
    controller = SimpleNamespace(_fleet=lambda: SimpleNamespace(coordinator=fleet.coord))
    assert post_cycle(controller, "start", "c" * 32)["ok"]
    assert post_cycle(controller, "stop", run_id=fleet.coord.plan.run_id)["ok"]


def test_legacy_operator_stop_also_stops_the_single_cycle(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.coord.agent_command("pc1", CommandType.SAFE_STOP)
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert "оператором" in h.coord.run.ctx.detail


def test_agent_configuration_reuses_existing_preparation_and_stop_fences_queue(tmp_path):
    from tests.test_wingman_fleet_foundation import _service, _Script

    calls = []
    backend = SimpleNamespace(
        observe=lambda: observation(), set_gameplay=lambda attempt: None,
        execute=lambda c, ctx: CommandResult(c.command_id, ResultStatus.COMPLETED),
        safe_stop=lambda reason: None,
    )
    service = _service(tmp_path, backend, _Script())
    service._rotate_run("cycle")
    service._prepare_lobby_coords = lambda cancelled: (calls.append(cancelled()) or {"ready": True, "step": "LOBBY_READY"})
    configure = Command("configure", "cycle", "pc1", CommandType.CONFIGURE_LOBBY, {"single_cycle": True}, issued_at=1)
    try:
        service._accept(configure, 1)
        service.drain()
        assert calls == [False]
        assert service.journal.known("configure")[1].succeeded
        queued = replace(configure, command_id="cancelled-config")
        service._accept(queued, 1)
        service._accept(Command("stop", "cycle", "pc1", CommandType.SAFE_STOP, {"cancel_search": True}, issued_at=1), 1)
        service.drain()
        assert calls == [False]
        assert service.session_stopped and service.journal.known("cancelled-config")[1].status is ResultStatus.FAILED
    finally:
        service.journal.close()


@pytest.mark.parametrize("late,configured,cancelled,expected", [
    (0, True, False, ResultStatus.UNCONFIRMED),
    (1, True, False, ResultStatus.FAILED),
    (0, False, False, ResultStatus.FAILED),
    (0, True, True, ResultStatus.FAILED),
])
def test_real_search_handler_checks_time_mode_and_cancellation(monkeypatch, late, configured, cancelled, expected):
    backend = WindowsBackend.__new__(WindowsBackend)
    backend._lock = threading.RLock()
    backend._status_generation = 0
    backend.observer = SimpleNamespace(calibrated=True)
    backend.observe = lambda: SimpleNamespace(screen=Screen.PLAY_MENU, identity=Identity.UNCONFIRMED, capture_age_sec=0)
    backend._last_image = object()
    backend._party_window_reason = lambda: ""
    clicks = []
    backend._click_seq = lambda c, ctx, names: (
        clicks.extend([] if ctx.cancel.is_set() else names) or
        CommandResult(c.command_id, ResultStatus.FAILED if ctx.cancel.is_set() else ResultStatus.UNCONFIRMED))
    monkeypatch.setattr("modules.fleet_agent.lobby_coords.wingman_tab_selected", lambda image: configured)
    monkeypatch.setattr("modules.fleet_agent.lobby_coords.map_checked", lambda image, name: configured)
    monkeypatch.setattr("modules.ui_nav.menu_labels.start_button_available", lambda image: True)
    stop = threading.Event()
    if cancelled:
        stop.set()
    c = Command("start", "cycle", "pc2", CommandType.START_SEARCH,
                {"start_at_coordinator": 100, "single_cycle": True})
    result = backend.execute(c, ExecContext(stop, lambda: 100 + late, lambda: ""))
    assert result.status is expected
    assert clicks == (["start_search"] if expected is ResultStatus.UNCONFIRMED else [])


def test_existing_authenticated_operator_route_handles_cycle_only_after_auth():
    from core.wingman_fleet.server import _Handler
    calls, responses = [], []
    handler = _Handler.__new__(_Handler)
    handler.path = "/v1/operator"
    handler.coordinator = SimpleNamespace(operator_token="operator-test-token",
        cycle_action=lambda *args: (calls.append(args) or {"ok": True}))
    handler._body = lambda: {"cycle_action": "start", "operation_id": "a" * 32}
    handler._send = lambda code, body: responses.append((code, body))
    handler.headers = {"X-Operator-Token": "wrong"}
    handler.do_POST()
    assert responses[-1][0] == 403 and not calls
    handler.headers = {"X-Operator-Token": "operator-test-token"}
    handler.do_POST()
    assert responses[-1][0] == 200 and calls == [("start", "a" * 32, "")]


def test_panel_collector_preserves_cycle_and_lobby_snapshot(monkeypatch):
    from panel.rip.source import collect_overview
    host = SimpleNamespace(roster=lambda: SimpleNamespace(slots={}),
        status=lambda: {"coordinator": True, "cycle": {"available": True}, "lobby_pairs": [{"pair_id": "pair-1"}]},
        coordinator=None)
    monkeypatch.setattr("panel.rip.source.read_catalog_cache", lambda: {})
    monkeypatch.setattr("panel.rip.source.read_catalog_state", lambda: {})
    source = collect_overview(SimpleNamespace(_fleet=lambda: host, fleet_desk=lambda: None))
    assert source["cycle"]["available"] and source["lobby_pairs"] == [{"pair_id": "pair-1"}]


def test_shell_double_click_sends_only_one_start(monkeypatch):
    from panel.rip.shell import RipShell
    calls = []
    class InlineThread:
        def __init__(self, target, **kwargs):
            self.target = target
        def start(self):
            self.target()
    monkeypatch.setattr("panel.rip.shell.threading.Thread", InlineThread)
    shell = RipShell.__new__(RipShell)
    shell._cycle_waiting = False
    shell._source = {}
    shell.cycle = lambda *args: (calls.append(args) or {"ok": True})
    shell._command_generation = 1
    shell._command_results = queue.Queue()
    shell._paint_lobbies = lambda: None
    shell._watch_command = lambda: None
    shell._request_cycle("start")
    shell._request_cycle("start")
    assert len(calls) == 1 and calls[0][0] == "start"
    assert shell._command_results.get_nowait()[0] == "cycle"


def test_start_stop_buttons_follow_live_cycle_state_without_opening_a_window(monkeypatch):
    from panel.rip.lobbies_page import LobbiesPage
    class Widget:
        def __init__(self, *args, **kwargs):
            self.values = kwargs
        def grid(self, **kwargs):
            pass
        def pack(self, **kwargs):
            pass
        def grid_columnconfigure(self, *args, **kwargs):
            pass
        def configure(self, **kwargs):
            self.values.update(kwargs)
    for name in ("CTkFrame", "CTkLabel", "CTkButton"):
        monkeypatch.setattr("panel.rip.lobbies_page.ctk." + name, Widget)
    monkeypatch.setattr("panel.rip.lobbies_page.font", lambda *args, **kwargs: None)
    calls = []
    page = LobbiesPage(lambda: None, calls.append)
    page.build(Widget())
    source = {"leader_search": {"ready": True, "armed": False, "message": "Готов к поиску"}}
    page.update(source)
    assert page.start_button.values["text"] == "Начать поиск"
    assert page.start_button.values["state"] == "normal" and page.stop_button.values["state"] == "disabled"
    page.start_button.values["command"]()
    source["leader_search"] = {
        "ready": False, "armed": True,
        "message": "PC-02: Клик отправлен · PC-03: Клик отправлен",
    }
    page.update(source)
    assert page.start_button.values["state"] == "disabled" and page.stop_button.values["state"] == "normal"
    page.stop_button.values["command"]()
    assert calls == ["search", "stop"]
    assert page.cycle_status.values["text"] == "PC-02: Клик отправлен · PC-03: Клик отправлен"


def test_new_start_never_takes_over_an_existing_match(fleet):
    fleet.screens["pc1"] = Screen.IN_MATCH
    fleet.beat_all()
    with pytest.raises(RuntimeError, match="уже выполняется"):
        fleet.start()
    assert fleet.coord.plan is None


def test_existing_manual_accept_permit_is_not_overlapped_by_a_cycle(fleet):
    h = fleet
    h.coord.invites.request({"operation_id": "manual", "agent_id": "pc2", "leader_login": "login_pc2",
        "follower_agent_id": "pc1", "follower_login": "login_pc1"}, reachable=True, defer=True)
    result = {"operation_id": "manual", "leader_login": "login_pc2", "follower_login": "login_pc1", "invite_step": "INVITE_SENT"}
    h.coord.invites.complete("pc2", result)
    h.coord.accepts.note_sent(h.coord.invites, "pc2", result, h.now)
    with pytest.raises(RuntimeError, match="приглашения"):
        h.start()
    assert h.coord.plan is None and h.coord.accepts.offer("pc1", h.now) is not None


def _playing(h):
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.screens = {a: Screen.MATCH_CONFIRM for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.VERIFYING)
    h.fingerprints = {a: MatchFingerprint("same-current-server", tuple(h.names.values()), 0) for a in AGENTS}
    h.until(lambda: all(h.workers.values()))


def test_stop_in_game_revokes_all_workers_without_leaving_parties(fleet):
    _playing(fleet)
    fleet.coord.cycle_action("stop", run_id=fleet.coord.plan.run_id)
    fleet.until(lambda: fleet.coord.run.state is RunState.STOPPED)
    assert not any(fleet.workers.values()) and all(p == 2 for p in fleet.party.values())
    assert all(c.type is not CommandType.LEAVE_MATCH for c in fleet.commands)


def test_worker_crash_stops_the_other_three_and_does_not_retry(fleet):
    _playing(fleet)
    fleet.worker_exit["pc2"] = "worker_failed"
    fleet.workers["pc2"] = False
    fleet.until(lambda: fleet.coord.run.state is RunState.STOPPED)
    assert not any(fleet.workers.values())
    assert len([c for c in fleet.commands if c.type is CommandType.START_GAMEPLAY]) == 4
    assert fleet.coord.status()["cycle"]["message"] == "Ошибка"


@pytest.mark.parametrize("server,status", [("", "UNVERIFIED"), ("another-server", "DIFFERENT")])
def test_server_proof_loss_in_game_revokes_admission(fleet, server, status):
    _playing(fleet)
    fleet.fingerprints["pc4"] = MatchFingerprint(server, (), 0)
    fleet.until(lambda: fleet.coord.run.state is RunState.STOPPED)
    assert not any(fleet.workers.values())
    assert fleet.coord.status()["cycle"]["server_status"] == status


def test_first_gameover_and_cancelled_worker_result_do_not_hide_match_end(fleet):
    h = fleet
    _playing(h)
    h.ended.add("pc4")
    h.workers["pc1"] = False
    h.worker_exit["pc1"] = "stopped"
    c = next(c for c in h.commands if c.agent_id == "pc1" and c.type is CommandType.START_GAMEPLAY)
    h.results["pc1"].append(CommandResult(c.command_id, ResultStatus.FAILED, "operator_stop"))
    h.step()
    assert h.coord.run.state is RunState.IN_MATCH and h.coord.run.ctx.finished_at
    h.ended = set(AGENTS)
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert h.coord.run.ctx.cycles == 1


@pytest.mark.parametrize("protocol", [0, 2])
def test_legacy_agent_cannot_enter_the_full_cycle(fleet, protocol):
    fleet.coord.agents["pc3"].cycle_protocol = protocol
    with pytest.raises(RuntimeError, match="обновление AgentService"):
        fleet.start()
    assert fleet.coord.plan is None


def test_stale_heartbeat_or_status_cannot_keep_gameplay_lease(fleet):
    h = fleet
    _playing(h)
    # A fresh heartbeat must not reset the age of the captured status.
    h.fingerprints["pc4"] = MatchFingerprint(h.fingerprints["pc4"].server_token, (), 31)
    body = h.beat("pc4")
    assert body["gameplay"] is None
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert not any(h.workers.values())


def test_names_without_server_id_never_admit_gameplay(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.screens = {a: Screen.MATCH_CONFIRM for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.VERIFYING)
    h.fingerprints = {a: MatchFingerprint("", tuple(h.names.values()), 0) for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert h.coord.status()["cycle"]["server_status"] == "UNVERIFIED"
    assert not any(c.type is CommandType.START_GAMEPLAY for c in h.commands)


def test_server_change_between_verification_and_delivery_prevents_worker_start(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.screens = {a: Screen.MATCH_CONFIRM for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.VERIFYING)
    h.fingerprints = {a: MatchFingerprint("same-server", (), 0) for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.IN_MATCH)
    h.fingerprints["pc4"] = MatchFingerprint("changed-server", (), 0)
    body = h.beat("pc4")
    assert body["gameplay"] is None
    assert not any(c["type"] == "start_gameplay" for c in body["commands"])
    h.until(lambda: h.coord.run.state is RunState.STOPPED)
    assert not any(h.workers.values())


def test_agent_downgrade_before_delivery_prevents_all_four_worker_starts(fleet):
    h = fleet
    h.start()
    h.until(lambda: h.coord.run.state is RunState.SEARCHING)
    h.screens = {a: Screen.MATCH_CONFIRM for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.VERIFYING)
    h.fingerprints = {a: MatchFingerprint("same-server", (), 0) for a in AGENTS}
    h.until(lambda: h.coord.run.state is RunState.IN_MATCH)
    for a in ("pc4", "pc1", "pc2", "pc3"):
        body = h.beat(a, **({"cycle_protocol": 2} if a == "pc4" else {}))
        assert body["gameplay"] is None
        assert not any(c["type"] == "start_gameplay" for c in body["commands"])
    assert not any(h.workers.values())


def test_running_worker_ack_survives_pending_expiry(tmp_path):
    from tests.test_wingman_fleet_foundation import _service, _Script
    seen = []
    transport = _Script()
    def heartbeat(payload):
        seen.extend(payload["results"])
        assert payload["cycle_protocol"] == 3
        return {"ok": True, "run_id": "cycle", "server_time": 100, "commands": [], "accepted_results": ["worker"]}
    transport.heartbeat = heartbeat
    backend = SimpleNamespace(observe=lambda: observation(), set_gameplay=lambda attempt: None)
    service = _service(tmp_path, backend, transport)
    store = FleetStore(tmp_path / "ack.db")
    cmd = Command("worker", "cycle", "pc1", CommandType.START_GAMEPLAY, issued_at=100)
    try:
        service._rotate_run("cycle")
        assert service.journal.begin(cmd)
        service.current = cmd
        service.tick()
        accepted = CommandResult.from_dict(seen[0])
        assert accepted.status is ResultStatus.ACCEPTED
        store.add_commands([cmd])
        assert store.record_result(accepted, agent_id="pc1", run_id="cycle")
        store.expire_pending("cycle", 1000, 900)
        assert store.results("cycle")["worker"].status is ResultStatus.ACCEPTED
        service.journal.finish(CommandResult("worker", ResultStatus.COMPLETED))
        assert service.journal.unacked()[0].status is ResultStatus.COMPLETED
    finally:
        service.journal.close();store.close()


@pytest.mark.parametrize("wall_start", [1000.0, 50000.0])
def test_clock_sync_uses_coordinator_epoch_and_rtt_midpoint(tmp_path, wall_start):
    from tests.test_wingman_fleet_foundation import _service, _Script
    wall = [wall_start]
    transport = _Script()
    def heartbeat(payload):
        wall[0] += 0.2
        return {"ok": True, "run_id": "", "server_time": 200.1, "commands": [], "accepted_results": []}
    transport.heartbeat = heartbeat
    backend = SimpleNamespace(observe=lambda: observation(), set_gameplay=lambda attempt: None)
    service = _service(tmp_path, backend, transport)
    service.wall = lambda: wall[0]
    try:
        service.tick()
        assert service.coordinator_time() == pytest.approx(200.2)
    finally:
        service.journal.close()


@pytest.mark.parametrize("ok,exit_state", [(True, "match_finished"), (False, "worker_failed")])
def test_real_backend_reports_worker_end_only_after_runner_returns(tmp_path, monkeypatch, ok, exit_state):
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.config = SimpleNamespace()
    backend.agent_id = "pc1"
    backend.stop_file = tmp_path / "worker.stop"
    backend.admission = tmp_path / "lease.json"
    backend._worker_exit = "old"
    backend.set_gameplay = lambda attempt: None
    backend.observe = lambda: SimpleNamespace(identity=Identity.STEAM_LOCAL, screen=Screen.IN_MATCH,
        gsi=GsiView(0.1, "76561198000000001", "scrimcomp2v2", "de_inferno", "live"))
    monkeypatch.setattr("modules.wingman.setup.prepare", lambda config: (tmp_path / "settings", False))
    def run(ctx):
        assert backend._worker_exit == ""
        return ok
    monkeypatch.setattr("modules.combat.csgobot_ai.start_ai", run)
    result = backend._start_gameplay(Command("play", "cycle", "pc1", CommandType.START_GAMEPLAY, {"attempt_id": "w1"}),
        ExecContext(threading.Event(), lambda: 100, lambda: "w1"))
    assert backend._worker_exit == exit_state
    assert result.succeeded is ok
