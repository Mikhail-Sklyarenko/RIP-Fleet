"""Overview labels and the opt-in shell. No Coordinator, Steam, or CS2 process is started."""
from __future__ import annotations

import time
import traceback

import main
from panel.rip.overview import build_overview
from panel.rip.source import collect_overview

STEAM = "76561198000000010"
OTHER = "76561198000000011"


def _slot(slot: int, agent: str = "", steam: str = "", name: str = "") -> dict:
    return {"slot": slot, "agent_id": agent, "steam_id64": steam, "display_name": name,
            "pair_id": "pair-1" if slot <= 2 else "pair-2", "role": "leader" if slot in {1, 3} else "follower"}


def _agent(**kwargs) -> dict:
    base = {
        "link": "healthy", "seen_ago": 0.4, "screen": "main_menu", "cs2_running": True,
        "steam_id64": STEAM, "identity": "steam_local", "active_command": "",
        "lobby_visual": {"state": "UNKNOWN", "same_lobby_verified": False},
    }
    base.update(kwargs)
    return base


def _source(**kwargs) -> dict:
    base = {
        "coordinator_running": True,
        "run_id": "",
        "run_state": "idle",
        "run_reason": "",
        "agents": {},
        "pairs": [],
        "local_agent": "",
        "slots": [_slot(1), _slot(2), _slot(3), _slot(4)],
        "catalogs": {},
    }
    base.update(kwargs)
    return base


def test_diag_relation_is_labeled_from_the_status_value():
    labels = {
        "SAME": "записи совпадают",
        "DIFFERENT": "записи различаются",
        "UNKNOWN": "недостаточно данных",
    }
    for value, label in labels.items():
        view = build_overview(_source(diag_relation=value))
        assert f"Диагностика: {label}." in view.operation
        assert f"Диагностика: {label}." in view.operation_detail
    missing = build_overview(_source())
    assert "Диагностика: недостаточно данных." in missing.operation
    assert "Активной операции нет" in missing.operation


def test_empty_fleet_keeps_four_computers_and_no_operation():
    view = build_overview(_source(coordinator_running=False))
    assert len(view.computers) == 4
    assert [card.title for card in view.computers] == ["PC-01", "PC-02", "PC-03", "PC-04"]
    assert view.computers[0].connection == "Координатор не запущен"
    assert view.computers[2].account.startswith("Аккаунт не назначен")
    assert "Активной операции нет" in view.operation
    assert view.metrics[3] == ("0", "Активные операции")
    assert view.notice_title == "Координатор не запущен"
    assert view.notice_action == "Запуск во вкладке Wingman"
    assert view.notice_focus == "Wingman"


def test_two_live_computers_do_not_mark_the_second_pair_connected():
    view = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc1": _agent(), "pc2": _agent(steam_id64=OTHER, link="suspect", seen_ago=4.0, cs2_running=False)},
    ))
    assert view.computers[0].connection_tone == "ok"
    assert view.computers[1].connection == "Heartbeat устарел"
    assert view.computers[1].check == "Данные устарели"
    assert view.computers[1].steam_tone != "ok"
    assert view.computers[1].cs2_tone != "ok"
    assert view.computers[1].check_tone != "ok"
    assert view.computers[1].agent_tone != "ok"
    assert "Последнее наблюдение" in view.computers[1].details
    assert "Steam: запущен" in view.computers[1].details
    assert "Heartbeat: 4 с назад" in view.computers[1].details
    assert view.computers[2].connection == "Компьютер не назначен"
    assert view.computers[3].connection == "Компьютер не назначен"
    assert "неполное" in view.lobby.split("Пара 2")[1]
    assert view.metrics[0] == ("1", "На связи")
    assert view.metrics[1] == ("2", "Слоты с ID")
    assert "подтверж" not in view.metrics[1][1].lower()
    assert view.notice_title == ""
    assert view.notice_action == ""
    assert view.computers[0].agent == "Отвечает"
    assert view.computers[0].agent_tone != "ok"


