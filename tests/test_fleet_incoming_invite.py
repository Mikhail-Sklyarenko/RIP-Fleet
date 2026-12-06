"""Passive incoming invite on real 1280x720 frames. No clicks and no CS2 launch."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from core.wingman_fleet.models import IncomingInvite, Observation, _incoming_invite
from modules.fleet_agent.incoming_invite import (
    INVITE_FRAME_INVALID,
    INVITE_FROM_EXPECTED_SENDER,
    INVITE_NOT_VISIBLE,
    INVITE_SENDER_UNVERIFIED,
    _sender_step,
    classify_incoming,
)
from modules.fleet_agent.lobby_party import LOBBY_2_OF_2_VISIBLE, party_block_visible
from panel.rip.overview import INCOMING_UNVERIFIED, build_overview

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "invite_reference" / "screenshots"
CLIENT = ROOT / "data" / "logs" / "fleet" / "pc1" / "20261104T095010Z_invite_obs.png"
GONE = ROOT / "data" / "logs" / "fleet" / "pc1" / "20261104T094942Z_invite_obs.png"
PARTY = Path(r"C:\FSM_Research\LOBBY_OBSERVABILITY\PC02\D_20261018T163857.888209Z.png")
STEAM_A = "76561198000000010"
STEAM_B = "76561198000000011"


def _png(path: Path):
    with Image.open(path) as image:
        return image.convert("RGB")


def test_real_client_card_is_visible_but_the_sender_is_not_identified():
    assert CLIENT.is_file()
    frame = _png(CLIENT)
    assert frame.size == (1280, 720)
    seen = classify_incoming(frame)
    assert seen["step"] == INVITE_SENDER_UNVERIFIED
    assert seen["reason"] == "sender_not_readable"
    assert seen["sender_verified"] is False
    assert seen["same_lobby_verified"] is False
    assert seen["box"]
    again = classify_incoming(frame)
    assert again == seen


def test_saved_reference_is_not_a_client_frame():
    frame = _png(SHOTS / "06_invite_received_pc01.png")
    assert frame.size != (1280, 720)
    seen = classify_incoming(frame)
    assert seen["step"] == INVITE_FRAME_INVALID
    assert seen["reason"] == "uncalibrated_resolution"


def test_absence_frames_are_not_an_incoming_invite():
    paths = [
        SHOTS / "05_invite_sent_confirmation.png",
        SHOTS / "01_friends_sidebar.png",
        SHOTS / "03_player_found.png",
        ROOT / "data" / "logs" / "fleet" / "lobby_create" / "20261102T111602Z_WINGMAN_MAP_READY.png",
        PARTY,
        GONE,
    ]
    for path in paths:
        assert path.is_file(), path.name
        assert classify_incoming(_png(path))["step"] == INVITE_NOT_VISIBLE


def test_invite_disappears_on_the_next_real_frame():
    first = classify_incoming(_png(CLIENT))
    second = classify_incoming(_png(GONE))
    assert first["step"] == INVITE_SENDER_UNVERIFIED
    assert second["step"] == INVITE_NOT_VISIBLE
    assert classify_incoming(_png(CLIENT))["step"] == INVITE_SENDER_UNVERIFIED


def test_bad_frame_is_not_a_missing_invite():
    assert classify_incoming(None)["step"] == INVITE_FRAME_INVALID
    assert classify_incoming(Image.new("RGB", (1280, 720)))["step"] == INVITE_FRAME_INVALID
    lost = classify_incoming(_png(CLIENT), window_reason="window_occluded")
    assert lost["step"] == INVITE_FRAME_INVALID
    assert lost["step"] != INVITE_NOT_VISIBLE


def test_known_sender_must_match_and_is_not_read_from_the_real_card():
    matched, reason = _sender_step(STEAM_A, STEAM_A)
    other, other_reason = _sender_step(STEAM_B, STEAM_A)
    assert matched == INVITE_FROM_EXPECTED_SENDER and reason == "sender_matched"
    assert other == INVITE_SENDER_UNVERIFIED and other_reason == "sender_differs"
    assert classify_incoming(_png(CLIENT), expected_steam_id64=STEAM_A)["step"] == INVITE_SENDER_UNVERIFIED


def test_party_block_stays_separate_from_the_invite_card():
    party = _png(PARTY)
    assert party_block_visible(party) is True
    assert classify_incoming(party)["step"] == INVITE_NOT_VISIBLE
    card = _png(CLIENT)
    assert party_block_visible(card) is False
    assert classify_incoming(card)["step"] == INVITE_SENDER_UNVERIFIED


def test_status_roundtrip_does_not_keep_a_missing_card():
    raw = _incoming_invite({
        "step": INVITE_SENDER_UNVERIFIED,
        "reason": "sender_not_readable",
        "sender_verified": True,
        "steam_id64": STEAM_A,
    })
    assert raw == IncomingInvite(INVITE_SENDER_UNVERIFIED, "sender_not_readable")
    assert raw.to_dict()["sender_verified"] is False
    assert raw.to_dict()["same_lobby_verified"] is False
    empty = Observation.from_dict({"agent_id": "pc1", "sequence": 1})
    assert empty.incoming_invite == IncomingInvite()
    assert empty.lobby_party.step == ""


def test_panel_shows_the_unverified_card_and_not_the_lobby_count():
    from tests.test_panel_overview import OTHER, STEAM, _agent, _slot, _source
    card = {"step": INVITE_SENDER_UNVERIFIED, "reason": "sender_not_readable", "sender_verified": False}
    view = build_overview(_source(
        slots=[_slot(1, "pc2", STEAM, "Alpha"), _slot(2, "pc1", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=OTHER, incoming_invite=card, seen_ago=0.4)},
        pairs=[{"pair_id": "pair-1", "state": "lobby_accept", "reason": ""}],
    ))
    assert INCOMING_UNVERIFIED in view.lobby
    assert "Лобби собрано: 2/2" not in view.lobby
    assert "не является лобби 2/2" in view.lobby_detail
    stale = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(incoming_invite=card, seen_ago=30)},
    ))
    assert INCOMING_UNVERIFIED not in stale.lobby


def test_reader_does_not_press_the_card():
    source = (ROOT / "modules" / "fleet_agent" / "incoming_invite.py").read_text(encoding="utf-8")
    assert "click_client" not in source
    assert "press_escape" not in source
    assert "mouse_event" not in source
    assert LOBBY_2_OF_2_VISIBLE not in source
