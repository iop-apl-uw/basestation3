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

"""BaseNetCDF: create_nc_var."""

import logging
import pathlib

import netCDF4
import numpy as np
import pytest

import Base  # noqa: F401 - normal import order
import BaseNetCDF
import QC
from NcVarMeta import NcVarMeta


@pytest.mark.parametrize("value", [None, ""])
def test_create_nc_var_string_scalar_needs_a_value(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, value: str | None
) -> None:
    """No value or an empty one is logged and skipped (None used to raise TypeError from len())."""
    with netCDF4.Dataset(tmp_path / "t.nc", "w") as nc, caplog.at_level(logging.ERROR):
        assert BaseNetCDF.create_nc_var(nc, "no_such_var", (), True, value, timeseries_val="c") is None
        assert "no_such_var" not in nc.variables
    assert "Must supply a non-empty value" in caplog.text


@pytest.mark.parametrize("which", ["mean", "start", "end"])
@pytest.mark.parametrize(("coordinate", "units"), [("latitude", "degrees_north"), ("longitude", "degrees_east")])
def test_latlon_standard_names(tmp_path: pathlib.Path, which: str, coordinate: str, units: str) -> None:
    """The whole-mission position variables' standard_name is their own coordinate (four were swapped)."""
    with netCDF4.Dataset(tmp_path / "t.nc", "w") as nc:
        nc_var = BaseNetCDF.create_nc_var(nc, f"{which}_{coordinate}", (), True, 1.0)
        assert nc_var is not None
        assert (nc_var.standard_name, nc_var.units) == (coordinate, units)


def _declare(monkeypatch: pytest.MonkeyPatch, nc_type: str, dims: int = 1, **attributes: object) -> None:
    md = NcVarMeta(
        include_in_mission_profile=False,
        nc_data_type=nc_type,
        attributes={"units": "m", **attributes},
        dims=tuple(f"t_info{i}" for i in range(dims)),
    )
    monkeypatch.setitem(BaseNetCDF.nc_var_metadata, "t_var", md)


def _dims(nc: netCDF4.Dataset, sizes: tuple[int | None, ...]) -> tuple[str, ...]:
    for i, size in enumerate(sizes):
        nc.createDimension(f"t_dim{i}", size)
    return tuple(f"t_dim{i}" for i in range(len(sizes)))


@pytest.mark.parametrize(
    ("nc_type", "sizes", "value"),
    [
        ("d", (3,), np.ones(2)),
        ("d", (3,), np.ones(4)),
        ("d", (3,), np.ones(1)),
        ("d", (3,), np.ones(0)),
        ("d", (3,), [1.0, 2.0]),
        ("d", (3,), [[1.0], [1.0, 2.0]]),
        ("d", (1,), np.ones(5)),
        ("d", (3, 2), np.ones((2, 3))),
        ("d", (3, 2), np.ones(6)),
        ("d", (), np.ones(5)),
        ("d", (), np.ones(0)),
        ("Q", (3,), np.ones(2)),
        ("c", (3,), "ab"),
        ("c", (3,), np.array([b"ab", b"cd"])),
    ],
)
def test_create_nc_var_leaves_out_a_value_that_does_not_fit(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    nc_type: str,
    sizes: tuple[int, ...],
    value: object,
) -> None:
    """A value of the wrong shape is one error, and the variable isn't in the file (it was, with no data)."""
    _declare(monkeypatch, nc_type, len(sizes))
    with netCDF4.Dataset(tmp_path / "t.nc", "w") as nc, caplog.at_level(logging.ERROR):
        assert BaseNetCDF.create_nc_var(nc, "t_var", _dims(nc, sizes), False, value) is None
        assert "t_var" not in nc.variables
    assert caplog.text.count("Unable to assign value to nc var t_var") == 1


