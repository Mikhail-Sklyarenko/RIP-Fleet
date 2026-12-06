"""Passive search watch. Drawings are test fixtures, not a calibrated CS2 screen."""
from __future__ import annotations

from PIL import Image, ImageDraw

from core.wingman_fleet.pair_formation import PairFormation, SearchEvent
from core.wingman_fleet.models import AccountProfile, Identity, Observation, Role, Screen
from modules.fleet_agent.live import decide_party_invite
from modules.fleet_agent.search_watch import (
    CAPTURE_UNUSABLE, SEARCH_INPUT_VISIBLE, SEARCH_NOT_OPEN, SEARCH_RESULT_VISIBLE,
    TARGET_IDENTITY_UNCONFIRMED, TARGET_IDENTITY_VERIFIED, TARGET_MISMATCH, UNKNOWN,
    TRUSTED_SEARCH_IDENTITY_SOURCES, IdentityAttestation, SearchSubject, SearchWatchSession,
)

LEADER = "76561198000000010"
FOLLOWER = "76561198000000011"
OTHER = "76561198000000012"
TEST_SOURCE = frozenset({"test_fixture"})


def _subject() -> SearchSubject:
    return SearchSubject(FOLLOWER, friend_code="33334444", party_code="PC02-CODE")


def _base(size=(1280, 720)) -> Image.Image:
    image = Image.new("RGB", size, (16, 20, 26))
    ImageDraw.Draw(image).rectangle((30, 30, 180, 140), fill=(90, 40, 30))
    return image


def _input(size=(1280, 720)) -> Image.Image:
    image = _base(size)
    width, height = size
    draw = ImageDraw.Draw(image)
    draw.rectangle((int(width * 0.30), int(height * 0.20), int(width * 0.70), int(height * 0.60)),
                   fill=(28, 32, 40))
    draw.rectangle((int(width * 0.33), int(height * 0.28), int(width * 0.67), int(height * 0.33)),
                   fill=(226, 228, 232))
    return image


def _result(size=(1280, 720)) -> Image.Image:
    image = _input(size)
    width, height = size
    side = int(height * 0.05)
    origin_x, origin_y = int(width * 0.36), int(height * 0.40)
    ImageDraw.Draw(image).rectangle((origin_x, origin_y, origin_x + side, origin_y + side), fill=(190, 70, 40))
    return image


def _watch(image, **kwargs):
    session = SearchWatchSession(_subject())
    return session.update(image, frame_age_sec=0.2, process_token="7156", **kwargs)


def test_closed_field_and_one_result_stay_distinct(monkeypatch):
    clicks = []
    monkeypatch.setattr("modules.ui_nav.actions.click_client", lambda *args, **kwargs: clicks.append(args))
    closed = _watch(_base())
    opened = _watch(_input())
    visible = _watch(_result())
    wide = _watch(_result((1600, 900)))
    assert closed.state == SEARCH_NOT_OPEN
    assert opened.state == SEARCH_INPUT_VISIBLE
    assert visible.state == TARGET_IDENTITY_UNCONFIRMED
    assert visible.reason == "result_without_steam_id64"
    assert visible.identity_trusted is False
    assert wide.state == TARGET_IDENTITY_UNCONFIRMED
    assert visible.friend_code == "33334444"
    assert visible.party_code == "PC02-CODE"
    assert visible.party_code != visible.friend_code
    assert visible.to_dict()["pair_ready"] is False
    assert visible.to_dict()["same_lobby_verified"] is False
    assert clicks == []
    assert TRUSTED_SEARCH_IDENTITY_SOURCES == frozenset()
    friends = _base()
    draw = ImageDraw.Draw(friends)
    for index in range(8):
        y = 40 + index * 70
        draw.rectangle((1088, y, 1136, y + 48), fill=(180, 50, 40))
    assert _watch(friends).state == SEARCH_NOT_OPEN


