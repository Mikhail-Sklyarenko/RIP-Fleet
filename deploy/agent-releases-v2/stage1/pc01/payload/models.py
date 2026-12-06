"""Wire and domain models shared by coordinator and agents (stdlib only)."""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from enum import Enum
from typing import Any

from core.wingman_fleet import MVP_MAP, MVP_MODE, PROTOCOL_VERSION


class Role(str, Enum):
    LEADER = "leader"
    FOLLOWER = "follower"


class Link(str, Enum):
    HEALTHY = "healthy"
    SUSPECT = "suspect"
    OFFLINE = "offline"


class Screen(str, Enum):
    UNKNOWN = "unknown"
    NO_STEAM = "no_steam"
    STEAM_ONLY = "steam_only"
    MAIN_MENU = "main_menu"
    PLAY_MENU = "play_menu"
    SEARCHING = "searching"
    MATCH_CONFIRM = "match_confirm"
    LOADING = "loading"
    IN_MATCH = "in_match"
    MATCH_RESULT = "match_result"
    MODAL = "modal"


MENU_SCREENS = frozenset({Screen.MAIN_MENU, Screen.PLAY_MENU})


class Identity(str, Enum):
    UNCONFIRMED = "unconfirmed"
    STEAM_LOCAL = "steam_local"
    GSI = "gsi"
    MISMATCH = "mismatch"


class InviteStatus(str, Enum):
    """What the agent can say about an incoming invite. A name is never a SteamID64."""
    UNKNOWN = "unknown"
    NOT_OBSERVED = "not_observed"
    UI_HINT = "ui_hint"
    INVITE_VERIFIED = "invite_verified"


# Age is a duration measured on the PC that saw the invite. It is not a shared clock.
INVITE_TTL_SEC = 15.0


def _visual_box(value) -> tuple[int, ...]:
    if not value:
        return ()
    try:
        box = tuple(int(item) for item in value)
    except (TypeError, ValueError):
        return ()
    return box if len(box) == 4 else ()


def _lobby_evidence(raw: Any):
    from core.wingman_fleet.lobby_evidence import LobbyEvidence
    if isinstance(raw, LobbyEvidence):
        return raw
    return LobbyEvidence.from_dict(raw if isinstance(raw, dict) else None)


def _lobby_visual(raw: Any):
    from core.wingman_fleet.lobby_visual_report import accept_client_visual
    return accept_client_visual(raw)


_PARTY_STEPS = frozenset({"", "LOBBY_2_OF_2_VISIBLE", "LOBBY_NOT_CONFIRMED", "LOBBY_FRAME_INVALID"})


@dataclass(frozen=True)
class LobbyParty:
    """Passive 2/2 block. Avatars do not identify either SteamID64."""
    step: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"step": self.step, "reason": self.reason, "same_lobby_verified": False}


def _lobby_party(raw: Any) -> LobbyParty:
    if isinstance(raw, LobbyParty):
        return LobbyParty(raw.step, raw.reason)
    if not isinstance(raw, dict):
        return LobbyParty()
    step = str(raw.get("step") or "")
    if step not in _PARTY_STEPS:
        step = ""
    reason = "".join(ch for ch in str(raw.get("reason") or "") if ch.isalnum() or ch in " _-")[:80]
    return LobbyParty(step, reason)


_INCOMING_STEPS = frozenset({
    "",
    "INVITE_FROM_EXPECTED_SENDER",
    "INVITE_SENDER_UNVERIFIED",
    "INVITE_NOT_VISIBLE",
    "INVITE_FRAME_INVALID",
})


@dataclass(frozen=True)
class IncomingInvite:
    """Passive incoming card. A visible card is not a verified sender by itself."""
    step: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "reason": self.reason,
            "sender_verified": self.step == "INVITE_FROM_EXPECTED_SENDER",
            "same_lobby_verified": False,
        }


