"""Invite start waits until the agent session is synced. Win32, Steam, and CS2 stay mocked."""
from __future__ import annotations

import threading
import time

from core.wingman_fleet.models import Observation
from modules.fleet_agent.lobby_invite import INVITE_CLICK, ROW_ANCHOR
from tests.test_wingman_fleet_foundation import _service

SECRET_CODE = "SECRET-CODE"
SECRET_TOKEN = "secret-token-value"
LEADER_STEAM = "76561198000000011"
FOLLOWER_STEAM = "76561197960287930"


class _Backend:
    def observe(self) -> Observation:
        return Observation("pc2", 1)

    def safe_stop(self, _why: str) -> None:
        return None

    def set_gameplay(self, _attempt: str) -> None:
        return None


class _Heart:
    def __init__(self, body: dict) -> None:
        self.body = body

    def heartbeat(self, _payload: dict) -> dict:
        return self.body


def _agent(tmp_path, body: dict, logs: list[str]):
    agent = _service(tmp_path, _Backend(), _Heart(body))
    agent.log = logs.append
    return agent


def _body(operation_id: str, run_id: str = "run-a") -> dict:
    return {
        "ok": True,
        "run_id": run_id,
        "server_time": 1.0,
        "invite_send": {
            "operation_id": operation_id,
            "leader_login": "leader",
            "follower_login": "follower",
            "leader_steam_id64": LEADER_STEAM,
            "follower_steam_id64": FOLLOWER_STEAM,
            "friend_code": SECRET_CODE,
            "token": SECRET_TOKEN,
        },
    }


def _sent(step: str = "INVITE_SENT", error: str = "") -> dict:
    return {"invite_step": step, "invite_error": error, "invite_clicked": step == "INVITE_SENT"}


def _wait(ready, seconds: float = 1.5) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ready():
            return True
        time.sleep(0.01)
    return False


def _secrets_absent(logs: list[str]) -> None:
    text = "\n".join(logs)
    assert SECRET_CODE not in text
    assert SECRET_TOKEN not in text
    assert LEADER_STEAM not in text
    assert FOLLOWER_STEAM not in text


def test_invite_coordinates_stay_on_the_measured_controls():
    assert ROW_ANCHOR == (535, 366)
    assert INVITE_CLICK == (615, 440)


def test_restored_link_syncs_before_the_invite_starts(tmp_path):
    logs: list[str] = []
    seen = []
    agent = _agent(tmp_path, _body("restore"), logs)
    agent.offline = True
    agent.cancel.set()
    agent.run_id = "run-a"
    agent.session_stopped = False

    def runner(bundle):
        seen.append((
            bundle["operation_id"], agent.offline, agent.cancel.is_set(),
            agent.run_id, agent.session_stopped,
        ))
        return _sent()

    agent._invite_runner = runner
    assert agent.tick() is True
    assert _wait(lambda: seen)
    assert seen == [("restore", False, False, "run-a", False)]
    assert _wait(lambda: agent._invite_desk()._done.get("restore", {}).get("invite_step") == "INVITE_SENT")
    _secrets_absent(logs)


def test_manual_invite_starts_after_the_link_returns_without_a_fleet_run(tmp_path):
    logs: list[str] = []
    seen = []
    agent = _agent(tmp_path, _body("manual", ""), logs)
    agent.offline = True
    agent.cancel.set()
    agent.run_id = ""
    agent.session_stopped = False

    def runner(bundle):
        seen.append((bundle["operation_id"], agent.offline, agent.cancel.is_set(), agent.run_id))
        return _sent()

    agent._invite_runner = runner
    assert agent.tick() is True
    assert _wait(lambda: seen == [("manual", False, False, "")])
    assert agent.session_stopped is False
    _secrets_absent(logs)


def test_run_change_is_applied_before_a_new_invite(tmp_path):
    logs: list[str] = []
    seen = []
    agent = _agent(tmp_path, _body("moved", "run-b"), logs)
    agent.offline = True
    agent.cancel.set()
    agent.run_id = "run-a"

    def runner(bundle):
        seen.append((bundle["operation_id"], agent.run_id, agent.offline, agent.cancel.is_set()))
        return _sent()

    agent._invite_runner = runner
    assert agent.tick() is True
    assert _wait(lambda: seen)
    assert seen == [("moved", "run-b", False, False)]
    _secrets_absent(logs)


