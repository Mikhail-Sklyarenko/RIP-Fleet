"""Passive fixed-pair snapshot; never schedules commands or infers an empty lobby.

Inputs are the Coordinator's last accepted observations under its existing lock.
Agent ages are durations, not timestamps compared across machines. Both current
wire readers provide visual hints only: there is no trusted Steam lobby ID reader.
"""
from __future__ import annotations

import math
from typing import Mapping, Protocol

from core.wingman_fleet.models import Observation

FIXED_PAIRS = (("pair-1", "pc1", "pc2"), ("pair-2", "pc3", "pc4"))
VISUAL_TTL_SEC = 2.0
_BLOCKED = frozenset({
    "process_changed", "process_unobserved", "cs2_not_running", "no_frame",
    "window_missing", "window_minimized", "window_hidden", "window_occluded",
    "visibility_unknown", "capture_unusable", "capture_failed", "stale_frame",
    "client_unavailable", "capture_unsupported", "scale_mismatch",
})


class AgentState(Protocol):
    last_seen: float
    received_at: float
    observation: Observation | None


def _age(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _elapsed(now: float, then: float) -> float | None:
    if _age(now) is None or _age(then) is None:
        return None
    return _age(now - then)


def _sum_age(first, second) -> float | None:
    a, b = _age(first), _age(second)
    return _age(a + b) if a is not None and b is not None else None


def _member(agent_id: str, state: AgentState | None, now: float,
            suspect_after: float, offline_after: float) -> dict:
    heartbeat = _elapsed(now, state.last_seen) if state is not None else None
    link = ("missing" if state is None else "unknown" if heartbeat is None else
            "healthy" if heartbeat <= suspect_after else
            "suspect" if heartbeat <= offline_after else "offline")
    online = link in {"healthy", "suspect"}
    obs = state.observation if state is not None else None
    held = _elapsed(now, state.received_at) if state is not None else None
    age = _sum_age(obs.age_sec, held) if obs is not None else None
    capture_age = _sum_age(obs.capture_age_sec, age) if obs is not None else None
    visual_age = _sum_age(obs.lobby_visual.frame_age_sec, age) if obs is not None else None
    fresh = (link == "healthy" and age is not None and age <= VISUAL_TTL_SEC)
    reasons = []
    if not online:
        reasons.append("agent_unavailable" if heartbeat is not None or state is None else "invalid_heartbeat_age")
    elif not fresh:
        reasons.append("stale_heartbeat" if link == "suspect" else
                       "invalid_observation_age" if age is None else "stale_observation")
    if obs is None:
        reasons.append("no_observation")
    sources = []
    conflict = False
    if obs is not None:
        visual, party, evidence = obs.lobby_visual, obs.lobby_party, obs.lobby_evidence
        token = visual.process_token or evidence.process_token
        blocked = visual.reason in _BLOCKED or evidence.reason == "process_changed"
        if visual.process_token and evidence.process_token and visual.process_token != evidence.process_token:
            blocked = True
            reasons.append("process_token_mismatch")
        if obs.cs2_running is not True:
            reasons.append("cs2_not_running")
        elif not token:
            reasons.append("process_unobserved")
        elif blocked:
            reasons.append(visual.reason if visual.reason in _BLOCKED else evidence.reason)
        else:
            party_fresh = capture_age is not None and capture_age <= VISUAL_TTL_SEC
            visual_fresh = visual_age is not None and visual_age <= VISUAL_TTL_SEC
            party_two = party.step == "LOBBY_2_OF_2_VISIBLE" and party_fresh
            visual_two = (visual.state == "PARTY_TWO_VISIBLE" and visual.member_count == 2
                          and visual.capture_usable is True and visual_fresh)
            conflict = (party_two and visual_fresh and visual.state == "PARTY_ONE_VISIBLE")
            if conflict:
                reasons.append("visual_sources_disagree")
            elif fresh:
                if party_two:
                    sources.append("lobby_party")
                if visual_two:
                    sources.append("lobby_visual")
            if not sources and not conflict:
                reasons.append("stale_frame" if
                               ((party.step == "LOBBY_2_OF_2_VISIBLE" and not party_fresh) or
                                (visual.state == "PARTY_TWO_VISIBLE" and not visual_fresh)) else
                               "visual_2of2_not_confirmed")
    frame_fresh = any(a is not None and a <= VISUAL_TTL_SEC for a in (capture_age, visual_age))
    stale = link in {"suspect", "offline"} or any(
        a is not None and a > VISUAL_TTL_SEC for a in (age, capture_age, visual_age)
    )
    # Keep diagnostic ages even after evidence expires; never emit NaN/Infinity.
    return {
        "agent_id": agent_id, "pc_id": f"PC{int(agent_id[2:]):02d}",
        "link": link, "online": online, "data_fresh": fresh and frame_fresh,
        "freshness": "FRESH" if fresh and frame_fresh else "STALE" if stale else "UNKNOWN",
        "heartbeat_age_sec": heartbeat, "observation_age_sec": age,
        "capture_age_sec": capture_age, "visual_age_sec": visual_age,
        "visual_2of2": bool(sources), "confirmation_sources": sources,
        "visual_conflict": conflict,
        "reported_party_step": obs.lobby_party.step if obs else "",
        "reported_visual_state": obs.lobby_visual.state if obs else "UNKNOWN",
        "reported_party_reason": obs.lobby_party.reason if obs else "no_observation",
        "reported_visual_reason": obs.lobby_visual.reason if obs else "no_observation",
        "reasons": list(dict.fromkeys(reasons)),
    }


def snapshot_lobbies(agents: Mapping[str, AgentState], *, now: float,
                     suspect_after: float, offline_after: float) -> list[dict]:
    """Two independent snapshots, also when no run/roster or agents exist.

    ready_for_next_stage requires shared lobby identity. In this version it is
    always false: client payloads cannot self-verify IDs. visual_ready means
    only that both PCs currently show 2/2, suitable for identity investigation.
    Neither flag authorizes any action.
    """
    result = []
    for pair_id, left, right in FIXED_PAIRS:
        members = [_member(a, agents.get(a), now, suspect_after, offline_after) for a in (left, right)]
        online = sum(m["online"] for m in members)
        confirmed = [m["agent_id"] for m in members if m["visual_2of2"]]
        fresh = all(m["data_fresh"] for m in members)
        conflict = any(m["visual_conflict"] for m in members)
        visual_ready = len(confirmed) == 2 and fresh and not conflict
        state = ("AGENT_UNAVAILABLE" if online < 2 else
                 "STALE" if any(m["freshness"] == "STALE" for m in members) else
                 "INCONSISTENT" if conflict else "VISUAL_BOTH" if len(confirmed) == 2 else
                 "VISUAL_ONE" if confirmed else "UNKNOWN")
        reasons = [f"{m['agent_id']}:{reason}" for m in members for reason in m["reasons"]]
        reasons.append("shared_steam_lobby_id_unverified")
        result.append({
            "pair_id": pair_id, "agent_ids": [left, right],
            "pc_ids": [m["pc_id"] for m in members], "state": state,
            "connectivity": "BOTH_ONLINE" if online == 2 else "ONE_UNAVAILABLE" if online == 1 else "BOTH_UNAVAILABLE",
            "freshness": "FRESH" if fresh else "STALE_OR_MISSING",
            "visual_confirmation": "BOTH" if len(confirmed) == 2 else "ONE" if confirmed else "NONE",
            "confirmed_by": confirmed, "members": members,
            "steam_lobby_id": {"status": "UNVERIFIED", "value": None,
                               "reason": "trusted_lobby_id_reader_unavailable"},
            "visual_ready": visual_ready, "ready_for_next_stage": False,
            "reasons": reasons,
        })
    return result
