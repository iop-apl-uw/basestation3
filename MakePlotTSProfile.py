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

"""Routines for analysis based plots for reduced TS profiles."""

import os
import pathlib
import pdb
import sys
import time
import traceback

import numpy as np
import plotly.graph_objects
import seawater
import xarray as xr

import BaseOpts
import BaseOptsType
import PlotUtils
import PlotUtilsPlotly
import Utils
from BaseLog import (
    BaseLogger,
    log_critical,
    log_debug,
    log_error,
    log_info,
    log_warning,
)

DEBUG_PDB = False


#
# Plots/Analysis
#
def plot_ts_profile(
    profile_file: pathlib.Path, dive_num: int, base_opts: BaseOpts.BaseOptions
) -> list[pathlib.Path]:
    """Plot a text version of a reduced TS profile.

    Args:
        profile_file: The reduced profile (.npro or .npro_ct.dat) - a %first_bin_depth/%bin_width
            header, then temperature and salinity columns.
        dive_num: The dive number.
        base_opts: Options object.

    Returns:
        The plot files written.
    """
    with profile_file.open("r") as fi:
        for ll in fi.readlines():
            if ll.startswith("%first_bin_depth"):
                first_bin_depth = float(ll.split(":")[1])
            elif ll.startswith("%bin_width"):
                bin_width = float(ll.split(":")[1])

    data = np.genfromtxt(profile_file, comments="%", names=("temperature", "salinity"))

    depth = np.arange(first_bin_depth, bin_width * len(data["temperature"]), bin_width)

    return plot_ts_profile_core(
        bin_width, depth, data["temperature"], data["salinity"], dive_num, base_opts
    )


def plot_ncdf_profile(ncf_file: pathlib.Path, base_opts: BaseOpts.BaseOptions) -> list[pathlib.Path]:
    """Plot a network netCDF (.ncdf) file's reduced TS and/or WetLabs profile.

    Args:
        ncf_file: The network netCDF file.
        base_opts: Options object.

    Returns:
        The plot files written.
    """
    ds = xr.open_dataset(ncf_file)

    ret_val = []
    if "temperature" in ds.variables:
        ret_val += plot_ts_profile_core(
            np.diff(ds["depth"])[0],
            ds["depth"],
            ds["temperature"][0],
            ds["salinity"][0],
            ds["dive_number"],
            base_opts,
        )

    if "sig470nm" in ds.variables:
        channels = {
            name: ds[name].values
            for name in ("sig470nm", "sig700nm", "sig695nm")
            if name in ds.variables
        }
        ret_val += plot_wl_profile_core(
            ds["wl_depth"].values, channels, int(ds["dive_number"]), base_opts
        )

    return ret_val


# Raw WetLabs .npro_wl.dat column names -> this project's canonical sensor
# variable names - matches BaseNetwork.py's WL_RAW_TO_CANONICAL (kept as a
# small standalone copy here for the same reason: Sensors/ isn't a regular
# importable package - it's loaded as sensor extensions dynamically, not
# via static import).
WL_RAW_TO_CANONICAL = {
    "470sig": "sig470nm",
    "700sig": "sig700nm",
    "Chlsig": "sig695nm",
    "temp": "temp",
}


def plot_wl_profile(
    profile_file: pathlib.Path, dive_num: int, base_opts: BaseOpts.BaseOptions
) -> list[pathlib.Path]:
    """Plot a text version of a reduced WetLabs (optical) profile.

    Args:
        profile_file: The reduced profile (.npro_wl.dat) - a %first_bin_depth/%bin_width/%columns
            header, then the columns.
        dive_num: The dive number.
        base_opts: Options object.

    Returns:
        The plot files written; empty if the header can't be read (logged).
    """
    first_bin_depth = None
    bin_width = None
    names = None
    with profile_file.open("r") as fi:
        for ll in fi.readlines():
            if ll.startswith("%first_bin_depth"):
                first_bin_depth = float(ll.split(":")[1])
            elif ll.startswith("%bin_width"):
                bin_width = float(ll.split(":")[1])
            elif ll.startswith("%columns:"):
                names = tuple(ll.split(":", 1)[1].split())

    if first_bin_depth is None or bin_width is None or names is None:
        log_error(f"Could not read header from {profile_file}")
        return []

    data = np.genfromtxt(profile_file, comments="%", names=names)
    depth = np.arange(first_bin_depth, bin_width * len(data[names[0]]), bin_width)

    channels = {
        WL_RAW_TO_CANONICAL.get(raw_name, raw_name): data[raw_name]
        for raw_name in names
        if WL_RAW_TO_CANONICAL.get(raw_name, raw_name)
        in ("sig470nm", "sig700nm", "sig695nm")
    }

    return plot_wl_profile_core(depth, channels, dive_num, base_opts)


