#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2024, 2024, 2025, 2026  University of Washington.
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

"""Support for loading and running Sensor extensions."""

import collections
import contextlib
import math
import os
import pathlib
import re
import shutil
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

import BaseNetCDF
import LogFile
import Utils
import Utils2
from BaseLog import log_debug, log_error, log_info, log_warning
from NcVarMeta import NcVarMeta

if TYPE_CHECKING:
    from BaseOpts import BaseOptions
    from DataFiles import DataFile
    from FileMgr import FileCode

known_logger_dict_keys = (
    "logger_prefix",
    "netcdf_metadata_adds",
    "known_files",
    "known_mailer_tags",
    "known_ftp_tags",
    "eng_file_reader",
    "strip_files",
)
known_sensor_dict_keys = ("logger_prefix", "netcdf_metadata_adds")

# How each sensor hook is called: the number of positional arguments, counting the base_opts and module name
# process_sensor_extensions/process_logger_func put first. Every call site of a hook must pass this many - a hook
# that can't take its call is logged and dropped at load (check_hooks), not left to raise when it's called.
hook_positional_args: dict[str, int] = {
    "init_sensor": 2,  # (module_name, init_dict) - called here, at load
    "init_logger": 2,
    "add_netcdf_meta": 2,
    "asc2eng": 3,  # DataFiles
    "remap_instrument_names": 3,  # ScienceGrid, scicon_ext
    "remap_engfile_columns_netcdf": 4,  # DataFiles
    "eng_decimal_pts": 4,  # DataFiles, scicon_ext
    "process_log_files": 4,  # Base
    "sensor_data_processing": 5,  # MakeDiveProfiles
    "process_payload_files": 6,  # Base
    "process_tar_members": 6,  # Base
    "process_data_files": 6,  # Base
    "eng_file_reader": 3,  # MakeDiveProfiles: (file_names, nc_info_d, calib_consts) - no base_opts or name
}
init_hooks = ("init_logger", "init_sensor", "add_netcdf_meta")


def check_hooks(module_name: str, hooks: dict[str, Any], names: Iterable[str], skipping: str | None = None) -> bool:
    """Drops the hooks that can't take the call their name always gets (hook_positional_args), with a log_error.

    Names not in the table, and values that aren't callable, aren't checked.

    Args:
        module_name: The extension (for the message).
        hooks: The extension's functions, by hook name - mismatched ones are removed.
        names: The hook names to check.
        skipping: What the message says is skipped (default: the hook).

    Returns:
        True if every checked hook fits.
    """
    ok = True
    for name in names:
        func = hooks.get(name)
        n_positional = hook_positional_args.get(name)
        if n_positional is None or not callable(func):
            continue
        why = Utils.call_mismatch(func, n_positional, ())
        if why:
            log_error(f"Sensor extension {module_name} {name}() can't be called: {why} - skipping {skipping or name}")
            del hooks[name]
            ok = False
    return ok