def _incoming_invite(raw: Any) -> IncomingInvite:
    if isinstance(raw, IncomingInvite):
        return IncomingInvite(raw.step, raw.reason)
    if not isinstance(raw, dict):
        return IncomingInvite()
    step = str(raw.get("step") or "")
    if step not in _INCOMING_STEPS:
        step = ""
    reason = "".join(ch for ch in str(raw.get("reason") or "") if ch.isalnum() or ch in " _-")[:80]
    return IncomingInvite(step, reason)


@dataclass(frozen=True)
class SearchTimer:
    """Passive top-right timer. This is not Screen.SEARCHING."""

    usable: bool = False
    present: bool = False
    confirmed: bool = False


def _search_timer(raw: Any) -> SearchTimer:
    if isinstance(raw, SearchTimer):
        return raw
    if not isinstance(raw, dict):
        return SearchTimer()
    return SearchTimer(
        usable=bool(raw.get("usable")),
        present=bool(raw.get("present")),
        confirmed=bool(raw.get("confirmed")),
    )


@dataclass(frozen=True)
class ConsoleDiagView:
    """Technical state of one agent's console tail. It does not start a command."""

    watching: bool = False
    log: str = ""
    last_event: str = ""
    network: bool = False
    error: str = ""
    match_id: str = ""
    server_steamid: str = ""
    identified_at: str = ""


def _diag_stamp(raw: Any) -> str:
    return "".join(ch for ch in str(raw or "") if ch.isdigit() or ch in "/: ")[:32].strip()


def _diag_digits(raw: Any, *, exact: int = 0, minimum: int = 0) -> str:
    if not isinstance(raw, str) or not raw.isdigit():
        return ""
    if exact and len(raw) != exact:
        return ""
    if minimum and len(raw) < minimum:
        return ""
    return raw


def _console_diag(raw: Any) -> ConsoleDiagView:
    if isinstance(raw, ConsoleDiagView):
        return raw
    if not isinstance(raw, dict):
        return ConsoleDiagView()
    log = str(raw.get("log") or "")
    if log not in {"available", "unavailable"}:
        log = ""
    error = "".join(ch for ch in str(raw.get("error") or "") if ch.isalnum() or ch in "_-")[:80]
    match_id = _diag_digits(raw.get("match_id"), minimum=16)
    server_steamid = _diag_digits(raw.get("server_steamid"), exact=17)
    identified_at = _diag_stamp(raw.get("identified_at")) if match_id and server_steamid else ""
    if not match_id or not server_steamid:
        match_id = server_steamid = ""
    return ConsoleDiagView(
        watching=bool(raw.get("watching")),
        log=log,
        last_event=_diag_stamp(raw.get("last_event")),
        network=bool(raw.get("network")),
        error=error,
        match_id=match_id,
        server_steamid=server_steamid,
        identified_at=identified_at,
    )


def steam_id64_ok(value: str) -> bool:
    return bool(value) and str(value).isdigit() and len(str(value)) == 17


class CommandType(str, Enum):
    PREFLIGHT = "preflight"
    SEND_FRIEND_REQUEST = "send_friend_request"
    LEAVE_LOBBY = "leave_lobby"
    CONFIGURE_LOBBY = "configure_lobby"
    CREATE_LOBBY = "create_lobby"
    INVITE = "invite"
    ACCEPT_INVITE = "accept_invite"
    START_SEARCH = "start_search"
    CANCEL_SEARCH = "cancel_search"
    ACCEPT_MATCH = "accept_match"
    PROBE_MATCH = "probe_match"
    START_GAMEPLAY = "start_gameplay"
    STOP_GAMEPLAY = "stop_gameplay"
    LEAVE_MATCH = "leave_match"
    RETURN_TO_MENU = "return_to_menu"
    RECONNECT_MATCH = "reconnect_match"
    RESTART_CS2 = "restart_cs2"
    RESTART_STEAM = "restart_steam"
    SCREENSHOT = "screenshot"
    SAFE_STOP = "safe_stop"
    PREPARE_ASSIGNMENT = "prepare_assignment"
    COMMIT_ASSIGNMENT = "commit_assignment"
    RELEASE_ASSIGNMENT = "release_assignment"
    VERIFY_ASSIGNMENT = "verify_assignment"
    RECONCILE_ASSIGNMENT = "reconcile_assignment"
    BIND_ACCOUNT = "bind_account"
    REGISTER_ACCOUNT = "register_account"


