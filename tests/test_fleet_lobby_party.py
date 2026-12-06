"""Passive 2/2 rail. Real frames, no clicks, no Steam, no CS2 process."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from core.wingman_fleet.models import LobbyParty, Observation, _lobby_party
from modules.fleet_agent.lobby_invite import INVITE_CLICK, ROW_ANCHOR
from modules.fleet_agent.lobby_party import (
    LOBBY_2_OF_2_VISIBLE,
    LOBBY_FRAME_INVALID,
    LOBBY_NOT_CONFIRMED,
    PARTY_BOX,
    PartyWatch,
    party_block_visible,
)
from panel.rip.computers_page import ComputersPage
from panel.rip.overview import (
    ACCEPT_CLICKED_TEXT, ASSEMBLED, INCOMING_UNVERIFIED, lobby_assembled,
)
from panel.rip.shell import RipShell

ROOT = Path(r"C:\FSM_Research\LOBBY_OBSERVABILITY")
SHOTS = Path(__file__).resolve().parents[1] / "invite_reference" / "screenshots"
LEADER = ROOT / "PC02" / "D_20261018T163857.888209Z.png"
GUEST = ROOT / "PC01" / "D_20261018T164231.118934Z.png"


def _png(path: Path) -> Image.Image:
    with Image.open(path) as image:
        return image.convert("RGB")


def test_real_two_player_frames_show_the_right_rail_only():
    assert LEADER.is_file() and GUEST.is_file()
    leader = _png(LEADER)
    guest = _png(GUEST)
    assert leader.size == guest.size == (1280, 720)
    assert party_block_visible(leader) is True
    assert party_block_visible(guest) is True
    assert PARTY_BOX == (1238, 0, 1280, 164)
    outside = leader.crop((0, 0, 1238, 720))
    assert outside.size[0] < leader.size[0]


def test_absence_of_the_rail_is_not_two_of_two():
    absent = [
        ROOT / "PC02" / "A_20261018T161820.984042Z.png",
        ROOT / "PC02" / "B_20261018T162506.785922Z.png",
        ROOT / "PC02" / "C_20261018T162824.395888Z.png",
        ROOT / "PC01" / "B_20261018T162133.965216Z.png",
        SHOTS / "05_invite_sent_confirmation.png",
        SHOTS / "03_player_found.png",
        SHOTS / "01_friends_sidebar.png",
        Path(__file__).resolve().parents[1] / "data" / "logs" / "fleet" / "lobby_create" / "20261102T111602Z_WINGMAN_MAP_READY.png",
    ]
    for path in absent:
        assert path.is_file(), path.name
        assert party_block_visible(_png(path)) is False


def test_open_search_does_not_hide_the_right_rail():
    base = _png(SHOTS / "05_invite_sent_confirmation.png")
    party = _png(LEADER)
    before = base.getpixel((640, 360))
    base.paste(party.crop(PARTY_BOX), PARTY_BOX[:2])
    assert party_block_visible(base) is True
    assert base.getpixel((640, 360)) == before


def test_three_consecutive_frames_confirm_and_a_gap_does_not():
    frame = _png(LEADER)
    empty = _png(SHOTS / "05_invite_sent_confirmation.png")
    watch = PartyWatch()
    assert watch.see(frame)["step"] == LOBBY_NOT_CONFIRMED
    assert watch.see(frame)["reason"] == "waiting_for_frames"
    seen = watch.see(frame)
    assert seen["step"] == LOBBY_2_OF_2_VISIBLE
    assert seen["streak"] == 3
    assert seen["same_lobby_verified"] is False
    assert seen["region"] == list(PARTY_BOX)
    assert watch.see(empty)["step"] == LOBBY_NOT_CONFIRMED
    assert watch.see(frame)["step"] == LOBBY_NOT_CONFIRMED


def test_bad_frame_is_not_an_empty_lobby():
    frame = _png(LEADER)
    watch = PartyWatch()
    watch.see(frame)
    watch.see(frame)
    lost = watch.see(frame, window_reason="window_missing")
    assert lost["step"] == LOBBY_FRAME_INVALID
    assert lost["step"] != LOBBY_NOT_CONFIRMED
    assert watch.see(frame.resize((1281, 721)))["step"] == LOBBY_FRAME_INVALID
    assert watch.see(None)["step"] == LOBBY_FRAME_INVALID
    black = Image.new("RGB", (1280, 720), (0, 0, 0))
    assert party_block_visible(black) is None
    assert watch.see(black)["step"] == LOBBY_FRAME_INVALID


def test_status_reaches_the_model_without_a_roster_claim():
    raw = _lobby_party({
        "step": LOBBY_2_OF_2_VISIBLE,
        "reason": "visible_three_frames",
        "same_lobby_verified": True,
        "steam_id64": "76561198000000010",
    })
    assert raw == LobbyParty(LOBBY_2_OF_2_VISIBLE, "visible_three_frames")
    assert raw.to_dict()["same_lobby_verified"] is False
    assert "steam" not in raw.to_dict()
    again = Observation.from_dict({
        "agent_id": "pc2", "sequence": 1, "lobby_party": raw.to_dict(),
    })
    assert again.lobby_party.step == LOBBY_2_OF_2_VISIBLE
    assert again.lobby_party.reason == "visible_three_frames"


def test_panel_shows_the_assembled_lobby_on_a_fresh_computer():
    observed = {"seen_ago": 0.5, "lobby_party": {"step": LOBBY_2_OF_2_VISIBLE, "same_lobby_verified": False}}
    assert lobby_assembled(observed) is True
    assert lobby_assembled({"seen_ago": 0.5, "lobby_party": {"step": LOBBY_NOT_CONFIRMED}}) is False
    assert lobby_assembled({"seen_ago": 30, "lobby_party": {"step": LOBBY_2_OF_2_VISIBLE}}) is False
    page = ComputersPage.__new__(ComputersPage)
    page._lobby_overlay = {}
    page._lobbying = ""
    page._selected = ""
    page._busy = False
    page._built = False
    page.directory = SimpleNamespace(accounts=[SimpleNamespace(key="pc2:leader", agent_id="pc2")])
    page._source = {"agents": {"pc2": observed}}
    page._note_party()
    assert page._lobby_overlay["pc2:leader"] == (ASSEMBLED, "ok")
    page._source = {"agents": {"pc2": {"seen_ago": 0.2, "lobby_party": {"step": LOBBY_FRAME_INVALID}}}}
    page._note_party()
    assert "pc2:leader" not in page._lobby_overlay


class _Result:
    def __init__(self, text: str = "") -> None:
        self.text = text

    def cget(self, key: str) -> str:
        assert key == "text"
        return self.text

    def configure(self, **kwargs) -> None:
        if "text" in kwargs:
            self.text = kwargs["text"]


def _party_page(text: str = "") -> ComputersPage:
    page = ComputersPage.__new__(ComputersPage)
    page._lobby_overlay = {}
    page._lobbying = ""
    page._selected = "pc1"
    page._busy = False
    page._built = True
    page.result = _Result(text)
    page.directory = SimpleNamespace(accounts=[SimpleNamespace(key="pc1:player", agent_id="pc1")])
    page._source = {}
    return page


def _seen(step: str, age: float = 0.4, **extra) -> dict:
    observed = {"seen_ago": age, "lobby_party": {"step": step, "same_lobby_verified": False}}
    observed.update(extra)
    return {"agents": {"pc1": observed}}


def test_assembled_line_follows_the_open_computer_without_extra_memory():
    page = _party_page()
    page._source = _seen(LOBBY_NOT_CONFIRMED)
    page._note_party()
    assert page.result.text == ""
    assert "pc1:player" not in page._lobby_overlay

    page._source = _seen(LOBBY_2_OF_2_VISIBLE)
    page._note_party()
    assert page.result.text == ASSEMBLED
    assert page._lobby_overlay["pc1:player"] == (ASSEMBLED, "ok")
    assert page._selected == "pc1"

    page._source = _seen(LOBBY_NOT_CONFIRMED)
    page._note_party()
    assert page.result.text == ""
    assert "pc1:player" not in page._lobby_overlay
    assert page._selected == "pc1"

    page._source = _seen(LOBBY_2_OF_2_VISIBLE)
    page._note_party()
    assert page.result.text == ASSEMBLED
    assert page._lobby_overlay["pc1:player"] == (ASSEMBLED, "ok")


def test_stale_or_missing_agent_drops_only_the_assembled_line():
    page = _party_page(ASSEMBLED)
    page._lobby_overlay["pc1:player"] = (ASSEMBLED, "ok")
    page._source = _seen(LOBBY_2_OF_2_VISIBLE, age=30)
    page._note_party()
    assert page.result.text == ""
    assert "pc1:player" not in page._lobby_overlay

    page.result.text = ASSEMBLED
    page._lobby_overlay["pc1:player"] = (ASSEMBLED, "ok")
    page._source = {"agents": {}}
    page._note_party()
    assert page.result.text == ""
    assert "pc1:player" not in page._lobby_overlay

    page.result.text = "Не удалось сохранить аккаунт."
    page._lobby_overlay["pc1:player"] = ("Готовится", "muted")
    page._source = _seen(LOBBY_NOT_CONFIRMED)
    page._note_party()
    assert page.result.text == "Не удалось сохранить аккаунт."
    assert page._lobby_overlay["pc1:player"] == ("Готовится", "muted")

    page.result.text = "Запускается"
    page._note_party()
    assert page.result.text == "Запускается"
    assert page._selected == "pc1"


def test_incoming_and_accept_lines_stay_when_the_lobby_ends():
    page = _party_page(ASSEMBLED)
    page._lobby_overlay["pc1:player"] = (ASSEMBLED, "ok")
    page._source = _seen(
        LOBBY_NOT_CONFIRMED,
        incoming_invite={"step": "INVITE_SENDER_UNVERIFIED", "sender_verified": False},
    )
    page._note_party()
    page._note_incoming()
    assert page.result.text == INCOMING_UNVERIFIED
    assert "pc1:player" not in page._lobby_overlay

    page.result.text = ACCEPT_CLICKED_TEXT
    page._source = _seen(
        LOBBY_NOT_CONFIRMED,
        invite_accept={"step": "ACCEPT_CLICKED", "sender_verified": False, "same_lobby_verified": False},
    )
    page._note_party()
    page._note_accept()
    assert page.result.text == ACCEPT_CLICKED_TEXT
    assert page._selected == "pc1"


def test_open_computers_page_receives_the_periodic_refresh():
    calls = []
    page = SimpleNamespace(update=lambda source, read_error="": calls.append((source, read_error)))
    shell = SimpleNamespace(
        _page="computers", _computers_page=page, _source={"agents": {"pc1": {}}}, _read_error="",
    )
    RipShell._paint_computers(shell)
    assert calls == [({"agents": {"pc1": {}}}, "")]
    shell._page = "overview"
    RipShell._paint_computers(shell)
    assert calls == [({"agents": {"pc1": {}}}, "")]


def test_invite_points_and_this_reader_do_not_click():
    assert ROW_ANCHOR == (535, 366)
    assert INVITE_CLICK == (615, 440)
    source = Path(__file__).resolve().parents[1].joinpath("modules", "fleet_agent", "lobby_party.py").read_text(encoding="utf-8")
    assert "click_client" not in source
    assert "press_escape" not in source
    assert "mouse_event" not in source