def plot_wl_profile_core(
    depth: np.ndarray, channels: dict[str, np.ndarray], dive_num: int, base_opts: BaseOpts.BaseOptions
) -> list[pathlib.Path]:
    """Core plotting routine for a WetLabs optical profile (blue/red scattering, chlorophyll fluorescence vs depth).

    Raw counts, not calibrated - this is a quick network preview, not the
    full per-dive WetLabs plot (see Plotting/DiveWetlabs.py for that),
    whose channel names/colors this mirrors for visual consistency.

    Args:
        depth: Bin depths (m).
        channels: Raw counts per bin, keyed by canonical channel name (sig470nm, sig700nm, sig695nm).
        dive_num: The dive number.
        base_opts: Options object.

    Returns:
        The plot files written.
    """
    ret_val = []

    fig = plotly.graph_objects.Figure()

    chan_style = {
        "sig470nm": ("Blue scattering", "DarkBlue"),
        "sig700nm": ("Red scattering", "DarkRed"),
        "sig695nm": ("Chlorophyll fluorescence", "Green"),
    }

    for canonical_name, values in channels.items():
        name, color = chan_style.get(canonical_name, (canonical_name, "Black"))
        fig.add_trace(
            {
                "y": depth,
                "x": values,
                "name": name,
                "type": "scatter",
                "mode": "markers",
                "marker": {
                    "symbol": "triangle-down",
                    "color": color,
                },
                "hovertemplate": "%{x:.0f} counts<br>%{y:.2f} meters<extra></extra>",
            }
        )

    fig.update_layout(
        {
            "xaxis": {
                "title": "Raw counts",
                "showgrid": False,
            },
            "yaxis": {
                "title": "Depth (m)",
                "range": [depth.max(), 0],
            },
            "title": {
                "text": "Raw WetLabs optical profile vs Depth",
                "xanchor": "center",
                "yanchor": "top",
                "x": 0.5,
                "y": 0.95,
            },
        }
    )

    ret_val.extend(
        PlotUtilsPlotly.write_output_files(
            base_opts,
            "dv%04d_reduced_wl" % (dive_num,),
            fig,
        )
    )
    return ret_val


