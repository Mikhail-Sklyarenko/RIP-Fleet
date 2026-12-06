"""Background invite watch. One capture at a time, off unless the env flag is set.

The watch calls ``detect_invite_frame``. It does not click, focus a window, or
send the picture to the coordinator. A hint never becomes a SteamID64.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from modules.fleet_agent.invite_visual import detect_invite_frame
from modules.fleet_agent.observe import InviteSensorReport

_TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class WatchSettings:
    enabled: bool = False
    interval_sec: float = 1.0
    save_frames: bool = False
    frame_ttl_sec: float = 3600.0
    log_lines: int = 400


def observer_test_enabled() -> bool:
    return os.environ.get("CS2_INVITE_OBSERVER_TEST", "").strip().lower() in _TRUE


def announce_sample(sample: "InviteSample") -> None:
    """Print one real observation. Nothing here is a placeholder."""
    if not observer_test_enabled():
        return
    print("INVITE SENSOR: ENABLED", flush=True)
    if sample.running is True and sample.pid:
        print("CS2 PROCESS DETECTED", flush=True)
        print(f"CS2 PID: {sample.pid}", flush=True)
        if sample.started:
            print(f"CS2 STARTED: {sample.started}", flush=True)
    else:
        print("CS2 PROCESS NOT DETECTED", flush=True)
    if sample.width > 0 and sample.height > 0:
        print(f"WINDOW CLIENT SIZE: {sample.width}x{sample.height}", flush=True)
    if sample.reason:
        print(f"WINDOW CLIENT: {sample.reason}", flush=True)
    print(f"CURRENT STATE: {sample.state}", flush=True)


def watch_settings() -> WatchSettings:
    enabled = os.environ.get("CS2_INVITE_SENSOR_ENABLED", "").strip().lower() in _TRUE
    try:
        interval = float(os.environ.get("CS2_INVITE_SENSOR_INTERVAL_SEC", "1") or "1")
    except ValueError:
        interval = 1.0
    interval = min(30.0, max(0.2, interval))
    save = os.environ.get("CS2_INVITE_SENSOR_SAVE_FRAMES", "").strip().lower() in _TRUE
    try:
        ttl = float(os.environ.get("CS2_INVITE_SENSOR_FRAME_TTL_SEC", "3600") or "3600")
    except ValueError:
        ttl = 3600.0
    return WatchSettings(enabled=enabled, interval_sec=interval, save_frames=save, frame_ttl_sec=max(60.0, ttl))


@dataclass(frozen=True)
class InviteSample:
    state: str
    reason: str
    box: tuple[int, int, int, int] | None
    evidence: tuple[str, ...]
    token: str
    pid: str
    started: str
    running: bool | None
    reliable: bool
    source: str
    observed_mono: float
    width: int
    height: int
    error: str = ""

    def report(self) -> InviteSensorReport:
        if not self.reliable or self.running is False or self.state == "UNKNOWN":
            return InviteSensorReport(
                available=False, source="cs2_invite_visual", source_ok=False,
                frame_key=self.reason or self.state or "sensor_unavailable",
            )
        if self.state == "NO_INVITE_OBSERVED":
            return InviteSensorReport(
                available=True, present=False, source="cs2_invite_visual", source_ok=True,
                frame_key=self.state,
            )
        if self.state in {"COMPACT_INVITE_HINT", "EXPANDED_INVITE_HINT"}:
            return InviteSensorReport(
                available=True, present=True, sender_steam_id64="", source="cs2_invite_visual",
                source_ok=False, frame_key=self.state,
            )
        return InviteSensorReport(
            available=False, source="cs2_invite_visual", source_ok=False, frame_key="unknown_state",
        )


class InviteWatch:
    def __init__(self, *, agent_id: str, computer: str, log_dir: Path, settings: WatchSettings,
                 grab, identity, clock=time.monotonic, wall=time.time, capture_lock: threading.Lock | None = None):
        self.agent_id = agent_id
        self.computer = computer
        self.log_dir = Path(log_dir)
        self.settings = settings
        self._grab = grab
        self._identity = identity
        self._clock = clock
        self._wall = wall
        self._capture_lock = capture_lock or threading.Lock()
        self._state = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sample: InviteSample | None = None
        self._logged = ""

    @property
    def active(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._stop.is_set()

    def snapshot(self) -> InviteSample | None:
        with self._state:
            sample = self._sample
        if sample is None:
            return None
        age = self._clock() - sample.observed_mono
        if age > max(self.settings.interval_sec * 3, 15.0):
            return InviteSample(
                "UNKNOWN", "sensor_stale", None, ("sensor_stale",), sample.token, sample.pid,
                sample.started, sample.running, False, sample.source, sample.observed_mono,
                sample.width, sample.height, "sensor_stale",
            )
        return sample

    def start(self) -> None:
        if self.active:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="fleet-invite-watch", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> bool:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        return thread is None or not thread.is_alive()

    def poll_once(self) -> InviteSample:
        if not self._capture_lock.acquire(blocking=False):
            current = self.snapshot()
            if current is not None:
                return current
            return self._unavailable("capture_busy")
        try:
            sample = self._read()
        finally:
            self._capture_lock.release()
        with self._state:
            self._sample = sample
        self._record(sample)
        return sample

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                with self._state:
                    self._sample = self._unavailable("capture_failed")
            if self._stop.wait(self.settings.interval_sec):
                return

    def _read(self) -> InviteSample:
        try:
            identity = self._identity()
        except Exception:
            return self._unavailable("process_unobserved")
        token = getattr(identity, "token", "") or ""
        pid = getattr(identity, "pid", "") or ""
        started = getattr(identity, "started", "") or ""
        running = getattr(identity, "running", None)
        reliable = bool(getattr(identity, "reliable", False))
        if not reliable:
            return self._sample_for("UNKNOWN", "process_unobserved", None, (), token, pid, started, running, False, 0, 0)
        if running is False:
            return self._sample_for("UNKNOWN", "session_closed", None, ("session_closed",), "", "", "", False, True, 0, 0)
        try:
            grab = self._grab()
        except Exception:
            return self._sample_for("UNKNOWN", "capture_failed", None, ("capture_failed",), token, pid, started, True, True, 0, 0)
        reason = str(getattr(grab, "reason", "") or "")
        image = getattr(grab, "image", None)
        width = int(getattr(grab, "width", 0) or 0)
        height = int(getattr(grab, "height", 0) or 0)
        source = str(getattr(grab, "source", "") or "cs2_client_area")
        if reason or image is None:
            return self._sample_for(
                "UNKNOWN", reason or "capture_failed", None, (reason or "capture_failed",),
                token, pid, started, True, True, width, height, source,
            )
        visual = detect_invite_frame(image, source=source)
        if self.settings.save_frames:
            self._save_frame(image, visual.state)
        return self._sample_for(
            visual.state, visual.reason, visual.box, visual.evidence, token, pid, started, True, True,
            visual.width, visual.height, source,
        )

    def _sample_for(self, state, reason, box, evidence, token, pid, started, running, reliable,
                    width, height, source="cs2_client_area", error="") -> InviteSample:
        return InviteSample(
            state, reason, box, tuple(evidence), token, pid, started, running, reliable, source,
            self._clock(), width, height, error or reason,
        )

    def _unavailable(self, reason: str) -> InviteSample:
        return self._sample_for("UNKNOWN", reason, None, (reason,), "", "", "", None, False, 0, 0, error=reason)

    def _record(self, sample: InviteSample) -> None:
        key = (sample.state, sample.reason, sample.box, sample.token, sample.error)
        if key == self._logged:
            return
        self._logged = key
        announce_sample(sample)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "time": datetime.fromtimestamp(self._wall(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "agent_id": self.agent_id,
            "computer": self.computer,
            "state": sample.state,
            "box": list(sample.box) if sample.box else None,
            "evidence": list(sample.evidence),
            "reason": sample.reason,
            "error": sample.error,
            "pid": sample.pid,
            "started": sample.started,
            "source": sample.source,
        }
        path = self.log_dir / "invite_sensor.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._trim_log(path)
        self._expire_frames()

    def _trim_log(self, path: Path) -> None:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        keep = self.settings.log_lines
        if len(lines) <= keep:
            return
        path.write_text("\n".join(lines[-keep:]) + "\n", encoding="utf-8")

    def _save_frame(self, image, state: str) -> None:
        try:
            stamp = datetime.fromtimestamp(self._wall(), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            image.save(self.log_dir / f"invite_frame_{stamp}_{state}.png")
        except Exception:
            return

    def _expire_frames(self) -> None:
        if not self.settings.save_frames:
            return
        cutoff = self._wall() - self.settings.frame_ttl_sec
        for path in self.log_dir.glob("invite_frame_*.png"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                continue
