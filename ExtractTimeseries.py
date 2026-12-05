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

# fmt: off

"""Routines for extracting profiles from dive timeseries files."""

import json
import pathlib
import sys
import warnings
from collections.abc import Sequence
from json import JSONEncoder

import netCDF4
import numpy
import pandas as pd
import scipy.interpolate

import Globals
import Utils
from BaseLog import log_error, log_warning


def binData(d: numpy.ndarray, x: numpy.ndarray, bins: int | Sequence[float]) -> numpy.ndarray:
    """Bins x by d (the mean in each bin).

    Args:
        d: The values to bin by (e.g. depth).
        x: The values to average.
        bins: The number of bins, or their edges.

    Returns:
        The mean of x in each bin.
    """
    data_binned = scipy.stats.binned_statistic(d, x, statistic='mean', bins=bins)
    return numpy.transpose(data_binned.statistic)

class NumpyArrayEncoder(JSONEncoder):
    """A JSON encoder that writes numpy arrays as lists."""

    def default(self, o: object) -> object:
        """Encodes numpy arrays as lists, anything else as JSONEncoder does.

        Args:
            o: The object to encode.

        Returns:
            A JSON-encodable version of o.
        """
        if isinstance(o, numpy.ndarray):
            return o.tolist()

        return JSONEncoder.default(self, o)

def _open_timeseries(nc_filename: str | pathlib.Path | None) -> netCDF4.Dataset | None:
    """Opens a timeseries netCDF file for reading.

    Args:
        nc_filename: The file.

    Returns:
        The open file, or None if no file was given or it couldn't be opened (logged).
    """
    if nc_filename is None:
        log_error("No timeseries file or parquet data given")
        return None
    try:
        return Utils.open_netcdf_file(nc_filename, "r")
    except Exception:
        log_error(f"Unable to open {nc_filename}")
        return None

type _DiveTimes = dict[int, tuple[float | numpy.ndarray, float | numpy.ndarray, float | numpy.ndarray]]

def _dive_times_nc(nci: netCDF4.Dataset, dives: range) -> _DiveTimes:
    """Each dive's start, deepest sample and end times from a timeseries netCDF file.

    Args:
        nci: The open timeseries netCDF file.
        dives: The dives.

    Returns:
        Dive -> (start, deepest, end) times; (0, -1, -1) for a dive not in the file.
    """
    times: _DiveTimes = {}
    dive_numbers = nci.variables['dive_number'][:]
    for p in dives:
        idx = numpy.where(dive_numbers == p)[0]
        if len(idx) == 0:
            times[p] = (0, -1, -1)
        else:
            times[p] = (nci.variables['start_time'][idx], nci.variables['deepest_sample_time'][idx],
                        nci.variables['end_time'][idx])
    return times

def _rows_pd(pd_df_c: Utils.PandasCollection, varname: str) -> pd.DataFrame | None:
    """A variable's samples from the parquet data, in dive order, whichever dimension each dive has them on.

    Args:
        pd_df_c: The mission's parquet data.
        varname: The variable.

    Returns:
        The samples' trajectory, time and value, and ctd_time and ctd_depth (the CTD's own, for a variable on the
        CTD's dimension, else NaN). None if the variable isn't in the data, or has no time column.
    """
    frames = []
    for dim, df in pd_df_c.find_dive_rows(varname).items():
        time_col = varname if varname.endswith("time") else pd_df_c.time_column(df)
        if time_col is None:
            continue
        on_ctd = dim == "ctd_data_point" and "ctd_time" in df and "ctd_depth" in df
        frames.append(
            pd.DataFrame(
                {
                    "trajectory": df["trajectory"],
                    "time": df[time_col],
                    "value": df[varname],
                    "ctd_time": df["ctd_time"] if on_ctd else numpy.nan,
                    "ctd_depth": df["ctd_depth"] if on_ctd else numpy.nan,
                    "on_ctd": on_ctd,
                }
            )
        )
    if not frames:
        return None
    if len(frames) == 1:
        return frames[0]
    return pd.concat(frames).sort_values("trajectory", kind="stable")

