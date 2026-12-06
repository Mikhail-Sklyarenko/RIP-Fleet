"""The search timer is a separate heartbeat field. It does not reuse Screen.SEARCHING."""
from __future__ import annotations

import inspect
import json
from pathlib import Path

from PIL import Image

from core.wingman_fleet.coordinator import LEADER_SEARCH_RUN
from core.wingman_fleet.models import CommandResult, ResultStatus, Screen, to_dict
from core.wingman_fleet.run_fsm import RunState
from modules.fleet_agent.search_timer import (
    MIN_CHANGE, TIMER_BOX, SearchTimerWatch, digit_mask, mask_distance,
)
from modules.ui_nav.menu_labels import WINGMAN_BOXES, wingman_label_present
from panel.rip.lobbies_page import search_status_line
from tests.test_fleet_leader_search import AGENTS, TOKEN, Clock, _beat, _coord, _ready
from tests.test_fleet_lobby_snapshot import observation

ROOT = Path(__file__).parent / "fixtures" / "search_timer"


def _frame(name: str) -> Image.Image:
    image = Image.open(ROOT / name).convert("RGB")
    return image.resize((1280, 720), Image.Resampling.NEAREST)


def _brighter_bar(image: Image.Image) -> Image.Image:
    raw = bytearray(image.tobytes())
    for index in range(0, len(raw), 3):
        red, green, blue = raw[index], raw[index + 1], raw[index + 2]
        if green > red + 20 and green > blue and min(red, green, blue) < 165:
            raw[index] = min(255, red + 30)
            raw[index + 1] = min(255, green + 50)
            raw[index + 2] = min(255, blue + 20)
    return Image.frombytes("RGB", image.size, bytes(raw))


def test_attached_frames_confirm_only_when_the_digits_change():
    before, early, later = _frame("before.jpg"), _frame("timer-00-02.jpg"), _frame("timer-00-05.jpg")
    assert mask_distance(digit_mask(early), digit_mask(later)) >= MIN_CHANGE
    assert mask_distance(digit_mask(early), digit_mask(_brighter_bar(early))) < MIN_CHANGE
    watch = SearchTimerWatch()
    assert watch.read(before).confirmed is False
    assert watch.read(before).confirmed is False
    assert watch.read(early).confirmed is False
    assert watch.read(early).confirmed is False
    assert watch.read(_brighter_bar(early)).confirmed is False
    assert watch.read(later).confirmed is True
    assert watch.read(later).confirmed is True
    assert watch.read(before).confirmed is False


def test_repeat_after_confirmation_does_not_clear_and_a_gap_does_not_either():
    early, later = _frame("timer-00-02.jpg"), _frame("timer-00-05.jpg")
    watch = SearchTimerWatch()
    watch.read(early)
    assert watch.read(later).confirmed is True
    assert watch.read(later).present is True and watch.read(later).confirmed is True
    assert watch.read(None).confirmed is True
    assert watch.read(Image.new("RGB", (800, 600))).confirmed is True
    assert watch.read(_frame("before.jpg")).confirmed is False


def test_center_searching_banner_is_not_the_timer():
    banner = Image.new("RGB", (1280, 720), (8, 8, 8))
    left, top, right, bottom = WINGMAN_BOXES["searching"]
    for x in range(left, right):
        for y in range(top, bottom):
            banner.putpixel((x, y), (240, 240, 240))
    assert wingman_label_present(banner, "searching") is True
    assert SearchTimerWatch().read(banner).present is False
    assert TIMER_BOX[0] >= right and TIMER_BOX[1] + 20 < top
    source = inspect.getsource(__import__("core.wingman_fleet.run_fsm", fromlist=["run_fsm"]))
    source += inspect.getsource(__import__("core.wingman_fleet.pair_fsm", fromlist=["pair_fsm"]))
    assert "Screen.SEARCHING" in source
    assert Screen.SEARCHING.value == "searching"


