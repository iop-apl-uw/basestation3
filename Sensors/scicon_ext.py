#! /usr/bin/env python
# -*- python-fmt -*-

##
## Copyright (c) 2024, 2025, 2026 by University of Washington.  All rights reserved.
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

"""SCICON basestation sensor extension."""

import collections
import contextlib
import os
import pathlib
import re
import shutil
import typing

import numpy as np
import numpy.typing as npt
from scipy.io import loadmat

import BaseNetCDF
import DataFiles
import FileMgr
import Sensors
import Utils
from BaseLog import log_debug, log_error, log_info, log_warning
from CalibConst import getSGCalibrationConstants
from NcVarMeta import NcVarMeta

if typing.TYPE_CHECKING:
    import BaseOpts

# Globals
scicon_prefix = "sc"
nc_depth_data_info = "depth_data_info"  # scicon pressure data from the glider
nc_auxcompass_data_info = "auxCompass_data_info"  # scicon
nc_auxb_data_info = "auxB_data_info"  # scicon

# adcp on the scicon
ad2cp_base = "ad2cp"
nc_ad2cp_data_info = "%s_data_info" % ad2cp_base
nc_ad2cp_data_dim = "%s_data_data_point" % ad2cp_base
nc_ad2cp_cell_info = "%s_cell_info" % ad2cp_base
nc_ad2cp_cell_dim = "%s_cell_data_point" % ad2cp_base

ad2cp_single_dim = (
    "time",
    "pressure",
    "pitch",
    "roll",
    "heading",
    "temperature",
    "battery",
)
ad2cp_multi_dim = ("velX", "velY", "velZ")
ad2cp_single_value = ("blanking", "cellSize", "soundspeed", "coordinateSystem")

# Tuples
data_file_metadata = collections.namedtuple(
    "data_file_metadata",
    [
        "start_time",
        "stop_time",
        "samples",
        "instrument",
        "columns",
        "scale_off",
        "container",
        "comment",
        "sealevel",
    ],
)
instrument_type = collections.namedtuple(
    "instrument_type", ["instr_instance", "instr_class"]
)
scale_off_type = collections.namedtuple("scale_off_type", ["scale", "offset"])


def process_adcp_dat(
    base_opts: BaseOpts.BaseOptions,
    scicon_file: pathlib.Path,
    scicon_eng_file: str,
    processed_logger_eng_files: list[pathlib.Path],
    processed_logger_other_files: list[pathlib.Path],
) -> int:
    """Converts a scicon adcp .dat file to a .mat file and an eng file.

    Args:
        base_opts: Options object.
        scicon_file: The adcp .dat file.
        scicon_eng_file: The eng file to make.
        processed_logger_eng_files: Updated with the eng files made.
        processed_logger_other_files: Updated with the other files made.

    Returns:
        0 - success
        1 - failure
    """
    matfile = scicon_eng_file.replace(".eng", ".mat")
    # Run the convertor
    convertor = base_opts.basestation_directory / "Sensors" / base_opts.sc2mat_convertor
    if not convertor.is_file():
        log_error(
            "Convertor %s does not exit - not processing %s" % (convertor, scicon_file)
        )
        return 1
    if not os.access(convertor, os.X_OK):
        log_error(
            "Convertor (%s) is not marked as executable - not processing %s"
            % (convertor, scicon_file)
        )
        return 1

    cmdline = "%s %s %s" % (convertor, scicon_file, matfile)
    log_info("Running %s" % cmdline)
    try:
        (sts, fo) = Utils.run_cmd_shell(cmdline, timeout=10)
    except Exception:
        log_error("Error running %s" % cmdline, "exc")
        return 1

    if fo is not None:
        for f in fo:
            log_info(f.decode().rstrip())
        fo.close()

    if sts is None:
        log_error(
            "Error running %s - timeout" % cmdline, "exc", alert="CONVERSION_TIMEOUT"
        )
        return 1

    if sts:
        log_error("Error running %s - exit status %d" % (cmdline, sts))
        return 1

    shutil.copy(matfile, scicon_eng_file)
    processed_logger_eng_files.append(pathlib.Path(scicon_eng_file))
    processed_logger_other_files.append(pathlib.Path(matfile))
    return 0


# pylint: disable=unused-argument
def process_camfb_dat(
    base_opts: BaseOpts.BaseOptions,
    scicon_file: pathlib.Path,
    scicon_eng_file: str,
    processed_logger_eng_files: list[pathlib.Path],
    processed_logger_other_files: list[pathlib.Path],
) -> int:
    """Processes camfb data files.

    Args:
        base_opts: Options object.
        scicon_file: The camfb .dat file.
        scicon_eng_file: The eng file name the outputs are named after.
        processed_logger_eng_files: Updated with the eng files made.
        processed_logger_other_files: Updated with the other files made.

    Returns:
        0 - success
        1 - failure
    """
    nemafile = scicon_eng_file.replace(".eng", ".nema")
    fi = pathlib.Path(scicon_file).open("r")
    fo = pathlib.Path(nemafile).open("w")
    line_num = 0
    start_time = None
    for ll in fi.readlines():
        line_num += 1
        if len(ll) < 2:
            continue
        if ll.startswith("% start:"):
            try:
                start_time = Utils.parse_time(ll.split(":", 1)[1], f_gps_rollover=True)
            except (ValueError, IndexError) as exception:
                # A header garbled in transmission
                log_error(
                    f"Problems parsing % start in {scicon_file} line {line_num} ({exception}) - skipping file"
                )
                fi.close()
                fo.close()
                return 1
            continue
        elif ll.startswith("%"):
            continue
        else:
            if start_time is None:
                log_error(f"No % start: line before the data in {scicon_file} - skipping file")
                fi.close()
                fo.close()
                return 1
            splits = ll.split(" ", 1)
            try:
                tt = start_time + float(splits[0].rstrip().lstrip()) / 1000.0
            except ValueError:
                log_error(f"Could not process {scicon_file} line {line_num} {ll}")
            else:
                fo.write("%.3f %s\n" % (tt, splits[1].rstrip()))

    processed_logger_other_files.append(pathlib.Path(nemafile))

    return 0


# pylint: disable=unused-argument
def process_ctx3_dat(
    base_opts: BaseOpts.BaseOptions,
    scicon_file: pathlib.Path,
    output_file: str,
    processed_logger_other_files: list[pathlib.Path],
) -> int:
    """Processes a ctx3 compressed data file.

    Args:
        base_opts: Options object.
        scicon_file: The ctx3.dat file.
        output_file: The decoded file to make.
        processed_logger_other_files: Updated with the other files made.

    Returns:
        0 - success
        1 - failure
    """
    # convertor = os.path.join(os.path.join(base_opts.basestation_directory, "Sensors"), "x3decode_ts")
    convertor = pathlib.Path("/usr/local/bin/x3decode_ts")
    if not convertor.is_file():
        log_error(
            "Convertor %s does not exits - not processing %s" % (convertor, scicon_file)
        )
        return 1
    if not os.access(convertor, os.X_OK):
        log_error(
            "Convertor (%s) is not marked as executable - not processing %s"
            % (convertor, scicon_file)
        )
        return 1

    cmdline = "%s -i %s -o %s" % (convertor, scicon_file, output_file)
    log_info("Running %s" % cmdline)
    try:
        (sts, _) = Utils.run_cmd_shell(cmdline, timeout=10)
    except Exception:
        log_error("Error running %s" % cmdline, "exc")
        return 1

    if sts is None:
        log_error(
            "Error running %s - timeout" % cmdline, "exc", alert="CONVERSION_TIMEOUT"
        )
        return 1

    if sts:
        log_error("Error running %s - exit status %d" % (cmdline, sts))
        return 1

    processed_logger_other_files.append(pathlib.Path(output_file))
    return 0


