"""Leader search is one Esc and one GO click. It does not start the old cycle."""
from __future__ import annotations

import json

import pytest
from PIL import Image

from core.wingman_fleet.coordinator import LEADER_SEARCH_RUN, Coordinator
from core.wingman_fleet.models import (
    AccountProfile, Command, CommandResult, CommandType, PairProfile, ResultStatus, RetryPolicy, Role, RunPlan,
    to_dict,
)
from core.wingman_fleet.run_fsm import RunState
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.journal import CommandJournal
from modules.fleet_agent.live import WindowsBackend
from modules.fleet_agent.observe import MenuObserver
from modules.fleet_agent.service import AgentService
from modules.fleet_agent.transport import InProcessTransport
from panel.rip.source import post_leader_search
from tests.test_fleet_lobby_snapshot import observation

TOKEN = "leader-search-test-" + "x" * 24
AGENTS = ("pc1", "pc2", "pc3", "pc4")
_SLEEP_AGENT: dict[str, "AgentClock"] = {}


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class AgentClock:
    """Coordinator time for one agent. Its wait does not move the other agent."""

    def __init__(self, base: Clock) -> None:
        self.base = base
        self.extra = 0.0

    def __call__(self) -> float:
        return self.base.now + self.extra


class LeaderBackend(WindowsBackend):
    def __init__(self, agent_id: str, clock: AgentClock) -> None:
        self.agent_id = agent_id
        self.clock = clock
        self.events: list = []
        self.observer = MenuObserver()
        self.image = _green_button()
        self._last_image = None
        self.service: AgentService | None = None
        self.cancel_after_check = False
        self._operation = ""

    def observe(self):
        return observation(self.agent_id, party=True, visual="PARTY_TWO_VISIBLE")

    def execute(self, cmd: Command, ctx) -> CommandResult:
        if cmd.type is CommandType.START_SEARCH and cmd.params.get("leader_search") is True:
            self._operation = str(cmd.params.get("operation_id") or "")
            _SLEEP_AGENT["current"] = self.clock
            return self._leader_go(cmd, ctx)
        return CommandResult(cmd.command_id, ResultStatus.COMPLETED)

    def _press_one_escape(self) -> bool:
        self.events.append("esc")
        return True

    def _green_button_ready(self) -> bool:
        ready = WindowsBackend._green_button_ready(self)
        self.events.append("check")
        if self.cancel_after_check and self.service is not None:
            self.service._cancelled_leader_searches.add(self._operation)
        return ready

    def _click_start_search(self, point) -> bool:
        self.events.append(("click", point))
        return True

    def _grab(self):
        return self.image

    def _wait_until(self, ctx, when) -> bool:
        return WindowsBackend._wait_until(self, ctx, when)

    def set_gameplay(self, _attempt: str) -> None:
        return None

    def safe_stop(self, _reason: str) -> None:
        return None


def _green_button() -> Image.Image:
    image = Image.new("RGB", (1280, 720), (12, 12, 12))
    for x in range(1022, 1222):
        for y in range(667, 703):
            image.putpixel((x, y), (30, 180, 40))
    return image


def _patch_sleep(monkeypatch) -> None:
    def sleep(seconds: float) -> None:
        _SLEEP_AGENT["current"].extra += float(seconds)

    monkeypatch.setattr("modules.fleet_agent.live.time.sleep", sleep)


def _coord(tmp_path, clock: Clock) -> Coordinator:
    return Coordinator(FleetStore(tmp_path / "coord.db"), token=TOKEN, clock=clock)


_SEQUENCES: dict[str, int] = {}


def _beat(coord: Coordinator, agent_id: str, *, party: bool = True) -> dict:
    visual = "PARTY_TWO_VISIBLE" if party else "UNKNOWN"
    _SEQUENCES[agent_id] = _SEQUENCES.get(agent_id, 0) + 1
    code, body = coord.handle_heartbeat({
        "token": TOKEN, "boot_id": agent_id, "cycle_protocol": 3,
        "observation": json.loads(json.dumps(to_dict(
            observation(agent_id, party=party, visual=visual, sequence=_SEQUENCES[agent_id]),
        ))),
    })
    assert code == 200 and body["ok"] is True, body
    return body