def test_unconfirmed_attempt_allows_the_next_operation(tmp_path):
    logs: list[str] = []
    calls = []
    agent = _agent(tmp_path, _body("once"), logs)
    agent.run_id = "run-a"
    answers = {
        "once": {"invite_step": "INVITE_UNCONFIRMED", "invite_error": "нет", "invite_clicked": True},
        "twice": _sent(),
    }

    def runner(bundle):
        calls.append(bundle["operation_id"])
        return answers[bundle["operation_id"]]

    agent._invite_runner = runner
    assert agent.tick() is True
    assert _wait(lambda: agent._invite_desk()._done.get("once", {}).get("invite_step") == "INVITE_UNCONFIRMED")
    agent.transport.body = _body("twice")
    assert agent.tick() is True
    assert _wait(lambda: calls == ["once", "twice"])
    desk = agent._invite_desk()
    assert desk._done["once"]["invite_step"] == "INVITE_UNCONFIRMED"
    assert _wait(lambda: desk._done.get("twice", {}).get("invite_step") == "INVITE_SENT")
    _secrets_absent(logs)


def test_open_session_runs_one_new_invite(tmp_path):
    logs: list[str] = []
    calls = []
    agent = _agent(tmp_path, _body("steady"), logs)
    agent.run_id = "run-a"

    def runner(bundle):
        calls.append(bundle["operation_id"])
        return _sent()

    agent._invite_runner = runner
    assert agent.tick() is True
    assert _wait(lambda: calls == ["steady"])
    assert agent._invite_desk()._done["steady"]["invite_step"] == "INVITE_SENT"
    _secrets_absent(logs)


def test_latched_safe_stop_refuses_the_invite_and_stays_latched(tmp_path):
    logs: list[str] = []
    calls = []
    agent = _agent(tmp_path, _body("stopped"), logs)
    agent.run_id = "run-a"
    agent.session_stopped = True
    agent.cancel.set()
    agent._invite_runner = lambda _bundle: calls.append("ran") or _sent()
    assert agent.tick() is True
    assert _wait(lambda: agent._invite_desk()._done.get("stopped", {}).get("invite_step") == "FAILED")
    assert calls == []
    assert agent.session_stopped is True
    assert agent.cancel.is_set() is True
    text = "\n".join(logs)
    assert "offline=0" in text
    assert "cancel_set=1" in text
    assert "session_stopped=1" in text
    assert "run_id_present=1" in text
    assert "operation_id=stopped" in text
    _secrets_absent(logs)


def test_second_invite_does_not_start_while_the_first_is_running(tmp_path):
    logs: list[str] = []
    calls = []
    hold = threading.Event()
    entered = threading.Event()
    agent = _agent(tmp_path, _body("one"), logs)
    agent.run_id = "run-a"

    def runner(bundle):
        calls.append(bundle["operation_id"])
        entered.set()
        assert hold.wait(2)
        return _sent()

    agent._invite_runner = runner
    assert agent.tick() is True
    assert entered.wait(1)
    agent.transport.body = _body("two")
    assert agent.tick() is True
    pending = agent._invite_desk_unsent()
    assert pending["operation_id"] == "two"
    assert pending["invite_error"] == "На этом компьютере уже отправляется приглашение."
    assert calls == ["one"]
    hold.set()
    assert _wait(lambda: agent._invite_desk()._done.get("one", {}).get("invite_step") == "INVITE_SENT")
    _secrets_absent(logs)


def test_old_invite_stops_when_the_session_changes(tmp_path):
    logs: list[str] = []
    calls = []
    entered = threading.Event()
    agent = _agent(tmp_path, _body("old"), logs)
    agent.run_id = "run-a"

    def runner(bundle):
        calls.append(bundle["operation_id"])
        if bundle["operation_id"] != "old":
            return _sent()
        entered.set()
        binding = agent._invite_binding
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if agent._invite_binding_cancelled(*binding):
                return {
                    "invite_step": "FAILED",
                    "invite_error": "Отправка приглашения остановлена.",
                    "invite_clicked": False,
                }
            time.sleep(0.01)
        return _sent()

    agent._invite_runner = runner
    assert agent.tick() is True
    assert entered.wait(1)
    probe = agent._invite_cancelled("old")
    assert probe() is False
    agent._rotate_run("run-b")
    assert probe() is True
    assert _wait(lambda: agent._invite_desk()._running == "")
    assert agent._invite_desk()._done["old"]["invite_step"] == "FAILED"
    assert calls == ["old"]
    text = "\n".join(logs)
    assert "session_changed=1" in text
    assert "operation_id=old" in text
    assert "run_id_present=1" in text
    agent.transport.body = _body("fresh", "run-b")
    assert agent.tick() is True
    assert _wait(lambda: agent._invite_desk()._done.get("fresh", {}).get("invite_step") == "INVITE_SENT")
    assert calls == ["old", "fresh"]
    assert agent._invite_desk()._done["old"]["invite_step"] == "FAILED"
    _secrets_absent(logs)
