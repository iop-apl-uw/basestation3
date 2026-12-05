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

"""CommLog.process_comm_log."""

import logging
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import CommLog
import GPS


def test_scan_back_prints_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """scan_back finds the last Connected line without writing the lines it scans to stdout."""
    comm_log = tmp_path / "comm.log"
    comm_log.write_text(
        "Connected at 2026-08-08T11:21:07Z (sg180)\nlogged in\nDisconnected at 2026-08-08T11:30:00Z\n"
        "Connected at 2026-08-08T12:21:07Z (sg180)\nlogged in\n"
    )
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    _, start_pos, _, _, status = CommLog.process_comm_log(comm_log, base_opts, scan_back=True)
    assert status == 0 and start_pos is not None
    assert capsys.readouterr().out == ""


def test_dive_num_without_call_counter() -> None:
    """A session with a dive number but no call counter gives 0, not None (names are built from it)."""
    session = CommLog.ConnectSession(time.gmtime(0), "UTC")
    session.dive_num = 42
    comm_log = CommLog.CommLog([session], [], {}, {})
    assert comm_log.get_last_dive_num_and_call_counter() == (42, 0)
    session.calls_made = 3
    assert comm_log.get_last_dive_num_and_call_counter() == (42, 3)
    session.call_cycle = 5
    assert comm_log.get_last_dive_num_and_call_counter() == (42, 5)


def test_counter_line_with_hangup_logs_no_gps_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A hangup appended to a counter line (sg238, 2026-10-30) is warned about once, not logged as a bad GPS line."""
    comm_log = tmp_path / "comm.log"
    comm_log.write_text(
        "Connected at 2026-10-28T22:00:26Z (sg238)\nlogged in\n"
        "3:0:1:2:0:114:-3:1549:2194:201:-60.9:-0.01:20.4:15.33:0.00:8.59:42.7:16.4:0.0:-1.1 "
        "GPS,281026,213315,4739.311,-12219.055,2,0.8,4,15.0\n"
        "Disconnected at 2026-10-28T22:10:00Z (normal)\n\n\n"
        "Connected at 2026-10-30T19:40:39Z (sg238)\nlogged in\n"
        "3:0:1:0:0:116:0:1551:2202:202:-88.5:-0.06:18.8:15.53:0.00:8.53:43.5:15.8:0.0:-1.0 "
        "Disconnected at 2026-10-30T19:41:20Z (hangup)\n"
    )
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    with caplog.at_level(logging.WARNING):
        commlog, _, _, _, _ = CommLog.process_comm_log(comm_log, base_opts)
    assert commlog is not None
    assert commlog.sessions[0].gps_fix is not None and commlog.sessions[0].gps_fix.isvalid
    assert "Bad GPS line" not in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len([r for r in caplog.records if "Unknown line after counter" in r.getMessage()]) == 1


def test_malformed_gps_timestamp_gives_no_fix(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A counter-line GPS fix with a malformed date/time (sg262, 2026-11-21) leaves the call with no fix.

    It used to parse as 21 Nov 2000, raise a TypeError in fix_gps_rollover, and leave a fix with no
    time that GPS_lat_lon_and_recov and MakeKML then crashed on.
    """
    comm_log = tmp_path / "comm.log"
    comm_log.write_text(
        "Connected at 2026-11-21T01:44:30Z (sg262)\nlogged in\n"
        "255:0:1:0:0:3:0:1549:2194:201:-60.9:-0.01:20.4:15.33:0.00:8.59:42.7:16.4:0.0:-1.1 "
        "GPS,2111,0016,7152.144,-6758.859,0,69535.0,0,-30.8\n"
        "Disconnected at 2026-11-21T01:50:00Z (normal)\n"
    )
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    with caplog.at_level(logging.INFO):
        commlog, _, _, _, _ = CommLog.process_comm_log(comm_log, base_opts)
    assert commlog is not None
    session = commlog.sessions[0]
    assert session.gps_fix is None
    # Kept, so GliderEarlyGPS still sends the GPS pagers for the call
    assert session.unusable_gps_line == "GPS,2111,0016,7152.144,-6758.859,0,69535.0,0,-30.8"
    assert "Malformed date/time (2111,0016)" in caplog.text
    assert "TypeError" not in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    # The callers that crashed on the fix with no time
    assert CommLog.GPS_lat_lon_and_recov(None, False, session)[0] == "No GPS fix available for this call"


