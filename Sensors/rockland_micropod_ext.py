#! /usr/bin/env python
# -*- python-fmt -*-

##
## Copyright (c) 2023, 2025 by University of Washington.  All rights reserved.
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

"""Rockland Micropod logdev basestation sensor extension."""

import os
import pathlib
import shutil
import typing

import BaseNetCDF
import Strip1A
from BaseLog import log_error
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
        log_error("No datafile supplied for init_loggers - version mismatch?")
        return -1

    # results are computed in MDP
    init_dict[module_name] = {
        "logger_prefix": "rs",
        "netcdf_metadata_adds": {
            "log_RS_RECORDABOVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Depth above above which data is recorded",
                    "units": "meters",
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RS_PROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which part of the dive to record data for - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RS_XMITPROFILE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={
                    "description": "Which profile to transmit back to the basestation - 0 none, 1 dive, 2 climb, 3 both"
                },
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RS_UPLOADMAX": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={"description": "Max size in bytes to uplaod to the basestation"},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RS_STARTS": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=BaseNetCDF.nc_scalar,
            ),
            "log_RS_NDIVE": NcVarMeta(
                include_in_mission_profile=False,
                nc_data_type="d",
                attributes={},
                dims=BaseNetCDF.nc_scalar,
            ),
        },
    }

    return 1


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
        root, ext = os.path.splitext(fc.full_filename())  # noqa: PTH122 - a glider file name (see FileMgr)
        fragment_1a = root + ".1a" + ext
        ret_val = Strip1A.strip1A(fc.full_filename(), fragment_1a)
        if ret_val:
            log_error("Couldn't strip1a %s" % fc.full_filename())
            shutil.move(fc.full_filename(), fc.mk_base_datfile_name())
        else:
            shutil.move(fragment_1a, fc.mk_base_datfile_name())

        return ret_val
    else:
        log_error(
            "Don't know how to deal with Rockand Micropod file (%s)"
            % fc.full_filename()
        )
        return 1
