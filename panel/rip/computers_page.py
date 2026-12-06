"""Connected computers and the account form for one of them."""
from __future__ import annotations

import uuid
from pathlib import Path

import customtkinter as ctk
from tkinter import filedialog

from modules.vault.mafile import parse_mafile
from panel.rip.directory import ComputerCard, Directory, accounts_for, build_directory
from panel.rip.overview import (
    ACCEPT_CLICKED_TEXT, ACCEPT_READY_TEXT, ASSEMBLED, INCOMING_EXPECTED, INCOMING_UNVERIFIED,
    accept_label, incoming_label, lobby_assembled,
)
from panel.rip.theme import (
    ACCENT, ACCENT_HOVER, BACKGROUND, BODY, BORDER, BUTTON_HEIGHT, CAPTION, DISABLED, RADIUS, SECTION,
    SPACE, SUCCESS, SURFACE, SURFACE_RAISED, TEXT, TEXT_MUTED, WARNING, font, tone_color,
)
from panel.rip.widgets import (
    bind_frame_configure, cancel_layout, dark_entry, fit_text, primary_button, quiet_button, schedule_layout,
)

_BAD_VAULT = frozenset({"bad_key", "corrupt", "unreadable"})
_LIST_TITLE = "Компьютеры"
_LIST_SUMMARY = "Подключённые компьютеры и аккаунты, сохранённые на каждом из них."
_OFFLINE_NOTE = "Для добавления аккаунта компьютер должен быть на связи"
_EMPTY_ACCOUNTS = "На этом компьютере пока нет аккаунтов"
_FORM_WIDTH = 440