ASSIGNMENT_COMMANDS = frozenset({
    CommandType.PREPARE_ASSIGNMENT,
    CommandType.COMMIT_ASSIGNMENT,
    CommandType.RELEASE_ASSIGNMENT,
    CommandType.VERIFY_ASSIGNMENT,
    CommandType.RECONCILE_ASSIGNMENT,
})


class ResultStatus(str, Enum):
    ACCEPTED = "accepted"
    ALREADY_APPLIED = "already_applied"
    REJECTED = "rejected"
    EXPIRED = "expired"
    COMPLETED = "completed"
    FAILED = "failed"
    # Clicks or console text were issued. The effect was not observed.
    UNCONFIRMED = "unconfirmed"


TERMINAL_RESULTS = frozenset({
    ResultStatus.ALREADY_APPLIED, ResultStatus.REJECTED, ResultStatus.EXPIRED,
    ResultStatus.COMPLETED, ResultStatus.FAILED, ResultStatus.UNCONFIRMED,
})


def new_id(prefix: str) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


def _plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return to_dict(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (frozenset, set)):
        return sorted(_plain(v) for v in value)
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def to_dict(obj: Any) -> dict[str, Any]:
    return {f.name: _plain(getattr(obj, f.name)) for f in fields(obj)}


def dumps(obj: Any) -> str:
    return json.dumps(to_dict(obj), ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class AccountProfile:
    account_id: str
    steam_id64: str
    display_name: str
    friend_code: str
    agent_id: str
    pair_id: str
    role: Role
    party_code: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any], *, allow_unresolved: bool = False) -> "AccountProfile":
        steam_id = str(d["steam_id64"])
        if not (allow_unresolved and not steam_id) and (not steam_id.isdigit() or len(steam_id) != 17):
            raise ValueError(f"invalid steam_id64 for {d.get('account_id')}")
        # party_code is operator-supplied. friend_code is never copied into it.
        return cls(str(d["account_id"]), steam_id, str(d["display_name"]),
                   str(d.get("friend_code", "")), str(d["agent_id"]),
                   str(d["pair_id"]), Role(d["role"]), str(d.get("party_code") or ""))


@dataclass(frozen=True)
class PairProfile:
    pair_id: str
    slot: int
    leader: AccountProfile
    follower: AccountProfile

    def member(self, role: Role) -> AccountProfile:
        return self.leader if role is Role.LEADER else self.follower

    @property
    def agents(self) -> tuple[str, str]:
        return self.leader.agent_id, self.follower.agent_id


@dataclass(frozen=True)
class RetryPolicy:
    stage_attempts: int = 2
    reinvites: int = 2
    lobby_recreates: int = 2
    cs2_restarts: int = 2
    steam_restarts: int = 1
    restart_window_sec: float = 1800.0
    failed_waves_per_hour: int = 8
    search_confirm_window_sec: float = 4.0
    search_start_lead_sec: float = 2.0
    search_timeout_sec: float = 600.0
    match_load_timeout_sec: float = 240.0
    match_proof_timeout_sec: float = 90.0
    post_match_timeout_sec: float = 180.0
    reconnect_wait_sec: float = 120.0
    roster_stable_sec: float = 2.0
    command_timeout_sec: float = 45.0
    max_cycles: int = 0  # 0 = until operator stop

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "RetryPolicy":
        d = d or {}
        known = {f.name for f in fields(cls)}
        return cls(**{k: type(getattr(cls(), k))(v) for k, v in d.items() if k in known})