def test_catalog_without_steam_is_not_a_confirmed_account():
    view = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc2"), _slot(3), _slot(4)],
        catalogs={"pc1": [{"local_account_id": "abc", "steam_id64": "", "binding_status": "unbound"}]},
    ))
    assert "без SteamID64" in view.computers[0].problem
    assert view.computers[0].account_tone != "ok"
    assert view.computers[0].check_tone != "ok"
    assert "Без SteamID64:" in view.accounts
    assert "В черновике:" in view.accounts
    assert "не считается назначенным" in view.accounts_detail
    assert "не полностью" in view.notice
    assert view.notice_title == "Назначение неполное"
    assert view.metrics[2] == ("0", "Подтверждено")


def test_visual_pair_is_not_a_confirmed_lobby():
    visual = {"state": "PARTY_TWO_VISIBLE", "same_lobby_verified": False, "member_count": 2}
    view = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc1": _agent(lobby_visual=visual), "pc2": _agent(steam_id64=OTHER)},
        pairs=[{"pair_id": "pair-1", "state": "lobby_verify", "reason": ""}],
    ))
    assert "визуально 2/2" in view.lobby
    assert "не подтверждён" in view.lobby
    assert "Лобби подтверждено" not in view.lobby
    assert "Лобби подтверждено" not in view.lobby_detail
    assert "Визуально группа 2/2" in view.lobby_detail
    assert "этап приглашения" not in view.lobby
    assert "проверка состава" in view.lobby
    assert len(view.lobby.splitlines()) == 2


def test_three_frame_party_block_is_shown_without_a_steam_roster():
    party = {"step": "LOBBY_2_OF_2_VISIBLE", "reason": "visible_three_frames", "same_lobby_verified": False}
    view = build_overview(_source(
        slots=[_slot(1, "pc2", STEAM, "Alpha"), _slot(2, "pc1", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={
            "pc2": _agent(lobby_party=party, seen_ago=0.4),
            "pc1": _agent(steam_id64=OTHER, lobby_party={"step": "LOBBY_NOT_CONFIRMED"}),
        },
        pairs=[{"pair_id": "pair-1", "state": "lobby_verify", "reason": ""}],
    ))
    assert "Лобби собрано: 2/2" in view.lobby
    assert "Лобби собрано: 2/2" in view.lobby_detail
    assert "SteamID64" in view.lobby_detail
    assert "Лобби подтверждено" not in view.lobby
    assert len(view.lobby.splitlines()) == 2


def test_confirmed_identity_must_match_the_draft_steam():
    view = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=OTHER, identity="steam_local")},
    ))
    assert "другой SteamID64" in view.computers[0].problem
    assert view.computers[0].check_tone == "danger"
    assert view.computers[0].problem_tone == "danger"
    assert STEAM in view.computers[0].details
    assert STEAM not in view.computers[0].account
    assert view.metrics[2] == ("0", "Подтверждено")
    matched = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent()},
    ))
    assert matched.metrics[2] == ("1", "Подтверждено")
    assert matched.computers[0].check_tone == "ok"
    assert matched.computers[0].account_tone != "ok"
    assert "Steam: запущен" in matched.computers[0].steam
    assert "CS2: запущена" in matched.computers[0].cs2


def test_unknown_screen_does_not_invent_steam_and_errors_stay_visible():
    view = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM), _slot(2, "pc2", OTHER), _slot(3, "pc3"), _slot(4, "pc4")],
        agents={
            "pc1": _agent(screen="unknown", cs2_running=None),
            "pc2": _agent(screen="no_steam", steam_id64=OTHER, identity="unconfirmed", link="offline"),
            "pc3": _agent(link="healthy"),
            "pc4": _agent(link="healthy"),
        },
        run_id="run-1", run_state="running", run_reason="ожидание",
        pairs=[{"pair_id": "pair-1", "state": "manual", "reason": "нужна проверка"}],
    ))
    assert view.computers[0].steam == "Steam: неизвестно"
    assert view.computers[0].cs2 == "CS2: неизвестно"
    assert view.computers[1].steam == "Steam: не запущен"
    assert view.metrics[0] == ("3", "На связи")
    assert "Запуск идёт" in view.operation
    assert "Длительность" in view.operation
    assert "нужно ручное действие" in view.lobby
    assert view.notice_action == "Операция во вкладке Wingman"
    assert view.notice_focus == "Wingman"
    assert view.notice_action not in {"Открыть прежнюю панель", "Прежняя панель"}


