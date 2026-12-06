"""STOP of a leader search. Cancelled commands are not executed afterwards."""
from __future__ import annotations

import json

from contextlib import nullcontext
from types import SimpleNamespace

from core.wingman_fleet.models import (
    Command, CommandResult, CommandType, ConsoleDiagView, ResultStatus, to_dict,
)
from core.wingman_fleet.reasons import Reason
from modules.fleet_agent.backend import ExecContext
from modules.fleet_agent.live import WindowsBackend
from tests.test_fleet_leader_search import (
    AGENTS, TOKEN, Clock, _accepts, _beat, _coord, _diag, _latch, _patch_sleep, _ready, _service,
)
from tests.test_fleet_lobby_snapshot import observation

_TICKET = ("3857131131480571948", "90298639414592536")


def _rows(coord, type_name: str | None = None) -> list[dict]:
    found = coord.store.command_rows("leader-search", 50)
    if type_name is None:
        return found
    return [row for row in found if row["type"] == type_name]


def _record(backend) -> tuple[list, object]:
    calls: list[str] = []
    original = backend.execute

    def execute(cmd, ctx):
        calls.append(cmd.type.value + ":" + str(cmd.params.get("operation_id") or ""))
        return original(cmd, ctx)

    backend.execute = execute
    return calls, original


def _diag_events(coord) -> int:
    with coord.store._lock:
        row = coord.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind='console_diag'"
        ).fetchone()
    return int(row[0])


