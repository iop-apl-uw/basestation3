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

"""Misc utility routines."""

# Important note - due to the wide spread use of Utils in other modules, no routines
# included in this file should rely on other basestation modules that include other
# basesation modules - this is to reduce the chance of circular references when loading
#
# Utils2.py is the place to put routines that depend on other infrastructure (such as
# BaseNetCDF)

import annotationlib
import bz2
import calendar
import collections
import contextlib
import errno
import functools
import importlib.metadata
import importlib.util
import inspect
import io
import math
import os
import pathlib
import re
import select
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import types
import typing
import warnings
from collections.abc import Callable, Iterable
from typing import Any, Literal

import aiofiles
import aiofiles.os
import anyio
import gsw
import netCDF4
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import scipy
import scipy.signal
import seawater
import zmq
import zmq.asyncio
from numpy.typing import NDArray

import BaseOpts
import Globals

# Only needed for annotations; importing them at load would pull most of basestation into
# Utils' import (DataFiles -> CalibConst -> BaseNetCDF -> QC -> Utils, half-loaded)
if typing.TYPE_CHECKING:
    import DataFiles
    import LogFile

from BaseLog import (
    log_alerts,
    log_critical,
    log_debug,
    log_error,
    log_info,
    log_warning,
)

netcdf4_datatypes_nonchar = (
    # (NC_BYTE)
    "i1",
    "b",
    "B",
    # (NC_UBYTE)
    "u1",
    # (NC_SHORT)
    "i2",
    "h",
    "s",
    # (NC_USHORT)
    "u2",
    # (NC_INT)
    "i4",
    "i",
    "l",
    # (NC_UINT)
    "u4",
    # (NC_INT64)
    "i8",
    # (NC_UINT64)
    "u8",
    # (NC_FLOAT)
    "f4",
    "f",
    # (NC_DOUBLE)
    "f8",
    "d",
)

# NC_CHAR
netcdf4_datatypes = ("S1", "c") + netcdf4_datatypes_nonchar


def open_netcdf_file(
    filename: str | pathlib.Path,
    mode: Literal["r", "w", "r+", "a", "x", "rs", "ws", "r+s", "as"] = "r",
    mask_results: bool = False,
) -> netCDF4.Dataset:
    """Opens a netCDF file (netCDF4.Dataset), removing an existing file first when writing.

    Args:
        filename: The file.
        mode: netCDF4's open mode.
        mask_results: Return masked arrays for missing values (netCDF4's auto mask).

    Returns:
        The open dataset.
    """
    # netCDF4 tries to open with a write exclusive, which will fail if some other process has
    # the file open for read.
    if "w" in mode:
        try:
            pathlib.Path(filename).unlink()
        except FileNotFoundError:
            pass
        except Exception:
            log_warning("Failed to remove file before write", "exc")
    ds = netCDF4.Dataset(filename, mode)
    ds.set_auto_mask(mask_results)
    return ds


def require[T](value: T | None, name: str) -> T:
    """The value, for a use where it must be set and returning a failure doesn't work.

    Args:
        value: The value.
        name: What it's called, for the error.

    Returns:
        The value.

    Raises:
        RuntimeError: The value is None.
    """
    if value is None:
        raise RuntimeError(f"{name} not set")
    return value


def unique(s: Iterable[Any]) -> list[Any]:
    """Return a sorted list of the elements in s, without duplicates.

    Sorted, so the order is the same from run to run (a set's order changes with str hash randomization).
    The elements must be hashable and comparable with each other.

    Args:
        s: The elements.

    Returns:
        The distinct elements, sorted.
    """
    return sorted(set(s))


# def unique(s):
#     """Return a list of the elements in s, but without duplicates.

#     For example, unique([1,2,3,1,2,3]) is some permutation of [1,2,3],
#     unique("abcabc") some permutation of ["a", "b", "c"], and
#     unique(([1, 2], [2, 3], [1, 2])) some permutation of
#     [[2, 3], [1, 2]].

#     For best speed, all sequence elements should be hashable.  Then
#     unique() will usually work in linear time.

#     If not possible, the sequence elements should enjoy a total
#     ordering, and if list(s).sort() doesn't raise TypeError it's
#     assumed that they do enjoy a total ordering.  Then unique() will
#     usually work in O(N*log2(N)) time.

#     If that's not possible either, the sequence elements must support
#     equality-testing.  Then unique() will usually work in quadratic
#     time.
#     """

#     n = len(s)
#     if n == 0:
#         return []

#     # Try using a dict first, as that's the fastest and will usually
#     # work.  If it doesn't work, it will usually fail quickly, so it
#     # usually doesn't cost much to *try* it.  It requires that all the
#     # sequence elements be hashable, and support equality comparison.
#     u = {}
#     try:
#         for x in s:
#             u[x] = 1
#     except TypeError:
#         del u  # move on to the next method
#     else:
#         return list(u.keys())  # NOTE This does not preserve sorted order

#     # We can't hash all the elements.  Second fastest is to sort,
#     # which brings the equal elements together; then duplicates are
#     # easy to weed out in a single pass.
#     # NOTE:  Python's list.sort() was designed to be efficient in the
#     # presence of many duplicate elements.  This isn't true of all
#     # sort functions in all languages or libraries, so this approach
#     # is more effective in Python than it may be elsewhere.
#     try:
#         t = sorted(s)
#     except TypeError:
#         del t  # move on to the next method
#     else:
#         assert n > 0
#         last = t[0]
#         lasti = i = 1
#         while i < n:
#             if t[i] != last:
#                 t[lasti] = last = t[i]
#                 lasti += 1
#             i += 1
#         return t[:lasti]

#     # Brute force is all that's left. O(n^2)  TODO Is this ever used?
#     u = []
#     for x in s:
#         if x not in u:
#             u.append(x)
#     return u


def flatten(
    inlist: list,
    ltype: type | tuple[type, ...] = (list, tuple),
    maxint: int = sys.maxsize,
) -> list:
    """Flatten out a list, in place.

    Args:
        inlist: The list - nested elements of ltype are expanded into it.
        ltype: The types that count as nested lists.
        maxint: How many leading elements to flatten.

    Returns:
        inlist, flattened.
    """
    try:
        # for every possible index
        for ind in range(maxint):
            # while that index currently holds a list
            while isinstance(inlist[ind], ltype):
                # expand that list into the index (and subsequent indices)
                inlist[ind : ind + 1] = list(inlist[ind])
                # ind = ind+1
    except IndexError:
        pass
    return inlist


def mod360(degrees: float) -> float:
    """An angle in degrees, wrapped into [0, 360].

    Args:
        degrees: The angle.

    Returns:
        The same angle, 0 to 360 (360 itself is kept).
    """
    if degrees > 360:
        degrees = math.fmod(degrees, 360)
    if degrees < 0:
        degrees = math.fmod(degrees, 360) + 360

    return degrees


def rangeBearing(
    latDeg0: float, longDeg0: float, latDeg1: float, longDeg1: float
) -> tuple[float, float, float, float]:
    """Range and bearing from one position to another, on a flat-earth approximation.

    Args:
        latDeg0: Start latitude (decimal degrees).
        longDeg0: Start longitude.
        latDeg1: End latitude.
        longDeg1: End longitude.

    Returns:
        (range m, bearing degrees true, east m, north m).
    """
    METERS_PER_DEG = 111120.0

    diff = METERS_PER_DEG * math.cos(latDeg1 * math.pi / 180)
    x = -(longDeg0 - longDeg1) * diff
    y = (latDeg1 - latDeg0) * METERS_PER_DEG

    rng = math.sqrt(x * x + y * y)
    brg = mod360(math.atan2(x, y) * 180 / math.pi)

    return (rng, brg, x, y)


def haversine(lat0: float, lon0: float, lat1: float, lon1: float) -> float:
    """Distance between two positions, using the haversine method.

    Args:
        lat0: First latitude, decimal degrees.
        lon0: First longitude, decimal degrees.
        lat1: Second latitude, decimal degrees.
        lon1: Second longitude, decimal degrees.

    Returns:
        The great-circle distance in meters, on a sphere of the WGS84 equatorial radius.
    """
    R = 6378137.0
    lat0 = lat0 * math.pi / 180
    lat1 = lat1 * math.pi / 180
    lon0 = lon0 * math.pi / 180
    lon1 = lon1 * math.pi / 180

    sdlat_2 = math.sin(0.5 * (lat0 - lat1))
    sdlon_2 = math.sin(0.5 * (lon0 - lon1))

    a = sdlat_2 * sdlat_2 + math.cos(lat0) * math.cos(lat1) * sdlon_2 * sdlon_2
    a = min(max(a, 0.0), 1.0)  # rounding can step just outside asin's domain (antipodal points give 1)

    return 2.0 * R * math.asin(math.sqrt(a))


def ddmm2dd(x: float) -> float:
    """Converts a lat/long from ddmm.mmm to dd.dddd.

    Args:
        x: The position in ddmm.mm format.

    Returns:
        The position in dd.ddd format.
    """
    return float(int(x / 100.0) + math.fmod(x, 100.0) / 60.0)


def dd2ddmm(x: float) -> float:
    """Converts a lat/long from dd.dddd to ddmm.mmm.

    Args:
        x: The position in dd.ddd format.

    Returns:
        The position in ddmm.mm format.
    """
    dd = int(x)
    return dd * 100.0 + (x - dd) * 60.0


def format_lat_lon_dd(lat_lon_dd: float, fmt: str, is_lat: bool) -> str:
    """Formats a dd.dd lat or lon to a better output format.

    Args:
        lat_lon_dd: The position, decimal degrees.
        fmt: The output format (see format_lat_lon).
        is_lat: True for a latitude, False for a longitude.

    Returns:
        The formatted position.
    """
    return format_lat_lon(dd2ddmm(lat_lon_dd), fmt, is_lat)


def format_lat_lon(lat_lon: float, fmt: str, is_lat: bool) -> str:
    """Formats a ddmm.mm lat or lon to a better output format.

    Args:
        lat_lon: The position, ddmm.mm.
        fmt: "ddmm" (N47 39.1234), "nmea" (4739.1234,N), "ddmmss" (N47 39 7.40), "dd" (N47.652057);
            anything else gives the plain ddmm.mm number.
        is_lat: True for a latitude (N/S), False for a longitude (E/W).

    Returns:
        The formatted position.
    """
    if is_lat:
        prefix = "N" if lat_lon > 0 else "S"
    else:
        prefix = "E" if lat_lon > 0 else "W"

    if fmt.lower() == "ddmm":
        # DD MM.MM
        degrees = int(math.fabs(lat_lon / 100.0))
        minutes, _ = math.modf(math.fabs(lat_lon) / 100.0)
        minutes = minutes * 100.0
        return "%s%d %.4f" % (prefix, degrees, minutes)
    elif fmt.lower() == "nmea":
        degrees = int(math.fabs(lat_lon / 100.0))
        minutes, _ = math.modf(math.fabs(lat_lon) / 100.0)
        minutes = minutes * 100.0
        if is_lat:
            return "%02d%.4f,%s" % (degrees, minutes, prefix)
        else:
            return "%03d%.4f,%s" % (degrees, minutes, prefix)
    elif fmt.lower() == "ddmmss":
        # DD MM MM.SS
        degrees = int(math.fabs(lat_lon / 100.0))
        minutes, _ = math.modf(math.fabs(lat_lon) / 100.0)
        seconds, minutes = math.modf(minutes * 100.0)
        seconds = math.fmod(seconds * 60.0, 100.0)
        minutes = int(minutes)
        return "%s%d %d %.2f" % (prefix, degrees, minutes, seconds)
    elif fmt.lower() == "dd":
        # DD.DD
        return "%s%.6f" % (prefix, math.fabs(ddmm2dd(lat_lon)))
    else:
        return "%.4f" % lat_lon


#
# Lock file primitives
#
def create_lock_file(base_opts: BaseOpts.BaseOptions, base_lockfile_name: str) -> int:
    """Creates a lock file, with the process id as the contents.

    Args:
        base_opts: The options (mission_dir).
        base_lockfile_name: The lock file's name, in the mission directory.

    Returns:
        0 for success, -1 for failure (logged).
    """
    lock_file_name = base_opts.mission_dir / base_lockfile_name
    try:
        with lock_file_name.open("w") as fo:
            fo.write("%d" % os.getpid())
    except Exception:
        log_error("Could not create %s" % lock_file_name, "exc")
        return -1
    else:
        return 0


