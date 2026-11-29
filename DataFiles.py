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

"""Contains all routines for extracting data from a glider's data file."""

import collections
import copy
import os
import pathlib
import pdb
import re
import sys
import time
import traceback
import typing

import numpy as np
from numpy.typing import NDArray

import BaseOpts
import BaseOptsType
import CalibConst
import FileMgr
import Globals
import LogFile
import Sensors
import Utils
from BaseLog import (
    BaseLogger,
    log_critical,
    log_debug,
    log_error,
    log_info,
    log_warning,
)

DEBUG_PDB = False


def DEBUG_PDB_F() -> None:
    """Enter the debugger on exceptions."""
    if DEBUG_PDB:
        _, __, traceb = sys.exc_info()
        traceback.print_exc()
        pdb.post_mortem(traceb)


# A number that we can clear identify as a standing for "NaN"
# inf = 1e300000
# nan = inf/inf  Alas, this doesn't work
large = 1e300
inf = large * large
nan = inf - inf

# Setup the config file section and contents
data_files_section = "datafiles"
data_files_default_dict = {"sensor_file": [".sensors", None]}
removed_tag = "REMOVED_"
removed_re = re.compile("^%s" % removed_tag)


def _log_missing_columns(**columns: NDArray | None) -> None:
    """Logs the columns that stop a conversion to eng.

    Args:
        columns: The columns the conversion needs, by name.
    """
    missing = [name for name, col in columns.items() if col is None]
    log_error(f"Missing column(s) {missing} - can't convert to eng")