class SensorExtensions:
    """Object to manage calling sensor extensions."""

    def __init__(
        self,
        base_opts: BaseOptions,
        sensor_extension_subdirectory: str = "Sensors",
        sensor_extension_base_name: str = ".sensors",
    ) -> None:
        """Finds the sensor extension files (basestation, group and mission).

        Args:
            base_opts: Options object.
            sensor_extension_subdirectory: The extensions' directory, under the basestation directory.
            sensor_extension_base_name: The extension list's file name.
        """
        self.__base_opts = base_opts
        self.__extension_file_name = None
        self.__extension_directory = None
        self.__se_dict = collections.OrderedDict()
        basestation_directory = base_opts.basestation_directory
        sensor_extension_directory = (
            pathlib.Path(basestation_directory) / sensor_extension_subdirectory
        )
        sensor_extension_file_name = (
            sensor_extension_directory / sensor_extension_base_name
        )
        extension_file_name = sensor_extension_file_name.expanduser().absolute()
        if not extension_file_name.exists():
            log_info(
                "No %s file found - skipping %s processing"
                % (extension_file_name, extension_file_name)
            )
            return
        if not sensor_extension_directory.exists():
            log_error(
                f"Sensor extension directory {sensor_extension_directory} not found"
            )
            return

        self.__extension_file_name = extension_file_name
        self.__extension_directory = sensor_extension_directory
        if base_opts.group_etc:
            self.__group_extension_file_name = (
                base_opts.group_etc / sensor_extension_base_name
            )
            self.__group_extension_directory = base_opts.group_etc
        else:
            self.__group_extension_file_name = None
            self.__group_extension_directory = None

        if base_opts.mission_dir:
            self.__mission_extension_file_name = (
                base_opts.mission_dir / sensor_extension_base_name
            )
            self.__mission_extension_directory = base_opts.mission_dir
        else:
            self.__mission_extension_file_name = None
            self.__mission_extension_directory = None

    def init_sensor_extensions(self) -> tuple[dict, int]:
        """Initializes the internal call structures.

        This may fail, so we run this outside the constructor.

        Returns:
            dictionary of sensor descriptions ({} if not enabled or the basestation's list failed)
            success:
                0 - success
                1 - failure
        """

        def process_one_extension_file(
            extension_file_name: str | pathlib.Path | None,
            extension_directory: str | pathlib.Path | None,
            additional_search_directory: str | pathlib.Path | None,
            error_on_missing: bool = False,
        ) -> int:
            log_debug(f"Starting processing on {extension_file_name}")
            if (
                extension_file_name is None
                or not pathlib.Path(extension_file_name).exists()
            ):
                if error_on_missing:
                    log_error(
                        f"{extension_file_name} does not exist - skipping sensor init"
                    )
                    return 1
                else:
                    log_debug(f"{extension_file_name} does not exist - skipping")
                    return 0
            try:
                with pathlib.Path(extension_file_name).open("r") as extension_file:
                    return_val = 0
                    for extension_line in extension_file:
                        extension_line = extension_line.rstrip()
                        log_debug(f"extension file line = ({extension_line})")
                        if extension_line == "":
                            continue
                        if extension_line[0] != "#":
                            log_debug(
                                "Processing %s line (%s)"
                                % (extension_file_name, extension_line)
                            )
                            extension_line.rstrip()
                            extension_elts = extension_line.split(",")
                            for search_directory in (
                                extension_directory,
                                additional_search_directory,
                            ):
                                if search_directory is None:
                                    continue
                                # A str: it's the extension's name, passed to every extension
                                # call as module_name and used as its init_dict key
                                extension_module_name = os.path.join(  # noqa: PTH118
                                    search_directory, extension_elts[0]
                                )
                                if extension_module_name in self.__se_dict:
                                    log_warning(
                                        f"{extension_module_name} already loaded - skipping"
                                    )
                                    continue
                                if not pathlib.Path(extension_module_name).exists():
                                    if error_on_missing:
                                        log_error(
                                            f"Extension {extension_module_name} does not exist - skipping"
                                        )
                                    else:
                                        log_debug(
                                            f"Extension {extension_module_name} does not exist - skipping"
                                        )
                                    continue

                                tail = pathlib.Path(extension_module_name).suffix
                                # the extension's functions, then its logger/sensor settings (logger_prefix, ...)
                                temp_dict: dict[str, Any] = {}
                                if tail == ".py":
                                    extension_module = Utils.loadmodule(
                                        extension_module_name
                                    )
                                    if extension_module is None:
                                        log_error(
                                            f"Error loading {extension_module_name} - skipping"
                                        )
                                        return_val = 1
                                    else:
                                        for processing_func in extension_elts[1:]:
                                            try:
                                                temp_dict[processing_func] = (
                                                    extension_module.__dict__[
                                                        processing_func
                                                    ]
                                                )
                                            except KeyError:
                                                log_warning(
                                                    "Sensor extension %s does not contain function %s, but is configured to have it - skipping"
                                                    % (
                                                        extension_module_name,
                                                        processing_func,
                                                    )
                                                )

                                elif tail == ".cnf":
                                    # For .cnf file sensors, install the appropriate built in handler
                                    # and for logdev sensors, pull out the prefix
                                    for processing_func in extension_elts[1:]:
                                        # Truth to tell, asc2eng and init_sensor are REQUIRED
                                        if processing_func == "asc2eng":
                                            temp_dict[processing_func] = (
                                                conf_file_asc2eng
                                            )
                                        elif processing_func == "init_sensor":
                                            temp_dict[processing_func] = (
                                                conf_file_init_sensor
                                            )
                                        elif processing_func == "init_logger":
                                            temp_dict[processing_func] = (
                                                conf_file_init_logger
                                            )
                                        elif processing_func == "process_data_files":
                                            temp_dict[processing_func] = (
                                                conf_file_process_data_files
                                            )
                                        elif processing_func == "add_netcdf_meta":
                                            temp_dict[processing_func] = (
                                                conf_file_add_netcdf_meta
                                            )
                                        elif processing_func == "eng_decimal_pts":
                                            temp_dict[processing_func] = (
                                                conf_file_eng_decimal_pts
                                            )
                                        else:
                                            log_error(
                                                "Unknown processing function %s for cnf file %s"
                                                % (
                                                    processing_func,
                                                    extension_module_name,
                                                )
                                            )
                                            return_val = 1

                                else:
                                    log_error(
                                        "Unknown extension %s - skipping %s"
                                        % (tail, extension_module_name)
                                    )
                                    return_val = 1
                                    continue
                                # An init hook that can't be called means the extension can't be set up
                                if not check_hooks(
                                    extension_module_name, temp_dict, init_hooks, "the extension"
                                ):
                                    continue
                                # If we get here temp_dict is initialized as a logger or a sensor
                                # An extension can be for a logger or sensor - not both
                                if "init_logger" in temp_dict:
                                    ttemp_dict = {}
                                    extension_ret_val = temp_dict["init_logger"](
                                        extension_module_name, ttemp_dict
                                    )
                                    if extension_ret_val < 0:
                                        log_debug(
                                            "Error running init_logger (%s) - return %d"
                                            % (extension_module_name, extension_ret_val)
                                        )
                                        return_val = 1
                                    else:
                                        for i in known_logger_dict_keys:
                                            with contextlib.suppress(Exception):
                                                temp_dict[i] = ttemp_dict[
                                                    extension_module_name
                                                ][i]

                                if "init_sensor" in temp_dict:
                                    ttemp_dict = {}
                                    extension_ret_val = temp_dict["init_sensor"](
                                        extension_module_name, ttemp_dict
                                    )
                                    if extension_ret_val < 0:
                                        log_error(
                                            "Error running init_sensor (%s) - return %d"
                                            % (extension_module_name, extension_ret_val)
                                        )
                                        return_val = 1
                                    else:
                                        for i in known_sensor_dict_keys:
                                            with contextlib.suppress(Exception):
                                                temp_dict[i] = ttemp_dict[
                                                    extension_module_name
                                                ][i]
                                if "add_netcdf_meta" in temp_dict:
                                    ttemp_dict = {}
                                    extension_ret_val = temp_dict["add_netcdf_meta"](
                                        extension_module_name, ttemp_dict
                                    )
                                    if extension_ret_val < 0:
                                        log_error(
                                            "Error running init_sensor (%s) - return %d"
                                            % (extension_module_name, extension_ret_val)
                                        )
                                        return_val = 1
                                    else:
                                        for i in known_sensor_dict_keys:
                                            with contextlib.suppress(Exception):
                                                temp_dict[i] = ttemp_dict[
                                                    extension_module_name
                                                ][i]
                                # The other hooks (eng_file_reader may have come from init_logger's dict)
                                check_hooks(
                                    extension_module_name,
                                    temp_dict,
                                    [k for k in temp_dict if k not in init_hooks],
                                )
                                # set sensor extension dictionary
                                self.__se_dict[extension_module_name] = temp_dict
            except Exception:
                log_error(
                    f"Problems processing {extension_file_name} - skipping", "exc"
                )
                return 1

            log_debug(f"Finished processing on {extension_file_name}")
            return return_val

        if self.__extension_file_name is None:
            log_warning("Sensor extension not enabled - skipping processing")
            return ({}, 0)

        ret_val = process_one_extension_file(
            self.__extension_file_name,
            self.__extension_directory,
            None,
            error_on_missing=True,
        )
        if ret_val:
            return ({}, 1)

        if self.__group_extension_file_name:
            ret_val |= process_one_extension_file(
                self.__group_extension_file_name,
                self.__extension_directory,
                self.__group_extension_directory,
            )

        ret_val |= process_one_extension_file(
            self.__mission_extension_file_name,
            self.__extension_directory,
            self.__mission_extension_directory,
        )

        return (self.__se_dict, ret_val)

    def process_sensor_extensions(self, processing_func: str, *args: object) -> int:
        """Processes the instruments extension file.

        Calls each extension configured for the processing function with the supplied arguments.

        Args:
            processing_func: The extension function's name.
            *args: Passed to the function (after base_opts and the extension's name).

        Returns:
            0 - success
            1 - failure
        """
        ret_val = 0
        for key in list(self.__se_dict.keys()):
            ext = self.__se_dict[key]
            if processing_func in ext:
                extension_ret_val = ext[processing_func](self.__base_opts, key, *args)
                if extension_ret_val is None:
                    log_warning(f"Extension returned None ({key},{processing_func})")
                    ret_val = 1
                elif extension_ret_val < 0:
                    log_debug(
                        "Error running %s(%s) - return %s"
                        % (key, processing_func, str(extension_ret_val))
                    )
                    ret_val = 1
        return ret_val

    def process_logger_func(
        self, logger_prefix: str, processing_func: str, *args: object
    ) -> int:
        """Process a logger function.

        Args:
            logger_prefix: The logger's file prefix (e.g. "sc").
            processing_func: The logger function's name.
            *args: Passed to the function (after base_opts and the extension's name).

        Returns:
            -1 - logger does not support that function
            0 - success
            1 - failure

        """
        for key in list(self.__se_dict.keys()):
            d = self.__se_dict[key]
            if "logger_prefix" in d and d["logger_prefix"] == logger_prefix:
                if processing_func in d:
                    extension_ret_val = d[processing_func](self.__base_opts, key, *args)
                    if extension_ret_val < 0:
                        log_error(
                            "Error running %s(%s) - return %d"
                            % (key, processing_func, extension_ret_val)
                        )
                        return 1
                    else:
                        return 0
                else:
                    log_error(
                        "Logger %s does not support %s, but was called as if it did"
                        % (key, processing_func)
                    )
                    return -1
        return 0