@dataclass(frozen=True)
class RunPlan:
    """Immutable snapshot of one run; edits to the roster affect only the next run."""
    run_id: str
    created_at: float
    pairs: tuple[PairProfile, ...]
    build_version: str
    resource_manifest: str
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    map_id: str = MVP_MAP
    mode: str = MVP_MODE
    protocol: int = PROTOCOL_VERSION
    invite_method: str = "steam_friend"
    single_cycle: bool = False

    def pair(self, pair_id: str) -> PairProfile:
        return next(p for p in self.pairs if p.pair_id == pair_id)

    def account_for_agent(self, agent_id: str) -> AccountProfile | None:
        for p in self.pairs:
            for a in (p.leader, p.follower):
                if a.agent_id == agent_id:
                    return a
        return None

    @property
    def agent_ids(self) -> tuple[str, ...]:
        return tuple(a for p in self.pairs for a in p.agents)

    def to_json(self) -> str:
        return json.dumps(_plain(asdict(self)), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "RunPlan":
        d = json.loads(raw)
        single_cycle = d.get("single_cycle") is True
        pairs = tuple(PairProfile(p["pair_id"], int(p["slot"]),
                                  AccountProfile.from_dict(p["leader"], allow_unresolved=single_cycle),
                                  AccountProfile.from_dict(p["follower"], allow_unresolved=single_cycle)) for p in d["pairs"])
        return cls(d["run_id"], float(d["created_at"]), pairs, d["build_version"],
                   d["resource_manifest"], RetryPolicy.from_dict(d.get("retry")),
                   d.get("map_id", MVP_MAP), d.get("mode", MVP_MODE),
                   int(d.get("protocol", PROTOCOL_VERSION)),
                   str(d.get("invite_method") or "steam_friend"), single_cycle)


@dataclass(frozen=True)
class InviteSight:
    """Incoming invite as one agent saw it. Display name and SteamID64 stay apart.

    ``observed_age_sec`` is how old the evidence was on the observing PC, plus any
    time the coordinator has held the message. Raw monotonic values are not stored.
    """
    status: InviteStatus = InviteStatus.UNKNOWN
    agent_id: str = ""
    assigned_steam_id64: str = ""
    local_steam_id64: str = ""
    process_token: str = ""
    session_id: str = ""
    observed_age_sec: float = float("inf")
    source: str = ""
    source_ok: bool = False
    event: str = ""
    sender_name: str = ""
    sender_steam_id64: str = ""
    visual_state: str = ""
    visual_box: tuple[int, ...] = ()
    visual_evidence: tuple[str, ...] = ()
    visual_reason: str = ""

    @property
    def verified_sender(self) -> str:
        if self.status is not InviteStatus.INVITE_VERIFIED or not self.source_ok:
            return ""
        if self.observed_age_sec > INVITE_TTL_SEC or not steam_id64_ok(self.sender_steam_id64):
            return ""
        return self.sender_steam_id64

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "InviteSight":
        d = d or {}
        try:
            status = InviteStatus(str(d.get("status", InviteStatus.UNKNOWN.value)))
        except ValueError:
            status = InviteStatus.UNKNOWN
        age = d.get("observed_age_sec")
        return cls(
            status=status, agent_id=str(d.get("agent_id", "")),
            assigned_steam_id64=str(d.get("assigned_steam_id64", "")),
            local_steam_id64=str(d.get("local_steam_id64", "")),
            process_token=str(d.get("process_token", "")),
            session_id=str(d.get("session_id", "")),
            observed_age_sec=float(age) if age is not None else float("inf"),
            source=str(d.get("source", "")), source_ok=bool(d.get("source_ok", False)),
            event=str(d.get("event", "")), sender_name=str(d.get("sender_name", "")),
            sender_steam_id64=str(d.get("sender_steam_id64", "")),
            visual_state=str(d.get("visual_state", "")),
            visual_box=_visual_box(d.get("visual_box")),
            visual_evidence=tuple(str(item) for item in (d.get("visual_evidence") or ())),
            visual_reason=str(d.get("visual_reason", "")),
        )


@dataclass(frozen=True)
class LobbyView:
    members: tuple[str, ...] = ()
    self_is_leader: bool = False
    mode: str = ""
    map_id: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "LobbyView":
        d = d or {}
        return cls(tuple(str(m) for m in d.get("members", ())), bool(d.get("self_is_leader")),
                   str(d.get("mode", "")), str(d.get("map_id", "")))


@dataclass(frozen=True)
class GsiView:
    age_sec: float = float("inf")
    steam_id64: str = ""
    mode: str = ""
    map_id: str = ""
    map_phase: str = ""
    round_phase: str = ""
    team: str = ""
    round_number: int = -1
    alive: bool = False

    @property
    def fresh(self) -> bool:
        return self.age_sec <= 2.0

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "GsiView":
        d = d or {}
        age = d.get("age_sec")
        return cls(float(age) if age is not None else float("inf"), str(d.get("steam_id64", "")),
                   str(d.get("mode", "")), str(d.get("map_id", "")), str(d.get("map_phase", "")),
                   str(d.get("round_phase", "")), str(d.get("team", "")),
                   int(d.get("round_number", -1)), bool(d.get("alive")))


@dataclass(frozen=True)
class MatchFingerprint:
    server_token: str = ""
    players: tuple[str, ...] = ()
    observed_age_sec: float = float("inf")

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "MatchFingerprint | None":
        if not d:
            return None
        age = d.get("observed_age_sec")
        return cls(str(d.get("server_token", "")), tuple(str(p) for p in d.get("players", ())),
                   float(age) if age is not None else float("inf"))


@dataclass(frozen=True)
class Observation:
    """What one agent actually saw; absent evidence is never treated as success."""
    agent_id: str
    sequence: int
    protocol: int = PROTOCOL_VERSION
    build_version: str = ""
    resource_manifest: str = ""
    steam_running: bool = False
    cs2_running: bool = False
    steam_id64: str = ""
    identity: Identity = Identity.UNCONFIRMED
    screen: Screen = Screen.UNKNOWN
    screen_confidence: float = 0.0
    screen_stable_sec: float = 0.0
    modal: str = ""
    lobby: LobbyView = field(default_factory=LobbyView)
    invite_from: str = ""
    invite: InviteSight = field(default_factory=InviteSight)
    friends: frozenset[str] = frozenset()
    gsi: GsiView = field(default_factory=GsiView)
    fingerprint: MatchFingerprint | None = None
    capture_age_sec: float = float("inf")
    input_owner: str = "none"
    worker_running: bool = False
    worker_exit: str = ""
    preflight_ok: bool = False
    preflight_failures: tuple[str, ...] = ()
    cooldown: bool = False
    update_required: bool = False
    active_command: str = ""
    age_sec: float = 0.0
    lobby_evidence: Any = field(default_factory=lambda: _lobby_evidence(None))
    lobby_visual: Any = field(default_factory=lambda: _lobby_visual(None))
    lobby_party: LobbyParty = field(default_factory=LobbyParty)
    incoming_invite: IncomingInvite = field(default_factory=IncomingInvite)
    search_timer: SearchTimer = field(default_factory=SearchTimer)
    console_diag: ConsoleDiagView = field(default_factory=ConsoleDiagView)
    accept_button: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Observation":
        def f(name, default):
            return d.get(name, default)
        return cls(
            agent_id=str(d["agent_id"]), sequence=int(d["sequence"]),
            protocol=int(f("protocol", 0)), build_version=str(f("build_version", "")),
            resource_manifest=str(f("resource_manifest", "")),
            steam_running=bool(f("steam_running", False)), cs2_running=bool(f("cs2_running", False)),
            steam_id64=str(f("steam_id64", "")), identity=Identity(f("identity", "unconfirmed")),
            screen=Screen(f("screen", "unknown")), screen_confidence=float(f("screen_confidence", 0)),
            screen_stable_sec=float(f("screen_stable_sec", 0)), modal=str(f("modal", "")),
            lobby=LobbyView.from_dict(f("lobby", None)), invite_from=str(f("invite_from", "")),
            invite=InviteSight.from_dict(f("invite", None)),
            friends=frozenset(str(x) for x in f("friends", ())),
            gsi=GsiView.from_dict(f("gsi", None)),
            fingerprint=MatchFingerprint.from_dict(f("fingerprint", None)),
            capture_age_sec=float(f("capture_age_sec", float("inf")) if f("capture_age_sec", None) is not None else float("inf")),
            input_owner=str(f("input_owner", "none")), worker_running=bool(f("worker_running", False)),
            worker_exit=str(f("worker_exit", "")), preflight_ok=bool(f("preflight_ok", False)),
            preflight_failures=tuple(str(x) for x in f("preflight_failures", ())),
            cooldown=bool(f("cooldown", False)), update_required=bool(f("update_required", False)),
            active_command=str(f("active_command", "")), age_sec=float(f("age_sec", 0.0)),
            lobby_evidence=_lobby_evidence(f("lobby_evidence", None)),
            lobby_visual=_lobby_visual(f("lobby_visual", None)),
            lobby_party=_lobby_party(f("lobby_party", None)),
            incoming_invite=_incoming_invite(f("incoming_invite", None)),
            search_timer=_search_timer(f("search_timer", None)),
            console_diag=_console_diag(f("console_diag", None)),
            accept_button=bool(f("accept_button", False)),
        )

    def aged(self, extra: float) -> "Observation":
        extra = max(0.0, extra)
        invite = replace(self.invite, observed_age_sec=self.invite.observed_age_sec + extra)
        evidence = self.lobby_evidence
        if evidence is not None and evidence.observed_age_sec != float("inf"):
            evidence = replace(evidence, observed_age_sec=evidence.observed_age_sec + extra)
        visual = self.lobby_visual.aged(extra) if self.lobby_visual is not None else self.lobby_visual
        return replace(
            self, age_sec=self.age_sec + extra, invite=invite,
            lobby_evidence=evidence, lobby_visual=visual, lobby_party=self.lobby_party,
            incoming_invite=self.incoming_invite,
            gsi=replace(self.gsi, age_sec=self.gsi.age_sec + extra),
            fingerprint=replace(self.fingerprint, observed_age_sec=self.fingerprint.observed_age_sec + extra)
            if self.fingerprint is not None else None,
        )


@dataclass(frozen=True)
class Command:
    command_id: str
    run_id: str
    agent_id: str
    type: CommandType
    params: dict[str, Any] = field(default_factory=dict)
    pair_id: str = ""
    attempt: int = 1
    deadline_sec: float = 45.0
    issued_at: float = 0.0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Command":
        return cls(str(d["command_id"]), str(d["run_id"]), str(d["agent_id"]),
                   CommandType(d["type"]), dict(d.get("params") or {}), str(d.get("pair_id", "")),
                   int(d.get("attempt", 1)), float(d.get("deadline_sec", 45.0)),
                   float(d.get("issued_at", 0.0)))


@dataclass(frozen=True)
class CommandResult:
    command_id: str
    status: ResultStatus
    reason: str = ""
    detail: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CommandResult":
        return cls(str(d["command_id"]), ResultStatus(d["status"]), str(d.get("reason", "")),
                   str(d.get("detail", "")), dict(d.get("evidence") or {}))

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_RESULTS

    @property
    def succeeded(self) -> bool:
        return self.status in (ResultStatus.COMPLETED, ResultStatus.ALREADY_APPLIED)
