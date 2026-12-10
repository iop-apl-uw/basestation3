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

"""Plots file transfer stats from comm.log."""

import calendar
import collections
import os
import pathlib
import typing

import numpy as np
import plotly.graph_objects
import scipy

# pylint: disable=wrong-import-position
if typing.TYPE_CHECKING:
    import sqlite3

    import BaseOpts

import CommLog
import PlotUtilsPlotly
import RudicsLog
from BaseLog import log_debug, log_error, log_info
from Plotting import plotmissionsingle

call_plot_map_nt = collections.namedtuple("call_plot_map_nt", ["description", "color"])

call_plot_map = {
    "sgd": call_plot_map_nt("SG data", "goldenrod"),
    "sgk": call_plot_map_nt("SG cap", "deepskyblue"),
    "sgl": call_plot_map_nt("SG log", "orange"),
    "sgp": call_plot_map_nt("SG pdos", "saddlebrown"),
    # "std": call_plot_map_nt("SG selftest data", "lightgray"),
    # "stk": call_plot_map_nt("SG selftest cap", "darkgray"),
    # "stl": call_plot_map_nt("SG selftest log", "silver"),
    "pmd": call_plot_map_nt("PMAR", "lightgreen"),
    "tmd": call_plot_map_nt("TMICRO", "darkgreen"),
    "scd": call_plot_map_nt("SCICON", "purple"),
    "cpd": call_plot_map_nt("ADCP_CP", "darkred"),
    "esd": call_plot_map_nt("ADCP_ES", "red"),
}


def file_type_tag(file_name: str) -> str | None:
    """A transferred file's plot category: its prefix and type letter, with a/b casts counted as data (d).

    Args:
        file_name: The file, e.g. sg0042dz.x01.

    Returns:
        The tag, e.g. "sgd", or None for a name that isn't <prefix><dive><type><packing>.
    """
    head, _ = os.path.splitext(file_name)  # noqa: PTH122 - a glider file name (see FileMgr)
    if len(head) != 8:
        return None
    file_type = "d" if head[6:7] in ("a", "b") else head[6:7]
    return f"{head[0:2]}{file_type}"


def tally_transfers(
    files_transfered: list[dict], files_stats: list[dict]
) -> tuple[
    collections.OrderedDict[str, np.ndarray],
    collections.OrderedDict[str, np.ndarray],
    collections.OrderedDict[str, np.ndarray],
    np.ndarray,
    np.ndarray,
]:
    """Totals each session's transfers by file type: bytes, file count and seconds.

    The protocol is decided per file, not per session: a session's files usually all go raw or all
    X/YMODEM, but pdoscmds transfers in the same session almost always go X/YMODEM, so a session can mix
    them. A raw file's record is its byte count; an X/YMODEM file's is its list of blocks.

    Args:
        files_transfered: Per session, file name -> its byte count (raw) or its blocks (X/YMODEM).
        files_stats: Per session, file name -> its CommLog.file_stats_nt (receivedsize, bps).

    Returns:
        (bytes by type, files by type, seconds by type, bytes per session, seconds per session) - each by type
        an array over the sessions.
    """
    n_sessions = len(files_transfered)
    file_types = sorted({tag for fs in files_transfered for f in fs if (tag := file_type_tag(f)) is not None})
    log_debug("File types found %s" % file_types)
    file_type_tots = collections.OrderedDict((ft, np.zeros(n_sessions)) for ft in file_types)
    file_type_count = collections.OrderedDict((ft, np.zeros(n_sessions)) for ft in file_types)
    file_type_secs = collections.OrderedDict((ft, np.zeros(n_sessions)) for ft in file_types)
    files_transfered_bytes = np.zeros(n_sessions)
    files_transfered_secs = np.zeros(n_sessions)

    for ii, session_files in enumerate(files_transfered):
        for f, transfer in session_files.items():
            ty = file_type_tag(f)
            if ty is None:
                continue
            bps = files_stats[ii][f].bps
            if isinstance(transfer, int):
                # Raw - the file's byte count; its time from what was received
                n_bytes = transfer
                secs = files_stats[ii][f].receivedsize / bps if bps > 0 else 0.0
            else:
                # X/YMODEM - the file's blocks; its time from its own bytes (not the type's running total)
                n_bytes = sum(block.block_len for block in transfer)
                secs = n_bytes / bps if bps > 0 else 0.0
            file_type_tots[ty][ii] += n_bytes
            files_transfered_bytes[ii] += n_bytes
            file_type_count[ty][ii] += 1
            file_type_secs[ty][ii] += secs
            files_transfered_secs[ii] += secs

    return file_type_tots, file_type_count, file_type_secs, files_transfered_bytes, files_transfered_secs


