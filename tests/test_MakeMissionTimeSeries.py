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
import typing
from collections.abc import Iterator

import netCDF4
import numpy as np
import pytest
import testutils
import xarray as xr

import BaseNetCDF
import BaseOpts
import ExtractTimeseries
import MakeMissionProfile
import MakeMissionTimeSeries
import QC
import Sensors
import Utils
from BaseLog import BaseLogger
from MakeMissionTimeSeries import DiveData
from NcVarMeta import NcVarMeta


def test_mission_config(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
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
        MakeMissionTimeSeries.main,
        cmd_line,
        caplog,
        allowed_msgs,
    )

    # Check for variables
    dsi = xr.load_dataset(mission_dir.joinpath("sg249_NANOOS_Apr-2024_timeseries.nc"))

    var_dict = {
        "wlbb2fl_sig695nm": np.dtype("float64"),
        "depth_avg_curr_east_gsm": np.dtype("float64"),
        "depth_avg_curr_north_gsm": np.dtype("float32"),
        "east_displacement_gsm": np.dtype("float64"),
        "north_displacement_gsm": np.dtype("float32"),
    }

    for v, t in var_dict.items():
        assert v in dsi.variables
        assert dsi.variables[v].dtype == t

    assert "wlbb2fl_sig470nm" not in dsi.variables
    testutils.check_decimal_times(mission_dir / "sg249_NANOOS_Apr-2024_timeseries.nc", "mean_time")


