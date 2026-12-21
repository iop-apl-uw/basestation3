#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2024, 2025, 2026  University of Washington.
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

# fmt: off

"""Plots sections of sensor data."""

import pathlib
import time
import typing

import cmocean
import numpy
import plotly.graph_objects

import ExtractTimeseries

# pylint: disable=wrong-import-position
if typing.TYPE_CHECKING:
    import sqlite3

    import BaseOpts
    import YamlValidation

import PlotUtilsPlotly
import SectionsModel
import Utils
import Utils2
from BaseLog import log_error, log_info, log_warning
from Plotting import plotmissionsingle


def getValue(
    x: dict,
    v: str,
    sk: YamlValidation.YamlValue,
    vk: YamlValidation.YamlValue,
    fallback: YamlValidation.YamlValue,
) -> YamlValidation.YamlValue:
    """The value of key v for variable vk and section sk (see SectionsModel.get_value).

    Args:
        x: The checked sections file.
        v: The key, e.g. "colormap".
        sk: The section name.
        vk: The variable name.
        fallback: The value when no level sets the key.

    Returns:
        The value.
    """
    return SectionsModel.get_value(x, v, sk, vk, fallback)


def log_color_scale(
    values: numpy.ndarray, zmin: float | None, zmax: float | None
) -> tuple[numpy.ndarray, float | None, float | None, dict]:
    """Puts a section's values on a log10 color scale, with the color bar labeled in the values' own units.

    Args:
        values: The section's values.
        zmin: The color bar minimum, in the values' units, or None.
        zmax: The color bar maximum, in the values' units, or None.

    Returns:
        The log10 of the values (NaN where a value is <= 0), the limits as log10 (None where unset or <= 0), and
        the color bar's tick settings: a tick at each decade.
    """
    values = numpy.asarray(values, dtype=numpy.float64)
    with numpy.errstate(invalid="ignore", divide="ignore"):
        logs = numpy.where(values > 0, numpy.log10(values), numpy.nan)
    log_min, log_max = (
        numpy.log10(z) if z is not None and z > 0 else None for z in (zmin, zmax)
    )
    finite = logs[numpy.isfinite(logs)]
    low = log_min if log_min is not None else (finite.min() if finite.size else 0.0)
    high = log_max if log_max is not None else (finite.max() if finite.size else 0.0)
    decades = numpy.arange(numpy.floor(low), numpy.ceil(high) + 1)
    ticks = {
        "tickmode": "array",
        "tickvals": decades.tolist(),
        "ticktext": [f"1e{d:.0f}" for d in decades],
    }
    return logs, log_min, log_max, ticks


def cmocean_to_plotly(cmapname: str, pl_entries: int) -> list[list]:
    """Converts a cmocean colormap to a plotly colorscale.

    Args:
        cmapname: The cmocean colormap name; thermal if it isn't one of SectionsModel.COLORMAPS.
        pl_entries: The number of colorscale entries.

    Returns:
        The colorscale: [fraction, "rgb(r, g, b)"] entries.
    """
    maps = {name: getattr(cmocean.cm, name) for name in SectionsModel.COLORMAPS}

    if cmapname in maps:     # noqa: SIM401
        cmap = maps[cmapname]
    else:
        cmap = maps["thermal"]

    h = 1.0/(pl_entries-1)
    pl_colorscale = []

    for k in range(pl_entries):
        # Plain int, not numpy.uint8: NumPy 2.0's NEP 51 changed scalar repr
        # to include the type name (str(numpy.uint8(68)) -> "np.uint8(68)"),
        # which broke the "rgb"+str((...)) formatting below.
        C = list(map(int, numpy.array(cmap(k*h)[:3])*255))
        pl_colorscale.append([k*h, 'rgb'+str((C[0], C[1], C[2]))])

    return pl_colorscale