def _dive_times_pd(pd_df_c: Utils.PandasCollection, dives: range) -> _DiveTimes | None:
    """Each dive's deepest sample time from the parquet data.

    Samples are picked by their dive (trajectory), so only the time that splits a dive into its halves is needed.

    Args:
        pd_df_c: The mission's parquet data.
        dives: The dives.

    Returns:
        Dive -> (NaN, deepest, NaN) times; (0, -1, -1) for a dive not in the data, and no entry for a
        dive whose depths are all NaN. None if the data has no depth (logged).
    """
    sg_df = _rows_pd(pd_df_c, "depth")
    if sg_df is None:
        log_error("No depth in the parquet data")
        return None

    times: _DiveTimes = {}
    for p in dives:
        in_dive = sg_df["trajectory"] == p
        if not in_dive.any():
            times[p] = (0, -1, -1)
            continue
        try:
            max_depth_i = numpy.nanargmax(sg_df["value"][in_dive])
        except ValueError:
            continue
        times[p] = (numpy.nan, sg_df["time"][in_dive].to_numpy()[max_depth_i], numpy.nan)
    return times

def _dive_halves(
    x: dict, p: int, t0: float | numpy.ndarray, t1: float | numpy.ndarray, t2: float | numpy.ndarray
) -> tuple[numpy.ndarray, numpy.ndarray, numpy.ndarray]:
    """A dive's samples: its down half, its up half and the whole dive.

    Args:
        x: The variable's samples (extractVarTimeDepth), with "dive" when each sample's dive is known.
        p: The dive.
        t0: The dive's start time; used only without "dive".
        t1: Its deepest sample's time, which splits the halves.
        t2: Its end time; used only without "dive".

    Returns:
        Boolean masks over the samples: down, up and the whole dive.
    """
    t = x["time"]
    if "dive" in x:
        in_dive = x["dive"] == p
        return in_dive & (t < t1), in_dive & (t > t1), in_dive
    # an older timeseries file: by the dive's GPS times, which miss a dive that didn't surface
    return (t > t0) & (t < t1), (t > t1) & (t < t2), (t > t0) & (t < t2)

def dumps(d: object) -> str:
    """Encodes d (which may hold numpy arrays) as JSON.

    Args:
        d: The object to encode.

    Returns:
        The JSON text.
    """
    return json.dumps(d, cls=NumpyArrayEncoder)

def timeSeriesToProfile(var: str, which: int,
                        diveStart: int, diveStop: int, diveStride: int,
                        binStart: float, binStop: float, binSize: float, ncfilename: str | pathlib.Path | None,
                        extnci: netCDF4.Dataset | None = None, x: dict | None = None,
                        pd_df_c: Utils.PandasCollection | None = None) -> tuple[dict | None, dict | None]:
    """Bins a timeseries variable into depth profiles, one per dive (or half dive).

    Each sample is picked by its dive and split at the dive's deepest sample. GPS times aren't used, except for an
    older timeseries file without the dive numbers: a dive that didn't surface repeats the last fix, so its window
    would miss its own samples and take in the dives before it.

    Args:
        var: The variable.
        which: The halves to make (a Globals.WhichHalf).
        diveStart: The first dive.
        diveStop: The last dive.
        diveStride: The step between dives.
        binStart: The top bin's depth (m).
        binStop: The bottom bin's depth (m).
        binSize: The bin size (m).
        ncfilename: The timeseries netCDF file, if neither extnci nor pd_df_c is given.
        extnci: The open timeseries netCDF file.
        x: The variable's time/depth/values from an earlier call (extractVarTimeDepth), to reuse.
        pd_df_c: The mission's parquet data, used in place of the netCDF file.

    Returns:
        The profiles (with their dives, halves, average times and bin depths) and the variable's
        time/depth/values; (None, None) if the data couldn't be read.
    """
    out_dives: list[float] = []
    out_which: list[int] = []
    out_avg_time: list[float] = []

    # sections.yml allows float top/bottom/bin, so not range(); the same stop gives the same bins for ints
    bins = numpy.arange(binStart, binStop + int(binSize/2), binSize).tolist()
    dives = range(diveStart, diveStop + 1, diveStride)

    if which == Globals.WhichHalf.both:
        arr = numpy.zeros((len(bins) - 1, len(dives)*2))
    else:
        arr = numpy.zeros((len(bins) - 1, len(dives)))

    if pd_df_c is not None:
        if x is None:
            x = extractVarTimeDepth_pd(pd_df_c, var)
        dive_times = _dive_times_pd(pd_df_c, dives) if x else None
    else:
        nci = extnci if extnci is not None else _open_timeseries(ncfilename)
        if nci is None:
            return (None, None)
        if x is None:
            x = extractVarTimeDepth(None, var, extnci=nci)
        dive_times = _dive_times_nc(nci, dives) if x else None
        if extnci is None:
            nci.close()

    if not x or dive_times is None:  # x None, or an empty dict passed in
        return (None, None)

    nan = numpy.empty((len(bins) - 1, ))
    nan[:] = numpy.nan

    i = 0
    for p in dives:
        if p not in dive_times:  # all its depths NaN
            continue
        t0, t1, t2 = dive_times[p]

        down, up, whole = _dive_halves(x, p, t0, t1, t2)

        if which in (Globals.WhichHalf.down, Globals.WhichHalf.both):
            ixs = down
            out_dives.append(p + 0.25)
            out_which.append(1)
            out_avg_time.append(x['time'][ixs].mean())
            d = None
            valid = ixs & ~numpy.isnan(x['depth'])
            if sum(1 for x in valid if x) > 0:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", category=RuntimeWarning)

                    d = scipy.stats.binned_statistic(x['depth'][valid],
                                                     x[var][valid], statistic=numpy.nanmean, bins=bins).statistic

            if d is not None:
                arr[:,i] = d.T
            else:
                arr[:,i] = nan

            i = i + 1

        if which in (Globals.WhichHalf.up, Globals.WhichHalf.both):
            ixs = up
            out_dives.append(p + 0.5)
            out_which.append(4)
            out_avg_time.append(x['time'][ixs].mean())
            d = None
            valid = ixs & ~numpy.isnan(x['depth'])
            if sum(1 for x in valid if x) > 0:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", category=RuntimeWarning)

                    d = scipy.stats.binned_statistic(x['depth'][valid],
                                                     x[var][valid], statistic=numpy.nanmean, bins=bins).statistic

            if d is not None:
                arr[:,i] = d.T
            else:
                arr[:,i] = nan

            i = i + 1

        if which == Globals.WhichHalf.combine:
            ixs = whole
            out_dives.append(p + 0.5)
            out_which.append(4)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", category=RuntimeWarning)
                out_avg_time.append(x['time'][ixs].mean())
            d = None
            valid = ixs & ~numpy.isnan(x['depth'])
            if sum(1 for x in valid if x) > 0:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", category=RuntimeWarning)
                    d = scipy.stats.binned_statistic(x['depth'][valid],
                                                     x[var][valid], statistic=numpy.nanmean, bins=bins).statistic

            if d is not None:
                arr[:,i] = d.T
            else:
                arr[:,i] = nan

            i = i + 1

    # the keys in the order the JSON has always had
    message = {var: arr[:,0:i], 'dive': out_dives, 'which': out_which, 'avg_time': out_avg_time, 'depth': bins}

    return (message, x)

