"""Menu observer, match fingerprint parser and fail-closed live command path."""
from __future__ import annotations

import hashlib
from pathlib import Path
import pytest

from PIL import Image, ImageDraw, ImageFont

from core.wingman_fleet.models import Command, CommandType, ResultStatus, Screen
from modules.fleet_agent.match_status import fingerprint_from_names, parse_status
from modules.fleet_agent.observe import MenuObserver, STREAK_NEED, load_spec
from modules.fleet_agent.search_timer import SearchTimerWatch
from modules.ui_nav.coords import load_nav_coords
from modules.ui_nav.detectors import WingmanMenuState, detect_wingman_menu
from modules.ui_nav.menu_labels import ACCEPT_BUTTON, wingman_label_present

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "wingman_fleet"


def _frame(hits=()):
    im = Image.new("RGB", (1280, 720), (18, 20, 24))
    draw = ImageDraw.Draw(im)
    font = ImageFont.load_default()
    if "play" in hits:
        draw.rectangle((633, 12, 685, 30), fill=(240, 240, 240))
        draw.rectangle((529, 12, 604, 30), fill=(230, 230, 230))
        draw.rectangle((789, 12, 841, 30), fill=(230, 230, 230))
        draw.text((640, 14), "PLAY", fill=(10, 10, 10), font=font)
    if "wingman" in hits:
        draw.rectangle((720, 78, 820, 102), fill=(250, 250, 250))
    if "searching" in hits:
        draw.rectangle((560, 240, 720, 290), fill=(220, 220, 220))
        draw.rectangle((630, 350, 650, 370), fill=(200, 200, 200))
    if "confirm" in hits:
        draw.rectangle(
            (ACCEPT_BUTTON[0], ACCEPT_BUTTON[1], ACCEPT_BUTTON[2] - 1, ACCEPT_BUTTON[3] - 1),
            fill=(58, 184, 85),
        )
    return im


def _spec():
    return {
        "clicks": {"start_search": {"x": 1125, "y": 691}, "play": {"x": 663, "y": 20}},
        "labels": {
            "play": {"box": [633, 12, 685, 30]},
            "wingman": {"box": [720, 78, 820, 102]},
            "searching": {"box": [560, 240, 720, 290]},
            "confirm": {"box": [500, 330, 780, 380]},
        },
        "probes": {"searching": [{"x": 640, "y": 360, "rgb": [200, 200, 200], "tolerance": 20}]},
    }


def test_unknown_until_streak_and_gsi_outranks_pixels():
    obs = MenuObserver(_spec())
    ev = obs.classify(_frame(("play",)), steam_running=True, cs2_running=True)
    assert ev.state is Screen.UNKNOWN and ev.reason == "awaiting_streak"
    for _ in range(STREAK_NEED - 1):
        ev = obs.classify(_frame(("play",)), steam_running=True, cs2_running=True)
    # play_button needs loadout/news templates from disk; without them stay unknown or main
    gsi = obs.classify(None, gsi_mode="scrimcomp2v2", gsi_map="de_inferno", gsi_phase="live",
                       gsi_fresh=True, steam_running=True, cs2_running=True)
    gsi2 = obs.classify(None, gsi_mode="scrimcomp2v2", gsi_map="de_inferno", gsi_phase="live",
                        gsi_fresh=True, steam_running=True, cs2_running=True)
    assert gsi2.state is Screen.IN_MATCH
    over = obs.classify(None, gsi_mode="scrimcomp2v2", gsi_map="de_inferno", gsi_phase="gameover",
                        gsi_fresh=True, steam_running=True, cs2_running=True)
    over2 = obs.classify(None, gsi_mode="scrimcomp2v2", gsi_map="de_inferno", gsi_phase="gameover",
                         gsi_fresh=True, steam_running=True, cs2_running=True)
    assert over2.state is Screen.MATCH_RESULT
    assert obs.classify(None, steam_running=False, cs2_running=False).state is Screen.NO_STEAM


