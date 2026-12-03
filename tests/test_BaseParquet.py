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


import pathlib
import shutil
import types
import typing
from unittest.mock import patch

import netCDF4
import numpy as np
import pandas as pd
import pytest
import testutils

import BaseOpts
import BaseParquet
import MakeMissionTimeSeries
import QC
import Utils

NC = pathlib.Path("testdata/sg236_NANOOS_May23_netcdfs/p2360001.nc")


def _opts() -> BaseOpts.BaseOptions:
    return typing.cast(
        "BaseOpts.BaseOptions",
        types.SimpleNamespace(
            dump_whole_mission_config=False, whole_mission_config=None
        ),
    )


def test_write_parquet_files_merge_failure_returns_failure() -> None:
    """A config merge failure returns (1, []) - it returned None, and every caller unpacks two values."""
    with patch.object(BaseParquet, "reduce", side_effect=ValueError("bad template")):
        assert BaseParquet.write_parquet_files([NC], _opts()) == (1, [])


def test_write_parquet_file_closes_the_netcdf_file(tmp_path: pathlib.Path) -> None:
    nc = tmp_path / NC.name
    shutil.copy(NC, nc)
    opened = []
    real_open = Utils.open_netcdf_file

    def open_netcdf_file(
        filename: str | pathlib.Path, mode: typing.Literal["r"] = "r"
    ) -> netCDF4.Dataset:
        opened.append(real_open(filename, mode))
        return opened[-1]

    with patch.object(BaseParquet.Utils, "open_netcdf_file", open_netcdf_file):
        ret_val, out_files = BaseParquet.write_parquet_file(nc, _opts(), {})
    assert ret_val == 0
    assert out_files and all(f.parent == tmp_path / "parquet" for f in out_files)
    assert not opened[0].isopen()


@pytest.mark.parametrize(
    "data_dir", ["sg561_provolo_lofoten_may2016_simw", "sg283_WHIRLS_CRUISE_partial_wkb"]
)
def test_parquet_vectors_match_the_timeseries_file(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, data_dir: str
) -> None:
    """The missions that broke MMT: the vectors read from the parquet files are the timeseries file's.

    sg561 brings in a dim_info on a shared dimension in dive 2; sg283's dive 362 has no latitude.
    """
    mission_dir = tmp_path / "mission_dir"
    data = pathlib.Path("testdata") / data_dir
    testutils.run_mission(
        data,
        mission_dir,
        MakeMissionTimeSeries.main,
        ["--force", "--mission_dir", str(mission_dir)],
        caplog,
        [""],
    )
    with netCDF4.Dataset(next(mission_dir.glob("*timeseries.nc"))) as ds:
        ds.set_auto_mask(False)
        dims = {name: var.dimensions for name, var in ds.variables.items()}
        ts = {name: var[...] for name, var in ds.variables.items()}

    parquet_mission = tmp_path / "parquet_mission"
    testutils.run_mission(
        data, parquet_mission, BaseParquet.main, ["--mission_dir", str(parquet_mission)], caplog, [""]
    )
    pd_df_c = Utils.read_parquet_pd(parquet_mission / "parquet")
    assert pd_df_c is not None

    compared = set()
    for dim, df in pd_df_c.get_all_dfs().items():
        if not dim.endswith("_data_point"):
            continue
        np.testing.assert_array_equal(df["trajectory"], ts[f"{dim}_dive_number"])
        for name in df.columns:
            if dims.get(name) != (dim,) or ts[name].dtype.kind != "f":
                continue
            good = np.isfinite(ts[name])
            if f"{name}_qc" in ts:  # the parquet files have NaN where the QC isn't good
                qc = QC.decode_qc(ts[f"{name}_qc"])
                # dive 362's QC can't be decoded: the writer doesn't apply it, and MMT has "missing" for the dive
                missing = pd.Series(qc == QC.QC_MISSING).groupby(df["trajectory"]).transform("all")
                good &= (qc == QC.QC_GOOD) | missing.to_numpy()
            values = df[name].to_numpy()
            np.testing.assert_array_equal(np.isfinite(values), good, err_msg=name)
            np.testing.assert_allclose(values[good], ts[name][good], rtol=1e-6, err_msg=name)
            compared.add(name)
    assert {"time", "depth", "ctd_time", "temperature", "salinity"} <= compared


def _write(pq_dir: pathlib.Path, dive: int, dim: str, **columns: typing.Any) -> None:  # noqa: ANN401
    """Writes a dive's parquet file for one dimension."""
    pq_dir.mkdir(exist_ok=True)
    df = pd.DataFrame({"trajectory": dive, "dimension": dim, **columns})
    df.to_parquet(pq_dir / f"p001{dive:04d}_{dim}.parquet")