def getVarNames(nc_filename: str | pathlib.Path | None, ext_nc_file: netCDF4.Dataset | None = None,
                pd_df_c: Utils.PandasCollection | None = None) -> list[dict[str, str]]:
    """Lists the timeseries variables and their dimensions.

    Args:
        nc_filename: The timeseries netCDF file, if neither ext_nc_file nor pd_df_c is given.
        ext_nc_file: The open timeseries netCDF file.
        pd_df_c: The mission's parquet data, used in place of the netCDF file.

    Returns:
        {"var": name, "dim": dimension} for each variable; empty if the file couldn't be opened (logged).
    """
    if pd_df_c is not None:
        dims: dict[str, str] = {}  # a variable that changes dimension is listed once, with the first
        pq_df_dict = pd_df_c.get_all_dfs()
        for dim, pq_df in pq_df_dict.items():
            if dim == "global":
                continue
            for col in pq_df.columns:
                if col in ("dimension", "trajectory"):
                    continue
                dims.setdefault(col, dim)
        return [{"var": col, "dim": dim} for col, dim in dims.items()]
    else:
        nc_file = ext_nc_file if ext_nc_file is not None else _open_timeseries(nc_filename)
        if nc_file is None:
            return []

        vars = []

        for k in nc_file.variables:
            if len(nc_file.variables[k].dimensions) and '_data_point' in nc_file.variables[k].dimensions[0] and '_dive_number' not in k:
                vars.append({'var': k, 'dim': nc_file.variables[k].dimensions[0]})

        if ext_nc_file is None:
            nc_file.close()

        return vars

def _timeseries_message(x: dict) -> dict | None:
    """Puts each variable on the time base of the one with the most samples.

    Args:
        x: Variable name -> {'t': sample times, 'value': samples}, or {} when it had no samples.

    Returns:
        'epoch' and 'time' (seconds from the first sample) plus each variable's values on that time
        base, or None if no variable has samples. Variables without samples are left out.
    """
    have = {p: v for p, v in x.items() if len(v.get("t", []))}
    missing = [p for p in x if p not in have]
    if missing:
        log_warning(f"No samples in the dive range for {', '.join(missing)} - left out")
    if not have:
        return None

    base_p = max(have, key=lambda p: len(have[p]["t"]))
    base_t = have[base_p]["t"]
    message = {}
    message['epoch'] = base_t.tolist()
    message['time']  = (base_t - base_t[0]).tolist()
    message[base_p] = have[base_p]["value"].tolist()
    for p, v in have.items():
        if p == base_p:
            continue

        message[p] = numpy.interp(base_t, v["t"], v["value"]).tolist()

    return message

