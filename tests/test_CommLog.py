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

import calendar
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


# --- rawrcv / rawrcvb / rawsend outcomes (rawxfer/rawrcv.c) -----------------------------------

_RAW_CALL = (
    "Connected at 2026-12-07T10:00:00Z (sg686)\nlogged in\n"
    "2026-12-07T10:00:10Z [sg686] ready to receive 4 files\n"
    # E2 then a good resend
    "2026-12-07T10:00:11Z [sg686] Receiving 8192 bytes of sg0470dz.x00\n"
    "2026-12-07T10:00:40Z [sg686] Received 8192 bytes of sg0470dz.x00 (282.5 Bps)\n"
    "2026-12-07T10:00:40Z [sg686] E2 02e99f76db54b55558ae9108a6f24bc7 0223b12a2890fb465c5581f00f09b22c\n"
    "2026-12-07T10:00:41Z [sg686] Receiving 8192 bytes of sg0470dz.x00\n"
    "2026-12-07T10:01:10Z [sg686] Received 8192 bytes of sg0470dz.x00 (282.5 Bps)\n"
    "2026-12-07T10:01:10Z [sg686] OK\n"
    # short, never resent
    "2026-12-07T10:01:11Z [sg686] Receiving 8192 bytes of sg0470dz.x01\n"
    "2026-12-07T10:01:51Z [sg686] Received 41 bytes of sg0470dz.x01 (1.0 Bps)\n"
    "2026-12-07T10:01:51Z [sg686] E0 8192 41\n"
    # MD5 mismatch, never resent
    "2026-12-07T10:01:52Z [sg686] Receiving 974 bytes of sg0470dz.x02\n"
    "2026-12-07T10:01:55Z [sg686] Received 974 bytes of sg0470dz.x02 (324.7 Bps)\n"
    "2026-12-07T10:01:55Z [sg686] E2 f7db3502d880ac4c962f30e87ed6eeff f30389f5a8ef5ea423500f6e079126a5\n"
    "2026-12-07T10:02:35Z [sg686] did not receive 52 header bytes\n"
    # a verdict with nothing received before it
    "2026-12-07T10:02:36Z [sg686] OK\n"
    # single-file rawrcv: E1, a future code, a header timeout and the old size line
    "2026-12-07T10:03:00Z [sg686] ready to receive sg0470lz.x00\n"
    "2026-12-07T10:03:00Z [sg686] received four size bytes 0 0 16 0\n"
    "2026-12-07T10:03:01Z [sg686] Receiving 4096 bytes of sg0470lz.x00\n"
    "2026-12-07T10:03:20Z [sg686] Received 4096 bytes of sg0470lz.x00 (204.8 Bps)\n"
    "2026-12-07T10:03:20Z [sg686] E1 4096 4000\n"
    "2026-12-07T10:03:21Z [sg686] ready to receive sg0470lz.x01\n"
    "2026-12-07T10:03:22Z [sg686] Receiving 100 bytes of sg0470lz.x01\n"
    "2026-12-07T10:03:23Z [sg686] Received 100 bytes of sg0470lz.x01 (100.0 Bps)\n"
    "2026-12-07T10:03:23Z [sg686] E7 100 100\n"
    "2026-12-07T10:03:30Z [sg686] ready to receive sg0470lz.x02\n"
    "2026-12-07T10:04:10Z [sg686] did not receive four size bytes for sg0470lz.x02\n"
    "2026-12-07T10:04:11Z [sg686] bad filename\n"
    "2026-12-07T10:04:12Z [sg686] bad filename Xsg0272dz.x05\n"  # older rawrcvb named it
    # rawsend: a short upload keeps the size it set out to send
    "2026-12-07T10:04:20Z [sg686] Sending 302 bytes of cmdfile\n"
    "2026-12-07T10:04:21Z [sg686] Sent 200 bytes of cmdfile\n"
    "Disconnected at 2026-12-07T10:05:00Z (normal)\n"
)


def _parse(tmp_path: Path, text: str) -> CommLog.CommLog:
    comm_log = tmp_path / "comm.log"
    comm_log.write_text(text)
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    commlog, _, _, _, _ = CommLog.process_comm_log(comm_log, base_opts)
    assert commlog is not None
    return commlog


