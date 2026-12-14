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

"""A [postnetcdf] extension that rewrites another dive's netCDF file reports it in nc_files_created; Base.py and
Reprocess.py then give that dive the per-dive steps too (plots, parquet, database, dive extensions, .gz)."""

import pathlib

import pytest
import testutils

import Base
import BaseParquet
import BasePlot
import Globals
import Reprocess

# Reports the dive named in other_dive.txt as updated, as BaseADCP does for the dive it redoes with
# next_dive_gps 2. The name comes from a file, not the code: Utils.loadmodule reuses a module already imported
# under the same name, so a test run after another in the same worker gets the first one's module.
UPDATE_OTHER = """import pathlib


def main(base_opts=None, nc_files_created=None, **kwargs):
    name = (pathlib.Path(base_opts.mission_dir) / "other_dive.txt").read_text()
    for ncf in list(nc_files_created):
        other = pathlib.Path(ncf).with_name(name)
        if other.exists() and other.name != pathlib.Path(ncf).name:
            nc_files_created.append(other)
    return 0
"""

# Records the netCDF files a [dive] extension is given
RECORD = """import pathlib


def main(base_opts=None, nc_files_created=None, **kwargs):
    names = sorted(pathlib.Path(f).name for f in nc_files_created or [])
    (pathlib.Path(base_opts.mission_dir) / "dive_extension_files.txt").write_text(" ".join(names))
    return 0
"""


@pytest.fixture(autouse=True)
def _only_the_stub_extensions(monkeypatch: pytest.MonkeyPatch) -> None:
    # etc/.extensions' BaseADCP reports the dive it redoes too (next_dive_gps 2); these tests use the stubs alone
    monkeypatch.setitem(Globals.extensions_to_skip, "adcp/BaseADCP.py", "skipped - testing with stub extensions")


def _extensions(mission_dir: pathlib.Path, other: str) -> None:
    (mission_dir / "UpdateOther.py").write_text(UPDATE_OTHER)
    (mission_dir / "other_dive.txt").write_text(other)
    (mission_dir / "Record.py").write_text(RECORD)
    (mission_dir / ".extensions").write_text("[postnetcdf]\nUpdateOther.py\n[dive]\nRecord.py\n")


def _recorded(mission_dir: pathlib.Path) -> list[str]:
    return (mission_dir / "dive_extension_files.txt").read_text().split()


def test_base_gives_an_updated_dive_the_per_dive_steps(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    mission_dir = tmp_path / "mission_dir"
    seen: dict[str, list[str]] = {}

    def plot_dives(base_opts, plot_dict, dive_nc_file_names, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        seen["plots"] = sorted(pathlib.Path(f).name for f in dive_nc_file_names)
        return [], []

    def write_parquet_files(nc_files, base_opts, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        seen["parquet"] = sorted(pathlib.Path(f).name for f in nc_files)
        return 0, []

    monkeypatch.setattr(BasePlot, "plot_dives", plot_dives)
    monkeypatch.setattr(BaseParquet, "write_parquet_files", write_parquet_files)

    def setup(mission_dir: pathlib.Path) -> None:
        # Another dive's netCDF file for the extension to "update"
        (mission_dir / "p2720001.nc").write_bytes((mission_dir / "p2720002.nc").read_bytes())
        _extensions(mission_dir, "p2720001.nc")

    testutils.run_mission(
        pathlib.Path("testdata/sg272_NANOOS_Feb26_base"),
        mission_dir,
        Base.main,
        f"--verbose --local --no-notify_vis --plot_types dives --skip_flight_model --gzip_netcdf --force "
        f"--parquet_directory {tmp_path / 'parquet'} --mission_dir {mission_dir}".split(),
        caplog,
        [""],
        pre_test_hook=setup,
        required_msgs=["p2720001.nc was updated by a postnetcdf extension"],
    )
    both = ["p2720001.nc", "p2720002.nc"]
    assert _recorded(mission_dir) == both
    assert seen == {"plots": both, "parquet": both}
    assert (mission_dir / "p2720001.nc.gz").exists()


def test_reprocess_gives_an_updated_dive_the_per_dive_steps(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        pathlib.Path("testdata/sg171_EKAMSAT_Apr24"),
        mission_dir,
        Reprocess.main,
        f"--verbose --mission_dir {mission_dir} --skip_flight_model --force --reprocess_dive_extensions 101".split(),
        caplog,
        [""],
        pre_test_hook=lambda d: _extensions(d, "p1710100.nc"),
        required_msgs=["p1710100.nc was updated by a postnetcdf extension"],
    )
    assert _recorded(mission_dir) == ["p1710100.nc", "p1710101.nc"]


def test_an_extension_reporting_its_own_dive_adds_nothing(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Dive 101 reports only itself (the stub skips its own name): the list stays one dive
    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        pathlib.Path("testdata/sg171_EKAMSAT_Apr24"),
        mission_dir,
        Reprocess.main,
        f"--verbose --mission_dir {mission_dir} --skip_flight_model --force --reprocess_dive_extensions 101".split(),
        caplog,
        [""],
        pre_test_hook=lambda d: _extensions(d, "p1710101.nc"),
    )
    assert _recorded(mission_dir) == ["p1710101.nc"]
