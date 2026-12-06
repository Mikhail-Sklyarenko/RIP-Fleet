"""Dry-run controller for one assigned PC-01 → PC-02 pair.

This machine records the order of a future invite. It does not click, does not
calibrate the client, and does not turn a visual hint into a shared lobby.
PAIR_READY requires the whole sequence. Two party-panel hints alone are only
PAIR_VISUAL_2OF2.

A synthetic fixture is accepted only when the caller marks it synthetic. It is
never stored as a trusted invite source and never sets same_lobby_verified.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from core.wingman_fleet.models import (
    AccountProfile, Command, CommandType, Identity, InviteSight, InviteStatus,
    Observation, ResultStatus, steam_id64_ok,
)
from core.wingman_fleet.reasons import Reason
from modules.fleet_agent.live import decide_accept_invite, decide_party_invite

_PROOF_IDENTITY = frozenset({Identity.STEAM_LOCAL, Identity.GSI})
_VISUAL_TTL_SEC = 2.0


class FormationPhase(str, Enum):
    IDLE = "idle"
    BLOCKED = "blocked"
    IDENTITY_OK = "identity_ok"
    INVITE_WITHHELD = "invite_withheld"
    ACCEPT_WITHHELD = "accept_withheld"
    PAIR_READY = "pair_ready"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"


_TERMINAL = frozenset({
    FormationPhase.PAIR_READY, FormationPhase.CANCELLED,
    FormationPhase.TIMED_OUT, FormationPhase.STOPPED,
})


@dataclass(frozen=True)
class SearchEvent:
    """One search result. Phase 01 advances only when synthetic is true."""
    steam_id64: str = ""
    empty: bool = False
    ambiguous: bool = False
    synthetic: bool = False
    origin: str = "synthetic_fixture"


@dataclass(frozen=True)
class SenderProof:
    """Future trusted-sender slot. A non-synthetic proof is not a source."""
    steam_id64: str = ""
    synthetic: bool = False
    origin: str = "synthetic_fixture"


@dataclass(frozen=True)
class FormationIntent:
    command: Command
    status: ResultStatus
    reason: str
    detail: str
    withheld_clicks: tuple[str, ...] = ()
    executed_clicks: tuple[str, ...] = ()
    synthetic: bool = False


@dataclass
class PairFormation:
    """One dry-run operation. Commands are records; nothing is dispatched."""
    run_id: str
    leader: AccountProfile
    follower: AccountProfile
    timeout_sec: float = 30.0
    phase: FormationPhase = FormationPhase.IDLE
    reason: str = ""
    detail: str = ""
    pair_visual_2of2: bool = False
    pair_ready: bool = False
    same_lobby_verified: bool = False
    started_at: float | None = None
    stage_since: float | None = None
    synthetic_used: bool = False
    intents: list[FormationIntent] = field(default_factory=list)
    _tokens: dict[str, str] = field(default_factory=dict)
    _invite_id: str = ""
    _accept_id: str = ""

    def __post_init__(self) -> None:
        if self.leader.pair_id != self.follower.pair_id:
            raise ValueError("leader and follower are not one pair")
        if self.leader.agent_id == self.follower.agent_id:
            raise ValueError("the two accounts are on the same agent")
        if self.leader.steam_id64 == self.follower.steam_id64:
            raise ValueError("the two accounts have the same SteamID64")
        self._invite_id = f"{self.run_id}/{self.leader.pair_id}/formation/invite"
        self._accept_id = f"{self.run_id}/{self.leader.pair_id}/formation/accept"

    @property
    def pair_id(self) -> str:
        return self.leader.pair_id

    @property
    def outcome(self) -> str:
        if self.pair_ready:
            return "PAIR_READY"
        if self.pair_visual_2of2 and self.phase not in {
            FormationPhase.CANCELLED, FormationPhase.TIMED_OUT, FormationPhase.STOPPED,
        }:
            return "PAIR_VISUAL_2OF2"
        return self.phase.value

    @property
    def executed_clicks(self) -> tuple[str, ...]:
        return tuple(click for intent in self.intents for click in intent.executed_clicks)

    def start(self, now: float) -> None:
        if self.phase is not FormationPhase.IDLE:
            return
        self.started_at = now
        self.stage_since = now
        self.phase = FormationPhase.BLOCKED
        self.reason = "search_unconfirmed"
        self.detail = "достоверный результат поиска ещё не получен"

    def cancel(self, now: float) -> None:
        if self.phase in _TERMINAL and self.phase is not FormationPhase.PAIR_READY:
            return
        self.phase = FormationPhase.CANCELLED
        self.reason = Reason.OPERATOR_STOP.value
        self.detail = "операция отменена до клика"
        self.pair_ready = False
        self.stage_since = now

    def tick(self, now: float, leader_obs: Observation, follower_obs: Observation, *,
             search: SearchEvent | None = None, sender_proof: SenderProof | None = None,
             ui_verified: bool = False, window_ok: bool = True) -> None:
        """Advance from observations. search=None is never replaced with a success."""
        if self.phase is FormationPhase.IDLE:
            self.start(now)
        if self.phase in {FormationPhase.CANCELLED, FormationPhase.TIMED_OUT, FormationPhase.STOPPED}:
            return
        if self._process_changed(leader_obs, follower_obs):
            return
        if self.phase is not FormationPhase.PAIR_READY and self._expired(now):
            return
        if not self._identities(leader_obs, follower_obs):
            return
        self.pair_visual_2of2 = self._both_visual(leader_obs, follower_obs)
        if self.phase is FormationPhase.PAIR_READY:
            if not self.pair_visual_2of2:
                self._stop(Reason.CAPTURE_STALE.value, "кадр группы больше не актуален")
                self.pair_ready = False
            return
        if self.phase is FormationPhase.IDENTITY_OK:
            self._consider_search(now, leader_obs, search, ui_verified, window_ok)
        if self.phase is FormationPhase.INVITE_WITHHELD:
            self._consider_accept(now, follower_obs, sender_proof, ui_verified, window_ok)
        if self.phase is FormationPhase.ACCEPT_WITHHELD and self.pair_visual_2of2:
            self.phase = FormationPhase.PAIR_READY
            self.pair_ready = True
            self.reason = Reason.OK.value
            self.detail = "сухая последовательность подтверждена; кликов не было"
            self.same_lobby_verified = False

    def status(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "pair_id": self.pair_id,
            "phase": self.phase.value,
            "outcome": self.outcome,
            "reason": self.reason,
            "detail": self.detail,
            "pair_visual_2of2": self.pair_visual_2of2,
            "pair_ready": self.pair_ready,
            "same_lobby_verified": False,
            "dry_run": True,
            "executed_clicks": list(self.executed_clicks),
            "commands": [intent.command.command_id for intent in self.intents],
            "synthetic": self.synthetic_used,
        }

    def _expired(self, now: float) -> bool:
        if self.started_at is None or now - self.started_at <= self.timeout_sec:
            return False
        self.phase = FormationPhase.TIMED_OUT
        self.reason = Reason.COMMAND_TIMEOUT.value
        self.detail = "время операции истекло до подтверждения последовательности"
        self.pair_ready = False
        return True

    def _stop(self, reason: str, detail: str) -> None:
        self.phase = FormationPhase.STOPPED
        self.reason = reason
        self.detail = detail
        self.pair_ready = False
        self.pair_visual_2of2 = False

    def _identities(self, leader_obs: Observation, follower_obs: Observation) -> bool:
        for obs, account in ((leader_obs, self.leader), (follower_obs, self.follower)):
            if obs.agent_id != account.agent_id or obs.steam_id64 != account.steam_id64:
                self._stop(Reason.ACCOUNT_MISMATCH.value, f"{account.agent_id}: активен другой аккаунт")
                return False
            if obs.identity not in _PROOF_IDENTITY:
                self.phase = FormationPhase.BLOCKED
                self.reason = Reason.IDENTITY_UNCONFIRMED.value
                self.detail = f"{account.agent_id}: SteamID64 не подтверждён"
                self.pair_ready = False
                return False
        if self.phase is FormationPhase.BLOCKED:
            self.phase = FormationPhase.IDENTITY_OK
            self.reason = "search_unconfirmed"
            self.detail = "достоверный результат поиска ещё не получен"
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
        if visual.public_dict().get("same_lobby_verified") is not False:
            return False
        token = str(visual.process_token or "")
        latched = self._tokens.get(obs.agent_id, "")
        return bool(token) and token == latched

    def _both_visual(self, leader_obs: Observation, follower_obs: Observation) -> bool:
        return self._visual_two(leader_obs) and self._visual_two(follower_obs)

    def _invite_params(self) -> dict[str, str]:
        code = self.follower.party_code
        return {
            "steam_id64": self.follower.steam_id64,
            "party_code": code,
            "expected_party_code": code,
            "invite_method": "cs2_party_code",
        }

    def _already(self, command_id: str) -> bool:
        return any(intent.command.command_id == command_id for intent in self.intents)

    def _consider_search(self, now: float, leader_obs: Observation, search: SearchEvent | None,
                         ui_verified: bool, window_ok: bool) -> None:
        if search is None:
            self.reason = "search_unconfirmed"
            self.detail = "достоверный результат поиска ещё не получен"
            return
        if not search.synthetic:
            self._stop("real_search_source_not_connected",
                       "реальный источник поиска не подключён; подтверждение не принято")
            return
        self.synthetic_used = True
        action = decide_party_invite(
            leader_obs, self._invite_params(), local_steam=self.leader.steam_id64,
            window_ok=window_ok, input_busy=leader_obs.input_owner not in {"", "none"},
            cancelled=False, ui_verified=ui_verified, already=self._already(self._invite_id),
            search={
                "steam_id64": search.steam_id64,
                "empty": search.empty,
                "ambiguous": search.ambiguous,
                "synthetic": True,
                "origin": search.origin,
            },
        )
        if action.status is ResultStatus.ALREADY_APPLIED:
            return
        if action.clicks and action.reason == Reason.EFFECT_UNCONFIRMED.value:
            self._remember(self._invite_id, self.leader.agent_id, CommandType.INVITE, action, synthetic=True)
            self.phase = FormationPhase.INVITE_WITHHELD
            self.reason = Reason.EFFECT_UNCONFIRMED.value
            self.detail = "поиск совпал с назначением; клик отправки удержан"
            self.stage_since = now
            return
        self._stop(action.reason, action.detail)

    def _sender_steam(self, follower_obs: Observation, proof: SenderProof | None) -> tuple[str, bool]:
        real = follower_obs.invite.verified_sender
        if real:
            return real, False
        if proof is None:
            return "", False
        if not proof.synthetic:
            return "", False
        if not steam_id64_ok(proof.steam_id64):
            return "", False
        return proof.steam_id64, True

    def _consider_accept(self, now: float, follower_obs: Observation, proof: SenderProof | None,
                         ui_verified: bool, window_ok: bool) -> None:
        if proof is not None and not proof.synthetic and not follower_obs.invite.verified_sender:
            self.reason = "real_sender_source_not_connected"
            self.detail = "реальный источник отправителя не подключён"
            return
        steam, synthetic = self._sender_steam(follower_obs, proof)
        if not steam:
            self.reason = Reason.INVITE_NOT_RECEIVED.value
            self.detail = "UI_HINT не подтверждает отправителя"
            return
        if synthetic:
            self.synthetic_used = True
            sight = InviteSight(
                status=InviteStatus.INVITE_VERIFIED, agent_id=follower_obs.agent_id,
                assigned_steam_id64=self.follower.steam_id64,
                local_steam_id64=self.follower.steam_id64,
                process_token=self._tokens.get(follower_obs.agent_id, ""),
                observed_age_sec=0.0, source=proof.origin if proof else "synthetic_fixture",
                source_ok=True, event="synthetic_sender_fixture",
                sender_steam_id64=steam,
            )
            gated = replace(follower_obs, invite=sight, invite_from=steam)
        else:
            gated = follower_obs
        action = decide_accept_invite(
            gated, {"steam_id64": self.leader.steam_id64}, local_steam=self.follower.steam_id64,
            window_ok=window_ok, input_busy=follower_obs.input_owner not in {"", "none"},
            cancelled=False, ui_verified=ui_verified, already=self._already(self._accept_id),
        )
        if action.status is ResultStatus.ALREADY_APPLIED:
            return
        if action.reason in {Reason.INVITE_NOT_RECEIVED.value, Reason.TARGET_UNCONFIRMED.value,
                             Reason.ACCOUNT_MISMATCH.value, Reason.PARTY_CODE_INVALID.value}:
            self._stop(action.reason, action.detail)
            return
        if action.reason != Reason.EFFECT_UNCONFIRMED.value or action.clicks:
            self._stop(action.reason, action.detail or "принятие не разрешено")
            return
        self._remember(self._accept_id, self.follower.agent_id, CommandType.ACCEPT_INVITE,
                       action, synthetic=synthetic)
        self.phase = FormationPhase.ACCEPT_WITHHELD
        self.reason = Reason.EFFECT_UNCONFIRMED.value
        self.detail = "отправитель совпал; клик принятия удержан"
        self.stage_since = now

    def _remember(self, command_id: str, agent_id: str, ctype: CommandType, action, *,
                  synthetic: bool) -> None:
        if self._already(command_id):
            return
        params = self._invite_params() if ctype is CommandType.INVITE else {
            "steam_id64": self.leader.steam_id64,
        }
        command = Command(
            command_id, self.run_id, agent_id, ctype, params, self.pair_id, 1,
            self.timeout_sec, self.started_at or 0.0,
        )
        self.intents.append(FormationIntent(
            command, action.status, action.reason, action.detail,
            tuple(action.clicks), (), synthetic,
        ))
