#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2024, 2026  University of Washington.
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

"""Plots volume estimates."""

import pathlib
import sqlite3
import typing

import pandas as pd
import plotly.graph_objects

# pylint: disable=wrong-import-position
if typing.TYPE_CHECKING:
    import sqlite3

    import BaseOpts

import PlotUtilsPlotly
import Utils
from BaseLog import log_error, log_info, log_warning
from Plotting import plotmissionsingle


# pylint: disable=unused-argument
@plotmissionsingle
def mission_volume(
    base_opts: BaseOpts.BaseOptions,
    mission_str: str,
    dive: int | None = None,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Plots various estimates for volmax.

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
        log_info("mission_volume db opened (ro)")
    else:
        conn = dbcon

    cur = conn.cursor()
    res = cur.execute("PRAGMA table_info(dives)")
    columns = [i[1] for i in res]

    fig = plotly.graph_objects.Figure()

    # From vert_vel plot
    volmax_df = None
    if "implied_volmax" in columns:
        try:
            volmax_df = pd.read_sql_query(
                "SELECT dive,implied_volmax from dives",
                conn,
            ).sort_values("dive")
        except (pd.errors.DatabaseError, sqlite3.OperationalError):
            log_warning("Could not load implied volmax", "exc")
        else:
            if volmax_df["implied_volmax"].isna().all():
                volmax_df = None

    # From vert_vel_new plot
    regressed_volmax_df = None
    if "vert_vel_regress_volmax" in columns:
        try:
            regressed_volmax_df = pd.read_sql_query(
                "SELECT dive,vert_vel_regress_volmax from dives",
                conn,
            ).sort_values("dive")
        except (pd.errors.DatabaseError, sqlite3.OperationalError):
            log_warning("Could not load implied volmax", "exc")
        else:
            if regressed_volmax_df["vert_vel_regress_volmax"].isna().all():
                regressed_volmax_df = None

    volmax_GSM_df = None
    if "implied_volmax_GSM" in columns:
        try:
            volmax_GSM_df = pd.read_sql_query(
                "SELECT dive,implied_volmax_GSM from dives",
                conn,
            ).sort_values("dive")
        except (pd.errors.DatabaseError, sqlite3.OperationalError):
            log_warning("Could not load implied volmax GSM", "exc")
        else:
            if volmax_GSM_df["implied_volmax_GSM"].isna().all():
                volmax_GSM_df = None

    glider_df = None
    if "implied_volmax_glider" in columns:
        try:
            glider_df = pd.read_sql_query(
                "SELECT dive,implied_volmax_glider from dives",
                conn,
            ).sort_values("dive")
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            log_warning("Could not load implied volmax from the glider estimate", "exc")
        else:
            if glider_df["implied_volmax_glider"].isna().all():
                glider_df = None

    flight_df = None
    if "implied_volmax_fm" in columns:
        try:
            flight_df = pd.read_sql_query(
                "SELECT dive,implied_volmax_fm from dives",
                conn,
            ).sort_values("dive")
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            log_warning(
                "Could not load implied volmax from the flight model estimate", "exc"
            )
        else:
            if flight_df["implied_volmax_fm"].isna().all():
                flight_df = None

    if dbcon is None:
        conn.close()
        log_info("mission_volume db closed")

    if volmax_df is not None:
        fig.add_trace(
            {
                "name": "Basestation Volmax",
                "x": volmax_df["dive"],
                "y": volmax_df["implied_volmax"],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "DarkCyan",
                    "width": 1,
                },
                "hovertemplate": "Basestation Volmax estimate<br>Dive %{x:.0f}<br>volmax %{y:.0f} cc<extra></extra>",
            }
        )
    if regressed_volmax_df is not None:
        fig.add_trace(
            {
                "name": "Basestation Regressed Volmax",
                "x": regressed_volmax_df["dive"],
                "y": regressed_volmax_df["vert_vel_regress_volmax"],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "DarkMagenta",
                    "width": 1,
                },
                "hovertemplate": "Basestation Regressed Volmax estimate<br>Dive %{x:.0f}<br>volmax %{y:.0f} cc<extra></extra>",
            }
        )
    if volmax_GSM_df is not None:
        fig.add_trace(
            {
                "name": "GSM Volmax",
                "x": volmax_GSM_df["dive"],
                "y": volmax_GSM_df["implied_volmax_GSM"],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "darkgoldenrod",
                    "width": 1,
                },
                "hovertemplate": "GSM Volmax estimate<br>Dive %{x:.0f}<br>volmax %{y:.0f} cc<extra></extra>",
            }
        )
    if glider_df is not None:
        fig.add_trace(
            {
                "name": "Glider On Board Volmax",
                "x": glider_df["dive"],
                "y": glider_df["implied_volmax_glider"],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "DarkBlue",
                    "width": 1,
                },
                "hovertemplate": "Glider Volmax estimate<br>Dive %{x:.0f}<br>volmax %{y:.0f} cc<extra></extra>",
            }
        )

    if flight_df is not None:
        fig.add_trace(
            {
                "name": "Flight Model Volmax",
                "x": flight_df["dive"],
                "y": flight_df["implied_volmax_fm"],
                "yaxis": "y1",
                "mode": "lines",
                "line": {
                    "dash": "solid",
                    "color": "Dark Green",
                    "width": 1,
                },
                "hovertemplate": "FM Volmax estimate<br>Dive %{x:.0f}<br>volmax %{y:.0f} cc<extra></extra>",
            }
        )

    title_text = f"{mission_str}<br>Volmax Estimates"

    fig.update_layout(
        {
            "xaxis": {
                "title": "Dive",
                "showgrid": True,
            },
            "yaxis": {
                "title": "Volmax (cc)",
                "showgrid": True,
                "tickformat": "d",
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
    fig.add_annotation(PlotUtilsPlotly.add_help_link("eng_volume"))

    return (
        [fig],
        PlotUtilsPlotly.write_output_files(
            base_opts,
            "eng_mission_volmax",
            fig,
        ),
    )
