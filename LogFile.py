#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2024, 2025, 2026  University of Washington.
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

"""Contains all routines for extracting data from a glider's comm logfile."""

import collections
import contextlib
import os
import pathlib
import pdb
import re
import sys
import time
import traceback
import typing

import numpy as np
import scipy

import BaseNetCDF
import BaseOpts
import BaseOptsType
import FileMgr
import GPS
import Sensors
import Utils
from BaseLog import (
    BaseLogger,
    log_debug,
    log_error,
    log_info,
    log_warning,
)

DEBUG_PDB = False

# Handles message GC table entries
# Matching type definitions are in BaseNetCDF

# Each tuple must include a msgtype and a secs field
newhead_gc = collections.namedtuple(
    "newhead_gc", ["msgtype", "heading", "depth", "secs"]
)
# If there is no secs(time) in the msg, then supply NaN for the value
# Note: this table is walked in Sensors.init_extensions to register all the possible variable dimensions
msg_gc_entries = {
    "NEWHEAD": lambda x: newhead_gc("NEWHEAD", *[float(y) for y in x.split(",")])
}


def map_state_code(state_str: str) -> int:
    """Converts a state string to a state code.

    Args:
        state_str: The state, e.g. "begin dive".

    Returns:
        Its code (index in the state list), or -1.
    """
    state_strs = [
        "begin dive",
        "end dive",
        "begin climb",
        "end climb",
        "begin apogee",
        "end apogee",
        "begin loiter",
        "end loiter",
        "begin surface coast",
        "end surface coast",
        "begin subsurface finish",
        "end subsurface finish",
        "begin recovery",
        "end recovery",
        "begin surface",
        "end surface",
    ]

    for ii in range(len(state_strs)):
        if state_str == state_strs[ii]:
            return ii
    return -1


def map_eop_code(eop_str: str) -> int:
    """Converts an end of phase string to a code.

    Args:
        eop_str: The end of phase name (as in the glider's constant.h).

    Returns:
        The code, or -1 for an unknown name.
    """
    # Copied from glider constant.h - order is very important
    eop_strs: list[str] = [
        "CONTROL_FINISHED_OK",
        "TARGET_DEPTH_EXCEEDED",
        "SURFACE_DEPTH_REACHED",
        "FINISH_DEPTH_REACHED",
        "ABORT_DEPTH_EXCEEDED",
        "FLARE_DEPTH_REACHED",
        "NO_VERTICAL_VELOCITY",
        "HALF_MISSION_TIME_EXCEEDED",
        "UNCOMMANDED_BLEED_DETECTED",
        "MOTOR_MAX_ERRORS_EXCEEDED",
        "CF8_MAX_ERRORS_EXCEEDED",
        "BOTTOM_OBSTACLE_DETECTED",
        "SURFACE_OBSTACLE_DETECTED",
        "ABORT_TIME_EXCEEDED",
        "LOITER_COMPLETE",
        "POWER_ERROR_DETECTED",
        "SENSOR_ERROR_DETECTED",
        "LOGGER_MESSAGE_DELIMITER",
        "LOGGER_WANTS_CLIMB",
        "LOGGER_WANTS_RECOVERY",
        "LOGGER_WANTS_SURFACE",
        "LOGGER_WANTS_LOITER",
        "LOGGER_WANTS_FINISH",
    ]

    for ii in range(len(eop_strs)):
        if eop_str == eop_strs[ii]:
            return ii
    return -1


# Mapping of params that need acculation and expected headers
known_accums: dict[str, str] = {
    "$MODEM_NOISE": "$MODEM_NOISEHEAD",
    "$MODEM_MSG": "$MODEM_MSGHEAD",
    "$MODEM": "$MODEMHEAD",
    "$FREEZE": "$FREEZEHEAD",
    "$RAFOS": "$RAFOSHEAD",
    "$NAV": "$NAVHEAD",  # This is synthetic since the nav tables are built from start and stop events
    "$EXED": "$EXEDHEAD",
}

# For those tables lacking a header, they are define here
# A tuple flags that the param should not be parsed
logfile_accum_heads: dict[str, str | tuple[str, ...]] = {
    "$MODEM_NOISEHEAD": "t,noise",
    "$MODEM_MSGHEAD": ("msg",),
    "$NAVHEAD": "start_t,start_d,stop_t,stop_d,n_msgs",
    "$EXEDHEAD": "exec_file,seq_num,why",
}


def add_to_table_vars(
    logfile_parm: str, logfile_header_prm: str, logfile_header_fmt: str | tuple[str]
) -> None:
    """Registers a table-valued log parameter (e.g. $SM_CCo) and its header's format.

    Args:
        logfile_parm: The parameter, e.g. "$SM_CCo".
        logfile_header_prm: The header line that names its columns.
        logfile_header_fmt: The header's column names.
    """
    known_accums[logfile_parm] = logfile_header_prm
    logfile_accum_heads[logfile_header_prm] = logfile_header_fmt


def known_accum_headers() -> tuple[str, ...]:
    """The header lines of the registered table-valued parameters.

    Returns:
        The header lines.
    """
    return tuple([v for k, v in known_accums.items()])


def table_vars() -> tuple[re.Pattern[str], ...]:
    """Patterns matching the netCDF variables of the registered table-valued parameters.

    Returns:
        One compiled pattern per parameter.
    """
    return tuple(
        [
            re.compile("^%s__" % f"{BaseNetCDF.nc_sg_log_prefix}{k[1:]}")
            for k in known_accums
        ]
    )


