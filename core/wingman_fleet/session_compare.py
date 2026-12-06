"""Diagnostic comparison of test session identifiers.

A usable identity is MatchFingerprint.server_token while its age is within
MAX_FINGERPRINT_AGE_SEC. The current token comes from parse_status or from a
listen server's ``Server: Running [ip:port]`` line. Loopback and a completed
connection are not current proof. Player names come only from the players
section and never decide the comparison.

This module is not called by the run FSM, lobby, search, timer, or ACCEPT_MATCH.
"""
from __future__ import annotations

import math
import re
from enum import Enum

from core.wingman_fleet.match_proof import MAX_FINGERPRINT_AGE_SEC
from core.wingman_fleet.models import MatchFingerprint
from modules.fleet_agent.match_status import parse_status, server_endpoint

_CHANNEL = re.compile(r"^\[[A-Za-z][A-Za-z0-9_ ]*\]\s*")
_SERVER_RUNNING = re.compile(r"^Server:\s*Running\s+\[([^\]]+)\]", re.I)
_PLAYERS_MARK = re.compile(r"-{3,}players-{3,}", re.I)
_QUOTED_NAME = re.compile(r"""['"]([^'"]{1,32})['"]""")


class SessionRelation(str, Enum):
    SAME = "SAME"
    DIFFERENT = "DIFFERENT"
    UNKNOWN = "UNKNOWN"


def _token(fp: MatchFingerprint | None) -> str:
    if fp is None or not fp.server_token:
        return ""
    age = fp.observed_age_sec
    if not math.isfinite(age) or not 0 <= age <= MAX_FINGERPRINT_AGE_SEC:
        return ""
    return fp.server_token


def compare_diag(records: tuple[tuple[str, str] | None, ...] | list[tuple[str, str] | None]) -> SessionRelation:
    """Compare current diagnostic pairs. An empty slot is not current evidence.

    SAME means every slot has the same pair. DIFFERENT means the current pairs
    disagree. Anything incomplete, without a disagreement, is UNKNOWN.
    """
    usable = [item for item in records if item is not None and item[0] and item[1]]
    if len(set(usable)) > 1:
        return SessionRelation.DIFFERENT
    if len(records) >= 2 and len(usable) == len(records):
        return SessionRelation.SAME
    return SessionRelation.UNKNOWN


def compare_sessions(sessions: tuple[MatchFingerprint | None, ...] | list[MatchFingerprint | None],
                     ) -> tuple[SessionRelation, str]:
    """Compare current server tokens. Names are not an identity."""
    usable = [token for token in (_token(fp) for fp in sessions) if token]
    distinct = set(usable)
    if len(distinct) > 1:
        return SessionRelation.DIFFERENT, f"different server tokens: {sorted(distinct)}"
    if len(sessions) >= 2 and len(usable) == len(sessions):
        return SessionRelation.SAME, "current server tokens match"
    return SessionRelation.UNKNOWN, f"usable server tokens: {len(usable)}/{len(sessions)}"


def _player_names(text: str) -> tuple[str, ...]:
    """Names from the players table only. Quotes elsewhere are not players."""
    names: list[str] = []
    in_players = False
    for raw in text.splitlines():
        line = _CHANNEL.sub("", raw.strip())
        if _PLAYERS_MARK.search(line):
            in_players = True
            continue
        if not in_players:
            continue
        if line.startswith("#end"):
            break
        found = _QUOTED_NAME.findall(line)
        if found:
            names.append(found[-1])
    return tuple(dict.fromkeys(names))


def session_from_status(text: str, *, observed_age_sec: float = 0.0) -> MatchFingerprint | None:
    """Current listen or connected endpoint, plus players from that status table.

    ``parse_status`` still supplies ``Client: Connected`` and ``udp/ip``. A listen
    host adds ``Server: Running``. An address only on a closed connection is left
    unread, and loopback is not an endpoint.
    """
    if not (text or "").strip():
        return None
    tokens: set[str] = set()
    parsed = parse_status(text, observed_age_sec=observed_age_sec)
    if parsed is not None and parsed.server_token:
        tokens.add(parsed.server_token)
    for raw in text.splitlines():
        running = _SERVER_RUNNING.match(_CHANNEL.sub("", raw.strip()))
        if running is None:
            continue
        endpoint = server_endpoint(running.group(1).strip())
        if endpoint:
            tokens.add(endpoint)
    token = next(iter(tokens)) if len(tokens) == 1 else ""
    players = _player_names(text)
    if not token and not players:
        return None
    return MatchFingerprint(token, players, observed_age_sec)


def compare_status(texts: tuple[str, ...] | list[str], *,
                   ages: tuple[float, ...] | list[float] | None = None) -> tuple[SessionRelation, str]:
    """Read each status as a current session, then compare those tokens."""
    if ages is not None and len(ages) != len(texts):
        return SessionRelation.UNKNOWN, "age count does not match status count"
    sessions = []
    for index, text in enumerate(texts):
        age = 0.0 if ages is None else float(ages[index])
        sessions.append(session_from_status(text, observed_age_sec=age))
    return compare_sessions(sessions)
