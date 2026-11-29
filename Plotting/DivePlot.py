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

"""Main plot for glider engineering data."""

import contextlib
import pathlib
import typing
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt
import plotly.graph_objects
import scipy.interpolate

if typing.TYPE_CHECKING:
    import sqlite3

    import scipy

    import BaseOpts

import PlotUtils
import PlotUtilsPlotly
import Utils
from BaseLog import log_error, log_warning
from Plotting import plotdivesingle


def clock_compass(heading: npt.NDArray) -> npt.NDArray:
    """Do the clock arithmatic for the compass headings to ensure it is in the 0-360 degree range.

    Args:
        heading: Headings in degrees (updated in place).

    Returns:
        The headings, in the 0 - 360 range.
    """
    over_i_v = [i for i in range(len(heading)) if heading[i] >= 360.0]
    heading[over_i_v] -= 360.0
    under_i_v = [i for i in range(len(heading)) if heading[i] < 0]
    heading[under_i_v] += 360.0
    return heading


def on_time_base(
    name: str, values: np.ndarray | None, time_base: np.ndarray | None, dive_number: int
) -> np.ndarray | None:
    """Returns values if they can be plotted against time_base, otherwise None.

    A dive file can carry results on the CTD dimension without a ctd_time
    (sg250 p2500938.nc: GSM speeds on ctd_data_point, no ctd_time). The plot
    then falls back to the truck time, and indexing it with a mask built from
    the CTD-length values raised IndexError.

    Args:
        name: Variable name, for the warning.
        values: The values to plot, or None if the variable isn't present.
        time_base: The time axis they would be plotted against, or None.
        dive_number: Dive number, for the warning.

    Returns:
        values, or None if there's no time base or the lengths differ.
    """
    if values is None:
        return None
    if time_base is None or len(values) != len(time_base):
        log_warning(
            f"Dive {dive_number}: {name} has {len(values)} points but the time base has "
            f"{'none' if time_base is None else len(time_base)} - not plotted"
        )
        return None
    return values