def register_table_dim_info() -> None:
    """Registers a netCDF dimension for each table-valued parameter."""
    for table_var in known_accums:
        BaseNetCDF.register_sensor_dim_info(
            f"{BaseNetCDF.nc_sg_log_prefix}{table_var[1:]}_info",
            f"{BaseNetCDF.nc_sg_log_prefix}{table_var[1:]}",
            None,
            False,
            None,
        )


class LogFile:
    """Object representing a seaglider log file."""

    def __init__(self) -> None:
        """An empty log file (see parse_log_file)."""
        self.version = None
        self.glider = None
        self.mission = None
        self.dive = None
        self.start_ts = time.strptime("1 1 70 0 0 0", "%m %d %y %H %M %S")
        self.columns = []
        self.data = {}
        self.gc_data: dict = {}
        self.gc_state_data: dict = {}
        self.gc = []
        self.state = []
        self.warn = []
        self.gc_msg_list = []  # All message entries
        self.gc_msg_dict = {}  # Message entries as arrays
        # Used during processing of tc entries
        self.gc_ts = []
        self.gc_te = []
        # Final tc data output
        self.tc_data = {}
        # Used during the processing of NAV entries
        self.nav_start = []
        self.nav_stop = []
        # Used during processing of table based entries
        self.accums = collections.defaultdict(list)  # Accumulators
        self.accum_heads = {}
        for accum_head, value in logfile_accum_heads.items():
            self.accum_heads[accum_head] = value
        # Final output of table based data
        self.tables = collections.defaultdict(lambda: collections.defaultdict(list))

    def dump(self, fo: typing.TextIO = sys.stdout) -> None:
        """Dumps out the logfile.

        Args:
            fo: Where to write it.
        """
        print("version: %2.2f" % (self.version), file=fo)
        print("glider: %d" % (self.glider), file=fo)
        print("mission: %d" % (self.mission), file=fo)
        print("dive: %d" % (self.dive), file=fo)
        time_string = time.strftime("%m %d %y %H %M %S", self.start_ts)
        time_parts = time_string.split()
        print(
            "start: %s %s %3d %s %s %s"
            % (
                time_parts[0],
                time_parts[1],
                int(time_parts[2]) + 100,
                time_parts[3],
                time_parts[4],
                time_parts[5],
            ),
            file=fo,
        )
        print("data:", file=fo)
        for key, item in list(self.data.items()):
            if key in ("$GPS", "$GPS1", "$GPS2"):
                print("%s" % key, file=fo)
                item.dump(fo)
            else:
                print("%s,%s" % (key, item), file=fo)
        for x, values in self.gc_msg_dict.items():
            print(x, values)

        col_width = 20
        for parm_name, v in self.tables.items():
            fo.write(f"{parm_name}\n")
            cols = list(v.keys())
            for c in cols:
                fo.write(f"{c:>{col_width}}")
            fo.write("\n")
            for ii in range(len(v[cols[0]])):
                for c in cols:
                    fo.write(f"{v[c][ii]:>{col_width}}")
                fo.write("\n")


# Log parameters whose single line has grown extra comma separated fields over
# firmware revisions.  Maps the parameter to {field count: component parameter names}
multi_value_parms: dict[str, dict[int, tuple[str, ...]]] = {
    "$HUMID": {
        1: ("$HUMID",),
        4: ("$HUMID", "$HUMID_LIMIT", "$HUMID_MIN", "$HUMID_MAX"),
    },
    "$INTERNAL_PRESSURE": {
        # psia, nv_intp_latch, g_minInternalPressure, g_maxInternalPressure
        1: ("$INTERNAL_PRESSURE",),
        2: ("$INTERNAL_PRESSURE", "$INTERNAL_PRESSURE_LATCH"),
        4: (
            "$INTERNAL_PRESSURE",
            "$INTERNAL_PRESSURE_LATCH",
            "$INTERNAL_PRESSURE_MIN",
            "$INTERNAL_PRESSURE_MAX",
        ),
    },
}


def split_multi_value_parm(parm_name: str, value: str) -> list[tuple[str, str]] | None:
    """Splits a multi-valued log parameter into its component parameters.

    Args:
        parm_name: log parameter name, including the leading '$' - must be a key of multi_value_parms
        value: the raw, comma separated value string

    Returns:
        List of (component parameter name, component value string) or None if
        the number of fields is not a known form for parm_name

    Raises:
        KeyError: parm_name is not in multi_value_parms
    """
    if parm_name not in multi_value_parms:
        raise KeyError(f"{parm_name} is not a multi-valued parameter")
    splits = value.split(",")
    component_names = multi_value_parms[parm_name].get(len(splits))
    if component_names is None:
        return None
    return list(zip(component_names, splits, strict=True))


def parse_value(parm_name: str, str_value: str, log_file: LogFile) -> None:
    """Parses one log parameter's value into log_file, by its netCDF metadata's type.

    Args:
        parm_name: The parameter, e.g. "$D_TGT".
        str_value: Its value, as written.
        log_file: The log file being built (updated).
    """
    # parse the value
    nc_var_name = BaseNetCDF.nc_sg_log_prefix + parm_name.lstrip("$")
    try:
        md = BaseNetCDF.nc_var_metadata[nc_var_name]
    except Exception:
        log_warning("Missing metadata for log entry %s" % parm_name)
        md = BaseNetCDF.form_nc_metadata(
            nc_var_name, nc_data_type="c"
        )  # default metadata: treat as scalar string
    if md is None:
        # form_nc_metadata only fails on a multi-dimension MMP entry - keep the value as text
        log_error(f"No netCDF metadata could be formed for {nc_var_name} - keeping {parm_name} as text")
        nc_data_type = "c"
    else:
        _, nc_data_type, _, _ = md
    if nc_data_type == "d":
        try:
            value = float(str_value)
        except ValueError:
            log_error(
                "Improperly formatted floating point log entry %s = %s"
                % (parm_name, str_value)
            )
            value = None
    elif nc_data_type == "i":
        try:
            value = int(round(float(str_value)))
        except ValueError:
            log_error(
                "Improperly formatted integer log entry (%s = %s)"
                % (parm_name, str_value)
            )
            value = None
    else:
        value = str_value

    log_file.data[parm_name] = value