def init_logger(module_name: str, init_dict: dict | None = None) -> int:
    """Registers the logger's settings.

    Args:
        module_name: The extension's module name.
        init_dict: Updated with this logger's settings.

    Returns:
        -1 - error in processing
        0 - success (data found and processed)
    """
    if init_dict is None:
        log_error("No datafile supplied for init_loggers - version mismatch?")
        return -1

    BaseNetCDF.register_sensor_dim_info(
        nc_depth_data_info, "depth_data_point", "depth_time", True, None
    )

    BaseNetCDF.register_sensor_dim_info(
        nc_auxb_data_info, "auxB_data_point", "auxB_time", True, None
    )
    BaseNetCDF.register_sensor_dim_info(
        nc_auxcompass_data_info, "auxCompass_data_point", "auxCompass_time", True, None
    )

    BaseNetCDF.register_sensor_dim_info(
        nc_ad2cp_data_info, nc_ad2cp_data_dim, None, True, None
    )
    BaseNetCDF.register_sensor_dim_info(
        nc_ad2cp_cell_info, nc_ad2cp_cell_dim, None, True, None
    )

    scicon_metadata_adds = {
        "log_SC_RECORDABOVE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Depth above above which data is recorded",
                "units": "meters",
            },
            dims=BaseNetCDF.nc_scalar,
        ),
        "log_SC_PROFILE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Which part of the dive to record data for - 0 none, 1 dive, 2 climb, 3 both"
            },
            dims=BaseNetCDF.nc_scalar,
        ),
        "log_SC_XMITPROFILE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Which profile to transmit back to the basestation - 0 none, 1 dive, 2 climb, 3 both"
            },
            dims=BaseNetCDF.nc_scalar,
        ),
        "log_SC_FREEKB": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Free diskspace on Scicon, in kBytes"},
            dims=BaseNetCDF.nc_scalar,
        ),
        "log_SC_NDIVE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Dive multiplier for Scicon"},
            dims=BaseNetCDF.nc_scalar,
        ),
        "sg_cal_QC_high_freq_noise": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "The smoothing window width (in samples) for QC noise on scicon"
            },
            dims=BaseNetCDF.nc_scalar,
        ),
        # scicon supplies it's own pressure sensor readings
        # NOTE these are not presently included in MMT/MMP because their length isn't sg_np
        "depth_time": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Pressure sensor time in GMT epoch format",
            },
            dims=(nc_depth_data_info,),
        ),
        "depth_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "positive": "down",
                "units": "cm",
                "description": "Measured vertical distance below the surface",
            },
            dims=(nc_depth_data_info,),
        ),
        # adcp on scicon
        "ad2cp_pressure": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_pressure",
                "units": "dbar",
                "description": "Pressure as reported by the CP",
            },
            dims=(nc_ad2cp_data_info,),
        ),
        "ad2cp_heading": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"standard_name": "heading", "units": "degrees", "description": " "},
            dims=(nc_ad2cp_data_info,),
        ),
        "ad2cp_pitch": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"standard_name": "pitch", "units": "degrees", "description": " "},
            dims=(nc_ad2cp_data_info,),
        ),
        "ad2cp_roll": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"standard_name": "roll", "units": "degrees", "description": " "},
            dims=(nc_ad2cp_data_info,),
        ),
        "ad2cp_temperature": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_temperature",
                "units": "degrees_Celsius",
                "description": "Termperature as reported by the CP",
            },
            dims=(nc_ad2cp_data_info,),
        ),
        "ad2cp_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "CP time in GMT epoch format",
            },
            dims=(nc_ad2cp_data_info,),
        ),
        "ad2cp_battery": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "voltage",
                "units": "volts",
                "description": "Obverved average battery volgate",
            },
            dims=(nc_ad2cp_data_info,),
        ),
        "ad2cp_velX": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "m/s", "description": "Velocity along X-axis"},
            dims=(nc_ad2cp_data_info, nc_ad2cp_cell_info),
        ),
        "ad2cp_velY": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "m/s", "description": "Velocity along Y-axis"},
            dims=(nc_ad2cp_data_info, nc_ad2cp_cell_info),
        ),
        "ad2cp_velZ": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "m/s", "description": "Velocity along Z-azis"},
            dims=(nc_ad2cp_data_info, nc_ad2cp_cell_info),
        ),
        "ad2cp_blanking": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Blanking distance", "units": "cm"},
            dims=BaseNetCDF.nc_scalar,
        ),
        "ad2cp_cellSize": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Size of cells", "units": "mm"},
            dims=BaseNetCDF.nc_scalar,
        ),
        "ad2cp_coordinateSystem": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Coordinate system for velocity"},
            dims=BaseNetCDF.nc_scalar,
        ),
        "ad2cp_soundspeed": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Assumed sound speed", "units": "m/s"},
            dims=BaseNetCDF.nc_scalar,
        ),
    }

    for cast, descr in FileMgr.cast_descr:
        scicon_metadata_adds[f"depth_ontime_{cast}"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": f"depth total time turned on {descr}", "units": "secs"},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"depth_samples_{cast}"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": f"depth total number of samples taken {descr}"},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"depth_timeouts_{cast}"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": f"depth total number of timeouts on {descr}"},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"depth_starttime_{cast}"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": f"depth epoch time for start of profile {cast}"},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"depth_stoptime_{cast}"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": f"depth epoch time for end of profile {cast}"},
            dims=BaseNetCDF.nc_scalar,
        )

    # Aux compass/pressure sensor
    for auxname, aux_data_info in (
        ("auxCompass", nc_auxcompass_data_info),
        ("auxB", nc_auxb_data_info),
    ):
        scicon_metadata_adds[f"{auxname}_hdg"] = NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"standard_name": "heading", "units": "degrees", "description": " "},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_pit"] = NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"standard_name": "pitch", "units": "degrees", "description": " "},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_rol"] = NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"standard_name": "roll", "units": "degrees", "description": " "},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_Mx"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "counts", "description": "Magnetometer X"},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_My"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "counts", "description": "Magnetometer Y"},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_Mz"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "counts", "description": "Magnetometer Z"},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_Ax"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "counts", "description": "Accelerometer X"},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_Ay"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "counts", "description": "Accelerometer Y"},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_Az"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "counts", "description": "Accelerometer Z"},
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_pressureCounts"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "counts",
                "description": "Uncorrected sea-water pressure in instruments counts",
            },
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_press"] = NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_pressure",
                "units": "dbar",
                "description": "Uncorrected sea-water pressure",
            },
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_depth"] = NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "axis": "Z",
                "units": "meters",
                "positive": "down",
                "description": "Depth below the surface, corrected for average latitude",
            },
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_time"] = NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Pressure sensor time in GMT epoch format",
            },
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_xform"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": f"{auxname} Accelerometer scaling matrix and offset "},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"{auxname}_tcm2mat"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": f"{auxname} Pitch/Roll coefficients, Magnetometer scaling matrix and offset"
            },
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"{auxname}_pressure"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": f"{auxname} sea-level slope (psi/AD) and offset (counts)"},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"{auxname}_pressureTemp"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": f"{auxname} pressure sensor temperature",
                "units": "degrees_Celsius",
            },
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_internalTemp"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": f"{auxname} interernal temperature",
                "units": "degrees_Celsius",
            },
            dims=(aux_data_info,),
        )
        scicon_metadata_adds[f"{auxname}_temperature"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": f"{auxname} interernal temperature",
                "units": "degrees_Celsius",
            },
            dims=(aux_data_info,),
        )
        for cast, descr in FileMgr.cast_descr:
            scicon_metadata_adds[f"{auxname}_ontime_{cast}"] = NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": f"{auxname} total time turned on {descr}",
                    "units": "secs",
                },
                dims=BaseNetCDF.nc_scalar,
            )
            scicon_metadata_adds[f"{auxname}_samples_{cast}"] = NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="i",
                attributes={"description": f"{auxname} total number of samples taken {descr}"},
                dims=BaseNetCDF.nc_scalar,
            )
            scicon_metadata_adds[f"{auxname}_timeouts_{cast}"] = NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="i",
                attributes={
                    "description": f"{auxname} total time turned samples timedout on {descr}",
                    "units": "secs",
                },
                dims=BaseNetCDF.nc_scalar,
            )
        scicon_metadata_adds[f"sg_cal_{auxname}_coeffhex"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": f"{auxname} coefficients"},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"sg_cal_{auxname}_abc"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": f"{auxname} soft-iron correction"},
            dims=BaseNetCDF.nc_scalar,
        )
        scicon_metadata_adds[f"sg_cal_{auxname}_pqr"] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": f"{auxname} hard-iron correction"},
            dims=BaseNetCDF.nc_scalar,
        )

    init_dict[module_name] = {
        "logger_prefix": scicon_prefix,
        "strip_files": True,
        "eng_file_reader": eng_file_reader,
        "known_files": ["scicon.sch", "scicon.ins", "scicon.att", "scicon.tcm"],
        "netcdf_metadata_adds": scicon_metadata_adds,
    }

    return 0