def extractVars(nc_filename: str | pathlib.Path | None, varNames: list[str], dive1: int, diveN: int,
                extnci: netCDF4.Dataset | None = None, pd_df_c: Utils.PandasCollection | None = None) -> dict | None:
    """Extracts variables over a range of dives, on a common time base.

    Each sample is picked by its dive, so a dive that didn't surface (no GPS fix of its own) has its samples.

    Args:
        nc_filename: The timeseries netCDF file, if neither extnci nor pd_df_c is given.
        varNames: The variables.
        dive1: The first dive.
        diveN: The last dive (one past the mission's last dive is the mission's last dive).
        extnci: The open timeseries netCDF file.
        pd_df_c: The mission's parquet data, used in place of the netCDF file.

    Returns:
        The epoch and relative times and each variable's values on the time base of the best-sampled
        one, or None if the file couldn't be opened or no variable has samples. Variables with no
        samples in the range, or not in the data set, are left out with a warning.
    """
    if pd_df_c is not None:
        x = {}
        for p in varNames:
            x[p] = {}

            rows = _rows_pd(pd_df_c, p)
            if rows is None:
                continue

            ixs = rows["trajectory"].between(dive1, diveN).to_numpy()
            x[p]['t'] = rows["time"].to_numpy()[ixs]
            x[p]['value'] = rows["value"].to_numpy()[ixs]

        return _timeseries_message(x)
    else:
        nci = extnci if extnci is not None else _open_timeseries(nc_filename)
        if nci is None:
            return None

        dmax = max(nci.variables['dive_number'][:])
        if dmax < diveN:
            diveN = dmax

        d1 = numpy.where(nci.variables['dive_number'][:] == dive1)[0]
        dN = numpy.where(nci.variables['dive_number'][:] == diveN)[0]
        t0 = nci.variables['start_time'][d1]
        t2 = nci.variables['end_time'][dN]

        x = {}
        for p in varNames:
            x[p] = {}

            if p not in nci.variables:
                continue

            var = nci.variables[p][:]
            dim = nci.variables[p].dimensions[0]

            var_t = numpy.empty(0)
            if p.endswith("time"):
                var_t = var
            else:
                for k in nci.variables:
                    if 'time' in k[-4:] and len(nci.variables[k].dimensions) and '_data_point' in nci.variables[k].dimensions[0] and dim == nci.variables[k].dimensions[0]:
                        var_t = nci.variables[k][:]
                        break

            if len(var_t):
                dive = _dive_numbers_nc(nci, dim)
                if dive is not None:
                    ixs = (dive >= dive1) & (dive <= diveN)
                else:
                    ixs = (var_t > t0) & (var_t < t2)
                x[p]['t'] = var_t[ixs]
                x[p]['value'] = var[ixs]

        message = _timeseries_message(x)

        if extnci is None:
            nci.close()

        return message

def _dive_numbers_nc(nci: netCDF4.Dataset, dim: str) -> numpy.ndarray | None:
    """Each sample's dive on a dimension of a timeseries netCDF file.

    Args:
        nci: The open timeseries netCDF file.
        dim: The dimension.

    Returns:
        The dimension's <dim>_dive_number, or None if the file doesn't have it (written by an older
        MakeMissionTimeSeries - logged).
    """
    name = f"{dim}_dive_number"
    if name in nci.variables:
        return numpy.ma.filled(nci.variables[name][:], -1)  # a missing dive number matches no dive
    log_warning(
        f"{nci.filepath()} has no {name} - its dives are picked by GPS times, which miss a dive that didn't surface"
        " (remake it with MakeMissionTimeSeries --force)"
    )
    return None