def cleanup_lock_file(base_opts: BaseOpts.BaseOptions, base_lockfile_name: str) -> int:
    """Removes the lock file.

    Args:
        base_opts: The options (mission_dir).
        base_lockfile_name: The lock file's name, in the mission directory.

    Returns:
        0 for success (or no lock file), -1 for failure (logged).
    """
    lock_file_name = base_opts.mission_dir / base_lockfile_name
    if not lock_file_name.exists():
        log_info(f"lock_file {lock_file_name} does not exist - no removal needed")
        return 0
    try:
        lock_file_name.unlink()
    except Exception:
        log_error("Could not remove %s" % lock_file_name, "exc")
        return -1
    else:
        return 0


def check_for_pid(pid: int) -> int:
    """Checks for a pid on the system.

    Args:
        pid: The process id.

    Returns:
        True - PID exists
        False - PID does not exist
    """
    try:
        os.kill(pid, 0)
        return True
    except OSError as err:
        return err.errno == errno.EPERM


def wait_for_pid(pid: int, timeout: float) -> bool:
    """Waits for a pid to disappear from the system, bounded by the timeout.

    Args:
        pid: The process id.
        timeout: How long to wait, in seconds.

    Returns:
        True - PID still exists at the end of the timeout
        False - PID does not exist at or before the end of the timeout
    """
    time_quit = time.time() + timeout + 1
    # print time.time(), time_quit
    while time.time() < time_quit:
        if not check_for_pid(pid):
            return False
        time.sleep(1)

    return True


def check_lock_file(base_opts: BaseOpts.BaseOptions, base_lockfile_name: str) -> int:
    """Check the lock files contents and if exists, check to see if the pid in the lockfile still exists in the system.

    Args:
        base_opts: Command-line options (mission_dir, ignore_lock).
        base_lockfile_name: The lock file's name, in mission_dir.

    Returns:
        0 - lock file did not exist, or lock file is orphaned
        -1 - there was an error accessing the lock file
        >0 - the process id found in the lock file
    """
    if base_opts.ignore_lock:
        log_warning("Lock file check ignored due to user options")
        return 0
    else:
        lock_file_name = base_opts.mission_dir / base_lockfile_name
        if lock_file_name.exists():
            try:
                fi = lock_file_name.open("r")  # noqa: SIM115
            except Exception:
                log_error(
                    "Could not open the log file to check PID - ignoring PID check"
                )
                # Try to clean it up anyway
                return cleanup_lock_file(base_opts, base_lockfile_name)
            else:
                try:
                    previous_pid = int(fi.read())
                except Exception:
                    log_error("Error fetching pid from lockfile", "exc")
                    cleanup_lock_file(base_opts, base_lockfile_name)
                    return -1
                if check_for_pid(previous_pid):
                    return previous_pid
                else:
                    log_error(
                        "Previous conversion (pid: %d) went away without cleaning lock file - eliminating lock file and continuing"
                        % previous_pid
                    )
                    return cleanup_lock_file(base_opts, base_lockfile_name)
        else:
            return 0


def bzip_decompress(input_file_name: str, output_file_name: str) -> int:
    """Decompresses a bzip2 file.

    Args:
        input_file_name: The compressed file.
        output_file_name: Where the decompressed data goes.

    Returns:
        0 for success, 1 for failure (logged).
    """
    try:
        input_file = pathlib.Path(input_file_name).open("rb")  # noqa: SIM115
    except OSError as exception:
        log_error("Could not open %s (%s)" % (input_file_name, exception.args))
        return 1

    try:
        output_file = pathlib.Path(output_file_name).open("wb")  # noqa: SIM115
    except OSError as exception:
        log_error("Could not open %s (%s)" % (output_file_name, exception.args))
        return 1

    try:
        data = input_file.read()
    except OSError as exception:
        log_error("Could not read %s (%s)" % (input_file_name, exception.args))
        return 1

    try:
        data_out = bz2.decompress(data)
    except Exception:
        log_error(f"Could not decompress {input_file_name}", "exc")
        return 1

    try:
        output_file.write(data_out)
    except Exception:
        log_error(f"Could not write to {output_file_name}", "exc")
        return 1

    input_file.close()
    output_file.close()
    return 0


class Timeout(Exception):
    """Defines an exception for timeout."""


def _timeout(signum: int, frame: types.FrameType | None) -> None:
    """Raises the timeout exception."""
    raise Timeout()


def which(program: str) -> str | None:
    """Searches PATH for a program.

    Args:
        program: The program - a bare name is searched for on PATH, a path is checked as is.

    Returns:
        The executable's path, or None if not found.
    """

    def is_exe(fpath: str) -> bool:
        return pathlib.Path(fpath).is_file() and os.access(fpath, os.X_OK)

    fpath, _ = os.path.split(program)
    if fpath:
        if is_exe(program):
            return program
    else:
        for path in os.environ["PATH"].split(os.pathsep):
            exe_file = str(pathlib.Path(path) / program)
            if is_exe(exe_file):
                return exe_file

    return None


def read_from_process(p: subprocess.Popen[bytes]) -> io.BytesIO:
    """Reads stdout and stderr from a running process until it exits.

    Args:
        p: The open process (from subprocess.Popen).

    Returns:
        Byte stream of stdout and stderr output from the process.
    """
    outf = io.BytesIO()
    streams = [s for s in (p.stdout, p.stderr) if s is not None]  # both, with stdout/stderr=PIPE
    while p.returncode is None:
        p.poll()

        ready = select.select(streams, [], [], 0.1)

        if p.stderr and p.stderr in ready[0]:
            data = p.stderr.read(1024)
            if len(data) > 0:
                outf.write(data)

        if p.stdout and p.stdout in ready[0]:
            data = p.stdout.read(1024)
            # Read of zero bytes means EOF
            if len(data) == 0:
                # break
                continue
            else:
                outf.write(data)

    outf.seek(0)
    return outf


def run_cmd_shell(
    cmd: str, timeout: int = 0, env: dict[str, str] | None = None
) -> tuple[int | None, io.BytesIO | None]:
    """Runs a program with arguments in a shell context.

    Args:
        cmd: The command line.
        timeout: Seconds to wait before giving up; 0 waits for it to finish.
        env: The environment to run it in (default: this process's).

    Returns:
        (exit status - None on a timeout, the combined stdout/stderr output).
    """
    p = subprocess.Popen(
        cmd,
        env=env,
        shell=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        close_fds=True,
    )

    out_f = None
    sts: int | None = 0
    if not timeout:
        out_f = read_from_process(p)
        sts: int = p.returncode
    else:
        handler = signal.signal(signal.SIGALRM, _timeout)
        try:
            signal.alarm(timeout)
            out_f = read_from_process(p)
            sts = p.returncode
        except Exception:
            log_error("Timeout running (%s)" % cmd, "exc")
            sts = None
        finally:
            signal.signal(signal.SIGALRM, handler)
            signal.alarm(0)

    return (sts, out_f)


# TODO - create a single type here for the eng file return
class EngFileContents(typing.TypedDict):
    """What read_eng_file returns."""

    file_header: list[str]
    data: dict[str, NDArray]


def read_eng_file(eng_file_name: str | pathlib.Path) -> EngFileContents | None:
    """Reads and eng file, returning the column headers and data in a dictionary.

    Args:
        eng_file_name: The eng file.

    Returns:
        Dictionary with eng file headers and data if successful
        None if failed to parse eng file
    """
    # Change this to look specifically for the %columns: format

    # columns_header_pattern = re.compile("^%(?P<header>.*?):(?P<value>.*)")
    columns_header_pattern = re.compile(r"^%columns:\s*(?P<value>.*)")

    try:
        eng_file = pathlib.Path(eng_file_name).open("r")  # noqa: SIM115
    except OSError:
        log_error("Could not open %s for reading" % (eng_file_name))
        return None

    line_count = 0
    rows = []
    data_column_headers = []
    file_header = []
    while True:
        eng_line_temp = eng_file.readline()
        # log_debug("[%s]" % eng_line_temp)
        if eng_line_temp == "":
            break
        eng_line = eng_line_temp.rstrip().rstrip()
        line_count = line_count + 1
        if eng_line.find("%data") != -1:
            break

        # Record the file header lines
        file_header.append(eng_line)

        # Look for the data column headers line
        m = columns_header_pattern.match(eng_line)
        if m:
            for col_head in m.group("value").rstrip().lstrip().split(","):
                data_column_headers.append(col_head)

    if not data_column_headers:
        return None

    # Process the data
    while True:
        eng_line_temp = eng_file.readline()
        # log_debug("[%s]" % eng_line_temp)
        if eng_line_temp == "":  # EOF?
            break
        eng_line = eng_line_temp.rstrip()
        line_count = line_count + 1
        if eng_line[0] == "%":
            continue
        raw_strs = eng_line.split()
        row = []
        for i in range(len(raw_strs)):
            if (raw_strs[i])[0:1] == "N":
                row.append(np.nan)
            else:
                try:
                    row.append(np.float64(raw_strs[i]))
                except Exception:
                    log_error(
                        "Problems converting [%s] to float from line [%s] (%s, line %d)"
                        % (raw_strs[i], eng_line, eng_file_name, line_count)
                    )
                    continue

        rows.append(row)

    if not rows:
        return None

    tmp = np.array(rows, np.float64)
    data = {}
    for i in range(len(data_column_headers)):
        data[data_column_headers[i]] = tmp[:, i]

    eng_file.close()
    # log_info("Eng file col headers %s" % data.keys())
    return {"file_header": file_header, "data": data}


def ctr_1st_diff(y: NDArray, x: NDArray) -> NDArray:
    """Centered first-difference approximation to the first derivative of y with respect to x.

    This was called ctr1stdiffderiv in the original MATLAB code.

    Args:
        y: The values.
        x: Where they are (same length as y).

    Returns:
        dy/dx.

    Raises:
        ValueError: y and x are different lengths.
    """
    # Check for equal length of scalar arrays
    if len(y) != len(x):
        # log_error("Lengths of scalar arrays are unequal -- bailing out of ctr_1st_diff")
        # return 1
        raise ValueError(f"Lengths of scalar arrays are unequal ({len(x)} != {len(y)})")

    dydx = np.array(np.zeros(len(y)), float)
    end = len(x) - 1
    dydx[1:end] = (y[2:] - y[0 : end - 1]) / (x[2:] - x[0 : end - 1])
    dydx[0] = (y[1] - y[0]) / (x[1] - x[0])
    dydx[end] = (y[end] - y[end - 1]) / (x[end] - x[end - 1])
    return dydx


def pol2cart(
    theta: NDArray | float, r: NDArray | float
) -> tuple[NDArray | float, NDArray | float]:
    """Converts polar coordinates to cartesian.

    Args:
        theta: The angle, radians.
        r: The radius.

    Returns:
        (x, y).
    """
    z = r * np.exp(1j * theta)  # convert to complex
    return np.real(z), np.imag(z)


def cart2pol(x: NDArray, y: NDArray) -> tuple[NDArray, NDArray]:
    """Converts cartesian coordinates to polar.

    Args:
        x: The x values.
        y: The y values.

    Returns:
        (theta in radians, r).
    """
    z = x + 1j * y  # convert to complex
    return np.angle(z), np.abs(z)


