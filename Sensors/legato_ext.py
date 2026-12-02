#! /usr/bin/env python
# -*- python-fmt -*-

##
## Copyright (c) 2011, 2012, 2013, 2015, 2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026 by University of Washington.  All rights reserved.
##
## This file contains proprietary information and remains the
## unpublished property of the University of Washington. Use, disclosure,
## or reproduction is prohibited except as permitted by express written
## license agreement with the University of Washington.
##
## THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
## AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
## IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
## ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
## LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
## CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
## SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
## INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
## CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
## ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
## POSSIBILITY OF SUCH DAMAGE.
##

"""rbr legato basestation sensor extension."""

import typing

import BaseNetCDF
import Utils
import Utils2
from BaseLog import log_error
from NcVarMeta import NcVarMeta

if typing.TYPE_CHECKING:
    import BaseOpts
    import DataFiles


def init_sensor(module_name: str, init_dict: dict | None = None) -> int:
    """Registers the sensor's netCDF metadata.

    Args:
        module_name: The extension's module name.
        init_dict: Updated with this sensor's netCDF metadata and settings.

    Returns:
        -1 - error in processing
         0 - success (data found and processed)
    """
    if init_dict is None:
        log_error("No datafile supplied for init_sensors - version mismatch?")
        return -1

    BaseNetCDF.register_sensor_dim_info(
        BaseNetCDF.nc_legato_data_info,
        "legato_data_point",
        "legato_time",
        True,
        "legato",
    )

    # results are computed in MDP
    meta_data_adds = {
        "legato": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "long_name": "underway thermosalinograph",
                "nodc_name": "thermosalinograph",
                "make_model": "unpumped RBR Legato",
            },
            dims=BaseNetCDF.nc_scalar,
        ),  # always scalar
        # legato via truck
        "eng_rbr_conduc": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_electrical_conductivity",
                "units": "mS/cm",
                "description": "Conductivity as reported by the instrument",
            },
            dims=(BaseNetCDF.nc_sg_data_info,),
        ),
        "eng_rbr_temp": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_temperature",
                "units": "degrees_Celsius",
                "description": "Termperature (in situ) as reported by the instrument",
            },
            dims=(BaseNetCDF.nc_sg_data_info,),
        ),
        "eng_rbr_salnity": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_salinity",
                "units": "PSU",
                "description": "Salinity as reported by the instrument",
            },
            dims=(BaseNetCDF.nc_sg_data_info,),
        ),
        "eng_rbr_conducTemp": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius",
                "description": "As reported by the instrument",
            },
            dims=(BaseNetCDF.nc_sg_data_info,),
        ),
        "eng_rbr_pressure": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_pressure",
                "units": "dbar",
                "description": "CTD reported pressure",
            },
            dims=(BaseNetCDF.nc_sg_data_info,),
        ),
        "eng_rbr_depth": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "positive": "down",
                "units": "m",
                "description": "Measured vertical distance below the surface",
            },
            dims=(BaseNetCDF.nc_sg_data_info,),
        ),
        # legato via truck, but ignored: with ignore_truck_legato set in
        # sg_calib_constants, remap_engfile_columns_netcdf() renames the truck
        # rbr_* columns to ignore_rbr_* so nothing processes them (e.g. a
        # scicon legato is the primary CTD). They're kept in the per-dive
        # netCDF for reference - without these entries MDP logged
        # "Unknown nc metadata"/"Unknown result variable ... dropped" errors
        # for every dive. No standard_name, so CF tools don't mistake them
        # for the glider's primary T/S; not included in mission profiles.
        **{
            f"eng_ignore_rbr_{col}": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "units": units,
                    "description": f"{desc} (truck legato - ignored for processing: ignore_truck_legato set)",
                },
                dims=(BaseNetCDF.nc_sg_data_info,),
            )
            for col, units, desc in (
                ("conduc", "mS/cm", "Conductivity as reported by the instrument"),
                ("temp", "degrees_Celsius", "Temperature (in situ) as reported by the instrument"),
                ("conducTemp", "degrees_Celsius", "Conductivity cell temperature as reported by the instrument"),
                ("pressure", "dbar", "CTD reported pressure"),
            )
        },
        # legato via scicon
        "legato_time": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "legato time in GMT epoch format",
            },
            dims=(BaseNetCDF.nc_legato_data_info,),
        ),
        "legato_conduc": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_electrical_conductivity",
                "units": "mS/cm",
                "description": "Conductivity as reported by the instrument",
            },
            dims=(BaseNetCDF.nc_legato_data_info,),
        ),
        "legato_temp": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_temperature",
                "units": "degrees_Celsius",
                "description": "Temperature (in situ) as reported by the instrument",
            },
            dims=(BaseNetCDF.nc_legato_data_info,),
        ),
        "legato_salinity": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_salinity",
                "units": "PSU",
                "description": "Salinity as reported by the instrument",
            },
            dims=(BaseNetCDF.nc_legato_data_info,),
        ),
        "legato_conducTemp": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius",
                "description": "As reported by the instrument",
            },
            dims=(BaseNetCDF.nc_legato_data_info,),
        ),
        "legato_pressure": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_pressure",
                "units": "dbar",
                "description": "CTD reported pressure",
            },
            dims=(BaseNetCDF.nc_legato_data_info,),
        ),
        "legato_depth": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "positive": "down",
                "units": "m",
                "description": "Measured vertical distance below the surface",
            },
            dims=(BaseNetCDF.nc_legato_data_info,),
        ),
    }
    meta_data_adds |= Utils2.add_scicon_stats("legato")
    init_dict[module_name] = {"netcdf_metadata_adds": meta_data_adds}

    return 0