# Helper routines
sensor_extensions: SensorExtensions | None


def set_globals() -> None:
    """Allows globals to be reset externally."""
    global sensor_extensions

    sensor_extensions = None


# Set globals on import
set_globals()


def init_extensions(base_opts: BaseOptions) -> tuple[dict, int]:
    """Initializes sensor extensions.

    Args:
        base_opts: Options object.

    Returns:
        The sensor descriptions ({} if none could be loaded - callers carry on without them) and
        0 for success, 1 for failure.
    """
    global sensor_extensions  # pylint: disable=global-statement

    if sensor_extensions is not None:
        log_error("init_extensions already called - internal error")
        return ({}, 1)

    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_trajectory_info,
        BaseNetCDF.nc_dim_trajectory_info,
        None,
        True,
        None,
    )  # trajectory is 'data', so it is removed when loading MDP info
    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_sg_data_info,
        BaseNetCDF.nc_dim_sg_data_point,
        BaseNetCDF.nc_sg_time_var,
        True,
        None,
    )  # lots of instruments
    # these are derived from raw data
    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_gps_info_info,
        BaseNetCDF.nc_dim_gps_info,
        "log_gps_time",
        False,
        None,
    )  # could be GPS model
    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_gc_event_info,
        BaseNetCDF.nc_dim_gc_event,
        "gc_st_secs",
        False,
        None,
    )
    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_gc_state_info,
        BaseNetCDF.nc_dim_gc_state,
        "gc_state_secs",
        False,
        None,
    )
    # Register all possible gc_msg dimensions
    for msg in LogFile.msg_gc_entries:
        BaseNetCDF.register_sensor_dim_info(
            f"{BaseNetCDF.nc_gc_msg_prefix}{msg}_info",
            f"{BaseNetCDF.nc_gc_msg_prefix}{msg}",
            f"{BaseNetCDF.nc_gc_msg_prefix}{msg}_secs",
            False,
            None,
        )

    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_tc_event_info,
        BaseNetCDF.nc_dim_tc_event,
        None,  # TODO: Change to tc_time
        False,
        None,
    )

    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_ctd_results_info,
        BaseNetCDF.nc_dim_ctd_data_point,
        BaseNetCDF.nc_ctd_time_var,
        False,
        None,
    )

    sensor_extensions = SensorExtensions(base_opts)
    (init_dict, init_ret_val) = sensor_extensions.init_sensor_extensions()

    # This runs after init_sensor_extension in-case any sensors added to the tables (logdev can do this)
    LogFile.register_table_dim_info()

    return (init_dict, init_ret_val)


