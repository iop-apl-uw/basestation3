#! /usr/bin/env python
# -*- python-fmt -*-

##
## Copyright (c) 2023 by University of Washington.  All rights reserved.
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


"""RBR Legato logdev basestation sensor extension."""
import enum
import pathlib
import struct
import typing

import BaseNetCDF
import Utils
from BaseLog import log_error, log_warning
from NcVarMeta import NcVarMeta

if typing.TYPE_CHECKING:
    import BaseOpts
    import FileMgr

# channel			flag
# -----------------------------------
# conductivity      0x01        1
# temperature       0x02        2
# pressure          0x04        4
# sea pressure      0x08        8
# depth             0x10        16
# salinity          0x20        32
# counts            0x40        64
# cond cell temp    0x80       128


# pylint: disable=invalid-name
class legato_bits(enum.IntEnum):
    """Bitfields defining what is in the payload.

    Time is implicitly column 0.
    """

    conduc = 0x1
    temp = 0x2
    pressure = 0x4
    sea_pressure = 0x8
    depth = 0x10
    salinity = 0x20
    counts = 0x40
    conducTemp = 0x80


legato_default_config = legato_bits.conduc + legato_bits.temp + legato_bits.pressure


def init_logger(module_name: str, init_dict: dict | None = None) -> int:
    """Registers the logger's settings.

    Returns:
        -1 - error in processing
         0 - success (data found and processed)

    Args:
        module_name: The extension's module name.
        init_dict: Updated with this logger's settings.
    """
    # log_info("in rbr init_logger")
    if init_dict is None:
        log_error("No datafile supplied for init_loggers - version mismatch?")
        return -1

    # Already provided by legato_ext.py

    # BaseNetCDF.register_sensor_dim_info(
    #     BaseNetCDF.nc_legato_data_info,
    #     "legato_data_point",
    #     "legato_time",
    #     True,
    #     "legato",
    # )
    # results are computed in MDP
    init_dict[module_name] = {
        "logger_prefix": "rb",
        "is_profile_ct": True,
        "eng_file_reader": eng_file_reader,
        "netcdf_metadata_adds": {
            "legato": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="c",
                attributes={
                    "long_name": "RBR Legato",
                    "nodc_name": "thermosalinograph",
                    "make_model": "RBR Legato",
                },
                dims=BaseNetCDF.nc_scalar,
            ),  # always scalar
            f"{BaseNetCDF.nc_sg_cal_prefix}legato_sealevel": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Assumed value pressure reading at sealevel",
                    "units": "dbar * 1000",
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            f"{BaseNetCDF.nc_sg_cal_prefix}legato_config": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Bitfield describing the legato configuration when run as a logdev",
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RB_RECORDABOVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Depth above above which data is recorded",
                    "units": "meters",
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RB_PROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which part of the dive to record data for - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RB_XMITPROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which profile to transmit snippet file back to the basestation - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RB_INTERVAL": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Sampling rate (seconds)"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RB_UPLOADMAX": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Max upload size (bytes)"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RB_STARTS": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Numbers of times started"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RB_NDIVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Dive multiplier"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "legato_time": NcVarMeta(
                include_in_mission_profile=True,
                nc_data_type="d",
                attributes={
                    "standard_name": "time",
                    "units": "seconds since 1970-1-1 00:00:00",
                    "description": "CTD sample time in GMT epoch format",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_conductivity": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "sea_water_electrical_conductivity",
                    "units": "mS/cm",
                    "description": "CTD reported conductivity",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_temperature": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "sea_water_temperature",
                    "units": "degrees_Celsius",
                    "description": "CTD reported temperature",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_pressure": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "pressure",
                    "units": "dbar",
                    "description": "CTD reported pressure",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_sea_pressure": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "sea_water_pressure",
                    "units": "dbar",
                    "description": "CTD reported sea pressure",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_depth": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "depth",
                    "units": "meters",
                    "description": "CTD reported depth",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_salinity": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "salinity",
                    "units": "PSU",
                    "description": "CTD calculated salinity",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_counts": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "counts",
                    "units": "counts",
                    "description": "CTD reported counts",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
            ),
            "legato_cond_cell_temp": NcVarMeta(
                include_in_mission_profile="f",
                nc_data_type="d",
                attributes={
                    "standard_name": "cond_cell_temp",
                    "units": "dbar",
                    "description": "CTD cell temperature",
                },
                dims=(BaseNetCDF.nc_legato_data_info,),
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
    if fc.is_down_data() or fc.is_up_data():
        if "legato_sealevel" not in calib_consts:
            log_error("Missing legato_sealevel in sg_calib_constants - bailing out")
            return 1
        else:
            sealevel = calib_consts["legato_sealevel"] / 1000.0

        if "legato_config" not in calib_consts:
            log_warning("No legato_config found in sg_calib constants - using default")
        else:
            try:
                legato_config = int(calib_consts["legato_config"])
            except ValueError:
                log_error("Bad value for legato_config - using default", "exc")

        if legato_config > [ii.value for ii in legato_bits][-1] << 1:
            log_warning(
                f"Legato config {legato_config} too large - use {legato_default_config}"
            )

        datfile = pathlib.Path(fc.full_filename()).open("rb")
        engfile = fc.mk_base_engfile_name().open("w")

        engfile.write("%columns: legato.time")
        for ii in legato_bits:
            if legato_config & ii.value:
                engfile.write(f",legato.{ii.name}")

        engfile.write("\n%data:\n")

        while 1:
            legato_time = datfile.read(8)
            if len(legato_time) < 8:
                break
            legato_time = (
                struct.unpack("l", legato_time)[0] / 1000
            )  # convert to seconds
            engfile.write(f"{legato_time}")
            for ii in legato_bits:
                if legato_config & ii.value:
                    val = datfile.read(4)
                    if len(val) < 4:
                        break
                    val = struct.unpack("<f", val)[0]
                    if ii.name == "pressure":
                        val -= sealevel
                    engfile.write(f" {val:f}")
            engfile.write("\n")

        datfile.close()
        engfile.close()

        processed_logger_eng_files.append(fc.mk_base_engfile_name())
        return 0
    else:
        # These should be non-existent
        log_error("Don't know how to deal with RBR file (%s)" % fc.full_filename())
        return 1


# pytlint: disable=unused-argument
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
        (list of (variable, data) tuples, {}); ([], {}) for more than one file (down and up stitching
        isn't supported).
    """
    if len(eng_files) > 1:
        log_error("Does not support down and up profile stiching")
        return ([], {})

    ret_list = []
    fn = eng_files[0]

    ef = Utils.read_eng_file(fn["file_name"])
    if not ef:
        log_error("Could not read %s - not using in profile" % fn["file_name"])
        return ([], {})

    for key, val in ef["data"].items():
        ret_list.append((key.replace(".", "_"), val))

    return (ret_list, {})