# pylint: disable=unused-argument
def process_tar_members(
    base_opts: BaseOpts.BaseOptions,
    module_name: str,
    fc: FileMgr.FileCode,
    scicon_file_list: list[pathlib.Path],
    processed_logger_eng_files: list[pathlib.Path],
    processed_logger_other_files: list[pathlib.Path],
) -> int:
    """Processes files uploaded in the tarball.

    Args:
        base_opts: Options object.
        module_name: The extension's module name.
        fc: The file code of the tar file.
        scicon_file_list: The tar file's members.
        processed_logger_eng_files: Updated with the eng files made.
        processed_logger_other_files: Updated with the other files made.

    Returns:
        0 for success
        1 for error
    """
    ret_val = 0

    base_name = None

    for scicon_file in scicon_file_list:
        if base_name is None:
            head, tail = os.path.split(scicon_file)
            base_name = "%s/p%s%03d%04d%s" % (
                head,
                scicon_prefix,
                fc.instrument_id(),
                fc.dive_number(),
                fc.up_down_data(),
            )
            log_info("Processing data for %s" % base_name)

        _, tail = os.path.split(scicon_file)
        if tail == "ctx3.dat":
            # If this ends up coming from a RBR, we'll need more data in the
            # .dat file
            if process_ctx3_dat(
                base_opts,
                scicon_file,
                f"{base_name}_sbect_ts.profile",
                processed_logger_other_files,
            ):
                log_error("Error processing %s" % scicon_file)
                ret_val = 1
            continue

        head, tail = os.path.splitext(scicon_file)  # noqa: PTH122 - a glider file name (see FileMgr)
        if tail.lower() == ".dat":
            df_meta, _ = extract_file_metadata(scicon_file)
            if df_meta is None or df_meta.instrument is None:
                log_error("Could not process %s - skipping" % scicon_file)
                ret_val = 1
                continue

            if (
                df_meta.instrument.instr_class is None
                or df_meta.instrument.instr_instance is None
            ):
                log_error(
                    "Could not process %s due to missing instrument class or instrument instance field - skipping"
                    % scicon_file
                )
                ret_val = 1
                continue

            scicon_eng_file = "%s_%s_%s.eng" % (
                base_name,
                df_meta.instrument.instr_class,
                df_meta.instrument.instr_instance,
            )

            _, ttail = os.path.split(scicon_file)
            hhead, _ = os.path.splitext(ttail)  # noqa: PTH122 - a glider file name (see FileMgr)
            if hhead in ("ad2cp", "adcp"):
                if process_adcp_dat(
                    base_opts,
                    scicon_file,
                    scicon_eng_file,
                    processed_logger_eng_files,
                    processed_logger_other_files,
                ):
                    log_error(
                        "Error converting %s to %s" % (scicon_file, scicon_eng_file)
                    )
                    ret_val = 1
                    continue
            elif hhead == "camfb":
                if process_camfb_dat(
                    base_opts,
                    scicon_file,
                    scicon_eng_file,
                    processed_logger_eng_files,
                    processed_logger_other_files,
                ):
                    log_error("Error processing %s" % scicon_file)
                    ret_val = 1
                    continue
            else:
                try:
                    if ConvertDatToEng(
                        scicon_file, scicon_eng_file, df_meta, base_opts
                    ):
                        log_error(
                            "Error converting %s to %s" % (scicon_file, scicon_eng_file)
                        )
                        ret_val = 1
                        continue
                except Exception:
                    log_error(
                        "Error converting %s to %s" % (scicon_file, scicon_eng_file),
                        "exc",
                    )
                processed_logger_eng_files.append(pathlib.Path(scicon_eng_file))

    return ret_val


