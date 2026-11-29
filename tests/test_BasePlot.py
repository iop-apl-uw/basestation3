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

import pathlib
import types
import typing

import netCDF4
import numpy as np
import pytest
import testutils

import Base
import BaseOpts
import BasePlot
import CalibConst

test_dive_inputs = (
    (
        "p6860005.nc --plot_types dives --dive_plot plot_science",
        "sg686_Shilshole_28Oct25",
        ["dv0005_fet.webp", "dv0005_fet.webp"],
    ),
)


@pytest.mark.parametrize(
    "baseplot_options,data_dir,expected_output_files", test_dive_inputs
)
def test_dive_plot(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, baseplot_options: str, data_dir: str, expected_output_files: list[str]) -> None:
    """Tests Plotting routines"""
    data_path = pathlib.Path("testdata").joinpath(data_dir)
    mission_dir = tmp_path / "mission_dir"

    allowed_msgs = [""]
    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
    ]
    cmd_line += baseplot_options.split(" ")

    testutils.run_mission(
        data_path,
        mission_dir,
        BasePlot.main,
        cmd_line,
        caplog,
        allowed_msgs,
    )
    for expected_output_file in expected_output_files:
        output_file = pathlib.Path(
            mission_dir.joinpath("plots").joinpath(expected_output_file)
        )
        assert output_file.exists()


# --- Systematic per-plot thumbnail coverage sweep -------------------------
#
# Confirms every registered dive/mission plot (per Plotting.dive_plot_funcs/
# mission_plot_funcs) produces at least one .webp thumbnail via the
# matplotlib thumbnail engine (thumbnail_engine defaults to "matplotlib" -
# see .claude/plans/2026-08-20-matplotlib-thumbnail-engine.md) without
# crashing. Deliberately checks "a thumbnail exists," not any specific
# pixel content - that's covered by manual visual comparison against
# plots_kaleido_baseline/ during development, not something worth pinning
# down in an automated assertion.
#
# plot_sample_example (Plotting/local/DiveSample.py) is deliberately
# excluded: it always returns ([], []) regardless of data - an unfinished
# template stub, not a real plot to cover.
#
# mission_riot (Plotting/local/MissionRiot.py) is deliberately excluded,
# permanently: a one-off plot for one specific mission, not worth a
# tracked fixture gap.
#
# mission_oceanvelocityprofile (adcp/MissionOcean.py) isn't here: it needs the
# ADCP profile timeseries and the mission DB's dives table, so it has its own
# tests in tests/test_MissionOcean.py (Reprocess of testdata/sg171_EKAMSAT_Apr24
# builds both; skipped when the adcp extension isn't installed).

