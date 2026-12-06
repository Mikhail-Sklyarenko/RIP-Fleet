"""Classify CS2/Steam screens for the fleet agent. Absence of evidence is UNKNOWN.

Menu clicks are never authorised from a single colour probe. Critical states
need a named label (or GSI) plus a short consecutive streak.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from PIL import Image

from core.wingman_fleet.models import (
    INVITE_TTL_SEC, InviteSight, InviteStatus, Screen, steam_id64_ok,
)
from modules.ui_nav.menu_labels import play_button, start_button_available, wingman_label_present

REQUIRED = (1280, 720)
STREAK_NEED = 2


@dataclass(frozen=True)
class ScreenEvidence:
    state: Screen
    confidence: float
    reason: str
    frame_id: int = 0
    evidence: tuple[str, ...] = ()
    blocking_modal: str = ""
    size: tuple[int, int] = (0, 0)
    observed_at: float = 0.0


def _pixels(image: Image.Image) -> list[int]:
    getter = getattr(image, "get_flattened_data", None)
    if callable(getter):
        return list(getter())
    return list(image.getdata())


def _ink_ratio(image: Image.Image, box: tuple[int, int, int, int], threshold: int = 160) -> float:
    crop = image.convert("L").crop(box)
    pixels = _pixels(crop)
    if not pixels:
        return 0.0
    return sum(1 for p in pixels if p >= threshold) / len(pixels)


def _probe(image: Image.Image, spec: dict[str, Any]) -> bool:
    x, y = int(spec["x"]), int(spec["y"])
    if x >= image.width or y >= image.height:
        return False
    px = image.getpixel((x, y))[:3]
    tr, tg, tb = spec["rgb"]
    tol = int(spec.get("tolerance", 40))
    return abs(px[0] - tr) <= tol and abs(px[1] - tg) <= tol and abs(px[2] - tb) <= tol


def load_spec(root: Path | None = None) -> dict[str, Any]:
    from config.paths import get_app_root
    path = (root or get_app_root()) / "resources" / "ui_nav" / "wingman_fleet.yaml"
    if not path.is_file():
        return {}
    import yaml
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


class MenuObserver:
    """Stateful classifier: GSI first, then labels, then calibrated probes."""

    def __init__(self, spec: dict[str, Any] | None = None):
        self.spec = spec if spec is not None else load_spec()
        self._last = Screen.UNKNOWN
        self._streak = 0
        self._frame = 0
        self.calibrated = bool(self.spec.get("clicks"))

    def classify(self, image: Image.Image | None, *, gsi_mode: str = "", gsi_map: str = "",
                 gsi_phase: str = "", gsi_fresh: bool = False, steam_running: bool = False,
                 cs2_running: bool = False) -> ScreenEvidence:
        self._frame += 1
        if not steam_running:
            return self._commit(Screen.NO_STEAM, 1.0, "steam_process_missing")
        if not cs2_running:
            return self._commit(Screen.STEAM_ONLY, 1.0, "cs2_process_missing")
        if gsi_fresh and gsi_phase == "gameover":
            return self._commit(Screen.MATCH_RESULT, 0.95, "gsi_gameover", ("gsi",))
        if gsi_fresh and gsi_mode == "scrimcomp2v2" and gsi_map == "de_inferno":
            if gsi_phase in ("live", "warmup", "intermission"):
                return self._commit(Screen.IN_MATCH, 0.95, "gsi_in_match", ("gsi", gsi_phase))
        if image is None:
            return self._commit(Screen.UNKNOWN, 0.0, "no_frame")
        if image.size != REQUIRED:
            return self._commit(Screen.UNKNOWN, 0.0, "uncalibrated_resolution",
                                (f"{image.width}x{image.height}",))
        labels = self.spec.get("labels") or {}
        probes = self.spec.get("probes") or {}
        hits: list[str] = []
        if _play_hit(image) or _label(image, labels.get("play")):
            hits.append("play")
        if _label(image, labels.get("wingman")) or wingman_label_present(image, "wingman"):
            hits.append("wingman")
        if _label(image, labels.get("inferno")) or wingman_label_present(image, "inferno"):
            hits.append("inferno")
        if (_label(image, labels.get("searching")) or _any_probe(image, probes.get("searching"))
                or wingman_label_present(image, "searching")):
            hits.append("searching")
        if _label(image, labels.get("confirm")) or wingman_label_present(image, "confirm"):
            hits.append("confirm")
        if _label(image, labels.get("invite")) or wingman_label_present(image, "invite"):
            hits.append("invite")
        modal = ""
        if _any_probe(image, probes.get("modal")) and "play" not in hits and "wingman" not in hits:
            modal = "blocking_dialog"
        if "play" in hits and "searching" not in hits:
            try:
                from modules.ui_nav.menu_labels import match_label, start_button_available
                matchmaking_score = match_label(image, "matchmaking")[0]
                if matchmaking_score >= 0.70 and start_button_available(image):
                    return self._commit(Screen.PLAY_MENU, 0.9, "matchmaking_tab_and_start_button",
                                        ("matchmaking_template", "start_button_green"))
            except Exception:
                pass
        if "play" in hits and "wingman" not in hits:
            try:
                from modules.ui_nav.menu_labels import match_label, play_page
                scores = [match_label(image, key)[0] for key in ("play", "loadout", "news")]
                if min(scores) >= 0.88 and not play_page(image):
                    return self._commit(Screen.MAIN_MENU, 0.9, "menu_bar_three_templates",
                                        ("play_template", "loadout_template", "news_template"))
            except Exception:
                pass
        if (
            ("confirm" in hits and any(x in hits for x in ("play", "searching", "invite")))
            or ("searching" in hits and "play" in hits)
        ):
            return self._commit(Screen.UNKNOWN, 0.0, "conflicting_screen_evidence", tuple(hits))
        if "confirm" in hits:
            return self._commit(Screen.MATCH_CONFIRM, 0.9, "confirm_banner", tuple(hits))
        if "searching" in hits:
            return self._commit(Screen.SEARCHING, 0.85, "searching_ui", tuple(hits))
        if "invite" in hits and "play" not in hits:
            return self._commit(Screen.PLAY_MENU, 0.8, "invite_dialog", tuple(hits), blocking_modal="invite")
        if "play" in hits and ("wingman" in hits or start_button_available(image)):
            return self._commit(Screen.PLAY_MENU, 0.86, "play_page", tuple(hits))
        if "play" in hits:
            return self._commit(Screen.MAIN_MENU, 0.86, "main_menu_bar", tuple(hits))
        if modal:
            return self._commit(Screen.MODAL, 0.6, "modal_probe", (modal,), blocking_modal=modal)
        if gsi_fresh and gsi_map:
            return self._commit(Screen.LOADING, 0.55, "gsi_map_without_hud", ("gsi",))
        return self._commit(Screen.UNKNOWN, 0.0, "no_verified_overlay", tuple(hits),
                            blocking_modal=modal)

    def _commit(self, state: Screen, conf: float, reason: str, evidence: tuple[str, ...] = (),
                blocking_modal: str = "") -> ScreenEvidence:
        if state is self._last:
            self._streak += 1
        else:
            self._last, self._streak = state, 1
        now = time.monotonic()
        if state not in (Screen.UNKNOWN, Screen.NO_STEAM, Screen.STEAM_ONLY) and self._streak < STREAK_NEED:
            return ScreenEvidence(Screen.UNKNOWN, conf, "awaiting_streak", self._frame, evidence,
                                  blocking_modal, REQUIRED, now)
        return ScreenEvidence(state, conf, reason, self._frame, evidence, blocking_modal, REQUIRED, now)

    def click_point(self, name: str) -> tuple[int, int] | None:
        if name in PARTY_CODE_CLICKS and not party_ui_verified(self.spec):
            return None
        clicks = self.spec.get("clicks") or {}
        pt = clicks.get(name)
        if not isinstance(pt, dict) or "x" not in pt or "y" not in pt:
            return None
        return int(pt["x"]), int(pt["y"])


PARTY_CODE_CLICKS = frozenset({
    "invite_code_search", "invite_code_field", "invite_code_submit", "invite_target_result",
})


def party_ui_verified(spec: dict[str, Any] | None) -> bool:
    """True only when a live CS2 capture has marked the party-code controls."""
    block = (spec or {}).get("party_code_ui") or {}
    return bool(block.get("verified")) and bool(block.get("captures"))


@dataclass(frozen=True)
class InviteSensorReport:
    """One passive look. ``available`` is false when the sensor cannot tell."""
    available: bool
    present: bool = False
    dismissed: bool = False
    sender_name: str = ""
    sender_steam_id64: str = ""
    source: str = "invite_sensor"
    source_ok: bool = False
    frame_key: str = ""


# No live CS2 source is trusted to name a sender SteamID64. An empty set cannot verify.
TRUSTED_INVITE_SOURCES: frozenset[str] = frozenset()


@dataclass
class InviteHold:
    sight: InviteSight = field(default_factory=InviteSight)
    seen_mono: float = 0.0


def invite_sensor_calibrated(spec: dict[str, Any] | None) -> bool:
    block = (spec or {}).get("invite_sensor") or {}
    return bool(block.get("verified")) and bool(block.get("captures"))


def read_invite_sensor(spec: dict[str, Any] | None, image) -> InviteSensorReport:
    """Passive visual read. A hint never carries a sender SteamID64.

    ``spec`` does not authorise clicks. An unreadable or wrong-size frame stays
    unavailable, so it is not treated as proof that the invite is gone.
    """
    del spec
    from modules.fleet_agent.invite_visual import detect_invite_frame
    visual = detect_invite_frame(image, source="frame")
    if visual.state == "UNKNOWN":
        return InviteSensorReport(
            available=False, source="cs2_invite_visual", source_ok=False, frame_key=visual.reason,
        )
    if visual.state == "NO_INVITE_OBSERVED":
        return InviteSensorReport(
            available=True, present=False, source="cs2_invite_visual", source_ok=True,
            frame_key=visual.state,
        )
    return InviteSensorReport(
        available=True, present=True, sender_name=visual.sender_name, sender_steam_id64="",
        source="cs2_invite_visual", source_ok=False, frame_key=visual.state,
    )


def _sight(status: InviteStatus, *, agent_id: str, assigned: str, local_steam: str,
           process_token: str, session_id: str, source: str, source_ok: bool, event: str,
           sender_name: str = "", sender_steam: str = "", age: float = 0.0) -> InviteSight:
    return InviteSight(
        status=status, agent_id=agent_id, assigned_steam_id64=assigned,
        local_steam_id64=local_steam, process_token=process_token, session_id=session_id,
        observed_age_sec=age, source=source, source_ok=source_ok, event=event,
        sender_name=sender_name, sender_steam_id64=sender_steam,
    )


def _signature(sight: InviteSight) -> tuple:
    return (sight.status, sight.sender_name, sight.sender_steam_id64, sight.process_token,
            sight.local_steam_id64, sight.session_id, sight.event, sight.source, sight.source_ok)


def fold_invite(hold: InviteHold | None, report: InviteSensorReport, *, now: float,
                 agent_id: str, assigned_steam_id64: str, local_steam_id64: str,
                 process_token: str, previous_token: str, previous_steam_id64: str,
                 session_id: str, cs2_running: bool, calibrated: bool,
                 trusted_sources: frozenset[str] | None = None,
                 process_reliable: bool = True) -> tuple[InviteHold, bool]:
    """Advance invite memory. An empty lobby is not an input and cannot clear it.

    A failed or uncalibrated look keeps a still-valid sight. PID change, account
    change, session end, a credible dismiss, a credible absence, and TTL drop it.
    A tasklist failure is not an exit, but it drops a confirmed sender.
    ``trusted_sources`` defaults to the empty production set.
    """
    trusted = TRUSTED_INVITE_SOURCES if trusted_sources is None else trusted_sources
    current = hold or InviteHold()
    binding = dict(agent_id=agent_id, assigned=assigned_steam_id64, local_steam=local_steam_id64,
                   process_token=process_token, session_id=session_id, source=report.source,
                   source_ok=False)

    def publish(sight: InviteSight, seen_mono: float) -> tuple[InviteHold, bool]:
        emit = _signature(sight) != _signature(current.sight)
        return InviteHold(sight, seen_mono), emit

    if not process_reliable:
        lost = dict(binding)
        lost["process_token"] = ""
        sight = _sight(InviteStatus.UNKNOWN, event="process_unobserved", **lost)
        return publish(sight, now)
    if not cs2_running:
        sight = _sight(InviteStatus.UNKNOWN, event="session_closed", **binding)
        return publish(sight, now)
    pid_changed = bool(previous_token and process_token and previous_token != process_token)
    steam_changed = bool(previous_steam_id64 and local_steam_id64 and previous_steam_id64 != local_steam_id64)
    if pid_changed or steam_changed:
        current = InviteHold()
        binding["source_ok"] = False
        event = "process_changed" if pid_changed else "steam_changed"
        if not report.available or not calibrated:
            sight = _sight(InviteStatus.UNKNOWN, event=event, **binding)
            return publish(sight, now)
    age = now - current.seen_mono if current.seen_mono else float("inf")
    usable = current.sight.status in (InviteStatus.UI_HINT, InviteStatus.INVITE_VERIFIED) and age <= INVITE_TTL_SEC
    if not report.available or not calibrated:
        if usable:
            kept = replace(current.sight, observed_age_sec=max(0.0, now - current.seen_mono))
            return InviteHold(kept, current.seen_mono), False
        event = "expired" if current.sight.status in (InviteStatus.UI_HINT, InviteStatus.INVITE_VERIFIED) else "sensor_unavailable"
        sight = _sight(InviteStatus.UNKNOWN, event=event, **binding)
        return publish(sight, now)
    if report.dismissed and report.source_ok:
        sight = _sight(InviteStatus.NOT_OBSERVED, event="dismissed", source=report.source,
                       source_ok=True, agent_id=agent_id, assigned=assigned_steam_id64,
                       local_steam=local_steam_id64, process_token=process_token, session_id=session_id)
        return publish(sight, now)
    if not report.present:
        if report.source_ok:
            sight = _sight(InviteStatus.NOT_OBSERVED, event="not_observed", source=report.source,
                           source_ok=True, agent_id=agent_id, assigned=assigned_steam_id64,
                           local_steam=local_steam_id64, process_token=process_token, session_id=session_id)
            return publish(sight, now)
        if usable:
            kept = replace(current.sight, observed_age_sec=max(0.0, now - current.seen_mono))
            return InviteHold(kept, current.seen_mono), False
        sight = _sight(InviteStatus.UNKNOWN, event="sensor_unconfirmed", **binding)
        return publish(sight, now)
    name = str(report.sender_name or "")
    claimed = str(report.sender_steam_id64 or "")
    proven = report.source_ok and report.source in trusted and steam_id64_ok(claimed)
    if proven:
        sight = _sight(InviteStatus.INVITE_VERIFIED, event="invite_verified", source=report.source,
                       source_ok=True, sender_name=name, sender_steam=claimed,
                       agent_id=agent_id, assigned=assigned_steam_id64, local_steam=local_steam_id64,
                       process_token=process_token, session_id=session_id)
    else:
        sight = _sight(InviteStatus.UI_HINT, event="ui_hint", source=report.source,
                       source_ok=bool(report.source_ok), sender_name=name, sender_steam="",
                       agent_id=agent_id, assigned=assigned_steam_id64, local_steam=local_steam_id64,
                       process_token=process_token, session_id=session_id)
    if _signature(sight) == _signature(current.sight):
        refreshed = replace(sight, observed_age_sec=0.0)
        return InviteHold(refreshed, now), False
    return publish(sight, now)


def read_lobby(spec: dict[str, Any] | None, image, *, capture_age_sec: float = 0.0,
               process_token: str = "", previous_token: str = "") -> LobbyView:
    """Lobby evidence from a fresh frame. Unknown stays empty; it is not a negative proof."""
    from core.wingman_fleet.models import LobbyView
    if previous_token and process_token != previous_token:
        return LobbyView()
    if capture_age_sec > 2.0:
        return LobbyView()
    if image is not None and _black_frame(image):
        return LobbyView()
    sensor = (spec or {}).get("lobby_sensor") or {}
    if not sensor.get("verified") or not sensor.get("regions"):
        return LobbyView()
    return LobbyView()


def _black_frame(image) -> bool:
    """A dark readable frame. An empty or unreadable frame is not a black screen."""
    extrema = _channel_extrema(image)
    if extrema is None:
        return False
    return all(high <= 8 for _low, high in extrema)


def _channel_extrema(image):
    """Three numeric channel ranges, or None when the frame cannot be judged."""
    try:
        width, height = image.size
        if width <= 0 or height <= 0:
            return None
        pairs = tuple(image.convert("RGB").getextrema())
    except Exception:
        return None
    if len(pairs) < 3:
        return None
    usable = []
    for pair in pairs[:3]:
        if not isinstance(pair, tuple) or len(pair) != 2:
            return None
        low, high = pair
        if isinstance(low, bool) or isinstance(high, bool):
            return None
        if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
            return None
        usable.append((low, high))
    return tuple(usable)


def _play_hit(image: Image.Image) -> bool:
    try:
        return play_button(image) is not None
    except Exception:
        return False


def _label(image: Image.Image, spec: dict[str, Any] | None) -> bool:
    if not spec or "box" not in spec:
        return False
    box = tuple(int(v) for v in spec["box"])
    return _ink_ratio(image, box) >= 0.08


def _any_probe(image: Image.Image, probes: list | None) -> bool:
    return bool(probes) and any(_probe(image, p) for p in probes if isinstance(p, dict))
