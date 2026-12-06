"""Two fixed Wingman pairs and one bounded operator-controlled search cycle.

Every displayed observation comes from the existing Coordinator snapshot.
The Coordinator owns the sequence. Visual 2/2 does not verify a Steam lobby ID.
"""
from __future__ import annotations

from dataclasses import dataclass

import customtkinter as ctk

from panel.rip.theme import (
    ACCENT, ACCENT_HOVER, BACKGROUND, BODY, BORDER, BUTTON_HEIGHT, CAPTION,
    RADIUS, SPACE, SUCCESS, SURFACE, TEXT, TEXT_MUTED, WARNING, font,
)


@dataclass(frozen=True)
class PairView:
    title: str
    members: str
    state: str
    tone: str
    left: str
    right: str
    note: str


def _member_label(member: dict) -> str:
    age = member.get("heartbeat_age_sec")
    age_text = "возраст неизвестен" if age is None else f"HB {age:.1f} с"
    if not member.get("online"):
        label = "не на связи"
    elif member.get("freshness") == "STALE":
        label = "данные устарели"
    elif member.get("visual_2of2"):
        label = "группа 2/2 видна"
    else:
        label = "состав не определён"
    return label


def _wrong_assignment(source: dict, pair_id: str, left: str, right: str) -> bool:
    for pair in source.get("pairs") or []:
        if not isinstance(pair, dict) or pair.get("pair_id") != pair_id:
            continue
        leader = pair.get("leader") or {}
        follower = pair.get("follower") or {}
        if not isinstance(leader, dict) or not isinstance(follower, dict):
            return True
        return {leader.get("agent_id"), follower.get("agent_id")} != {left, right}
    return False


def build_pairs(source: dict | None, *, error: str = "") -> tuple[PairView, PairView]:
    """Render the authoritative aggregate. Old Coordinator data stays unknown."""
    source = source if isinstance(source, dict) else {}
    available = source.get("coordinator_running") is True and not error
    snapshots = {p["pair_id"]: p for p in source.get("lobby_pairs", [])
                 if isinstance(p, dict) and "pair_id" in p}
    states = {
        "VISUAL_BOTH": ("2/2 видно на обоих ПК", "ok"),
        "VISUAL_ONE": ("2/2 видно на одном ПК", "warn"),
        "AGENT_UNAVAILABLE": ("Ожидание подключения", "warn"),
        "STALE": ("Данные устарели", "warn"),
        "INCONSISTENT": ("Визуальные данные противоречат друг другу", "warn"),
        "UNKNOWN": ("Состав не подтверждён", "muted"),
    }
    result = []
    for number, left_id, right_id in ((1, "pc1", "pc2"), (2, "pc3", "pc4")):
        pair_id = f"pair-{number}"
        pair = snapshots.get(pair_id)
        left = right = "нет данных агрегатора"
        note = "Steam lobby ID: UNVERIFIED. Нет свежего снимка агрегатора."
        state, tone = "Нет данных агрегатора", "warn"
        if not available:
            state = "Нет данных Coordinator"
        elif _wrong_assignment(source, pair_id, left_id, right_id):
            state = "Назначения пары не совпадают"
        elif pair and pair.get("agent_ids") == [left_id, right_id]:
            members = {m["agent_id"]: m for m in pair.get("members", [])}
            left = _member_label(members.get(left_id, {}))
            right = _member_label(members.get(right_id, {}))
            state, tone = states.get(pair.get("state"), states["UNKNOWN"])
            note = "Группа готова" if pair.get("visual_ready") else "Ожидание подтверждения состава"
        result.append(PairView(
            f"Лобби {number}", f"PC{number * 2 - 1:02d} + PC{number * 2:02d}",
            state, tone, left, right, note,
        ))
    return tuple(result)  # type: ignore[return-value]


def search_status_line(source: dict | None, *agent_ids: str) -> str:
    """Per-PC timer line. The leader click result stays on the button status."""
    agents = (source or {}).get("agents") or {}
    parts = []
    for agent_id in agent_ids:
        phase = str((agents.get(agent_id) or {}).get("search_phase") or "")
        if phase:
            number = "".join(ch for ch in agent_id if ch.isdigit()) or "0"
            parts.append(f"PC{int(number):02d}: {phase}")
    return "     ".join(parts)


