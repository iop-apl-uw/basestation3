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

"""Routines for creating mission profile from a Seaglider's dive profiles."""

import contextlib
import cProfile
import dataclasses
import functools
import os
import pathlib
import pdb
import pstats
import sys
import time
import traceback
import typing

import netCDF4
import numpy as np

import BaseDotFiles
import BaseGZip
import BaseNetCDF
import BaseOpts
import FileMgr
import Globals
import GPS
import MakeDiveProfiles
import QC
import Sensors
import Utils
import Utils2
from BaseLog import (
    BaseLogger,
    log_critical,
    log_debug,
    log_error,
    log_info,
    log_warning,
)

DEBUG_PDB = False


def DEBUG_PDB_F() -> None:
    """Enter the debugger on exceptions."""
    if DEBUG_PDB:
        _, __, traceb = sys.exc_info()
        traceback.print_exc()
        pdb.post_mortem(traceb)


# NOTE this is the closest to a ARGO trajectory data set, a set of dives (cycles)
# with the data presented as 1-D arrays of each measurement concatentated together
# and a parallel array indicating cycle for each measurement and A/D (used as a mask)
# QC masks parallel each as well so all data, good and bad, could be included
# but, at present, we don't add any qc variables here (see declarations in BaseNetCDF).
# They could be added trivially since we do no interpretation, but see comment under MMP.
# Again, ARGO uses PRESSURE as the primary axis (not time, which is aux for us, or depth, which is derived from pressure)
@dataclasses.dataclass
class DiveData:
    """What one dive contributes to the timeseries. It joins the mission only once the dive is read without error."""

    dive_num: int
    scalars: dict[str, typing.Any] = dataclasses.field(default_factory=dict)  # one value per dive
    vectors: dict[str, np.ndarray] = dataclasses.field(default_factory=dict)
    info_dims: dict[str, str] = dataclasses.field(default_factory=dict)  # dim_info -> its dimension in this dive
    sizes: dict[str, int] = dataclasses.field(default_factory=dict)  # dimension -> size in this dive


def missing_value(var_name: str, timeseries_val: bool | str = True) -> typing.Any:  # noqa: ANN401 - by the variable's type
    """The value that stands for "no data" in a timeseries variable.

    Args:
        var_name: The variable.
        timeseries_val: The whole-mission config's setting for it - a type code overrides the metadata's.

    Returns:
        Its _FillValue, if it has one; else QC_MISSING for a QC variable, a blank for characters, netCDF's default
        fill value for an integer and NaN for anything else.
    """
    md = BaseNetCDF.nc_var_metadata[var_name]
    if "_FillValue" in md.attributes:
        return md.attributes["_FillValue"]
    if md.nc_data_type == "Q":
        return QC.QC_MISSING
    nc_type = timeseries_val if isinstance(timeseries_val, str) else md.mission_type or md.nc_data_type
    if nc_type == "c":
        return b" "
    if nc_type == "i":
        return netCDF4.default_fillvals["i4"]
    return BaseNetCDF.nc_nan


def log_padded(var_name: str, dive_nums: list[int]) -> None:
    """Logs the dives in which a variable has no data.

    Args:
        var_name: The variable.
        dive_nums: The dives, if any.
    """
    if dive_nums:
        log_info(
            f"{var_name} missing from {len(dive_nums)} dive(s), first {dive_nums[0]}, last {dive_nums[-1]}"
            " - filled with missing values"
        )