def process_sensor_extensions(processing_func: str, *args: object) -> int:
    """Run a sensor extension function.

    Args:
        processing_func: The extension function's name.
        *args: Passed to the function (after base_opts and the extension's name).

    Returns:
        0 for success, 1 for failure.
    """
    #    global sensor_extensions  # pylint: disable=global-statement

    if sensor_extensions is None:
        log_error("init_extensions not called - internal error")
        return 1
    else:
        return sensor_extensions.process_sensor_extensions(processing_func, *args)


def process_logger_func(logger_prefix: str, processing_func: str, *args: object) -> int:
    """Runs a logger function.

    Args:
        logger_prefix: The logger's file prefix (e.g. "sc").
        processing_func: The logger function's name.
        *args: Passed to the function (after base_opts and the extension's name).

    Returns:
        -1 if the logger doesn't support the function, 0 for success, 1 for failure.
    """
    #    global sensor_extensions

    if sensor_extensions is None:
        log_error("init_extensions not called - internal error")
        return 1
    else:
        return sensor_extensions.process_logger_func(
            logger_prefix, processing_func, *args
        )


# These routines process configuration file based serdev and logdev sensors
# pylint: disable=unused-argument
def cnf_columns(cnf_dict: dict, conf_file_name: str) -> dict[str, tuple[float | None, float | None]] | None:
    """Reads a .cnf file's column= lines.

    A column is "name" or "name(scale,offset)": the glider stores value * scale + offset as an
    integer, and asc2eng divides the scale back out.

    Args:
        cnf_dict: The cnf file, from Utils2.read_cnf_file.
        conf_file_name: The cnf file's name, for messages.

    Returns:
        Column name -> (scale, offset), (None, None) for an unscaled column; empty if the file has
        no columns. None if a column line can't be read (logged).
    """
    columns: dict[str, tuple[float | None, float | None]] = {}
    for col in cnf_dict.get("column", []):
        if col.find("(") < 0:
            columns[col] = (None, None)
            continue
        m = re.match(r"(.*?)\((.*?)\,(.*?)\)", col)
        if not m:
            log_error(f"Didn't understand the format of line {col} in {conf_file_name}")
            return None
        try:
            columns[m.group(1)] = (float(m.group(2)), float(m.group(3)))
        except ValueError:
            log_error(f"Processing line {col} in {conf_file_name} - scale and offset must be floats")
            return None
    return columns