def extract_file_metadata(
    inp_file_name: str | pathlib.Path,
) -> tuple[data_file_metadata, list[tuple]] | tuple[None, None]:
    """Extracts the meta data from a eng file.

    Args:
        inp_file_name: The file.

    Returns:
        The meta data and a list of (variable, data) tuples for netcdf adds of
        non-standard data found in the header; (None, None) on failure.
    """
    try:
        inp_file = pathlib.Path(inp_file_name).open("rb")
    except Exception:
        log_error("Unable to open %s" % inp_file_name)
        return None, None

    column_pattern = r"(?P<name>.*?)\((?P<scale>[-\d]*?),(?P<offset>[-\d]*?)\)"
    n_groups = 3

    start_time = None
    stop_time = None
    samples = None
    instrument = None
    columns = None
    scale_off = None
    container = None
    comment = None
    sealevel = None

    ret_list = []
    timeouts_times = ""
    auxdata = []

    line_count = 0

    for raw_line in inp_file:
        line_count += 1
        try:
            raw_line = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            # Lots of reasons for this - mixed binary and text files a leading cause
            log_debug(f"Could not decode {inp_file_name} line {line_count} - skipping")
            continue

        if raw_line[0] == "%":
            # Test for timeouts - in eng: %11562368 T-O {}
            # Test for legato partial reads: %57402 scanned=0 queued=23 {66 65 74 63 68 20 73 6c 65 65 70 61 66 74 65 72 3d 74 72 75 65 } {fetch sleepafter=true}
            splits = raw_line.split()
            if (
                len(splits[0]) > 1
                and splits[0][1:].isdigit()
                and len(splits) >= 3
                and (splits[1] == "T-O" or splits[1].startswith("scanned="))
            ):
                if start_time is not None:
                    with contextlib.suppress(Exception):
                        timeouts_times += (
                            f"{start_time + float(splits[0][1:]) / 1000.0:.3f},"
                        )
            elif len(splits[0]) > 1 and splits[0][1:].isdigit() and len(splits) > 1:
                # Locates any generic aux output
                splits = raw_line.split(maxsplit=1)
                if start_time is not None:
                    with contextlib.suppress(Exception):
                        e_time = f"{start_time + float(splits[0][1:]) / 1000.0:.3f}"
                        auxdata.append((e_time, splits[1].strip()))

            raw_strs = raw_line.split(":", 1)
            raw_strs[0] = raw_strs[0].replace("% ", "%")
            if raw_strs[0] == "%instrument":
                parts = raw_strs[1].split()
                instrument = instrument_type(parts[0], parts[1])
            elif raw_strs[0] == "%columns":
                scale_off = []
                columns = ""
                # This could be a .dat or .eng format - try dat
                for col in raw_strs[1].split():
                    values = re.search(column_pattern, col)
                    if values and len(values.groupdict()) == n_groups:
                        v = values.groupdict()
                        scale_off.append(
                            scale_off_type(float(v["scale"]), float(v["offset"]))
                        )
                        columns = "%s %s" % (columns, v["name"])
                    else:
                        # Eng format
                        columns = raw_strs[1].rstrip().lstrip()
                        break
            if raw_strs[0] == "%container":
                container = raw_strs[1].rstrip().lstrip()
            if raw_strs[0] == "%comment":
                comment = raw_strs[1].rstrip().lstrip()
            if raw_strs[0] in ("%samples", "%sealevel"):
                # A header cut short in transmission leaves these blank or garbled
                try:
                    value = int(raw_strs[1])
                except ValueError:
                    log_warning(
                        f"Bad {raw_strs[0]} value {raw_strs[1].strip()[:40]!r} in {inp_file_name} - skipping file"
                    )
                    inp_file.close()
                    return None, None
                if raw_strs[0] == "%samples":
                    samples = value
                else:
                    sealevel = value
            if (
                raw_strs[0] == "%xform"
                or raw_strs[0] == "%tcm2mat"
                or raw_strs[0] == "%pressure"
            ):
                ret_list.append(
                    ("auxCompass_%s" % raw_strs[0][1:], raw_strs[1].strip())
                )
            elif raw_strs[0] == "%start" or raw_strs[0] == "%stop":
                if raw_strs[0] == "%start":
                    try:
                        start_time = Utils.parse_time(raw_strs[1], f_gps_rollover=True)
                    except Exception as exception:
                        log_warning(
                            f"Problems parsing %start in {inp_file_name} ({exception}) - skipping file"
                        )
                        inp_file.close()
                        return None, None
                    time_val = start_time

                else:
                    # log_info(raw_strs[1])
                    try:
                        stop_time = Utils.parse_time(raw_strs[1], f_gps_rollover=True)
                    except Exception as exception:
                        log_warning(
                            f"Problems parsing %stop in {inp_file_name} ({exception}) - skipping file"
                        )
                        inp_file.close()
                        return None, None
                    time_val = stop_time
                if (
                    instrument is not None
                    and container is not None
                    and (container[-1] in ("a", "b", "c", "d"))
                ):
                    instrument_name = [instrument.instr_class]
                    Sensors.process_sensor_extensions(
                        "remap_instrument_names", instrument_name
                    )
                    ret_list.append(
                        (
                            "%s_%s_%s"
                            % (
                                instrument_name[0],
                                f"{raw_strs[0][1:]}time",
                                container[-1],
                            ),
                            time_val,
                        )
                    )
                else:
                    log_warning(
                        "Can't extract dive value from cotainer (%s)" % container
                    )

            elif raw_strs[0] in ("%ontime", "%pumptime"):
                if not Utils.is_float(raw_strs[1].strip()):
                    log_warning(
                        "Could not convert %s to float - skipping" % raw_strs[1].strip()
                    )
                else:
                    if (
                        instrument is not None
                        and container is not None
                        and (container[-1] in ("a", "b", "c", "d"))
                    ):
                        instrument_name = [instrument.instr_class]
                        Sensors.process_sensor_extensions(
                            "remap_instrument_names", instrument_name
                        )
                        ret_list.append(
                            (
                                "%s_%s_%s"
                                % (instrument_name[0], raw_strs[0][1:], container[-1]),
                                float(raw_strs[1].strip()) / 1000.0,
                            )
                        )
                    else:
                        log_warning(
                            "Can't extract dive value from cotainer (%s)" % container
                        )
            elif raw_strs[0] in (
                "%samples",
                "%timeouts",
                "%errors",
                # "%ontime",
            ):
                if not Utils.is_integer(raw_strs[1].strip()):
                    log_warning(
                        "Could not convert %s to int - skipping" % raw_strs[1].strip()
                    )
                else:
                    if (
                        instrument is not None
                        and container is not None
                        and (container[-1] in ("a", "b", "c", "d"))
                    ):
                        instrument_name = [instrument.instr_class]
                        Sensors.process_sensor_extensions(
                            "remap_instrument_names", instrument_name
                        )
                        ret_list.append(
                            (
                                "%s_%s_%s"
                                % (
                                    instrument_name[0],
                                    raw_strs[0][1:],
                                    container[-1],
                                ),
                                int(raw_strs[1].strip()),
                            )
                        )
                    else:
                        log_warning(
                            "Can't extract dive value from cotainer (%s)" % container
                        )

    if instrument is None:
        log_warning(f"No %instrument line in {inp_file_name} - skipping file")
        inp_file.close()
        return None, None

    if (
        container is not None
        and (container[-1] in ("a", "b", "c", "d"))
        and timeouts_times
    ):
        instrument_name = [instrument.instr_class]
        if instrument_name[0] != "depth":
            Sensors.process_sensor_extensions("remap_instrument_names", instrument_name)
            ret_list.append(
                (
                    "%s_%s_%s" % (instrument_name[0], "timeouts_times", container[-1]),
                    timeouts_times.rstrip(","),
                )
            )

    if container is not None and (container[-1] in ("a", "b", "c", "d")) and auxdata:
        instrument_name = [instrument.instr_class]
        if instrument_name[0] != "depth":
            auxdata_times = np.array([float(d[0]) for d in auxdata])
            auxdata_data = [d[1] for d in auxdata]
            # max_len = max([len(d[1]) for d in auxdata])
            # auxdata_data = np.array(
            #    [x.ljust(max_len) for x in [d[1] for d in auxdata]], dtype=f"S{max_len}"
            # )
            Sensors.process_sensor_extensions("remap_instrument_names", instrument_name)

            ret_list.append(
                (
                    f"{instrument_name[0]}_auxdata_time_{container[-1]}",
                    auxdata_times,
                )
            )
            ret_list.append(
                (
                    f"{instrument_name[0]}_auxdata_data_{container[-1]}",
                    auxdata_data,
                )
            )

    # Create the output tuple
    return (
        data_file_metadata(
            start_time,
            stop_time,
            samples,
            instrument,
            columns,
            scale_off,
            container,
            comment,
            sealevel,
        ),
        ret_list,
    )


