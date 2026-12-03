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


import logging
import os
import pathlib
import shutil
import time
import types
import typing
from collections.abc import Callable, Sequence

import netCDF4
import numpy as np
import pytest

import Base
import BaseLog
import BaseNetCDF
import BaseParquet
import FlightModel
import Sensors

if typing.TYPE_CHECKING:
    import BaseOpts

# Each test runs in its own mission_dir - tests pass tmp_path / "mission_dir" -
# never inside testdata/XXXX: several test files share fixtures, and parallel
# runs (pytest-xdist) would otherwise wipe each other's output. The contents of
# testdata/XXXX (no sub-directories) are copied into mission_dir, after
# removing anything left from a previous run.


def run_mission(
    data_dir: pathlib.Path,
    mission_dir: pathlib.Path,
    main_func: Callable[[list[str]], int],
    cmd_line: list[str],
    caplog: pytest.LogCaptureFixture,
    allowed_msgs: Sequence[str],
    pre_test_hook: Callable[[pathlib.Path], None] | None = None,
    required_msgs: Sequence[str] | None = None,
    capsys: pytest.CaptureFixture[str] | None = None,
) -> None:
    """Copies a mission to a test directory, executes it and checks warning and error output against a known list

    Args:
    data_dir: original data
    main_func: The main() toplevel entry point called from __main__ - takes a commnand line argument
    cmd_line: argument to main_func
    caplog: logging capture from pytest fixture
    allow_msgs: list of allowed messages that can appear in the caplog
    pre_test_hook: optional function to call before test is run - mission_dir is the argument
    required_msgs: optional list of messages that must appear
    capsys: optional stdout/stderr capture - if present, will be serached for required_mesages
    """
    os.environ["TZ"] = "UTC"
    time.tzset()

    # Clean up previous run - if any
    if mission_dir.exists():
        shutil.rmtree(mission_dir)
    # Populate the new mission_dir
    mission_dir.mkdir()
    for p in data_dir.iterdir():
        if p.is_dir():
            if p.name == "mission_dir":
                continue
            else:
                tgt_dir = mission_dir / p.name
                if not tgt_dir.exists():
                    tgt_dir.mkdir()
                for q in p.iterdir():
                    if q.is_dir():
                        continue
                    shutil.copy(q, tgt_dir / q.name)
        else:
            shutil.copy(p, mission_dir)
    if pre_test_hook:
        pre_test_hook(mission_dir)
    # main_func stands in for what would be a fresh process in production -
    # reset module-level singleton state (e.g. Sensors.sensor_extensions)
    # immediately before each call, since a single test may call run_mission
    # more than once (or call a main()-shaped function directly in addition
    # to this) to simulate more than one pipeline stage. That includes
    # logging: without BaseLogger.reset(), the first main() of the session
    # fixes the log level/handlers for every later one.
    Sensors.set_globals()
    BaseNetCDF.set_globals()
    FlightModel.set_globals()
    Base.set_globals()
    BaseLog.BaseLogger.reset()
    result = main_func(cmd_line)
    assert result == 0
    bad_errors = ""
    req_msgs: dict[str, bool] = {}
    if required_msgs is not None:
        for msg in required_msgs:
            req_msgs[msg] = False

        if capsys is not None:
            for output_line in capsys.readouterr():
                for msg in req_msgs:
                    if msg in output_line:
                        req_msgs[msg] = True

    for record in caplog.records:
        # Required messages are exempt as bad_errors
        matched_one = False
        for msg in req_msgs:
            if msg in record.msg:
                req_msgs[msg] = True
                matched_one = True
        if matched_one:
            continue
        # Check for known WARNING, ERROR or CRITICAL msgs
        for msg in allowed_msgs:
            if msg in record.msg:
                break
        else:
            if record.levelname in ["CRITICAL", "ERROR", "WARNING"]:
                bad_errors += f"{record.levelname}:{record.getMessage()}\n"

    for msg, value in req_msgs.items():
        if not value:
            pytest.fail(f"Failed to find required message {msg} in output")  # ty: ignore[invalid-argument-type]
    if bad_errors:
        pytest.fail(bad_errors)  # ty: ignore[invalid-argument-type]


def check_decimal_times(nc_file: pathlib.Path, time_var: str) -> None:
    """hour and dd are the decimal hour of the day and (zero based) day of the year of time_var, as doubles."""
    with netCDF4.Dataset(nc_file) as ds:
        ds.set_auto_mask(False)
        times, hour, dd = (ds.variables[name][:] for name in (time_var, "hour", "dd"))
    assert hour.dtype == dd.dtype == np.float64
    day_secs = np.floor(times) % 86400  # gmtime drops the fraction of a second
    np.testing.assert_allclose(hour, day_secs / 3600)
    assert (hour % 1 != 0).any()
    np.testing.assert_allclose(dd, [time.gmtime(t).tm_yday - 1 for t in times] + day_secs / 86400)


def rename_dimension(nc_file: pathlib.Path, old: str, new: str) -> None:
    """Rewrites a netCDF file with the variables on one dimension moved to another of the same size."""
    with netCDF4.Dataset(nc_file) as src, netCDF4.Dataset(nc_file.with_suffix(".tmp"), "w") as dst:
        src.set_auto_maskandscale(False)
        dst.set_auto_maskandscale(False)
        dst.setncatts(src.__dict__)
        for name, dim in src.dimensions.items():
            if name != old:
                dst.createDimension(name, len(dim))
        for name, var in src.variables.items():
            dims = tuple(new if d == old else d for d in var.dimensions)
            out = dst.createVariable(name, var.dtype, dims, fill_value=getattr(var, "_FillValue", False))
            out.setncatts({k: v for k, v in var.__dict__.items() if k != "_FillValue"})
            out[...] = var[...]
    nc_file.with_suffix(".tmp").replace(nc_file)


def migrated_mission(mission_dir: pathlib.Path, moved: tuple[int, ...]) -> dict[str, np.ndarray]:
    """Four sg283 dives, with the CTD results of some on another dimension; the dives' temperature and conductivity."""
    mission_dir.mkdir()
    expected: dict[str, list] = {"temperature": [], "conductivity": []}
    for num in range(358, 362):
        name = f"p2830{num}.nc"
        dive = mission_dir / name
        dive.write_bytes((pathlib.Path("testdata/sg283_WHIRLS_CRUISE_partial_wkb") / name).read_bytes())
        if num in moved:
            rename_dimension(dive, "ctd_data_point", "legato_data_point")
        with netCDF4.Dataset(dive) as ds:
            ds.set_auto_mask(False)
            for var, values in expected.items():
                values.append(ds.variables[var][...])
    return {var: np.concatenate(values) for var, values in expected.items()}


def write_parquet(mission_dir: pathlib.Path) -> None:
    """Writes the parquet files for a mission directory's dive netCDF files, as Base.py does."""
    opts = typing.cast(
        "BaseOpts.BaseOptions", types.SimpleNamespace(dump_whole_mission_config=False, whole_mission_config=None)
    )
    ret_val, out_files = BaseParquet.write_parquet_files(sorted(mission_dir.glob("p???????.nc")), opts)
    assert ret_val == 0 and out_files


def is_logging_configured() -> bool:
    """
    Checks if the root logger has any explicit handlers configured.
    """
    # Get the root logger
    root_logger = logging.getLogger()

    # Check if any handlers are attached
    return len(root_logger.handlers) > 0 or root_logger.hasHandlers()