def conf_file_eng_decimal_pts(
    base_opts: BaseOptions | None,
    conf_file_name: str,
    eng_col_names: list[str] | None = None,
    eng_decimal_pts: dict[str, int] | None = None,
) -> int:
    """Gives the .eng file decimal places for a .cnf sensor's scaled columns.

    The glider keeps log10(scale) decimal places of a scaled column - PARuV(1000000,0) keeps 6 -
    but the .eng file writes 3 unless told otherwise. A column with a scale above 1000 gets
    ceil(log10(scale)) places; the rest keep the default. Opt in by adding eng_decimal_pts to
    the sensor's line in Sensors/.sensors.

    Args:
        base_opts: Unused (the handler signature).
        conf_file_name: The sensor's cnf file.
        eng_col_names: The data file's column names (prefix.column).
        eng_decimal_pts: Column name -> decimal places, added to here.

    Returns:
        -1 error in processing, 0 decimal places given, 1 none of this sensor's columns need more.
    """
    if eng_col_names is None:
        log_error("No eng_col_names list supplied for eng_decimal_pts conversion - version mismatch?")
        return -1
    if eng_decimal_pts is None:
        log_error("No eng_decimal_pts dict supplied for eng_decimal_pts conversion - version mismatch?")
        return -1

    cnf_dict, _ = Utils2.read_cnf_file(conf_file_name)
    if cnf_dict is None:
        return -1
    prefix = cnf_dict.get("prefix")
    if not prefix:
        log_error(f"Missing prefix in {conf_file_name}")
        return -1
    columns = cnf_columns(cnf_dict, conf_file_name)
    if columns is None:
        return -1

    ret_val = 1
    for col, (scale, _) in columns.items():
        col_name = f"{prefix}.{col}"
        if scale is not None and scale > 1000 and col_name in eng_col_names:
            eng_decimal_pts[col_name] = math.ceil(math.log10(scale))
            ret_val = 0
    return ret_val


