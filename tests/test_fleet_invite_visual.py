"""Invite-card checks on synthetic frames. Personal CS2 captures stay outside git."""
from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from core.wingman_fleet.models import InviteStatus
from modules.fleet_agent.capture_log import file_sha256, process_observation_event, unique_frame_name
from modules.fleet_agent.invite_visual import detect_invite_frame
from modules.fleet_agent.observe import InviteSensorReport, fold_invite, read_invite_sensor

ARCHIVE = Path(r"C:\FSM_Research\FLEET_LIVE_INVITE_CAPTURE.zip")
REAL = {
    "PC02/state_A.png": "NO_INVITE_OBSERVED",
    "PC01/state_B.png": "NO_INVITE_OBSERVED",
    "PC02/state_C.png": "COMPACT_INVITE_HINT",
    "PC02/state_D.png": "EXPANDED_INVITE_HINT",
    "PC02/state_E.png": "NO_INVITE_OBSERVED",
    "PC02/state_F.png": "NO_INVITE_OBSERVED",
}


def _menu() -> Image.Image:
    image = Image.new("RGB", (1280, 720), (28, 32, 36))
    draw = ImageDraw.Draw(image)
    for y in range(0, 720, 40):
        draw.rectangle((0, y, 1279, y + 8), fill=(70, 74, 80))
    return image


def _card(image: Image.Image, box: tuple[int, int, int, int]) -> None:
    draw = ImageDraw.Draw(image)
    draw.rectangle(box, fill=(36, 150, 48))
    left, top, right, bottom = box
    for y in range(top + 4, bottom, 4):
        draw.line((left + 2, y, right - 2, y), fill=(18, 40, 22))


def _compact() -> Image.Image:
    image = _menu()
    _card(image, (1238, 1, 1279, 95))
    return image


def _expanded() -> Image.Image:
    image = _menu()
    _card(image, (1067, 1, 1249, 95))
    return image


def _toast() -> Image.Image:
    image = _menu()
    ImageDraw.Draw(image).rectangle((1000, 2, 1236, 12), fill=(40, 160, 55))
    return image


def _friends_icon() -> Image.Image:
    image = _menu()
    ImageDraw.Draw(image).rectangle((1252, 50, 1268, 74), fill=(40, 160, 55))
    return image


def _fold(hold, report, **kw):
    options = dict(
        now=10.0, agent_id="pc2", assigned_steam_id64="76561197960265730",
        local_steam_id64="76561197960265730", process_token="10", previous_token="10",
        previous_steam_id64="76561197960265730", session_id="10:1", cs2_running=True,
        calibrated=True,
    )
    options.update(kw)
    return fold_invite(hold, report, **options)


def test_synthetic_shapes_match_the_labelled_states():
    assert detect_invite_frame(_menu()).state == "NO_INVITE_OBSERVED"
    assert detect_invite_frame(_toast()).state == "NO_INVITE_OBSERVED"
    assert detect_invite_frame(_friends_icon()).state == "NO_INVITE_OBSERVED"
    compact = detect_invite_frame(_compact())
    expanded = detect_invite_frame(_expanded())
    assert compact.state == "COMPACT_INVITE_HINT" and compact.box is not None
    assert expanded.state == "EXPANDED_INVITE_HINT" and expanded.box is not None
    assert compact.sender_steam_id64 == "" and expanded.sender_steam_id64 == ""
    assert compact.sender_name == "" and expanded.sender_name == ""


def test_wrong_size_empty_black_and_unrecognized_stay_unknown():
    small = detect_invite_frame(Image.new("RGB", (8, 8)))
    assert small.state == "UNKNOWN" and small.reason == "uncalibrated_resolution"
    assert detect_invite_frame(None).reason == "empty_or_corrupt"
    assert detect_invite_frame(object()).state == "UNKNOWN"
    black = detect_invite_frame(Image.new("RGB", (1280, 720)))
    assert black.state == "UNKNOWN" and black.reason == "capture_unusable"
    odd = _menu()
    ImageDraw.Draw(odd).rectangle((1060, 1, 1270, 96), fill=(30, 170, 40))
    assert detect_invite_frame(odd).state == "UNKNOWN"
    report = read_invite_sensor({}, Image.new("RGB", (8, 8)))
    assert report.available is False and report.sender_steam_id64 == ""


def test_a_black_frame_does_not_erase_a_live_hint():
    hint = read_invite_sensor(None, _compact())
    hold, emit = _fold(None, hint, now=5.0)
    assert emit is True and hold.sight.status is InviteStatus.UI_HINT
    failed = read_invite_sensor(None, Image.new("RGB", (1280, 720)))
    assert failed.available is False
    kept, kept_emit = _fold(hold, failed, now=6.0, calibrated=False)
    assert kept_emit is False
    assert kept.sight.status is InviteStatus.UI_HINT
    assert kept.sight.sender_steam_id64 == ""


def test_a_display_name_is_not_a_steam_id_and_a_restart_drops_the_hint():
    named = InviteSensorReport(
        available=True, present=True, sender_name="Helper", sender_steam_id64="Helper",
        source="cs2_invite_visual", source_ok=False,
    )
    hold, _emit = _fold(None, named)
    assert hold.sight.status is InviteStatus.UI_HINT
    assert hold.sight.verified_sender == ""
    assert hold.sight.sender_steam_id64 == ""
    restarted, emit = _fold(
        hold, InviteSensorReport(available=False, source="cs2_invite_visual"),
        now=12.0, process_token="20", previous_token="10", session_id="20:1", calibrated=False,
    )
    assert emit is True
    assert restarted.sight.event == "process_changed"
    assert restarted.sight.verified_sender == ""


def test_the_same_hint_does_not_emit_twice_and_a_real_absence_can_clear_it():
    report = read_invite_sensor(None, _compact())
    first, first_emit = _fold(None, report, now=5.0)
    second, second_emit = _fold(first, report, now=6.0)
    assert first_emit is True and second_emit is False
    absent = read_invite_sensor(None, _menu())
    cleared, emit = _fold(second, absent, now=7.0)
    assert emit is True and cleared.sight.status is InviteStatus.NOT_OBSERVED
    assert cleared.sight.verified_sender == ""


def test_capture_names_are_unique_and_a_token_change_is_explicit(tmp_path):
    taken: set[str] = set()
    first = unique_frame_name("pc02", "A", "20261016T090226", taken)
    taken.add(first)
    second = unique_frame_name("pc02", "A", "20261016T090226", taken)
    assert first == "pc02_state_A_20261016T090226.png"
    assert first != second
    path = tmp_path / first
    path.write_bytes(b"frame-bytes")
    assert file_sha256(path) == hashlib.sha256(b"frame-bytes").hexdigest()
    assert process_observation_event(previous_token="", token="10684|t1", running=True) == "sensor_unavailable"
    assert process_observation_event(
        previous_token="10684|t1", token="3504|t2", running=True,
    ) == "process_changed"
    assert process_observation_event(previous_token="10684|t1", token="", running=False) == "session_closed"
    assert process_observation_event(previous_token="10684|t1", token="", running=None) == "process_unobserved"


@pytest.mark.skipif(not ARCHIVE.is_file(), reason="personal capture archive is not on this PC")
def test_archived_real_frames_when_present_locally():
    with zipfile.ZipFile(ARCHIVE) as archive:
        for name, label in REAL.items():
            with archive.open(name) as handle:
                visual = detect_invite_frame(Image.open(handle), source=name)
            assert visual.state == label
            assert visual.sender_steam_id64 == ""
            assert visual.width == 1280 and visual.height == 720
