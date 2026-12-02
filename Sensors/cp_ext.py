#! /usr/bin/env python
# -*- python-fmt -*-

##
## Copyright (c) 2010, 2011, 2012, 2013, 2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023, 2025, 2026, 2026 by University of Washington.  All rights reserved.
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

"""Current Profiles (ADCP)  basestation sensor extension."""

import os
import pathlib
import shutil
import typing

from scipy.io import loadmat

import BaseNetCDF
import Utils
from BaseLog import log_debug, log_error, log_info
from NcVarMeta import NcVarMeta

if typing.TYPE_CHECKING:
    import BaseOpts
    import FileMgr

# Globals
cp_prefix = "cp"

nc_cp_data_info = "cp_data_info"
nc_cp_cell_info = "cp_cell_info"


def init_logger(module_name: str, init_dict: dict | None = None) -> int:
    """Registers the logger's settings.

    Args:
        module_name: The extension's module name.
        init_dict: Updated with this logger's settings.

    Returns:
        -1 - error in processing
        0 - success (data found and processed)
    """
    log_debug(f"module_name:{module_name}")

    if init_dict is None:
        log_error("No datafile supplied for init_loggers - version mismatch?")
        return -1

    BaseNetCDF.register_sensor_dim_info(
        nc_cp_data_info, "cp_data_point", None, True, None
    )
    BaseNetCDF.register_sensor_dim_info(
        nc_cp_cell_info, "cp_cell_data_point", None, True, None
    )

    init_dict[module_name] = {
        "logger_prefix": cp_prefix,
        "eng_file_reader": eng_file_reader,
        "known_files": ["NCP_GO"],
        "known_mailer_tags": ["mat", "ad2cp"],
        "netcdf_metadata_adds": {
            "log_CP_RECORDABOVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Depth above above which data is recorded",
                    "units": "meters",
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_CP_PROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which part of the dive to record data for - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_CP_XMITPROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which profile to transmit back to the basestation - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_CP_UPLOADMAX": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Max size of file to upload"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_CP_FREE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Free diskspace on CP, in bytes"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_CP_STARTS": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Number of times instrument was started"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_CP_NDIVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Instrumet active every nth dive"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "cp_pressure": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "standard_name": "sea_water_pressure",
                    "units": "dbar",
                    "description": "Pressure as reported by the CP",
                },
                dims=(nc_cp_data_info,),
            ),
            "cp_heading": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"standard_name": "heading", "units": "degrees", "description": " "},
                dims=(nc_cp_data_info,),
            ),
            "cp_pitch": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"standard_name": "pitch", "units": "degrees", "description": " "},
                dims=(nc_cp_data_info,),
            ),
            "cp_roll": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"standard_name": "roll", "units": "degrees", "description": " "},
                dims=(nc_cp_data_info,),
            ),
            "cp_temperature": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "standard_name": "sea_water_temperature",
                    "units": "degrees_Celsius",
                    "description": "Termperature as reported by the CP",
                },
                dims=(nc_cp_data_info,),
            ),
            "cp_magX": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"units": "counts", "description": "Magnetometer X"},
                dims=(nc_cp_data_info,),
            ),
            "cp_magY": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"units": "counts", "description": "Magnetometer Y"},
                dims=(nc_cp_data_info,),
            ),
            "cp_magZ": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"units": "counts", "description": "Magnetometer Z"},
                dims=(nc_cp_data_info,),
            ),
            "cp_time": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "standard_name": "time",
                    "units": "seconds since 1970-1-1 00:00:00",
                    "description": "CP time in GMT epoch format",
                },
                dims=(nc_cp_data_info,),
            ),
            "cp_velX": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"units": "???", "description": "Velocity along X-axis"},
                dims=(nc_cp_data_info, nc_cp_cell_info),
            ),
            "cp_velY": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"units": "???", "description": "Velocity along Y-axis"},
                dims=(nc_cp_data_info, nc_cp_cell_info),
            ),
            "cp_velZ": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"units": "???", "description": "Velocity along Z-azis"},
                dims=(nc_cp_data_info, nc_cp_cell_info),
            ),
            "cp_blanking": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Blanking distance", "units": "cm"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "cp_cellSize": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Size of cells", "units": "mm"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "cp_coordinateSystem": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Coordinate system for velocity"},
                dims=BaseNetCDF.nc_scalar,
            ),
        },
    }

    return 0


