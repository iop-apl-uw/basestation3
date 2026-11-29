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
import pickle
import re

import pytest
import testutils

import Base
import FlightModel
import FlightModelCLI


@pytest.mark.parametrize("fm_plot_engine", ["matplotlib", "plotly"])
def test_fmcli(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, fm_plot_engine: str) -> None:
    """Tests that the mission with completes a FMS run"""
    data_dir = pathlib.Path("testdata/sg561_provolo_lofoten_may2016_dive2on")
    mission_dir = tmp_path / "mission_dir"

    allowed_msgs = [
    ]
    required_msgs = [
    ]
    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
        "--fm_plot_engine",
        fm_plot_engine,
    ]

    testutils.run_mission(
        data_dir,
        mission_dir,
        FlightModelCLI.main,
        cmd_line,
        caplog,
        allowed_msgs,
        required_msgs=required_msgs,
    )

    for dd in range(2, 10):
        mat_file = mission_dir / "flight" / f"fm_{dd:04d}.m"
        assert(mat_file.exists())

    # .div is the one file PlotUtilsPlotly.write_output_files always writes
    # regardless of save_* flags, making it the reliable existence check for
    # the plotly engine; matplotlib only ever writes .webp.
    ext = "div" if fm_plot_engine == "plotly" else "webp"
    for basename in (
        "eng_FM_vbdbias",
        "eng_FM_abs_compress",
        "eng_FM_ab_dives",
    ):
        assert (mission_dir / "flight" / f"{basename}.{ext}").exists()


@pytest.mark.parametrize("fm_plot_engine", ["matplotlib", "plotly"])
def test_fmcli_replot_and_dac_dives(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, fm_plot_engine: str) -> None:
    """Tests --replot (Phase 2) and dive_specs-driven DAC plot generation
    (Phase 3) against an already-processed flight/ directory"""
    data_dir = pathlib.Path("testdata/sg561_provolo_lofoten_may2016_dive2on")
    mission_dir = tmp_path / "mission_dir"

    cmd_line = [
        "--verbose",
        "--mission_dir",
        str(mission_dir),
        "--fm_plot_engine",
        fm_plot_engine,
    ]

    # Populate flight/flight.pkl with a normal run first - dives 5 and 9 are
    # known (from this fixture) to end up with a cached a/b grid solution.
    testutils.run_mission(
        data_dir,
        mission_dir,
        FlightModelCLI.main,
        cmd_line,
        caplog,
        allowed_msgs=[],
    )

    ext = "div" if fm_plot_engine == "plotly" else "webp"

    caplog.clear()
    # Direct call, not routed through testutils.run_mission - reset here too.
    FlightModel.set_globals()
    assert FlightModelCLI.main([*cmd_line, "--replot"]) == 0
    assert not any(r.levelname in ("ERROR", "CRITICAL") for r in caplog.records)
    for basename in (
        "dv0005_ab",
        "dv0009_ab",
        "eng_FM_vbdbias",
        "eng_FM_abs_compress",
        "eng_FM_ab_dives",
    ):
        assert (mission_dir / "flight" / f"{basename}.{ext}").exists()

    caplog.clear()
    FlightModel.set_globals()
    assert FlightModelCLI.main([*cmd_line, "5:9"]) == 0
    assert not any(r.levelname in ("ERROR", "CRITICAL") for r in caplog.records)
    # 5 and 9 have cached grid solutions in this fixture - 6, 7, 8 don't, and
    # should be skipped with a warning rather than fail the run.
    for dive_num in (5, 9):
        assert (mission_dir / "flight" / f"dv{dive_num:04d}_DAC.{ext}").exists()
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    for dive_num in (6, 7, 8):
        assert any(f"dive {dive_num}" in w for w in warnings)


@pytest.mark.parametrize("fm_plot_engine", ["matplotlib"])
def test_fmcli_after_sgx_mission_in_same_process(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, fm_plot_engine: str) -> None:
    """Regression (2026-09-29): FlightModel built its a/b contour mesh
    (HD_A/HD_B) once per process. After an SGX mission (25-point drag grid)
    ran in the same process, a standard Seaglider mission (17-point grid) -
    here sg263 then sg561, the order a pytest-xdist worker happened to run
    them in - failed plotting with "Shapes of x (25, 31) and z (17, 31) do
    not match". Production runs one mission per process, so only the test
    suite (and anything else running several missions in one process) hit it.
    """
    # 1. An SGX mission (sg263: 72.98 kg > FlightModel.SGX_MASS) through Base,
    #    which runs FlightModel and leaves its figure state behind
    sgx_data_dir = pathlib.Path("testdata/sg263_NANOOS_Mar25_missingupload")
    sgx_mission_dir = tmp_path / "sgx_mission_dir"
    testutils.run_mission(
        sgx_data_dir,
        sgx_mission_dir,
        Base.main,
        f"--verbose --local --plot_types none --no-notify_vis --mission_dir {sgx_mission_dir} "
        f"--config {sgx_mission_dir}/sg263.conf".split(),
        caplog,
        [""],  # this fixture's known transfer errors don't matter here
    )
    # hd_b_grid only exists once set_globals()/FlightModel.main() has run
    hd_b_grid = FlightModel.hd_b_grid
    assert hd_b_grid is not None and len(hd_b_grid) == 25  # SGX drag grid

    # 2. A standard Seaglider mission (17-point drag grid) in the same process
    caplog.clear()
    data_dir = pathlib.Path("testdata/sg561_provolo_lofoten_may2016_dive2on")
    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        data_dir,
        mission_dir,
        FlightModelCLI.main,
        ["--verbose", "--mission_dir", str(mission_dir), "--fm_plot_engine", fm_plot_engine],
        caplog,
        [],
    )
    hd_a_grid = FlightModel.hd_a_grid
    hd_b_grid = FlightModel.hd_b_grid
    assert hd_a_grid is not None and hd_b_grid is not None and len(hd_b_grid) == 17
    assert FlightModel.HD_A is not None and FlightModel.HD_A.shape == (17, len(hd_a_grid))
    for basename in ("eng_FM_vbdbias", "eng_FM_abs_compress", "eng_FM_ab_dives"):
        assert (mission_dir / "flight" / f"{basename}.webp").exists()