# $WARN kinds that are normal in small numbers: counted per dive, one warning per kind (and name)
# carrying the count, with an alert only above the kind's --<kind>_alert_threshold.
# kind -> (alert tag, pattern, what to call them in the warning)
WARN_COUNTED: dict[str, tuple[str, re.Pattern[str], str]] = {
    "glider_timeout": (
        "GLIDER_TIMEOUT",
        re.compile(r"^(?P<name>.+?) timeout$"),
        "{name} timeout(s)",
    ),
    "fuel_gauge": (
        "FUEL_GAUGE_MISSED",
        re.compile(r"^H?(?P<name>\w+) missed fuel gauge read$"),
        "{name} missed fuel gauge read(s)",
    ),
    "ct_parse_errors": (
        "CT_PARSE_ERRORS",
        re.compile(r"^(?P<n>\d+) ct parse errors$"),
        "ct parse error(s)",
    ),
    "tcm2mat_error": (
        "TCM2MAT_ERROR",
        re.compile(r"^tcm2mat error\b"),
        "tcm2mat error(s)",
    ),
}
# Logger state notices - logged, never alerted
_WARN_NOTICE_RE = re.compile(r"^H?\w+ (\w+ )?logging already (started|stopped)$")


def _warn_thresholds(alert_thresholds: dict[str, int] | None) -> dict[str, int]:
    """The alert threshold for each counted $WARN kind.

    Args:
        alert_thresholds: kind -> threshold, from the options; missing kinds (or None) get
            the option's default.

    Returns:
        kind -> threshold, for every kind in WARN_COUNTED.
    """
    out = {}
    for kind in WARN_COUNTED:
        default = BaseOpts.global_options_dict[f"{kind}_alert_threshold"].default_val
        out[kind] = (alert_thresholds or {}).get(kind, default)
    return out


def warn_alert_thresholds(base_opts: BaseOpts.BaseOptions) -> dict[str, int]:
    """The counted $WARN kinds' alert thresholds from the options.

    Args:
        base_opts: The options (Base or DataFiles).

    Returns:
        kind -> threshold, for parse_log_file's alert_thresholds.
    """
    return {kind: getattr(base_opts, f"{kind}_alert_threshold") for kind in WARN_COUNTED}


def _classify_warn(value: str) -> tuple[str, str, int] | None:
    """Matches a $WARN value against the counted kinds.

    Args:
        value: The $WARN value (after "$WARN,").

    Returns:
        (kind, name, count) for a counted kind - count is N for "N ct parse errors", else 1 -
        or None.
    """
    text = value.strip()
    for kind, (_, pattern, _) in WARN_COUNTED.items():
        m = pattern.match(text)
        if m:
            groups = m.groupdict()
            return kind, groups.get("name") or "", int(groups["n"]) if groups.get("n") else 1
    return None


def _log_warn_counts(
    counts: dict[tuple[str, str], list[int]], in_filename: object, thresholds: dict[str, int]
) -> None:
    """Logs one warning per counted $WARN kind (and name), alerting above its threshold.

    Args:
        counts: (kind, name) -> [count, line of the first one].
        in_filename: The log file, for the message.
        thresholds: kind -> alert threshold.

    Returns:
        None
    """
    for (kind, name), (count, first_line) in counts.items():
        tag, _, what = WARN_COUNTED[kind]
        log_warning(
            f"WARN:({count} {what.format(name=name)}) in {in_filename} (first at line {first_line})",
            alert=tag if count > thresholds[kind] else None,
        )