def extract_file_data(inp_file_name: str | pathlib.Path) -> list[npt.NDArray] | None:
    """Reads the data/eng file and returns columns of data.

    Args:
        inp_file_name: The file.

    Returns:
        The data vectors (columns), or None on error.
    """
    try:
        inp_file = pathlib.Path(inp_file_name).open("r")
    except Exception:
        log_error("Unable to open %s" % inp_file_name)
        return None

    line_count = 0
    rows = []
    # Process the data
    for inp_line in inp_file:
        line_count += 1
        inp_line = inp_line.rstrip().rstrip()
        if inp_line == "" or inp_line[0] == "%":
            continue
        raw_strs = inp_line.split()
        row = []
        for i in range(len(raw_strs)):
            try:
                row.append(np.float64(raw_strs[i]))
            except Exception:
                log_warning(
                    "Problems converting [%s] to float from line [%s] (%s, line %d) - skipping"
                    % (raw_strs[i], inp_line, inp_file_name, line_count)
                )
                continue
        if row:
            rows.append(row)

    if not rows:
        return None

    # Garbled lines (unparseable tokens skipped above) come out short, and one
    # ragged row made np.array raise, losing every good row of the file too
    # (sg283 SG283_WHIRLS_CRUISE dive 53 SUNA: 88 two-column rows, 3 one-column).
    # Keep the rows with the common column count.
    n_cols = collections.Counter(len(r) for r in rows).most_common(1)[0][0]
    n_dropped = sum(1 for r in rows if len(r) != n_cols)
    if n_dropped:
        log_warning(
            f"{n_dropped} line(s) with an unexpected number of columns dropped "
            f"(expected {n_cols}) from {inp_file_name}"
        )
        rows = [r for r in rows if len(r) == n_cols]

    tmp = np.array(rows, np.float64)
    data = []
    for i in range(len(rows[0])):
        data.append(tmp[:, i])

    inp_file.close()
    return data