class CallOverhead(typing.NamedTuple):
    """Per session, the bytes of each RUDICS call that aren't file payload (NaN without the call's byte counts).

    Attributes:
        from_text: The lines the glider wrote into comm.log.
        from_framing: Transfer protocol framing from the glider.
        from_other: The rest of what rudicsd received from the glider.
        to_framing: Transfer protocol framing to the glider.
        to_other: The rest of what rudicsd sent to the glider.
        received: rudicsd's total from the glider.
        sent: rudicsd's total to the glider.
    """

    from_text: np.ndarray
    from_framing: np.ndarray
    from_other: np.ndarray
    to_framing: np.ndarray
    to_other: np.ndarray
    received: np.ndarray
    sent: np.ndarray


def call_overhead(
    sessions: list[CommLog.ConnectSession], calls: list[RudicsLog.RudicsCall | None]
) -> CallOverhead:
    """Splits each call's RUDICS byte counts into payload and overhead, using what comm.log accounts for.

    "Other" is what neither the files nor the known overhead explain: the login, the shell's echo and prompts,
    and the commands comm.log doesn't log (the echo wrappers, rawrcvb, callend, logout). A failed attempt's bytes
    land there too, as only a file's final attempt is counted.

    Args:
        sessions: The comm.log sessions.
        calls: Each session's RUDICS call (None when there's none), from `RudicsLog.match_sessions`.

    Returns:
        The overhead, an array over the sessions for each part.
    """
    n_sessions = len(sessions)
    parts = {name: np.full(n_sessions, np.nan) for name in CallOverhead._fields}
    for ii, (session, call) in enumerate(zip(sessions, calls, strict=True)):
        if call is None or call.received is None or call.sent is None:
            continue
        traffic = CommLog.session_traffic(session)
        parts["from_text"][ii] = traffic.from_text
        parts["from_framing"][ii] = traffic.from_framing
        parts["from_other"][ii] = call.received - traffic.from_files - traffic.from_text - traffic.from_framing
        parts["to_framing"][ii] = traffic.to_framing
        parts["to_other"][ii] = call.sent - traffic.to_files - traffic.to_framing
        parts["received"][ii] = call.received
        parts["sent"][ii] = call.sent
        if parts["from_other"][ii] < 0 or parts["to_other"][ii] < 0:
            log_debug(
                f"Call {ii} (dive {session.dive_num}): comm.log accounts for more than rudicsd counted "
                f"({call.received} received, {call.sent} sent, {traffic})"
            )
    return CallOverhead(**parts)


# The overhead traces: (CallOverhead field, name, line dash, rudicsd total it's part of)
_OVERHEAD_TRACES = (
    ("from_text", "Overhead glider text", "solid", "received"),
    ("from_framing", "Overhead framing from glider", "solid", "received"),
    ("from_other", "Overhead other from glider", "solid", "received"),
    ("to_framing", "Overhead framing to glider", "dash", "sent"),
    ("to_other", "Overhead other to glider", "dash", "sent"),
)
_OVERHEAD_COLORS = {
    "from_text": "slategray",
    "from_framing": "steelblue",
    "from_other": "darkslategray",
    "to_framing": "steelblue",
    "to_other": "darkslategray",
}