def assemble_vectors(
    dives: list[DiveData], timeseries_cfg_d: dict[str, bool | str]
) -> tuple[dict[str, np.ndarray], dict[str, typing.Any]]:
    """Joins the dives' vectors, each as long as its dimension.

    A dimension's size is the sum over the dives that use it, whichever dim_info brought it in. A dive with no data for
    a vector, but with the vector's dimension, contributes missing values.

    Args:
        dives: The dives, in order.
        timeseries_cfg_d: The whole-mission config's timeseries section.

    Returns:
        (the vectors - with a dive number vector for each dimension, nc_info: each dim_info's dimension and each
        dimension's size).
    """
    nc_info_d: dict[str, typing.Any] = {}
    info_dims: dict[str, set[str]] = {}  # more than one for an instrument that migrated
    dim_infos: dict[str, str] = {}  # dimension -> the first dim_info that used it
    var_names: dict[str, None] = {}  # in order of appearance
    for dive in dives:
        for dim_info, dim_name in dive.info_dims.items():
            nc_info_d.setdefault(dim_info, dim_name)
            info_dims.setdefault(dim_info, set()).add(dim_name)
            dim_infos.setdefault(dim_name, dim_info)
        for dim_name, size in dive.sizes.items():
            nc_info_d[dim_name] = nc_info_d.get(dim_name, 0) + size
        var_names.update(dict.fromkeys(dive.vectors))

    vectors: dict[str, np.ndarray] = {}
    for dim_name, dim_info in dim_infos.items():
        vectors[BaseNetCDF.nc_mdp_mmt_vars[dim_info]] = np.concatenate(
            [
                np.full(dive.sizes[dim_name], dive.dive_num, np.int32)
                for dive in dives
                if dim_name in dive.sizes
            ]
        )

    for var_name in var_names:
        dim_info = BaseNetCDF.nc_var_metadata[var_name].dims[0]
        parts = []
        padded = []
        for dive in dives:
            dim_name = dive.info_dims.get(dim_info)
            if dim_name is None and len(info_dims[dim_info]) == 1:
                # Nothing on this dim_info in this dive, but others may share the dimension
                dim_name = nc_info_d[dim_info]
            if dim_name is None or dim_name not in dive.sizes:
                continue
            size = dive.sizes[dim_name]
            values = dive.vectors.get(var_name)
            if values is not None and np.size(values) != size:
                log_error(
                    f"{var_name} has {np.size(values)} values in dive {dive.dive_num}, but {dim_name} is {size}"
                    " - not using them"
                )
                values = None
            if values is None:
                values = np.full(size, missing_value(var_name, timeseries_cfg_d.get(var_name, True)))
                padded.append(dive.dive_num)
            parts.append(np.ravel(values))
        vectors[var_name] = np.concatenate(parts)
        log_padded(var_name, padded)
    return vectors, nc_info_d


def assemble_scalars(
    dives: list[DiveData], timeseries_cfg_d: dict[str, bool | str]
) -> dict[str, list]:
    """Joins the dives' scalars into one list per variable, with an entry for every dive.

    Args:
        dives: The dives, in order.
        timeseries_cfg_d: The whole-mission config's timeseries section.

    Returns:
        The lists.
    """
    scalars: dict[str, list] = {var_name: [] for dive in dives for var_name in dive.scalars}
    for var_name, values in scalars.items():
        padded = []
        for dive in dives:
            if var_name in dive.scalars:
                values.append(dive.scalars[var_name])
            else:
                values.append(np.array(missing_value(var_name, timeseries_cfg_d.get(var_name, True))))
                padded.append(dive.dive_num)
        log_padded(var_name, padded)
    return scalars


