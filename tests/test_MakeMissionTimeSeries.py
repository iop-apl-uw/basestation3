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
import MakeMissionTimeSeries
import QC
import Sensors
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


def _rename_dimension(nc_file: pathlib.Path, old: str, new: str) -> None:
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


def _migrated_mission(mission_dir: pathlib.Path, moved: tuple[int, ...]) -> dict[str, np.ndarray]:
    """Four sg283 dives, with the CTD results of some on another dimension; the dives' temperature and conductivity."""
    mission_dir.mkdir()
    expected: dict[str, list] = {"temperature": [], "conductivity": []}
    for num in range(358, 362):
        name = f"p2830{num}.nc"
        dive = mission_dir / name
        dive.write_bytes((pathlib.Path("testdata/sg283_WHIRLS_CRUISE_partial_wkb") / name).read_bytes())
        if num in moved:
            _rename_dimension(dive, "ctd_data_point", "legato_data_point")
        for var, values in expected.items():
            values.append(_read(dive)[var])
    return {var: np.concatenate(values) for var, values in expected.items()}


@pytest.mark.usefixtures("fresh_process")
@pytest.mark.parametrize("moved", [(360, 361), (359, 360)], ids=["one way", "and back"])
def test_ctd_migration(
    tmp_path: pathlib.Path, moved: tuple[int, ...]
) -> None:
    """CTD vectors that change dimension during the mission go on a dimension of their own, complete."""
    mission_dir = tmp_path / "mission_dir"
    expected = _migrated_mission(mission_dir, moved)
    assert MakeMissionTimeSeries.main(["--force", "--mission_dir", str(mission_dir)]) == 0

    nc_file = next(mission_dir.glob("*timeseries.nc"))
    with netCDF4.Dataset(nc_file) as ds:
        assert ds.variables["temperature"].dimensions == ("new_ctd_data_point",)
    ts = _read(nc_file)
    for var, values in expected.items():
        np.testing.assert_allclose(ts[var], values, rtol=1e-6)
    assert "time" not in ts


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
