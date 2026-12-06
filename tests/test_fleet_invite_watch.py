"""Passive invite watch. These tests do not click CS2 or claim a live lobby."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw

from core.wingman_fleet.models import (
    INVITE_TTL_SEC, Command, CommandType, Identity, InviteSight, InviteStatus, Observation, ResultStatus,
    Screen, to_dict,
)
from core.wingman_fleet.reasons import Reason
from modules.fleet_agent.invite_capture import ClientGrab, ProcessIdentity, capture_client_area, visibility_reason
from modules.fleet_agent.invite_watch import InviteSample, InviteWatch, WatchSettings, watch_settings
from modules.fleet_agent.live import decide_accept_invite
from modules.fleet_agent.observe import InviteHold, InviteSensorReport, fold_invite

LEADER = "76561197960265729"
FOLLOWER = "76561197960265730"


def _menu() -> Image.Image:
    image = Image.new("RGB", (1280, 720), (28, 32, 36))
    draw = ImageDraw.Draw(image)
    for y in range(0, 720, 40):
        draw.rectangle((0, y, 1279, y + 8), fill=(70, 74, 80))
    return image


def _card(box: tuple[int, int, int, int]) -> Image.Image:
    image = _menu()
    draw = ImageDraw.Draw(image)
    draw.rectangle(box, fill=(36, 150, 48))
    left, top, right, bottom = box
    for y in range(top + 4, bottom, 4):
        draw.line((left + 2, y, right - 2, y), fill=(18, 40, 22))
    return image


def _identity(pid="12608", started="2026-10-16T12:14:55.006161Z", running=True, reliable=True):
    return ProcessIdentity(running=running, pid=pid, started=started, reliable=reliable)


def _watch(tmp_path, grab, identity=None, **settings):
    options = dict(enabled=True, interval_sec=1.0, save_frames=False, frame_ttl_sec=3600.0, log_lines=400)
    options.update(settings)
    return InviteWatch(
        agent_id="pc2", computer="PC-02", log_dir=tmp_path, settings=WatchSettings(**options),
        grab=grab, identity=identity or (lambda: _identity()), clock=lambda: 10.0, wall=lambda: 1_700_000_000.0,
    )


def _fold(hold, report, **kw):
    options = dict(
        now=10.0, agent_id="pc2", assigned_steam_id64=FOLLOWER, local_steam_id64=FOLLOWER,
        process_token="12608|2026-10-16T12:14:55.006161Z", previous_token="12608|2026-10-16T12:14:55.006161Z",
        previous_steam_id64=FOLLOWER, session_id="s", cs2_running=True, calibrated=True,
    )
    options.update(kw)
    return fold_invite(hold, report, **options)


class _Gui:
    def __init__(self, *, iconic=False, visible=True, rect=(0, 0, 1280, 720), origin=(10, 20), top=7):
        self.iconic, self.visible, self.rect, self.origin, self.top = iconic, visible, rect, origin, top
        self.calls: list[str] = []

    def IsIconic(self, _hwnd):
        self.calls.append("IsIconic")
        return self.iconic

    def IsWindowVisible(self, _hwnd):
        return self.visible

    def GetClientRect(self, _hwnd):
        self.calls.append("GetClientRect")
        return self.rect

    def ClientToScreen(self, _hwnd, point):
        self.calls.append("ClientToScreen")
        return self.origin

    def WindowFromPoint(self, _point):
        return self.top

    def GetAncestor(self, hwnd, _flag):
        return hwnd


def test_client_area_uses_client_rect_and_refuses_a_stretched_grab():
    gui = _Gui()
    seen = []

    def grab(bbox):
        seen.append(bbox)
        return Image.new("RGB", (1280, 720), (30, 40, 50))

    shot = capture_client_area(7, gui=gui, grab=grab)
    assert "GetClientRect" in gui.calls and "ClientToScreen" in gui.calls
    assert "GetWindowRect" not in gui.calls
    assert seen == [(10, 20, 1290, 740)]
    assert shot.reason == "" and shot.image.size == (1280, 720)

    def wrong(bbox):
        return Image.new("RGB", (1296, 759), (30, 40, 50))

    mismatched = capture_client_area(7, gui=gui, grab=wrong)
    assert mismatched.reason == "scale_mismatch" and mismatched.image is None
    assert visibility_reason(iconic=True, visible=True, width=1280, height=720, origin_x=0, covered=False) == "window_minimized"
    covered = _Gui(top=99)
    assert capture_client_area(7, gui=covered, grab=grab).reason == "window_occluded"


def test_watch_uses_the_existing_detector_and_records_diagnostics(tmp_path):
    frames = [_card((1238, 1, 1279, 95))]
    watch = _watch(tmp_path, lambda: ClientGrab(frames[0], "", 1280, 720))
    sample = watch.poll_once()
    assert sample.state == "COMPACT_INVITE_HINT"
    assert sample.box == (1238, 1, 1279, 95)
    assert sample.pid == "12608" and sample.started.startswith("2026-10-16T12:14:55")
    assert sample.report().sender_steam_id64 == ""
    hold, emit = _fold(None, sample.report())
    assert emit is True and hold.sight.status is InviteStatus.UI_HINT
    assert hold.sight.verified_sender == "" and hold.sight.sender_steam_id64 == ""
    lines = (tmp_path / "invite_sensor.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["state"] == "COMPACT_INVITE_HINT" and row["source"] == "cs2_client_area"
    assert "png" not in row and list(tmp_path.glob("*.png")) == []
    watch.poll_once()
    assert len((tmp_path / "invite_sensor.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_periodic_watch_stops_cleanly(tmp_path):
    count = {"n": 0}

    def grab():
        count["n"] += 1
        return ClientGrab(_menu(), "", 1280, 720)

    watch = _watch(tmp_path, grab, interval_sec=0.05)
    watch.start()
    deadline = time.monotonic() + 2.0
    while count["n"] < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert watch.stop() is True
    seen = count["n"]
    assert seen >= 2
    time.sleep(0.2)
    assert count["n"] == seen


def test_one_capture_at_a_time(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}

    def grab():
        calls["n"] += 1
        entered.set()
        release.wait(2)
        return ClientGrab(_menu(), "", 1280, 720)

    watch = _watch(tmp_path, grab)
    first = threading.Thread(target=watch.poll_once)
    first.start()
    assert entered.wait(1)
    second = watch.poll_once()
    assert second.reason == "capture_busy"
    assert calls["n"] == 1
    release.set()
    first.join(2)


def test_bad_window_and_bad_size_stay_unknown(tmp_path):
    missing = _watch(tmp_path, lambda: ClientGrab(None, "window_minimized", 0, 0)).poll_once()
    assert missing.state == "UNKNOWN" and missing.reason == "window_minimized"
    assert missing.report().available is False
    odd = _watch(tmp_path / "odd", lambda: ClientGrab(Image.new("RGB", (800, 600), (20, 30, 40)), "", 800, 600))
    sample = odd.poll_once()
    assert sample.state == "UNKNOWN" and sample.reason == "uncalibrated_resolution"
    black = _watch(tmp_path / "black", lambda: ClientGrab(Image.new("RGB", (1280, 720)), "", 1280, 720)).poll_once()
    assert black.state == "UNKNOWN" and black.reason == "capture_unusable"
    hint, _emit = _fold(None, _watch(tmp_path / "hint", lambda: ClientGrab(_card((1238, 1, 1279, 95)), "", 1280, 720)).poll_once().report())
    kept, emit = _fold(hint, black.report(), now=11.0)
    assert emit is False and kept.sight.status is InviteStatus.UI_HINT
    expired, emit = _fold(kept, black.report(), now=11.0 + INVITE_TTL_SEC + 1, calibrated=False)
    assert emit is True and expired.sight.verified_sender == ""


def test_pid_and_start_time_changes_drop_the_previous_process(tmp_path):
    sample = _watch(tmp_path, lambda: ClientGrab(_card((1067, 1, 1249, 95)), "", 1280, 720)).poll_once()
    assert sample.state == "EXPANDED_INVITE_HINT"
    hold, _emit = _fold(None, sample.report())
    missed = InviteSensorReport(available=False, source="cs2_invite_visual", source_ok=False)
    restarted, emit = _fold(
        hold, missed, now=12.0, process_token="15756|2026-10-16T13:11:25.271272Z",
        previous_token=sample.token, session_id="new",
    )
    assert emit is True and restarted.sight.event == "process_changed"
    assert restarted.sight.verified_sender == ""
    same_pid, emit = _fold(
        hold, missed, now=12.0, process_token="12608|2026-10-16T13:11:25.271272Z",
        previous_token=sample.token,
    )
    assert emit is True and same_pid.sight.event == "process_changed"
    assert same_pid.sight.sender_steam_id64 == ""
    stopped = _watch(
        tmp_path / "off", lambda: ClientGrab(_menu(), "", 1280, 720),
        identity=lambda: _identity(pid="", started="", running=False),
    ).poll_once()
    assert stopped.reason == "session_closed" and stopped.report().available is False


def test_a_hint_is_not_a_steam_id_and_does_not_click():
    sight = InviteSight(
        status=InviteStatus.UI_HINT, source="cs2_invite_visual", event="ui_hint",
        visual_state="COMPACT_INVITE_HINT", visual_box=(1238, 1, 1279, 95),
    )
    obs = Observation(
        "pc2", 1, steam_running=True, cs2_running=True, steam_id64=FOLLOWER, identity=Identity.STEAM_LOCAL,
        screen=Screen.MAIN_MENU, invite=sight,
    )
    action = decide_accept_invite(
        obs, {"steam_id64": LEADER}, local_steam=FOLLOWER, window_ok=True, input_busy=False,
        cancelled=False, ui_verified=True, already=False,
    )
    assert action.clicks == ()
    assert action.reason == Reason.INVITE_NOT_RECEIVED.value
    assert obs.invite.verified_sender == ""
    for name in ("invite_watch.py", "invite_capture.py"):
        text = Path("modules/fleet_agent", name).read_text(encoding="utf-8")
        for banned in ("click_client", "SendInput", "focus_window", "start_search", "roster_ok"):
            assert banned not in text


def test_saved_frames_expire_and_are_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("CS2_INVITE_SENSOR_ENABLED", raising=False)
    monkeypatch.delenv("CS2_INVITE_SENSOR_SAVE_FRAMES", raising=False)
    assert watch_settings().enabled is False and watch_settings().save_frames is False
    monkeypatch.setenv("CS2_INVITE_SENSOR_ENABLED", "true")
    monkeypatch.setenv("CS2_INVITE_SENSOR_INTERVAL_SEC", "2")
    assert watch_settings().enabled is True and watch_settings().interval_sec == 2.0
    watch = _watch(tmp_path, lambda: ClientGrab(_menu(), "", 1280, 720), save_frames=True, frame_ttl_sec=60.0)
    watch.poll_once()
    frames = list(tmp_path.glob("invite_frame_*.png"))
    assert len(frames) == 1
    old = frames[0].stat().st_mtime
    frames[0].touch()
    import os
    os.utime(frames[0], (old - 120, old - 120))
    watch._wall = time.time
    watch._expire_frames()
    assert list(tmp_path.glob("invite_frame_*.png")) == []


def test_coordinator_shows_the_hint_without_a_sender(tmp_path):
    from core.wingman_fleet.coordinator import Coordinator
    from core.wingman_fleet.store import FleetStore
    store = FleetStore(tmp_path / "coord.db")
    try:
        coord = Coordinator(store, token="t" * 32, clock=lambda: 50.0)
        sight = InviteSight(
            status=InviteStatus.UI_HINT, agent_id="pc2", source="cs2_invite_visual", source_ok=False,
            event="ui_hint", visual_state="EXPANDED_INVITE_HINT", visual_box=(1067, 1, 1249, 95),
            visual_evidence=("expanded_invite_hint",), visual_reason="green_panel_shape",
            process_token="12608|2026-10-16T12:14:55.006161Z",
        )
        obs = Observation("pc2", 1, cs2_running=True, invite=sight)
        code, body = coord.handle_heartbeat({
            "token": "t" * 32, "boot_id": "boot", "computer": "PC-02", "observation": to_dict(obs),
        })
        assert code == 200 and body["ok"] is True
        agent = coord.status()["agents"]["pc2"]
        assert agent["invite_visual_state"] == "EXPANDED_INVITE_HINT"
        assert agent["invite_from"] == ""
        assert agent["invite_status"] == "ui_hint"
        assert agent["invite_visual_box"] == [1067, 1, 1249, 95]
    finally:
        store.close()


def test_disabled_watch_does_not_replace_backend_observation(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CS2_INVITE_SENSOR_ENABLED", raising=False)
    from config.loader import ensure_config
    ensure_config()
    monkeypatch.setattr("modules.fleet_agent.live.steam_running", lambda: True)
    monkeypatch.setattr(
        "modules.fleet_agent.live.probe_cs2_process",
        lambda: __import__("modules.fleet_agent.processes", fromlist=["Cs2ProcessProbe"]).Cs2ProcessProbe(True, "4242"),
    )
    from modules.fleet_agent.identity import SteamIdentity
    from modules.fleet_agent.live import WindowsBackend
    backend = WindowsBackend(agent_id="pc2", expected_steam_id64=FOLLOWER, capture=lambda: Image.new("RGB", (8, 8)))
    try:
        backend.start_invite_watch()
        assert backend._invite_watch is None
        backend.identity.probe = lambda **_kwargs: SteamIdentity(Identity.STEAM_LOCAL, FOLLOWER)
        backend._process_seen = "4242"
        backend._invite_session = "4242:1"
        backend._invite_steam_seen = FOLLOWER
        backend._invite_hold = InviteHold(InviteSight(
            status=InviteStatus.INVITE_VERIFIED, agent_id="pc2", assigned_steam_id64=FOLLOWER,
            local_steam_id64=FOLLOWER, process_token="4242", session_id="4242:1",
            observed_age_sec=0.0, source="lab", source_ok=True, event="invite_verified",
            sender_steam_id64=LEADER,
        ), backend.clock())
        seen = backend.observe()
        assert seen.invite.verified_sender == LEADER
        assert seen.invite.visual_state == ""
    finally:
        backend.close()


def test_an_active_watch_feeds_observe_without_a_second_detector(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    from config.loader import ensure_config
    ensure_config()
    monkeypatch.setattr("modules.fleet_agent.live.steam_running", lambda: True)
    monkeypatch.setattr(
        "modules.fleet_agent.live.probe_cs2_process",
        lambda: __import__("modules.fleet_agent.processes", fromlist=["Cs2ProcessProbe"]).Cs2ProcessProbe(True, "12608"),
    )
    from modules.fleet_agent.identity import SteamIdentity
    from modules.fleet_agent.live import WindowsBackend
    backend = WindowsBackend(agent_id="pc2", expected_steam_id64=FOLLOWER, capture=lambda: Image.new("RGB", (8, 8)))
    try:
        backend.identity.probe = lambda **_kwargs: SteamIdentity(Identity.STEAM_LOCAL, FOLLOWER)
        sample = InviteSample(
            "COMPACT_INVITE_HINT", "green_panel_shape", (1238, 1, 1279, 95), ("compact_invite_hint",),
            "12608|2026-10-16T12:14:55.006161Z", "12608", "2026-10-16T12:14:55.006161Z",
            True, True, "cs2_client_area", backend.clock(), 1280, 720,
        )
        backend._invite_watch = type("Watch", (), {"active": True, "snapshot": lambda self: sample, "stop": lambda self: True})()
        seen = backend.observe()
        assert seen.invite.visual_state == "COMPACT_INVITE_HINT"
        assert seen.invite.sender_steam_id64 == ""
        assert seen.invite.verified_sender == ""
        assert seen.invite.process_token.endswith("2026-10-16T12:14:55.006161Z")
        failed = InviteSample(
            "UNKNOWN", "capture_unusable", None, ("capture_unusable",), sample.token, "12608",
            sample.started, True, True, "cs2_client_area", backend.clock(), 1280, 720,
        )
        backend._invite_watch = type("Watch", (), {"active": True, "snapshot": lambda self: failed, "stop": lambda self: True})()
        kept = backend.observe()
        assert kept.invite.status is InviteStatus.UI_HINT
        assert kept.invite.visual_state == "COMPACT_INVITE_HINT"
    finally:
        backend.close()


def test_agent_shutdown_stops_the_watch(tmp_path):
    from modules.fleet_agent.journal import CommandJournal
    from modules.fleet_agent.service import AgentService

    class Backend:
        def __init__(self):
            self.started = 0
            self.stopped = 0

        def start_invite_watch(self):
            self.started += 1

        def stop_invite_watch(self):
            self.stopped += 1

        def observe(self):
            return Observation("pc2", 0)

        def set_gameplay(self, *_args, **_kwargs):
            return None

        def safe_stop(self, *_args, **_kwargs):
            return None

    class Transport:
        def heartbeat(self, _payload):
            return {"ok": True, "commands": [], "server_time": 1.0}

    backend = Backend()
    agent = AgentService(
        "pc2", backend, Transport(), CommandJournal(tmp_path / "agent.journal"),
        token="t" * 32, build_version="b", resource_manifest="m",
    )
    worker = threading.Thread(target=lambda: agent.run_forever(0.05), daemon=True)
    worker.start()
    deadline = time.monotonic() + 2.0
    while backend.started == 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    agent.stop()
    worker.join(2)
    assert backend.started == 1 and backend.stopped == 1
    assert not worker.is_alive()


def test_observer_lines_use_the_real_sample_and_stay_quiet_by_default(tmp_path, monkeypatch, capsys):
    from modules.fleet_agent.invite_watch import announce_sample, observer_test_enabled
    monkeypatch.delenv("CS2_INVITE_OBSERVER_TEST", raising=False)
    assert observer_test_enabled() is False
    sample = _watch(tmp_path, lambda: ClientGrab(_menu(), "", 1280, 720)).poll_once()
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("CS2_INVITE_OBSERVER_TEST", "true")
    announce_sample(sample)
    text = capsys.readouterr().out
    assert "INVITE SENSOR: ENABLED" in text
    assert "CS2 PROCESS DETECTED" in text
    assert "CS2 PID: 12608" in text
    assert "WINDOW CLIENT SIZE: 1280x720" in text
    assert "CURRENT STATE: NO_INVITE_OBSERVED" in text
    hidden = _watch(tmp_path / "gone", lambda: ClientGrab(None, "window_missing", 0, 0)).poll_once()
    text = capsys.readouterr().out
    assert "CS2 PROCESS DETECTED" in text
    assert "WINDOW CLIENT: window_missing" in text
    assert "CURRENT STATE: UNKNOWN" in text
    assert "WINDOW CLIENT SIZE:" not in text
    stopped = _watch(
        tmp_path / "off", lambda: ClientGrab(_menu(), "", 1280, 720),
        identity=lambda: _identity(pid="", started="", running=False),
    ).poll_once()
    stopped_text = capsys.readouterr().out
    assert stopped.reason == "session_closed"
    assert "CS2 PROCESS NOT DETECTED" in stopped_text
    assert "1280x720" not in stopped_text


def test_observer_test_refuses_game_commands(monkeypatch, tmp_path):
    from modules.fleet_agent.journal import CommandJournal
    from modules.fleet_agent.service import AgentService, observer_test_enabled

    class Backend:
        def __init__(self):
            self.executed: list[str] = []

        def execute(self, cmd, _ctx):
            self.executed.append(cmd.type.value)
            from core.wingman_fleet.models import CommandResult
            return CommandResult(cmd.command_id, ResultStatus.COMPLETED)

        def set_gameplay(self, *_args, **_kwargs):
            return None

        def safe_stop(self, *_args, **_kwargs):
            return None

        def observe(self):
            return Observation("pc2", 0)

    class Transport:
        def heartbeat(self, _payload):
            return {"ok": True, "commands": [], "server_time": 1.0}

    monkeypatch.setenv("CS2_INVITE_OBSERVER_TEST", "true")
    assert observer_test_enabled() is True
    backend = Backend()
    agent = AgentService(
        "pc2", backend, Transport(), CommandJournal(tmp_path / "agent.journal"),
        token="t" * 32, build_version="b", resource_manifest="m",
    )
    for kind in (CommandType.ACCEPT_INVITE, CommandType.INVITE, CommandType.START_SEARCH, CommandType.RESTART_CS2):
        cmd = Command(kind.value, "run", "pc2", kind)
        assert agent.journal.begin(cmd) is True
        agent._run(cmd)
        state, result = agent.journal.known(cmd.command_id)
        assert state == "done"
        assert result is not None and result.status is ResultStatus.FAILED
        assert "read-only" in result.detail
    assert backend.executed == []
    stop = Command("safe", "run", "pc2", CommandType.SAFE_STOP)
    assert agent.journal.begin(stop) is True
    agent._run(stop)
    assert backend.executed == ["safe_stop"]


def test_a_new_watch_does_not_keep_the_previous_agent(tmp_path):
    first = _watch(tmp_path, lambda: ClientGrab(_card((1238, 1, 1279, 95)), "", 1280, 720))
    assert first.poll_once().state == "COMPACT_INVITE_HINT"
    second = _watch(tmp_path / "next", lambda: ClientGrab(None, "window_missing", 0, 0))
    assert second.snapshot() is None
    assert second.poll_once().reason == "window_missing"
