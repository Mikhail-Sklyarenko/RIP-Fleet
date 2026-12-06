"""Decide whether all four agents are connected to one and the same match.

Every client must report a fresh server identity. Names, equal map, load time
and score alone never establish that identity.
"""
from __future__ import annotations

from enum import Enum
import math

from core.wingman_fleet.models import MatchFingerprint


class Verdict(str, Enum):
    SAME = "same_match_confirmed"
    DIFFERENT = "different_match_confirmed"
    INSUFFICIENT = "insufficient_evidence"


WINGMAN_PLAYERS = 4
MAX_FINGERPRINT_AGE_SEC = 30.0


def judge(fingerprints: dict[str, MatchFingerprint | None], expected_names: dict[str, str]) -> tuple[Verdict, str]:
    """`expected_names` maps agent_id -> display name of its account."""
    if len(expected_names) != WINGMAN_PLAYERS:
        return Verdict.INSUFFICIENT, "four clients are required"
    tokens: set[str] = set()
    identified = 0
    for agent_id in expected_names:
        fp = fingerprints.get(agent_id)
        if fp is None or not math.isfinite(fp.observed_age_sec) or not 0 <= fp.observed_age_sec <= MAX_FINGERPRINT_AGE_SEC:
            continue
        if fp.server_token:
            tokens.add(fp.server_token)
            identified += 1
    if len(tokens) > 1:
        return Verdict.DIFFERENT, f"different server tokens: {sorted(tokens)}"
    if identified == WINGMAN_PLAYERS and len(tokens) == 1:
        return Verdict.SAME, "all four current clients report the same server identity"
    return Verdict.INSUFFICIENT, f"UNVERIFIED: {identified}/4 current server identities"