@pytest.mark.parametrize(
    ("nc_type", "sizes", "value", "expected"),
    [
        ("d", (3,), np.arange(3.0), [0, 1, 2]),
        ("d", (3,), [0, 1, 2], [0, 1, 2]),
        ("d", (3,), 5.0, [5, 5, 5]),
        ("d", (3,), np.arange(3.0).reshape(3, 1), [0, 1, 2]),
        ("d", (3,), np.arange(3.0).reshape(1, 3), [0, 1, 2]),
        ("d", (1,), np.ones(1), [1]),
        ("d", (None,), np.arange(3.0), [0, 1, 2]),
        ("d", (2, 3), np.arange(3.0), [[0, 1, 2], [0, 1, 2]]),
        ("d", (2, 3), np.ones((2, 1)), [[1, 1, 1], [1, 1, 1]]),
        ("d", (), 5.0, 5),
        ("d", (), np.array([5.0]), 5),
        ("Q", (3,), np.array([1.0, 8.0, 9.0]), [b"1", b"8", b"9"]),
        ("c", (3,), "abc", [b"a", b"b", b"c"]),
        ("c", (2,), np.array([b"ab", b"cd"]), [[b"a", b"b"], [b"c", b"d"]]),
        ("c", (2,), np.array([b"a", b"c"]), [[b"a"], [b"c"]]),
        ("c", (2,), np.array([b"ab", b"xx", b"c ", b"xx"])[::2], [[b"a", b"b"], [b"c", b" "]]),
    ],
)
def test_create_nc_var_takes_what_netcdf_takes(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    nc_type: str,
    sizes: tuple[int | None, ...],
    value: object,
    expected: object,
) -> None:
    """The shape check doesn't refuse a value that can be assigned."""
    _declare(monkeypatch, nc_type, len(sizes))
    BaseNetCDF.reset_nc_char_dims()
    with netCDF4.Dataset(tmp_path / "t.nc", "w") as nc:
        nc.set_auto_mask(False)
        nc_var = BaseNetCDF.create_nc_var(nc, "t_var", _dims(nc, sizes), False, value)
        assert nc_var is not None
        assert nc_var[...].tolist() == expected
        assert nc_var.units == "m"


@pytest.mark.parametrize(
    ("nc_type", "attributes", "missing"),
    [
        ("d", {}, np.nan),
        ("f", {"_FillValue": -999.0}, -999.0),
        ("i", {}, netCDF4.default_fillvals["i4"]),
    ],
)
@pytest.mark.parametrize("sizes", [(2,), ()])
def test_create_nc_var_fills_a_variable_whose_assignment_fails(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    sizes: tuple[int, ...],
    nc_type: str,
    attributes: dict,
    missing: float,
) -> None:
    """The shape fits but the type doesn't: the variable can't be taken out again, so it holds missing values."""
    _declare(monkeypatch, nc_type, len(sizes), **attributes)
    value = np.array(["x", "y"], object) if sizes else "x"
    with netCDF4.Dataset(tmp_path / "t.nc", "w") as nc, caplog.at_level(logging.ERROR):
        nc.set_auto_mask(False)
        assert BaseNetCDF.create_nc_var(nc, "t_var", _dims(nc, sizes), False, value) is None
        np.testing.assert_array_equal(nc.variables["t_var"][...], np.full(sizes, missing))
        assert nc.variables["t_var"].units == "m"
    assert caplog.text.count("Unable to assign value to nc var t_var") == 1


def test_missing_value() -> None:
    """By the _FillValue, then the type."""

    def md(nc_type: str | None, **attributes: object) -> NcVarMeta:
        return NcVarMeta(include_in_mission_profile=False, nc_data_type=nc_type, attributes=attributes)

    assert BaseNetCDF.missing_value(md("i", _FillValue=-1), "i") == -1
    assert BaseNetCDF.missing_value(md("Q"), "Q") == QC.QC_MISSING
    assert BaseNetCDF.missing_value(md("c"), "c") == b" "
    assert BaseNetCDF.missing_value(md("i2"), "i2") == netCDF4.default_fillvals["i2"]
    assert np.isnan(BaseNetCDF.missing_value(md("i"), "f"))  # the type it's written as decides
    assert np.isnan(BaseNetCDF.missing_value(md(None), None))
