"""Published CS2 friend-code vectors. These are not party codes."""
from __future__ import annotations

from modules.fleet_agent.cs2_friend_code import decode_cs2_friend_code, encode_cs2_friend_code
from modules.fleet_agent.identity import steam64_to_friend_code

# Public vector from the CS:GO friend-code algorithm. Not an account in this fleet.
PUBLISHED_STEAM = "76561197960287930"
PUBLISHED_CODE = "SUCVS-FADA"


def test_published_vector_round_trips_and_is_not_the_numeric_code():
    assert encode_cs2_friend_code(PUBLISHED_STEAM) == PUBLISHED_CODE
    assert decode_cs2_friend_code(PUBLISHED_CODE) == PUBLISHED_STEAM
    assert encode_cs2_friend_code(decode_cs2_friend_code(PUBLISHED_CODE)) == PUBLISHED_CODE
    assert steam64_to_friend_code(PUBLISHED_STEAM) == "22202"
    assert steam64_to_friend_code(PUBLISHED_STEAM) != PUBLISHED_CODE


def test_assigned_ids_round_trip_and_reject_other_spellings():
    samples = {
        "76561198000000010": "ASLGQ-EMAJ",
        "76561198000000011": "A2LQQ-ELBJ",
    }
    for steam, code in samples.items():
        assert encode_cs2_friend_code(steam) == code
        assert decode_cs2_friend_code(code) == steam
        assert decode_cs2_friend_code(code.lower()) == steam
    assert decode_cs2_friend_code("22202") == ""
    assert decode_cs2_friend_code("PC02-CODE") == ""
    assert decode_cs2_friend_code("SUCVS-FADA") != "76561198000000011"
    assert encode_cs2_friend_code("not-a-steam-id") == ""
    assert encode_cs2_friend_code("") == ""