@pytest.mark.parametrize("missing", [1, 2, 3])
def test_vector_missing_from_a_dive(tmp_path: pathlib.Path, missing: int) -> None:
    """A vector missing from the first, middle or last dive is NaN there, and aligned with the others."""
    for dive in (1, 2, 3):
        columns = {"time": [dive + 0.1, dive + 0.2]}
        if dive != missing:
            columns["temperature"] = [dive * 10.0, dive * 10.0 + 1]
        _write(tmp_path / "parquet", dive, "sg_data_point", **columns)
    pd_df_c = Utils.read_parquet_pd(tmp_path / "parquet")
    assert pd_df_c is not None
    df = pd_df_c.dataframes["sg_data_point"]
    assert df["trajectory"].tolist() == [1, 1, 2, 2, 3, 3]
    expected = [np.nan if d == missing else d * 10.0 + i for d in (1, 2, 3) for i in (0, 1)]
    np.testing.assert_array_equal(df["temperature"], expected)


def test_types_that_differ_between_dives(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """int and float merge to float. Text against a number can't: only that dimension is lost, with an error."""
    pq_dir = tmp_path / "parquet"
    _write(pq_dir, 1, "sg_data_point", x=np.array([1, 2], dtype=np.int32))
    _write(pq_dir, 2, "sg_data_point", x=[1.5, 2.5])
    _write(pq_dir, 1, "ctd_data_point", y=["a"])
    _write(pq_dir, 2, "ctd_data_point", y=[1.0])
    pd_df_c = Utils.read_parquet_pd(pq_dir)
    assert pd_df_c is not None
    assert pd_df_c.dataframes["sg_data_point"]["x"].tolist() == [1.0, 2.0, 1.5, 2.5]
    assert "ctd_data_point" not in pd_df_c.dataframes
    assert "root:ctd_data_point" in caplog.text


def test_leftover_files_are_removed(tmp_path: pathlib.Path) -> None:
    """A dive's file for a dimension it no longer has goes; other dives' files, and other files, stay."""
    nc = tmp_path / NC.name
    shutil.copy(NC, nc)
    pq_dir = tmp_path / "parquet"
    pq_dir.mkdir()
    leftover = pq_dir / f"{nc.stem}_gone_data_point.parquet"
    others = [pq_dir / "p2360002_gone_data_point.parquet", pq_dir / f"{nc.stem}_notes.txt"]
    for f in (leftover, *others):
        f.touch()
    with patch.object(BaseParquet, "log_info") as log_info:
        ret_val, out_files = BaseParquet.write_parquet_file(nc, _opts(), {})
    assert ret_val == 0
    assert set(pq_dir.iterdir()) == {*out_files, *others}
    log_info.assert_called_once_with(f"Removed out of date parquet files: {leftover.name}")

    with patch.object(BaseParquet, "log_info") as log_info:
        BaseParquet.write_parquet_file(nc, _opts(), {})
    log_info.assert_not_called()
    assert set(pq_dir.iterdir()) == {*out_files, *others}


def test_files_for_unknown_variables_are_kept(tmp_path: pathlib.Path) -> None:
    """A run without an extension's metadata skips its variables - that doesn't make their file out of date."""
    nc = tmp_path / NC.name
    shutil.copy(NC, nc)
    with netCDF4.Dataset(nc, "a") as ds:
        ds.createDimension("extension_point", 3)
        ds.createVariable("not_in_the_metadata", "f8", ("extension_point",))[:] = [1.0, 2.0, 3.0]
    kept = tmp_path / "parquet" / f"{nc.stem}_extension_point.parquet"
    kept.parent.mkdir()
    kept.touch()
    ret_val, out_files = BaseParquet.write_parquet_file(nc, _opts(), {})
    assert ret_val == 0
    assert kept.exists() and kept not in out_files


def test_failed_dive_keeps_its_files(tmp_path: pathlib.Path) -> None:
    """Nothing is removed when the dive's files can't all be written."""
    nc = tmp_path / NC.name
    shutil.copy(NC, nc)
    leftover = tmp_path / "parquet" / f"{nc.stem}_gone_data_point.parquet"
    leftover.parent.mkdir()
    leftover.touch()
    with patch.object(BaseParquet.pq, "write_table", side_effect=OSError("disk full")):
        assert BaseParquet.write_parquet_files([nc], _opts()) == (1, [])
    assert leftover.exists()


def test_leftover_file_that_cannot_be_removed(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """One warning, and the dive still counts as written."""
    nc = tmp_path / NC.name
    shutil.copy(NC, nc)
    leftover = tmp_path / "parquet" / f"{nc.stem}_gone_data_point.parquet"
    leftover.parent.mkdir()
    leftover.touch()
    with patch.object(pathlib.Path, "unlink", side_effect=PermissionError("not yours")):
        ret_val, out_files = BaseParquet.write_parquet_file(nc, _opts(), {})
    assert ret_val == 0 and out_files
    assert f"Could not remove out of date {leftover} (not yours)" in caplog.text