class _Roster:
    def __init__(self, slots):
        self.slots = slots
        self.token = "secret-token-value"


class _Host:
    def __init__(self):
        self.calls = []
        self.coordinator = None
        self.slots = {2: {"agent_id": "pc2", "steam_id64": OTHER, "display_name": "Bravo"}}

    def roster(self):
        self.calls.append("roster")
        return _Roster(self.slots)

    def status(self):
        self.calls.append("status")
        return {"coordinator": False, "agent": None}

    def start_coordinator(self):
        self.calls.append("start")


class _Controller:
    def __init__(self):
        self.host = _Host()

    def _fleet(self):
        return self.host

    def fleet_desk(self):
        return None


def test_reader_does_not_start_the_coordinator_or_copy_the_token(monkeypatch):
    monkeypatch.setattr("panel.rip.source.read_remote_status", lambda: None)
    controller = _Controller()
    snapshot = collect_overview(controller)
    assert controller.host.calls == ["roster", "status"]
    assert snapshot["coordinator_running"] is False
    assert snapshot["slots"][1]["agent_id"] == "pc2"
    assert "secret-token-value" not in str(snapshot)


def test_remote_status_is_merged_without_starting_a_coordinator(monkeypatch):
    monkeypatch.setattr("panel.rip.source.read_remote_status", lambda: {
        "run_state": "idle",
        "diag_relation": "SAME",
        "agents": {"pc2": {"link": "healthy", "identity": "steam_local"}},
    })
    monkeypatch.setattr("panel.rip.source.read_catalog_cache", lambda: {
        "pc1": [{"local_account_id": "abc", "steam_id64": "", "binding_status": "unbound"}],
    })
    controller = _Controller()
    snapshot = collect_overview(controller)
    assert controller.host.calls == ["roster", "status"]
    assert snapshot["coordinator_running"] is True
    assert snapshot["agents"]["pc2"]["link"] == "healthy"
    assert snapshot["diag_relation"] == "SAME"
    assert snapshot["catalogs"]["pc1"][0]["steam_id64"] == ""
    assert "secret-token-value" not in str(snapshot)


def test_in_process_coordinator_is_not_read_again_over_http(monkeypatch):
    def forbidden():
        raise AssertionError("remote read")

    monkeypatch.setattr("panel.rip.source.read_remote_status", forbidden)
    monkeypatch.setattr("panel.rip.source.read_catalog_cache", lambda: {})
    controller = _Controller()
    controller.host.status = lambda: controller.host.calls.append("status") or {
        "coordinator": True, "agent": {"agent_id": "pc1"}, "agents": {}, "run_state": "idle",
    }
    snapshot = collect_overview(controller)
    assert snapshot["coordinator_running"] is True
    assert snapshot["local_agent"] == "pc1"
    assert snapshot["catalogs"] == {}