@plotmissionsingle
def mission_profiles(
    base_opts: BaseOpts.BaseOptions,
    mission_str: str,
    dive: int | None = None,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Plots the sections in the mission's sections.yml.

    Args:
        base_opts: Options object.
        mission_str: The mission title, for the plot titles.
        dive: The dive to plot up to; None for all of them.
        generate_plots: Make the figures (else just any side outputs).
        dbcon: The mission database, if open.

    Returns:
        (figures, output files written).
    """
    if not generate_plots:
        return ([], [])

    section_file_name = base_opts.mission_dir / "sections.yml"
    if not section_file_name.exists():
        return ([], [])

    t0 = time.time()
    log_info("Starting mission_profiles")
    
    # Checked (SectionsModel): a bad key or value is reported and left out, so the next
    # level or the fallback applies; only a file that can't be used stops the plots
    x, warnings, problems = SectionsModel.check_file(section_file_name)
    for warning in warnings:
        log_warning(warning, alert="SECTIONS_CONFIG")
    for problem in problems:
        log_error(f"{problem} - not plotting", alert="SECTIONS_CONFIG")
    if x is None:
        return ([], [])

    if dbcon is None:
        conn = Utils.open_mission_database(base_opts, ro=True)
        if not conn:
            log_error("Could not open mission database")
            return ([], [])

        log_info("mission_profiles db opened (ro)")
    else:
        conn = dbcon

    try:
        cur = conn.cursor() 
        cur.execute("SELECT dive FROM dives ORDER BY dive DESC LIMIT 1;")
        res = cur.fetchone()
        cur.close()
        if res:
            latest = res[0]
        else:
            log_warning("No dives found")
            if dbcon is None:
                conn.close()
                log_info("mission_profiles db closed")
            return([], [])
    except Exception:
        log_error("Could not fetch data", "exc")
        if dbcon is None:
            conn.close()
            log_info("mission_profiles db closed")
        return ([], [])

    if dbcon is None:
        conn.close()
        log_info("mission_profiles db closed")

    #print(latest)
 
    figs = []
    outs = []
    
    pd_df_c = None
    if base_opts.plotting_use_parquet:
        pd_df_c = Utils.read_parquet_pd(
            base_opts.parquet_directory
        )
        if pd_df_c is None:
            log_error(
                "Requested parquet files, but unable to generate data frame - mission profiles"
            )
            return ([], [])
        elif not pd_df_c:
            return ([], [])

        nci=None
    else:
        ncname = Utils2.get_mission_timeseries_name(base_opts)
        if not pathlib.Path(ncname).exists():
            # Since 68f7eba (2025-12) the whole-mission timeseries file isn't made by default
            log_error(
                f"{ncname} doesn't exist - mission_profiles reads it when plotting_use_parquet is off; "
                "turn on --make_mission_timeseries or --plotting_use_parquet - skipping mission_profiles"
            )
            return ([], [])

        try:
            nci = Utils.open_netcdf_file(ncname, "r")
        except Exception:
            log_error(f"Unable to open {ncname}", "exc")
            return ([], [])

    # Simple hack for case where the most recent dives aren't in the timeseries file
    # (due to processing errors typically)
    if pd_df_c is not None:
        # Every dive has GPS times - an instrument's dimension can lack the last dives
        pq_df = pd_df_c.find_first_col("log_gps_time")
        if pq_df is None:
            log_error("No log_gps_time in the parquet files - skipping mission_profiles")
            return ([], [])
        latest = min(numpy.sort(pq_df["trajectory"].unique())[-1], latest)
    elif nci is not None:  # one or the other is open
        latest = min(nci.variables["dive_number"][-1], latest)

    for vk in list(x['variables'].keys()):
        prev_x = None
        for sk in list(x['sections'].keys()):

            # SectionsModel checked each key's type when the file was read
            start = typing.cast(int, getValue(x, 'start', sk, vk, 1))
            step = typing.cast(int, getValue(x, 'step',   sk, vk, 1))
            stop = typing.cast(int, getValue(x, 'stop',   sk, vk, -1))
            top  = typing.cast(float, getValue(x, 'top',    sk, vk, 0))
            bott = typing.cast(float, getValue(x, 'bottom', sk, vk, 990))
            binZ = typing.cast(float, getValue(x, 'bin',    sk, vk, 5))
            flip = getValue(x, 'flip',   sk, vk, False)
            whch = typing.cast(int, getValue(x, 'which',  sk, vk, 4))
            cmap = typing.cast(str, getValue(x, 'colormap', sk, vk, 'thermal'))
            zmin = getValue(x, 'min', sk, vk, None)
            zmax = getValue(x, 'max', sk, vk, None)
            units = getValue(x, 'units', sk, vk, None)
            fill  = getValue(x, 'fill', sk, vk, False)
            decimals = getValue(x, 'decimals', sk, vk, None)
            title = getValue(x, 'title', sk, vk, vk)
            log = getValue(x, 'log', sk, vk, False)

            if stop == -1 or stop >= latest:
                stop = latest
                force = True
            else:
                force = False

            fname = f"sg_{vk}_section_{sk}"
            fullname = base_opts.mission_dir / "plots" / f"{fname}.webp"
            if fullname.exists() and section_file_name.stat().st_mtime < fullname.stat().st_mtime and not force:
                continue

            fig = plotly.graph_objects.Figure()

            (d, prev_x) = ExtractTimeseries.timeSeriesToProfile(vk, whch,
                                                                start, stop, step,
                                                                top, bott, binZ, None, extnci=nci, x=prev_x, pd_df_c=pd_df_c)
            if not d:
                log_warning(f"Could not extract timeseries for {vk} - skipping", max_count=1)
                continue

            # GBS 2025/06/13 The plotly engine has problems with single dive section plots, often, but not always
            # throwing the following exception:
            # ValueError: Transform failed with error code 525: Invalid array length
            # For now, filter these section plots out.
            if len(d['dive']) <= 1:
                log_info(f"At least two dives needed for a section plot {vk} - skipping", max_count=1)
                continue

            contours={
                        "coloring": "heatmap",
                        # Contour labels would be log10 values
                        "showlabels": not log,
                        "labelfont": 
                        {
                            "family": "Raleway",
                            "size": 12,
                            "color": "white"
                        },
                     }

            # profile_times = []
            # for tt in d['avg_time']:
            #     profile_times.append(time.strftime("%Y-%m-%dT%H:%M", time.gmtime(tt)))

            # Time axis
            timevals = []
            timetext = []

            if (max(d['avg_time']) - min(d['avg_time'])) / 86400 > 7:
                divisor = 10
                fmt = "%Y-%m-%d"
            else:
                divisor = 7
                fmt = "%Y-%m-%dT%H:%M"
            incr = len(d['avg_time']) // divisor
            if incr == 0:
                incr = 1

            for tt in d['avg_time'][::incr]:
                if numpy.isnan(tt):
                    timetext.append("NaN")
                else:
                    timetext.append(time.strftime(fmt, time.gmtime(tt)))
            for dd in d['dive'][::incr]:                    
                timevals.append(dd - 0.5)

            # Trim off the ends of the range so they don't interfere with the colorbar
            for ii in range(len(timevals)):
                if timevals[ii] <= ((max(d['dive']) - min(d['dive'])) * 0.1) + min(d['dive']) - 0.5 or timevals[ii] == min(d['dive']) - 0.5:
                    timetext[ii] = " "
                if timevals[ii] >= ((max(d['dive']) - min(d['dive'])) * 0.9) + min(d['dive']) - 0.5 or timevals[ii] == max(d['dive']) - 0.5:
                    timetext[ii] = " "

            unit_tag = f" {units}" if units else ""

            if decimals is not None:
                z = d[vk].round(decimals=decimals)
                format_spec = f":.{decimals}f"
            else:
                z = d[vk]
                format_spec = ""
            colorbar_ticks = {}
            customdata = None
            if log:
                # The colors are log10 of the values; the hover text shows the values themselves
                customdata = numpy.asarray(d[vk], dtype=numpy.float64)
                z, zmin, zmax, colorbar_ticks = log_color_scale(
                    customdata,
                    typing.cast(float | None, zmin),
                    typing.cast(float | None, zmax),
                )
                format_spec = f":.{decimals}e" if decimals is not None else ":.3g"
            props = {
                        'x': numpy.array(d['dive']) - 0.5,
                        'y': d['depth'],
                        'z': z,
                         'contours_coloring': 'heatmap',
                        'colorscale':        cmocean_to_plotly(cmap, 100),
                        'connectgaps':       fill,
                        'contours':          contours,
                        "colorbar": {
                            "title": {
                                "text": units,
                                "side": "top",
                            },
                            **colorbar_ticks,
                            # "thickness": 0.02,
                            # "thicknessmode": "fraction",
                        },
                        "hovertemplate" : f"Dive %{{x:.0f}}<br>Depth %{{y}} meters<br>%{{{'customdata' if log else 'z'}{format_spec}}}{unit_tag}<extra></extra>",
                    }
            if customdata is not None:
                props['customdata'] = customdata

            if zmin is not None:
                props['zmin'] = zmin
            if zmax is not None:
                props['zmax'] = zmax

            fig.add_trace(plotly.graph_objects.Contour( **props ) )

            fig.add_trace(
                {
                    "name": "Hidden Trace for Profile Time",
                    "x": timevals,
                    "y": numpy.zeros(len(timevals)) * numpy.nan,
                    "xaxis": "x2",
                    "yaxis": "y1",
                    "mode": "markers",
                    "showlegend": False,
                }
            )

            title_text = f"{mission_str}<br>{title}<br>section {sk}: {start}-{stop}"

            if flip:
                timevals.reverse()
                timetext.reverse()

            #print(timevals, timetext)
 
            fig.update_layout(
                {
                    "xaxis": {
                        "title": "dive",
                        "showgrid": False,
                        "autorange": "reversed" if flip else True,
                    },
                    "xaxis2": {
                        # The title takes up too much room
                        #"title": "Profile Time",
                        "title": "",
                        "showgrid": False,
                        "overlaying": "x1",
                        "side": "top",
                        "range": [max(timevals), min(timevals)] if flip else [min(timevals), max(timevals)],
                        "tickmode": "array",
                        "tickvals": timevals,
                        "ticktext": timetext,
                    },
                    "yaxis": {
                        "title": "depth",
                        "showgrid": False,
                        "tickformat": "d",
                        "autorange": "reversed",
                        "domain": [0, 0.95],
                    },
                    "title": {
                        "text": title_text,
                        "xanchor": "center",
                        "yanchor": "top",
                        "x": 0.5,
                        "y": 0.95,
                    },
                    "margin": {
                        "b": 120,
                    },
                },
            )

            figs.append(fig)
            outs.extend(
                PlotUtilsPlotly.write_output_files(
                    base_opts,
                    fname,
                    fig,
                )
            )

    log_info(f"Ending mission_profiles run_time:{time.time() - t0:.2f}sec")

    return (
        figs,
        outs,
    )
