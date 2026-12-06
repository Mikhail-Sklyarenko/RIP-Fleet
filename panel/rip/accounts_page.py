"""Every saved account and the computer that holds it."""
from __future__ import annotations

import customtkinter as ctk

from panel.rip.accounts import AccountListLine, account_list_lines
from panel.rip.directory import Directory, build_directory
from panel.rip.theme import BODY, BORDER, CAPTION, RADIUS, SPACE, SURFACE, TEXT, TEXT_MUTED, font, tone_color
from panel.rip.widgets import (
    bind_frame_configure, cancel_layout, dark_entry, fit_text, quiet_button, schedule_layout,
)


class AccountsPage:
    def __init__(self, on_open) -> None:
        self.on_open = on_open
        self.directory: Directory | None = None
        self._lines: tuple[AccountListLine, ...] = ()
        self._query = ""
        self._rows: dict[str, _AccountRow] = {}
        self._built = False

    def build(self, parent) -> None:
        self.host = ctk.CTkFrame(parent, fg_color="transparent")
        self.host.grid(row=0, column=0, sticky="ew")
        self.host.grid_columnconfigure(0, weight=1)
        self.notice = ctk.CTkLabel(
            self.host, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left",
        )
        self.search = dark_entry(self.host, placeholder_text="Поиск по логину или компьютеру")
        self.search.grid(row=1, column=0, sticky="ew", pady=(0, SPACE))
        self.search.bind("<KeyRelease>", lambda _event: self._search())
        self.list_frame = ctk.CTkFrame(self.host, fg_color="transparent")
        self.list_frame.grid(row=2, column=0, sticky="ew")
        self.list_frame.grid_columnconfigure(0, weight=1)
        self.empty = ctk.CTkLabel(
            self.list_frame, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left",
        )
        self._built = True
        bind_frame_configure(self.notice, lambda _event: schedule_layout(self.notice, self._fit_notice))
        bind_frame_configure(self.search, lambda _event: schedule_layout(self.search, self._fit_search))

    def update(self, source: dict, *, accounts=None, read_error: str = "") -> None:
        self.directory = build_directory(source or {})
        self._lines = account_list_lines(source or {}, accounts)
        text = self.directory.notice
        if read_error:
            text = (text + " " if text else "") + "Последнее чтение не удалось. " + read_error
        if text:
            self.notice.configure(text=text, text_color=tone_color("warn"))
            self.notice.grid(row=0, column=0, sticky="ew", pady=(0, SPACE))
        else:
            self.notice.grid_remove()
        self._sync(self._visible())

    def shutdown(self) -> None:
        if not self._built:
            return
        cancel_layout(self.notice)
        cancel_layout(self.search)
        for row in self._rows.values():
            row.shutdown()

    def row_widgets(self) -> dict[str, ctk.CTkFrame]:
        return {key: row for key, row in self._rows.items()}

    def _visible(self) -> tuple[AccountListLine, ...]:
        query = self._query.strip().lower()
        if not query:
            return self._lines
        return tuple(
            row for row in self._lines
            if query in row.login.lower() or query in row.computer.lower()
            or query in row.steam_id64 or query in row.friend_code.lower()
        )

    def _search(self) -> None:
        self._query = self.search.get()
        self._sync(self._visible())

    def _sync(self, rows: tuple[AccountListLine, ...]) -> None:
        wanted = {row.key: row for row in rows}
        for key in list(self._rows):
            if key not in wanted:
                widget = self._rows.pop(key)
                widget.shutdown()
                widget.destroy()
        if not rows:
            empty = "Ничего не найдено." if self._query.strip() else "Сохранённых аккаунтов нет."
            self.empty.configure(text=empty)
            self.empty.grid(row=0, column=0, sticky="w", pady=SPACE)
            return
        self.empty.grid_remove()
        for index, row in enumerate(rows):
            widget = self._rows.get(row.key)
            if widget is None:
                widget = _AccountRow(self.list_frame, self.on_open)
                self._rows[row.key] = widget
            widget.set(row)
            widget.grid(row=index, column=0, sticky="ew", pady=(0, SPACE // 2))

    def _fit_notice(self) -> None:
        self.notice.configure(wraplength=max(180, self.notice.winfo_width()))

    def _fit_search(self) -> None:
        width = self.host.winfo_width()
        if width > 1:
            self.search.configure(width=width)


class _AccountRow(ctk.CTkFrame):
    def __init__(self, parent, on_open) -> None:
        super().__init__(parent, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER)
        self.on_open = on_open
        self.agent_id = ""
        self.full_login = ""
        self.grid_columnconfigure(0, weight=1)
        self.login = ctk.CTkLabel(self, text="", text_color=TEXT, font=font(BODY, weight="bold"), anchor="w")
        self.login.grid(row=0, column=0, sticky="ew", padx=(SPACE * 2, SPACE), pady=(SPACE, 0))
        self.meta = ctk.CTkLabel(self, text="", text_color=TEXT_MUTED, font=font(CAPTION), anchor="w")
        self.meta.grid(row=1, column=0, sticky="ew", padx=(SPACE * 2, SPACE), pady=(0, 0))
        self.identity = ctk.CTkLabel(
            self, text="", text_color=TEXT_MUTED, font=font(CAPTION), anchor="w", justify="left",
        )
        self.identity.grid(row=2, column=0, sticky="ew", padx=(SPACE * 2, SPACE), pady=(0, SPACE))
        self._code = ""
        self.button = quiet_button(self, "Открыть", self._open, width=96)
        self.button.grid(row=0, column=1, sticky="e", padx=(0, SPACE * 2), pady=(SPACE, 0))
        self.copy = quiet_button(self, "Копировать", self._copy, width=110)
        bind_frame_configure(self.login, lambda _event: schedule_layout(self.login, self._fit))

    def set(self, row: AccountListLine) -> None:
        self.agent_id = row.agent_id
        self.full_login = row.login
        self._code = row.friend_code
        self.login.configure(text=row.login)
        self.meta.configure(text=f"{row.computer} · {row.status}", text_color=tone_color(row.status_tone))
        self.identity.configure(text=row.identity_text())
        self.copy.configure(text="Копировать")
        if row.copyable:
            self.copy.grid(row=2, column=1, sticky="e", padx=(0, SPACE * 2), pady=(0, SPACE))
        else:
            self.copy.grid_remove()
        schedule_layout(self.login, self._fit)

    def _open(self) -> None:
        if self.agent_id:
            self.on_open(self.agent_id)

    def _copy(self) -> None:
        if not self._code:
            return
        self.clipboard_clear()
        self.clipboard_append(self._code)
        self.update()
        self.copy.configure(text="Скопировано")

    def _fit(self) -> None:
        width = self.login.winfo_width()
        shown = self.full_login if width <= 1 else fit_text(self.full_login, width, font(BODY, weight="bold"))
        self.login.configure(text=shown)
        self.meta.configure(wraplength=max(160, width))
        self.identity.configure(wraplength=max(160, width))

    def shutdown(self) -> None:
        cancel_layout(self.login)