def test_search_and_confirm_need_named_evidence():
    obs = MenuObserver(_spec())
    for _ in range(STREAK_NEED):
        ev = obs.classify(_frame(("searching",)), steam_running=True, cs2_running=True)
    assert ev.state is Screen.SEARCHING
    obs = MenuObserver(_spec())
    for _ in range(STREAK_NEED):
        ev = obs.classify(_frame(("confirm",)), steam_running=True, cs2_running=True)
    assert ev.state is Screen.MATCH_CONFIRM
    wrong = MenuObserver(_spec()).classify(Image.new("RGB", (1920, 1080)), steam_running=True, cs2_running=True)
    assert wrong.reason == "uncalibrated_resolution"


def test_status_parser_ignores_score_and_uses_server_plus_names():
    text = """
hostname: Valve CS2 Server
udp/ip  : 162.1.2.3:27015
# userid name uniqueid
# 2 1 "Alpha" [U:1:1]
# 3 2 "Bravo" [U:1:2]
# 4 3 "Charlie" [U:1:3]
# 5 4 "Delta" [U:1:4]
"""
    fp = parse_status(text)
    assert fp is not None
    assert fp.server_token.startswith("162.1.2.3")
    assert set(fp.players) == {"Alpha", "Bravo", "Charlie", "Delta"}
    assert parse_status("") is None
    names = fingerprint_from_names("s1", ("Alpha", "Bravo", "Charlie", "Delta"))
    assert names.server_token == "s1"


def test_generic_hostname_and_client_steamid_are_not_endpoints():
    from modules.fleet_agent.match_status import server_endpoint
    assert parse_status('hostname: Valve CS2 Server\n# 2 1 "Alpha" [U:1:1]').server_token == ""
    for raw in ("76561198000000010", "Valve CS2 Server", "127.0.0.1:27015", "0.0.0.0:27015", "192.168.1.40"):
        assert server_endpoint(raw) == ""
    assert server_endpoint("192.168.1.40:27015") == "192.168.1.40:27015"


def test_probe_does_not_refresh_a_leftover_status_file(tmp_path):
    from types import SimpleNamespace
    from modules.fleet_agent.live import WindowsBackend
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.data = tmp_path
    (tmp_path / "status.txt").write_text('udp/ip: 192.168.1.40:27015\n# 2 1 "Alpha" [U:1:1]')
    backend.observe = lambda: SimpleNamespace(fingerprint=None)
    backend._shot = lambda action: ""
    assert not backend._probe(Command("probe", "run", "pc1", CommandType.PROBE_MATCH)).succeeded


@pytest.mark.parametrize("text,expected", [
    ("[EngineServiceManager] Client:  Connected [=[A:1:123456789:12345]:0] [last packet 0.001 sec ago]",
     "steam:[A:1:123456789:12345]"),
    ("Connected to '=[A:1:123456789:12345]:0'", "steam:[A:1:123456789:12345]"),
    ("Client: Connected [162.1.2.3:27015] [last packet 0.000 sec ago]", "162.1.2.3:27015"),
    ("Client: Connected [[2001:db8::2]:27015] [last packet 0.000 sec ago]", "[2001:db8::2]:27015"),
    ('[All] Player: udp/ip: 162.1.2.3:27015\n# 2 "Alpha" [U:1:10]', ""),
    ('# 2 "Alpha" [A:1:123456789:12345]', ""),
    ('Client: Connected [=[U:1:123456789]:0]', ""),
    ('Client: Connected [=[A:1:0:12345]:0]', ""),
    ('Client: Connected [=[A:1:123456789:1048576]:0]', ""),
    ('udp/ip: 162.1.2.3:27015\nudp/ip: 162.1.2.4:27015', ""),
    ('hostname: "162.1.2.3:27015"', ""),
    ('[SteamNetSockets] relay 162.1.2.3:27015', ""),
])
def test_status_only_recognizes_explicit_server_fields(text, expected):
    fp = parse_status(text)
    assert (fp.server_token if fp else "") == expected


