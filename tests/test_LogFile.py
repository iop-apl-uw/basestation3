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

import calendar
import io
import pathlib
from collections.abc import Iterator

import numpy as np
import pytest

import LogFile


@pytest.mark.parametrize(
    "parm_name,value,expected",
    (
        ("$INTERNAL_PRESSURE", "8.2", [("$INTERNAL_PRESSURE", "8.2")]),
        (
            "$INTERNAL_PRESSURE",
            "8.2,8.5",
            [("$INTERNAL_PRESSURE", "8.2"), ("$INTERNAL_PRESSURE_LATCH", "8.5")],
        ),
        (
            "$INTERNAL_PRESSURE",
            "8.2,8.5,7.9,9.1",
            [
                ("$INTERNAL_PRESSURE", "8.2"),
                ("$INTERNAL_PRESSURE_LATCH", "8.5"),
                ("$INTERNAL_PRESSURE_MIN", "7.9"),
                ("$INTERNAL_PRESSURE_MAX", "9.1"),
            ],
        ),
        ("$INTERNAL_PRESSURE", "8.2,8.5,7.9", None),
        (
            "$HUMID",
            "40.1,65,38.2,41.0",
            [
                ("$HUMID", "40.1"),
                ("$HUMID_LIMIT", "65"),
                ("$HUMID_MIN", "38.2"),
                ("$HUMID_MAX", "41.0"),
            ],
        ),
        ("$HUMID", "40.1,65", None),
    ),
)
def test_split_multi_value_parm(parm_name: str, value: str, expected: list[tuple[str, ...]] | None) -> None:
    assert LogFile.split_multi_value_parm(parm_name, value) == expected


def test_split_multi_value_parm_unknown_parm() -> None:
    with pytest.raises(KeyError):
        LogFile.split_multi_value_parm("$D_TGT", "90")


# --- $WARN lines: counted kinds, state notices, everything else ---

_LOG_HEADER = "version: 67.01\nglider: 283\nmission: 4\ndive: 624\nstart: 10 9 126 18 27 58\ndata:\n$ID,283\n$DIVE,624\n"


@pytest.fixture
def _fresh_baselog() -> Iterator[None]:
    from BaseLog import BaseLogger

    BaseLogger.reset()
    yield
    BaseLogger.reset()


def _parse_warns(
    tmp_path: pathlib.Path,
    warns: list[str],
    monkeypatch: pytest.MonkeyPatch,
    alert_thresholds: dict[str, int] | None = None,
) -> tuple[LogFile.LogFile | None, list[str], list[tuple[object, str | None]]]:
    """Parses a log with these $WARN values.

    Returns:
        (log_file, alert tags raised, [(warning text, alert)] for the WARN:( warnings).
    """
    import BaseLog

    warnings = []

    def grab(s: object, *args: object, alert: str | None = None, **kw: object) -> None:
        if str(s).startswith("WARN:("):
            warnings.append((s, alert))
        BaseLog.log_warning(s, alert=alert)

    monkeypatch.setattr(LogFile, "log_warning", grab)
    log = tmp_path / "p2830624.log"
    log.write_text(_LOG_HEADER + "".join(f"$WARN,{w}\n" for w in warns))
    log_file = LogFile.parse_log_file(str(log), issue_warn=True, alert_thresholds=alert_thresholds)
    return log_file, sorted(BaseLog.log_alerts()), warnings


