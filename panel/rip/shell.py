"""New application shell. It reads status and can hand the same window back."""
from __future__ import annotations

import queue
import threading
from typing import Callable

import customtkinter as ctk

from panel.rip.account_assign import AssignmentDesk, refuse_assignment
from panel.rip.accounts import build_accounts
from panel.rip.accounts_page import AccountsPage
from panel.rip.commands import CommandDesk
from panel.rip.computers import build_computers
from panel.rip.computers_page import ComputersPage
from panel.rip.layout import card_columns, metric_columns, section_columns
from panel.rip.lobbies_page import LobbiesPage
from panel.rip.overview import OverviewView, build_overview
from panel.rip.theme import (
    ACCENT, ACCENT_HOVER, BACKGROUND, BODY, BORDER, BUTTON_HEIGHT, CAPTION, SIDEBAR, SPACE, SURFACE,
    SURFACE_RAISED,
    TEXT, TEXT_MUTED, font,
)
from panel.rip.widgets import (
    ComputerCard, EmptyState, MetricCard, Notice, PageHeader, SectionCard, SidebarButton, apply_window,
    bind_frame_configure, cancel_layout, relax_scrollbar, schedule_layout,
)

Collect = Callable[[], dict]


class OverviewPoll:
    """One background read at a time. Results are applied on the Tk thread."""

    def __init__(self, root: ctk.CTk, collect: Collect, apply: Callable[[OverviewView | None, str], None]) -> None:
        self.root = root
        self.collect = collect
        self.apply = apply
        self._stop = threading.Event()
        self._busy = False
        self._soon = False
        self._generation = 0
        self._after = None
        self._results: queue.Queue = queue.Queue()

    def start(self) -> None:
        self._schedule(50)

    def kick(self) -> None:
        """Ask for one fresh snapshot. Does not start a second reader."""
        self._soon = True
        token = self._after
        self._after = None
        if token is not None:
            try:
                self.root.after_cancel(token)
            except Exception:
                pass
        self._schedule(0)

    def stop(self) -> None:
        self._stop.set()
        self._generation += 1
        token = self._after
        self._after = None
        if token is not None:
            try:
                self.root.after_cancel(token)
            except Exception:
                pass

    def _schedule(self, delay: int) -> None:
        if self._stop.is_set():
            return
        self._after = self.root.after(delay, self._tick)

    def _tick(self) -> None:
        self._after = None
        if self._stop.is_set():
            return
        shell = getattr(self.apply, "__self__", None)
        drain = getattr(shell, "_drain_commands", None)
        if drain is not None:
            drain()
        if self._drain():
            soon = self._soon
            self._soon = False
            self._schedule(0 if soon else 2000)
            return
        if self._busy:
            self._schedule(100)
            return
        self._soon = False
        self._busy = True
        generation = self._generation
        threading.Thread(target=self._work, args=(generation,), daemon=True).start()
        self._schedule(100)

    def _work(self, generation: int) -> None:
        view = None
        computers = None
        accounts = None
        source = None
        error = ""
        try:
            source = self.collect()
            view = build_overview(source)
            computers = build_computers(source)
            accounts = build_accounts(source)
        except Exception as exc:
            error = str(exc) or "статус не получен"
        self._results.put((generation, view, error, computers, accounts, source))

    def _drain(self) -> bool:
        applied = False
        while True:
            try:
                generation, view, error, computers, accounts, source = self._results.get_nowait()
            except queue.Empty:
                return applied
            if generation != self._generation or self._stop.is_set():
                continue
            self._busy = False
            self.apply(view, error, computers, source, accounts)
            applied = True