def _flight_db(mission_dir: pathlib.Path) -> dict:
    return pickle.loads((mission_dir / "flight" / "flight.pkl").read_bytes())


def _set_sgc_mass(mission_dir: pathlib.Path, mass: float) -> None:
    sgc = mission_dir / "sg_calib_constants.m"
    sgc.write_text(
        re.sub(r"^(\s*mass\s*=\s*)[0-9.]+", rf"\g<1>{mass}", sgc.read_text(), flags=re.M)
    )


def test_fmcli_rebuilds_when_assumptions_change(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A changed assumption (mass) in sg_calib_constants rebuilds the flight db
    - through glider type setup, so the initial volmax has a max_density - and
    an unchanged one, or the same mass in grams, doesn't."""
    data_dir = pathlib.Path("testdata/sg561_provolo_lofoten_may2016_dive2on")
    mission_dir = tmp_path / "mission_dir"
    cmd_line = ["--verbose", "--mission_dir", str(mission_dir)]
    testutils.run_mission(
        data_dir, mission_dir, FlightModelCLI.main, cmd_line, caplog, allowed_msgs=[]
    )
    assert _flight_db(mission_dir)["mass"] == pytest.approx(53.959)

    def rerun() -> bool:
        caplog.clear()
        FlightModel.set_globals()
        assert FlightModelCLI.main(cmd_line) == 0
        assert not any(r.levelname in ("ERROR", "CRITICAL") for r in caplog.records)
        return any("Assumptions changed" in r.getMessage() for r in caplog.records)

    assert not rerun()

    _set_sgc_mass(mission_dir, 53959)  # same mass, in grams
    assert not rerun()

    _set_sgc_mass(mission_dir, 54.5)
    assert rerun()
    db = _flight_db(mission_dir)
    assert db["mass"] == pytest.approx(54.5)
    assert any("Initial volmax estimate" in r.getMessage() for r in caplog.records)
    assert not rerun()


def test_fmcli_dive_before_every_known_dive(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A dive earlier than every dive in the flight db starts from the defaults and the later
    dives are recomputed (sg175 TasmanX 2026-11: dive 1 arrived after dive 2).

    It used to log "No known dive before" and bail out of the main loop, so that dive stayed new
    and no later dive ever got FM.
    """
    data_dir = pathlib.Path("testdata/sg561_provolo_lofoten_may2016_dive2on")
    mission_dir = tmp_path / "mission_dir"
    held_dir = tmp_path / "held"
    cmd_line = ["--verbose", "--mission_dir", str(mission_dir)]

    def hold_back_dive_2(mission_dir: pathlib.Path) -> None:
        held_dir.mkdir()
        for f in mission_dir.glob("p5610002.*"):
            f.rename(held_dir / f.name)

    testutils.run_mission(
        data_dir,
        mission_dir,
        FlightModelCLI.main,
        cmd_line,
        caplog,
        allowed_msgs=[],
        pre_test_hook=hold_back_dive_2,
    )
    assert 2 not in _flight_db(mission_dir)

    # Dive 2 arrives late; dives 3 and on are already in the flight db
    for f in held_dir.iterdir():
        f.rename(mission_dir / f.name)
    caplog.clear()
    FlightModel.set_globals()
    assert FlightModelCLI.main(cmd_line) == 0
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "Dive 2 is earlier than every dive in the flight database (first 3)" in m for m in messages
    )
    assert not any("No known dive before" in m or "bailing out" in m for m in messages)
    assert not any(r.levelname in ("ERROR", "CRITICAL") for r in caplog.records)
    db = _flight_db(mission_dir)
    assert {d for d in db if isinstance(d, int)} == set(range(2, 10))


@pytest.mark.parametrize(
    ("sgc", "changed"),
    [
        ({}, []),
        ({"mass": 53.959}, []),
        ({"mass": 53959.0}, []),
        ({"mass": 54.5}, ["mass"]),
        ({"mass_comp": 4000.0}, []),
        ({"mass_comp": 3.0}, ["mass_comp"]),
        ({"min_stall_angle": 5.0, "max_stall_speed": 80.0}, ["max_stall_speed"]),
    ],
)
def test_changed_assumptions(sgc: dict, changed: list[str]) -> None:
    db = {
        "mass": 53.959,
        "mass_comp": 4.0,
        "max_stall_speed": 100.0,
        "min_stall_speed": 1.0,
        "min_stall_angle": 5.0,
    }
    assert FlightModel.changed_assumptions(db, sgc) == changed
