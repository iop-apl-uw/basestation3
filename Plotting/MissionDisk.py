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

"""Plots disk stats."""

import time
import typing
import warnings

import pandas as pd
import plotly.graph_objects

# pylint: disable=wrong-import-position
if typing.TYPE_CHECKING:
    import pathlib
    import sqlite3

    import BaseOpts


import numpy as np
import numpy.typing as npt

import PlotUtilsPlotly
import Utils
from BaseLog import log_error, log_info
from Plotting import plotmissionsingle


def est_remaining(df: pd.DataFrame, y_val: npt.NDArray, tag_val: str) -> str:
    """Estimates when a decreasing quantity (e.g. free space) runs out, from the last 20 dives.

    Args:
        df: The mission's per-dive data (dive, total_flight_time_s, log_gps_time).
        y_val: The quantity, per dive.
        tag_val: What the quantity is, for the text.

    Returns:
        A line of text for the plot (dives, days and end date), or "" if the
        quantity isn't decreasing.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=np.exceptions.RankWarning)
        if df["dive"].to_numpy().size > 20:
            dives_back = -20
        else:
            dives_back = 0

        if not np.all(np.diff(y_val[dives_back:]) <= 0):
            # y_val is not monotonically decreasing - remaining esitmate non-sensical
            return ""

        m, b = np.polyfit(
            df["dive"].to_numpy()[dives_back:],
            y_val[dives_back:],
            1,
        )
    if df["total_flight_time_s"][dives_back:].isna().all():
        return ""
    dives_left = -b / m
    secs_remaining = np.nanmean(df["total_flight_time_s"][dives_back:]) * dives_left

    end_date = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ",
        time.gmtime(df["log_gps_time"].to_numpy()[-1] + secs_remaining),
    )
    days_remaining = secs_remaining / (24.0 * 3600.0)
    log_info(f"{tag_val} days_remaining:{days_remaining:.2f} end_date:{end_date}")
    free_est = f"<br>Based on {tag_val}, {dives_left:.0f} dives until full, {days_remaining:.0f} days remaining, {end_date} end date"
    if dives_back:
        free_est += f" (Based on last {np.abs(dives_back):d} dives)"

    return free_est


@plotmissionsingle
def mission_disk(
    base_opts: BaseOpts.BaseOptions,
    mission_str: str,
    dive: int | None = None,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Plots disk stats.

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

    if dbcon is None:
        conn = Utils.open_mission_database(base_opts, ro=True)
        if not conn:
            log_error("Could not open mission database")
            return ([], [])
        log_info("mission_disk db opened (ro)")
    else:
        conn = dbcon

    res = conn.cursor().execute("PRAGMA table_info(dives)")
    columns = [i[1] for i in res]

    qcols = list(
        filter(
            lambda x: (
                x.startswith("SD_") or x.endswith("_FREEKB") or x.endswith("_FREE")
            ),
            columns,
        )
    )

    if len(qcols) == 0:
        return ([], [])

    qcols.extend(["total_flight_time_s", "log_gps_time"])

    qstr = ",".join(qcols)

    fig = plotly.graph_objects.Figure()
    df = None
    try:
        df = pd.read_sql_query(
            f"SELECT dive,{qstr} from dives",
            conn,
        ).sort_values("dive")
    except Exception:
        log_error("Could not fetch needed columns", "exc")
        if dbcon is None:
            conn.close()
            log_info("mission_disk db closed")
        return ([], [])

    if dbcon is None:
        conn.close()
        log_info("mission_disk db closed")

    free_est = ""

    if "SD_free" in df.columns:
        fig.add_trace(
            {
                "name": "SD free kB",
                "x": df["dive"],
                "y": df["SD_free"],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "red",
                    "width": 1,
                },
                "hovertemplate": "Dive %{x}<br>SD free space %{y:,} kb<extra></extra>",
            }
        )

        free_est += est_remaining(df, df["SD_free"].to_numpy(), "SD free space")

    if "SD_files" in df.columns:
        fig.add_trace(
            {
                "name": "SD file count",
                "x": df["dive"],
                "y": df["SD_files"],
                "yaxis": "y2",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "blue",
                    "width": 1,
                },
                "hovertemplate": "Dive %{x}<br>SD file count %{y}<extra></extra>",
            }
        )

    if "SD_dirs" in df.columns:
        fig.add_trace(
            {
                "name": "SD dir count",
                "x": df["dive"],
                "y": df["SD_dirs"],
                "yaxis": "y2",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "cyan",
                    "width": 1,
                },
                "hovertemplate": "Dive %{x}<br>SD dir count %{y}<extra></extra>",
            }
        )

    for v in list(df.columns.values):
        if not v.endswith("FREEKB"):
            continue

        nm = v.replace("log_", "")
        sensor_tag = nm
        try:
            if "_" in nm:
                sensor_tag = nm.split("_")[0]
        except Exception:
            pass
        fig.add_trace(
            {
                "name": nm,
                "x": df["dive"],
                "y": df[v],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "width": 1,
                },
                "hovertemplate": f"Dive %{{x}}<br>{sensor_tag} free space %{{y:,}} kb<extra></extra>",
            }
        )

        free_est += est_remaining(df, df[v].to_numpy(), v.removeprefix("log_"))

    fig.update_layout(
        {
            "xaxis": {
                # "title": "Dive Number",
                "title": f"Dive Number{free_est}",
                "showgrid": True,
                "domain": [0, 0.95],
            },
            "yaxis": {
                "title": "free space (kB)",
                "showgrid": True,
                "tickformat": ",.0f",
            },
            "yaxis2": {
                "title": "count",
                "overlaying": "y1",
                "side": "right",
                "showgrid": False,
                "tickformat": ".0f",
            },
            "title": {
                "text": f"{mission_str}<br>Disk usage",
                "xanchor": "center",
                "yanchor": "top",
                "x": 0.5,
                "y": 0.95,
            },
            "legend": {
                "x": 1.05,
                "y": 1,
            },
            "margin": {
                "b": 120,
            },
        },
    )
    fig.add_annotation(PlotUtilsPlotly.add_help_link("eng_disk"))

    return (
        [fig],
        PlotUtilsPlotly.write_output_files(
            base_opts,
            "eng_mission_disk",
            fig,
        ),
    )


pmar_free_color_map = (
    "red",
    "orange",
    "darkgoldenrod",
    "green",
    "blue",
    "indigo",
    "violet",
    # "black",
)


@plotmissionsingle
def mission_pmar_disk(
    base_opts: BaseOpts.BaseOptions,
    mission_str: str,
    dive: int | None = None,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Plots disk stats.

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

    if dbcon is None:
        conn = Utils.open_mission_database(base_opts, ro=True)
        if not conn:
            log_error("Could not open mission database")
            return ([], [])
        log_info("mission_disk db opened (ro)")
    else:
        conn = dbcon

    res = conn.cursor().execute("PRAGMA table_info(dives)")
    columns = [i[1] for i in res]

    qcols = list(filter(lambda x: x.startswith("log_PM_FREEKB"), columns))

    if len(qcols) == 0:
        return ([], [])

    qcols.extend(["total_flight_time_s", "log_gps_time"])

    qstr = ",".join(qcols)

    df = None
    try:
        df = pd.read_sql_query(
            f"SELECT dive,{qstr} from dives",
            conn,
        ).sort_values("dive")
    except Exception:
        log_error("Could not fetch needed columns", "exc")
        if dbcon is None:
            conn.close()
            log_info("mission_disk db closed")
        return ([], [])

    if dbcon is None:
        conn.close()
        log_info("mission_disk db closed")

    fig = plotly.graph_objects.Figure()
    fields = [i for i in df if i.startswith("log_PM")]
    for field in fields:
        drive_id = int(field.split("_")[-1])
        fig.add_trace(
            {
                "name": f"PM {drive_id:02d} free kB",
                "x": df["dive"],
                "y": df[field],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": pmar_free_color_map[drive_id],
                    "width": 1,
                },
                "hovertemplate": "Dive %{x}<br>PM "
                + f"{drive_id:02d}"
                + " free space %{y:,} kb<extra></extra>",
            }
        )
    pm_free_est = ""
    if len(fields) > 1:
        pm_tot = df[fields].sum(axis=1)
        fig.add_trace(
            {
                "name": "PM Total free kB",
                "x": df["dive"],
                "y": pm_tot,
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "black",
                    "width": 1,
                },
                "hovertemplate": "Dive %{x}<br>PM Total free space %{y:,} kb<extra></extra>",
            }
        )

        y_val = pm_tot.to_numpy()
        tag_val = "Total "
    else:
        y_val = df[fields[0]].to_numpy()
        tag_val = ""

    # with warnings.catch_warnings():
    #     warnings.simplefilter("ignore", category=np.RankWarning)
    #     if df["dive"].to_numpy().size > 20:
    #         dives_back = -20
    #     else:
    #         dives_back = 0
    #     m, b = np.polyfit(
    #         df["dive"].to_numpy()[dives_back:],
    #         y_val[dives_back:],
    #         1,
    #     )

    # dives_left = -b / m
    # secs_remaining = np.nanmean(df["total_flight_time_s"][dives_back:]) * dives_left

    # end_date = time.strftime(
    #     "%Y-%m-%dT%H:%M:%SZ",
    #     time.gmtime(df["log_gps_time"].to_numpy()[-1] + secs_remaining),
    # )
    # days_remaining = secs_remaining / (24.0 * 3600.0)
    # log_info(
    #     f"pmar_disk_estimate days_remaining:{days_remaining:.2f} end_date:{end_date}"
    # )

    # pm_free_est = f"<br>Based on PM {tag_val}free, {dives_left:.0f} dives until full, {days_remaining:.0f} days remaining, {end_date} end date"
    # if dives_back:
    #     pm_free_est += f" (Based on last {np.abs(dives_back):d} dives)"

    pm_free_est = est_remaining(df, y_val, f"PM {tag_val}free")

    fig.update_layout(
        {
            "xaxis": {
                # "title": "Dive Number",
                "title": f"Dive Number{pm_free_est}",
                "showgrid": True,
                "domain": [0, 0.95],
            },
            "yaxis": {
                "title": "free space (kB)",
                "showgrid": True,
                "tickformat": ",.0f",
            },
            "yaxis2": {
                "title": "count",
                "overlaying": "y1",
                "side": "right",
                "showgrid": False,
                "tickformat": ".0f",
            },
            "title": {
                "text": f"{mission_str}<br>Disk usage",
                "xanchor": "center",
                "yanchor": "top",
                "x": 0.5,
                "y": 0.95,
            },
            "legend": {
                "x": 1.05,
                "y": 1,
            },
            "margin": {
                "b": 120,
            },
            # "annotations": tuple(l_annotations),
        },
    )

    fig.add_annotation(PlotUtilsPlotly.add_help_link("eng_pmar_disk"))

    return (
        [fig],
        PlotUtilsPlotly.write_output_files(
            base_opts,
            "eng_mission_pmar_disk",
            fig,
        ),
    )