class RipShell:
    def __init__(self, root: ctk.CTk, collect: Collect, on_classic: Callable[[], None], submit=None, assign=None,
                 importer=None, launcher=None, lobby=None, invite=None, enrol=None, cycle=None, search=None) -> None:
        self.root = root
        self.collect = collect
        self.on_classic = on_classic
        self.submit = submit
        self.assign = assign or refuse_assignment
        self.importer = importer
        self.launcher = launcher
        self.lobby_prep = lobby
        self.invite_send = invite
        self.enrol = enrol
        self.cycle = cycle
        self.search = search
        self._cycle_waiting = False
        self._cycle_message = ""
        self._cycle_run_id = ""
        self._search_waiting = False
        self._search_message = ""
        self._import_waiting = 0
        self._launch_waiting = 0
        self._lobby_waiting = 0
        self._invite_waiting = 0
        self.poll: OverviewPoll | None = None
        self._desk = CommandDesk()
        self._computers_page: ComputersPage | None = None
        self._lobbies_page: LobbiesPage | None = None
        self._computers_view = None
        self._accounts_page: AccountsPage | None = None
        self._accounts_view = None
        self._assignments = AssignmentDesk()
        self._assign_generation = 0
        self._awaiting_result = False
        self._source: dict | None = None
        self._read_error = ""
        self._command_generation = 0
        self._command_results: queue.Queue = queue.Queue()
        self._command_after = None
        self._cards: list[ComputerCard] = []
        self._metrics: list[MetricCard] = []
        self._metric_columns = 0
        self._card_columns = 0
        self._section_columns = 0
        self._nav: dict[str, SidebarButton] = {}
        self._page = "overview"
        self._last: OverviewView | None = None
        self.built = False

    def build(self) -> None:
        apply_window(self.root)
        self.root.grid_columnconfigure(0, weight=0, minsize=SIDEBAR)
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)
        self._sidebar()
        self._body()
        self.show("overview")
        self.poll = OverviewPoll(self.root, self.collect, self._apply)
        self.poll.start()
        self.built = True

    def shutdown(self) -> None:
        for widget in (
            getattr(self, "_metrics_frame", None),
            getattr(self, "_grid", None),
            getattr(self, "_lower", None),
        ):
            if widget is not None:
                cancel_layout(widget)
        for card in self._cards:
            cancel_layout(card)
        for card in self._metrics:
            cancel_layout(card)
        if self._computers_page is not None:
            self._computers_page.shutdown()
            self._computers_page = None
        if self._accounts_page is not None:
            self._accounts_page.shutdown()
            self._accounts_page = None
        self._command_generation += 1
        self._assign_generation += 1
        token = self._command_after
        self._command_after = None
        if token is not None:
            try:
                self.root.after_cancel(token)
            except Exception:
                pass
        if self.poll is not None:
            self.poll.stop()
            self.poll = None

    def _sidebar(self) -> None:
        side = ctk.CTkFrame(self.root, fg_color=SURFACE, width=SIDEBAR, corner_radius=0)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        ctk.CTkLabel(side, text="R.I.P.-Panel", text_color=TEXT, font=font(18, weight="bold")).pack(
            anchor="w", padx=SPACE * 2, pady=(SPACE * 3, SPACE // 2)
        )
        ctk.CTkLabel(side, text="Управление флотом", text_color=TEXT_MUTED, font=font(CAPTION)).pack(
            anchor="w", padx=SPACE * 2, pady=(0, SPACE * 2)
        )
        for key, label in (
            ("overview", "Обзор"),
            ("computers", "Компьютеры"),
            ("accounts", "Аккаунты"),
            ("lobby", "Лобби"),
            ("matches", "Матчи"),
        ):
            button = SidebarButton(side, label, lambda name=key: self.show(name))
            button.pack(fill="x", padx=SPACE, pady=2)
            self._nav[key] = button
        ctk.CTkFrame(side, fg_color=BORDER, height=1).pack(fill="x", padx=SPACE * 2, pady=SPACE * 2)
        SidebarButton(side, "Прежняя панель", lambda: self.on_classic("")).pack(fill="x", padx=SPACE, pady=2)
        ctk.CTkLabel(
            side, text="Фарм, Wingman и настройки остаются в прежней панели.",
            text_color=TEXT_MUTED, font=font(CAPTION), justify="left", wraplength=SIDEBAR - SPACE * 4,
        ).pack(anchor="w", padx=SPACE * 2, pady=SPACE)

    def _body(self) -> None:
        self.body = ctk.CTkFrame(self.root, fg_color=BACKGROUND, corner_radius=0)
        self.body.grid(row=0, column=1, sticky="nsew")
        self.body.grid_rowconfigure(1, weight=1)
        self.body.grid_columnconfigure(0, weight=1)
        self.header = PageHeader(self.body, "Обзор", "")
        self.header.grid(row=0, column=0, sticky="ew", padx=SPACE * 3, pady=(SPACE * 2, SPACE // 2))
        self.content = ctk.CTkScrollableFrame(
            self.body, fg_color=BACKGROUND,
            scrollbar_fg_color=BACKGROUND, scrollbar_button_color=BORDER,
            scrollbar_button_hover_color=SURFACE_RAISED,
        )
        relax_scrollbar(self.content)
        self.content.grid(row=1, column=0, sticky="nsew", padx=(SPACE * 2, SPACE * 3), pady=(0, SPACE * 2))
        self.content.grid_columnconfigure(0, weight=1)

    def show(self, page: str) -> None:
        self._page = page
        for key, button in self._nav.items():
            button.set_active(key == page)
        if self._computers_page is not None:
            self._computers_page.shutdown()
            self._computers_page = None
        if self._accounts_page is not None:
            self._accounts_page.shutdown()
            self._accounts_page = None
        self._lobbies_page = None
        for child in self.content.winfo_children():
            child.destroy()
        self._cards.clear()
        self._metrics.clear()
        titles = {
            "overview": ("Обзор", "Компьютеры, назначения и текущая операция. Команды отсюда не отправляются."),
            "computers": ("Компьютеры", "Подключённые компьютеры и аккаунты, сохранённые на каждом из них."),
            "accounts": ("Аккаунты", "Где сохранён каждый аккаунт. Пароли и файлы .maFile здесь не показываются."),
            "lobby": ("Лобби", "Две пары: PC01 + PC02 и PC03 + PC04."),
            "matches": ("Матчи", "Раздел закрыт до проверки игровых сессий."),
        }
        title, summary = titles[page]
        self.header.set(title, summary)
        if page == "overview":
            self._build_overview()
            if self._last is not None:
                self._apply(self._last, "")
            return
        if page == "computers":
            self._build_computers()
            return
        if page == "lobby":
            self._build_lobbies()
            return
        if page == "accounts":
            self._build_accounts()
            return
        texts = {
            "matches": "Запуск матча из новой панели недоступен. Раздел появится после отдельной проверки.",
        }
        actions = {
            "matches": ("Открыть прежние инструменты", ""),
        }
        label, focus = actions[page]
        EmptyState(self.content, texts[page]).pack(fill="x", pady=(0, SPACE * 2))
        ctk.CTkButton(
            self.content, text=label, command=lambda name=focus: self.on_classic(name),
            height=BUTTON_HEIGHT, fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=BACKGROUND,
            font=font(BODY, weight="bold"),
        ).pack(anchor="w")

    def _build_overview(self) -> None:
        self.notice = Notice(self.content)
        self.notice.grid(row=0, column=0, sticky="ew", pady=(0, SPACE))
        self.notice.set("Получение состояния", "Читаем уже открытые источники. Команды не отправляются.")
        self._metrics_frame = ctk.CTkFrame(self.content, fg_color="transparent")
        self._metrics_frame.grid(row=1, column=0, sticky="ew", pady=(0, SPACE))
        for _column in range(4):
            card = MetricCard(self._metrics_frame)
            self._metrics.append(card)
        bind_frame_configure(self._metrics_frame, lambda _event: schedule_layout(self._metrics_frame, self._place_metrics))
        schedule_layout(self._metrics_frame, self._place_metrics)
        self._grid = ctk.CTkFrame(self.content, fg_color="transparent")
        self._grid.grid(row=2, column=0, sticky="ew")
        for _index in range(4):
            self._cards.append(ComputerCard(self._grid))
        bind_frame_configure(self._grid, lambda _event: schedule_layout(self._grid, self._place_cards))
        schedule_layout(self._grid, self._place_cards)
        self._lower = ctk.CTkFrame(self.content, fg_color="transparent")
        self._lower.grid(row=3, column=0, sticky="ew", pady=(SPACE, 0))
        self.accounts = SectionCard(self._lower, "Аккаунты")
        self.lobby = SectionCard(self._lower, "Лобби")
        bind_frame_configure(self._lower, lambda _event: schedule_layout(self._lower, self._place_sections))
        schedule_layout(self._lower, self._place_sections)
        self.operation = SectionCard(self.content, "Операция")
        self.operation.grid(row=4, column=0, sticky="ew", pady=(SPACE * 2, SPACE))

    def _place_metrics(self, width: int | None = None) -> None:
        if width is None:
            width = self._metrics_frame.winfo_width()
        columns = metric_columns(width) if width > 1 else 4
        if columns == self._metric_columns and self._metrics[0].winfo_manager():
            return
        self._metric_columns = columns
        for index, card in enumerate(self._metrics):
            row, column = divmod(index, columns)
            card.grid(
                row=row, column=column, sticky="ew",
                padx=(0 if column == 0 else SPACE, 0),
                pady=(0 if row == 0 else SPACE, 0),
            )
        for column in range(4):
            self._metrics_frame.grid_columnconfigure(column, weight=1 if column < columns else 0)

    def _place_cards(self, width: int | None = None) -> None:
        if width is None:
            width = self._grid.winfo_width()
        columns = card_columns(width) if width > 1 else 2
        if columns == self._card_columns and self._cards[0].winfo_manager():
            return
        self._card_columns = columns
        for index, card in enumerate(self._cards):
            row, column = divmod(index, columns)
            card.grid(
                row=row, column=column, sticky="new",
                padx=(0 if column == 0 else SPACE, 0),
                pady=(0, SPACE),
            )
        self._grid.grid_columnconfigure(0, weight=1)
        self._grid.grid_columnconfigure(1, weight=1 if columns == 2 else 0)

    def _place_sections(self, width: int | None = None) -> None:
        if width is None:
            width = self._lower.winfo_width()
        columns = section_columns(width) if width > 1 else 2
        if columns == self._section_columns and self.accounts.winfo_manager():
            return
        self._section_columns = columns
        if columns == 2:
            self.accounts.grid(row=0, column=0, sticky="nsew", padx=(0, SPACE), pady=0)
            self.lobby.grid(row=0, column=1, sticky="nsew", padx=0, pady=0)
        else:
            self.accounts.grid(row=0, column=0, columnspan=2, sticky="ew", padx=0, pady=(0, SPACE))
            self.lobby.grid(row=1, column=0, columnspan=2, sticky="ew", padx=0, pady=0)
        self._lower.grid_columnconfigure(0, weight=1)
        self._lower.grid_columnconfigure(1, weight=1 if columns == 2 else 0)

    def _show_notice(self, title: str, body: str, action: str = "", focus: str = "") -> None:
        self.notice.grid(row=0, column=0, sticky="ew", pady=(0, SPACE))
        command = (lambda name=focus: self.on_classic(name)) if action else None
        self.notice.set(title, body, action, command)

    def _computers_heading(self, title: str, summary: str) -> None:
        if self._page == "computers":
            self.header.set(title, summary)

    def _build_computers(self) -> None:
        self._computers_page = ComputersPage(
            self._refresh, self._request_import, self._computers_heading, self._request_launch,
            on_lobby=self._request_lobby if self.lobby_prep is not None else None,
            on_invite=self._request_invite if self.invite_send is not None else None,
            on_enroll=self._issue_computer_code if self.enrol is not None else None,
        )
        self._computers_page.build(self.content)
        self._computers_page.update(self._source or {}, read_error=self._read_error)

    def _build_lobbies(self) -> None:
        self._lobbies_page = LobbiesPage(self._refresh, self._request_leader_search if self.search else None)
        self._lobbies_page.build(self.content)
        self._paint_lobbies()

    def _paint_lobbies(self) -> None:
        if self._page == "lobby" and self._lobbies_page is not None:
            self._lobbies_page.update(self._source, error=self._read_error)
            if getattr(self, "_search_waiting", False) or getattr(self, "_cycle_waiting", False):
                self._lobbies_page.set_pending("Отправка команды…")
            elif getattr(self, "_search_message", "") or getattr(self, "_cycle_message", ""):
                self._lobbies_page.cycle_status.configure(
                    text=self._search_message or self._cycle_message,
                )

    def _request_cycle(self, action: str) -> None:
        if self._cycle_waiting or self.cycle is None:
            return
        import uuid
        operation = uuid.uuid4().hex
        if action == "start":
            self._cycle_run_id = "cycle-" + operation
        else:
            self._cycle_run_id = str(((self._source or {}).get("cycle") or {}).get("run_id") or self._cycle_run_id)
        self._cycle_waiting = True
        self._cycle_message = ""
        generation = self._command_generation
        self._paint_lobbies()

        def work() -> None:
            try:
                result = self.cycle(action, operation, self._cycle_run_id)
            except Exception:
                result = {"ok": False, "unknown": True, "error": "Результат неизвестен; повторная команда не отправлена"}
            self._command_results.put(("cycle", generation, action, result))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _request_leader_search(self, action: str) -> None:
        if self._search_waiting or self.search is None:
            return
        self._search_waiting = True
        self._search_message = ""
        generation = self._command_generation
        self._paint_lobbies()

        def work() -> None:
            try:
                result = self.search(action)
            except Exception:
                result = {"ok": False, "unknown": True, "error": "Результат неизвестен; повторная команда не отправлена"}
            self._command_results.put(("search", generation, action, result))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _search_finished(self, generation: int, action: str, result: dict) -> None:
        self._search_waiting = False
        if generation != self._command_generation:
            return
        if result.get("ok"):
            self._search_message = ""
        else:
            self._search_message = str(result.get("error") or "Команда отклонена")
        self._paint_lobbies()

    def _cycle_finished(self, generation: int, action: str, result: dict) -> None:
        self._cycle_waiting = False
        if generation != self._command_generation:
            return
        if result.get("ok"):
            self._cycle_run_id = str(result.get("run_id") or self._cycle_run_id)
            self._cycle_message = ""
        else:
            self._cycle_message = str(result.get("error") or "Команда отклонена")
            if action == "start" and not result.get("unknown"):
                self._cycle_run_id = ""
        self._refresh()
        self._paint_lobbies()

    def _issue_computer_code(self, agent_id: str) -> str:
        if self.enrol is None:
            return ""
        return str(self.enrol(agent_id) or "")

    def _refresh(self) -> None:
        if self.poll is not None:
            self.poll.kick()

    def _request_command(self, agent_id: str, command: str) -> None:
        source = self._source or {}
        from panel.rip.fleet import command_decision
        allowed, _reason = command_decision(source, agent_id, command)
        if not allowed or self.submit is None:
            return
        if self._desk.blocking(agent_id, command) is not None:
            return
        track = self._desk.prepare(agent_id, command)
        self._desk.mark_sending(track.local_id)
        generation = self._command_generation
        self._paint_computers()

        def work() -> None:
            try:
                result = self.submit(agent_id, command)
            except Exception as exc:
                result = {"ok": False, "queued": None, "command_id": "", "error": str(exc) or "результат неизвестен"}
            self._command_results.put(("command", generation, track.local_id, result))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _watch_command(self) -> None:
        if self._command_after is not None:
            return
        self._command_after = self.root.after(50, self._drain_commands)

    def _drain_commands(self) -> None:
        self._command_after = None
        while True:
            try:
                kind, generation, local_id, result = self._command_results.get_nowait()
            except queue.Empty:
                break
            if kind == "search":
                self._search_finished(generation, local_id, result)
            elif kind == "cycle":
                self._cycle_finished(generation, local_id, result)
            elif kind == "assign":
                self._assignment_finished(generation, local_id, result)
            elif kind == "import":
                self._import_finished(generation, local_id, result)
            elif kind == "launch":
                self._launch_finished(generation, local_id, result)
            elif kind == "lobby":
                self._lobby_finished(generation, local_id, result)
            elif kind == "invite":
                self._invite_finished(generation, local_id, result)
            else:
                self._command_finished(generation, local_id, result)
        pending = any(track.phase == "sending" for track in self._desk.tracks.values())
        pending = pending or any(track.phase == "sending" for track in self._assignments.tracks.values())
        if pending or self._awaiting_result or self._import_waiting or self._launch_waiting or self._lobby_waiting or self._invite_waiting or getattr(self, "_cycle_waiting", False) or getattr(self, "_search_waiting", False):
            self._watch_command()

    def _command_finished(self, generation: int, local_id: str, result: dict) -> None:
        if generation != self._command_generation:
            return
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        queued = result.get("queued")
        if queued is True:
            self._desk.accept(local_id, str(result.get("command_id") or ""))
        elif queued is False:
            self._desk.reject(local_id, str(result.get("error") or "Команда отклонена"))
        else:
            self._desk.unknown(local_id, str(result.get("error") or "Результат неизвестен. Повторно команда не отправлена."))
        self._paint_computers()

    def _request_import(self, agent_id: str, operation_id: str, login: str, password: str,
                        shared_secret: str, identity_secret: str, account_name: str) -> None:
        generation = self._command_generation
        self._import_waiting += 1

        def work() -> None:
            try:
                if self.importer is None:
                    result = {"ok": False, "saved": False, "error": "Coordinator недоступен"}
                else:
                    result = self.importer({
                        "operation_id": operation_id,
                        "agent_id": agent_id,
                        "login": login,
                        "password": password,
                        "shared_secret": shared_secret,
                        "identity_secret": identity_secret,
                        "account_name": account_name,
                    })
            except Exception:
                result = {"ok": False, "saved": False, "error": "Не удалось сохранить аккаунт."}
            self._command_results.put(("import", generation, agent_id, result if isinstance(result, dict) else {}))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _import_finished(self, generation: int, agent_id: str, result: dict) -> None:
        self._import_waiting = max(0, self._import_waiting - 1)
        if generation != self._command_generation:
            return
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        if self._computers_page is not None:
            self._computers_page.show_import_result(agent_id, result)
        self._refresh()

    def _request_launch(self, agent_id: str, operation_id: str, login: str) -> None:
        generation = self._command_generation
        self._launch_waiting += 1

        def work() -> None:
            try:
                if self.launcher is None:
                    result = {"ok": False, "status": "error", "error": "Coordinator недоступен", "login": login}
                else:
                    result = self.launcher({
                        "operation_id": operation_id,
                        "agent_id": agent_id,
                        "login": login,
                    })
            except Exception:
                result = {"ok": False, "status": "error", "error": "Не удалось запустить аккаунт.", "login": login}
            if not isinstance(result, dict):
                result = {"ok": False, "status": "error", "error": "Не удалось запустить аккаунт.", "login": login}
            result.setdefault("login", login)
            self._command_results.put(("launch", generation, agent_id, result))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _launch_finished(self, generation: int, agent_id: str, result: dict) -> None:
        self._launch_waiting = max(0, self._launch_waiting - 1)
        if generation != self._command_generation:
            return
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        if self._computers_page is not None:
            self._computers_page.show_launch_result(agent_id, result)
        self._refresh()

    def _request_lobby(self, agent_id: str, operation_id: str, login: str) -> None:
        generation = self._command_generation
        self._lobby_waiting += 1

        def work() -> None:
            try:
                if self.lobby_prep is None:
                    result = {
                        "ok": False, "lobby_step": "STOPPED",
                        "lobby_error": "Coordinator недоступен", "login": login,
                    }
                else:
                    result = self.lobby_prep({
                        "operation_id": operation_id,
                        "agent_id": agent_id,
                        "login": login,
                    })
            except Exception:
                result = {
                    "ok": False, "lobby_step": "STOPPED",
                    "lobby_error": "Не удалось подготовить лобби.", "login": login,
                }
            if not isinstance(result, dict):
                result = {
                    "ok": False, "lobby_step": "STOPPED",
                    "lobby_error": "Не удалось подготовить лобби.", "login": login,
                }
            result.setdefault("login", login)
            self._command_results.put(("lobby", generation, agent_id, result))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _lobby_finished(self, generation: int, agent_id: str, result: dict) -> None:
        self._lobby_waiting = max(0, self._lobby_waiting - 1)
        if generation != self._command_generation:
            return
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        if self._computers_page is not None:
            self._computers_page.show_lobby_result(agent_id, result)
        self._refresh()

    def _request_invite(self, agent_id: str, operation_id: str, login: str) -> None:
        from panel.rip.accounts import account_list_lines, choose_invite_partner
        lines = account_list_lines(self._source or {}, self._accounts_view)
        partner, error = choose_invite_partner(lines, agent_id, login, source=self._source or {})
        if partner is None:
            if self._computers_page is not None:
                self._computers_page.show_invite_result(agent_id, {
                    "leader_login": login, "invite_step": "FAILED", "invite_error": error,
                    "operation_id": operation_id,
                })
            return
        generation = self._command_generation
        self._invite_waiting += 1
        follower_agent = partner.agent_id
        follower_login = partner.login

        def work() -> None:
            try:
                if self.invite_send is None:
                    result = {
                        "ok": False, "invite_step": "FAILED",
                        "invite_error": "Coordinator недоступен", "leader_login": login,
                    }
                else:
                    result = self.invite_send({
                        "operation_id": operation_id,
                        "agent_id": agent_id,
                        "leader_login": login,
                        "follower_agent_id": follower_agent,
                        "follower_login": follower_login,
                    })
            except Exception:
                result = {
                    "ok": False, "invite_step": "FAILED",
                    "invite_error": "Не удалось отправить приглашение.", "leader_login": login,
                }
            if not isinstance(result, dict):
                result = {
                    "ok": False, "invite_step": "FAILED",
                    "invite_error": "Не удалось отправить приглашение.", "leader_login": login,
                }
            result.setdefault("leader_login", login)
            result.setdefault("operation_id", operation_id)
            self._command_results.put(("invite", generation, agent_id, result))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _invite_finished(self, generation: int, agent_id: str, result: dict) -> None:
        self._invite_waiting = max(0, self._invite_waiting - 1)
        if generation != self._command_generation:
            return
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        if self._computers_page is not None:
            self._computers_page.show_invite_result(agent_id, result)
        self._refresh()

    def _open_computer(self, agent_id: str) -> None:
        self.show("computers")
        if self._computers_page is not None:
            self._computers_page.open_agent(agent_id)

    def _paint_computers(self) -> None:
        if self._page == "computers" and self._computers_page is not None:
            self._computers_page.update(self._source or {}, read_error=self._read_error)

    def _lost_agents(self, source: dict) -> set[str]:
        agents = source.get("agents") or {}
        lost = set()
        for track in self._desk.tracks.values():
            if track.phase != "waiting":
                continue
            observed = agents.get(track.agent_id) if isinstance(agents, dict) else None
            if not isinstance(observed, dict) or str(observed.get("link") or "") != "healthy":
                lost.add(track.agent_id)
        return lost

    def _build_accounts(self) -> None:
        self._accounts_page = AccountsPage(self._open_computer)
        self._accounts_page.build(self.content)
        if self._accounts_view is None:
            self._accounts_view = build_accounts(self._source or {})
        self._paint_accounts()

    def _request_assignment(self, action: str, plan: dict) -> None:
        if action == "commit" and self._assignments.blocking() and plan.get("local_id"):
            track = self._assignments.tracks.get(plan["local_id"])
            if track is not None and track.phase == "waiting":
                return
        generation = self._assign_generation
        local_id = str(plan.get("local_id") or "")
        self._awaiting_result = True

        def work() -> None:
            try:
                result = self.assign(action, plan)
            except Exception as exc:
                result = {"ok": False, "queued": None, "error": str(exc) or "результат неизвестен"}
            self._command_results.put(("assign", generation, local_id, result))

        threading.Thread(target=work, daemon=True).start()
        self._watch_command()

    def _assignment_finished(self, generation: int, local_id: str, result: dict) -> None:
        if generation != self._assign_generation:
            return
        self._awaiting_result = False
        queued = result.get("queued")
        if result.get("saved") is True:
            self._assignments.finish(local_id, "completed", "Сохранено. Это подтверждено ответом координатора.")
        elif queued is True:
            self._assignments.accept(local_id)
        elif queued is False:
            self._assignments.reject(local_id, str(result.get("error") or "Назначение отклонено"))
        else:
            self._assignments.unknown(local_id, "Результат неизвестен. Повторно назначение не отправлено.")
        self._paint_accounts()

    def _paint_accounts(self) -> None:
        if self._page != "accounts" or self._accounts_page is None:
            return
        self._accounts_page.update(
            self._source or {}, accounts=self._accounts_view, read_error=self._read_error,
        )

    def _apply(self, view: OverviewView | None, error: str, computers=None, source=None, accounts=None) -> None:
        if source is not None:
            self._source = source
            self._desk.observe(list(source.get("commands") or []), lost_agents=self._lost_agents(source))
        if computers is not None:
            self._computers_view = computers
        if accounts is not None:
            self._accounts_view = accounts
        self._assignments.poll()
        self._read_error = error or ""
        if self._page == "accounts":
            self._paint_accounts()
            return
        if self._page == "lobby":
            self._paint_lobbies()
            return
        if self._page == "computers":
            self._paint_computers()
            if error and self._computers_page is not None and self._computers_view is None:
                self._computers_page.status.configure(text="Статус не получен. " + error)
            return
        if self._page != "overview" or not self._cards:
            return
        if error or view is None:
            self._show_notice(
                "Статус не получен",
                "Следующая попытка через несколько секунд. " + error,
            )
            return
        self._last = view
        self.header.set("Обзор", view.summary)
        if view.notice_title:
            self._show_notice(view.notice_title, view.notice, view.notice_action, view.notice_focus)
        else:
            self.notice.grid_remove()
        for card, metric in zip(self._metrics, view.metrics):
            card.set(*metric)
        for widget, model in zip(self._cards, view.computers):
            widget.set(model)
        self.accounts.set(view.accounts, view.accounts_detail)
        self.lobby.set(view.lobby, view.lobby_detail)
        self.operation.set(view.operation, view.operation_detail)
