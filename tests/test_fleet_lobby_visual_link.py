"""Lobby visual hints travel on the existing observation without becoming proof."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageEnhance

from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.lobby_evidence import analyze_lobby_frame, assess_shared_lobby
from core.wingman_fleet.lobby_visual_report import LobbyVisualReport, accept_client_visual
from core.wingman_fleet.models import Observation, to_dict
from core.wingman_fleet.store import FleetStore
from modules.fleet_agent.invite_capture import client_window_reason
from modules.fleet_agent.journal import CommandJournal
from modules.fleet_agent.lobby_visual import read_lobby_visual
from modules.fleet_agent.processes import Cs2ProcessProbe
from modules.fleet_agent.service import AgentService

TOKEN = "fleet-token-lobby-visual-01"


def _party(slots: int, *, crown: bool = False) -> Image.Image:
    image = Image.new("RGB", (1280, 720), (25, 25, 25))
    draw = ImageDraw.Draw(image)
    draw.rectangle((1238, 0, 1279, 150), fill=(5, 58, 84))
    draw.rectangle((1250, 16, 1264, 30), fill=(230, 230, 230))
    if slots >= 1:
        draw.rectangle((1246, 50, 1271, 75), fill=(180, 40, 170))
    if crown and slots >= 1:
        draw.rectangle((1242, 58, 1250, 64), fill=(250, 210, 10))
    if slots >= 2:
        draw.rectangle((1246, 90, 1271, 115), fill=(210, 90, 40))
    return image


def _wide_party(*, crown: bool = False, slots: int = 2) -> Image.Image:
    """Anonymous stand-in for the current top-right party card. No player names."""
    image = Image.new("RGB", (1280, 720), (25, 25, 25))
    draw = ImageDraw.Draw(image)
    draw.rectangle((1067, 0, 1279, 120), fill=(5, 58, 84))
    draw.rectangle((1067, 140, 1279, 520), fill=(47, 48, 47))
    for index in range(6):
        y = 160 + index * 48
        draw.rectangle((1088, y, 1116, y + 28), fill=(170, 50, 50))
    draw.rectangle((1077, 16, 1091, 34), fill=(230, 230, 230))
    if slots >= 1:
        draw.rectangle((1072, 49, 1101, 75), fill=(180, 40, 170))
    if crown and slots >= 1:
        draw.rectangle((1073, 60, 1080, 64), fill=(250, 210, 10))
    if slots >= 2:
        draw.rectangle((1072, 88, 1101, 114), fill=(210, 90, 40))
    return image


def _guest_party() -> Image.Image:
    """Taller top-right card. Portraits sit below a short waiting line."""
    image = Image.new("RGB", (1280, 720), (25, 25, 25))
    draw = ImageDraw.Draw(image)
    draw.rectangle((1067, 0, 1279, 163), fill=(5, 58, 84))
    draw.rectangle((1067, 180, 1279, 560), fill=(47, 48, 47))
    for index in range(5):
        y = 196 + index * 48
        draw.rectangle((1088, y, 1116, y + 26), fill=(170, 50, 50))
    draw.rectangle((1078, 16, 1089, 28), fill=(230, 230, 230))
    draw.rectangle((1078, 40, 1101, 48), fill=(210, 214, 220))
    draw.rectangle((1072, 91, 1101, 117), fill=(180, 40, 170))
    draw.rectangle((1071, 128, 1102, 157), fill=(210, 90, 40))
    return image


def test_guest_party_card_stays_two_slots_when_the_waiting_line_makes_it_taller():
    seen = read_lobby_visual(_guest_party(), frame_age_sec=0.2, process_token="7156")
    assert seen.state == "PARTY_TWO_VISIBLE"
    assert seen.member_count == 2
    assert seen.capture_usable is True
    assert "wide_party_card" in seen.features
    assert seen.to_dict()["same_lobby_verified"] is False
    assert seen.to_dict()["visual_hint_only"] is True
    slots = [region for region in seen.regions if region.name.startswith("member_slot")]
    assert len(slots) == 2
    assert slots[0].box[1] > 70
    assert seen.leader in ("", "LEADER_HINT")
    client = _guest_party().resize((1280, 720))
    assert read_lobby_visual(client, process_token="7156").member_count == 2
    too_tall = _guest_party()
    ImageDraw.Draw(too_tall).rectangle((1067, 0, 1279, 260), fill=(5, 58, 84))
    ImageDraw.Draw(too_tall).rectangle((1078, 16, 1089, 28), fill=(230, 230, 230))
    ImageDraw.Draw(too_tall).rectangle((1078, 40, 1101, 48), fill=(210, 214, 220))
    ImageDraw.Draw(too_tall).rectangle((1072, 91, 1101, 117), fill=(180, 40, 170))
    ImageDraw.Draw(too_tall).rectangle((1071, 128, 1102, 157), fill=(210, 90, 40))
    assert read_lobby_visual(too_tall, process_token="7156").state != "PARTY_TWO_VISIBLE"


def test_wide_party_card_requires_a_header_and_two_left_portraits():
    seen = read_lobby_visual(_wide_party(), frame_age_sec=0.2, process_token="7156")
    assert seen.state == "PARTY_TWO_VISIBLE"
    assert seen.member_count == 2
    assert seen.leader == ""
    assert seen.capture_usable is True
    assert "wide_party_card" in seen.features
    assert seen.to_dict()["same_lobby_verified"] is False
    assert seen.to_dict()["visual_hint_only"] is True
    rail = next(region for region in seen.regions if region.name == "party_rail")
    assert rail.box[0] < 1120 and rail.box[2] >= 1270
    assert all(1060 <= region.box[0] <= 1120 for region in seen.regions if region.name.startswith("member_slot"))
    marked = read_lobby_visual(_wide_party(crown=True), process_token="7156")
    assert marked.leader == "LEADER_HINT"
    assert marked.confidence < 0.8
    short = _wide_party().crop((0, 0, 1280, 718))
    assert read_lobby_visual(short, process_token="7156").state == "PARTY_TWO_VISIBLE"
    bordered = _wide_party()
    ImageDraw.Draw(bordered).rectangle((1278, 0, 1279, 719), fill=(144, 152, 171))
    with_gutter = read_lobby_visual(bordered, process_token="7156")
    assert with_gutter.state == "PARTY_TWO_VISIBLE" and with_gutter.member_count == 2
    inset = _wide_party()
    ImageDraw.Draw(inset).rectangle((1248, 0, 1279, 140), fill=(25, 25, 25))
    assert read_lobby_visual(inset, process_token="7156").state != "PARTY_TWO_VISIBLE"
    for factor in (0.85, 1.2):
        changed = read_lobby_visual(ImageEnhance.Brightness(_wide_party()).enhance(factor), process_token="7156")
        assert changed.state == "PARTY_TWO_VISIBLE" and changed.member_count == 2
    for scale in (0.95, 1.05):
        resized = _wide_party().resize((int(1280 * scale), int(720 * scale)))
        assert read_lobby_visual(resized, process_token="7156").member_count == 2
    assert read_lobby_visual(_wide_party(), frame_age_sec=3, process_token="7156").reason == "stale_frame"
    assert read_lobby_visual(_wide_party(), process_token="20", previous_token="7156").reason == "process_changed"
    assert read_lobby_visual(_wide_party(), window_reason="window_occluded").reason == "window_occluded"
    assert read_lobby_visual(_wide_party(slots=0), process_token="7156").state != "PARTY_TWO_VISIBLE"
    assert read_lobby_visual(_wide_party(slots=1), process_token="7156").state != "PARTY_ONE_VISIBLE"
    covered = _wide_party()
    ImageDraw.Draw(covered).rectangle((1067, 40, 1110, 120), fill=(240, 240, 240))
    assert read_lobby_visual(covered, process_token="7156").state != "PARTY_TWO_VISIBLE"
    friends = Image.new("RGB", (1280, 720), (30, 30, 40))
    draw = ImageDraw.Draw(friends)
    draw.rectangle((40, 40, 220, 180), fill=(180, 40, 40))
    draw.rectangle((1067, 0, 1279, 640), fill=(47, 48, 47))
    for index in range(8):
        y = 24 + index * 48
        draw.rectangle((1088, y, 1116, y + 28), fill=(170, 50, 50))
        draw.rectangle((400, y, 428, y + 28), fill=(40, 140, 220))
    assert read_lobby_visual(friends, process_token="7156").state != "PARTY_TWO_VISIBLE"
    tall = _wide_party()
    ImageDraw.Draw(tall).rectangle((1067, 0, 1279, 700), fill=(5, 58, 84))
    ImageDraw.Draw(tall).rectangle((1077, 16, 1091, 34), fill=(230, 230, 230))
    ImageDraw.Draw(tall).rectangle((1072, 49, 1101, 75), fill=(180, 40, 170))
    ImageDraw.Draw(tall).rectangle((1072, 88, 1101, 114), fill=(210, 90, 40))
    assert read_lobby_visual(tall, process_token="7156").state != "PARTY_TWO_VISIBLE"
    loose = Image.new("RGB", (1280, 720), (28, 28, 32))
    draw = ImageDraw.Draw(loose)
    draw.rectangle((20, 20, 180, 140), fill=(90, 20, 20))
    draw.rectangle((420, 80, 450, 110), fill=(180, 40, 170))
    draw.rectangle((420, 120, 450, 150), fill=(210, 90, 40))
    assert read_lobby_visual(loose, process_token="7156").state == "UNKNOWN"
    other = read_lobby_visual(_wide_party().resize((1920, 1080)), process_token="7156")
    assert other.reason == "uncalibrated_resolution" and other.state == "UNKNOWN"


def test_operator_reference_frames_when_present():
    folder = Path(r"C:\FSM_Research\PC01_STAGE37D\reference_frames")
    party = folder / "party_2of2_reference.png"
    empty = folder / "no_party_reference.png"
    if not party.is_file() or not empty.is_file():
        pytest.skip("operator reference frames are not on this machine")
    image = Image.open(party)
    seen = read_lobby_visual(image, frame_age_sec=0.2, process_token="7156")
    assert seen.state == "PARTY_TWO_VISIBLE"
    assert seen.member_count == 2
    assert seen.to_dict()["same_lobby_verified"] is False
    cropped = image.crop((0, 0, image.size[0] - 2, image.size[1]))
    cropped_seen = read_lobby_visual(cropped, frame_age_sec=0.2, process_token="7156")
    assert cropped_seen.state == "PARTY_TWO_VISIBLE"
    assert cropped_seen.member_count == 2
    absent = read_lobby_visual(Image.open(empty), frame_age_sec=0.2, process_token="7156")
    assert absent.state != "PARTY_TWO_VISIBLE"
    assert absent.member_count != 2
    guest_path = Path(r"C:\FSM_Research\PC01_STAGE37D\pc02_guest_reference\pc02_guest_lobby_2of2.png")
    if guest_path.is_file():
        guest_image = Image.open(guest_path)
        guest = read_lobby_visual(guest_image, frame_age_sec=0.1, process_token="7156")
        assert guest.state == "PARTY_TWO_VISIBLE"
        assert guest.member_count == 2
        assert guest.to_dict()["same_lobby_verified"] is False
        assert guest.to_dict()["visual_hint_only"] is True
        fitted = guest_image.resize((1280, 720))
        fitted_seen = read_lobby_visual(fitted, frame_age_sec=0.1, process_token="7156")
        assert fitted_seen.state == "PARTY_TWO_VISIBLE"
        assert fitted_seen.member_count == 2


def _backend(tmp_path, monkeypatch, image, *, token="4242", running=True, reliable=True, agent_id="pc1"):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    from config.loader import ensure_config
    ensure_config()
    monkeypatch.setattr("modules.fleet_agent.live.steam_running", lambda: True)
    if reliable and running:
        probe = Cs2ProcessProbe(True, token)
    elif reliable:
        probe = Cs2ProcessProbe(False, "")
    else:
        probe = Cs2ProcessProbe(None, "")
    monkeypatch.setattr("modules.fleet_agent.live.probe_cs2_process", lambda: probe)
    from modules.fleet_agent.identity import IdentityProbe
    from modules.fleet_agent.live import WindowsBackend
    backend = WindowsBackend(agent_id=agent_id, capture=lambda: image, clock=lambda: 10.0)
    backend.identity = IdentityProbe()
    backend.identity.probe = lambda **_kwargs: type("Found", (), {
        "steam_id64": "", "identity": __import__("core.wingman_fleet.models", fromlist=["Identity"]).Identity.UNCONFIRMED,
    })()
    return backend


def test_sensor_cases_cover_missing_bad_and_party_frames():
    assert read_lobby_visual(None).reason == "no_frame"
    black = read_lobby_visual(Image.new("RGB", (1280, 720), (0, 0, 0)))
    assert black.reason == "capture_unusable" and black.capture_usable is False
    stale = read_lobby_visual(_party(2), frame_age_sec=3)
    assert stale.reason == "stale_frame"
    changed = read_lobby_visual(_party(2), process_token="20", previous_token="10")
    assert changed.reason == "process_changed"
    stable = read_lobby_visual(_party(2), process_token="4242", previous_token="4242")
    assert stable.state == "PARTY_TWO_VISIBLE" and stable.reason != "process_changed"
    assert read_lobby_visual(_party(0), window_reason="window_minimized").reason == "window_minimized"
    assert read_lobby_visual(_party(2), window_reason="window_occluded").reason == "window_occluded"
    plain = Image.new("RGB", (1280, 720), (30, 30, 40))
    ImageDraw.Draw(plain).rectangle((40, 40, 200, 180), fill=(180, 40, 40))
    assert read_lobby_visual(plain).reason == "no_party_rail"
    one = read_lobby_visual(_party(1))
    two = read_lobby_visual(_party(2, crown=True))
    assert one.state == "PARTY_ONE_VISIBLE" and one.member_count == 1
    assert two.state == "PARTY_TWO_VISIBLE" and two.member_count == 2
    assert two.leader == "LEADER_HINT"
    invite = Image.new("RGB", (1280, 720), (20, 20, 20))
    ImageDraw.Draw(invite).rectangle((1238, 1, 1279, 95), fill=(30, 170, 40))
    assert read_lobby_visual(invite).reason == "invite_panel_not_party"


def test_window_reason_reports_minimized_and_covered_without_a_grab():
    class Gui:
        def IsIconic(self, _hwnd):
            return True
        def IsWindowVisible(self, _hwnd):
            return True
        def GetClientRect(self, _hwnd):
            return (0, 0, 1280, 720)
        def ClientToScreen(self, _hwnd, point):
            return point
    assert client_window_reason(7, gui=Gui()) == "window_minimized"

    class Covered(Gui):
        def IsIconic(self, _hwnd):
            return False
        def WindowFromPoint(self, _point):
            return 99
        def GetAncestor(self, _hwnd, _flags):
            return 99
    assert client_window_reason(7, gui=Covered()) == "window_occluded"


def test_accept_rejects_bad_values_and_keeps_old_observations():
    blank = Observation("pc1", 1)
    assert blank.lobby_visual.state == "UNKNOWN"
    restored = Observation.from_dict(to_dict(blank))
    assert restored.lobby_visual.state == "UNKNOWN"
    assert "lobby_visual" not in {"agent_id", "sequence"}
    legacy = {k: v for k, v in to_dict(blank).items() if k != "lobby_visual"}
    assert Observation.from_dict(legacy).lobby_visual.reason == "no_evidence"
    assert accept_client_visual("nope").reason == "invalid_visual"
    assert accept_client_visual({"state": "SAME_LOBBY"}).reason == "unrecognized_state"
    assert accept_client_visual({"state": "PARTY_TWO_VISIBLE", "confidence": float("nan"),
                                  "member_count": 2, "frame_age_sec": 0}).reason == "invalid_confidence"
    assert accept_client_visual({"state": "PARTY_TWO_VISIBLE", "confidence": 4,
                                  "member_count": 2, "frame_age_sec": 0}).reason == "invalid_confidence"
    assert accept_client_visual({"state": "PARTY_TWO_VISIBLE", "member_count": 9,
                                  "frame_age_sec": 0}).reason == "invalid_member_count"
    huge = accept_client_visual({
        "state": "UNKNOWN",
        "features": ["x" * 200] + [f"f{i}" for i in range(30)] + ["76561197960265729"],
        "regions": [{"name": "r", "box": [1, 2, 3, 4]}] * 20,
    })
    assert len(huge.features) <= 12
    assert all(len(item) <= 80 for item in huge.features)
    assert not any(item.isdigit() and len(item) >= 17 for item in huge.features)
    assert len(huge.regions) <= 8
    empty = accept_client_visual({})
    assert empty.state == "UNKNOWN" and empty.member_count is None


def _positive(**overrides):
    payload = {
        "state": "PARTY_TWO_VISIBLE", "confidence": 0.74, "member_count": 2,
        "leader": "LEADER_HINT", "frame_age_sec": 0.2, "capture_usable": True,
        "process_token": "7156", "reason": "party_rail_two_slots",
    }
    payload.update(overrides)
    return payload


def test_positive_visual_requires_a_usable_frame_and_a_process_token():
    valid = accept_client_visual(_positive())
    assert valid.state == "PARTY_TWO_VISIBLE"
    assert valid.capture_usable is True
    assert valid.process_token == "7156"
    assert valid.public_dict()["visual_hint_only"] is True
    assert valid.public_dict()["same_lobby_verified"] is False
    unusable = accept_client_visual(_positive(capture_usable=False))
    assert unusable.state == "UNKNOWN" and unusable.reason == "capture_unusable"
    missing_flag = _positive()
    missing_flag.pop("capture_usable")
    assert accept_client_visual(missing_flag).reason == "capture_unusable"
    assert accept_client_visual(_positive(process_token="")).reason == "process_unobserved"
    omitted = _positive()
    omitted.pop("process_token")
    assert accept_client_visual(omitted).reason == "process_unobserved"
    assert accept_client_visual(_positive(frame_age_sec=3)).reason == "stale_frame"
    assert accept_client_visual(_positive(member_count=1)).reason == "inconsistent_visual"
    forged = accept_client_visual(_positive(same_lobby_verified=True, visual_hint_only=False))
    assert forged.state == "PARTY_TWO_VISIBLE"
    assert forged.public_dict()["same_lobby_verified"] is False
    assert forged.public_dict()["visual_hint_only"] is True
    direct = LobbyVisualReport(
        state="PARTY_TWO_VISIBLE", confidence=0.74, member_count=2, leader="LEADER_HINT",
        frame_age_sec=0.2, capture_usable=False, process_token="7156",
    )
    assert direct.state == "UNKNOWN" and direct.reason == "capture_unusable"
    bare_token = LobbyVisualReport(
        state="PARTY_TWO_VISIBLE", confidence=0.74, member_count=2,
        frame_age_sec=0.2, capture_usable=True, process_token="",
    )
    assert bare_token.state == "UNKNOWN" and bare_token.reason == "process_unobserved"
    kept = LobbyVisualReport(
        state="PARTY_TWO_VISIBLE", confidence=0.74, member_count=2, leader="LEADER_HINT",
        frame_age_sec=0.2, capture_usable=True, process_token="7156",
    )
    assert kept.state == "PARTY_TWO_VISIBLE"
    assert accept_client_visual(kept).state == "PARTY_TWO_VISIBLE"
    stored = Observation.from_dict({"agent_id": "pc1", "sequence": 1, "lobby_visual": direct})
    assert stored.lobby_visual.state == "UNKNOWN"
    built = Observation("pc1", 1, lobby_visual=bare_token)
    assert built.lobby_visual.reason == "process_unobserved"
    via_heartbeat = Observation.from_dict({"agent_id": "pc1", "sequence": 2, "lobby_visual": kept})
    assert via_heartbeat.lobby_visual.state == "PARTY_TWO_VISIBLE"
    assert via_heartbeat.lobby_visual.process_token == "7156"


def test_stale_visual_is_not_kept_as_a_current_party():
    fresh = accept_client_visual({
        "state": "PARTY_TWO_VISIBLE", "confidence": 0.7, "member_count": 2,
        "leader": "LEADER_HINT", "frame_age_sec": 0.2, "capture_usable": True,
        "process_token": "7156",
    })
    assert fresh.state == "PARTY_TWO_VISIBLE" and fresh.leader == "LEADER_HINT"
    stale = fresh.aged(3)
    assert stale.state == "UNKNOWN" and stale.reason == "stale_frame" and stale.leader == ""
    aged = Observation("pc1", 1, lobby_visual=fresh).aged(3)
    assert aged.lobby_visual.state == "UNKNOWN"


def test_backend_uses_the_existing_frame_and_a_stable_process(tmp_path, monkeypatch):
    image = _party(2, crown=True)
    grabs = {"n": 0}

    def capture():
        grabs["n"] += 1
        return image

    backend = _backend(tmp_path, monkeypatch, image)
    backend._capture = capture
    try:
        backend._process_seen = "4242"
        first = backend.observe()
        second = backend.observe()
    finally:
        backend.close()
    assert grabs["n"] == 2
    assert first.lobby.members == ()
    assert first.lobby_visual.state == "PARTY_TWO_VISIBLE"
    assert first.lobby_visual.member_count == 2
    assert first.lobby_visual.leader == "LEADER_HINT"
    assert first.lobby_visual.process_token == "4242"
    assert second.lobby_visual.reason != "process_changed"
    assert second.lobby_visual.state == "PARTY_TWO_VISIBLE"
    wire = to_dict(first)
    seen = Observation.from_dict(wire)
    assert seen.lobby_visual.state == "PARTY_TWO_VISIBLE"
    assert seen.lobby_visual.public_dict()["same_lobby_verified"] is False


def test_backend_unknown_for_stopped_unreliable_occluded_and_classifier_errors(tmp_path, monkeypatch):
    backend = _backend(tmp_path, monkeypatch, _party(2), running=False)
    try:
        stopped = backend.observe()
        assert stopped.lobby_visual.reason == "cs2_not_running"
        assert stopped.lobby_visual.state == "UNKNOWN"
    finally:
        backend.close()
    backend = _backend(tmp_path, monkeypatch, _party(2), reliable=False)
    backend._process_seen = "4242"
    backend._cs2_seen = True
    try:
        unknown = backend.observe()
        assert unknown.lobby_visual.reason == "process_unobserved"
        assert unknown.lobby_visual.reason != "process_changed"
    finally:
        backend.close()
    backend = _backend(tmp_path, monkeypatch, _party(2))
    backend._party_window_reason = lambda: "window_occluded"
    try:
        covered = backend.observe()
        assert covered.lobby_visual.reason == "window_occluded"
        assert covered.lobby_visual.capture_usable is False
    finally:
        backend.close()
    backend = _backend(tmp_path, monkeypatch, _party(2))

    def explode(*_args, **_kwargs):
        raise RuntimeError("classifier exploded")

    monkeypatch.setattr("modules.fleet_agent.lobby_visual.read_lobby_visual", explode)
    try:
        failed = backend.observe()
    finally:
        backend.close()
    assert failed.lobby_visual.state == "UNKNOWN"
    assert failed.lobby_visual.reason == "classifier_failed"


def test_missing_frame_after_a_party_does_not_reuse_the_previous_hint(tmp_path, monkeypatch):
    frames = [_party(2)]
    backend = _backend(tmp_path, monkeypatch, None)
    backend._capture = lambda: frames[0] if frames else None
    clock = {"t": 10.0}
    backend.clock = lambda: clock["t"]
    try:
        first = backend.observe()
        assert first.lobby_visual.state == "PARTY_TWO_VISIBLE"
        frames.clear()
        clock["t"] = 16.0
        second = backend.observe()
    finally:
        backend.close()
    assert second.lobby_visual.state == "UNKNOWN"
    assert second.lobby_visual.reason in {"stale_frame", "no_frame"}


def test_heartbeat_status_keeps_pc1_and_pc2_apart(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    clock = {"t": 10.0}
    coord = Coordinator(store, token=TOKEN, clock=lambda: clock["t"])
    one = read_lobby_visual(_party(1), process_token="7156")
    two = read_lobby_visual(_party(2, crown=True), process_token="4242")
    from core.wingman_fleet.lobby_visual_report import accept_client_visual
    pc1 = Observation("pc1", 1, cs2_running=True, lobby_visual=accept_client_visual(one.to_dict()))
    pc2 = Observation("pc2", 1, cs2_running=True, lobby_visual=accept_client_visual(two.to_dict()))
    assert coord.handle_heartbeat({"token": TOKEN, "boot_id": "a", "computer": "PC-01",
                                    "observation": to_dict(pc1)})[0] == 200
    assert coord.handle_heartbeat({"token": TOKEN, "boot_id": "b", "computer": "PC-02",
                                    "observation": to_dict(pc2)})[0] == 200
    agents = coord.status()["agents"]
    assert agents["pc1"]["lobby_visual"]["state"] == "PARTY_ONE_VISIBLE"
    assert agents["pc2"]["lobby_visual"]["state"] == "PARTY_TWO_VISIBLE"
    assert agents["pc1"]["lobby_visual"]["member_count"] == 1
    assert agents["pc2"]["lobby_visual"]["leader"] == "LEADER_HINT"
    assert agents["pc1"]["lobby"] == []
    assert agents["pc2"]["lobby_visual"]["same_lobby_verified"] is False
    assert agents["pc1"]["lobby_visual"]["visual_hint_only"] is True
    clock["t"] = 14.0
    aged = coord.status()["agents"]["pc2"]["lobby_visual"]
    assert aged["state"] == "UNKNOWN" and aged["reason"] == "stale_frame"
    store.close()


def test_old_heartbeat_and_forged_proof_stay_untrusted(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    coord = Coordinator(store, token=TOKEN, clock=lambda: 5.0)
    old = to_dict(Observation("pc2", 1, cs2_running=True))
    old.pop("lobby_visual")
    code, _body = coord.handle_heartbeat({"token": TOKEN, "boot_id": "old", "observation": old})
    assert code == 200
    assert coord.status()["agents"]["pc2"]["lobby_visual"]["state"] == "UNKNOWN"
    forged = to_dict(Observation("pc1", 1))
    forged["lobby_visual"] = {
        "state": "PARTY_TWO_VISIBLE", "confidence": 0.9, "member_count": 2,
        "leader": "leader_verified", "frame_age_sec": 0.1, "capture_usable": True,
        "visual_hint_only": False, "same_lobby_verified": True,
        "lobby_key": "secret-lobby", "verified_member_ids": ["76561197960265729"],
        "features": ["76561197960265729"],
    }
    forged["lobby_evidence"] = {
        "level": "same_lobby_verified", "reason": "client", "source_ok": True,
        "lobby_key": "secret-lobby", "verified_member_ids": ["76561197960265729"],
        "leader_hint": "76561197960265729",
    }
    code, _body = coord.handle_heartbeat({
        "token": TOKEN, "boot_id": "new", "observation": forged,
    })
    assert code == 200
    saved = coord.agents["pc1"].observation
    view = saved.lobby_visual.public_dict()
    assert view["visual_hint_only"] is True
    assert view["same_lobby_verified"] is False
    assert view["leader"] == ""
    assert "secret-lobby" not in json.dumps(view)
    assert saved.lobby_evidence.level == "unknown"
    assert saved.lobby_evidence.lobby_key == ""
    assert saved.lobby.members == ()
    left = analyze_lobby_frame(None)
    right = analyze_lobby_frame(None)
    assert assess_shared_lobby(left, right).same_lobby is False
    store.close()


def test_observe_failure_still_returns_an_unknown_visual(tmp_path):
    class Boom:
        def observe(self):
            raise RuntimeError("observe exploded")

    class Transport:
        def heartbeat(self, _payload):
            return {"ok": True, "commands": [], "accepted_results": []}

    agent = AgentService(
        "pc1", Boom(), Transport(), CommandJournal(tmp_path / "j.db"),
        token=TOKEN, build_version="b", resource_manifest="m", inline=True,
    )
    seen = agent.observe()
    assert seen.lobby_visual.state == "UNKNOWN"
    assert agent.last_error.startswith("observe failed:")
    agent.journal.close()
