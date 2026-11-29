#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2024, 2025, 2026  University of Washington.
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

"""Routines for creating Navy data products."""

import math
import pathlib
import pdb
import sys
import time
import traceback
import typing

import numpy as np
import numpy.typing as npt

import BaseOpts
import MakeDiveProfiles
import MakeMissionProfile
import QC
import Utils
from BaseLog import BaseLogger, log_debug, log_error, log_info, log_warning
from Globals import WhichHalf

DEBUG_PDB = False


def print_kkyy(
    depth_reduced_v: npt.NDArray[np.float64],
    tempc_reduced_v: npt.NDArray[np.float64],
    salin_reduced_v: npt.NDArray[np.float64],
    timestamp: time.struct_time,
    ddlat: float,
    ddlon: float,
    instrument_id: int,
    kkyy_file: typing.TextIO,
) -> None:
    """Populates a KKYY file.

    Args:
        depth_reduced_v: Depths (m) - binned, so a reduced number of observations.
        tempc_reduced_v: Temperatures (degC) at those depths.
        salin_reduced_v: Salinities (PSU) at those depths.
        timestamp: The profile's time (its GPS fix).
        ddlat: The profile's latitude, decimal degrees.
        ddlon: The profile's longitude, decimal degrees.
        instrument_id: Seaglider serial number.
        kkyy_file: Output file, already opened for write.
    """
    kkyy_file.write(
        "KKYY %02d%02d%1d %02d%02d%1s %1d%05ld %06ld 888%1s%1s %03d%02d\n"
        % (
            timestamp.tm_mday,
            timestamp.tm_mon,
            timestamp.tm_year % 10,
            timestamp.tm_hour,
            timestamp.tm_min,
            "/",  # Encode in metric (meters/degC)
            WMO_3333(ddlat, ddlon),  # quadrant encoding
            int(math.fabs(ddlat * 1000)),  # GPS is this accurate
            int(math.fabs(ddlon * 1000)),
            "7",  # Values at significant depths (code table 2262)
            "2",  # in-situ sensor, accuracy less tahn 0.02 PSU (code table 2263)
            830,  # WMO 1770 instrument type 'CTD'
            99,  # WMO 4770 recorder code 'inconnu'
        )
    )

    size = len(depth_reduced_v)

    # Section 2 data
    for i in range(size):
        # Depth in meters (only when changing?)
        depth = depth_reduced_v[i]

        # Navy wants temp in 100'ths of degree C, and rounded
        tempc = math.floor(tempc_reduced_v[i] * 100.0)

        # For negative temperatures, 5000 shall be added to the absolute value of the
        # temperature in hundredths of a degree Celsius
        if tempc < 0.0:
            tempc = math.fabs(tempc) + 5000.0

        # Salin 100'th of PSU
        salin = salin_reduced_v[i] * 100.0

        try:
            kkyy_file.write(
                "2%04d 3%04d 4%04d\n" % (int(depth), int(tempc), int(salin))
            )
        except ValueError:
            log_warning(
                f"Error writing KKYY output ({depth} {tempc} {salin}) - skipping"
            )

    # TODO What about hitting the bottom? write_jjvv_field("00000")?

    # Section 3 data
    # NONE

    # Section 4 data
    # call sign -- encode hull number
    kkyy_file.write("SG%03d\n" % instrument_id)


#
# Untility functions
#


def WMO_3333(lat: float, lon: float) -> int:
    """Encodes the quadrant of the globe (WMO code table 3333).

    Args:
        lat: Latitude, decimal degrees.
        lon: Longitude, decimal degrees.

    Returns:
        1 NE, 7 NW, 3 SE, 5 SW.
    """
    if lat > 0:
        if lon > 0:
            # NE
            return 1
        else:
            # NW
            return 7
    else:
        if lon > 0:
            # SE
            return 3
        else:
            # SW
            return 5


def load_additional_arguments() -> tuple[list[str], dict, dict]:
    """Defines and extends arguments related to this extension.

    Called by BaseOpts when the extension is set to be loaded.

    Returns:
        (the BaseOpts options to add this module to, option groups, additional arguments).
    """
    return (
        # Add this module to these options defined in BaseOpts
        ["mission_dir", "netcdf_filename"],
        # Option groups
        {},
        # Additional arguments
        {},
    )