def test_remote_status_keeps_operator_auth_and_refuses_cleartext_lan(monkeypatch, tmp_path):
    import json
    from panel.rip.source import read_catalog_cache, read_remote_status

    captured = {}

    class _Response:
        def read(self):
            return json.dumps({"ok": True, "agents": {"pc1": {"link": "healthy"}}, "token": "must-not-travel"}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener_open(request, timeout=0):
        captured["url"] = request.full_url
        captured["header"] = request.get_header("X-operator-token")
        captured["timeout"] = timeout
        return _Response()

    class _Opener:
        def open(self, request, timeout=0):
            return opener_open(request, timeout)

    class _Cfg:
        wingman_fleet_url = "https://192.0.2.10:8790"
        wingman_fleet_tls_ca = "ca.pem"

    monkeypatch.setattr("config.loader.load_config", lambda: _Cfg())
    monkeypatch.setattr("config.paths.get_operator_token_path", lambda: tmp_path / "operator.bin")
    (tmp_path / "operator.bin").write_bytes(b"present")
    monkeypatch.setattr("modules.fleet_agent.credentials.load_agent_token", lambda path: "operator-secret")
    monkeypatch.setattr("modules.fleet_agent.transport.https_context", lambda ca: {"ca": ca})
    monkeypatch.setattr("panel.rip.source.urllib.request.build_opener", lambda *args: _Opener())
    body = read_remote_status()
    assert captured["url"] == "https://192.0.2.10:8790/v1/status"
    assert captured["header"] == "operator-secret"
    assert body["agents"]["pc1"]["link"] == "healthy"
    assert "operator-secret" not in str(body)
    assert "ok" not in body

    class _Clear:
        wingman_fleet_url = "http://192.0.2.10:8790"
        wingman_fleet_tls_ca = ""

    monkeypatch.setattr("config.loader.load_config", lambda: _Clear())
    assert read_remote_status() is None

    db = tmp_path / "coordinator.db"
    import sqlite3
    connection = sqlite3.connect(db)
    connection.execute(
        "CREATE TABLE catalog_cache (agent_id TEXT, local_account_id TEXT, steam_id64 TEXT,"
        " binding_status TEXT, display_name TEXT)"
    )
    connection.execute(
        "INSERT INTO catalog_cache VALUES ('pc1', 'row-1', '', 'unbound', 'Account')"
    )
    connection.commit()
    connection.close()
    monkeypatch.setattr("config.paths.get_wingman_fleet_db_path", lambda: db)
    catalogs = read_catalog_cache()
    assert catalogs == {"pc1": [{
        "local_account_id": "row-1", "login": "", "steam_id64": "",
        "binding_status": "unbound", "display_name": "Account",
    }]}
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM catalog_cache").fetchone()[0] == 1


def test_rip_flag_is_opt_in_and_defaults_off():
    parser = main.build_parser()
    assert parser.parse_args([]).rip_panel is False
    assert parser.parse_args(["--rip-panel"]).rip_panel is True


def test_shell_paints_overview_and_returns_without_a_second_root(monkeypatch):
    import customtkinter as ctk
    from panel.rip.shell import RipShell

    calls = {"classic": 0, "reads": 0}

    def collect():
        calls["reads"] += 1
        return _source(coordinator_running=False)

    root = ctk.CTk()
    root.geometry("1280x720")
    shell = RipShell(root, collect, lambda: calls.__setitem__("classic", calls["classic"] + 1))
    try:
        shell.build()
        deadline = time.time() + 2
        while calls["reads"] < 1 and time.time() < deadline:
            root.update()
            time.sleep(0.05)
        assert shell.built is True
        assert len(shell._cards) == 4
        assert calls["reads"] == 1
        shell.show("matches")
        root.update()
        shell.show("overview")
        root.update()
        shell.on_classic()
        assert calls["classic"] == 1
        assert calls["reads"] == 1
    finally:
        shell.shutdown()
        root.destroy()


def test_breakpoints_and_unconfirmed_identity_is_not_green():
    from panel.rip.layout import card_columns, metric_columns, notice_stacks, section_columns

    assert metric_columns(900) == 4
    assert metric_columns(700) == 2
    assert card_columns(900) == 2
    assert card_columns(700) == 1
    assert section_columns(700) == 1
    assert section_columns(1400) == 1
    assert notice_stacks(700) is True
    assert notice_stacks(900) is False
    view = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(identity="unconfirmed")},
    ))
    assert view.computers[0].check == "Личность не подтверждена"
    assert view.computers[0].check_tone == "warn"
    assert view.computers[0].account_tone != "ok"
    assert view.computers[0].problem_tone != "ok"
    assert view.computers[0].connection_tone == "ok"