@plotmissionsingle
def mission_callstats(
    base_opts: BaseOpts.BaseOptions,
    mission_str: str,
    dive: int | None = None,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Plots file transfer stats from comm.log.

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

    (comm_log, _, _, _, _) = CommLog.process_comm_log(
        base_opts.mission_dir / "comm.log", base_opts
    )
    if comm_log is None:
        log_error("Could not process comm.log -- bailing out")
        return ([], [])

    # Collect stats
    files_transfered_num = []
    files_transfered = []
    files_stats = []
    # secs_transfered = []
    crc_errors = []
    dive_number = []
    crc_errors_present = False

    session_times = []
    dives_times_accum = collections.defaultdict(float)
    plotted_sessions = []
    # rate = []
    for session in comm_log.sessions:
        if session.dive_num is None:
            continue
        plotted_sessions.append(session)
        # log_info(session.transfered_size)
        files_transfered_num.append(len(list(session.transfered_size.keys())))
        files_transfered.append(session.transfered_size)
        files_stats.append(session.file_stats)
        # secs = 0
        # nbytes = 0
        # for k in session.file_stats:
        #     fs = session.file_stats[k]
        #     if fs.bps > 0:
        #         secs += fs.receivedsize / fs.bps
        #     nbytes += fs.receivedsize
        # secs_transfered.append(secs)
        crc_errors.append(len(list(session.crc_errors.keys())))
        if len(list(session.crc_errors.keys())):
            crc_errors_present = True
        dive_number.append(session.dive_num)
        session_time = 0.0
        if session.disconnect_ts and session.dive_num is not None:
            session_time = calendar.timegm(session.disconnect_ts) - calendar.timegm(
                session.connect_ts
            )
        session_times.append(session_time)
        if session.dive_num is not None:
            dives_times_accum[session.dive_num] += session_time

    if not dive_number:
        # e.g. a new deployment whose calls so far are all selftest/pre-launch
        log_info("No calls with a dive number in comm.log yet - skipping mission_callstats")
        return ([], [])

    # Build up a list of the totals secs per dive
    dive_times = []
    dive_times_session_num = []  # For the time axis
    dive_times_dive_num = []  # For the meta data
    for ii, dd in enumerate(dive_number):
        if dd in dives_times_accum and dd not in dive_times_dive_num:
            dive_times_session_num.append(ii)
            dive_times_dive_num.append(dd)
            dive_times.append(dives_times_accum[dd])

    t = np.linspace(
        start=0,
        stop=len(files_transfered_num),
        num=len(files_transfered_num),
        endpoint=False,
    )

    (
        file_type_tots,
        file_type_count,
        file_type_secs,
        files_transfered_bytes,
        files_transfered_secs,
    ) = tally_transfers(files_transfered, files_stats)

    # Build up a list of the total bytes per dive
    dives_bytes_accum = collections.defaultdict(float)
    for ii, dd in enumerate(dive_number):
        dives_bytes_accum[dd] += files_transfered_bytes[ii]

    dive_bytes = []
    dive_bytes_session_num = []  # For the time axis
    dive_bytes_dive_num = []  # For the meta data
    for ii, dd in enumerate(dive_number):
        if dd in dives_bytes_accum and dd not in dive_bytes_dive_num:
            dive_bytes_session_num.append(ii)
            dive_bytes_dive_num.append(dd)
            dive_bytes.append(dives_bytes_accum[dd])

    fig = plotly.graph_objects.Figure()

    # Clean up dive_number array - deal with previous stuff in comm.log
    dive_nums = dive_number.copy()
    for ii in range(len(dive_nums)):
        if dive_nums[ii] is None:
            continue
        if dive_nums[ii] > dive_nums[-1] or dive_nums[ii] < 0:
            dive_nums[ii] = 0

    # Interpolate over missing dive numbers
    dive_nums_i = list(
        filter(
            lambda i: dive_nums[i] is not None,
            range(len(dive_nums)),
        )
    )
    dive_f = scipy.interpolate.interp1d(
        np.array(dive_nums_i),
        np.array(dive_nums)[dive_nums_i],
        kind="nearest",
        bounds_error=False,
        fill_value=0,
    )

    for ii in t:
        if dive_nums[int(ii)] is None:
            dive_nums[int(ii)] = int(dive_f(int(ii)))

    # Select some points on the graph for the dive numbers
    divevals = []
    divetext = []
    if len(t) > 7:
        for ii in t[:: len(t) // 7]:
            divevals.append(ii)
            divetext.append(dive_nums[int(ii)])
    else:
        for ii in t:
            divevals.append(ii)
            divetext.append(dive_nums[int(ii)])

    # divevals.append(t[-1])
    # divetext.append(dive_nums[-1])

    fig.add_trace(
        {
            "name": "Total bytes transfered per dive (bytes)",
            "x": dive_bytes_session_num,
            "y": dive_bytes,
            "meta": dive_bytes_dive_num,
            "yaxis": "y2",
            "mode": "markers+lines",
            "marker": {"symbol": "cross", "color": "darkgreen", "size": 3},
            "line": {"dash": "dot", "width": 1, "color": "darkgreen"},
            "hovertemplate": "Total transfered per dive<br>Dive Number %{meta:.0f}<br> bytes %{y:.0f}<extra></extra>",
            "visible": "legendonly",
        }
    )

    fig.add_trace(
        {
            "name": "Total bytes transfered (bytes)",
            "x": t,
            "y": files_transfered_bytes,
            "meta": dive_number,
            "yaxis": "y2",
            "mode": "lines",
            "line": {"dash": "solid", "width": 1, "color": "Black"},
            "hovertemplate": "Total transfered<br>Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br> bytes %{y:.0f}<extra></extra>",
        }
    )

    fig.add_trace(
        {
            "name": "Total files transfered (count)",
            "x": t,
            "y": files_transfered_num,
            "meta": dive_number,
            "yaxis": "y1",
            "mode": "lines",
            "line": {"dash": "dash", "width": 1, "color": "Black"},
            "hovertemplate": "Total transfered<br>Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br>count %{y:.0f}<extra></extra>",
        }
    )

    fig.add_trace(
        {
            "name": "Total time transfer (secs)",
            "x": t,
            "y": files_transfered_secs,
            "meta": dive_number,
            "yaxis": "y3",
            "mode": "lines",
            "line": {"dash": "dot", "width": 1, "color": "Black"},
            "hovertemplate": "Total transfered time<br>Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br> secs %{y:.0f}<extra></extra>",
        }
    )

    fig.add_trace(
        {
            "name": "Total session time (secs)",
            "x": t,
            "y": session_times,
            "meta": dive_number,
            "yaxis": "y3",
            "mode": "markers+lines",
            "marker": {"symbol": "cross", "color": "Black", "size": 3},
            "line": {"dash": "dot", "width": 1, "color": "Black"},
            "hovertemplate": "Total session time<br>Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br> secs %{y:.0f}<extra></extra>",
            "visible": "legendonly",
        }
    )

    fig.add_trace(
        {
            "name": "Total session time per dive (secs)",
            "x": dive_times_session_num,
            "y": dive_times,
            "meta": dive_times_dive_num,
            "yaxis": "y3",
            "mode": "markers+lines",
            "marker": {"symbol": "cross", "color": "Red", "size": 3},
            "line": {"dash": "dot", "width": 1, "color": "Red"},
            "hovertemplate": "Total time for all sessions<br>Dive Number %{meta:.0f}<br> secs %{y:.0f}<extra></extra>",
            "visible": "legendonly",
        }
    )

    if crc_errors_present:
        fig.add_trace(
            {
                "name": "XMODEM CRC Errors",
                "x": t,
                "y": crc_errors,
                "meta": dive_number,
                "yaxis": "y1",
                "mode": "lines",
                "line": {"dash": "solid", "width": 1, "color": "Red"},
                "hovertemplate": "Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br>XMODEM CRC Errors %{y:.0f} num<extra></extra>",
            }
        )

    for ty in file_type_tots:
        if ty in call_plot_map:
            # (pl,) = plt.plot(t, file_type_tots[ty], color=call_plot_map[ty].color)
            fig.add_trace(
                {
                    "name": f"{call_plot_map[ty].description} (bytes)",
                    "x": t,
                    "y": file_type_tots[ty],
                    "meta": dive_number,
                    "yaxis": "y2",
                    "mode": "lines",
                    "line": {
                        "dash": "solid",
                        "width": 1,
                        "color": call_plot_map[ty].color,
                    },
                    "hovertemplate": "Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br>"
                    + call_plot_map[ty].description
                    + " %{y:.0f} bytes<extra></extra>",
                }
            )

    for ty in file_type_count:
        if ty in call_plot_map:
            fig.add_trace(
                {
                    "name": f"{call_plot_map[ty].description} (count)",
                    "x": t,
                    "y": file_type_count[ty],
                    "meta": dive_number,
                    "yaxis": "y1",
                    "mode": "lines",
                    "line": {
                        "dash": "dash",
                        "width": 1,
                        "color": call_plot_map[ty].color,
                    },
                    "hovertemplate": "Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br>"
                    + call_plot_map[ty].description
                    + " %{y:.0f} count<extra></extra>",
                }
            )

    for ty in file_type_secs:
        if ty in call_plot_map:
            fig.add_trace(
                {
                    "name": f"{call_plot_map[ty].description} (secs)",
                    "x": t,
                    "y": file_type_secs[ty],
                    "meta": dive_number,
                    "yaxis": "y3",
                    "mode": "lines",
                    "line": {
                        "dash": "dot",
                        "width": 1,
                        "color": call_plot_map[ty].color,
                    },
                    "hovertemplate": "Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br>"
                    + call_plot_map[ty].description
                    + " %{y:.0f} secs<extra></extra>",
                }
            )

    overhead = call_overhead(
        plotted_sessions,
        RudicsLog.match_sessions(
            RudicsLog.session_windows(plotted_sessions),
            RudicsLog.read_mission_calls(base_opts.mission_dir),
        ),
    )
    if not np.all(np.isnan(overhead.received)):
        for part, name, dash, total in _OVERHEAD_TRACES:
            values = getattr(overhead, part)
            totals = getattr(overhead, total)
            with np.errstate(invalid="ignore", divide="ignore"):
                percent = 100.0 * values / totals
            fig.add_trace(
                {
                    "name": f"{name} (bytes)",
                    "x": t,
                    "y": values,
                    "meta": dive_number,
                    "customdata": np.column_stack((totals, percent)),
                    "yaxis": "y2",
                    "mode": "lines+markers",
                    "connectgaps": False,
                    "marker": {"size": 3, "color": _OVERHEAD_COLORS[part]},
                    "line": {"dash": dash, "width": 1, "color": _OVERHEAD_COLORS[part]},
                    "hovertemplate": "Call Number %{x:.0f}<br>Dive Number %{meta:.0f}<br>"
                    + name
                    + " %{y:.0f} bytes<br>%{customdata[1]:.1f}% of the %{customdata[0]:.0f} bytes rudicsd "
                    + ("received" if total == "received" else "sent")
                    + "<extra></extra>",
                }
            )

    # Must be last for button logic to work
    fig.add_trace(
        {
            "name": "Hidden Trace for Dive Number",
            "x": t,
            "y": t,
            "xaxis": "x2",
            "yaxis": "y1",
            "mode": "markers",
            "visible": False,
        }
    )

    traces = []
    for d in fig.data:
        if not d["name"].startswith("Hidden"):
            traces.append(d["name"])

    ctlTraces = {}
    ctlTraces["All"] = traces
    ctlTraces["Sizes"] = [x for x in traces if x.endswith("(bytes)")]
    ctlTraces["Counts"] = [x for x in traces if x.endswith("(count)")]
    ctlTraces["Times"] = [x for x in traces if x.endswith("(secs)")]
    ctlTraces["Totals"] = [x for x in traces if x.startswith("Total")]
    overhead_traces = [x for x in traces if x.startswith("Overhead")]
    if overhead_traces:
        ctlTraces["Overhead"] = overhead_traces
    for ty in file_type_count:
        if ty in call_plot_map:
            ctlTraces[call_plot_map[ty].description] = [
                x for x in traces if x.startswith(call_plot_map[ty].description)
            ]

    buttons = []

    for c in ctlTraces:
        buttons.append(
            dict(
                args=[
                    {"visible": True},
                    [i for i, x in enumerate(traces) if x in ctlTraces[c]],
                ],
                args2=[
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
            {
                "type": "buttons",
                # "type": "dropdown",
                "direction": "left",
                # direction="right",
                "buttons": buttons,
                # x=1.1,
                "x": 0.55,
                "xanchor": "center",
                "yanchor": "top",
                # "y": -0.08,
                "y": -0.12,
                "visible": True,
                "showactive": True,
                # "foobar": True,
            }
        ]
    )
    l_annotations = [PlotUtilsPlotly.add_help_link("eng_download_stats", x_pos=1.05)]

    title_text = f"{mission_str}<br>Download Statistics vs Call Num"
    fig.update_layout(
        {
            "xaxis": {
                # "title": "Dive Number",
                "title": "Call Number",
                "showgrid": True,
                # "side": "top"
                "domain": [0.075, 1.0],
            },
            "xaxis2": {
                "title": "Dive Number",
                "showgrid": False,
                "overlaying": "x1",
                "side": "top",
                "range": [min(t), max(t)],
                "tickmode": "array",
                "tickvals": divevals,
                "ticktext": divetext,
                # "position": 0.0,
            },
            "yaxis": {
                "title": "Count",
                "showgrid": True,
                "position": 0.065,
            },
            "yaxis2": {
                "title": "Bytes",
                "showgrid": False,
                "overlaying": "y1",
                "side": "right",
                # "position": 0.925,
            },
            "yaxis3": {
                "title": "Seconds",
                "overlaying": "y1",
                "anchor": "free",
                "side": "left",
                "position": 0,
                "showgrid": False,
            },
            "title": {
                "text": title_text,
                "xanchor": "center",
                "yanchor": "top",
                "x": 0.5,
                "y": 0.95,
            },
            # "margin": {"t": 150, "b": 150},
            "margin": {"t": 130, "b": 150},
            "legend": {
                "x": 1.075,
                "y": 1,
            },
            "annotations": tuple(l_annotations),
        },
    )

    return (
        [fig],
        PlotUtilsPlotly.write_output_files(
            base_opts,
            "eng_download_stats",
            fig,
        ),
    )