def _dump_writer(directory, *, body="Client: Connected [=[A:1:123456789:12345]:0]",
                 variant="", on_write=lambda: None):
    def run(*commands):
        assert commands[1] == "status" and commands[-1] == "condump"
        begin, end = commands[0][5:], commands[2][5:]
        if variant == "absent":
            return
        if variant == "old_nonce":
            begin, end = "RIP_STATUS_BEGIN_old", "RIP_STATUS_END_old"
        content = f"udp/ip: 162.1.2.99:27015\n[Console] {begin}\n{body}\n"
        if variant != "incomplete":
            content += f"[Console] {end}\n"
        if variant == "command_echo":
            content = f"] echo {begin}\n{body}\n] echo {end}\n"
        (directory / "condump001.txt").write_text(content, encoding="utf-8")
        if variant == "ambiguous":
            (directory / "condump002.txt").write_text(content, encoding="utf-8")
        on_write()
    return run


def test_capture_uses_only_new_marked_status_and_removes_only_owned_dump(tmp_path):
    from modules.fleet_agent.match_status import capture_status
    old = tmp_path / "condump000.txt"
    old.write_text("udp/ip: 162.1.2.99:27015")
    fp, started = capture_status(tmp_path, _dump_writer(tmp_path))
    assert fp.server_token == "steam:[A:1:123456789:12345]" and fp.players == ()
    assert started > 0 and 0 <= fp.observed_age_sec < 3
    assert old.read_text() == "udp/ip: 162.1.2.99:27015"
    assert not (tmp_path / "condump001.txt").exists()


@pytest.mark.parametrize("variant", ["absent", "old_nonce", "incomplete", "command_echo", "ambiguous"])
def test_capture_never_uses_stale_partial_or_ambiguous_output(tmp_path, variant):
    from modules.fleet_agent.match_status import StatusUnavailable, capture_status
    tick = [10.0]
    def advance(seconds):
        tick[0] += seconds
    with pytest.raises(StatusUnavailable):
        capture_status(tmp_path, _dump_writer(tmp_path, variant=variant),
                       clock=lambda: tick[0], sleep=advance, timeout_sec=0.2)


def test_capture_unknown_server_and_cancel_are_not_success(tmp_path):
    from modules.fleet_agent.match_status import StatusUnavailable, capture_status
    with pytest.raises(StatusUnavailable, match="no unique server"):
        capture_status(tmp_path, _dump_writer(tmp_path, body='Client: Disconnected\n# 2 "Alpha" [U:1:1]'))
    assert not (tmp_path / "condump001.txt").exists()
    cancel = [False]
    with pytest.raises(StatusUnavailable, match="cancelled"):
        capture_status(tmp_path, _dump_writer(tmp_path, on_write=lambda: cancel.__setitem__(0, True)),
                       cancelled=lambda: cancel[0])


def test_status_proof_age_and_process_match_attempt_binding():
    from modules.fleet_agent.match_status import StatusProof
    fp = parse_status("Client: Connected [=[A:1:123456789:12345]:0]")
    binding = ("100:111111", 3, "76561198000000010", "scrimcomp2v2", "de_inferno")
    scope = ("run-1", "attempt-1")
    proof = StatusProof(fp, 10, binding, scope)
    assert proof.current(binding, scope, 11).observed_age_sec == 1
    assert proof.current(binding, scope, 40).observed_age_sec == 30
    for other_binding, other_scope, now in [
        (binding, scope, 40.01), (binding, scope, 9),
        (("100:222222", *binding[1:]), scope, 11),  # PID reused
        ((binding[0], 4, *binding[2:]), scope, 11),  # New local match
        (binding, ("run-2", "attempt-1"), 11),
        (binding, ("run-1", "attempt-2"), 11), ((), scope, 11),
    ]:
        assert proof.current(other_binding, other_scope, now) is None


