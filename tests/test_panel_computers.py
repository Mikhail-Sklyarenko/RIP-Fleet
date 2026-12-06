"""Computers section. Fixtures only: no Coordinator, AgentService, Steam, or CS2 process."""
from __future__ import annotations

import json

from panel.rip.commands import CommandDesk
from panel.rip.computers import build_computers
from panel.rip.fleet import command_decision, public_commands, unassigned_agent_ids
from panel.rip.overview import build_overview
from panel.rip.source import post_remote_operator, submit_operator_command

STEAM = "76561198000000010"
OTHER = "76561198000000011"


def _slot(slot: int, agent: str = "", steam: str = "", name: str = "") -> dict:
    return {
        "slot": slot, "agent_id": agent, "steam_id64": steam, "display_name": name,
        "pair_id": "pair-1" if slot <= 2 else "pair-2",
        "role": "leader" if slot in {1, 3} else "follower",
    }


def _agent(**kwargs) -> dict:
    base = {
        "link": "healthy", "seen_ago": 0.4, "screen": "main_menu", "cs2_running": True,
        "steam_id64": STEAM, "identity": "steam_local", "active_command": "", "computer": "",
    }
    base.update(kwargs)
    return base


def _source(**kwargs) -> dict:
    base = {
        "coordinator_running": True, "run_id": "", "run_state": "idle", "run_reason": "",
        "agents": {}, "pairs": [], "local_agent": "", "commands": [],
        "slots": [_slot(1), _slot(2), _slot(3), _slot(4)], "catalogs": {},
    }
    base.update(kwargs)
    return base


def _pair(agent_id: str, slot: int = 1) -> dict:
    return {"leader": {"agent_id": agent_id, "name": "Alpha"}, "follower": {"agent_id": "other", "name": "Bravo"},
            "pair_id": "pair-1", "state": "preflight"}


def _ready(agent_id: str = "pc1") -> dict:
    return _source(
        run_id="run-1", run_state="preparing",
        slots=[_slot(1, agent_id, STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={agent_id: _agent()},
        pairs=[_pair(agent_id)],
    )


def test_coordinator_down_keeps_four_computers_unknown():
    view = build_computers(_source(coordinator_running=False))
    assert [card.title for card in view.slots] == ["PC-01", "PC-02", "PC-03", "PC-04"]
    assert view.coordinator == "Coordinator недоступен"
    assert all(card.status == "Coordinator недоступен" for card in view.slots)
    assert all(card.status_tone != "ok" for card in view.slots)
    assert view.metrics[0] == ("0", "Зарегистрировано")
    assert view.unassigned == ()


def test_registered_agents_stay_visible_when_slots_are_empty():
    view = build_computers(_source(agents={"pc1": _agent()}))
    assert view.slots[0].status == "Компьютер не назначен"
    assert view.slots[0].agent_id == "Не назначен"
    assert "pc1" not in view.slots[0].detail.split("Имя", 1)[0]
    assert [card.title for card in view.unassigned] == ["pc1"]
    assert view.unassigned[0].status == "Агент обнаружен, назначение отсутствует"
    assert view.metrics[0] == ("1", "Зарегистрировано")
    assert view.metrics[2] == ("0", "Назначено в слоты")
    overview = build_overview(_source(agents={"pc1": _agent()}))
    assert overview.computers[0].connection == "Компьютер не назначен"
    assert "pc1" in overview.notice
    assert "не становится номером" in overview.notice


def test_two_and_four_agents_and_none():
    two = build_computers(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc1": _agent(), "pc2": _agent(steam_id64=OTHER)},
    ))
    assert two.metrics[0] == ("2", "Зарегистрировано")
    assert two.metrics[1] == ("2", "На связи")
    assert two.metrics[2] == ("2", "Назначено в слоты")
    assert two.slots[2].status == "Компьютер не назначен"
    assert two.slots[3].status_tone != "ok"
    four = build_computers(_source(
        slots=[_slot(1, "pc1", STEAM), _slot(2, "pc2", OTHER), _slot(3, "pc3", STEAM), _slot(4, "pc4", OTHER)],
        agents={name: _agent() for name in ("pc1", "pc2", "pc3", "pc4")},
    ))
    assert four.metrics[0] == ("4", "Зарегистрировано")
    assert len(four.slots) == 4
    empty = build_computers(_source())
    assert empty.metrics == (("0", "Зарегистрировано"), ("0", "На связи"), ("0", "Назначено в слоты"), ("0", "Требуют внимания"))
    assert unassigned_agent_ids(_source()) == ()


def test_assigned_slot_without_agent_and_ambiguous_binding():
    missing = build_computers(_source(slots=[_slot(1, "pc9", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)]))
    assert missing.slots[0].status == "Агент не зарегистрирован"
    assert missing.slots[0].status_tone != "ok"
    conflict = _source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2, "pc1", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc1": _agent()},
    )
    view = build_computers(conflict)
    assert view.slots[0].status == "Назначение неоднозначно"
    assert view.slots[1].status == "Назначение неоднозначно"
    assert command_decision(conflict, "pc1", "screenshot")[0] is False


