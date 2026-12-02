#! /usr/bin/env python
# -*- python-fmt -*-

##
## Copyright (c) 2023, 2026 by University of Washington.  All rights reserved.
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


"""MicroRiderG basestation sensor extension."""

import pathlib
import shutil
import typing

import numpy as np
from q2netcdf.q2netcdf import loadQfile

import BaseNetCDF
import LogFile
from BaseLog import log_debug, log_error, log_info
from NcVarMeta import NcVarMeta

if typing.TYPE_CHECKING:
    import BaseOpts
    import FileMgr


def init_logger(module_name: str, init_dict: dict | None = None) -> int:
    """Registers the logger's settings.

    Returns:
        -1 - error in processing
         0 - success (data found and processed)

    Args:
        module_name: The extension's module name.
        init_dict: Updated with this logger's settings.
    """
    if init_dict is None:
        log_error("No datafile supplied for init_dict - version mismatch?")
        return -1

    nc_microriderg_time_info = "microriderg_time_info"
    nc_microriderg_freq_info = "microriderg_freq_info"
    nc_microriderg_despike_info = "microriderg_despike_info"
    nc_microriderg_ftime_info = "microriderg_ftime_info"

    BaseNetCDF.register_sensor_dim_info(
        nc_microriderg_time_info,
        "microriderg_time_point",
        None,
        True,
        None,
    )
    BaseNetCDF.register_sensor_dim_info(
        nc_microriderg_freq_info,
        "microriderg_freq_point",
        None,
        True,
        None,
    )
    BaseNetCDF.register_sensor_dim_info(
        nc_microriderg_despike_info,
        "microriderg_despike_point",
        None,
        True,
        None,
    )
    BaseNetCDF.register_sensor_dim_info(
        nc_microriderg_ftime_info,
        "microriderg_ftime_point",
        None,
        True,
        None,
    )
    LogFile.add_to_table_vars("$MR_0", "$MR_0_HEAD", ("msg",))
    # results are computed in MDP
    init_dict[module_name] = {
        "logger_prefix": "mr",
        "eng_file_reader": eng_file_reader,
        "netcdf_metadata_adds": {
            "microriderg": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="c",
                attributes={
                    "long_name": "MicroRider-G",
                    # "nodc_name": "thermosalinograph",
                    # "make_model": "RBR Legato",
                },
                dims=BaseNetCDF.nc_scalar,
            ),  # always scalar
            "log_MR_0__msg": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="c",
                attributes={"description": "odas stats"},
                dims=("log_MR_0_info",),
            ),
            "log_MR_RECORDABOVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Depth above above which data is recorded",
                    "units": "meters",
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_MR_PROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which part of the dive to record data for - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_MR_XMITPROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which profile to transmit snippet file back to the basestation - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            # "log_MR_INTERVAL": [
            #     False,
            #     "d",
            #     {"description": "Sampling rate (seconds)"},
            #     BaseNetCDF.nc_scalar,
            # ],
            "log_MR_UPLOADMAX": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Max upload size (bytes)"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_MR_STARTS": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Numbers of times started"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_MR_NDIVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Dive multiplier"},
                dims=BaseNetCDF.nc_scalar,
            ),
            #
            "microriderg_time": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "standard_name": "time",
                    "units": "seconds since 1970-1-1 00:00:00",
                    "description": "Sample time in GMT epoch format",
                },
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_ftime": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "standard_name": "time",
                    "units": "seconds since 1970-1-1 00:00:00",
                    "description": "Sample time in GMT epoch format",
                },
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_despike": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_despike_info,),
            ),
            "microriderg_freq": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_freq_info,),
            ),
            #
            "microriderg_t1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "standard_name": "time",
                    "units": "seconds since 1970-1-1 00:00:00",
                },
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_record": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_error": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_CI_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_T_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_MAD_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_diagnostic_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_K_max_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_FM_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_speed": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_T_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_e_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_sh_passes_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_var_res_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_CI_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_pressure": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_MAD_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_Incl_Y": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_e_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_var_res_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_K_max_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_Incl_X": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_diagnostic_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_sh_passes_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_visc": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_sh_fraction_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_sh_fraction_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_FM_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info,),
            ),
            "microriderg_shear_gfd_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info, nc_microriderg_freq_info),
            ),
            "microriderg_gradT_gfd_1": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info, nc_microriderg_freq_info),
            ),
            "microriderg_gradT_gfd_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info, nc_microriderg_freq_info),
            ),
            "microriderg_shear_gfd_2": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_time_info, nc_microriderg_freq_info),
            ),
            "microriderg_fileVersion": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_hp_cut": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_ucond_despiking": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info, nc_microriderg_despike_info),
            ),
            "microriderg_overlap": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_fit_order": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_band_averaging": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_q": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_tau": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_num_frequency": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_scalar_processing": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_order": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_file": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_fp07_response": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_inertial_sr": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_diss_length": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_algorithm": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_goodman_spectra": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_shear_despiking": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info, nc_microriderg_despike_info),
            ),
            "microriderg_aoa": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_f_aa": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_goodman_length": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_scalar_spectra_ref": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_Nv": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_instrument": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
            "microriderg_fft_length": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=(nc_microriderg_ftime_info,),
            ),
        },
    }

    return 1