def extractVarTimeDepth(nc_filename: str | pathlib.Path | None, varname: str,
                        extnci: netCDF4.Dataset | None = None) -> dict | None:
    """Extracts a variable with its time and (interpolated CTD) depth from a timeseries netCDF file.

    Args:
        nc_filename: The timeseries netCDF file, if extnci isn't given.
        varname: The variable.
        extnci: The open timeseries netCDF file.

    Returns:
        "time", "depth" and the variable's values, and "dive" (each sample's dive) when the file has it;
        None if the file or variable is missing.
    """
    nci = extnci if extnci is not None else _open_timeseries(nc_filename)
    if nci is None:
        return None

    if varname not in nci.variables:
        log_warning(f"{varname} not found")
        if extnci is None:
            nci.close()

        return None

    message = {}
    #var = nci.variables[varname][:]
    dim = nci.variables[varname].dimensions[0]

    if dim == 'ctd_data_point':
        message['depth'] = nci.variables['ctd_depth'][:]
        message['time'] = nci.variables['ctd_time'][:]
        message[varname] = nci.variables[varname][:]
        dive = _dive_numbers_nc(nci, dim)
        if dive is not None:
            message['dive'] = dive

        if extnci is None:
            nci.close()

        return message

    try:
        var_t = None
        for k in nci.variables:
            if 'time' in k[-4:] and len(nci.variables[k].dimensions) and '_data_point' in nci.variables[k].dimensions[0] and dim == nci.variables[k].dimensions[0]:
                var_t = nci.variables[k][:]
                break

        if (var_t is not None) and (len(var_t)):
            f = scipy.interpolate.interp1d(
                nci.variables['ctd_time'][:], nci.variables['ctd_depth'][:], kind="linear", bounds_error=False
            )
            message['depth'] = f(var_t)
            message['time'] = var_t
            message[varname] = nci.variables[varname][:]
            dive = _dive_numbers_nc(nci, dim)
            if dive is not None:
                message['dive'] = dive
        else:
            log_error(f'no time variable found for {varname}({dim})')

    except Exception as e:
        log_error(f"Could not extract variable {varname}, {e}")

    if extnci is None:
        nci.close()

    return message

def extractVarTimeDepth_pd(pd_df_c: Utils.PandasCollection, varname: str) -> dict | None:
    """Extracts a variable with its time and (interpolated CTD) depth from the parquet data.

    Args:
        pd_df_c: The mission's parquet data.
        varname: The variable.

    Returns:
        "time", "depth", "dive" (each sample's dive) and the variable's values, or None if they couldn't be
        extracted (logged).
    """
    if varname not in pd_df_c:
        log_error(f"{varname} not found in the parquet data set")
        return None

    rows = _rows_pd(pd_df_c, varname)
    if rows is None:
        log_error(f"No time vector found for variable {varname}")
        return None

    ctd_dfs = [df[["trajectory", "ctd_time", "ctd_depth"]]
               for df in pd_df_c.find_dive_rows("ctd_time").values() if "ctd_depth" in df]
    if not ctd_dfs:
        log_warning("Could not get ctd_time/ctd_depth")
        return None
    ctd_df = ctd_dfs[0] if len(ctd_dfs) == 1 else pd.concat(ctd_dfs).sort_values("trajectory", kind="stable")

    # A variable on the CTD's dimension has its own depth; the others' are interpolated
    on_ctd = rows["on_ctd"].to_numpy()
    var_t = numpy.where(on_ctd, rows["ctd_time"], rows["time"])
    depth = rows["ctd_depth"].to_numpy()
    if not on_ctd.all():
        try:
            f = scipy.interpolate.interp1d(
                ctd_df["ctd_time"].to_numpy(), ctd_df["ctd_depth"].to_numpy(), kind="linear", bounds_error=False
            )
            depth = numpy.where(on_ctd, depth, f(var_t))
        except Exception:
            log_error(f"Could not extract variable {varname}", "exc")
            return None

    return {"depth": depth, "time": var_t, varname: rows["value"].to_numpy(), "dive": rows["trajectory"].to_numpy()}

if __name__ == "__main__":
    if sys.argv[1] == "p":
        # Parquet: p <mission_dir>
        pd_df_c = Utils.read_parquet_pd(pathlib.Path(sys.argv[2]) / "parquet")
        if pd_df_c is None:
            print("Error reading parquet directory")
            sys.exit(1)

        #msg = timeSeriesToProfile('temperature', 4, 1, 859, 1, 0, 990, 5, None, pd_df_c=pd_df_c)
        #out = dumps(msg).encode('utf-8')

        #msg = extractVars(None, ['temperature'], 10, 10, pd_df_c=pd_df_c)
        #print(msg)

        varnames = getVarNames(None, pd_df_c=pd_df_c)
        print("varname, dimension")
        for varname in varnames:
            print(f"{varname['var']},{varname['dim']}")
    else:
        # Timeseries
        #msg = extractVars(sys.argv[1], ['temperature'], 10, 10)
        #print(msg)

        #msg = timeSeriesToProfile('temperature', 4, 1, 859, 1, 0, 990, 5, 'sg249_NANOOS_Jul-2022_timeseries.nc')
        #out = dumps(msg).encode('utf-8')

        varnames = getVarNames(sys.argv[1])
        print(varnames)
    
    sys.exit(0)
