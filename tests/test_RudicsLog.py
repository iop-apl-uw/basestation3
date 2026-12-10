# -*- python-fmt -*-

## Copyright (c) 2024, 2025, 2026  University of Washington.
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

"""Tests for RudicsLog: parsing rudics.log, grouping calls, and the mission's copy."""

import calendar
import gzip
import logging
import math
import pathlib
import time

import pytest

import CommLog
import RudicsLog

# Real calls from seaglider.pub's rudics.log (2026-12-08/09), trimmed
SG686_CALL = """\
2026-12-09T03:35:00.399569+00:00 seaglider xinetd[649523]: START: rudics pid=701110
2026-12-09T03:35:00.401758+00:00 seaglider rudicsd[701110]: Starting up
2026-12-09T03:35:00.401956+00:00 seaglider rudicsd[701110]: Rudics connection initiated[12.47.179.51]:  UnixEpoch: 1796787300s
2026-12-09T03:35:00.402006+00:00 seaglider rudicsd[701110]: /dev/pts/0: launching /bin/login (pid 701111)
2026-12-09T03:35:08.297871+00:00 seaglider rudicsd[701110]: /dev/pts/0: user sg686 logged in (uid 3906) UnixEpoch: 1796787308s
2026-12-09T03:38:24.856263+00:00 seaglider rudicsd[701110]: Child 701111 exited (status 0)
2026-12-09T03:38:24.856416+00:00 seaglider rudicsd[701110]: Rudics daemon shutdown[12.47.179.51]: User: sg686 Ended: logout UnixEpoch: 1796787504s Duration: 204s Received: 45820 bytes Sent: 1214 bytes
2026-12-09T03:38:24.856677+00:00 seaglider xinetd[649523]: EXIT: rudics status=0 pid=701110 duration=204(sec)
"""
SG686_CALL_LINES = 8

# Old-format shutdown (no Ended:), local test login
SG686_OLD_CALL = """\
2026-12-08T21:20:43.795232+00:00 seaglider rudicsd[603320]: Starting up
2026-12-08T21:21:26.078794+00:00 seaglider rudicsd[603320]: /dev/pts/5: user sg686 logged in (uid 3906) UnixEpoch: 1796764886s
2026-12-08T21:21:29.554188+00:00 seaglider rudicsd[603320]: Child signaled: Child exited (17)
2026-12-08T21:21:29.554409+00:00 seaglider rudicsd[603320]: Rudics daemon shutdown[127.0.0.1]: User: sg686 UnixEpoch: 1796764889s Duration: 46s
"""

NO_LOGIN_CALL = """\
2026-12-08T21:04:46.071487+00:00 seaglider rudicsd[585760]: Starting up
2026-12-08T21:05:46.189219+00:00 seaglider rudicsd[585760]: Rudics daemon shutdown[127.0.0.1]: User: (none) Ended: no login UnixEpoch: 1796763946s Duration: 60s Received: 22 bytes Sent: 42 bytes
"""

SG602_CALL = """\
2026-12-09T08:55:06.912345+00:00 seaglider rudicsd[736450]: Starting up
2026-12-09T08:55:07.129051+00:00 seaglider rudicsd[736450]: /dev/pts/5: pty reset by login (EIO for 100 ms) - resumed
2026-12-09T08:55:16.374714+00:00 seaglider rudicsd[736450]: /dev/pts/5: user sg602 logged in (uid 4717) UnixEpoch: 1796806516s
2026-12-09T08:57:04.737831+00:00 seaglider rudicsd[736450]: Rudics daemon shutdown[12.47.179.51]: User: sg602 Ended: logout UnixEpoch: 1796806624s Duration: 118s Received: 14922 bytes Sent: 880 bytes
"""

FOREIGN = """\
2026-12-09T03:36:00.000000+00:00 seaglider CRON[1234]: (root) CMD (run-parts /etc/cron.hourly)
2026-12-09T03:36:01.000000+00:00 seaglider xinetd[649523]: START: ftp pid=999
not a log line at all
"""