def test_bound_status_sends_through_existing_heartbeat_model_and_judge():
    from core.wingman_fleet.match_proof import Verdict, judge
    from core.wingman_fleet.models import MatchFingerprint, Observation, to_dict
    names = {f"pc{i}": f"Player{i}" for i in range(1, 5)}
    fps = {a: parse_status("Client: Connected [=[A:1:123456789:12345]:0]") for a in names}
    for a in names:
        obs = Observation(a, 1, fingerprint=fps[a])
        fps[a] = Observation.from_dict(to_dict(obs)).fingerprint
    assert judge(fps, names)[0] is Verdict.SAME  # No roster required.
    fps["pc4"] = parse_status("Client: Connected [=[A:1:123456790:12345]:0]")
    assert judge(fps, names)[0] is Verdict.DIFFERENT
    fps["pc4"] = None
    assert judge(fps, names)[0] is Verdict.INSUFFICIENT
    fps["pc4"] = MatchFingerprint(fps["pc1"].server_token, (), 30.1)
    assert judge(fps, names)[0] is Verdict.INSUFFICIENT


@pytest.mark.parametrize("change", ["unchanged", "reused_pid", "new_match", "lost_gsi", "stop", "expired"])
def test_live_probe_captures_once_and_cannot_publish_after_context_loss(tmp_path, monkeypatch, change):
    from types import SimpleNamespace
    import threading
    import win32process
    from modules.fleet_agent.backend import ExecContext
    from modules.fleet_agent.input_supervisor import InputSupervisor
    from modules.fleet_agent.live import WindowsBackend
    from modules.fleet_agent.processes import Cs2Instance
    from core.wingman_fleet.models import GsiView, Identity
    backend = WindowsBackend.__new__(WindowsBackend)
    tick = [10.0]
    backend.clock = lambda: tick[0]
    backend._lock = threading.RLock()
    backend._status_proof = None
    backend._status_scope = ("", "")
    backend._status_generation = 0
    instance = Cs2Instance(100, 111, tmp_path / "game/bin/win64/cs2.exe")
    binding = (instance.token, 3, "76561198000000010", "scrimcomp2v2", "de_inferno")
    backend._status_binding = binding
    backend.inputs = InputSupervisor(release=lambda: None)
    game_dir = tmp_path / "game/csgo"
    game_dir.mkdir(parents=True)
    backend.observe = lambda: SimpleNamespace(
        cs2_running=True, screen=Screen.IN_MATCH, gsi=GsiView(age_sec=0.1), identity=Identity.GSI)
    monkeypatch.setattr("modules.fleet_agent.live.cs2_instance", lambda pid: instance)
    monkeypatch.setattr("modules.ui_nav.window.find_cs2_hwnd", lambda: 99)
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (5, 100))
    ctx = ExecContext(threading.Event(), lambda: tick[0], lambda: "")
    calls = []
    def after_dump():
        if change == "reused_pid":
            backend._status_observation(("100:222", *binding[1:]))
        elif change == "new_match":
            backend._status_observation((binding[0], 4, *binding[2:]))
        elif change == "lost_gsi":
            backend._status_observation(())
        elif change == "stop":
            backend._clear_status()
            ctx.cancel.set()
        elif change == "expired":
            tick[0] += 31
    writer = _dump_writer(game_dir, on_write=after_dump)
    def console(hwnd, *commands, cancelled):
        assert hwnd == 99 and not cancelled()
        assert backend.inputs.describe().startswith("ui:probe_match")
        calls.append(commands)
        writer(*commands)
    monkeypatch.setattr("modules.ui_nav.cs2_console.run_cs2_console_commands", console)
    cmd = Command("proof", "run-1", "pc1", CommandType.PROBE_MATCH, {"attempt_id": "attempt-1"})
    result = backend.execute(cmd, ctx)
    assert len(calls) == 1 and backend.inputs.describe() == "none"
    if change == "unchanged":
        assert result.succeeded
        fp = backend._status_observation(binding)
        assert fp.server_token == "steam:[A:1:123456789:12345]" and fp.players == ()
        tick[0] += 4
        assert backend._status_observation(binding).observed_age_sec == 4
        tick[0] += 27
        assert backend._status_observation(binding) is None
        backend._clear_status()
        assert backend._status_observation(binding) is None
    else:
        assert not result.succeeded and backend._status_proof is None


