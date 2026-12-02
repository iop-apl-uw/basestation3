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

"""Misc utility routines that require other basestation modules."""

# This is the place for routines that depend on other basestation modules that in turn
# depend on other modules (with possible circular references).

import ast
import collections
import contextlib
import pathlib
import re

import netCDF4

import BaseNetCDF
import BaseOpts
import CalibConst
import Utils
from BaseLog import log_debug, log_error, log_warning
from NcVarMeta import NcVarMeta

col_ncmeta_map_type = collections.namedtuple(
    "col_ncmeta_map_type", ["nc_var_name", "nc_meta_str"]
)


def parse_cnf_metadata(text: str) -> tuple:
    """Parses the netCDF metadata in a .cnf comment line: python literals, plus the names below.

    Anything else (a call, an expression) is a ValueError from ast, and text that isn't python a SyntaxError.

    Args:
        text: The line's text, e.g. "('eng_x', [False, 'd', {'units': 'V'}, nc_scalar])".

    Returns:
        The variable's name and its declaration (or a register_sensor_dim_info... name and its arguments).
    """
    names = {
        "nc_nan": BaseNetCDF.nc_nan,
        "nc_scalar": BaseNetCDF.nc_scalar,
        "nc_sg_data_info": BaseNetCDF.nc_sg_data_info,
    }

    class Names(ast.NodeTransformer):
        def visit_Name(self, node: ast.Name) -> ast.expr:
            # literal_eval gives back whatever value a Constant holds
            return ast.Constant(names[node.id]) if node.id in names else node  # ty: ignore[invalid-argument-type]

    return ast.literal_eval(Names().visit(ast.parse(text, mode="eval")))


def read_cnf_file(
    conf_file_name: str,
    encode_list: bool = True,
    ensure_list: list[str] | None = None,
    lower: bool = True,
    mission_dir: pathlib.Path | None = None,
    results_d: dict | None = None,
) -> tuple[dict, dict] | tuple[None, None]:
    """Reads a glider .cnf file's parameter=value lines into a dict.

    These files have a different format from the cnf files ConfigParser reads. Values are parsed as
    integers or floats, else kept as strings.

    Args:
        conf_file_name: The file's name (e.g. "SBECT.cnf").
        encode_list: A property given more than once becomes a list of its values; if False, the last
            value is kept.
        ensure_list: Properties that are always lists, even with one value (default ["column"]).
        lower: Lower-case the property names.
        mission_dir: The directory the file is in (default: the current directory).
        results_d: If a dict, the file's contents (as a string) are saved to it, or restored from it when
            the file is gone, and the netCDF metadata is registered as needed.

    Returns:
        (values, metadata): the properties, and any parameter metadata (from a scicon sensor cnf file);
        (None, None) if there's no file.
    """
    if ensure_list is None:
        ensure_list = ["column"]
    nc_conf_file_name = conf_file_name.replace(".", "_")
    cnf_file_contents = None
    filename = pathlib.Path(conf_file_name)
    if mission_dir is not None:
        filename = mission_dir / conf_file_name
    if filename.exists():
        try:
            cnf_file = filename.open("r")
        except OSError as exception:
            log_debug("Could not open %s (%s)" % (filename, exception.args))
            # fallthrough
        else:
            cnf_file_contents = []
            for conf_line in cnf_file:
                conf_line = (
                    conf_line.rstrip()
                )  # what about .rstrip(chr(0x1a)) for files uploaded from glider?
                if conf_line == "":
                    continue
                # keep comment lines, etc.
                cnf_file_contents.append(conf_line)
            cnf_file.close()
            cnf_file_contents = "\n".join(cnf_file_contents)

    if cnf_file_contents is not None:
        if results_d is not None:
            try:
                BaseNetCDF.nc_var_metadata[nc_conf_file_name]
            except KeyError:
                BaseNetCDF.form_nc_metadata(nc_conf_file_name, False, "c")
            results_d[nc_conf_file_name] = (
                cnf_file_contents  # save/update cnf file contents
            )
    else:
        if results_d is not None:
            try:
                cnf_file_contents = results_d[nc_conf_file_name]  # any saved version?
            except KeyError:
                return (None, None)  # nope
        else:
            return (None, None)  # neither saved nor file

    cnf_dict = {}
    nc_meta_dict = collections.OrderedDict()
    for conf_line in cnf_file_contents.split("\n"):
        log_debug("Processing %s line (%s)" % (conf_file_name, conf_line))
        if conf_line[0] == "#":
            cl = conf_line[1:].rstrip().lstrip()
            if cl.startswith("(") and cl.endswith(")"):
                # nc meta data adds are potentially included as comments
                # Looks like dimension register - just stash the line
                try:
                    tmp = col_ncmeta_map_type(*parse_cnf_metadata(cl))
                except Exception as e:
                    log_error(f"Error processing nc meta data in {conf_file_name} ({conf_line}): {e}")
                else:
                    if tmp.nc_var_name.startswith("register_sensor_dim_info"):
                        nc_meta_dict[tmp.nc_var_name] = tmp.nc_meta_str
                    else:
                        try:
                            nc_meta_dict[tmp.nc_var_name] = NcVarMeta.from_entry(
                                tmp.nc_var_name, tmp.nc_meta_str
                            )
                        except ValueError as e:
                            log_error(
                                f"netcdf meta data in {conf_file_name} ({conf_line}) is not formed correctly: {e}"
                            )
            continue  # next line
        # parameter=value line
        conf_elts = conf_line.split("=")
        prop = conf_elts[0]
        if lower:
            prop = prop.lower()  # Convert to lower case
        value = conf_elts[1]
        try:
            value = int(value)
        except Exception:
            # TODO? If string is enclosed in "", remove them?
            with contextlib.suppress(Exception):
                # encode as-is, a string
                value = float(value)
        try:
            values = cnf_dict[prop]
        except KeyError:
            if prop in ensure_list:
                values = [value]
            else:
                values = value
        else:
            if encode_list:
                if not isinstance(values, list):
                    values = [values]
                values.append(value)
            else:
                values = value  # use most recent value
        cnf_dict[prop] = values  # update

    return (cnf_dict, nc_meta_dict)


