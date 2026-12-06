"""Запуск FSM-like UI (CustomTkinter)."""

from __future__ import annotations

import customtkinter as ctk

from modules import fake as fake_modules
from panel.controller import PanelController
from panel.rip.session import PanelSession


def run_panel(*, test_mode: bool = False, shell: str = "classic") -> None:
    if test_mode:
        fake_modules.enable()
    else:
        fake_modules.disable()

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")

    root = ctk.CTk()
    controller = PanelController(root, test_mode=test_mode)
    session = PanelSession(root, controller)
    if shell == "rip":
        session.show_rip()
    else:
        session.show_classic()
    controller.start()
    root.protocol("WM_DELETE_WINDOW", session.close)
    root.mainloop()
