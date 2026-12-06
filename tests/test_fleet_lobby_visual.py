"""Party-panel hints from real lobby frames. A hint is not a roster."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageEnhance

from modules.fleet_agent.lobby_visual import (
    LEADER_HINT, LOBBY_UI_VISIBLE, PARTY_ONE_VISIBLE, PARTY_TWO_VISIBLE, UNKNOWN,
    read_lobby_visual,
)
from modules.fleet_agent.observe import read_lobby
from scripts.lobby_visual_probe import main as probe_main

DATASET = Path(r"C:\FSM_Research\LOBBY_OBSERVABILITY")
pytestmark = pytest.mark.skipif(not DATASET.is_dir(), reason="lobby frames are not on this machine")


def _records():
    rows = []
    for pc in ("PC01", "PC02"):
        for path in sorted((DATASET / pc).glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            png = path.with_suffix(".png")
            rows.append((pc, data, png if png.is_file() else None))
    return rows


def _usable(pc: str, label: str):
    matches = [
        (data, png) for host, data, png in _records()
        if host == pc and data["label"] == label and png is not None and not data.get("window_reason")
    ]
    assert len(matches) == 1
    return matches[0]


def _read(pc: str, label: str):
    data, png = _usable(pc, label)
    image = Image.open(png)
    return read_lobby_visual(image, frame_age_sec=0.0, process_token=data["process_token"])


def test_dataset_has_eight_frames_and_one_occluded_capture():
    rows = _records()
    pictures = [png for _pc, _data, png in rows if png is not None]
    occluded = [data for _pc, data, png in rows if data.get("window_reason") == "window_occluded"]
    assert len(pictures) == 8
    assert len(rows) == 9
    assert len(occluded) == 1
    assert occluded[0]["evidence"]["capture_usable"] is False
    for _pc, data, png in rows:
        if png is None:
            continue
        with Image.open(png) as image:
            assert image.size == (data["width"], data["height"]) == (1280, 720)


@pytest.mark.parametrize("pc", ["PC01", "PC02"])
@pytest.mark.parametrize("label", ["A", "B", "C"])
def test_menu_solo_and_invite_are_not_a_two_player_party(pc, label):
    result = _read(pc, label)
    assert result.state != PARTY_TWO_VISIBLE
    assert result.member_count != 2
    assert result.capture_usable is True
    assert result.to_dict()["same_lobby_verified"] is False
    if pc == "PC02" and label == "C":
        assert result.reason == "invite_panel_not_party"
        assert "invite_panel" in result.features


@pytest.mark.parametrize("pc", ["PC01", "PC02"])
def test_accepted_party_shows_two_slots_and_only_a_leader_hint(pc):
    result = _read(pc, "D")
    assert result.state == PARTY_TWO_VISIBLE
    assert result.member_count == 2
    assert result.leader == LEADER_HINT
    assert result.capture_usable is True
    assert result.confidence < 0.8
    names = [region.name for region in result.regions]
    assert names.count("member_slot_1") == 1
    assert names.count("member_slot_2") == 1
    assert all(region.box[0] > 1100 for region in result.regions)
    payload = result.to_dict()
    assert payload["same_lobby_verified"] is False
    assert payload["visual_hint_only"] is True
    assert "steam" not in json.dumps(payload)


def test_occluded_capture_is_rejected_without_a_frame():
    data = next(item for pc, item, png in _records() if pc == "PC01" and item.get("window_reason") == "window_occluded")
    assert data["label"] == "A"
    result = read_lobby_visual(
        None, frame_age_sec=0.0, process_token=data["process_token"], window_reason=data["window_reason"],
    )
    assert result.state == UNKNOWN
    assert result.reason == "window_occluded"
    assert result.capture_usable is False
    assert result.member_count is None


def test_party_hint_does_not_fill_lobby_view():
    data, png = _usable("PC01", "D")
    image = Image.open(png)
    visual = read_lobby_visual(image, process_token=data["process_token"])
    assert visual.state == PARTY_TWO_VISIBLE
    lobby = read_lobby({"lobby_sensor": {"verified": True, "regions": [{"name": "party"}]}}, image,
                       process_token=data["process_token"])
    assert lobby.members == ()
    assert lobby.self_is_leader is False


def test_stale_restart_black_and_unknown_size_stay_unknown():
    _data, png = _usable("PC02", "D")
    image = Image.open(png)
    stale = read_lobby_visual(image, frame_age_sec=3.0, process_token="10636|start")
    assert stale.reason == "stale_frame" and stale.capture_usable is False
    restarted = read_lobby_visual(image, process_token="999|later", previous_token="10636|start")
    assert restarted.reason == "process_changed" and restarted.state == UNKNOWN
    black = read_lobby_visual(Image.new("RGB", (1280, 720), (0, 0, 0)))
    assert black.reason == "capture_unusable"
    other = read_lobby_visual(image.resize((1920, 1080)))
    assert other.reason == "uncalibrated_resolution"
    assert other.state == UNKNOWN


def test_small_changes_do_not_invent_or_drop_into_another_party_count():
    image = Image.open(_usable("PC01", "D")[1]).convert("RGB")
    native = read_lobby_visual(image)
    assert native.state == PARTY_TWO_VISIBLE
    for factor in (0.85, 1.2):
        changed = read_lobby_visual(ImageEnhance.Brightness(image).enhance(factor))
        assert changed.state == PARTY_TWO_VISIBLE
        assert changed.member_count == 2
    for scale in (0.95, 1.05):
        resized = image.resize((int(1280 * scale), int(720 * scale)), Image.Resampling.BILINEAR)
        changed = read_lobby_visual(resized)
        assert changed.state == PARTY_TWO_VISIBLE
    for dx, dy in ((10, 0), (0, 8), (8, 6)):
        canvas = Image.new("RGB", image.size, (12, 12, 12))
        canvas.paste(image, (-dx, dy))
        changed = read_lobby_visual(canvas)
        assert changed.state == PARTY_TWO_VISIBLE
        assert changed.member_count == 2


def test_occlusion_friends_and_a_bare_rail_are_not_two_players():
    image = Image.open(_usable("PC01", "D")[1]).convert("RGB")
    covered = image.copy()
    ImageDraw.Draw(covered).rectangle((1238, 80, 1279, 120), fill=(5, 58, 84))
    one = read_lobby_visual(covered)
    assert one.state == PARTY_ONE_VISIBLE
    assert one.member_count == 1
    blocked = image.copy()
    ImageDraw.Draw(blocked).rectangle((1238, 0, 1279, 130), fill=(0, 0, 0))
    assert read_lobby_visual(blocked).state != PARTY_TWO_VISIBLE
    friends = Image.new("RGB", (1280, 720), (40, 40, 40))
    draw = ImageDraw.Draw(friends)
    draw.rectangle((1238, 0, 1279, 700), fill=(70, 70, 70))
    for index in range(8):
        y = 40 + index * 48
        draw.rectangle((1248, y, 1272, y + 28), fill=(180, 40, 40))
    assert read_lobby_visual(friends).state == UNKNOWN
    bare = Image.new("RGB", (1280, 720), (25, 25, 25))
    draw = ImageDraw.Draw(bare)
    draw.rectangle((1238, 0, 1279, 130), fill=(5, 58, 84))
    draw.rectangle((1250, 16, 1264, 30), fill=(230, 230, 230))
    rail = read_lobby_visual(bare)
    assert rail.state == LOBBY_UI_VISIBLE
    assert rail.member_count is None


def test_probe_writes_away_from_the_source_and_refuses_the_source_folder(tmp_path):
    source = Image.open(_usable("PC02", "D")[1])
    frame = tmp_path / "frame.png"
    source.save(frame)
    assert probe_main([str(frame), "--out", str(tmp_path)]) == 2
    out = tmp_path / "out"
    assert probe_main([str(frame), "--out", str(out), "--overlay", "--process", "10636|start"]) == 0
    payload = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
    assert payload["state"] == PARTY_TWO_VISIBLE
    assert payload["same_lobby_verified"] is False
    assert payload["process_token"] == "10636|start"
    assert any(out.glob("*.png"))