class DataFile:
    """Object representing a seaglider data file."""

    # Set from the file by process_data_file (or the netCDF by MakeDiveProfiles), not by __init__
    version: float | None = None
    start_ts: time.struct_time | None = None
    data: NDArray | None = None

    def __init__(self, file_type: str, calib_consts: dict[str, str | int | float] | None) -> None:
        """An empty data file of a type (see process_data_file).

        Args:
            file_type: "dat", "asc" or "eng".
            calib_consts: The mission's calibration constants.

        Raises:
            ValueError: An unknown file_type.
        """
        if file_type in ("dat", "asc", "eng"):
            self.file_type = file_type
        else:
            raise ValueError(
                "file_type %s not valid - only dat, asc or eng are valid" % file_type
            )
        self.glider = None
        self.mission = None
        self.dive = None
        self.selftest = None
        self.columns: list[str] = []
        # Only hold anything during asc_to_eng (the conversion and the sensors' asc2eng add to them)
        self.eng_cols: list[str] = []
        self.eng_dict: dict[str, typing.Any] = {}
        # MakeDiveProfiles may not have the constants yet, and sets them once it does
        self.calib_consts: dict[str, str | int | float] = calib_consts if calib_consts is not None else {}
        self.timeouts = collections.defaultdict(list)
        self.timeouts_obs = collections.defaultdict(list)
        self.timeouts_times = collections.defaultdict(str)

    def lookup_class_name(self, col_name: str) -> str:
        """The sensor (class) a column belongs to - its prefix, or "compass" for the compass columns.

        Args:
            col_name: The column, e.g. "sbect.tempFreq".

        Returns:
            The sensor, e.g. "sbect".
        """
        if col_name in ("heading", "pitch", "roll", "mag.x", "mag.y", "mag.z"):
            return "compass"
        elif "." in col_name:
            return col_name.split(".", 1)[0]
        else:
            return col_name

    def dat_to_asc(self) -> None:
        """Converts a data file to an ASC file (undoes the first differences).

        Raises:
            ValueError: The file isn't a dat (or already asc) file.
        """
        if self.file_type == "asc":
            return

        if self.file_type != "dat":
            raise ValueError(
                "Only dat types may be converted to asc - current type %s"
                % (self.file_type)
            )

        data = Utils.require(self.data, "data")
        row, col = data.shape
        for i in range(1, row):
            for j in range(col):
                if np.isfinite(data[i - 1][j]):
                    data[i][j] = data[i][j] + data[i - 1][j]

        self.file_type = "asc"

    def asc_to_eng(self, log_file: LogFile.LogFile) -> int:
        """Converts an ASC format to an ENG format.

        Any exception is a critical error, not expected.

        Args:
            log_file: The dive's log file.

        Returns:
            0 for success, 1 for failure.
        """
        if self.file_type == "eng":
            return 0

        if self.file_type != "asc":
            log_error(
                "Only asc types may be converted to eng - current type %s"
                % (self.file_type)
            )
            return 1

        start_ts = self.start_ts
        if start_ts is None:
            log_error("No start time - can't convert to eng")
            return 1

        self.eng_dict = {}
        self.eng_cols = []

        #
        # Truck processing
        #

        elaps_t = self.remove_col("elaps_t")
        if elaps_t is None:
            # Check for column marked as milliseconds
            elaps_tms = self.remove_col("elaps_tms")
            if elaps_tms is not None:
                # If present - convert back seconds, retaining precision
                elaps_t = elaps_tms / 1000.0
        depth = self.remove_col("depth")
        heading = self.remove_col("heading")
        pitchAng = self.remove_col("pitch")
        rollAng = self.remove_col("roll")
        AD_pitch = self.remove_col("AD_pitch")
        AD_roll = self.remove_col("AD_roll")
        AD_vbd = self.remove_col("AD_vbd")
        rec = self.remove_col("rec")
        GC_phase = self.remove_col("GC_phase")
        optional_cols = {}
        for c in ("volt1", "volt2", "curr1", "curr2", "GC_state"):
            optional_cols[c] = self.remove_col(c)

        if elaps_t is None or depth is None or heading is None or pitchAng is None or rollAng is None or rec is None:
            _log_missing_columns(
                elaps_t=elaps_t, depth=depth, heading=heading, pitch=pitchAng, roll=rollAng, rec=rec
            )
            return 1

        num_rows = len(elaps_t)

        # Conversions - some instruments need conversions from the asc representation
        # to the eng representation

        # Time
        start_time_seconds = (
            log_file.start_ts.tm_hour * 3600
            + log_file.start_ts.tm_min * 60
            + log_file.start_ts.tm_sec
        )
        elaps_t_0000 = elaps_t + start_time_seconds

        pitch_cm_per_ad = log_file.data["$PITCH_CNV"]
        pitch_center = log_file.data["$C_PITCH"]
        roll_deg_per_ad = log_file.data["$ROLL_CNV"]
        roll_center_climb = log_file.data["$C_ROLL_CLIMB"]
        roll_center_dive = log_file.data["$C_ROLL_DIVE"]
        vbd_cc_per_ad = log_file.data["$VBD_CNV"]
        vbd_center = log_file.data["$C_VBD"]

        head = heading / 10.0
        pitchAng = pitchAng / 10.0
        rollAng = rollAng / 10.0

        # For version 67.00 and later, the pitchCtl rollCtl (both misnamed) and vbdCC are
        # not reported in the .eng file because the correstponding .dat file. vbdCC will
        # need to be derived from the GC table in the logfile
        #
        # GC_phase is dropped because it has little meaning in the new code base
        if AD_pitch is not None:
            if AD_roll is None or AD_vbd is None or GC_phase is None:
                _log_missing_columns(AD_roll=AD_roll, AD_vbd=AD_vbd, GC_phase=GC_phase)
                return 1
            pitchCtl = (AD_pitch - pitch_center) * pitch_cm_per_ad

            rollCtl = np.zeros(num_rows, float)
            for i in range(num_rows):
                if pitchAng[i] > 0.0:
                    rollCtl[i] = (AD_roll[i] - roll_center_climb) * roll_deg_per_ad
                else:
                    rollCtl[i] = (AD_roll[i] - roll_center_dive) * roll_deg_per_ad

            vbdCC = (AD_vbd - vbd_center) * vbd_cc_per_ad
            # Set up the eng columns - order matters
            self.eng_cols = [
                "elaps_t_0000",
                "elaps_t",
                "depth",
                "head",
                "pitchAng",
                "rollAng",
                "pitchCtl",
                "rollCtl",
                "vbdCC",
                "rec",
                "GC_phase",
            ]
            self.eng_dict["pitchCtl"] = pitchCtl
            self.eng_dict["rollCtl"] = rollCtl
            self.eng_dict["vbdCC"] = vbdCC
            self.eng_dict["GC_phase"] = GC_phase
        else:
            # Set up the eng columns - order matters
            self.eng_cols = [
                "elaps_t_0000",
                "elaps_t",
                "depth",
                "head",
                "pitchAng",
                "rollAng",
                "rec",
            ]

        # Scale with reported pressure if using a kistler.cnf file
        pressure = self.remove_col("pressure")
        press_counts = self.remove_col("press_counts")
        if pressure is not None:
            if press_counts is None:
                log_error("pressure column with no press_counts - can't convert to eng")
                return 1
            self.eng_cols.append("pressure")
            self.eng_dict["pressure"] = pressure / 10.0
            self.eng_cols.append("press_counts")
            self.eng_dict["press_counts"] = press_counts

        # Add common columns to the output dictionary
        self.eng_dict["elaps_t_0000"] = elaps_t_0000
        self.eng_dict["elaps_t"] = elaps_t
        self.eng_dict["depth"] = depth
        self.eng_dict["head"] = head
        self.eng_dict["pitchAng"] = pitchAng
        self.eng_dict["rollAng"] = rollAng
        self.eng_dict["rec"] = rec
        for c in ("volt1", "volt2", "curr1", "curr2", "GC_state"):
            if (c in optional_cols) and (optional_cols[c] is not None):
                self.eng_dict[c] = optional_cols[c]
                self.eng_cols.append(c)

        #
        # Sensor processing
        #
        Sensors.process_sensor_extensions("asc2eng", self)

        unhandled_cols = []
        for x in self.columns:
            if not self.removed_col(x) and len(x) > 0:
                unhandled_cols.append(x)

        # Default handler
        if len(unhandled_cols) > 0:
            log_info(
                "asc2eng - no handler found for columns %s - using default handler (no scaling or offset applied)"
                % unhandled_cols
            )
            for x in unhandled_cols:
                self.eng_cols.append(x)
                self.eng_dict[x] = self.remove_col(x)

        self.data = np.zeros((num_rows, len(self.eng_cols)), np.float64)

        for i in range(num_rows):
            for j in range(len(self.eng_cols)):
                self.data[i][j] = self.eng_dict[self.eng_cols[j]][i]

        self.columns = self.eng_cols
        self.eng_cols = []
        self.eng_dict = {}

        # Process timeouts

        # Remap the class names
        old_cls_names = list(self.timeouts_obs.keys())
        new_cls_names = copy.deepcopy(old_cls_names)
        Sensors.process_sensor_extensions(
            "remap_engfile_columns_netcdf", self.calib_consts, new_cls_names
        )
        for old_cls, new_cls in zip(old_cls_names, new_cls_names, strict=True):
            self.timeouts_obs[new_cls] = self.timeouts_obs.pop(old_cls)

        # Convert obs to epoch times and count up timeouts
        start_time = time.mktime(start_ts)
        for cls, obs in self.timeouts_obs.items():
            try:
                for ob in obs:
                    self.timeouts_times[cls] += (
                        f"{start_time + self.data[ob, self.columns.index('elaps_t')]:.3f},"
                    )
            except Exception:
                log_error(f'Failed processing timeouts for instrument "{cls}"', "exc")

        # Mark the new data type
        self.file_type = "eng"
        return 0

    def dump(self, fo: typing.TextIO = sys.stdout, header_only: int = 0, matlab_comment_override: int = 0) -> None:
        """Dumps the file back out - or optionally, just the header data.

        Args:
            fo: Where to write it.
            header_only: Only the header.
            matlab_comment_override: The header's comment character: -1 don't use %, 0 as the file format
                says, 1 use %.
        """
        self.eng_decimal_pts: dict[str, int] = {}
        Sensors.process_sensor_extensions(
            "eng_decimal_pts", self.columns, self.eng_decimal_pts
        )

        if matlab_comment_override > 0:
            prefix = "%"
        elif matlab_comment_override < 0:
            prefix = ""
        elif self.file_type == "eng":
            prefix = "%"
        else:
            prefix = ""
        fo.write("%sversion: %2.2f\n" % (prefix, Utils.require(self.version, "version")))
        fo.write("%sglider: %d\n" % (prefix, self.glider))
        fo.write("%smission: %d\n" % (prefix, self.mission))
        if self.dive is not None:
            fo.write("%sdive: %d\n" % (prefix, self.dive))
        elif self.selftest is not None:
            fo.write("%sselftest: %d\n" % (prefix, self.selftest))
        else:
            log_error("Neither dive nor selftest was set")
        fo.write("%sbasestation_version: %s\n" % (prefix, Globals.basestation_version))
        # Timeouts
        for cls, timeouts in self.timeouts.items():
            fo.write(f"%{cls}_timeouts:{timeouts}\n")
        for cls, obs in self.timeouts_obs.items():
            fo.write(f"%{cls}_timeouts_obs:{','.join([str(x) for x in obs])}\n")
        for cls, times in self.timeouts_times.items():
            fo.write(f"%{cls}_timeouts_times:{times}\n")
        time_string = time.strftime("%m %d %y %H %M %S", Utils.require(self.start_ts, "start_ts"))
        time_parts = time_string.split()
        fo.write(
            "%sstart: %s %s %3d %s %s %s\n"
            % (
                prefix,
                time_parts[0],
                time_parts[1],
                int(time_parts[2]) + 100,
                time_parts[3],
                time_parts[4],
                time_parts[5],
            )
        )
        if not header_only:
            fo.write(
                "%scolumns: " % (prefix),
            )
            for i in range(len(self.columns) - 1):
                # print >>fo, "%s," % i.lstrip().rstrip(),
                fo.write("%s," % self.columns[i].lstrip().rstrip())
            # Write the last one out
            fo.write("%s" % self.columns[-1].lstrip().rstrip())
            fo.write("\n")
            fo.write("%sdata:\n" % (prefix))
            data = Utils.require(self.data, "data")
            row, col = data.shape
            for i in range(row):
                for j in range(col):
                    if np.isfinite(data[i][j]):
                        # print >>fo, '%0.f' % data[i][j],
                        if self.file_type == "eng":
                            fmt = "%.3f "
                            # Check to see if different decimal points of precision are needed
                            if self.columns[j] in self.eng_decimal_pts:
                                fmt = f"%.{self.eng_decimal_pts[self.columns[j]]}f "
                            fo.write(fmt % data[i][j])
                        else:
                            fo.write("%0.f " % data[i][j])
                    else:
                        if self.file_type == "dat":
                            fo.write("N")
                        else:
                            fo.write("NaN ")
                fo.write("\n")

    def remove_col(self, label: str) -> NDArray | None:
        """Fetches the column of data matching the label, and marks it removed in the columns list.

        Args:
            label: The column.

        Returns:
            The values, or None if there's no such column.
        """
        if self.data is None:
            return None
        try:
            ret_val = np.array(self.data[:, self.columns.index(label)], float)
            # we don't delete the data itself so make it inaccessible later
            # this also has the advantage that it is clear who is responsible
            self.columns[self.columns.index(label)] = "%s%s" % (removed_tag, label)
        except ValueError:
            ret_val = None

        return ret_val

    def remove_col_regex(self, regex: str) -> NDArray | None:
        """Fetches the first column matching the regex, and marks it removed in the columns list.

        Args:
            regex: The pattern (re.match against the column names).

        Returns:
            The values, or None if no column matches.
        """
        for c in self.columns:
            if re.match(regex, c):
                return self.remove_col(c)

        return None

    def removed_col(self, label: str) -> re.Match[str] | None:
        """Tests whether the label refers to a removed column (which really isn't removed, just labeled as such).

        Args:
            label: The column label.

        Returns:
            A match if it's a removed column's label, else None.
        """
        return removed_re.search(label)

    def get_col(self, label: str) -> NDArray | None:
        """Fetches the column of data matching the label.

        Args:
            label: The column.

        Returns:
            The values, or None if there's no such column.
        """
        if self.data is None:
            return None
        try:
            ret_val = np.array(self.data[:, self.columns.index(label)], float)
        except ValueError:
            ret_val = None

        return ret_val

    def update_col(self, label: str, data: NDArray) -> None:
        """Updates the data in an existing column.

        Args:
            label: The column.
            data: Its new values.
        """
        Utils.require(self.data, "data")[:, self.columns.index(label)] = data

    def find_col(self, alternative_columns: list[str]) -> tuple[str, NDArray] | tuple[None, None]:
        """Finds the first of the alternative column names present.

        Args:
            alternative_columns: The names, in order of preference.

        Returns:
            (name, values), or (None, None) if none is present.
        """
        for column_name in alternative_columns:
            values_v = self.get_col(column_name)
            if values_v is not None:
                return (column_name, values_v)
        return (None, None)

    def remap_engfile_columns(self) -> None:
        """Remaps column header names to canonical forms suitable for other languages.

        Including ourselves when we re-read in MDP:load_dive_profile_data(). Converts instrument.datacol and
        the general issue of '.' in netCDF names - not every programming language supports these variables,
        specifically some Matlab toolbox functions.
        """
        new_columns = []
        for column_name in self.columns:
            # Remove the . separator for sensor.column preserving order
            new_columns.append(column_name.replace(".", "_"))

        # See if a sensor column name needs to be remapped for output
        Sensors.process_sensor_extensions(
            "remap_engfile_columns_netcdf", self.calib_consts, new_columns
        )
        # update
        self.columns = new_columns
        return None

    def eliminate_rows(self, bad_rows: list[int]) -> None:
        """Unimplemented (a no-op): would remove the listed rows from the data set.

        Args:
            bad_rows: The rows.
        """
        # (row,col) = self.data.shape
        # temp = array ()
        pass


