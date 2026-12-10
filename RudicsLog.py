#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2026  University of Washington.
##
## Redistribution and use in source and binary forms, with or without
## modification, are permitted provided that the following conditions are met:
##
## 1. Redistributions of source code must retain the above copyright notice, this
##    list of conditions and the following disclaimer.
##
## 2. Redistributions in binary form must reproduce the above copyright notice,
##    this list of conditions and the following disclaimer in the documentation
##    and/or other materials provided with the distribution.
##
## 3. Neither the name of the University of Washington nor the names of its
##    contributors may be used to endorse or promote products derived from this
##    software without specific prior written permission.
##
## THIS SOFTWARE IS PROVIDED BY THE UNIVERSITY OF WASHINGTON AND CONTRIBUTORS “AS
## IS” AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
## IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
## DISCLAIMED. IN NO EVENT SHALL THE UNIVERSITY OF WASHINGTON OR CONTRIBUTORS BE
## LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
## CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE
## GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
## HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
## LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT
## OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""RudicsLog.py: a glider's calls from the RUDICS server's log, kept in its mission directory.

rudicsd (with the xinetd service lines) logs every RUDICS call to `/var/log/rudics.log`, one file for every glider on
the server, rotated monthly by logrotate. Each line is `<ISO time with offset> <host> <prog>[<pid>]: <message>`;
all of a call's lines carry its rudicsd pid (xinetd's START/EXIT lines as `pid=<pid>`), and the call names its glider
in `user sgNNN logged in` and the shutdown line's `User: sgNNN`.

