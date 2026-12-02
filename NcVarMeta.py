#! /usr/bin/env python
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

"""The declaration of one netCDF variable: whether it goes into the mission files, its type, attributes and dim_infos.

BaseNetCDF.nc_var_metadata holds one per variable. Sensor and basestation extensions may still hand
theirs over as a 4-element list or tuple, in the fields' order (see NcVarMeta.from_entry).
"""

from typing import Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    field_validator,
    model_validator,
)

import Utils

# "Q" is a QC vector, written as characters (QC.nc_qc_type)
NC_DATA_TYPES = (*Utils.netcdf4_datatypes, "Q")


class NcVarMeta(BaseModel):
    """One netCDF variable's declaration.

    Attribute values are kept as given (no conversion), so their types reach the file unchanged. The
    attributes dict is copied: change a variable's attributes through its entry.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    # Whether it goes into the mission files (MMT, MMP); a type code means yes, and MMT writes it as that type
    include_in_mission_profile: bool | str
    # None: worked out from the value when it's written
    nc_data_type: str | None
    attributes: dict[str, Any]
    # The registered dim_infos; empty for a scalar
    dims: tuple[str, ...] = ()

    @field_validator("include_in_mission_profile", mode="before")
    @classmethod
    def _check_include(cls, value: object) -> object:
        if isinstance(value, bool) or (isinstance(value, str) and value in Utils.netcdf4_datatypes_nonchar):
            return value
        raise ValueError(f"{value!r} should be True, False or a netCDF type code")

    @field_validator("nc_data_type", mode="before")
    @classmethod
    def _check_type(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and value in NC_DATA_TYPES):
            return value
        raise ValueError(f"{value!r} should be a netCDF type code, 'Q' or None")

    @field_validator("attributes")
    @classmethod
    def _check_attributes(cls, value: dict[str, Any]) -> dict[str, Any]:
        unset = [name for name, v in value.items() if v is None]
        if unset:
            raise ValueError(f"None can't be written to a netCDF file ({', '.join(unset)})")
        return value

    @model_validator(mode="after")
    def _check_mission_dims(self) -> Self:
        if self.include_in_mission_profile and len(self.dims) > 1:
            raise ValueError(
                f"improper number of dimensions {self.dims}; a MMP/MMT variable must be one-dimensional"
            )
        return self

    @property
    def mission_type(self) -> str | None:
        """The type code MMT writes it as, if it has its own."""
        include = self.include_in_mission_profile
        return include if isinstance(include, str) else None

    @classmethod
    def from_entry(cls, var_name: str, entry: object) -> Self:
        """The declaration from what an extension, a .cnf file or the table hands over.

        Args:
            var_name: The variable, for the error.
            entry: A NcVarMeta (returned as is), or a list or tuple of the four fields in order. Attributes
                that are None are left out of a list's (adcp's unset optional ones).

        Returns:
            The declaration.

        Raises:
            ValueError: It isn't a valid declaration; the message names the variable and the field.
        """
        if isinstance(entry, cls):
            return entry
        if not isinstance(entry, (list, tuple)) or len(entry) != 4:
            raise ValueError(
                f"{var_name}: netCDF metadata should be a NcVarMeta or a list of 4 items, not {entry!r}"
            )
        include, nc_data_type, attributes, dims = entry
        if isinstance(attributes, dict):
            attributes = {k: v for k, v in attributes.items() if v is not None}
        try:
            return cls(
                include_in_mission_profile=include, nc_data_type=nc_data_type, attributes=attributes, dims=dims
            )
        except ValidationError as e:
            raise ValueError(f"{var_name}: {describe_errors(e)}") from e


def describe_errors(error: ValidationError) -> str:
    """A validation error as one line.

    Args:
        error: The error.

    Returns:
        "field: message" for each problem, joined with "; ".
    """
    return "; ".join(
        ": ".join([*(str(x) for x in e["loc"][:1]), e["msg"].removeprefix("Value error, ")]) for e in error.errors()
    )
