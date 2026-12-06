"""Synthetic checks for the diagnostic session comparison."""
from __future__ import annotations

from core.wingman_fleet.models import MatchFingerprint
from core.wingman_fleet.session_compare import SessionRelation, compare_diag, compare_sessions, compare_status

PRIVATE = "Client: Connected [192.168.1.40:27015] [last packet 0.000 sec ago]"
OTHER = "Client: Connected [192.168.1.41:27015] [last packet 0.000 sec ago]"
STEAM = "Client: Connected [=[A:1:123456789:12345]:0]"


def fp(token: str, age: float = 0.0, *names: str) -> MatchFingerprint:
    return MatchFingerprint(token, names, age)


def test_matching_tokens_are_same():
    relation, _detail = compare_sessions((fp("192.168.1.40:27015"), fp("192.168.1.40:27015", 30.0)))
    assert relation is SessionRelation.SAME


def test_different_tokens_are_different():
    relation, _detail = compare_sessions((fp("192.168.1.40:27015"), fp("192.168.1.41:27015")))
    assert relation is SessionRelation.DIFFERENT


def test_names_do_not_change_the_token_result():
    relation, _detail = compare_sessions((
        fp("192.168.1.40:27015", 0.0, "Alpha"),
        fp("192.168.1.40:27015", 0.0, "Other"),
    ))
    assert relation is SessionRelation.SAME


def test_incomplete_sessions_are_unknown():
    assert compare_sessions((fp("192.168.1.40:27015"), None))[0] is SessionRelation.UNKNOWN
    assert compare_sessions((fp(""), fp("")))[0] is SessionRelation.UNKNOWN
    assert compare_sessions((fp("192.168.1.40:27015"),))[0] is SessionRelation.UNKNOWN
    assert compare_sessions((MatchFingerprint("", ("Alpha", "Bravo"), 0.0),) * 2)[0] is SessionRelation.UNKNOWN


def test_stale_sessions_are_unknown():
    assert compare_sessions((fp("192.168.1.40:27015", 30.1), fp("192.168.1.40:27015", 30.1)))[0] is SessionRelation.UNKNOWN
    assert compare_sessions((fp("192.168.1.40:27015", 0.0), fp("192.168.1.41:27015", 30.1)))[0] is SessionRelation.UNKNOWN
    assert compare_sessions((fp("192.168.1.40:27015", float("nan")), fp("192.168.1.40:27015")))[0] is SessionRelation.UNKNOWN


def test_a_fresh_disagreement_remains_different_when_another_session_is_missing():
    relation, _detail = compare_sessions((fp("192.168.1.40:27015"), fp("192.168.1.41:27015"), None))
    assert relation is SessionRelation.DIFFERENT


ONE = ("3800000000000001001", "90000000000001001")
OTHER_PAIR = ("3800000000000001002", "90000000000001002")


def test_four_equal_diagnostic_pairs_are_same():
    assert compare_diag((ONE, ONE, ONE, ONE)) is SessionRelation.SAME


def test_current_diagnostic_pairs_that_disagree_are_different():
    assert compare_diag((ONE, OTHER_PAIR, ONE, ONE)) is SessionRelation.DIFFERENT
    assert compare_diag((ONE, OTHER_PAIR, None, None)) is SessionRelation.DIFFERENT


def test_incomplete_diagnostic_sets_are_unknown():
    assert compare_diag((ONE, ONE, ONE, None)) is SessionRelation.UNKNOWN
    assert compare_diag((ONE, ONE, None, None)) is SessionRelation.UNKNOWN
    assert compare_diag((ONE, None, None, None)) is SessionRelation.UNKNOWN
    assert compare_diag((None, None, None, None)) is SessionRelation.UNKNOWN
    assert compare_diag((("", ""), ("", ""))) is SessionRelation.UNKNOWN


def test_private_status_text_uses_the_existing_parser():
    assert compare_status((PRIVATE, PRIVATE))[0] is SessionRelation.SAME
    assert compare_status((PRIVATE, OTHER))[0] is SessionRelation.DIFFERENT
    assert compare_status((STEAM, STEAM))[0] is SessionRelation.SAME
    assert compare_status(("hostname: private", "hostname: private"))[0] is SessionRelation.UNKNOWN
    assert compare_status((PRIVATE, PRIVATE), ages=(0.0, 31.0))[0] is SessionRelation.UNKNOWN
    assert compare_status((PRIVATE,), ages=(0.0, 1.0))[0] is SessionRelation.UNKNOWN
