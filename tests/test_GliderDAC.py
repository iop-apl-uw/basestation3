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

"""Regression tests for GliderDAC.py's QC_INTERPOLATED marking of depth,
lat and lon in the exported GliderDAC netCDF.
"""

import pathlib

import numpy as np
import pytest
import testutils
import xarray as xr

import Base
import GliderDAC
import QC

DATA_DIR_NAME = "sg160_sbe43_scicon"
DIVE_BASE = "p1600001"

# Reused from tests/test_DiveSBE43.py's sg160_sbe43_scicon case - the
# warnings/errors this fixture is known to emit when built through the real
# pipeline (plots are disabled here via --plot_types none, since this test
# only needs the per-dive netCDF, so plot-related noise doesn't apply).
ALLOWED_MSGS = [
    "value ignored. v3 Flight Model does not use this value",
    "Found Disconnect with no previous Connected",
    "timeout(s) seen in",
    "Ignoring temperature frequency limits",
    "Ignoring conductivity frequency limits",
    "Substantial unmodeled flight time",
    "Large mis-match between predicted and observed w",
    "Missing metadata for sg_cal_",
    "Unclassified qc_str changed temperature implies changed SBE43 oxygen",
]

BASE_CONFIG = pathlib.Path("docs/gliderdac/seaglider.yml")
PROJECT_CONFIG = pathlib.Path("docs/gliderdac/project.yml")
DEPLOYMENT_CONFIG = pathlib.Path("testdata") / DATA_DIR_NAME / "gliderdac_deployment.yml"
DEPLOYMENT_CONFIG_UNDEFINED_VAR = (
    pathlib.Path("testdata") / DATA_DIR_NAME / "gliderdac_deployment_undefined_var.yml"
)


def _build_mission(caplog: pytest.LogCaptureFixture, tmp_path: pathlib.Path) -> pathlib.Path:
    """Runs the real raw-to-netCDF pipeline for the sg160_sbe43_scicon
    fixture and returns the resulting mission_dir.

    Args:
        caplog: pytest log-capture fixture.

    Returns:
        The mission_dir the per-dive netCDF was built into.
    """
    data_dir = pathlib.Path("testdata").joinpath(DATA_DIR_NAME)
    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        data_dir,
        mission_dir,
        Base.main,
        [
            "--verbose",
            "--mission_dir",
            str(mission_dir),
            "--plot_types",
            "none",
            "--no-notify_vis",
        ],
        caplog,
        ALLOWED_MSGS,
    )
    return mission_dir


def _run_gliderdac_files(
    mission_dir: pathlib.Path,
    gliderdac_dir: pathlib.Path,
    bin_width: float,
    extra_args: list[str] | None = None,
) -> list[pathlib.Path]:
    """Runs GliderDAC.main directly against an already-built mission_dir and
    returns the output netCDF files it wrote, sorted by name.

    Args:
        mission_dir: mission_dir already populated with a per-dive netCDF
            (see _build_mission).
        gliderdac_dir: directory to write the GliderDAC output netCDF into.
        bin_width: value for --gliderdac_bin_width.
        extra_args: further command line arguments.

    Returns:
        The output files, sorted by name.
    """
    result = GliderDAC.main(
        cmdline_args=[
            "--mission_dir",
            str(mission_dir),
            "--gliderdac_base_config",
            str(BASE_CONFIG),
            "--gliderdac_project_config",
            str(PROJECT_CONFIG),
            "--gliderdac_deployment_config",
            str(DEPLOYMENT_CONFIG),
            "--gliderdac_directory",
            str(gliderdac_dir),
            "--gliderdac_bin_width",
            str(bin_width),
            *(extra_args or []),
        ]
    )
    assert result == 0
    return sorted(gliderdac_dir.glob("*.nc"))


def _run_gliderdac(mission_dir: pathlib.Path, gliderdac_dir: pathlib.Path, bin_width: float) -> xr.Dataset:
    """Runs GliderDAC.main directly against an already-built mission_dir and
    returns the resulting output dataset.

    Args:
        mission_dir: mission_dir already populated with a per-dive netCDF
            (see _build_mission).
        gliderdac_dir: directory to write the GliderDAC output netCDF into -
            distinct per call since the output filename is derived from the
            dive's own start time, not wall-clock time, and would otherwise
            collide between the interpolated and binned runs.
        bin_width: value for --gliderdac_bin_width (0.0 = timeseries/
            interpolated path, >0 = binned path).

    Returns:
        The opened GliderDAC output dataset for the single dive.
    """
    out_files = _run_gliderdac_files(mission_dir, gliderdac_dir, bin_width)
    assert len(out_files) == 1
    return xr.open_dataset(out_files[0])