def plot_ts_profile_core(
    bin_width: float,
    depth: np.ndarray | xr.DataArray,
    temperature: np.ndarray | xr.DataArray,
    salinity: np.ndarray | xr.DataArray,
    dive_num: int | xr.DataArray,
    base_opts: BaseOpts.BaseOptions,
) -> list[pathlib.Path]:
    """Core plotting routine for a reduced TS profile (temperature, salinity and density vs depth).

    Args:
        bin_width: Bin width (m).
        depth: Bin depths (m).
        temperature: Temperature per bin (degC).
        salinity: Salinity per bin (PSU).
        dive_num: The dive number (a scalar DataArray from a network netCDF file).
        base_opts: Options object.

    Returns:
        The plot files written.
    """
    ret_val = []

    fig = plotly.graph_objects.Figure()

    fig.add_trace(
        {
            "y": depth,
            "x": salinity,
            "name": "Salinity",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            "mode": "markers",
            "marker": {
                "symbol": "triangle-down",
                "color": "DarkBlue",
                #'line':{'width':1, 'color':'LightSlateGrey'}
            },
            "hovertemplate": "%{x:.2f} psu<br>%{y:.2f} meters<extra></extra>",
        }
    )

    fig.add_trace(
        {
            "y": depth,
            "x": temperature,
            "name": "Temp",
            "type": "scatter",
            "xaxis": "x2",
            "yaxis": "y2",
            "mode": "markers",
            "marker": {
                "symbol": "triangle-down",
                "color": "DarkMagenta",
                #'size':10,'line':{'width':1, 'color':'DarkSlateGrey'}
            },
            "hovertemplate": "%{x:.2f} C<br>%{y:.2f} meters<extra></extra>",
        }
    )

    title_text = (
        f"Raw/Uncorrect CTD Temperature and Salinity vs Depth<br>Binned to {bin_width}m"
    )
    fig.update_layout(
        {
            "xaxis": {
                "title": "Salinity (PSU)",
                "showgrid": False,
                # "range": [np.min(data["salinity"]), np.max(data["salinity"])],
            },
            "yaxis": {
                "title": "Depth (m)",
                #'autorange' : 'reversed',
                "range": [
                    depth.max(),
                    0,
                ],
            },
            "xaxis2": {
                "title": "Temperature (C)",
                #'titlefont': {'color': 'rgb(148, 103, 189)'},
                #  'tickfont': {color: 'rgb(148, 103, 189)'},
                "overlaying": "x1",
                "side": "top",
                # "range": [np.min(data["temperature"]), np.max(data["temperature"])],
            },
            "yaxis2": {
                "title": "Depth (m)",
                "overlaying": "y1",
                "side": "right",
                #'autorange' : 'reversed',
                "range": [
                    max(depth),
                    0,
                ],
            },
            "title": {
                "text": title_text,
                "xanchor": "center",
                "yanchor": "top",
                "x": 0.5,
                "y": 0.95,
            },
            "margin": {
                "t": 150,
            },
        }
    )

    ret_val.extend(
        PlotUtilsPlotly.write_output_files(
            base_opts,
            "dv%04d_reduced_ctd" % (dive_num,),
            fig,
        )
    )

    # TS plot

    temperature_dive = temperature
    salinity_dive = salinity
    depth_dive = depth

    # Countour the density
    min_salinity = np.nanmin(salinity) - (
        0.05 * abs(np.nanmax(salinity) - np.nanmin(salinity))
    )
    max_salinity = np.nanmax(salinity) + (
        0.05 * abs(np.nanmax(salinity) - np.nanmin(salinity))
    )

    min_temperature = np.nanmin(temperature) - (
        0.05 * abs(np.nanmax(temperature) - np.nanmin(temperature))
    )
    max_temperature = np.nanmax(temperature) + (
        0.05 * abs(np.nanmax(temperature) - np.nanmin(temperature))
    )

    fig = plotly.graph_objects.Figure()

    # plt.xlim(xmax = max_salinity, xmin = min_salinity)
    # plt.ylim(ymax = max_temperature, ymin = min_temperature)

    sgrid = np.linspace(min_salinity, max_salinity)
    tgrid = np.linspace(min_temperature, max_temperature)

    (Sg, Tg) = np.meshgrid(sgrid, tgrid)
    Pg = np.zeros((len(Sg), len(Tg)))
    with np.errstate(invalid="ignore"):
        sigma_grid = seawater.dens(Sg, Tg, Pg) - 1000.0

    # What a hack - this intermediate step is needed for plot.ly
    tg = Tg[:, 0][:]
    sg = Sg[0, :][:]

    fig.add_trace(
        {
            "x": sg,
            "y": tg,
            "z": sigma_grid[:],
            "type": "contour",
            "contours_coloring": "none",
            "showscale": False,
            "showlegend": True,
            "name": "Density",
            "contours": {
                "showlabels": True,
            },
            "hoverinfo": "skip",
        }
    )

    cmin = np.nanmin(depth)
    cmax = np.nanmax(depth)

    with np.errstate(invalid="ignore"):
        sigma_dive = (
            seawater.dens(
                salinity_dive, temperature_dive, np.zeros(len(temperature_dive))
            )
            - 1000.0
        )
    # sigma_climb = (
    #     seawater.dens(
    #         salinity_climb, temperature_climb, np.zeros(len(temperature_climb))
    #     )
    #     - 1000.0
    # )

    fig.add_trace(
        {
            "y": temperature_dive,
            "x": salinity_dive,
            "customdata": sigma_dive,
            # Not sure where this came from - previous version had this for dive and no
            # meta for climb.  Might have been to address the sometimes mis-matched color bars
            # "meta": {"colorbar": depth_dive,},
            "meta": depth_dive,
            "name": "Dive",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            "mode": "markers",
            "marker": {
                "symbol": "triangle-down",
                "color": depth_dive,
                "colorbar": {
                    "title": "Depth(m)",
                    "len": 0.8,
                },
                "colorscale": "jet",
                "reversescale": True,
                "cmin": cmin,
                "cmax": cmax,
                #'line':{'width':1, 'color':'LightSlateGrey'}
            },
            "hovertemplate": "Dive<br>%{x:.2f} psu<br>%{y:.3f} C<br>%{customdata:.2f}"
            " sigma-t<br>%{meta:.2f} meters<extra></extra>",
        }
    )

    # fig.add_trace(
    #     {
    #         "y": temperature_climb,
    #         "x": salinity_climb,
    #         "meta": depth_climb,
    #         "customdata": np.squeeze(
    #             np.dstack(
    #                 (np.transpose(sigma_climb), np.transpose(point_num_ctd_climb))
    #             )
    #         ),
    #         "name": "Climb",
    #         "type": "scatter",
    #         "xaxis": "x1",
    #         "yaxis": "y1",
    #         "mode": "markers",
    #         "marker": {
    #             "symbol": "triangle-up",
    #             "color": depth_climb,
    #             "colorbar": {
    #                 "title": "Depth(m)",
    #                 "len": 0.7 if freeze_pt is not None else 0.8,
    #             },
    #             "colorscale": "jet",
    #             "reversescale": True,
    #             "cmin": cmin,
    #             "cmax": cmax,
    #             #'line':{'width':1, 'color':'LightSlateGrey'}
    #         },
    #         "hovertemplate": "Climb<br>%{x:.2f} psu<br>%{y:.3f} C<br>%{customdata[0]:.2f}"
    #         + " sigma-t<br>%{customdata[1]:d} point_num<br>%{meta:.2f} meters<extra></extra>",
    #     }
    # )

    title_text = (
        f"Raw/Uncorrect CTD Temperature and Salinity vs Depth<br>Binned to {bin_width}m"
    )

    # aspect_ratio = (max_salinity - min_salinity) / (max_temperature - min_temperature)

    fig.update_layout(
        {
            "xaxis": {
                "title": "Salinity (PSU)",
                "showgrid": True,
                "range": [min_salinity, max_salinity],
            },
            "yaxis": {
                "title": "Temperature (C)",
                "range": [min_temperature, max_temperature],
                #'scaleanchor' : 'x1',
                #'scaleratio' : aspect_ratio,
            },
            "title": {
                "text": title_text,
                "xanchor": "center",
                "yanchor": "top",
                "x": 0.5,
                "y": 0.95,
            },
            "margin": {
                "t": 150,
            },
        }
    )

    ret_val.extend(
        PlotUtilsPlotly.write_output_files(
            base_opts,
            "dv%04d_reduced_ts" % (dive_num,),
            fig,
        )
    )

    return ret_val


