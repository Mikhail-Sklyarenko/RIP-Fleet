"""Small widgets used by the overview and later sections."""
from __future__ import annotations

import tkinter

import customtkinter as ctk

from panel.rip.layout import chip_columns, notice_stacks
from panel.rip.theme import (
    ACCENT, ACCENT_HOVER, BACKGROUND, BODY, BORDER, BUTTON_HEIGHT, CAPTION, DISABLED, METRIC,
    RADIUS, SECTION, SPACE, SURFACE, SURFACE_RAISED, TEXT, TEXT_MUTED, TITLE, WARNING, font, tone_color,
)


def bind_frame_configure(widget, handler) -> None:
    """Listen to the frame itself. CTkFrame.bind attaches to the inner canvas and stacks."""
    tkinter.Frame.bind(widget, "<Configure>", handler, add="+")


def schedule_layout(widget, callback) -> None:
    """Run layout on the next timer tick, never inside CTkScrollbar._draw's update_idletasks."""
    if getattr(widget, "_layout_after", None) is not None:
        return

    def run() -> None:
        widget._layout_after = None
        try:
            if not widget.winfo_exists():
                return
            callback()
        except tkinter.TclError:
            return

    try:
        widget._layout_after = widget.after(0, run)
    except tkinter.TclError:
        widget._layout_after = None


def cancel_layout(widget) -> None:
    token = getattr(widget, "_layout_after", None)
    widget._layout_after = None
    if token is None:
        return
    try:
        widget.after_cancel(token)
    except tkinter.TclError:
        return


def _short(value: str) -> str:
    text = value.split(": ", 1)[-1].strip()
    if not text:
        return "—"
    return text[:1].upper() + text[1:]


class SidebarButton(ctk.CTkButton):
    def __init__(self, master, text: str, command, *, active: bool = False) -> None:
        super().__init__(
            master, text=text, command=command, anchor="w", height=BUTTON_HEIGHT,
            corner_radius=RADIUS, fg_color="transparent", hover_color=SURFACE_RAISED,
            text_color=TEXT, font=font(BODY),
        )
        self.set_active(active)

    def set_active(self, active: bool) -> None:
        self.configure(
            fg_color=SURFACE_RAISED if active else "transparent",
            text_color=TEXT if active else TEXT_MUTED,
            font=font(BODY, weight="bold" if active else "normal"),
        )


class PageHeader(ctk.CTkFrame):
    def __init__(self, master, title: str, summary: str) -> None:
        super().__init__(master, fg_color="transparent")
        self.grid_columnconfigure(0, weight=1)
        self.title = ctk.CTkLabel(self, text=title, text_color=TEXT, font=font(TITLE, weight="bold"), anchor="w")
        self.title.grid(row=0, column=0, sticky="ew")
        self.summary = ctk.CTkLabel(
            self, text=summary, text_color=TEXT_MUTED, font=font(BODY), justify="left", anchor="w",
        )
        self.summary.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        self._fit_width = 0
        self._layout_after = None
        bind_frame_configure(self, self._on_configure)

    def set(self, title: str, summary: str) -> None:
        self.title.configure(text=title)
        self.summary.configure(text=summary)
        self._fit_width = 0
        schedule_layout(self, self._fit)

    def _on_configure(self, _event=None) -> None:
        schedule_layout(self, self._fit)

    def _fit(self) -> None:
        width = self.winfo_width()
        if width <= 1 or abs(width - self._fit_width) < 2:
            return
        self._fit_width = width
        wrap = max(220, width - 4)
        self.title.configure(wraplength=wrap)
        self.summary.configure(wraplength=wrap)


class MetricCard(ctk.CTkFrame):
    def __init__(self, master) -> None:
        super().__init__(master, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER)
        self.grid_columnconfigure(0, weight=1)
        self.value = ctk.CTkLabel(self, text="—", text_color=TEXT, font=font(METRIC, weight="bold"), anchor="w")
        self.value.grid(row=0, column=0, sticky="w", padx=SPACE * 2, pady=(SPACE, 0))
        self.caption = ctk.CTkLabel(
            self, text="", text_color=TEXT_MUTED, font=font(CAPTION), justify="left", anchor="w",
        )
        self.caption.grid(row=1, column=0, sticky="ew", padx=SPACE * 2, pady=(0, SPACE))
        self._fit_width = 0
        self._layout_after = None
        bind_frame_configure(self, self._on_configure)

    def set(self, value: str, caption: str) -> None:
        self.value.configure(text=value)
        self.caption.configure(text=caption)
        self._fit_width = 0
        schedule_layout(self, self._fit)

    def _on_configure(self, _event=None) -> None:
        schedule_layout(self, self._fit)

    def _fit(self) -> None:
        width = self.winfo_width()
        if width <= 1 or abs(width - self._fit_width) < 2:
            return
        self._fit_width = width
        self.caption.configure(wraplength=max(96, width - SPACE * 4))


