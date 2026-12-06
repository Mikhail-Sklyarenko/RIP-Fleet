"""Fail-closed lifecycle around the party-code path. Not a two-PC lobby trial."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from core.wingman_fleet.models import CommandResult, Identity, Link, Observation, ResultStatus, Screen
from core.wingman_fleet.pair_fsm import ActiveCommand, PairMachine, PairState
from core.wingman_fleet.reasons import Reason
from core.wingman_fleet.roster import FleetRoster
from modules.fleet_agent.host import FleetHost
from modules.fleet_agent.live import decide_party_invite
from panel.ui import PanelView
from tests.test_fleet_lobby_observation import _plan, _view
from tests.test_fleet_pair_code import FOLLOWER, LEADER, _obs


def test_lost_heartbeat_blocks_the_invite_and_ready():
    machine = PairMachine(_plan(), _plan().pairs[0])
    machine.ctx.state = PairState.LOBBY_INVITE
    leader = _view("pc1", LEADER, ("Alpha", "Bravo"), True)
    follower = _view("pc2", FOLLOWER, ("Alpha", "Bravo"), False)
    commands = machine.step(1, {"pc1": leader, "pc2": follower}, {"pc1": Link.OFFLINE, "pc2": Link.HEALTHY}, {})
    assert commands == []
    assert machine.state is PairState.WAITING


def test_safe_stop_and_unconfirmed_identity_do_not_click():
    stopped = decide_party_invite(
        _obs(), {"party_code": "AB12CD", "steam_id64": FOLLOWER},
        local_steam=LEADER, window_ok=True, input_busy=False, cancelled=True,
        ui_verified=True, already=False, search=None,
    )
    unknown = decide_party_invite(
        _obs(identity=Identity.UNCONFIRMED, steam_id64=""), {"party_code": "AB12CD", "steam_id64": FOLLOWER},
        local_steam=LEADER, window_ok=True, input_busy=False, cancelled=False,
        ui_verified=True, already=False, search={"steam_id64": FOLLOWER},
    )
    assert stopped.reason == Reason.OPERATOR_STOP.value and stopped.clicks == ()
    assert unknown.reason == Reason.IDENTITY_UNCONFIRMED.value and unknown.clicks == ()


def test_wrong_target_is_manual_and_not_retried():
    plan = _plan()
    machine = PairMachine(plan, plan.pairs[0])
    machine.ctx.state = PairState.LOBBY_INVITE
    machine.ctx.active = ActiveCommand("c1", "pc1", "invite", 0.0, "lobby_invite")
    result = CommandResult("c1", ResultStatus.FAILED, Reason.TARGET_UNCONFIRMED.value, "другой профиль")
    leader = _view("pc1", LEADER, ("Alpha",), True)
    follower = _view("pc2", FOLLOWER, ("Bravo",), False)
    commands = machine.step(
        1, {"pc1": leader, "pc2": follower}, {"pc1": Link.HEALTHY, "pc2": Link.HEALTHY}, {"c1": result},
    )
    assert commands == []
    assert machine.state is PairState.MANUAL


def test_restart_waits_for_the_old_thread_and_refuses_a_hung_one():
    host = FleetHost()
    started = []

    class Agent:
        agent_id = "pc1"

        def stop(self):
            self.stopped = True

        def shutdown(self):
            self.down = True

    agent = Agent()
    release = threading.Event()

    def run():
        release.wait(5)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    host.agent = agent
    host._thread = thread
    host.backend = SimpleNamespace(close=lambda: None)
    host.start_agent = lambda: started.append("new") or {"running": True, "agent_id": "pc1"}  # type: ignore[method-assign]
    release.set()
    assert host._restart_local_agent()["running"] is True
    assert started == ["new"]
    assert not thread.is_alive()

    hung = FleetHost()
    hung.agent = Agent()

    def stick():
        time.sleep(30)

    hung_thread = threading.Thread(target=stick, daemon=True)
    hung_thread.start()
    hung._thread = hung_thread
    hung.start_agent = lambda: started.append("hung")  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="не завершился"):
        hung._restart_local_agent()
    assert "hung" not in started
    assert hung.agent is not None


def test_https_agent_is_refused_before_a_backend_exists(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    created = []

    class Backend:
        def __init__(self, **_kwargs):
            created.append("backend")

    monkeypatch.setattr("modules.fleet_agent.host.WindowsBackend", Backend)
    cfg = SimpleNamespace(
        wingman_fleet_transport="secure_lan", wingman_fleet_token="t" * 32,
        wingman_fleet_agent_id="pc1", wingman_fleet_expected_steamid64=LEADER,
        wingman_fleet_url="https://127.0.0.1:8791", wingman_fleet_tls_ca=str(tmp_path / "missing.pem"),
        wingman_fleet_tls_cert="", wingman_fleet_tls_key="", wingman_fleet_port=8791,
    )
    monkeypatch.setattr("modules.fleet_agent.host.load_config", lambda: cfg)
    with pytest.raises(RuntimeError, match="CA"):
        FleetHost().start_agent()
    assert created == []
    cfg.wingman_fleet_url = "http://127.0.0.1:8791"
    with pytest.raises(RuntimeError, match="https"):
        FleetHost().start_agent()
    assert created == []


def test_failed_save_does_not_start_services(tmp_path):
    started = []

    class Ctrl:
        def append_log(self, _text):
            return None

        def start_fleet_agent(self):
            started.append("agent")

        def start_fleet_coordinator(self):
            started.append("coordinator")

        def save_config_from_ui(self, _updates):
            raise AssertionError("config")

        def save_fleet_slots_atomic(self, _slots, _method=""):
            raise AssertionError("slots")

    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    try:
        view = SimpleNamespace(
            ctrl=Ctrl(),
            _fleet_slots={},
            _vars={
                "wingman_fleet_transport": tk.StringVar(master=root, value="secure_lan"),
                "wingman_fleet_role": tk.StringVar(master=root, value="coordinator"),
                "wingman_fleet_port": tk.StringVar(master=root, value="8790"),
                "wingman_fleet_url": tk.StringVar(master=root, value="http://127.0.0.1:8790"),
                "wingman_fleet_tls_ca": tk.StringVar(master=root, value=""),
                "wingman_fleet_tls_cert": tk.StringVar(master=root, value=""),
                "wingman_fleet_tls_key": tk.StringVar(master=root, value=""),
                "wingman_fleet_token": tk.StringVar(master=root, value=""),
                "wingman_fleet_agent_id": tk.StringVar(master=root, value="pc1"),
                "wingman_fleet_expected_steamid64": tk.StringVar(master=root, value=""),
                "wingman_fleet_autostart": tk.IntVar(master=root, value=0),
            },
        )
        assert PanelView._save_fleet(view) is False
        PanelView._fleet_start_agent(view)
        PanelView._fleet_start_coordinator(view)
        assert started == []
        view._vars["wingman_fleet_port"].set("nope")
        assert PanelView._save_fleet(view) is False
        view._vars["wingman_fleet_port"].set("8790")
        view._vars["wingman_fleet_role"].set("nope")
        assert PanelView._save_fleet(view) is False
    finally:
        root.destroy()


def test_slot_error_does_not_replace_a_saved_roster(tmp_path, monkeypatch):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    from panel.controller import PanelController
    controller = PanelController(None, test_mode=True)
    roster = FleetRoster(token="t" * 32)
    roster.set_slot(1, agent_id="pc1", steam_id64=LEADER, display_name="Alpha", party_code="KEEPME")
    controller._fleet().save_roster(roster)
    with pytest.raises(Exception):
        controller.save_fleet_slots_atomic({
            1: {"agent_id": "pc1", "steam_id64": "bad", "display_name": "Alpha", "friend_code": "", "party_code": "NEW"},
        })
    kept = controller._fleet().roster()
    assert kept.slots[1]["party_code"] == "KEEPME"
    assert kept.slots[1]["steam_id64"] == LEADER


def test_old_process_generation_drops_lobby_evidence():
    from modules.fleet_agent.observe import read_lobby
    from PIL import Image
    image = Image.new("RGB", (4, 4), (20, 20, 20))
    spec = {"lobby_sensor": {"verified": True, "regions": ["members"]}}
    assert read_lobby(spec, image, process_token="2", previous_token="1").members == ()
