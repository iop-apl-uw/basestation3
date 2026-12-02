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

"""suna basestation sensor extension."""

import BaseNetCDF
import Utils2
from BaseLog import log_error
from NcVarMeta import NcVarMeta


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

    data_info = "suna_data_info"

    BaseNetCDF.register_sensor_dim_info(
        data_info,
        "suna_data_point",
        "suna_time",
        True,
        "suna",
    )

    meta_data_adds = {
        "suna": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "long_name": "Seabird Deep SUNA",
                "make_model": "SUNA Nitrate Sensor",
            },
            dims=BaseNetCDF.nc_scalar,
        ),  # always scalar
        "suna_time": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "legato time in GMT epoch format",
            },
            dims=(data_info,),
        ),
        "suna_nitrate": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "mole_concentration_of_nitrate_in_sea_water",
                "units": "mmol m-3",
                "description": "Concentration of nitrate (in situ) as reported by the instrument",
            },
            dims=(data_info,),
        ),
        "suna_sample_counter": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "", "description": "Sample number"},
            dims=(data_info,),
        ),
        "suna_power_cycle_counter": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "", "description": "Number of power cycles since last reset"},
            dims=(data_info,),
        ),
        "suna_error_counter": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "", "description": "Number of errors since last reset"},
            dims=(data_info,),
        ),
        "suna_int_temp": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "degrees_Celsius", "description": "Internal temperature of SUNA"},
            dims=(data_info,),
        ),
        "suna_int_humidity": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "percent", "description": "Internal relative humidity"},
            dims=(data_info,),
        ),
        "suna_supply_V": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "Volts", "description": "Supply voltage"},
            dims=(data_info,),
        ),
        "suna_supply_I": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "Amps", "description": "Supply current"},
            dims=(data_info,),
        ),
        "suna_ref_detector_mean": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "counts", "description": "Mean of reference detector"},
            dims=(data_info,),
        ),
        "suna_ref_detector_std": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "units": "counts",
                "description": "Standard deviation of reference detector",
            },
            dims=(data_info,),
        ),
        "suna_dark_spectrum_mean": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "counts", "description": "Mean of dark spectrum"},
            dims=(data_info,),
        ),
        "suna_dark_spectrum_std": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "counts", "description": "Standard deviation of dark spectrum"},
            dims=(data_info,),
        ),
        "suna_absorbance_fit_residual_rms": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "", "description": "Absorbance fit residual rms"},
            dims=(data_info,),
        ),
        "suna_output_pixel_begin": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "", "description": "Index of first channel of output spectrum"},
            dims=(data_info,),
        ),
        "suna_output_pixel_end": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "", "description": "Index of last channel of output spectrum"},
            dims=(data_info,),
        ),
        "suna_seawater_dark": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "counts", "description": "Mean of Channels 1 to 5"},
            dims=(data_info,),
        ),
    }
    meta_data_adds |= Utils2.add_scicon_stats("suna")
    init_dict[module_name] = {"netcdf_metadata_adds": meta_data_adds}

    return 0