def conf_file_asc2eng(
    base_opts: BaseOptions, conf_file_name: str, datafile: DataFile
) -> int:
    """Configuration file asc2eng processor.

    Args:
        base_opts: Options object (unused).
        conf_file_name: The sensor's .cnf file.
        datafile: The dive's data - the sensor's columns are scaled into its eng columns.

    Returns:
        -1 - error in processing
            0 - success (data found, processed, and added to datafile)
            1 - no data found to process
    """
    cnf_dict, _ = Utils2.read_cnf_file(conf_file_name)
    if cnf_dict is None:
        return -1

    try:
        prefix = cnf_dict["prefix"]
    except KeyError:
        prefix = (
            None  # BUG isn't this bad news since we'll use None as the prefix below
        )

    columns = cnf_columns(cnf_dict, conf_file_name)
    if columns is None:
        return -1

    # log_info("Column names = %s" % columns)
    ret_val = 1
    for col in list(columns.keys()):
        col_name = f"{prefix}.{col}"
        tmp_col = datafile.remove_col(col_name)
        if tmp_col is not None:
            if not datafile.eng_dict:
                log_error(f"No eng data to add {conf_file_name} columns to")
                return -1
            ret_val = 0
            datafile.eng_cols.append(col_name)
            if columns[col][0] is not None:
                tmp_col = tmp_col / columns[col][0]
            if columns[col][1] is not None:
                tmp_col = tmp_col + columns[col][1]
            datafile.eng_dict[col_name] = tmp_col

    return ret_val


def conf_file_init_logger(conf_file_name: str, init_dict: dict | None = None) -> int:
    """Configuration file logger (logdev) initialization.

    Reads conf file for variable names and populates the init dictionary for later netCDF processing

    Args:
        conf_file_name: The .cnf file.
        init_dict: Updated with the file's netCDF metadata.

    Returns:
        -1 - error in processing
            0 - success with additional in init_dict
    """
    log_debug(f"Starting processing on {conf_file_name}")

    ret_val = 0

    if init_dict is None:
        log_error("No init_dict supplied for init_loggers - version mismatch?")
        return -1
    try:
        init_dict[conf_file_name]
    except KeyError:
        init_dict[conf_file_name] = {}

    cnf_dict, cnf_nc_meta_dict = Utils2.read_cnf_file(conf_file_name)
    if cnf_dict is None or cnf_nc_meta_dict is None:
        return -1

    try:
        prefix = cnf_dict["prefix"]
    except KeyError:
        prefix = None

    if prefix:
        init_dict[conf_file_name]["logger_prefix"] = prefix
    else:
        log_error(f"Missing prefix in {conf_file_name}")
        ret_val = -1

    try:
        cmdprefix = cnf_dict["cmdprefix"]
    except KeyError:
        cmdprefix = None

    params = {}
    if cmdprefix:
        cmdprefix = cmdprefix[1:3]
        params["log_" + cmdprefix + "_RECORDABOVE"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Depth above above which data is recorded",
                "units": "meters",
            },
            dims=BaseNetCDF.nc_scalar,
        )
        params["log_" + cmdprefix + "_PROFILE"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Which part of the dive to record data for - 0 none, 1 dive, 2 climb, 3 both"
            },
            dims=BaseNetCDF.nc_scalar,
        )
        params["log_" + cmdprefix + "_XMITPROFILE"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Which profile to transmit back to the basestation - 0 none, 1 dive, 2 climb, 3 both"
            },
            dims=BaseNetCDF.nc_scalar,
        )
        params["log_" + cmdprefix + "_UPLOADMAX"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Maximum upload size"},
            dims=BaseNetCDF.nc_scalar,
        )
        params["log_" + cmdprefix + "_NDIVE"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Dive multiplier"},
            dims=BaseNetCDF.nc_scalar,
        )
        params["log_" + cmdprefix + "_STARTS"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Auto-incremented count of instrument starts"},
            dims=BaseNetCDF.nc_scalar,
        )

    files = []
    for v in ["x", "y", "z"]:
        try:
            file = cnf_dict["script-" + v]
        except Exception:
            file = None

        if file:
            files.append(file)
            log_debug(f"script {file}")

        try:
            param = cnf_dict["param-" + v]
        except Exception:
            param = None

        if param and cmdprefix:
            params["log_" + cmdprefix + "_" + param] = NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Logger parameter (param-" + v + ")"},
                dims=BaseNetCDF.nc_scalar,
            )

    for v in ["0", "1", "2"]:
        try:
            param = cnf_dict["log-" + v]
        except Exception:
            param = None

        if param and cmdprefix:
            params["log_" + cmdprefix + "_" + param] = NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Logger log result (log-" + v + ")"},
                dims=BaseNetCDF.nc_scalar,
            )

    for k in list(cnf_nc_meta_dict.keys()):
        if k.startswith("register_sensor_dim_info"):
            try:
                BaseNetCDF.register_sensor_dim_info(*cnf_nc_meta_dict[k])
            except Exception:
                log_error(
                    f"Failed to register dimension {k} {cnf_nc_meta_dict[k]}",
                    "exc",
                )
        else:
            params[k] = cnf_nc_meta_dict[k]

    if len(files) > 0:
        init_dict[conf_file_name]["known_files"] = files

    if len(params) > 0:
        init_dict[conf_file_name]["netcdf_metadata_adds"] = params

    return ret_val


