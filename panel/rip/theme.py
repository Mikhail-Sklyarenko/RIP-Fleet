"""Shared visual tokens for the new R.I.P.-Panel shell."""
from __future__ import annotations

import customtkinter as ctk

BACKGROUND = "#121417"
SURFACE = "#1C2128"
SURFACE_RAISED = "#232A34"
BORDER = "#2A3140"
TEXT = "#E7ECF3"
TEXT_MUTED = "#AEB8C8"
ACCENT = "#7AA2F7"
ACCENT_HOVER = "#95B6FA"
SUCCESS = "#3DDC97"
WARNING = "#E6B450"
DANGER = "#F07178"
DISABLED = "#6B7484"

SPACE = 8
RADIUS = 8
SIDEBAR = 208
BUTTON_HEIGHT = 36

FONT_FAMILY = "Segoe UI"


def font(size: int, *, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)


TITLE = 22
SECTION = 16
BODY = 14
CAPTION = 13
METRIC = 26


def tone_color(tone: str) -> str:
    return {
        "ok": SUCCESS,
        "warn": WARNING,
        "danger": DANGER,
        "accent": ACCENT,
        "muted": TEXT_MUTED,
    }.get(tone, TEXT_MUTED)