def test_good_gps_fix_has_no_unusable_line(tmp_path: Path) -> None:
    """A counter line with a good fix keeps it, and records no unusable line."""
    comm_log = tmp_path / "comm.log"
    comm_log.write_text(
        "Connected at 2026-08-08T01:40:00Z (sg250)\nlogged in\n"
        "100:0:1:0:0:3:0:1549:2194:201:-60.9:-0.01:20.4:15.33:0.00:8.59:42.7:16.4:0.0:-1.1 "
        "GPS,080825,014256,7151.857,-15205.947,181,99.0,181,12.7\n"
        "Disconnected at 2026-08-08T01:50:00Z (normal)\n"
    )
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    commlog, _, _, _, _ = CommLog.process_comm_log(comm_log, base_opts)
    assert commlog is not None
    session = commlog.sessions[0]
    assert session.gps_fix is not None and session.gps_fix.fix_type is GPS.FixType.NO_FIX
    assert session.unusable_gps_line is None


@pytest.mark.parametrize(
    ("recov_code", "escape_reason", "expected"),
    [
        (None, None, "No GPS fix available for this call"),
        ("QUIT_COMMAND", None, "No GPS fix available for this call QUIT_COMMAND"),
        (None, "ESCAPE_REASON", "No GPS fix available for this call ESCAPE_REASON"),
    ],
)
def test_no_fix_message_keeps_prefix_and_recovery(
    recov_code: str | None, escape_reason: str | None, expected: str
) -> None:
    """A call with no fix still says which dive and call it was, and any recovery or escape."""
    session = CommLog.ConnectSession(time.gmtime(0), "UTC")
    session.dive_num = 255
    session.calls_made = 1
    session.call_cycle = 0
    session.recov_code = recov_code
    session.escape_reason = escape_reason
    message, recov, escape, prefix = CommLog.GPS_lat_lon_and_recov("ddmm", True, session)
    assert message == expected
    assert (recov, escape) == (recov_code, escape_reason)
    assert prefix == "dive:255 calls_made:1 call_cycle:0 "


def _session_with_fix(reboot_count: int | None) -> CommLog.ConnectSession:
    session = CommLog.ConnectSession(time.gmtime(0), "UTC")
    session.gps_fix = GPS.GPSFix("GPS,260506,151750,4807.211,-12223.095,34,1.1,34,18.0")
    session.reboot_count = reboot_count
    return session


@pytest.mark.parametrize("previous_count", [None, 3])
def test_has_glider_rebooted_previous_count_missing(previous_count: int | None) -> None:
    """A previous session with no reboot count (a short counter line) answers 'no reboot', not TypeError."""
    comm_log = CommLog.CommLog([_session_with_fix(previous_count), _session_with_fix(3)], [], {}, {})
    assert comm_log.has_glider_rebooted() is None


def test_gps_fix_position() -> None:
    """position() gives lat, lon and time together, or None when the fix is invalid or one is missing."""
    fix = GPS.GPSFix("GPS,260506,151750,4807.211,-12223.095,34,1.1,34,18.0")
    pos = fix.position()
    assert pos is not None
    assert (pos.lat, pos.lon) == (4807.211, -12223.095)
    assert time.strftime("%Y-%m-%d %H:%M:%S", pos.datetime) == "2006-05-26 15:17:50"
    fix.lat = None
    assert fix.position() is None
    fix.isvalid = False
    assert fix.position() is None


def test_message_dict_fix_without_time() -> None:
    """A fix whose time didn't parse leaves the message's position empty instead of raising."""
    session = _session_with_fix(None)
    assert session.gps_fix is not None
    session.gps_fix.datetime = None
    d = session.to_message_dict()
    assert d["lat"] is None and d["epoch"] is None


def test_last_surfacing_no_sessions() -> None:
    """A comm.log with no sessions (e.g. only a Disconnect line) has no last surfacing - None, not IndexError."""
    assert CommLog.CommLog([], [], {}, {}).last_surfacing() is None