def test_long_copy_survives_reflow_and_is_not_cut():
    import customtkinter as ctk
    from panel.rip.shell import RipShell

    raw = "Очень длинное имя аккаунта " * 8
    expected = " ".join(raw.split())
    source = _source(
        slots=[_slot(1, "pc1", STEAM, raw), _slot(2), _slot(3), _slot(4)],
        catalogs={"pc1": [{"local_account_id": "abc", "steam_id64": "", "binding_status": "unbound"}]},
    )
    root = ctk.CTk()
    root.geometry("960x560")
    shell = RipShell(root, lambda: source, lambda: None)
    try:
        shell.build()
        deadline = time.time() + 2
        while shell._last is None and time.time() < deadline:
            root.update()
            time.sleep(0.05)
        assert shell._last is not None
        assert expected in shell._cards[0].account.cget("text")
        assert len(shell._cards[0].account.cget("text")) >= len(expected)
        assert STEAM not in shell._cards[0].account.cget("text")
        assert STEAM not in shell._cards[0].check.cget("text")
        assert STEAM not in shell._cards[0].problem.cget("text")
        assert STEAM in shell._cards[0].details.cget("text")
        shell._place_metrics(640)
        assert int(shell._metrics[3].grid_info()["row"]) == 1
        shell._place_metrics(1000)
        assert int(shell._metrics[3].grid_info()["row"]) == 0
        assert int(shell._metrics[3].grid_info()["column"]) == 3
        shell._place_cards(700)
        assert int(shell._cards[1].grid_info()["column"]) == 0
        assert int(shell._cards[1].grid_info()["row"]) == 1
        shell._place_cards(1000)
        assert int(shell._cards[1].grid_info()["column"]) == 1
        shell._place_sections(700)
        assert int(shell.lobby.grid_info()["row"]) == 1
        shell._place_sections(1400)
        assert int(shell.lobby.grid_info()["row"]) == 1
        assert int(shell.accounts.grid_info()["column"]) == 0
        assert "\n" not in shell.lobby.body.cget("text") or shell.lobby.body.cget("text").count("\n") == 1
        shell.notice._fit(width=480)
        assert int(shell.notice.action.grid_info()["row"]) == 2
        assert shell.notice.action.cget("text") not in {"", "Открыть прежнюю панель", "Прежняя панель"}
        assert int(shell.notice.body.cget("wraplength")) <= 480
        shell.notice._fit(width=980)
        assert int(shell.notice.action.grid_info()["row"]) == 0
        assert int(shell.notice.body.cget("wraplength")) < 980
        error = "Сбой чтения статуса. " * 30
        shell._apply(None, error)
        assert error in shell.notice.body.cget("text")
        assert shell.notice.action.winfo_manager() == ""
    finally:
        shell.shutdown()
        root.update()
        root.destroy()


def test_stale_pair_does_not_count_as_confirmed_and_button_opens_wingman():
    import customtkinter as ctk
    from panel.rip.shell import RipShell
    from panel.ui import PanelView

    view = build_overview(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={
            "pc1": _agent(link="suspect", seen_ago=9),
            "pc2": _agent(steam_id64=OTHER, link="suspect"),
        },
    ))
    assert view.metrics[2] == ("0", "Подтверждено")
    assert view.metrics[1] == ("2", "Слоты с ID")
    assert "Личность совпала сейчас: 0" in view.accounts
    assert "В черновике: 2" in view.accounts
    assert view.computers[0].steam_tone != "ok"
    assert view.computers[0].check == "Данные устарели"
    assert "Steam: запущен" in view.computers[0].details

    class _Tabs:
        def __init__(self):
            self.name = ""

        def set(self, name):
            if name == "missing":
                raise ValueError(name)
            self.name = name

    panel = PanelView.__new__(PanelView)
    panel._config_tabs = _Tabs()
    panel.focus_tab("Wingman")
    assert panel._config_tabs.name == "Wingman"
    panel.focus_tab("missing")
    assert panel._config_tabs.name == "Wingman"

    opened = {}
    root = ctk.CTk()
    root.geometry("960x560")
    shell = RipShell(root, lambda: _source(coordinator_running=False), lambda focus="": opened.setdefault("focus", focus))
    try:
        shell.build()
        deadline = time.time() + 2
        while shell._last is None and time.time() < deadline:
            root.update()
            time.sleep(0.05)
        assert shell.notice.action.cget("text") == "Запуск во вкладке Wingman"
        shell.notice.action.invoke()
        assert opened["focus"] == "Wingman"
    finally:
        shell.shutdown()
        root.update()
        root.destroy()