class ComputersPage:
    def __init__(self, on_refresh, on_import, on_heading=None, on_launch=None, on_lobby=None,
                 on_invite=None, on_enroll=None) -> None:
        self.on_refresh = on_refresh
        self.on_import = on_import
        self.on_heading = on_heading
        self.on_launch = on_launch
        self.on_lobby = on_lobby
        self.on_invite = on_invite
        self.on_enroll = on_enroll
        self.directory: Directory | None = None
        self._source: dict = {}
        self._cards: dict[str, _ComputerCard] = {}
        self._rows: dict[str, _AccountLine] = {}
        self._selected = ""
        self._confirmed: dict[str, list[str]] = {}
        self._mafile = ""
        self._operation = ""
        self._operation_login = ""
        self._busy = False
        self._launching = ""
        self._launch_ops: dict[str, str] = {}
        self._overlay: dict[str, tuple[str, str]] = {}
        self._lobbying = ""
        self._lobby_ops: dict[str, str] = {}
        self._lobby_overlay: dict[str, tuple[str, str]] = {}
        self._inviting = ""
        self._invite_ops: dict[str, str] = {}
        self._invite_latest: dict[str, str] = {}
        self._invite_overlay: dict[str, tuple[str, str]] = {}
        self._built = False
        self._show_form = False
        self._columns = 0
        self._read_error = ""
        self._enroll_notice = ""
        self._enroll_agent = ""
        self._enroll_busy = False

    def build(self, parent) -> None:
        self.host = ctk.CTkFrame(parent, fg_color="transparent")
        self.host.grid(row=0, column=0, sticky="ew")
        self.host.grid_columnconfigure(0, weight=1)
        self.list_frame = ctk.CTkFrame(self.host, fg_color="transparent")
        self.list_frame.grid(row=0, column=0, sticky="ew")
        self.list_frame.grid_columnconfigure(0, weight=1)
        self._status_row = 0
        if self.on_enroll is not None:
            box = ctk.CTkFrame(self.list_frame, fg_color="transparent")
            box.grid(row=0, column=0, sticky="ew", pady=(0, SPACE))
            box.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                box, text="Регистрация компьютера", text_color=TEXT, font=font(BODY, weight="bold"), anchor="w",
            ).grid(row=0, column=0, columnspan=2, sticky="w")
            self._agent_entry = dark_entry(box, placeholder_text="agent id, например pc3")
            self._agent_entry.grid(row=1, column=0, sticky="ew", padx=(0, SPACE), pady=(SPACE // 2, 0))
            quiet_button(box, "Выдать код", self._issue_code, width=120).grid(
                row=1, column=1, sticky="e", pady=(SPACE // 2, 0),
            )
            self._status_row = 2
        self.status = ctk.CTkLabel(
            self.list_frame, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left",
        )
        self.cards = ctk.CTkFrame(self.list_frame, fg_color="transparent")
        self.cards.grid(row=self._status_row + 1, column=0, sticky="ew")
        self.cards.grid_columnconfigure(0, weight=1)
        self.empty = ctk.CTkLabel(
            self.cards, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left",
        )
        bind_frame_configure(self.cards, lambda _event: schedule_layout(self.cards, self._place_cards))
        self._detail()
        self._built = True

    def update(self, source: dict, *, read_error: str = "") -> None:
        self._source = source or {}
        self._read_error = read_error
        self._retire_code_notice()
        confirmed = {key: tuple(value) for key, value in self._confirmed.items()}
        self.directory = build_directory(self._source, confirmed)
        self._note_party()
        self._note_incoming()
        self._note_accept()
        self._sync_cards()
        if self._selected:
            self._fill_detail()
            self.list_frame.grid_remove()
            self.detail.grid(row=0, column=0, sticky="ew")
        else:
            self.detail.grid_remove()
            self.list_frame.grid(row=0, column=0, sticky="ew")
            self._show_list_status(read_error)
        self._publish_heading()

    def _note_party(self) -> None:
        if self.directory is None:
            return
        agents = self._source.get("agents") if isinstance(self._source, dict) else None
        fresh = set()
        if isinstance(agents, dict):
            fresh = {str(agent_id) for agent_id, observed in agents.items() if lobby_assembled(observed)}
        for account in self.directory.accounts:
            current = self._lobby_overlay.get(account.key, ("", ""))[0]
            if account.agent_id in fresh and self._lobbying != account.key:
                self._lobby_overlay[account.key] = (ASSEMBLED, "ok")
            elif current == ASSEMBLED and account.agent_id not in fresh:
                self._lobby_overlay.pop(account.key, None)
        if not self._built or self._busy:
            return
        if self._selected in fresh:
            self.result.configure(text=ASSEMBLED, text_color=tone_color("ok"))
        elif self.result.cget("text") == ASSEMBLED:
            self.result.configure(text="")

    def _note_incoming(self) -> None:
        if not isinstance(self._source, dict):
            return
        agents = self._source.get("agents")
        observed = agents.get(self._selected) if isinstance(agents, dict) else None
        label = incoming_label(observed)
        if not self._built or self._busy:
            return
        current = self.result.cget("text")
        notices = {INCOMING_EXPECTED, INCOMING_UNVERIFIED}
        if label:
            self.result.configure(text=label, text_color=tone_color("warn"))
        elif current in notices:
            self.result.configure(text="")

    def _note_accept(self) -> None:
        if not isinstance(self._source, dict) or not self._built or self._busy:
            return
        agents = self._source.get("agents")
        observed = agents.get(self._selected) if isinstance(agents, dict) else None
        label = accept_label(observed)
        current = self.result.cget("text")
        notices = {ACCEPT_READY_TEXT, ACCEPT_CLICKED_TEXT}
        if label and current != ASSEMBLED:
            self.result.configure(text=label, text_color=tone_color("warn"))
        elif current in notices:
            self.result.configure(text="")

    def open_agent(self, agent_id: str) -> None:
        self._selected = agent_id
        self._close_form(clear=True)
        if self.directory is not None:
            self.update(self._source)

    def show_import_result(self, agent_id: str, result: dict) -> None:
        self._busy = False
        saved = result.get("saved") is True
        login = str(result.get("login") or "")
        if saved and login:
            found = self._confirmed.setdefault(agent_id, [])
            if login not in found:
                found.append(login)
            self._operation = ""
            self._close_form(clear=True)
            if self._built:
                self.result.configure(text="Аккаунт добавлен", text_color=SUCCESS)
        elif self._built:
            self.result.configure(
                text=str(result.get("error") or "Не удалось сохранить аккаунт."),
                text_color=WARNING,
            )
        if self.directory is not None:
            self.update(self._source)

    def shutdown(self) -> None:
        if not self._built:
            return
        for card in self._cards.values():
            card.shutdown()
        for row in self._rows.values():
            row.shutdown()
        for widget in (self.status, self.detail_body, self.result, self.empty_accounts, self.file_label, self.cards):
            cancel_layout(widget)

    def _publish_heading(self) -> None:
        if self.on_heading is None:
            return
        card = self._card()
        if card is None:
            self.on_heading(_LIST_TITLE, _LIST_SUMMARY)
        else:
            self.on_heading(card.title, card.link)

    def _issue_code(self) -> None:
        if self.on_enroll is None or self._enroll_busy:
            return
        typed = self._agent_entry.get().strip().lower()
        self._enroll_busy = True
        try:
            notice = self.on_enroll(typed)
        except Exception as exc:
            notice = f"Регистрация отклонена: {exc}"
        finally:
            self._enroll_busy = False
        self._enroll_agent = typed
        self._enroll_notice = str(notice or "Код не выдан")
        self._show_list_status(self._read_error)
        if self.on_refresh is not None:
            self.on_refresh()

    def _retire_code_notice(self) -> None:
        agent = self._enroll_agent
        if not agent or not self._enroll_notice:
            return
        for item in self._source.get("registrations") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("agent_id") or "") == agent and item.get("registration") == "registered":
                self._enroll_notice = ""
                self._enroll_agent = ""
                return

    def _show_list_status(self, read_error: str) -> None:
        notice = self.directory.notice if self.directory else ""
        if self._enroll_notice:
            text, tone = self._enroll_notice, "warn"
        elif read_error:
            text, tone = "Последнее чтение не удалось. " + read_error, "warn"
        elif notice:
            text, tone = notice, "warn"
        else:
            text, tone = "", "muted"
        if text:
            self.status.configure(text=text, text_color=tone_color(tone))
            self.status.grid(row=self._status_row, column=0, sticky="ew", pady=(0, SPACE))
        else:
            self.status.grid_remove()

    def _sync_cards(self) -> None:
        wanted = {card.agent_id: card for card in self.directory.computers} if self.directory else {}
        changed = False
        for agent_id in list(self._cards):
            if agent_id not in wanted:
                card = self._cards.pop(agent_id)
                card.shutdown()
                card.destroy()
                changed = True
        if not wanted:
            self.empty.configure(text="Подключённых компьютеров нет.")
            self.empty.grid(row=0, column=0, sticky="w", pady=SPACE)
            return
        self.empty.grid_remove()
        for card in wanted.values():
            widget = self._cards.get(card.agent_id)
            if widget is None:
                widget = _ComputerCard(self.cards, self.open_agent)
                self._cards[card.agent_id] = widget
                changed = True
            widget.set(card)
        if changed:
            self._columns = 0
        schedule_layout(self.cards, self._place_cards)

    def _place_cards(self) -> None:
        if not self._cards or self._selected:
            return
        width = self.cards.winfo_width()
        columns = 2 if width >= 920 else 1
        if columns == self._columns and all(card.winfo_manager() for card in self._cards.values()):
            return
        self._columns = columns
        ordered = list(self.directory.computers) if self.directory else []
        for index, card in enumerate(ordered):
            widget = self._cards.get(card.agent_id)
            if widget is None:
                continue
            row, column = divmod(index, columns)
            widget.grid(
                row=row, column=column, sticky="ew",
                padx=(0 if column == 0 else SPACE, 0),
                pady=(0, SPACE),
            )
        for column in range(2):
            self.cards.grid_columnconfigure(column, weight=1 if column < columns else 0)

    def _detail(self) -> None:
        self.detail = ctk.CTkFrame(self.host, fg_color="transparent")
        self.detail.grid_columnconfigure(0, weight=1)
        self.back_button = quiet_button(self.detail, "Назад", self._back, width=96)
        self.back_button.grid(row=0, column=0, sticky="w", pady=(0, SPACE))
        self.detail_title = ctk.CTkLabel(
            self.detail, text="", text_color=TEXT, font=font(SECTION, weight="bold"), anchor="w",
        )
        self.detail_body = ctk.CTkLabel(
            self.detail, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left",
        )
        self.detail_body.grid(row=1, column=0, sticky="ew", pady=(0, SPACE))
        bind_frame_configure(self.detail_body, lambda _event: schedule_layout(self.detail_body, self._fit_detail))
        head = ctk.CTkFrame(self.detail, fg_color="transparent")
        head.grid(row=2, column=0, sticky="ew", pady=(0, SPACE))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            head, text="Аккаунты", text_color=TEXT, font=font(SECTION, weight="bold"), anchor="w",
        ).grid(row=0, column=0, sticky="w")
        self.open_form = primary_button(head, "Добавить аккаунт", self._open_form, width=176)
        self.open_form.grid(row=0, column=1, sticky="e")
        self.offline_note = ctk.CTkLabel(
            self.detail, text="", text_color=WARNING, font=font(CAPTION), anchor="w", justify="left",
        )
        self.account_list = ctk.CTkFrame(self.detail, fg_color="transparent")
        self.account_list.grid(row=4, column=0, sticky="ew")
        self.account_list.grid_columnconfigure(0, weight=1)
        self.empty_accounts = ctk.CTkLabel(
            self.account_list, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left",
        )
        self._form()
        self.result = ctk.CTkLabel(
            self.detail, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left",
        )
        self.result.grid(row=6, column=0, sticky="ew", pady=(SPACE, 0))

    def _form(self) -> None:
        self.form = ctk.CTkFrame(
            self.detail, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER,
        )
        self.form.grid_columnconfigure(0, weight=1)
        self.login_entry = self._labeled_entry(0, "Логин Steam", "Логин Steam")
        self.login_error = self._field_note(2)
        self.password_entry = self._labeled_entry(3, "Пароль Steam", "Пароль Steam", show="•")
        self.password_error = self._field_note(5)
        ctk.CTkLabel(
            self.form, text="Файл Steam Guard (.maFile)", text_color=TEXT_MUTED,
            font=font(CAPTION), anchor="w",
        ).grid(row=6, column=0, sticky="w", padx=SPACE * 2, pady=(SPACE, 2))
        file_row = ctk.CTkFrame(self.form, fg_color="transparent")
        file_row.grid(row=7, column=0, sticky="ew", padx=SPACE * 2)
        file_row.grid_columnconfigure(1, weight=1)
        self.file_button = quiet_button(file_row, "Выбрать файл", self._choose_file, width=140)
        self.file_button.grid(row=0, column=0, sticky="w")
        self.file_label = ctk.CTkLabel(
            file_row, text="Файл не выбран", text_color=TEXT_MUTED, font=font(CAPTION), anchor="w",
        )
        self.file_label.grid(row=0, column=1, sticky="ew", padx=(SPACE, 0))
        self.file_name = "Файл не выбран"
        bind_frame_configure(self.file_label, lambda _event: schedule_layout(self.file_label, self._fit_file))
        self.file_error = self._field_note(8)
        actions = ctk.CTkFrame(self.form, fg_color="transparent")
        actions.grid(row=9, column=0, sticky="w", padx=SPACE * 2, pady=(SPACE, SPACE * 2))
        self.cancel_button = quiet_button(actions, "Отмена", self._cancel, width=120)
        self.cancel_button.grid(row=0, column=0, sticky="w")
        self.add_button = primary_button(actions, "Добавить аккаунт", self._add, width=176)
        self.add_button.grid(row=0, column=1, sticky="w", padx=(SPACE, 0))
        bind_frame_configure(self.form, lambda _event: schedule_layout(self.form, self._fit_form))

    def _labeled_entry(self, row: int, caption: str, placeholder: str, **kwargs):
        top = SPACE * 2 if row == 0 else SPACE
        ctk.CTkLabel(
            self.form, text=caption, text_color=TEXT_MUTED, font=font(CAPTION), anchor="w",
        ).grid(row=row, column=0, sticky="w", padx=SPACE * 2, pady=(top, 2))
        entry = dark_entry(self.form, placeholder_text=placeholder, width=_FORM_WIDTH, **kwargs)
        entry.grid(row=row + 1, column=0, sticky="ew", padx=SPACE * 2)
        return entry

    def _field_note(self, row: int):
        label = ctk.CTkLabel(
            self.form, text="", text_color=WARNING, font=font(CAPTION), anchor="w", justify="left",
        )
        label.grid(row=row, column=0, sticky="ew", padx=SPACE * 2, pady=(2, 0))
        label.grid_remove()
        return label

    def _card(self) -> ComputerCard | None:
        if self.directory is None or not self._selected:
            return None
        return next((item for item in self.directory.computers if item.agent_id == self._selected), None)

    def _fill_detail(self) -> None:
        card = self._card()
        if card is None:
            self._selected = ""
            return
        self.detail_title.configure(text=card.title)
        lines = [card.accounts]
        programs = [item for item in (card.steam, card.cs2) if item]
        if programs:
            lines.append(" · ".join(programs))
        if card.diag:
            lines.append(card.diag)
        self.detail_body.configure(text="\n".join(lines), text_color=TEXT_MUTED)
        self._sync_rows(accounts_for(self.directory, card.agent_id))
        self._apply_availability(card)
        if self._show_form:
            self.form.grid(row=5, column=0, sticky="w", pady=(SPACE, 0))
        else:
            self.form.grid_remove()

    def _apply_availability(self, card: ComputerCard) -> None:
        blocked = card.vault in _BAD_VAULT
        offline = not card.reachable
        if blocked:
            self.result.configure(text="Защищённое хранилище недоступно.", text_color=WARNING)
        if offline:
            self.offline_note.configure(text=_OFFLINE_NOTE)
            self.offline_note.grid(row=3, column=0, sticky="ew", pady=(0, SPACE))
        else:
            self.offline_note.grid_remove()
            if self.result.cget("text") == _OFFLINE_NOTE:
                self.result.configure(text="")
        self._paint_add(not blocked and not offline and not self._busy)

    def _sync_rows(self, rows: tuple) -> None:
        wanted = {row.key: row for row in rows}
        for key in list(self._rows):
            if key not in wanted:
                widget = self._rows.pop(key)
                widget.shutdown()
                widget.destroy()
        if not rows:
            self.empty_accounts.configure(text=_EMPTY_ACCOUNTS)
            self.empty_accounts.grid(row=0, column=0, sticky="w", pady=(0, SPACE))
            return
        self.empty_accounts.grid_remove()
        for index, row in enumerate(rows):
            widget = self._rows.get(row.key)
            if widget is None:
                widget = _AccountLine(
                    self.account_list, self._launch, self._prepare_lobby,
                    self._invite if self.on_invite is not None else None,
                )
                self._rows[row.key] = widget
            status, tone = self._overlay.get(row.key, (row.status, row.status_tone))
            lobby, lobby_tone = self._lobby_overlay.get(row.key, ("", "muted"))
            invite, invite_tone = self._invite_overlay.get(row.key, ("", "muted"))
            card = self._card()
            busy = bool(self._launching or self._lobbying or self._inviting)
            enabled = bool(card and card.reachable and card.vault not in _BAD_VAULT and not busy)
            lobby_enabled = bool(card and card.reachable and self.on_lobby is not None and not busy)
            invite_enabled = bool(card and card.reachable and self.on_invite is not None and not busy)
            widget.set(
                row.login, status, tone, enabled, lobby=lobby, lobby_tone=lobby_tone,
                lobby_enabled=lobby_enabled, invite=invite, invite_tone=invite_tone,
                invite_enabled=invite_enabled,
            )
            widget.grid(row=index, column=0, sticky="ew", pady=(0, SPACE // 2))

    def _back(self) -> None:
        self._selected = ""
        self._close_form(clear=True)
        self.result.configure(text="")
        self.update(self._source)

    def _open_form(self) -> None:
        card = self._card()
        if card is None or not card.reachable or card.vault in _BAD_VAULT or self._busy:
            return
        self._clear_field_notes()
        self._show_form = True
        self.form.grid(row=5, column=0, sticky="w", pady=(SPACE, 0))
        schedule_layout(self.form, self._fit_form)

    def _cancel(self) -> None:
        if self._busy:
            self._show_form = False
            self.form.grid_remove()
            return
        self._close_form(clear=True)

    def _close_form(self, *, clear: bool) -> None:
        self._show_form = False
        if self._built:
            self.form.grid_remove()
        if clear:
            self._mafile = ""
            self._clear_field_notes()
            if self._built:
                self.login_entry.delete(0, "end")
                self.password_entry.delete(0, "end")
                self._set_file_name("Файл не выбран")

    def _choose_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.host.winfo_toplevel(),
            title="Файл .maFile",
            filetypes=(("Steam Guard", "*.maFile"), ("JSON", "*.json"), ("Все файлы", "*.*")),
        )
        if not path:
            return
        self._mafile = path
        self._set_file_name(Path(path).name)
        self._note(self.file_error, "")

    def _set_file_name(self, name: str) -> None:
        self.file_name = name
        self._fit_file()

    def _add(self) -> None:
        if self._busy or self.on_import is None or not self._selected:
            return
        card = self._card()
        if card is None or not card.reachable:
            self.result.configure(text=_OFFLINE_NOTE, text_color=WARNING)
            return
        if card.vault in _BAD_VAULT:
            self.result.configure(text="Защищённое хранилище недоступно.", text_color=WARNING)
            return
        login = self.login_entry.get().strip()
        password = self.password_entry.get()
        self._clear_field_notes()
        missing = False
        if not login:
            self._note(self.login_error, "Укажите логин Steam.")
            missing = True
        if not password:
            self._note(self.password_error, "Укажите пароль Steam.")
            missing = True
        if not self._mafile:
            self._note(self.file_error, "Выберите файл .maFile.")
            missing = True
        if missing:
            return
        try:
            account_name, shared, identity = parse_mafile(Path(self._mafile))
        except (OSError, ValueError):
            self._note(self.file_error, "Файл .maFile не подходит.")
            return
        if account_name.lower() != login.lower():
            self._note(self.file_error, "Файл .maFile относится к другому логину.")
            return
        if self._operation_login != login or not self._operation:
            self._operation = uuid.uuid4().hex
            self._operation_login = login
        self._busy = True
        self._paint_add(False)
        self.result.configure(text="Сохранение на компьютере…", text_color=TEXT_MUTED)
        self.password_entry.delete(0, "end")
        self.on_import(self._selected, self._operation, login, password, shared, identity, account_name)

    def _launch(self, login: str) -> None:
        if self._launching or self._lobbying or self._inviting or self._busy or self.on_launch is None or not self._selected:
            return
        card = self._card()
        if card is None or not card.reachable or card.vault in _BAD_VAULT:
            return
        key = f"{self._selected}:{login.lower()}"
        operation = self._launch_ops.get(key) or uuid.uuid4().hex
        self._launch_ops[key] = operation
        self._launching = key
        self._overlay[key] = ("Запускается", "muted")
        self.result.configure(text="Запускается", text_color=TEXT_MUTED)
        self.on_launch(self._selected, operation, login)
        if self.directory is not None:
            self._fill_detail()

    def _prepare_lobby(self, login: str) -> None:
        if self._launching or self._lobbying or self._inviting or self._busy or self.on_lobby is None or not self._selected:
            return
        card = self._card()
        if card is None or not card.reachable:
            return
        key = f"{self._selected}:{login.lower()}"
        operation = self._lobby_ops.get(key) or uuid.uuid4().hex
        self._lobby_ops[key] = operation
        self._lobbying = key
        self._lobby_overlay[key] = ("Готовится", "muted")
        self.result.configure(text="Готовится лобби", text_color=TEXT_MUTED)
        self.on_lobby(self._selected, operation, login)
        if self.directory is not None:
            self._fill_detail()

    def _invite(self, login: str) -> None:
        if self._launching or self._lobbying or self._inviting or self._busy or self.on_invite is None or not self._selected:
            return
        card = self._card()
        if card is None or not card.reachable:
            return
        key = f"{self._selected}:{login.lower()}"
        operation = uuid.uuid4().hex
        self._invite_ops[key] = operation
        self._invite_latest[key] = operation
        self._inviting = key
        self._invite_overlay[key] = ("Отправляется", "muted")
        self.result.configure(text="Отправляется приглашение", text_color=TEXT_MUTED)
        self.on_invite(self._selected, operation, login)
        if self.directory is not None:
            self._fill_detail()

    def show_launch_result(self, agent_id: str, result: dict) -> None:
        login = str(result.get("login") or "")
        key = f"{agent_id}:{login.lower()}"
        self._launching = ""
        self._launch_ops.pop(key, None)
        status = str(result.get("status") or "")
        error = str(result.get("error") or "")
        if status == "ready":
            shown, tone, notice = "Готов", "ok", "Готов"
        elif status == "started":
            shown, tone, notice = "Запущен", "ok", "Запущен"
        elif status == "already":
            shown, tone, notice = "Готов", "ok", "Готов"
        elif status == "steam" and error.startswith("Разрешение не подтверждено"):
            shown, tone, notice = "Разрешение", "warn", error
        elif status == "steam" and error.startswith("SteamID64 не подтверждён"):
            shown, tone, notice = "SteamID64", "warn", error
        elif status == "steam":
            shown, tone = "Steam авторизован", "warn"
            notice = error or "Главное меню CS2 не подтверждено."
        elif status == "guard":
            shown, tone = "Требуется подтверждение", "warn"
            notice = error or "Требуется подтверждение"
        elif status == "other":
            shown, tone = "Конфликт", "warn"
            notice = error or "На компьютере уже запущен другой аккаунт"
        elif "неизвестно" in error:
            shown, tone = "Состояние неизвестно", "warn"
            notice = error
        else:
            shown, tone = "Ошибка", "warn"
            notice = error or "Не удалось запустить аккаунт."
        stage = str(result.get("stage") or "").strip()
        code = str(result.get("error_code") or "").strip()
        if status not in {"ready", "already", "started"} and (stage or code):
            extra = " ".join(part for part in (stage, code) if part)
            if extra and extra not in notice:
                notice = f"{notice} [{extra}]"
        if login:
            self._overlay[key] = (shown, tone)
        if self._built:
            self.result.configure(text=notice, text_color=tone_color(tone))
        if self.directory is not None:
            self.update(self._source)

    def show_lobby_result(self, agent_id: str, result: dict) -> None:
        login = str(result.get("login") or "")
        key = f"{agent_id}:{login.lower()}"
        self._lobbying = ""
        self._lobby_ops.pop(key, None)
        step = str(result.get("lobby_step") or "")
        error = str(result.get("lobby_error") or result.get("error") or "")
        if step == "LOBBY_READY":
            shown, tone, notice = "Лобби готово", "ok", "Лобби готово"
        elif step == "WINGMAN_MAP_READY":
            shown, tone = "Карта выбрана", "warn"
            notice = error or "Напарники и Inferno выбраны. Панель партии не подтверждена."
        elif step == "PLAY_PAGE_READY":
            shown, tone = "Раздел «Играть»", "warn"
            notice = error or "Открыт раздел «Играть», лобби не подтверждено."
        elif step == "WINGMAN_CONFIRMED":
            shown, tone = "Лобби не подтверждено", "warn"
            notice = error or "Режим не подтверждает лобби."
        elif step:
            shown, tone = "Лобби не подтверждено", "warn"
            notice = error or "Лобби не подтверждено."
        else:
            shown, tone = "Лобби не подтверждено", "warn"
            notice = error or "Не удалось подготовить лобби."
        if login:
            self._lobby_overlay[key] = (shown, tone)
        if self._built:
            self.result.configure(text=notice, text_color=tone_color(tone))
        if self.directory is not None:
            self.update(self._source)

    def show_invite_result(self, agent_id: str, result: dict) -> None:
        login = str(result.get("leader_login") or result.get("login") or "")
        key = f"{agent_id}:{login.lower()}"
        incoming = str(result.get("operation_id") or "")
        latest = self._invite_latest.get(key, "")
        if latest and incoming != latest:
            return
        self._inviting = ""
        self._invite_ops.pop(key, None)
        step = str(result.get("invite_step") or "")
        error = str(result.get("invite_error") or result.get("error") or "")
        if step == "INVITE_SENT":
            shown, tone, notice = "Приглашение отправлено", "ok", "Приглашение отправлено"
        elif step == "INVITE_UNCONFIRMED":
            shown, tone = "Отправка не подтверждена", "warn"
            notice = error or "Отправка приглашения не подтверждена."
        else:
            shown, tone = "Приглашение не отправлено", "warn"
            notice = error or "Не удалось отправить приглашение."
        if login:
            self._invite_overlay[key] = (shown, tone)
        if self._built:
            self.result.configure(text=notice, text_color=tone_color(tone))
        if self.directory is not None:
            self.update(self._source)

    def _paint_add(self, enabled: bool) -> None:
        if enabled:
            colors = {"state": "normal", "fg_color": ACCENT, "hover_color": ACCENT_HOVER, "text_color": BACKGROUND}
        else:
            colors = {
                "state": "disabled", "fg_color": SURFACE_RAISED, "hover_color": SURFACE_RAISED,
                "text_color_disabled": DISABLED,
            }
        self.open_form.configure(**colors)
        self.add_button.configure(**colors)

    def _note(self, label, text: str) -> None:
        if text:
            label.configure(text=text)
            label.grid()
        else:
            label.configure(text="")
            label.grid_remove()

    def _clear_field_notes(self) -> None:
        if not self._built:
            return
        for label in (self.login_error, self.password_error, self.file_error):
            self._note(label, "")

    def _fit_detail(self) -> None:
        self.detail_body.configure(wraplength=max(180, self.detail_body.winfo_width()))

    def _fit_form(self) -> None:
        width = self.detail.winfo_width()
        if width <= 1:
            return
        target = min(_FORM_WIDTH, max(240, width - SPACE * 2))
        self.login_entry.configure(width=target)
        self.password_entry.configure(width=target)
        self._fit_file()

    def _fit_file(self) -> None:
        if not self._built:
            return
        width = self.file_label.winfo_width()
        shown = self.file_name if width <= 1 else fit_text(self.file_name, width, font(CAPTION))
        self.file_label.configure(text=shown)


class _ComputerCard(ctk.CTkFrame):
    def __init__(self, parent, on_open) -> None:
        super().__init__(parent, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER)
        self.on_open = on_open
        self.agent_id = ""
        self.grid_columnconfigure(0, weight=1)
        self.title = ctk.CTkLabel(self, text="", text_color=TEXT, font=font(SECTION, weight="bold"), anchor="w")
        self.title.grid(row=0, column=0, sticky="ew", padx=(SPACE * 2, SPACE), pady=(SPACE, 0))
        self.button = quiet_button(self, "Открыть", self._open, width=96)
        self.button.grid(row=0, column=1, sticky="e", padx=(0, SPACE * 2), pady=(SPACE, 0))
        self.link = ctk.CTkLabel(self, text="", font=font(BODY), anchor="w")
        self.link.grid(row=1, column=0, columnspan=2, sticky="w", padx=SPACE * 2, pady=(2, 0))
        self.meta = ctk.CTkLabel(self, text="", text_color=TEXT_MUTED, font=font(CAPTION), anchor="w", justify="left")
        self.meta.grid(row=2, column=0, columnspan=2, sticky="ew", padx=SPACE * 2, pady=(0, SPACE))
        bind_frame_configure(self.meta, lambda _event: schedule_layout(self.meta, self._fit))

    def set(self, card: ComputerCard) -> None:
        self.agent_id = card.agent_id
        self.title.configure(text=card.title)
        self.link.configure(text=card.link, text_color=tone_color(card.link_tone))
        parts = [f"Agent {card.agent_id}"]
        if card.computer_name:
            parts.append(card.computer_name)
        if card.registration:
            parts.append(card.registration)
        if card.account_assigned:
            parts.append(card.account_assigned)
        if card.heartbeat:
            parts.append(card.heartbeat)
        if card.diag:
            parts.append(card.diag)
        parts.append(card.accounts)
        if card.steam:
            parts.append(card.steam)
        if card.cs2:
            parts.append(card.cs2)
        if card.stale and card.account_count is not None:
            parts.append("Данные не обновлены")
        self.meta.configure(text=" · ".join(parts))

    def _open(self) -> None:
        if self.agent_id:
            self.on_open(self.agent_id)

    def _fit(self) -> None:
        self.meta.configure(wraplength=max(160, self.meta.winfo_width()))

    def shutdown(self) -> None:
        cancel_layout(self.meta)


class _AccountLine(ctk.CTkFrame):
    def __init__(self, parent, on_launch, on_lobby=None, on_invite=None) -> None:
        super().__init__(
            parent, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER,
            height=BUTTON_HEIGHT * (3 if on_invite is not None else 2) + SPACE * 4,
        )
        self.grid_columnconfigure(0, weight=1)
        self.on_launch = on_launch
        self.on_lobby = on_lobby
        self.on_invite = on_invite
        self.full_login = ""
        self._status = ""
        self._tone = "muted"
        self.login = ctk.CTkLabel(self, text="", text_color=TEXT, font=font(BODY, weight="bold"), anchor="w")
        self.login.grid(row=0, column=0, sticky="ew", padx=(SPACE * 2, SPACE), pady=(SPACE, SPACE // 2))
        self.status = ctk.CTkLabel(self, text="", font=font(CAPTION), anchor="e")
        self.status.grid(row=0, column=1, sticky="e", padx=(0, SPACE), pady=(SPACE, SPACE // 2))
        self.button = quiet_button(self, "Запустить", self._click, width=118)
        self.button.grid(row=0, column=2, sticky="e", padx=(0, SPACE * 2), pady=(SPACE, SPACE // 2))
        self.lobby = ctk.CTkLabel(self, text="", font=font(CAPTION), anchor="w")
        self.lobby.grid(row=1, column=0, columnspan=2, sticky="ew", padx=(SPACE * 2, SPACE), pady=(0, SPACE))
        self.lobby_button = quiet_button(self, "Подготовить лобби", self._lobby_click, width=168)
        self.lobby_button.grid(row=1, column=2, sticky="e", padx=(0, SPACE * 2), pady=(0, SPACE))
        self.invite = None
        self.invite_button = None
        if on_invite is not None:
            self.invite = ctk.CTkLabel(self, text="", font=font(CAPTION), anchor="w")
            self.invite.grid(row=2, column=0, columnspan=2, sticky="ew", padx=(SPACE * 2, SPACE), pady=(0, SPACE))
            self.invite_button = quiet_button(self, "Пригласить", self._invite_click, width=168)
            self.invite_button.grid(row=2, column=2, sticky="e", padx=(0, SPACE * 2), pady=(0, SPACE))
        bind_frame_configure(self.login, lambda _event: schedule_layout(self.login, self._fit))

    def set(self, login: str, status: str, tone: str, enabled: bool = True,
            lobby: str = "", lobby_tone: str = "muted", lobby_enabled: bool = True,
            invite: str = "", invite_tone: str = "muted", invite_enabled: bool = True) -> None:
        self.full_login = login
        self._status = status
        self._tone = tone
        self.login.configure(text=login)
        self.status.configure(text=status, text_color=tone_color(tone))
        self.lobby.configure(text=lobby, text_color=tone_color(lobby_tone))
        if enabled:
            self.button.configure(state="normal", text_color=TEXT)
        else:
            self.button.configure(state="disabled", text_color_disabled=DISABLED)
        if lobby_enabled and self.on_lobby is not None:
            self.lobby_button.configure(state="normal", text_color=TEXT)
        else:
            self.lobby_button.configure(state="disabled", text_color_disabled=DISABLED)
        if self.invite is not None:
            self.invite.configure(text=invite, text_color=tone_color(invite_tone))
        if self.invite_button is not None:
            if invite_enabled and self.on_invite is not None:
                self.invite_button.configure(state="normal", text_color=TEXT)
            else:
                self.invite_button.configure(state="disabled", text_color_disabled=DISABLED)
        schedule_layout(self.login, self._fit)

    def _click(self) -> None:
        if self.full_login and self.button.cget("state") == "normal":
            self.on_launch(self.full_login)

    def _lobby_click(self) -> None:
        if self.full_login and self.lobby_button.cget("state") == "normal" and self.on_lobby is not None:
            self.on_lobby(self.full_login)

    def _invite_click(self) -> None:
        if self.full_login and self.invite_button is not None and self.invite_button.cget("state") == "normal":
            self.on_invite(self.full_login)

    def _fit(self) -> None:
        width = self.login.winfo_width()
        self.login.configure(text=self.full_login if width <= 1 else fit_text(self.full_login, width, font(BODY, weight="bold")))

    def shutdown(self) -> None:
        cancel_layout(self.login)
