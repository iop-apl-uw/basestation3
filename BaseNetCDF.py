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

"""Routines and variables for creating NetCDF files for Seagliders."""

# import configparser
import contextlib
import sys
import time
import typing
import uuid
import warnings

import netCDF4
import numpy as np
from pydantic import ValidationError

import BaseOpts
import Globals
import NODCModel
import QC
import Utils
from BaseLog import log_critical, log_debug, log_error, log_warning
from NcVarMeta import NcVarMeta, describe_errors

nc_inf = np.array([np.inf], dtype=np.float64)[0]  # CF1.4 ensure double
nc_nan = np.array([np.nan], dtype=np.float64)[0]  # CF1.4 ensure double

nc_sg_cal_prefix = "sg_cal_"
nc_sg_log_prefix = "log_"
nc_sg_eng_prefix = "eng_"
nc_gc_prefix = "gc_"
nc_gc_state_prefix = "gc_state_"
nc_gc_msg_prefix = "gc_msg_"


# See http://www.unidata.ucar.edu/software/netcdf-java/formats/DataDiscoveryAttConvention.html
nc_metadata_convention_version = "Unidata Dataset Discovery v1.0"

# NetCDF Climate and Forecast (CF) Metadata Conventions
# see http://www.cgd.ucar.edu/cms/eaton/cf-metadata/CF-current.html#file
# http://cf-pcmdi.llnl.gov/documents/cf-standard-names/standard-name-table/16/cf-standard-name-table.html
# these are attribute conventions and names, not variable name conventions
# check compliantce using http://puma.nerc.ac.uk/cgi-bin/cf-checker.plb
nc_variables_convention_version = "CF-1.6"
# coordinates are for XYZT variables only, see ensure_CF_compliance below
nc_coordinates = "coordinates"
nc_coordinate_vars = {}  # nc_dim_info -> [T_var, X_var, Y_var, Z_var], then a string

# ancillary_variables are for variables that were used in the calculation of the value(s) of the variable
# typically these are calibration constants, etc.
nc_ancillary_variables = "ancillary_variables"


# Support functions for creating and merging global attributes
def nc_ISO8601_date(epoch_time: float) -> str:
    """An epoch time (as time.time()) in the metadata standard's format.

    Args:
        epoch_time: The time.

    Returns:
        e.g. "2026-10-21T16:17:52Z".
    """
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch_time))