def process_data_file(
    in_filename: str | pathlib.Path,
    file_type: str,
    calib_consts: dict[str, str | int | float] | None,
    timeout_alert_threshold: int | None = None,
) -> DataFile | None:
    """Processes any Seaglider data file.

    Args:
        in_filename: The .dat/.asc/.eng file.
        file_type: "dat", "asc" or "eng".
        calib_consts: The mission's calibration constants.
        timeout_alert_threshold: A sensor's timeouts in a .dat file raise a TIMEOUT alert only
            when there are more than this many (fewer are logged as a warning). None for the
            --timeout_alert_threshold default.

    Returns:
        A DataFile object, or None for an error.
    """
    if timeout_alert_threshold is None:
        timeout_alert_threshold = BaseOpts.global_options_dict[
            "timeout_alert_threshold"
        ].default_val

    try:
        raw_data_file = pathlib.Path(in_filename).open("r")
    except OSError:
        log_error(f"Could not open {in_filename} for reading")
        return None

    line_count = 0
    rows = []
    # Process the header
    while True:
        raw_line_temp = raw_data_file.readline()
        log_debug("[%s]" % raw_line_temp)
        raw_line = raw_line_temp.rstrip()
        line_count += 1
        if raw_line == "":
            log_error("No valid header found in %s" % in_filename)
            return None

        raw_strs = raw_line.split(":")
        log_debug("Line parsed %s" % raw_line)

        if line_count == 1:
            if raw_strs[0] == "version" or raw_strs[0] == "%version":
                data_file = DataFile(file_type, calib_consts)
                try:
                    data_file.version = float(raw_strs[1])
                except ValueError:
                    # Might be an iRobot version - major.minor.rev1.rev2
                    tmp2 = raw_strs[1].rsplit(".", 2)[0]
                    try:
                        data_file.version = float(tmp2)
                    except ValueError:
                        log_error("Unknown version %s = assuming 66.00" % raw_strs[1])
                        data_file.version = 66.00
                continue
            else:
                # The file is garbage (e.g. a tar uploaded as a data file) - a short, escaped copy of the line
                log_error(f"first line did not contain a version string {raw_line[:80]!r}")
                return None

        if raw_strs[0] == "glider" or raw_strs[0] == "%glider":
            data_file.glider = int(raw_strs[1])
            continue
        elif raw_strs[0] == "mission" or raw_strs[0] == "%mission":
            data_file.mission = int(raw_strs[1])
            continue
        elif raw_strs[0] == "dive" or raw_strs[0] == "%dive":
            data_file.dive = int(raw_strs[1])
            continue
        elif raw_strs[0] == "selftest" or raw_strs[0] == "%selftest":
            data_file.selftest = int(raw_strs[1])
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
                data_file.start_ts = Utils.fix_gps_rollover(
                    time.strptime(time_string, "%m %d %y %H %M %S")
                )
            except ValueError:
                log_error(f"Bad time string found {time_string}")
                data_file.start_ts = time.strptime("1 1 70 0 0 0", "%m %d %y %H %M %S")
        elif raw_strs[0] == "columns" or raw_strs[0] == "%columns":
            for i in raw_strs[1].rstrip().split(","):
                if len(i):
                    data_file.columns.append(i.lstrip().rstrip(chr(0x1A)))
            continue
        elif (
            "timeouts_obs" in raw_strs[0]
            or "timeouts_times" in raw_strs[0]
            or "timeouts" in raw_strs[0]
        ):
            try:
                tmp = raw_strs[0]
                if tmp.startswith("%"):
                    tmp = tmp[1:]
                cls, ttype = tmp.split("_", 1)
                if "obs" in ttype:
                    data_file.timeouts_obs[cls] = [
                        int(x) for x in raw_strs[1].rstrip().split(",")
                    ]
                elif "times" in ttype:
                    data_file.timeouts_times[cls] = raw_strs[1]
                else:
                    data_file.timeouts[cls] = raw_strs[1]
            except Exception:
                log_error(f"Problems processing timeouts line {line_count}", "exc")
            continue
        elif raw_strs[0] == "data" or raw_strs[0] == "%data":
            break

    # Every use of a data file needs the start time
    if data_file.start_ts is None:
        log_error(f"No start line in the header of {in_filename}")
        return None

    # Process the data
    prev_len = -1
    data_row = -1
    while True:
        raw_line = raw_data_file.readline().rstrip()
        line_count += 1
        data_row += 1
        if raw_line == "" or raw_line[-1] == "\x1a":
            break
        raw_strs = raw_line.split()
        row = []
        l_timeouts_obs = collections.defaultdict(int)
        for i in range(len(raw_strs)):
            if (raw_strs[i])[0:1] == "N":
                row.append(nan)
            elif (raw_strs[i])[0:1] == "T":
                l_timeouts_obs[data_file.lookup_class_name(data_file.columns[i])] = (
                    data_row
                )
                row.append(nan)
            else:
                try:
                    row.append(float(raw_strs[i]))
                except Exception:
                    log_error(
                        "Problems converting [%s] to float from line [%s] (%s, line %d) -- skipping"
                        % (raw_strs[i], raw_line, in_filename, line_count)
                    )
                    row = []
                    break

        if len(row):
            rows.append(row)
            for k, v in l_timeouts_obs.items():
                data_file.timeouts_obs[k].append(v)

            if prev_len > -1 and len(row) != prev_len:
                log_error(
                    "line length problem line:%d prev_len:%d curr_len:%d"
                    % (line_count, prev_len, len(row))
                )
            prev_len = len(row)

    # Timeouts only appear in the .dat file - for asc and eng they are transformed into NaNs (N)
    # Calls for processing eng files populate this field from the header section
    if file_type == "dat":
        for cls, obs in data_file.timeouts_obs.items():
            new_cls = [cls]
            Sensors.process_sensor_extensions(
                "remap_engfile_columns_netcdf", data_file.calib_consts, new_cls
            )
            data_file.timeouts[new_cls[0]] = len(obs)
            # Note: The warning is issued for the old class name, since that is what is in the .dat file,
            # but the time out is tracked for the renamed class name, which is what will be in the
            # .eng and .nc file
            # A few timeouts are normal for serial sensors - alert only above the threshold
            log_warning(
                f"{data_file.timeouts[new_cls[0]]:d} timeout(s) seen for {cls} in {in_filename}",
                alert="TIMEOUT"
                if data_file.timeouts[new_cls[0]] > timeout_alert_threshold
                else None,
            )

    raw_data_file.close()
    try:
        data_file.data = np.array(rows, float)
    except Exception as exception:
        log_error(
            f"Not all data rows the same length in {in_filename} ({exception}) - skipping",
            alert="BAD_DATA_FILE",
        )
        return None
    else:
        return data_file


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Processes seaglider data files from dat to asc.

    Any exception is a critical error, not expected.

    Args:
        cmdline_args: The command line.

    Returns:
        0 for success, 1 for failure.
    """
    # Get options
    base_opts = BaseOpts.BaseOptions(
        "Processes seaglider data files from dat to asc",
        cmdline_args=cmdline_args,
        additional_arguments={
            "data_files": BaseOptsType.options_t(
                [],
                {
                    "DataFiles",
                },
                ("data_files",),
                str,
                {
                    "help": "Seaglider .dat file to process",
                    "nargs": "*",
                },
            ),
        },
    )
    BaseLogger(base_opts)  # initializes BaseLog

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    sg_calib_file_name = base_opts.mission_dir / "sg_calib_constants.m"

    calib_consts = CalibConst.getSGCalibrationConstants(sg_calib_file_name)
    if not calib_consts:
        log_warning("Could not process %s" % sg_calib_file_name)

    (_, init_ret_val) = Sensors.init_extensions(base_opts)
    if init_ret_val > 0:
        log_warning("Sensor initialization failed")

    if not base_opts.data_files:
        base_opts.data_files = [
            ii.name
            for ii in base_opts.mission_dir.glob(
                "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].dat"
            )
        ]

    for df_name in base_opts.data_files:
        datafile_name = base_opts.mission_dir / df_name

        log_info("Processing file: %s" % datafile_name)

        fc = FileMgr.FileCode(datafile_name, 0)

        if fc.is_seaglider() or fc.is_seaglider_selftest():
            if fc.is_gzip() or fc.is_tar() or fc.is_tgz():
                log_info("Handling compressed or tar files NYI: %s" % datafile_name)
                return 0
            elif not fc.is_received():
                log_info("Don't know how to handle %s" % datafile_name)
                return 1
            elif fc.is_data():
                log_info("Processing %s from a data to asc format" % datafile_name)
                data_file = process_data_file(
                    datafile_name,
                    "dat",
                    calib_consts,
                    timeout_alert_threshold=base_opts.timeout_alert_threshold,
                )
                if not data_file:
                    return 1

                data_file.dat_to_asc()

                logfile_name = datafile_name.with_suffix(".log")

                log_file = LogFile.parse_log_file(
                    logfile_name,
                    issue_warn=True,
                    alert_thresholds=LogFile.warn_alert_thresholds(base_opts),
                )
                if not log_file:
                    continue
                if data_file.asc_to_eng(log_file):
                    log_error("%s failed in conversion from asc to eng" % datafile_name)

                data_file.dump(sys.stdout)
            else:
                log_info("Don't know how to process %s" % datafile_name)
                continue
        else:
            # Assume its an eng file
            data_file = process_data_file(datafile_name, "eng", calib_consts)
            if not data_file:
                return 1
            data_file.dump(sys.stdout)

    return 0


if __name__ == "__main__":
    retval = 1

    # Force to be in UTC
    os.environ["TZ"] = "UTC"
    time.tzset()

    try:
        retval = main()
    except SystemExit:
        pass
    except Exception:
        DEBUG_PDB_F()
        log_critical("Unhandled exception in main -- exiting")

    sys.exit(retval)