def test_gliderdac_qc_interpolated(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Checks that the timeseries (interpolated) GliderDAC output marks
    depth/lat/lon points that were interpolated onto sbe43's own sample
    time as QC_INTERPOLATED, while CTD-timebase points stay QC_NO_CHANGE.
    """
    mission_dir = _build_mission(caplog, tmp_path)

    ds = _run_gliderdac(mission_dir, mission_dir / "gliderdac_interp", bin_width=0.0)
    try:
        for qc_var in ("depth_qc", "lat_qc", "lon_qc"):
            qc_v = ds[qc_var].values.astype(np.int8)
            assert np.any(qc_v == QC.QC_INTERPOLATED), (
                f"{qc_var} never marked QC_INTERPOLATED"
            )
            assert np.any(qc_v == QC.QC_NO_CHANGE), (
                f"{qc_var} never has a CTD-timebase (QC_NO_CHANGE) point"
            )

        interpolated_i = np.nonzero(
            ds["depth_qc"].values.astype(np.int8) == QC.QC_INTERPOLATED
        )[0]
        assert interpolated_i.size
        lat_v = ds["lat"].values
        lon_v = ds["lon"].values
        assert not np.any(np.isnan(lat_v[interpolated_i]))
        assert not np.any(np.isnan(lon_v[interpolated_i]))
        assert np.all((lat_v > -90) & (lat_v < 90))
        assert np.all((lon_v > -180) & (lon_v < 180))
    finally:
        ds.close()


def test_gliderdac_binned_excludes_interpolated_depth_qc(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Checks that the binned GliderDAC output never marks depth_qc
    QC_INTERPOLATED - bin centers are a fixed regular grid, not
    interpolated estimates, per GliderDAC.py's binned code path.
    """
    mission_dir = _build_mission(caplog, tmp_path)

    ds = _run_gliderdac(mission_dir, mission_dir / "gliderdac_binned", bin_width=1.0)
    try:
        qc_v = ds["depth_qc"].values.astype(np.int8)
        assert not np.any(qc_v == QC.QC_INTERPOLATED)
    finally:
        ds.close()


def test_gliderdac_plot_dives(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Checks that --gliderdac_plot_dives generates the expected quick-check
    plots (temperature+salinity combined, plus every other science
    timeseries variable in this fixture's deployment config - here just
    oxygen - and the always-computed density) into mission_dir/plots/,
    following the dv%04d_gliderdac_<tag> naming convention.
    """
    mission_dir = _build_mission(caplog, tmp_path)

    result = GliderDAC.main(
        cmdline_args=[
            "--mission_dir",
            str(mission_dir),
            "--gliderdac_base_config",
            str(BASE_CONFIG),
            "--gliderdac_project_config",
            str(PROJECT_CONFIG),
            "--gliderdac_deployment_config",
            str(DEPLOYMENT_CONFIG),
            "--gliderdac_directory",
            str(mission_dir / "gliderdac_plots"),
            "--gliderdac_plot_dives",
        ]
    )
    assert result == 0

    plot_dir = mission_dir / "plots"
    for tag in ("temperature_salinity", "density", "oxygen"):
        assert (plot_dir / f"dv0001_gliderdac_{tag}.div").exists()

    # pressure/lat/lon/conductivity/depth/time are axes or excluded, not
    # plotted as their own content
    for excluded in (
        "pressure",
        "lat",
        "lon",
        "conductivity",
        "depth",
        "time",
        "temperature",
        "salinity",
    ):
        assert not (plot_dir / f"dv0001_gliderdac_{excluded}.div").exists()


def test_gliderdac_undefined_template_var_skips_gracefully(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Checks that a timeseries_vars mapping naming a target variable not
    defined in any loaded template (e.g. a deployment config typo/mismatch)
    logs a clear error and is skipped, rather than crashing GliderDAC.main
    with a raw KeyError from create_nc_var - regression test for the
    sbe43_dissolved_oxygen -> "fluorescence" (undefined) crash a community
    user hit.
    """
    mission_dir = _build_mission(caplog, tmp_path)

    result = GliderDAC.main(
        cmdline_args=[
            "--mission_dir",
            str(mission_dir),
            "--gliderdac_base_config",
            str(BASE_CONFIG),
            "--gliderdac_project_config",
            str(PROJECT_CONFIG),
            "--gliderdac_deployment_config",
            str(DEPLOYMENT_CONFIG_UNDEFINED_VAR),
            "--gliderdac_directory",
            str(mission_dir / "gliderdac_undefined_var"),
        ]
    )
    assert result == 0

    assert any(
        "nonexistent_variable" in record.getMessage()
        and "not defined" in record.getMessage()
        for record in caplog.records
    ), "Expected a clear error naming the undefined template variable"

    out_files = list((mission_dir / "gliderdac_undefined_var").glob("*.nc"))
    assert len(out_files) == 1
    ds = xr.open_dataset(out_files[0])
    try:
        assert "nonexistent_variable" not in ds.variables
        # Everything else still made it into the output
        assert "temperature" in ds.variables
        assert "salinity" in ds.variables
    finally:
        ds.close()


@pytest.mark.parametrize("bin_width", [0.0, 1.0])
def test_gliderdac_split_profiles(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, bin_width: float
) -> None:
    """Checks --gliderdac_split_profiles: a dive becomes a down and an up
    profile file (profile_id 2*dive-1 and 2*dive), each named for its own
    start time, sharing the dive's trajectory, and together holding exactly
    the unsplit file's points.
    """
    mission_dir = _build_mission(caplog, tmp_path)

    (whole_file,) = _run_gliderdac_files(mission_dir, mission_dir / "gliderdac_whole", bin_width)
    split_files = _run_gliderdac_files(
        mission_dir,
        mission_dir / "gliderdac_split",
        bin_width,
        ["--gliderdac_split_profiles"],
    )
    assert len(split_files) == 2

    whole = xr.open_dataset(whole_file, decode_times=False)
    down, up = (xr.open_dataset(f, decode_times=False) for f in split_files)
    try:
        # The down profile keeps the dive's own file name; the up profile's
        # name carries its own (later) start time
        assert split_files[0].name == whole_file.name
        assert split_files[1].name > split_files[0].name
        assert up.attrs["time_coverage_start"] == split_files[1].name.split("_")[1].removesuffix(".nc")

        assert int(whole["profile_id"]) == 1
        assert int(down["profile_id"]) == 1
        assert int(up["profile_id"]) == 2
        assert down.attrs["trajectory"] == up.attrs["trajectory"] == whole.attrs["trajectory"]

        # The split falls at the deepest point (deepest bin) and loses nothing
        assert np.nanmax(down["depth"].values) == np.nanmax(whole["depth"].values)
        assert np.nanmax(up["depth"].values) <= np.nanmax(down["depth"].values)
        for var_name, var in whole.data_vars.items():
            if var.dims != ("time",):
                continue
            np.testing.assert_array_equal(
                np.concatenate((down[var_name].values, up[var_name].values)),
                var.values,
                err_msg=var_name,
            )
        if bin_width:
            n_down = down["depth"].size
            np.testing.assert_array_equal(
                up["depth"].values, down["depth"].values[: n_down - 1][::-1]
            )

        # Profile center values come from each profile's own points
        for ds in (down, up):
            t_v = ds["time"].values
            assert t_v.min() <= float(ds["profile_time"]) <= t_v.max()
    finally:
        whole.close()
        down.close()
        up.close()


def test_gliderdac_split_profiles_plot_dives(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Checks that --gliderdac_split_profiles with --gliderdac_plot_dives
    plots each leg to its own dv%04d_gliderdac_<leg>_<tag> files, under the
    dive's (not the profile's) number.
    """
    mission_dir = _build_mission(caplog, tmp_path)

    split_files = _run_gliderdac_files(
        mission_dir,
        mission_dir / "gliderdac_split_plots",
        0.0,
        ["--gliderdac_split_profiles", "--gliderdac_plot_dives"],
    )
    assert len(split_files) == 2

    plot_dir = mission_dir / "plots"
    for leg in ("down", "up"):
        for tag in ("temperature_salinity", "density", "oxygen"):
            assert (plot_dir / f"dv0001_gliderdac_{leg}_{tag}.div").exists()
    assert not list(plot_dir.glob("dv0002_gliderdac*"))
    assert not (plot_dir / "dv0001_gliderdac_density.div").exists()