def ConvertDatToEng(
    inp_file_name: pathlib.Path,
    out_file_name: str,
    df_meta: data_file_metadata,
    base_opts: BaseOpts.BaseOptions,
) -> int:
    """Converts a data file to a eng file.

    Args:
        inp_file_name: The .dat file.
        out_file_name: The eng file to make.
        df_meta: The .dat file's meta data (extract_file_metadata).
        base_opts: Options object.

    Returns:
        0 for success, 1 for failure.
    """  # noqa: DOC501,DOC503 - the bad-line ValueError is caught below
    try:
        inp_file = pathlib.Path(inp_file_name).open("rb")
    except Exception:
        log_error("Unable to open %s" % inp_file_name)
        return 1
    try:
        out_file = pathlib.Path(out_file_name).open("w")
    except Exception:
        log_error("Unable to open %s" % out_file_name)
        return 1

    first_line = True
    timeout_count = 0
    rows_written = 0
    num_cols = 0
    cols: list[int] = []
    if "legato" in df_meta.instrument.instr_class.lower():
        # log_info("match")
        legato_error_count = 0
    else:
        legato_error_count = None

    if df_meta.scale_off is None:
        log_error("No %%column seen in %s - unable to proceed" % inp_file_name)
        return 1
    if df_meta.start_time is None:
        log_error("No %%start_time seen in %s - unable to proceed" % inp_file_name)
        return 1

    # Empty until sg_calib_constants supplies the auxcompass correction
    auxcompass_accelcoeff: list = []
    auxcompass_abc: list = []
    auxcompass_pqr: list = []
    prev_err = None
    aux_cols: list[str] = []
    # Check for aux compass and compass correction data in sg_calib_constants.m file
    auxname = None
    if df_meta.instrument.instr_class == "auxCompass":
        auxname = "auxCompass"
    if df_meta.instrument.instr_class == "auxB":
        auxname = "auxB"
    if auxname:
        aux_cols = df_meta.columns.split()

        sg_calib_file_name = base_opts.mission_dir / "sg_calib_constants.m"
        calib_consts = getSGCalibrationConstants(
            sg_calib_file_name, ignore_fm_tags=not base_opts.ignore_flight_model
        )
        if calib_consts and f"{auxname}_coeffhex" in calib_consts:
            try:
                sg_auxcompass_coeffhex = calib_consts[f"{auxname}_coeffhex"]
                sg_auxcompass_abc = calib_consts[f"{auxname}_abc"]
                sg_auxcompass_pqr = calib_consts[f"{auxname}_pqr"]

                auxcompass_accelcoeff = []
                splits = typing.cast(str, sg_auxcompass_coeffhex).split()
                for i in range(len(splits)):
                    tmp = int(splits[i], 16)
                    if tmp > 0x800000:
                        tmp = tmp - 0x1000000
                    auxcompass_accelcoeff.append(
                        np.float32(tmp) / (1e9 if i < 9 else 1e8)
                    )

                auxcompass_abc = []
                for s in typing.cast(str, sg_auxcompass_abc).split():
                    auxcompass_abc.append(np.float32(s))

                auxcompass_pqr = []
                for s in typing.cast(str, sg_auxcompass_pqr).split():
                    auxcompass_pqr.append(np.float32(s))

            except Exception:
                log_error(f"Problems processing {auxname} calibration values", "exc")
                auxcompass_accelcoeff, auxcompass_abc, auxcompass_pqr = [], [], []
            else:
                log_info(
                    f"Found {auxname} values in sg_calib_constants.m - using those to correct auxcompass"
                )
                t = f"{auxname}_accelcoeff "
                for c in auxcompass_accelcoeff:
                    t = "%s%g " % (t, c)
                log_debug(t)

                t = f"{auxname}_abc "
                for c in auxcompass_abc:
                    t = "%s%g " % (t, c)
                log_debug(t)

                t = f"{auxname}_pqr "
                for c in auxcompass_pqr:
                    t = "%s%g " % (t, c)
                prev_err = np.geterr()
                np.seterr(invalid="raise")

    pressure_col_index = None
    if "pressure" in df_meta.columns.split():
        pressure_col_index = df_meta.columns.split().index("pressure")
        if df_meta.sealevel:
            sealevel = df_meta.sealevel
        else:
            if "legato" in df_meta.instrument.instr_class.lower():
                sealevel = 10082.0
                log_error(
                    f"Missing sealevel in {inp_file_name} - assuming {sealevel}",
                    alert="MISSING_SEALEVEL",
                )
            else:
                log_error(
                    f"Column 'pressure' found in {inp_file_name} - without a 'sealevel' in the header - no sealevel correction applied",
                    alert="MISSING_SEALEVEL",
                )

    # Lookup the output format specification
    instrument_name = [df_meta.instrument.instr_class]
    Sensors.process_sensor_extensions("remap_instrument_names", instrument_name)
    eng_col_names: list[str] = []
    for c in df_meta.columns.split()[1:]:
        eng_col_names.append(f"{instrument_name[0]}.{c.rstrip().lstrip()}")

    eng_decimal_pts: dict[str, int] = {}
    Sensors.process_sensor_extensions("eng_decimal_pts", eng_col_names, eng_decimal_pts)

    fmts: list[str] = ["%.3f "]  # For the time vector - always first

    for eng_column_name in eng_col_names:
        if eng_column_name in eng_decimal_pts:
            fmts.append(f"%.{eng_decimal_pts[eng_column_name]}f ")
        else:
            fmts.append("%.3f ")
    # End lookup output format specification

    line_count = 0
    for raw_line in inp_file:
        line_count += 1
        try:
            raw_line = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            # Lots of reasons for this - mixed binary and text files a leading cause
            log_debug(f"Could not decode {inp_file_name} line {line_count} - skipping")

            # In cases of garbage data, the line will get thrown out here.  Do a quick check for
            # timeout so the status count is correct

            parts = raw_line.split(b" ")  # still bytes, the decode failed
            # Timeout lines of the form:
            # % 32500 T-O {}
            # % 32500 TimeOut {}
            # % 57402 scanned=0 queued=23 {66 65 74 63 68 20 73 6c 65 65 70 61 66 74 65 72 3d 74 72 75 65 } {fetch sleepafter=true}
            if (
                len(parts) >= 3
                and parts[0] == b"%"
                and (
                    parts[2] == b"T-O"
                    or parts[2] == b"TimeOut"
                    or parts[2].startswith(b"scanned=")
                )
            ):
                timeout_count += 1
            continue

        out_cols: list = []  # nothing to write for this line

        if raw_line[0] == "%":
            # Header line

            # Legato lines that did not get parsed on-board appear as commented lines
            m1 = re.search(r"%(?P<time>.*?) scanned.*{Ready:(?P<data>.*?)}", raw_line)
            m2 = re.findall(r"Error-[\d]*", raw_line)
            if m1 is not None:
                out_cols = [df_meta.start_time + float(m1.groupdict()["time"]) / 1000.0]
                for val in m1.groupdict()["data"].split(",")[1:]:
                    out_cols.append(float(val.rstrip().lstrip()))
                log_debug("New legato line:%s" % out_cols)
            elif m2 is not None and len(m2) > 0:
                # if legato_error_count is None:
                #    log_info(raw_line)
                if legato_error_count is not None:
                    legato_error_count += len(m2)
                log_debug(f"legato_error_count {legato_error_count}")
            else:
                raw_strs = raw_line.split(":", 1)
                if raw_strs[0] == "% columns":
                    out_file.write(
                        "%%columns: %s.time " % df_meta.instrument.instr_class
                    )
                    for c in df_meta.columns.split()[1:]:
                        out_file.write(
                            "%s.%s "
                            % (df_meta.instrument.instr_class, c.rstrip().lstrip())
                        )
                    out_file.write("\n")
                else:
                    out_file.write(raw_line.replace("% ", "%"))
                parts = raw_line.split(" ")
                # Timeout lines of the form:
                # % 32500 T-O {}
                # % 32500 TimeOut {}
                # % 57402 scanned=0 queued=23 {66 65 74 63 68 20 73 6c 65 65 70 61 66 74 65 72 3d 74 72 75 65 } {fetch sleepafter=true}
                if len(parts) >= 3 and (
                    parts[2] == "T-O"
                    or parts[2] == "TimeOut"
                    or parts[2].startswith("scanned=")
                ):
                    timeout_count += 1
        else:
            # Data line
            parts = raw_line.split()
            # A line damaged in transmission - fused or missing values. The values are
            # deltas from the previous row, so nothing after it can be trusted: keep the
            # rows so far and drop the rest of the cast.
            try:
                vals = [int(p) for p in parts]
                if not first_line and len(vals) < num_cols:
                    raise ValueError(f"{len(vals)} values, expected {num_cols}")
            except ValueError as exception:
                log_error(
                    f"Bad data line {line_count} of {inp_file_name} ({exception}) - keeping the "
                    f"{rows_written} row(s) before it, skipping the rest of the cast: {raw_line.strip()[:80]!r}"
                )
                if first_line:
                    return 1
                break
            if first_line:
                num_cols = len(vals)
                if not df_meta.start_time:
                    log_error("Start time not seen before data -  bailing out")
                    return 1
                cols = vals[:num_cols]
                first_line = False
            else:
                for i in range(num_cols):
                    cols[i] = cols[i] + vals[i]

            # Time is special in that we are accumulating milli seconds, but report
            # in epoch time
            out_cols = [
                (
                    df_meta.start_time
                    + (
                        (
                            (float(cols[0]) / df_meta.scale_off[0].scale)
                            + df_meta.scale_off[0].offset
                        )
                        / 1000.0
                    )
                )
            ]
            for i in range(1, len(cols)):
                if i == pressure_col_index:
                    out_cols.append(
                        ((cols[i] - sealevel) / df_meta.scale_off[i].scale)
                        + df_meta.scale_off[i].offset
                    )
                else:
                    out_cols.append(
                        (cols[i] / df_meta.scale_off[i].scale)
                        + df_meta.scale_off[i].offset
                    )

            if auxcompass_accelcoeff and auxcompass_abc and auxcompass_pqr:
                mag = []
                accel = []
                for c in ("x", "y", "z"):
                    mag.append(np.float32(out_cols[aux_cols.index("M%c" % c)]))
                    accel.append(np.float32(out_cols[aux_cols.index("A%c" % c)]))

                outputs = ("hdg", "pit", "rol")
                try:
                    trans = compassTransform(
                        mag,
                        accel,
                        auxcompass_accelcoeff,
                        auxcompass_abc,
                        auxcompass_pqr,
                    )
                except Exception:
                    log_warning("Error processing %s - listing as NaN" % (out_cols,))
                    for ii in range(3):
                        out_cols[aux_cols.index(outputs[ii])] = np.nan
                else:
                    tmp_str = ""
                    for ii in range(3):
                        tmp_str = "%s%f %f (%f) " % (
                            tmp_str,
                            out_cols[aux_cols.index(outputs[ii])],
                            trans[ii],
                            out_cols[aux_cols.index(outputs[ii])] - trans[ii],
                        )
                        out_cols[aux_cols.index(outputs[ii])] = trans[ii]
                    # log_info(tmp_str)

            if (
                df_meta.instrument.instr_class == "auxCompass"
                and "pressureCounts" in aux_cols
                and out_cols[aux_cols.index("pressureCounts")] < 0
            ):
                out_cols[aux_cols.index("pressureCounts")] += 16777216

        if out_cols:
            # For lookup of non-standard formats
            for ii in range(len(out_cols)):
                out_file.write(fmts[ii] % out_cols[ii])
            out_file.write("\n")
            rows_written += 1

    out_file.write("%%timeouts: %d\n" % timeout_count)
    if timeout_count > 0:
        # A few timeouts are normal for serial sensors - alert only above the threshold
        log_warning(
            "%d timeout(s) seen in %s" % (timeout_count, inp_file_name),
            alert="TIMEOUT"
            if timeout_count > base_opts.timeout_alert_threshold
            else None,
        )
    if legato_error_count is not None:
        out_file.write("%%errors: %d\n" % legato_error_count)

    if prev_err is not None:
        np.seterr(invalid=prev_err["invalid"])

    return 0