def test_gsi_match_generation_is_only_a_local_invalidation_key():
    from copy import deepcopy
    from modules.fleet_agent.gsi import FleetGsi
    tick = [10.0]
    feed = FleetGsi("unit-test-not-a-real-secret" * 2, clock=lambda: tick[0])
    payload = {"provider": {"appid": 730, "steamid": "76561198000000010"},
               "map": {"mode": "scrimcomp2v2", "name": "de_inferno", "phase": "live", "round": 3}}
    assert feed.accept(payload)
    _, generation = feed.snapshot()
    assert feed.server_token() == ""
    tick[0] += 0.3
    payload["map"]["round"] = 4
    assert feed.accept(payload) and feed.snapshot()[1] == generation
    for mutate in (
        lambda p: p["map"].update(round=0),
        lambda p: p["map"].update(phase="gameover"),
        lambda p: p["map"].update(phase="warmup"),
        lambda p: p["map"].update(name="de_nuke"),
    ):
        tick[0] += 0.3
        mutate(payload)
        feed.accept(deepcopy(payload))
        assert feed.snapshot()[1] > generation
        generation = feed.snapshot()[1]
    tick[0] += 3
    feed.accept(payload)
    assert feed.snapshot()[1] > generation and feed.server_token() == ""
def test_recorded_fixtures_and_yaml_spec():
    assert load_spec().get("clicks", {}).get("start_search")
    searching = Image.open(FIXTURE_DIR / "searching.png")
    confirm = Image.open(FIXTURE_DIR / "confirm.png")
    play = Image.open(FIXTURE_DIR / "main_menu.png")
    assert wingman_label_present(searching, "searching")
    obs = MenuObserver(_spec())
    for _ in range(STREAK_NEED):
        ev = obs.classify(searching, steam_running=True, cs2_running=True)
    assert ev.state is Screen.SEARCHING and ev.observed_at > 0
    obs = MenuObserver(_spec())
    for _ in range(STREAK_NEED):
        ev = obs.classify(confirm, steam_running=True, cs2_running=True)
    assert ev.state is Screen.MATCH_CONFIRM
    obs = MenuObserver(_spec())
    for _ in range(STREAK_NEED):
        ev = obs.classify(play, steam_running=True, cs2_running=True)
    assert ev.state is Screen.MAIN_MENU
    coords = load_nav_coords("1280x720")
    assert detect_wingman_menu(searching, coords) is WingmanMenuState.SEARCHING
    assert detect_wingman_menu(confirm, coords) is WingmanMenuState.MATCH_CONFIRM


def _client_frame(path):
    image = Image.open(path).convert("RGB")
    if image.size != (1280, 720):
        image = image.resize((1280, 720), Image.Resampling.NEAREST)
    return image


def _settled(image):
    observer = MenuObserver(load_spec())
    for _ in range(STREAK_NEED):
        event = observer.classify(image, steam_running=True, cs2_running=True)
    return event