@pytest.mark.usefixtures("_fresh_baselog")
def test_warn_counted_kinds_alert_above_threshold(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    warns = (
        ["pressure timeout"]  # 1: logged, no alert
        + ["PPS timeout"] * 4  # 4 > 3: GLIDER_TIMEOUT
        + ["2 ct parse errors", "3 ct parse errors"]  # sum 5 > 3
        + ["HSCICON missed fuel gauge read"]  # 1
        + ["tcm2mat error"] * 4  # 4 > 3
        + ["HTMICL TMICL logging already stopped"]  # state notice: no alert
        + ["spurious depths detected D_ABORT=990, D_TGT=1000"]  # one-off: always alerts
    )
    log_file, alerts, warnings = _parse_warns(tmp_path, warns, monkeypatch)
    assert log_file is not None
    assert log_file.warn == warns  # every raw value kept
    by_text = dict(warnings)
    log = tmp_path / "p2830624.log"
    assert by_text[f"WARN:(1 pressure timeout(s)) in {log} (first at line 9)"] is None
    assert by_text[f"WARN:(4 PPS timeout(s)) in {log} (first at line 10)"] == "GLIDER_TIMEOUT"
    assert by_text[f"WARN:(5 ct parse error(s)) in {log} (first at line 14)"] == "CT_PARSE_ERRORS"
    assert by_text[f"WARN:(1 SCICON missed fuel gauge read(s)) in {log} (first at line 16)"] is None
    assert by_text[f"WARN:(4 tcm2mat error(s)) in {log} (first at line 17)"] == "TCM2MAT_ERROR"
    assert by_text[f"WARN:(HTMICL TMICL logging already stopped) in {log}"] is None
    assert by_text[f"WARN:(spurious depths detected D_ABORT=990, D_TGT=1000) in {log}"] == "LOGFILE_WARN"
    # One warning per counted kind and name, not one per $WARN line
    assert len(warnings) == 7
    assert alerts == ["CT_PARSE_ERRORS", "GLIDER_TIMEOUT", "LOGFILE_WARN", "TCM2MAT_ERROR"]


@pytest.mark.usefixtures("_fresh_baselog")
def test_warn_thresholds_from_caller(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Threshold 0 alerts on any; a high one silences
    _, alerts, _ = _parse_warns(tmp_path, ["pressure timeout"], monkeypatch, alert_thresholds={"glider_timeout": 0})
    assert alerts == ["GLIDER_TIMEOUT"]
    _, alerts, _ = _parse_warns(tmp_path, ["5 ct parse errors"], monkeypatch, alert_thresholds={"ct_parse_errors": 10})
    assert "CT_PARSE_ERRORS" not in alerts


@pytest.mark.usefixtures("_fresh_baselog")
def test_warn_not_issued(tmp_path: pathlib.Path) -> None:
    from BaseLog import log_alerts

    log = tmp_path / "p2830624.log"
    log.write_text(_LOG_HEADER + "$WARN,pressure timeout\n$WARN,spurious depths detected\n")
    log_file = LogFile.parse_log_file(str(log))
    assert log_file is not None and log_file.warn == [] and log_alerts() == {}


def test_warn_alert_thresholds_from_options(tmp_path: pathlib.Path) -> None:
    import BaseOpts

    base_opts = BaseOpts.BaseOptions(
        "test",
        # argparse takes str
        cmdline_args=["--mission_dir", str(tmp_path), "--glider_timeout_alert_threshold", "7"],
        calling_module="Base",
    )
    assert LogFile.warn_alert_thresholds(base_opts) == {
        "glider_timeout": 7,
        "fuel_gauge": 3,
        "ct_parse_errors": 3,
        "tcm2mat_error": 3,
    }


# --- $GC lines ---

_GC_HEAD = "$GCHEAD,st_secs,pitch_ctl,vbd_ctl,depth,ob_vertv,data_pts,end_secs,pitch_secs,roll_secs,vbd_secs,vbd_i,gcphase\n"


@pytest.mark.usefixtures("_fresh_baselog")
def test_gc_value_without_metadata_is_none(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A $GC value that can't be converted is None - st_secs/end_secs too (they used to raise TypeError)."""
    import BaseNetCDF

    metadata = dict(BaseNetCDF.nc_var_metadata)
    del metadata["gc_st_secs"]
    del metadata["gc_data_pts"]
    monkeypatch.setattr(BaseNetCDF, "nc_var_metadata", metadata)
    log = tmp_path / "p2830624.log"
    log.write_text(_LOG_HEADER + _GC_HEAD + "$GC,10,1.0,2.0,3.0,4.0,50,20,0.5,0.6,0.7,8,9\n")
    log_file = LogFile.parse_log_file(str(log))
    assert log_file is not None and log_file.gc_data
    assert log_file.gc_data["st_secs"] == [None]
    assert log_file.gc_data["data_pts"] == [None]
    assert log_file.gc_data["end_secs"][0] == 20 + calendar.timegm(log_file.start_ts)


def test_dump_writes_the_mission(tmp_path: pathlib.Path) -> None:
    log = tmp_path / "p2830624.log"
    log.write_text(_LOG_HEADER)
    log_file = LogFile.parse_log_file(str(log))
    assert log_file is not None
    out = io.StringIO()
    log_file.dump(out)
    assert "mission: 4\n" in out.getvalue() and "dive: 624\n" in out.getvalue()  # mission used to print the dive


def test_garbage_first_line_is_logged_printable(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tar uploaded as a log file (sg238 dive 900, 2026-10-30): the error is a short, printable copy of the line."""
    errors = []
    monkeypatch.setattr(LogFile, "log_error", lambda s, *a, **kw: errors.append(str(s)))
    log = tmp_path / "p2380900.log"
    log.write_bytes(b"sg0900.log" + b"\x00" * 90 + b"0000644\x00ustar\x00" + b"\x00" * 1812 + b"\nversion: 67.01\n")
    assert LogFile.parse_log_file(str(log)) is None
    assert len(errors) == 1 and errors[0].startswith("first line did not contain an version string")
    assert errors[0].isprintable() and len(errors[0]) < 400


def test_blank_line_mid_log_keeps_the_rest(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A blank line and a stray ">" after $WS_CARDS (sg274 dive 1, 2026-11-03): parsing carries on to $GPS."""
    warnings = []
    monkeypatch.setattr(LogFile, "log_warning", lambda s, *a, **kw: warnings.append(str(s)))
    log = tmp_path / "p2740001.log"
    log.write_bytes(
        _LOG_HEADER.encode()
        + b"$WS_CARDS,\r\n\r\n>\n$TEMP,22.44\n$GPS,031126,001754,2121.899,-15757.820,1,0.8,5,9.5\n"
    )
    log_file = LogFile.parse_log_file(str(log))
    assert log_file is not None
    assert "$GPS" in log_file.data and "$TEMP" in log_file.data
    assert any(w.startswith("Could not parse line 11 >") for w in warnings)


_GC_HEAD_MOTORS = (
    "$GCHEAD,st_secs,flags,vbd_ctl,pitch_ctl,roll_ctl,vbd_ad_start,vbd_pot1_ad_start,vbd_pot2_ad_start,"
    "pitch_ad_start,roll_ad_start,depth,ob_vertv,data_pts,end_secs,vbd_secs,pitch_secs,roll_secs,vbd_i,pitch_i,"
    "roll_i,vbd_ad,vbd_pot1_ad,vbd_pot2_ad,pitch_ad,roll_ad,vbd_errors,pitch_errors,roll_errors,vbd_volts,"
    "pitch_volts,roll_volts,vbd_st,pitch_st,roll_st,intP,humid\n"
)
_GC_MOTORS = (
    "$GC,7.46,16386,-145.99,-1.35,0.00,490.7,331.8,649.6,235.8,2056.1,0.00,0.00,0,108.25,{vbd_secs},0.00,"
    "0.10,0.005,0.000,0.260,2892.75,2814.88,2970.62,235.81,2000.19,0,0,0,16.03,30.00,15.99,0.0,0.0,99.0,8.44,55.70\n"
)


@pytest.mark.usefixtures("_fresh_baselog")
def test_gc_motor_times(tmp_path: pathlib.Path) -> None:
    """Each motor's start/end epoch times: st_secs + the motor's st, plus its secs; NaN when it didn't move."""
    log = tmp_path / "p2830624.log"
    log.write_text(_LOG_HEADER + _GC_HEAD_MOTORS + _GC_MOTORS.format(vbd_secs="99.50"))
    log_file = LogFile.parse_log_file(str(log))
    assert log_file is not None
    start = log_file.gc_data["st_secs"][0]
    assert log_file.gc_data["vbd_start_time"] == [start + 0.0]
    assert log_file.gc_data["vbd_end_time"] == [start + 99.5]
    assert np.isnan(log_file.gc_data["pitch_start_time"][0]) and np.isnan(log_file.gc_data["pitch_end_time"][0])
    assert log_file.gc_data["roll_start_time"] == [start + 99.0]


@pytest.mark.usefixtures("_fresh_baselog")
def test_gc_garbled_motor_secs_is_nan(tmp_path: pathlib.Path) -> None:
    """A motor secs value that doesn't parse (stored None) gives NaN times, not a TypeError."""
    log = tmp_path / "p2830624.log"
    log.write_text(_LOG_HEADER + _GC_HEAD_MOTORS + _GC_MOTORS.format(vbd_secs="9x.50"))
    log_file = LogFile.parse_log_file(str(log))
    assert log_file is not None
    assert log_file.gc_data["vbd_secs"] == [None]
    assert np.isnan(log_file.gc_data["vbd_start_time"][0]) and np.isnan(log_file.gc_data["vbd_end_time"][0])
    assert not np.isnan(log_file.gc_data["roll_start_time"][0])
