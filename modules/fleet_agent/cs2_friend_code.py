"""Alphanumeric CS2 friend code used by «Найти игрока по коду друга».

This is the CS:GO/CS2 code (for example SUCVS-FADA), not the numeric Steam
account id from steam64_to_friend_code(), and not AccountProfile.party_code.
The code is computed from SteamID64. Nothing here writes the account catalog.
"""
from __future__ import annotations

import hashlib
import re
import struct

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_STEAM64_BASE = 76561197960265728
_MASK64 = (1 << 64) - 1
_SHORT = re.compile(rf"^[{_ALPHABET}]{{5}}-[{_ALPHABET}]{{4}}$")


def encode_cs2_friend_code(steam_id64: str) -> str:
    """Return the short code, or an empty string when the SteamID64 is not usable."""
    account = _account_id(steam_id64)
    if account is None:
        return ""
    steamid = int(steam_id64)
    raw = b"CSGO" + struct.pack(">L", account)
    hash_bits = struct.unpack("<L", hashlib.md5(raw[::-1]).digest()[:4])[0]
    result = 0
    for index in range(8):
        id_nibble = (steamid >> (index * 4)) & 0xF
        hash_nibble = (hash_bits >> index) & 1
        mixed = ((result << 4) | id_nibble) & _MASK64
        result = ((((result >> 28) & _MASK64) << 32) | mixed) & _MASK64
        result = ((((result >> 31) & _MASK64) << 32) | ((mixed << 1) | hash_nibble)) & _MASK64
    result = struct.unpack("<Q", struct.pack(">Q", result))[0]
    chars: list[str] = []
    for index in range(13):
        if index in (4, 9):
            chars.append("-")
        chars.append(_ALPHABET[result & 31])
        result >>= 5
    full = "".join(chars)
    if not full.startswith("AAAA-"):
        return ""
    short = full[5:]
    return short if _SHORT.fullmatch(short) else ""


def decode_cs2_friend_code(code: str) -> str:
    """Return SteamID64, or an empty string when the code is not a CS2 friend code."""
    text = "" if code is None else str(code).strip().upper()
    if not _SHORT.fullmatch(text):
        return ""
    compact = ("AAAA-" + text).replace("-", "")
    result = 0
    for index, char in enumerate(compact):
        result |= _ALPHABET.index(char) << (5 * index)
    result = struct.unpack("<Q", struct.pack(">Q", result & _MASK64))[0]
    account = 0
    for _ in range(8):
        result >>= 1
        nibble = result & 0xF
        result >>= 4
        account = (account << 4) | nibble
    if account <= 0 or account > 0xFFFFFFFF:
        return ""
    return str(_STEAM64_BASE + account)


def _account_id(steam_id64: str) -> int | None:
    text = "" if steam_id64 is None else str(steam_id64)
    if not text.isdigit():
        return None
    account = int(text) - _STEAM64_BASE
    if account <= 0 or account > 0xFFFFFFFF:
        return None
    return account