def extract_calib_consts(dive_nc_file: netCDF4.Dataset) -> dict[str, str | int | float]:
    """Extracts the calibration constants from a dive's netCDF file.

    Args:
        dive_nc_file: The open dive netCDF file.

    Returns:
        The calibration constants.
    """
    calib_consts = {}

    sgc_var = re.compile(f"^{BaseNetCDF.nc_sg_cal_prefix}")

    for dive_nc_varname, nc_var in list(dive_nc_file.variables.items()):
        nc_is_scalar = len(nc_var.shape) == 0  # treat strings as scalars
        if sgc_var.search(dive_nc_varname):
            _, variable = sgc_var.split(dive_nc_varname)
            if nc_is_scalar:
                calib_consts[variable] = nc_var.getValue().item()
            else:  # nc_string
                calib_consts[variable] = (
                    nc_var[:].tobytes().decode("utf-8")
                )  # string comments

    return calib_consts


def get_mission_timeseries_name(
    base_opts: BaseOpts.BaseOptions,
    direc: str | None = None,
    basename: str = "timeseries",
) -> pathlib.Path:
    """The path of a mission's whole-mission netCDF file, e.g. sg123_<mission title>_timeseries.nc.

    The name comes from the mission's sg_calib_constants.m (glider id and mission title).

    Args:
        base_opts: The options (mission_dir, and ignore_flight_model if set); if None, direc is used.
        direc: The mission directory when there are no options (default: the current directory).
        basename: The file's kind, e.g. "timeseries" or "profile".

    Returns:
        The path, in the mission directory.
    """
    ignore_fm = True
    if base_opts:
        mydir = base_opts.mission_dir
        if hasattr(base_opts, "ignore_flight_model"):
            ignore_fm = base_opts.ignore_flight_model
    elif direc:
        mydir = pathlib.Path(direc)
    else:
        mydir = pathlib.Path("./")

    sg_calib_file_name = mydir / "sg_calib_constants.m"

    # Read sg_calib_constants file
    calib_consts = CalibConst.getSGCalibrationConstants(
        sg_calib_file_name, not ignore_fm
    )

    # calib_consts is set; figure out filename, etc.
    try:
        instrument_id = int(calib_consts["id_str"])
    except Exception:
        instrument_id = int(base_opts.instrument_id)

    if instrument_id == 0:
        log_warning("Unable to determine instrument id; assuming 0")

    # platform_id = "SG%03d" % instrument_id

    mission_title = Utils.mission_title_basename(calib_consts)
    return mydir / f"sg{instrument_id:03d}_{mission_title}_{basename}.nc"