def _call(minute: int, gps: str, cycle: int) -> str:
    """One call of dive 100 on 2025-08-08, its counter line carrying the GPS line."""
    return (
        f"Connected at 2025-08-08T01:{minute:02d}:00Z (sg250)\nlogged in\n"
        f"100:{cycle}:1:0:0:3:0:1549:2194:201:-60.9:-0.01:20.4:15.33:0.00:8.59:42.7:16.4:0.0:-1.1 {gps}\n"
        f"Disconnected at 2025-08-08T01:{minute + 2:02d}:00Z (normal)\n"
    )


# Three GPS fixes drifting east, then a no-fix line (the receiver's last position) and an acoustic fix far off
_GPS_CALLS = [
    _call(10, "GPS,080825,011000,7151.800,-15205.900,33,1.5,36,12.7", 0),
    _call(20, "GPS,080825,012000,7151.800,-15205.800,33,1.4,36,12.7", 1),
    _call(30, "GPS,080825,013000,7151.800,-15205.700,33,1.2,36,12.7", 2),
]
_OTHER_CALLS = [
    _call(40, "GPS,080825,014000,7151.800,-15205.700,181,99.0,181,12.7", 3),
    _call(50, "GPS,080825,015000,7140.000,-15100.000,0,4255.0,0,12.7", 4),
]


def _comm_log(tmp_path: Path, name: str, calls: list[str]) -> CommLog.CommLog:
    path = tmp_path / name
    path.write_text("".join(calls))
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    commlog, _, _, _, _ = CommLog.process_comm_log(path, base_opts)
    assert commlog is not None
    return commlog


def test_predict_drift_uses_gps_fixes_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A no-fix line's last position and an acoustic position don't enter the drift prediction."""
    monkeypatch.setattr(CommLog.time, "time", lambda: 1754618400.0)  # 2025-08-08T02:00:00Z
    with_others = _comm_log(tmp_path, "all.log", _GPS_CALLS + _OTHER_CALLS)
    gps_only = _comm_log(tmp_path, "gps.log", _GPS_CALLS)
    assert [s.gps_fix.fix_type for s in with_others.sessions if s.gps_fix][-2:] == [
        GPS.FixType.NO_FIX,
        GPS.FixType.ACOUSTIC,
    ]
    drift = with_others.predict_drift("ddmm")
    assert drift == gps_only.predict_drift("ddmm")
    assert "01:30:00Z" in drift  # starts from the last GPS fix


@pytest.mark.parametrize(
    ("gps", "fmt", "note"),
    [
        ("GPS,080825,014000,7151.800,-15205.700,181,99.0,181,12.7", "ddmm", " (no fix - last position)"),
        ("GPS,080825,015000,7140.000,-15100.000,0,4255.0,0,12.7", "ddmm", " (acoustic fix)"),
        ("GPS,080825,013000,7151.800,-15205.700,33,1.2,36,12.7", "ddmm", ""),
        ("GPS,080825,014000,7151.800,-15205.700,181,99.0,181,12.7", "nmea", ""),
    ],
)
def test_gps_message_names_a_fix_that_is_not_gps(gps: str, fmt: str, note: str) -> None:
    """The pager position says when it isn't a GPS fix; the nmea line is left as devices expect it."""
    session = CommLog.ConnectSession(time.gmtime(0), "UTC")
    session.gps_fix = GPS.GPSFix(gps)
    message = CommLog.GPS_lat_lon_and_recov(fmt, False, session)[0]
    assert message is not None
    if fmt == "nmea":
        assert message.startswith("$GPRMC,") and "(" not in message
    else:
        assert message.endswith(f"UTC{note}")


def test_predict_drift_stays_with_the_latest_dive(tmp_path: Path) -> None:
    """A new dive's first call without a GPS fix gives no drift - not the previous dive's (sg250 AMOS_Jul25)."""
    calls = [*_GPS_CALLS, _call(40, "GPS,080825,014000,7151.800,-15205.700,181,99.0,181,12.7", 0).replace("100:", "101:", 1)]
    assert _comm_log(tmp_path, "new_dive.log", calls).predict_drift("ddmm") == "Unable to determine drift rate"
