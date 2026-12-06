"""One window, one controller. The shell and the old panel take turns."""
from __future__ import annotations

import customtkinter as ctk

from panel.controller import PanelController
from panel.rip.shell import RipShell
from panel.rip.source import (
    collect_overview, post_account_import, post_account_launch, post_account_operation, post_lobby_invite,
    post_lobby_prepare, post_cycle, post_leader_search, submit_operator_command,
)
from panel.ui import PanelView


class PanelSession:
    def __init__(self, root: ctk.CTk, controller: PanelController) -> None:
        self.root = root
        self.controller = controller
        self.classic: PanelView | None = None
        self.shell: RipShell | None = None

    def show_rip(self) -> None:
        if self.shell is not None:
            self.shell.shutdown()
            self.shell = None
        self._discard_classic()
        self._clear()
        self._reset_shared_grid()
        self.shell = RipShell(
            self.root, lambda: collect_overview(self.controller), self.show_classic,
            submit=lambda agent, command: submit_operator_command(self.controller, agent, command),
            assign=lambda action, plan: post_account_operation(self.controller, action, plan),
            importer=lambda plan: post_account_import(self.controller, plan),
            launcher=lambda plan: post_account_launch(self.controller, plan),
            lobby=lambda plan: post_lobby_prepare(self.controller, plan),
            invite=lambda plan: post_lobby_invite(self.controller, plan),
            enrol=lambda agent_id: self.controller.issue_computer_code(agent_id),
            cycle=lambda action, operation_id, run_id: post_cycle(self.controller, action, operation_id, run_id),
            search=lambda action: post_leader_search(self.controller, action),
        )
        self.shell.build()

    def show_classic(self, focus: str = "") -> None:
        if self.shell is not None:
            self.shell.shutdown()
            self.shell = None
        self._clear()
        self._reset_shared_grid()
        self.classic = PanelView(self.root, self.controller, on_rip=self.show_rip)
        self.classic.build()
        if focus:
            self.classic.focus_tab(focus)
        self.root.title("Farm Panel")

    def close(self) -> None:
        if self.shell is not None:
            self.shell.shutdown()
            self.shell = None
        if self.classic is not None:
            self.classic.on_close()
        else:
            self.controller.stop_fleet()
            width, height = self.root.winfo_width(), self.root.winfo_height()
            self.controller.save_config_from_ui({"panel_geometry": f"{width}x{height}"})
        self.root.destroy()

    def _discard_classic(self) -> None:
        self.classic = None

    def _clear(self) -> None:
        for child in list(self.root.winfo_children()):
            child.destroy()

    def _reset_shared_grid(self) -> None:
        """Destroying a shell does not clear the grid weights it left on the window."""
        for index in range(8):
            self.root.grid_columnconfigure(index, weight=0, minsize=0)
            self.root.grid_rowconfigure(index, weight=0, minsize=0)
