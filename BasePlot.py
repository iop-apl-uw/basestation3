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

"""Routines for driving the individual plotting routines."""

import collections
import cProfile
import os
import pathlib
import pdb
import pstats
import sqlite3
import sys
import time
import traceback

import numpy as np
import plotly
import plotly.graph_objects

import BaseOpts
import BaseOptsType
import CommLog
import MakeDiveProfiles
import Plotting
import PlotUtils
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
from CalibConst import getSGCalibrationConstants

# Plotly6/kaleido1.0
# This forces the kaleido engine to spin up a chrome instance and cache it (default
# causes chrome to be started and destroyed between uses)
# n=1 = single instance (default) (some suggest os.cpu_count() as a better argument,
# but we don't use async calls, so this isn't a help
#
# Other kwag options are the defaults, but here for clarity
# kaleido.start_sync_server(n=1, headless=True, enable_sandbox=False, enable_gpu=False)

# One strategy is to spin up the Chrome instance here (on import):
# kaleido.start_sync_server()

# Unfortuately, this has a very bizzare impact of interfering with the launch of Reprocess.py out
# FlightModel (specifically, the parent process is waiting for the return Reprocess, which never happens)

DEBUG_PDB = False


def DEBUG_PDB_F() -> None:
    """Enter the debugger on exceptions."""
    if DEBUG_PDB:
        _, __, traceb = sys.exc_info()
        traceback.print_exc()
        pdb.post_mortem(traceb)


def get_dive_plots(base_opts: BaseOpts.BaseOptions) -> dict:
    """Loads up the dictionary of selected dive plots.

    Args:
        base_opts: Options object (its dive_plots names the plots).

    Returns:
        The plot functions, keyed by plot name.
    """
    return {x: Plotting.dive_plot_funcs[x] for x in base_opts.dive_plots}


def get_mission_plots(base_opts: BaseOpts.BaseOptions) -> dict:
    """Loads up the dictionary of selected mission plots.

    Args:
        base_opts: Options object (its mission_plots names the plots).

    Returns:
        The plot functions, keyed by plot name.
    """
    return {x: Plotting.mission_plot_funcs[x] for x in base_opts.mission_plots}


def _commit_plot_writes(con: sqlite3.Connection | None, where: str) -> None:
    """Commits any mission-db writes a plot function made through con.

    Some plot functions store derived values in the mission db (e.g.
    DivePitchRoll/DiveVertVelocityNew via BaseDB.addValToDB). Python's
    sqlite3 opens a transaction implicitly on the first write and keeps the
    db write-locked until commit, so committing only once at the end of
    plot_dives()/plot_mission() held the lock for the whole plotting stage
    (minutes). With every connection's busy_timeout at 200 ms, any other
    writer in that window failed - notably GliderEarlyGPS logging the next
    call's session when a glider redialed after a dropped call.

    Args:
        con: The mission db connection the plot functions were given, or
            None if the db couldn't be opened (nothing to commit).
        where: Label for the error message.

    A failed commit is rolled back and logged.
    """
    if con is None:
        return
    try:
        con.commit()
    except Exception as e:
        con.rollback()
        log_error(f"Failed commit, {where} {e}", "exc", alert="DB_LOCKED")


