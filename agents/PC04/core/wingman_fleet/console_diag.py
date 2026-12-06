"""Read-only diagnostic parse of a saved CS2 console log.

A Valve session is opened only by a datagram ticket line that carries both
``match_id`` and ``server steamid``. Project ids such as ``gsi-1`` and
``search-<hex>`` are not Valve sessions. Nothing here starts a search or
accepts a match, and the log file is never written.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

_STAMP = re.compile(r"^(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2})")
_TICKET = re.compile(
    r"Received Steam datagram ticket for server steamid:(\S+) vport \d+\. match_id=(\S+)"
)
_RESERVE = re.compile(r"CheckServerReservation(?!Response).*?=\[(A:\d+:\d+:\d+)\]")
_LOCAL_MATCH = re.compile(r"^(?:gsi-\d+|search-[0-9a-fA-F]+)$")
_VALVE_MATCH = re.compile(r"^\d{16,}$")
_VALVE_STEAM = re.compile(r"^\d{17}$")
_LOADING = "-> CSGO_GAME_UI_STATE_LOADINGSCREEN"
_INGAME = "-> CSGO_GAME_UI_STATE_INGAME"
_LEFT_FOR_MENU = (
    "CSGO_GAME_UI_STATE_INGAME -> CSGO_GAME_UI_STATE_MAINMENU",
    "CSGO_GAME_UI_STATE_PAUSEMENU -> CSGO_GAME_UI_STATE_MAINMENU",
)
_MARKS = frozenset({"search_started", "confirm", "cancelled", "error", "in_game"})


@dataclass(frozen=True)
class SourceLine:
    number: int
    text: str


@dataclass(frozen=True)
class ClientMark:
    """One observation supplied by the caller. This module does not read the screen."""

    kind: str
    at: str = ""
    detail: str = ""


@dataclass
class LogSession:
    match_id: str
    server_steamid: str
    steam3: str = ""
    ticket_at: str = ""
    loading_at: str = ""
    ingame_at: str = ""
    main_menu_at: str = ""
    ticket_repeats: int = 1
    contradictory: tuple[str, ...] = ()
    lines: list[SourceLine] = field(default_factory=list)

    @property
    def load_delay_sec(self) -> int | None:
        return _delta(self.ticket_at, self.loading_at)


@dataclass
class Report:
    sessions: list[LogSession] = field(default_factory=list)
    incomplete: list[SourceLine] = field(default_factory=list)
    damaged: list[SourceLine] = field(default_factory=list)
    local_ids: list[SourceLine] = field(default_factory=list)
    before_cycle: list[ClientMark] = field(default_factory=list)
    cycles: list[tuple[ClientMark, tuple[ClientMark, ...]]] = field(default_factory=list)


def read_log(path: Path | str) -> str:
    """Read a saved log. The file is not created or modified."""
    return Path(path).read_text(encoding="utf-8", errors="replace")


def analyze(text: str, marks: tuple[ClientMark, ...] | list[ClientMark] = ()) -> Report:
    report = Report()
    sessions: dict[str, LogSession] = {}
    order: list[str] = []
    current: LogSession | None = None
    pending: list[tuple[str, str, SourceLine]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\n")
        source = SourceLine(number, line)
        ticket = _TICKET.search(line)
        if "Received Steam datagram ticket" in line and ticket is None:
            report.damaged.append(source)
            continue
        if ticket:
            current = _take_ticket(report, sessions, order, current, pending, source, ticket)
            continue
        reserve = _RESERVE.search(line)
        if reserve:
            pending.append((_stamp_text(line), reserve.group(1), source))
            continue
        if current is None:
            continue
        if _LOADING in line and not current.loading_at:
            current.loading_at = _stamp_text(line)
            current.lines.append(source)
        elif _INGAME in line and not current.ingame_at:
            current.ingame_at = _stamp_text(line)
            current.lines.append(source)
        elif any(item in line for item in _LEFT_FOR_MENU) and not current.main_menu_at:
            current.main_menu_at = _stamp_text(line)
            current.lines.append(source)
    _flush_pending(sessions, order, pending, report.incomplete)
    for session in sessions.values():
        session.lines.sort(key=lambda source: source.number)
    report.sessions = [sessions[key] for key in order]
    _cycles(report, marks)
    return report


def format_report(report: Report) -> str:
    rows = [f"sessions={len(report.sessions)}"]
    for session in report.sessions:
        delay = "" if session.load_delay_sec is None else str(session.load_delay_sec)
        conflict = ",".join(session.contradictory)
        rows.append(
            "session match_id={0} server_steamid={1} steam3={2} ticket_at={3} "
            "loading_at={4} ingame_at={5} load_delay_sec={6} ticket_repeats={7} "
            "contradictory={8}".format(
                session.match_id, session.server_steamid, session.steam3, session.ticket_at,
                session.loading_at, session.ingame_at, delay, session.ticket_repeats, conflict,
            )
        )
        for source in session.lines:
            rows.append(f"line {source.number}: {source.text}")
    for source in report.incomplete:
        rows.append(f"incomplete line {source.number}: {source.text}")
    for source in report.damaged:
        rows.append(f"damaged line {source.number}: {source.text}")
    for source in report.local_ids:
        rows.append(f"local line {source.number}: {source.text}")
    for mark in report.before_cycle:
        rows.append(f"before_cycle {mark.kind} at={mark.at} {mark.detail}".rstrip())
    for start, marks in report.cycles:
        rows.append(f"cycle search_started at={start.at} {start.detail}".rstrip())
        for mark in marks:
            rows.append(f"cycle_mark {mark.kind} at={mark.at} {mark.detail}".rstrip())
    return "\n".join(rows)


def _take_ticket(report, sessions, order, current, pending, source, ticket):
    steamid, match_id = ticket.group(1), ticket.group(2)
    if _LOCAL_MATCH.fullmatch(match_id):
        report.local_ids.append(source)
        return current
    if not _VALVE_MATCH.fullmatch(match_id) or not _VALVE_STEAM.fullmatch(steamid):
        report.damaged.append(source)
        return current
    stamp = _stamp_text(source.text)
    session = sessions.get(match_id)
    if session is None:
        session = LogSession(match_id, steamid, ticket_at=stamp)
        sessions[match_id] = session
        order.append(match_id)
    elif session.server_steamid != steamid:
        if steamid not in session.contradictory:
            session.contradictory = session.contradictory + (steamid,)
    else:
        session.ticket_repeats += 1
    session.lines.append(source)
    kept: list[tuple[str, str, SourceLine]] = []
    for item in pending:
        if item[0] == stamp:
            _add_steam3(session, item)
        elif current is not None and item[1] == current.steam3:
            _add_steam3(current, item)
        else:
            kept.append(item)
    pending[:] = kept
    return session


def _add_steam3(session: LogSession, item: tuple[str, str, SourceLine]) -> None:
    _steam, steam3, source = item
    if not session.steam3:
        session.steam3 = steam3
    session.lines.append(source)


def _flush_pending(sessions, order, pending, incomplete) -> None:
    last = sessions[order[-1]] if order else None
    for stamp, steam3, source in pending:
        if last is not None and steam3 == last.steam3:
            _add_steam3(last, (stamp, steam3, source))
        else:
            incomplete.append(source)


def _cycles(report: Report, marks) -> None:
    cycle: list[ClientMark] | None = None
    for mark in marks:
        if mark.kind not in _MARKS:
            continue
        if mark.kind == "search_started":
            if cycle is not None:
                report.cycles.append((cycle[0], tuple(cycle[1:])))
            cycle = [mark]
            continue
        if cycle is None:
            report.before_cycle.append(mark)
        else:
            cycle.append(mark)
    if cycle is not None:
        report.cycles.append((cycle[0], tuple(cycle[1:])))


def _stamp_text(line: str) -> str:
    found = _STAMP.match(line)
    return found.group(0) if found else ""


def _parts(stamp: str) -> tuple[int, int, int, int, int] | None:
    found = _STAMP.match(stamp)
    if not found:
        return None
    return tuple(int(part) for part in found.groups())  # type: ignore[return-value]


def console_log_beside(cs2_exe: Path | str) -> Path:
    """``game/csgo/console.log`` next to a ``game/bin/win64/cs2.exe`` path."""
    root = Path(cs2_exe).parent
    if root.name.lower() == "win64":
        root = root.parent
    if root.name.lower() == "bin":
        root = root.parent
    return root / "csgo" / "console.log"


class ConsoleTail:
    """Read only the bytes appended after a search starts.

    The file is never written. Bytes already in the log at ``begin`` are not
    parsed. A replaced or truncated file drops the previous report.
    """

    def __init__(self, clock=time.time, log: Callable[[str], None] | None = None):
        self.clock = clock
        self.log = log or (lambda _message: None)
        self.path: Path | None = None
        self.active = False
        self.searching = False
        self.offset: int | None = None
        self.identity: tuple | None = None
        self.events: list[tuple[str, str, str]] = []
        self.marks: list[ClientMark] = []
        self._text = ""
        self._partial = ""
        self._last_error = ""
        self._seen: set[str] = set()

    def begin(self, path: Path | str | None) -> None:
        self.path = None if path is None else Path(path)
        self.active = True
        self.offset = None
        self.identity = None
        self.events.clear()
        self.marks.clear()
        self._text = ""
        self._partial = ""
        self._last_error = ""
        self._seen.clear()
        self._event("search_started", "" if self.path is None else str(self.path))
        self._seek_end()

    def mark(self, kind: str, detail: str = "") -> None:
        if kind not in _MARKS or kind in self._seen:
            return
        self._seen.add(kind)
        self._event(kind, detail)

    def poll(self) -> Report:
        if self.active:
            self._read_new()
        return self.report

    def view(self) -> dict:
        """Technical state of the open watch. The log file is not read here."""
        if not self.active:
            return {"watching": False, "log": "", "last_event": "", "network": False, "error": ""}
        error = self._last_error
        if error == "log_unavailable" or self.offset is None:
            log = "unavailable"
        else:
            log = "available"
        network = False
        if self._text:
            network = any(item.match_id for item in self.report.sessions)
        return {
            "watching": self.active,
            "log": log,
            "last_event": self.events[-1][0] if self.events else "",
            "network": network,
            "error": error,
        }

    @property
    def report(self) -> Report:
        return analyze(self._text, self.marks)

    def _seek_end(self) -> None:
        if self.path is None:
            self._error("log_unavailable")
            return
        try:
            stat = self.path.stat()
        except OSError:
            self._error("log_unavailable")
            return
        self.offset = stat.st_size
        self.identity = _file_identity(stat)
        self._last_error = ""

    def _read_new(self) -> None:
        if self.path is None:
            self._error("log_unavailable")
            return
        try:
            stat = self.path.stat()
        except OSError:
            self._error("log_unavailable")
            return
        identity = _file_identity(stat)
        if self.offset is None:
            self.offset = stat.st_size
            self.identity = identity
            self._last_error = ""
            self._event("log_ready", str(self.path))
            return
        if identity != self.identity or stat.st_size < self.offset:
            self._text = ""
            self._partial = ""
            self.offset = 0
            self.identity = identity
            self._error("cs2_log_restart")
        if stat.st_size == self.offset:
            return
        try:
            with self.path.open("rb") as source:
                source.seek(self.offset)
                data = source.read(stat.st_size - self.offset)
        except OSError:
            self._error("log_read")
            return
        self.offset += len(data)
        self._last_error = ""
        self._append(data.decode("utf-8", "replace"))

    def _append(self, data: str) -> None:
        chunk = self._partial + data
        if chunk.endswith("\n"):
            self._partial = ""
            complete = chunk
        else:
            head, _, tail = chunk.rpartition("\n")
            self._partial = tail
            complete = head + "\n" if head else ""
        if not complete:
            return
        known = {session.match_id for session in self.report.sessions}
        self._text += complete
        for session in self.report.sessions:
            if session.match_id not in known:
                self._event("session", f"match_id={session.match_id} server_steamid={session.server_steamid}")

    def _event(self, kind: str, detail: str) -> None:
        stamp = _clock_stamp(self.clock())
        self.events.append((stamp, kind, detail))
        if kind in _MARKS:
            self.marks.append(ClientMark(kind, stamp, detail))
        self.log(f"console diag: {stamp} {kind} {detail}".rstrip())

    def _error(self, detail: str) -> None:
        if detail == self._last_error:
            return
        self._last_error = detail
        self._event("error", detail)


def follow_observation(tail: ConsoleTail, *, searching: bool, screen: str, path: Path | str | None) -> Report:
    """Start a tail on the rising edge of an already confirmed search timer.

    The picture does not end the watch. It closes when the log records a return
    to the main menu. The parsed session remains stored and is not published.
    """
    was = tail.searching
    if searching and not was:
        tail.begin(path)
    tail.searching = searching
    if tail.active and screen == "match_confirm":
        tail.mark("confirm")
    elif tail.active and screen == "in_match":
        tail.mark("in_game")
    report = tail.poll()
    if tail.active and report.sessions and report.sessions[-1].main_menu_at:
        tail.active = False
    return report


def _file_identity(stat) -> tuple:
    return (getattr(stat, "st_dev", 0), getattr(stat, "st_ino", 0), getattr(stat, "st_ctime_ns", 0))


def _clock_stamp(moment: float) -> str:
    return time.strftime("%m/%d %H:%M:%S", time.localtime(moment))


def _delta(start: str, end: str) -> int | None:
    left, right = _parts(start), _parts(end)
    if left is None or right is None or left[:2] != right[:2]:
        return None
    return (right[2] * 3600 + right[3] * 60 + right[4]) - (left[2] * 3600 + left[3] * 60 + left[4])