@plotdivesingle
def plot_diveplot(
    base_opts: BaseOpts.BaseOptions,
    dive_nc_file: scipy.io._netcdf.netcdf_file,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Plots most of the glider engineering data.

    Args:
        base_opts: Options object.
        dive_nc_file: The dive's netCDF file, open.
        generate_plots: Make the figures (else just any side outputs).
        dbcon: The mission database, if open.

    Returns:
        (figures, output files written).
    """
    # pylint: disable=unused-argument

    # TODO: Make Hovertips show AD counts as well as eng units

    # Preliminaries
    if "gc_st_secs" not in dive_nc_file.variables or not generate_plots:
        return ([], [])

    try:
        start_time = dive_nc_file.start_time
        eng_time = (dive_nc_file.variables["time"][:] - start_time) / 60.0

        (
            gc_moves,
            gc_roll_time,
            gc_roll_pos,
            gc_pitch_time,
            gc_pitch_pos,
            gc_vbd_time,
            gc_vbd_pos,
            gc_roll_pos_ad,
            gc_pitch_pos_ad,
            gc_vbd_pos_ad,
            gc_vbd_pot1_ad,
            gc_vbd_pot2_ad,
        ) = PlotUtils.extract_gc_moves(dive_nc_file)

        apogee_time = None
        if gc_pitch_pos is not None:
            eng_pitch_pos = gc_pitch_pos * 10.0
            eng_pitch_time = gc_pitch_time / 60.0
            with contextlib.suppress(ValueError):
                apogee_time = min(eng_pitch_time[eng_pitch_pos > 0])
        elif "eng_pitchCtl" in dive_nc_file.variables:
            eng_pitch_pos = dive_nc_file.variables["eng_pitchCtl"][:] * 10.0
            eng_pitch_time = eng_time
            with contextlib.suppress(ValueError):
                apogee_time = min(eng_pitch_time[eng_pitch_pos > 0])
        else:
            # Plotted below on every path
            log_error("Pitch position not available - skipping dive plot")
            return ([], [])

        # TODO - Something is wrong here - either use eng_roll_pos or gc_roll_pos variable
        if gc_roll_pos is not None:
            # eng_roll_pos = gc_roll_pos
            eng_roll_time = gc_roll_time / 60.0
        elif "eng_rollCtl" in dive_nc_file.variables:
            # eng_roll_pos = dive_nc_file.variables["eng_rollCtl"][:]
            eng_roll_time = eng_time
        else:
            log_error("Roll position not available")
            # eng_roll_pos = eng_roll_time = None

        if gc_vbd_pos is not None:
            eng_vbd_pos = gc_vbd_pos / 10.0
            eng_vbd_time = gc_vbd_time / 60.0
        elif "eng_vbdCC" in dive_nc_file.variables:
            eng_vbd_pos = dive_nc_file.variables["eng_vbdCC"][:] / 10.0
            eng_vbd_time = eng_time
        else:
            # Plotted below on every path
            log_error("VBD position not available - skipping dive plot")
            return ([], [])

        # Internal sensors in GC line
        @dataclass
        class gc_int_sensor_t:
            """Class for returning CTD vars for plotting routines."""

            data: npt.NDArray[np.float64] = field(default_factory=lambda: np.empty([]))
            valid_i: npt.NDArray[np.bool_] = field(
                default_factory=lambda: np.empty([], dtype=bool)
            )
            data_scl: float = 1.0
            color: str = ""
            name: str = ""
            units: str = ""

        # Colors match MissionIntSensors
        gc_int_sensors = {
            "gc_humid": gc_int_sensor_t(
                color="DarkBlue", name="Internal Humidity", units="percent"
            ),
            "gc_intP": gc_int_sensor_t(
                color="DarkMagenta", name="Intnernal Pressure", units="psia"
            ),
            "gc_intT": gc_int_sensor_t(
                color="Red", name="Intnernal Temperature", units="C"
            ),
        }
        try:
            if any(
                tuple(
                    int_sensor in dive_nc_file.variables
                    for int_sensor in gc_int_sensors
                )
            ):
                gc_int_sensor_time = (
                    dive_nc_file.variables["gc_st_secs"][:] - start_time
                ) / 60.0
                for gc_int_sensor in gc_int_sensors:
                    if gc_int_sensor in dive_nc_file.variables:
                        gc_int_sensor_data = dive_nc_file.variables[gc_int_sensor][:]
                        valid_i = np.logical_not(np.isnan(gc_int_sensor_data))
                        if max(gc_int_sensor_data[valid_i]) > 40.0:
                            gc_int_sensors[gc_int_sensor].data_scl = 1.0
                        elif max(gc_int_sensor_data[valid_i]) > 30.0:
                            gc_int_sensors[gc_int_sensor].data_scl = 2.0
                        elif max(gc_int_sensor_data[valid_i]) > 20.0:
                            gc_int_sensors[gc_int_sensor].data_scl = 3.0
                        else:
                            gc_int_sensors[gc_int_sensor].data_scl = 4.0

                        gc_int_sensors[gc_int_sensor].data = gc_int_sensor_data
                        gc_int_sensors[gc_int_sensor].valid_i = valid_i
        except Exception as exception:
            log_warning(f"Failed to fetch gc internal sensors ({exception})")

        glider_id = dive_nc_file.glider
        mission_name = (
            dive_nc_file.variables["sg_cal_mission_title"][:].tobytes().decode("utf-8")
        )
        dive_number = dive_nc_file.dive_number
        start_time_string = dive_nc_file.time_coverage_start

        mag_var = dive_nc_file.variables["magnetic_variation"].getValue()
        heading = clock_compass(dive_nc_file.variables["eng_head"][:] + mag_var)

        errband = float(dive_nc_file.variables["log_HEAD_ERRBAND"].getValue())

        tmp = float(
            dive_nc_file.variables["log_MHEAD_RNG_PITCHd_Wd"][:]
            .tobytes()
            .decode("utf-8")
            .split(",")[0]
        )
        desired_heading = clock_compass(np.zeros(len(eng_time)) + tmp + mag_var)
        desired_heading_plus_errband = clock_compass(
            np.zeros(len(eng_time)) + tmp + errband + mag_var
        )
        desired_heading_minus_errband = clock_compass(
            np.zeros(len(eng_time)) + tmp - errband + mag_var
        )

        desired_pitch = float(
            dive_nc_file.variables["log_MHEAD_RNG_PITCHd_Wd"][:]
            .tobytes()
            .decode("utf-8")
            .split(",")[2]
        )

        desired_vert_vel = float(
            dive_nc_file.variables["log_MHEAD_RNG_PITCHd_Wd"][:]
            .tobytes()
            .decode("utf-8")
            .split(",")[3]
        )

        w_adj_dband = 0.0
        if "log_W_ADJ_DBAND" in dive_nc_file.variables:
            w_adj_dband = dive_nc_file.variables["log_W_ADJ_DBAND"].getValue()

        eng_pitch_ang = dive_nc_file.variables["eng_pitchAng"][:]
        eng_roll_ang = dive_nc_file.variables["eng_rollAng"][:]

        # CTD time base
        if "ctd_time" in dive_nc_file.variables:
            ctd_time = (dive_nc_file.variables["ctd_time"][:] - start_time) / 60.0
        else:
            # It is now possible that some of the GSM columns are calculated w/o the
            # CTD derived columns - if so, then the timebase is the truck
            ctd_time = eng_time

        vert_speed_gsm = horz_speed_gsm = glide_angle_gsm = None
        try:
            horz_speed_gsm = dive_nc_file.variables["horz_speed_gsm"][:]
            vert_speed_gsm = dive_nc_file.variables["vert_speed_gsm"][:]
            glide_angle_gsm = dive_nc_file.variables["glide_angle_gsm"][:]
        except KeyError:
            pass

        vert_speed_hdm = horz_speed_hdm = buoy = glide_angle = None
        try:
            vert_speed_hdm = dive_nc_file.variables["vert_speed"][:]
            horz_speed_hdm = dive_nc_file.variables["horz_speed"][:]
            buoy = dive_nc_file.variables["buoyancy"][:] / 10.0
            glide_angle = dive_nc_file.variables["glide_angle"][:]
        except KeyError:
            pass

        density = on_time_base(
            "density",
            dive_nc_file.variables["density"][:]
            if "density" in dive_nc_file.variables
            else None,
            ctd_time,
            dive_nc_file.dive_number,
        )
        if (
            density is not None
            and ctd_time is not None
            and "log_MASS" in dive_nc_file.variables
            and "log_RHO" in dive_nc_file.variables
        ):
            eng_density = np.interp(eng_vbd_time, ctd_time, density)

            mass = dive_nc_file.variables["log_MASS"].getValue()
            rho = dive_nc_file.variables["log_RHO"].getValue()
            vol = mass / rho + eng_vbd_pos * 10
            buoy_veh = (-mass + vol * eng_density / 1000) / 10
        else:
            buoy_veh = None

        if "sigma_t" in dive_nc_file.variables:
            sigma_t = dive_nc_file.variables["sigma_t"][:]
        else:
            sigma_t = None

        N2 = PlotUtils.Nsquared(dive_nc_file)
        buoy_f = None
        if N2 is not None:
            try:
                N2[N2 < 0.0] = np.nan

                buoy_f = np.sqrt(N2) * 1800 / np.pi
            except Exception:
                log_warning("Failed to convert buoy_freq", "exc")

        ctd_depth = None
        if "legato_pressure" in dive_nc_file.variables:
            # In this case, ctd_depth is derived from the legato, not the truck
            # so we show it as well
            with contextlib.suppress(KeyError):
                ctd_depth = dive_nc_file.variables["ctd_depth"][:]

        # Everything below is plotted against ctd_time
        vert_speed_gsm, horz_speed_gsm, glide_angle_gsm = (
            on_time_base(n, v, ctd_time, dive_nc_file.dive_number)
            for n, v in (
                ("vert_speed_gsm", vert_speed_gsm),
                ("horz_speed_gsm", horz_speed_gsm),
                ("glide_angle_gsm", glide_angle_gsm),
            )
        )
        vert_speed_hdm, horz_speed_hdm, glide_angle, buoy, sigma_t, buoy_f, ctd_depth = (
            on_time_base(n, v, ctd_time, dive_nc_file.dive_number)
            for n, v in (
                ("vert_speed", vert_speed_hdm),
                ("horz_speed", horz_speed_hdm),
                ("glide_angle", glide_angle),
                ("buoyancy", buoy),
                ("sigma_t", sigma_t),
                ("buoyancy frequency", buoy_f),
                ("ctd_depth", ctd_depth),
            )
        )

        aux_depth_name = None
        if "auxB_press" in dive_nc_file.variables:
            aux_depth_name = "auxB"
        if "auxCompass_press" in dive_nc_file.variables:
            aux_depth_name = "auxCompass"

        if aux_depth_name:
            aux_depth = dive_nc_file.variables[f"{aux_depth_name}_depth"][:]
            aux_time = dive_nc_file.variables[f"{aux_depth_name}_time"][:]

        # Depth time base
        try:
            depth = dive_nc_file.variables["depth"][:]
        except KeyError:
            try:
                depth = dive_nc_file.variables["eng_depth"][:] / 100.0
            except KeyError:
                log_warning("No depth variable found")
                return ([], [])
        # Note - no interpolation for missing values done here to keep the
        # dive trace as accurate as possible

        depth_time = dive_nc_file.variables["time"][:]

        # Raw (pre-smoothing/slope-correction) pressure, treated as an approximate depth
        # (dbar ~= m) for comparison purposes only - see smooth_truck_pressure/
        # depth_slope_correction_gold_standard in sg_calib_constants.m
        depth_raw = None
        if "pressure_raw" in dive_nc_file.variables:
            depth_raw = dive_nc_file.variables["pressure_raw"][:]
    except Exception:
        log_error("Could not process diveplot", "exc")
        return ([], [])

    if not apogee_time:
        apogee_time = depth_time[np.argmax(depth)]

    # Data conversions
    dz_dt = Utils.ctr_1st_diff(-depth * 100, depth_time - start_time)
    dz_dt_raw = None
    if depth_raw is not None:
        dz_dt_raw = Utils.ctr_1st_diff(-depth_raw * 100, depth_time - start_time)
    if max(depth) > 5000:
        zscl = 100
    elif max(depth) > 2000:
        zscl = 50
    elif max(depth) > 1000:
        zscl = 20
    elif max(depth) > 500:
        zscl = 10
    elif max(depth) > 300:
        zscl = 5
    elif max(depth) > 200:
        zscl = 3
    elif max(depth) > 100:
        zscl = 2
    else:
        zscl = 1

    depth = (depth * -1.0) / zscl
    if ctd_depth is not None:
        ctd_depth = (ctd_depth * -1.0) / zscl
    if depth_raw is not None:
        depth_raw = (depth_raw * -1.0) / zscl
    depth_time = (depth_time - start_time) / 60.0

    if aux_depth_name:
        aux_depth = (aux_depth * -1.0) / zscl
        aux_time = (aux_time - start_time) / 60.0

    fig = plotly.graph_objects.Figure()

    # Start depth/ctrl axis
    PlotUtils.add_gc_moves(fig, gc_moves, (-100.0, 80.0), convert_to_mins=True)

    # Depth traces
    valid_i = np.logical_not(np.isnan(depth))
    fig.add_trace(
        {
            "y": depth[valid_i],
            "x": depth_time[valid_i],
            "meta": (depth * zscl)[valid_i],
            "name": f"Depth ({zscl:.0f}m)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            # "mode": "lines",
            "mode": "lines+markers",
            "marker": {"symbol": "cross", "size": 3},
            "line": {"dash": "solid", "color": "DarkRed"},
            "hovertemplate": "Depth<br>%{meta:.1f} meters<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    if aux_depth_name:
        valid_i = np.logical_not(np.isnan(aux_depth))
        fig.add_trace(
            {
                "y": aux_depth[valid_i],
                "x": aux_time[valid_i],
                "meta": (aux_depth * zscl)[valid_i],
                "name": f"{aux_depth_name} Depth ({zscl:.0f}m)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                # "mode": "lines",
                "visible": "legendonly",
                "mode": "lines+markers",
                "marker": {"symbol": "cross", "size": 3},
                "line": {"dash": "solid", "color": "darkviolet"},
                "hovertemplate": f"{aux_depth_name} Depth"
                + "<br>%{meta:.1f} meters<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if ctd_depth is not None:
        valid_i = np.logical_not(np.isnan(ctd_depth))
        fig.add_trace(
            {
                "y": ctd_depth[valid_i],
                "x": ctd_time[valid_i],
                "meta": (ctd_depth * zscl)[valid_i],
                "name": f"Legato Depth ({zscl:.0f}m)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                # "mode": "lines",
                "visible": "legendonly",
                "mode": "lines+markers",
                "marker": {"symbol": "cross", "size": 3},
                "line": {"dash": "solid", "color": "OrangeRed"},
                "hovertemplate": "Legato Depth<br>%{meta:.1f} meters<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if depth_raw is not None:
        valid_i = np.logical_not(np.isnan(depth_raw))
        fig.add_trace(
            {
                "y": depth_raw[valid_i],
                "x": depth_time[valid_i],
                "meta": (depth_raw * zscl)[valid_i],
                "name": f"Depth raw, pre-processing ({zscl:.0f}m)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines+markers",
                "marker": {"symbol": "cross", "size": 3},
                "line": {"dash": "solid", "color": "Gray"},
                "hovertemplate": "Depth raw (pre-smoothing/slope-correction)"
                + "<br>%{meta:.1f} meters<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    # End Depth traces

    # Vehicle attitude from compass and pressure
    valid_i = np.logical_not(np.isnan(dz_dt))
    fig.add_trace(
        {
            "y": dz_dt[valid_i],
            "x": depth_time[valid_i],
            # "legendgroup": "attitude",
            "name": "Vert Speed dz/dt (cm/s)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            "mode": "lines",
            "line": {"dash": "solid", "color": "DarkBlue"},
            "hovertemplate": "Vert Speed dz/dt<br>%{y:.2f} cm/sec<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    if dz_dt_raw is not None:
        valid_i = np.logical_not(np.isnan(dz_dt_raw))
        fig.add_trace(
            {
                "y": dz_dt_raw[valid_i],
                "x": depth_time[valid_i],
                "name": "Vert Speed dz/dt raw (cm/s)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "visible": "legendonly",
                "mode": "lines",
                "line": {"dash": "solid", "color": "CadetBlue"},
                "hovertemplate": "Vert Speed dz/dt raw<br>%{y:.2f} cm/sec<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    fig.add_trace(
        {
            "y": [
                desired_vert_vel,
                desired_vert_vel,
                -desired_vert_vel,
                -desired_vert_vel,
            ],
            "x": [eng_time[0], apogee_time, apogee_time + 1, eng_time[-1]],
            # "legendgroup": "attitude",
            "name": "Vert Speed desired (cm/s)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            "mode": "lines",
            "line": {"dash": "dot", "color": "DarkBlue"},
            "hovertemplate": "Vert Speed desired<br>%{y:.2f} cm/s<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    if w_adj_dband:
        for sign in (1.0, -1.0):
            fig.add_trace(
                {
                    "y": [
                        desired_vert_vel + (w_adj_dband * sign),
                        desired_vert_vel + (w_adj_dband * sign),
                        -desired_vert_vel + (w_adj_dband * sign),
                        -desired_vert_vel + (w_adj_dband * sign),
                    ],
                    "x": [eng_time[0], apogee_time, apogee_time + 1, eng_time[-1]],
                    "name": f"Vert Speed desired {'+' if sign > 0 else '-'}W_ADJ_DBAND (cm/s)",
                    "type": "scatter",
                    "xaxis": "x1",
                    "yaxis": "y1",
                    "mode": "lines",
                    "legendgroup": "WAdjDBand",
                    "visible": "legendonly",
                    "line": {"dash": "dot", "color": "LightBlue"},
                    "hovertemplate": f"Vert Speed desired {'+' if sign > 0 else '-'}W_ADJ_DBAND<br>%{{y:.2f}} cm/s<br>%{{x:.2f}} mins<br><extra></extra>",
                }
            )

    valid_i = np.logical_not(np.isnan(eng_pitch_ang))
    fig.add_trace(
        {
            "y": eng_pitch_ang[valid_i],
            "x": eng_time[valid_i],
            # "legendgroup": "attitude",
            "name": "Pitch Up (deg)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            "mode": "lines",
            "line": {"dash": "solid", "color": "Green"},
            "hovertemplate": "Pitch Up<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    fig.add_trace(
        {
            "y": [desired_pitch, desired_pitch, -desired_pitch, -desired_pitch],
            "x": [eng_time[0], apogee_time, apogee_time + 1, eng_time[-1]],
            # "legendgroup": "attitude",
            "name": "Pitch desired (deg)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            "mode": "lines",
            "line": {"dash": "dot", "color": "Green"},
            "hovertemplate": "Pitch desired<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    valid_i = np.logical_not(np.isnan(eng_pitch_pos))
    temp_dict = {
        "y": eng_pitch_pos[valid_i],
        "x": eng_pitch_time[valid_i],
        # "legendgroup": "motorpositions",
        "name": "Pitch pos (mm)",
        "type": "scatter",
        "xaxis": "x1",
        "yaxis": "y1",
        #'mode':'lines', 'line':{'dash':'longdash', 'color':Green'}
        "mode": "lines",
        "line": {"dash": "solid", "color": "LightGreen"},
    }
    if gc_pitch_pos_ad is not None:
        temp_dict["customdata"] = gc_pitch_pos_ad
        temp_dict["hovertemplate"] = (
            "Pitch pos<br>%{y:.2f} mm<br>%{customdata:.1f} AD<br>%{x:.2f} mins<br><extra></extra>"
        )
    else:
        temp_dict["hovertemplate"] = (
            "Pitch pos<br>%{y:.2f} mm<br>%{x:.2f} mins<br><extra></extra>"
        )

    fig.add_trace(temp_dict)
    del temp_dict

    valid_i = np.logical_not(np.isnan(eng_roll_ang))
    fig.add_trace(
        {
            "y": eng_roll_ang[valid_i],
            "x": eng_time[valid_i],
            # "legendgroup": "attitude",
            "name": "Vehicle Roll (deg)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y1",
            "mode": "lines",
            "line": {"dash": "solid", "color": "Goldenrod"},
            "hovertemplate": "Vehicle Roll<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    temp_dict = {
        "y": gc_roll_pos,
        "x": eng_roll_time,
        # "legendgroup": "motorpositions",
        "name": "Roll pos (deg)",
        "type": "scatter",
        "xaxis": "x1",
        "yaxis": "y1",
        "mode": "lines",
        "line": {"dash": "solid", "color": "LightGoldenrodYellow"},
    }
    if gc_roll_pos_ad is not None:
        temp_dict["customdata"] = gc_roll_pos_ad
        temp_dict["hovertemplate"] = (
            "Roll pos<br>%{y:.2f} deg<br>%{customdata:.1f} AD<br>%{x:.2f} mins<br><extra></extra>"
        )
    else:
        temp_dict["hovertemplate"] = (
            "Roll pos<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>"
        )

    fig.add_trace(temp_dict)
    del temp_dict

    # End Vehicle attitude from compass and pressure

    # Glide Slope Model Output
    if vert_speed_gsm is not None:
        valid_i = np.logical_not(np.isnan(vert_speed_gsm))
        fig.add_trace(
            {
                "y": vert_speed_gsm[valid_i],
                "x": ctd_time[valid_i],
                # "legendgroup": "GSM",
                "name": "Vert Speed GSM (cm/s)",
                "visible": "legendonly",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "color": "LightBlue"},
                "hovertemplate": "Vert Speed GSM<br>%{y:.2f} cm/sec<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if horz_speed_gsm is not None:
        valid_i = np.logical_not(np.isnan(horz_speed_gsm))
        fig.add_trace(
            {
                "y": horz_speed_gsm[valid_i],
                "x": ctd_time[valid_i],
                # "legendgroup": "GSM",
                "name": "Horiz Speed GSM (cm/s)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "color": "Cyan"},
                "hovertemplate": "Horiz Speed GSM<br>%{y:.2f} cm/sec<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if glide_angle_gsm is not None:
        valid_i = np.logical_not(np.isnan(glide_angle_gsm))
        fig.add_trace(
            {
                "y": glide_angle_gsm[valid_i],
                "x": ctd_time[valid_i],
                # "legendgroup": "GSM",
                "name": "Glide Angle GSM (deg)",
                "visible": "legendonly",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "color": "Violet"},
                "hovertemplate": "Glide Angle GSM<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
            }
        )
    # End Glide Slope Model Output

    # Hydro Model Output
    if vert_speed_hdm is not None:
        valid_i = np.logical_not(np.isnan(vert_speed_hdm))
        fig.add_trace(
            {
                "y": vert_speed_hdm[valid_i],
                "x": ctd_time[valid_i],
                # "legendgroup": "HDM",
                "name": "Vert Speed HDM (cm/s)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "color": "Blue"},
                "hovertemplate": "Vert Speed HDM<br>%{y:.2f} cm/sec<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if horz_speed_hdm is not None:
        valid_i = np.logical_not(np.isnan(horz_speed_hdm))
        fig.add_trace(
            {
                "y": horz_speed_hdm[valid_i],
                "x": ctd_time[valid_i],
                # "legendgroup": "HDM",
                "name": "Horiz Speed HDM (cm/s)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "color": "DarkCyan"},
                "hovertemplate": "Horiz Speed HDM<br>%{y:.2f} cm/sec<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if glide_angle is not None:
        valid_i = np.logical_not(np.isnan(glide_angle))
        fig.add_trace(
            {
                "y": glide_angle[valid_i],
                "x": ctd_time[valid_i],
                # "legendgroup": "HDM",
                "name": "Glide Angle HDM (deg)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "color": "Magenta"},
                "hovertemplate": "Glide Angle HDM<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if buoy is not None:
        valid_i = np.logical_not(np.isnan(buoy))
        fig.add_trace(
            {
                "y": buoy[valid_i],
                "x": ctd_time[valid_i],
                "meta": buoy[valid_i] * 10.0,
                # "legendgroup": "HDM",
                "name": "Buoyancy HDM (10 g)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "color": "DarkMagenta"},
                "hovertemplate": "Buoyancy HDM<br>%{meta:.2f} g<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    if buoy_veh is not None:
        valid_i = np.logical_not(np.isnan(buoy_veh))
        fig.add_trace(
            {
                "y": buoy_veh[valid_i],
                "x": eng_vbd_time[valid_i],
                "meta": buoy_veh[valid_i] * 10.0,
                # "legendgroup": "HDM",
                "name": "Buoyancy (veh) (10 g)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "dot", "color": "DarkMagenta"},
                "hovertemplate": "Buoyancy (veh)<br>%{meta:.2f} g<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    valid_i = np.logical_not(np.isnan(eng_vbd_pos))
    temp_dict = {
        "y": eng_vbd_pos[valid_i],
        "x": eng_vbd_time[valid_i],
        "meta": eng_vbd_pos[valid_i] * 10,
        # "legendgroup": "motorpositions",
        "name": "VBD pos (10 cc)",
        "type": "scatter",
        "xaxis": "x1",
        "yaxis": "y1",
        "mode": "lines",
        "line": {"dash": "solid", "color": "Black"},
    }
    if gc_vbd_pos_ad is not None:
        temp_dict["customdata"] = gc_vbd_pos_ad
        temp_dict["hovertemplate"] = (
            "VBD pos<br>%{meta:.2f} cc<br>%{customdata:.1f} AD<br>%{x:.2f} mins<br><extra></extra>"
        )
    else:
        temp_dict["hovertemplate"] = (
            "VBD pos<br>%{meta:.2f} cc<br>%{x:.2f} mins<br><extra></extra>"
        )

    fig.add_trace(temp_dict)
    del temp_dict

    for pot_ad, pot_num, color in (
        (gc_vbd_pot1_ad, 1, "LightGrey"),
        (gc_vbd_pot2_ad, 2, "DarkGrey"),
    ):
        if pot_ad is None:
            continue
        valid_b = np.logical_not(np.isnan(pot_ad))
        fig.add_trace(
            {
                "y": pot_ad[valid_b] / 50.0,
                "x": eng_vbd_time[valid_b],
                "meta": pot_ad[valid_b],
                "name": f"VBD Pot {pot_num:d} (50 ad)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "mode": "lines",
                "visible": "legendonly",
                "line": {"color": color},
                "hovertemplate": f"VBD Pot {pot_num:d}<br>%{{meta:.2f}} ad<br>%{{x:.2f}} mins<br><extra></extra>",
            }
        )

    # All NaN when every salinity point is QC'd bad (sg639 OSU_refurb dive 1) - nothing to plot
    if sigma_t is not None and np.any(np.logical_not(np.isnan(sigma_t))):
        valid_i = np.logical_not(np.isnan(sigma_t))
        sigma_t_min = min(sigma_t[valid_i])
        sigma_t_max = max(sigma_t[valid_i])
        sigma_t_scl = -75.0 / (sigma_t_max - sigma_t_min)

        fig.add_trace(
            {
                "y": (sigma_t[valid_i] - sigma_t_min) * sigma_t_scl,
                "x": ctd_time[valid_i],
                "meta": sigma_t[valid_i],
                "name": f"sigma_t ({1.0 / sigma_t_scl:.2f} g/m^3 + {sigma_t_min:.1f})",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                # "mode": "lines",
                "visible": "legendonly",
                "mode": "lines",
                # "marker": {"symbol": "cross", "size": 3},
                "line": {"dash": "solid", "color": "Yellow"},
                "hovertemplate": "sigma_t<br>%{meta:.1f} g/m^3<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    # All NaN when every N2 is negative
    if buoy_f is not None and np.any(np.logical_not(np.isnan(buoy_f))):
        valid_i = np.logical_not(np.isnan(buoy_f))

        if max(buoy_f[valid_i]) > 40.0:
            buoy_f_scl = 1.0
        elif max(buoy_f[valid_i]) > 30.0:
            buoy_f_scl = 2.0
        elif max(buoy_f[valid_i]) > 20.0:
            buoy_f_scl = 3.0
        else:
            buoy_f_scl = 4.0

        fig.add_trace(
            {
                "y": buoy_f[valid_i] * buoy_f_scl,
                "x": ctd_time[valid_i],
                "meta": buoy_f[valid_i],
                "name": f"Buoyancy Frequency ({1.0 / buoy_f_scl:.2f} cycles/hr)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y1",
                "visible": "legendonly",
                "mode": "lines",
                "marker": {"symbol": "cross", "size": 3},
                "line": {"dash": "solid", "color": "darkolivegreen"},
                "hovertemplate": "Buoyancy Frequency<br>%{meta:.1f} cycles/hr<br>%{x:.2f} mins<br><extra></extra>",
            }
        )

    # GC internal sensors
    for _, gc_int_sensor_info in gc_int_sensors.items():
        if gc_int_sensor_info.data.size > 2:
            fig.add_trace(
                {
                    "y": gc_int_sensor_info.data[gc_int_sensor_info.valid_i]
                    * gc_int_sensor_info.data_scl,
                    "x": gc_int_sensor_time[gc_int_sensor_info.valid_i],
                    "meta": gc_int_sensor_info.data[gc_int_sensor_info.valid_i],
                    "name": f"{gc_int_sensor_info.name} ({1.0 / gc_int_sensor_info.data_scl:.2f} {gc_int_sensor_info.units})",
                    "type": "scatter",
                    "xaxis": "x1",
                    "yaxis": "y1",
                    "visible": "legendonly",
                    "mode": "markers",
                    "marker": {
                        "symbol": "star",
                        "size": 5,
                        "color": gc_int_sensor_info.color,
                    },
                    "hovertemplate": f"{gc_int_sensor_info.name}<br>%{{meta:.2f}} {gc_int_sensor_info.units}<br>%{{x:.2f}} mins<br><extra></extra>",
                }
            )

    # End depth/ctrl axis

    # Start polar axis
    fig.add_trace(
        {
            "y": heading,
            "x": eng_time,
            "name": "Heading (deg true)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y2",
            "mode": "markers",
            "marker": {"symbol": "cross", "color": "DarkRed", "size": 3},
            "hovertemplate": "Heading<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    fig.add_trace(
        {
            "y": desired_heading,
            "x": eng_time,
            "name": "Desired Heading (deg true)",
            "type": "scatter",
            "xaxis": "x1",
            "yaxis": "y2",
            "mode": "lines",
            "line": {"dash": "longdash", "color": "DarkRed"},
            "hovertemplate": "Desired Head<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    fig.add_trace(
        {
            "y": desired_heading_plus_errband,
            "x": eng_time,
            "name": "Desired Head+ErrBand (deg true)",
            "type": "scatter",
            "legendgroup": "HeadErrBand",
            "visible": "legendonly",
            "xaxis": "x1",
            "yaxis": "y2",
            "mode": "lines",
            "line": {"dash": "longdash", "color": "orangered"},
            "hovertemplate": "DHead+ErrBand<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    fig.add_trace(
        {
            "y": desired_heading_minus_errband,
            "x": eng_time,
            "name": "Desired Head-ErrBand (deg true)",
            "type": "scatter",
            "visible": "legendonly",
            "legendgroup": "HeadErrBand",
            "xaxis": "x1",
            "yaxis": "y2",
            "mode": "lines",
            "line": {"dash": "longdash", "color": "orangered"},
            "hovertemplate": "DHead-ErrBand<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
        }
    )

    # NEWHEAD - if present
    try:
        newhead_heading = dive_nc_file.variables["gc_msg_NEWHEAD_heading"][:]
        newhead_time = (
            dive_nc_file.variables["gc_msg_NEWHEAD_secs"][:] - start_time
        ) / 60.0
    except KeyError:
        pass
    except Exception:
        log_error("Unexpected problem with NEWHEAD variables", "exc")
    else:
        fig.add_trace(
            {
                "y": newhead_heading,
                "x": newhead_time,
                "name": "Newhead (deg true)",
                "type": "scatter",
                "xaxis": "x1",
                "yaxis": "y2",
                "visible": "legendonly",
                "mode": "markers",
                "marker": {"symbol": "cross", "color": "#301934", "size": 3},
                "hovertemplate": "NewHeading<br>%{y:.2f} deg<br>%{x:.2f} mins<br><extra></extra>",
            }
        )
    # End polar axis

    # Start buttons
    try:
        glider_id = int(glider_id)
        glider_id = "SG%03d" % glider_id
    except Exception:
        pass

    traces = []
    for d in fig.data:
        traces.append(d["name"])

    ctlTraces = {}
    ctlTraces["pitch"] = [
        "GC Pitch",
        "Pitch Up (deg)",
        "Pitch desired (deg)",
        "Pitch pos (mm)",
    ]
    ctlTraces["roll"] = ["GC Roll", "Vehicle Roll (deg)", "Roll pos (deg)"]
    ctlTraces["VBD"] = [
        "GC VBD",
        "Buoyancy HDM (10 g)",
        "Buoyancy (veh) (10 g)",
        "VBD pos (10 cc)",
    ]
    ctlTraces["HDM"] = [
        "Horiz Speed HDM (cm/s)",
        "Vert Speed HDM (cm/s)",
        "Glide Angle HDM (deg)",
        "Buoyancy HDM (10 g)",
    ]
    ctlTraces["GSM"] = [
        "Horiz Speed GSM (cm/s)",
        "Vert Speed GSM (cm/s)",
        "Glide Angle GSM (deg)",
    ]

    buttons: list[dict] = [
        dict(
            args2=[{"visible": True}],
            args=[{"visible": "legendonly"}],
            label="All",
            method="restyle",
            visible=True,
        )
    ]

    for c in ctlTraces:
        buttons.append(
            dict(
                args2=[
                    {"visible": True},
                    [i for i, x in enumerate(traces) if x in ctlTraces[c]],
                ],
                args=[
                    {"visible": "legendonly"},
                    [i for i, x in enumerate(traces) if x in ctlTraces[c]],
                ],
                label=c,
                method="restyle",
                visible=True,
            )
        )

    fig.update_layout(
        updatemenus=[
            dict(
                type="buttons",
                direction="left",
                buttons=buttons,
                x=1.1,
                y=1.07,
                visible=True,
                showactive=False,
            ),
        ]
    )
    # End buttons

    title_text = "%s %s dive %d started %s" % (
        glider_id,
        mission_name,
        dive_number,
        start_time_string,
    )
    fig.update_layout(
        {
            "xaxis": {
                "title": "Time (minutes)",
                "showgrid": True,
                #'range' : [depth_time[0], depth_time[-1]],
                "range": [0, depth_time[-1]],
                "tick0": 0,  # Minutes
                "dtick": 30,  # Minutes
            },
            "yaxis": {  #'title' : 'Depth (m)',
                #'autorange' : 'reversed',
                "range": [-100.0, 80.0],
                "nticks": 19,
            },
            "yaxis2": {
                "title": "(+) Heading (Degrees True)",  # TOD - add color here color='r',
                "overlaying": "y1",
                "side": "right",
                #'autorange' : 'reversed',
                "range": [0, 360],
                "nticks": 19,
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
            "legend": {
                "x": 1.05,
                "y": 1,
                # Adjust click behavior - swaps from the default
                # "itemclick": "toggleothers",
                # "itemdoubleclick": "toggle",
            },
        }
    )

    fig.add_annotation(PlotUtilsPlotly.add_help_link("dv_diveplot"))

    return (
        [fig],
        PlotUtilsPlotly.write_output_files(
            base_opts, "dv%04d_diveplot" % (dive_nc_file.dive_number), fig
        ),
    )