class Notice(ctk.CTkFrame):
    def __init__(self, master) -> None:
        super().__init__(master, fg_color=SURFACE_RAISED, corner_radius=RADIUS, border_width=1, border_color=BORDER)
        self.grid_columnconfigure(0, weight=1)
        self.title = ctk.CTkLabel(
            self, text="", text_color=TEXT, font=font(SECTION, weight="bold"), justify="left", anchor="w",
        )
        self.title.grid(row=0, column=0, sticky="ew", padx=SPACE * 2, pady=(SPACE + 4, 0))
        self.body = ctk.CTkLabel(
            self, text="", text_color=TEXT_MUTED, font=font(BODY), justify="left", anchor="w",
        )
        self.body.grid(row=1, column=0, sticky="ew", padx=SPACE * 2, pady=(2, SPACE + 4))
        self.action = ctk.CTkButton(
            self, text="", height=BUTTON_HEIGHT, corner_radius=RADIUS,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=BACKGROUND, font=font(BODY, weight="bold"),
        )
        self._action = ""
        self._command = None
        self._fit_width = 0
        self._stacked = None
        self._layout_after = None
        bind_frame_configure(self, self._on_configure)

    def set(self, title: str, body: str = "", action: str = "", command=None) -> None:
        self.title.configure(text=title)
        self.body.configure(text=body)
        self._action = action
        self._command = command
        if action and command:
            self.action.configure(text=action, command=command)
        else:
            self.action.grid_remove()
        self._fit_width = 0
        self._stacked = None
        schedule_layout(self, self._fit)

    def _on_configure(self, _event=None) -> None:
        schedule_layout(self, self._fit)

    def _fit(self, width: int | None = None) -> None:
        if width is None:
            width = self.winfo_width()
            if width <= 1 or abs(width - self._fit_width) < 2:
                return
        elif width <= 1:
            return
        self._fit_width = width
        reserved = 0
        try:
            scale = max(1.0, float(ctk.ScalingTracker.get_widget_scaling(self)))
        except Exception:
            scale = 1.0
        if self._action and self._command:
            self.action.configure(text=self._action, command=self._command)
            reserved = max(200, self.action.winfo_reqwidth() + SPACE * 3)
        visual_reserve = int(reserved * scale)
        stacks = bool(reserved and (notice_stacks(width) or scale >= 1.2 or width - visual_reserve < 480))
        gutter = int(48 * scale)
        wrap = max(200, width - SPACE * 4 - gutter - (visual_reserve if reserved and not stacks else 0))
        self.title.configure(wraplength=wrap)
        self.body.configure(wraplength=wrap)
        if not (self._action and self._command):
            self.action.grid_remove()
            return
        self.action.configure(text=self._action, command=self._command)
        if stacks:
            self.action.grid(
                row=2, column=0, columnspan=2, sticky="w", padx=SPACE * 2, pady=(0, SPACE + 4),
            )
        else:
            self.action.grid(row=0, column=1, rowspan=2, sticky="e", padx=(SPACE, SPACE * 2), pady=SPACE + 4)