def epoch(iso: str) -> float:
    return float(calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")))


# The comm.log sessions (sg686 2026_09_18_TH_Line)
SG686_0335 = (epoch("2026-12-09T03:35:05Z"), epoch("2026-12-09T03:38:24Z"))
SG686_2121 = (epoch("2026-12-08T21:21:22Z"), epoch("2026-12-08T21:21:29Z"))


def test_parse_line_kinds() -> None:
    lines = [RudicsLog.parse_line(t) for t in SG686_CALL.splitlines()]
    assert all(line is not None for line in lines)
    start, starting_up, *_, shutdown, exit_ = [line for line in lines if line is not None]
    assert (start.pid, start.start, start.end) == (701110, True, False)
    assert starting_up.start and not starting_up.end
    assert (shutdown.end, shutdown.user) == (True, "sg686")
    assert (exit_.pid, exit_.end) == (701110, True)
    assert lines[4] is not None and lines[4].user == "sg686"
    assert lines[4].epoch == pytest.approx(1796787308.297871)
    old = RudicsLog.parse_line(SG686_OLD_CALL.splitlines()[-1])
    assert old is not None and (old.end, old.user) == (True, "sg686")
    no_login = RudicsLog.parse_line(NO_LOGIN_CALL.splitlines()[-1])
    assert no_login is not None and no_login.end and no_login.user is None


def test_parse_line_offset_not_assumed_utc() -> None:
    """madrona stamps its local zone: the offset is honoured."""
    line = RudicsLog.parse_line(
        "2026-12-08T13:21:26.000000-08:00 madrona rudicsd[42]: /dev/pts/3: user sg999 logged in (uid 1001) UnixEpoch: 1796764886s"
    )
    assert line is not None
    assert line.epoch == epoch("2026-12-08T21:21:26Z")


@pytest.mark.parametrize(
    "text",
    [
        *FOREIGN.splitlines(),
        "2026-13-45T25:00:00.000000+00:00 seaglider rudicsd[1]: Starting up",
    ],
)
def test_parse_line_not_rudics(text: str) -> None:
    assert RudicsLog.parse_line(text) is None


def test_read_calls_groups_by_pid() -> None:
    calls = RudicsLog.read_calls((SG686_OLD_CALL + NO_LOGIN_CALL + SG686_CALL + FOREIGN).splitlines(keepends=True))
    assert [(c.pid, c.user, c.ended, len(c.lines)) for c in calls] == [
        (603320, "sg686", True, 4),
        (585760, None, True, 2),
        (701110, "sg686", True, SG686_CALL_LINES),
    ]


def test_read_calls_pid_reuse_and_open_call() -> None:
    """A start line for a pid whose call ended begins a new call; a call with no end is still open."""
    reused = SG602_CALL.replace("2026-12-09T08:", "2026-12-10T08:").splitlines()[:3]
    calls = RudicsLog.read_calls(SG602_CALL.splitlines() + reused)
    assert len(calls) == 2
    assert calls[0].ended and not calls[1].ended
    assert calls[1].window() == (pytest.approx(epoch("2026-12-10T08:55:06Z") + 0.912345), math.inf)


def test_session_windows() -> None:
    closed = CommLog.ConnectSession(time.gmtime(SG686_0335[0]), None)
    closed.disconnect_ts = time.gmtime(SG686_0335[1])
    still_open = CommLog.ConnectSession(time.gmtime(SG686_2121[0]), None)
    assert RudicsLog.session_windows([closed, still_open]) == [SG686_0335, (SG686_2121[0], math.inf)]


def server_log(tmp_path: pathlib.Path, text: str, name: str = "rudics.log") -> pathlib.Path:
    log_dir = tmp_path / "var_log"
    log_dir.mkdir(exist_ok=True)
    path = log_dir / name
    if name.endswith(".gz"):
        with gzip.open(path, "wt") as fo:
            fo.write(text)
    else:
        path.write_text(text)
    return log_dir / "rudics.log"


def mission(tmp_path: pathlib.Path, name: str = "mission_dir") -> pathlib.Path:
    path = tmp_path / name
    path.mkdir()
    return path


def test_cache_takes_only_the_missions_calls(tmp_path: pathlib.Path) -> None:
    rudics_log = server_log(tmp_path, SG686_OLD_CALL + NO_LOGIN_CALL + SG602_CALL + SG686_CALL + FOREIGN)
    mission_dir = mission(tmp_path)
    merged = RudicsLog.update_mission_cache(mission_dir, "sg686", [SG686_0335], rudics_log)
    assert [text for _, text in merged] == SG686_CALL.splitlines()
    assert (mission_dir / "rudics.log").read_text() == SG686_CALL
    # A second run adds nothing twice
    again = RudicsLog.update_mission_cache(mission_dir, "sg686", [SG686_0335], rudics_log)
    assert again == merged
    assert (mission_dir / "rudics.log").read_text() == SG686_CALL


def test_cache_two_missions_split_by_session(tmp_path: pathlib.Path) -> None:
    """One glider, two missions: each gets the calls overlapping its own comm.log sessions."""
    rudics_log = server_log(tmp_path, SG686_OLD_CALL + SG686_CALL)
    a = RudicsLog.update_mission_cache(mission(tmp_path, "a"), "sg686", [SG686_0335], rudics_log)
    b = RudicsLog.update_mission_cache(mission(tmp_path, "b"), "sg686", [SG686_2121], rudics_log)
    assert {text for _, text in a} == set(SG686_CALL.splitlines())
    assert {text for _, text in b} == set(SG686_OLD_CALL.splitlines())


def test_cache_finishes_an_open_call(tmp_path: pathlib.Path) -> None:
    """Base.py runs before rudicsd's shutdown: the rest of the call comes in on the next run."""
    lines = SG686_CALL.splitlines(keepends=True)
    rudics_log = server_log(tmp_path, "".join(lines[:5]))
    mission_dir = mission(tmp_path)
    open_session = [(SG686_0335[0], math.inf)]
    first = RudicsLog.update_mission_cache(mission_dir, "sg686", open_session, rudics_log)
    assert len(first) == 5
    rudics_log.write_text(SG686_CALL)
    second = RudicsLog.update_mission_cache(mission_dir, "sg686", [SG686_0335], rudics_log)
    assert [text for _, text in second] == SG686_CALL.splitlines()
    assert (mission_dir / "rudics.log").read_text() == SG686_CALL


def test_cache_rotated_files(tmp_path: pathlib.Path) -> None:
    """.1 is read every run; the .gz copies only when the mission has no copy yet."""
    rudics_log = server_log(tmp_path, SG686_OLD_CALL, "rudics.log.2.gz")
    server_log(tmp_path, SG686_CALL, "rudics.log.1")
    rudics_log.write_text("")  # just rotated
    (rudics_log.parent / "rudics.log.3.gz").write_bytes(b"not gzip")
    (rudics_log.parent / "rudics.log.old.gz").write_bytes(b"not a logrotate name")
    mission_dir = mission(tmp_path)
    both = [SG686_2121, SG686_0335]
    first = RudicsLog.update_mission_cache(mission_dir, "sg686", both, rudics_log)
    assert {text for _, text in first} == set((SG686_OLD_CALL + SG686_CALL).splitlines())
    assert [t for t, _ in first] == sorted(t for t, _ in first)
    # A call only in a .gz file isn't picked up once the mission has its copy
    server_log(tmp_path, SG686_OLD_CALL.replace("603320", "603999").replace(":21:", ":22:"), "rudics.log.2.gz")
    second = RudicsLog.update_mission_cache(mission_dir, "sg686", both, rudics_log)
    assert second == first


def test_cache_no_server_log(tmp_path: pathlib.Path) -> None:
    """No rudics.log (no RUDICS on this server): nothing merged, no mission copy made."""
    mission_dir = mission(tmp_path)
    assert RudicsLog.update_mission_cache(mission_dir, "sg686", [SG686_0335], tmp_path / "rudics.log") == []
    assert not (mission_dir / "rudics.log").exists()


def test_cache_created_empty_after_first_read(tmp_path: pathlib.Path) -> None:
    """The first read makes the mission copy even with no calls, so the .gz files aren't read again."""
    rudics_log = server_log(tmp_path, SG602_CALL)
    mission_dir = mission(tmp_path)
    assert RudicsLog.update_mission_cache(mission_dir, "sg686", [SG686_0335], rudics_log) == []
    assert (mission_dir / "rudics.log").read_text() == ""


def test_cache_unwritable(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """The mission copy can't be written: logged, and the new lines are still merged."""
    rudics_log = server_log(tmp_path, SG686_CALL)
    mission_dir = mission(tmp_path)
    (mission_dir / "rudics.log").mkdir()
    with caplog.at_level(logging.DEBUG):
        merged = RudicsLog.update_mission_cache(mission_dir, "sg686", [SG686_0335], rudics_log)
    assert len(merged) == SG686_CALL_LINES
    assert "Could not append to" in caplog.text


def test_cache_skips_unparseable_cached_lines(tmp_path: pathlib.Path) -> None:
    mission_dir = mission(tmp_path)
    (mission_dir / "rudics.log").write_text("a stray line\n" + SG686_CALL)
    merged = RudicsLog.update_mission_cache(mission_dir, "sg686", [SG686_0335], tmp_path / "rudics.log")
    assert [text for _, text in merged] == SG686_CALL.splitlines()


def test_read_calls_byte_counts() -> None:
    """The shutdown line's byte counts; None for an old-format shutdown and for a call still open."""
    open_call = SG686_CALL.splitlines()[:5]
    calls = RudicsLog.read_calls(SG686_CALL.splitlines() + SG686_OLD_CALL.splitlines())
    calls += RudicsLog.read_calls(open_call)
    assert [(c.received, c.sent) for c in calls] == [(45820, 1214), (None, None), (None, None)]


def test_read_mission_calls(tmp_path: pathlib.Path) -> None:
    mission_dir = mission(tmp_path)
    assert RudicsLog.read_mission_calls(mission_dir) == []
    (mission_dir / RudicsLog.MISSION_RUDICS_LOG).write_text(SG686_OLD_CALL + SG686_CALL)
    calls = RudicsLog.read_mission_calls(mission_dir)
    assert [(c.pid, c.received) for c in calls] == [(603320, None), (701110, 45820)]


def test_match_sessions() -> None:
    """Each session gets the call overlapping it most, a call goes to one session, no call gives None."""
    calls = RudicsLog.read_calls((SG686_OLD_CALL + SG686_CALL).splitlines())
    # A second session right after 03:35, inside the slack of the same call
    after = (SG686_0335[1] + 10.0, SG686_0335[1] + 20.0)
    nowhere = (epoch("2026-12-10T00:00:00Z"), epoch("2026-12-10T00:05:00Z"))
    matched = RudicsLog.match_sessions([after, SG686_0335, SG686_2121, nowhere], calls)
    assert [c.pid if c is not None else None for c in matched] == [None, 701110, 603320, None]