def conf_file_init_sensor(conf_file_name: str, init_dict: dict | None = None) -> int:
    """Configuration file sensor initialization.

    Reads conf file for variable names and populates the init dictionary for later netCDF processing

    Args:
        conf_file_name: The .cnf file.
        init_dict: Updated with the file's netCDF metadata.

    Returns:
        -1 - error in processing
            0 - success with additional in init_dict
    """
    if init_dict is None:
        log_error("No init_dict supplied for init_sensors - version mismatch?")
        return -1
    try:
        init_dict[conf_file_name]
    except KeyError:
        init_dict[conf_file_name] = {}

    cnf_dict, cnf_nc_meta_dict = Utils2.read_cnf_file(conf_file_name)
    if cnf_dict is None or cnf_nc_meta_dict is None:
        return -1

    # log_info("cnf_nc_meta_dict % s" % cnf_nc_meta_dict)
    # log_info(cnf_dict)
    log_debug(f"Starting processing on {conf_file_name}")
    try:
        prefix = cnf_dict["prefix"]
    except KeyError:
        prefix = None

    try:
        name = cnf_dict["name"]
    except KeyError:
        name = prefix

    ret_val = 0  # assume the best
    columns = cnf_columns(cnf_dict, conf_file_name)
    if columns is None:
        return -1

    # log_info("Column names = %s" % columns)

    # NOTE: cnf files in the Sensors directory are for trunk eng_ files ONLY
    # scicon files embed the 'cnf' information in their headers and Sensors/scicon_ext.py
    # parses that info and prepares any missing nc meta declarations there.  That includes
    # their time variable and sensor info/data_point declarations.
    if prefix:
        init_dict[conf_file_name]["logger_prefix"] = prefix
        instrument_name = Utils.ensure_basename(
            (name or prefix).lower()
        )  # ensure it looks like a variable name
        # log_info("instrument_name:%s" % instrument_name)
        nc_metadata = {}
        init_dict[conf_file_name]["netcdf_metadata_adds"] = nc_metadata

        # create an nc_data_info and register against nc_sg_time_var and an instrument
        nc_sensor_dim_info = instrument_name + "_info"
        nc_sensor_dim_name = instrument_name + "_data_point"
        if instrument_name not in BaseNetCDF.nc_var_metadata:
            # define the instrument variable
            BaseNetCDF.form_nc_metadata(
                instrument_name,
                False,
                "c",
                {"long_name": instrument_name, "make_model": instrument_name},
                BaseNetCDF.nc_scalar,
            )
        # TODO allow a data_kind tag in the cnf file to permit declaring the type of data the sensor
        # collects, e.g., biological, chemical, physical, acoustical, magnetometer, etc.
        # Pass this value rather than True below
        BaseNetCDF.register_sensor_dim_info(
            nc_sensor_dim_info,
            nc_sensor_dim_name,
            BaseNetCDF.nc_sg_time_var,
            True,
            instrument_name,
        )

        for col in list(columns.keys()):
            nc_var_name = "%s%s_%s" % (
                BaseNetCDF.nc_sg_eng_prefix,
                prefix,
                col,
            )  # NOTE: eng_ only!!
            # Unused: raw_nc_var_name = "%s_%s" % (prefix, col)
            if nc_var_name in BaseNetCDF.nc_var_metadata:
                continue  # already defined by hand
            elif nc_var_name in cnf_nc_meta_dict:
                # Included in comment in the .cnf file
                md = cnf_nc_meta_dict[nc_var_name]
                BaseNetCDF.form_nc_metadata(
                    nc_var_name, md.include_in_mission_profile, md.nc_data_type, md.attributes, md.dims
                )
            else:
                descr = instrument_name + " " + col
                # TODO Add 'As reported by instrument'?
                if columns[col][0] is not None:
                    descr = descr + " scaled by " + str(columns[col][0])
                if columns[col][1] is not None:
                    descr = descr + " offset by " + str(columns[col][1])
                # Include this raw data since we don't have an extension to process it into results yet
                BaseNetCDF.form_nc_metadata(
                    nc_var_name,
                    False,
                    "d",
                    {"description": descr},
                    (nc_sensor_dim_info,),
                )
    else:
        log_error(f"Missing prefix in {conf_file_name}")
        ret_val = -1

    return ret_val