def test_a_stop_before_delivery_is_not_restored(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    pc2, left = _service(tmp_path, "pc2", coord, clock)
    pc3, right = _service(tmp_path, "pc3", coord, clock)
    armed = coord.arm_leader_search()
    assert coord.cancel_leader_search()["cancelled"] is True
    for _ in range(3):
        assert pc2.tick() is True and pc3.tick() is True
    assert left.events == [] and right.events == []
    stored = _rows(coord, "start_search")
    assert {row["command_id"] for row in stored} == {
        f"{armed['operation_id']}-pc2", f"{armed['operation_id']}-pc3",
    }
    assert {row["status"] for row in stored} == {"failed"}
    assert all(row["result"]["detail"] == "отменено до клика" for row in stored)
    again = coord.handle_heartbeat({
        "token": TOKEN, "boot_id": "pc2-later", "cycle_protocol": 3,
        "observation": json.loads(json.dumps(to_dict(
            observation("pc2", party=True, visual="PARTY_TWO_VISIBLE", sequence=1)
        ))),
    })
    assert again[0] == 200
    assert [item for item in again[1]["commands"] if item["type"] == "start_search"] == []
    assert _diag_events(coord) == 0
    _diag(coord, "pc2", screen="play_menu", match_id=_TICKET[0], steam=_TICKET[1])
    assert _diag_events(coord) == 1


def test_b_stop_after_click_keeps_the_click_and_adds_nothing(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    agents = {}
    for agent_id in ("pc2", "pc3"):
        agent, backend = _service(tmp_path, agent_id, coord, clock)
        _latch(agent, clock.now)
        agents[agent_id] = (agent, backend)
    coord.arm_leader_search()
    for agent, _backend in agents.values():
        assert agent.tick() is True
    for agent, _backend in agents.values():
        assert agent.tick() is True
    before = {row["agent_id"]: row for row in _rows(coord, "start_search")}
    assert {row["result"]["detail"] for row in before.values()} == {"click_sent"}
    assert coord.cancel_leader_search()["cancelled"] is True
    for agent_id in AGENTS:
        _diag(coord, agent_id, screen="play_menu", match_id=_TICKET[0], steam=_TICKET[1])
    _diag(coord, "pc1", screen="match_confirm", match_id=_TICKET[0], steam=_TICKET[1])
    assert _accepts(coord) == []
    after = {row["agent_id"]: row for row in _rows(coord, "start_search")}
    assert after == before
    assert agents["pc2"][1].events[-1][0] == "click"
    assert agents["pc3"][1].events[-1][0] == "click"


def test_c_stop_withdraws_a_queued_accept(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    leaders = []
    for agent_id in ("pc2", "pc3"):
        agent, backend = _service(tmp_path, agent_id, coord, clock)
        _latch(agent, clock.now)
        leaders.append(agent)
    coord.arm_leader_search()
    for agent in leaders:
        assert agent.tick() is True
    for agent in leaders:
        assert agent.tick() is True
    for agent_id in AGENTS:
        _diag(coord, agent_id, screen="play_menu", match_id=_TICKET[0], steam=_TICKET[1])
    holder, backend = _service(tmp_path, "pc1", coord, clock)
    calls, _original = _record(backend)
    _diag(coord, "pc1", screen="match_confirm", match_id=_TICKET[0], steam=_TICKET[1])
    assert len(_accepts(coord)) == 1
    assert coord.cancel_leader_search()["cancelled"] is True
    assert holder.tick() is True and holder.tick() is True
    _diag(coord, "pc1", screen="match_confirm", match_id=_TICKET[0], steam=_TICKET[1])
    assert calls == []
    assert len(_accepts(coord)) == 1
    assert _accepts(coord)[0]["status"] == "failed"
    assert _accepts(coord)[0]["result"]["detail"] == "отменено до клика"


def test_d_second_stop_does_not_touch_another_run(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    _ready(coord)
    coord.arm_leader_search()
    coord.store.add_commands([Command(
        "other-run-command", "other-run", "pc4", CommandType.SAFE_STOP, {}, issued_at=clock.now,
    )])
    first = coord.cancel_leader_search()
    second = coord.cancel_leader_search()
    assert first["ok"] is True and first["cancelled"] is True
    assert second["ok"] is True and second["cancelled"] is True
    assert second["operation_id"] == first["operation_id"]
    assert len(_rows(coord, "start_search")) == 2
    other = coord.store.command_rows("other-run", 5)
    assert len(other) == 1 and other[0]["status"] == "pending"
    with coord.store._lock:
        marks = coord.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind='leader_search_cancel'"
        ).fetchone()
    assert int(marks[0]) == 1


def test_e_reconnect_does_not_run_a_cancelled_command(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    agent, backend = _service(tmp_path, "pc2", coord, clock)
    calls, _original = _record(backend)
    first = coord.arm_leader_search()
    agent.transport.down = True
    assert agent.tick() is False
    assert coord.cancel_leader_search()["cancelled"] is True
    second = coord.arm_leader_search()
    assert second["duplicate"] is False
    assert second["operation_id"] != first["operation_id"]
    agent.transport.down = False
    assert agent.tick() is True and agent.tick() is True
    assert calls == ["start_search:" + second["operation_id"]]
    stored = {row["command_id"]: row for row in _rows(coord, "start_search")}
    assert stored[f"{first['operation_id']}-pc2"]["status"] == "failed"
    assert stored[f"{first['operation_id']}-pc2"]["result"]["detail"] == "отменено до клика"
    assert stored[f"{second['operation_id']}-pc2"]["result"]["detail"] == "click_sent"


def test_f_new_search_is_independent_of_the_stopped_one(tmp_path, monkeypatch):
    clock = Clock()
    _patch_sleep(monkeypatch)
    coord = _coord(tmp_path, clock)
    _ready(coord)
    pair = {}
    for agent_id in ("pc2", "pc3"):
        agent, backend = _service(tmp_path, agent_id, coord, clock)
        _latch(agent, clock.now)
        pair[agent_id] = (agent, backend)
    first = coord.arm_leader_search()
    assert coord.cancel_leader_search()["cancelled"] is True
    second = coord.arm_leader_search()
    assert second["duplicate"] is False and second["operation_id"] != first["operation_id"]
    for agent, _backend in pair.values():
        assert agent.tick() is True
    for agent, _backend in pair.values():
        assert agent.tick() is True
    for agent, backend in pair.values():
        clicks = [item for item in backend.events if isinstance(item, tuple)]
        assert clicks == [("click", clicks[0][1])]
        assert backend._operation == second["operation_id"]
        assert agent.session_stopped is True
    stored = {row["command_id"]: row for row in _rows(coord, "start_search")}
    for agent_id in ("pc2", "pc3"):
        assert stored[f"{first['operation_id']}-{agent_id}"]["result"]["detail"] == "отменено до клика"
        assert stored[f"{second['operation_id']}-{agent_id}"]["result"]["detail"] == "click_sent"


def test_g_stop_during_the_accepting_heartbeat_wins(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    _ready(coord)
    coord.arm_leader_search()
    for agent_id in AGENTS:
        _diag(coord, agent_id, screen="play_menu", match_id=_TICKET[0], steam=_TICKET[1])
    holder, backend = _service(tmp_path, "pc1", coord, clock)
    calls, _original = _record(backend)

    def confirm():
        return observation(
            "pc1", party=True, visual="PARTY_TWO_VISIBLE", screen="match_confirm",
            console_diag={
                "watching": True, "log": "available", "match_id": _TICKET[0],
                "server_steamid": _TICKET[1], "identified_at": "12/03 16:00:00",
            },
        )

    backend.observe = confirm
    holder._console_diag_view = lambda: ConsoleDiagView(
        watching=True, log="available", match_id=_TICKET[0],
        server_steamid=_TICKET[1], identified_at="12/03 16:00:00",
    )
    original = coord.handle_heartbeat

    def stop_after_response(payload):
        code, body = original(payload)
        screen = str((payload.get("observation") or {}).get("screen") or "")
        if screen == "match_confirm":
            coord.cancel_leader_search()
        return code, body

    coord.handle_heartbeat = stop_after_response
    assert holder.tick() is True
    assert calls == []
    assert holder.tick() is True
    assert calls == []
    assert holder.tick() is True
    assert len(_accepts(coord)) == 1
    assert _accepts(coord)[0]["status"] == "failed"
    stopped = coord.cancel_leader_search()
    assert stopped["ok"] is True and len(_accepts(coord)) == 1


def test_stop_stays_available_after_both_clicks_are_sent(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    _ready(coord)
    first = coord.arm_leader_search()
    for agent_id in ("pc2", "pc3"):
        assert coord.store.record_result(
            CommandResult(f"{first['operation_id']}-{agent_id}", ResultStatus.COMPLETED, detail="click_sent"),
            agent_id=agent_id, run_id="leader-search",
        )
    clicked = coord.status()["leader_search"]
    assert clicked["armed"] is True and clicked["ready"] is False
    assert clicked["message"] == "PC-02: Клик отправлен · PC-03: Клик отправлен"
    stopped = coord.cancel_leader_search()
    after = coord.status()["leader_search"]
    assert stopped["cancelled"] is True
    assert after["armed"] is False and after["ready"] is True
    repeated = coord.cancel_leader_search()
    assert repeated == {"ok": True, "cancelled": True, "operation_id": stopped["operation_id"]}
    assert coord.status()["leader_search"]["armed"] is False
    stored = _rows(coord, "start_search")
    assert len(stored) == 2
    assert {row["status"] for row in stored} == {"completed"}
    assert {row["result"]["detail"] for row in stored} == {"click_sent"}
    with coord.store._lock:
        marks = coord.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind='leader_search_cancel'"
        ).fetchone()
    assert int(marks[0]) == 1
    second = coord.arm_leader_search()
    assert second["duplicate"] is False and second["operation_id"] != first["operation_id"]
    restarted = coord.status()["leader_search"]
    assert restarted["armed"] is True and restarted["ready"] is False


def _sent(coord, operation_id: str) -> None:
    for agent_id in ("pc2", "pc3"):
        assert coord.store.record_result(
            CommandResult(f"{operation_id}-{agent_id}", ResultStatus.COMPLETED, detail="click_sent"),
            agent_id=agent_id, run_id="leader-search",
        )


def test_stop_before_the_click_does_not_send_cancel(tmp_path):
    coord = _coord(tmp_path, Clock())
    _ready(coord)
    coord.arm_leader_search()
    assert coord.cancel_leader_search()["cancelled"] is True
    assert _rows(coord, "cancel_search") == []


def test_stop_after_both_clicks_sends_one_cancel_to_each_leader(tmp_path):
    coord = _coord(tmp_path, Clock())
    _ready(coord)
    first = coord.arm_leader_search()
    _sent(coord, first["operation_id"])
    assert coord.cancel_leader_search()["cancelled"] is True
    issued = _rows(coord, "cancel_search")
    assert {row["agent_id"] for row in issued} == {"pc2", "pc3"}
    assert {row["command_id"] for row in issued} == {
        f"{first['operation_id']}-cancel-pc2", f"{first['operation_id']}-cancel-pc3",
    }
    for agent_id in ("pc2", "pc3"):
        body = _beat(coord, agent_id)
        found = [item for item in body["commands"] if item["type"] == "cancel_search"]
        assert [item["command_id"] for item in found] == [f"{first['operation_id']}-cancel-{agent_id}"]
    assert [item for item in _beat(coord, "pc1")["commands"] if item["type"] == "cancel_search"] == []
    assert coord.cancel_leader_search()["operation_id"] == first["operation_id"]
    assert len(_rows(coord, "cancel_search")) == 2
    with coord.store._lock:
        marks = coord.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind='leader_search_cancel'"
        ).fetchone()
    assert int(marks[0]) == 1


def test_latched_leader_presses_cancel_instead_of_only_moving(tmp_path, monkeypatch):
    pressed: list[tuple[int, int]] = []
    moved: list[tuple[int, int]] = []

    def click_client(hwnd, point, hold_sec: float = 0.0) -> None:
        pressed.append((int(point.x), int(point.y)))

    def move_client(hwnd, point) -> None:
        moved.append((int(point.x), int(point.y)))

    monkeypatch.setattr("modules.ui_nav.actions.click_client", click_client)
    monkeypatch.setattr("modules.ui_nav.actions.move_client", move_client)
    monkeypatch.setattr("modules.ui_nav.window.find_cs2_hwnd", lambda: 1)
    clock = Clock()
    coord = _coord(tmp_path, clock)
    agent, backend = _service(tmp_path, "pc2", coord, clock)
    _latch(agent, clock.now)
    agent._cancelled_leader_searches.add("search-x")

    def execute(cmd, ctx):
        assert ctx.cancel.is_set() is False
        return WindowsBackend.execute(backend, cmd, ctx)

    backend.inputs = SimpleNamespace(ui=lambda _name: nullcontext())
    backend._shot = lambda _name: None
    backend.observer.click_point = lambda name: (640, 430) if name == "cancel_search" else None
    backend.execute = execute
    command = Command(
        "search-x-cancel-pc2", "leader-search", "pc2", CommandType.CANCEL_SEARCH,
        {"operation_id": "search-x"}, issued_at=clock.now,
    )
    agent._accept(command, clock.now)
    agent.drain()
    ordinary = Command(
        "cycle-cancel-pc2", "cycle", "pc2", CommandType.CANCEL_SEARCH, {}, issued_at=clock.now,
    )
    agent._accept(ordinary, clock.now)
    agent.drain()
    assert moved == []
    assert pressed == [(640, 430)]
    stored = agent.journal.known(command.command_id)[1]
    assert stored.status is ResultStatus.UNCONFIRMED
    assert stored.reason == Reason.EFFECT_UNCONFIRMED.value
    assert stored.detail == "clicks issued; effect not observed"
    assert agent.journal.known(ordinary.command_id)[1].status is ResultStatus.FAILED
    assert agent.session_stopped is True


def test_click_client_presses_after_moving(monkeypatch):
    import win32api
    import win32con
    import win32gui

    order: list[tuple] = []
    monkeypatch.setattr(win32api, "SetCursorPos", lambda pos: order.append(("move", pos)))
    monkeypatch.setattr(win32api, "mouse_event", lambda flags, x, y: order.append(("press", flags)))
    monkeypatch.setattr(win32gui, "ClientToScreen", lambda hwnd, pt: (int(pt[0]), int(pt[1])))
    monkeypatch.setattr("modules.ui_nav.actions.focus_window", lambda hwnd: None)
    monkeypatch.setattr("modules.ui_nav.actions._require_live_hwnd", lambda hwnd: None)
    monkeypatch.setattr("modules.ui_nav.actions.time.sleep", lambda _seconds: None)
    from modules.ui_nav.actions import click_client
    from modules.ui_nav.coords import Point
    click_client(1, Point(640, 430))
    assert [item[0] for item in order] == ["move", "press", "press"]
    assert order[1][1] == win32con.MOUSEEVENTF_LEFTDOWN
    assert order[2][1] == win32con.MOUSEEVENTF_LEFTUP
    assert order[0][1] == (640, 430)


def test_latch_rejects_a_cancelled_search_and_keeps_ordinary_commands(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    agent, backend = _service(tmp_path, "pc2", coord, clock)
    calls, _original = _record(backend)
    _latch(agent, clock.now)
    agent._cancelled_leader_searches.add("search-old")
    old = Command(
        "search-old-accept-pc2", "leader-search", "pc2", CommandType.ACCEPT_MATCH,
        {"operation_id": "search-old"}, issued_at=clock.now,
    )
    current = Command(
        "search-new-accept-pc2", "leader-search", "pc2", CommandType.ACCEPT_MATCH,
        {"operation_id": "search-new"}, issued_at=clock.now,
    )
    ordinary = Command(
        "plain-accept-pc2", "other-run", "pc2", CommandType.ACCEPT_MATCH, {}, issued_at=clock.now,
    )
    for command in (old, current, ordinary):
        agent._accept(command, clock.now)
        agent.drain()
    assert calls.count("accept_match:search-new") == 1
    assert "accept_match:search-old" not in calls
    assert "accept_match:" not in calls
    assert agent.journal.known(old.command_id)[1].status is ResultStatus.FAILED
    assert agent.journal.known(ordinary.command_id)[1].status is ResultStatus.FAILED
    assert agent.journal.known(current.command_id)[1].status is ResultStatus.COMPLETED
    assert agent.session_stopped is True
