"""Accounts section. Fixtures only: catalogs and assignments are not written."""
from __future__ import annotations

from panel.rip.account_assign import ASSIGNMENT_BLOCKER, AssignmentDesk, refuse_assignment
from panel.rip.accounts import (
    MISSING_FRIEND_CODE, UNBOUND_STEAM, account_list_lines, assess_assignment, build_accounts,
)
from panel.rip.computers import build_computers
from modules.fleet_agent.cs2_friend_code import encode_cs2_friend_code

STEAM = "76561198000000010"
OTHER = "76561198000000011"
KNOWN = "76561197960287930"


def _slot(slot: int, agent: str = "", steam: str = "", name: str = "") -> dict:
    return {
        "slot": slot, "agent_id": agent, "steam_id64": steam, "display_name": name,
        "pair_id": "pair-1" if slot <= 2 else "pair-2",
        "role": "leader" if slot in {1, 3} else "follower",
    }


def _agent(**kwargs) -> dict:
    base = {
        "link": "healthy", "seen_ago": 0.4, "screen": "main_menu", "cs2_running": True,
        "steam_id64": STEAM, "identity": "steam_local", "active_command": "",
    }
    base.update(kwargs)
    return base


def _source(**kwargs) -> dict:
    base = {
        "coordinator_running": True, "run_id": "", "run_state": "idle", "agents": {},
        "pairs": [], "slots": [_slot(1), _slot(2), _slot(3), _slot(4)], "catalogs": {},
    }
    base.update(kwargs)
    return base


def _account(local_id: str, steam: str = "", name: str = "Alpha", binding: str = "bound") -> dict:
    return {
        "local_account_id": local_id, "steam_id64": steam, "display_name": name, "binding_status": binding,
    }


def test_empty_catalog_and_rows_without_steam():
    empty = build_accounts(_source())
    assert empty.rows == ()
    assert empty.metrics[0] == ("0", "Всего")
    blank = build_accounts(_source(catalogs={"pc1": [_account("a", "", "Alpha", "unbound")]}))
    assert blank.rows[0].confirmed is False
    assert blank.rows[0].ready is False
    assert blank.rows[0].problem == "В каталоге нет SteamID64"
    assert blank.rows[0].friend_code == ""
    assert blank.metrics[1] == ("0", "Со SteamID64")


def test_trusted_steam_is_not_enough_without_a_fresh_match():
    ready = build_accounts(_source(
        slots=[_slot(1, "pc1", KNOWN, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=KNOWN)},
        catalogs={"pc1": [_account("a", KNOWN)]},
    ))
    assert ready.rows[0].confirmed is True
    assert ready.rows[0].ready is True
    assert ready.rows[0].friend_code == "SUCVS-FADA"
    assert encode_cs2_friend_code(KNOWN) == "SUCVS-FADA"
    stopped = build_accounts(_source(
        slots=[_slot(1, "pc1", KNOWN, "Alpha"), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=KNOWN, cs2_running=False)},
        catalogs={"pc1": [_account("a", KNOWN)]},
    ))
    assert stopped.rows[0].confirmed is True
    assert stopped.rows[0].ready is False
    mismatch = build_accounts(_source(
        slots=[_slot(1, "pc1", KNOWN), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=OTHER)},
        catalogs={"pc1": [_account("a", KNOWN)]},
    ))
    assert mismatch.rows[0].status == "Обнаружен другой аккаунт"
    assert mismatch.rows[0].confirmed is False
    assert mismatch.rows[0].friend_code == "SUCVS-FADA"
    assert OTHER not in mismatch.rows[0].friend_code