def _ready(coord: Coordinator, *, party: bool = True) -> None:
    for agent_id in AGENTS:
        _beat(coord, agent_id, party=party)


def _service(tmp_path, agent_id: str, coord: Coordinator, clock: Clock) -> tuple[AgentService, LeaderBackend]:
    agent_clock = AgentClock(clock)
    backend = LeaderBackend(agent_id, agent_clock)
    agent = AgentService(
        agent_id, backend, InProcessTransport(coord), CommandJournal(tmp_path / f"{agent_id}.db"),
        token=TOKEN, build_version="b", resource_manifest="m", inline=True, wall=agent_clock,
    )
    backend.service = agent
    return agent, backend


def _latch(agent: AgentService, now: float) -> None:
    agent._accept(Command(
        "stop-" + agent.agent_id, "", agent.agent_id, CommandType.SAFE_STOP, {}, "", 1, 30.0, now,
    ), now)
    assert agent.session_stopped is True and agent.cancel.is_set() is True


def _stored(coord: Coordinator) -> list[Command]:
    rows = coord.store.db.execute(
        "SELECT command_json FROM commands WHERE run_id=? ORDER BY rowid", (LEADER_SEARCH_RUN,),
    ).fetchall()
    return [Command.from_dict(json.loads(row[0])) for row in rows]


def _plan() -> RunPlan:
    def account(agent: str, pair: str, role: Role) -> AccountProfile:
        return AccountProfile("login_" + agent, "7656119800000001" + agent[-1], agent, "", agent, pair, role)

    return RunPlan(
        "cycle-stopped", 1_000_000.0,
        (
            PairProfile("pair-1", 1, account("pc2", "pair-1", Role.LEADER), account("pc1", "pair-1", Role.FOLLOWER)),
            PairProfile("pair-2", 2, account("pc3", "pair-2", Role.LEADER), account("pc4", "pair-2", Role.FOLLOWER)),
        ),
        "", "", RetryPolicy(), single_cycle=True,
    )


def test_yaml_start_search_point_is_the_bottom_right_go_button():
    assert MenuObserver().click_point("start_search") == (1125, 691)


def test_one_press_sends_two_commands_at_one_time(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)

    class Controller:
        def _fleet(self):
            return type("Host", (), {"coordinator": coord})()

    denied = post_leader_search(Controller(), "search")
    assert denied["ok"] is False and "PC-02 не на связи" in denied["error"]
    _ready(coord, party=False)
    denied = post_leader_search(Controller(), "search")
    assert denied["ok"] is False and "не подтверждено 2/2" in denied["error"]
    _ready(coord)
    armed = post_leader_search(Controller(), "search")
    assert armed["ok"] is True and armed["duplicate"] is False
    again = post_leader_search(Controller(), "search")
    assert again["duplicate"] is True and again["start_at_coordinator"] == armed["start_at_coordinator"]
    stored = _stored(coord)
    assert len(stored) == 2
    assert {item.agent_id for item in stored} == {"pc2", "pc3"}
    assert len({item.params["start_at_coordinator"] for item in stored}) == 1
    assert all(item.params.get("leader_search") is True and "single_cycle" not in item.params for item in stored)
    assert coord.plan is None and coord.tick() == []
    assert [item for item in _beat(coord, "pc1")["commands"] if item["type"] == "start_search"] == []
    assert [item for item in _beat(coord, "pc4")["commands"] if item["type"] == "start_search"] == []