# pylint: disable=unused-argument
def process_data_files(
    base_opts: BaseOpts.BaseOptions,
    modules_name: str,
    calib_consts: dict,
    fc: FileMgr.FileCode,
    processed_logger_eng_files: list[pathlib.Path],
    processed_logger_other_files: list[pathlib.Path],
) -> int:
    """Processes the logger's uploaded data files.

    Args:
        base_opts: Options object.
        modules_name: The extension's module name.
        calib_consts: The calibration constants.
        fc: The file code of the logger file.
        processed_logger_eng_files: Updated with the eng files made.
        processed_logger_other_files: Updated with the other files made.

    Returns:
        0 - success
        1 - failure
    """
    log_info(f"Processing {fc.full_filename()} to {fc.mk_base_engfile_name()}")
    if fc.is_down_data() or fc.is_up_data():
        # The uploaded file in this case is an actual Nortek file.
        # Copy to the correct extension
        ad2cpfile = fc.mk_base_engfile_name().with_suffix(".ad2cp")
        shutil.copy(fc.full_filename(), ad2cpfile)
        processed_logger_other_files.append(pathlib.Path(ad2cpfile))

        # Run the convertor to create a .mat file
        convertor = base_opts.basestation_directory / "Sensors" / "ad2cpMAT"
        if not convertor.is_file():
            log_error(
                f"Convertor {convertor} does not exits - not processing {fc.full_filename()}"
            )
            return 1
        if not os.access(convertor, os.X_OK):
            log_error(
                f"Convertor ({convertor}) is not marked as executable - not processing {fc.full_filename()}"
            )
            return 1

        matfile = fc.mk_base_engfile_name().with_suffix(".mat")

        cmdline = f"{convertor} {fc.full_filename()} {matfile}"
        log_info(f"Running {cmdline}")
        try:
            sts, _ = Utils.run_cmd_shell(cmdline)
        except Exception:
            log_error(f"Error running {cmdline}", "exc")
            return 1

        if sts:
            log_error(f"Error running {cmdline} - exit status {sts}")
            return 1

        shutil.copy(matfile, fc.mk_base_engfile_name())
        processed_logger_eng_files.append(fc.mk_base_engfile_name())
        processed_logger_other_files.append(pathlib.Path(matfile))
    return 0


# pylint: disable=unused-argument
def eng_file_reader(
    eng_files: list[dict],
    nc_info_d: dict,
    calib_consts: dict,
) -> tuple[list, dict]:
    """Reads the eng files for adcp instruments.

    Args:
        eng_files: The eng files of one class (dicts with file_name, cast, ...).
        nc_info_d: The netCDF dimension info.
        calib_consts: The calibration constants.

    Returns:
        ret_list - list of (variable,data) tuples
        netcdf_dict - dictionary of optional netcdf variable additions

    """
    netcdf_dict = {}
    ret_list = []

    for fn in eng_files:
        # cast = fn["cast"]
        filename = fn["file_name"]

        try:
            mf = loadmat(filename)
        except Exception:
            log_error(f"Unable to load {filename}", "exc")
            continue

        for sv_name in ("blanking", "cellSize", "coordinateSystem"):
            nc_var_name = f"cp_{sv_name}"
            if sv_name not in mf:
                log_info(
                    f"No variable named {sv_name} in {filename} - skipping add to netcdf"
                )
                continue
            ret_list.append((nc_var_name, float(mf[sv_name][0][0])))

        for col_name in (
            "time",
            "pressure",
            "pitch",
            "roll",
            "heading",
            "temperature",
            "magX",
            "magY",
            "magZ",
        ):
            nc_var_name = f"cp_{col_name}"
            if col_name not in mf:
                log_info(
                    f"No column named {col_name} in {filename} - skipping add to netcdf"
                )
                continue
            ret_list.append((nc_var_name, mf[col_name][:, 0]))
            # if nc_var_name not in BaseNetCDF.nc_var_metadata:
            #    log_info(f"Metadata for data {nc_var_name} was not pre-declared")
            #    # Since it is raw data and load_dive_profile_data() will create this info
            #    # as well, we let MMT and MMP handle it
            #    netcdf_dict[nc_var_name] = BaseNetCDF.form_nc_metadata(
            #        None, False, "d", {}, (BaseNetCDF.nc_eng_file_mdp_info,)
            #    )

        for col_name in ("velX", "velY", "velZ"):
            nc_var_name = f"cp_{col_name}"
            if col_name not in mf:
                log_info(
                    f"No column named {col_name} in {filename} - skipping add to netcdf"
                )
                continue
            data = mf[col_name].transpose()
            ret_list.append((nc_var_name, data))
            BaseNetCDF.assign_dim_info_size(nc_info_d, nc_cp_cell_info, data.shape[1])
            # if nc_var_name not in BaseNetCDF.nc_var_metadata:
            #     log_info(f"Metadata for data {nc_var_name} was not pre-declared")
            #     # Since it is raw data and load_dive_profile_data() will create this info
            #     # as well, we let MMT and MMP handle it
            #     netcdf_dict[nc_var_name] = BaseNetCDF.form_nc_metadata(
            #         None, False, "d", {}, (BaseNetCDF.nc_eng_file_mdp_info,)
            #     )

            # Assign the cell size here

            # assign_dim_info_size(nc_info_d,"%s_row_info" % nc_var_name,spectra.shape[0]) # rows

    return ret_list, netcdf_dict