# (plot_name, data_dir, dive_nc_filename, extra_cmd_line_args, instrument_id,
#  use_base_pipeline)
#
# instrument_id: some of these dirs (e.g. sg171_EKAMSAT_Apr24_with_adcp,
# sg249_NANOOS_Apr24) are reduced fixtures built for other tests and have no
# comm.log committed - BasePlot.main alone can't auto-detect the glider id
# from that (it doesn't read the id back out of an existing .nc), so it
# needs -i/--instrument_id passed explicitly. None where comm.log exists.
#
# use_base_pipeline: some dirs (sg178_Guam_Oct19, sg160_sbe43_scicon, and
# both new fixtures added this round) are raw-upload-only (per this
# project's fixture convention - see .claude/CLAUDE.md's "Test Fixture
# Data" section) with no per-dive .nc committed. BasePlot.main expects the
# .nc to already exist; Base.main runs the full raw-to-netCDF pipeline
# *and* the plotting stage in one pass (confirmed via direct manual runs -
# it accepts the identical --dive_plots/--plot_types/--mission_plots
# flags), so it's used instead for these.
test_dive_plot_coverage_inputs = (
    ("plot_CTD", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    (
        "plot_CTD_series",
        "sg686_Shilshole_28Oct25",
        "p6860005.nc",
        "--enable_ctd_series",
        None,
        False,
    ),
    (
        "plot_ctd_corrections",
        "sg686_Shilshole_28Oct25",
        "p6860005.nc",
        "",
        None,
        False,
    ),
    ("plot_CTW", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    ("plot_legato_data", "sg249_NANOOS_Apr24", "p2490010.nc", "", "249", False),
    ("plot_legato_pressure", "sg249_NANOOS_Apr24", "p2490010.nc", "", "249", False),
    ("plot_mag", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    (
        "plot_ocr504i",
        "sg171_EKAMSAT_Apr24_with_adcp",
        "p1710100.nc",
        "",
        "171",
        False,
    ),
    ("plot_optode", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    ("plot_pitch_roll", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    ("plot_diveplot", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    ("plot_PMAR", "sg178_Guam_Oct19", "p1780163.nc", "", None, True),
    ("plot_qsp2150", "sg615_Shilshole_03Nov26_qsp", "p6150004.nc", "", None, True),
    ("plot_sbe43", "sg160_sbe43_scicon", "p1600001.nc", "", None, True),
    ("plot_TMICL", "sg171_EKAMSAT_Apr24_with_adcp", "p1710100.nc", "", "171", False),
    ("plot_tridente", "sg272_NANOOS_Feb26_base", "p2720002.nc", "", None, False),
    (
        "plot_tridente",
        "sg554_Shilshole_30Sep26_truck_tridente",
        "p5540003.nc",
        "",
        None,
        True,
    ),
    ("plot_TS", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    ("plot_vert_vel_new", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    ("plot_wetlabs", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    # dive 108: 5th from the end of this dir's 10 consecutive dives
    # (100-109) - satisfies wkb_dives_back's default of 5 with margin.
    (
        "plot_wkb_schedule",
        "sg171_EKAMSAT_Apr24_with_adcp",
        "p1710108.nc",
        "--enable_wkb_schedule --wkb_buoyfreq",
        "171",
        False,
    ),
    ("plot_science", "sg686_Shilshole_28Oct25", "p6860005.nc", "", None, False),
    ("plot_coda", "sg272_NANOOS_Feb26_base", "p2720002.nc", "", None, False),
    (
        "plot_compare_aux",
        "sg124_NISKINe_May18_compass_compare",
        "p1240200.nc",
        "",
        None,
        True,
    ),
    (
        "plot_compare_auxb",
        "sg249_Shilshole_08Apr21_auxB_compare",
        "p2490001.nc",
        "",
        None,
        True,
    ),
    (
        "plot_compare_cp",
        "sg124_NISKINe_May18_compass_compare",
        "p1240200.nc",
        "",
        None,
        True,
    ),
    (
        "plot_compare_ad2cp",
        "sg171_EKAMSAT_Apr24_with_adcp",
        "p1710100.nc",
        "",
        "171",
        False,
    ),
    (
        "plot_ocean_velocity",
        "sg171_EKAMSAT_Apr24_with_adcp",
        "p1710100.nc",
        "",
        "171",
        False,
    ),
    (
        "plot_ocean_velocity_3d",
        "sg171_EKAMSAT_Apr24_with_adcp",
        "p1710100.nc",
        "--ocean_velocity_3d",
        "171",
        False,
    ),
)


@pytest.mark.parametrize(
    "plot_name,data_dir,dive_nc,extra_args,instrument_id,use_base_pipeline",
    test_dive_plot_coverage_inputs,
)
def test_dive_plot_coverage(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture, plot_name: str, data_dir: str, dive_nc: str, extra_args: str, instrument_id: str | None, use_base_pipeline: bool
) -> None:
    """Every registered dive plot produces at least one .webp thumbnail without crashing."""
    if plot_name in ("plot_ocean_velocity", "plot_ocean_velocity_3d"):
        import Plotting

        if plot_name not in Plotting.dive_plot_funcs:
            pytest.skip(
                f"{plot_name} needs the Plotting/local/ (adcp) site extension, not present"  # ty: ignore[too-many-positional-arguments]
            )

    if plot_name == "plot_compare_cp" and not pathlib.Path("Sensors/ad2cpMAT").exists():
        # ad2cpMAT (Sensors/ad2cpMAT.c) converts the raw cp*.x CP/ad2cp
        # upload files this plot's cp_time data comes from. It's gitignored
        # (built locally via "gcc -o ad2cpMAT ad2cpMAT.c -lm", never checked
        # in) and CI now compiles it as its own step
        # (.github/workflows/action.yml's "Compile ad2cpMAT"), so this skip
        # is a defensive fallback for a local dev environment that hasn't
        # built it yet, not an expected CI path.
        pytest.skip("plot_compare_cp needs Sensors/ad2cpMAT, not present")  # ty: ignore[too-many-positional-arguments]

    data_dir_path = pathlib.Path("testdata").joinpath(data_dir)
    mission_dir = tmp_path / "mission_dir"

    allowed_msgs = [""]
    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
        dive_nc,
        "--plot_types",
        "dives",
        "--dive_plots",
        plot_name,
    ]
    if instrument_id:
        cmd_line += ["--instrument_id", instrument_id]
    if extra_args:
        cmd_line += extra_args.split(" ")
    if use_base_pipeline:
        # --no-notify_vis isn't a registered option for BasePlot.main (only
        # Base/Reprocess/MakeKML/BaseCtrlFiles/CommLog/GliderEarlyGPS) - it
        # would fail argparse with "unrecognized arguments" there, so this
        # must stay conditional on which entry point is actually used.
        cmd_line += ["--no-notify_vis"]

    testutils.run_mission(
        data_dir_path,
        mission_dir,
        Base.main if use_base_pipeline else BasePlot.main,
        cmd_line,
        caplog,
        allowed_msgs,
    )
    webp_files = list(mission_dir.joinpath("plots").glob("*.webp"))
    assert webp_files, f"{plot_name} produced no .webp thumbnail"


def test_plot_diveplot_all_salinity_bad(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """plot_diveplot still plots a dive whose salinity is all QC'd bad (sg639 OSU_refurb dive 1).

    sigma_t and absolute_salinity are all NaN: Nsquared raised on an empty argmax and the
    sigma_t trace on min() of an empty array, failing the whole plot.
    """

    def blank_salinity(mission_dir: pathlib.Path) -> None:
        with netCDF4.Dataset(str(mission_dir / "p6860005.nc"), "a") as nc:  # str: netCDF4 wants a path string
            for name in ("sigma_t", "absolute_salinity"):
                nc.variables[name][:] = np.nan

    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        pathlib.Path("testdata/sg686_Shilshole_28Oct25"),
        mission_dir,
        BasePlot.main,
        [
            "--verbose",
            "--mission_dir",
            str(mission_dir),
            "p6860005.nc",
            "--plot_types",
            "dives",
            "--dive_plots",
            "plot_diveplot",
        ],
        caplog,
        ["no good CT points for buoyancy frequency"],
        pre_test_hook=blank_salinity,
    )
    assert list(mission_dir.joinpath("plots").glob("dv0005_diveplot*.webp"))


def test_plot_diveplot_vbd_from_eng_without_gc_moves(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no VBD in the GC table, plot_diveplot takes the VBD position from eng_vbdCC.

    It tested for eng_vbdCC but read eng_vbdCtl (not a dive variable), so the fallback raised KeyError.
    """
    import PlotUtils

    real_extract_gc_moves = PlotUtils.extract_gc_moves

    def no_gc_vbd(ncf: netCDF4.Dataset) -> tuple:
        moves = list(real_extract_gc_moves(ncf))
        # gc_vbd_time, gc_vbd_pos, then gc_vbd_pos_ad, gc_vbd_pot1_ad, gc_vbd_pot2_ad
        for i in (5, 6, 9, 10, 11):
            moves[i] = None
        return tuple(moves)

    monkeypatch.setattr(PlotUtils, "extract_gc_moves", no_gc_vbd)
    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        pathlib.Path("testdata/sg686_Shilshole_28Oct25"),
        mission_dir,
        BasePlot.main,
        [
            "--verbose",
            "--mission_dir",
            str(mission_dir),
            "p6860005.nc",
            "--plot_types",
            "dives",
            "--dive_plots",
            "plot_diveplot",
        ],
        caplog,
        [],
    )
    assert list(mission_dir.joinpath("plots").glob("dv0005_diveplot*.webp"))
    assert "eng_vbdCtl" not in caplog.text


def test_plot_wkb_schedule_partial_dive_does_not_crash(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """plot_wkb_schedule skips gracefully, rather than crashing, when the trailing window includes a partial dive.

    Regression test for a production incident (SG283_WHIRLS_CRUISE dive
    362, 2026-09-05): a dive still in progress (awaiting its GPS fix) gets
    a dive profile NetCDF written without latitude/longitude (see
    MakeDiveProfiles.py's "Fall through and write the nc file with
    whatever data is available" fallback). plot_wkb_schedule's trailing
    window then includes this partial file alongside four complete ones,
    which used to crash with a raw KeyError from deep inside xarray
    instead of being handled like the plot's existing "not enough data"
    case.

    testdata/sg283_WHIRLS_CRUISE_partial_wkb holds five real, consecutive
    dive profiles from that mission (dives 358-362, matching wkb_dives_back's
    default of 5) with dive 362 doctored to strip out latitude/longitude,
    reproducing the exact file shape from the incident.
    """
    data_dir = pathlib.Path("testdata").joinpath("sg283_WHIRLS_CRUISE_partial_wkb")
    mission_dir = tmp_path / "mission_dir"

    allowed_msgs = ["Skipping plot_wkb_schedule for dive 362"]
    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
        "p2830362.nc",
        "--plot_types",
        "dives",
        "--dive_plots",
        "plot_wkb_schedule",
        "--enable_wkb_schedule",
        "--instrument_id",
        "283",
    ]

    testutils.run_mission(
        data_dir,
        mission_dir,
        BasePlot.main,
        cmd_line,
        caplog,
        allowed_msgs,
        required_msgs=["Skipping plot_wkb_schedule for dive 362"],
    )


# (plot_name, data_dir, dive_nc_filename)
#
# All use Base.main, not BasePlot.main - unlike the dive-plot sweep above,
# every one of these needs Base.main's fuller per-dive DB population
# (update_db stage) to have anything to plot at mission level, even for
# dirs (sg686_Shilshole_28Oct25) where BasePlot.main alone is sufficient
# for dive-level plots.
#
# sg686_Shilshole_28Oct25's testdata dir holds only a pre-built .nc (no
# raw upload files), so Base.main logs "No dives to process" and never
# runs its per-dive processing stage there. That's fine for plots that can
# draw from data already present (parquet/existing .nc), but
# mission_disk/energy/map/profiles specifically need output only real
# per-dive processing produces (disk usage, energy accounting, GPS fixes,
# profile data) - confirmed empirically, these silently produced zero
# .webp output even via Base.main. sg686_Shilshole_25Oct25_multidive (a
# curated fixture built this round from the real source mission at
# ~/work/seagliders/sg686_Shilshole_25Oct25 - real raw upload files for
# dives 1-4 plus a real comm.log) drives genuine per-dive processing and
# is used for these instead. It also carries a committed sections.yml
# (needed by mission_profiles - see MissionProfiles.py's early-return when
# mission_dir/sections.yml is absent) and --make_mission_profile is passed
# unconditionally below since MissionProfiles.mission_profiles() is a
# harmless no-op without a sections.yml present, so it doesn't affect the
# other fixtures.
#
# mission_commlog isn't here: its "calls" DB table is filled by the glider-login
# path (GliderEarlyGPS.py -> BaseDB.addSession) or CommLog.py's command line, never
# by Base.main reprocessing a static comm.log - test_mission_commlog_thumbnail seeds
# it from the fixture's comm.log first.
test_mission_plot_coverage_inputs = (
    ("mission_callstats", "sg686_Shilshole_28Oct25", "p6860005.nc"),
    ("mission_depthangle", "sg686_Shilshole_28Oct25", "p6860005.nc"),
    ("mission_disk", "sg686_Shilshole_25Oct25_multidive", "p6860001.nc"),
    ("mission_pmar_disk", "sg178_Guam_Oct19", "p1780163.nc"),
    ("mission_energy", "sg686_Shilshole_25Oct25_multidive", "p6860001.nc"),
    ("mission_int_sensors", "sg686_Shilshole_28Oct25", "p6860005.nc"),
    ("mission_map", "sg686_Shilshole_25Oct25_multidive", "p6860001.nc"),
    ("mission_motors", "sg686_Shilshole_28Oct25", "p6860005.nc"),
    ("mission_pmar_stats", "sg178_Guam_Oct19", "p1780163.nc"),
    ("mission_profiles", "sg686_Shilshole_25Oct25_multidive", "p6860001.nc"),
    ("mission_volume", "sg686_Shilshole_28Oct25", "p6860005.nc"),
)


@pytest.mark.parametrize(
    "plot_name,data_dir,dive_nc", test_mission_plot_coverage_inputs
)
def test_mission_plot_coverage(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, plot_name: str, data_dir: str, dive_nc: str) -> None:
    """Every registered mission plot produces at least one .webp thumbnail without crashing."""
    data_dir_path = pathlib.Path("testdata").joinpath(data_dir)
    mission_dir = tmp_path / "mission_dir"

    allowed_msgs = [""]
    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
        dive_nc,
        "--plot_types",
        "mission",
        "--mission_plots",
        plot_name,
        "--make_mission_profile",
        "--no-notify_vis",
    ]

    testutils.run_mission(
        data_dir_path,
        mission_dir,
        Base.main,
        cmd_line,
        caplog,
        allowed_msgs,
    )
    webp_files = list(mission_dir.joinpath("plots").glob("*.webp"))
    assert webp_files, f"{plot_name} produced no .webp thumbnail"



def test_mission_commlog_thumbnail(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """mission_commlog draws its thumbnail from the calls table.

    The calls table is seeded from the fixture's comm.log the way CommLog.py's
    command line does it (BaseDB.addSession for every session), before Base.main
    runs the plot.
    """
    import BaseDB
    import CommLog

    def seed_calls(mission_dir: pathlib.Path) -> None:
        opts = BaseOpts.BaseOptions(
            "seed calls",
            cmdline_args=["--mission_dir", str(mission_dir), "--instrument_id", "686"],
            calling_module="CommLog",
        )
        comm_log = CommLog.process_comm_log(mission_dir / "comm.log", opts)[0]
        assert comm_log is not None and comm_log.sessions
        assert all(BaseDB.addSession(opts, session) is BaseDB.SessionWrite.WRITTEN for session in comm_log.sessions)

    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        pathlib.Path("testdata/sg686_Shilshole_28Oct25"),
        mission_dir,
        Base.main,
        [
            "--verbose", "--mission_dir", str(mission_dir), "p6860005.nc", "--plot_types", "mission",
            "--mission_plots", "mission_commlog", "--no-notify_vis",
        ],  # fmt: skip
        caplog,
        [""],
        pre_test_hook=seed_calls,
    )
    assert "No call data found in database" not in caplog.text
    assert list(mission_dir.joinpath("plots").glob("*commlog*.webp")), "mission_commlog produced no .webp thumbnail"

def test_get_mission_str_missing_mission_title(tmp_path: pathlib.Path) -> None:
    """Every mission_title line commented out must not raise (sg194, 2026-08-28).

    That traceback escaped Base.main and stopped the whole run.
    """
    calib_file = tmp_path / "sg_calib_constants.m"
    calib_file.write_text(
        "id_str = '194';\n"
        "%mission_title = '2026 08 28 Drake Test';\n"
        "mass = 52.0;\n"
    )
    calib_consts = CalibConst.getSGCalibrationConstants(calib_file)
    assert "mission_title" not in calib_consts

    base_opts = typing.cast("BaseOpts.BaseOptions", types.SimpleNamespace(instrument_id=194))
    assert BasePlot.get_mission_str(base_opts, calib_consts) == "SG194 UNKNOWN"


def test_wkb_schedule_off_by_default(tmp_path: pathlib.Path) -> None:
    """The WKB schedule plot and its buoyancy-frequency companion are opt-in.

    Disabled, plot_wkb_schedule returns before touching the dive file or stacking dives.
    """
    from Plotting import DiveWkbSchedule

    base_opts = BaseOpts.BaseOptions(
        "test",
        # argparse takes str
        cmdline_args=["--mission_dir", str(tmp_path)],
        calling_module="BasePlot",
    )
    assert base_opts.enable_wkb_schedule is False
    assert base_opts.wkb_buoyfreq is False
    assert DiveWkbSchedule.plot_wkb_schedule(base_opts, types.SimpleNamespace()) == ([], [])

    enabled = BaseOpts.BaseOptions(
        "test",
        cmdline_args=["--mission_dir", str(tmp_path), "--enable_wkb_schedule", "--wkb_buoyfreq"],
        calling_module="BasePlot",
    )
    assert enabled.enable_wkb_schedule is True and enabled.wkb_buoyfreq is True


def test_mission_profiles_without_timeseries_file(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """With plotting_use_parquet off and no mission timeseries file (not made by default
    since 68f7eba), mission_profiles says what to turn on instead of logging a traceback.

    sg255 AMOS_Jul25 (2025-08, release 3.0.2): FileNotFoundError @ Utils.open_netcdf_file.
    """
    data_dir_path = pathlib.Path("testdata/sg686_Shilshole_25Oct25_multidive")
    mission_dir = tmp_path / "mission_dir"
    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
        "--force",
        "--plot_types",
        "mission",
        "--mission_plots",
        "mission_profiles",
        "--no-plotting_use_parquet",
        "--no-notify_vis",
    ]
    testutils.run_mission(
        data_dir_path,
        mission_dir,
        Base.main,
        cmd_line,
        caplog,
        [""],
        required_msgs=["doesn't exist - mission_profiles reads it when plotting_use_parquet is off"],
    )
    assert "Traceback" not in caplog.text
    assert "FileNotFoundError" not in caplog.text
