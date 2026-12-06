"""Parse CS2 `status` / scoreboard text into a MatchFingerprint.

Only an explicit server endpoint or anonymous GAME SERVER Steam identity is
evidence. Player names are optional metadata, never proof of a common server.
"""
from __future__ import annotations

import re
import ipaddress
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from core.wingman_fleet.match_proof import MAX_FINGERPRINT_AGE_SEC

from core.wingman_fleet.models import MatchFingerprint

_CHANNEL = re.compile(r"^\[[A-Za-z][A-Za-z0-9_ ]*\]\s*")
_IP = re.compile(r"^(?:udp/ip|ip)\s*[:=]\s*(\S+)", re.I)
_CONNECTED = re.compile(r"^(?:Client:\s*)?Connected(?:\s+to)?\s+(.+)$", re.I)
_ANON_SERVER = re.compile(r"^=?\[A:([1-4]):(\d+):(\d+)\](?::0)?$")
_QUOTED = re.compile(r'"([^"]{2,32})"')
class StatusUnavailable(RuntimeError):
    """No fresh, unambiguous, process-bound status response was obtained."""


@dataclass(frozen=True)
class StatusProof:
    fingerprint: MatchFingerprint
    captured_at: float
    binding: tuple
    scope: tuple[str, str]

    def current(self, binding: tuple, scope: tuple[str, str], now: float) -> MatchFingerprint | None:
        age = now - self.captured_at
        if (not binding or not all(scope) or binding != self.binding or scope != self.scope
                or not 0 <= age <= MAX_FINGERPRINT_AGE_SEC):
            return None
        return replace(self.fingerprint, observed_age_sec=age)


def _server_identity(value: str) -> str:
    value = value.strip().strip("'\"")
    match = _ANON_SERVER.fullmatch(value)
    if match:
        universe, account, instance = map(int, match.groups())
        if 0 < account < 2**32 and 0 <= instance < 2**20:
            return f"steam:[A:{universe}:{account}:{instance}]"
        return ""
    return server_endpoint(value)


def server_endpoint(value: object) -> str:
    """Only an explicit server IP:port; a hostname or client SteamID is not one."""
    if not isinstance(value, str):
        return ""
    try:
        host, port = value.strip().rstrip(",").rsplit(":", 1)
        address = ipaddress.ip_address(host.strip("[]"))
        number = int(port)
        if not 1 <= number <= 65535 or address.is_loopback or address.is_unspecified or address.is_multicast:
            return ""
        return f"[{address}]:{number}" if address.version == 6 else f"{address}:{number}"
    except (ValueError, TypeError):
        return ""


def parse_status(text: str, *, observed_age_sec: float = 0.0) -> MatchFingerprint | None:
    if not (text or "").strip():
        return None
    identities = set()
    # Actual CS2 status header: Client: Connected [<remote>] [last packet ...].
    # Anchoring excludes addresses in chat, player rows and relay diagnostics.
    for raw in text.splitlines():
        line = _CHANNEL.sub("", raw.strip())
        connected = _CONNECTED.fullmatch(line)
        if connected:
            remote = connected.group(1).strip()
            remote = re.sub(r"\s+\[last packet .*$", "", remote, flags=re.I)
            # Outer brackets belong to Connected [%s], not to Steam3.
            if remote.startswith("[") and remote.endswith("]") and not remote.startswith("[A:"):
                remote = remote[1:-1]
            token = _server_identity(remote)
            if token:
                identities.add(token)
        ip = _IP.fullmatch(line)
        if ip:
            token = server_endpoint(ip.group(1))
            if token:
                identities.add(token)
    # No guessed mapping between a Steam server and an IP, or first-IP wins.
    token = next(iter(identities)) if len(identities) == 1 else ""
    names = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.lower().startswith(("udp", "hostname", "version", "os", "players", "# userid")):
            continue
        quoted = _QUOTED.findall(line)
        if quoted:
            names.append(quoted[0])
    if not names:
        names = [m.group(1) for m in _QUOTED.finditer(text)]
    if not token and not names:
        return None
    return MatchFingerprint(token, tuple(dict.fromkeys(names)), observed_age_sec)


def capture_status(game_dir: Path, run_console, *, cancelled=lambda: False,
                   clock=time.monotonic, sleep=time.sleep, timeout_sec: float = 3.0):
    """One status query and one condump, using the installed CS2 command.

    Ignore ALL existing files, require two exact random echo lines in a newly
    created dump, and parse only that slice. No logging/launch settings change.
    The owned dump is removed; console history is never exported.
    """
    game_dir = game_dir.resolve(strict=True)
    patterns = ("condump*.txt", "condump*.log")
    existing = {p.resolve() for pattern in patterns for p in game_dir.glob(pattern)}
    nonce = uuid.uuid4().hex
    begin, end = f"RIP_STATUS_BEGIN_{nonce}", f"RIP_STATUS_END_{nonce}"
    started = clock()
    if cancelled():
        raise StatusUnavailable("status cancelled")
    run_console(f"echo {begin}", "status", f"echo {end}", "condump")
    while clock() - started <= timeout_sec:
        if cancelled():
            raise StatusUnavailable("status cancelled")
        found = []
        for pattern in patterns:
            for path in game_dir.glob(pattern):
                if path.resolve() in existing or path.is_symlink() or path.parent.resolve() != game_dir:
                    continue
                try:
                    with path.open("rb") as source:
                        source.seek(max(0, path.stat().st_size - 512 * 1024))
                        lines = source.read(512 * 1024).decode("utf-8", "replace").splitlines()
                except OSError:
                    continue
                clean = [_CHANNEL.sub("", line.strip()) for line in lines]
                if clean.count(begin) == 1 and clean.count(end) == 1:
                    first, last = clean.index(begin), clean.index(end)
                    if first < last:
                        found.append((path, "\n".join(clean[first + 1:last])))
        if len(found) > 1:
            raise StatusUnavailable("ambiguous status dumps")
        if found:
            path, body = found[0]
            try:
                fp = parse_status(body, observed_age_sec=clock() - started)
            finally:
                path.unlink()  # Only this query's new file, identified by both nonces.
            if fp is None or not fp.server_token:
                raise StatusUnavailable("UNVERIFIED: status contains no unique server identity")
            return fp, started
        sleep(0.05)
    raise StatusUnavailable("UNVERIFIED: fresh condump unavailable (console/condump or write access)")


def fingerprint_from_names(server_token: str, names: tuple[str, ...], *,
                           observed_age_sec: float = 0.0) -> MatchFingerprint | None:
    names = tuple(n for n in names if n)
    if not server_token and len(names) < 2:
        return None
    return MatchFingerprint(server_token, names, observed_age_sec)
