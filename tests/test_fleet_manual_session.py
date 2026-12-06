"""A stopped cycle can release a manual session without starting the old FSM."""
from __future__ import annotations

import time

import pytest

from core.wingman_fleet.assignments import AssignmentBook
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.models import (
    AccountProfile, Command, CommandResult, CommandType, Observation, PairProfile, ResultStatus, RetryPolicy,
    Role, RunPlan,
)
from core.wingman_fleet.run_fsm import RunState
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.journal import CommandJournal
from modules.fleet_agent.service import AgentService
from modules.fleet_agent.transport import InProcessTransport

TOKEN = "manual-session-test-" + "x" * 24
STEAM = {
    "pc1": "76561198000000011",
    "pc2": "76561198000000012",
    "pc3": "76561198000000013",
    "pc4": "76561198000000014",
}


class _Backend:
    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id

    def observe(self) -> Observation:
        return Observation(self.agent_id, 1)

    def execute(self, cmd: Command, _ctx) -> CommandResult:
        return CommandResult(cmd.command_id, ResultStatus.COMPLETED)

    def set_gameplay(self, _attempt: str) -> None:
        return None

    def safe_stop(self, _reason: str) -> None:
        return None


class _Seen(InProcessTransport):
    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self.last: dict = {}

    def heartbeat(self, payload):
        body = super().heartbeat(payload)
        self.last = body
        return body


def _wait(ready, seconds: float = 1.5) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ready():
            return True
        time.sleep(0.01)
    return False


def _plan() -> RunPlan:
    def account(agent: str, pair: str, role: Role) -> AccountProfile:
        return AccountProfile("login_" + agent, STEAM[agent], agent, "", agent, pair, role)

    return RunPlan(
        "cycle-stopped", time.time(),
        (
            PairProfile("pair-1", 1, account("pc2", "pair-1", Role.LEADER), account("pc1", "pair-1", Role.FOLLOWER)),
            PairProfile("pair-2", 2, account("pc3", "pair-2", Role.LEADER), account("pc4", "pair-2", Role.FOLLOWER)),
        ),
        "", "", RetryPolicy(), single_cycle=True,
    )


def _service(tmp_path, agent_id: str, transport) -> AgentService:
    return AgentService(
        agent_id, _Backend(agent_id), transport, CommandJournal(tmp_path / f"{agent_id}.db"),
        token=TOKEN, build_version="b", resource_manifest="m", inline=True,
    )


def _latch(agent: AgentService, run_id: str) -> None:
    agent._accept(Command(
        "stop-" + agent.agent_id, run_id, agent.agent_id, CommandType.SAFE_STOP, {}, "", 1, 30.0, time.time(),
    ), time.time())
    assert agent.session_stopped and agent.cancel.is_set()


def _invite(coord: Coordinator, operation: str, leader: str, follower: str) -> None:
    queued = coord.invites.request({
        "operation_id": operation, "agent_id": leader, "leader_login": "login_" + leader,
        "follower_agent_id": follower, "follower_login": "login_" + follower,
    }, reachable=True, defer=True)
    assert queued.get("queued") is True, queued


def test_stopped_cycle_releases_manual_invites_without_starting_the_fsm(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    AssignmentBook(store)
    now = time.time()
    for agent, steam in STEAM.items():
        store.db.execute(
            "INSERT INTO catalog_cache(agent_id,local_account_id,steam_id64,display_name,enabled,"
            "binding_status,availability_status,catalog_revision,received_at,login) VALUES(?,?,?,?,1,"
            "'verified','ready',1,?,?)",
            (agent, "login_" + agent, steam, agent, now, "login_" + agent),
        )
    coord = Coordinator(store, token=TOKEN, operator_token="operator-token-" + "y" * 24)
    plan = _plan()
    coord._install(plan, None)
    with pytest.raises(RuntimeError, match="остановленного цикла"):
        coord.release_stopped_session()

    coord._install(plan, {"run": {"state": "stopped"}})
    assert coord.run.state is RunState.STOPPED
    transport = _Seen(coord)
    healthy = _service(tmp_path, "pc2", transport)
    closed = _service(tmp_path, "pc3", transport)
    assert healthy.tick() and closed.tick()
    assert healthy.run_id == plan.run_id and closed.run_id == plan.run_id
    _latch(healthy, plan.run_id)
    _latch(closed, plan.run_id)
    closed._fail_closed = True

    store.add_commands([Command(
        "still-open", plan.run_id, "pc2", CommandType.START_SEARCH, {}, "", 1, 30.0, time.time(),
    )])
    with pytest.raises(RuntimeError, match="незавершённая"):
        coord.release_stopped_session()
    store.db.execute("UPDATE commands SET status='completed' WHERE command_id='still-open'")

    calls: list[str] = []

    def runner(bundle):
        calls.append(bundle["operation_id"])
        return {"invite_step": "INVITE_SENT", "invite_error": "", "invite_clicked": True}

    healthy._invite_runner = runner
    closed._invite_runner = runner
    _invite(coord, "invite-before", "pc2", "pc1")
    with pytest.raises(RuntimeError, match="незавершённая"):
        coord.release_stopped_session()
    assert healthy.tick() is True
    assert calls == []
    assert _wait(lambda: healthy._invite_desk()._done.get("invite-before", {}).get("invite_step") == "FAILED")
    assert healthy.tick() is True
    assert not coord.invites._busy
    assert healthy.session_stopped and healthy.cancel.is_set()

    released = coord.release_stopped_session()
    assert released["released_run_id"] == plan.run_id
    assert released["run_id"].startswith("manual-")
    assert coord.run.state is RunState.STOPPED
    assert coord.plan.run_id == plan.run_id
    assert coord.tick() == []
    assert coord.run.state is RunState.STOPPED
    assert coord.run.ctx.wave == 0

    assert healthy.tick() is True
    assert transport.last["run_id"] == released["run_id"]
    assert transport.last["commands"] == []
    assert transport.last["gameplay"] is None
    assert healthy.run_id == released["run_id"]
    assert healthy.session_stopped is False
    assert healthy.cancel.is_set() is False
    assert healthy._fail_closed is False

    _invite(coord, "invite-after", "pc2", "pc1")
    assert healthy.tick() is True
    assert _wait(lambda: calls == ["invite-after"])
    assert healthy.session_stopped is False
    assert coord.run.state is RunState.STOPPED

    assert closed.tick() is False
    assert closed._fail_closed is True
    assert closed.session_stopped is True
    assert closed.cancel.is_set() is True
    closed._rotate_run(released["run_id"])
    assert closed.run_id == released["run_id"]
    assert closed.session_stopped is True
    assert closed.cancel.is_set() is True
    assert closed._invite_session_open() is False
    assert calls == ["invite-after"]
    assert coord.run.state is RunState.STOPPED
    assert coord.tick() == []