def eng_file_reader(
    eng_files: list[dict],
    nc_info_d: dict,
    calib_consts: dict,
) -> tuple[list, dict] | tuple[None, None]:
    """Reads the eng files for scicon instruments.

    Args:
        eng_files: The eng files of one class (dicts with file_name, cast, ...).
        nc_info_d: The netCDF dimension info.
        calib_consts: The calibration constants.

    Returns:
        ret_list - list of (variable,data) tuples
        netcdf_dict - dictionary of optional netcdf variable additions
        (None, None) if there's no data to read

    Raises:
        KeyError: An ADCP .mat file lacks a single-value column other than coordinateSystem.
    """
    log_debug("%s" % eng_files)

    df_meta = {}
    data = {}
    netcdf_dict = {}
    sensor_md = None  # last df_meta seen when reading
    ret_list = []

    # Filter out adcp files, as they are not actually eng files at all
    adcp_list = []
    auxdata_data = []
    auxdata_time = []

    for fn in eng_files:
        if (
            "ad2cp" in os.path.split(fn["file_name"])[1]
            or "adcp" in os.path.split(fn["file_name"])[1]
        ):
            adcp_list.append(fn)
        else:
            df_meta[fn["cast"]], ef_ret_list = extract_file_metadata(fn["file_name"])
            sensor_md = df_meta[fn["cast"]]
            data[fn["cast"]] = extract_file_data(fn["file_name"])
            if not df_meta[fn["cast"]]:
                log_error(
                    "%s contains no metadata - not using in profile" % fn["file_name"]
                )
                continue

            if not data[fn["cast"]]:
                log_info("%s contains no data - not using in profile" % fn["file_name"])
                continue

            if ef_ret_list is not None:
                for r in ef_ret_list:
                    if "auxdata_time" in r[0]:
                        auxdata_time.append(r)
                    elif "auxdata_data" in r[0]:
                        auxdata_data.append(r)
                    else:
                        ret_list.append(r)

    if auxdata_data and auxdata_time:
        if len(auxdata_data) != len(auxdata_time):
            log_warning(f"Problem processing auxdata from {eng_files}")
        else:
            auxdata_t = np.hstack([tt[1] for tt in auxdata_time])
            ret_list.append(
                (
                    # Strip off the cast to get the name
                    auxdata_time[0][0].rsplit("_", 1)[0],
                    auxdata_t,
                )
            )
            auxdata_combined = [
                item for sublist in [d[1] for d in auxdata_data] for item in sublist
            ]
            max_len = max([len(d) for d in auxdata_combined])
            # Encode here, replacing non-ASCII: numpy's "S" dtype encodes as
            # ASCII and raised on a garbled character ('\u02aa', sg283 dive 55),
            # dropping all of the dive's data from this sensor. One byte per
            # character either way, so the widths are unchanged.
            auxdata_d = np.array(
                [x.ljust(max_len).encode("ascii", "replace") for x in auxdata_combined],
                dtype=f"S{max_len}",
            )

            ret_list.append(
                (
                    # Strip off the cast to get the name
                    auxdata_data[0][0].rsplit("_", 1)[0],
                    auxdata_d,
                )
            )

    # Process adcp data if any
    data_cols = {}
    ad2cp_single_dim_actual = []
    ad2cp_multi_dim_actual = []

    if adcp_list:
        # The files arrive in correct sorting order for profiles - 'a', 'c', 'b', 'd'
        # adcp_list = sorted(adcp_list, key=lambda x: x["cast"])
        log_debug(adcp_list)
        for fn in adcp_list:
            try:
                mf = loadmat(fn["file_name"])
            except Exception:
                log_error("Unable to load %s" % fn["file_name"], "exc")
                continue

            for col_name in ad2cp_single_value:
                try:
                    data_cols[col_name] = float(mf[col_name][0][0])
                except KeyError as exception:
                    if exception.args[0] == "coordinateSystem":
                        data_cols[col_name] = 0.0
                    else:
                        raise

            for col_name in ad2cp_single_dim:
                if mf[col_name][:, 0].size == 0:
                    continue
                if col_name in data_cols:
                    data_cols[col_name] = np.append(
                        data_cols[col_name], mf[col_name][:, 0], axis=0
                    )
                else:
                    data_cols[col_name] = mf[col_name][:, 0]
                ad2cp_single_dim_actual.append(col_name)

            try:
                for col_name in ad2cp_multi_dim:
                    # pdb.set_trace()
                    if mf[col_name].size == 0:
                        continue
                    if col_name in data_cols:
                        data_cols[col_name] = np.append(
                            data_cols[col_name], mf[col_name].transpose(), axis=0
                        )
                    else:
                        data_cols[col_name] = mf[col_name].transpose()
                    ad2cp_multi_dim_actual.append(col_name)
            except Exception:
                log_error("Problem processing multi-dim adcp data", "exc")
                # data_cols.pop(col_name, None)

        # Single value
        for col_name in ad2cp_single_value:
            ret_list.append(("%s_%s" % (ad2cp_base, col_name), data_cols[col_name]))

        # Single dim
        for col_name in ad2cp_single_dim_actual:
            ret_list.append(("%s_%s" % (ad2cp_base, col_name), data_cols[col_name]))

        # Multi-dimensional data
        for col_name in ad2cp_multi_dim_actual:
            BaseNetCDF.assign_dim_info_size(
                nc_info_d, nc_ad2cp_cell_info, data_cols[col_name].shape[1]
            )
            ret_list.append(("%s_%s" % (ad2cp_base, col_name), data_cols[col_name]))

    if not df_meta or not data:
        if ret_list:
            return ret_list, netcdf_dict
        else:
            log_error("Could no data read - bailing out")
            return None, None

    # Process non-adcp data
    # casts = sorted(df_meta.keys())
    casts = list(df_meta.keys())

    eng_f = DataFiles.DataFile("eng", calib_consts)
    # assume the column names are uniform between casts
    eng_f.columns = df_meta[casts[0]].columns.split()
    eng_f.remap_engfile_columns()
    data_column_headers = eng_f.columns
    del eng_f
    num_columns = len(data_column_headers)
    # log_info("Casts %s, num_columns = %d" % (casts, num_columns))

    # print type(data[1][0]), type(data[2][0])

    # Create one profile
    data_vectors: list[np.ndarray | None] = [None] * num_columns

    for c in casts:
        cast_data = data[c]
        if cast_data is None:
            continue
        for i in range(num_columns):
            vector = data_vectors[i]
            if vector is None:
                data_vectors[i] = cast_data[i]
            else:
                data_vectors[i] = np.concatenate((vector, cast_data[i]))

    nc_sensor_mdp_info = None
    for i in range(num_columns):
        ret_list.append((data_column_headers[i], data_vectors[i]))
        # Predeclare metadata for these variables in other sensor extension files when possible.
        # If not, this will allow the data to be written with complaint
        # load_dive_profile_data() will reload such data also with complaint
        # If you write files with constructed dim info and later declare it
        # then when the nc file is rebuilt it will use the new, declared dim name
        nc_var_name = data_column_headers[i]
        try:
            BaseNetCDF.nc_var_metadata[nc_var_name]
        except KeyError:
            if not nc_sensor_mdp_info and sensor_md:
                sensor_tag = "scicon_%s_%s" % (
                    sensor_md.instrument.instr_instance,
                    sensor_md.instrument.instr_class,
                )
                nc_sensor_mdp_dim = "%s_data_point" % sensor_tag
                nc_sensor_mdp_info = "%s_info" % nc_sensor_mdp_dim
                BaseNetCDF.register_sensor_dim_info(
                    nc_sensor_mdp_info, nc_sensor_mdp_dim, None, True, None
                )  # No clue about time var or instrument
            log_warning(
                "NOTE: Metadata for scicon data %s was not pre-declared by an extension; assuming 'd'"
                % nc_var_name
            )
            # Since it is raw data and load_dive_profile_data() will create this info as well, we let MMT and MMP handle it
            netcdf_dict[nc_var_name] = BaseNetCDF.form_nc_metadata(
                None, False, "d", {}, (nc_sensor_mdp_info,)
            )
            log_debug("nc_var_name:%s - %s" % (nc_var_name, netcdf_dict[nc_var_name]))
        else:
            log_debug(
                "nc_var_name:%s - %s"
                % (nc_var_name, BaseNetCDF.nc_var_metadata[nc_var_name])
            )

    return ret_list, netcdf_dict