# These functions compare date strings for mergers
def nc_earliest_date[T: (str, float)](global_name: str, master_value: T, slave_value: T) -> T:
    """The earlier of two dates (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    return master_value if master_value <= slave_value else slave_value


def nc_latest_date[T: (str, float)](global_name: str, master_value: T, slave_value: T) -> T:
    """The later of two dates (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    return master_value if master_value > slave_value else slave_value


def nc_copy(global_name: str, master_value: object, slave_value: object) -> object:
    """The slave's value (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    return slave_value


def nc_stet(global_name: str, master_value: object, slave_value: object) -> object:
    """The master's value, unchanged (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    return master_value


def nc_identical(global_name: str, master_value: object, slave_value: object) -> object:
    """The master's value; a warning if the slave's differs (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    if master_value != slave_value:
        log_warning(
            "NC global values for %s don't match during merge ('%s' vs. '%s') -- using '%s'"
            % (global_name, str(master_value), str(slave_value), str(master_value))
        )
    return nc_stet(global_name, master_value, slave_value)


def nc_remove(global_name: str, master_value: object, slave_value: object) -> object:
    """None - drop the global (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    return None  # signal to delete the entry from globals


def nc_max[T: (str, float)](global_name: str, master_value: T, slave_value: T) -> T:
    """The larger value (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    return max(master_value, slave_value)


def nc_min[T: (str, float)](global_name: str, master_value: T, slave_value: T) -> T:
    """The smaller value (a global's merge rule).

    Args:
        global_name: The global attribute.
        master_value: The accumulated value.
        slave_value: The value being merged in.

    Returns:
        The merged value.
    """
    return min(master_value, slave_value)


# Quel disaster!  use of the dir(nc_fh) function to get global attributes of an nc file
# means we get all sorts of other python junk (function names, etc.)
# Instead document which globals we write and enter in this dictionary instead
# The associated values describe how to merge values when combining globals lists
# during make_mission_profiles/timeseries:
# [cnf_override,init_fn,merge_fn]

nc_global_variables: dict[str, list[typing.Any]] = {
    "project": [True, nc_copy, nc_stet],  # mission title
    "title": [
        True,
        nc_copy,
        nc_stet,
    ],  # pretty name w/ glider id and mission title (also available separately as sg_cal_mission_title and mission)
    "summary": [True, nc_copy, nc_stet],  # same as title
    "comment": [True, nc_copy, nc_stet],  # optional
    "acknowledgment": [True, nc_copy, nc_stet],  # optional support acknowledgment
    "institution": [True, nc_copy, nc_stet],  # institution running the glider
    # institution will be used if these are not provided
    "creator_name": [True, nc_copy, nc_stet],  # PI name
    "creator_email": [True, nc_copy, nc_stet],  # PI email
    "creator_url": [True, nc_copy, nc_stet],  # PI URL (NOT? project URL?)
    "contributor_name": [True, nc_copy, nc_stet],  # Someone helpful
    "contributor_role": [True, nc_copy, nc_stet],  # How they helped
    "disclaimer": [True, nc_copy, nc_stet],  # optional
    "source": [True, nc_copy, nc_identical],  # NODC required...the vessel id
    "references": [True, nc_copy, nc_stet],  # optional
    # This is used to document NODC accession URL to SG QC Manual at this processing level
    "processing_level": [False, nc_copy, nc_stet],
    "license": [True, nc_copy, nc_stet],  # NODC required
    # This variable duplicates much of the data below but is preserved
    "platform": [
        False,
        nc_copy,
        nc_identical,
    ],  # name of the variable describing the platform (NODC requirement)
    "wmo_id": [False, nc_copy, nc_identical],  # the WMO id assigned to this deployment
    "instrument": [
        False,
        nc_copy,
        nc_stet,
    ],  # name of variables describing the instrument(s) (NODC requirement)
    "glider": [False, nc_copy, nc_identical],  # integer glider number
    "platform_id": [False, nc_copy, nc_identical],  # string SGXXX glider id
    "mission": [False, nc_copy, nc_stet],  # integer mission number
    # per dive profile
    "dive_number": [
        False,
        nc_remove,
        nc_remove,
    ],  # used in mission_timeseries() but not written as a global there
    "start_time": [
        False,
        nc_remove,
        nc_remove,
    ],  # when did dive start (epoch time) or [nc_copy,math.min]
    "seaglider_software_version": [False, nc_copy, nc_identical],
    # make_mission_profiles/timeseries assign these directly
    "file_data_type": [False, nc_remove, nc_remove],
    "binwidth": [False, nc_remove, nc_remove],
    # what format and content for each NC file
    "file_version": [False, nc_remove, nc_remove],  # caller sets
    # write_nc_globals or callers assign these directly
    "history": [
        False,
        nc_remove,
        nc_remove,
    ],  # file processing history: when file was written, possible other stuff (processing history?)
    # Which version of the basestation and QC level processed the file?
    "base_station_version": [False, nc_remove, nc_remove],
    "base_station_micro_version": [False, nc_remove, nc_remove],
    "quality_control_version": [False, nc_remove, nc_remove],
    "Conventions": [
        False,
        nc_remove,
        nc_remove,
    ],  # Climate and Forecast (CF) metadata variable conventions
    # If the file uses the CF convention (and the Convention attribute indicates this),
    # THREDDS will assume the standard_name values are from the CF convention standard name table.
    # http://cf-pcmdi.llnl.gov/documents/cf-standard-names/standard-name-table/16/cf-standard-name-table.html
    "standard_name_vocabulary": [False, nc_copy, nc_identical],
    "magcalfile_contents": [
        False,
        nc_copy,
        nc_stet,
    ],  # If the heading data was corrected with a new TCM2MAT style file
    # this variable contains the contents of that file
    "auxmagcalfile_contents": [
        False,
        nc_copy,
        nc_stet,
    ],  # If the heading data for the auxcompass was corrected with a new TCM2MAT style file
    # this variable contains the contents of that file
    # global attribute conventions
    # These are used to index datasets for NODC etc
    "Metadata_Conventions": [False, nc_copy, nc_identical],
    "featureType": [False, nc_copy, nc_identical],
    "cdm_data_type": [False, nc_copy, nc_identical],
    "nodc_template_version": [False, nc_copy, nc_identical],
    # http://gcmd.nasa.gov/Resources/valids/archives/keyword_list.html
    # GCMD_Science_Keywords.pdf
    "keywords_vocabulary": [False, nc_copy, nc_identical],  # required
    "keywords": [True, nc_copy, nc_stet],  # TODO parse and merge
    # http://www.nodc.noaa.gov/General/NODC-Archive/seanamelist.txt
    # names only, no codes, e.g., "Labrador Sea"
    "sea_name": [
        True,
        nc_copy,
        nc_stet,
    ],  # In fact, merge unique but this often suffices
    "date_created": [False, nc_remove, nc_remove],  # when initially created
    "date_modified": [
        False,
        nc_remove,
        nc_remove,
    ],  # latest date any raw data src changed?
    "date_issued": [False, nc_remove, nc_remove],  # when last written
    "publisher_name": [
        True,
        nc_copy,
        nc_stet,
    ],  # optional: organization that will be distributing the data
    "publisher_email": [True, nc_copy, nc_stet],  # optional: publisher email
    "publisher_url": [True, nc_copy, nc_stet],  # optional
    "uuid": [False, nc_remove, nc_remove],
    "id": [False, nc_remove, nc_remove],
    "naming_authority": [False, nc_copy, nc_identical],
    # TODO much discussion amongst the complaince chaps about the use of *_resolution attributes or *_accuracy attributes
    # *_resolution implies a measure of the interval between actual measurements, hence the *density* of actual measurements
    # *_accuracy implies what the instrument can resolve, hence its maximum resolution as opposed to actual resolution
    "time_coverage_start": [False, nc_copy, nc_earliest_date],
    "time_coverage_end": [False, nc_copy, nc_latest_date],
    # DEAD 'time_coverage_units':[False,nc_copy,nc_identical], # How different from resolution?
    # DEAD 'time_coverage_duration':[False,nc_remove,nc_remove], # if we expose this we need to calculate from ISO start/stops
    "time_coverage_resolution": [False, nc_copy, nc_identical],
    # geospatial bounding box of dataset
    # geospatial_lat/lon are set only in profiles where they can be computed
    "geospatial_lat_min": [False, nc_copy, nc_min],
    "geospatial_lat_max": [False, nc_copy, nc_max],
    "geospatial_lat_units": [False, nc_copy, nc_identical],
    "geospatial_lat_resolution": [False, nc_copy, nc_identical],
    "geospatial_lon_min": [False, nc_copy, nc_min],
    "geospatial_lon_max": [False, nc_copy, nc_max],
    "geospatial_lon_units": [False, nc_copy, nc_identical],
    "geospatial_lon_resolution": [False, nc_copy, nc_identical],
    "geospatial_vertical_min": [False, nc_copy, nc_min],
    "geospatial_vertical_max": [False, nc_copy, nc_max],
    "geospatial_vertical_units": [False, nc_copy, nc_identical],
    "geospatial_vertical_resolution": [False, nc_copy, nc_identical],
    "geospatial_vertical_positive": [False, nc_copy, nc_identical],
}


# There are several possibilities at each step:
# key/value present in master and slave: merge and decide which value to use
# key/value present in slave but absent in master: decide if slave should be copied
# NOT HANDLED: key/value present in master but absent in slave: decide if master should be removed
# key/value absent in master and slave -- nothing to do; caller will fill if need be
def merge_nc_globals(master_globals_d: dict, slave_globals_d: dict) -> None:
    """Merges netCDF global attributes from slave into master, by each global's merge rule.

    Args:
        master_globals_d: The accumulating globals (updated).
        slave_globals_d: Globals that might update master.
    """
    for key, slave_value in list(slave_globals_d.items()):
        try:
            merge_fns = nc_global_variables[key]
        except KeyError:
            # unknown global
            # remove it and note it here
            log_warning(f"Unknown NC global attribute during merge '{key}' -- skipping")
            merge_fns = (False, nc_remove, nc_remove)

        _, init_fn, merge_fn = merge_fns
        try:
            # values for both master and slave: merge
            master_value = master_globals_d[key]
            master_value = merge_fn(key, master_value, slave_value)
        except KeyError:
            # Nothing on the master: init
            master_value = init_fn(key, None, slave_value)

        if master_value:
            master_globals_d[key] = master_value
        else:
            with contextlib.suppress(KeyError):
                del master_globals_d[key]  # remove it if it exists


def merge_instruments(master_instruments_d: dict, slave_instruments_d: dict) -> None:
    """Combines the slave's instruments into the master's.

    Args:
        master_instruments_d: The accumulating instruments (updated).
        slave_instruments_d: Instruments to add.
    """
    for key, slave_value in list(slave_instruments_d.items()):
        try:
            # values for both master and slave: merge
            master_value = master_instruments_d[key]
            master_value = nc_identical(key, master_value, slave_value)
        except KeyError:
            # Nothing on the master: init
            master_value = nc_copy(key, None, slave_value)

        if master_value:
            master_instruments_d[key] = master_value
        else:
            with contextlib.suppress(KeyError):
                del master_instruments_d[key]  # remove it if it exists


def update_globals_from_nodc(base_opts: BaseOpts.BaseOptions, globals_d: dict) -> None:
    """Updates globals_d from the site, group (--group_etc) and mission NODC.yml files, if any.

    Checked and merged by NODCModel (site, then group, then mission, each overriding
    the earlier ones; a null leaves the earlier or default value). A bad key is dropped and an unusable
    file skipped, each logged at file:line with the NODC_CONFIG alert; the rest
    still applies. Check a mission's files with NODCModel.py check_merged.

    Args:
        base_opts: The options (basestation_etc, group_etc, mission_dir).
        globals_d: The globals (updated).
    """
    result = NODCModel.load_merged(NODCModel.config_files(base_opts))
    for change in result.changes:
        log_debug(change)
    for warning in result.warnings:
        log_warning(warning)
    for problem in result.problems:
        log_error(problem, alert="NODC_CONFIG")
    for k, v in result.values.items():
        log_debug(f"Updating {k} to {v}")
        globals_d[k] = v


def form_NODC_title(instruments: list[str], nodc_globals_d: dict, nc_globals_d: dict, mission_title: str) -> str:
    """Forms an NODC-acceptable title for a per-dive netCDF file (NODC asks for it, for search).

    Args:
        instruments: The dive's instruments.
        nodc_globals_d: The NODC globals.
        nc_globals_d: The file's globals.
        mission_title: The mission's title.

    Returns:
        The title.
    """
    # We always report 'physical' (e.g., CT, depth, etc.) info
    data_types = ["physical"]
    for instrument in instruments:
        try:
            data_type = nc_instrument_to_data_kind[instrument]
            if data_type not in data_types:
                data_types.append(data_type)
        except KeyError:
            pass
    try:
        sea_name = nodc_globals_d["sea_name"]
        sea_name = f" in the {sea_name}"
    except KeyError:
        sea_name = ""  # Not compliant yet...
    # NOTE: The word 'deployed' is critical to NODC automated processing
    # They use the text up to and including this word to name the accession
    phrase = "%s data collected from Seaglider %s during %s%s deployed on %s"
    title = phrase % (
        Utils.Oxford_comma(data_types).capitalize(),
        nc_globals_d["platform_id"],
        mission_title,
        sea_name,
        time.strftime("%Y-%m-%d", time.gmtime(nc_globals_d["start_time"])),
    )
    return title


# See load_dive_profile_data() in MDP for the 'reader'
def write_nc_globals(nc_file: netCDF4.Dataset, globals_d: dict, base_opts: BaseOpts.BaseOptions) -> None:
    """Writes global attributes to a netCDF file.

    Args:
        nc_file: The writable netCDF file.
        globals_d: The globals.
        base_opts: The options.
    """
    # Ensure these global attribute values on any new file we write
    now_date = nc_ISO8601_date(time.time())
    # local_date = time.asctime(time.localtime(time.time()))
    # Refinement of id, which the caller provides.  Reverse-DNS naming of naming authority recommended, hence:
    globals_d["naming_authority"] = "edu.washington.apl"

    # http://gcmd.nasa.gov/Resources/valids/archives/keyword_list.html
    # GCMD_Science_Keywords.pdf
    # Use only the most specific keywords
    # TODO add Oxygen if O2 sensor
    # TODO what about Ocean Currents, Upwelling/Downwelling?
    globals_d["keywords_vocabulary"] = (
        "NASA/GCMD Earth Science Keywords Version 6.0.0.0"
    )
    # The truck w/ a CTD provides these
    globals_d["keywords"] = (
        "Water Temperature, Conductivity, Salinity, Density, Potential Density, Potential Temperature"
    )
    globals_d["processing_level"] = Globals.quality_control_version
    # TODO Submit updated docs/SQCM.html to NODC.DataOfficer@noaa.gov for archival
    # List accession URL to Seaglider_Quality_Control_Manual.html versions here
    globals_d["references"] = (
        "http://data.nodc.noaa.gov/accession/0092291"  # v1.10, archived 7/18/2012
    )

    # caller sets history and date_issued as appropriate
    # we set date_created if apparently for the first time
    # even --force will maintain this date so only reset if you waste the nc file

    # It is all very unclear the difference between date_issued and date_modified
    # Does it mean when the raw data was modified? when the results were changed?
    # vs. when the data was made available to the public or simply put into this form?
    # We take
    # OR when they decide to submit to NODC etc. (which means 'updating' just the date on transmission)
    if "date_created" not in globals_d:  # set once
        globals_d["date_created"] = now_date
    # last time run (date_issued)
    # TODO: distinguish when the raw data was modified (updated files) or when the results were last modified (alg changes)?
    # or simply --forced??  or change of nc format or QC level...
    globals_d["date_modified"] = now_date
    # update uuid each time written
    globals_d["uuid"] = str(uuid.uuid1())
    # How we made this file
    globals_d["base_station_version"] = Globals.basestation_version
    # PYTHON3 TODO - Should we plumb in something that is the "near" equivalent
    # globals_d['base_station_micro_version'] = Utils.get_svn_version()
    globals_d["base_station_micro_version"] = 0
    globals_d["quality_control_version"] = Globals.quality_control_version
    globals_d["Metadata_Conventions"] = (
        nc_metadata_convention_version  # globals metadata conventions
    )
    globals_d["Conventions"] = (
        nc_variables_convention_version  # variable metadata conventions
    )
    globals_d["standard_name_vocabulary"] = (
        nc_variables_convention_version  # variable metadata conventions
    )
    # See http://www.nodc.noaa.gov/data/formats/netcdf and the trajectory template in particular:
    # http://www.nodc.noaa.gov/data/formats/netcdf/trajectoryIncomplete.cdl
    globals_d["featureType"] = "trajectory"
    globals_d["cdm_data_type"] = "Trajectory"  # required ACDD
    globals_d["nodc_template_version"] = "NODC_NetCDF_Trajectory_Template_v0.9"
    # NODC.cnf globals_d['license'] = 'These data may be redistributed and used without restriction.'

    update_globals_from_nodc(base_opts, globals_d)

    for key, value in list(globals_d.items()):
        try:
            nc_global_variables[key]
        except KeyError:
            log_warning(f"Unknown NC global attribute '{key}'")
            # fall through and write it anyway
            # load_dive_profile_data() will not return it, however
        setattr(nc_file, key, value)  # write as global attribute


# Main data table dimension names

# Each sensor has one or more data vectors collected on possibly
# differing time grids. Each sensor may or may not have a set of
# corrected (and dervied) quantities from those vecors and, depending
# on the requirements for the corrections, not all raw data and times
# will be used (see gpctd). Thus for each vector we write to an nc file
# we need to keep a record of which dimension we should use and, for
# doc and conversion purpose, which time var corresponds to that
# dimension.

# However, some instruments, notably all the sensors on a truck-only
# mission, all share the same dimension (sg_data_point) and time var
# (sg_epoch_time_s_v).  Further so do all the derived quantities.
# Rather than needlessly duplicating time data and adding more
# dimensions to the file, we'd like to reuse this one dimension.

# To that end, we define a dimension 'info' for each sensor and
# another for any results they might have.  So, for example, we have
# sg_data_info, gpctd_data_info, and sbect_data_info for CTD raw data
# info and ctd_results_info for the corrected and derviced quantiies.
# These 'info' are used to index into a dict to the actual dimensions
# used to describe the data for a particular file.  In one
# ctd_results_info might point to sg_data_point, in another
# gpctd_data_info if no points were dropped.  If points were dropped,
# it might point to ctd_data_point.

# Each info is registered with its default dimension name and that
# dimension's nc time var.  This registration forms only a default
# association which might get reassigned during processing.  The
# registration also declares whether the corresonding vectors are raw
# data or derived and corrected quantities.

# Further, each nc vector var is annotated with its info.  This is
# used during make_dive_profile() and make_mission_timeseries() to
# write the vector with the appropriate dimension.
# (make_mission_profiles() uses the info data to decimate all data to
# sg_data_point dimesnions before binning and writes each included
# vector with a set of new dimensions.)

# So, here are the rules for adding a new sensor:
# 1. Decide on unique names for their nc_var vectors of raw data
# 2. Define a <sensor>_data_info and a <sensor>_data_point dimension.
# 3. Determine what the associated nc time var is associated with the data (could be mew or shared)
# 4. If there are dervied quantities, create a <sensor>_result_info and <sensor>_result_point dimension
# 5. Mark each nc_var declaration with the proper data or result info.
# 6. If you have derived quantities, mark those to be incldued in MMP and MMT, but not the raw data.
#    Otherwise, mark the raw data to be included.
# 7. Add a registration statement to the sensor init_sensor() call for the data info and for any result info.

# mdp_dim_info tags:
# nc_scalar is used for scalars of all kinds
# DEAD nc_scalar = None
nc_scalar = ()

nc_trajectory_info = "trajectory_info"
nc_dim_trajectory_info = "trajectory"  # for CF compliance

nc_gps_info_info = "gps_info_info"
nc_dim_gps_info = "gps_info"  # rather than 'gps_time'

nc_gc_event_info = "gc_event_info"
nc_dim_gc_event = "gc_event"  # rather than 'gc_time'

nc_gc_state_info = "gc_state_info"
nc_dim_gc_state = "gc_state"  # rather than 'gc_time'

nc_tc_prefix = "tc_"
nc_tc_event_info = "tc_event_info"
nc_dim_tc_event = "tc_event"

nc_sg_data_info = "sg_data_info"  # eng
nc_dim_sg_data_point = "sg_data_point"  # rather than 'time'
nc_sg_time_var = (
    "time"  #  Legacy name of the variable.  Should have been sg_time but so it goes
)

nc_gpctd_data_info = "gpctd_data_info"  # gpctd
nc_sbect_data_info = "sbect_data_info"  # from scicon
nc_legato_data_info = "legato_data_info"  # from scicon_ext

nc_ctd_results_info = "ctd_results_info"  # derived CT and flight data from some CTD
nc_dim_ctd_data_point = (
    "ctd_data_point"  # because of possible truncation, can't always inherit data info
)
nc_ctd_time_var = "ctd_time"

#

# NOTE: Attempting to use unlimited variables via, e.g., createDimension(nc_dim_sg_data_point, None)
# does not work with netcdf on Mac OS X (at least) BUG
# You get strange values such as:
#  1.17522270165415e+214, 3.94101298290848e+180, 2.00461966079972e-313, ...
# for conductivity, etc. and other doubles.
# Issue avoided if you give explicit dimension size...

# There was a move to make the dimension name and the time variable be derivable from one another
# Thus we would have sg_time to sg_data_point, aa4330_data_point from aa4330_time, etc.
# But for legacy reasons we stick w/ the original name allowing us to read older nc files and not change doc
# If we change this to 'sg_time' you must bump the mission_*_nc_fileversion and required_nc_fileversion by 0.01

# Each instrument eventually will have its own dimensions for the points it creates
# In the case of unpumped CTs, these are 1:1 (since the glider controls it) but we declare it all anyway

# make similar dimensions for sbe43, optode, wetlabs, etc.

# called from init_sensors, which registers the truck info as well


# Set (and reset) by set_globals() - declared here so type checkers know them
nc_mdp_data_info: dict[str, str]  # info -> dim_name
nc_mdp_time_vars: dict[str, str]  # registered dim_name -> time_var
nc_mdp_instrument_vars: dict[str, str]  # dim_info to instrument variable
nc_mdp_mmt_vars: dict[str, str]  # registered dim_name -> constructed var to hold dive numbers in MMT
nc_data_infos: list[str]  # registered infos with time_vars
nc_instrument_to_data_kind: dict[str, str]  # e.g., sbe41 => 'physical', etc.
nc_dim_profile: str
nc_dim_depth: str
nc_dim_dives: str
nc_char_dims: dict[int, str]
nc_string_dim_format: str
nc_var_metadata: dict[str, NcVarMeta]
ensure_long_names: bool
after_static_check: bool


def set_globals() -> None:
    """Allows global varaibles to be reset externally."""
    global \
        nc_mdp_data_info, \
        nc_mdp_time_vars, \
        nc_mdp_instrument_vars, \
        nc_mdp_mmt_vars, \
        nc_data_infos, \
        nc_instrument_to_data_kind, \
        nc_dim_profile, \
        nc_dim_depth, \
        nc_dim_dives, \
        nc_char_dims, \
        nc_string_dim_format, \
        nc_var_metadata, \
        ensure_long_names, \
        after_static_check
    ##########
    nc_mdp_data_info = {}  # info -> dim_name or None
    nc_mdp_time_vars = {}  # registered dim_name -> time_var
    nc_mdp_instrument_vars = {}  # dim_info to instrument variable
    nc_mdp_mmt_vars = {}  # registered dim_name -> constructed var to hold dive numbers in MMT
    nc_data_infos = []  # registered infos with time_vars
    # TODO add keywords for data types as well so we can compose keywords globals
    nc_instrument_to_data_kind = {}  # e.g., sbe41 => 'physical', etc.

    # make_mission_profiles() writes all matricies with dimensions (profile,depth) based on included binned vectors
    nc_dim_profile = "profile"  # for make_mission_profiles()  matricies
    nc_dim_depth = "depth"  # for make_mission_profiles()  matricies

    # dimension for the accumulated scalars, one per included dive
    nc_dim_dives = "dive"  # for make_mission_timeseries() matricies

    # a dictionaary mapping from string length to a string dimension for reuse by the current file being written
    # callers reset this global for each new NC file you write
    nc_char_dims = {}
    nc_string_dim_format = "string_%d"  # was "STRING%d" per ARGO

    # Metadata for netCDF data
    # One NcVarMeta per variable; see NcVarMeta.py for the fields. One that isn't valid raises here, at import
    # The dictionary of attributes is arbitrary, but the commonly expected ones are:

    #   description - one line description of the variables

    #   units - units the variable is expressed in
    #      CF1.4 -- there are rules for composing units that must be followed
    #      CF1.4: units need to be SI and must follow the conventions found in:
    #      Prefixes:       http://www.unidata.ucar.edu/software/udunits/udunits-2/udunits2-prefixes.xml
    #      Base units:     http://www.unidata.ucar.edu/software/udunits/udunits-2/udunits2-base.xml
    #      Derived units:  http://www.unidata.ucar.edu/software/udunits/udunits-2/udunits2-derived.xml
    #      Acceptable:     http://www.unidata.ucar.edu/software/udunits/udunits-2/udunits2-accepted.xml
    #      Non-SI:         http://www.unidata.ucar.edu/software/udunits/udunits-2/udunits2-common.xml

    #   standard_name - the generally accepted oceangraphic name for this variable (that is, the netCDF name
    #                   may include instrument of origin details or other qualifiers)
    #   standard_name values are constrained by CF1.4; see the table. otherwise use 'long_name' if you must
    #   ONLY use standard_value for the main variables you want oceanographers to use
    #   e.g., see salinity_raw (long_name) and salinity (standard_name: sea_water_salinity)
    #   http://cf-pcmdi.llnl.gov/documents/cf-standard-names/standard-name-table/14/cf-standard-name-table.html

    # NOTE: if you change the format of the table, don't forget to update the metadata in ./Sensors modules

    # Constraints:
    # - Always add a default type, even though we try to infer from values if given
    # - All qc variables should declare their type as nc_qc_type (see comment in QC.py) and should declare units,
    #        if necessary, as 'qc_flag' for compliance conversion
    # - Do NOT use 'missing_value', which is deprecated in CF1.4 (but NOT CF1.5, sigh); use '_FillValue' for missing or undefined values
    #   add _FillValue only if some data points are truely missing, e.g., unsampled or based on unsampled data
    #   NOTE: _FillValue are handled differently for different vectors and then for only a few of them
    #   all variables used in timeseries (include in mission file == True or with [D] and [P] in description string) should have an appropriate _FillValue
    # - timeseries code assumes all variables declared for inclusion will *always* be present in processed dives, even if just filled with _FillValue

    nc_var_metadata = {
        # The platform variable; NODC requires the name 'glider'
        "glider": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"nodc_name": "glider"},
            dims=nc_scalar,
        ),
        "compass_timeouts_times_truck": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                # Do not specify - xarray gets horribly confused if the units are supplied
                # (as for the <instrument>_timeouts_times_<cast> variables in Utils2.py)
                # "units": "seconds since 1970-1-1 00:00:00",
                "description": "compass epoch times for of timeouts truck",
            },
            dims=nc_scalar,
        ),
        "compass_timeouts_truck": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "compass total number of samples timed out on truck"},
            dims=nc_scalar,
        ),
        "sg_cal_id_str": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": "Three digit vehicle identification string"},
            dims=nc_scalar,
        ),
        "sg_cal_mission_title": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": "Description of mission"},
            dims=nc_scalar,
        ),
        # Normally a number but we require it as a string
        # Typically has the form: a8xxnnnn where a is some region indicator (where launched)
        # Can be preceded with Q (hence the string requirement) if the data might go to TESAC
        "sg_cal_wmo_id": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": "The WMO id assigned to this deployment"},
            dims=nc_scalar,
        ),
        # motor limits and rates (UNUSED--look at $PITCH_MAX, etc...)
        # These are never used but we have them here to record them without complaint from legacy sg_calib_constants.m files
        "sg_cal_pitch_max_cnts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_pitch_min_cnts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_roll_max_cnts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_roll_min_cnts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_vbd_cnts_per_cc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_vbd_max_cnts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_vbd_min_cnts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_pump_rate_intercept": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_pump_rate_slope": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_pump_power_intercept": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_pump_power_slope": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        # buoyancy parameters
        "sg_cal_volmax": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Maximum displaced volume of the glider", "units": "m^3"},
            dims=nc_scalar,
        ),
        # DEAD 'sg_cal_vbd_change_rate' : [False, 'd', {'description':'Buoyancy loss rate of vehicle during deployment', 'units':'cc/day'}, nc_scalar],
        "sg_cal_mass": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Mass of the glider", "units": "kg"},
            dims=nc_scalar,
        ),
        "sg_cal_mass_comp": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Mass of the compressee", "units": "kg"},
            dims=nc_scalar,
        ),
        "sg_cal_abs_compress": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "SG vehicle compressibility", "units": "cc/dbar"},
            dims=nc_scalar,
        ),
        "sg_cal_therm_expan": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "SG thermal expansion coeff",
                "units": "cc/degrees_Celsius",
            },
            dims=nc_scalar,
        ),
        "sg_cal_temp_ref": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Reference temperature for SG thermal expansion calculation",
                "units": "degrees_Celsius",
            },
            dims=nc_scalar,
        ),
        # hydrodynamic parameters
        "sg_cal_rho0": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Typical expected density of seawater for this deployment",
                "units": "kg/m^3",
            },
            dims=nc_scalar,
        ),
        "sg_cal_hd_a": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Hydrodynamic lift factor for given hull shape (1/degrees of attack angle)"
            },
            dims=nc_scalar,
        ),
        "sg_cal_hd_b": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Hydrodynamic drag factor for given hull shape (Pa^(-1/4))"
            },
            dims=nc_scalar,
        ),
        "sg_cal_hd_c": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Hydrodynamic induced drag factor for given hull shape (1/radians^2 of attack angle)"
            },
            dims=nc_scalar,
        ),
        "sg_cal_hd_s": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "fraction",
                "description": "How the drag scales by shape (-1/4 for SG per Eriksen, et al.)",
            },
            dims=nc_scalar,
        ),
        "sg_cal_solve_flare_apogee_speed": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "Whether to solve for accelerated speeds during flare and apogee"
            },
            dims=nc_scalar,
        ),
        # Sparton compass pitch and roll coeffients, used to invert correction if desired
        "sg_cal_sparton_pitch0": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_sparton_pitch1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_sparton_pitch2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_sparton_pitch3": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        # Currently we do not adjust roll but record the parameters if they want...
        "sg_cal_sparton_roll0": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_sparton_roll1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_sparton_roll2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_sparton_roll3": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        # SBECT 41 coefficients
        "sg_cal_calibcomm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),
        "sg_cal_c_g": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_c_h": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_c_i": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_c_j": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_cpcor": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Nominal compression factor of conductivity tube with pressure"
            },
            dims=nc_scalar,
        ),
        "sg_cal_ctcor": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Nominal thermal expansion factor of a cube of boro-silicate glass"
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbe_cond_freq_max": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "SBE41 maximum permitted conductivity frequency",
                "units": "Hz",
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbe_cond_freq_min": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "SBE41 minimum permitted conductivity frequency",
                "units": "Hz",
            },
            dims=nc_scalar,
        ),
        "sg_cal_t_g": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_t_h": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_t_i": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_t_j": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "sg_cal_sbe_temp_freq_max": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "SBE41 maximum permitted temperature frequency",
                "units": "Hz",
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbe_temp_freq_min": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "SBE41 minimum permitted temperature frequency",
                "units": "Hz",
            },
            dims=nc_scalar,
        ),
        # User-specified adjustments to raw data, if any
        "sg_cal_cond_bias": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "mS/cm", "description": " Conductivity bias"},
            dims=nc_scalar,
        ),
        "sg_cal_depth_bias": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Depth bias of pressure sensor"},
            dims=nc_scalar,
        ),
        "sg_cal_depth_slope_correction": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Correction factor to apply to truck depth to compensate for data with incorrect pressure slope"
            },
            dims=nc_scalar,
        ),
        "sg_cal_pitchbias": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "degrees", "description": "Pitch sensor bias"},
            dims=nc_scalar,
        ),
        "sg_cal_rollbias": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "degrees", "description": "Roll sensor bias"},
            dims=nc_scalar,
        ),
        "sg_cal_temp_bias": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "degrees_Celsius", "description": "Temperature bias"},
            dims=nc_scalar,
        ),
        "sg_cal_vbdbias": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "cc", "description": "VBD bias"},
            dims=nc_scalar,
        ),
        "sg_cal_min_stall_speed": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "cm/s",
                "description": "Minimum likely speed for vehicle, else stalled",
            },
            dims=nc_scalar,
        ),
        "sg_cal_max_stall_speed": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "cm/s",
                "description": "Maximum likely speed for vehicle, else stalled",
            },
            dims=nc_scalar,
        ),
        "sg_cal_min_stall_angle": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "degrees", "description": "Minimum flight angle, else stalled"},
            dims=nc_scalar,
        ),
        "sg_cal_sg_configuration": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "The general configuration of the glider"},
            dims=nc_scalar,
        ),
        # Cell interior geometry
        "sg_cal_sg_ct_geometry": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "The geometry of the CT sensor itself"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_x_T": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Cell mouth to thermistor x offset", "units": "meters"},
            dims=nc_scalar,
        ),  # relative to center of cell mount
        "sg_cal_sbect_z_T": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Cell mouth to thermistor z offset", "units": "meters"},
            dims=nc_scalar,
        ),  # relative to center of cell mount
        "sg_cal_sbect_x_m": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Length of mouth portion of cell", "units": "meters"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_r_m": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Radius of mouth portion of cell", "units": "meters"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_cell_length": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "meters",
                "description": "Combined length of the 2 narrow (sample) portions of cell",
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbect_r_n": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Radius of narrow portion of cell"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_r_w": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Radius of wide portion of cell"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_x_w": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Length of wide portion of cell"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_C_d0": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Measured cell drag coefficient"},
            dims=nc_scalar,
        ),  # (1.2 for the original SG cell mount before SG105, 2.4 for new style)
        # Cell type and response factors
        "sg_cal_sg_ct_type": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "units": "flag",
                "description": "The type of CT sensor (original, gun, pumped)",
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbect_unpumped": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "flag", "description": "Whether the CTD is pumped or not"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_tau_T": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "seconds", "description": "Thermistor response (from Seabird)"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_gpctd_tau_1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Time delay between thermistor and mouth of conductivity tube in pumped CTD",
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbect_gpctd_u_f": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "cm/s",
                "description": "Tube flow speed for continuous pumped CTD",
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbe_cond_freq_offset": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "Hz", "description": "Conductivity frequency offset"},
            dims=nc_scalar,
        ),
        "sg_cal_sbe_temp_freq_offset": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "Hz", "description": "Temperature frequency offset"},
            dims=nc_scalar,
        ),
        # Non-modal correction (DEAD)
        # TODO: maintain this definition but declare it dead so we can read it from old files but drop it in new files
        # Add 'DEAD' tag to metadata with first version no longer supporting it. If dead, return none from create_nc_var() immediately.
        # TODO: add PCor to sbe43_ext.py and declare DEAD, remove code in MDP::load_dive_profile_data()
        "sg_cal_sbect_tau_w_min": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Minimum thermal response time of the glass/epoxy tube",
            },
            dims=nc_scalar,
        ),  # DEAD UNUSED
        "sg_cal_sbect_u_r": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "m/s", "description": "Thermal inertia response rolloff speed "},
            dims=nc_scalar,
        ),  # DEAD UNUSED
        # Modal correction
        "sg_cal_sbect_modes": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Number of modes to use for thermal-inertia correction"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_inlet_bl_factor": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Scale factor for inlet boundary layer formation"},
            dims=nc_scalar,
        ),
        "sg_cal_sbect_Nu_0i": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Scale factor for unmodeled flow disruption to interior flow Biot number"
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbect_Nu_0e": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Scale factor for unmodeled flow disruption to exterior flow Biot number"
            },
            dims=nc_scalar,
        ),
        # Cell installation geometry wrt pressure sensor
        "sg_cal_sg_sensor_geometry": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "How the CT is mounted with respect to the SG pressure sensor"
            },
            dims=nc_scalar,
        ),
        "sg_cal_glider_xT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Glider x coord of thermistor tip", "units": "meters"},
            dims=nc_scalar,
        ),
        "sg_cal_glider_zT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Glider z coord of thermistor tip", "units": "meters"},
            dims=nc_scalar,
        ),
        "sg_cal_glider_xP": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Glider x coord of pressure gauge", "units": "meters"},
            dims=nc_scalar,
        ),  # to center of pressure gauge
        "sg_cal_glider_zP": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Glider z coord of pressure gauge", "units": "meters"},
            dims=nc_scalar,
        ),  # to center of pressure gauge
        "sg_cal_sg_vehicle_geometry": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Various size measurements of the vehicle itself"},
            dims=nc_scalar,
        ),
        "sg_cal_glider_length": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Length of standard glider body (not including antenna mast)",
                "units": "meters",
            },
            dims=nc_scalar,
        ),
        "sg_cal_glider_interstitial_volume": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "SG interstitial volume between fairing and hull",
                "units": "m^3",
            },
            dims=nc_scalar,
        ),
        "sg_cal_glider_interstitial_length": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "SG equivalent interstitial pipe length",
                "units": "meters",
            },
            dims=nc_scalar,
        ),  #
        "sg_cal_glider_r_en": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Nose entry hole radius", "units": "meters"},
            dims=nc_scalar,
        ),  # hole size
        "sg_cal_glider_wake_entry_thickness": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Wake entry region thickness", "units": "meters"},
            dims=nc_scalar,
        ),
        "sg_cal_glider_vol_wake": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Attached wake volume", "units": "m^3"},
            dims=nc_scalar,
        ),
        "sg_cal_glider_r_fair": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Maximum radius of fairing", "units": "meters"},
            dims=nc_scalar,
        ),
        # Parameters that control standard QC tests
        "sg_cal_QC_temp_max": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius",
                "description": "Maximum allowable temperature",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_temp_min": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius",
                "description": "Minimum allowable temperature",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_temp_spike_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Depth for deep temperature spike test"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_temp_spike_deep": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius/meter",
                "description": "Allowable temperature spike in deep water",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_temp_spike_shallow": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius/meter",
                "description": "Allowable temperature spike in shallow deep water",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_temp_gradient_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "meters",
                "description": "Depth for deep temperature gradient test",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_temp_gradient_deep": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius/meter",
                "description": "Allowable temperature gradient in deep water",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_temp_gradient_shallow": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius/meter",
                "description": "Allowable temperature gradient in shallow water",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_cond_max": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "mS/cm", "description": "Maximum conductivity value"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_cond_min": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "mS/cm", "description": "Minimum conductivity value"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_cond_spike_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "meters",
                "description": "Depth for deep conductivity spike test",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_cond_spike_deep": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "mS/cm/m",
                "description": "Allowable conductivity spike in deep water",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_cond_spike_shallow": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "mS/cm/m",
                "description": "Allowable conductivity spike in shallow deep water",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_max": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "PSU", "description": "Maximum salinity value (PSU)"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_min": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "PSU", "description": "Minimum salinity value (PSU)"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_spike_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Depth for deep salinity spike test"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_spike_deep": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "PSU/meter",
                "description": "Allowable salinity spike in deep water",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_spike_shallow": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "PSU/meter",
                "description": "Allowable salinity spike in shallow deep water (PSU/meter)",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_gradient_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Depth for deep salinity gradient test"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_gradient_deep": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "PSU/meter",
                "description": "Allowable salinity gradient in deep water (PSU/meter)",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_salin_gradient_shallow": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "PSU/meter",
                "description": "Allowable salinity gradient in shallow water (PSU/meter)",
            },
            dims=nc_scalar,
        ),
        "sg_cal_QC_overall_ctd_percentage": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Maximum fraction of CTD data that can be QC_BAD"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_overall_speed_percentage": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Maximum fraction of CTD data that can be QC_BAD"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_bound_action": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "What QC to assert when a bound is exceeded"},
            dims=nc_scalar,
        ),
        "sg_cal_QC_spike_action": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "What QC to assert when a spike is detected"},
            dims=nc_scalar,
        ),
        "sg_cal_GPS_position_error": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Assumed error of GPS fixes"},
            dims=nc_scalar,
        ),
        "sg_cal_use_auxpressure": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Whether to use aux pressure sensor data"},
            dims=nc_scalar,
        ),
        "sg_cal_use_auxcompass": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Whether to use aux compass sensor data"},
            dims=nc_scalar,
        ),
        "sg_cal_use_adcppressure": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "Whether to use the adcp pressure sensor over the truck pressure"
            },
            dims=nc_scalar,
        ),
        "sg_cal_sbe_cond_freq_C0": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Conductivity zero frequency"},
            dims=nc_scalar,
        ),
        # Legato corrections
        "sg_cal_legato_time_lag": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": ""},
            dims=nc_scalar,
        ),
        "sg_cal_legato_alpha": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": ""},
            dims=nc_scalar,
        ),
        "sg_cal_legato_tau": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Thermister response"},
            dims=nc_scalar,
        ),
        "sg_cal_legato_ctcoeff": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": ""},
            dims=nc_scalar,
        ),
        "sg_cal_legato_use_truck_pressure": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Use the seaglider's pressure trace for ctd corrections (non-zero). Use the legato's pressure trace for ctd corrections (zero)."
            },
            dims=nc_scalar,
        ),
        "sg_cal_ignore_truck_legato": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Ignore any legato columns in the truck eng file (non-zero): they are kept as eng_ignore_rbr_* but not used for processing."
            },
            dims=nc_scalar,
        ),
        "sg_cal_legato_cond_press_correction": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Early legato units required a conductivity correction based on pressure (non-zero).  Later units do this onboard (zero)."
            },
            dims=nc_scalar,
        ),
        "sg_cal_smooth_truck_pressure": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Enable median+Savitzky-Golay smoothing of the truck pressure/depth signal (non-zero to enable; default 0/off). This also affects downstream salinity/density/sound-velocity corrections and FlightModel fits, not just the displayed depth/pressure - the pre-processing signal is preserved as pressure_raw."
            },
            dims=nc_scalar,
        ),
        "sg_cal_smooth_truck_pressure_window_secs": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Savitzky-Golay smoothing window length, in seconds, used when smooth_truck_pressure is enabled (default 42)."
            },
            dims=nc_scalar,
        ),
        "sg_cal_smooth_truck_pressure_polyorder": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Savitzky-Golay polynomial order used when smooth_truck_pressure is enabled (default 3)."
            },
            dims=nc_scalar,
        ),
        "sg_cal_depth_slope_correction_gold_standard": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": "Name of a netCDF pressure variable (e.g. ad2cp_pressure) to treat as ground truth and auto-fit a depth_slope_correction against (applied after smooth_truck_pressure, if also enabled). Ignored if depth_slope_correction is explicitly set - that always wins."
            },
            dims=nc_scalar,
        ),
        # log file header values
        "log_version": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Version of glider software"},
            dims=nc_scalar,
        ),
        "log_glider": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Glider three digit id"},
            dims=nc_scalar,
        ),
        "log_mission": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Mission number"},
            dims=nc_scalar,
        ),
        "log_dive": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Dive number"},
            dims=nc_scalar,
        ),
        "log_start": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Dive start time"},
            dims=nc_scalar,
        ),
        # log file parameters (alphabetically)
        # as a rule control and AD parameters are 'i' type, strings are 'c' and the rest should be 'd'
        # even times and depths
        "log_10V_AH": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_24V_AH": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_MAXI_10V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_MAXI_24V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_AD7714Ch0Gain": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_AH0_10V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_AH0_24V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_ALTIM_BOTTOM_PING": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_ALTIM_BOTTOM_PING_RANGE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_BOTTOM_TURN_MARGIN": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_FREQUENCY": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_PING_DELTA": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_PING_DEPTH": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_PING_N": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_PING_FIT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_PULSE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_ALTIM_SENSITIVITY": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_TOP_MIN_OBSTACLE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_TOP_PING": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_ALTIM_TOP_PING_RANGE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ALTIM_TOP_TURN_MARGIN": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_APOGEE_PITCH": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_CALL_NDIVES": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_CALL_TRIES": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_CALL_WAIT": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_N_CYCLES": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_CAPMAXSIZE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_CAPUPLOAD": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_CAP_FILE_SIZE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_CF8_MAXERRORS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_CFSIZE": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_COMM_SEQ": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_COMPASS2_DEVICE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_COMPASS_DEVICE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_COMPASS_USE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_COURSE_BIAS": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_CURRENT": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_CT_PROFILE": NcVarMeta(include_in_mission_profile=False, nc_data_type=None, attributes={}, dims=nc_scalar),
        "log_CT_RECORDABOVE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=None,
            attributes={},
            dims=nc_scalar,
        ),
        "log_CT_XMITABOVE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=None,
            attributes={},
            dims=nc_scalar,
        ),
        "log_C_PITCH": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_C_PITCH_AUTO_DELTA": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_C_PITCH_AUTO_MAX": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_C_ROLL_CLIMB": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_C_ROLL_DIVE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_C_VBD": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_C_VBD_AUTO_DELTA": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_C_VBD_AUTO_MAX": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_DATA_FILE_SIZE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_DBDW": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DEEPGLIDER": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_DEEPGLIDERMB": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_DEVICE1": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DEVICE2": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DEVICE3": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DEVICE4": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DEVICE5": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DEVICE6": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DEVICES": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_DEVICE_MAMPS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_DEVICE_MAX_MAMPS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_DEVICE_SECS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_DIVE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_D_ABORT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_BOOST": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_CALL": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_FINISH": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_FLARE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_GRID": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_NO_BLEED": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_OFFGRID": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_PITCH": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_SAFE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_SURF": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_D_TGT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_EOP_CODE": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_ERRORS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_ESCAPE_HEADING": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ESCAPE_HEADING_DELTA": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ESCAPE_REASON": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ESCAPE_STARTED_DIVE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_EXED__exec_file": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": "Name of file executed"},
            dims=("log_EXED_info",),
        ),
        "log_EXED__seq_num": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Sequence number"},
            dims=("log_EXED_info",),
        ),
        "log_EXED__why": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": "Reason for exed"},
            dims=("log_EXED_info",),
        ),
        "log_FERRY_MAX": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_FG_AHR_10V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_FG_AHR_10Vo": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_FG_AHR_24V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_FG_AHR_24Vo": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_FILEMGR": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_FINISH": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_FINISH1": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_FINISH2": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_FIX_MISSING_TIMEOUT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_FREEZE__depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={"description": "Depth of observation", "units": "m"},
            dims=("log_FREEZE_info",),
        ),
        "log_FREEZE__temp": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={"description": "Measured temperature", "units": "C"},
            dims=("log_FREEZE_info",),
        ),
        "log_FREEZE__Tf": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_FREEZE_info",),
        ),
        "log_FREEZE__ice": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={"description": ""},
            dims=("log_FREEZE_info",),
        ),
        "log_FREEZE__call": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={"description": ""},
            dims=("log_FREEZE_info",),
        ),
        "log_FREEZE__urgent": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={"description": ""},
            dims=("log_FREEZE_info",),
        ),
        "log_GCHEAD": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_GLIDE_SLOPE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_GPS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": "String reported in logfile for GPS fix (first surface position after dive)"
            },
            dims=nc_scalar,
        ),
        "log_GPS1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": "String reported in logfile for GPS1 fix (first surface position before dive)"
            },
            dims=nc_scalar,
        ),
        "log_GPS2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": "String reported in logfile for GPS2 fix (last surface position before dive)"
            },
            dims=nc_scalar,
        ),
        "log_GPS_DEVICE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_HD_A": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Hydrodynamic lift factor for given hull shape (1/degrees of attack angle)"
            },
            dims=nc_scalar,
        ),
        "log_HD_B": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Hydrodynamic drag factor for given hull shape (Pa^(-1/4))"
            },
            dims=nc_scalar,
        ),
        "log_HD_C": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Hydrodynamic induced drag factor for given hull shape (1/degrees^2 of attack angle)"
            },
            dims=nc_scalar,
        ),
        "log_HEADING": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_HEAD_ERRBAND": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_HEAPDBG": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_HUMID": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_HUMID_LIMIT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_HUMID_MIN": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_HUMID_MAX": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_ICE_FREEZE_MARGIN": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ID": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_IMPLIED_C_PITCH": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_IMPLIED_C_VBD": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_INTERNAL_PRESSURE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_INTERNAL_PRESSURE_LATCH": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_INTERNAL_PRESSURE_MIN": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_INTERNAL_PRESSURE_MAX": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_INT_PRESSURE_SLOPE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_INT_PRESSURE_YINT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_IRIDIUM_FIX": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_IRON": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_KALMAN_ARGS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_KALMAN_CONTROL": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_KALMAN_USE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_KALMAN_X": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_KALMAN_Y": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_KERMIT": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_LOGGERDEVICE1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOGGERDEVICE2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOGGERDEVICE3": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOGGERDEVICE4": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOGGERS": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_LOITER_D_NO_PUMP": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOITER_DBDW": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_LOITER_W_DBAND": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOITER_D_TOP": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOITER_D_BOTTOM": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LOITER_N_DIVE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_MAGCAL": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_MAGERROR": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_MASS": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_MASS_COMP": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_MAX_BUOY": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        #'log_MEM' : [False, 'd', {}, nc_scalar],
        "log_MEM": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string for version 67.00 and later
        "log_MEM0": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string for version 67.00 and later
        "log_MEM1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string for version 67.00 and later
        "log_MEM2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string for version 67.00 and later
        "log_MHEAD_RNG_PITCHd_Wd": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_MINV_10V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_MINV_24V": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_MISSION": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_MOTHERBOARD": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_NAV__start_t": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Time of NAV start",
            },
            dims=("log_NAV_info",),
        ),
        "log_NAV__stop_t": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Time of NAV end",
            },
            dims=("log_NAV_info",),
        ),
        "log_NAV__start_d": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={
                "units": "m",
                "description": "Depth at NAV start",
            },
            dims=("log_NAV_info",),
        ),
        "log_NAV__stop_d": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={
                "units": "m",
                "description": "Depth at NAV end",
            },
            dims=("log_NAV_info",),
        ),
        "log_NAV__n_msgs": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "Number of messages",
            },
            dims=("log_NAV_info",),
        ),
        "log_NAV_DEVICE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_NAV2_DEVICE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_NAV3_DEVICE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_NAV4_DEVICE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_NAV_MODE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_N_FILEKB": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_N_GPS": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_N_NOCOMM": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_N_NOCOMM_RESUME": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_N_NOSURFACE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_N_DIVES": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_NET": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_NETWORK_DEVICE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),
        "log_NOCOMM_ACTION": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PHONE_DEVICE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PHONE_SUPPLY": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_OPTIONS": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_PITCH_ADJ_DBAND": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_ADJ_GAIN": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_AD_RATE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_CNV": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_PITCH_DBAND": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_PITCH_GAIN": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_PITCH_GAIN_AUTO_DELTA": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_GAIN_AUTO_MAX": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_MAX": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_PITCH_MAXERRORS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_MIN": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_PITCH_TIMEOUT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_VBD_SHIFT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_W_DBAND": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PITCH_W_GAIN": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PRESSURE_DEVICE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PRESSURE_SLOPE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PRESSURE_YINT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_PROTOCOL": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_P_OVSHOOT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_P_OVSHOOT_WITHG": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_RAFOS_CLK": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_RAFOS_CORR_THRESH": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_RAFOS_DEVICE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_RAFOS_FIX": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_RAFOS_HIT_WINDOW": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_RAFOS_PEAK_OFFSET": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_RAFOS_MMODEM": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_RAFOS__src": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__listen_s": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__listen_ms": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__source_s": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__c1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__c2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__c3": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__c4": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__c5": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__c6": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__i1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__i2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__i3": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__i4": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__i5": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_RAFOS__i6": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=("log_RAFOS_info",),
        ),
        "log_NETBOX": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_RELAUNCH": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_RECOV_CODE": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_RESTART_TIME": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),
        "log_RHO": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "Expected density at deepest point over the deployment",
                "units": "gram/cc",
            },
            dims=nc_scalar,
        ),  # not kg/m^3!
        "log_ROLL_ADJ_DBAND": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ROLL_ADJ_GAIN": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ROLL_AD_RATE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ROLL_CNV": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_ROLL_DEG": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_ROLL_MAX": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_ROLL_MAXERRORS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ROLL_MIN": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_ROLL_TIMEOUT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_R_PORT_OVSHOOT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_R_STBD_OVSHOOT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_SDSIZE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string for version 67.00 and later
        "log_SDFILEDIR": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  #  RevE - Number of files and directories on the sd card
        "log_SEABIRD_C_Z": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Conductivity zero frequency"},
            dims=nc_scalar,
        ),
        "log_SEABIRD_C_G": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SEABIRD_C_H": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SEABIRD_C_I": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SEABIRD_C_J": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SEABIRD_T_G": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SEABIRD_T_H": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SEABIRD_T_I": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SEABIRD_T_J": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SENSORS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_SENSOR_MAMPS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_SENSOR_SECS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_SHORTING_PLUG": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),  # From Kongsberg firmware
        "log_SIM_PITCH": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SIM_W": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SMARTDEVICE1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_SMARTDEVICE2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_SMARTS": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SM_CC": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SM_CCo": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_SM_GC": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_SM_PING": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_SOUNDSPEED": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_SPEED_FACTOR": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_SPEED_LIMITS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string
        "log_STARTED": NcVarMeta(include_in_mission_profile=False, nc_data_type=None, attributes={}, dims=nc_scalar),  # ??
        "log_STROBE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_SURF": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_SURFACE_URGENCY": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_SURFACE_URGENCY_FORCE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_SURFACE_URGENCY_TRY": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_SUPER": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_TCM_PITCH_OFFSET": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_TCM_ROLL_OFFSET": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_TCM_TEMP": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_TEMP": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Temperature inside pressure hull", "units": "C"},
            dims=nc_scalar,
        ),
        "log_TGT_AUTO_DEFAULT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_TGT_DEFAULT_LAT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_TGT_DEFAULT_LON": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_TGT_LATLONG": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # Multi-valued string
        "log_TGT_NAME": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_TGT_RADIUS": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_TT8_MAMPS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={},
            dims=nc_scalar,
        ),  # Multi-valued string (2 values in later versions)
        "log_T_ABORT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_BOOST": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_DIVE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_EPIRB": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_GPS": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_GPS_ALMANAC": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_T_GPS_CHARGE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_T_LOITER": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_SLOITER": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_MISSION": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_NO_W": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_RSLEEP": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_TURN": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_T_TURN_SAMPINT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_T_WATCHDOG": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_UNCOM_BLEED": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_UPLOAD_DIVES_MAX": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_USE_BATHY": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_D_BATHY_OFFSET": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_USE_ICE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_VBD_BLEED_AD_RATE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_VBD_CNV": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_VBD_DBAND": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_VBD_MAX": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_VBD_MAXERRORS": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={},
            dims=nc_scalar,
        ),
        "log_VBD_MIN": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_VBD_PUMP_AD_RATE_APOGEE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_VBD_PUMP_AD_RATE_SURFACE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_VBD_TIMEOUT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_VBD_LP_IGNORE": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_STOP_T": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_W_ADJ_DBAND": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_XPDR_DEVICE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_XPDR_INHIBIT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_XPDR_INT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_XPDR_PINGS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_XPDR_REP": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_XPDR_VALID": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_OSC": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log__CALLS": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log__SM_ANGLEo": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log__SM_DEPTHo": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log__XMS_NAKs": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log__XMS_TOUTs": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        # These are found on iRobot versions of the software
        "log_T_BOOST_BLACKOUT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_LENGTH": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_DIRECT_CONTROL": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_ROLL_GAIN_P": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_EBE_ENABLE": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_GC_WINDOW": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_GC_LAST_COLLECTION": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=nc_scalar,
        ),
        "log_EXEC_P": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_EXEC_DT": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_EXEC_T": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_EXEC_N": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        "log_PING": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),
        "log_SIMULATE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_NET_PING": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string in gc table
        "log_TS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string in gc table
        "log_TE": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string in gc table
        "log_MODEM__src": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM__arr_s": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM__arr_ms": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM__srcLa": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM__srcLo": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM__trav": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM__rng": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM__corr1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={},
            dims=("log_MODEM_info",),
        ),
        "log_MODEM_MSG__msg": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={"description": "Messages direct from the micro modem"},
            dims=("log_MODEM_MSG_info",),
        ),
        "log_MODEM_NOISE__t": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Time of noise report",
            },
            dims=("log_MODEM_NOISE_info",),
        ),
        "log_MODEM_NOISE__noise": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="f",
            attributes={"description": "Reported noise"},
            dims=("log_MODEM_NOISE_info",),
        ),
        "log_CKPRE": NcVarMeta(include_in_mission_profile=False, nc_data_type="i", attributes={}, dims=nc_scalar),
        "log_CKPOST": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string
        "log_MAMPS": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string
        "log_MAMPS10": NcVarMeta(include_in_mission_profile=False, nc_data_type="f", attributes={}, dims=nc_scalar),
        "log_MAMPS15": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string
        "log_MAMPS24": NcVarMeta(include_in_mission_profile=False, nc_data_type="f", attributes={}, dims=nc_scalar),
        "log_VOC": NcVarMeta(include_in_mission_profile=False, nc_data_type="d", attributes={}, dims=nc_scalar),
        # $STATE line entries (gc_state)
        "gc_state_secs": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Start of STATE time in GMT epoch format",
            },
            dims=(nc_gc_state_info,),
        ),
        "gc_state_state": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="i",
            attributes={"description": "Name of the GC state"},
            dims=(nc_gc_state_info,),
        ),
        "gc_state_eop_code": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="i",
            attributes={"description": "GC states end of phase (EOP) code"},
            dims=(nc_gc_state_info,),
        ),
        # GC table messages
        "gc_msg_NEWHEAD_secs": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Start of NEWHEAD time in GMT epoch format",
            },
            dims=(f"{nc_gc_msg_prefix}NEWHEAD_info",),
        ),
        "gc_msg_NEWHEAD_depth": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "positive": "down",
                "units": "meters",
                "description": "Measured vertical distance below the surface",
            },
            dims=(f"{nc_gc_msg_prefix}NEWHEAD_info",),
        ),
        "gc_msg_NEWHEAD_heading": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "description": "New vehicle heading (true)",
                "units": "decimal degrees",
            },
            dims=(f"{nc_gc_msg_prefix}NEWHEAD_info",),
        ),
        # $GC line entries (gc_event)
        "gc_st_secs": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Start of GC time in GMT epoch format",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_ctl": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "cm"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_ctl": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "cm"},
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_ctl": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "cm"},
            dims=(nc_gc_event_info,),
        ),
        "gc_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters"},
            dims=(nc_gc_event_info,),
        ),
        "gc_ob_vertv": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "cm/s"},
            dims=(nc_gc_event_info,),
        ),
        "gc_data_pts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_end_secs": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds  since 1970-1-1 00:00:00",
                "description": "End of GC time in GMT epoch format",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_secs": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Elapsed seconds since start of this pitch change",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_secs": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Elapsed seconds since start of this roll change",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_secs": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Elapsed seconds since start of this VBD change",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_st": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Time since st_secs for start of VBD move",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_st": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Time since st_secs for start of pitch move",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_st": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Time since st_secs for start of roll move",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_start_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Start of VBD motor move time in GMT epoch format",
                "_FillValue": nc_nan,
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_start_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Start of pitch motor move time in GMT epoch format",
                "_FillValue": nc_nan,
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_start_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Start of roll motor move time in GMT epoch format",
                "_FillValue": nc_nan,
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_end_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "End of VBD motor move time in GMT epoch format",
                "_FillValue": nc_nan,
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_end_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "End of pitch motor move time in GMT epoch format",
                "_FillValue": nc_nan,
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_end_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "End of roll motor move time in GMT epoch format",
                "_FillValue": nc_nan,
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_i": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "A"},
            dims=(nc_gc_event_info,),
        ),
        "gc_gcphase": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "flag_values": [1, 2, 3, 4, 5, 6],
                "flag_meanings": "pitch vbd active_roll passive_roll roll_back passive",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_flags": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "flag_values": [1, 2, 3, 4, 5, 6],
                "flag_meanings": "pitch vbd active_roll passive_roll roll_back passive",
            },
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_i": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "A"},
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_i": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "A"},
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_ad": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_ad": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_ad_start": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_ad_start": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_ad": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_ad_start": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_pot1_ad": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_pot2_ad": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_pot1_ad_start": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_pot2_ad_start": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_retries": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_errors": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_retries": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_errors": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_retries": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_errors": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"units": "1"},
            dims=(nc_gc_event_info,),
        ),
        "gc_pitch_volts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "V"},
            dims=(nc_gc_event_info,),
        ),
        "gc_roll_volts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "V"},
            dims=(nc_gc_event_info,),
        ),
        "gc_vbd_volts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "V"},
            dims=(nc_gc_event_info,),
        ),
        "gc_int_press": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Internal pressure", "units": "psia"},
            dims=(nc_gc_event_info,),
        ),
        "gc_humidity": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Internal relative humidity", "units": "percent"},
            dims=(nc_gc_event_info,),
        ),
        "gc_intP": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Internal pressure", "units": "psia"},
            dims=(nc_gc_event_info,),
        ),
        "gc_intT": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Internal temperature", "units": "C"},
            dims=(nc_gc_event_info,),
        ),
        "gc_humid": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Internal relative humidity", "units": "percent"},
            dims=(nc_gc_event_info,),
        ),
        # Turn controller
        "log_TS_HEAD": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string
        "log_TE_HEAD": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string
        "log_TSHEAD": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string
        "log_TEHEAD": NcVarMeta(include_in_mission_profile=False, nc_data_type="c", attributes={}, dims=nc_scalar),  # multi-valued string
        f"{nc_tc_prefix}start_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Start of TC event in GMT epoch format",
            },
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}t": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Start of TC event in GMT epoch format",
            },
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}end_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "End of TC event in GMT epoch format",
            },
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}start_time_est": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Estimated start of TC event in GMT epoch format",
            },
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}p": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Difference in heading from desired", "units": "degrees"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}d": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Rate of heading error change", "units": "degrees/second"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}i": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Integral of heading error", "units": "degree seconds"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}rollDeg": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Heading correction", "units": "degrees"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}rollAD": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Starting AD position", "units": "AD counts"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}startAD": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Starting AD position", "units": "AD counts"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}targetAD": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Target AD for turn", "units": "AD counts"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}sec": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Duration of the turn event", "units": "seconds"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}destAD": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Desitination AD for turn event", "units": "AD counts"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}endAD": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Final AD for the turn event", "units": "AD counts"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}amps": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Average current for the turn event", "units": "amps"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}maxAmps": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Max current for the turn event", "units": "amps"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}volts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Measured voltage for the turn event", "units": "amps"},
            dims=(nc_tc_event_info,),
        ),
        f"{nc_tc_prefix}errors": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Errors for the turn event"},
            dims=(nc_tc_event_info,),
        ),
        # Columns in the engineering file
        "eng_elaps_t_0000": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds",
                "description": "Elapsed seconds since start of mission",
            },
            dims=(nc_sg_data_info,),
        ),
        "eng_elaps_t": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds",
                "description": "Elapsed seconds since start of dive",
            },
            dims=(nc_sg_data_info,),
        ),
        "eng_rec": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        "eng_GC_phase": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "flag_values": [1, 2, 3, 4, 5, 6],
                "flag_meanings": "pitch vbd active_roll passive_roll roll_back passive",
            },
            dims=(nc_sg_data_info,),
        ),
        "eng_GC_state": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                # "flag_values": [1, 2, 3, 4, 5, 6],
                # "flag_meanings": "pitch vbd active_roll passive_roll roll_back passive",
                "description": "Motor status byte",
            },
            dims=(nc_sg_data_info,),
        ),
        "eng_GC_flags": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "flag_values": [1, 2, 3, 4, 5, 6],
                "flag_meanings": "pitch vbd active_roll passive_roll roll_back passive",
            },
            dims=(nc_sg_data_info,),
        ),
        "eng_pressure": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Reported pressure", "units": "psia"},
            dims=(nc_sg_data_info,),
        ),
        "eng_press_counts": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Pressure sensor AD counts"},
            dims=(nc_sg_data_info,),
        ),
        "eng_depth": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "positive": "down",
                "units": "cm",
                "description": "Measured vertical distance below the surface",
            },
            dims=(nc_sg_data_info,),
        ),
        "eng_head": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle heading (magnetic)", "units": "degrees"},
            dims=(nc_sg_data_info,),
        ),
        "eng_pitchAng": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle pitch", "units": "degrees"},
            dims=(nc_sg_data_info,),
        ),
        "eng_rollAng": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Vehicle roll", "units": "degrees"},
            dims=(nc_sg_data_info,),
        ),
        "eng_pitchCtl": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        "eng_rollCtl": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        "eng_vbdCC": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        "eng_volt1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        "eng_volt2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        "eng_curr1": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        "eng_curr2": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={},
            dims=(nc_sg_data_info,),
        ),
        # Declaration of eng-based CT freq (normal unpumped sbect and SailCT)
        # are in Sensors/sbect_ext.py, as are scicon unpumped CT freq vars.
        # gpctd (pumped sbect) variables are declared in Sensors/payload_ext.py
        # Other eng_ variables are declared in various sensor and logger extensions
        # and created for any cnf sensor definition
        # Per-profile derived results
        # QC status variables and vectors
        "reviewed": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "Whether a scientist has reviewed and approved this profile"
            },
            dims=nc_scalar,
        ),
        "directives": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                "description": "The control directives supplied by the scientist for this profile"
            },
            dims=nc_scalar,
        ),
        # These are written only if they are true
        "skipped_profile": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "Whether a scientist decided to skip processing this profile"
            },
            dims=nc_scalar,
        ),
        "processing_error": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "Whether an error was encountered while processing this profile"
            },
            dims=nc_scalar,
        ),
        "test_tank_dive": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Whether this is a test tank dive"},
            dims=nc_scalar,
        ),
        "deck_dive": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "Whether this is a deck dive"},
            dims=nc_scalar,
        ),
        # In spite of their prefix, access as results_d['log_gps_lat']
        "log_gps_lat": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "latitude",
                "units": "degrees_north",
                "description": "GPS latitudes",
            },
            dims=(nc_gps_info_info,),
        ),
        "log_gps_lon": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "longitude",
                "units": "degrees_east",
                "description": "GPS longitudes",
            },
            dims=(nc_gps_info_info,),
        ),
        "log_gps_time": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "GPS times in GMT epoch format",
            },
            dims=(nc_gps_info_info,),
        ),
        "log_gps_first_fix_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "seconds", "description": "Time to first fix"},
            dims=(nc_gps_info_info,),
        ),
        "log_gps_final_fix_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "seconds", "description": "Time to fix"},
            dims=(nc_gps_info_info,),
        ),
        "log_gps_hdop": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Horizontal Dilution Of Precision"},
            dims=(nc_gps_info_info,),
        ),
        "log_gps_magvar": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees",
                "description": "Magnetic variance (degrees, positive E)",
            },
            dims=(nc_gps_info_info,),
        ),
        "log_gps_driftspeed": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "knots", "description": "Estimated surface drift speed"},
            dims=(nc_gps_info_info,),
        ),
        "log_gps_driftheading": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "degrees true", "description": "Estimated drift direction"},
            dims=(nc_gps_info_info,),
        ),
        "log_gps_n_satellites": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Number of satellites contributing to the final fix"},
            dims=(nc_gps_info_info,),
        ),
        "log_gps_hpe": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "meters", "description": "Horizontal position error"},
            dims=(nc_gps_info_info,),
        ),
        "log_gps_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the GPS1 information",
            },
            dims=(nc_gps_info_info,),
        ),
        "magnetic_variation": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "The magnetic variance from true north (degrees)"},
            dims=nc_scalar,
        ),
        "avg_latitude": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_north",
                "description": "The average latitude of the dive",
            },
            dims=nc_scalar,
        ),
        "avg_longitude": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "degrees_east",
                "description": "The average longitude of the dive",
            },
            dims=nc_scalar,
        ),
        nc_sg_time_var: NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "axis": "T",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Time of the [P] in GMT epoch format",
            },
            dims=(nc_sg_data_info,),
        ),
        "pressure": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "units": "dbar",
                "description": "Uncorrected sea-water pressure at pressure sensor",
            },
            dims=(nc_sg_data_info,),
        ),
        "pressure_raw": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "units": "dbar",
                "description": "Uncorrected sea-water pressure at pressure sensor, prior to "
                "smooth_truck_pressure/depth_slope_correction_gold_standard processing "
                "(present only when one of those was applied). Note: when either is "
                "enabled, the primary pressure/depth variables (and downstream salinity, "
                "density, sound-velocity corrections and FlightModel fits) reflect the "
                "processed signal, not this raw one.",
            },
            dims=(nc_sg_data_info,),
        ),
        "depth": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "axis": "Z",
                "units": "meters",
                "positive": "down",
                "description": "Depth below the surface, corrected for average latitude",
            },
            dims=(nc_sg_data_info,),
        ),
        "GPS1_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the GPS1 information",
            },
            dims=nc_scalar,
        ),
        "GPS2_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the GPS2 information",
            },
            dims=nc_scalar,
        ),
        "GPSE_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the final GPS information",
            },
            dims=nc_scalar,
        ),
        "start_of_climb_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "seconds",
                "description": "Elapsed seconds after dive start when second (positive) apogee pump starts",
            },
            dims=nc_scalar,
        ),
        # CT values (missing values are marked in parallel _qc variable as QC_MISSING)
        nc_ctd_time_var: NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "axis": "T",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Time of CTD [P] in GMT epoch format",
            },
            dims=(nc_ctd_results_info,),
        ),
        "ctd_depth": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "depth",
                "axis": "Z",
                "units": "meters",
                "positive": "down",
                "description": "CTD thermistor depth corrected for average latitude",
            },
            dims=(nc_ctd_results_info,),
        ),
        "ctd_pressure": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_pressure",
                "units": "dbar",
                "description": "Pressure at CTD thermistor",
            },
            dims=(nc_ctd_results_info,),
        ),
        "ctd_pressure_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust pressure - legato only",
            },
            dims=(nc_ctd_results_info,),
        ),
        # TODO: parse the field and test in MMP and MMT if all are included...
        "temperature_raw": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius",
                "description": "Uncorrected temperature (in situ)",
            },
            dims=(nc_ctd_results_info,),
        ),
        "conductivity_raw": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "S/m", "description": "Uncorrected conductivity"},
            dims=(nc_ctd_results_info,),
        ),
        "salinity_raw": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "units": "PSU",
                "description": "Uncorrected salinity derived from temperature_raw and conductivity_raw (PSU)",
            },
            dims=(nc_ctd_results_info,),
        ),
        "temperature_raw_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust each raw temperature value",
            },
            dims=(nc_ctd_results_info,),
        ),
        "conductivity_raw_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust each raw conductivity value",
            },
            dims=(nc_ctd_results_info,),
        ),
        "salinity_raw_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust each raw salinity value",
            },
            dims=(nc_ctd_results_info,),
        ),
        # CT adjusted values (missing values are marked in parallel _qc variable as QC_MISSING)
        "temperature": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_temperature",
                "units": "degrees_Celsius",
                "description": "Termperature (in situ) corrected for thermistor first-order lag",
            },
            dims=(nc_ctd_results_info,),
        ),
        "conductivity": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_electrical_conductivity",
                "units": "S/m",
                "description": "Conductivity corrected for anomalies",
            },
            dims=(nc_ctd_results_info,),
        ),
        "salinity": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_salinity",
                "units": "PSU",
                "description": "Salinity corrected for thermal-inertia effects (PSU)",
            },
            dims=(nc_ctd_results_info,),
        ),
        "conservative_temperature": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "units": "degrees_Celsius",
                "description": "Conservative termperature per TEOS-10",
            },
            dims=(nc_ctd_results_info,),
        ),
        "absolute_salinity": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"units": "g/kg", "description": "Absolute salinity per TEOS-10"},
            dims=(nc_ctd_results_info,),
        ),
        "gsw_sigma0": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_sigma_theta",
                "ref_pressure": "0",
                "units": "kg/m^3",
            },
            dims=(nc_ctd_results_info,),
        ),
        "gsw_sigma3": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_sigma_theta",
                "ref_pressure": "3000",
                "units": "kg/m^3",
            },
            dims=(nc_ctd_results_info,),
        ),
        "gsw_sigma4": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_sigma_theta",
                "ref_pressure": "4000",
                "units": "kg/m^3",
            },
            dims=(nc_ctd_results_info,),
        ),
        "temperature_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust each corrected temperature value",
            },
            dims=(nc_ctd_results_info,),
        ),
        "conductivity_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust each corrected conductivity value",
            },
            dims=(nc_ctd_results_info,),
        ),
        "salinity_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust each corrected salinity value",
            },
            dims=(nc_ctd_results_info,),
        ),
        "CTD_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the corrected CTD values",
            },
            dims=nc_scalar,
        ),
        # Derived seawater properties from salinity
        "density": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_density",
                "ref_pressure": "0",
                "units": "g/m^3",
                "description": "Sea water potential density",
            },
            dims=(nc_ctd_results_info,),
        ),
        "density_insitu": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "g/m^3",
                "description": "Sea water in-situ density based on pressure",
            },
            dims=(nc_ctd_results_info,),
        ),
        "sigma_t": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_sigma_t",
                "ref_pressure": "0",
                "description": "Sigma based on density",
                "units": "g/m^3",
            },
            dims=(nc_ctd_results_info,),
        ),
        "theta": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_potential_temperature",
                "units": "degrees_Celsius",
                "description": "Potential temperature based on corrected salinity",
            },
            dims=(nc_ctd_results_info,),
        ),
        "sigma_theta": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_sigma_theta",
                "ref_pressure": "0",
                "units": "kg/m^3",
            },
            dims=(nc_ctd_results_info,),
        ),
        "sigma3": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_sigma_theta",
                "ref_pressure": "3000",
                "units": "kg/m^3",
            },
            dims=(nc_ctd_results_info,),
        ),
        "sigma4": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "sea_water_sigma_theta",
                "ref_pressure": "4000",
                "units": "kg/m^3",
            },
            dims=(nc_ctd_results_info,),
        ),
        "sound_velocity": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "speed_of_sound_in_sea_water",
                "description": "Sound velocity",
                "units": "m/s",
            },
            dims=(nc_ctd_results_info,),
        ),
        # Vehicle speed and glide angle data
        "hdm_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether corrected temperatures, salinities, and velocities from the hydrodynamic model converged on a consistent solution",
            },
            dims=nc_scalar,
        ),
        "buoyancy": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "g",
                "description": "Buoyancy of vehicle, corrected for compression effects",
            },
            dims=(nc_ctd_results_info,),
        ),
        # Based on eng data (pitch, depth) only
        "speed_gsm": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle speed based on gsm", "units": "cm/s"},
            dims=(nc_ctd_results_info,),
        ),
        "glide_angle_gsm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Glide angle based on gsm", "units": "degrees"},
            dims=(nc_ctd_results_info,),
        ),
        "horz_speed_gsm": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle horizontal speed based on gsm", "units": "cm/s"},
            dims=(nc_ctd_results_info,),
        ),
        "vert_speed_gsm": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle vertical speed based on gsm", "units": "cm/s"},
            dims=(nc_ctd_results_info,),
        ),
        "flight_avg_speed_east_gsm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Eastward component of flight average speed based on gsm",
            },
            dims=nc_scalar,
        ),
        "flight_avg_speed_north_gsm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Northward component of flight average speed based on gsm",
            },
            dims=nc_scalar,
        ),
        "north_displacement_gsm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Northward displacement from gsm", "units": "meters"},
            dims=(nc_ctd_results_info,),
        ),
        "east_displacement_gsm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Eastward displacement from gsm", "units": "meters"},
            dims=(nc_ctd_results_info,),
        ),
        "speed": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle speed based on hdm", "units": "cm/s"},
            dims=(nc_ctd_results_info,),
        ),
        "glide_angle": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Glide angle based on hdm", "units": "degrees"},
            dims=(nc_ctd_results_info,),
        ),
        "horz_speed": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle horizontal speed based on hdm", "units": "cm/s"},
            dims=(nc_ctd_results_info,),
        ),
        "vert_speed": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Vehicle vertical speed based on hdm", "units": "cm/s"},
            dims=(nc_ctd_results_info,),
        ),
        "speed_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust each hdm speed value",
            },
            dims=(nc_ctd_results_info,),
        ),
        "flight_avg_speed_east": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Eastward component of flight average speed based on hdm",
            },
            dims=nc_scalar,
        ),
        "flight_avg_speed_north": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Northward component of flight average speed based on hdm",
            },
            dims=nc_scalar,
        ),
        "north_displacement": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Northward displacement from hdm", "units": "meters"},
            dims=(nc_ctd_results_info,),
        ),
        "east_displacement": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"description": "Eastward displacement from hdm", "units": "meters"},
            dims=(nc_ctd_results_info,),
        ),
        # depth-average current
        # NOTE: these are scalar in a profile but a vector in mission_timeseries, etc.
        "depth_avg_curr_east_gsm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Eastward component of depth-average current based on gsm",
            },
            dims=nc_scalar,
        ),
        "depth_avg_curr_north_gsm": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Northward component of depth-average current based on gsm",
            },
            dims=nc_scalar,
        ),
        "depth_avg_curr_east": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "eastward_sea_water_velocity",
                "units": "m/s",
                "description": "Eastward component of the [D] depth-average current based on hdm",
            },
            dims=nc_scalar,
        ),
        "depth_avg_curr_north": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "standard_name": "northward_sea_water_velocity",
                "units": "m/s",
                "description": "Northward component of the [D] depth-average current based on hdm",
            },
            dims=nc_scalar,
        ),
        "depth_avg_curr_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the [D] depth-average current values and displacements",
            },
            dims=nc_scalar,
        ),
        "depth_avg_curr_error": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Expected error of depth-average current from GPS",
            },
            dims=nc_scalar,
        ),
        "delta_time_s": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "s", "description": "Difference between sample times"},
            dims=(nc_ctd_results_info,),
        ),
        "polar_heading": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={"units": "radians", "description": "Vehicle heading from the east"},
            dims=(nc_ctd_results_info,),
        ),
        "GPS_east_displacement_m": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m",
                "description": "Total vehicle eastward displacement based on GPS2 and GPSE locations",
            },
            dims=nc_scalar,
        ),
        "GPS_north_displacement_m": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m",
                "description": "Total vehicle northward displacement based on GPS2 and GPSE locations",
            },
            dims=nc_scalar,
        ),
        "total_flight_time_s": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "s",
                "description": "Total flight time seconds including surface maneuver drift time",
            },
            dims=nc_scalar,
        ),
        "latitude_gsm": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "units": "degrees_north",
                "description": "Latitude of the [P] based on gsm DAC",
            },
            dims=(nc_ctd_results_info,),
        ),
        "longitude_gsm": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "units": "degrees_east",
                "description": "Longitude of the [P] based on gsm DAC",
            },
            dims=(nc_ctd_results_info,),
        ),
        "latitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "latitude",
                "axis": "Y",
                "units": "degrees_north",
                "description": "Latitude of the [P] based on hdm DAC",
            },
            dims=(nc_ctd_results_info,),
        ),
        "longitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "longitude",
                "axis": "X",
                "units": "degrees_east",
                "description": "Longitude of the [P] based on hdm DAC",
            },
            dims=(nc_ctd_results_info,),
        ),
        "latlong_qc": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the [D] estimated latitude and longitude estimates",
            },
            dims=nc_scalar,
        ),
        # surface drift current
        "surface_curr_east": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "surface_eastward_sea_water_velocity",
                "units": "cm/s",
                "description": "Eastward component of surface current",
            },
            dims=nc_scalar,
        ),
        "surface_curr_north": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "standard_name": "surface_northward_sea_water_velocity",
                "units": "cm/s",
                "description": "Northward component of surface current",
            },
            dims=nc_scalar,
        ),
        "surface_curr_qc": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type=QC.nc_qc_type,
            attributes={
                "units": "qc_flag",
                "description": "Whether to trust the surface current values",
            },
            dims=nc_scalar,
        ),
        "surface_curr_error": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "units": "m/s",
                "description": "Expected error of surface drift current from GPS",
            },
            dims=nc_scalar,
        ),
        "dissolved_oxygen_sat": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "units": "micromoles/kg",
                "description": "Calculated saturation value for oxygen given measured presure and corrected temperature, and salinity",
            },
            dims=(nc_ctd_results_info,),
        ),
        # This variable is an alias to dive_number below; required for CF compliance.
        "trajectory": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "Dive number for observations",
                "long_name": "Unique identifier for each feature instance",
                "cf_role": "trajectory_id",
            },
            dims=(nc_trajectory_info,),
        ),
        # Variables used in make_mission_timeseries() make_mission_profiles()
        # These deliberately have nc_scalar for mdp_dim_info.  This is calculated and set by MMT and MMP
        "dive_number": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="i",
            attributes={"description": "Dive number for given observation"},
            dims=nc_scalar,
        ),
        # make_mission_profile()
        # over all the dives collected (nc_dim_dives)
        "GPS2_lat": NcVarMeta(include_in_mission_profile="f", nc_data_type="d", attributes={}, dims=nc_scalar),
        "GPS2_lon": NcVarMeta(include_in_mission_profile="f", nc_data_type="d", attributes={}, dims=nc_scalar),
        "GPS2_time": NcVarMeta(include_in_mission_profile="f", nc_data_type="d", attributes={}, dims=nc_scalar),
        "GPSEND_lat": NcVarMeta(include_in_mission_profile="f", nc_data_type="d", attributes={}, dims=nc_scalar),
        "GPSEND_lon": NcVarMeta(include_in_mission_profile="f", nc_data_type="d", attributes={}, dims=nc_scalar),
        "GPSEND_time": NcVarMeta(include_in_mission_profile="f", nc_data_type="d", attributes={}, dims=nc_scalar),
        "mean_latitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "latitude",
                "units": "degrees_north",
                "description": "Mean latitude of the [D]",
            },
            dims=nc_scalar,
        ),
        "mean_longitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "longitude",
                "units": "degrees_east",
                "description": "Mean longitude of the [D]",
            },
            dims=nc_scalar,
        ),
        "mean_time": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Mean time of the [D] in GMT epoch format",
            },
            dims=nc_scalar,
        ),
        "deepest_sample_time": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={"description": "Time for the deepest sample in the given dive"},
            dims=nc_scalar,
        ),
        "obs_bin": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={"description": "Number of CT observations for this bin"},
            dims=nc_scalar,
        ),
        # Mission profile variables
        "year": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="i",
            attributes={"_FillValue": -1, "description": "Year of the [D]"},
            dims=nc_scalar,
        ),
        "month": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="i",
            attributes={
                "_FillValue": -1,
                "description": "Month of the year of the [D] - one based",
            },
            dims=nc_scalar,
        ),
        "date": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="i",
            attributes={
                "_FillValue": -1,
                "description": "Month date of the month of the [D] - one based",
            },
            dims=nc_scalar,
        ),
        "hour": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "_FillValue": -1,
                "description": "Decimal hour of the day of the [D] - zero based",
            },
            dims=nc_scalar,
        ),  # BUG? why not mv:-1?
        "dd": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "_FillValue": -1,
                "description": "Decimal day of the year of the [D] - zero based",
            },
            dims=nc_scalar,
        ),  # BUG? why not mv:-1?
        # must have same mdp_info as nc_sg_time_var, see MMP
        "bin_time": NcVarMeta(
            include_in_mission_profile=True,
            nc_data_type="d",
            attributes={
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "mean time for the bin in GMT epoch format",
            },
            dims=(nc_sg_data_info,),
        ),
        "start_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Starting time of the [D] in GMT epoch format",
            },
            dims=nc_scalar,
        ),
        "end_time": NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "time",
                "units": "seconds since 1970-1-1 00:00:00",
                "description": "Ending time of the [D] in GMT epoch format",
            },
            dims=nc_scalar,
        ),
        "start_latitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "latitude",
                "units": "degrees_north",
                "description": "Starting latitude of the [D]",
            },
            dims=nc_scalar,
        ),
        "end_latitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "latitude",
                "units": "degrees_north",
                "description": "Ending latitude of the [D]",
            },
            dims=nc_scalar,
        ),
        "start_longitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "longitude",
                "units": "degrees_east",
                "description": "Starting longitude of the [D]",
            },
            dims=nc_scalar,
        ),
        "end_longitude": NcVarMeta(
            include_in_mission_profile="f",
            nc_data_type="d",
            attributes={
                "_FillValue": nc_nan,
                "standard_name": "longitude",
                "units": "degrees_east",
                "description": "Ending longitude of the [D]",
            },
            dims=nc_scalar,
        ),
    }

    # Neither long_name nor standard_name are required (consumers just use the variable name instead) but it silences the compliance checker
    ensure_long_names = (
        False  # CF1.4 just a WARNING ensure compliance at the expense of space
    )
    after_static_check = False


# Set globals on initial import
set_globals()


def register_sensor_dim_info(
    dim_info: str, dim_name: str, time_var: str | None, data: bool | str = False, instrument_var: str | None = None
) -> None:
    """Registers a dim_info: its default dimension name and its time variable.

    Args:
        dim_info: The dim_info, e.g. "sbect_data_info".
        dim_name: Its default dimension name.
        time_var: Its time variable, or None.
        data: The data kind (e.g. "physical") if it holds sensor data, else False.
        instrument_var: Its instrument variable, or None.
    """
    if dim_info in nc_mdp_data_info:
        log_error(f"Duplicate registration of {dim_info} -- ignored", "parent")
        return
    # register
    nc_mdp_data_info[dim_info] = dim_name
    if dim_name:
        # For make_mission_timeseries() we need a variable that will record the
        # dive number for every point in an accumulated dimension of the related name
        mmt_varname = dim_name + "_dive_number"
        nc_mdp_mmt_vars[dim_info] = mmt_varname
        # explicitly include_in_mission_profile
        form_nc_metadata(
            mmt_varname,
            True,
            "i",
            {"description": f"Dive number for given {dim_name} observation"},
            (dim_info,),
        )
    if dim_name and time_var:
        # register the associated time var
        nc_mdp_time_vars[dim_name] = time_var
    if data:
        # declare that all vectors using this dim_info describe raw data
        # MDP uses this flag to determine what derived results to drop
        # when rebuilding a file
        nc_data_infos.append(dim_info)  # raw data variables
        if instrument_var:
            if isinstance(data, str):
                nc_instrument_to_data_kind[instrument_var] = data  # to help form titles
            elif data is True:
                nc_instrument_to_data_kind[instrument_var] = "physical"

    if instrument_var:
        nc_mdp_instrument_vars[dim_info] = instrument_var


def fetch_instrument_metadata(dim_info: str) -> dict:
    """Finds a dim_info's instrument metadata.

    Args:
        dim_info: The dim_info.

    Returns:
        The instrument's metadata (the table's own dict - callers update it), or an empty dict if it has none.
    """
    if dim_info in nc_mdp_instrument_vars:
        instrument_var = nc_mdp_instrument_vars[dim_info]
        try:
            return nc_var_metadata[instrument_var].attributes
        except KeyError:
            return {}
    else:
        return {}


def assign_dim_info_dim_name(nc_info_d: dict, dim_info: str, dim_name: str) -> None:
    """Assigns the actual dimension a dim_info uses, while processing a netCDF file.

    Recorded in the file's transient nc_info dictionary.

    Args:
        nc_info_d: The file's dimension info (updated).
        dim_info: The dim_info.
        dim_name: The dimension.
    """
    if dim_name:
        try:
            prev_dim_name = nc_info_d[dim_info]
            if prev_dim_name and prev_dim_name != dim_name:
                log_warning(
                    "Reassigning %s dim_name from %s to %s!"
                    % (dim_info, prev_dim_name, dim_name),
                    "parent",
                )
        except KeyError:
            try:
                prev_dim_name = nc_mdp_data_info[dim_info]
                # if (
                #     False and prev_dim_name and prev_dim_name != dim_name
                # ):  # DEAD permit this one time
                #     log_warning(
                #         "Reassigning %s expected dim_name from %s to %s!"
                #         % (dim_info, prev_dim_name, dim_name),
                #         "parent",
                #     )
            except KeyError:
                log_error(f"Unregistered dim_info {dim_info}!", "parent")
                return  # ignore this
        nc_info_d[dim_info] = dim_name  # update
    else:
        log_error(f"Missing dimension name to assign to {dim_info}", "parent")


def assign_dim_info_size(nc_info_d: dict, dim_info: str, size: int) -> None:
    """Assigns the size of a dim_info's dimension, while processing a netCDF file.

    Recorded in the file's transient nc_info dictionary.

    Args:
        nc_info_d: The file's dimension info (updated).
        dim_info: The dim_info.
        size: The size.
    """
    if size is None or size == 0:
        # this can happen for very old missions where, e.g., there is no gc_state_info ($STATE)
        # individial dives or MMP calls will have nothing assigned to the dimension
        # This causes malformed nc files
        log_error(f"Missing dimension size to assign to {dim_info}", "parent")
        return

    try:
        dim_name = nc_info_d[dim_info]
    except KeyError:
        try:
            dim_name = nc_mdp_data_info[dim_info]
            nc_info_d[dim_info] = dim_name  # inherit
        except KeyError:
            log_error(
                "Attempting to assign a size %s to missing dimension name for %s!"
                % (size, dim_info),
                "parent",
            )
            return

    try:
        prev_size = nc_info_d[dim_name]
        if prev_size and prev_size != size:
            log_warning(
                f"Reassigning {dim_name} size from {prev_size} to {size}!",
                "parent",
            )
    except KeyError:
        pass
    nc_info_d[dim_name] = size  # update


def form_nc_metadata(
    nc_var: str | None = None,
    include_in_mission_profile: bool | str = False,
    nc_data_type: str | None = "d",
    meta_data_d: dict | None = None,
    mdp_dim_info: tuple = nc_scalar,
) -> NcVarMeta | None:
    """Creates a valid metadata entry for nc_var_metadata.

    Encodes default policies and ensures CF compliance in metadata, etc. If nc_var is given, the entry is put
    in the table, with a warning if it replaces one.

    Args:
        nc_var: The variable, or None to only build the entry.
        include_in_mission_profile: Whether (and how - "f" for both files) it goes into the mission files.
        nc_data_type: Its netCDF type code ("d", "f", "i", "c", "Q").
        meta_data_d: Its attributes.
        mdp_dim_info: Its dim_infos.

    Returns:
        The entry, or None for an error (logged).
    """
    global after_static_check
    if after_static_check:
        pass  # BREAK here to track dynamic definitions of metadata

    if meta_data_d is None:
        meta_data_d = {}

    # by default include_in_mission_profile is False so dynamically generated variables are not propagated to MMT/MMP
    # you MUST explicitly (pre)declare any variables you want to propagated
    # NODC, CF and the like prefer 'comment' to 'description' as field name:
    # Do this or query-replace the fields and be done with it
    try:
        comment = meta_data_d["description"]
        del meta_data_d["description"]
        meta_data_d["comment"] = comment
    except KeyError:
        pass

    # GBS - 2021/08/10 - not sure what this is supposed to do
    assert not ensure_long_names
    # ensure standard names follow the conventions:
    # http://cf-pcmdi.llnl.gov/documents/cf-standard-names/standard-name-table/current/cf-standard-name-table.xml
    # if ensure_long_names:
    #     # if no long name ensure either standard_name or use variable name
    #     if "long_name" not in meta_data_d:
    #         # no long name
    #         if "standard_name" not in meta_data_d:
    #             # TODO should add this info explicitly and change this to a warning
    #             meta_data_d["long_name"] = var_name

    try:
        units = meta_data_d["units"]
        if units == "qc_flag":
            del meta_data_d["units"]
            meta_data_d["flag_values"] = QC.QC_flag_values
            meta_data_d["flag_meanings"] = QC.QC_flag_meanings
        if units.find("PSU") != -1:
            # A note on PSU as a unit from the standards:
            # Because it is dimensionless the units attribute should be given as 1e-3 or 0.001 i.e. parts per thousand if salinity is in PSU.
            meta_data_d["units"] = units.replace("PSU", "1e-3")  # per spec
    except KeyError:
        # No units...
        pass

    # Form up the bits
    try:
        md = NcVarMeta(
            include_in_mission_profile=include_in_mission_profile,
            nc_data_type=nc_data_type,
            attributes=meta_data_d,
            dims=mdp_dim_info,
        )
    except ValidationError as e:
        log_error(f"Invalid netCDF metadata for {nc_var or 'Unknown'}: {describe_errors(e)}")
        return None
    if nc_var:
        if nc_var in nc_var_metadata and (nc_var_metadata[nc_var] != md):
            log_warning(
                f"Replacing nc metadata for {nc_var} ({nc_var_metadata[nc_var]}) ({md})"
            )
        nc_var_metadata[nc_var] = md  # update the master dictionary
    return md


def ensure_CF_compliance() -> None:
    """Makes the (combined) metadata table's attributes, units, names, etc. CF compliant.

    Per the nc_convention_version declared above; nc_var_metadata is updated in place.
    """
    # Write this code so it converts table entries once and is a NOP if called several times
    global after_static_check

    well_formed = True  # assume all metadata are well-formed
    nc_coordinate_vars_local: dict[str, dict[str, str]] = {}  # dim_info -> axis -> var_name
    for var_name, md in list(nc_var_metadata.items()):
        # This forms the entry 'properly' and checks for CF compliance, etc.
        md = form_nc_metadata(
            None, md.include_in_mission_profile, md.nc_data_type, md.attributes, md.dims
        )
        if md is None:
            well_formed = False
            continue
        # Do this here in case form_nc_metadata made changes
        # and to silence the replacing warning
        nc_var_metadata[var_name] = md
        try:
            axis = md.attributes["axis"]
            # There should be only a single dimension; ensured above
            if not md.include_in_mission_profile:
                log_warning(
                    "%s declares an axis (%s) but is not declared to be included in MMP/MMT!"
                    % (var_name, axis)
                )
                continue
            mdp_dim_info = md.dims[0]  # get the dim info from the tuple
            if mdp_dim_info not in nc_coordinate_vars_local:
                nc_coordinate_vars_local[mdp_dim_info] = {}
            nc_coordinate_vars_local[mdp_dim_info][axis] = var_name
        except KeyError:
            pass

    if not well_formed:
        log_critical("Unable to continue - problems in the metadata table definition")
        sys.exit(0)

    # coordinates_d for each dim_info maps an axis to a var_name
    # form a documentation string that maps an axis to a variable name
    # all coordinates must be pre-declared
    coordinate_strings: dict[str, str] = {}  # dim_info -> "T X Y Z" variable names
    for dim_info, coordinates_d in nc_coordinate_vars_local.items():
        coordinates = ""
        prefix = ""
        for axis in ["T", "X", "Y", "Z"]:  # order matters to NODC
            try:
                var = coordinates_d[axis]
                coordinates = f"{coordinates}{prefix}{var}"
                prefix = " "
            except KeyError:
                pass  # no such axis is ok...
        coordinate_strings[dim_info] = coordinates

    # fix up meta_data_d for coordinates
    # can only do this after coordinate_strings is computed above
    # mmt_time_vars = list(nc_mdp_time_vars.values())
    for _, md in list(nc_var_metadata.items()):
        if len(md.dims) == 1:  # vector?
            mdi = md.dims[0]
            # DEAD: seemed like a good idea to have each associated time variable
            # automatically added to a data variable with [TIME] in its description
            # but to be CF compliant per NODC we can only have one set of coordinates in the file,
            # so we opt explicitly for the ctd_ derived quantities.
            # if False:  # DEAD
            #     try:
            #         meta_data_d[nc_coordinates]  # did they specify 'coordinates'?
            #     except KeyError:
            #         if var_name not in mmt_time_vars:
            #             meta_data_d[
            #                 nc_coordinates
            #             ] = "[TIME]"  # this would be replaced with the associated time variable

            if (
                mdi in coordinate_strings
                and "axis" not in md.attributes  # we have some coordinates
                and mdi == nc_ctd_results_info  # this is not a primary axis
            ):  # limit this to ctd_results only per NODC
                md.attributes[nc_coordinates] = coordinate_strings[
                    mdi
                ]  # update coordinates string for documentation
    after_static_check = True


def init_tables(init_dict: dict[str, dict]) -> None:
    """Updates global structures based on configured loggers/sensors in the basestation installation.

    Args:
        init_dict: Extension name -> its initialization dictionary.
    """
    for extension, d in init_dict.items():
        if "netcdf_metadata_adds" in d:
            for key in d["netcdf_metadata_adds"]:
                if key not in nc_var_metadata:
                    # add only if there isn't a definition already
                    # this permits explicit declaration of metadata for, say, cnf columns
                    try:
                        nc_var_metadata[key] = NcVarMeta.from_entry(key, d["netcdf_metadata_adds"][key])
                    except ValueError as e:
                        log_error(f"Invalid netCDF metadata from {extension} - skipping the variable: {e}")
                else:
                    pass

    ensure_CF_compliance()  # update variable metadata for CF compliance
    # Test global consistency and requirements on metadata here...
    for time_var in list(nc_mdp_time_vars.values()):
        # Each time var needs to be included in MMP to permit decimation of data to sg_np
        try:
            md = nc_var_metadata[time_var]
            if not md.include_in_mission_profile:
                log_warning(
                    "Time var %s not declared for inclusion in MMT/MMP, as required -- fixing"
                    % time_var
                )
                # NOTE this complains that it is reasserting ... that is an ok thing
                # you can silence it by passing None as the name and setting it directly
                form_nc_metadata(
                    time_var, True, md.nc_data_type, md.attributes, md.dims
                )
        except KeyError:
            log_critical(f"Undeclared time var {time_var}")

    for instrument_var in list(nc_mdp_instrument_vars.values()):
        try:
            md = nc_var_metadata[instrument_var]
        except KeyError:
            log_critical(f"Undeclared instrument_var var {instrument_var}")


def reset_nc_char_dims() -> None:
    """Reset the dictionary of string dimensions for the a new NC file."""
    global nc_char_dims  # just for clarity
    nc_char_dims = {}


def find_string_dim(string_size: int, nc_file: netCDF4.Dataset) -> str:
    """The string dimension of a size in a netCDF file, created the first time it's needed.

    Args:
        string_size: The strings' length.
        nc_file: The file being written.

    Returns:
        The dimension's name.
    """
    global nc_char_dims
    try:
        var_dims = nc_char_dims[
            string_size
        ]  # reassign var_dims to treat as 'array' below
    except KeyError:
        var_dims = nc_char_dims[string_size] = (
            nc_string_dim_format % string_size
        )  # compute dimension name
        nc_file.createDimension(var_dims, string_size)
    return var_dims


def missing_value(md: NcVarMeta, nc_type: str | None) -> typing.Any:  # noqa: ANN401 - by the variable's type
    """The value that stands for "no data" in a variable.

    Args:
        md: Its declaration.
        nc_type: The type it's written as (a whole-mission file can override the declaration's).

    Returns:
        Its _FillValue, if it has one; else QC_MISSING for a QC variable, a blank for characters, netCDF's default
        fill value for an integer and NaN for anything else.
    """
    if "_FillValue" in md.attributes:
        return md.attributes["_FillValue"]
    if md.nc_data_type == "Q":
        return QC.QC_MISSING
    if nc_type in ("c", "S1"):
        return b" "
    if nc_type and np.dtype(nc_type).kind in "iu":
        return netCDF4.default_fillvals[np.dtype(nc_type).str[1:]]
    return nc_nan


def can_assign(value: typing.Any, nc_data_type: str, sizes: tuple[int | None, ...]) -> bool:  # noqa: ANN401 - see create_nc_var
    """Whether a value's shape fits a variable's dimensions, by netCDF4's rules.

    Args:
        value: The value.
        nc_data_type: The variable's type code.
        sizes: Its dimensions' sizes, None for an unlimited one; () for a scalar.

    Returns:
        False if assigning it is sure to fail on its shape. netCDF4 ignores length-1 dimensions and broadcasts, but
        doesn't spread a length-1 vector over a longer one.
    """
    if isinstance(value, (str, bytes)):
        if nc_data_type != "c":
            return True  # one value, converted to a number
        shape: tuple[int, ...] = () if len(value) == 1 else (len(value),)
    else:
        try:
            shape = np.shape(value)
        except ValueError:  # rows of different lengths
            return False
        if shape == (1,) and len(sizes) == 1 and sizes[0] not in (None, 1):
            return False
    fixed = tuple(n for n in sizes if n is not None)
    if len(fixed) < len(sizes):
        return True  # an unlimited dimension takes any length
    squeezed = tuple(n for n in shape if n != 1), tuple(n for n in fixed if n != 1)
    for source, target in ((shape, fixed), squeezed):
        with contextlib.suppress(ValueError):
            if np.broadcast_shapes(source, target) == target:
                return True
    return False


def create_nc_var(
    nc_file: netCDF4.Dataset,
    var_name: str,
    var_dims: tuple[str, ...],
    profile: bool,
    value: typing.Any = None,  # noqa: ANN401 - a scalar, string or array, by var_dims and the metadata
    additional_meta_data_d: dict | None = None,
    remove_meta_data: list[str] | None = None,
    timeseries_val: bool | str = False,
) -> netCDF4.Variable | None:
    """Creates a netCDF variable with the type, dimensions and missing value from the metadata table.

    With no metadata, defaults are derived from the type. Character strings get a string dimension as needed
    (nc_char_dims holds those in use by nc_file).

    Args:
        nc_file: The file to create it in.
        var_name: The variable.
        var_dims: Its dimensions.
        profile: Whether the file is a profile file (else a timeseries file).
        value: A value to assign, if the caller wants it done here.
        additional_meta_data_d: Attributes overriding the metadata table's.
        remove_meta_data: Attributes to leave out.
        timeseries_val: Whether value is a timeseries value - or, for one, a type code ("d", "f", "i",
            "c") to store it as.

    Returns:
        The variable, or None if it can't be created or assigned (logged). One whose value doesn't fit its dimensions
        isn't in the file; if the assignment fails for another reason, the variable is there, with missing values.
    """
    if var_name in nc_file.variables:
        log_debug(f"{var_name} already defined")
        return nc_file.variables[var_name]

    try:
        md = nc_var_metadata[var_name]
    except KeyError:
        # TODO what if value is not None and an array?  We should error
        # if var_dims is non-None then look up the mdp_dim_info
        if var_dims:
            log_error(
                "Unknown vector nc variable %s%s -- unable to create NC variable"
                % (var_name, var_dims)
            )
            return None  # nothing to do...
        md = form_nc_metadata(
            None, nc_data_type=None
        )  # default scalar metadata with nc_data_type explicitly None -- see below

    if md is None:
        return None  # form_nc_metadata logged why
    nc_data_type = md.nc_data_type
    meta_data_d = md.attributes
    if timeseries_val:
        if isinstance(timeseries_val, str):
            nc_data_type = timeseries_val
        elif md.mission_type:
            nc_data_type = md.mission_type
    if nc_data_type is None:
        if value is None:
            log_error(
                "Unable to determine type for %s -- unable to create NC variable"
                % var_name
            )
            return None  # nothing to do...

        if isinstance(value, int):
            nc_data_type = "i"
        elif isinstance(value, float):
            nc_data_type = "d"
        # TODO: GBS 2020/02/21 - the type here *might* be better as bytes....
        elif isinstance(value, str):
            nc_data_type = "c"
        # TODO: GBS 2020/02/21 - This might be a good ultimate backstop.
        # elif isinstance(value, bytes):
        #    nc_data_type = 'c'
        #    value = value.decode('utf-8')
        #    log_warning("NC type for %s was bytes - converted to str" % (var_name, ))
        else:
            if len(var_dims) == 1 and var_dims[0] == nc_dim_sg_data_point:
                nc_data_type = "d"
            else:
                log_error(
                    "Unknown NC type %s for %s - unable to create NC variable"
                    % (type(value), var_name)
                )
                return None  # c'est la vie...
        log_warning(f"Missing metadata for {var_name} type should be '{nc_data_type}'")
        # update data type and silence subsequent references
        md = form_nc_metadata(
            var_name,
            md.include_in_mission_profile,
            nc_data_type,
            meta_data_d,
            md.dims,
        )
        if md is None:
            return None  # form_nc_metadata logged why

    log_debug(f"Creating netCDF var {var_name} nc_type={nc_data_type}")

    if nc_data_type == "Q":  # Handle QC encoding
        nc_data_type = "c"  # coerce type and value
        value = typing.cast(typing.Any, QC.encode_qc(value))

    # A variable can't be taken out of the file again, so check first. (A string scalar's dimension is made to fit.)
    # A dimension that isn't in the file is left for createVariable to refuse.
    if (
        value is not None
        and not (var_dims == nc_scalar and nc_data_type == "c")
        and all(dim in nc_file.dimensions for dim in var_dims)
    ):
        dims = [nc_file.dimensions[dim] for dim in var_dims]
        sizes = tuple(None if dim.isunlimited() else len(dim) for dim in dims)
        if not can_assign(value, nc_data_type, sizes):
            log_error(
                f"Unable to assign value to nc var {var_name} {var_dims} - value of shape"
                f" {getattr(value, 'shape', None) or (len(value),)} doesn't fit {sizes}"
                " - variable not created"
            )
            return None

    if var_dims == nc_scalar:  # scalar variable?
        # DEBUG print "create_dim: %s None" % var_name
        if nc_data_type == "c":
            # Handle string scalars -- arrays of characters
            # We determine or reuse specific string dimensions
            # NOTE ARGO forces all strings to the nearest power of 2 size

            # NetCDF libraries to not handle empty string values and cause processing of netCDF
            # files with such strings to crash/halt.
            if value is None or len(value) == 0:
                log_error(
                    "Must supply a non-empty value for string-valued NC var (%s) -- variable not created "
                    % var_name
                )
                return None
            size = len(value)
            var_dims = (find_string_dim(size, nc_file),)
            nc_var = nc_file.createVariable(
                var_name,
                "c",
                var_dims,
                compression="zlib",
                complevel=9,
                fill_value=meta_data_d.get("_FillValue", False),
            )
        else:  # another type we know
            nc_var = nc_file.createVariable(
                var_name,
                nc_data_type,
                (),
                compression="zlib",
                complevel=9,
                fill_value=meta_data_d.get("_FillValue", False),
            )
        if value is None:
            # try replacing the initial value with the fill value, if any
            with contextlib.suppress(KeyError):
                value = meta_data_d["_FillValue"]
            # if not, ah well, use None as is and hope for the best
    else:  # an explicit tuple of dimensions
        # DEBUG print "create_dim: %s ('%s')" % (var_name, string.join(var_dims,','))
        log_debug(f"{var_name} {nc_data_type} {var_dims}")

        # Special case - if this is an array of strings, generate the string dimension, add
        # it to the dimensions, generate the variable and update the value per this:
        if (
            isinstance(value, np.ndarray)
            and value.ndim == 1
            and value.dtype.kind == "S"
        ):
            # N.B. - Assumes all strings in the array are already the same size
            size = np.char.str_len(value)[0]
            if value is None or size == 0:
                log_error(
                    "Must supply a non-empty value for string-valued NC var (%s) -- variable not created "
                    % var_name
                )
                return None
            str_dim = find_string_dim(size, nc_file)
            nc_var = nc_file.createVariable(
                var_name,
                nc_data_type,
                (var_dims[0], str_dim),
                compression="zlib",
                complevel=9,
                fill_value=meta_data_d.get("_FillValue", False),
            )
            # netCDF4.stringtochar() with encoding="bytes" returns a flat array
            # instead of shape value.shape + (itemsize,) - reshape it ourselves
            orig_shape = value.shape
            itemsize = value.dtype.itemsize
            value = netCDF4.stringtochar(value, encoding="bytes").reshape(
                orig_shape + (itemsize,)
            )
        else:
            nc_var = nc_file.createVariable(
                var_name,
                nc_data_type,
                var_dims,
                compression="zlib",
                complevel=9,
                fill_value=meta_data_d.get("_FillValue", False),
            )
    assigned = True
    if value is not None:
        try:
            if var_dims == nc_scalar:
                nc_var.assignValue(value)  # scalar
            else:
                # netCDF4 is calling shape on the numpy array - which has been deprecated
                # TODO - this may be fixed wit https://github.com/Unidata/netcdf4-python/pull/1469, once
                # it gets out into release
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", category=DeprecationWarning)
                    nc_var[:] = value  # array
        except ValueError as exception:
            log_error(
                f"Unable to assign value to nc var {var_name} {var_dims} ({exception.args}) - filled with missing values"
            )
            assigned = False
        except Exception:
            log_error(f"Unable to assign value to nc var {var_name} {var_dims} - filled with missing values")
            assigned = False
        if not assigned:
            missing = missing_value(md, nc_data_type)
            nc_var[...] = QC.encode_qc(missing) if md.nc_data_type == "Q" else missing

    # update the metadata on variable
    if additional_meta_data_d or remove_meta_data:
        md = {}  # make a copy of the metadata
        md.update(meta_data_d)
        if additional_meta_data_d:
            md.update(additional_meta_data_d)  # will override default or add
        if remove_meta_data:
            for tag in remove_meta_data:
                if tag in md:
                    del md[tag]  # off with its head!
    else:
        md = meta_data_d

    for attr_name, vvalue in list(md.items()):
        try:
            vvalue.index("[P]")
        except Exception:
            pass
        else:
            vvalue = vvalue.replace("[P]", "profile" if profile else "sample")

        try:
            vvalue.index("[D]")
        except Exception:
            pass
        else:
            vvalue = vvalue.replace("[D]", "profile" if profile else "dive")

        # DEAD: see comment on coordinates in ensure_CF_compliance()
        # if False and var_dims:
        #     try:
        #         vvalue.index("[TIME]")
        #         time_var = nc_mdp_time_vars[var_dims[0]]  # Assume first entry in tuple
        #     except:
        #         pass
        #     else:
        #         vvalue = vvalue.replace(
        #             "[TIME]", time_var if time_var != var_name else ""
        #         )
        # BUG: netcdf.py dies if vvalue is an empty string ''
        if attr_name != "_FillValue":
            nc_var.__setattr__(attr_name, vvalue)  # assert the metdata attribute
        # to fetch, use getattr(nc_var,attr_name) or nc_var.__getattribute__(attr_name)

    return nc_var if assigned else None