def parse_log_file(
    in_filename: str | pathlib.Path,
    issue_warn: bool = False,
    alert_thresholds: dict[str, int] | None = None,
) -> LogFile | None:
    """Parses a Seaglider log file.

    TODO: bubble up exceptions

    Args:
        in_filename: The .log file.
        issue_warn: Log the glider's $WARN lines. Counted kinds (see WARN_COUNTED) are logged
            once per kind with their count, and alert only above their threshold; logger
            state notices are logged without an alert; anything else alerts (LOGFILE_WARN)
            on every line.
        alert_thresholds: Counted $WARN kind -> alert threshold (see
            warn_alert_thresholds); None for the option defaults.

    Returns:
        A LogFile object, or None for an error.
    """
    warn_counts: dict[tuple[str, str], list[int]] = {}

    # Check filetype before processing
    fc = FileMgr.FileCode(
        in_filename, 0
    )  # instrument_id = 0 b/c we don't care about it here
    if fc.is_seaglider() and fc.is_log():
        log_debug("Input file is a raw seaglider log file: %s" % (in_filename))
    elif fc.is_processed_seaglider_log() or fc.is_processed_seaglider_selftest_log():
        log_debug("Input file is a processed seaglider log file: %s" % (in_filename))
    else:
        log_error(f"Invalid seaglider logfile: %{in_filename}")
        return None
    # TODO: Add handling for .asc and .eng files

    try:
        raw_log_file = pathlib.Path(in_filename).open("rb")
    except OSError:
        log_error(f"Could not open {in_filename} for reading")
        return None

    log_file_start_time = 0
    line_count = 0
    # Process the header
    while True:
        line_count = line_count + 1
        try:
            raw_line = raw_log_file.readline().decode()
        except UnicodeDecodeError:
            log_error("Could not process line %d of %s" % (line_count, in_filename))
            continue
        raw_line = raw_line.rstrip()
        if raw_line == "":
            log_error("no valid header found")
            return None

        raw_strs = raw_line.split(":")

        if line_count == 1:
            if raw_strs[0] == "version" or raw_strs[0] == "%version":
                log_file = LogFile()
                try:
                    log_file.version = float(raw_strs[1])
                except ValueError:
                    # Might be an iRobot version - major.minor.rev1.rev2
                    tmp2 = raw_strs[1].rsplit(".", 2)[0]
                    try:
                        log_file.version = float(tmp2)
                    except ValueError:
                        log_error("Unknown version %s = assuming 66.00" % raw_strs[1])
                        log_file.version = 66.00
                continue
            else:
                # The file is garbage (e.g. a tar uploaded as a log file) - a short, escaped copy of the line
                log_error(f"first line did not contain an version string {raw_line[:80]!r}")
                return None

        if raw_strs[0] == "glider" or raw_strs[0] == "%glider":
            log_file.glider = int(raw_strs[1])
            continue
        elif raw_strs[0] == "mission" or raw_strs[0] == "%mission":
            log_file.mission = int(raw_strs[1])
            continue
        elif raw_strs[0] == "dive" or raw_strs[0] == "%dive":
            log_file.dive = int(raw_strs[1])
            continue
        elif raw_strs[0] == "start" or raw_strs[0] == "%start":
            time_parts = raw_strs[1].split()
            if int(time_parts[2]) - 100 < 0:
                year_part = int(time_parts[2])
            else:
                year_part = int(time_parts[2]) - 100

            time_string = "%s %s %02d %s %s %s" % (
                time_parts[0],
                time_parts[1],
                year_part,
                time_parts[3],
                time_parts[4],
                time_parts[5],
            )
            try:
                log_file.start_ts = Utils.fix_gps_rollover(
                    time.strptime(time_string, "%m %d %y %H %M %S")
                )
            except ValueError:
                log_error(f"Bad time string found {time_string}")
                log_file.start_ts = time.strptime("1 1 70 0 0 0", "%m %d %y %H %M %S")

            log_file_start_time = int(
                time.mktime(log_file.start_ts)
            )  # make st_secs and end_secs 'i'

            log_debug(
                "%s %s %s"
                % (
                    log_file.start_ts.tm_mon,
                    log_file.start_ts.tm_mday,
                    log_file.start_ts.tm_year,
                )
            )
            log_debug(
                "%s %s %s"
                % (
                    log_file.start_ts.tm_hour,
                    log_file.start_ts.tm_min,
                    log_file.start_ts.tm_sec,
                )
            )

        elif (
            raw_strs[0] == "columns" or raw_strs[0] == "%columns"
        ):  # REALLY in a logfile?
            for i in raw_strs[1].rstrip().split(","):
                if len(i):
                    log_file.columns.append(i)
            continue
        elif raw_strs[0] == "data" or raw_strs[0] == "%data":
            break

    # Process the paramters
    log_file.data = {}
    gc_line_numbers = []
    gc_line_times = []
    while True:
        line_count = line_count + 1
        raw_bytes = raw_log_file.readline()
        if raw_bytes == b"":
            break  # end of file
        try:
            raw_line = raw_bytes.decode().rstrip()
        except UnicodeDecodeError:
            log_error("Could not process line %d of %s" % (line_count, in_filename))
            continue

        if raw_line == "":
            # A blank line mid-log (seen in a 67.01 log after $WS_CARDS) - keep going,
            # or everything after it ($GPS included) is lost
            continue

        # The escape output appears at the end of the logfile, in the form normally seen in the comm.log
        # Convert to the canonical logfile format and fall through
        for escape in ("ESCAPE_REASON", "ESCAPE_STARTED_DIVE"):
            if raw_line.startswith(f"{escape}="):
                try:
                    escape_split = raw_line.split("=", 1)
                    raw_line = f"${escape_split[0]},{escape_split[1]}"
                except Exception:
                    log_warning("Failed processing escape", "exc")
                break

        raw_strs = raw_line.split(",", 1)
        if len(raw_strs) != 2:  # we expect $PARM,value[,value]+
            log_warning(
                "Could not parse line %d %s in %s" % (line_count, raw_line, in_filename)
            )
        else:
            parm_name = raw_strs[0]
            value = raw_strs[1]
            if parm_name in ("$GPS1", "$GPS2", "$GPS"):
                # For old style GPS entries, pass log starting date since we only have HHMMSS in those records
                # This is insufficient for dives that cross midnight but we have better conversion tools for that...
                log_file.data[parm_name] = GPS.GPSFix(
                    raw_line,
                    start_date_str=time.strftime("%m %d %y", log_file.start_ts),
                )
            elif parm_name == "$GC":
                log_file.gc.append(value)
                with contextlib.suppress(Exception):
                    gc_line_times.append(float(value.split(",")[0]))
                    gc_line_numbers.append(line_count)

            elif parm_name == "$TS":
                log_file.gc_ts.append((value, line_count))
            elif parm_name == "$TE":
                log_file.gc_te.append(value)
            elif parm_name in ("$NAV",):
                if value.endswith("start"):
                    log_file.nav_start.append(value)
                elif value.endswith("stop"):
                    log_file.nav_stop.append(value)
                else:
                    log_warning(f"Unknown NAV format {value}:line{line_count}", "exc")
            elif parm_name == "$STATE":
                log_file.state.append(value)
                with contextlib.suppress(Exception):
                    if value.split(",")[1].split()[0] == "begin":
                        gc_line_times.append(float(value.split(",")[0]))
                        gc_line_numbers.append(line_count)

            elif parm_name in known_accums:
                log_file.accums[parm_name].append(value)
            elif parm_name in known_accum_headers():
                log_file.accum_heads[parm_name] = value
            elif parm_name == "$WARN":  # various warnings (PPS, flight parms, etc.)
                if issue_warn:
                    log_file.warn.append(value)
                    counted = _classify_warn(value)
                    if counted is not None:
                        # Normal in small numbers - counted, reported once after parsing
                        kind, name, n = counted
                        warn_counts.setdefault((kind, name), [0, line_count])[0] += n
                    elif _WARN_NOTICE_RE.match(value.strip()):
                        log_warning("WARN:(%s) in %s" % (value, in_filename))
                    else:
                        log_warning(
                            "WARN:(%s) in %s" % (value, in_filename),
                            alert="LOGFILE_WARN",
                        )
            # Message GC entries
            elif parm_name.lstrip("$") in ("NEWHEAD",):
                try:
                    log_file.gc_msg_list.append(
                        msg_gc_entries[parm_name.lstrip("$")](value)
                    )
                except TypeError:
                    log_warning("Could not process {parm_name} {value}", "exc")
            # Drop these
            elif parm_name in ("$EKF", "$INTR"):
                pass
            elif parm_name in multi_value_parms:
                parm_splits = split_multi_value_parm(parm_name, value)
                if parm_splits is None:
                    log_warning(f"Unknown form of {parm_name} - {value} - skipping")
                else:
                    for split_parm_name, split_value in parm_splits:
                        parse_value(split_parm_name, split_value, log_file)
            else:
                # parse the value and update the object
                parse_value(parm_name, value, log_file)

    # If GPS2 is earlier the GPS1, midnight happend between these times - correct GPS1
    # (a garbled line can leave a fix with no time - MakeDiveProfiles marks that fix bad)
    if (
        "$GPS1" in log_file.data
        and "$GPS2" in log_file.data
        and log_file.data["$GPS1"].datetime is not None
        and log_file.data["$GPS2"].datetime is not None
        and time.mktime(log_file.data["$GPS2"].datetime)
        < time.mktime(log_file.data["$GPS1"].datetime)
    ):
        log_info(
            "%s: GPS2 = %f (%s) less then GPS1 = %f (%s), subtracting a day from GPS1 (midnight rollover between GPS1 and GPS2)"
            % (
                in_filename,
                time.mktime(log_file.data["$GPS2"].datetime),
                log_file.data["$GPS2"].datetime,
                time.mktime(log_file.data["$GPS1"].datetime),
                log_file.data["$GPS1"].datetime,
            )
        )
        log_file.data["$GPS1"].datetime = time.gmtime(
            time.mktime(log_file.data["$GPS1"].datetime) - 86400
        )
        log_info(
            "New GPS1 = %f (%s)"
            % (
                time.mktime(log_file.data["$GPS1"].datetime),
                log_file.data["$GPS1"].datetime,
            )
        )

    # There is a slight chance that the midnight roll over happened between the GPS2 and the logfile start time - in which case,
    # the two readings need to be set back a day.  Detect based on the both GPS1 and GPS2 being later then GPS
    if (
        "$GPS" in log_file.data
        and "$GPS1" in log_file.data
        and log_file.data["$GPS"].datetime is not None
        and log_file.data["$GPS1"].datetime is not None
        and time.mktime(log_file.data["$GPS"].datetime)
        < time.mktime(log_file.data["$GPS1"].datetime)
    ):
        log_info(
            "%s: GPS = %f (%s) less then GPS1 = %f (%s), subtracting a day from GPS1 (midnight rollover between GPS2 and log start - very rare)"
            % (
                in_filename,
                time.mktime(log_file.data["$GPS"].datetime),
                log_file.data["$GPS"].datetime,
                time.mktime(log_file.data["$GPS1"].datetime),
                log_file.data["$GPS1"].datetime,
            )
        )
        log_file.data["$GPS1"].datetime = time.gmtime(
            time.mktime(log_file.data["$GPS1"].datetime) - 86400
        )
        log_info(
            "New GPS1 = %f (%s)"
            % (
                time.mktime(log_file.data["$GPS1"].datetime),
                log_file.data["$GPS1"].datetime,
            )
        )

    if (
        "$GPS" in log_file.data
        and "$GPS2" in log_file.data
        and log_file.data["$GPS"].datetime is not None
        and log_file.data["$GPS2"].datetime is not None
        and time.mktime(log_file.data["$GPS"].datetime)
        < time.mktime(log_file.data["$GPS2"].datetime)
    ):
        log_info(
            "%s: GPS = %f (%s) less then GPS2 = %f (%s), subtracting a day from GPS2 (midnight rollover between GPS2 and log start - very rare)"
            % (
                in_filename,
                time.mktime(log_file.data["$GPS"].datetime),
                log_file.data["$GPS"].datetime,
                time.mktime(log_file.data["$GPS2"].datetime),
                log_file.data["$GPS2"].datetime,
            )
        )
        log_file.data["$GPS2"].datetime = time.gmtime(
            time.mktime(log_file.data["$GPS2"].datetime) - 86400
        )
        log_info(
            "New GPS2 = %f (%s)"
            % (
                time.mktime(log_file.data["$GPS2"].datetime),
                log_file.data["$GPS2"].datetime,
            )
        )

    gc_data = {}
    # log_file_start_time = int(
    #    time.mktime(log_file.start_ts)
    # )  # make st_secs and end_secs 'i'
    try:
        gc_header_parts = log_file.data["$GCHEAD"].split(",")
    except Exception:
        # pre-version 65 columns or no gc section (i.e. dive 0)
        log_warning("Missing $GCHEAD in %s - assuming old version" % in_filename)
        #
        ##                   1       2          3       4    5        6        7        8          9         10       11    12      13      14     15       16      17
        # gc_header_parts = 'st_secs,pitch_ctl,vbd_ctl,depth,ob_vertv,data_pts,end_secs,pitch_secs,roll_secs,vbd_secs,vbd_i,gcphase' # subset pre v65
        # gc_header_parts = 'st_secs,pitch_ctl,vbd_ctl,depth,ob_vertv,data_pts,end_secs,pitch_secs,roll_secs,vbd_secs,vbd_i,gcphase,pitch_i,roll_i,pitch_ad,roll_ad,vbd_ad'.split(',');
        gc_header_parts = "st_secs,pitch_ctl,vbd_ctl,ob_vertv,data_pts,end_secs,pitch_secs,roll_secs,vbd_secs,vbd_i,gcphase,pitch_i,roll_i,pitch_ad,roll_ad,vbd_ad".split(  # noqa: SIM905
            ","
        )

    # RevE - svn version 7102
    # Motor start times relative to st_secs
    if "vbd_st" in gc_header_parts:
        for motor in ("vbd", "pitch", "roll"):
            for start_end in ("start", "end"):
                gc_data[f"{motor}_{start_end}_time"] = []

    # We could have a bolluxed logfile with truncated lines because of transmission issues (labrador/apr05/sg016 dive 416)
    # or we could have an older file where we guessed about the header but the number of entries is actually different
    # In the former case we want to drop the bad line(s); in the later case we want to preserve the data we think we trust
    # as long as the number of entries are consistent
    indices = list(range(len(gc_header_parts)))  # assume the best
    indices_tmp: list[int] = []  # set from the first line
    for gc_line in log_file.gc:  # these are the string data lines, in an array
        gc_line_parts = gc_line.split(",")
        if not indices_tmp:
            if len(gc_line_parts) < len(gc_header_parts):
                log_warning(
                    "GC line (%s) contains fewer columns then header calls for - only processing the first %d columns"
                    % (gc_line, len(gc_line_parts))
                )
                indices_tmp = list(range(len(gc_line_parts)))
            else:
                # BUG what if there are more entries than header items? -- the code below drops them all
                indices_tmp = indices  # expect a full line
        elif len(gc_line_parts) != len(indices_tmp):
            log_warning(
                "GC line (%s) contains a different number of columns (%d) then expected (%d) -- skipping"
                % (gc_line, len(gc_line_parts), len(indices_tmp))
            )
            continue  # bolluxed file

        for index in indices_tmp:
            column_name = gc_header_parts[index]
            try:
                values = gc_data[column_name]
            except KeyError:
                values = []  # initialize
                gc_data[column_name] = values
            try:
                value = gc_line_parts[index]
            except IndexError:
                log_error("Missing data for GC column (%s)" % column_name)
                value = None

            try:
                md = BaseNetCDF.nc_var_metadata[BaseNetCDF.nc_gc_prefix + column_name]
            except Exception:
                log_error("Missing metadata for GC column (%s)" % column_name)
                value = None
            else:
                (
                    _,
                    nc_data_type,
                    _,
                    _,
                ) = md
                if value is None:
                    pass  # missing from the line - logged above
                elif nc_data_type == "d":
                    try:
                        value = float(value)
                    except ValueError:
                        log_error(
                            "Improperly formatted floating point entry (%s = %s) found in $GC line (%s)"
                            % (column_name, value, gc_line)
                        )
                        value = None
                    except TypeError:
                        log_error(
                            "Improperly formatted floating point entry (%s = %s) found in $GC line (%s)"
                            % (column_name, value, gc_line)
                        )
                        value = None

                else:  ## Must be integer
                    try:
                        value = int(value)
                    except ValueError:
                        log_error(
                            "Improperly formatted integer entry (%s = %s) found in $GC line"
                            % (column_name, value)
                        )
                        value = None
            if column_name in ["st_secs", "end_secs"] and value is not None:
                value += (
                    log_file_start_time  # adjust st_secs and end_secs to be epoch times
                )
            values.append(value)

        # If there are start times for the motor moves, then add the epoch times to the list
        if "vbd_st" in gc_header_parts:
            for motor in ("vbd", "pitch", "roll"):
                # A value that didn't convert is None (logged above) - no times for that move
                line_start = gc_data["st_secs"][-1]
                motor_st = gc_data[f"{motor}_st"][-1]
                motor_secs = gc_data[f"{motor}_secs"][-1]
                if (
                    line_start is not None
                    and motor_st is not None
                    and motor_secs is not None
                    and not np.isclose(motor_secs, 0)
                ):
                    gc_data[f"{motor}_start_time"].append(line_start + motor_st)
                    gc_data[f"{motor}_end_time"].append(
                        line_start + motor_st + motor_secs
                    )
                else:
                    gc_data[f"{motor}_start_time"].append(np.nan)
                    gc_data[f"{motor}_end_time"].append(np.nan)

    log_file.gc_data = gc_data

    # Turn controller
    if len(log_file.gc_ts) != len(log_file.gc_te):
        log_error(
            f"Number of $TS:{len(log_file.gc_ts)} does not equal number of $TE:{len(log_file.gc_te)} in {in_filename} - possible corruption - skipping"
        )
    elif len(log_file.gc_ts) > 0:
        if set(("$TSHEAD", "$TEHEAD")).issubset(log_file.data.keys()):
            # Test for the headers and setup if present
            tc_headers = tuple(log_file.data["$TSHEAD"].split(","))
            te_offset = len(tc_headers)
            tc_headers = tc_headers + tuple(log_file.data["$TEHEAD"].split(","))
        else:
            # This code accuate as of version 67.01, rev:7223M
            # $TS,97.78,0.2649,2933.70,40.0000,2644.9,4114.9
            # $TE,2.18,3750.0,3767.6,88.6,441.8
            tc_headers = (
                "p",  # "headingErr",
                "d",  # "headingErrRate",
                "i",  # "headingErrInt",
                "rollDeg",  # "turnCorrection",
                "rollAD",
                "targetAD",
                "sec",  # "secs",  # te_offset
                "destAD",
                "endAD",
                "amps",  # "current",
                "maxAmps",  # "currentMax",
            )
            te_offset = 6

            for ii in range(len(gc_line_times)):
                gc_line_times[ii] += log_file_start_time

            gc_line_f = scipy.interpolate.interp1d(
                gc_line_numbers,
                gc_line_times,
                kind="linear",
                bounds_error=False,
                # fill_value=(gc_x[0], gc_x[-1]),  # "extrapolate"
            )

        for ii, ((ts_line, line_num), te_line) in enumerate(
            zip(log_file.gc_ts, log_file.gc_te, strict=True)
        ):
            if not log_file.tc_data:
                log_file.tc_data = {k: [] for k in tc_headers}
                if "t" in tc_headers:
                    log_file.tc_data["start_time"] = []
                    log_file.tc_data["end_time"] = []
                else:
                    log_file.tc_data["start_time_est"] = []
            try:
                for ii, val in enumerate(ts_line.split(",")):
                    log_file.tc_data[tc_headers[ii]].append(float(val))
                for ii, val in enumerate(te_line.split(",")):
                    te_header = tc_headers[ii + te_offset]
                    if te_header in ("amps", "maxAmps"):
                        log_file.tc_data[te_header].append(float(val) / 1000.0)
                    else:
                        log_file.tc_data[te_header].append(float(val))
                if "t" in tc_headers:
                    log_file.tc_data["start_time"].append(
                        np.float64(
                            (log_file.tc_data["t"][-1] / 1000.0) + log_file_start_time
                        )
                    )
                    log_file.tc_data["end_time"].append(
                        np.float64(
                            log_file.tc_data["start_time"][-1]
                            + log_file.tc_data["sec"][-1]
                        )
                    )
                else:
                    # Esimate start times
                    log_file.tc_data["start_time_est"].append(
                        np.float64(gc_line_f(line_num))
                    )
            except Exception:
                log_error("Error processing ", "exc")
                continue
        if "volts" not in tc_headers and log_file.tc_data:
            if "$24V_AH" in log_file.data:
                volts = float(log_file.data["$24V_AH"].split(",")[0])
            elif "$10V_AH" in log_file.data:
                volts = float(log_file.data["$10V_AH"].split(",")[0])
            else:
                volts = 0.0
            log_file.tc_data["volts"] = [volts] * len(log_file.tc_data["p"])
        if "errors" not in tc_headers:
            log_file.tc_data["errors"] = [0] * len(log_file.tc_data["p"])

    state_data = {"secs": [], "state": [], "eop_code": []}
    # State
    for state_line in log_file.state:  # these are the string data lines, in an array
        state_line_parts = state_line.split(",")
        try:
            t = float(state_line_parts[0])
            s = state_line_parts[1].rstrip().lstrip()

            if len(state_line_parts) > 2:
                e = state_line_parts[2].rstrip().lstrip()

            else:
                e = ""
        except Exception:
            pass

        s_code = map_state_code(s)
        if s_code < 0:
            log_warning("Unknown gc state %s - skipping" % s)
            continue
        eop_code = map_eop_code(e)

        state_data["secs"].append(
            t + log_file_start_time
        )  # adjust st_secs and end_secs to be epoch times)
        state_data["state"].append(s_code)
        state_data["eop_code"].append(eop_code)

    log_file.gc_state_data = state_data

    # Convert list of paramaterized gc messages to
    # dict of type of messages, as dicts of arrays of values
    if log_file.gc_msg_list:
        msg_types = {y.msgtype for y in log_file.gc_msg_list}
        for mt in msg_types:
            for msg in log_file.gc_msg_list:
                if msg.msgtype == mt:
                    if mt not in log_file.gc_msg_dict:
                        # Init arrays
                        log_file.gc_msg_dict[mt] = {}
                        for field in msg._fields:
                            if field == "msgtype":
                                continue
                            log_file.gc_msg_dict[mt][field] = []
                    for field in msg._fields:
                        if field == "msgtype":
                            continue
                        log_file.gc_msg_dict[mt][field].append(msg._asdict()[field])
                        if field == "secs":
                            log_file.gc_msg_dict[mt][field][-1] += log_file_start_time

    # Load nav into table
    if log_file.nav_start and log_file.nav_stop:
        if len(log_file.nav_start) != len(log_file.nav_stop):
            log_warning("Mismatched NAV start/stops - dropping NAV table")
        else:
            log_file.accums["$NAV"] = [
                ii[0].rsplit(",", 1)[0] + "," + ii[1].rsplit(",", 1)[0]
                for ii in zip(log_file.nav_start, log_file.nav_stop, strict=True)
            ]

    # Accumulators for general tables
    for param_name, values in log_file.accums.items():
        param_header = known_accums[param_name]
        if param_header not in log_file.accum_heads:
            log_warning(
                f"{param_header} not found/no default supplied - dropping {param_name} table"
            )
            continue

        header_spec = log_file.accum_heads[param_header]
        if isinstance(header_spec, tuple):
            # Check for metadata first
            nc_var_name = f"{BaseNetCDF.nc_sg_log_prefix}{param_name.lstrip('$')}__{header_spec[0]}"
            try:
                md = BaseNetCDF.nc_var_metadata[nc_var_name]
            except Exception:
                log_error(
                    f"Missing metadata for log entry {param_name} (column:{header_spec[0]}) - dropping"
                )
                continue
            max_len = max([len(x) for x in values])
            log_file.tables[param_name][header_spec[0]] = np.array(
                [x.ljust(max_len) for x in values], dtype=f"S{max_len}"
            )
        else:
            header_spec = header_spec.split(",")
            for parm_val in values:
                try:
                    param_vals = parm_val.split(",")
                    if len(param_vals) != len(header_spec):
                        log_warning(
                            f"parameter {param_name},{parm_val} does not match {header_spec} - ignorming"
                        )
                        continue
                except Exception:
                    log_warning(
                        f"Could not process parameter {param_name},{parm_val}", "exc"
                    )
                else:
                    # TODO - Look up column types in BaseNetCDF.py and convert here
                    for k, v in zip(header_spec, param_vals, strict=True):
                        # parse the value
                        log_file.tables[param_name][k].append(v)

            # Convert the colums
            for col_name in header_spec:
                nc_var_name = (
                    f"{BaseNetCDF.nc_sg_log_prefix}{param_name.lstrip('$')}__{col_name}"
                )
                try:
                    md = BaseNetCDF.nc_var_metadata[nc_var_name]
                except Exception:
                    log_error(
                        f"Missing metadata for log entry {param_name} (column:{col_name}) - dropping"
                    )
                    log_file.tables[param_name].pop(col_name)
                    continue
                _, nc_data_type, _, _ = md
                # Here, should be able to do a conversion of the entire colums to nc array
                if nc_data_type == "c":
                    max_len = max(
                        [len(x) for x in log_file.tables[param_name][col_name]]
                    )
                    log_file.tables[param_name][col_name] = np.array(
                        [
                            x.ljust(max_len)
                            for x in log_file.tables[param_name][col_name]
                        ],
                        dtype=f"S{max_len}",
                    )
                else:
                    log_file.tables[param_name][col_name] = np.array(
                        log_file.tables[param_name][col_name], nc_data_type
                    )
        if len(log_file.tables[param_name]) == 0:
            log_file.tables.pop(param_name)

    if issue_warn:
        _log_warn_counts(warn_counts, in_filename, _warn_thresholds(alert_thresholds))

    return log_file


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Test entry point for logfile processing.

    Args:
        cmdline_args: The command line arguments (default sys.argv[1:]).

    Returns:
        0.
    """
    base_opts = BaseOpts.BaseOptions(
        "Test entry point for logfile processing",
        cmdline_args=cmdline_args,
        additional_arguments={
            "log_files": BaseOptsType.options_t(
                [],
                {
                    "LogFile",
                },
                ("log_files",),
                str,
                {"help": "Seaglider logfiles to process", "nargs": "*"},
            ),
        },
    )
    BaseLogger(base_opts)  # initializes BaseLog

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    # Sensor extensions
    (init_dict, init_ret_val) = Sensors.init_extensions(base_opts)
    if init_ret_val > 0:
        log_warning("Sensor initialization failed")

    # Initialize the FileMgr with data on the installed loggers
    FileMgr.logger_init(init_dict)

    # Initialze the netCDF tables
    BaseNetCDF.init_tables(init_dict)

    if not base_opts.log_files:
        base_opts.log_files = [
            ii.name
            for ii in base_opts.mission_dir.glob(
                "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].log"
            )
        ]

    for lf_name in base_opts.log_files:
        log_filename = base_opts.mission_dir / lf_name

        log_info(f"Processing file: {log_filename}")

        log_file = parse_log_file(log_filename)
        # You can dump the whole processed object using this method

        if log_file is not None:
            log_file.dump(sys.stdout)

        # Each row in the data is a dictionary, so you index it via the column header name
        # For example, to show the depth:
        # for i in data_file.data:
        #    print i['depth']

    return 0


if __name__ == "__main__":
    # Force time and date to be in UTC
    os.environ["TZ"] = "UTC"
    time.tzset()

    retval = 0
    try:
        retval = main()
    except SystemExit:
        pass
    except Exception:
        if DEBUG_PDB:
            _, _, tb = sys.exc_info()
            traceback.print_exc()
            pdb.post_mortem(tb)

    sys.exit(retval)