# pylint: disable=unused-argument
def process_data_files(
    base_opts: BaseOpts.BaseOptions,
    module_name: str,
    calib_consts: dict,
    fc: FileMgr.FileCode,
    processed_logger_eng_files: list[pathlib.Path],
    processed_logger_other_files: list[pathlib.Path],
) -> int:
    """Processes the logger's uploaded data files.

    Args:
        base_opts: Options object.
        module_name: The extension's module name.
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
        # Copy to the correct extension
        eng_file = fc.mk_base_engfile_name()
        shutil.copy(fc.full_filename(), eng_file)
        processed_logger_other_files.append(eng_file)
        return 0
    else:
        # These should be non-existent
        log_error(
            "Don't know how to deal with MicroRiderG file (%s)" % fc.full_filename()
        )
        return 1


def eng_file_reader(
    eng_files: list[dict],
    nc_info_d: dict,
    calib_consts: dict,
) -> tuple[list, dict]:
    """Reads the eng files.

    Args:
        eng_files: The eng files of one class (dicts with file_name, cast, ...).
        nc_info_d: The netCDF dimension info.
        calib_consts: The calibration constants.

    Returns:
        (list of (variable, data) tuples, {}).
    """
    ret_list = []

    # Make sure these are in order (a, c, b, d)
    accums = {}
    for ef in eng_files:
        eng_filename = ef["file_name"]
        ds = loadQfile(eng_filename)
        if ds is None:
            log_error(f"Could not open {eng_filename}")
            continue
        # variables is both vars and coords
        for var_name, da in ds.variables.items():
            # Drop these - not set up to handle arrays of strings
            if var_name in (
                "file",
                "fp07",
                "fp07_response",
                "algorithm",
                "scalar",
                "instrument",
                "response",
                "scalar_spectra_ref",
            ):
                continue
            # Deal with time type
            if np.issubdtype(da.dtype, np.datetime64) or np.issubdtype(
                da.dtype, np.timedelta64
            ):
                val = da.to_numpy().astype(float) / 1e9
            else:
                val = da.to_numpy()

            if var_name not in accums:
                accums[var_name] = val
            else:
                if var_name in ("freq", "despike"):
                    # These coord vectors do not accumulate over multiple profiles
                    continue
                if len(da.dims) == 1:
                    # These are actually MxN over multiple profiles
                    if var_name in ("ucond_despiking", "shear_despiking"):
                        accums[var_name] = np.vstack((accums[var_name], val))
                    else:
                        accums[var_name] = np.hstack((accums[var_name], val))
                else:
                    # Multi-dim
                    accums[var_name] = np.vstack((accums[var_name], val))

    for key, val in accums.items():
        log_debug(f"{key}:{val.shape}")
        ret_list.append((f"microriderg_{key}", val))

    return (ret_list, {})