def make_mission_timeseries(
    dive_nc_profile_names: list[pathlib.Path], base_opts: BaseOpts.BaseOptions
) -> tuple[int, pathlib.Path | None]:
    """Creates a single time series from a list of dive netCDF files.

    Args:
        dive_nc_profile_names: The dive netCDF files.
        base_opts: Options object.

    Returns:
        (0 for success or 1 for failure, the mission timeseries file - None if not yet named).
    """  # noqa: DOC501,DOC503 - RuntimeError skips a dive; caught in the dive loop
    if base_opts.dump_whole_mission_config:
        Utils.dump_mission_cfg(sys.stdout, BaseNetCDF.nc_var_metadata)
        return (0, None)

    _, timeseries_cfg_d = Utils.whole_mission_cfg(
        base_opts.whole_mission_config, BaseNetCDF.nc_var_metadata
    )

    mission_timeseries_name = None  # not known yet
    instrument_id = None  # not known yet

    # First try for the mission name from the sg_calib_constants.m file
    with contextlib.suppress(Exception):
        mission_timeseries_name = Utils2.get_mission_timeseries_name(base_opts)

    if mission_timeseries_name is None:
        log_warning(
            "Unable to determine timeseries file name from sg_calib_constants.m  - will use per-dive netcdf files",
        )
    else:
        mission_timeseries_name = pathlib.Path(mission_timeseries_name)

    if dive_nc_profile_names is None or dive_nc_profile_names == []:
        log_error(
            "No dive profile names provided to make_mission_timeseries - bailing out"
        )
        return (1, mission_timeseries_name)

    if mission_timeseries_name is not None and not base_opts.force:
        # Check timestamps
        mmt_file_name = pathlib.Path(mission_timeseries_name)
        if mmt_file_name.exists():
            mmt_mtime = mmt_file_name.stat().st_mtime
            for ff in dive_nc_profile_names:
                if pathlib.Path(ff).stat().st_mtime > mmt_mtime:
                    break
            else:
                log_info(
                    f"No new netcdf files found - skipping creation of {mission_timeseries_name}"
                )
                return (2, mission_timeseries_name)

    BaseNetCDF.reset_nc_char_dims()

    # These vectors are related to the CTD's time basis (and dimension).  The CTD
    # (seabird or legato) may be moved from a scicon to truck during a mission
    # (for a Seaglider wired appropriately).  The code below supports a single migration of the CTD
    # and its related vectors
    migratable_ctd_vars = (
        "salinity_qc",
        "ctd_time",
        "dissolved_oxygen_sat",
        "latitude",
        "temperature_raw_qc",
        "conductivity",
        "ctd_depth",
        "latitude_gsm",
        "conductivity_qc",
        "salinity_raw",
        "temperature_qc",
        "conductivity_raw",
        "temperature",
        "temperature_raw",
        "conductivity_raw_qc",
        "longitude",
        "longitude_gsm",
        "ctd_pressure",
        "ctd_pressure_qc",
        "salinity_raw_qc",
        "salinity",
        "pressure",
        "depth",
        "time",
        "speed_gsm",
        "horz_speed_gsm",
        "vert_speed_gsm",
        "speed",
        "horz_speed",
        "vert_speed",
        "sound_velocity",
        "conservative_temperature",
        "absolute_salinity",
        "gsw_sigma0",
        "gsw_sigma3",
        "gsw_sigma4",
        "sigma_t",
    )

    rename_ctd_dim = False
    new_ctd_data_point = "new_ctd_data_point"
    new_ctd_data_info = "new_ctd_data_info"

    ret_val = 0

    dives: list[DiveData] = []
    mission_info_dims: dict[str, str] = {}  # dim_info -> its dimension in the first dive that used it
    master_globals_d = {}
    master_instruments_d = {}
    platform_var = "Seaglider"
    reviewed = True  # assume the best

    # Here's the algorithm:
    # 1) Sort the list of netcdf files per the dive number
    dive_nc_profile_names.sort(key=functools.cmp_to_key(FileMgr.sort_dive))

    # 2) Walk through each netcdf file, open it up and extract the columns needed,
    #    adding to lists as we go
    # We use declarations on BaseNetCDF.nc_var_metadata to decide which vectors to include
    unknown_vars = {}
    for dive_nc_profile_name in dive_nc_profile_names:
        log_debug("Processing %s" % dive_nc_profile_name)
        try:
            if (
                hasattr(base_opts, "stop_processing_event")
                and base_opts.stop_processing_event.is_set()
            ):
                log_warning(
                    "Caught SIGUSR1 perviously - stopping furhter MakeMissionTimeSeries processing"
                )
                return (1, None)
        except AttributeError:
            pass

        try:  # RuntimeError
            dive_num = 0  # impossible dive number
            (
                status,
                globals_d,
                _,
                eng_f,
                calib_consts,
                results_d,
                _,
                nc_info_d,
                instruments_d,
            ) = MakeDiveProfiles.load_dive_profile_data(
                base_opts, False, dive_nc_profile_name, None, None, None, None
            )
            if status == 0:
                raise RuntimeError("Unable to read %s" % dive_nc_profile_name)
            # Just take the file as-is
            # elif status == 2:
            # raise RuntimeError("%s requires updating" % dive_nc_profile_name)

            try:
                dive_num = globals_d["dive_number"]
            except KeyError as e:
                raise RuntimeError(
                    "No dive_number attribute in %s" % dive_nc_profile_name
                ) from e

            if not instrument_id:
                # calib_consts is set; figure out filename, etc.
                try:
                    instrument_id = int(calib_consts["id_str"])
                except Exception:
                    instrument_id = int(base_opts.instrument_id)
                if instrument_id == 0:
                    log_warning("Unable to determine instrument id; assuming 0")

                platform_id = "SG%03d" % instrument_id
                platform_var = globals_d["platform"]

            if not mission_timeseries_name:
                mission_title = Utils.mission_title_basename(calib_consts)
                mission_timeseries_name = base_opts.mission_dir / (
                    "sg%03d_%s_timeseries.nc" % (instrument_id, mission_title)
                )
                log_info(
                    "Making mission timeseries %s from files found in %s"
                    % (mission_timeseries_name, base_opts.mission_dir)
                )

            # process the file
            # See if this dive was skipped, had an error, or is missing variables we require
            try:
                results_d["processing_error"]
            except KeyError:
                pass
            else:
                log_warning(
                    "%s is marked as having a processing error - not including in timeseries"
                    % dive_nc_profile_name
                )
                continue

            try:
                results_d["skipped_profile"]
            except KeyError:
                pass
            else:
                log_warning(
                    "%s is marked as a skipped_profile - not including in timeseries"
                    % dive_nc_profile_name
                )
                continue

            # Joins the mission at the end, once all of the dive has been read
            dive = DiveData(dive_num)
            dive_rename_ctd_dim = False

            # Collect the GPS positions
            try:
                dive.scalars["start_latitude"] = results_d["log_gps_lat"][GPS.GPS_I.GPS2]
                dive.scalars["start_longitude"] = results_d["log_gps_lon"][GPS.GPS_I.GPS2]
                dive.scalars["start_time"] = results_d["log_gps_time"][GPS.GPS_I.GPS2]

                dive.scalars["end_latitude"] = results_d["log_gps_lat"][GPS.GPS_I.GPSE]
                dive.scalars["end_longitude"] = results_d["log_gps_lon"][GPS.GPS_I.GPSE]
                dive.scalars["end_time"] = results_d["log_gps_time"][GPS.GPS_I.GPSE]
            except KeyError as exception:
                raise RuntimeError(
                    "Unable to extract GPS fix data from %s (%s)"
                    % (dive_nc_profile_name, exception.args)
                ) from exception

            # Compute average position
            profile_mean_lat, profile_mean_lon = Utils.average_position(
                results_d["log_gps_lat"][GPS.GPS_I.GPS2],
                results_d["log_gps_lon"][GPS.GPS_I.GPS2],
                results_d["log_gps_lat"][GPS.GPS_I.GPSE],
                results_d["log_gps_lon"][GPS.GPS_I.GPSE],
            )
            dive.scalars["mean_latitude"] = profile_mean_lat
            dive.scalars["mean_longitude"] = profile_mean_lon
            mean_profile_time = (
                (
                    results_d["log_gps_time"][GPS.GPS_I.GPSE]
                    - results_d["log_gps_time"][GPS.GPS_I.GPS2]
                )
                / 2.0
            ) + results_d["log_gps_time"][GPS.GPS_I.GPS2]
            dive.scalars["mean_time"] = mean_profile_time
            dive.scalars["dive_number"] = dive_num

            profile_t = time.gmtime(mean_profile_time)

            dive.scalars["year"] = profile_t.tm_year
            dive.scalars["month"] = profile_t.tm_mon
            dive.scalars["date"] = profile_t.tm_mday
            dive.scalars["hour"] = (
                profile_t.tm_hour + (profile_t.tm_min / 60.0) + (profile_t.tm_sec / 3600.0)
            )
            dive.scalars["dd"] = (
                (profile_t.tm_yday - 1)
                + (profile_t.tm_hour / 24.0)
                + (profile_t.tm_min / 1440.0)
                + (profile_t.tm_sec / 86400.0)
            )

            # Find the deepest sample
            max_depth_sample_index = 0
            max_depth = 0.0
            tmp_sgdepth_m_v = results_d["depth"]
            sg_np = len(tmp_sgdepth_m_v)
            for i in range(sg_np):
                if tmp_sgdepth_m_v[i] > max_depth:
                    max_depth = tmp_sgdepth_m_v[i]
                    max_depth_sample_index = i
            tmp_sgdepth_m_v = None
            # log_debug("Deepest sample = %d (%d)" % (max_depth_sample_index, max_depth))

            dive.scalars["deepest_sample_time"] = results_d[BaseNetCDF.nc_sg_time_var][max_depth_sample_index]

            log_debug("Processing %s" % dive_nc_profile_name)

            # See what is inside
            # add eng_f vector data to results_d so we add those if so marked
            for column in eng_f.columns:
                column_v = eng_f.get_col(column)
                results_d[BaseNetCDF.nc_sg_eng_prefix + column] = column_v

            dive_nc_varnames = list(results_d.keys())
            for dive_nc_varname in dive_nc_varnames:
                try:
                    md = BaseNetCDF.nc_var_metadata[dive_nc_varname]
                except KeyError:
                    try:
                        unknown_vars[dive_nc_varname]
                    except KeyError:
                        # issue the warning once...
                        log_warning(
                            "Unknown variable (%s) in %s - skipping"
                            % (dive_nc_varname, dive_nc_profile_name)
                        )
                        unknown_vars[dive_nc_varname] = dive_nc_profile_name
                    continue

                include_in_mission_profile = md.include_in_mission_profile
                mdp_dim_info = md.dims

                if dive_nc_varname in timeseries_cfg_d:
                    if not timeseries_cfg_d[dive_nc_varname]:
                        continue
                elif not include_in_mission_profile:
                    continue

                # Variable is tagged for adding to the mission profile
                if mdp_dim_info:
                    # We know from ensure_cf_compliance() that this var is a vector
                    mdp_dim_info = mdp_dim_info[0]  # get first (and only) info
                    dim_name = nc_info_d[mdp_dim_info]
                    old_dim_name = mission_info_dims.get(mdp_dim_info, dim_name)
                    if old_dim_name != dim_name:
                        # An instrument has changed dimensions - normally this represents a situation where there are
                        # netcdf files from two different missions (or something equally bad).  However,
                        # for gliders where the CTD has been moved from scicon to the truck (or back) via the new tailboards,
                        # a new set of vectors must be constructed, with a new dimension that is different
                        # then the others

                        if dive_nc_varname not in migratable_ctd_vars:
                            raise RuntimeError(
                                "Differing dim_info %s vs %s for %s in ncfile:%s"
                                % (
                                    old_dim_name,
                                    dim_name,
                                    dive_nc_varname,
                                    dive_nc_profile_name,
                                )
                            )
                        dive_rename_ctd_dim = True
                        log_debug(
                            "Differing dim_info %s vs %s, varname:%s ncfile:%s"
                            % (
                                old_dim_name,
                                dim_name,
                                dive_nc_varname,
                                dive_nc_profile_name,
                            )
                        )
                    dive.vectors[dive_nc_varname] = results_d[dive_nc_varname][:]
                    dive.info_dims[mdp_dim_info] = dim_name
                    dive.sizes[dim_name] = nc_info_d[dim_name]
                else:
                    # per-dive scalars we want to copy
                    # Squeeze to convert (1,) arrays into scalars
                    dive.scalars[dive_nc_varname] = np.squeeze(results_d[dive_nc_varname])

            # All of the dive is in hand - add it to the mission
            reviewed = reviewed and results_d.get("reviewed", False)
            BaseNetCDF.merge_nc_globals(master_globals_d, globals_d)
            BaseNetCDF.merge_instruments(master_instruments_d, instruments_d)
            rename_ctd_dim = rename_ctd_dim or dive_rename_ctd_dim
            mission_info_dims = dive.info_dims | mission_info_dims
            dives.append(dive)

        except KeyboardInterrupt:
            log_error("Keyboard interrupt - breaking out")
            return (1, mission_timeseries_name)
        except RuntimeError as exception:
            log_error("%s - skipping" % (exception.args[0]))
            continue

    if not mission_timeseries_name:
        log_error("Unable to determine timeseries file name - bailing out")
        return (1, mission_timeseries_name)

    mission_nc_var_d, master_nc_info_d = assemble_vectors(dives, timeseries_cfg_d)
    mission_nc_dive_d = assemble_scalars(dives, timeseries_cfg_d)

    if not mission_nc_var_d:
        # If all the dives were skipped, e.g., faroes/jun09/sg105
        log_error("No data for timeseries - bailing out")
        return (1, None)

    times = mission_nc_var_d[BaseNetCDF.nc_sg_time_var]
    times = times[np.isfinite(times)]  # a dive without times is padded
    if not times.size:
        log_error("No valid times for timeseries - bailing out")
        return (1, mission_timeseries_name)
    start_t = time.strftime("%Y%m%d", time.gmtime(times[0]))
    end_t = time.strftime("%Y%m%d", time.gmtime(times[-1]))

    if rename_ctd_dim:
        # A good deal of this is a hack.  In the event that the SBECT migrated from one dimension to
        # another, we need to cons up a new dimension and migrate the relevent variables over there.
        # The dive number, time, depth and pressure variables are dropped in this case to simplify the above code

        # Note - this code assumes that the of the CTD is one-way (scicon to truck). A move back will result
        # in the contributions to this new dimension end up getting dropped from the timeseries file
        dropped_vars = []
        for var in list(mission_nc_var_d.keys()):
            if (
                var.endswith("_dive_number")
                or var == "time"
                or var == "pressure"
                or var == "depth"
            ):
                dropped_vars.append(var)
            if var in migratable_ctd_vars:
                if (var not in dropped_vars) and (
                    new_ctd_data_point not in master_nc_info_d
                ):
                    log_info(
                        f"adding nc_info_d {var}, len {len(mission_nc_var_d[var])}"
                    )
                    master_nc_info_d[new_ctd_data_point] = len(mission_nc_var_d[var])
                    master_nc_info_d[new_ctd_data_info] = new_ctd_data_point
                    BaseNetCDF.register_sensor_dim_info(
                        new_ctd_data_info,
                        new_ctd_data_point,
                        None,
                        data=False,
                        instrument_var=None,
                    )
                BaseNetCDF.nc_var_metadata[var].dims = (new_ctd_data_info,)
            # log_info("%s:%s" % (var, BaseNetCDF.nc_var_metadata[var]))
        for vv in dropped_vars:
            mission_nc_var_d.pop(vv)

    # for k,v in master_nc_info_d.iteritems():
    #    log_info("%s:%s" % (k,v))

    # update globals for this file

    # Timeseries_SG005_20041024_20041105
    master_globals_d["id"] = "Timeseries_SG%03d_%s_%s" % (instrument_id, start_t, end_t)
    master_globals_d["file_version"] = Globals.mission_timeseries_nc_fileversion
    master_globals_d["file_data_type"] = "timeseries"
    now_date = BaseNetCDF.nc_ISO8601_date(time.time())
    master_globals_d["history"] = "Written " + now_date
    if reviewed:
        # update the issued date
        master_globals_d["date_issued"] = now_date

    # Now write the results
    try:
        mission_timeseries_file = Utils.open_netcdf_file(mission_timeseries_name, "w")
    except Exception:
        log_error("Unable to open %s for writing" % mission_timeseries_name)
        return (1, mission_timeseries_name)

    #
    # Set up the netCDF global attributes (header)
    #
    BaseNetCDF.write_nc_globals(mission_timeseries_file, master_globals_d, base_opts)
    instrument_vars = []

    # Was unlimited...
    # total number of concatentated data points over all dives
    created_dims = []
    for _, nc_dim_name in list(BaseNetCDF.nc_mdp_data_info.items()):
        # any registered?  normally only data infos are but see ctd_results_info
        if (
            nc_dim_name
            and nc_dim_name in master_nc_info_d
            and nc_dim_name not in created_dims
        ):  # do we have a size? which implies we have that data (and possibly results)
            log_debug(
                "Creating dimension %s (%s)"
                % (nc_dim_name, master_nc_info_d[nc_dim_name])
            )
            mission_timeseries_file.createDimension(
                nc_dim_name, master_nc_info_d[nc_dim_name]
            )
            created_dims.append(nc_dim_name)  # Do this once

    nc_var_d = {}
    del_attrs = None
    # Allocate variables and assign all the associated variable's data points
    for var in list(mission_nc_var_d.keys()):
        try:
            md = BaseNetCDF.nc_var_metadata[var]
            mdp_dim_info = md.dims
            dim_names = BaseNetCDF.nc_scalar  # assume scalar (should this ever be?)
            mmt_var_aux: dict = {}  # a scalar has nothing to add
            if mdp_dim_info:
                for mdi in mdp_dim_info:
                    dim_name = master_nc_info_d[mdi]
                    dim_names = dim_names + (dim_name,)
                    mmt_var_aux = {}
                    if not rename_ctd_dim:
                        try:
                            instrument_var = master_instruments_d[var]
                            instrument_vars.append(instrument_var)
                            mmt_var_aux.update(
                                {"instrument": instrument_var, "platform": platform_var}
                            )
                        except Exception:
                            pass
            else:  # scalar
                pass

            # Pass value, which is assigned by create_nc_var if present and after possible coercion

            # A note on the code:
            #     timeseries_val=timeseries_cfg_d.get(var, True),
            # below - At this point in the processing, variables that have been marked to not include
            # by timeseries_cfg_d are not in mission_nc_var_d so the lookup is either True, a type code
            # or fails so True it returned.
            value = mission_nc_var_d[var][:]
            nc_var_d[var] = BaseNetCDF.create_nc_var(
                mission_timeseries_file,
                var,
                dim_names,
                False,
                value,
                mmt_var_aux,
                del_attrs,
                timeseries_val=timeseries_cfg_d.get(var, True),
            )

        except KeyError:
            log_error("Unknown result variable %s -- dropped" % var, "exc")

    # Create the per-dive data
    num_dives = len(dives)
    mission_timeseries_file.createDimension(BaseNetCDF.nc_dim_dives, num_dives)
    mission_timeseries_file.createDimension(
        BaseNetCDF.nc_dim_trajectory_info, num_dives
    )  # trajectory
    BaseNetCDF.create_nc_var(
        mission_timeseries_file,
        "trajectory",
        (BaseNetCDF.nc_dim_trajectory_info,),
        True,
        mission_nc_dive_d["dive_number"],
        timeseries_val=True,
    )  # alias

    for var in mission_nc_dive_d:
        # See note on timeseries_val=timeseries_cfg_d.get(var, True) above
        BaseNetCDF.create_nc_var(
            mission_timeseries_file,
            var,
            (BaseNetCDF.nc_dim_dives,),
            False,
            mission_nc_dive_d[var],
            None,
            del_attrs,
            timeseries_val=timeseries_cfg_d.get(var, True),
        )

    BaseNetCDF.create_nc_var(
        mission_timeseries_file,
        platform_var,
        BaseNetCDF.nc_scalar,
        False,
        "%s %s" % (platform_var, platform_id),
        {"call_sign": platform_id},
        timeseries_val=True,
    )

    for instrument_var in Utils.unique(instrument_vars):
        BaseNetCDF.create_nc_var(
            mission_timeseries_file,
            instrument_var,
            BaseNetCDF.nc_scalar,
            False,
            instrument_var,
            timeseries_val=True,
        )

    mission_timeseries_file.sync()
    mission_timeseries_file.close()

    mission_timeseries_name_gz = mission_timeseries_name.with_name(mission_timeseries_name.name + ".gz")
    if base_opts.gzip_netcdf:
        log_info(
            "Compressing %s to %s"
            % (mission_timeseries_name, mission_timeseries_name_gz)
        )
        if BaseGZip.compress(mission_timeseries_name, mission_timeseries_name_gz):
            log_warning("Failed to compress %s" % mission_timeseries_name)
    else:
        if mission_timeseries_name_gz.exists():
            try:
                mission_timeseries_name_gz.unlink()
            except Exception:
                log_error("Couldn't remove %s" % mission_timeseries_name_gz)

    return (ret_val, mission_timeseries_name)


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Command line driver for creating mission timeseries from single dive netCDF files.

    Args:
        cmdline_args: The command line arguments.

    Returns:
        0 for success, 1 for failure.
    """
    base_opts = BaseOpts.BaseOptions(
        "Command line driver for creating mission timeseries from single dive netCDF files",
        cmdline_args=cmdline_args,
    )

    BaseLogger(base_opts)  # initializes BaseLog

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    # Reset priority
    if base_opts.nice:
        try:
            os.nice(base_opts.nice)
        except Exception:
            log_error("Setting nice to %d failed" % base_opts.nice)

    log_info(
        "Started processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )

    # Sensor extensions
    (init_dict, init_ret_val) = Sensors.init_extensions(base_opts)
    if init_ret_val > 0:
        log_warning("Sensor initialization failed")

    # Initialize the FileMgr with data on the installed loggers
    # logger_init(init_dict)

    # Any initialization from the extensions
    BaseDotFiles.process_extensions(("init_extension",), base_opts, init_dict=init_dict)

    # Initialze the netCDF tables
    BaseNetCDF.init_tables(init_dict)

    # Collect up the possible files
    dive_nc_file_names = MakeDiveProfiles.collect_nc_perdive_files(base_opts)

    (ret_val, _) = make_mission_timeseries(dive_nc_file_names, base_opts)
    log_info(
        "Finished processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )
    if ret_val == 2:
        ret_val = 0
    return ret_val


if __name__ == "__main__":
    retval = 1

    # Force to be in UTC
    os.environ["TZ"] = "UTC"
    time.tzset()

    try:
        if "--profile" in sys.argv:
            sys.argv.remove("--profile")
            profile_file_name = (
                pathlib.Path(sys.argv[0]).stem
                + "_"
                + Utils.ensure_basename(
                    time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
                )
                + ".cprof"
            )
            # Generate line timings
            retval = cProfile.run("main()", filename=profile_file_name)
            stats = pstats.Stats(profile_file_name)
            stats.sort_stats("time", "calls")
            stats.print_stats()
        else:
            retval = main()
    except Exception:
        DEBUG_PDB_F()
        log_critical("Unhandled exception in main -- exiting")

    sys.exit(retval)