def test_a_long_heartbeat_age_does_not_confirm_the_steam_source():
    from panel.rip.computers import build_computers
    from panel.rip.overview import build_overview
    source = _source(
        slots=[_slot(1), _slot(2, "pc2", OTHER), _slot(3), _slot(4)],
        agents={"pc2": _agent(steam_id64=OTHER, link="offline", seen_ago=41032, identity="steam_local")},
    )
    accounts = build_accounts(source)
    row = next(item for item in accounts.rows if item.agent_id == "pc2")
    assert row.confirmed is False
    assert row.ready is False
    assert row.friend_code == ""
    assert "Heartbeat: 41032.0 с" in row.detail
    assert "Возраст источника SteamID64: 41032.0 с" in row.detail
    assert "не подтверждает аккаунт" in row.detail
    overview = build_overview(source)
    assert overview.computers[1].steam_tone != "ok"
    assert overview.computers[1].check == "Данные устарели"
    computers = build_computers(source)
    assert "Steam: Запущен" not in computers.slots[1].detail
    assert "Heartbeat:" in computers.slots[1].detail
    fresh_gsi = _agent(identity="gsi", gsi_age=41032)
    stale_source = build_accounts(_source(
        slots=[_slot(1, "pc1", KNOWN), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": fresh_gsi},
        catalogs={"pc1": [_account("a", KNOWN)]},
    ))
    assert stale_source.rows[0].confirmed is False


def test_stale_observation_and_account_switch_do_not_confirm():
    stale = build_accounts(_source(
        slots=[_slot(1, "pc1", KNOWN), _slot(2), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=KNOWN, link="suspect", seen_ago=9)},
        catalogs={"pc1": [_account("a", KNOWN)]},
    ))
    assert stale.rows[0].status == "Наблюдение устарело"
    assert stale.rows[0].confirmed is False
    assert stale.rows[0].status_tone != "ok"
    assert "Последнее наблюдение" in stale.rows[0].detail
    switched = build_accounts(_source(
        agents={"pc1": _agent(steam_id64=OTHER)},
        catalogs={"pc1": [_account("a", KNOWN), _account("b", OTHER, "Bravo")]},
    ))
    by_name = {row.name: row for row in switched.rows}
    assert by_name["Alpha"].status == "Обнаружен другой аккаунт"
    assert by_name["Bravo"].observed_steam == OTHER
    assert len(switched.rows) == 2