def load_additional_arguments() -> tuple[list[str], dict, dict]:
    """Defines and extends arguments related to this extension.

    Called by BaseOpts when the extension is set to be loaded.

    Returns:
        (the BaseOpts options this extension also uses, its option groups (none), its own
        options (none)).
    """
    return (
        # Add this module to these options defined in BaseOpts
        [
            "save_svg",
            "save_png",
            "save_jpg",
            "save_webp",
            "thumbnail_webp",
            "compress_div",
            "full_html",
            "plot_directory",
            "mission_dir",
        ],
        # Option groups
        {},
        # Additional arguments
        {},
    )


# pylint: disable=unused-argument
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
    """Basestation extension for plotting X3 compressed TS profiles.

    Args:
        cmdline_args: Command line arguments, when run stand-alone.
        instrument_id: The glider's id (unused).
        base_opts: Options object - None when run stand-alone (built from cmdline_args).
        sg_calib_file_name: The mission's sg_calib_constants.m (unused).
        dive_nc_file_names: The dive netCDF files processed in this run (unused).
        nc_files_created: The netCDF files created or updated in this run (unused).
        processed_other_files: The other files processed in this run - the reduced profiles to
            plot are taken from it, and the plots written are appended to it. None when run
            stand-alone (the --profile_filenames, or the mission's .ncdf/.npro_ct.dat/.npro_wl.dat).
        known_mailer_tags: The tags .mailer accepts (unused).
        known_ftp_tags: The tags .ftp accepts (unused).
        processed_file_names: All the files processed in this run (unused).

    Returns:
        0 for success (although there may have been individual errors in
            file processing).
        Non-zero for critical problems.
    """
    if base_opts is None:
        add_to_arguments, _, _ = load_additional_arguments()

        base_opts = BaseOpts.BaseOptions(
            "Basestation extension for plotting X3 compressed or network cdf TS profiles",
            add_to_arguments=add_to_arguments,
            additional_arguments={
                "profile_filenames": BaseOptsType.options_t(
                    "",
                    {
                        "MakePlotTSProfile",
                    },
                    ("profile_filenames",),
                    str,
                    {
                        "help": "Name of TS profile file(s) or network cdf (.ncdf) files to plot",
                        "nargs": "*",
                    },
                ),
            },
            cmdline_args=cmdline_args,
        )

    BaseLogger(base_opts)  # initializes BaseLog

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    if not base_opts.mission_dir:
        log_error("--mission_dir must be set")
        return 1

    log_info(
        "Started processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )

    log_debug(f"processed_other_files {processed_other_files}")
    Utils.check_versions(base_opts)

    profile_file_names = []
    ncdf_file_names = []

    if processed_other_files is None:
        if hasattr(base_opts, "profile_filenames") and base_opts.profile_filenames:
            processed_other_files = [
                base_opts.mission_dir / x for x in base_opts.profile_filenames
            ]
        else:
            processed_other_files = []
            for m in base_opts.mission_dir.glob("p???????.ncdf"):
                processed_other_files.append(m)
            for m in base_opts.mission_dir.glob("p???????.npro_ct.dat"):
                processed_other_files.append(m)
            for m in base_opts.mission_dir.glob("p???????.npro_wl.dat"):
                processed_other_files.append(m)

    if PlotUtils.setup_plot_directory(base_opts):
        log_error("Setup of plot direectory failed")
        return 1

    wl_profile_file_names = []
    for ff in processed_other_files:
        # Match whole names, as BaseNetwork.make_netcdf_network_files does:
        # a stray p<SSS><DDDD>.npro_ct.ncdf is a netcdf file, not a text profile.
        if ff.suffix == ".npro" or ff.name.endswith(".npro_ct.dat"):
            # While the glider can produce reduced profile up or down,
            # only plot the downcast.
            profile_file_names.append(ff)
        elif ff.name.endswith(".npro_wl.dat"):
            wl_profile_file_names.append(ff)
        elif ff.suffix == ".ncdf":
            ncdf_file_names.append(ff)

    for profile_file_name in profile_file_names:
        log_info(f"Processing {profile_file_name}")
        if not profile_file_name.is_file():
            log_warning(f"{profile_file_name} not found - skipping")
            continue
        try:
            dive_num = int(profile_file_name.name[4:8])
        except ValueError:
            continue
        try:
            plots = plot_ts_profile(profile_file_name, dive_num, base_opts)
            if processed_other_files is not None and plots is not None:
                for p in plots:
                    processed_other_files.append(p)

        except KeyboardInterrupt:
            log_error("Interupted by operator")
            break
        except Exception:
            log_error(
                "Error in plotting ts profile for %s - skipping"
                % profile_file_name,
                "exc",
            )

    for wl_profile_file_name in wl_profile_file_names:
        log_info(f"Processing {wl_profile_file_name}")
        if not wl_profile_file_name.is_file():
            log_warning(f"{wl_profile_file_name} not found - skipping")
            continue
        try:
            dive_num = int(wl_profile_file_name.name[4:8])
        except ValueError:
            continue
        try:
            plots = plot_wl_profile(wl_profile_file_name, dive_num, base_opts)
            if processed_other_files is not None:
                for p in plots:
                    processed_other_files.append(p)

        except KeyboardInterrupt:
            log_error("Interupted by operator")
            break
        except Exception:
            log_error(
                "Error in plotting wl profile for %s - skipping"
                % wl_profile_file_name,
                "exc",
            )

    for ncdf_file_name in ncdf_file_names:
        log_info(f"Processing {ncdf_file_name}")
        # dive_num = int(os.path.split(ncdf_file_name)[1][4:8])
        try:
            plots = plot_ncdf_profile(ncdf_file_name, base_opts)
            if processed_other_files is not None and plots is not None:
                for p in plots:
                    processed_other_files.append(p)

        except KeyboardInterrupt:
            log_error("Interupted by operator")
            break
        except Exception:
            log_error(
                "Error in plotting network profile for %s - skipping"
                % ncdf_file_name,
                "exc",
            )

    log_info(
        "Finished processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )
    return 0


if __name__ == "__main__":
    retval = 1

    # Force to be in UTC
    os.environ["TZ"] = "UTC"
    time.tzset()

    try:
        retval = main()
    except SystemExit:
        pass
    except Exception:
        if DEBUG_PDB:
            _, _, traceb = sys.exc_info()
            traceback.print_exc()
            pdb.post_mortem(traceb)

        log_critical("Unhandled exception in main -- exiting")

    sys.exit(retval)