def plot_dives(
    base_opts: BaseOpts.BaseOptions,
    dive_plot_dict: dict,
    dive_nc_file_names: list,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Create per-dive related plots.

    Args:
        base_opts: Options object.
        dive_plot_dict: Plot names and the plot functions to apply.
        dive_nc_file_names: The dive netCDF files.
        generate_plots: False to compute (and store in the db) without writing plot files.
        dbcon: An open mission db connection to use (the caller owns its transaction), or None
            to open (and commit and close) one here.

    Returns:
        (the figures created, the files written).
    """
    figs: list[plotly.graph_objects.Figure] = []
    output_files: list[pathlib.Path] = []
    if dbcon is None:
        con = Utils.open_mission_database(base_opts)
        log_info("plot_dives db opened")
    else:
        con = dbcon

    dive_plot_times: dict[str, float] = collections.defaultdict(float)

    for dive_nc_file_name in dive_nc_file_names:
        log_info(f"Plotting {dive_nc_file_name}")
        dive_ncf = Utils.open_netcdf_file(dive_nc_file_name)

        for plot_name, plot_func in dive_plot_dict.items():
            try:
                t0 = time.time()
                if (
                    hasattr(base_opts, "stop_processing_event")
                    and base_opts.stop_processing_event.is_set()
                ):
                    log_warning("Caught SIGUSR1 - bailing out")
                    return (figs, output_files)
            except AttributeError:
                pass
            log_debug(f"Trying Dive Plot :{plot_name}")
            try:
                fig_list, file_list = plot_func(
                    base_opts,
                    dive_ncf,
                    generate_plots=generate_plots,
                    dbcon=con,
                )
            except KeyboardInterrupt:
                return (figs, output_files)
            except Exception:
                DEBUG_PDB_F()
                log_error(f"{plot_name} failed {dive_nc_file_name}", "exc")
            else:
                for figure in Utils.flatten(fig_list):
                    figs.append(figure)
                for file_name in Utils.flatten(file_list):
                    output_files.append(file_name)
            finally:
                dive_plot_times[plot_name] += time.time() - t0
                if dbcon is None:
                    # Don't hold the db write lock across plot functions -
                    # a caller passing dbcon owns its own transaction
                    _commit_plot_writes(con, f"plot_dives {plot_name}")

    if len(dive_nc_file_names):
        for plot_name, elapsed_time in dive_plot_times.items():
            log_info(
                f"Dive {plot_name} took {elapsed_time:.2f} secs, Avg {elapsed_time / len(dive_nc_file_names):.2f}"
            )

    if dbcon is None:
        _commit_plot_writes(con, "plot_dives")
        if con is not None:
            con.close()
        log_info("plot_dives db closed")

    return (figs, output_files)


def plot_mission(
    base_opts: BaseOpts.BaseOptions,
    mission_plot_dict: dict,
    mission_str: str,
    dive: int | None = None,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Create whole-mission plots.

    Args:
        base_opts: Options object.
        mission_plot_dict: Plot names and the plot functions to apply.
        mission_str: The mission title for the plots.
        dive: Plot through this dive, or None for the whole mission so far.
        generate_plots: False to compute (and store in the db) without writing plot files.
        dbcon: An open mission db connection to use (the caller owns its transaction), or None
            to open (and commit and close) one here.

    Returns:
        (the figures created, the files written).
    """
    if dbcon is None:
        con = Utils.open_mission_database(base_opts)
        log_info("plot_mission db opened")
    else:
        con = dbcon

    figs: list[plotly.graph_objects.Figure] = []
    output_files: list[pathlib.Path] = []
    mission_plot_times: dict[str, float] = {}

    for plot_name, plot_func in mission_plot_dict.items():
        try:
            if (
                hasattr(base_opts, "stop_processing_event")
                and base_opts.stop_processing_event.is_set()
            ):
                log_warning("Caught SIGUSR1 - bailing out")
                return (figs, output_files)
        except AttributeError:
            pass
        log_debug(f"Trying Mission Plot: {plot_name}")
        try:
            t0 = time.time()
            fig_list, file_list = plot_func(
                base_opts,
                mission_str,
                dive=dive,
                generate_plots=generate_plots,
                dbcon=con,
            )
        except KeyboardInterrupt:
            return (figs, output_files)
        except Exception:
            log_error(f"{plot_name}", "exc")
            DEBUG_PDB_F()
        else:
            for figure in fig_list:
                figs.append(figure)
            for file_name in file_list:
                output_files.append(file_name)
        finally:
            mission_plot_times[plot_name] = time.time() - t0
            if dbcon is None:
                # Don't hold the db write lock across plot functions -
                # a caller passing dbcon owns its own transaction
                _commit_plot_writes(con, f"plot_mission {plot_name}")
    for plot_name, elapsed_time in mission_plot_times.items():
        log_info(f"Mission {plot_name} took {elapsed_time:.2f} secs")
    if dbcon is None:
        _commit_plot_writes(con, "plot_mission")
        if con is not None:
            con.close()
        log_info("plot_mission db closed")

    return (figs, output_files)


def get_mission_str(base_opts: BaseOpts.BaseOptions, calib_consts: dict) -> str:
    """Constructs a mission title string.

    Args:
        base_opts: Options object (gives the glider id).
        calib_consts: The sg_calib_constants values (give the mission title).

    Returns:
        "SGnnn <mission title>", the title made filename-safe.
    """
    mission_title = Utils.mission_title_basename(calib_consts)
    return f"SG{'%03d' % base_opts.instrument_id} {mission_title}"


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Basestation CLI entry point for per-dive or whole mission plotting.

    Args:
        cmdline_args: The command line arguments.

    Returns:
        0 for success (although there may have been individual errors in
        file processing), 1 for critical problems.

    Raises:
        RuntimeError: If the installed plotly is older than required.
    """
    base_opts = BaseOpts.BaseOptions(
        "Basestation CLI for creating Seaglider plots",
        additional_arguments={
            "netcdf_files": BaseOptsType.options_t(
                None,
                {
                    "BasePlot",
                },
                ("netcdf_files",),
                str,
                {
                    "help": "List of per-dive netcdf files to process (all in mission_dir)",
                    "nargs": "*",
                    "option_group": "plotting",
                },
            ),
        },
        cmdline_args=cmdline_args,
    )
    BaseLogger(base_opts, include_time=True)

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    log_info(
        "Started processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )

    # Sensor extensions
    (init_dict, init_ret_val) = Sensors.init_extensions(base_opts)
    if init_ret_val > 0:
        log_warning("Sensor initialization failed")

    if base_opts.nice:
        try:
            os.nice(base_opts.nice)
        except Exception:
            log_error("Setting nice to %d failed" % base_opts.nice)

    required_plotly_version = "4.9.0"
    if Utils.normalize_version(plotly.__version__) < Utils.normalize_version(
        required_plotly_version
    ):
        msg = "plotly %s or greater required (loaded %s)" % (
            required_plotly_version,
            plotly.__version__,
        )
        log_critical(msg)
        raise RuntimeError(msg)

    Utils.check_versions(base_opts)

    if PlotUtils.setup_plot_directory(base_opts):
        return 1

    if base_opts.plotting_use_parquet and Utils.setup_parquet_directory(base_opts):
        log_error("Unable to setup/find parquet directory")
        return 1

    if not base_opts.instrument_id:
        (comm_log, _, _, _, _) = CommLog.process_comm_log(
            base_opts.mission_dir / "comm.log",
            base_opts,
        )
        if comm_log:
            base_opts.instrument_id = comm_log.get_instrument_id()

    if not base_opts.instrument_id:
        # _, tail = os.path.split(base_opts.mission_dir[:-1])
        if (
            len(base_opts.mission_dir.name) < 5
            or base_opts.mission_dir.name[:2] != "sg"
        ):
            log_error("Can't figure out the instrument id - bailing out")
            return 1
        try:
            base_opts.instrument_id = int(base_opts.mission_dir.name[2:])
        except Exception:
            log_error("Can't figure out the instrument id - bailing out")
            return 1

    old_err = np.geterr()
    np.seterr(invalid="warn")

    for plot_type in base_opts.plot_types:
        if plot_type == "dives":
            if not base_opts.netcdf_files:
                dive_nc_file_names = MakeDiveProfiles.collect_nc_perdive_files(
                    base_opts
                )
            else:
                dive_nc_file_names = []
                for ncf_file_name in base_opts.netcdf_files:
                    dive_nc_file_names.append(base_opts.mission_dir / ncf_file_name)
            plot_dict = get_dive_plots(base_opts)
            plot_dives(base_opts, plot_dict, dive_nc_file_names)
        elif plot_type == "mission":
            sg_calib_file_name = base_opts.mission_dir / "sg_calib_constants.m"

            calib_consts = getSGCalibrationConstants(sg_calib_file_name)
            mission_str = get_mission_str(base_opts, calib_consts)
            plot_dict = get_mission_plots(base_opts)
            plot_mission(base_opts, plot_dict, mission_str)
        else:
            log_error(f"Internal error - unknown plot_type {plot_type}")

    np.seterr(**old_err)
    log_info(
        "Finished processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )
    return 0


if __name__ == "__main__":
    retval = 1

    # Force to be in UTC
    os.environ["TZ"] = "UTC"
    time.tzset()

    try:
        if "--profile" in sys.argv:
            sys.argv.remove("--profile")
            profile_file_name = (
                pathlib.Path(sys.argv[0]).stem
                + "_"
                + time.strftime(
                    "%H:%M:%S %d %b %Y %Z", time.gmtime(time.time())
                ).replace(" ", "_")
                + ".prof"
            )
            # Generate line timings
            retval = cProfile.run("main()", profile_file_name)
            stats = pstats.Stats(profile_file_name)
            stats.strip_dirs()
            stats.sort_stats("time", "calls")
            stats.sort_stats("cumulative")
            stats.print_stats()
        else:
            retval = main()
    except SystemExit:
        pass
    except Exception:
        DEBUG_PDB_F()
        log_critical("Unhandled exception in main -- exiting", "exc")

    sys.exit(retval)