def test_assignment_conflicts_and_the_first_pair_gap():
    conflict = _source(
        slots=[_slot(1, "pc1", KNOWN), _slot(2, "pc1", KNOWN), _slot(3), _slot(4)],
        agents={"pc1": _agent(steam_id64=KNOWN)},
        catalogs={"pc1": [_account("a", KNOWN)]},
    )
    row = build_accounts(conflict).rows[0]
    assert row.status == "Назначение неоднозначно"
    assert assess_assignment(conflict, row, 3)[0] is False
    gap = build_accounts(_source(
        slots=[_slot(1), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc2": _agent(steam_id64=OTHER)},
        catalogs={"pc1": [_account("a", ""), _account("b", ""), _account("c", "")],
                  "pc2": [_account("d", OTHER, "Bravo")]},
    ))
    assert "PC-01" in gap.notice
    assert "PC-03 и PC-04 для этой пары не нужны" in gap.notice
    pc2 = next(row for row in gap.rows if row.agent_id == "pc2" and row.steam_id64 == OTHER)
    assert pc2.assigned == "PC-02"
    assert pc2.confirmed is True
    assert all(row.confirmed is False for row in gap.rows if row.agent_id == "pc1")
    draft_only = build_accounts(_source(
        slots=[_slot(1), _slot(2, "pc2", OTHER), _slot(3), _slot(4)],
        agents={"pc2": _agent(steam_id64=OTHER)},
        catalogs={"pc1": [_account("a", "")]},
    ))
    observed = next(row for row in draft_only.rows if row.key == "observed:pc2")
    assert observed.assigned == "PC-02"
    assert observed.confirmed is False
    assert observed.ready is False
    assert "Регистрацию выполняет агент" in observed.status
    assert "Назначение: PC-02" in observed.detail


def test_friend_code_is_not_party_code_and_bad_steam_is_empty():
    assert encode_cs2_friend_code("76561197960265728") == ""
    assert encode_cs2_friend_code("nope") == ""
    view = build_accounts(_source(catalogs={"pc1": [_account("a", "76561197960265728", "Odd")]}))
    assert view.rows[0].friend_code == ""
    assert "party_code" in view.rows[0].detail
    assert "SUCVS-FADA" not in view.rows[0].detail
    good = build_accounts(_source(catalogs={"pc1": [_account("a", KNOWN)]}))
    assert "party_code не вычисляется" in good.rows[0].detail
    assert good.rows[0].friend_code != "party_code"


def test_prepare_commit_release_timeout_and_duplicate():
    source = _source(
        slots=[_slot(2, "pc2", OTHER, "Bravo"), _slot(1), _slot(3), _slot(4)],
        agents={"pc2": _agent(steam_id64=OTHER)},
        catalogs={"pc2": [_account("d", OTHER, "Bravo")]},
    )
    row = build_accounts(source).rows[0]
    now = {"t": 1000.0}
    desk = AssignmentDesk(clock=lambda: now["t"])
    prepared = desk.prepare(source, row, 2)
    assert prepared.phase == "prepared"
    assert "Выполнена" not in desk.text(prepared)
    refused = refuse_assignment("commit", {"slot": 2})
    assert refused["queued"] is False
    assert "не отправлено" in refused["error"]
    track = desk.begin("commit")
    desk.reject(track.local_id, "coordinator rejected")
    assert track.phase == "rejected"
    assert desk.current() is None
    assert desk.text(desk.latest()).startswith("Отклонена")
    again = desk.prepare(source, row, 2)
    started = desk.begin("commit")
    desk.accept(started.local_id)
    assert started.phase == "waiting"
    now["t"] = 1300
    desk.poll()
    assert started.phase == "timeout"
    calls = []

    def executor(action, plan):
        calls.append(action)
        if action == "commit" and len(calls) > 1:
            raise AssertionError("duplicate")
        return {"ok": True, "queued": True}

    assert executor("commit", {"slot": 2})["queued"] is True
    assert calls == ["commit"]
    local = desk.prepare(source, row, 2)
    desk.cancel_local()
    assert local.phase == "rejected"
    assert "не выполнялась" in local.detail
    assert again.local_id != prepared.local_id


def test_computer_detail_uses_the_same_steam_wording_as_the_card():
    view = build_computers(_source(
        slots=[_slot(2, "pc2", OTHER, "Bravo"), _slot(1), _slot(3), _slot(4)],
        agents={"pc2": _agent(steam_id64=OTHER, link="suspect", seen_ago=8, cs2_running=True, screen="main_menu")},
    ))
    card = view.slots[1]
    assert card.steam == "Последнее: Steam"
    assert card.cs2 == "Последнее: CS2"
    assert "Steam: Последнее: Steam" in card.detail
    assert "CS2: Последнее: CS2" in card.detail
    assert "Steam: Запущен" not in card.detail


def test_accounts_screen_navigation_width_and_guarded_commit():
    import time
    import customtkinter as ctk
    from panel.rip.shell import RipShell

    source = _source(
        slots=[_slot(1), _slot(2, "pc2", OTHER, "Bravo"), _slot(3), _slot(4)],
        agents={"pc1": _agent(), "pc2": _agent(steam_id64=OTHER)},
        catalogs={"pc2": [_account("d", OTHER, "Bravo")], "pc1": [_account("a", "", "One")]},
    )
    calls = []

    def assign(action, plan):
        calls.append((action, plan["slot"]))
        return {"ok": True, "queued": True, "error": ""}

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
    shell = RipShell(root, lambda: source, lambda focus="": None, assign=assign)
    try:
        shell.build()
        for width, height in ((960, 560), (1280, 720), (1600, 900), (1920, 1080)):
            root.geometry(f"{width}x{height}")
            shell.show("accounts")
            root.update()
            assert shell.body.winfo_width() >= root.winfo_width() - 280
        shell._apply(None, "", None, source, build_accounts(source))
        root.update()
        page = shell._accounts_page
        ids = dict(page.row_widgets())
        shell._apply(None, "", None, source, build_accounts(source))
        root.update()
        assert page.row_widgets() == ids
        shell.show("overview")
        root.update()
        shell.show("accounts")
        root.update()
        shell.show("computers")
        root.update()
        assert shell._computers_page is not None
        shell.show("accounts")
        root.update()
        page = shell._accounts_page
        labels = [row.login.cget("text") for row in page._rows.values()]
        assert "Bravo" in labels and "One" in labels
        assert all("password" not in row.meta.cget("text") for row in page._rows.values())
        page._rows["pc2:bravo"].button.invoke()
        root.update()
        assert shell._page == "computers"
        assert shell._computers_page.detail_title.cget("text") == "PC-02"
        shell.show("accounts")
        root.update()
        page = shell._accounts_page
        page.search.insert(0, "missing-name")
        page._search()
        root.update()
        assert page._rows == {}
        assert depth["max"] <= 4
        assert errors == []
        shell.shutdown()
        root.update()
    finally:
        scrollbar.set = original
        if root.winfo_exists():
            root.destroy()


def test_accounts_keep_width_after_the_farm_panel(monkeypatch):
    import time
    import customtkinter as ctk
    from panel.rip.session import PanelSession

    monkeypatch.setattr("panel.rip.session.collect_overview", lambda _controller: _source(
        agents={"pc1": _agent()},
        catalogs={"pc1": [_account("a", "", "One")]},
    ))

    class _Farm:
        def __init__(self, root, controller, on_rip=None):
            self.root = root
            self.on_rip = on_rip

        def build(self):
            self.root.grid_columnconfigure(0, weight=2, minsize=200)
            self.root.grid_columnconfigure(1, weight=5, minsize=420)
            self.root.grid_columnconfigure(2, weight=3, minsize=280)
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
            for _wait in range(40):
                root.update()
                if session.shell._source is not None:
                    break
                time.sleep(0.02)
            session.shell.show("accounts")
            root.update()
            assert root.grid_columnconfigure(2)["weight"] == 0
            assert session.shell.body.winfo_width() >= root.winfo_width() - 280
            labels = [row.login.cget("text") for row in session.shell._accounts_page._rows.values()]
            assert labels == ["One"]
        session.shell.shutdown()
        root.update()
    finally:
        if root.winfo_exists():
            root.destroy()


def _saved(local_id: str, login: str, steam: str = "", binding: str = "unbound") -> dict:
    return {
        "local_account_id": local_id, "login": login, "display_name": login,
        "steam_id64": steam, "binding_status": binding,
    }


def test_accounts_list_shows_a_verified_steam_id_and_friend_code():
    source = _source(
        agents={"pc1": _agent(steam_id64=KNOWN)},
        catalogs={"pc1": [_saved("a", "zoigf09g", KNOWN, "verified")]},
    )
    line = account_list_lines(source, build_accounts(source))[0]
    assert line.login == "zoigf09g"
    assert line.computer == "PC-01"
    assert line.status == "Сохранён"
    assert line.binding == "Привязка подтверждена"
    assert line.steam_id64 == KNOWN
    assert line.friend_code == encode_cs2_friend_code(KNOWN) == "SUCVS-FADA"
    assert line.copyable is True
    assert "SteamID64: " + KNOWN in line.identity_text()
    assert "Код друга: SUCVS-FADA" in line.identity_text()
    assert UNBOUND_STEAM not in line.identity_text()


def test_accounts_list_says_when_steam_id_is_not_bound():
    source = _source(
        agents={"pc1": _agent()},
        catalogs={"pc1": [_saved("a", "plain")]},
    )
    line = account_list_lines(source, build_accounts(source))[0]
    assert line.status == "Сохранён"
    assert line.binding == "Не привязан"
    assert line.steam_id64 == ""
    assert line.friend_code == ""
    assert line.copyable is False
    assert line.steam_text == UNBOUND_STEAM
    assert UNBOUND_STEAM in line.identity_text()


def test_the_same_login_on_two_computers_stays_separate():
    source = _source(
        agents={"pc1": _agent(steam_id64=KNOWN), "pc2": _agent(steam_id64=OTHER)},
        catalogs={
            "pc1": [_saved("a", "zoigf09g", KNOWN, "verified")],
            "pc2": [_saved("b", "zoigf09g", OTHER, "verified")],
        },
    )
    lines = {line.agent_id: line for line in account_list_lines(source, build_accounts(source))}
    assert set(lines) == {"pc1", "pc2"}
    assert lines["pc1"].key != lines["pc2"].key
    assert lines["pc1"].computer == "PC-01"
    assert lines["pc2"].computer == "PC-02"
    assert lines["pc1"].steam_id64 == KNOWN
    assert lines["pc2"].steam_id64 == OTHER
    assert lines["pc1"].friend_code == "SUCVS-FADA"
    assert lines["pc2"].friend_code == "A2LQQ-ELBJ"
    assert KNOWN not in lines["pc2"].identity_text()
    assert OTHER not in lines["pc1"].identity_text()


def test_verified_steam_without_a_friend_code_does_not_invent_one():
    odd = "76561197960265728"
    source = _source(
        agents={"pc1": _agent()},
        catalogs={"pc1": [_saved("a", "odd", odd, "verified")]},
    )
    line = account_list_lines(source, build_accounts(source))[0]
    assert line.steam_id64 == odd
    assert line.friend_code == ""
    assert line.copyable is False
    assert line.code_text == MISSING_FRIEND_CODE
    assert MISSING_FRIEND_CODE in line.identity_text()
    assert "Код друга:" not in line.identity_text()


def test_accounts_page_paints_the_code_and_the_copy_button():
    import customtkinter as ctk
    from panel.rip.accounts_page import AccountsPage

    source = _source(
        agents={"pc1": _agent(steam_id64=KNOWN), "pc2": _agent()},
        catalogs={
            "pc1": [_saved("a", "zoigf09g", KNOWN, "verified")],
            "pc2": [_saved("b", "plain")],
        },
    )
    view = build_accounts(source)
    root = ctk.CTk()
    try:
        page = AccountsPage(lambda _agent: None)
        page.build(root)
        page.update(source, accounts=view)
        root.update()
        rows = {row.full_login + ":" + row.agent_id: row for row in page._rows.values()}
        confirmed = rows["zoigf09g:pc1"]
        plain = rows["plain:pc2"]
        assert "Сохранён" in confirmed.meta.cget("text")
        assert "PC-01" in confirmed.meta.cget("text")
        assert "SUCVS-FADA" in confirmed.identity.cget("text")
        assert confirmed.copy.winfo_ismapped()
        confirmed.copy.invoke()
        assert confirmed.copy.cget("text") == "Скопировано"
        assert root.clipboard_get() == "SUCVS-FADA"
        assert UNBOUND_STEAM in plain.identity.cget("text")
        assert not plain.copy.winfo_ismapped()
    finally:
        if root.winfo_exists():
            root.destroy()