class LobbiesPage:
    """Two cards, Start/Stop, and a short status. No automatic start on open."""

    def __init__(self, on_refresh, on_cycle=None) -> None:
        self.on_refresh = on_refresh
        self.on_cycle = on_cycle
        self.cards = []

    def build(self, parent) -> None:
        host = ctk.CTkFrame(parent, fg_color="transparent")
        host.grid(row=0, column=0, sticky="ew")
        host.grid_columnconfigure(0, weight=1)
        self.cards = []
        for idx, (title, members) in enumerate((("Лобби 1", "PC01 + PC02"), ("Лобби 2", "PC03 + PC04"))):
            frame = ctk.CTkFrame(host, fg_color=SURFACE, border_color=BORDER,
                                 border_width=1, corner_radius=RADIUS)
            frame.grid(row=idx, column=0, sticky="ew", pady=(0, SPACE))
            frame.grid_columnconfigure(0, weight=1)
            heading = ctk.CTkLabel(frame, text=f"{title}  ·  {members}",
                                   text_color=TEXT, font=font(BODY, weight="bold"), anchor="w")
            heading.grid(row=0, column=0, sticky="w", padx=SPACE * 2, pady=(SPACE * 2, SPACE // 2))
            state = ctk.CTkLabel(frame, text="Ожидание данных", text_color=TEXT_MUTED,
                                 font=font(BODY), anchor="e")
            state.grid(row=0, column=1, sticky="e", padx=(SPACE, SPACE * 2), pady=(SPACE * 2, SPACE // 2))
            details = ctk.CTkLabel(frame, text="", text_color=TEXT_MUTED,
                                   font=font(CAPTION), anchor="w", justify="left")
            details.grid(row=1, column=0, columnspan=2, sticky="ew", padx=SPACE * 2, pady=(0, SPACE // 2))
            note = ctk.CTkLabel(frame, text="", text_color=TEXT_MUTED,
                                font=font(CAPTION), anchor="w", justify="left")
            note.grid(row=2, column=0, columnspan=2, sticky="ew", padx=SPACE * 2, pady=(0, SPACE * 2))
            self.cards.append((state, details, note))

        controls = ctk.CTkFrame(host, fg_color="transparent")
        controls.grid(row=2, column=0, sticky="ew", pady=(SPACE // 2, 0))
        self.start_button = ctk.CTkButton(
            controls, text="Начать поиск", command=lambda: self.on_cycle("search") if self.on_cycle else None,
            height=BUTTON_HEIGHT, width=160,
        )
        self.start_button.pack(side="left", padx=(SPACE, 0))
        self.stop_button = ctk.CTkButton(
            controls, text="СТОП", command=lambda: self.on_cycle("stop") if self.on_cycle else None,
            height=BUTTON_HEIGHT, width=100,
        )
        self.stop_button.pack(side="left", padx=SPACE)
        self.cycle_status = ctk.CTkLabel(
            controls, text="Готов к запуску",
            text_color=TEXT_MUTED, font=font(CAPTION), anchor="w",
        )
        self.cycle_status.pack(side="left", padx=SPACE)

    def set_pending(self, message: str) -> None:
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="disabled")
        self.cycle_status.configure(text=message)

    def update(self, source: dict | None, *, error: str = "") -> None:
        search = (source or {}).get("leader_search") or {}
        self.start_button.configure(state="normal" if self.on_cycle and search.get("ready") and not error else "disabled")
        self.stop_button.configure(state="normal" if self.on_cycle and search.get("armed") and not error else "disabled")
        self.cycle_status.configure(text=error or search.get("message") or "Требуется обновить Coordinator")
        colors = {"ok": SUCCESS, "warn": WARNING, "muted": TEXT_MUTED}
        for (state, details, note), pair in zip(self.cards, build_pairs(source, error=error)):
            state.configure(text=pair.state, text_color=colors[pair.tone])
            left_pc, right_pc = pair.members.split(" + ")
            details.configure(text=f"{left_pc}: {pair.left}     {right_pc}: {pair.right}")
            ids = ("pc1", "pc2") if "PC01" in pair.members else ("pc3", "pc4")
            line = "" if error else search_status_line(source, *ids)
            note.configure(text=pair.note if not line else f"{pair.note}\n{line}")