def test_stopped_cycle_clicks_once_and_keeps_the_stop_latch(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    coord._install(_plan(), {"run": {"state": "stopped"}})
    _ready(coord)
    agents = {}
    backs = {}
    for agent_id in ("pc2", "pc3"):
        agent, backend = _service(tmp_path, agent_id, coord, clock)
        _latch(agent, clock.now)
        agents[agent_id] = agent
        backs[agent_id] = backend
    armed = coord.arm_leader_search()
    assert coord.tick() == [] and coord.run.state is RunState.STOPPED and coord.run.ctx.wave == 0
    for agent_id in ("pc2", "pc3"):
        assert agents[agent_id].tick() is True
        assert backs[agent_id].events == ["esc", "check", ("click", (1125, 691))]
        assert agents[agent_id].session_stopped is True and agents[agent_id].cancel.is_set() is True
        shot = Command(
            "shot-" + agent_id, agents[agent_id].run_id, agent_id, CommandType.SCREENSHOT,
            {}, "", 1, 30.0, clock.now,
        )
        agents[agent_id]._accept(shot, clock.now)
        known = agents[agent_id].journal.known(shot.command_id)
        assert known is not None and known[1] is not None and known[1].status is ResultStatus.FAILED
        assert agents[agent_id].session_stopped is True
        assert agents[agent_id].tick() is True
    view = coord.status()["leader_search"]
    assert view["leaders"]["pc2"]["text"] == "Клик отправлен"
    assert view["leaders"]["pc3"]["text"] == "Клик отправлен"
    assert coord.run.state is RunState.STOPPED
    assert {item.params["start_at_coordinator"] for item in _stored(coord)} == {armed["start_at_coordinator"]}


def test_latched_leaders_click_without_a_run_plan(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    pair = {}
    for agent_id in ("pc2", "pc3"):
        agent, backend = _service(tmp_path, agent_id, coord, clock)
        _latch(agent, clock.now)
        pair[agent_id] = (agent, backend)
    assert coord.plan is None
    first = coord.arm_leader_search()
    assert coord.arm_leader_search()["duplicate"] is True and len(_stored(coord)) == 2
    for agent, backend in pair.values():
        assert agent.tick() is True
        assert backend.events == ["esc", "check", ("click", (1125, 691))]
        assert agent.session_stopped is True and agent.run_id == ""
        assert agent.tick() is True
    assert coord.status()["leader_search"]["leaders"]["pc3"]["text"] == "Клик отправлен"
    assert coord.plan is None and first["leaders"] == ["pc2", "pc3"]


def test_late_delivery_skips_the_whole_sequence(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    agent, backend = _service(tmp_path, "pc2", coord, clock)
    _latch(agent, clock.now)
    armed = coord.arm_leader_search()
    clock.now = float(armed["start_at_coordinator"]) - 0.5 + 0.05
    _ready(coord)
    assert agent.tick() is True and backend.events == []
    assert agent.tick() is True
    assert coord.status()["leader_search"]["leaders"]["pc2"]["text"] == "команда пришла после времени Esc"
    assert agent.session_stopped is True


def test_stop_before_esc_and_between_esc_and_click(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    coord._install(_plan(), {"run": {"state": "stopped"}})
    _ready(coord)
    early, early_backend = _service(tmp_path, "pc2", coord, clock)
    between, between_backend = _service(tmp_path, "pc3", coord, clock)
    _latch(early, clock.now)
    _latch(between, clock.now)
    coord.arm_leader_search()
    assert coord.cancel_leader_search()["cancelled"] is True
    assert early.tick() is True and early_backend.events == []
    assert between.tick() is True and between_backend.events == []
    assert early.tick() is True and between.tick() is True
    assert coord.status()["leader_search"]["leaders"]["pc2"]["text"] == "отменено до клика"
    assert coord.run.state is RunState.STOPPED

    clock.now += 20
    _ready(coord)
    between_backend.cancel_after_check = True
    coord.arm_leader_search()
    assert between.tick() is True
    assert between_backend.events == ["esc", "check"]
    assert between.tick() is True
    assert coord.status()["leader_search"]["leaders"]["pc3"]["text"] == "отменено до клика"
    assert between.session_stopped is True and early.session_stopped is True
    assert coord.run.state is RunState.STOPPED and coord.run.ctx.wave == 0


def test_absent_green_button_does_not_click(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    agent, backend = _service(tmp_path, "pc2", coord, clock)
    backend.image = Image.new("RGB", (1280, 720), (8, 8, 8))
    _latch(agent, clock.now)
    coord.arm_leader_search()
    assert agent.tick() is True
    assert backend.events == ["esc", "check"]
    assert agent.tick() is True
    assert coord.status()["leader_search"]["leaders"]["pc2"]["text"] == "кнопка ИГРАТЬ не подтверждена"


_TICKET = ("3857131131480571948", "90298639414592536")


def _diag(coord, agent_id, *, screen, match_id, steam):
    _SEQUENCES[agent_id] = _SEQUENCES.get(agent_id, 0) + 1
    code, body = coord.handle_heartbeat({
        "token": TOKEN, "boot_id": agent_id, "cycle_protocol": 3,
        "observation": json.loads(json.dumps(to_dict(observation(
            agent_id, sequence=_SEQUENCES[agent_id], screen=screen,
            console_diag={
                "watching": True, "log": "available", "match_id": match_id,
                "server_steamid": steam, "identified_at": "12/03 16:00:00",
            },
        )))),
    })
    assert code == 200 and body["ok"] is True, body
    return body


def _accepts(coord):
    return [
        row for row in coord.store.command_rows(LEADER_SEARCH_RUN, 20)
        if row["type"] == CommandType.ACCEPT_MATCH.value
    ]


def test_same_ticket_and_confirm_window_accepts_once(tmp_path):
    coord = _coord(tmp_path, Clock())
    _ready(coord)
    coord.arm_leader_search()
    for agent_id in AGENTS:
        body = _diag(coord, agent_id, screen="play_menu", match_id=_TICKET[0], steam=_TICKET[1])
        assert [item for item in body["commands"] if item["type"] == "accept_match"] == []
    assert _accepts(coord) == []
    noticed = _diag(coord, "pc1", screen="match_confirm", match_id=_TICKET[0], steam=_TICKET[1])
    assert [item for item in noticed["commands"] if item["type"] == "accept_match"] == []
    assert len(_accepts(coord)) == 1
    first = _diag(coord, "pc1", screen="match_confirm", match_id=_TICKET[0], steam=_TICKET[1])
    second = _diag(coord, "pc1", screen="match_confirm", match_id=_TICKET[0], steam=_TICKET[1])
    issued = [item["command_id"] for item in first["commands"] if item["type"] == "accept_match"]
    repeated = [item["command_id"] for item in second["commands"] if item["type"] == "accept_match"]
    assert issued and issued == repeated and len(_accepts(coord)) == 1
    other = _diag(coord, "pc4", screen="match_confirm", match_id="3857000000000000002", steam="90298000000000002")
    assert [item for item in other["commands"] if item["type"] == "accept_match"] == []
    assert len(_accepts(coord)) == 1


def test_latched_agent_runs_the_search_accept(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    agent, backend = _service(tmp_path, "pc2", coord, clock)
    calls = []
    original = backend.execute
    backend.execute = lambda cmd, ctx: calls.append(cmd.command_id) or original(cmd, ctx)
    _latch(agent, clock.now)
    command = Command(
        "search-x-accept-pc2", "leader-search", "pc2", CommandType.ACCEPT_MATCH,
        {"operation_id": "search-x"}, issued_at=clock.now,
    )
    agent._accept(command, clock.now)
    agent.drain()
    agent._accept(command, clock.now)
    agent.drain()
    assert calls.count("search-x-accept-pc2") == 1
    assert agent.journal.known(command.command_id)[1].status is ResultStatus.COMPLETED
    assert agent.session_stopped is True
    agent.journal.close()
    coord.store.close()
