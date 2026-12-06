"""FSM-like layout: left logs/TG, center main+accounts, right controls/config."""

from __future__ import annotations

import sys
from collections.abc import Callable

import customtkinter as ctk

from config.schema import BotMode, GameMode
from panel.controller import PanelController
from panel.icon import apply_window_icon
from panel.nav_radar_editor import NavRadarEditor
from panel.path_picker import path_picker_available, truncate_path


class PanelView:
    def __init__(self, root: ctk.CTk, controller: PanelController, on_rip: Callable[[], None] | None = None) -> None:
        self.root = root
        self.ctrl = controller
        self.on_rip = on_rip
        self.ctrl.on_accounts_changed = self.refresh_account_list
        self.ctrl.on_counters_changed = self.refresh_counters
        self.ctrl.on_config_paths_changed = self._refresh_path_labels
        self._steam_path_label: ctk.CTkLabel | None = None
        self._cs2_path_label: ctk.CTkLabel | None = None
        self._vars: dict[str, ctk.Variable] = {}
        self._counters_label: ctk.CTkLabel | None = None
        self._config2_frame: ctk.CTkFrame | None = None
        self._accounts_scroll: ctk.CTkScrollableFrame | None = None

    def build(self) -> None:
        self.ctrl.apply_appearance()
        geo = self.ctrl.config.panel_geometry
        if "x" in geo:
            self.root.geometry(geo)
        else:
            self.root.geometry(f"{geo}+80+80")
        self.root.title("Farm Panel")
        apply_window_icon(self.root)
        self.root.minsize(960, 560)

        self.root.grid_columnconfigure(0, weight=2, minsize=200)
        self.root.grid_columnconfigure(1, weight=5, minsize=420)
        self.root.grid_columnconfigure(2, weight=3, minsize=280)
        self.root.grid_rowconfigure(0, weight=1)

        self._build_left(0)
        self._build_center(1)
        self._build_right(2)

        drop_log = self._drop_log
        main_log = self._main_log
        self.ctrl.bind_log_widgets(main_log, drop_log)
        self.refresh_account_list()
        self.refresh_counters()
        self._show_config2(False)

    def _build_left(self, col: int) -> None:
        frame = ctk.CTkFrame(self.root)
        frame.grid(row=0, column=col, sticky="nsew", padx=(8, 4), pady=8)
        frame.grid_rowconfigure(1, weight=1)
        frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(frame, text="Drop log", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, sticky="w", padx=8, pady=(8, 4)
        )
        self._drop_log = ctk.CTkTextbox(frame, height=200, state="disabled")
        self._drop_log.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)

        ctk.CTkButton(
            frame,
            text="Telegram",
            command=self._toggle_config2,
        ).grid(row=2, column=0, sticky="ew", padx=8, pady=6)

        app_frame = ctk.CTkFrame(frame, fg_color="transparent")
        app_frame.grid(row=3, column=0, sticky="ew", padx=8, pady=8)
        ctk.CTkLabel(app_frame, text="Appearance", font=ctk.CTkFont(weight="bold")).pack(
            anchor="w"
        )
        self._vars["appearance_mode"] = ctk.StringVar(
            value=self.ctrl.config.appearance_mode
        )
        ctk.CTkOptionMenu(
            app_frame,
            values=["dark", "light", "system"],
            variable=self._vars["appearance_mode"],
        ).pack(fill="x", pady=4)
        self._vars["gui_scaling"] = ctk.StringVar(value=self.ctrl.config.gui_scaling)
        ctk.CTkOptionMenu(
            app_frame,
            values=["80%", "90%", "100%", "110%", "125%"],
            variable=self._vars["gui_scaling"],
        ).pack(fill="x", pady=4)
        ctk.CTkButton(
            app_frame,
            text="Apply appearance",
            command=self._save_appearance,
        ).pack(fill="x", pady=4)

    def _build_center(self, col: int) -> None:
        frame = ctk.CTkFrame(self.root)
        frame.grid(row=0, column=col, sticky="nsew", padx=4, pady=8)
        frame.grid_rowconfigure(1, weight=2)
        frame.grid_rowconfigure(3, weight=3)
        frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(frame, text="Main log", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, sticky="w", padx=8, pady=(8, 4)
        )
        self._main_log = ctk.CTkTextbox(frame, state="disabled")
        self._main_log.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)

        ctk.CTkLabel(
            frame, text="Nav fleet (24h)", font=ctk.CTkFont(weight="bold")
        ).grid(row=2, column=0, sticky="w", padx=8, pady=(8, 4))
        self._nav_metrics_log = ctk.CTkTextbox(frame, height=120, state="disabled")
        self._nav_metrics_log.grid(row=3, column=0, sticky="nsew", padx=8, pady=4)
        frame.grid_rowconfigure(3, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=4, column=0, sticky="ew", padx=8, pady=(8, 0))
        ctk.CTkLabel(
            header, text="Accounts", font=ctk.CTkFont(weight="bold")
        ).pack(side="left")
        ctk.CTkLabel(
            header,
            text="  ☐  #   login          LVL   XP   status",
            text_color="gray60",
            font=ctk.CTkFont(size=11),
        ).pack(side="left", padx=8)

        self._accounts_scroll = ctk.CTkScrollableFrame(frame, height=220)
        self._accounts_scroll.grid(row=3, column=0, sticky="nsew", padx=8, pady=4)
        self._accounts_scroll.grid_columnconfigure(5, weight=1)

    def _build_right(self, col: int) -> None:
        frame = ctk.CTkFrame(self.root)
        frame.grid(row=0, column=col, sticky="nsew", padx=(4, 8), pady=8)
        frame.grid_columnconfigure(0, weight=1)

        row = 0
        if self.on_rip is not None:
            row = self._section_return(frame, row)
        row = self._section_accounts_control(frame, row)
        row = self._section_utils(frame, row)
        row = self._section_config_tabs(frame, row)

    def _section_return(self, parent: ctk.CTkFrame, row: int) -> int:
        ctk.CTkButton(
            parent,
            text="Вернуться в R.I.P.-Panel",
            command=self.on_rip,
        ).grid(row=row, column=0, sticky="ew", padx=8, pady=(8, 2))
        return row + 1

    def _section_accounts_control(self, parent: ctk.CTkFrame, row: int) -> int:
        box = ctk.CTkFrame(parent)
        box.grid(row=row, column=0, sticky="ew", padx=4, pady=4)
        ctk.CTkLabel(
            box, text="Accounts Control", font=ctk.CTkFont(weight="bold")
        ).pack(anchor="w", padx=8, pady=(8, 4))
        self._counters_label = ctk.CTkLabel(
            box,
            text="Selected: 0 | Launched: 0 | Farmed: 0",
            font=ctk.CTkFont(size=12),
            text_color="gray70",
        )
        self._counters_label.pack(anchor="w", padx=8, pady=(4, 6))
        for text, cmd in (
            ("Start Farm", self._on_start_farm),
            ("Start Selected", self._on_start_selected),
            ("Stop Farm", self.ctrl.stop_farm),
            ("Launch Selected", self._on_launch_selected),
            ("Get LVL", self._on_get_lvl),
            ("Refresh accounts", self.ctrl.refresh_accounts),
        ):
            ctk.CTkButton(box, text=text, command=cmd).pack(fill="x", padx=8, pady=3)
        return row + 1

    def _section_utils(self, parent: ctk.CTkFrame, row: int) -> int:
        box = ctk.CTkFrame(parent)
        box.grid(row=row, column=0, sticky="ew", padx=4, pady=4)
        ctk.CTkLabel(box, text="Utils #1", font=ctk.CTkFont(weight="bold")).pack(
            anchor="w", padx=8, pady=(8, 4)
        )
        ctk.CTkButton(
            box,
            text="Import from logpass",
            command=self.ctrl.import_from_logpass,
        ).pack(fill="x", padx=8, pady=3)
        ctk.CTkButton(
            box,
            text="Open import folder",
            command=self.ctrl.open_import_folder,
        ).pack(fill="x", padx=8, pady=3)
        ctk.CTkButton(
            box,
            text="Test Telegram",
            command=self.ctrl.test_telegram,
        ).pack(fill="x", padx=8, pady=3)
        ctk.CTkButton(
            box,
            text="Move all CS windows",
            command=self.ctrl.move_all_cs_windows,
        ).pack(fill="x", padx=8, pady=3)
        ctk.CTkButton(
            box,
            text="Kill ALL CS & Steam",
            command=self.ctrl.kill_all_cs_steam,
        ).pack(fill="x", padx=8, pady=3)
        ctk.CTkButton(
            box,
            text="Clear logs",
            command=self.ctrl.clear_logs,
        ).pack(fill="x", padx=8, pady=3)
        return row + 1

    def focus_tab(self, name: str) -> None:
        tabs = getattr(self, "_config_tabs", None)
        if tabs is None or not name:
            return
        try:
            tabs.set(name)
        except Exception:
            return

    def _section_config_tabs(self, parent: ctk.CTkFrame, row: int) -> int:
        outer = ctk.CTkFrame(parent)
        outer.grid(row=row, column=0, sticky="nsew", padx=4, pady=4)
        parent.grid_rowconfigure(row, weight=1)
        tabs = ctk.CTkTabview(outer, height=380)
        self._config_tabs = tabs
        tabs.pack(fill="both", expand=True, padx=4, pady=4)
        tabs.add("Config #1")
        tabs.add("Config #2")
        tabs.add("Config #3")
        tabs.add("Nav Fleet")
        tabs.add("Wingman")
        tabs.add("Nav Packs")
        self._build_config1(tabs.tab("Config #1"))
        self._config2_frame = tabs.tab("Config #2")
        self._build_config2(self._config2_frame)
        self._build_config3(tabs.tab("Config #3"))
        self._build_nav_fleet(tabs.tab("Nav Fleet"))
        self._build_wingman_fleet(tabs.tab("Wingman"))
        self._build_nav_packs(tabs.tab("Nav Packs"))
        return row + 1

    def _build_config1(self, parent: ctk.CTkFrame) -> None:
        scroll = ctk.CTkScrollableFrame(parent)
        scroll.pack(fill="both", expand=True, padx=4, pady=4)
        self._build_executable_paths(scroll)
        cfg = self.ctrl.config
        self._add_entry(scroll, "trade_offer_link", cfg.trade_offer_link)
        self._add_entry(
            scroll,
            "cs2_sensitivity",
            str(getattr(cfg, "cs2_sensitivity", 2.1)),
        )
        ctk.CTkLabel(
            scroll,
            text="CS2 console: sensitivity → csgobot X360",
            text_color="gray55",
            font=ctk.CTkFont(size=11),
        ).pack(anchor="w", padx=8, pady=(0, 4))
        self._add_switch(scroll, "auto_collect_drop", cfg.auto_collect_drop)
        self._add_switch(
            scroll, "start_farm_when_launched", cfg.start_farm_when_launched
        )
        self._add_switch(scroll, "only_launch_steam", cfg.only_launch_steam)
        self._add_switch(scroll, "steam_auto_login", cfg.steam_auto_login)
        self._vars["steam_login_mode"] = ctk.StringVar(
            value=getattr(cfg, "steam_login_mode", "gui")
        )
        ctk.CTkLabel(scroll, text="steam_login_mode").pack(anchor="w", padx=8, pady=(6, 0))
        ctk.CTkOptionMenu(
            scroll,
            values=["gui", "api", "gui_then_api"],
            variable=self._vars["steam_login_mode"],
        ).pack(fill="x", padx=8, pady=2)
        self._add_switch(
            scroll, "steam_kill_before_login", cfg.steam_kill_before_login
        )
        ctk.CTkButton(
            scroll,
            text="Save Config #1",
            command=self._save_config1,
        ).pack(fill="x", padx=8, pady=8)

    def _build_executable_paths(self, parent: ctk.CTkFrame) -> None:
        picker_state = "normal" if path_picker_available() else "disabled"
        ctk.CTkButton(
            parent,
            text="Set Steam path",
            state=picker_state,
            command=self.ctrl.pick_steam_path,
        ).pack(fill="x", padx=8, pady=(8, 2))
        self._steam_path_label = ctk.CTkLabel(
            parent,
            text=truncate_path(self.ctrl.config.steam_path),
            anchor="w",
            text_color="gray70",
            wraplength=260,
        )
        self._steam_path_label.pack(fill="x", padx=8, pady=(0, 6))
        ctk.CTkButton(
            parent,
            text="Set CS2 path",
            state=picker_state,
            command=self.ctrl.pick_cs2_path,
        ).pack(fill="x", padx=8, pady=(4, 2))
        self._cs2_path_label = ctk.CTkLabel(
            parent,
            text=truncate_path(self.ctrl.config.cs2_path),
            anchor="w",
            text_color="gray70",
            wraplength=260,
        )
        self._cs2_path_label.pack(fill="x", padx=8, pady=(0, 8))
        if sys.platform != "win32":
            ctk.CTkLabel(
                parent,
                text="Path picker: Windows only (edit data/config.yaml)",
                text_color="gray55",
                font=ctk.CTkFont(size=11),
            ).pack(anchor="w", padx=8, pady=(0, 4))

    def _refresh_path_labels(self) -> None:
        cfg = self.ctrl.config
        if self._steam_path_label is not None:
            self._steam_path_label.configure(text=truncate_path(cfg.steam_path))
        if self._cs2_path_label is not None:
            self._cs2_path_label.configure(text=truncate_path(cfg.cs2_path))

    def _build_config2(self, parent: ctk.CTkFrame) -> None:
        cfg = self.ctrl.config
        self._add_entry(parent, "telegram_bot_token", cfg.telegram_bot_token, show="*")
        self._add_entry(parent, "telegram_chat_id", cfg.telegram_chat_id)
        self._add_switch(
            parent, "telegram_send_screenshot", cfg.telegram_send_screenshot
        )
        self._add_entry(
            parent,
            "autofarm_timer_minutes",
            str(cfg.autofarm_timer_minutes),
        )
        ctk.CTkButton(
            parent,
            text="Save Config #2",
            command=self._save_config2,
        ).pack(fill="x", padx=8, pady=8)

    def _build_config3(self, parent: ctk.CTkFrame) -> None:
        cfg = self.ctrl.config
        self._add_entry(
            parent,
            "cooldown_between_accounts_sec",
            str(cfg.cooldown_between_accounts_sec),
        )
        self._add_entry(parent, "max_dm_minutes", str(cfg.max_dm_minutes))
        self._add_entry(
            parent,
            "cs2_fps_limit_nvidia",
            str(cfg.cs2_fps_limit_nvidia),
        )
        self._add_entry(parent, "proxy_expected_ip", cfg.proxy_expected_ip)
        self._add_switch(
            parent, "steam_classic_login_ui", getattr(cfg, "steam_classic_login_ui", True)
        )
        self._add_entry(parent, "fsm_logpass_path", cfg.fsm_logpass_path)
        self._add_entry(parent, "fsm_mafiles_dir", cfg.fsm_mafiles_dir)
        self._vars["game_mode"] = ctk.StringVar(
            value="Deathmatch" if cfg.game_mode == GameMode.DEATHMATCH else "Напарники Inferno")
        ctk.CTkLabel(parent, text="Режим игры").pack(anchor="w", padx=8, pady=(4, 0))
        ctk.CTkOptionMenu(parent, values=["Deathmatch", "Напарники Inferno"],
                         variable=self._vars["game_mode"]).pack(fill="x", padx=8, pady=2)
        ctk.CTkButton(parent, text="Проверить HUD Напарников",
                      command=self._open_wingman_monitor).pack(fill="x", padx=8, pady=2)
        ctk.CTkButton(parent, text="Тест Напарников — текущий матч",
                      command=self.ctrl.start_wingman_test).pack(fill="x", padx=8, pady=2)
        ctk.CTkButton(parent, text="Остановить тест Напарников",
                      command=self.ctrl.stop_wingman_test).pack(fill="x", padx=8, pady=2)
        self._vars["bot_mode"] = ctk.StringVar(
            value=cfg.bot_mode.value if hasattr(cfg.bot_mode, "value") else str(cfg.bot_mode)
        )
        ctk.CTkLabel(parent, text="bot_mode").pack(anchor="w", padx=8, pady=(4, 0))
        ctk.CTkOptionMenu(
            parent,
            values=[BotMode.AUTO.value, BotMode.AI.value, BotMode.SIMPLE.value],
            variable=self._vars["bot_mode"],
        ).pack(fill="x", padx=8, pady=2)
        self._add_switch(
            parent,
            "csgobot_require_cuda",
            getattr(cfg, "csgobot_require_cuda", False),
        )
        # Keep saved compatibility values without exposing obsolete farm controls.
        self._vars["csgobot_nav_enabled"] = ctk.BooleanVar(value=True)
        self._vars["csgobot_nav_pack"] = ctk.StringVar(value="auto")
        ctk.CTkLabel(parent, text="DM: Dust2 / Mirage / Inferno / Vertigo / Cache\nНапарники (флот): только Inferno. Nuke скрыт до стабилизации Inferno.",
                     wraplength=320).pack(fill="x", padx=8, pady=6)
        self._add_entry(
            parent,
            "nav_fleet_push_url",
            getattr(cfg, "nav_fleet_push_url", ""),
        )
        self._add_entry(
            parent,
            "nav_fleet_collector_port",
            str(getattr(cfg, "nav_fleet_collector_port", 8765)),
        )
        self._add_entry(
            parent,
            "nav_fleet_collector_token",
            getattr(cfg, "nav_fleet_collector_token", ""),
            show="*",
        )
        ctk.CTkButton(
            parent,
            text="Save Config #3",
            command=self._save_config3,
        ).pack(fill="x", padx=8, pady=8)

    def _build_nav_fleet(self, parent: ctk.CTkFrame) -> None:
        ctk.CTkLabel(
            parent,
            text="Fleet nav metrics (data/logs/nav_metrics.jsonl)",
            font=ctk.CTkFont(weight="bold"),
        ).pack(anchor="w", padx=8, pady=(8, 4))
        self._nav_metrics_log = ctk.CTkTextbox(parent, height=240, state="disabled")
        self._nav_metrics_log.pack(fill="both", expand=True, padx=8, pady=4)
        collector_row = ctk.CTkFrame(parent, fg_color="transparent")
        collector_row.pack(fill="x", padx=8, pady=(0, 4))
        ctk.CTkButton(
            collector_row,
            text="Start collector (master)",
            command=self._start_nav_collector,
        ).pack(side="left", expand=True, fill="x", padx=(0, 4))
        ctk.CTkButton(
            collector_row,
            text="Stop collector",
            command=self.ctrl.stop_nav_fleet_collector,
        ).pack(side="left", expand=True, fill="x", padx=(4, 0))
        ctk.CTkButton(
            parent,
            text="Refresh now",
            command=self.ctrl.refresh_nav_metrics_dashboard,
        ).pack(fill="x", padx=8, pady=(0, 4))
        ctk.CTkButton(
            parent,
            text="Import fleet inbox",
            command=self.ctrl.import_fleet_inbox_metrics,
        ).pack(fill="x", padx=8, pady=(0, 8))
        self.ctrl.bind_nav_metrics_widget(self._nav_metrics_log)

    def _build_wingman_fleet(self, parent: ctk.CTkFrame) -> None:
        from core.wingman_fleet.roster import SLOT_LAYOUT
        parent = ctk.CTkScrollableFrame(parent)
        parent.pack(fill="both", expand=True, padx=2, pady=2)
        cfg = self.ctrl.config
        ctk.CTkLabel(
            parent,
            text="Флот Напарников / Inferno — координатор на одном из 4 ПК",
            font=ctk.CTkFont(weight="bold"),
        ).pack(anchor="w", padx=8, pady=(8, 4))
        self._fleet_status = ctk.CTkTextbox(parent, height=140, state="disabled")
        self._fleet_status.pack(fill="x", padx=8, pady=4)
        self.ctrl.bind_fleet_widget(self._fleet_status)
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=2)
        for text, cmd in (
            ("Координатор", self._fleet_start_coordinator),
            ("Агент", self._fleet_start_agent),
            ("Старт цикла", self.ctrl.start_fleet_run),
            ("Стоп", self.ctrl.stop_fleet_run),
        ):
            ctk.CTkButton(row, text=text, command=cmd, width=90).pack(side="left", padx=2)
        self._add_entry(parent, "wingman_fleet_url", getattr(cfg, "wingman_fleet_url", ""))
        self._add_entry(parent, "wingman_fleet_port", str(getattr(cfg, "wingman_fleet_port", 8790)))
        self._add_entry(parent, "wingman_fleet_token", getattr(cfg, "wingman_fleet_token", ""), show="*")
        self._add_entry(parent, "wingman_fleet_agent_id", getattr(cfg, "wingman_fleet_agent_id", ""))
        self._add_entry(parent, "wingman_fleet_expected_steamid64",
                        getattr(cfg, "wingman_fleet_expected_steamid64", ""))
        self._vars["wingman_fleet_role"] = ctk.StringVar(
            value=getattr(cfg.wingman_fleet_role, "value", str(cfg.wingman_fleet_role))
        )
        ctk.CTkOptionMenu(parent, values=["coordinator", "agent"],
                         variable=self._vars["wingman_fleet_role"]).pack(fill="x", padx=8, pady=2)
        self._add_switch(parent, "wingman_fleet_autostart", bool(getattr(cfg, "wingman_fleet_autostart", False)))
        self._vars["wingman_fleet_transport"] = ctk.StringVar(
            value=getattr(cfg.wingman_fleet_transport, "value", str(cfg.wingman_fleet_transport))
        )
        ctk.CTkLabel(parent, text="wingman_fleet_transport").pack(anchor="w", padx=8, pady=(6, 0))
        ctk.CTkOptionMenu(
            parent, values=["simulation", "localhost_development", "secure_lan"],
            variable=self._vars["wingman_fleet_transport"],
        ).pack(fill="x", padx=8, pady=2)
        self._add_entry(parent, "wingman_fleet_tls_ca", getattr(cfg, "wingman_fleet_tls_ca", ""))
        self._add_entry(parent, "wingman_fleet_tls_cert", getattr(cfg, "wingman_fleet_tls_cert", ""))
        self._add_entry(parent, "wingman_fleet_tls_key", getattr(cfg, "wingman_fleet_tls_key", ""))
        roster = self.ctrl._fleet().roster()
        self._fleet_slots: dict[int, dict[str, ctk.StringVar]] = {}
        for slot, pair_id, role in SLOT_LAYOUT:
            e = roster.slots.get(slot) or {}
            box = ctk.CTkFrame(parent)
            box.pack(fill="x", padx=8, pady=2)
            ctk.CTkLabel(box, text=f"{slot} {role.value} {pair_id}", width=120).pack(side="left")
            vars_ = {
                "agent_id": ctk.StringVar(value=e.get("agent_id", "")),
                "steam_id64": ctk.StringVar(value=e.get("steam_id64", "")),
                "display_name": ctk.StringVar(value=e.get("display_name", "")),
                "friend_code": ctk.StringVar(value=e.get("friend_code", "")),
                "party_code": ctk.StringVar(value=e.get("party_code", "")),
            }
            self._fleet_slots[slot] = vars_
            vars_["local_account_id"] = ctk.StringVar(value="")
            for key, width in (("agent_id", 70), ("steam_id64", 140), ("display_name", 80),
                               ("friend_code", 70), ("party_code", 90), ("local_account_id", 120)):
                ctk.CTkEntry(box, textvariable=vars_[key], width=width).pack(side="left", padx=2)
        self._vars["wingman_fleet_invite_method"] = ctk.StringVar(
            value=roster.invite_method if roster.invite_method in {"steam_friend", "cs2_party_code"} else "steam_friend"
        )
        ctk.CTkLabel(parent, text="способ приглашения").pack(anchor="w", padx=8, pady=(4, 0))
        ctk.CTkOptionMenu(
            parent, values=["steam_friend", "cs2_party_code"],
            variable=self._vars["wingman_fleet_invite_method"],
        ).pack(fill="x", padx=8, pady=2)
        ctk.CTkButton(parent, text="Сохранить слоты и конфиг", command=self._save_fleet).pack(
            fill="x", padx=8, pady=4
        )
        ctk.CTkLabel(
            parent,
            text="Назначения аккаунтов подтверждаются отдельно и не запускают игру",
        ).pack(anchor="w", padx=8, pady=(8, 2))
        self._account_choices: dict[int, dict[str, str]] = {}
        self._account_menus: dict[int, tuple[ctk.StringVar, ctk.CTkOptionMenu]] = {}
        for slot, pair_id, role in SLOT_LAYOUT:
            card = ctk.CTkFrame(parent)
            card.pack(fill="x", padx=8, pady=2)
            ctk.CTkLabel(card, text=f"PC-0{slot} {role.value} {pair_id}", width=150).pack(side="left", padx=4)
            choice = ctk.StringVar(value="выберите аккаунт")
            menu = ctk.CTkOptionMenu(
                card, values=["выберите аккаунт"], variable=choice, width=280,
                command=lambda _value, slot_id=slot: self._choose_fleet_account(slot_id),
            )
            menu.pack(side="left", padx=4)
            detail = ctk.CTkLabel(card, text="нет данных", anchor="w")
            detail.pack(side="left", padx=4)
            self._account_menus[slot] = (choice, menu, detail)
            ctk.CTkButton(
                card, text="Код", width=50,
                command=lambda slot_id=slot: self._fleet_enroll_slot(slot_id),
            ).pack(side="left", padx=2)
            ctk.CTkButton(
                card, text="Отозвать", width=80,
                command=lambda slot_id=slot: self._fleet_revoke_slot(slot_id),
            ).pack(side="left", padx=2)
        self.ctrl._fleet_card_hook = self._fill_account_menus
        assign = ctk.CTkFrame(parent, fg_color="transparent")
        assign.pack(fill="x", padx=8, pady=2)
        ctk.CTkButton(assign, text="Подготовить 4 назначения", width=180,
                      command=self._fleet_prepare).pack(side="left", padx=2)
        ctk.CTkButton(assign, text="Подтвердить состав", width=160,
                      command=self._fleet_commit).pack(side="left", padx=2)
        ctk.CTkButton(assign, text="Отменить подготовку", width=160,
                      command=self._fleet_release).pack(side="left", padx=2)
        ctk.CTkButton(assign, text="Обновить", width=100,
                      command=self.ctrl.refresh_fleet_dashboard).pack(side="left", padx=2)
        ctk.CTkButton(assign, text="Проверить SteamID64", width=150,
                      command=lambda: self._fleet_action("verify")).pack(side="left", padx=2)
        ctk.CTkButton(assign, text="Повторить согласование", width=170,
                      command=lambda: self._fleet_action("reconcile")).pack(side="left", padx=2)
        ctk.CTkButton(assign, text="Диагностика", width=110,
                      command=lambda: self._fleet_action("diagnostics")).pack(side="left", padx=2)
        claim = ctk.CTkFrame(parent, fg_color="transparent")
        claim.pack(fill="x", padx=8, pady=2)
        self._fleet_enroll_code = ctk.StringVar(value="")
        ctk.CTkEntry(claim, textvariable=self._fleet_enroll_code, width=220,
                     placeholder_text="код регистрации этого ПК").pack(side="left", padx=2)
        ctk.CTkButton(claim, text="Подтвердить регистрацию", width=180,
                      command=self._fleet_claim).pack(side="left", padx=2)
        bind = ctk.CTkFrame(parent, fg_color="transparent")
        bind.pack(fill="x", padx=8, pady=2)
        self._fleet_bind_account = ctk.StringVar(value="")
        self._fleet_bind_steam = ctk.StringVar(value="")
        self._fleet_bind_confirm = ctk.BooleanVar(value=False)
        ctk.CTkEntry(bind, textvariable=self._fleet_bind_account, width=160,
                     placeholder_text="логин или local_account_id").pack(side="left", padx=2)
        ctk.CTkEntry(bind, textvariable=self._fleet_bind_steam, width=180,
                     placeholder_text="SteamID64").pack(side="left", padx=2)
        ctk.CTkCheckBox(bind, text="подтвердить смену", variable=self._fleet_bind_confirm, width=140).pack(
            side="left", padx=2
        )
        ctk.CTkButton(bind, text="Привязать SteamID64", width=160,
                      command=self._fleet_bind_steam_id).pack(side="left", padx=2)
        ops = ctk.CTkFrame(parent, fg_color="transparent")
        ops.pack(fill="x", padx=8, pady=2)
        ctk.CTkButton(ops, text="Пара 1 повтор", width=110,
                      command=lambda: self.ctrl.fleet_pair_action("pair-1", "retry")).pack(side="left", padx=2)
        ctk.CTkButton(ops, text="Пара 2 повтор", width=110,
                      command=lambda: self.ctrl.fleet_pair_action("pair-2", "retry")).pack(side="left", padx=2)
        ctk.CTkButton(ops, text="Пересоздать лобби 1", width=140,
                      command=lambda: self.ctrl.fleet_pair_action("pair-1", "recreate")).pack(side="left", padx=2)
        ctk.CTkButton(ops, text="Пересоздать лобби 2", width=140,
                      command=lambda: self.ctrl.fleet_pair_action("pair-2", "recreate")).pack(side="left", padx=2)
        extra = ctk.CTkFrame(parent, fg_color="transparent")
        extra.pack(fill="x", padx=8, pady=2)
        for text, cmd in (
            ("Скриншот", "screenshot"),
            ("Рестарт CS2", "restart_cs2"),
            ("Рестарт Steam", "restart_steam"),
        ):
            ctk.CTkButton(extra, text=text, width=120,
                          command=lambda c=cmd: self._fleet_local_command(c)).pack(side="left", padx=2)

    def _fill_account_menus(self) -> None:
        desk = self.ctrl.fleet_desk()
        if desk is None:
            return
        for slot, (choice, menu, detail) in self._account_menus.items():
            agent_id = self._fleet_slots[slot]["agent_id"].get().strip()
            accounts = desk.accounts_for(agent_id) if agent_id else []
            labels = ["выберите аккаунт"]
            mapping: dict[str, str] = {}
            for account in accounts:
                label = (
                    f"{account['display_name'] or 'без имени'} | "
                    f"{account['steam_id64'] or 'без SteamID64'} | "
                    f"{account['binding_status']} | {account['local_account_id'][:8]}"
                )
                labels.append(label)
                mapping[label] = account["local_account_id"]
            menu.configure(values=labels or ["выберите аккаунт"])
            self._account_choices[slot] = mapping
            if choice.get() not in labels:
                choice.set("выберите аккаунт")
                self._fleet_slots[slot]["local_account_id"].set("")
                if desk is not None:
                    desk.selection.pop(slot, None)
            row = next((item for item in desk.rows() if item["slot_id"] == slot), None) if desk else None
            if row is None:
                detail.configure(text="нет данных")
            else:
                catalog_note = row.get("catalog_error") or "каталог актуален"
                detail.configure(text=(
                    f"{row['registration']} | {row.get('presence') or row['link']} | "
                    f"{row['verification_status'] or 'личность не проверена'} | "
                    f"{row['reservation_status'] or 'не назначен'} | {catalog_note}"
                )[:160])

    def _choose_fleet_account(self, slot: int) -> None:
        choice, _menu, _detail = self._account_menus[slot]
        local_id = self._account_choices.get(slot, {}).get(choice.get(), "")
        self._fleet_slots[slot]["local_account_id"].set(local_id)
        desk = self.ctrl.fleet_desk()
        agent_id = self._fleet_slots[slot]["agent_id"].get().strip()
        if desk is not None and local_id and agent_id:
            desk.choose(slot, agent_id, local_id)

    def _fleet_selection(self) -> list[dict]:
        desk = self.ctrl.fleet_desk()
        rows = []
        for slot, vars_ in self._fleet_slots.items():
            agent_id = vars_["agent_id"].get().strip()
            accounts = desk.accounts_for(agent_id) if desk is not None else []
            wanted = vars_["local_account_id"].get().strip()
            account = next((item for item in accounts if item["local_account_id"] == wanted), None)
            rows.append({
                "slot_id": slot,
                "agent_id": agent_id,
                "local_account_id": account["local_account_id"] if account else "",
                "steam_id64": account["steam_id64"] if account else "",
                "expected_catalog_revision": int(account["catalog_revision"]) if account else 0,
            })
        return rows

    def _fleet_guard(self) -> bool:
        if getattr(self, "_fleet_busy", False):
            return False
        self._fleet_busy = True
        return True

    def _fleet_action(self, action: str, agent_id: str = "") -> None:
        if not self._fleet_guard():
            return
        try:
            self.ctrl.fleet_account_action(action, agent_id=agent_id)
        finally:
            self._fleet_busy = False

    def _fleet_enroll_slot(self, slot: int) -> None:
        agent_id = self._fleet_slots[slot]["agent_id"].get().strip()
        if not agent_id:
            self.ctrl.append_log("fleet: у слота нет agent id")
            return
        self._fleet_action("enroll", agent_id)

    def _fleet_revoke_slot(self, slot: int) -> None:
        agent_id = self._fleet_slots[slot]["agent_id"].get().strip()
        if not agent_id:
            self.ctrl.append_log("fleet: у слота нет agent id")
            return
        self._fleet_action("revoke", agent_id)

    def _fleet_claim(self) -> None:
        if not self._fleet_guard():
            return
        code = self._fleet_enroll_code.get().strip()
        self._fleet_enroll_code.set("")

        def work() -> None:
            try:
                agent_id = self.ctrl._fleet().claim_agent(code)
                text = f"агент {agent_id} зарегистрирован, токен сохранён локально"
            except Exception as exc:
                text = f"регистрация отклонена: {exc}"
            self.root.after(0, lambda: self._fleet_claim_done(text))

        import threading
        threading.Thread(target=work, daemon=True).start()

    def _fleet_claim_done(self, text: str) -> None:
        self._fleet_busy = False
        self.ctrl.append_log(text)
        self.ctrl.refresh_fleet_dashboard()

    def _fleet_prepare(self) -> None:
        if not self._fleet_guard():
            return
        try:
            self.ctrl.fleet_account_action("prepare", self._fleet_selection())
        finally:
            self._fleet_busy = False

    def _fleet_commit(self) -> None:
        self.ctrl.fleet_account_action("commit")

    def _fleet_release(self) -> None:
        self.ctrl.fleet_account_action("release")

    def _fleet_start_coordinator(self) -> None:
        try:
            if not self._save_fleet():
                return
            self.ctrl.start_fleet_coordinator()
        except Exception as exc:
            self.ctrl.append_log(f"fleet: {exc}")

    def _fleet_start_agent(self) -> None:
        try:
            if not self._save_fleet():
                return
            self.ctrl.start_fleet_agent()
        except Exception as extra:
            self.ctrl.append_log(f"fleet: {extra}")

    def _fleet_local_command(self, command: str) -> None:
        agent_id = self._vars["wingman_fleet_agent_id"].get().strip()
        if not agent_id:
            self.ctrl.append_log("fleet: задайте wingman_fleet_agent_id")
            return
        try:
            self.ctrl.fleet_agent_command(agent_id, command)
        except Exception as extra:
            self.ctrl.append_log(f"fleet: {extra}")

    def _fleet_bind_steam_id(self) -> None:
        account = self._fleet_bind_account.get().strip()
        steam = self._fleet_bind_steam.get().strip()
        if not account or not steam:
            self.ctrl.append_log("укажите локальный аккаунт и SteamID64")
            return
        try:
            status = self.ctrl.bind_local_steam(
                account, steam, confirm=bool(self._fleet_bind_confirm.get()),
            )
            self.ctrl.append_log(f"привязка сохранена: {status}")
            self.ctrl.refresh_fleet_dashboard()
        except Exception as exc:
            self.ctrl.append_log(f"привязка отклонена: {exc}")

    def _save_fleet(self) -> bool:
        from config.schema import FleetRole
        from config.schema import FleetTransportMode
        from pathlib import Path
        try:
            transport = FleetTransportMode(self._vars["wingman_fleet_transport"].get())
            role = FleetRole(self._vars["wingman_fleet_role"].get())
            port = int(self._vars["wingman_fleet_port"].get() or "8790")
        except ValueError as exc:
            self.ctrl.append_log(f"fleet: некорректные настройки ({exc})")
            return False
        if port < 1 or port > 65535:
            self.ctrl.append_log("fleet: порт должен быть от 1 до 65535")
            return False
        url = self._vars["wingman_fleet_url"].get().strip()
        if transport is FleetTransportMode.SECURE_LAN and not url.lower().startswith("https://"):
            self.ctrl.append_log("SECURE_LAN требует https:// в wingman_fleet_url")
            return False
        tls_key = self._vars["wingman_fleet_tls_key"].get().strip()
        tls_cert = self._vars["wingman_fleet_tls_cert"].get().strip()
        tls_ca = self._vars["wingman_fleet_tls_ca"].get().strip()
        if transport is FleetTransportMode.SECURE_LAN:
            missing = [name for name, path in (("CA", tls_ca),) if not path or not Path(path).is_file()]
            if role.value == "coordinator":
                missing.extend(
                    name for name, path in (("сертификат", tls_cert), ("ключ", tls_key))
                    if not path or not Path(path).is_file()
                )
            if missing:
                self.ctrl.append_log("SECURE_LAN: нет файлов: " + ", ".join(missing))
                return False
        from core.wingman_fleet.roster import slot_fields_error
        pending: dict[int, dict] = {}
        for slot, vars_ in getattr(self, "_fleet_slots", {}).items():
            agent = vars_["agent_id"].get().strip()
            steam = vars_["steam_id64"].get().strip()
            name = vars_["display_name"].get().strip()
            error = slot_fields_error(int(slot), agent, steam, name)
            if error:
                self.ctrl.append_log(error)
                return False
            if agent and steam and name:
                pending[int(slot)] = {
                    "agent_id": agent, "steam_id64": steam, "display_name": name,
                    "friend_code": vars_["friend_code"].get().strip(),
                    "party_code": vars_["party_code"].get().strip() if "party_code" in vars_ else "",
                }
        updates = {
            "wingman_fleet_url": url,
            "wingman_fleet_port": port,
            "wingman_fleet_token": self._vars["wingman_fleet_token"].get().strip(),
            "wingman_fleet_agent_id": self._vars["wingman_fleet_agent_id"].get().strip(),
            "wingman_fleet_expected_steamid64": self._vars["wingman_fleet_expected_steamid64"].get().strip(),
            "wingman_fleet_role": role,
            "wingman_fleet_autostart": bool(self._vars["wingman_fleet_autostart"].get()),
            "wingman_fleet_transport": transport,
            "wingman_fleet_tls_ca": tls_ca,
            "wingman_fleet_tls_cert": tls_cert,
            "wingman_fleet_tls_key": tls_key,
        }
        try:
            if pending:
                method = self._vars.get("wingman_fleet_invite_method")
                invite_method = method.get().strip() if method is not None else ""
                self.ctrl.save_fleet_slots_atomic(pending, invite_method)
            elif "wingman_fleet_invite_method" in self._vars:
                self.ctrl.save_fleet_slots_atomic({}, self._vars["wingman_fleet_invite_method"].get().strip())
            self.ctrl.save_config_from_ui(updates)
        except Exception as exc:
            self.ctrl.append_log(f"fleet: сохранение не выполнено ({exc})")
            return False
        return True

    def _build_nav_packs(self, parent: ctk.CTkFrame) -> None:
        ctk.CTkLabel(
            parent,
            text="Nav pack editor (saves to data/nav_packs/)",
            font=ctk.CTkFont(weight="bold"),
        ).pack(anchor="w", padx=8, pady=(8, 4))

        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=4, pady=4)
        left = ctk.CTkFrame(body, fg_color="transparent")
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))
        right = ctk.CTkFrame(body, fg_color="transparent")
        right.pack(side="right", anchor="n")

        pack_ids = self.ctrl.list_nav_pack_ids() or ["dust2_dm"]
        self._vars["nav_pack_id"] = ctk.StringVar(value=pack_ids[0])
        ctk.CTkLabel(left, text="pack_id").pack(anchor="w", padx=8)
        pack_menu = ctk.CTkOptionMenu(
            left,
            values=pack_ids,
            variable=self._vars["nav_pack_id"],
            command=self._on_nav_pack_selected,
        )
        pack_menu.pack(fill="x", padx=8, pady=2)

        self._nav_pack_info = ctk.CTkLabel(left, text="", anchor="w", justify="left")
        self._nav_pack_info.pack(fill="x", padx=8, pady=4)

        fields = [
            ("goal_x", "0.52"),
            ("goal_y", "0.48"),
            ("goal_arrive_radius", "0.06"),
            ("goal2_x", "0.80"),
            ("goal2_y", "0.16"),
            ("goal2_arrive_radius", "0.06"),
            ("dwell_at_goal_sec", "35"),
            ("direct_goal_dist", "0.12"),
        ]
        for key, default in fields:
            self._add_entry(left, key, default)

        btn_row = ctk.CTkFrame(left, fg_color="transparent")
        btn_row.pack(fill="x", padx=8, pady=8)
        ctk.CTkButton(btn_row, text="Load", command=lambda: self._load_nav_pack_editor()).pack(
            side="left", expand=True, fill="x", padx=(0, 4)
        )
        ctk.CTkButton(btn_row, text="Save override", command=self._save_nav_pack).pack(
            side="left", expand=True, fill="x", padx=4
        )
        ctk.CTkButton(btn_row, text="Reset", command=self._reset_nav_pack).pack(
            side="left", expand=True, fill="x", padx=(4, 0)
        )
        ctk.CTkButton(
            left,
            text="Validate preflight",
            command=self._validate_nav_pack,
        ).pack(fill="x", padx=8, pady=(0, 8))

        ctk.CTkButton(left, text="Navigation Studio — маршруты и проходы",
                      command=self._open_nav_studio).pack(fill="x", padx=8, pady=(0, 8))

        self._nav_radar = NavRadarEditor(
            right,
            display_size=300,
            on_coords_changed=self._on_nav_radar_click,
        )
        self._nav_radar.pack(padx=4, pady=4)

        for key in ("goal_x", "goal_y", "goal2_x", "goal2_y"):
            self._vars[key].trace_add("write", lambda *_a: self._refresh_nav_radar())

        self._load_nav_pack_editor(pack_ids[0])

    def _start_nav_collector(self) -> None:
        self.ctrl.start_nav_fleet_collector()
        self.ctrl.refresh_nav_metrics_dashboard()

    def _open_nav_studio(self) -> None:
        try:
            from panel.nav_studio_launcher import launch_studio
            launch_studio()
            self.ctrl.append_log("Navigation Studio: открывается локальный центр подготовки маршрутов")
        except Exception as exc:
            self.ctrl.append_log(f"Navigation Studio: {exc}")

    def _on_nav_radar_click(self, target: str, x: float, y: float) -> None:
        if target == "goal1":
            self._vars["goal_x"].set(str(x))
            self._vars["goal_y"].set(str(y))
        else:
            self._vars["goal2_x"].set(str(x))
            self._vars["goal2_y"].set(str(y))
        self._refresh_nav_radar()

    def _refresh_nav_radar(self) -> None:
        if not hasattr(self, "_nav_radar"):
            return
        pid_var = self._vars.get("nav_pack_id")
        if pid_var is None:
            return
        try:
            self._nav_radar.set_pack(
                pid_var.get().strip(),
                goal_x=float(self._vars["goal_x"].get()),
                goal_y=float(self._vars["goal_y"].get()),
                goal2_x=float(self._vars["goal2_x"].get()),
                goal2_y=float(self._vars["goal2_y"].get()),
            )
        except (ValueError, TypeError):
            return

    def _on_nav_pack_selected(self, pack_id: str) -> None:
        self._load_nav_pack_editor(pack_id)

    def _load_nav_pack_editor(self, pack_id: str | None = None) -> None:
        pid = (pack_id or self._vars.get("nav_pack_id", ctk.StringVar(value="dust2_dm")).get()).strip()
        try:
            view = self.ctrl.load_nav_pack_editor(pid)
        except Exception as exc:
            self.ctrl.append_log(f"nav pack: load failed — {exc}")
            return
        self._vars["goal_x"].set(str(view.goal_x))
        self._vars["goal_y"].set(str(view.goal_y))
        self._vars["goal_arrive_radius"].set(str(view.goal_arrive_radius))
        self._vars["goal2_x"].set(str(view.goal2_x))
        self._vars["goal2_y"].set(str(view.goal2_y))
        self._vars["goal2_arrive_radius"].set(str(view.goal2_arrive_radius))
        self._vars["dwell_at_goal_sec"].set(str(view.dwell_at_goal_sec))
        self._vars["direct_goal_dist"].set(str(view.direct_goal_dist))
        self._nav_pack_info.configure(
            text=(
                f"{view.pack_id} v{view.version} ({view.source})\n"
                f"map={view.map_id} strategy={view.strategy}\n"
                f"goals: {view.goal_id}"
                + (f", {view.goal2_id}" if view.goal2_id else "")
            )
        )
        if hasattr(self, "_nav_radar"):
            self._nav_radar.set_pack(
                pid,
                goal_x=view.goal_x,
                goal_y=view.goal_y,
                goal2_x=view.goal2_x,
                goal2_y=view.goal2_y,
            )

    def _save_nav_pack(self) -> None:
        pid = self._vars["nav_pack_id"].get().strip()
        try:
            self.ctrl.save_nav_pack_override(
                pid,
                goal_x=float(self._vars["goal_x"].get()),
                goal_y=float(self._vars["goal_y"].get()),
                goal_arrive_radius=float(self._vars["goal_arrive_radius"].get()),
                goal2_x=float(self._vars["goal2_x"].get()),
                goal2_y=float(self._vars["goal2_y"].get()),
                goal2_arrive_radius=float(self._vars["goal2_arrive_radius"].get()),
                dwell_at_goal_sec=float(self._vars["dwell_at_goal_sec"].get()),
                direct_goal_dist=float(self._vars["direct_goal_dist"].get()),
            )
            self._load_nav_pack_editor(pid)
        except (ValueError, TypeError) as exc:
            self.ctrl.append_log(f"nav pack: invalid values — {exc}")

    def _reset_nav_pack(self) -> None:
        pid = self._vars["nav_pack_id"].get().strip()
        self.ctrl.reset_nav_pack_override(pid)
        self._load_nav_pack_editor(pid)

    def _validate_nav_pack(self) -> None:
        pid = self._vars["nav_pack_id"].get().strip()
        self.ctrl.validate_nav_pack(pid)

    def _add_entry(
        self,
        parent: ctk.CTkFrame,
        key: str,
        value: str,
        *,
        show: str | None = None,
    ) -> None:
        ctk.CTkLabel(parent, text=key).pack(anchor="w", padx=8, pady=(6, 0))
        var = ctk.StringVar(value=value)
        self._vars[key] = var
        kw: dict = {"textvariable": var}
        if show:
            kw["show"] = show
        ctk.CTkEntry(parent, **kw).pack(fill="x", padx=8, pady=2)

    def _add_switch(self, parent: ctk.CTkFrame, key: str, value: bool) -> None:
        var = ctk.BooleanVar(value=value)
        self._vars[key] = var
        ctk.CTkSwitch(parent, text=key, variable=var).pack(anchor="w", padx=8, pady=4)

    def refresh_account_list(self) -> None:
        scroll = self._accounts_scroll
        if scroll is None:
            return
        for child in scroll.winfo_children():
            child.destroy()

        for idx, row in enumerate(self.ctrl.accounts, start=1):
            var = ctk.BooleanVar(value=row.selected)
            self.ctrl.register_checkbox(row.login, var)
            line = ctk.CTkFrame(scroll, fg_color="transparent")
            line.grid(row=idx - 1, column=0, sticky="ew", pady=1)
            line.grid_columnconfigure(2, weight=1)

            ctk.CTkCheckBox(line, text="", variable=var, width=28).grid(
                row=0, column=0, padx=(0, 4)
            )
            ctk.CTkLabel(line, text=f"{idx:>2}", width=24).grid(row=0, column=1)
            ctk.CTkLabel(line, text=row.login, anchor="w").grid(
                row=0, column=2, sticky="ew", padx=4
            )
            ctk.CTkLabel(line, text=str(row.level), width=36).grid(row=0, column=3)
            ctk.CTkLabel(line, text=str(row.xp), width=40).grid(row=0, column=4)
            status_text = "farmed" if row.farmed_this_week else row.status
            status = ctk.CTkLabel(
                line,
                text=status_text,
                text_color=row.status_color,
                width=72,
            )
            status.grid(row=0, column=5, padx=4)

    def _toggle_config2(self) -> None:
        self.ctrl.append_log("Telegram → Config #2")
        self._show_config2(True)

    def _show_config2(self, show: bool) -> None:
        if self._config2_frame is None:
            return
        tabview = self._config2_frame.master
        if show and hasattr(tabview, "set"):
            tabview.set("Config #2")

    def _save_appearance(self) -> None:
        self.ctrl.save_config_from_ui(
            {
                "appearance_mode": self._vars["appearance_mode"].get(),
                "gui_scaling": self._vars["gui_scaling"].get(),
            }
        )

    def _save_config1(self) -> None:
        sens_raw = self._vars["cs2_sensitivity"].get().strip()
        try:
            cs2_sensitivity = float(sens_raw) if sens_raw else 2.1
        except ValueError:
            cs2_sensitivity = 2.1
            self.ctrl.append_log("WARN: invalid cs2_sensitivity — saved as 2.1")
        self.ctrl.save_config_from_ui(
            {
                "trade_offer_link": self._vars["trade_offer_link"].get().strip(),
                "cs2_sensitivity": cs2_sensitivity,
                "auto_collect_drop": bool(self._vars["auto_collect_drop"].get()),
                "start_farm_when_launched": bool(
                    self._vars["start_farm_when_launched"].get()
                ),
                "only_launch_steam": bool(self._vars["only_launch_steam"].get()),
                "steam_auto_login": bool(self._vars["steam_auto_login"].get()),
                "steam_kill_before_login": bool(
                    self._vars["steam_kill_before_login"].get()
                ),
                "steam_login_mode": self._vars["steam_login_mode"].get().strip(),
            }
        )

    def _save_config2(self) -> None:
        raw_timer = self._vars["autofarm_timer_minutes"].get().strip()
        self.ctrl.save_config_from_ui(
            {
                "telegram_bot_token": self._vars["telegram_bot_token"].get().strip(),
                "telegram_chat_id": self._vars["telegram_chat_id"].get().strip(),
                "telegram_send_screenshot": bool(
                    self._vars["telegram_send_screenshot"].get()
                ),
                "autofarm_timer_minutes": int(raw_timer or "70"),
            }
        )

    def _open_wingman_monitor(self) -> None:
        from panel.wingman_monitor import WingmanMonitor
        current = getattr(self, "_wingman_monitor", None)
        if current is not None and not current.closed:
            current.window.lift()
            return
        self._wingman_monitor = WingmanMonitor(self.root)

    def _save_config3(self) -> None:
        self.ctrl.save_config_from_ui(
            {
                "cooldown_between_accounts_sec": int(
                    self._vars["cooldown_between_accounts_sec"].get() or "0"
                ),
                "max_dm_minutes": int(self._vars["max_dm_minutes"].get() or "90"),
                "cs2_fps_limit_nvidia": int(
                    self._vars["cs2_fps_limit_nvidia"].get() or "0"
                ),
                "proxy_expected_ip": self._vars["proxy_expected_ip"].get().strip(),
                "steam_classic_login_ui": bool(
                    self._vars["steam_classic_login_ui"].get()
                ),
                "fsm_logpass_path": self._vars["fsm_logpass_path"].get().strip(),
                "fsm_mafiles_dir": self._vars["fsm_mafiles_dir"].get().strip(),
                "game_mode": (GameMode.DEATHMATCH if self._vars["game_mode"].get() == "Deathmatch"
                              else GameMode.WINGMAN),
                "bot_mode": BotMode(self._vars["bot_mode"].get()),
                "csgobot_require_cuda": bool(
                    self._vars["csgobot_require_cuda"].get()
                ),
                "csgobot_nav_enabled": bool(
                    self._vars["csgobot_nav_enabled"].get()
                ),
                "csgobot_nav_pack": self._vars["csgobot_nav_pack"].get().strip()
                or "dust2_dm",
                "nav_fleet_push_url": self._vars["nav_fleet_push_url"].get().strip(),
                "nav_fleet_collector_port": int(
                    self._vars["nav_fleet_collector_port"].get() or "8765"
                ),
                "nav_fleet_collector_token": self._vars[
                    "nav_fleet_collector_token"
                ].get().strip(),
            }
        )

    def refresh_counters(self) -> None:
        if self._counters_label is None:
            return
        self._counters_label.configure(
            text=(
                f"Selected: {self.ctrl.selected_count} | "
                f"Launched: {self.ctrl.launched_count} | "
                f"Farmed: {self.ctrl.farmed_count}"
            )
        )

    def _on_start_farm(self) -> None:
        self.ctrl.start_farm()

    def _on_start_selected(self) -> None:
        self.ctrl.start_selected()

    def _on_launch_selected(self) -> None:
        self.ctrl.launch_selected()

    def _on_get_lvl(self) -> None:
        self.ctrl.get_lvl_selected()

    def on_close(self) -> None:
        self.ctrl.stop_wingman_test()
        self.ctrl.stop_fleet()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        self.ctrl.save_config_from_ui({"panel_geometry": f"{w}x{h}"})