# pylint: disable=unused-argument
def remap_engfile_columns_netcdf(
    base_opts: BaseOpts.BaseOptions,
    module: str,
    calib_constants: dict,
    column_names: list[str] | None = None,
) -> int:
    """Remaps column headers from older .eng files to the current names for netCDF output.

    Called from MakeDiveProfiles.py.

    Args:
        base_opts: Options object.
        module: The extension's module name.
        calib_constants: The calibration constants.
        column_names: The eng file's column names (renamed in place).

    Returns:
        0 - match found and processed
        1 - no match found
    """
    replace_dict = {
        "legatoPoll_time": "legato_time",
        "legatoPoll_conduc": "legato_conduc",
        "legatoPoll_temp": "legato_temp",
        "legatoPoll_salinity": "legato_salinity",
        "legatoPoll_pressure": "legato_pressure",
        "legatoPoll_depth": "legato_depth",
        "legatoPoll_conducTemp": "legato_conducTemp",
        "legatoFast_time": "legato_time",
        "legatoFast_conduc": "legato_conduc",
        "legatoFast_temp": "legato_temp",
        "legatoFast_salinity": "legato_salinity",
        "legatoFast_pressure": "legato_pressure",
        "legatoFast_depth": "legato_depth",
        "legatoFast_conducTemp": "legato_conducTemp",
        "legatoPollSUNA_time": "legato_time",
        "legatoPollSUNA_conduc": "legato_conduc",
        "legatoPollSUNA_temp": "legato_temp",
        "legatoPollSUNA_salinity": "legato_salinity",
        "legatoPollSUNA_pressure": "legato_pressure",
        "legatoPollSUNA_depth": "legato_depth",
        "legatoPollSUNA_conducTemp": "legato_conducTemp",
        "legatoPollv4_time": "legato_time",
        "legatoPollv4_conduc": "legato_conduc",
        "legatoPollv4_temp": "legato_temp",
        "legatoPollv4_salinity": "legato_salinity",
        "legatoPollv4_pressure": "legato_pressure",
        "legatoPollv4_depth": "legato_depth",
        "legatoPollv4_conducTemp": "legato_conducTemp",
        "rbr": "legato",
    }
    if (
        "ignore_truck_legato" in calib_constants
        and calib_constants["ignore_truck_legato"]
    ):
        for vval in ["rbr_pressure", "rbr_conduc", "rbr_conducTemp", "rbr_temp"]:
            replace_dict[vval] = f"ignore_{vval}"

    return Utils.remap_column_names(replace_dict, column_names)


instruments_d = {
    "legatoFast": "legato",
    "legatoPoll": "legato",
    "legatoPollSUNA": "legato",
    "legatoPollv4": "legato",
    "rbr": "legato",
}


def remap_instrument_names(
    base_opts: BaseOpts.BaseOptions,
    module: str,
    current_names: list[str] | None = None,
) -> int:
    """Given a list of instrument names, map into the canonical names.

    Args:
        base_opts: Options object.
        module: The extension's module name.
        current_names: The instrument names (renamed in place).

    Returns:
        -1 - error in processing
         0 - data found and processed
         1 - no appropriate data found

    """
    if current_names is None:
        log_error(
            "Missing arguments for legato remap_instrument_names - version mismatch?"
        )
        return -1

    ret_val = 1

    for oldname in current_names:
        for k, v in instruments_d.items():
            if oldname == k:
                current_names[current_names.index(oldname)] = v
                ret_val = 0
    return ret_val


def asc2eng(
    base_opts: BaseOpts.BaseOptions,
    module_name: str,
    datafile: DataFiles.DataFile | None = None,
) -> int:
    """Converts the sensor's columns in the dive's data file to engineering units.

    Returns:
        -1 - error in processing
         0 - success (data found and processed)
         1 - no data found to process

    Args:
        base_opts: Options object.
        module_name: The extension's module name.
        datafile: The dive's data file (updated).
    """
    if datafile is None:
        log_error("No datafile supplied for asc2eng conversion - version mismatch?")
        return -1

    ret_val = 1

    sealevel = None
    if "rbr.pressure" in datafile.columns:
        if "legato_sealevel" not in datafile.calib_consts:
            log_error(
                "Missing legato_sealevel in sg_calib_constants - assuming 10082",
                alert="MISSING_SEALEVEL",
            )
            sealevel = 10082.0
            # If you get here reprocessing old missions, the old hardcoded values was 10082.0
        else:
            sealevel = datafile.calib_consts["legato_sealevel"]

    for asc_col_name, eng_col_name, scale, offset in (
        ("rbr.conduc", "rbr_conduc", 10000.0, 0.0),
        ("rbr.conducTemp", "rbr_conducTemp", 10000.0, 0.0),
        ("rbr.temp", "rbr_temp", 10000.0, 0.0),
        ("rbr.salinity", "rbr_salinity", 1000.0, 0.0),
        ("rbr.pressure", "rbr_pressure", 1000.0, sealevel),
        ("rbr.depth", "rbr_depth", 1000.0, 0.0),
    ):
        column = datafile.remove_col(asc_col_name)
        if column is not None:
            datafile.eng_cols.append(eng_col_name)
            datafile.eng_dict[eng_col_name] = (column - offset) / scale
            ret_val = 0

    return ret_val
