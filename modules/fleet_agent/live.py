"""Windows GameBackend: observe Steam/CS2, run one bounded UI command, admit gameplay.

UI automation and the combat worker never own the keyboard at the same time.
Unknown screens, missing calibration and account mismatch refuse the command.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from core.startup_checks import APP_VERSION
from core.wingman_fleet import PROTOCOL_VERSION
from core.wingman_fleet.models import (
    MENU_SCREENS, Command, CommandResult, CommandType, GsiView, Identity, InviteSight,
    IncomingInvite, InviteStatus, LobbyParty, LobbyView, Observation, ResultStatus, Screen,
)
from core.wingman_fleet.reasons import Reason
from core.wingman_fleet.roster import resource_manifest_hash
from modules.fleet_agent.backend import ExecContext
from modules.fleet_agent.gsi import FleetGsi, install, load_token
from modules.fleet_agent.identity import IdentityProbe
from modules.fleet_agent.input_supervisor import InputBusy, InputSupervisor
from modules.fleet_agent.match_status import StatusProof, StatusUnavailable, capture_status
from modules.fleet_agent.observe import MenuObserver, ScreenEvidence
from modules.fleet_agent.search_timer import SearchTimerWatch
from modules.fleet_agent.preflight import (
    Preflight, check_cs2_client_size, check_inferno_pack, check_virtual_camera,
    check_worker_installed, check_worker_preflight,
)
from modules.fleet_agent.processes import cs2_instance, cs2_running, probe_cs2_process, steam_running
from modules.ui_nav.errors import UiNavError

_log = logging.getLogger(__name__)
LEASE_TTL_SEC = 1.5
CAPTURE_STALE_SEC = 2.0
_PARTY_CODE = re.compile(r"^[A-Za-z0-9-]{4,32}$")
_PROOF_IDENTITY = frozenset({Identity.STEAM_LOCAL, Identity.GSI})


def party_code_error(code: str) -> str:
    """Storage check for an operator-supplied code. This is not a confirmed CS2 field format."""
    text = "" if code is None else str(code)
    if text == "":
        return "код игрока не задан"
    if text != text.strip() or any(ch.isspace() for ch in text):
        return "код содержит пробелы"
    if not _PARTY_CODE.fullmatch(text):
        return "код содержит недопустимые символы или недопустимую длину"
    return ""


@dataclass(frozen=True)
class PartyAction:
    status: ResultStatus
    reason: str
    detail: str
    event: str
    clicks: tuple[str, ...] = ()
    paste: str = ""


def _party_fail(reason: Reason, detail: str, event: str = "FAILED") -> PartyAction:
    return PartyAction(ResultStatus.FAILED, reason.value, detail, event)


def _party_ready(obs: Observation, *, expected_steam: str, window_ok: bool, input_busy: bool,
                 cancelled: bool) -> PartyAction | None:
    if cancelled:
        return _party_fail(Reason.OPERATOR_STOP, "операция отменена до отправки")
    if not obs.steam_running:
        return _party_fail(Reason.STEAM_NOT_RUNNING, "Steam не запущен")
    if not obs.cs2_running or not window_ok:
        return _party_fail(Reason.CS2_NOT_RUNNING, "окно CS2 не найдено")
    if expected_steam and obs.steam_id64 and obs.steam_id64 != expected_steam:
        return _party_fail(Reason.ACCOUNT_MISMATCH, "активен другой Steam-аккаунт")
    if obs.identity not in _PROOF_IDENTITY or not obs.steam_id64:
        return _party_fail(Reason.IDENTITY_UNCONFIRMED, "SteamID64 активного аккаунта не подтверждён")
    if obs.screen is Screen.UNKNOWN:
        return _party_fail(Reason.UNKNOWN_SCREEN, "экран в неизвестном состоянии")
    if obs.modal or obs.screen is Screen.MODAL:
        return _party_fail(Reason.BLOCKING_MODAL, "открыто блокирующее окно")
    if obs.screen not in MENU_SCREENS:
        return _party_fail(Reason.UNKNOWN_SCREEN, "экран не в разрешённом состоянии")
    if input_busy or obs.input_owner not in {"", "none"}:
        return _party_fail(Reason.INPUT_BUSY, "ввод занят другим исполнителем")
    return None


def decide_party_invite(obs: Observation, params: dict[str, Any], *, local_steam: str, window_ok: bool,
                        input_busy: bool, cancelled: bool, ui_verified: bool, already: bool,
                        search: dict[str, Any] | None = None) -> PartyAction:
    """Addressed invite. A click list is not delivery, and invite_first is never used."""
    if already:
        return PartyAction(ResultStatus.ALREADY_APPLIED, Reason.OK.value,
                           "команда с этим command_id уже исполнялась", "FAILED")
    if cancelled:
        detail = "операция отменена во время выполнения" if search is not None else "операция отменена до отправки"
        return _party_fail(Reason.OPERATOR_STOP, detail)
    if obs.identity is Identity.MISMATCH or (local_steam and obs.steam_id64 and obs.steam_id64 != local_steam):
        return _party_fail(Reason.ACCOUNT_MISMATCH, "активен другой Steam-аккаунт")
    blocked = _party_ready(obs, expected_steam=local_steam, window_ok=window_ok, input_busy=input_busy,
                           cancelled=cancelled)
    if blocked is not None:
        return blocked
    code = str(params.get("party_code") or "")
    expected_code = str(params.get("expected_party_code") or "")
    if expected_code and code != expected_code:
        return _party_fail(Reason.PARTY_CODE_INVALID, "указан код другого участника")
    error = party_code_error(code)
    if error:
        return _party_fail(Reason.PARTY_CODE_INVALID, error)
    if not ui_verified:
        return _party_fail(Reason.CALIBRATION_MISSING,
                           "интерфейс поиска по коду CS2 не откалиброван; клики запрещены")
    if not search:
        return PartyAction(ResultStatus.UNCONFIRMED, Reason.EFFECT_UNCONFIRMED.value,
                           "результат поиска ещё не наблюдался", "UNCONFIRMED")
    if search.get("empty"):
        return _party_fail(Reason.SEARCH_EMPTY, "поиск по коду ничего не нашёл")
    if search.get("ambiguous") or not str(search.get("steam_id64") or ""):
        return _party_fail(Reason.TARGET_UNCONFIRMED,
                           "профиль найден, но личность адресата не удалось подтвердить. Действие заблокировано.")
    if str(search.get("steam_id64")) != str(params.get("steam_id64") or ""):
        return _party_fail(Reason.TARGET_UNCONFIRMED, "найден другой профиль. Действие заблокировано.")
    return PartyAction(
        ResultStatus.UNCONFIRMED, Reason.EFFECT_UNCONFIRMED.value,
        "действие отправлено, доставка приглашения не наблюдалась", "INVITE_ACTION_ISSUED",
        ("invite_code_search", "invite_code_field", "invite_code_submit", "invite_target_result"), code,
    )


def decide_accept_invite(obs: Observation, params: dict[str, Any], *, local_steam: str, window_ok: bool,
                         input_busy: bool, cancelled: bool, ui_verified: bool, already: bool,
                         lobby_changed: bool = False) -> PartyAction:
    """Accept only an invite that this observation already shows. The command is not evidence."""
    if already:
        return PartyAction(ResultStatus.ALREADY_APPLIED, Reason.OK.value,
                           "приглашение уже обработано", "FAILED")
    if obs.identity is Identity.MISMATCH or (local_steam and obs.steam_id64 and obs.steam_id64 != local_steam):
        return _party_fail(Reason.ACCOUNT_MISMATCH, "активен другой Steam-аккаунт")
    blocked = _party_ready(obs, expected_steam=local_steam, window_ok=window_ok, input_busy=input_busy,
                           cancelled=cancelled)
    if blocked is not None:
        return blocked
    seen = obs.invite.verified_sender
    expected = str(params.get("steam_id64") or "")
    if not seen:
        return _party_fail(Reason.INVITE_NOT_RECEIVED, "приглашение не наблюдалось")
    if seen != expected or obs.invite_from != seen:
        return _party_fail(Reason.TARGET_UNCONFIRMED, "приглашение от другого игрока. Действие заблокировано.")
    if not ui_verified:
        return _party_fail(Reason.CALIBRATION_MISSING, "кнопка принятия приглашения не откалибрована")
    # Acceptance is not implemented. A verified sight still does not click.
    detail = "приглашение наблюдалось. Принятие на этом этапе не выполняется."
    if not lobby_changed:
        detail = "приглашение наблюдалось. Подтверждение состава лобби отсутствует. Принятие не выполняется."
    return PartyAction(ResultStatus.UNCONFIRMED, Reason.EFFECT_UNCONFIRMED.value, detail, "UNCONFIRMED")


def default_manifest() -> str:
    from config.paths import get_app_root
    root = get_app_root()
    return resource_manifest_hash([
        root / "resources" / "wingman" / "inferno",
        root / "resources" / "nav" / "packs" / "inferno_visual.yaml",
        root / "resources" / "wingman" / "hud_ru_1280",
        root / "resources" / "ui_nav" / "wingman_fleet.yaml",
        root / "vendor" / "csgobot" / "fleet_gate.py",
    ])


class WindowsBackend:
    def __init__(self, *, agent_id: str, expected_steam_id64: str = "", computer: str = "",
                 log: Callable[[str], None] | None = None, capture=None, clock=time.monotonic):
        from config.loader import load_config
        from config.paths import get_data_dir, get_logs_dir
        self.agent_id = agent_id
        self.expected = expected_steam_id64
        self._pending_identity = ""
        self.computer = computer
        self.log = log or (lambda m: _log.info("%s", m))
        self.clock = clock
        self.config = load_config()
        self.identity = IdentityProbe()
        self.observer = MenuObserver()
        self.inputs = InputSupervisor()
        self.gsi: FleetGsi | None = None
        self._capture = capture
        self._last_image = None
        self._lock = threading.RLock()
        self._lease = ""
        self._lease_generation = 0
        self._worker_exit = ""
        self._last_screen = Screen.UNKNOWN
        self._screen_since = clock()
        self._last_capture = 0.0
        self._last_fp = None
        self._status_proof = None
        self._status_binding = ()
        self._status_scope = ("", "")
        self._status_generation = 0
        self._friends: frozenset[str] = frozenset()
        self._lobby = LobbyView()
        self._invite_hold = None
        self._invite_from = ""
        self._invite_steam_seen = ""
        self._invite_session = ""
        self._finished_commands: set[str] = set()
        self._process_seen = ""
        self._cs2_seen = False
        self._invite_sensor = None
        self._invite_watch = None
        self._party_watch = None
        self._search_watch = SearchTimerWatch()
        self._capture_lock = threading.Lock()
        self._modal = ""
        self.data = get_data_dir() / "fleet_agent"
        self.data.mkdir(parents=True, exist_ok=True)
        self.admission = self.data / "admission.json"
        self.stop_file = self.data / "worker.stop"
        self.shots = get_logs_dir() / "fleet" / agent_id
        self.shots.mkdir(parents=True, exist_ok=True)
        self.preflight = Preflight([
            ("steam", lambda: (steam_running(), ""), 1.0),
            ("cs2", lambda: (cs2_running(), ""), 1.0),
            ("identity", self._check_identity, 1.0),
            ("resolution", check_cs2_client_size, 5.0),
            ("worker", check_worker_installed, 60.0),
            ("csgobot", check_worker_preflight, 120.0),
            ("nav", check_inferno_pack, 120.0),
            ("camera", check_virtual_camera, 15.0),
            ("gsi", self._check_gsi, 0),
            ("observer", lambda: (self.observer.calibrated, "wingman_fleet.yaml"), 30.0),
            ("input", lambda: (True, self.inputs.describe()), 0),
        ], clock=clock)
        self._install_gsi()

    def _install_gsi(self) -> None:
        try:
            from modules.launcher.cs2 import find_csgo_cfg_dir, resolve_cs2_exe
            token = load_token()
            cfg_dir = find_csgo_cfg_dir(resolve_cs2_exe(self.config))
            _, changed = install(cfg_dir, token)
            self.gsi = FleetGsi(token).start()
            if changed:
                self.log("fleet: GSI cfg written — restart CS2 once")
        except Exception as exc:
            self.log(f"fleet: GSI not installed ({exc})")

    def _identity_view(self):
        return self.gsi.view() if self.gsi is not None else None

    def measure_identity(self):
        """One GSI snapshot plus the local Steam identity. Expected id is not proof."""
        view = self._identity_view()
        return self.identity.probe(
            gsi_steam_id64=getattr(view, "steam_id64", "") if view is not None else "",
            gsi_fresh=bool(getattr(view, "fresh", False)) if view is not None else False,
            expected_steam_id64=self.expected,
        )

    def _check_identity(self) -> tuple[bool, str]:
        found = self.measure_identity()
        return found.identity is not Identity.MISMATCH and found.identity is not Identity.UNCONFIRMED, found.detail

    def _check_gsi(self) -> tuple[bool, str]:
        if self.gsi is None:
            return False, "receiver not started"
        view = self.gsi.view()
        if view.age_sec == float("inf"):
            return False, "no packets yet (restart CS2 after GSI install)"
        if not view.fresh:
            return False, f"stale age={view.age_sec:.1f}s"
        return True, f"age={view.age_sec:.1f}s"

    def close(self) -> None:
        self.stop_invite_watch()
        self.safe_stop("backend close")
        if self.gsi is not None:
            self.gsi.close()
            self.gsi = None

    # ----- observation ---------------------------------------------------------------
    def _accept_button(self, image, capture_age: float) -> bool:
        """Green accept plate on this frame. A missing or stale frame is not a button."""
        if image is None or capture_age > 2.0:
            return False
        try:
            from modules.ui_nav.menu_labels import match_accept_button
            return bool(match_accept_button(image))
        except Exception:
            return False

    def observe(self) -> Observation:
        steam = steam_running()
        probe = probe_cs2_process()
        if probe.running is True and probe.token:
            cs2, process_token, process_reliable = True, probe.token, True
            self._cs2_seen = True
        elif probe.running is False:
            cs2, process_token, process_reliable = False, "", True
            self._cs2_seen = False
        else:
            cs2, process_token, process_reliable = self._cs2_seen, "", False
        gsi, match_generation = self.gsi.snapshot() if self.gsi else (GsiView(), 0)
        instance = cs2_instance(int(process_token)) if process_token.isdigit() else None
        binding = ()
        if (process_reliable and cs2 and instance is not None and gsi.fresh
                and gsi.map_phase in {"warmup", "live", "intermission"} and gsi.map_id and gsi.mode):
            binding = (instance.token, match_generation, gsi.steam_id64, gsi.mode, gsi.map_id)
        found = self.identity.probe(
            gsi_steam_id64=gsi.steam_id64, gsi_fresh=gsi.fresh, expected_steam_id64=self.expected,
        )
        image = None
        capture_age = float("inf")
        try:
            image = self._grab()
            if image is not None:
                self._last_capture = self.clock()
                capture_age = 0.0
        except Exception as exc:
            self.log(f"fleet: capture failed: {exc}")
            image = None
        self._last_image = image
        if self._last_capture:
            capture_age = self.clock() - self._last_capture
        ev = self.observer.classify(
            image, gsi_mode=gsi.mode, gsi_map=gsi.map_id, gsi_phase=gsi.map_phase,
            gsi_fresh=gsi.fresh, steam_running=steam, cs2_running=cs2,
        )
        if ev.state is not self._last_screen:
            self._last_screen, self._screen_since = ev.state, self.clock()
        self._modal = ev.blocking_modal
        from core.wingman_fleet.lobby_evidence import LobbyEvidence, analyze_lobby_frame
        from modules.fleet_agent.observe import (
            fold_invite, invite_sensor_calibrated, read_invite_sensor, read_lobby,
        )
        previous = self._process_seen
        if process_reliable and not cs2:
            self._invite_session = ""
        elif previous and process_token and previous != process_token:
            self._invite_session = ""
        if process_token and not self._invite_session:
            self._invite_session = f"{process_token}:{int(self.clock() * 1000)}"
        try:
            self._lobby = read_lobby(
                self.observer.spec, image, capture_age_sec=capture_age,
                process_token=process_token, previous_token=previous,
            )
        except Exception as exc:
            self.log(f"fleet: lobby read failed: {exc}")
            self._lobby = LobbyView()
        try:
            lobby_evidence = analyze_lobby_frame(
                image, capture_age_sec=capture_age, process_token=process_token,
                previous_token=previous, local_steam_id64=found.steam_id64,
                window_reason="" if image is not None else "no_frame",
                width=int(image.size[0]) if image is not None else 0,
                height=int(image.size[1]) if image is not None else 0,
            )
        except Exception as exc:
            self.log(f"fleet: lobby evidence failed: {exc}")
            lobby_evidence = LobbyEvidence()
        lobby_visual = self._lobby_visual_observation(
            image, capture_age, process_token, previous, cs2=cs2, process_reliable=process_reliable,
        )
        lobby_party = self._lobby_party_observation(image, cs2=cs2, process_reliable=process_reliable)
        incoming_invite = self._incoming_observation(image, cs2=cs2, process_reliable=process_reliable)
        watch = self._invite_watch if self._invite_watch is not None and self._invite_watch.active else None
        sample = None
        if watch is not None and process_reliable and cs2:
            sample = watch.snapshot()
            if sample is not None and sample.token:
                if str(sample.pid or '') != str(process_token):
                    sample = None
        reader = self._invite_sensor or read_invite_sensor
        try:
            if sample is not None:
                report = sample.report()
            elif watch is not None:
                from modules.fleet_agent.observe import InviteSensorReport
                report = InviteSensorReport(available=False, source="cs2_invite_visual", source_ok=False)
            else:
                report = reader(self.observer.spec, image)
        except Exception as exc:
            self.log(f"fleet: invite sensor failed: {exc}")
            from modules.fleet_agent.observe import InviteSensorReport
            report = InviteSensorReport(available=False, source="invite_sensor", source_ok=False)
        hold, emit = fold_invite(
            self._invite_hold, report, now=self.clock(), agent_id=self.agent_id,
            assigned_steam_id64=self.expected, local_steam_id64=found.steam_id64,
            process_token=process_token, previous_token=previous, previous_steam_id64=self._invite_steam_seen,
            session_id=self._invite_session, cs2_running=cs2,
            calibrated=invite_sensor_calibrated(self.observer.spec)
            or (report.available and report.source == "cs2_invite_visual"),
            process_reliable=process_reliable,
        )
        if sample is not None:
            state, box, evidence, reason = sample.state, tuple(sample.box or ()), tuple(sample.evidence), sample.reason
            previous_sight = self._invite_hold.sight if self._invite_hold is not None else None
            if (
                state == "UNKNOWN" and hold.sight.status is InviteStatus.UI_HINT
                and previous_sight is not None and previous_sight.status is InviteStatus.UI_HINT
                and previous_sight.visual_state
            ):
                state, box, evidence, reason = (
                    previous_sight.visual_state, previous_sight.visual_box,
                    previous_sight.visual_evidence, previous_sight.visual_reason,
                )
            from modules.fleet_agent.observe import InviteHold
            hold = InviteHold(replace(
                hold.sight, visual_state=state, visual_box=box, visual_evidence=evidence, visual_reason=reason,
            ), hold.seen_mono)
        self._invite_hold = hold
        if process_reliable:
            self._process_seen = process_token
        if found.steam_id64:
            self._invite_steam_seen = found.steam_id64
        self._invite_from = hold.sight.verified_sender
        if emit:
            self._note_invite(hold.sight, image)
        results = self.preflight.refresh_for_observation()
        ok, failures = Preflight.summary(results)
        if ev.state is not Screen.IN_MATCH:
            binding = ()
        fp = self._status_observation(binding)
        from modules.combat import csgobot_ai
        worker = csgobot_ai._PROCESS is not None and csgobot_ai._PROCESS.poll() is None
        search_timer = self._search_watch.read(image if cs2 else None)
        return Observation(
            agent_id=self.agent_id, sequence=0, protocol=PROTOCOL_VERSION,
            build_version=APP_VERSION, resource_manifest=default_manifest(),
            steam_running=steam, cs2_running=cs2, steam_id64=found.steam_id64,
            identity=found.identity, screen=ev.state, screen_confidence=ev.confidence,
            screen_stable_sec=self.clock() - self._screen_since, modal=self._modal,
            lobby=self._lobby, lobby_evidence=lobby_evidence, lobby_visual=lobby_visual,
            lobby_party=lobby_party, incoming_invite=incoming_invite,
            search_timer=search_timer,
            invite_from=self._invite_from, invite=hold.sight, friends=self._friends,
            gsi=gsi, fingerprint=fp, capture_age_sec=capture_age,
            accept_button=self._accept_button(image, capture_age),
            input_owner=self.inputs.describe(), worker_running=worker,
            worker_exit=self._worker_exit, preflight_ok=ok, preflight_failures=failures,
        )

    def _status_observation(self, binding: tuple):
        with self._lock:
            if binding != self._status_binding:
                self._status_generation += 1
                self._status_proof = None
            self._status_binding = binding
            fp = (self._status_proof.current(binding, self._status_scope, self.clock())
                  if self._status_proof is not None else None)
            self._last_fp = fp
        return fp

    def _lobby_party_observation(self, image, *, cs2: bool, process_reliable: bool) -> LobbyParty:
        """Read the 2/2 rail on the frame this observation already captured."""
        from modules.fleet_agent.lobby_party import PartyWatch

        if self._party_watch is None:
            self._party_watch = PartyWatch()
        if not cs2:
            reason = "cs2_not_running"
        elif not process_reliable:
            reason = "process_unobserved"
        else:
            reason = self._party_window_reason()
        seen = self._party_watch.see(image, window_reason=reason)
        return LobbyParty(str(seen.get("step") or ""), str(seen.get("reason") or ""))

    def _incoming_observation(self, image, *, cs2: bool, process_reliable: bool) -> IncomingInvite:
        """Classify the invite card on the frame already captured. Does not press it."""
        from modules.fleet_agent.incoming_invite import classify_incoming

        if not cs2:
            reason = "cs2_not_running"
        elif not process_reliable:
            reason = "process_unobserved"
        else:
            reason = self._party_window_reason()
        seen = classify_incoming(image, window_reason=reason)
        return IncomingInvite(str(seen.get("step") or ""), str(seen.get("reason") or ""))

    def _party_window_reason(self) -> str:
        """Visibility without a second grab. An injected test frame is not a live window."""
        if self._capture is not None:
            return ""
        try:
            from modules.fleet_agent.invite_capture import current_cs2_window_reason
            return current_cs2_window_reason()
        except Exception as exc:
            self.log(f"fleet: lobby window check failed: {exc}")
            return "visibility_unknown"

    def _lobby_visual_observation(self, image, capture_age: float, process_token: str,
                                  previous: str, *, cs2: bool, process_reliable: bool):
        """Classify the frame this observation already holds. A failure stays unknown."""
        from core.wingman_fleet.lobby_visual_report import accept_client_visual
        from modules.fleet_agent.lobby_visual import LobbyVisual, read_lobby_visual

        def pack(visual) -> object:
            try:
                return accept_client_visual(visual.to_dict())
            except Exception as exc:
                self.log(f"fleet: lobby visual report failed: {exc}")
                return accept_client_visual({"reason": "classifier_failed", "frame_age_sec": capture_age})

        if not cs2:
            return pack(LobbyVisual(reason="cs2_not_running", frame_age_sec=capture_age, process_token=process_token))
        if not process_reliable:
            return pack(LobbyVisual(reason="process_unobserved", frame_age_sec=capture_age))
        window_reason = self._party_window_reason()
        if image is None and not window_reason:
            window_reason = "no_frame"
        blocked = {
            "visibility_unknown", "client_unavailable", "capture_unsupported",
            "capture_failed", "scale_mismatch",
        }
        if window_reason in blocked:
            width = int(image.size[0]) if image is not None else 0
            height = int(image.size[1]) if image is not None else 0
            return pack(LobbyVisual(
                reason=window_reason, frame_age_sec=capture_age, process_token=process_token,
                width=width, height=height,
            ))
        try:
            visual = read_lobby_visual(
                image, frame_age_sec=capture_age, process_token=process_token,
                previous_token=previous, window_reason=window_reason,
            )
        except Exception as exc:
            self.log(f"fleet: lobby visual failed: {exc}")
            visual = LobbyVisual(reason="classifier_failed", frame_age_sec=capture_age, process_token=process_token)
        return pack(visual)

    def start_invite_watch(self) -> None:
        """Start the passive watch only when CS2_INVITE_SENSOR_ENABLED is set."""
        from modules.fleet_agent.invite_capture import capture_cs2_client, read_cs2_identity
        from modules.fleet_agent.invite_watch import InviteWatch, watch_settings
        settings = watch_settings()
        if not settings.enabled:
            return
        if self._invite_watch is not None and self._invite_watch.active:
            return
        self._invite_watch = InviteWatch(
            agent_id=self.agent_id, computer=self.computer, log_dir=self.shots, settings=settings,
            grab=capture_cs2_client, identity=read_cs2_identity, clock=self.clock,
            capture_lock=self._capture_lock,
        )
        self._invite_watch.start()

    def stop_invite_watch(self) -> None:
        watch = self._invite_watch
        self._invite_watch = None
        if watch is not None:
            watch.stop()

    def _grab(self):
        watched = self._invite_watch is not None and self._invite_watch.active
        if watched and not self._capture_lock.acquire(blocking=False):
            return None
        try:
            return self._grab_body()
        finally:
            if watched:
                self._capture_lock.release()

    def _grab_body(self):
        if self._capture is not None:
            return self._capture()
        import sys
        if sys.platform != "win32":
            return None
        from modules.ui_nav.capture import capture_client
        from modules.ui_nav.window import find_cs2_hwnd
        try:
            hwnd = find_cs2_hwnd()
        except Exception:
            return None
        return capture_client(hwnd, skip_focus=True)

    def _shot(self, tag: str, image=None) -> str:
        try:
            from datetime import datetime, timezone
            img = image if image is not None else self._grab()
            if img is None:
                return ""
            path = self.shots / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{tag}.png"
            img.save(path)
            self._rotate_shots()
            return str(path)
        except Exception:
            return ""

    def _rotate_shots(self, keep: int = 40) -> None:
        files = sorted(self.shots.glob("*.png"), key=lambda p: p.stat().st_mtime)
        for old in files[:-keep]:
            try:
                old.unlink()
            except OSError:
                pass

    # ----- lease / worker ------------------------------------------------------------
    def set_gameplay(self, attempt_id: str, generation: int = 0) -> None:
        with self._lock:
            current = getattr(self, "_lease_generation", 0)
            if generation > 0 and generation < current:
                return
            if generation > 0:
                self._lease_generation = generation
            self._lease = attempt_id
            if attempt_id:
                if not self.inputs.grant_gameplay(attempt_id):
                    self.log("fleet: gameplay lease refused — UI still owns inputs")
                    return
                self.admission.write_text(json.dumps({
                    "attempt_id": attempt_id, "expires_at": time.time() + LEASE_TTL_SEC,
                }), encoding="utf-8")
            else:
                self.inputs.revoke_gameplay()
                if self.admission.is_file():
                    self.admission.write_text(json.dumps({
                        "attempt_id": "", "expires_at": 0,
                    }), encoding="utf-8")
                from modules.combat import csgobot_ai
                if csgobot_ai._PROCESS is not None:
                    csgobot_ai.stop_ai()

    def prepare_identity_assignment(self, steam_id64: str) -> None:
        from core.wingman_fleet.accounts import parse_steam_id64
        self._pending_identity = parse_steam_id64(steam_id64)

    def apply_identity_assignment(self, steam_id64: str) -> None:
        """Install the expected id. Calling this does not prove the account is signed in."""
        from core.wingman_fleet.accounts import parse_steam_id64
        steam_id64 = parse_steam_id64(steam_id64)
        with self._lock:
            if self._lease:
                raise RuntimeError("identity cannot change while gameplay is leased")
            pending = getattr(self, "_pending_identity", "")
            if pending and pending != steam_id64:
                raise RuntimeError("pending identity does not match the committed id")
            self.expected = steam_id64
            self._pending_identity = ""

    def verify_active_identity(self):
        return self.measure_identity()

    def clear_inactive_assignment(self) -> None:
        with self._lock:
            if self._lease:
                raise RuntimeError("identity cannot be cleared while gameplay is leased")
            self.expected = ""
            self._pending_identity = ""

    def safe_stop(self, reason: str) -> None:
        self.log(f"fleet: safe_stop ({reason})")
        self._clear_status()
        self.stop_file.write_text(reason, encoding="utf-8")
        self.set_gameplay("")
        self.inputs.release_all()
        try:
            from modules.combat import csgobot_ai
            csgobot_ai.stop_ai()
        except Exception:
            _log.exception("stop_ai")
        try:
            from modules.ui_nav.actions import release_all_inputs
            release_all_inputs()
        except Exception:
            pass

    # ----- commands ------------------------------------------------------------------
    def execute(self, cmd: Command, ctx: ExecContext) -> CommandResult:
        if ctx.cancel.is_set() and cmd.type not in (CommandType.SAFE_STOP, CommandType.STOP_GAMEPLAY):
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "cancelled")
        if cmd.type is CommandType.START_SEARCH:
            self._clear_status()
        if cmd.type is CommandType.START_GAMEPLAY:
            return self._start_gameplay(cmd, ctx)
        if cmd.type is CommandType.STOP_GAMEPLAY:
            self.set_gameplay("")
            return CommandResult(cmd.command_id, ResultStatus.COMPLETED)
        if cmd.type is CommandType.SAFE_STOP:
            self.safe_stop("command")
            if cmd.params.get("cancel_search") is True:
                # The stop latch remains set. Only this bounded cleanup may click
                # Cancel, and only when a fresh observation actually sees search.
                obs = self.observe()
                if obs.screen is Screen.SEARCHING:
                    cleanup = ExecContext(threading.Event(), ctx.coordinator_time, lambda: "")
                    return self._click_seq(cmd, cleanup, ["cancel_search"])
            return CommandResult(cmd.command_id, ResultStatus.COMPLETED)
        if cmd.type is CommandType.PREFLIGHT:
            ok, failures = Preflight.summary(self.preflight.run(force=True))
            return CommandResult(cmd.command_id,
                                 ResultStatus.COMPLETED if ok else ResultStatus.FAILED,
                                 "" if ok else Reason.PREFLIGHT_FAILED.value, "; ".join(failures))
        if cmd.type is CommandType.PROBE_MATCH:
            return self._probe(cmd, ctx)
        if cmd.type is CommandType.SCREENSHOT:
            path = self._shot("operator")
            if not path:
                return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CAPTURE_STALE.value, "no image")
            return CommandResult(cmd.command_id, ResultStatus.COMPLETED, "", path)
        if cmd.type is CommandType.RESTART_CS2:
            return self._restart(cmd, ctx, steam=False)
        if cmd.type is CommandType.RESTART_STEAM:
            return self._restart(cmd, ctx, steam=True)
        return self._ui(cmd, ctx)

    def _start_gameplay(self, cmd: Command, ctx: ExecContext) -> CommandResult:
        attempt = str(cmd.params.get("attempt_id", ""))
        if not attempt or ctx.gameplay_attempt() != attempt:
            return CommandResult(cmd.command_id, ResultStatus.REJECTED, Reason.GAMEPLAY_NOT_ADMITTED.value,
                                 f"lease={ctx.gameplay_attempt()!r}")
        obs = self.observe()
        if obs.identity is Identity.MISMATCH:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.ACCOUNT_MISMATCH.value, obs.steam_id64)
        if obs.screen is not Screen.IN_MATCH or not obs.gsi.fresh:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.GAMEPLAY_NOT_ADMITTED.value,
                                 obs.screen.value)
        if obs.gsi.map_id != "de_inferno" or obs.gsi.mode != "scrimcomp2v2":
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.MATCH_MISMATCH.value,
                                 f"{obs.gsi.mode}/{obs.gsi.map_id}")
        from modules.combat import csgobot_ai
        from modules.wingman.setup import prepare
        path, changed = prepare(self.config)
        if changed:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.PREFLIGHT_FAILED.value,
                                 "GSI cfg changed — restart CS2")
        self.stop_file.unlink(missing_ok=True)
        self.set_gameplay(attempt)
        ctx_ai = {
            "config": self.config, "login": self.agent_id, "session_id": f"fleet-{self.agent_id}",
            "wingman_gsi_path": str(path), "fleet_admission_file": str(self.admission),
            "fleet_stop_file": str(self.stop_file), "fleet_attempt_id": attempt,
            "stop_requested": False, "emit": lambda *a, **k: None,
        }
        self._worker_exit = ""
        ok = csgobot_ai.start_ai(ctx_ai)
        if ctx.cancel.is_set() or ctx.gameplay_attempt() != attempt:
            self._worker_exit = "stopped"
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "gameplay stopped")
        if not ok:
            self._worker_exit = "worker_failed"
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.WORKER_FAILED.value, "start_ai")
        self._worker_exit = "match_finished"
        return CommandResult(cmd.command_id, ResultStatus.COMPLETED, "", attempt)

    def _clear_status(self) -> None:
        with self._lock:
            self._status_proof = None
            self._last_fp = None
            self._status_scope = ("", "")
            self._status_generation += 1

    def _probe(self, cmd: Command, ctx: ExecContext | None = None) -> CommandResult:
        obs = self.observe()
        scope = (cmd.run_id, str(cmd.params.get("attempt_id") or ""))
        if (ctx is None or not all(scope) or not getattr(obs, "cs2_running", False)
                or obs.screen is not Screen.IN_MATCH or not obs.gsi.fresh
                or obs.identity not in _PROOF_IDENTITY):
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.MATCH_PROOF_UNAVAILABLE.value,
                                 "UNVERIFIED: no current match/process/attempt")
        self._clear_status()
        with self._lock:
            binding, generation = self._status_binding, self._status_generation
            self._status_scope = scope
        try:
            from modules.ui_nav.cs2_console import run_cs2_console_commands
            from modules.ui_nav.window import find_cs2_hwnd
            import win32process
            if not binding:
                raise StatusUnavailable("UNVERIFIED: CS2 instance unavailable")
            with self.inputs.ui("probe_match"):
                hwnd = find_cs2_hwnd()
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                instance = cs2_instance(pid)
                if instance is None or instance.token != binding[0]:
                    raise StatusUnavailable("UNVERIFIED: CS2 window/process changed")
                # .../game/bin/win64/cs2.exe -> .../game/csgo
                game_dir = instance.exe.parents[2] / "csgo"
                fp, captured_at = capture_status(
                    game_dir, lambda *lines: run_cs2_console_commands(hwnd, *lines, cancelled=ctx.cancel.is_set),
                    cancelled=ctx.cancel.is_set, clock=self.clock,
                )
            # Re-observe after closing the console; GSI/CS2 may have changed
            # while the command was executing. Never resurrect proof after STOP.
            self.observe()
            with self._lock:
                if (ctx.cancel.is_set() or generation != self._status_generation
                        or binding != self._status_binding or scope != self._status_scope):
                    raise StatusUnavailable("UNVERIFIED: match/process changed or cancelled")
                proof = StatusProof(fp, captured_at, binding, scope)
                if proof.current(binding, scope, self.clock()) is None:
                    raise StatusUnavailable("UNVERIFIED: status expired")
                self._status_proof = proof
            return CommandResult(cmd.command_id, ResultStatus.COMPLETED, "", fp.server_token,
                                 {"server": fp.server_token})
        except (StatusUnavailable, InputBusy, UiNavError, OSError, RuntimeError, ValueError) as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.MATCH_PROOF_UNAVAILABLE.value,
                                 str(exc))

    def _restart(self, cmd: Command, ctx: ExecContext, *, steam: bool) -> CommandResult:
        self.safe_stop("restart")
        if ctx.cancel.is_set():
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "cancelled")
        try:
            from modules.launcher import cleanup, cs2, steam as steam_mod
            if steam:
                cleanup.kill_all()
                steam_mod.launch_steam(self.config)
            else:
                cleanup.kill_cs2()
            cs2.launch_cs2(self.config)
        except Exception as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, repr(exc))
        deadline = self.clock() + 90.0
        while self.clock() < deadline:
            if ctx.cancel.is_set():
                return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "cancelled")
            if steam_running() and cs2_running():
                return CommandResult(cmd.command_id, ResultStatus.COMPLETED)
            time.sleep(1.0)
        if ctx.cancel.is_set():
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "cancelled")
        return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CS2_NOT_RUNNING.value, "timeout")

    def _ui(self, cmd: Command, ctx: ExecContext) -> CommandResult:
        if cmd.type is CommandType.START_SEARCH and cmd.params.get("leader_search") is True:
            return self._leader_go(cmd, ctx)
        if cmd.type is CommandType.CANCEL_SEARCH and cmd.params.get("operation_id"):
            return self._click_seq(cmd, ctx, ["cancel_search"])
        if not self.observer.calibrated:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CALIBRATION_MISSING.value,
                                 "wingman_fleet.yaml")
        obs = self.observe()
        if obs.identity is Identity.MISMATCH:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.ACCOUNT_MISMATCH.value, obs.steam_id64)
        if obs.screen is Screen.UNKNOWN:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.UNKNOWN_SCREEN.value,
                                 self._shot(cmd.type.value))
        if cmd.type is CommandType.SEND_FRIEND_REQUEST:
            target = str(cmd.params.get("steam_id64", ""))
            if target and target in self._friends:
                return CommandResult(cmd.command_id, ResultStatus.ALREADY_APPLIED)
            code = str(cmd.params.get("friend_code", ""))
            result = self._click_seq(cmd, ctx, ["add_friend", "friend_code_field", "send_friend"],
                                     paste=code)
            if result.succeeded and target:
                self._friends = frozenset(self._friends | {target})
            return result
        if cmd.type is CommandType.LEAVE_LOBBY:
            return self._click_seq(cmd, ctx, ["leave_lobby"])
        if cmd.type is CommandType.CREATE_LOBBY:
            return CommandResult(
                cmd.command_id, ResultStatus.REJECTED, Reason.COMMAND_FAILED.value,
                "create_lobby runs on the agent service, not the match click path",
            )
        if cmd.type is CommandType.CONFIGURE_LOBBY:
            return self._click_seq(cmd, ctx, ["play", "mode_wingman", "map_inferno"])
        if cmd.type is CommandType.INVITE:
            return self._party_invite(cmd, ctx, obs)
        if cmd.type is CommandType.ACCEPT_INVITE:
            return self._party_accept(cmd, ctx, obs)
        if cmd.type is CommandType.START_SEARCH:
            start_at = float(cmd.params.get("start_at_coordinator", 0) or 0)
            while start_at and ctx.coordinator_time() < start_at - 0.02:
                if ctx.cancel.is_set():
                    return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value)
                time.sleep(0.02)
            if cmd.params.get("single_cycle") is True:
                if start_at <= 0 or ctx.coordinator_time() - start_at > 0.5:
                    return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.SEARCH_DESYNC.value,
                                         "пропущено время синхронного старта")
                current = self.observe()
                from modules.fleet_agent.lobby_coords import INFERNO, map_checked, wingman_tab_selected
                from modules.ui_nav.menu_labels import start_button_available
                image = self._last_image
                if (current.screen not in MENU_SCREENS or current.capture_age_sec > 2
                        or self._party_window_reason() or current.identity is Identity.MISMATCH
                        or wingman_tab_selected(image) is not True or map_checked(image, INFERNO) is not True
                        or not start_button_available(image)):
                    return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.LOBBY_NOT_CONFIGURED.value,
                                         "Wingman / Inferno и кнопка начала не подтверждены")
                if ctx.coordinator_time() - start_at > 0.5:
                    return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.SEARCH_DESYNC.value,
                                         "проверка кадра пропустила время синхронного старта")
            return self._click_seq(cmd, ctx, ["start_search"])
        if cmd.type is CommandType.CANCEL_SEARCH:
            return self._click_seq(cmd, ctx, ["cancel_search"])
        if cmd.type is CommandType.ACCEPT_MATCH:
            return self._click_seq(cmd, ctx, ["accept_match"])
        if cmd.type is CommandType.LEAVE_MATCH:
            return self._console_or_click(cmd, ctx, "disconnect", ["leave_lobby"])
        if cmd.type is CommandType.RETURN_TO_MENU:
            return self._console_or_click(cmd, ctx, "disconnect", ["leave_lobby"])
        if cmd.type is CommandType.RECONNECT_MATCH:
            return self._console_or_click(cmd, ctx, "retry", ["play"])
        return CommandResult(cmd.command_id, ResultStatus.REJECTED, Reason.COMMAND_FAILED.value, cmd.type.value)

    def _party_invite(self, cmd: Command, ctx: ExecContext, obs: Observation) -> CommandResult:
        started = self.clock()
        self._diag(cmd, "invite", "menu_with_code_search", obs.screen.value, "INVITE_REQUESTED", "", started)
        if cmd.command_id in self._finished_commands:
            return CommandResult(cmd.command_id, ResultStatus.ALREADY_APPLIED, Reason.OK.value,
                                 "команда с этим command_id уже исполнялась")
        from modules.fleet_agent.observe import party_ui_verified
        action = decide_party_invite(
            obs, dict(cmd.params), local_steam=self.expected, window_ok=self._window_ok(),
            input_busy=self.inputs.owner.value != "none", cancelled=ctx.cancel.is_set(),
            ui_verified=party_ui_verified(self.observer.spec), already=False,
            search=None if not ctx.cancel.is_set() else {"during": True},
        )
        self._finished_commands.add(cmd.command_id)
        return self._finish_party(cmd, ctx, obs, action, started)

    def _party_accept(self, cmd: Command, ctx: ExecContext, obs: Observation) -> CommandResult:
        started = self.clock()
        self._diag(cmd, "accept_invite", "observed_invite", obs.invite_from or "нет приглашения",
                   "INVITE_REQUESTED", "", started)
        if cmd.command_id in self._finished_commands:
            return CommandResult(cmd.command_id, ResultStatus.ALREADY_APPLIED, Reason.OK.value,
                                 "приглашение уже обработано")
        from modules.fleet_agent.observe import party_ui_verified
        action = decide_accept_invite(
            obs, dict(cmd.params), local_steam=self.expected, window_ok=self._window_ok(),
            input_busy=self.inputs.owner.value != "none", cancelled=ctx.cancel.is_set(),
            ui_verified=party_ui_verified(self.observer.spec), already=False, lobby_changed=False,
        )
        self._finished_commands.add(cmd.command_id)
        return self._finish_party(cmd, ctx, obs, action, started)

    def _finish_party(self, cmd: Command, ctx: ExecContext, obs: Observation, action: PartyAction,
                      started: float) -> CommandResult:
        self._diag(cmd, cmd.type.value, action.event, obs.screen.value, action.event, action.reason, started)
        self.log(f"{self.agent_id}: {action.detail}")
        if action.clicks:
            missing = [name for name in action.clicks if self.observer.click_point(name) is None]
            if missing:
                self._shot(cmd.type.value)
                return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CALIBRATION_MISSING.value,
                                     "нет проверенных координат: " + ", ".join(missing))
            result = self._click_seq(cmd, ctx, list(action.clicks), paste=action.paste)
            result = CommandResult(cmd.command_id, ResultStatus.UNCONFIRMED, Reason.EFFECT_UNCONFIRMED.value,
                                   action.detail or result.detail)
            return result
        if action.status is not ResultStatus.ALREADY_APPLIED:
            self._shot(cmd.type.value)
        return CommandResult(cmd.command_id, action.status, action.reason, action.detail)

    def _window_ok(self) -> bool:
        try:
            from modules.ui_nav.window import find_cs2_hwnd
            return bool(find_cs2_hwnd())
        except Exception:
            return False

    def _note_invite(self, sight: InviteSight, image) -> None:
        """One diagnostic line per new invite state. No clicks and no Steam secrets."""
        age = None if sight.observed_age_sec == float("inf") else round(sight.observed_age_sec, 3)
        payload = {
            "agent_id": self.agent_id,
            "assigned_steam_id64": sight.assigned_steam_id64,
            "local_steam_id64": sight.local_steam_id64,
            "process_token": sight.process_token,
            "session_id": sight.session_id,
            "observed_age_sec": age,
            "source": sight.source,
            "source_ok": sight.source_ok,
            "status": sight.status.value,
            "event": sight.event,
            "sender_name": sight.sender_name,
            "sender_steam_id64": sight.sender_steam_id64,
        }
        if image is not None:
            payload["frame"] = self._shot("invite_obs", image)
        try:
            with (self.shots / "invite_observations.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            return

    def _diag(self, cmd: Command, action: str, expected: str, observed: str, event: str, reason: str,
              started: float) -> None:
        payload = {
            "run_id": cmd.run_id, "pair_id": cmd.pair_id, "agent_id": self.agent_id,
            "command_id": cmd.command_id, "action": action, "expected_state": expected,
            "observed_state": observed, "result_status": event, "reason": reason,
            "duration": round(self.clock() - started, 3),
        }
        try:
            with (self.shots / "diagnostics.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            return

    def _leader_go(self, cmd: Command, ctx: ExecContext) -> CommandResult:
        """One Esc at T-500 ms, then one click on the green GO button at T."""
        if not self.observer.calibrated:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CALIBRATION_MISSING.value,
                                 "wingman_fleet.yaml")
        try:
            start_at = float(cmd.params.get("start_at_coordinator") or 0)
        except (TypeError, ValueError):
            start_at = 0.0
        if start_at <= 0:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value,
                                 "нет времени клика")
        esc_at = start_at - 0.5
        if ctx.coordinator_time() >= esc_at:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.SEARCH_DESYNC.value,
                                 "команда пришла после времени Esc")
        supervisor = getattr(self, "inputs", None)
        try:
            if supervisor is None:
                return self._leader_go_body(cmd, ctx, esc_at, start_at)
            with supervisor.ui("leader_search"):
                return self._leader_go_body(cmd, ctx, esc_at, start_at)
        except InputBusy as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.INPUT_BUSY.value, str(exc))
        except Exception as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, repr(exc))

    def _leader_go_body(self, cmd: Command, ctx: ExecContext, esc_at: float, start_at: float) -> CommandResult:
        if not self._wait_until(ctx, esc_at):
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "отменено до клика")
        if not self._press_one_escape():
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, "Esc не отправлен")
        if ctx.cancel.is_set() or not self._wait_until(ctx, start_at):
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "отменено до клика")
        if not self._green_button_ready():
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value,
                                 "кнопка ИГРАТЬ не подтверждена")
        if ctx.cancel.is_set():
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "отменено до клика")
        point = self.observer.click_point("start_search")
        if point is None:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CALIBRATION_MISSING.value, "start_search")
        if not self._click_start_search(point):
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, "клик не отправлен")
        return CommandResult(
            cmd.command_id, ResultStatus.COMPLETED, "", "click_sent",
            {"point": "start_search", "x": point[0], "y": point[1]},
        )

    def _wait_until(self, ctx: ExecContext, when: float) -> bool:
        while ctx.coordinator_time() < when - 0.02:
            if ctx.cancel.is_set():
                return False
            time.sleep(min(0.05, max(0.0, when - ctx.coordinator_time())))
        return not ctx.cancel.is_set()

    def _press_one_escape(self) -> bool:
        from modules.ui_nav.actions import press_escape
        from modules.ui_nav.window import find_cs2_hwnd
        press_escape(find_cs2_hwnd())
        return True

    def _green_button_ready(self) -> bool:
        from modules.ui_nav.menu_labels import start_button_available
        image = self._grab()
        self._last_image = image
        return bool(image is not None and start_button_available(image))

    def _click_start_search(self, point: tuple[int, int]) -> bool:
        from modules.ui_nav.actions import click_client
        from modules.ui_nav.coords import Point
        from modules.ui_nav.window import find_cs2_hwnd
        click_client(find_cs2_hwnd(), Point(*point))
        return True

    def _click_seq(self, cmd: Command, ctx: ExecContext, names: list[str], *, paste: str = "") -> CommandResult:
        try:
            from modules.ui_nav.actions import click_client, paste_text
            from modules.ui_nav.coords import Point
            from modules.ui_nav.window import find_cs2_hwnd
        except Exception as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, repr(exc))
        try:
            hwnd = find_cs2_hwnd()
        except Exception as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CS2_NOT_RUNNING.value, str(exc))
        try:
            with self.inputs.ui(cmd.type.value):
                for name in names:
                    if ctx.cancel.is_set():
                        return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value)
                    pt = self.observer.click_point(name)
                    if pt is None:
                        return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.CALIBRATION_MISSING.value, name)
                    click_client(hwnd, Point(*pt))
                    time.sleep(0.25)
                    if paste and name.endswith("field"):
                        paste_text(hwnd, paste)
                        paste = ""
                        time.sleep(0.2)
        except InputBusy as exc:
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.INPUT_BUSY.value, str(exc))
        except Exception as exc:
            self._shot(cmd.type.value)
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.COMMAND_FAILED.value, repr(exc))
        self._shot(f"{cmd.type.value}_after")
        return CommandResult(cmd.command_id, ResultStatus.UNCONFIRMED, Reason.EFFECT_UNCONFIRMED.value,
                             "clicks issued; effect not observed")

    def _console_or_click(self, cmd: Command, ctx: ExecContext, console: str, clicks: list[str]) -> CommandResult:
        if ctx.cancel.is_set():
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "cancelled")
        try:
            from modules.ui_nav.cs2_console import run_cs2_console_commands
            from modules.ui_nav.window import find_cs2_hwnd
            with self.inputs.ui(cmd.type.value):
                run_cs2_console_commands(find_cs2_hwnd(), console)
        except Exception:
            if ctx.cancel.is_set():
                return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "cancelled")
            return self._click_seq(cmd, ctx, clicks)
        if ctx.cancel.is_set():
            return CommandResult(cmd.command_id, ResultStatus.FAILED, Reason.OPERATOR_STOP.value, "cancelled")
        return CommandResult(cmd.command_id, ResultStatus.UNCONFIRMED, Reason.EFFECT_UNCONFIRMED.value, console)