def test_layout_does_not_reenter_scrollbar_draw(monkeypatch):
    """Scrollbar drawing must not lay the overview out again from inside itself."""
    import customtkinter as ctk
    from panel.rip.session import PanelSession
    from panel.rip.shell import RipShell

    scrollbar = ctk.windows.widgets.ctk_scrollbar.CTkScrollbar
    original = scrollbar.set
    depth = {"n": 0, "max": 0, "stack": ""}
    errors: list[str] = []

    def tracing_set(self, start, end):
        depth["n"] += 1
        depth["max"] = max(depth["max"], depth["n"])
        if depth["n"] >= 3 and not depth["stack"]:
            depth["stack"] = " ".join(
                frame.name for frame in traceback.extract_stack()
                if "panel" in frame.filename.replace("\\", "/")
            )
        try:
            if depth["n"] > 4:
                raise RuntimeError("scrollbar set reentered")
            return original(self, start, end)
        finally:
            depth["n"] -= 1

    scrollbar.set = tracing_set
    monkeypatch.setattr(
        "panel.rip.session.collect_overview",
        lambda _controller: _source(
            slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
            agents={"pc1": _agent(), "pc2": _agent(steam_id64=OTHER, link="suspect", seen_ago=4)},
        ),
    )

    class _Classic:
        def __init__(self, root, controller, on_rip=None):
            self.root = root
            self.closed = False
            self.on_rip = on_rip

        def build(self):
            self.frame = ctk.CTkFrame(self.root)
            self.frame.pack(fill="both", expand=True)

        def focus_tab(self, _name):
            return None

        def on_close(self):
            self.closed = True

    monkeypatch.setattr("panel.rip.session.PanelView", _Classic)
    root = ctk.CTk()
    root.geometry("1280x720")
    root.report_callback_exception = lambda _exc, val, _tb: errors.append(type(val).__name__)
    try:
        shell = RipShell(root, lambda: _source(coordinator_running=False), lambda focus="": None)
        shell.build()
        view = build_overview(_source(
            slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
            agents={"pc1": _agent(), "pc2": _agent(steam_id64=OTHER)},
            catalogs={"pc1": [{"local_account_id": "a", "steam_id64": "", "binding_status": "unbound"}]},
        ))
        for _ in range(6):
            shell._apply(view, "")
            root.update()
        root.geometry("960x560")
        root.update()
        root.update()
        shell.content._parent_canvas.yview_scroll(3, "units")
        root.update()
        shell.content._parent_canvas.yview_scroll(-3, "units")
        root.update()
        root.geometry("1280x720")
        for _ in range(8):
            shell._apply(view, "")
            root.update()
        session = PanelSession(root, object())
        session.shell = shell
        session.show_classic()
        root.update()
        session.show_rip()
        for _ in range(4):
            root.update()
        assert session.shell is not None
        assert session.classic is None
        session.shell.shutdown()
        root.update()
        root.destroy()
        assert depth["max"] <= 4, depth["max"]
        assert "_chips_fit" not in depth["stack"]
        assert "_header_fits" not in depth["stack"]
        assert errors == []
    finally:
        scrollbar.set = original


def test_return_button_goes_back_to_the_same_window(monkeypatch):
    import customtkinter as ctk
    from panel.rip.session import PanelSession
    from panel.ui import PanelView

    monkeypatch.setattr("panel.rip.session.collect_overview", lambda _controller: _source(coordinator_running=False))

    class _Farm:
        def __init__(self, root, controller, on_rip=None):
            self.root = root
            self.controller = controller
            self.on_rip = on_rip
            self.focus = ""

        def build(self):
            frame = ctk.CTkFrame(self.root)
            frame.pack(fill="both", expand=True)
            PanelView._section_return(self, frame, 0)
            self.button = frame.winfo_children()[0]

        def focus_tab(self, name):
            self.focus = name

        def on_close(self):
            self.closed = True

    monkeypatch.setattr("panel.rip.session.PanelView", _Farm)
    root = ctk.CTk()
    root.geometry("960x560")
    errors: list[str] = []
    root.report_callback_exception = lambda _exc, val, _tb: errors.append(type(val).__name__)
    controller = object()
    session = PanelSession(root, controller)
    try:
        session.show_rip()
        root.update()
        first = session.shell.poll
        session.show_classic("Wingman")
        root.update()
        assert first._stop.is_set()
        assert session.classic.focus == "Wingman"
        assert session.classic.controller is controller
        button = session.classic.button
        assert button.cget("text") == "Вернуться в R.I.P.-Panel"
        button.invoke()
        root.update()
        assert session.shell is not None
        assert session.classic is None
        assert session.controller is controller
        assert session.shell.poll is not first
        assert not session.shell.poll._stop.is_set()
        second = session.shell.poll
        session.show_classic()
        session.classic.button.invoke()
        root.update()
        assert second._stop.is_set()
        third = session.shell.poll
        assert third is not second
        assert not third._stop.is_set()
        session.show_rip()
        root.update()
        assert third._stop.is_set()
        assert not session.shell.poll._stop.is_set()
        session.shell.shutdown()
        root.update()
        assert errors == []
    finally:
        if root.winfo_exists():
            root.destroy()