def test_lobby_line_is_per_pc_and_separate_from_the_click_result(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    _ready(coord)
    armed = coord.arm_leader_search()
    waiting = coord.status()
    assert "клик запланирован" in waiting["leader_search"]["message"]
    assert "Поиск" not in waiting["leader_search"]["message"]
    assert {waiting["agents"][agent]["search_phase"] for agent in AGENTS} == {"Ожидаем подтверждения"}
    _timer(coord, "pc1", confirmed=True)
    _timer(coord, "pc4", confirmed=True)
    live = coord.status()
    assert live["agents"]["pc1"]["search_phase"] == "Поиск идёт"
    assert live["agents"]["pc4"]["search_phase"] == "Поиск идёт"
    assert live["agents"]["pc2"]["search_phase"] == "Ожидаем подтверждения"
    assert live["agents"]["pc3"]["search_phase"] == "Ожидаем подтверждения"
    for agent_id in ("pc2", "pc3"):
        assert coord.store.record_result(
            CommandResult(f"{armed['operation_id']}-{agent_id}", ResultStatus.COMPLETED, detail="click_sent"),
            agent_id=agent_id, run_id=LEADER_SEARCH_RUN,
        )
    clicked = coord.status()
    assert clicked["leader_search"]["message"] == "PC-02: Клик отправлен · PC-03: Клик отправлен"
    assert clicked["agents"]["pc1"]["search_phase"] == "Поиск идёт"
    line = search_status_line(clicked, "pc1", "pc2")
    assert line == "PC01: Поиск идёт     PC02: Ожидаем подтверждения"
    assert "Клик отправлен" not in line


def test_lost_timer_or_stale_frames_remove_the_indicator(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    _ready(coord)
    coord.arm_leader_search()
    _timer(coord, "pc2", confirmed=True)
    assert coord.status()["agents"]["pc2"]["search_phase"] == "Поиск идёт"
    _timer(coord, "pc2", confirmed=True, usable=False, present=False)
    assert coord.status()["agents"]["pc2"]["search_phase"] == "Поиск идёт"
    clock.now += 2.5
    _timer(coord, "pc2", confirmed=True, usable=False, present=False)
    assert coord.status()["agents"]["pc2"]["search_phase"] == ""
    _timer(coord, "pc3", confirmed=True)
    assert coord.status()["agents"]["pc3"]["search_phase"] == "Поиск идёт"
    _timer(coord, "pc3", confirmed=False, usable=True, present=False)
    assert coord.status()["agents"]["pc3"]["search_phase"] == ""
    assert coord.run is None or coord.run.state in (RunState.IDLE, RunState.STOPPED)


def test_search_timer_changes_are_logged_once(tmp_path):
    clock = Clock()
    coord = _coord(tmp_path, clock)
    _timer(coord, "pc2", confirmed=False, usable=False, present=False)
    assert _timer_log(coord) == []
    _timer(coord, "pc2", confirmed=False, usable=True, present=True)
    _timer(coord, "pc2", confirmed=False, usable=True, present=True)
    coord.status()
    _timer(coord, "pc2", confirmed=True)
    _timer(coord, "pc2", confirmed=True)
    assert coord.status()["agents"]["pc2"]["search_phase"] == "Поиск идёт"
    _timer(coord, "pc2", confirmed=False, usable=True, present=False)
    assert coord.status()["agents"]["pc2"]["search_phase"] == ""
    rows = _timer_log(coord)
    assert [row["agent_id"] for row in rows] == ["pc2", "pc2", "pc2"]
    assert [row["change"] for row in rows] == [
        {"usable": [False, True], "present": [False, True], "confirmed": [False, False]},
        {"usable": [True, True], "present": [True, True], "confirmed": [False, True]},
        {"usable": [True, True], "present": [True, False], "confirmed": [True, False]},
    ]
    assert all(isinstance(row["ts"], float) and row["ts"] > 0 for row in rows)
    assert rows[0]["ts"] <= rows[1]["ts"] <= rows[2]["ts"]

    def fail_event(*_args, **_kwargs):
        raise RuntimeError("log full")

    coord.store.event = fail_event
    _timer(coord, "pc2", confirmed=True)
    assert coord.status()["agents"]["pc2"]["search_phase"] == "Поиск идёт"


def _timer_log(coord) -> list[dict]:
    rows = coord.store.db.execute(
        "SELECT ts, agent_id, data_json FROM events WHERE kind='search_timer' ORDER BY id"
    ).fetchall()
    return [
        {"ts": row[0], "agent_id": row[1], "change": json.loads(row[2])}
        for row in rows
    ]


def _timer(coord, agent_id: str, *, confirmed: bool, usable: bool = True, present: bool = True) -> None:
    from tests.test_fleet_leader_search import _SEQUENCES

    _SEQUENCES[agent_id] = _SEQUENCES.get(agent_id, 0) + 1
    payload = json.loads(json.dumps(to_dict(observation(
        agent_id, sequence=_SEQUENCES[agent_id],
        search_timer={"usable": usable, "present": present, "confirmed": confirmed},
    ))))
    code, body = coord.handle_heartbeat({
        "token": TOKEN, "boot_id": agent_id, "cycle_protocol": 3, "observation": payload,
    })
    assert code == 200 and body["ok"] is True, body
