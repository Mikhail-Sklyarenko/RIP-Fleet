"""One lobby-formation operation for an assigned PC-01 → PC-02 pair.

The CS2 friend code is computed from the follower SteamID64. Pixels do not
prove who a search row is, and a UI hint does not prove who sent an invite.
Live keystrokes run only when the operation was constructed with permission
and the caller passes it again. This module is not on the coordinator tick
and does not call the game.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from core.wingman_fleet.models import (
    AccountProfile, Command, CommandType, Identity, InviteStatus, Observation, steam_id64_ok,
)
from core.wingman_fleet.reasons import Reason
from modules.fleet_agent.cs2_friend_code import decode_cs2_friend_code, encode_cs2_friend_code
from modules.fleet_agent.live import decide_accept_invite, decide_party_invite
from modules.fleet_agent.observe import TRUSTED_INVITE_SOURCES
from modules.fleet_agent.search_watch import (
    SEARCH_RESULT_VISIBLE, TARGET_IDENTITY_UNCONFIRMED, TARGET_IDENTITY_VERIFIED,
    TARGET_MISMATCH, TRUSTED_SEARCH_IDENTITY_SOURCES,
)

_PROOF_IDENTITY = frozenset({Identity.STEAM_LOCAL, Identity.GSI})
_VISUAL_TTL_SEC = 2.0
_SINGLE_RESULT = frozenset({
    SEARCH_RESULT_VISIBLE, TARGET_IDENTITY_UNCONFIRMED, TARGET_IDENTITY_VERIFIED, TARGET_MISMATCH,
})
_TYPE_STEPS = (
    "detect_cs2_window",
    "open_friend_code_search",
    "locate_input",
    "clear_input",
    "enter_assigned_code",
)
_RESULT_STEPS = (
    "wait_for_search",
    "confirm_single_result",
    "open_profile_card",
    "locate_invite_button",
)


class LobbyStep(str, Enum):
    IDLE = "idle"
    ACCOUNT_SELECTED = "account_selected"
    CODE_RESOLVED = "code_resolved"
    SEARCH_COMPLETED = "search_completed"
    INVITE_SENT = "invite_sent"
    INVITE_RECEIVED = "invite_received"
    INVITE_ACCEPTED = "invite_accepted"
    PARTY_VISUAL_2OF2 = "party_visual_2of2"
    PAIR_READY = "pair_ready"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"


_TERMINAL = frozenset({
    LobbyStep.PAIR_READY, LobbyStep.CANCELLED, LobbyStep.TIMED_OUT, LobbyStep.STOPPED,
})


@dataclass(frozen=True)
class SearchAttempt:
    """One finished look at the search the operation itself just submitted."""
    watch_state: str
    reason: str
    capture_usable: bool
    frame_age_sec: float
    process_token: str
    entered_code: str
    operation_id: str
    observed_at: float
    result_count: int
    window_reason: str = ""
    attestation_steam: str = ""
    attestation_source: str = ""
    attestation_ok: bool = False


@dataclass(frozen=True)
class FormationEvent:
    kind: str
    operation_id: str
    at: float
    detail: str


class LobbyFormation:
    def __init__(self, run_id: str, leader: AccountProfile, follower: AccountProfile, *,
                 timeout_sec: float = 30.0, permit_live_input: bool = False):
        if leader.pair_id != follower.pair_id or leader.agent_id == follower.agent_id:
            raise ValueError("the accounts are not an assigned pair")
        if leader.steam_id64 == follower.steam_id64:
            raise ValueError("the two accounts have the same SteamID64")
        self.run_id = run_id
        self.leader = leader
        self.follower = follower
        self.timeout_sec = timeout_sec
        self.permit_live_input = bool(permit_live_input)
        self.step = LobbyStep.IDLE
        self.reason = ""
        self.detail = ""
        self.cs2_friend_code = ""
        self.party_visual_2of2 = False
        self.pair_ready = False
        self.same_lobby_verified = False
        self.invite_delivery_assumed = False
        self.started_at: float | None = None
        self.code_entered_at: float | None = None
        self.events: list[FormationEvent] = []
        self.performed: list[str] = []
        self.planned_steps = _TYPE_STEPS + _RESULT_STEPS + ("press_invite",)
        self._tokens: dict[str, str] = {}
        self._commands: list[Command] = []
        self._stopped_input = False

    @property
    def pair_id(self) -> str:
        return self.leader.pair_id

    @property
    def operation_id(self) -> str:
        return f"{self.run_id}/{self.pair_id}/lobby/1"

    @property
    def invite_command_id(self) -> str:
        return f"{self.operation_id}/invite"

    @property
    def accept_command_id(self) -> str:
        return f"{self.operation_id}/accept"

    def cancel(self, now: float) -> None:
        if self.step in _TERMINAL and self.step is not LobbyStep.PAIR_READY:
            return
        self.step = LobbyStep.CANCELLED
        self.reason = Reason.OPERATOR_STOP.value
        self.detail = "операция отменена"
        self.pair_ready = False
        self._stopped_input = True
        self.started_at = self.started_at if self.started_at is not None else now

    def safe_stop(self, now: float) -> None:
        if self.step in _TERMINAL and self.step is not LobbyStep.PAIR_READY:
            return
        self.step = LobbyStep.STOPPED
        self.reason = "safe_stop"
        self.detail = "безопасная остановка до следующего действия"
        self.pair_ready = False
        self._stopped_input = True
        self.started_at = self.started_at if self.started_at is not None else now

    def tick(self, now: float, leader_obs: Observation, follower_obs: Observation, *,
             attempt: SearchAttempt | None = None, window_ok: bool = True, ui_verified: bool = False,
             trusted_identity: frozenset[str] | None = None,
             trusted_senders: frozenset[str] | None = None,
             executor: Callable[[str, str], None] | None = None,
             permit_live_input: bool = False) -> None:
        if self.step in {LobbyStep.CANCELLED, LobbyStep.TIMED_OUT, LobbyStep.STOPPED}:
            return
        if self.started_at is None:
            self.started_at = now
            self.step = LobbyStep.ACCOUNT_SELECTED
            self.reason = "account_selected"
            self.detail = "назначенная пара выбрана"
        if self._expired(now) or self._process_changed(leader_obs, follower_obs):
            return
        if not self._identities(leader_obs, follower_obs):
            return
        if self.step is LobbyStep.ACCOUNT_SELECTED:
            self._resolve_code()
        if self.step in _TERMINAL:
            return
        self._type_code(now, leader_obs, window_ok, ui_verified, executor, permit_live_input)
        if self.step in _TERMINAL:
            return
        if attempt is not None and self.step is LobbyStep.CODE_RESOLVED:
            self._consider_search(
                now, attempt, leader_obs, trusted_identity, window_ok, ui_verified, executor, permit_live_input,
            )
        if self.step is LobbyStep.SEARCH_COMPLETED:
            self._consider_invite(
                now, leader_obs, window_ok, ui_verified, executor, permit_live_input,
            )
        if self.step is LobbyStep.INVITE_SENT:
            self._consider_receive(now, follower_obs, trusted_senders, window_ok)
        self.party_visual_2of2 = self._both_visual(leader_obs, follower_obs)
        if self.step is LobbyStep.INVITE_RECEIVED:
            self._consider_accept(now, follower_obs, window_ok, ui_verified)
        self.same_lobby_verified = False
        if self.step is not LobbyStep.PAIR_READY:
            self.pair_ready = False

    def status(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "pair_id": self.pair_id,
            "operation_id": self.operation_id,
            "step": self.step.value,
            "reason": self.reason,
            "detail": self.detail,
            "cs2_friend_code": self.cs2_friend_code,
            "numeric_friend_code": self.follower.friend_code,
            "party_code": self.follower.party_code,
            "party_visual_2of2": self.party_visual_2of2,
            "pair_ready": False,
            "same_lobby_verified": False,
            "invite_delivery_assumed": False,
            "permit_live_input": self.permit_live_input,
            "performed": list(self.performed),
            "planned_steps": list(self.planned_steps),
            "commands": [command.command_id for command in self._commands],
            "events": [event.kind for event in self.events],
        }

    def _resolve_code(self) -> None:
        code = encode_cs2_friend_code(self.follower.steam_id64)
        if not code or decode_cs2_friend_code(code) != self.follower.steam_id64:
            self._stop("friend_code_unresolved", "игровой код друга не вычисляется из SteamID64")
            return
        if code == self.follower.party_code or code == self.follower.friend_code:
            self._stop("friend_code_unresolved", "игровой код совпал с другим полем назначения")
            return
        self.cs2_friend_code = code
        self.step = LobbyStep.CODE_RESOLVED
        self.reason = "code_resolved"
        self.detail = "игровой код друга вычислен из SteamID64 назначенного аккаунта"

    def _type_code(self, now: float, leader_obs: Observation, window_ok: bool, ui_verified: bool,
                   executor: Callable[[str, str], None] | None, permit_live_input: bool) -> None:
        if self.step is not LobbyStep.CODE_RESOLVED or self.code_entered_at is not None or self._stopped_input:
            return
        if not self._input_allowed(window_ok, ui_verified, executor, permit_live_input, leader_obs):
            return
        for step in _TYPE_STEPS:
            text = self.cs2_friend_code if step == "enter_assigned_code" else ""
            if not self._perform(executor, step, text):
                return
        self.code_entered_at = now

    def _consider_search(self, now: float, attempt: SearchAttempt, leader_obs: Observation,
                         trusted_identity: frozenset[str] | None, window_ok: bool, ui_verified: bool,
                         executor: Callable[[str, str], None] | None, permit_live_input: bool) -> None:
        if self.code_entered_at is None:
            self.reason = "code_not_entered"
            self.detail = "эта операция ещё не ввела код назначенного аккаунта"
            return
        if attempt.operation_id != self.operation_id or attempt.observed_at < self.code_entered_at:
            self._stop("stale_search_result", "результат относится к другому или прежнему поиску")
            return
        if attempt.window_reason in {"window_occluded", "window_minimized", "window_hidden", "window_missing"}:
            self._stop(attempt.window_reason, "окно поиска недоступно")
            return
        if not attempt.capture_usable or attempt.frame_age_sec > _VISUAL_TTL_SEC:
            self._stop(Reason.CAPTURE_STALE.value, "кадр поиска отсутствует или устарел")
            return
        token = self._tokens.get(leader_obs.agent_id, "")
        if not attempt.process_token or attempt.process_token != token:
            self._stop("process_unobserved", "кадр поиска не относится к текущему процессу CS2")
            return
        decoded = decode_cs2_friend_code(attempt.entered_code)
        if decoded != self.follower.steam_id64 or attempt.entered_code != self.cs2_friend_code:
            self._stop("friend_code_mismatch", "в поле поиска код не назначенного аккаунта")
            return
        if attempt.result_count <= 0:
            self._stop(Reason.SEARCH_EMPTY.value, "поиск по коду ничего не нашёл")
            return
        if attempt.result_count != 1 or attempt.watch_state not in _SINGLE_RESULT:
            self._stop(Reason.TARGET_UNCONFIRMED.value, "поиск вернул не один результат")
            return
        trusted = TRUSTED_SEARCH_IDENTITY_SOURCES if trusted_identity is None else trusted_identity
        source_ok = attempt.attestation_ok and attempt.attestation_source in trusted
        if source_ok and attempt.attestation_steam != self.follower.steam_id64:
            self._stop(Reason.TARGET_UNCONFIRMED.value, "доверенный источник назвал другой SteamID64")
            return
        if not (source_ok and attempt.attestation_steam == self.follower.steam_id64
                and steam_id64_ok(attempt.attestation_steam)):
            self.reason = Reason.TARGET_UNCONFIRMED.value
            self.detail = "один профиль виден, но SteamID64 не подтверждён"
            self.pair_ready = False
            return
        if not self._input_allowed(window_ok, ui_verified, executor, permit_live_input, leader_obs):
            return
        for step_name in _RESULT_STEPS:
            if not self._perform(executor, step_name, ""):
                return
        self.step = LobbyStep.SEARCH_COMPLETED
        self.reason = "search_completed"
        self.detail = "один результат связан с SteamID64 назначенного аккаунта"

    def _consider_invite(self, now: float, leader_obs: Observation, window_ok: bool, ui_verified: bool,
                         executor: Callable[[str, str], None] | None, permit_live_input: bool) -> None:
        if any(command.command_id == self.invite_command_id for command in self._commands):
            return
        action = decide_party_invite(
            leader_obs, self._paste_params(), local_steam=self.leader.steam_id64,
            window_ok=window_ok, input_busy=leader_obs.input_owner not in {"", "none"},
            cancelled=False, ui_verified=ui_verified, already=False,
            search={"steam_id64": self.follower.steam_id64, "empty": False, "ambiguous": False},
        )
        if not action.clicks or action.reason != Reason.EFFECT_UNCONFIRMED.value:
            self._stop(action.reason, action.detail)
            return
        command = Command(
            self.invite_command_id, self.run_id, self.leader.agent_id, CommandType.INVITE,
            {
                "steam_id64": self.follower.steam_id64,
                "cs2_friend_code": self.cs2_friend_code,
                "expected_cs2_friend_code": self.cs2_friend_code,
                "invite_method": "cs2_friend_code",
            },
            self.pair_id, 1, self.timeout_sec, self.started_at or now,
        )
        self._commands.append(command)
        if not self._input_allowed(window_ok, ui_verified, executor, permit_live_input, leader_obs):
            self.events.append(FormationEvent("invite_withheld", self.operation_id, now, action.detail))
            self.reason = "live_input_not_permitted"
            self.detail = "отправка подготовлена и не выполнена: нет отдельного разрешения"
            return
        if not self._perform(executor, "press_invite", ""):
            return
        self.events.append(FormationEvent("invite_issued", self.operation_id, now, action.detail))
        self.step = LobbyStep.INVITE_SENT
        self.reason = Reason.EFFECT_UNCONFIRMED.value
        self.detail = "кнопка приглашения нажата один раз; доставка не подтверждена"
        self.invite_delivery_assumed = False

    def _consider_receive(self, now: float, follower_obs: Observation,
                          trusted_senders: frozenset[str] | None, window_ok: bool) -> None:
        sight = follower_obs.invite
        trusted = TRUSTED_INVITE_SOURCES if trusted_senders is None else trusted_senders
        if sight.status is InviteStatus.UI_HINT or (sight.sender_name and not sight.verified_sender):
            self.reason = Reason.INVITE_NOT_RECEIVED.value
            self.detail = "UI_HINT или имя не подтверждают отправителя"
            return
        sender = sight.verified_sender
        if not sender or sight.source not in trusted or not sight.source_ok or sender != self.leader.steam_id64:
            self.reason = "sender_unconfirmed"
            self.detail = "нет доверенного подтверждения, что приглашение от PC-01"
            return
        if follower_obs.invite_from != sender:
            self.reason = Reason.TARGET_UNCONFIRMED.value
            self.detail = "наблюдение отправителя не сходится"
            return
        self.step = LobbyStep.INVITE_RECEIVED
        self.reason = "invite_received"
        self.detail = "PC-02 получил приглашение от назначенного аккаунта PC-01"
        self.events.append(FormationEvent("invite_received", self.operation_id, now, self.detail))

    def _consider_accept(self, now: float, follower_obs: Observation, window_ok: bool,
                         ui_verified: bool) -> None:
        action = decide_accept_invite(
            follower_obs, {"steam_id64": self.leader.steam_id64}, local_steam=self.follower.steam_id64,
            window_ok=window_ok, input_busy=follower_obs.input_owner not in {"", "none"},
            cancelled=False, ui_verified=ui_verified, already=False, lobby_changed=False,
        )
        self.events.append(FormationEvent("accept_blocked", self.accept_command_id, now, action.detail))
        self.reason = action.reason or "accept_not_authorized"
        self.detail = action.detail or "принятие заблокировано"
        if action.clicks:
            self._stop("accept_bypass_refused", "принятие вернуло клик вопреки текущему запрету")
        self.pair_ready = False
        self.same_lobby_verified = False

    def _input_allowed(self, window_ok: bool, ui_verified: bool,
                       executor: Callable[[str, str], None] | None, permit_live_input: bool,
                       leader_obs: Observation) -> bool:
        if self._stopped_input:
            return False
        if not (self.permit_live_input and permit_live_input):
            self.reason = "live_input_not_permitted"
            self.detail = "живой ввод выключен"
            return False
        if not ui_verified:
            self.reason = Reason.CALIBRATION_MISSING.value
            self.detail = "интерфейс поиска по коду не откалиброван"
            return False
        if executor is None or not window_ok or not leader_obs.cs2_running:
            self.reason = Reason.CS2_NOT_RUNNING.value
            self.detail = "нет окна CS2 или исполнителя ввода"
            return False
        if leader_obs.input_owner not in {"", "none"}:
            self.reason = Reason.INPUT_BUSY.value
            self.detail = "ввод занят"
            return False
        return True

    def _perform(self, executor: Callable[[str, str], None] | None, step: str, text: str) -> bool:
        try:
            if executor is not None:
                executor(step, text)
        except Exception:
            self._stop(Reason.COMMAND_FAILED.value, f"шаг {step} не выполнен; повторный клик запрещён")
            self._stopped_input = True
            return False
        self.performed.append(step)
        return True

    def _identities(self, leader_obs: Observation, follower_obs: Observation) -> bool:
        for obs, account in ((leader_obs, self.leader), (follower_obs, self.follower)):
            if obs.agent_id != account.agent_id or obs.steam_id64 != account.steam_id64:
                self._stop(Reason.ACCOUNT_MISMATCH.value, f"{account.agent_id}: активен другой аккаунт")
                return False
            if obs.identity not in _PROOF_IDENTITY:
                self.step = LobbyStep.BLOCKED
                self.reason = Reason.IDENTITY_UNCONFIRMED.value
                self.detail = f"{account.agent_id}: SteamID64 не подтверждён"
                self.pair_ready = False
                return False
        return True

    def _token(self, obs: Observation) -> str:
        visual = str(getattr(obs.lobby_visual, "process_token", "") or "")
        return visual or str(obs.invite.process_token or "")

    def _process_changed(self, leader_obs: Observation, follower_obs: Observation) -> bool:
        for obs in (leader_obs, follower_obs):
            token = self._token(obs)
            previous = self._tokens.get(obs.agent_id, "")
            if token and previous and token != previous:
                self._stop("process_changed", f"{obs.agent_id}: процесс CS2 сменился")
                return True
            if token and not previous:
                self._tokens[obs.agent_id] = token
        return False

    def _visual_two(self, obs: Observation) -> bool:
        visual = obs.lobby_visual
        if visual is None or visual.state != "PARTY_TWO_VISIBLE" or visual.member_count != 2:
            return False
        if visual.capture_usable is not True or visual.frame_age_sec > _VISUAL_TTL_SEC:
            return False
        token = str(visual.process_token or "")
        return bool(token) and token == self._tokens.get(obs.agent_id, "")

    def _both_visual(self, leader_obs: Observation, follower_obs: Observation) -> bool:
        return self._visual_two(leader_obs) and self._visual_two(follower_obs)

    def _paste_params(self) -> dict[str, str]:
        # The existing invite gate pastes this text. It is the CS2 friend code,
        # kept out of AccountProfile.party_code and out of the stored command.
        return {
            "steam_id64": self.follower.steam_id64,
            "party_code": self.cs2_friend_code,
            "expected_party_code": self.cs2_friend_code,
        }

    def _expired(self, now: float) -> bool:
        if self.started_at is None or now - self.started_at <= self.timeout_sec:
            return False
        self.step = LobbyStep.TIMED_OUT
        self.reason = Reason.COMMAND_TIMEOUT.value
        self.detail = "время операции истекло"
        self.pair_ready = False
        self._stopped_input = True
        return True

    def _stop(self, reason: str, detail: str) -> None:
        self.step = LobbyStep.STOPPED
        self.reason = reason
        self.detail = detail
        self.pair_ready = False
        self._stopped_input = True