def test_trusted_source_can_match_or_reject_and_pixels_cannot():
    image = _result()
    named = IdentityAttestation(FOLLOWER, "display_name", source_ok=True)
    assert _watch(image, attestation=named).state == TARGET_IDENTITY_UNCONFIRMED
    wrong = IdentityAttestation(OTHER, "test_fixture", source_ok=True)
    mismatch = _watch(image, attestation=wrong, trusted_sources=TEST_SOURCE)
    assert mismatch.state == TARGET_MISMATCH
    assert mismatch.identity_trusted is False
    right = IdentityAttestation(FOLLOWER, "test_fixture", source_ok=True)
    verified = _watch(image, attestation=right, trusted_sources=TEST_SOURCE)
    assert verified.state == TARGET_IDENTITY_VERIFIED
    assert verified.identity_trusted is True
    assert verified.clicks == ()
    field_only = _watch(_input(), attestation=right, trusted_sources=TEST_SOURCE)
    assert field_only.state == SEARCH_INPUT_VISIBLE


def test_stale_occluded_process_change_and_cancel_do_not_verify():
    image = _result()
    session = SearchWatchSession(_subject())
    stale = session.update(image, frame_age_sec=3.0, process_token="7156")
    assert stale.state == UNKNOWN and stale.reason == "stale_frame"
    covered = session.update(image, frame_age_sec=0.2, process_token="7156", window_reason="window_occluded")
    assert covered.state == UNKNOWN and covered.reason == "window_occluded"
    black = session.update(Image.new("RGB", (1280, 720), (0, 0, 0)), frame_age_sec=0.2, process_token="7156")
    assert black.state == CAPTURE_UNUSABLE
    session.update(image, frame_age_sec=0.2, process_token="7156")
    changed = session.update(image, frame_age_sec=0.2, process_token="9999",
                             attestation=IdentityAttestation(FOLLOWER, "test_fixture", source_ok=True),
                             trusted_sources=TEST_SOURCE)
    assert changed.state == UNKNOWN and changed.reason == "process_changed"
    assert changed.identity_trusted is False
    session.cancel()
    after = session.update(image, frame_age_sec=0.2, process_token="7156",
                           attestation=IdentityAttestation(FOLLOWER, "test_fixture", source_ok=True),
                           trusted_sources=TEST_SOURCE)
    assert after.reason == "cancelled"
    assert after.state != TARGET_IDENTITY_VERIFIED


def test_a_visible_result_does_not_send_an_invite_or_mark_the_pair_ready():
    watch = _watch(_result(), attestation=IdentityAttestation(FOLLOWER, "test_fixture", source_ok=True),
                   trusted_sources=TEST_SOURCE)
    assert watch.state == TARGET_IDENTITY_VERIFIED
    action = decide_party_invite(
        Observation("pc1", 1, steam_running=True, cs2_running=True, steam_id64=LEADER,
                    identity=Identity.STEAM_LOCAL, screen=Screen.MAIN_MENU),
        {"party_code": "PC02-CODE", "expected_party_code": "PC02-CODE", "steam_id64": FOLLOWER},
        local_steam=LEADER, window_ok=True, input_busy=False, cancelled=False,
        ui_verified=True, already=False, search=None,
    )
    assert action.clicks == ()
    leader = AccountProfile("a", LEADER, "Alpha", "11112222", "pc1", "pair-1", Role.LEADER, "")
    follower = AccountProfile("b", FOLLOWER, "Bravo", "33334444", "pc2", "pair-1", Role.FOLLOWER, "PC02-CODE")
    formation = PairFormation("run-dry-1", leader, follower, timeout_sec=100.0)
    formation.start(0.0)
    formation.tick(
        1.0,
        Observation("pc1", 1, steam_running=True, cs2_running=True, steam_id64=LEADER,
                    identity=Identity.STEAM_LOCAL, screen=Screen.MAIN_MENU),
        Observation("pc2", 1, steam_running=True, cs2_running=True, steam_id64=FOLLOWER,
                    identity=Identity.STEAM_LOCAL, screen=Screen.MAIN_MENU),
        search=None,
    )
    assert formation.pair_ready is False
    assert formation.outcome != "PAIR_READY"
    assert watch.to_dict()["pair_ready"] is False
