# -*- python-fmt -*-

## Copyright (c) 2024  University of Washington.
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

import pathlib

import numpy as np
import pytest
import testutils
import xarray as xr

import MakeMissionProfile


def test_mission_config(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    data_dir = pathlib.Path("testdata/sg249_NANOOS_Apr24")
    mission_dir = tmp_path / "mission_dir"
    allowed_msgs = [""]
    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
        "--whole_mission_config",
        str(mission_dir.joinpath("sg249_mission.yml")),
    ]

    testutils.run_mission(
        data_dir,
        mission_dir,
        MakeMissionProfile.main,
        cmd_line,
        caplog,
        allowed_msgs,
    )

    # Check for variables
    dsi = xr.load_dataset(mission_dir.joinpath("sg249_NANOOS_Apr-2024_1.0m_up_and_down_profile.nc"))

    var_dict = {
        "wlbb2fl_sig470nm": np.dtype("float64"),
        "depth_avg_curr_east_gsm": np.dtype("float64"),
        "depth_avg_curr_north_gsm": np.dtype("float32"),
        "east_displacement_gsm": np.dtype("float64"),
        "north_displacement_gsm": np.dtype("float32"),
    }

    for v, t in var_dict.items():
        assert v in dsi.variables
        assert dsi.variables[v].dtype == t

    assert "wlbb2fl_sig695nm" not in dsi.variables
    testutils.check_decimal_times(mission_dir / "sg249_NANOOS_Apr-2024_1.0m_up_and_down_profile.nc", "time")


def test_gzip_netcdf_writes_nc_gz(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """--gzip_netcdf writes <name>.nc.gz beside the .nc (with_suffix made it <name>.gz)."""
    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        pathlib.Path("testdata/sg249_NANOOS_Apr24"),
        mission_dir,
        MakeMissionProfile.main,
        ["--mission_dir", str(mission_dir), "--gzip_netcdf"],
        caplog,
        [""],
    )
    nc = mission_dir / "sg249_NANOOS_Apr-2024_1.0m_up_and_down_profile.nc"
    assert nc.exists()
    assert nc.with_name(nc.name + ".gz").exists()
    assert not nc.with_suffix(".gz").exists()