def test_gzip_netcdf_writes_nc_gz(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """--gzip_netcdf writes <name>.nc.gz beside the .nc (with_suffix made it <name>.gz)."""
    mission_dir = tmp_path / "mission_dir"
    testutils.run_mission(
        pathlib.Path("testdata/sg249_NANOOS_Apr24"),
        mission_dir,
        MakeMissionTimeSeries.main,
        ["--mission_dir", str(mission_dir), "--gzip_netcdf"],
        caplog,
        [""],
    )
    nc = mission_dir / "sg249_NANOOS_Apr-2024_timeseries.nc"
    assert nc.exists()
    assert nc.with_name(nc.name + ".gz").exists()
    assert not nc.with_suffix(".gz").exists()


def _timeseries(
    data_dir: str, mission_dir: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> dict[str, np.ndarray]:
    """Runs MMT on a fixture; the timeseries file's variables, unmasked. No assignment may have failed."""
    testutils.run_mission(
        pathlib.Path("testdata") / data_dir,
        mission_dir,
        MakeMissionTimeSeries.main,
        ["--verbose", "--force", "--mission_dir", str(mission_dir)],
        caplog,
        [""],
    )
    assert "Unable to assign value" not in caplog.text
    return _read(next(mission_dir.glob("*timeseries.nc")))


def _read(nc_file: pathlib.Path) -> dict[str, np.ndarray]:
    with netCDF4.Dataset(nc_file) as ds:
        ds.set_auto_mask(False)
        return {name: var[...] for name, var in ds.variables.items()}


def test_new_dim_info_on_a_shared_dimension(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A dim_info first seen in dive 2, on a dimension dive 1 already used, doesn't reset the dimension's size."""
    mission_dir = tmp_path / "mission_dir"
    ts = _timeseries("sg561_provolo_lofoten_may2016_simw", mission_dir, caplog)
    dives = [_read(mission_dir / f"p561000{n}.nc") for n in (1, 2)]

    for var in ("time", "ctd_time", "temperature", "depth"):
        np.testing.assert_allclose(ts[var], np.concatenate([d[var] for d in dives]), rtol=1e-6)
    assert np.array_equal(ts["sg_data_point_dive_number"], np.repeat([1, 2], [len(d["time"]) for d in dives]))


def test_vector_missing_from_a_dive(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Dive 362 has no latitude, and QC vectors that can't be read: missing values there, the other dives' kept."""
    mission_dir = tmp_path / "mission_dir"
    ts = _timeseries("sg283_WHIRLS_CRUISE_partial_wkb", mission_dir, caplog)
    in_362 = ts["ctd_data_point_dive_number"] == 362
    assert 0 < in_362.sum() < in_362.size

    assert np.isnan(ts["latitude"][in_362]).all()
    before = np.concatenate([_read(mission_dir / f"p2830{n}.nc")["latitude"] for n in range(358, 362)])
    np.testing.assert_allclose(ts["latitude"][~in_362], before, rtol=1e-6)

    qc = QC.decode_qc(ts["temperature_qc"])
    assert (qc[in_362] == QC.QC_MISSING).all()
    assert (qc[~in_362] == QC.QC_GOOD).any()


@pytest.fixture
def fresh_process() -> Iterator[None]:
    """The module state of a new process, before and after a test calling main() itself (see conftest.py)."""
    _reset()
    yield
    _reset()


def _reset() -> None:
    Sensors.set_globals()
    BaseNetCDF.set_globals()
    BaseLogger.reset()


@pytest.fixture
def two_infos(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two dim_infos on one dimension, with variables of each type."""
    for name, nc_type, dims, attributes in (
        ("t_a", "d", ("t_a_info",), {}),
        ("t_late", "d", ("t_b_info",), {}),
        ("t_fill", "f", ("t_b_info",), {"_FillValue": -999.0}),
        ("t_int", "i", ("t_a_info",), {}),
        ("t_qc", "Q", ("t_a_info",), {}),
        ("t_char", "c", ("t_a_info",), {}),
        ("t_scalar", "d", (), {}),
    ):
        monkeypatch.setitem(
            BaseNetCDF.nc_var_metadata,
            name,
            NcVarMeta(include_in_mission_profile=True, nc_data_type=nc_type, attributes=attributes, dims=dims),
        )
    monkeypatch.setitem(BaseNetCDF.nc_mdp_mmt_vars, "t_a_info", "t_a_dive_number")
    monkeypatch.setitem(BaseNetCDF.nc_mdp_mmt_vars, "t_b_info", "t_b_dive_number")


def _dive(num: int, size: int, scalars: dict | None = None, **vectors: typing.Any) -> DiveData:  # noqa: ANN401
    infos = {BaseNetCDF.nc_var_metadata[name].dims[0] for name in vectors}
    return DiveData(
        num,
        scalars or {},
        {name: np.asarray(value) for name, value in vectors.items()},
        dict.fromkeys(infos, "point"),
        {"point": size} if vectors else {},
    )


@pytest.mark.usefixtures("two_infos")
def test_assemble_vectors() -> None:
    """Vectors missing from the first, a middle or the last dive are padded, by type; a dimension's size is the sum."""
    dives = [
        _dive(1, 2, t_a=[1.0, 2.0], t_int=[1, 2], t_char=[b"x", b"y"]),
        _dive(2, 1, t_late=[5.0], t_qc=[1.0]),
        _dive(3, 0),  # nothing on the dimension
        _dive(4, 2, t_a=[6.0, 7.0], t_late=[8.0, 9.0], t_fill=[3.0, 4.0]),
    ]
    vectors, nc_info_d = MakeMissionTimeSeries.assemble_vectors(dives, {})

    assert nc_info_d == {"t_a_info": "point", "t_b_info": "point", "point": 5}
    assert vectors["t_a_dive_number"].tolist() == [1, 1, 2, 4, 4]
    assert "t_b_dive_number" not in vectors
    nan, int_fill = np.nan, netCDF4.default_fillvals["i4"]
    np.testing.assert_array_equal(vectors["t_a"], [1, 2, nan, 6, 7])
    np.testing.assert_array_equal(vectors["t_late"], [nan, nan, 5, 8, 9])
    np.testing.assert_array_equal(vectors["t_fill"], [-999, -999, -999, 3, 4])
    np.testing.assert_array_equal(vectors["t_int"], [1, 2, int_fill, int_fill, int_fill])
    np.testing.assert_array_equal(vectors["t_qc"], [9, 9, 1, 9, 9])
    assert vectors["t_char"].tolist() == [b"x", b"y", b" ", b" ", b" "]


@pytest.mark.usefixtures("two_infos")
def test_assemble_vectors_wrong_length(capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> None:
    """A vector that doesn't have its dimension's size in a dive is one error, and is padded in that dive only."""
    vectors, _ = MakeMissionTimeSeries.assemble_vectors(
        [_dive(1, 2, t_a=[1.0, 2.0]), _dive(2, 2, t_a=[3.0])], {}
    )
    np.testing.assert_array_equal(vectors["t_a"], [1, 2, np.nan, np.nan])
    captured = capsys.readouterr()
    assert "t_a has 1 values in dive 2, but point is 2" in caplog.text + captured.out + captured.err


@pytest.mark.usefixtures("two_infos")
def test_assemble_scalars() -> None:
    """Every scalar has an entry for every dive."""
    scalars = MakeMissionTimeSeries.assemble_scalars([_dive(1, 0), _dive(2, 0, {"t_scalar": 4.0})], {})
    np.testing.assert_array_equal(scalars["t_scalar"], [np.nan, 4.0])


@pytest.mark.usefixtures("two_infos")
def test_missing_value_follows_the_config_type() -> None:
    """A type code in the whole-mission config decides between NaN and the integer fill value."""
    assert np.isnan(MakeMissionTimeSeries.missing_value("t_int", "f"))
    assert MakeMissionTimeSeries.missing_value("t_a", "i") == netCDF4.default_fillvals["i4"]


def _info_dive(num: int, **info_dims: tuple[str, int]) -> DiveData:
    """A dive with only dimensions: dim_info=(dimension, size)."""
    return DiveData(
        num,
        info_dims={info: dim for info, (dim, _) in info_dims.items()},
        sizes={dim: size for dim, size in info_dims.values()},
    )


@pytest.fixture
def results_infos(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registered dimensions that the sensor extensions give results."""
    for info, dim in (
        ("sg_data_info", "sg_data_point"),
        ("ctd_results_info", "ctd_data_point"),
        ("sbe43_results_info", "sbe43_result_data_point"),
        ("aa4831_results_info", "aa4831_result_point"),
    ):
        monkeypatch.setitem(BaseNetCDF.nc_mdp_data_info, info, dim)


@pytest.mark.usefixtures("results_infos")
def test_settle_dimensions() -> None:
    """Two instruments moving at different dives, one there and back, each go on their registered dimension."""
    sg, ctd = "sg_data_point", "ctd_data_point"
    dives = [
        _info_dive(1, sg_data_info=(sg, 5), ctd_results_info=(ctd, 3), aa4831_results_info=("aa4831_data_point", 2)),
        _info_dive(2, sg_data_info=(sg, 6), ctd_results_info=(sg, 6), aa4831_results_info=("aa4831_data_point", 2)),
        _info_dive(3, sg_data_info=(sg, 7), aa4831_results_info=(sg, 7)),
        _info_dive(4, sg_data_info=(sg, 8), ctd_results_info=(ctd, 4), aa4831_results_info=(sg, 8)),
    ]
    settled = MakeMissionTimeSeries.settle_dimensions(dives)
    aa = BaseNetCDF.nc_mdp_data_info["aa4831_results_info"]
    assert [d.sizes for d in settled] == [
        {sg: 5, ctd: 3, aa: 2},
        {sg: 6, ctd: 6, aa: 2},
        {sg: 7, aa: 7},
        {sg: 8, ctd: 4, aa: 8},
    ]
    assert all(d.info_dims["sg_data_info"] == sg and d.info_dims["aa4831_results_info"] == aa for d in settled)
    assert "ctd_results_info" not in settled[2].info_dims


def test_settle_dimensions_nothing_moves() -> None:
    """A dim_info that stays put keeps its dimension, even if it isn't the registered one."""
    dives = [_info_dive(n, sg_data_info=("sg_data_point", n), ctd_results_info=("sg_data_point", n)) for n in (1, 2)]
    expected = [(dict(d.info_dims), dict(d.sizes)) for d in dives]
    settled = MakeMissionTimeSeries.settle_dimensions(dives)
    assert [(d.info_dims, d.sizes) for d in settled] == expected


@pytest.mark.usefixtures("results_infos")
def test_settle_dimensions_size_conflict(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """Another dim_info on the registered dimension: shared if the size is the same, else the dive is left out."""
    sg, ctd = "sg_data_point", "ctd_data_point"
    dives = [
        _info_dive(1, ctd_results_info=(ctd, 3), sbe43_results_info=(ctd, 3)),
        _info_dive(2, ctd_results_info=(sg, 4), sbe43_results_info=(ctd, 4)),
        _info_dive(3, ctd_results_info=(sg, 4), sbe43_results_info=(ctd, 5)),
    ]
    settled = MakeMissionTimeSeries.settle_dimensions(dives)
    assert [(d.dive_num, d.sizes) for d in settled] == [(1, {ctd: 3}), (2, {ctd: 4})]
    captured = capsys.readouterr()
    assert (
        "sbe43_results_info has 5 points in dive 3, but ctd_data_point is 4 - skipping the dive"
        in caplog.text + captured.out + captured.err
    )


def _contents(nc_file: pathlib.Path) -> dict[str, typing.Any]:
    """A timeseries file's dimensions, and each variable's dimensions, type, attributes and values."""
    with netCDF4.Dataset(nc_file) as ds:
        ds.set_auto_mask(False)
        return {"dimensions": {name: len(dim) for name, dim in ds.dimensions.items()}} | {
            name: (var.dimensions, str(var.dtype), str(var.__dict__), var[...].tobytes())
            for name, var in ds.variables.items()
        }


@pytest.mark.parametrize("moved", [(360, 361), (359, 360)], ids=["one way", "and back"])
def test_ctd_migration(tmp_path: pathlib.Path, moved: tuple[int, ...]) -> None:
    """A CTD whose results change dimension during the mission: the same file as if they hadn't."""
    files = []
    for name, dives in (("not_moved", ()), ("moved", moved)):
        mission_dir = tmp_path / name
        expected = testutils.migrated_mission(mission_dir, dives)
        _reset()
        assert MakeMissionTimeSeries.main(["--force", "--mission_dir", str(mission_dir)]) == 0
        files.append(next(mission_dir.glob("*timeseries.nc")))
        ts = _read(files[-1])
        for var, values in expected.items():
            np.testing.assert_allclose(ts[var], values, rtol=1e-6)
    _reset()

    not_moved, migrated = (_contents(f) for f in files)
    assert migrated["temperature"][0] == ("ctd_data_point",)
    assert {"time", "depth", "sg_data_point_dive_number", "ctd_data_point_dive_number"} <= migrated.keys()
    assert migrated.keys() == not_moved.keys()
    for name, contents in not_moved.items():
        assert migrated[name] == contents, name


@pytest.mark.usefixtures("fresh_process")
def test_migration_leaves_the_metadata_alone(tmp_path: pathlib.Path) -> None:
    """Nothing is left behind in the process: the same file twice, and MakeMissionProfile still runs."""
    mission_dir = tmp_path / "mission_dir"
    testutils.migrated_mission(mission_dir, (359, 360))
    assert MakeMissionTimeSeries.main(["--force", "--mission_dir", str(mission_dir)]) == 0
    nc_file = next(mission_dir.glob("*timeseries.nc"))
    first = _contents(nc_file)
    dims = {name: md.dims for name, md in BaseNetCDF.nc_var_metadata.items()}
    infos = dict(BaseNetCDF.nc_mdp_data_info)
    assert dims["temperature"] == ("ctd_results_info",)

    base_opts = BaseOpts.BaseOptions(
        "test", cmdline_args=["--force", "--mission_dir", str(mission_dir)], calling_module="MakeMissionTimeSeries"
    )
    dives = sorted(mission_dir.glob("p???????.nc"))
    assert MakeMissionTimeSeries.make_mission_timeseries(dives, base_opts)[0] == 0
    assert _contents(nc_file) == first
    assert {name: md.dims for name, md in BaseNetCDF.nc_var_metadata.items()} == dims
    assert infos == BaseNetCDF.nc_mdp_data_info

    base_opts = BaseOpts.BaseOptions(
        "test", cmdline_args=["--mission_dir", str(mission_dir)], calling_module="MakeMissionProfile"
    )
    ret_val, profile = MakeMissionProfile.make_mission_profile(dives, base_opts)
    assert ret_val == 0 and profile is not None
    assert set(_read(pathlib.Path(profile))["dive_number"]) == {358, 359, 360, 361}


@pytest.mark.usefixtures("fresh_process")
def test_netcdf_and_parquet_agree_on_a_migrated_mission(tmp_path: pathlib.Path) -> None:
    """ExtractTimeseries gets the same samples from the timeseries file and the parquet files (QC good)."""
    mission_dir = tmp_path / "mission_dir"
    testutils.migrated_mission(mission_dir, (359, 360))
    testutils.write_parquet(mission_dir)
    pd_df_c = Utils.read_parquet_pd(mission_dir / "parquet")
    assert pd_df_c is not None
    assert MakeMissionTimeSeries.main(["--force", "--mission_dir", str(mission_dir)]) == 0
    nc_file = next(mission_dir.glob("*timeseries.nc"))
    for var in ("temperature", "eng_head"):
        nc = ExtractTimeseries.extractVarTimeDepth(nc_file, var)
        pq = ExtractTimeseries.extractVarTimeDepth_pd(pd_df_c, var)
        assert nc is not None and pq is not None
        np.testing.assert_allclose(np.ma.filled(nc["time"], np.nan), pq["time"], rtol=0, atol=1e-3)
        good = np.isfinite(pq[var])
        assert good.any()
        np.testing.assert_allclose(np.ma.filled(nc[var], np.nan)[good], pq[var][good], rtol=1e-6)


@pytest.mark.usefixtures("fresh_process")
def test_dive_that_fails_part_way_leaves_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dive skipped after some of it was read isn't counted in any size or per-dive list."""
    mission_dir = tmp_path / "mission_dir"
    mission_dir.mkdir()
    for num in (358, 359):
        name = f"p2830{num}.nc"
        (mission_dir / name).write_bytes(
            (pathlib.Path("testdata/sg283_WHIRLS_CRUISE_partial_wkb") / name).read_bytes()
        )
    real_load = MakeMissionTimeSeries.MakeDiveProfiles.load_dive_profile_data

    class FailsLate(dict):
        """Dive results whose last included vector can't be read."""

        def __getitem__(self, key: str) -> typing.Any:  # noqa: ANN401
            if key == "temperature":
                raise RuntimeError("part way")
            return super().__getitem__(key)

    def load(*args: typing.Any, **kwargs: typing.Any) -> tuple:  # noqa: ANN401
        ret = list(real_load(*args, **kwargs))
        if ret[1]["dive_number"] == 359:
            ret[5] = FailsLate(ret[5])
        return tuple(ret)

    monkeypatch.setattr(MakeMissionTimeSeries.MakeDiveProfiles, "load_dive_profile_data", load)
    assert MakeMissionTimeSeries.main(["--force", "--mission_dir", str(mission_dir)]) == 0

    ts = _read(next(mission_dir.glob("*timeseries.nc")))
    assert ts["dive_number"].tolist() == [358]
    assert set(ts["sg_data_point_dive_number"]) == {358}
    assert len(ts["time"]) == len(_read(mission_dir / "p2830358.nc")["time"])
