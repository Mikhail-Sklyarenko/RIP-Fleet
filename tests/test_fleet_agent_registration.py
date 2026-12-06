"""Computer registration is an agent id plus a one-time code. It is not a Steam slot."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from core.wingman_fleet.assignments import AssignmentBook, AssignmentError
from core.wingman_fleet.coordinator import Coordinator
from core.wingman_fleet.roster import FleetRoster, RosterError, slot_fields_error
from core.wingman_fleet.server import FleetServer
from core.wingman_fleet.store import FleetStore
from panel.controller import PanelController
from panel.rip.directory import build_directory
from panel.rip.registration import issue_code, operator_log_line

LEADER = "76561198000000011"
FOLLOWER = "76561197960287930"
TOKEN = "t" * 32
OPERATOR = "o" * 32


def _post(url: str, payload: dict, headers: dict | None = None) -> tuple[int, dict]:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_pc3_registers_without_a_steam_account(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    book = AssignmentBook(store, clock=lambda: 1000.0)
    agent_id, code = issue_code(book, "pc3")
    assert agent_id == "pc3"
    token = book.claim_enrollment("pc3", code)
    assert book.registration_state("pc3") == "registered"
    assert book.current() == ""
    assert store.db.execute("SELECT COUNT(*) FROM preparation_slots").fetchone()[0] == 0
    assert store.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0] == 0
    stored = store.db.execute("SELECT code_hash FROM enrollments WHERE agent_id='pc3'").fetchone()
    assert stored is None
    assert token not in json.dumps(book.registration_public())
    store.close()


def test_claim_without_a_code_is_refused(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    book = AssignmentBook(store, clock=lambda: 1000.0)
    with pytest.raises(AssignmentError):
        book.claim_enrollment("pc3", "")
    with pytest.raises(AssignmentError):
        book.claim_enrollment("pc3", "ab" * 16)
    assert book.registration_state("pc3") == "unregistered"
    store.close()


def test_code_for_one_agent_does_not_register_another(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    book = AssignmentBook(store, clock=lambda: 1000.0)
    code = book.open_enrollment("pc3")
    with pytest.raises(AssignmentError):
        book.claim_enrollment("pc4", code)
    assert book.registration_state("pc3") == "unregistered"
    assert book.registration_state("pc4") == "unregistered"
    book.claim_enrollment("pc3", code)
    assert book.registration_state("pc3") == "registered"
    store.close()


def test_code_expires_after_300_seconds_and_cannot_be_reused(tmp_path):
    now = [1000.0]
    store = FleetStore(tmp_path / "coord.db")
    book = AssignmentBook(store, clock=lambda: now[0])
    code = book.open_enrollment("pc3")
    now[0] = 1300.0
    assert book.claim_enrollment("pc4", book.open_enrollment("pc4"))
    fresh = AssignmentBook(store, clock=lambda: now[0])
    now[0] = 1000.0 + 301
    with pytest.raises(AssignmentError):
        fresh.claim_enrollment("pc3", code)
    assert fresh.registration_state("pc3") == "unregistered"
    now[0] = 2000.0
    issued = fresh.open_enrollment("pc3")
    token = fresh.claim_enrollment("pc3", issued)
    with pytest.raises(AssignmentError):
        fresh.claim_enrollment("pc3", issued)
    assert fresh.authorize("pc3", token) == "registered"
    store.close()


def test_code_is_not_issued_on_the_agent_port(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    book = AssignmentBook(store, clock=lambda: 1000.0)
    coord = Coordinator(store, token=TOKEN, operator_token=OPERATOR, clock=lambda: 1000.0)
    coord.assignments = book
    server = FleetServer(coord, host="127.0.0.1", port=0).start()
    try:
        refused, _body = _post(
            f"http://127.0.0.1:{server.port}/v1/enroll",
            {"agent_id": "pc3", "code": TOKEN},
        )
        blocked, _denied = _post(
            f"http://127.0.0.1:{server.port}/v1/operator",
            {"agent_id": "pc3", "command": "enroll"},
            {"Authorization": f"Bearer {TOKEN}"},
        )
        heartbeat, _beat = _post(
            f"http://127.0.0.1:{server.port}/v1/heartbeat",
            {"token": TOKEN, "agent_token": TOKEN, "observation": {"agent_id": "pc3", "sequence": 1}},
        )
        operator, _ignored = _post(
            f"http://127.0.0.1:{server.port}/v1/operator",
            {"agent_id": "pc3", "command": "enroll"},
            {"Authorization": f"Bearer {OPERATOR}"},
        )
    finally:
        server.stop()
    assert refused == 403 and blocked == 403 and heartbeat == 403 and operator == 400
    assert book.registration_state("pc3") == "unregistered"
    public = json.dumps(coord.status())
    assert TOKEN not in public and OPERATOR not in public
    store.close()


def test_registration_survives_reopen_and_pc4_uses_the_same_path(tmp_path):
    path = tmp_path / "coord.db"
    store = FleetStore(path)
    book = AssignmentBook(store, clock=lambda: 1000.0)
    pc1 = book.claim_enrollment("pc1", book.open_enrollment("pc1"))
    pc2 = book.claim_enrollment("pc2", book.open_enrollment("pc2"))
    _agent, code = issue_code(book, "pc4")
    pc4 = book.claim_enrollment("pc4", code)
    store.close()
    again = AssignmentBook(FleetStore(path), clock=lambda: 5000.0)
    assert again.authorize("pc1", pc1) == "registered"
    assert again.authorize("pc2", pc2) == "registered"
    assert again.authorize("pc4", pc4) == "registered"
    assert again.registration_state("pc3") == "unregistered"
    again.store.close()


def test_issue_log_omits_the_code_and_existing_pair_rules_stay(tmp_path):
    store = FleetStore(tmp_path / "coord.db")
    book = AssignmentBook(store, clock=lambda: 1000.0)
    lines: list[str] = []

    class Desk:
        def __init__(self):
            self.book = book
            self.notice = ""
            self.error = ""

    ctrl = PanelController.__new__(PanelController)
    ctrl.fleet_desk = lambda: Desk()
    ctrl.append_log = lines.append
    ctrl.refresh_fleet_dashboard = lambda: None
    shown = PanelController.issue_computer_code(ctrl, " PC3 ")
    code = shown.split(":", 1)[1].split(".", 1)[0].strip()
    assert code and code not in "\n".join(lines)
    assert operator_log_line("pc3") in lines
    assert code not in json.dumps(book.registration_public())
    assert book.registration_state("pc1") == "unregistered"
    roster = FleetRoster(token="roster-token")
    roster.set_slot(1, agent_id="pc1", steam_id64=LEADER, display_name="Alpha")
    roster.set_slot(2, agent_id="pc2", steam_id64=FOLLOWER, display_name="Bravo")
    with pytest.raises(RosterError):
        roster.set_slot(3, agent_id="pc3", steam_id64=LEADER, display_name="Charlie")
    with pytest.raises(RosterError):
        roster.set_slot(3, agent_id="pc3", steam_id64="1", display_name="Charlie")
    assert slot_fields_error(3, "pc3", "", "") == "fleet slot 3: заполните агента, SteamID64 и имя вместе"
    assert roster.slots[1]["steam_id64"] == LEADER
    assert roster.slots[2]["agent_id"] == "pc2"
    store.close()


def test_registered_pc3_without_an_account_is_shown():
    source = {
        "coordinator_running": True,
        "agents": {
            "pc1": {"link": "healthy", "seen_ago": 0.4, "computer": "pc-01"},
            "pc2": {"link": "healthy", "seen_ago": 0.5, "computer": "pc-02"},
            "pc3": {"link": "healthy", "seen_ago": 1.2, "computer": "office-3", "steam_id64": ""},
        },
        "registrations": [
            {"agent_id": "pc1", "registration": "registered"},
            {"agent_id": "pc2", "registration": "registered"},
            {"agent_id": "pc3", "registration": "registered"},
            {"agent_id": "pc4", "registration": "pending"},
        ],
        "slots": [
            {"slot": 1, "agent_id": "pc1", "steam_id64": LEADER, "display_name": "Alpha"},
            {"slot": 2, "agent_id": "pc2", "steam_id64": FOLLOWER, "display_name": "Bravo"},
        ],
        "catalogs": {},
    }
    view = build_directory(source)
    by_id = {card.agent_id: card for card in view.computers}
    pc3 = by_id["pc3"]
    assert pc3.registration == "Зарегистрирован"
    assert pc3.link == "На связи"
    assert pc3.account_assigned == "Аккаунт не назначен"
    assert pc3.computer_name == "office-3"
    assert pc3.heartbeat == "Heartbeat 1 с назад"
    assert by_id["pc1"].account_assigned == "Alpha"
    assert by_id["pc2"].account_assigned == "Bravo"
    assert by_id["pc4"].registration == "Ожидает код"
    assert by_id["pc4"].link == "Не в сети"
    assert by_id["pc4"].account_assigned == "Аккаунт не назначен"
    rendered = str(view)
    assert LEADER not in rendered and FOLLOWER not in rendered