Base.py copies the calls that belong to the mission - the glider's user, overlapping one of the mission's comm.log
sessions - into `<mission_dir>/rudics.log`. That copy is only ever appended to, so the lines survive the server's
rotation and a later reprocess, and it feeds comm_merged.log.
"""

import calendar
import gzip
import math
import pathlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

import CommLog
from BaseLog import log_debug, log_error

MISSION_RUDICS_LOG = "rudics.log"
"""The mission directory's copy of its calls' lines."""

SESSION_SLACK_S = 60.0
"""Seconds either side of a comm.log session that a call may still overlap it (clock differences, login time)."""

_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d))\s+\S+\s+"
    r"(?P<prog>rudicsd|xinetd)\[(?P<pid>\d+)\]:\s?(?P<msg>.*)$"
)
_XINETD_RE = re.compile(r"^(?P<what>START|EXIT): rudics\S*\s.*\bpid=(?P<pid>\d+)")
_LOGGED_IN_RE = re.compile(r"\buser (?P<user>\S+) logged in\b")
_SHUTDOWN_USER_RE = re.compile(r"^Rudics daemon shutdown\S*:\s+User: (?P<user>\S+)")
_BYTES_RE = re.compile(r"\bReceived: (?P<received>\d+) bytes Sent: (?P<sent>\d+) bytes\b")
_NO_USER = "(none)"


@dataclass
class RudicsLine:
    """One line of rudics.log that belongs to a call.

    Attributes:
        epoch: The line's time (from its own time stamp and offset).
        pid: The call's rudicsd pid.
        start: The line starts a call (xinetd START, or rudicsd "Starting up").
        end: The line ends a call (rudicsd's shutdown line, or xinetd EXIT).
        user: The login user the line names, if any.
        text: The line as written.
    """

    epoch: float
    pid: int
    start: bool
    end: bool
    user: str | None
    text: str


@dataclass
class RudicsCall:
    """One RUDICS call: every line logged with its rudicsd pid.

    Attributes:
        pid: The rudicsd pid.
        lines: The call's lines, in log order.
        user: The glider's login user, or None if it never logged in.
        ended: A shutdown or xinetd EXIT line has been seen.
        received: Bytes rudicsd received from the glider, from its shutdown line; None when the line doesn't
            give them (older rudicsd, no shutdown line yet).
        sent: Bytes rudicsd sent to the glider, as for received.
    """

    pid: int
    lines: list[RudicsLine] = field(default_factory=list)
    user: str | None = None
    ended: bool = False
    received: int | None = None
    sent: int | None = None

    def window(self) -> tuple[float, float]:
        """The call's time span.

        Returns:
            (first line's time, last line's time), or infinity for the end of a call still in progress.
        """
        return (self.lines[0].epoch, self.lines[-1].epoch if self.ended else math.inf)


def parse_line(text: str) -> RudicsLine | None:
    """Parses one rudics.log line.

    Args:
        text: The line, without its newline.

    Returns:
        The parsed line, or None for anything that isn't a rudicsd or xinetd rudics line.
    """
    match = _LINE_RE.match(text)
    if match is None:
        return None
    try:
        epoch = datetime.fromisoformat(match.group("ts")).timestamp()
    except ValueError:
        return None
    msg = match.group("msg")
    if match.group("prog") == "xinetd":
        xinetd = _XINETD_RE.match(msg)
        if xinetd is None:
            return None
        what = xinetd.group("what")
        return RudicsLine(
            epoch, int(xinetd.group("pid")), what == "START", what == "EXIT", None, text
        )
    user_match = _LOGGED_IN_RE.search(msg) or _SHUTDOWN_USER_RE.match(msg)
    user = user_match.group("user") if user_match is not None else None
    return RudicsLine(
        epoch,
        int(match.group("pid")),
        msg.startswith("Starting up"),
        msg.startswith("Rudics daemon shutdown"),
        None if user == _NO_USER else user,
        text,
    )


def read_calls(lines: Iterable[str]) -> list[RudicsCall]:
    """Groups rudics.log lines into calls.

    A call is every line with its pid. A pid can come round again over a year of logs, so a start line for a pid
    whose call has ended begins a new call.

    Args:
        lines: rudics.log lines, oldest first.

    Returns:
        The calls, in the order they started.
    """
    calls: list[RudicsCall] = []
    current: dict[int, RudicsCall] = {}
    for text in lines:
        line = parse_line(text.rstrip("\n"))
        if line is None:
            continue
        call = current.get(line.pid)
        if call is None or (call.ended and line.start):
            call = RudicsCall(line.pid)
            current[line.pid] = call
            calls.append(call)
        call.lines.append(line)
        if line.user is not None:
            call.user = line.user
        if line.end:
            call.ended = True
            byte_counts = _BYTES_RE.search(line.text)
            if byte_counts is not None:
                call.received = int(byte_counts.group("received"))
                call.sent = int(byte_counts.group("sent"))
    return calls


def session_windows(
    sessions: Iterable[CommLog.ConnectSession],
) -> list[tuple[float, float]]:
    """The comm.log sessions' time spans.

    Args:
        sessions: The comm.log's sessions.

    Returns:
        (connect, disconnect) epoch pairs; infinity for a session with no disconnect yet.
    """
    return [
        (
            float(calendar.timegm(s.connect_ts)),
            float(calendar.timegm(s.disconnect_ts))
            if s.disconnect_ts is not None
            else math.inf,
        )
        for s in sessions
        if s.connect_ts is not None
    ]


def _overlap(call: RudicsCall, window: tuple[float, float]) -> float:
    """How long a call overlaps a session window widened by SESSION_SLACK_S; negative when they don't meet."""
    start, end = call.window()
    w_start, w_end = window
    return min(end, w_end + SESSION_SLACK_S) - max(start, w_start - SESSION_SLACK_S)


def _overlaps(call: RudicsCall, windows: list[tuple[float, float]]) -> bool:
    return any(_overlap(call, window) >= 0 for window in windows)


def match_sessions(
    windows: list[tuple[float, float]], calls: list[RudicsCall]
) -> list[RudicsCall | None]:
    """Pairs each comm.log session with its RUDICS call.

    A session's call is the one that overlaps it most; each call goes to one session at most, the best overlaps
    being paired first.

    Args:
        windows: The sessions' (connect, disconnect) times, from `session_windows`.
        calls: The calls, e.g. from `read_mission_calls`.

    Returns:
        For each window, in order, its call, or None when no call overlaps it.
    """
    pairs = sorted(
        (
            (overlap, ii, jj)
            for ii, window in enumerate(windows)
            for jj, call in enumerate(calls)
            if (overlap := _overlap(call, window)) >= 0
        ),
        key=lambda pair: pair[0],
        reverse=True,
    )
    matched: list[RudicsCall | None] = [None] * len(windows)
    used: set[int] = set()
    for _, ii, jj in pairs:
        if matched[ii] is None and jj not in used:
            matched[ii] = calls[jj]
            used.add(jj)
    return matched


def _read_lines(path: pathlib.Path) -> list[str] | None:
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fi:
                return fi.readlines()
        with path.open(encoding="utf-8", errors="replace") as fi:
            return fi.readlines()
    except (OSError, EOFError) as exception:
        log_debug(f"Could not read {path} ({exception}) - skipping")
        return None


def _rotated(rudics_log: pathlib.Path) -> list[pathlib.Path]:
    """The compressed copies logrotate keeps (`rudics.log.2.gz`, ...), oldest first."""

    def number(p: pathlib.Path) -> int:
        try:
            return int(p.name[len(rudics_log.name) + 1 : -len(".gz")])
        except ValueError:
            return -1

    gz = [
        p for p in rudics_log.parent.glob(f"{rudics_log.name}.*.gz") if number(p) >= 0
    ]
    return sorted(gz, key=number, reverse=True)


def read_mission_calls(mission_dir: pathlib.Path) -> list[RudicsCall]:
    """Reads the calls kept in the mission's own rudics.log.

    Args:
        mission_dir: The mission directory.

    Returns:
        The calls, in the order they started; empty when the mission has no copy (or it can't be read).
    """
    cache = mission_dir / MISSION_RUDICS_LOG
    if not cache.exists():
        log_debug(f"{cache} not found - no RUDICS calls")
        return []
    return read_calls(_read_lines(cache) or [])


def update_mission_cache(
    mission_dir: pathlib.Path,
    user: str,
    windows: list[tuple[float, float]],
    rudics_log: pathlib.Path,
) -> list[tuple[float, str]]:
    """Copies the mission's new calls from the server's rudics.log into the mission's own rudics.log.

    The server's `rudics.log` and `rudics.log.1` are read on every run, so a rotation between two runs loses
    nothing; the older, compressed copies only on the first run (no mission copy yet). A call is the mission's when
    its user is the glider's and it overlaps one of the comm.log sessions (a glider can have more than one mission).
    Lines already copied aren't copied again, and a call still in progress is finished on a later run.

    Args:
        mission_dir: The mission directory.
        user: The glider's login user (sgNNN).
        windows: The comm.log sessions' (connect, disconnect) times, from `session_windows`.
        rudics_log: The server's rudics.log.

    Returns:
        Every line of the mission's copy as (time, line), oldest first; empty if there is none.
    """
    cache = mission_dir / MISSION_RUDICS_LOG
    cached: list[str] = []
    if cache.exists():
        cached = [line.rstrip("\n") for line in _read_lines(cache) or []]

    sources = [rudics_log.with_name(f"{rudics_log.name}.1"), rudics_log]
    if not cache.exists():
        sources = _rotated(rudics_log) + sources
    server_lines: list[str] = []
    read_any = False
    for source in sources:
        if not source.exists():
            log_debug(f"{source} not found")
            continue
        lines = _read_lines(source)
        if lines is not None:
            read_any = True
            server_lines.extend(lines)

    have = set(cached)
    new_lines: list[RudicsLine] = []
    for call in read_calls(server_lines):
        if call.user == user and _overlaps(call, windows):
            new_lines.extend(line for line in call.lines if line.text not in have)
    new_lines.sort(key=lambda line: line.epoch)
    if new_lines or (read_any and not cache.exists()):
        # Created even when empty, so later runs don't read the compressed copies again
        try:
            with cache.open("a") as fo:
                fo.writelines(f"{line.text}\n" for line in new_lines)
        except OSError as exception:
            log_error(
                f"Could not append to {cache} ({exception}) - the new lines are merged but not kept"
            )
        else:
            log_debug(f"Added {len(new_lines)} line(s) to {cache}")

    merged: list[tuple[float, str]] = []
    for text in cached:
        line = parse_line(text)
        if line is not None:
            merged.append((line.epoch, text))
    merged.extend((line.epoch, line.text) for line in new_lines)
    merged.sort(key=lambda pair: pair[0])
    return merged