def test_observation_states_do_not_invent_readiness():
    fresh = build_computers(_ready())
    assert fresh.slots[0].status == "На связи"
    assert fresh.slots[0].status_tone == "ok"
    assert STEAM in fresh.slots[0].detail
    suspect = build_computers(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(link="suspect", seen_ago=9, cs2_running=True)},
    ))
    assert suspect.slots[0].status == "Наблюдение устарело"
    assert suspect.slots[0].status_tone != "ok"
    assert suspect.slots[0].steam_tone != "ok"
    assert suspect.slots[0].cs2_tone != "ok"
    assert suspect.slots[0].historical is True
    assert "Последнее наблюдение" in suspect.slots[0].detail
    offline = build_computers(_source(
        slots=[_slot(1, "pc1", STEAM), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(link="offline", seen_ago=30)},
    ))
    assert offline.slots[0].status == "Нет связи с агентом"
    unknown = build_computers(_source(
        slots=[_slot(1, "pc1", STEAM), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(screen="unknown", cs2_running=None, steam_id64="")},
    ))
    assert unknown.slots[0].steam == "Неизвестно"
    assert unknown.slots[0].cs2 == "Неизвестно"
    assert "Неизвестно" in unknown.slots[0].detail
    stopped = build_computers(_source(
        slots=[_slot(1, "pc1", STEAM), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(cs2_running=False, screen="main_menu")},
    ))
    assert stopped.slots[0].status == "CS2 не обнаружена"
    mismatch = build_computers(_source(
        slots=[_slot(1, "pc1", STEAM, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=OTHER)},
    ))
    assert mismatch.slots[0].status == "Аккаунт не подтверждён"
    assert mismatch.slots[0].status_tone == "danger"


def test_commands_follow_the_existing_operator_contract():
    idle = _source(slots=[_slot(1, "pc1", STEAM), _slot(2), _slot(3), _slot(4)], agents={"pc1": _agent()})
    assert command_decision(idle, "pc1", "screenshot") == (
        False, "Нет активной операции. Coordinator принимает команду только для агента текущего запуска.",
    )
    assert command_decision(idle, "", "screenshot")[0] is False
    assert command_decision(_source(coordinator_running=False), "pc1", "safe_stop")[0] is False
    ready = _ready()
    assert command_decision(ready, "pc1", "screenshot")[0] is True
    assert command_decision(ready, "pc9", "screenshot")[0] is False
    blocked = _ready()
    blocked["run_state"] = "in_match"
    assert command_decision(blocked, "pc1", "restart_cs2")[0] is False
    assert command_decision(blocked, "pc1", "safe_stop")[0] is True
    offers = {item.command: item for item in build_computers(ready).slots[0].commands}
    assert offers["restart_steam"].dangerous is True
    assert "Steam и CS2" in offers["restart_steam"].confirm
    assert offers["safe_stop"].confirm
    assert "AgentService" in offers["safe_stop"].confirm
    assert offers["screenshot"].dangerous is False
    assert "Завершение AgentService недоступно" in build_computers(ready).slots[0].detail