def test_raw_status_and_aborts(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        session = _parse(tmp_path, _RAW_CALL).sessions[0]
    # the orphan OK at 10:02:36Z isn't attributed to anything
    assert session.raw_status == {
        "sg0470dz.x00": ["E2", "OK"],
        "sg0470dz.x01": ["E0"],
        "sg0470dz.x02": ["E2"],
        "sg0470lz.x00": ["E1"],
        "sg0470lz.x01": ["E7"],
    }
    t0 = calendar.timegm(time.strptime("2026-12-07T10:02:35Z", "%Y-%m-%dT%H:%M:%SZ"))
    assert session.raw_aborts == [
        (t0, "did not receive 52 header bytes"),
        (t0 + 95, "did not receive four size bytes for sg0470lz.x02"),
        (t0 + 96, "bad filename"),
        (t0 + 97, "bad filename Xsg0272dz.x05"),
    ]
    assert session.file_retries["sg0470dz.x00"] == 1
    assert session.file_stats["cmdfile"] == CommLog.file_stats_nt(302, 200, 200, -1)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_fragment_size_dict_raw_status(tmp_path: Path) -> None:
    sizes = _parse(tmp_path, _RAW_CALL).get_fragment_size_dict()
    assert sizes["sg0470dz.x00"] == (8192, 8192, "OK")
    assert sizes["sg0470dz.x01"] == (8192, 41, "E0")
    assert sizes["sg0470dz.x02"].raw_status == "E2"
    assert sizes["sg0470lz.x00"].raw_status == "E1"
    assert sizes["sg0099dz.x00"] == (8192, -1, None)  # never seen


def test_fragment_size_dict_latest_session_wins(tmp_path: Path) -> None:
    """A fragment that failed on one call and came through on the next is good."""
    resent = (
        "Connected at 2026-12-07T12:00:00Z (sg686)\nlogged in\n"
        "2026-12-07T12:00:11Z [sg686] Receiving 974 bytes of sg0470dz.x02\n"
        "2026-12-07T12:00:14Z [sg686] Received 974 bytes of sg0470dz.x02 (324.7 Bps)\n"
        "2026-12-07T12:00:14Z [sg686] OK\n"
        "Disconnected at 2026-12-07T12:05:00Z (normal)\n"
    )
    sizes = _parse(tmp_path, _RAW_CALL + resent).get_fragment_size_dict()
    assert sizes["sg0470dz.x02"].raw_status == "OK"
    assert sizes["sg0470dz.x01"].raw_status == "E0"


def test_no_status_lines_gives_none(tmp_path: Path) -> None:
    """Old single-file rawrcv, given only a name, writes no verdict."""
    old = (
        "Connected at 2011-03-05T07:40:00Z (sg141)\nlogged in\n"
        "2011-03-05T07:42:11Z [sg141] Receiving 4096 bytes of sg0083dz.x01\n"
        "2011-03-05T07:42:25Z [sg141] Received 4096 bytes of sg0083dz.x01\n"
        "Disconnected at 2011-03-05T07:42:52Z (normal)\n"
    )
    commlog = _parse(tmp_path, old)
    assert commlog.sessions[0].raw_status == {} and commlog.sessions[0].raw_aborts == []
    assert commlog.get_fragment_size_dict()["sg0083dz.x01"] == (4096, 4096, None)


def test_fragment_size_dict_verdict_from_session_without_disconnect(tmp_path: Path) -> None:
    """The good resend was in a call with no Disconnected line (sg247 SMODE_Aug22 sc0107bg.x00, 2022-09-22).

    That session isn't kept, but its verdict still counts - the file on disk is the good one.
    """
    no_disconnect = (
        "Connected at 2026-12-07T12:00:00Z (sg686)\nlogged in\n"
        "2026-12-07T12:00:11Z [sg686] Receiving 974 bytes of sg0470dz.x02\n"
        "2026-12-07T12:00:14Z [sg686] Received 974 bytes of sg0470dz.x02 (324.7 Bps)\n"
        "2026-12-07T12:00:14Z [sg686] OK\n"
        # an attempt cut off before its verdict leaves no verdict
        "2026-12-07T12:00:15Z [sg686] Receiving 4096 bytes of sg0470lz.x00\n"
        "Connected at 2026-12-07T13:00:00Z (sg686)\nlogged in\n"
        "Disconnected at 2026-12-07T13:05:00Z (normal)\n"
    )
    commlog = _parse(tmp_path, _RAW_CALL + no_disconnect)
    assert len(commlog.sessions) == 2  # the one with no Disconnected is dropped
    sizes = commlog.get_fragment_size_dict()
    assert sizes["sg0470dz.x02"].raw_status == "OK"
    assert sizes["sg0470lz.x00"].raw_status is None


def test_fragment_size_dict_no_verdict_after_xmodem(tmp_path: Path) -> None:
    """A fragment last sent by X/YMODEM has no raw verdict, whatever rawrcv said before."""
    commlog = _parse(tmp_path, _RAW_CALL)
    commlog.file_transfer_method["sg0470dz.x02"] = "xmodem"
    assert commlog.get_fragment_size_dict()["sg0470dz.x02"].raw_status is None


# --- traffic other than file payload (session_traffic) --------------------------------------

# sg686 2026_09_18_TH_Line, 2026-12-09 03:35Z, trimmed to three files (rudicsd: Received 45820, Sent 1214)
_SG686_CALL = (
    "Connected at 2026-12-09T03:35:05Z (sg686)\n"
    "logged in\n"
    "486:0:2:0:14:281:-2:162:2052:1415:-60.6:1.19:12.1:15.00:15.09:8.16:61.5:16.3:33.4:24.5 "
    "GPS,091226,033121,4102.480,-12500.285,40,0.8,43,15.0\n"
    "ver=67.01,rev=7354M,frag=8,launch=180926:145006\n"
    "Iridium bars: 5 geolocation: 4104.680176,-12459.053711,030316,180345\n"
    "2026-12-09T03:35:31Z [sg686] Sending 351 bytes of cmdfile\n"
    "2026-12-09T03:35:31Z [sg686] Sent 351 bytes of cmdfile\n"
    "Parsed GO from cmdfile\n"
    "2026-12-09T03:35:43Z [sg686] ready to receive 2 files\n"
    "2026-12-09T03:35:47Z [sg686] Receiving 8192 bytes of sg0486dz.x00\n"
    "2026-12-09T03:36:11Z [sg686] Received 8192 bytes of sg0486dz.x00 (342.7 Bps)\n"
    "2026-12-09T03:36:11Z [sg686] OK\n"
    "2026-12-09T03:36:13Z [sg686] Receiving 3280 bytes of sg0486dz.x02\n"
    "2026-12-09T03:36:23Z [sg686] Received 3280 bytes of sg0486dz.x02 (339.6 Bps)\n"
    "2026-12-09T03:36:23Z [sg686] OK\n"
    "2026-12-09T03:37:27Z [sg686] ready to receive 1 files\n"
    "2026-12-09T03:37:29Z [sg686] Receiving 7168 bytes of sc0486ag.x\n"
    "2026-12-09T03:37:52Z [sg686] Received 7168 bytes of sc0486ag.x (311.4 Bps)\n"
    "2026-12-09T03:37:52Z [sg686] OK\n"
    "ERROR - upload_files timeout at 2026-12-09T03:38:00.000Z (sg686)\n"  # the basestation's, not the glider's
    "486:0:2:0:14:281:1 logout\n"
    "Disconnected at 2026-12-09T03:38:24Z (normal)\n"
)
_SG686_GLIDER_LINES = [line for line in _SG686_CALL.splitlines() if CommLog.is_glider_line(line)]


def test_glider_lines() -> None:
    assert [line[:12] for line in _SG686_GLIDER_LINES] == [
        "logged in",
        "486:0:2:0:14",
        "ver=67.01,re",
        "Iridium bars",
        "Parsed GO fr",
        "486:0:2:0:14",
    ]
    assert not CommLog.is_glider_line("   ")
    assert not CommLog.is_glider_line("Reconnected at 2026-12-09T03:36:00Z (sg686)")


def test_session_traffic_raw_call(tmp_path: Path) -> None:
    session = _parse(tmp_path, _SG686_CALL).sessions[0]
    assert session.glider_text_bytes == sum(len(line) + 1 for line in _SG686_GLIDER_LINES)
    assert CommLog.session_traffic(session) == CommLog.SessionTraffic(
        from_files=8192 + 3280 + 7168,
        from_text=session.glider_text_bytes,
        from_framing=3 * CommLog.RAWRCV_HEADER_BYTES,
        to_files=351,  # cmdfile counts, though it isn't a dive file
        to_framing=2 * CommLog.RAWRCV_READY_BYTES
        + 3 * CommLog.RAWRCV_STATUS_BYTES
        + CommLog.RAWSEND_READY_BYTES
        + CommLog.RAWSEND_SIZE_BYTES,
    )


def test_raw_counters_retries_and_single_file_runs(tmp_path: Path) -> None:
    """Every verdict line is an attempt (retries too); single-file runs send a size, not a header."""
    session = _parse(tmp_path, _RAW_CALL).sessions[0]
    assert (session.raw_rcv_runs, session.raw_rcv_single_runs) == (4, 3)
    # Batch run: E2, OK (the resend), E0, E2 and the OK with nothing received; single-file runs: E1, E7
    assert (session.raw_rcv_statuses, session.raw_rcv_headers) == (7, 5)
    assert session.raw_send_runs == 1
    assert session.glider_text_bytes == len("logged in\n")
    traffic = CommLog.session_traffic(session)
    assert traffic.from_framing == 5 * CommLog.RAWRCV_HEADER_BYTES + 3 * CommLog.RAWRCV_SIZE_BYTES
    # Each file once, at its final attempt
    assert traffic.from_files == 8192 + 41 + 974 + 4096 + 100


def test_session_traffic_xymodem_blocks() -> None:
    """X/YMODEM framing per logged block, the data's way; the ACKs come back. Unknown directions are skipped."""
    session = CommLog.ConnectSession(time.gmtime(0), None)
    blocks = [CommLog.file_transfered_nt(1, 1024), CommLog.file_transfered_nt(2, 128), CommLog.file_transfered_nt(0, 0)]
    session.transfered_size = {"sg0001lz.x00": blocks, "pdoscmds.bat": [CommLog.file_transfered_nt(1, 128)], "x": 5}
    session.transfer_direction = {"sg0001lz.x00": "sent", "pdoscmds.bat": "received"}
    assert CommLog.session_traffic(session) == CommLog.SessionTraffic(
        from_files=1152,
        from_text=0,
        from_framing=2 * CommLog.XYMODEM_BLOCK_BYTES + CommLog.XYMODEM_ACK_BYTES,
        to_files=128,
        to_framing=CommLog.XYMODEM_BLOCK_BYTES + 2 * CommLog.XYMODEM_ACK_BYTES,
    )


# --- time_glider_lines: the glider's untimed lines take their history.log command's time -------


def test_time_glider_lines() -> None:
    comm = [
        [100.0, "Connected at 2026-12-09T03:35:05Z (sg686)"],
        [None, "logged in"],
        [None, "ver=67.01,rev=7354M,frag=8,launch=180926:145006"],
        [None, "not echoed by any command"],
        [130.0, "2026-12-09T03:35:31Z [sg686] Sending 351 bytes of cmdfile"],
        [None, "Parsed GO from cmdfile"],  # its echo comes after the next timed line - not taken
        [140.0, "2026-12-09T03:35:43Z [sg686] ready to receive 5 files"],
        [200.0, "Disconnected at 2026-12-09T03:38:24Z (normal)"],
        [300.0, "Connected at 2026-12-09T03:45:00Z (sg686)"],
        [None, "logged in"],  # the second call's own echo, not the first's
        [None, "ERROR - upload_files timeout (sg686)"],  # the basestation's line
    ]
    history = [
        [105.0, "Wed (echo logged in >> comm.log)"],
        [110.0, "Wed (echo ver=67.01,rev=7354M,frag=8,launch=180926:145006 >> comm.log)"],
        [145.0, "Wed (echo Parsed GO from cmdfile >> comm.log)"],
        [305.0, "Wed (echo logged in >> comm.log)"],
        [306.0, "Wed (echo ERROR - upload_files timeout (sg686))"],
        [None, "no time"],
    ]
    timed = CommLog.time_glider_lines(comm, history)
    assert [ts for ts, _ in timed] == [100.0, 105.0, 110.0, None, 130.0, None, 140.0, 200.0, 300.0, 305.0, None]
    assert comm[1][0] is None  # the input is left as it was