def test_real_menu_search_and_match_ready_frames():
    """Real menu and search are not MATCH_CONFIRM. The live accept dialog is."""
    root = Path(__file__).resolve().parent / "fixtures"
    menu = _client_frame(root / "lobby_coords" / "wingman_grid_inferno_only_real.png")
    early = _client_frame(root / "search_timer" / "timer-00-02.jpg")
    search = _client_frame(root / "search_timer" / "timer-00-05.jpg")
    match = _client_frame(FIXTURE_DIR / "match_ready_real.png")
    digest = hashlib.sha256((FIXTURE_DIR / "match_ready_real.png").read_bytes()).hexdigest()
    assert digest == "3cb9daee6bdccb4e179e07555c22a9ed37bdedf8762851eb1156407dddc84f09"

    menu_event = _settled(menu)
    assert menu_event.state is Screen.PLAY_MENU
    assert menu_event.state is not Screen.MATCH_CONFIRM
    assert "confirm" not in menu_event.evidence
    assert menu_event.state is not Screen.MODAL
    assert menu_event.state is not Screen.SEARCHING

    search_event = _settled(search)
    assert search_event.state is Screen.MAIN_MENU
    assert search_event.reason == "main_menu_bar"
    assert search_event.state is not Screen.MATCH_CONFIRM
    assert "confirm" not in search_event.evidence
    assert "searching" not in search_event.evidence

    match_event = _settled(match)
    assert match_event.state is Screen.MATCH_CONFIRM
    assert match_event.reason == "confirm_banner"
    assert match_event.evidence == ("confirm",)
    assert match_event.state is not Screen.MODAL
    assert match_event.state is not Screen.SEARCHING
    coords = load_nav_coords("1280x720")
    assert detect_wingman_menu(match, coords) is WingmanMenuState.MATCH_CONFIRM
    assert detect_wingman_menu(menu, coords) is not WingmanMenuState.MATCH_CONFIRM
    assert detect_wingman_menu(search, coords) is not WingmanMenuState.MATCH_CONFIRM

    watch = SearchTimerWatch()
    assert watch.read(menu).present is False
    first = watch.read(early)
    assert first.present is True and first.confirmed is False
    confirmed = watch.read(search)
    assert confirmed.usable is True and confirmed.present is True and confirmed.confirmed is True
    cleared = watch.read(match)
    assert cleared.usable is True and cleared.present is False and cleared.confirmed is False


def test_live_backend_refuses_gameplay_without_lease(monkeypatch, tmp_path):
    monkeypatch.setenv("FARM_PANEL_DATA_DIR", str(tmp_path))
    from config.loader import ensure_config
    ensure_config()
    from modules.fleet_agent.backend import ExecContext
    from modules.fleet_agent.live import WindowsBackend
    import threading
    monkeypatch.setattr(WindowsBackend, "_install_gsi", lambda self: None)
    monkeypatch.setattr("modules.ui_nav.actions.release_all_inputs", lambda: None)
    monkeypatch.setattr("modules.combat.csgobot_ai.stop_ai", lambda: None)
    be = WindowsBackend(agent_id="pc1", capture=lambda: Image.new("RGB", (1280, 720)))
    cmd = Command("x", "run", "pc1", CommandType.START_GAMEPLAY, {"attempt_id": "w1"})
    ctx = ExecContext(threading.Event(), lambda: 0.0, lambda: "")
    res = be.execute(cmd, ctx)
    assert res.status is ResultStatus.REJECTED and res.reason == "gameplay_not_admitted"
    be.close()


def test_status_console_cancellation_closes_console_without_sending_more_commands(monkeypatch):
    import sys
    from modules.ui_nav import cs2_console
    from modules.ui_nav.errors import UiNavError
    monkeypatch.setattr(sys, "platform", "win32")
    calls, stop = [], [False]
    monkeypatch.setattr(cs2_console, "_toggle_console", lambda hwnd: calls.append("toggle"))
    monkeypatch.setattr(cs2_console.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(cs2_console, "paste_text", lambda hwnd, text: calls.append(text))
    def enter(hwnd):
        stop[0] = True
    monkeypatch.setattr(cs2_console, "press_return", enter)
    with pytest.raises(UiNavError, match="cancelled"):
        cs2_console.run_cs2_console_commands(1, "echo begin", "status", "echo end", "condump",
                                             cancelled=lambda: stop[0])
    assert calls == ["toggle", "echo begin", "toggle"]