# http://staff.washington.edu/bdjwww/medfilt.py
# def medfilt1(x=None, L=None):
def medfilt1(x: NDArray, L: int) -> NDArray | None:
    """A simple median filter for 1d numpy arrays.

    Performs a discrete one-dimensional median filter with window
    length L to input vector x. produces a vector the same size
    as x. Boundaries handled by shrinking L at edges; no data
    outside of x used in producing the median filtered output.
    (upon error or exception, returns None.)

    bdj, 5-jun-2009

    Args:
        x: Python 1d list or tuple or Numpy array.
        L: Median filter window length.

    Returns:
        Numpy 1d array of median filtered result, the same size as x; None on an error.
    """
    # input checks and adjustments --------------------------------------------
    try:
        N = len(x)
        if N < 2:
            log_error("Input sequence too short: length = %d" % N)
            return None
        elif L < 2:
            log_error("Input filter window length too short: L = %d" % L)
            return None
        elif L > N:
            log_error(
                "Input filter window length too long: L = %d, len(x) = %d" % (L, N)
            )
            return None
    except Exception:
        log_error("Input data must be a sequence", "exc")
        return None

    xin = np.array(x)
    if xin.ndim != 1:
        log_error("Input sequence has to be 1d: ndim = %d" % xin.ndim)
        return None

    xout = np.zeros(xin.size)

    # ensure L is odd integer so median requires no interpolation
    L = int(L)
    if L % 2 == 0:  # if even, make odd
        L += 1
    else:  # already odd
        pass
    Lwing = (L - 1) // 2

    # body --------------------------------------------------------------------

    for i, _ in enumerate(xin):
        # left boundary (Lwing terms)
        if i < Lwing:
            xout[i] = np.median(xin[0 : i + Lwing + 1])  # (0 to i+Lwing)

        # right boundary (Lwing terms)
        elif i >= N - Lwing:
            xout[i] = np.median(xin[i - Lwing : N])  # (i-Lwing to N-1)

        # middle (N - 2*Lwing terms; input vector and filter window overlap completely)
        else:
            xout[i] = np.median(xin[i - Lwing : i + Lwing + 1])  # (i-Lwing to i+Lwing)

    return xout