# SP3003D (and thus glider) convention is X forward, Y right, and Z down.
# On the Sparton this means that Ax is -1 when X is pointing up,
# Ay is -1 when Y is up, etc. Mx is positive when pointing north,
# My is positive north, etc.
#
# The LSM303DLHC convention is X fwd, y left and z up, with Ax reporting
# +1G when pointing up, Ay +1G when up, etc. So Ax comes out backward
# relative to SP3003, but Ay and Az work out to be same relative to SP3003.
# Mx is positive when pointing N, same as SP3003. My and Mz, likewise,
# but because they are directed opposite the SP3003 Y and Z axes, their
# signs must be flipped. Finally, note that the LSM303DLHC mag
# result registers (and thus the auxp boards M: output) comes out
# Mx Mz My (z before y)
#
# We don't change accels here so anything downstream using them or
# expecting same frame as glider must be aware. This lets us use
# a consistent right-handed coordinate system for the accel cal data
# and then this same data to compute accel components for the
# pitch-roll transformation below.
def compassTransform(
    m: list, a: list, accelCoeff: list, abc: list, pqr: list
) -> tuple[np.float32, np.float32, np.float32]:
    """Computes heading, pitch and roll from an auxiliary compass's raw outputs.

    Args:
        m: Three element magnetometer output.
        a: Three element accelerometer output.
        accelCoeff: Twelve element acceleration coefficients - 9 scale, followed by three offset,
            nominally [0.001, 0., 0., 0., 0.001, 0., 0., 0., 0.001, 0., 0., 0.].
        abc: Nine element soft iron correction matrix.
        pqr: Three element hard iron correction vector.

    Returns:
        (heading, pitch, roll) in degrees.
    """
    # Locals
    A: list[np.float32 | float] = [np.float32(0.0)] * 3
    m_pqr: list[np.float32 | float] = [np.float32(0.0)] * 3
    p: list[np.float32 | float] = [np.float32(0.0)] * 3
    # cp = 0., cr = 0., sr = 0., sp = 0.
    # heading = 0., pitch = 0., roll = 0.
    # magX = 0., magY = 0.

    # m[1] = -m[1];  # flip signs to get into same sign
    # m[2] = -m[2];  # convention as standard glider SP3003D

    for i in range(3):
        A[i] = 0
        for j in range(3):
            A[i] += a[j] * accelCoeff[i * 3 + j]
        A[i] += accelCoeff[9 + i]

    # if(A[0] < -1.):
    #    A[0] = -1.

    # sys.stdout.write("%g %g %g\n" % (A[0], A[1], A[2]))
    # pitch = float32(arcsin(A[0]))
    # roll = float32(arcsin(A[1]/float32(cos(pitch))))
    pitch = np.float32(np.arctan2(A[0], np.float32(np.sqrt(A[1] * A[1] + A[2] * A[2]))))
    roll = np.float32(np.arctan2(A[1], A[2]))

    m[1] = -m[1]  # cal equations are based on -Y and -Z field values
    m[2] = -m[2]  # i.e., the native right-hand coordinate system of
    # the LSM303
    for j in range(3):
        m_pqr[j] = m[j] - pqr[j]

    for i in range(3):
        p[i] = 0.0
        for j in range(3):
            p[i] += m_pqr[j] * abc[i * 3 + j]

    cp = np.float32(np.cos(pitch))
    cr = np.float32(np.cos(roll))
    sp = np.float32(np.sin(pitch))
    sr = np.float32(np.sin(roll))
    magX = p[0] * cp - p[1] * sp * sr - p[2] * sp * cr
    magY = p[1] * cr - p[2] * sr

    heading = np.float32(np.arctan2(magY, magX))
    if heading < 0:
        heading += 2.0 * np.pi

    # data[0] = heading*180/M_PI;
    # data[1] = pitch*180/M_PI;
    # data[2] = roll*180/M_PI;

    return (
        np.float32(heading * 180.0 / np.pi),
        np.float32(pitch * 180.0 / np.pi),
        np.float32(roll * 180.0 / np.pi),
    )