def test_command_desk_waits_for_the_agent_and_does_not_retry():
    now = {"t": 1000.0}
    desk = CommandDesk(clock=lambda: now["t"])
    track = desk.prepare("pc1", "screenshot")
    desk.mark_sending(track.local_id)
    assert desk.blocking("pc1", "screenshot") is track
    desk.accept(track.local_id, "")
    assert track.phase == "waiting"
    desk.observe([{
        "command_id": "cmd-1", "agent_id": "pc1", "type": "screenshot",
        "status": "pending", "issued_at": 1001, "result": None,
    }])
    assert track.phase == "waiting"
    assert track.command_id == "cmd-1"
    desk.observe([{
        "command_id": "cmd-1", "agent_id": "pc1", "type": "screenshot", "status": "completed",
        "issued_at": 1001, "result": {"status": "completed", "reason": ""},
    }])
    assert track.phase == "completed"
    failed = desk.prepare("pc1", "restart_cs2")
    desk.mark_sending(failed.local_id)
    desk.accept(failed.local_id, "cmd-2")
    desk.observe([{
        "command_id": "cmd-2", "agent_id": "pc1", "type": "restart_cs2", "status": "failed",
        "issued_at": 1002, "result": {"status": "failed", "reason": "cs2_not_running"},
    }])
    assert failed.phase == "failed"
    assert "cs2_not_running" in desk.text(failed)
    waiting = desk.prepare("pc2", "safe_stop")
    desk.mark_sending(waiting.local_id)
    desk.accept(waiting.local_id, "cmd-3")
    now["t"] = 1300
    desk.observe([], lost_agents={"pc2"})
    assert waiting.phase == "timeout"
    assert desk.blocking("pc2", "safe_stop") is None
    lost = desk.prepare("pc3", "screenshot")
    desk.mark_sending(lost.local_id)
    desk.accept(lost.local_id, "cmd-4")
    now["t"] = 1310
    desk.observe([], lost_agents={"pc3"})
    assert lost.phase == "waiting"
    assert "не отправляется повторно" in lost.detail