# Variables main() reads from each dive netCDF file
_KKYY_NEEDED_VARS = (
    "ctd_depth",
    "temperature",
    "salinity",
    "temperature_qc",
    "salinity_qc",
    "log_ID",
    "log_gps_time",
    "log_gps_lat",
    "log_gps_lon",
)


def main(
    cmdline_args: list[str] = sys.argv[1:],
    instrument_id: int | None = None,
    base_opts: BaseOpts.BaseOptions | None = None,
    sg_calib_file_name: pathlib.Path | None = None,
    dive_nc_file_names: list[pathlib.Path] | None = None,
    nc_files_created: list[pathlib.Path] | None = None,
    processed_other_files: list[pathlib.Path] | None = None,
    known_mailer_tags: list[str] | None = None,
    known_ftp_tags: list[str] | None = None,
    processed_file_names: list[pathlib.Path] | None = None,
) -> int:
    """Basestation extension for creating KKYY file.

    Args:
        cmdline_args: Command line arguments, when run stand-alone.
        instrument_id: The glider's id (unused).
        base_opts: Options object - None when run stand-alone (built from cmdline_args).
        sg_calib_file_name: The mission's sg_calib_constants.m.
        dive_nc_file_names: The dive netCDF files processed in this run.
        nc_files_created: The netCDF files created or updated in this run.
        processed_other_files: Output list - files this extension creates are appended here.
        known_mailer_tags: The tags .mailer accepts.
        known_ftp_tags: The tags .ftp accepts.
        processed_file_names: All the files processed in this run.

    Returns:
        0 for success (although there may have been individual errors in
            file processing).
        Non-zero for critical problems.
    """
    # pylint: disable=unused-argument
    if base_opts is None:
        add_to_arguments, add_option_groups, additional_arguments = (
            load_additional_arguments()
        )

        base_opts = BaseOpts.BaseOptions(
            "Basestation extension for creating simplified netCDF files",
            additional_arguments=additional_arguments,
            add_option_groups=add_option_groups,
            add_to_arguments=add_to_arguments,
            cmdline_args=cmdline_args,
        )

        global DEBUG_PDB
        DEBUG_PDB = base_opts.debug_pdb

    BaseLogger(base_opts)  # initializes BaseLog

    log_info(
        f"Started processing {time.strftime('%H:%M:%S %d %b %Y %Z', time.gmtime(time.time()))}"
    )

    if not base_opts.mission_dir:
        if hasattr(base_opts, "netcdf_filename") and base_opts.netcdf_filename:
            # TODO assert_type(base_opts.netcdf_filename, pathlib.Path)
            dive_nc_file_names = [base_opts.netcdf_filename]
    else:
        if nc_files_created is not None:
            dive_nc_file_names = nc_files_created
        elif dive_nc_file_names is None:
            # Collect up the possible files
            dive_nc_file_names = MakeDiveProfiles.collect_nc_perdive_files(base_opts)
    if dive_nc_file_names is None:
        log_error("Either mission_dir or netcdf_file must be specified")
        return 1

    for dive_nc_file_name in dive_nc_file_names:
        log_info(f"Processing {dive_nc_file_name}")

        nci = Utils.open_netcdf_file(dive_nc_file_name, "r")

        # A dive file can be read before all its data is in (e.g. no CT yet) - a later run
        # makes the KKYY files, so say what's missing rather than log a traceback
        missing = [v for v in _KKYY_NEEDED_VARS if v not in nci.variables]
        if missing:
            log_warning(
                f"{dive_nc_file_name} lacks {', '.join(missing)} - no KKYY files for this dive (yet)"
            )
            nci.close()
            continue

        try:
            ctd_depth = nci.variables["ctd_depth"][:]
            temperature = nci.variables["temperature"][:]
            salinity = nci.variables["salinity"][:]

            temperature_qc = QC.decode_qc(nci.variables["temperature_qc"][:])
            temperature[temperature_qc != QC.QC_GOOD] = np.nan
            salinity_qc = QC.decode_qc(nci.variables["salinity_qc"][:])
            salinity[salinity_qc != QC.QC_GOOD] = np.nan
            good_points = np.logical_not(
                np.logical_or.reduce(
                    (np.isnan(ctd_depth), np.isnan(temperature), np.isnan(salinity))
                )
            )
            ctd_depth = ctd_depth[good_points]
            temperature = temperature[good_points]
            salinity = salinity[good_points]

            instrument_id = nci.variables["log_ID"].getValue()
            _, down_timestamp, up_timestamp = map(
                time.gmtime, nci.variables["log_gps_time"][:]
            )
            _, down_ddlat, up_ddlat = nci.variables["log_gps_lat"][:]
            _, down_ddlon, up_ddlon = nci.variables["log_gps_lon"][:]
        except KeyError:
            log_error("Problems loading needed variables", "exc")
            continue

        # Navy file formats
        kkyy_up_file_name = dive_nc_file_name.with_suffix(".up_kkyy")
        kkyy_down_file_name = dive_nc_file_name.with_suffix(".dn_kkyy")

        try:
            kkyy_up_file = kkyy_up_file_name.open("w")
        except OSError:
            log_error(
                f"Could not open {kkyy_up_file_name} for writing - skipping output",
                "exc",
            )
            continue
        else:
            log_debug(f"Started processing {kkyy_up_file_name}")
            data_cols = (temperature, salinity)
            # per kkyy specification bin width must be 1m
            obs_up_kkyy, depth_m_up_kkyy, data_cols_bin = MakeMissionProfile.bin_data(
                1.0, WhichHalf.up, False, ctd_depth, data_cols
            )
            temp_cor_up_kkyy = data_cols_bin[0]
            Salinity_up_kkyy = data_cols_bin[1]
            # Need to sort the data in ascending depth order - since this is binned data, we can just reverse the vectors
            obs_up_kkyy = obs_up_kkyy[::-1]
            depth_m_up_kkyy = depth_m_up_kkyy[::-1]
            temp_cor_up_kkyy = temp_cor_up_kkyy[::-1]
            Salinity_up_kkyy = Salinity_up_kkyy[::-1]
            print_kkyy(
                depth_m_up_kkyy,
                temp_cor_up_kkyy,
                Salinity_up_kkyy,
                up_timestamp,
                up_ddlat,
                up_ddlon,
                instrument_id,
                kkyy_up_file,
            )
            kkyy_up_file.close()
            log_debug("Obs, Depth, Temp, Salin")
            for i in range(len(depth_m_up_kkyy)):
                log_debug(
                    "%f,%f,%f,%f"
                    % (
                        obs_up_kkyy[i],
                        depth_m_up_kkyy[i],
                        temp_cor_up_kkyy[i],
                        Salinity_up_kkyy[i],
                    )
                )
            log_debug(f"Finished processing {kkyy_up_file_name}")
            if processed_other_files is not None:
                processed_other_files.append(kkyy_up_file_name)

        try:
            kkyy_down_file = kkyy_down_file_name.open("w")
        except OSError:
            log_error(
                f"Could not open {kkyy_down_file_name} for writing - skipping output",
                "exc",
            )
            continue
        else:
            log_debug(f"Started processing {kkyy_down_file_name}")
            data_cols = (temperature, salinity)
            (
                obs_down_kkyy,
                depth_m_down_kkyy,
                data_cols_bin,
            ) = MakeMissionProfile.bin_data(
                1.0, WhichHalf.down, False, ctd_depth, data_cols
            )
            print_kkyy(
                depth_m_down_kkyy,
                data_cols_bin[0],
                data_cols_bin[1],
                down_timestamp,
                down_ddlat,
                down_ddlon,
                instrument_id,
                kkyy_down_file,
            )
            log_debug("Obs, Depth, Temp, Salin")
            for i in range(len(depth_m_down_kkyy)):
                log_debug(
                    "%f,%f,%f,%f"
                    % (
                        obs_down_kkyy[i],
                        depth_m_down_kkyy[i],
                        data_cols_bin[0][i],
                        data_cols_bin[1][i],
                    )
                )
            kkyy_down_file.close()
            log_debug(f"Finished processing {kkyy_down_file_name}")

            if processed_other_files is not None:
                processed_other_files.append(kkyy_down_file_name)

    log_info(
        "Finished processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )
    return 0


if __name__ == "__main__":
    retval = 0
    try:
        retval = main()
    except SystemExit:
        pass
    except Exception:
        if DEBUG_PDB:
            extype, value, tb = sys.exc_info()
            traceback.print_exc()
            pdb.post_mortem(tb)
        sys.stderr.write(f"Exception in main ({traceback.format_exc()})\n")

    sys.exit(retval)
