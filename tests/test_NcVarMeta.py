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

"""netCDF variable declarations: NcVarMeta, and what's handed to BaseNetCDF's table."""

import pathlib
from collections.abc import Iterator

import numpy as np
import pytest
from _pytest.logging import LogCaptureFixture
from pydantic import ValidationError

import BaseNetCDF
import BaseOpts
import Sensors
import Utils2
from NcVarMeta import NcVarMeta


@pytest.fixture
def fresh_tables() -> Iterator[None]:
    """The netCDF tables as at import, before and after."""
    BaseNetCDF.set_globals()
    yield
    BaseNetCDF.set_globals()


@pytest.mark.parametrize("include", [True, False, "f", "d", "i"])
@pytest.mark.parametrize("nc_type", ["c", "d", "i", "f", "S1", "Q", None])
@pytest.mark.parametrize("container", [list, tuple])
def test_from_entry_shapes(include: bool | str, nc_type: str | None, container: type) -> None:
    """Every shape the table, the extensions and adcp hand over."""
    md = NcVarMeta.from_entry("x", container((include, nc_type, {"units": "m"}, ("a_info",))))
    assert md.include_in_mission_profile is include or md.include_in_mission_profile == include
    assert type(md.include_in_mission_profile) is type(include)
    assert (md.nc_data_type, md.attributes, md.dims) == (nc_type, {"units": "m"}, ("a_info",))
    assert md.mission_type == (include if isinstance(include, str) else None)
    assert NcVarMeta.from_entry("x", md) is md


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ([1, "d", {}, ()], "my_var: include_in_mission_profile: 1 should be"),
        (["c", "d", {}, ()], "my_var: include_in_mission_profile: 'c' should be"),
        ([False, "z", {}, ()], "my_var: nc_data_type: 'z' should be"),
        ([False, {}, "d", ()], "my_var: nc_data_type: {} should be"),
        ([False, "d", "units", ()], "my_var: attributes: "),
        ([False, "d", {1: "m"}, ()], "my_var: attributes: "),
        ([False, "d", {}, "ctd_data_info"], "my_var: dims: "),
        ([True, "d", {}, ("a", "b")], "my_var: improper number of dimensions"),
        ([False, "d", {}], "my_var: netCDF metadata should be"),
        (None, "my_var: netCDF metadata should be"),
    ],
)
def test_from_entry_names_variable_and_field(entry: object, expected: str) -> None:
    """A bad entry's error says which variable and which field."""
    with pytest.raises(ValueError) as e:
        NcVarMeta.from_entry("my_var", entry)
    assert str(e.value).startswith(expected)


def test_attribute_values_kept() -> None:
    """Values aren't converted: their types reach the file."""
    flags = np.array([1, 2], np.int8)
    attributes = {"_FillValue": BaseNetCDF.nc_nan, "flag_values": flags, "ref": np.float32(1.5), "n": 3}
    md = NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes=attributes)
    for name, value in attributes.items():
        assert md.attributes[name] is value


def test_none_attribute() -> None:
    """netCDF4 can't write None: refused in a model, left out of a list's (adcp's unset optional attributes)."""
    with pytest.raises(ValidationError, match="standard_name"):
        NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={"standard_name": None})
    md = NcVarMeta.from_entry("x", (False, "f", {"units": "m", "standard_name": None}, ()))
    assert md.attributes == {"units": "m"}


def test_assignment_checked() -> None:
    """MakeMissionTimeSeries moves a variable to another dim_info in place."""
    md = NcVarMeta(include_in_mission_profile=True, nc_data_type="d", attributes={}, dims=("a",))
    md.dims = ("b",)
    assert md.dims == ("b",)
    with pytest.raises(ValidationError):
        md.nc_data_type = "nope"


def test_form_nc_metadata_invalid(fresh_tables: None, caplog: LogCaptureFixture) -> None:
    """An entry that can't be formed is one error line naming the variable, and isn't put in the table."""
    assert BaseNetCDF.form_nc_metadata("bad_dims", True, "d", {}, ("a", "b")) is None
    assert BaseNetCDF.form_nc_metadata(None, False, "nope") is None
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 2
    assert "bad_dims: improper number of dimensions" in errors[0]
    assert "Unknown: nc_data_type: 'nope'" in errors[1]
    assert "bad_dims" not in BaseNetCDF.nc_var_metadata


def test_init_tables_bad_extension_entry(fresh_tables: None, caplog: LogCaptureFixture) -> None:
    """A bad entry from an extension is one error line; the extension's other variables are kept."""
    BaseNetCDF.init_tables(
        {"my_ext": {"netcdf_metadata_adds": {"zz_bad": [False, "nope", {}, ()], "zz_good": [False, "d", {}, ()]}}}
    )
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "my_ext" in errors[0] and "zz_bad: nc_data_type" in errors[0]
    assert "zz_bad" not in BaseNetCDF.nc_var_metadata
    assert BaseNetCDF.nc_var_metadata["zz_good"].nc_data_type == "d"


def test_shipped_extensions_valid(
    fresh_tables: None, tmp_path_factory: pytest.TempPathFactory, caplog: LogCaptureFixture
) -> None:
    """Everything the shipped sensor extensions and .cnf files declare is valid."""
    Sensors.set_globals()
    mission_dir = tmp_path_factory.mktemp("mission_dir")
    base_opts = BaseOpts.BaseOptions("t", cmdline_args=["--mission_dir", str(mission_dir)], calling_module="Base")
    init_dict, ret_val = Sensors.init_extensions(base_opts)
    assert ret_val == 0
    BaseNetCDF.init_tables(init_dict)
    Sensors.set_globals()
    assert not [r.getMessage() for r in caplog.records if "Invalid netCDF metadata" in r.getMessage()]
    assert all(isinstance(md, NcVarMeta) for md in BaseNetCDF.nc_var_metadata.values())
    assert len(BaseNetCDF.nc_var_metadata) > 1500


def test_cnf_metadata(fresh_tables: None, tmp_path: pathlib.Path, caplog: LogCaptureFixture) -> None:
    """The .cnf comment lines: literals and the three known names; anything else is one error line, and not run."""
    ran = tmp_path / "ran"
    (tmp_path / "x.cnf").write_text(
        "#('eng_x_a', [True, 'd', {'units': 'V', '_FillValue': nc_nan}, (nc_sg_data_info,)])\n"
        "# ('eng_x_b', [False, 'i', {}, nc_scalar])\n"
        "#('register_sensor_dim_info_x', ('x_info', 'x_point', 'x_time', True, 'x'))\n"
        f"#('eng_x_c', [False, 'd', {{}}, open({str(ran)!r}, 'w')])\n"
        "#('eng_x_d', [False, 'nope', {}, nc_scalar])\n"
        "# (an ordinary comment)\n"
        "name=x\n"
    )
    values, metadata = Utils2.read_cnf_file("x.cnf", mission_dir=tmp_path)
    assert values == {"name": "x"}
    assert metadata is not None
    assert list(metadata) == ["eng_x_a", "eng_x_b", "register_sensor_dim_info_x"]
    assert metadata["eng_x_a"].attributes["_FillValue"] is BaseNetCDF.nc_nan
    assert metadata["eng_x_a"].dims == (BaseNetCDF.nc_sg_data_info,)
    assert metadata["eng_x_b"].dims == BaseNetCDF.nc_scalar
    assert metadata["register_sensor_dim_info_x"] == ("x_info", "x_point", "x_time", True, "x")
    assert not ran.exists()
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any("eng_x_d: nc_data_type" in e for e in errors)
    assert len(errors) == 3
    assert all("Traceback" not in e for e in errors)