def smooth_pressure(
    epoch_time_s_v: NDArray[np.float64],
    press_v: NDArray[np.float64],
    window_secs: float = 42.0,
    polyorder: int = 3,
) -> NDArray[np.float64]:
    """Smooths a pressure time series with a median-filter + Savitzky-Golay hybrid.

    Based on the padding/median/savgol approach prototyped in dive_smooth10.py, adapted
    to operate on a seconds time base rather than minutes: the raw signal is padded on
    both ends via linear extrapolation (to avoid edge artifacts), passed through a median
    filter to remove pressure spikes, then smoothed with a Savitzky-Golay filter.

    Args:
        epoch_time_s_v: sample times, seconds since epoch.
        press_v: pressure samples (dbar), same length as epoch_time_s_v.
        window_secs: Savitzky-Golay window length, in seconds.
        polyorder: Savitzky-Golay polynomial order.

    Returns:
        Smoothed pressure array, same shape as press_v. Returns press_v.copy() unchanged
        (with a logged warning) if the profile is too short for the requested window or
        contains NaNs.
    """
    n = len(press_v)
    if n < 3 or np.any(np.isnan(press_v)):
        log_warning(
            "smooth_pressure: profile too short or contains NaNs (n=%d) - returning unsmoothed"
            % n
        )
        return press_v.copy()

    dt = np.median(np.diff(epoch_time_s_v))
    if dt <= 0:
        log_warning(
            "smooth_pressure: non-positive median sample interval - returning unsmoothed"
        )
        return press_v.copy()

    def _to_odd_points(seconds: float) -> int:
        pts = int(round(seconds / dt))
        return max(3, pts if pts % 2 != 0 else pts + 1)

    window_pts = _to_odd_points(window_secs)
    median_pts = _to_odd_points(window_secs / 3.0)

    if n <= window_pts or polyorder >= window_pts:
        log_warning(
            "smooth_pressure: profile too short (n=%d) for window_secs=%.1f (%d pts) - returning unsmoothed"
            % (n, window_secs, window_pts)
        )
        return press_v.copy()

    pad = window_pts
    slope_pts = min(max(2, median_pts // 2), n)
    start_slope = np.mean(np.diff(press_v[:slope_pts]))
    end_slope = np.mean(np.diff(press_v[-slope_pts:]))
    pad_left = press_v[0] - np.arange(pad, 0, -1) * start_slope
    pad_right = press_v[-1] + np.arange(1, pad + 1) * end_slope
    padded = np.concatenate([pad_left, press_v, pad_right])

    median_padded = scipy.signal.medfilt(padded, kernel_size=median_pts)
    smoothed_padded = scipy.signal.savgol_filter(
        median_padded, window_length=window_pts, polyorder=polyorder, mode="constant"
    )
    return smoothed_padded[pad:-pad]


def fit_pressure_slope(
    time_a_s_v: NDArray[np.float64],
    press_a_v: NDArray[np.float64],
    time_b_s_v: NDArray[np.float64],
    press_b_v: NDArray[np.float64],
) -> float | None:
    """Fits a multiplicative slope correction between two pressure time series.

    Interpolates press_b onto time_a's grid (restricted to the overlapping time range),
    then fits press_b_interp = slope * press_a + intercept via np.polyfit (matching the
    linear-fit idiom already used elsewhere in this repo, e.g. QC.py/TempSalinityVelocity.py),
    keeping only the slope (an intercept/offset is depth_bias's job, not this feature's).

    Args:
        time_a_s_v: epoch seconds for press_a_v (the signal to be corrected).
        press_a_v: pressure (dbar) to be corrected.
        time_b_s_v: epoch seconds for press_b_v (the "gold standard" reference).
        press_b_v: reference pressure (dbar).

    Returns:
        The fitted slope, or None if there's insufficient time overlap to fit (logs a
        warning in that case).
    """
    # Reference variables reloaded from an existing netCDF file (e.g. during a
    # reprocess-from-netCDF run) commonly arrive as masked arrays, which
    # scipy.interpolate.interp1d rejects outright - normalize to plain float arrays
    # (with masked/missing values as NaN) up front.
    time_a_s_v = np.ma.filled(time_a_s_v, np.nan)
    press_a_v = np.ma.filled(press_a_v, np.nan)
    time_b_s_v = np.ma.filled(time_b_s_v, np.nan)
    press_b_v = np.ma.filled(press_b_v, np.nan)

    if len(time_a_s_v) < 2 or len(time_b_s_v) < 2:
        log_warning("fit_pressure_slope: insufficient samples to fit a slope")
        return None

    t_min = max(time_a_s_v[0], time_b_s_v[0])
    t_max = min(time_a_s_v[-1], time_b_s_v[-1])
    overlap_i = np.nonzero((time_a_s_v >= t_min) & (time_a_s_v <= t_max))[0]
    if t_max <= t_min or len(overlap_i) < 2:
        log_warning("fit_pressure_slope: insufficient time overlap to fit a slope")
        return None

    press_b_interp = interp1d(
        time_b_s_v, press_b_v, time_a_s_v[overlap_i], kind="linear"
    )
    valid_i = np.logical_not(
        np.isnan(press_a_v[overlap_i]) | np.isnan(press_b_interp)
    )
    if np.sum(valid_i) < 2:
        log_warning("fit_pressure_slope: insufficient valid overlapping samples to fit a slope")
        return None

    slope, _intercept = np.polyfit(
        press_a_v[overlap_i][valid_i], press_b_interp[valid_i], 1
    )
    return float(slope)


def intersect(list1: Iterable, list2: Iterable) -> list:
    """The intersection of two lists.

    Args:
        list1: A list.
        list2: Another.

    Returns:
        Their set intersection, sorted.
    """
    return np.intersect1d(np.array(list1, object), np.array(list2, object)).tolist()


def union(list1: Iterable, list2: Iterable) -> list:
    """The union of two lists.

    Args:
        list1: A list.
        list2: Another.

    Returns:
        Their set union, sorted.
    """
    # ensures unique()
    return np.union1d(np.array(list1, object), np.array(list2, object)).tolist()
    # return union1d(array(list1), array(list2)).tolist()


def setdiff(list1: Iterable, list2: Iterable) -> list:
    """The set difference (list1 - list2) of two lists.

    Args:
        list1: A list.
        list2: Another.

    Returns:
        Their set difference, sorted.
    """
    # return  np.setdiff1d(np.array(list1, object), np.array(list2, object)).tolist()
    return sorted(list(set(list1) - set(list2)))


def sort_i(list1: list) -> list:
    """Sorts a list (or array) of indices, returning a list.

    Args:
        list1: The list or array.

    Returns:
        A list, sorted ascending.
    """
    t_list1 = np.sort(list1)
    return t_list1.tolist()


def index_i(list1: Iterable, list_i: list[int] | NDArray[np.intp]) -> list:
    """The elements of list1 at the indices in list_i - numpy's list1[list_i], for lists too.

    Args:
        list1: The list or array.
        list_i: The list or array of indices.

    Returns:
        A list of the elements.
    """
    return np.array(list1)[list_i].tolist()


def succinct_elts(elts: Iterable, matlab_offset: int = 1) -> str:
    """A string of integers that shows runs of consecutive values succinctly (e.g. "1:4 7").

    Args:
        elts: A set of integers.
        matlab_offset: Added to each value (1 shows indices MATLAB style).

    Returns:
        The succinct string.
    """
    t_elts = np.sort(unique(elts))
    t_elts = t_elts + matlab_offset
    selts = ""
    prefix = ""
    num_elts = len(t_elts)
    if num_elts:
        diff_elts = np.diff(t_elts)
        breaks_i_v = [i for i in range(len(diff_elts)) if diff_elts[i] > 1]
        breaks_i_v.append(len(t_elts) - 1)  # add the final point
        last_i = 0
        for break_i in breaks_i_v:
            nelts = t_elts[break_i] - t_elts[last_i]
            if nelts == 0:
                selts = "%s%s%d" % (selts, prefix, t_elts[break_i])
            elif nelts == 1:
                selts = "%s%s%d %d" % (selts, prefix, t_elts[last_i], t_elts[break_i])
            else:
                selts = "%s%s%d:%d" % (selts, prefix, t_elts[last_i], t_elts[break_i])
            last_i = break_i + 1
            prefix = " "
    return selts


def get_key[KT, VT, DT](dict_d: dict[KT, VT], key: KT, default: DT | None = None) -> VT | DT | None:
    """Looks for key in dict_d, returns that value otherwise returns default (like getattr but for dicts).

    Args:
        dict_d: The dictionary.
        key: The key.
        default: What to return if key isn't in dict_d.

    Returns:
        dict_d[key], or default.
    """
    try:
        return dict_d[key]
    except KeyError:
        return default


def Oxford_comma(strings: list[str], connector: str = "and") -> str:
    """Returns a string of string elements, in given order, serial comma-separated according to the Oxford rule.

    Args:
        strings: The elements.
        connector: The word before the last element.

    Returns:
        The joined string ("" for no elements).
    """
    n = len(strings)
    if n == 0:
        return ""
    elif n == 1:
        return strings[0]
    elif n == 2:
        return "%s and %s" % (strings[0], strings[1])
    else:
        string = ""
        for i in range(n):
            string = "%s%s, " % (string, strings[i])
            if i == n - 2:
                string = "%s%s %s" % (string, connector, strings[i + 1])
                break
        return string


def ensure_basename(basename: str) -> str:
    """Returns basename with problematic filename characters replaced.

    Args:
        basename: The name.

    Returns:
        The name, possibly modified.
    """
    return (
        basename.replace(" ", "_").replace(",", "_").replace("/", "_").replace("&", "_")
    )


def mission_title_basename(calib_consts: dict | None) -> str:
    """Returns the mission title from calib_consts, safe for use in a filename.

    getSGCalibrationConstants leaves a missing mission_title out (and logs
    that it's missing), so this falls back to "UNKNOWN" rather than raising.

    Args:
        calib_consts: Calibration constants, as from
            CalibConst.getSGCalibrationConstants, or None.

    Returns:
        The mission title with problematic filename characters replaced, or
        "UNKNOWN" if there is no usable title.
    """
    mission_title = calib_consts.get("mission_title") if calib_consts else None
    if not isinstance(mission_title, str) or not mission_title:
        return "UNKNOWN"
    return ensure_basename(mission_title)


# TODO - when pythnon version is greater then 3.11, go to this approach to report the version
# import tomllib
# from pathlib import Path

# # Adjust path to find your pyproject.toml relative to the script
# path = Path(__file__).parent / "pyproject.toml"

# with open(path, "rb") as f:
#     data = tomllib.load(f)

# # Structure depends on your build backend (Poetry vs. Standard PEP 621)
# version = data.get("project", {}).get("version") or \
#           data.get("tool", {}).get("poetry", {}).get("version")

# print(f"Local version: {version}")


_COMMIT_HASH_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
COMMIT_ID_LEN = 7


def get_commit_id(basestation_directory: pathlib.Path | str) -> tuple[str | None, str | None]:
    """Reads the checked-out commit of a git checkout without running git.

    Reads `.git/HEAD` and the ref it points at (a loose ref file or
    `packed-refs`) directly. That takes microseconds instead of a `git`
    subprocess, and doesn't depend on a `git` binary or git's
    safe.directory ownership check - GliderEarlyGPS logs this at every
    glider login, where startup time matters. Handles a detached HEAD and a
    `.git` file pointing elsewhere (worktrees, submodules).

    Args:
        basestation_directory: Root of the checkout.

    Returns:
        `(commit, None)` with the commit abbreviated to `COMMIT_ID_LEN`
        characters (matching `git describe --always` on an untagged
        checkout), or `(None, reason)` if it can't be determined - e.g. no
        `.git` at all when installed from a release tarball, or `.git`
        unreadable by the running account. All errors are reported through `reason`.
    """
    dot_git = pathlib.Path(basestation_directory) / ".git"
    try:
        if not dot_git.exists():
            return None, f"no {dot_git} - not a git checkout (e.g. installed from a release tarball)"
        git_dir = dot_git
        if dot_git.is_file():
            # Worktree/submodule: "gitdir: <path>"
            content = dot_git.read_text().strip()
            if not content.startswith("gitdir:"):
                return None, f"{dot_git} is a file but not a 'gitdir:' pointer"
            git_dir = dot_git.parent / content[len("gitdir:") :].strip()
        # Refs live in the common dir for worktrees
        common_dir = git_dir
        if (git_dir / "commondir").is_file():
            common_dir = git_dir / (git_dir / "commondir").read_text().strip()

        head = (git_dir / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            ref = head[len("ref: ") :]
            sha = None
            for ref_file in (git_dir / ref, common_dir / ref):
                if ref_file.is_file():
                    sha = ref_file.read_text().strip()
                    break
            if sha is None:
                packed = common_dir / "packed-refs"
                if packed.is_file():
                    for line in packed.read_text().splitlines():
                        fields = line.split()
                        if len(fields) == 2 and fields[1] == ref:
                            sha = fields[0]
                            break
            if sha is None:
                return None, f"{ref} not found in {common_dir}"
        else:
            sha = head  # detached HEAD
    except OSError as exc:
        return None, f"{exc.filename or dot_git}: {exc.strerror or exc}"

    if not _COMMIT_HASH_RE.fullmatch(sha):
        return None, f"unexpected commit value {sha!r} in {git_dir}"
    return sha[:COMMIT_ID_LEN], None


def log_version_banner(base_opts: BaseOpts.BaseOptions) -> None:
    """Logs the basestation version and git commit.

    These two lines identify the release that wrote a log, e.g.:
        Basestation version: 3.0.9; QC version: 1.12
        Commit-ID: 1917788
    Log-scanning tools key on this exact format. Cheap enough (no
    subprocess) for time-sensitive callers such as GliderEarlyGPS. When the
    commit can't be determined, logs "Commit-ID: unknown" plus the reason
    at INFO - not WARNING, which would reach pilot notifications on every
    run of a misconfigured install.

    Args:
        base_opts: Options; supplies basestation_directory.

    Returns:
        None.
    """
    log_info(
        "Basestation version: %s; QC version: %s"
        % (Globals.basestation_version, Globals.quality_control_version)
    )
    commit, reason = get_commit_id(base_opts.basestation_directory)
    if commit is not None:
        log_info(f"Commit-ID: {commit}")
    else:
        log_info("Commit-ID: unknown")
        log_info(f"Commit-ID could not be determined: {reason}")


def check_versions(base_opts: BaseOpts.BaseOptions) -> None:
    """Checks and reports versions of various libraries.

    Args:
        base_opts: Command-line options (for the version banner).

    Raises:
        RuntimeError: Python, numpy, scipy or seawater is older than the required version.
    """
    log_version_banner(base_opts)

    # Check python version
    log_info(
        "Python version %d.%d.%d"
        % (sys.version_info[0], sys.version_info[1], sys.version_info[2])
    )
    if sys.version_info < Globals.required_python_version:
        msg = "python %s or greater required" % str(Globals.required_python_version)
        log_critical(msg)
        raise RuntimeError(msg)
    if sys.version_info < Globals.recommended_python_version:
        log_warning(
            "python %s or greater recomemnded" % str(Globals.recommended_python_version)
        )

    # Check numpy version
    log_info("Numpy version %s" % np.__version__)
    if normalize_version(np.__version__) < normalize_version(
        Globals.required_numpy_version
    ):
        msg = "Numpy %s or greater required" % Globals.required_numpy_version
        log_critical(msg)
        raise RuntimeError(msg)

    # Check scipy version
    log_info("Scipy version %s" % scipy.__version__)
    if normalize_version(scipy.__version__) < normalize_version(
        Globals.required_scipy_version
    ):
        msg = "Scipy %s or greater required" % Globals.required_scipy_version
        log_critical(msg)
        raise RuntimeError(msg)

    # Check seawater version
    if hasattr(seawater, "__version__"):
        seawater_version = seawater.__version__
    else:
        seawater_version = "1.1.0"

    log_info("seawater version %s" % seawater_version)
    if normalize_version(seawater_version) < normalize_version(
        Globals.required_seawater_version
    ):
        msg = (
            "Seawater version %s or greater required"
            % Globals.required_seawater_version
        )
        log_critical(msg)
        raise RuntimeError(msg)

    # Check kaleido version - PlotUtilsPlotly.py's atexit-hang workaround
    # (_start_sync_server_without_raw_atexit()) depends on this exact
    # version's internals - see Globals.validated_kaleido_version.
    try:
        kaleido_version = importlib.metadata.version("kaleido")
    except importlib.metadata.PackageNotFoundError:
        kaleido_version = None

    if kaleido_version is not None:
        log_info("Kaleido version %s" % kaleido_version)
        if normalize_version(kaleido_version) != normalize_version(
            Globals.validated_kaleido_version
        ):
            log_warning(
                "Kaleido version %s does not match the version (%s) the "
                "atexit-hang workaround in PlotUtilsPlotly.py was validated "
                "against - re-examine that workaround before relying on it "
                "with this version"
                % (kaleido_version, Globals.validated_kaleido_version)
            )

    # TODO - deal with "post" in gsw version
    # Check GSW Toolkit Version
    # log_info("gsw version %s" % gsw.__version__)
    # if normalize_version(gsw.__version__) < normalize_version(
    #     Globals.required_gsw_version
    # ):
    #     msg = "gsw version %s or greater required" % Globals.required_gsw_version
    #     log_critical(msg)
    #     raise RuntimeError(msg)


def normalize_version(v: str | float | int) -> list[int]:
    """Normalizes version stamps, for comparing.

    Args:
        v: The version ("2.13.0", or the float some very old versions were stored as).

    Returns:
        Its parts as ints, trailing zero parts dropped.
    """
    if not isinstance(v, str):
        v = str(
            v
        )  # very old versions of base_station_version for example were stored as floats
    return [int(x) for x in re.sub(r"(\.0+)*$", "", v).split(".")]


def is_integer(s: str) -> bool:
    """Test a string to see if converts to an integer.

    Args:
        s: The string.

    Returns:
        True if int(s) works.
    """
    try:
        int(s)
        return True
    except ValueError:
        return False


def is_float(s: str) -> bool:
    """Test a string to see if converts to an float.

    Args:
        s: The string.

    Returns:
        True if float(s) works.
    """
    try:
        float(s)
        return True
    except Exception:
        return False


def remap_column_names(
    replace_dict: dict[str, str], column_names: list[str] | None = None
) -> int:
    """Remaps older .eng column names to the current netCDF naming (for the sensor extensions).

    Updates column_names in place, keeping their order.

    Args:
        replace_dict: Old name -> new name.
        column_names: The column names.

    Returns:
        0 if at least one name was replaced, 1 if none, -1 if there were no names.
    """
    if column_names is None:
        log_error(
            "No column names supplied for remap_engfile_columns_netcdf conversion - version mismatch?"
        )
        return -1  # return 1?
    ret_val = 1
    for old_name, new_name in list(replace_dict.items()):
        if old_name in column_names:
            log_debug("Replacing %s with %s" % (old_name, new_name))
            column_names[column_names.index(old_name)] = new_name
            ret_val = 0
    return ret_val


def remap_dict_from_sg_calib(
    calib_consts: dict[str, str | int | float], remap_str: str
) -> dict[str, str]:
    """Retrieves a remap dictionary from an sg_calib_constants.m variable such as remap_eng_cols.

    The variable is of the form remap_eng_cols='oldname:newname,oldname,newname';

    Args:
        calib_consts: The calibration constants.
        remap_str: The variable's name.

    Returns:
        Old name -> new name; empty if the variable isn't set or can't be parsed (logged).
    """
    if remap_str not in calib_consts:
        return {}
    remap_val = calib_consts[remap_str]
    if not isinstance(remap_val, str):
        log_error(f"{remap_str}={remap_val} must be a string value")
        return {}
    remap_dict = {}
    try:
        splits = remap_val.split(",")
        for s in splits:
            k, v = s.split(":")
            remap_dict[k.strip()] = v.strip()
        return remap_dict
    except Exception:
        log_error(
            "Could not process remap_eng_cols from sg_calib_contants.m (%s)", "exc"
        )
        return {}


def nearest_indices(
    first_values_v: NDArray, second_values_v: NDArray
) -> tuple[list, list]:
    """For each entry in first_values_v, finds the index of the nearest entry in second_values_v.

    Both arrays must increase monotonically. An index can come up more than once; where it does is
    returned too.

    Args:
        first_values_v: The values to look up.
        second_values_v: The values to find the nearest of.

    Returns:
        (indices, duplicates): an index into second_values_v for each first value, and the positions
        where an index was repeated.
    """
    first_np = len(first_values_v)
    second_np = len(second_values_v)
    indices_v = []
    duplicates_v = []  # location of any duplicated indices
    last_i = 0  # (re)start here
    for first_i in range(first_np):
        first_time = first_values_v[first_i]
        idx = last_i
        while idx < second_np - 1:  # ensure we never return an index > second_np
            second_time = second_values_v[idx]
            if second_time >= first_time:
                break
            idx += 1  # move along
        if last_i and last_i == idx:
            duplicates_v.append(
                first_i
            )  # this value in the first has a duplicate index from the second
        last_i = idx  # restart search here
        indices_v.append(idx)
    return indices_v, duplicates_v


def interp1d(
    first_epoch_time_s_v: NDArray,
    data_v: NDArray,
    second_epoch_time_s_v: NDArray,
    kind: str = "linear",
) -> NDArray:
    """Interpolates data_v, sampled at first_epoch_time_s_v, onto second_epoch_time_s_v.

    Both time arrays must increase monotonically. Where second_epoch_time_s_v goes beyond the first,
    the nearest data value is used.

    Args:
        first_epoch_time_s_v: The data's times.
        data_v: The data.
        second_epoch_time_s_v: The times wanted.
        kind: scipy.interpolate.interp1d's kind.

    Returns:
        The data at second_epoch_time_s_v.
    """
    # add 'nearest' data item to the ends of data and first_epoch_time_s_v
    if second_epoch_time_s_v[0] < first_epoch_time_s_v[0]:
        # Copy the first value below the interpolation range
        data_v = np.append(np.array([data_v[0]]), data_v)
        first_epoch_time_s_v = np.append(
            np.array([second_epoch_time_s_v[0]]), first_epoch_time_s_v
        )

    if second_epoch_time_s_v[-1] > first_epoch_time_s_v[-1]:
        # Copy the last value above the interpolation range
        data_v = np.append(data_v, np.array([data_v[-1]]))
        first_epoch_time_s_v = np.append(
            first_epoch_time_s_v, np.array([second_epoch_time_s_v[-1]])
        )

    interp_data_v = scipy.interpolate.interp1d(first_epoch_time_s_v, data_v, kind=kind)(
        second_epoch_time_s_v
    )
    return interp_data_v


def invert_sparton_correction(
    corrected_angle_degrees_v: NDArray,
    prc_degrees_v: NDArray,
    coef0: float,
    coef1: float,
    coef2: float,
    coef3: float,
) -> NDArray:
    """Recovers the compass's measured angles from Sparton-corrected ones (Newton-Raphson).

    Args:
        corrected_angle_degrees_v: The corrected angles (pitch or roll).
        prc_degrees_v: The other corrected angles (roll or pitch).
        coef0: Correction coefficient 0 (for the angle being inverted).
        coef1: Correction coefficient 1.
        coef2: Correction coefficient 2.
        coef3: Correction coefficient 3.

    Returns:
        The measured angles (degrees).
    """
    # Newton-Raphson on our pitch/roll eqn
    corrected_angle_radians_v = np.radians(corrected_angle_degrees_v)
    prc_radians_v = np.radians(prc_degrees_v)
    const = coef0 + coef3 * np.sin(prc_radians_v) - corrected_angle_radians_v
    measured = corrected_angle_radians_v  # this is a good starting guess
    threshold = math.radians(0.001)  # compute to the nearest 1/100th of a degree
    diff = np.array([1.0])  # at least one loop
    while max(abs(diff)) > threshold:
        # derivative of our correction eqn
        diff = (const + coef1 * measured + coef2 * np.sin(measured)) / (
            coef1 + coef2 * np.cos(measured)
        )
        measured = measured - diff
    return np.degrees(measured)


# TODO rename this function oxygen_solubility_air?  and the doc on the nc variable
def compute_oxygen_saturation(
    temp_cor_v: NDArray, salin_cor_v: NDArray | float
) -> tuple[NDArray, NDArray, NDArray]:
    """Computes (max) oxygen saturation (solubility, uM/L) at standard air and pressure (1013hPa).

    For fresh and seawater at the given temperature and salinity. Garcia and Gordon, 'Oxygen solubility
    in seawater: Better fitting equations', Limnol. Oceanogr. 37(6), 1992 1307-1312, Equation (8) page 1310.

    Args:
        temp_cor_v: Temperature (degrees C).
        salin_cor_v: Salinity (PSU).

    Returns:
        (oxygen_sat_seawater_um_kg_v, oxygen_sat_fresh_water_um_kg_v, oxygen_sat_salinity_adjustment_v):
        the solubility in seawater and in fresh water, and their ratio (a scale factor).
    """
    # Constants for calculation of Oxygen saturation,
    # which depends on temperature and salinity only

    # Note: Argo uses the Benson and Krause constants (first column, Table 1)
    # SBE43 documentation also uses the Benson and Krause constants.
    # Only Aanderaa uses the 'combined fit' constants.
    # if False:
    #     # 'combined fit'
    #     A = [2.00856, 3.22400, 3.99063, 4.80299, 0.978188, 1.71096]
    #     B = [6.24097e-3, 6.93498e-3, 6.90358e-3, 4.29155e-3]
    #     C0 = -3.11680e-7
    #     # Utils.compute_oxygen_saturation(array([10]),array([35])) # = [array([ 440.40191284]), array([ 352.59215692]), array([ 1.24904058])]
    # else:

    # Benson & Krause constants, which Argo prefers, and which Garcia and Gordon recommend (last para)
    A = [2.009070, 3.220140, 4.050100, 4.944570, -0.256847, 3.887670]
    B = [-6.24523e-3, -7.37614e-3, -1.0341e-2, -8.17083e-3]
    C0 = -4.88682e-7
    # 282.0149 is 6.318*44.6596, where 6.318 is the check value in G&G
    # Utils.compute_oxygen_saturation(array([10.0]), array([35.0])) # = [array([ 282.01498073]), array([ 352.75484586]), array([ 0.79946451])]

    A.reverse()  # fliplr()
    B.reverse()  # fliplr()

    Kelvin_offset = 273.15  # for 0 deg C

    with np.errstate(invalid="ignore"):
        temp_cor_K_scaled_v = np.log(
            ((Kelvin_offset + 25.0) - temp_cor_v) / (Kelvin_offset + temp_cor_v)
        )

    oxygen_sat_fresh_water_v = np.exp(np.polyval(A, temp_cor_K_scaled_v))
    # [ml/L] based only on temperature
    oxygen_sat_salinity_adjustment_v = np.exp(
        salin_cor_v * np.polyval(B, temp_cor_K_scaled_v)
        + C0 * salin_cor_v * salin_cor_v
    )  # adjustment factor
    oxygen_sat_seawater_v = (
        oxygen_sat_salinity_adjustment_v * oxygen_sat_fresh_water_v
    )  # [ml/L]

    # NOTE: SBE43 corrections use 44.6596, which is the real gas constant.
    # Aanderaa used 44.6145, the ideal gas constant, (as shown in several of their older manuals)
    # but have gone to the real constant as of 11/2013.
    # Thierry et. al, 2011 report: The value of 44.6596 is derived from the molar volume of the oxygen gas,
    # 22.3916 L/mole, at standard temperature and pressure (0C, 1 atmosphere; e.g., Garcia and Gordon, 1992).
    # so 1/22.3916 = 0.446596 M/L
    o2_molar_mass = 44.6596
    #  uM/L of oxygen at standard pressure and temperature
    # relative_sat_v = measured_molar_oxygen_concentration_v/oxygen_sat_v * 100 # relative O2 saturation (percent)
    return (
        oxygen_sat_seawater_v * o2_molar_mass,  # uM/L
        oxygen_sat_fresh_water_v * o2_molar_mass,  # uM/L
        oxygen_sat_salinity_adjustment_v,
    )  # scale factor


def nan_helper(
    y: NDArray,
) -> tuple[NDArray[np.bool_], Callable[[NDArray[np.bool_]], NDArray[np.intp]]]:
    """Helper to handle indices and logical indices of NaNs.

    Example:
        >>> # linear interpolation of NaNs
        >>> nans, x= nan_helper(y)
        >>> y[nans]= np.interp(x(nans), x(~nans), y[~nans])

    Args:
        y: 1d numpy array with possible NaNs.

    Returns:
        (nans, index): the logical indices of the NaNs, and a function, indices = index(logical_indices),
        converting logical indices to 'equivalent' indices.
    """
    return np.isnan(y), lambda z: z.nonzero()[0]


def basestation_cmp_function(a: pathlib.Path, b: pathlib.Path) -> Literal[-1, 0, 1]:
    """Compares two archived input files for a most-recent-first sort.

    Uses the basestation's backup naming for input files (cmdfile.<dive> or cmdfile.<dive>.<counter>);
    the names must have at least the dive suffix.

    Args:
        a: A backup file.
        b: Another.

    Returns:
        -1 if a is more recent, 0 if the same, 1 if b is.
    """

    def find_dive_counter(file_name: pathlib.Path) -> int:
        """A backup file's sort key: dive * 1000 + counter, from base.XXX or base.XXX.YYY.

        Args:
            file_name: The backup file.

        Returns:
            The key (0 for a name with no dive suffix).
        """
        base = file_name.name
        splits = base.split(".")
        if len(splits) >= 2 and splits[-1].isdigit() and splits[-2].isdigit():
            return (int(splits[-2]) * 1000) + int(splits[-1])
        elif splits[-1].isdigit():
            return int(splits[-1]) * 1000
        else:
            # Note - should never get here as the root file is handled at the outter call
            return 0

    a_key = find_dive_counter(a)
    b_key = find_dive_counter(b)

    if a_key > b_key:
        return -1
    elif a_key < b_key:
        return 1
    else:
        return 0


def find_recent_basestation_file(
    mission_dir: pathlib.Path, root_name: str, root_first: bool = False
) -> pathlib.Path | None:
    """Finds the most recent input file, using the basestation's backup file naming.

    Args:
        mission_dir: The directory to search.
        root_name: The file's root name, e.g. cmdfile.
        root_first: Prefer the root file itself when it exists; if False, the newest backup is preferred
            and the root file is the fallback.

    Returns:
        The file, or None.
    """

    def find_root(mission_dir: pathlib.Path, root_name: str) -> pathlib.Path | None:
        file_name = mission_dir / root_name
        if file_name.exists():
            return file_name
        else:
            return None

    if root_first:
        ret_val = find_root(mission_dir, root_name)
        if ret_val is not None:
            return ret_val

    files = []
    for glob_expr in ("%s.[0-9]*" % root_name, "%s.[0-9]*.[0-9]*" % root_name):
        for match in mission_dir.glob(glob_expr):
            files.append(match)

    if files:
        files = unique(files)
        files = sorted(files, key=functools.cmp_to_key(basestation_cmp_function))
        # print("Sorted")
        # for ii in files:
        #     print(ii)
        return files[0]

    if not root_first:
        return find_root(mission_dir, root_name)
    else:
        return None


def fix_gps_rollover(struct_time: time.struct_time) -> time.struct_time:
    """Fixes time stamps set from GPS units with the epoch rollover bug.

    Args:
        struct_time: The time stamp.

    Returns:
        The time, moved on 1024 weeks if it fell in 1999-2001; otherwise unchanged.
    """
    if struct_time.tm_year >= 1999 and struct_time.tm_year <= 2001:
        # A struct_time is a tuple, so it can't be the lone % argument (TypeError until 2026-11)
        log_warning(
            f"GPS Rollover found ({time.strftime('%Y-%m-%d %H:%M:%S', struct_time)})",
            alert="GPSROLLOVER",
            max_count=5,
        )
        # timegm, not mktime: the stamp is UTC and gmtime converts back as UTC (mktime only
        # matched under TZ=UTC)
        struct_time = time.gmtime(calendar.timegm(struct_time) + 619315200)  # 1024*7*86400
    return struct_time


def density(
    salinity: NDArray,
    temperature: NDArray,
    pressure: NDArray,
    longitude: NDArray | float,
    latitude: NDArray | float,
) -> NDArray:
    """Computes density using the gsw toolbox.

    Args:
        salinity: Practical salinity.
        temperature: In-situ temperature, degC.
        pressure: Pressure, dbar.
        longitude: Longitude, decimal degrees.
        latitude: Latitude, decimal degrees.

    Returns:
        In-situ density at zero pressure, kg/m^3.
    """
    salinity_absolute = gsw.SA_from_SP(salinity, pressure, longitude, latitude)
    dens = gsw.rho_t_exact(
        salinity_absolute,
        temperature,
        np.zeros(salinity_absolute.size).reshape(np.shape(salinity_absolute)),
    )
    return dens


def pdensity(
    salinity: NDArray,
    temperature: NDArray,
    pressure: NDArray,
    longitude: NDArray | float,
    latitude: NDArray | float,
) -> NDArray:
    """Computes potential density (sigma0 + 1000) using the gsw toolbox.

    Args:
        salinity: Practical salinity.
        temperature: In-situ temperature, degC.
        pressure: Pressure, dbar.
        longitude: Longitude, decimal degrees.
        latitude: Latitude, decimal degrees.

    Returns:
        Potential density, kg/m^3.
    """
    salinity_absolute = gsw.SA_from_SP(salinity, pressure, longitude, latitude)
    cons_temp = gsw.CT_from_t(salinity_absolute, temperature, pressure)
    dens = 1000 + gsw.density.sigma0(salinity_absolute, cons_temp)
    return dens


def ptemp(
    salinity: NDArray,
    temperature: NDArray,
    pressure: NDArray,
    longitude: NDArray | float,
    latitude: NDArray | float,
    pref: float = 0.0,
) -> NDArray:
    """Computes potential temperature using the gsw toolbox.

    Args:
        salinity: Practical salinity.
        temperature: In-situ temperature, degC.
        pressure: Pressure, dbar.
        longitude: Longitude, decimal degrees.
        latitude: Latitude, decimal degrees.
        pref: Reference pressure, dbar.

    Returns:
        Potential temperature, degC.
    """
    salinity_absolute = gsw.SA_from_SP(salinity, pressure, longitude, latitude)
    l_ptemp = gsw.pt_from_t(salinity_absolute, temperature, pressure, pref)
    return l_ptemp


def svel(
    salinity: NDArray,
    temperature: NDArray,
    pressure: NDArray,
    longitude: NDArray | float,
    latitude: NDArray | float,
) -> NDArray:
    """Computes sound velocity using the gsw toolbox.

    Args:
        salinity: Practical salinity.
        temperature: In-situ temperature, degC.
        pressure: Pressure, dbar.
        longitude: Longitude, decimal degrees.
        latitude: Latitude, decimal degrees.

    Returns:
        Sound speed, m/s.
    """
    salinity_absolute = gsw.SA_from_SP(salinity, pressure, longitude, latitude)
    l_svel = gsw.sound_speed(salinity_absolute, temperature, pressure)
    return l_svel


def fp(
    salinity: NDArray, pressure: NDArray, longitude: NDArray | float, latitude: NDArray | float
) -> NDArray:
    """Calulates seawater freezing point using the gsw toolbox.

    Args:
        salinity: Practical salinity.
        pressure: Pressure, dbar.
        longitude: Longitude, decimal degrees.
        latitude: Latitude, decimal degrees.

    Returns:
        Freezing point (in-situ temperature, air-free water), degC.
    """
    salinity_absolute = gsw.SA_from_SP(salinity, pressure, longitude, latitude)
    freeze_pt = gsw.t_freezing(
        salinity_absolute, pressure, np.zeros(len(salinity_absolute))
    )
    return freeze_pt


def parse_time(ts: str, f_gps_rollover: bool = False) -> float:
    """Parse a standard time stamp from file header, returning time in epoch seconds.

    Args:
        ts: The time stamp ("mm dd yy HH MM SS[.mmm]" or with a separate milliseconds field).
        f_gps_rollover: Apply the GPS epoch rollover fix.

    Returns:
        The time, epoch seconds.
    """
    time_parts = ts.split()
    if int(time_parts[2]) - 100 < 0:
        year_part = int(time_parts[2])
    else:
        year_part = int(time_parts[2]) - 100

    if len(time_parts) >= 7:
        sec_part = time_parts[5]
        dec_sec_part = time_parts[6]
    else:
        sec_parts = time_parts[5].split(".")
        sec_part = sec_parts[0]
        if len(sec_parts) == 2:
            _, dec_sec_part = math.modf(float(time_parts[5]))
        else:
            dec_sec_part = 0.0

    time_string = "%s %s %02d %s %s %s" % (
        time_parts[0],
        time_parts[1],
        year_part,
        time_parts[3],
        time_parts[4],
        sec_part,
    )
    time_struct = time.strptime(time_string, "%m %d %y %H %M %S")
    if f_gps_rollover:
        time_struct = fix_gps_rollover(time_struct)
    return time.mktime(time_struct) + (float(dec_sec_part) / 1000.0)


def format_time(t: float) -> str:
    """Formats time for output files.

    Args:
        t: The time, epoch seconds.

    Returns:
        "mm dd yy HH MM SS mmm" (years since 1900), local time.
    """
    milli, sec = math.modf(t)
    st = time.localtime(sec)

    # year_part = st.tm_year - 1900

    time_string = "%d %d %d %d %d %d %d" % (
        st.tm_mon,
        st.tm_mday,
        st.tm_year - 1900,
        st.tm_hour,
        st.tm_min,
        st.tm_sec,
        milli * 1000.0,
    )
    return time_string


RTD = 57.29578  # radians to degrees (180./acos(-1.)) 180./3.14159265
DTR = 0.0174532925  # degrees to radians 3.14159265/180.
METERS_PER_DEG = 111120.0  # 60*METERS_PER_N


def bearing(lat0: float, lon0: float, lat1: float, lon1: float) -> tuple[float, float]:
    """The range and bearing from one position to another.

    Args:
        lat0: Current latitude (decimal degrees).
        lon0: Current longitude.
        lat1: Target latitude.
        lon1: Target longitude.

    Returns:
        (range km, bearing degrees true).
    """
    diff = METERS_PER_DEG * math.cos(lat1 * DTR)
    x = -(lon0 - lon1) * diff
    y = (lat1 - lat0) * METERS_PER_DEG

    rng = math.sqrt(x * x + y * y) / 1000.0

    bear = math.atan2(x, y) * RTD

    if bear > 360.0:
        bear = math.fmod(bear, 360.0)
    if bear < 0.0:
        bear = math.fmod(bear, 360.0) + 360.0

    return (rng, bear)


def synthesize_lat_lon(
    lat: float, lon: float, bear: float, rng: float
) -> tuple[float, float]:
    """A position at a given bearing and range from another.

    Args:
        lat: Starting latitude (decimal degrees).
        lon: Starting longitude.
        bear: Bearing to the new position (degrees).
        rng: Distance to the new position (m).

    Returns:
        (lat, lon) of the new position, decimal degrees.
    """
    range_deg = rng / METERS_PER_DEG

    # convert nav bear to polar radians
    head_rad = (360.0 + 90.0) - bear
    if head_rad > 360.0:
        head_rad -= 360.0

    head_rad /= RTD  # radians

    deg = lat + math.sin(head_rad) * range_deg
    if deg > 90.0:
        deg -= 90.0  # over the North Pole
    elif deg < -90.0:
        deg += 90.0  # over the South poll
    newlat = deg

    # adjust longitude distance according to latitude
    deg = lon + math.cos(head_rad) * range_deg / math.cos(deg * DTR)
    # make mod 180
    if deg > 180.0:
        deg -= 360.0  # around the world from Greenwich W, so make E
    elif deg < -180.0:
        deg += 360.0  # around the world from Greenwich E, so make W
    newlon = deg

    return (newlat, newlon)


def average_position(
    gps_a_lat: float, gps_a_lon: float, gps_b_lat: float, gps_b_lon: float
) -> tuple[float, float]:
    """The midpoint of two positions, along the great circle route.

    Args:
        gps_a_lat: First latitude (decimal degrees).
        gps_a_lon: First longitude.
        gps_b_lat: Second latitude.
        gps_b_lon: Second longitude.

    Returns:
        (lat, lon) of the midpoint.
    """
    gps_a_lat_rad = math.radians(gps_a_lat)
    gps_a_lon_rad = math.radians(gps_a_lon)
    gps_b_lat_rad = math.radians(gps_b_lat)
    delta_lon_rad = math.radians(gps_b_lon - gps_a_lon)

    b_x = math.cos(gps_b_lat_rad) * math.cos(delta_lon_rad)
    b_y = math.cos(gps_b_lat_rad) * math.sin(delta_lon_rad)

    gps_mean_lat = math.atan2(
        math.sin(gps_a_lat_rad) + math.sin(gps_b_lat_rad),
        math.sqrt(
            (math.cos(gps_a_lat_rad) + b_x) * (math.cos(gps_a_lat_rad) + b_x)
            + (b_y * b_y)
        ),
    )
    gps_mean_lon = gps_a_lon_rad + math.atan2(b_y, math.cos(gps_a_lat_rad) + b_x)

    return (math.degrees(gps_mean_lat), math.degrees(gps_mean_lon))


def loadmodule(pathname: str | pathlib.Path) -> types.ModuleType | None:
    """Loads a module from a file (once - a second call returns the loaded module).

    Args:
        pathname: Full path to the module.

    Returns:
        The module, or None on error (logged).
    """
    # Fast path: see if the module has already been imported.
    pathname = pathlib.Path(pathname)
    directory = str(pathname.parent)  # sys.path holds strs
    name = pathname.stem

    try:
        return sys.modules[name]
    except Exception:
        pass

    if not pathname.exists():
        log_error(f"Module {pathname} does not exist - skipping")
        return None

    if directory not in sys.path:
        sys.path.append(directory)

    # If any of the following calls raises an exception,
    # there's a problem we can't handle -- let the caller handle it.
    try:
        spec = importlib.util.spec_from_file_location(name, pathname)
        if spec is None:
            log_error(f"Error loading {pathname}")
            return None
        mod = importlib.util.module_from_spec(spec)
        # if mod is None:
        #    log_error(f"Error loading {pathname}")
        #    return None
        sys.modules[name] = mod
        if spec.loader is None:
            log_error(f"Error loading {pathname}")
            return None
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        log_error(f"Error loading {pathname}", "exc")
        log_info("No module loaded")
    return None


def call_mismatch(func: Callable[..., object], n_positional: int, keywords: Iterable[str]) -> str | None:
    """Why a call to func wouldn't bind - for checking an extension hook before calling it.

    Checks only that the arguments fit the signature (count, names, required ones), not their types.

    Args:
        func: The function about to be called.
        n_positional: The number of positional arguments the call passes.
        keywords: The keyword argument names the call passes.

    Returns:
        None when the call would bind, else the reason (e.g. "got an unexpected keyword argument 'session'").
    """
    try:
        # FORWARDREF: annotations aren't evaluated (an extension's TYPE_CHECKING-only imports aren't defined)
        sig = inspect.signature(func, annotation_format=annotationlib.Format.FORWARDREF)
    except (TypeError, ValueError) as exc:
        return f"no signature ({exc})"
    try:
        sig.bind(*([None] * n_positional), **dict.fromkeys(keywords))
    except TypeError as exc:
        return str(exc)
    return None


def mission_database_filename(base_opts: BaseOpts.BaseOptions) -> pathlib.Path | None:
    """The mission's database file name.

    Args:
        base_opts: Command-line options (mission_dir, instrument_id).

    Returns:
        mission_dir/sgNNN.db, or None if mission_dir or instrument_id isn't set.
    """
    if not base_opts.mission_dir:
        log_error("mission_dir is not set")
        return None
    if not base_opts.instrument_id:
        log_error("instrument_id is not set")
        return None

    return base_opts.mission_dir / f"sg{base_opts.instrument_id:03d}.db"


def open_mission_database(
    base_opts: BaseOpts.BaseOptions, ro: bool = False
) -> sqlite3.Connection | None:
    """Opens the mission's sqlite database, creating it if it doesn't exist.

    Args:
        base_opts: The options (mission_dir, instrument_id).
        ro: Open read-only.

    Returns:
        The connection, or None if it can't be opened (logged).
    """
    import BaseDB

    db = mission_database_filename(base_opts)
    if db is None:
        return None

    if not db.exists():
        try:
            log_info(f"{db} does not exist - creating")
            BaseDB.createDB(base_opts)

            try:
                db.chmod(
                    stat.S_IRUSR
                    | stat.S_IWUSR
                    | stat.S_IRGRP
                    | stat.S_IWGRP
                    | stat.S_IROTH,
                )
            except Exception:
                log_error(f"Unable to change mode of {db}", "exc")

            # BaseDB.prepCallsChangesFiles(base_opts, dbfile=db)
            # BaseDB.prepDivesGC(base_opts, dbfile=db)
        except Exception as e:
            log_error(f"error creating DB: {e}")
            return None

    if ro:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        # logDB(f"utils open (ro)")
    else:
        conn = sqlite3.connect(db)
        # logDB(f"utils open")
        # conn.isolation_level = None

    conn.cursor().execute("PRAGMA busy_timeout=200;")

    return conn


def dive_var_trend(
    base_opts: BaseOpts.BaseOptions, dive_col: NDArray, y_col: NDArray
) -> tuple[float, float]:
    """Get the trend (dive over dive slope) of a dive variable.

    Args:
        base_opts: Command-line options (mission_trends_dives_back).
        dive_col: The dive numbers.
        y_col: The variable, per dive.

    Returns:
        (slope, intercept) of a line fit over the last dives.
    """
    p_dives_back = (
        base_opts.mission_trends_dives_back
        if dive_col[-1] >= base_opts.mission_trends_dives_back
        else dive_col[-1]
    )

    with warnings.catch_warnings():
        # For very small number of dives, we get
        # RankWarning: Polyfit may be poorly conditioned
        warnings.simplefilter("ignore", np.exceptions.RankWarning)  # noqa: NPY201
        m, b = np.polyfit(dive_col[-p_dives_back:], y_col[-p_dives_back:], 1)
    return (m, b)


def estimate_endurance(
    base_opts: BaseOpts.BaseOptions,
    dive_col: NDArray,
    gauge_col: NDArray,
    dive_times: NDArray,
    dive_end: NDArray,
) -> tuple[float, float, str]:
    """Estimate endurace from normalized remaining battery capacity.

    Args:
        base_opts: Command-line options (mission_energy_dives_back, mission_energy_reserve_percent).
        dive_col: The dive numbers.
        gauge_col: Remaining battery capacity, percent, per dive.
        dive_times: Each dive's duration, seconds.
        dive_end: Each dive's end time, epoch seconds.

    Returns:
        (dives remaining, days remaining, the estimated end date - "unknown" if it can't be estimated).
    """
    # print(dive_col)

    p_dives_back = (
        base_opts.mission_energy_dives_back
        if dive_col[-1] >= base_opts.mission_energy_dives_back
        else dive_col[-1]
    )
    with warnings.catch_warnings():
        # For very small number of dives, we get
        # RankWarning: Polyfit may be poorly conditioned
        warnings.simplefilter("ignore", np.exceptions.RankWarning)  # noqa: NPY201
        m, b = np.polyfit(dive_col[-p_dives_back:], gauge_col[-p_dives_back:], 1)
    log_info(f"m:{m} b:{b}")
    if np.isnan(m) or np.isnan(b):
        # m/b are NaN when gauge_col has no finite values over the requested
        # dive window - casting that straight to int32 below would raise a
        # RuntimeWarning ("invalid value encountered in cast"); the NaN
        # propagates harmlessly to the isfinite check further down instead.
        lastdive_num = np.nan
    else:
        lastdive_num = np.int32((base_opts.mission_energy_reserve_percent - b) / m)
    dives_remaining = lastdive_num - dive_col[-1]
    secs_remaining = dives_remaining * np.mean(dive_times[-p_dives_back:])
    if secs_remaining > (50 * 3.154e7):
        # Cap to 50 years endurance - extreame values cause strftime to return non-sensical results
        log_warning(
            f"Non-sensical dive time remaining estimate ({secs_remaining:.2f}) - limiting value"
        )
        secs_remaining = 50 * 3.154e7
    if np.isfinite(dive_end[-1] + secs_remaining):
        end_date = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(dive_end[-1] + secs_remaining)
        )
    else:
        # m/b (and therefore everything derived from them) are NaN when
        # gauge_col has no finite values over the requested dive window -
        # e.g. battery capacity stopped being logged partway through a
        # mission. Returning a deliberately unparseable end_date lets the
        # caller's existing `except ValueError` handling around
        # datetime.strptime(end_date, ...) skip this scenario gracefully,
        # the same way it already does for a genuinely malformed date -
        # instead of crashing here in time.gmtime() before ever returning.
        log_warning(
            f"Cannot estimate endurance (m={m}, b={b}) - insufficient/missing "
            "capacity data over the requested dive window"
        )
        end_date = "unknown"
    days_remaining = secs_remaining / (24.0 * 3600.0)

    return (dives_remaining, days_remaining, end_date)


def notifyVis(glider: int, topic: str, body: str) -> None:
    """Notifies the running vis.py processes of an event, through their zmq sockets in /tmp.

    Args:
        glider: The glider's number.
        topic: The event, e.g. "urls".
        body: The message.
    """
    p = pathlib.Path("/tmp")
    topic = f"{glider:03d}-{topic}"
    ctx = zmq.Context()
    for f in p.glob("sanic-*-notify.ipc"):
        socket = ctx.socket(zmq.PUSH)
        socket.connect(f"ipc://{f}")
        socket.SNDTIMEO = 5000
        socket.setsockopt(zmq.SNDTIMEO, 5000)
        socket.setsockopt(zmq.LINGER, 4000)  # this is the important one
        log_info(f"notifying {f}:{topic}:{body}")
        socket.send_multipart([topic.encode("utf-8"), body.encode("utf-8")])
        socket.close()


async def notifyVisAsync(glider: int, topic: str, body: str) -> None:
    """notifyVis, for async callers.

    Args:
        glider: The glider's number.
        topic: The event.
        body: The message.
    """
    p = anyio.Path("/tmp")
    topic = f"{glider:03d}-{topic}"
    ctx = zmq.asyncio.Context()
    async for f in p.glob("sanic-*-notify.ipc"):
        print(f"sending {topic} {f}")
        socket = ctx.socket(zmq.PUSH)
        socket.connect(f"ipc://{f}")
        socket.SNDTIMEO = 200
        socket.setsockopt(zmq.SNDTIMEO, 200)
        socket.setsockopt(zmq.LINGER, 0)  # this is the important one
        await socket.send_multipart([topic.encode("utf-8"), body.encode("utf-8")])
        socket.close()


def cleanupZombieVisSockets() -> None:
    """Removes the /tmp sockets of vis.py processes that are no longer running."""
    p = pathlib.Path("/tmp")
    running_pids = []
    for f in p.glob("sanic-*-*.ipc"):
        pid = int(f.name.split("-")[1])
        if pid not in running_pids:
            if not check_for_pid(pid):
                try:
                    f.unlink()
                    print(f"removed {f}")
                except Exception as e:
                    print(f"error removing {f}: {e}")
            else:
                print(f"{f} still attached to running PID")
                running_pids.append(pid)


def logDB(msg: str) -> None:
    """Debug logging for database access - off.

    Args:
        msg: The message.
    """
    # f = open("/home/seaglider/home/db.log", "a")
    # f.write(f"{time.time()} {msg}\n")
    # f.close()


async def readResponseStackFile(
    name: str | pathlib.Path, keys: list[str]
) -> list[dict[str, str | list[str]]]:
    """Reads a glider response-stack file (targets, science): one entry per line, name then key=value pairs.

    Args:
        name: The file.
        keys: The keys to keep.

    Returns:
        One dict per entry ("name" and the kept keys); empty if there's no file.
    """
    if not await aiofiles.os.path.exists(name):
        return []

    async with aiofiles.open(name, "r") as file:
        a = []
        async for line in file:
            if line[0] == "/":
                continue

            split = line.split()
            if len(split) < 2:
                continue

            d = {"name": split[0]}
            for pair in split[1:]:
                try:
                    name, value = pair.split("=")
                except ValueError:
                    continue

                if name in keys:
                    d.update({name: value})

            a.append(d)

        return a


async def readTargetsFile(name: str) -> list[dict[str, str | list[str]]]:
    """Reads a targets file (see readResponseStackFile).

    Args:
        name: The file.

    Returns:
        One dict per target; empty if there's no file.
    """
    return await readResponseStackFile(
        name,
        [
            "lat",
            "lon",
            "radius",
            "goto",
            "escape",
            "depth",
            "finish",
            "timeout",
            "exec",
            "dives",
            "timeout-exec",
            "timeout-goto",
            "fence-lat",
            "fence-lon",
            "fence-radius",
            "fence-exec",
            "fence-goto",
            "head",
        ],
    )


async def readScienceFile(name: str | pathlib.Path) -> list[dict[str, str | list[str]]]:
    """Reads a science file (see readResponseStackFile).

    Args:
        name: The file.

    Returns:
        One dict per science entry; empty if there's no file.
    """
    d = await readResponseStackFile(
        name,
        [
            "sensors",
            "gc",
            "seconds",
            "profiles",
            "dives",
            "batch",
            "pressure",
            "compass",
            "timeout",
        ],
    )
    for b in d:
        for k in ["sensors", "profiles", "dives"]:
            if k in b:
                if "," in b[k]:
                    b[k] = b[k].split(",")  # ty: ignore
                else:
                    b[k] = list(b[k])

    return d


whole_mission_cfg_sections = ("profile", "timeseries")


def whole_mission_cfg(
    cfg_file: pathlib.Path, meta_data_d: dict[str, Any]
) -> tuple[dict[str, str | bool], dict[str, str | bool]]:
    """Loads a yaml config file for modifying the contents of a whole mission netcdf file.

    Args:
        cfg_file: Fully qualified path to a config file
        meta_data_d: current meta data dictionry

    Returns:
        profile and timeseries config dictionaries.
    """
    if cfg_file is None:
        return ({}, {})

    # Imported here: WholeMissionModel imports Utils
    import WholeMissionModel

    settings, warnings, problems = WholeMissionModel.check_file(cfg_file, meta_data_d)
    # The file is read once per whole-mission product (profile, timeseries, parquet):
    # each message is logged every time, but alerted only once
    alerted = log_alerts().get(WholeMissionModel.ALERT, [])
    for warning in warnings:
        alert = None if f"WARNING: {warning}" in alerted else WholeMissionModel.ALERT
        log_warning(warning, alert=alert)
    for problem in problems:
        message = f"{problem} - ignoring contents"
        alert = None if f"ERROR: {message}" in alerted else WholeMissionModel.ALERT
        log_error(message, alert=alert)
    if settings is None:
        return ({}, {})
    return (settings["profile"], settings["timeseries"])


def dump_mission_cfg(stream: typing.TextIO, meta_data_d: dict[str, Any]) -> None:
    """Dumps a sample config file the output stream (typically stdout).

    Args:
        stream: io stream to write output to
        meta_data_d: current meta data dictionry
    """
    for section in whole_mission_cfg_sections:
        stream.write(f"{section}:\n")
        for k, v in meta_data_d.items():
            stream.write(f"#  {k}:{v.include_in_mission_profile}  #default_type:{v.nc_data_type}\n")


def strip_vars(
    dsi: netCDF4.Dataset, dso: netCDF4.Dataset, strip_names: list[str]
) -> None:
    """Copies dsi to dso, leaving out the named variables (and dimensions only they use).

    Args:
        dsi: Dataset opened for reading.
        dso: Dataset opened for writing.
        strip_names: Names of the variables not to copy.
    """
    strip_dims = []
    for name, var in dsi.variables.items():
        if name in strip_names:
            for d in var.dimensions:
                strip_dims.append(d)

    # Check for any dims that a shared with non-strip items
    for name, var in dsi.variables.items():
        if name not in strip_names:
            for d in var.dimensions:
                if d in strip_dims:
                    strip_dims.remove(d)

    for name, dimension in dsi.dimensions.items():
        if name not in strip_dims:
            dso.createDimension(name, dimension.size)

    for name, var in dsi.variables.items():
        if name not in strip_names:
            fv = var.getncattr("_FillValue") if "_FillValue" in var.ncattrs() else None
            nc_var = dso.createVariable(
                name,
                var.datatype,
                var.dimensions,
                fill_value=fv,
                compression="zlib",
                complevel=9,
            )
            nc_var[:] = var[:]
            for a in var.ncattrs():
                if a != "_FillValue":
                    nc_var.setncattr(a, var.getncattr(a))

    for a in dsi.ncattrs():
        dso.setncattr(a, dsi.getncattr(a))


class RedirStdout:
    """Context manager for redirecting stdout."""

    def __enter__(self) -> io.StringIO:
        """Starts capturing stdout.

        Returns:
            The capture.
        """
        self._redirected_output = io.StringIO()
        self._prev_stdout = sys.stdout
        sys.stdout = self._redirected_output
        return self._redirected_output

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Restores stdout and rewinds the capture.

        Args:
            exc_type: The exception's type, if the block raised one.
            exc_val: The exception.
            exc_tb: Its traceback.
        """
        sys.stdout = self._prev_stdout
        self._redirected_output.seek(0)


def fix_TC_times(log_f: LogFile.LogFile, eng_f: DataFiles.DataFile) -> None:
    """Fixes the TC (turn controller) data's times in the log file to the eng file's time base.

    Args:
        log_f: The dive's log file (its tc_data is updated).
        eng_f: The dive's eng file.
    """
    try:
        tc_start_time_est = log_f.tc_data["start_time_est"]
        tc_secs = log_f.tc_data["sec"]
        if eng_f.start_ts is None:
            eng_file_start_time = 0
        else:
            eng_file_start_time = time.mktime(eng_f.start_ts)
        elapsed_time_s_v = eng_f.get_col("elaps_t")
        if elapsed_time_s_v is None:
            log_error("Failed to generate updated start_times for TC data - no elaps_t column")
            return
        # First attempt - nearest time
        sg_epoch_time_s_v = eng_file_start_time + elapsed_time_s_v

        log_f.tc_data["start_time"] = sg_epoch_time_s_v[
            np.abs(sg_epoch_time_s_v[:, None] - tc_start_time_est).argmin(axis=0)
        ]
        log_f.tc_data["end_time"] = log_f.tc_data["start_time"] + tc_secs

        # An attempt to match using the compass heading
        # sg_head = eng_f.get_col("head")
        # dhead = float(log_f.data["$MHEAD_RNG_PITCHd_Wd"].split(",")[0])
        # v_mod360 = np.vectorize(mod360)
        # tc_head = v_mod360(np.array(log_f.tc_data["headingErr"]) + dhead)
        # tc_head = np.trunc(tc_head * 10.0) / 10.0
        # window = 120
        # for ii, tt in enumerate(tc_start_time_est):
        #     sg_pts_i = np.logical_and(
        #         sg_epoch_time_s_v <= tt + window, sg_epoch_time_s_v >= tt - window
        #     )
        #     matching_pts_i = np.squeeze(
        #         np.argwhere(np.isclose(sg_head[sg_pts_i], tc_head[ii], atol=1e-03))
        #     )
        #     if matching_pts_i.size != 1:
        #         pdb.set_trace()

    except Exception:
        log_error("Failed to generate updated start_times for TC data", "exc")


class CopyInterp:
    """Interpolation routine that uses the previous known value for the interpolation value.

    Note: assumes x is monotonically increasing
    """

    def __init__(
        self, x: NDArray, y: NDArray, fill_value: tuple[float, float] | None = None
    ) -> None:
        """An interpolator.

        Args:
            x: The sample points (monotonically increasing).
            y: The values.
            fill_value: (below, above) for points outside x, or None to raise on them.

        Raises:
            ValueError: fill_value isn't None or a pair.
        """
        self._y = y
        self._x = x
        self._fill_value: tuple[float, float] | None = None  # None: raise on points outside x
        if fill_value is None:
            pass
        elif (
            isinstance(fill_value, collections.abc.Collection) and len(fill_value) == 2
        ):
            self._fill_value = fill_value
        else:
            raise ValueError("fill_value must be None or valid Collection of len 2")

    def __call__(self, new_x: NDArray) -> NDArray:
        """The value at each new point: the last sample at or before it (fill_value outside the range).

        Args:
            new_x: The points.

        Returns:
            The values, one per point (NaN for a point that matches no sample, e.g. a NaN).

        Raises:
            ValueError: A point is outside the samples and there's no fill_value.
        """
        new_y = []
        for val in new_x:
            if val < self._x[0] or val > self._x[-1]:
                if self._fill_value is None:
                    raise ValueError(f"{val} is outside the interpolation range and there's no fill_value")
                new_y.append(self._fill_value[0] if val < self._x[0] else self._fill_value[1])
            elif val == self._x[-1]:
                new_y.append(self._y[-1])  # the last sample (the loop below stops short of it)
            else:
                for jj in range(len(self._x) - 1):
                    if self._x[jj] <= val < self._x[jj + 1]:
                        new_y.append(self._y[jj])
                        break
                else:
                    new_y.append(np.nan)  # one value per point, whatever happens
        return np.array(new_y)


#
# Parquet support
#


def setup_parquet_directory(base_opts: BaseOpts.BaseOptions) -> int:
    """Ensures parquet is set in base_opts and creates it if needed.

    Args:
        base_opts: Command-line options (parquet_directory, mission_dir).

    Returns:
        0 for success
        1 for failure
    """
    if not hasattr(base_opts, "parquet_directory") or not base_opts.parquet_directory:
        base_opts.parquet_directory = base_opts.mission_dir / "parquet"

    if not base_opts.parquet_directory.exists():
        try:
            base_opts.parquet_directory.mkdir()
            # Ensure that MoveData can move it as pilot if not run as the glider account
            base_opts.parquet_directory.chmod(0o775)
            # os.chmod(
            #     base_opts.parquet_directory,
            #     stat.S_IRUSR
            #     | stat.S_IWUSR
            #     | stat.S_IXUSR
            #     | stat.S_IRGRP
            #     | stat.S_IXGRP
            #     | stat.S_IWGRP
            #     | stat.S_IROTH
            #     | stat.S_IXOTH,
            # )
        except Exception:
            log_error(f"Could not create {base_opts.parquet_directory}", "exc")
            return 1
    return 0


# def generate_parquet_schema(
#     pq_dir: pathlib.Path, pq_root, promote_options="permissive"
# ):
#     if not pq_dir.exists():
#         log_error(f"{pq_dir} does not exist - cannot generate dataframe")
#         return None
#     schemas = []
#     try:
#         for ff in list(pq_dir.glob(f"*{pq_root}.parquet")):
#             schema = pq.read_schema(ff)
#             schemas.append(schema)
#         merged_schema = pa.unify_schemas(schemas, promote_options=promote_options)
#     except Exception:
#         log_error(
#             f"Problem generation schema from parquet files in dir:{pq_dir} root{pq_root}",
#             "exc",
#         )
#         return None
#     return merged_schema


class PandasCollection:
    """A class to manage a list of Pandas DataFrames."""

    def __init__(self, dataframes: dict[str, pd.DataFrame]) -> None:
        """Initializes the PandasCollection with a dict of Pandas DataFrames with dimensions as keys.

        Args:
            dataframes: Dict of Pandas DataFrames

        Raises:
            TypeError: An element of dataframes isn't a DataFrame.
        """
        if not all(isinstance(df, pd.DataFrame) for _, df in dataframes.items()):
            raise TypeError("All elements in 'dataframes' must be Pandas DataFrames.")
        self.dataframes: dict[str, pd.DataFrame] = dataframes

    def __contains__(self, item: str) -> bool:
        """Implements the 'in' operator.

        Args:
            item: A column name.

        Returns:
            True if any dataframe has the column.
        """
        return any(item in pl_df.columns for _, pl_df in self.dataframes.items())

    def __bool__(self) -> bool:
        """Whether the collection holds any dataframes.

        Returns:
            True if it holds at least one.
        """
        return bool(self.dataframes)

    def find_first_col(self, col: str) -> pd.DataFrame | None:
        """Find the first dataframe the contains the column.

        Args:
            col: The column name.

        Returns:
            The dataframe, or None if none has it.
        """
        for _, df in self.dataframes.items():
            if col in df:
                return df
        else:
            return None

    def find_all_cols(self, col: str) -> dict[str, pd.DataFrame]:
        """Find all the dataframes the contains the column, returing a dict of dimname/columns.

        Args:
            col: The column name.

        Returns:
            Dimension name -> dataframe, for those with the column (empty if none).
        """
        results = {}
        for dimname, df in self.dataframes.items():
            if col in df:
                results[dimname] = df
        return results

    def find_dive_rows(self, col: str) -> dict[str, pd.DataFrame]:
        """Finds the rows holding a column, when it can be on different dimensions in different dives.

        An instrument can move between loggers during a mission, and its variables change dimension with it.

        Args:
            col: The column name.

        Returns:
            Dimension name -> dataframe, as find_all_cols. With more than one, each has only the dives with
            values of col there (for a dive with values in several, the one with most of them; logged).
        """
        frames = self.find_all_cols(col)
        if len(frames) < 2:
            return frames
        counts = pd.DataFrame(
            {dim: df[col].notna().groupby(df["trajectory"]).sum() for dim, df in frames.items()}
        ).fillna(0)
        counts = counts[counts.max(axis=1) > 0]
        if counts.empty:
            dim = next(iter(frames))
            return {dim: frames[dim]}
        several = counts.index[(counts > 0).sum(axis=1) > 1].tolist()
        if several:
            log_warning(
                f"{col} is on more than one of {', '.join(frames)} in dive(s) {several} - using the one with most values"
            )
        dims = counts.idxmax(axis=1)
        return {
            dim: df[df["trajectory"].isin(dims.index[dims == dim])]
            for dim, df in frames.items()
            if (dims == dim).any()
        }

    @staticmethod
    def time_column(df: pd.DataFrame) -> str | None:
        """Finds the column with the time of each row in a dimension's dataframe.

        A dimension can have several (time, ctd_time, aanderaa4330_results_time), and dives can lack some of
        them, so the last one, or any one, won't do.

        Args:
            df: The dataframe.

        Returns:
            The column ending in "time" with the most values (the first of equals), or None if there's none.
        """
        names = [str(col) for col in df.columns if str(col).endswith("time")]
        return max(names, key=lambda name: df[name].notna().sum(), default=None)

    def find_dimension(self, dimension: str) -> pd.DataFrame | None:
        """Find the dataframe for the dimension name.

        Args:
            dimension: The dimension name.

        Returns:
            The dataframe, or None if there's none for it.
        """
        if dimension in self.dataframes:
            return self.dataframes[dimension]
        else:
            return None

    def get_all_dfs(self) -> dict[str, pd.DataFrame]:
        """All the dataframes, by dimension name.

        Returns:
            A copy of the dimension name -> dataframe dict.
        """
        return dict(self.dataframes)


def find_common_dimensions(pq_dir: pathlib.Path) -> dict[str, list[pathlib.Path]]:
    """Groups a parquet directory's files by the dimension in their names (<root>_<dimension>.parquet).

    Args:
        pq_dir: The directory.

    Returns:
        Dimension -> its files, sorted.
    """
    files_by_dimension = collections.defaultdict(list)

    for ff in pq_dir.iterdir():
        # Ignore any garbage in the directory
        with contextlib.suppress(IndexError):
            dimension = ff.name.split("_", 1)[1].split(".")[0]
        files_by_dimension[dimension].append(ff)

    return {k: sorted(v) for k, v in files_by_dimension.items()}


def read_parquet_pd(
    pq_dir: pathlib.Path, expected_schema: pa.lib.Schema | None = None
) -> PandasCollection | None:
    """Reads a parquet directory into one dataframe per dimension.

    Args:
        pq_dir: The directory.
        expected_schema: Columns to include even if no file has them, or None.

    Returns:
        The dataframes, or None if the directory doesn't exist or can't be read (logged).
    """
    pd_dfs = {}
    if not pq_dir.exists():
        print(f"{pq_dir} does not exist - cannot generate dataframe")
        return None
    # TODO - May need to check for file permissions here
    try:
        for dimension, file_list in find_common_dimensions(pq_dir).items():
            # The merging of the schemas is to make sure any columns in any file are
            # included in the resulting data frame
            promote_options = "permissive"
            schemas: list[pa.lib.Schema] = []
            if expected_schema is not None:
                schemas.append(expected_schema)
            try:
                for ff in file_list:
                    schema = pq.read_schema(ff)
                    schemas.append(schema)
                    merged_schema = pa.unify_schemas(
                        schemas, promote_options=promote_options
                    )
            except Exception:
                log_error(
                    f"Problem generation schema from parquet files in dir:{pq_dir} root:{dimension}",
                    "exc",
                )
                continue
            dataset = pq.ParquetDataset(file_list, schema=merged_schema)
            table = dataset.read()
            pd_dfs[dimension] = table.to_pandas()
        return PandasCollection(pd_dfs)
    except Exception:
        log_error(f"Problem generation dataframe from parquet files in {pq_dir}", "exc")
        return None


def expand_dive_spec(
    base_opts: BaseOpts.BaseOptions,
) -> tuple[list[pathlib.Path], list[int]]:
    """Expands --dive_specs (dive numbers and first:last ranges) into the dives' files.

    Args:
        base_opts: The options (dive_specs, mission_dir).

    Returns:
        (dive files, dive numbers): each dive's p<glider><dive> path (no extension) that has a .log, .eng or
        .nc, and every dive number asked for.
    """
    dive_list: list[pathlib.Path] = []
    expanded_dive_nums: list[int] = []

    if not hasattr(base_opts, "dive_specs") or not len(base_opts.dive_specs):
        return (dive_list, expanded_dive_nums)

    for dive_num in base_opts.dive_specs:
        try:
            strs = dive_num.split(":", 1)
            if len(strs) == 2:
                expanded_dive_nums.extend(list(range(int(strs[0]), int(strs[1]) + 1)))
            else:
                expanded_dive_nums.append(int(dive_num))
        except ValueError as exception:
            log_error(f"Could not parse {dive_num} ({exception}) - skipping")

    for dive_num in expanded_dive_nums:
        # Include only valid dive files
        glob_expr = (
            "p[0-9][0-9][0-9]%04d.log" % dive_num,
            "p[0-9][0-9][0-9]%04d.eng" % dive_num,
            "p[0-9][0-9][0-9]%04d.nc" % dive_num,
            # "p*%s.nc.gz" % dive_num,
        )
        for g in glob_expr:
            for match in base_opts.mission_dir.glob(g):
                log_debug(f"Found dive file {match}")
                # match = match.replace('.nc.gz', '.nc')
                # head, _ = os.path.splitext(os.path.abspath(match))
                # dive_list.append(head)
                dive_list.append(pathlib.Path(match.parent) / match.stem)
    dive_list = sorted(unique(dive_list))
    return (dive_list, expanded_dive_nums)