def test_returning_from_farm_panel_restores_the_full_width(monkeypatch):
    """Farm Panel's three root columns must not keep their weight after the shell returns."""
    import customtkinter as ctk
    from panel.rip.session import PanelSession

    monkeypatch.setattr("panel.rip.session.collect_overview", lambda _controller: _source(coordinator_running=False))
    scrollbar = ctk.windows.widgets.ctk_scrollbar.CTkScrollbar
    original = scrollbar.set
    depth = {"n": 0, "max": 0}

    def tracing_set(self, start, end):
        depth["n"] += 1
        depth["max"] = max(depth["max"], depth["n"])
        try:
            if depth["n"] > 4:
                raise RuntimeError("scrollbar set reentered")
            return original(self, start, end)
        finally:
            depth["n"] -= 1

    scrollbar.set = tracing_set

    class _Farm:
        """Same root grid the real Farm Panel installs in PanelView.build."""

        def __init__(self, root, controller, on_rip=None):
            self.root = root
            self.on_rip = on_rip

        def build(self):
            self.root.grid_columnconfigure(0, weight=2, minsize=200)
            self.root.grid_columnconfigure(1, weight=5, minsize=420)
            self.root.grid_columnconfigure(2, weight=3, minsize=280)
            self.root.grid_rowconfigure(0, weight=1)
            columns = []
            for column in range(3):
                frame = ctk.CTkFrame(self.root)
                frame.grid(row=0, column=column, sticky="nsew")
                columns.append(frame)
            self.button = ctk.CTkButton(
                columns[2], text="Вернуться в R.I.P.-Panel", command=self.on_rip,
            )
            self.button.pack(fill="x", padx=8, pady=8)

        def focus_tab(self, _name):
            return None

        def on_close(self):
            return None

    monkeypatch.setattr("panel.rip.session.PanelView", _Farm)
    errors: list[str] = []
    polls: list = []
    root = ctk.CTk()
    root.report_callback_exception = lambda _exc, val, _tb: errors.append(type(val).__name__)
    session = PanelSession(root, object())
    try:
        root.geometry("1280x720")
        root.update()
        session.show_rip()
        root.update()
        _assert_shell_fills_window(root, session.shell)
        polls.append(session.shell.poll)
        for _ in range(5):
            session.show_classic("Wingman")
            root.update()
            session.classic.button.invoke()
            root.update()
            polls.append(session.shell.poll)
            _assert_shell_fills_window(root, session.shell)
        for width, height in ((1280, 720), (1600, 900), (1650, 900)):
            root.geometry(f"{width}x{height}")
            root.update()
            root.update()
            _assert_shell_fills_window(root, session.shell)
        alive = [poll for poll in polls if not poll._stop.is_set()]
        assert alive == [session.shell.poll]
        assert depth["max"] <= 4
        assert errors == []
        session.shell.shutdown()
        root.update()
    finally:
        scrollbar.set = original
        if root.winfo_exists():
            root.destroy()


def _assert_shell_fills_window(root, shell) -> None:
    window = root.winfo_width()
    sidebar = root.grid_bbox(0, 0)[2]
    body = shell.body.winfo_width()
    content = shell.content.winfo_width()
    empty = root.grid_bbox(2, 0)[2]
    assert shell.body.winfo_manager() == "grid"
    assert shell.body.master is root
    assert root.grid_columnconfigure(2)["weight"] == 0
    assert root.grid_columnconfigure(2)["minsize"] == 0
    assert root.grid_columnconfigure(1)["weight"] == 1
    assert root.grid_columnconfigure(1)["minsize"] == 0
    assert empty == 0
    assert body >= window - sidebar - 4
    assert content >= body - 96
