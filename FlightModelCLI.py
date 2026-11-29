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

"""Command line driver for the flight model (FlightModel.py)."""

import cProfile
import os
import pathlib
import pdb
import pstats
import sys
import time
import traceback

import numpy as np

import BaseOpts
import FlightModel
import Utils
from BaseLog import (
    BaseLogger,
    log_critical,
)

DEBUG_PDB = False


def DEBUG_PDB_F() -> None:
    """Enter the debugger on exceptions."""
    if DEBUG_PDB:
        _, __, traceb = sys.exc_info()
        traceback.print_exc()
        pdb.post_mortem(traceb)


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Command line driver for updating flight model data.

    With a dive spec, generates those dives' DAC plots; with --replot,
    regenerates the plots from the flight database; otherwise runs the
    flight model over the mission.

    Note:
        sg_calib_constants must be in the same directory as the file(s) being processed

    Args:
        cmdline_args: The command line arguments.

    Returns:
        0 for success, 1 for failure.
    """
    # global mission_directory
    base_opts = BaseOpts.BaseOptions(
        "Command line driver for updateing flight model data",
        cmdline_args=cmdline_args,
    )

    BaseLogger(base_opts, include_time=True)  # initializes BaseLog

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    FlightModel.mission_directory = base_opts.mission_dir

    _, expanded_dive_nums = Utils.expand_dive_spec(base_opts)
    if expanded_dive_nums:
        return FlightModel.generate_dac_plots(base_opts, expanded_dive_nums)

    if base_opts.replot:
        return FlightModel.replot_from_flight_database(base_opts)

    return FlightModel.process_directory(base_opts)


if __name__ == "__main__":
    retval = 1

    # Force to be in UTC
    os.environ["TZ"] = "UTC"
    time.tzset()

    np.seterr(divide="raise", invalid="raise")

    try:
        if "--profile" in sys.argv:
            sys.argv.remove("--profile")
            profile_file_name = (
                pathlib.Path(sys.argv[0]).stem
                + "_"
                + Utils.ensure_basename(
                    time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
                )
                + ".cprof"
            )
            # Generate line timings
            retval = cProfile.run("main()", filename=profile_file_name)
            stats = pstats.Stats(profile_file_name)
            stats.sort_stats("time", "calls")
            stats.print_stats()
        else:
            retval = main()
    except SystemExit:
        pass
    except Exception:
        DEBUG_PDB_F()
        log_critical("Unhandled exception in main -- exiting")

    sys.exit(retval)