class ComputerCard(ctk.CTkFrame):
    def __init__(self, master) -> None:
        super().__init__(master, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER)
        self.grid_columnconfigure(0, weight=1)
        self._open = False
        self._chip_mode = 0
        self._fit_width = 0

        self.header = ctk.CTkFrame(self, fg_color="transparent")
        self.header.grid(row=0, column=0, sticky="ew", padx=SPACE * 2, pady=(SPACE + 4, 0))
        self.header.grid_columnconfigure(1, weight=1)
        self.title = ctk.CTkLabel(self.header, text="—", text_color=TEXT, font=font(SECTION, weight="bold"), anchor="w")
        self.title.grid(row=0, column=0, sticky="w")
        self.role = ctk.CTkLabel(self.header, text="", text_color=TEXT_MUTED, font=font(CAPTION), anchor="w")
        self.role.grid(row=0, column=1, sticky="w", padx=(SPACE, SPACE))
        self.badge = ctk.CTkLabel(self.header, text="Ожидание", text_color=TEXT_MUTED, font=font(BODY, weight="bold"), anchor="e")
        self.badge.grid(row=0, column=2, sticky="e")

        self.chips = ctk.CTkFrame(self, fg_color="transparent")
        self.chips.grid(row=1, column=0, sticky="ew", padx=SPACE * 2, pady=(SPACE // 2, SPACE // 2))
        self._chip_labels = []
        self._chip_values = []
        for name in ("Агент", "Steam", "CS2"):
            label = ctk.CTkLabel(self.chips, text=name, text_color=TEXT_MUTED, font=font(CAPTION), anchor="w")
            value = ctk.CTkLabel(self.chips, text="—", text_color=TEXT, font=font(BODY), anchor="w")
            self._chip_labels.append(label)
            self._chip_values.append(value)
        self._layout_chips(1)

        self.account = ctk.CTkLabel(self, text="—", text_color=TEXT, font=font(BODY), anchor="w", justify="left")
        self.account.grid(row=2, column=0, sticky="ew", padx=SPACE * 2, pady=(SPACE // 2, 0))
        self.check = ctk.CTkLabel(self, text="", text_color=TEXT_MUTED, font=font(BODY), anchor="w", justify="left")
        self.check.grid(row=3, column=0, sticky="ew", padx=SPACE * 2, pady=(2, 0))
        self.problem = ctk.CTkLabel(self, text="", text_color=TEXT, font=font(BODY, weight="bold"), anchor="w", justify="left")
        self.problem.grid(row=4, column=0, sticky="ew", padx=SPACE * 2, pady=(2, 0))
        self.problem.grid_remove()

        self.toggle = ctk.CTkButton(
            self, text="Подробности", command=self._toggle, anchor="w", height=26,
            fg_color="transparent", hover_color=SURFACE_RAISED, text_color=TEXT_MUTED, font=font(CAPTION),
        )
        self.toggle.grid(row=5, column=0, sticky="w", padx=SPACE // 2, pady=(0, 2))
        self.details = ctk.CTkLabel(
            self, text="", text_color=TEXT_MUTED, font=font(CAPTION), anchor="w", justify="left",
        )
        self.details.grid(row=6, column=0, sticky="ew", padx=SPACE * 2, pady=(0, SPACE))
        self.details.grid_remove()
        self._layout_after = None
        bind_frame_configure(self, self._on_configure)

    def set(self, card) -> None:
        self.title.configure(text=card.title)
        self.role.configure(text=card.role)
        self.badge.configure(text="●  " + card.connection, text_color=tone_color(card.connection_tone))
        shorts = (card.agent, _short(card.steam), _short(card.cs2))
        tones = (card.agent_tone, card.steam_tone, card.cs2_tone)
        for value, text, tone in zip(self._chip_values, shorts, tones):
            color = tone_color(tone) if tone in {"ok", "warn", "danger"} else TEXT
            value.configure(text=text, text_color=color)
        self.account.configure(text=card.account, text_color=WARNING if card.account_tone == "warn" else TEXT)
        weight = "bold" if card.check_tone in {"warn", "danger"} else "normal"
        self.check.configure(text=card.check, text_color=tone_color(card.check_tone), font=font(BODY, weight=weight))
        if card.problem:
            self.problem.configure(text=card.problem, text_color=tone_color(card.problem_tone))
            self.problem.grid()
        else:
            self.problem.grid_remove()
        self.details.configure(text=card.details)
        self._fit_width = 0
        schedule_layout(self, self._fit)

    def _on_configure(self, _event=None) -> None:
        schedule_layout(self, self._fit)

    def _toggle(self) -> None:
        self._open = not self._open
        if self._open:
            self.details.grid()
            self.toggle.configure(text="Скрыть подробности")
        else:
            self.details.grid_remove()
            self.toggle.configure(text="Подробности")

    def _fit(self) -> None:
        width = self.winfo_width()
        if width <= 1 or abs(width - self._fit_width) < 2:
            return
        self._fit_width = width
        wrap = max(180, width - SPACE * 4)
        self.role.configure(wraplength=180 if self._header_fits(width) else wrap)
        for widget in (self.account, self.check, self.problem, self.details):
            widget.configure(wraplength=wrap)
        self._place_header(width)
        self._place_chips(width)

    def _header_fits(self, width: int) -> bool:
        needed = (
            self.title.winfo_reqwidth() + self.role.winfo_reqwidth() + self.badge.winfo_reqwidth() + SPACE * 6
        )
        return needed * self._ui_scale() <= width

    def _ui_scale(self) -> float:
        try:
            return max(1.0, float(ctk.ScalingTracker.get_widget_scaling(self)))
        except Exception:
            return 1.0

    def _chips_fit(self, width: int) -> bool:
        needed = SPACE
        for label, value in zip(self._chip_labels, self._chip_values):
            needed += label.winfo_reqwidth() + value.winfo_reqwidth() + SPACE * 2 + 8
        return needed * self._ui_scale() <= width

    def _place_header(self, width: int) -> None:
        if not self._header_fits(width):
            self.title.grid(row=0, column=0, columnspan=2, sticky="w")
            self.badge.grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 0))
            self.role.grid(row=2, column=0, columnspan=3, sticky="w", padx=0, pady=(2, 0))
            self.header.grid_columnconfigure(1, weight=1)
            return
        self.title.grid(row=0, column=0, columnspan=1, sticky="w", pady=0)
        self.role.grid(row=0, column=1, columnspan=1, sticky="w", padx=(SPACE, SPACE), pady=0)
        self.badge.grid(row=0, column=2, columnspan=1, sticky="e", pady=0)
        self.header.grid_columnconfigure(1, weight=1)

    def _place_chips(self, width: int) -> None:
        columns = 3 if chip_columns(width) == 3 and self._chips_fit(width) else 1
        self._layout_chips(columns)

    def _layout_chips(self, columns: int) -> None:
        if columns == self._chip_mode and self._chip_labels[0].winfo_manager():
            return
        self._chip_mode = columns
        for index in range(6):
            self.chips.grid_columnconfigure(index, weight=0)
        for index, (label, value) in enumerate(zip(self._chip_labels, self._chip_values)):
            label.grid_forget()
            value.grid_forget()
            if columns == 3:
                label.grid(row=0, column=index * 2, sticky="w")
                value.grid(row=0, column=index * 2 + 1, sticky="w", padx=(4, SPACE * 2))
            else:
                label.grid(row=index, column=0, sticky="w", pady=1)
                value.grid(row=index, column=1, sticky="w", padx=(SPACE, 0), pady=1)
        if columns == 3:
            self.chips.grid_columnconfigure(5, weight=1)
        else:
            self.chips.grid_columnconfigure(1, weight=1)


class SectionCard(ctk.CTkFrame):
    def __init__(self, master, title: str) -> None:
        super().__init__(master, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER)
        self.grid_columnconfigure(0, weight=1)
        self.title = ctk.CTkLabel(self, text=title, text_color=TEXT, font=font(SECTION, weight="bold"), anchor="w")
        self.title.grid(row=0, column=0, sticky="w", padx=SPACE * 2, pady=(SPACE * 2, SPACE))
        self.body = ctk.CTkLabel(
            self, text="", text_color=TEXT, font=font(BODY), justify="left", anchor="nw",
        )
        self.body.grid(row=1, column=0, sticky="ew", padx=SPACE * 2, pady=(0, SPACE))
        self._open = False
        self._detail_text = ""
        self.toggle = ctk.CTkButton(
            self, text="Подробности", command=self._toggle, anchor="w", height=26,
            fg_color="transparent", hover_color=SURFACE_RAISED, text_color=TEXT_MUTED, font=font(CAPTION),
        )
        self.toggle.grid(row=2, column=0, sticky="w", padx=SPACE // 2, pady=(0, 2))
        self.toggle.grid_remove()
        self.detail = ctk.CTkLabel(
            self, text="", text_color=TEXT_MUTED, font=font(CAPTION), justify="left", anchor="w",
        )
        self.detail.grid(row=3, column=0, sticky="ew", padx=SPACE * 2, pady=(0, SPACE))
        self.detail.grid_remove()
        self._fit_width = 0
        self._layout_after = None
        bind_frame_configure(self, self._on_configure)

    def _on_configure(self, _event=None) -> None:
        schedule_layout(self, self._fit)

    def _fit(self) -> None:
        width = self.winfo_width()
        if width <= 1 or abs(width - self._fit_width) < 2:
            return
        self._fit_width = width
        wrap = max(220, width - SPACE * 4)
        self.title.configure(wraplength=wrap)
        self.body.configure(wraplength=wrap)
        self.detail.configure(wraplength=wrap)

    def _toggle(self) -> None:
        self._open = not self._open
        if self._open:
            self.detail.grid()
            self.toggle.configure(text="Скрыть подробности")
        else:
            self.detail.grid_remove()
            self.toggle.configure(text="Подробности")

    def set(self, text: str, detail: str = "") -> None:
        self.body.configure(text=text)
        self._detail_text = detail
        self.detail.configure(text=detail)
        if detail:
            self.toggle.grid()
            if self._open:
                self.detail.grid()
        else:
            self._open = False
            self.toggle.grid_remove()
            self.detail.grid_remove()
        self._fit_width = 0
        schedule_layout(self, self._fit)


class EmptyState(ctk.CTkFrame):
    def __init__(self, master, text: str) -> None:
        super().__init__(master, fg_color=SURFACE, corner_radius=RADIUS, border_width=1, border_color=BORDER)
        self.grid_columnconfigure(0, weight=1)
        self.label = ctk.CTkLabel(
            self, text=text, text_color=TEXT, font=font(BODY), justify="left", anchor="w",
        )
        self.label.grid(row=0, column=0, sticky="ew", padx=SPACE * 2, pady=SPACE * 2)
        self._fit_width = 0
        self._layout_after = None
        bind_frame_configure(self, self._on_configure)
        schedule_layout(self, self._fit)

    def _on_configure(self, _event=None) -> None:
        schedule_layout(self, self._fit)

    def _fit(self) -> None:
        width = self.winfo_width()
        if width <= 1 or abs(width - self._fit_width) < 2:
            return
        self._fit_width = width
        self.label.configure(wraplength=max(200, width - SPACE * 4))


def fit_text(text: str, width: int, face) -> str:
    """Shorten a label so it stays on one line. The caller keeps the full value."""
    if width < 12 or not text:
        return text
    measure = getattr(face, "measure", None)
    if measure is None:
        return text
    if measure(text) <= width:
        return text
    mark = "…"
    if measure(mark) > width:
        return ""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if measure(text[:mid] + mark) <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low] + mark if low else mark


def dark_entry(master, **kwargs):
    options = {
        "height": BUTTON_HEIGHT,
        "font": font(BODY),
        "fg_color": BACKGROUND,
        "border_color": BORDER,
        "text_color": TEXT,
        "placeholder_text_color": DISABLED,
        "corner_radius": RADIUS,
        "border_width": 1,
    }
    options.update(kwargs)
    return ctk.CTkEntry(master, **options)


def quiet_button(master, text: str, command, *, width: int = 96):
    return ctk.CTkButton(
        master, text=text, command=command, height=BUTTON_HEIGHT, width=width,
        fg_color=SURFACE_RAISED, hover_color=BORDER, text_color=TEXT,
        border_width=1, border_color=BORDER, corner_radius=RADIUS, font=font(BODY),
    )


def primary_button(master, text: str, command, *, width: int = 168):
    return ctk.CTkButton(
        master, text=text, command=command, height=BUTTON_HEIGHT, width=width,
        fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=BACKGROUND,
        corner_radius=RADIUS, font=font(BODY, weight="bold"),
    )


def relax_scrollbar(frame) -> None:
    """Hide the scrollbar while the whole page fits. Show it again when the page grows."""

    def sync() -> None:
        canvas = getattr(frame, "_parent_canvas", None)
        bar = getattr(frame, "_scrollbar", None)
        if canvas is None or bar is None:
            return
        try:
            if not canvas.winfo_exists():
                return
            box = canvas.bbox("all")
            height = canvas.winfo_height()
            mapped = bool(bar.winfo_ismapped())
        except tkinter.TclError:
            return
        if not box or height <= 1:
            return
        content = box[3] - box[1]
        if mapped and content <= height + 1:
            bar.grid_remove()
        elif not mapped and content > height + 1:
            bar.grid()

    bind_frame_configure(frame, lambda _event: schedule_layout(frame, sync))


def apply_window(root: ctk.CTk) -> None:
    root.configure(fg_color=BACKGROUND)
    root.title("R.I.P.-Panel")
    root.minsize(960, 560)
    if root.winfo_width() <= 1:
        root.geometry("1280x720")