def add_scicon_stats(instrument: str) -> dict:
    """The netCDF metadata for a scicon instrument's auxdata and on/pump-time statistics.

    Also registers the instrument's auxdata dimension with BaseNetCDF.

    Args:
        instrument: The instrument's name, e.g. "sbect".

    Returns:
        Variable name -> netCDF metadata entry, for the extension to add.
    """
    meta_data_adds = {}

    nc_instrument_auxdata_info = f"{instrument}_auxdata_info"
    BaseNetCDF.register_sensor_dim_info(
        nc_instrument_auxdata_info,
        f"{instrument}_auxdata_point",
        None,
        True,
        None,
    )
    meta_data_adds[f"{instrument}_auxdata_time"] = NcVarMeta(
        include_in_mission_profile=False,
        nc_data_type="d",
        attributes={"description": f"{instrument} epoch time for auxdat"},
        dims=(nc_instrument_auxdata_info,),
    )
    meta_data_adds[f"{instrument}_auxdata_data"] = NcVarMeta(
        include_in_mission_profile=False,
        nc_data_type="c",
        attributes={"description": f"{instrument} auxdata %s"},
        dims=(nc_instrument_auxdata_info,),
    )

    for cast, tag in (
        ("truck", "truck"),
        ("a", "dive"),
        ("b", "climb"),
        ("c", "loiter"),
        ("d", "surfaceloiter"),
    ):
        meta_data_adds["%s_ontime_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "%s total time turned on %s" % (instrument, tag),
                "units": "secs",
            },
            dims=BaseNetCDF.nc_scalar,
        )
        meta_data_adds["%s_pumptime_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "%s total time pump was turned on %s"
                % (instrument, tag),
                "units": "secs",
            },
            dims=BaseNetCDF.nc_scalar,
        )
        meta_data_adds["%s_samples_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={"description": "%s total number of samples taken %s" % (instrument, tag)},
            dims=BaseNetCDF.nc_scalar,
        )
        meta_data_adds["%s_timeouts_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "%s total number of samples timed out on %s"
                % (instrument, tag)
            },
            dims=BaseNetCDF.nc_scalar,
        )
        meta_data_adds["%s_timeouts_times_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="c",
            attributes={
                # Do not specify - xarray gets horribly confused if the units are supplied
                # "units": "seconds since 1970-1-1 00:00:00",
                "description": "%s epoch times for of timeouts %s" % (instrument, tag),
            },
            dims=BaseNetCDF.nc_scalar,
        )
        meta_data_adds["%s_errors_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="i",
            attributes={
                "description": "%s total number of samples errored out on %s"
                % (instrument, tag)
            },
            dims=BaseNetCDF.nc_scalar,
        )
        meta_data_adds["%s_starttime_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "%s epoch time for start of profile %s"
                % (instrument, tag),
            },
            dims=BaseNetCDF.nc_scalar,
        )
        meta_data_adds["%s_stoptime_%s" % (instrument, cast)] = NcVarMeta(
            include_in_mission_profile=False,
            nc_data_type="d",
            attributes={
                "description": "%s epoch time for end of profile %s"
                % (instrument, tag),
            },
            dims=BaseNetCDF.nc_scalar,
        )

    return meta_data_adds


# TODO - move this to the extension and have other things call that to get answers
def known_tridente_channels() -> tuple:
    """The tridente channel combinations known to basestation.

    The list of all possible tridente channels can be auto generated but
    to conserve memory and runtime, the list is kept the those known variantes.

    If it becomes to combersome to mantain a master list, the next approach is to
    have GetTridenteChannels.py add locally found channel combinations to
    local to the basestation cache (this doesn't help reprocessing on other machines)

    See tridente.md in the docs directory for furhter details on the naming scheme

    Returns:
        The channel combinations, e.g. "bb700bb470chla470".
    """
    return ("bb700bb470chla470", "bb700chla470fdom365", "chla470fdom365tu700")