# pytlint: disable=unused-argument
def conf_file_process_data_files(
    base_opts: BaseOptions,
    module_name: str,
    calib_consts: dict,
    fc: FileCode,
    processed_eng_files: list,
    processed_other_files: list,
) -> int:
    """Processes other files associated with a conf_file.

    Args:
        base_opts: Options object (unused).
        module_name: The extension's name (unused).
        calib_consts: The mission's calibration constants (unused - Base.py passes them to every logger's
            process_data_files; this handler was missed when that was added, so it raised a TypeError).
        fc: The file to process.
        processed_eng_files: Eng files made (unused).
        processed_other_files: The .dat file made is appended here.

    Returns:
        0 - success
        1 - failure
    """
    if fc.is_down_data() or fc.is_up_data() or fc.is_data():
        shutil.move(fc.full_filename(), fc.mk_base_datfile_name())
        processed_other_files.append(fc.mk_base_datfile_name())
        return 0
    else:
        # These should be non-existant
        log_error(f"Don't know how to deal with MIB file ({fc.full_filename()})")
        return 1


def conf_file_add_netcdf_meta(
    conf_file_name: str, init_dict: dict | None = None
) -> int:
    """Configuration file sensor initialization.

    Reads conf file for variable names and populates the init dictionary for later netCDF processing

    This function is mainly for the scicion to add needed meta data for instruments that don't otherwise have
    sensor extensions to define metadata

    Args:
        conf_file_name: The .cnf file.
        init_dict: Updated with the file's netCDF metadata.

    Returns:
        -1 - error in processing
            0 - success with additional in init_dict
    """
    # log_info("In conf_file_add_netcdf_meta")
    if init_dict is None:
        log_error("No init_dict supplied for init_sensors - version mismatch?")
        return -1
    try:
        init_dict[conf_file_name]
    except KeyError:
        init_dict[conf_file_name] = {}

    _, cnf_nc_meta_dict = Utils2.read_cnf_file(conf_file_name)
    if cnf_nc_meta_dict is None:
        return -1

    # log_info("cnf_nc_meta_dict % s" % cnf_nc_meta_dict)
    log_debug(f"Starting processing on {conf_file_name}")

    nc_adds = {}

    for k in list(cnf_nc_meta_dict.keys()):
        if k.startswith("register_sensor_dim_info"):
            try:
                BaseNetCDF.register_sensor_dim_info(*cnf_nc_meta_dict[k])
            except Exception:
                log_error(
                    f"Failed to register dimension {k} {cnf_nc_meta_dict[k]}",
                    "exc",
                )
        else:
            nc_adds[k] = cnf_nc_meta_dict[k]

    init_dict[conf_file_name]["netcdf_metadata_adds"] = nc_adds

    return 0