def test_http_success_is_only_a_queue_and_errors_are_not_success(monkeypatch):
    class _Coordinator:
        def agent_command(self, agent_id, command):
            self.agent_id = agent_id
            self.command = command.value
            return type("Command", (), {"command_id": "cmd-local"})()

    class _Host:
        def __init__(self):
            self.coordinator = _Coordinator()

    class _Controller:
        def __init__(self):
            self.host = _Host()

        def _fleet(self):
            return self.host

    queued = submit_operator_command(_Controller(), "pc1", "screenshot")
    assert queued["queued"] is True
    assert queued["command_id"] == "cmd-local"
    desk = CommandDesk()
    track = desk.prepare("pc1", "screenshot")
    desk.accept(track.local_id, queued["command_id"])
    assert track.phase == "waiting"

    class _Reject:
        def agent_command(self, agent_id, command):
            raise ValueError("pc1 is not part of the active run")

    controller = _Controller()
    controller.host.coordinator = _Reject()
    rejected = submit_operator_command(controller, "pc1", "restart_cs2")
    assert rejected["queued"] is False
    assert rejected["ok"] is False

    captured = {}

    class _Response:
        status = 200

        def read(self):
            return json.dumps({"ok": True}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Opener:
        def open(self, request, timeout=0):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["body"] = request.data
            return _Response()

    class _Cfg:
        wingman_fleet_url = "https://192.0.2.10:8790"
        wingman_fleet_tls_ca = "ca.pem"

    monkeypatch.setattr("config.loader.load_config", lambda: _Cfg())
    monkeypatch.setattr("config.paths.get_operator_token_path", lambda: __import__("pathlib").Path("operator.bin"))
    monkeypatch.setattr("pathlib.Path.is_file", lambda self: True)
    monkeypatch.setattr("modules.fleet_agent.credentials.load_agent_token", lambda path: "operator-secret")
    monkeypatch.setattr("modules.fleet_agent.transport.https_context", lambda ca: {"ca": ca})
    monkeypatch.setattr("panel.rip.source.urllib.request.build_opener", lambda *args: _Opener())
    remote = _Controller()
    remote.host.coordinator = None
    accepted = submit_operator_command(remote, "pc2", "screenshot")
    assert captured["url"].endswith("/v1/operator")
    assert captured["method"] == "POST"
    assert json.loads(captured["body"]) == {"agent_id": "pc2", "command": "screenshot"}
    assert accepted == {"ok": True, "queued": True, "command_id": "", "error": ""}
    assert "operator-secret" not in str(accepted)

    class _FailOpener:
        def open(self, request, timeout=0):
            import io
            import urllib.error
            payload = io.BytesIO(json.dumps({"ok": False, "error": "not part of the active run"}).encode())
            raise urllib.error.HTTPError(request.full_url, 400, "bad", hdrs=None, fp=payload)

    monkeypatch.setattr("panel.rip.source.urllib.request.build_opener", lambda *args: _FailOpener())
    failed = post_remote_operator("pc2", "restart_steam")
    assert failed["queued"] is False
    assert failed["ok"] is False
    assert "not part" in failed["error"]

    class _Lost:
        def open(self, request, timeout=0):
            import urllib.error
            raise urllib.error.URLError("timed out")

    monkeypatch.setattr("panel.rip.source.urllib.request.build_opener", lambda *args: _Lost())
    unknown = post_remote_operator("pc2", "safe_stop")
    assert unknown["queued"] is None
    assert unknown["ok"] is False

    hidden = public_commands([{
        "command_id": "cmd", "agent_id": "pc1", "type": "screenshot", "status": "completed",
        "issued_at": 1, "result": {"status": "completed", "reason": "token=secret", "detail": r"C:\secret\shot.png"},
    }])
    assert hidden[0]["result"]["reason"] == ""
    assert "detail" not in hidden[0]["result"]
    assert "secret" not in str(hidden)


def test_computers_screen_keeps_cards_width_and_command_guards():
    import time
    import customtkinter as ctk
    from panel.rip.session import PanelSession
    from panel.rip.shell import RipShell

    sent = []
    reads = {"n": 0}
    source = _ready()

    def collect():
        reads["n"] += 1
        return dict(source)

    def submit(agent_id, command):
        sent.append((agent_id, command))
        return {"ok": True, "queued": True, "command_id": "cmd-ui", "error": ""}

    scrollbar = ctk.windows.widgets.ctk_scrollbar.CTkScrollbar
    original = scrollbar.set
    depth = {"n": 0, "max": 0}
    errors = []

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
    root = ctk.CTk()
    root.report_callback_exception = lambda _exc, val, _tb: errors.append(type(val).__name__)
    shell = RipShell(root, collect, lambda focus="": None, submit=submit)
    try:
        shell.build()
        for width, height in ((960, 560), (1280, 720), (1600, 900), (1920, 1080)):
            root.geometry(f"{width}x{height}")
            shell.show("computers")
            root.update()
            shell._apply(build_overview(source), "", build_computers(source), source)
            root.update()
            page = shell._computers_page
            assert page is not None
            assert [card.title.cget("text") for card in page._cards.values()] == ["PC-01"]
            assert shell.body.winfo_width() >= root.winfo_width() - 280
            ids = dict(page._cards)
            shell._apply(build_overview(source), "", build_computers(source), source)
            root.update()
            assert page._cards == ids
        shell.show("overview")
        root.update()
        shell.show("computers")
        root.update()
        page = shell._computers_page
        page._cards["pc1"].button.invoke()
        root.update()
        assert page.detail.winfo_manager() == "grid"
        assert shell.header.title.cget("text") == "PC-01"
        assert shell.header.summary.cget("text") == "На связи"
        assert "На связи" not in page.detail_body.cget("text")
        assert "Количество неизвестно" in page.detail_body.cget("text")
        page.back_button.invoke()
        root.update()
        assert page.list_frame.winfo_manager() == "grid"
        page.open_agent("pc1")
        root.update()
        page.open_form.invoke()
        root.update()
        assert page.form.winfo_manager() == "grid"
        assert not hasattr(page, "command_buttons")
        polls = [item for item in (shell.poll,) if item is not None and not item._stop.is_set()]
        assert polls == [shell.poll]
        assert depth["max"] <= 4
        assert errors == []
        shell.shutdown()
        root.update()
    finally:
        scrollbar.set = original
        if root.winfo_exists():
            root.destroy()


def test_add_form_lists_the_login_only_after_the_computer_confirms():
    import time
    from pathlib import Path
    import customtkinter as ctk
    from panel.rip.shell import RipShell

    source = _source(agents={"pc2": _agent(steam_id64="")}, catalogs={"pc2": []})
    seen = {"n": 0, "password": ""}

    def importer(plan):
        seen["n"] += 1
        seen["password"] = plan.get("password") or ""
        if seen["n"] == 1:
            return {"ok": False, "saved": False, "error": "Компьютер не в сети.", "login": plan.get("login") or ""}
        return {"ok": True, "saved": True, "error": "", "login": plan.get("login") or "", "agent_id": "pc2"}

    root = ctk.CTk()
    root.geometry("1280x800")
    shell = RipShell(root, lambda: dict(source), lambda focus="": None, importer=importer)
    try:
        shell.build()
        shell._apply(build_overview(source), "", build_computers(source), source)
        shell.show("computers")
        root.update()
        page = shell._computers_page
        page.open_agent("pc2")
        root.update()
        assert "нет аккаунтов" in page.empty_accounts.cget("text")
        page.open_form.invoke()
        root.update()
        page.login_entry.insert(0, "test_user")
        page.password_entry.insert(0, "fixture-password")
        page._mafile = str(Path(__file__).parent / "fixtures" / "sample_mafile.json")
        page.add_button.invoke()
        for _ in range(50):
            root.update()
            if seen["n"] and "не в сети" in page.result.cget("text"):
                break
            time.sleep(0.02)
        assert "не в сети" in page.result.cget("text")
        assert page._rows == {}
        assert page.password_entry.get() == ""
        page.password_entry.insert(0, "fixture-password")
        page.add_button.invoke()
        for _ in range(50):
            root.update()
            if page.result.cget("text") == "Аккаунт добавлен":
                break
            time.sleep(0.02)
        assert page.result.cget("text") == "Аккаунт добавлен"
        assert [row.login.cget("text") for row in page._rows.values()] == ["test_user"]
        assert seen["password"] == "fixture-password"
        assert "fixture-password" not in page.result.cget("text")
        assert "fixture-password" not in page.detail_body.cget("text")
    finally:
        shell.shutdown()
        if root.winfo_exists():
            root.destroy()


def test_offline_computer_keeps_the_list_and_refuses_a_new_import():
    import customtkinter as ctk
    from panel.rip.shell import RipShell

    sent = []
    source = _source(
        agents={"pc2": _agent(link="offline", cs2_running=False, steam_running=True)},
        catalogs={"pc2": [{"login": "bravo", "display_name": "bravo"}]},
    )
    root = ctk.CTk()
    root.geometry("1280x800")
    shell = RipShell(root, lambda: dict(source), lambda focus="": None, importer=lambda plan: sent.append(plan))
    try:
        shell.build()
        shell._apply(build_overview(source), "", build_computers(source), source)
        shell.show("computers")
        root.update()
        page = shell._computers_page
        assert shell.header.title.cget("text") == "Компьютеры"
        page.open_agent("pc2")
        root.update()
        assert shell.header.title.cget("text") == "PC-02"
        assert shell.header.summary.cget("text") == "Не в сети"
        assert "Steam" not in page.detail_body.cget("text")
        assert page.open_form.cget("state") == "disabled"
        assert "на связи" in page.offline_note.cget("text")
        assert [row.full_login for row in page._rows.values()] == ["bravo"]
        page._add()
        assert sent == []
        page.back_button.invoke()
        root.update()
        assert shell.header.title.cget("text") == "Компьютеры"
    finally:
        shell.shutdown()
        if root.winfo_exists():
            root.destroy()


def test_cancel_closes_the_form_and_a_second_submit_does_not_send_twice():
    import threading
    import time
    from pathlib import Path
    import customtkinter as ctk
    from panel.rip.shell import RipShell
    from panel.rip.theme import font
    from panel.rip.widgets import fit_text

    source = _source(agents={"pc2": _agent(steam_id64="")}, catalogs={"pc2": []})
    gate = threading.Event()
    seen = []

    def importer(plan):
        seen.append(plan["operation_id"])
        gate.wait(2)
        return {"ok": True, "saved": True, "error": "", "login": plan["login"], "agent_id": "pc2"}

    root = ctk.CTk()
    root.geometry("1280x800")
    assert fit_text("short", 300, font(14)).endswith("short")
    long_name = "very-long-steam-login-that-must-remain-inside-the-card"
    clipped = fit_text(long_name, 90, font(14, weight="bold"))
    assert clipped.endswith("…") and clipped != long_name
    shell = RipShell(root, lambda: dict(source), lambda focus="": None, importer=importer)
    try:
        shell.build()
        shell._apply(build_overview(source), "", build_computers(source), source)
        shell.show("computers")
        root.update()
        page = shell._computers_page
        page.open_agent("pc2")
        root.update()
        page.open_form.invoke()
        root.update()
        page.login_entry.insert(0, "test_user")
        page.password_entry.insert(0, "fixture-password")
        page._cancel()
        root.update()
        assert page.form.winfo_manager() != "grid"
        assert page.login_entry.get() == ""
        assert seen == []
        page.open_form.invoke()
        root.update()
        page.login_entry.insert(0, "test_user")
        page.password_entry.insert(0, "fixture-password")
        page._mafile = str(Path(__file__).parent / "fixtures" / "sample_mafile.json")
        page.add_button.invoke()
        page._add()
        for _ in range(30):
            if seen:
                break
            time.sleep(0.02)
        assert len(seen) == 1
        gate.set()
        for _ in range(40):
            root.update()
            if page.result.cget("text") == "Аккаунт добавлен":
                break
            time.sleep(0.02)
        assert page.result.cget("text") == "Аккаунт добавлен"
        assert len(seen) == 1
    finally:
        gate.set()
        shell.shutdown()
        if root.winfo_exists():
            root.destroy()


def test_computers_survives_the_farm_panel_round_trip(monkeypatch):
    import time
    import customtkinter as ctk
    from panel.rip.session import PanelSession

    monkeypatch.setattr("panel.rip.session.collect_overview", lambda _controller: _source(agents={"pc1": _agent()}))
    monkeypatch.setattr(
        "panel.rip.session.submit_operator_command",
        lambda controller, agent, command: {"ok": False, "queued": False, "command_id": "", "error": "not used"},
    )

    class _Farm:
        def __init__(self, root, controller, on_rip=None):
            self.root = root
            self.on_rip = on_rip

        def build(self):
            self.root.grid_columnconfigure(0, weight=2, minsize=200)
            self.root.grid_columnconfigure(1, weight=5, minsize=420)
            self.root.grid_columnconfigure(2, weight=3, minsize=280)
            self.root.grid_rowconfigure(0, weight=1)
            frame = ctk.CTkFrame(self.root)
            frame.grid(row=0, column=2, sticky="nsew")
            self.button = ctk.CTkButton(frame, text="Вернуться в R.I.P.-Panel", command=self.on_rip)
            self.button.pack()

        def focus_tab(self, _name):
            return None

        def on_close(self):
            return None

    monkeypatch.setattr("panel.rip.session.PanelView", _Farm)
    root = ctk.CTk()
    root.geometry("1600x900")
    session = PanelSession(root, object())
    try:
        session.show_rip()
        root.update()
        for _ in range(5):
            session.show_classic()
            root.update()
            session.classic.button.invoke()
            root.update()
            for _ in range(40):
                root.update()
                if session.shell._source is not None:
                    break
                time.sleep(0.02)
            session.shell.show("computers")
            root.update()
            body = session.shell.body.winfo_width()
            assert root.grid_columnconfigure(2)["weight"] == 0
            assert root.grid_bbox(2, 0)[2] == 0
            assert body >= root.winfo_width() - 280
            page = session.shell._computers_page
            assert [card.title.cget("text") for card in page._cards.values()] == ["PC-01"]
        session.shell.shutdown()
        root.update()
    finally:
        if root.winfo_exists():
            root.destroy()
