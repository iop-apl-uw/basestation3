#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2025, 2026  University of Washington.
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

"""FileMgr.py: contains classes for naming conventions & listing version 65/66 basestation files.

File names here are strs and locations Paths. The functions that build one name from another (.1a., .b.,
.PARTIAL.n, make_uncompressed/make_data) are deliberately string work: their results are compared with other
names, and a trip through pathlib normalizes a name (./x -> x, a//b -> a/b), so a Path-built name can differ
from a str-built one. Don't convert them piecemeal - moving file names to Paths end to end (FileMgr, Base,
Sensors, the extensions) is a task of its own.
"""

import functools
import os
import pathlib
import re
import string
from typing import TYPE_CHECKING

import Utils
from BaseLog import log_debug, log_info

if TYPE_CHECKING:
    from BaseOpts import BaseOptions


# pylint: disable=missing-function-docstring

# regular expressions to verify generic seaglider file with sgid+diveno or just diveno
dive_name_pattern = re.compile(r"\D{2}\d{4}\D*[.].*")
sgid_dive_name_pattern = re.compile(
    r"\D{1,2}\d{7}[.].*"
)  # all p<sgid><dive>.* and ar<sgid><dive>.* files
sgid_name_pattern = re.compile(r"\D*\d{3}[^\d].*[.].*")

# Newer per-sensor network profile files (e.g. p<sgid><dive>.npro_ct.dat,
# p<sgid><dive>.npro_wl.dat) - replaced the single bare .npro file. Plain
# text, already decoded - see BaseNetwork.py's profile-parsing code.
network_profile_pattern = re.compile(r"\.npro(_[a-z]+\.dat)?$")

# These extensions are known to the core basestation processing and are constant
post_proc_extensions = [
    ".log",
    ".cap",
    ".dat",
    ".asc",
    ".eng",
    ".prm",
    ".pdos",
    ".pvt",
    ".pvtst",
    ".nc",
    ".gz",
    ".dn_kkyy",
    ".up_kkyy",
    ".nlog",
    ".npro",
    ".ncdf",
    ".ncf",
]

# These lists may be extended by loggers
pre_proc_glob_list = [
    "sg[0-9][0-9][0-9][0-9][ldkper][nuztg].[xa0-9]??",  # seaglider file fragments,
    "sg[0-9][0-9][0-9][0-9][ldkper][nuztg].[xa0-9]??.PARTIAL.[0-9]",  # seaglider partial file fragments
    "sg[0-9][0-9][0-9][0-9][ldkper][nuztg].[x]",  # seaglider complete files
    "sg0000kl.x",  # seaglider param file
    "st[0-9][0-9][0-9][0-9][ldkp][uztg].[xa0-9]??",  # seaglider selftest file fragments
    "st[0-9][0-9][0-9][0-9][ldkp][uztg].[xa]",
]  # seaglider selftest complete files


int_or_postproc_glob_list = ["sg*", "st*"]

post_proc_glob_list = [
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].??",  # .nc NetCDF files
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].??.??",  # nc.gz NetCDF per-dive compressed files
    "sg*_timeseries.??",
    "sg*_timeseries.??.??",
    "sg*_profile.??",
    "sg*_profile.??.??",
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].???",  # .log .eng ... .bpo .pro
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].????",  # .pdos
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].[0-9][0-9][0-9].????",  # .pdos
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].??_kkyy",  # .up_kkyy .dn_kkyy
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].[0-9][0-9][0-9].????",
    "p[0-9][0-9][0-9][0-9][0-9][0-9][0-9].npro_*.dat",  # per-sensor network profile files (npro_ct, npro_wl, ...)
    "pt[0-9][0-9][0-9][0-9][0-9][0-9][0-9].???",
    "pt[0-9][0-9][0-9][0-9][0-9][0-9][0-9].[0-9][0-9][0-9].????",
    "pt[0-9][0-9][0-9][0-9][0-9][0-9][0-9].?????",
]  # This gets .pvtst files

# Common tables for profile mappings
cast_descr = (("a", "dive"), ("b", "climb"), ("c", "loiter"), ("d", "surface loiter"))
cast_code = {0: "", 1: "a", 2: "b", 3: "c", 4: "d"}

# These lists are built from the installed loggers
logger_prefixes = []

logger_strip_files = []


def logger_init(init_dict: dict[str, dict]) -> None:
    """Updates global structures based on configured loggers.

    Args:
        init_dict: Extension name -> its initialization dictionary.
    """
    for key in list(init_dict.keys()):
        d = init_dict[key]
        if "logger_prefix" in d:
            log_debug(f"{key} prefix is {d['logger_prefix']}")
            logger_prefixes.append(d["logger_prefix"])
            if "strip_files" in d and d["strip_files"]:
                logger_strip_files.append(d["logger_prefix"])
            pre_proc_glob_list.append(
                f"{d['logger_prefix']}[0-9][0-9][0-9][0-9]??.???"
            )  # looks for X00, etc.
            pre_proc_glob_list.append(f"{d['logger_prefix']}[0-9][0-9][0-9][0-9]??.x")
            pre_proc_glob_list.append(
                f"{d['logger_prefix']}[0-9][0-9][0-9][0-9]??.PARTIAL.[0-9]"
            )
            int_or_postproc_glob_list.append(d["logger_prefix"])
            post_proc_glob_list.append(
                f"p{d['logger_prefix']}[0-9][0-9][0-9][0-9][0-9][0-9][0-9][abcd].???"
            )
            post_proc_glob_list.append(
                f"p{d['logger_prefix']}[0-9][0-9][0-9][0-9][0-9][0-9][0-9].log"
            )
            post_proc_glob_list.append(
                f"p{d['logger_prefix']}[0-9][0-9][0-9][0-9][0-9][0-9][0-9].tar"
            )
            post_proc_glob_list.append(
                "p%s[0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9][0-9].log"
                % d["logger_prefix"]
            )
            post_proc_glob_list.append(
                "p%s[0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9][0-9].tar"
                % d["logger_prefix"]
            )


def find_dive_logger_eng_files(
    dive_list: list[pathlib.Path],
    base_opts: BaseOptions,
    instrument_id: int,
    init_dict: dict,
) -> dict[pathlib.Path, list[dict]]:
    """Finds the logger eng files for each dive, by type and in cast order, with their readers.

    Args:
        dive_list: The dives' files (basenames, log or eng files).
        base_opts: The options (mission_dir).
        instrument_id: The glider's id.
        init_dict: Extension name -> its initialization dictionary (logger prefixes and eng file readers).

    Returns:
        Dive file -> one entry per logger with files: its prefix, its eng files by sensor type (cast and
        file name, in dive/loiter/climb/surface order) and its eng file reader.
    """
    logger_eng_readers = {}  # Mapping from logger prefix to eng_file readers

    # Update local lists from loggers
    for key in list(init_dict.keys()):
        d = init_dict[key]
        if "eng_file_reader" in d and "logger_prefix" in d:
            logger_eng_readers[d["logger_prefix"]] = d["eng_file_reader"]

    log_debug(f"logger_eng_readers = {logger_eng_readers}")

    # How eng files are labeled by the logger interface for dive and climb, etc.
    # order is critical here to get dive (a) files before loiter (c) before climb (b) before surface loiter(d)
    c_list = ("", "a", "c", "b", "d")

    # Patterns take a bit to compile so cache in addition to determining if they are needed
    logger_basename_pattern_d: dict[str, tuple[int, int, re.Pattern[str]]] = {}
    loggers_present = []
    for l_prefix in logger_prefixes:
        for c in c_list:
            # [0] is sg# and dive_num
            # [1] is sensor_type, if it exists

            # To avoid excessive and very slow per-dive glob'ing for logger files below
            # look for hints that there may be *any* logger files present at all for this pair of l and c
            # If so, add the pattern, which tells to the dive_list mapping below
            # that it should spend the time to glob and get the individual files in different locations
            # g1 = glob.glob(
            #     r"%s/p%s%03d*%s[_\.]*eng"
            #     % (base_opts.mission_dir, l_prefix, instrument_id, c)
            # )  # any direct logger files for any dive?
            # g2 = glob.glob(
            #     f"{base_opts.mission_dir}/{l_prefix}*{c}"
            # )  # any logger subdirs for any dive?
            g1 = list(
                base_opts.mission_dir.glob(
                    r"p%s%03d*%s[_\.]*eng" % (l_prefix, instrument_id, c)
                )
            )  # any direct logger files for any dive?
            g2 = list(
                base_opts.mission_dir.glob(f"{l_prefix}*{c}")
            )  # any logger subdirs for any dive?
            if len(g1) + len(g2) > 0:
                logger_basename_pattern_d[l_prefix + c] = (
                    len(g1),
                    len(g2),
                    re.compile("p" + l_prefix + r"\d+" + c + "(.+)"),
                )
                loggers_present.append(l_prefix)

    if len(loggers_present) > 0 and len(dive_list) > 1:
        # Give a hint this could take a while
        log_info(
            "Looking for %s logger engfiles for %d dives"
            % (Utils.Oxford_comma(Utils.unique(loggers_present)), len(dive_list))
        )

    # A dictionary mapping dive base names to collections of logger eng files
    logger_eng_files = {}
    for dive_path in dive_list:
        # _, tail = os.path.split(dive_path)
        # d = int(tail[4:8])  # dive number
        d = int(dive_path.name[4:8])
        # Now add on all possible contributions from loggers and add to the list
        # along with the eng file reader
        logger_eng_files[dive_path] = []
        for l_prefix in logger_prefixes:
            typed_files = {}  # {type: [ordered files], ...}
            for c in c_list:
                try:
                    ng1, ng2, logger_basename_pattern = logger_basename_pattern_d[
                        l_prefix + c
                    ]
                except KeyError:
                    continue  # no files or subdirs

                globs = []
                # We know from above that there are files for this logger type
                # Lookup the individual files and organize into groups by type and dive/climb order
                # We call glob.glob for every dive number individually, which is slow but unavoidable
                # since glob doesn't expand directories if you use * in dir names, sigh
                # e.g., <mission_dir/>pctGGGDDDDa[_.]*eng (for different sensors)
                # /home/seagliders/sg099/psc0990022a_depth_depth.eng
                if ng1:
                    globs.append(
                        r"p%s%03d%04d%s[_\.]*eng" % (l_prefix, instrument_id, d, c)
                    )
                # e.g., <mission_dir/>scDDDDa/pscGGGDDDDa[_.]*eng (for different sensors)
                # /home/seagliders/sg099/sc0022a/psc0990022a_depth_depth.eng
                if ng2:
                    globs.append(
                        r"%s%04d%s/p%s%03d%04d%s[_\.]*eng"
                        % (
                            l_prefix,
                            d,
                            c,
                            l_prefix,
                            instrument_id,
                            d,
                            c,
                        )
                    )
                for glob_expr in globs:
                    for logger_eng_filename in base_opts.mission_dir.glob(glob_expr):
                        # log_info("Considering %s" % logger_eng_filename)
                        base = logger_eng_filename.stem  # remove extension
                        base_match = re.match(logger_basename_pattern, base)
                        if base_match:
                            sensor_type = base_match.group(1)
                            sensor_type = sensor_type.split("_")[1]  # extract the type
                        else:
                            sensor_type = l_prefix
                        try:
                            file_list = typed_files[sensor_type]
                        except KeyError:
                            file_list = []
                            typed_files[sensor_type] = file_list
                        if c == "a":
                            cast = 1
                        elif c == "b":
                            cast = 2
                        elif c == "c":
                            cast = 3
                        elif c == "d":
                            cast = 4
                        else:
                            cast = 0
                        file_list.append(
                            {"cast": cast, "file_name": logger_eng_filename}
                        )

            # One entry, per logger
            if len(list(typed_files.keys())) > 0:
                logger_eng_files[dive_path].append(
                    {
                        "logger_prefix": l_prefix,
                        "eng_files": typed_files,
                        "eng_file_reader": logger_eng_readers[l_prefix],
                    }
                )
    log_debug("Logger eng list")
    for k in list(logger_eng_files.keys()):
        log_debug(f"{k}:{logger_eng_files[k]}")

    return logger_eng_files


# Utility functions


def sort_dive(a: str | pathlib.Path, b: str | pathlib.Path) -> int:
    """Compares two files in dive number major order (for functools.cmp_to_key).

    Args:
        a: A file.
        b: Another.

    Returns:
        -1, 0 or 1.
    """
    # Sort on the dive number first
    dive_a = get_dive(a)  # int(pathlib.Path(a).name[2:6])
    dive_b = get_dive(b)  # int(pathlib.Path(b).name[2:6])
    if dive_a > dive_b:
        return 1
    elif dive_a < dive_b:
        return -1
    else:
        # Now, remove the dive number from the name and sort the
        # remaining piece normally

        tmp_divea = pathlib.Path(a).name.replace(str(dive_a), "", 1)
        tmp_diveb = pathlib.Path(b).name.replace(str(dive_b), "", 1)

        return (tmp_divea > tmp_diveb) - (tmp_divea < tmp_diveb)


def sort_fragments(a: str, b: str) -> int:
    """Compares two fragments by counter, then partial count (for functools.cmp_to_key).

    In version 66, fragments are indexed with hexidecimal numbers, with C being
    replaced by a K.

    Args:
        a: A fragment's name.
        b: Another.

    Returns:
        -1 or 1.
    """
    # Sort on the dive number first
    counter_a = get_counter(a)  # int(pathlib.Path(a).name[2:6])
    counter_b = get_counter(b)  # int(pathlib.Path(b).name[2:6])
    if counter_a > counter_b:
        return 1
    elif counter_a < counter_b:
        return -1
    else:
        # Equivelent counters - get partial count
        partial_count_a = get_partial_count(a)
        partial_count_b = get_partial_count(b)
        if partial_count_a > partial_count_b:
            return 1
        else:
            return -1


def get_instrument_id(filename: str | pathlib.Path) -> int:
    """The glider id in a processed file's name (p<sgid>...).

    Args:
        filename: The file.

    Returns:
        The id, or -1.
    """
    name = pathlib.Path(filename).stem
    if name:
        try:
            return int(name[1:4])
        except Exception:
            return -1
    return -1


def get_dive(filename: str | pathlib.Path | None) -> int:
    """Gets the dive number from a glider file's name.

    Args:
        filename: The file (raw <prefix><dive>... or processed p<sgid><dive>...).

    Returns:
        The dive number, or -1.
    """
    if filename is None:
        return -1

    name = pathlib.Path(filename).name
    if name:
        if dive_name_pattern.match(name):
            return int(name[2:6])
        elif sgid_dive_name_pattern.match(name):
            return int(name.lstrip(string.ascii_letters)[3:7])

    return -1


def get_counter(filename: str) -> int:
    """Gets the counter from a fragment file name.

    Args:
        filename: The fragment's name.

    Returns:
        The (hex, C written as K) counter, or -1.
    """
    ext = pathlib.Path(get_non_partial_filename(filename)).suffix
    if ext:
        ext = ext.upper()
        if ext[0:2] == ".X" and len(ext) == 4:
            cnt = ext[2:4]
            cnt = cnt.replace("K", "C")
            return int(cnt, 16)
    return -1


def get_partial_count(filename: str) -> int:
    """Returns the partial file counter (the n of .PARTIAL.n).

    Args:
        filename: The file's name.

    Returns:
        The counter, or 1000 (bigger than any other) if the file isn't a partial.
    """
    if filename.find("PARTIAL") >= 0:
        partial_counter = pathlib.Path(filename).suffix
        return int(partial_counter[1:])
    else:
        # Bigger then any other fragment
        return 1000


def get_non_partial_filename(filename: str) -> str:
    """Returns the root of the file, trimming any PARTIAL.X extensions.

    Args:
        filename: The file's name.

    Returns:
        The name without .PARTIAL.X.
    """
    if filename.find("PARTIAL") >= 0:
        # Stays a str op: the result is compared with other names, and a Path would normalize it
        head, _ = os.path.splitext(filename)  # noqa: PTH122
        head, _ = os.path.splitext(head)  # noqa: PTH122
        return head
    else:
        return filename


def get_non_1a_filename(filename: str) -> str:
    """Returns the root of the file, trimming the internal 1a.

    Args:
        filename: The file's name.

    Returns:
        The name without its .1a.
    """
    if filename.find(".1a.") >= 0:
        return filename.replace(".1a.", ".", 1)
    else:
        return filename


def get_non_bogue_filename(filename: str) -> str:
    """Returns the root of the file, trimming the internal bogue.

    Args:
        filename: The file's name.

    Returns:
        The name without its .b.
    """
    if filename.find(".b.") >= 0:
        return filename.replace(".b.", ".", 1)
    else:
        return filename


def is_complete_xmit(filename: str | pathlib.Path) -> bool:
    """Whether the file is a complete (not fragmented) transmission (.x).

    Args:
        filename: The file.

    Returns:
        True for a .x file.
    """
    return pathlib.Path(filename).suffix.lower() == ".x"


def is_processed_network_log(filename: str | pathlib.Path) -> bool:
    """True if filename is a processed network logfile (p<sgid><dive>.nlog).

    A plain function (not a FileCode method) since network log/profile
    filenames - unlike FileCode's raw-transmission naming - aren't
    fixed-width, and newer per-sensor profile files
    (is_processed_network_profile()) can exceed FileCode's length limit.

    Args:
        filename: The file.

    Returns:
        Whether it's a processed network log.
    """
    name = pathlib.Path(filename)
    return name.name[0:1] == "p" and name.suffix == ".nlog"


def is_processed_network_profile(filename: str | pathlib.Path) -> bool:
    """True if filename is a processed network profile file.

    Covers both the legacy bare .npro file and the newer per-sensor
    p<sgid><dive>.npro_<sensor>.dat files (e.g. .npro_ct.dat, .npro_wl.dat)
    that replaced it - see network_profile_pattern.

    Args:
        filename: The file.

    Returns:
        Whether it's a processed network profile.
    """
    name = pathlib.Path(filename).name
    return name[0:1] == "p" and bool(network_profile_pattern.search(name))


# Classes


class FileCode:
    """The encoding a Seaglider transmitted file's name describes, and the names it converts to.

    Optional: given a BaseLog, may log info, warning, errors, etc.
    """

    # pylint: disable=too-many-public-methods

    def __init__(self, filename: pathlib.Path | str, instrument_id: int) -> None:
        """Parses a file's name.

        Args:
            filename: The file (any .1a., .b. and .PARTIAL.n are noted and taken off).
            instrument_id: The glider's id.

        Raises:
            ValueError: The name is too short or too long to be a transmitted file's.
        """
        if isinstance(filename, pathlib.Path):
            filename = str(filename)

        if len(pathlib.Path(filename).name) < 8:
            raise ValueError(
                "File " + filename + " too short to be a valid file to process"
            )

        if filename != get_non_1a_filename(filename):
            filename = get_non_1a_filename(filename)
            self._1a = True
        else:
            self._1a = False

        if filename != get_non_bogue_filename(filename):
            filename = get_non_bogue_filename(filename)
            self._Bogue = True
        else:
            self._Bogue = False

        self._partial_count = get_partial_count(filename)
        if self._partial_count < 1000:
            self._partial = True
            filename = get_non_partial_filename(filename)
        else:
            self._partial = False

        if len(pathlib.Path(filename).name) > 13:
            raise ValueError(f"File {filename} too long to be a valid file to process")
        self._len = len(pathlib.Path(filename).name)
        self._filename = pathlib.Path(filename).name
        self._full_filename = filename
        self._instrument_id = instrument_id

    def instrument_id(self) -> int:
        """The glider's id.

        Returns:
            The instrument id the FileCode was made with.
        """
        return self._instrument_id

    def full_filename(self) -> str:
        """The file's name as given (without any .1a., .b. or .PARTIAL.n).

        Returns:
            The name, directory part included.
        """
        return self._full_filename

    def base_name(self) -> str:
        """The name's first 8 characters, e.g. sg0042dz.

        Returns:
            Those characters.
        """
        return self._filename[0:8]

    def dive_number(self) -> int:
        """The dive number in the name.

        Returns:
            The dive number.
        """
        return int(self._filename[2:6])

    def up_down(self) -> str:
        """The name's cast/type character (a dive, b climb, ... for loggers).

        Returns:
            That character.
        """
        return self._filename[6:7]

    def logger_prefix(self) -> str:
        """The name's 2-character prefix (sg, st, or a logger's).

        Returns:
            The prefix.
        """
        return self._filename[0:2]

    # The following related to tranmitted file formats
    # All such formats follow the convention described in Seaglider
    # File Format document (version 66 and later)

    # Origin
    def is_seaglider(self) -> bool:  # raw seaglider file
        """Whether this is a raw seaglider file (sg).

        Returns:
            True for a seaglider file.
        """
        return self._filename[0:2] == "sg"

    def is_seaglider_selftest(self) -> bool:  # seaglider self-test
        """Whether this is a seaglider self-test file (st).

        Returns:
            True for a self-test file.
        """
        return self._filename[0:2] == "st"

    def is_logger(self) -> bool:
        """Whether this is a logger's file (its prefix is a configured logger's).

        Returns:
            True for a logger file.
        """
        return self._filename[0:2] in logger_prefixes

    def is_logger_strip_files(self) -> bool:
        """Whether this belongs to a logger whose files are stripped of 1A padding.

        Returns:
            True for such a logger's file.
        """
        return self._filename[0:2] in logger_strip_files

    # File packing/compression
    def is_uncompressed(self) -> bool:
        """Whether the file is packed uncompressed (u).

        Returns:
            True if uncompressed.
        """
        return self._filename[7:8] == "u"

    def is_gzip(self) -> bool:
        """Whether the file is packed with gzip (z).

        Returns:
            True if gzipped.
        """
        return self._filename[7:8] == "z"

    def is_bzip(self) -> bool:
        """Whether the file is packed with bzip (j).

        Returns:
            True if bzipped.
        """
        return self._filename[7:8] == "j"

    def is_tar(self) -> bool:
        """Whether this is a tar file (t).

        Returns:
            True for a tar file.
        """
        return self._filename[7:8] == "t"

    def is_tgz(self) -> bool:
        """Whether this is a gzipped tar file (g).

        Returns:
            True for a gzipped tar file.
        """
        return self._filename[7:8] == "g"

    def is_tjz(self) -> bool:
        """Whether this is a bzipped tar file (b).

        Returns:
            True for a bzipped tar file.
        """
        return self._filename[7:8] == "b"

    def is_logger_payload(self) -> bool:
        """Whether this is a generic logger payload file (p) - not the Seabird ct payload sensor.

        Returns:
            True for a logger payload file.
        """
        return self._filename[7:8] == "p"

    def is_network(self) -> bool:
        """Whether this is a network (compressed binary) file (n).

        Returns:
            True for a network file.
        """
        return self._filename[7:8] == "n"

    # Type of underlying file
    def is_log(self) -> bool:
        """Whether this is a log file (l).

        Returns:
            True for a log file.
        """
        return self._filename[6:7] == "l"

    def is_data(self) -> bool:
        """Whether this is a data file (d).

        Returns:
            True for a data file.
        """
        return self._filename[6:7] == "d"

    def is_capture(self) -> bool:
        """Whether this is a capture file (k).

        Returns:
            True for a capture file.
        """
        return self._filename[6:7] == "k"

    def is_pdos_log(self) -> bool:
        """Whether this is a pdos log (p).

        Returns:
            True for a pdos log.
        """
        return self._filename[6:7] == "p"

    def is_network_logfile(self) -> bool:
        """Whether this is a network log file (e).

        Returns:
            True for a network log file.
        """
        return self._filename[6:7] == "e"

    def is_network_profile(self) -> bool:
        """Whether this is a network profile (r).

        Returns:
            True for a network profile.
        """
        return self._filename[6:7] == "r"

    # These are only used by loggers
    def is_down_data(self) -> bool:
        """Whether this is a logger's dive data (a).

        Returns:
            True for dive data.
        """
        return self._filename[6:7] == "a"

    def is_up_data(self) -> bool:
        """Whether this is a logger's climb data (b).

        Returns:
            True for climb data.
        """
        return self._filename[6:7] == "b"

    def is_loiter_data(self) -> bool:
        """Whether this is a logger's loiter data (c).

        Returns:
            True for loiter data.
        """
        return self._filename[6:7] == "c"

    def is_surf_loiter_data(self) -> bool:
        """Whether this is a logger's surface loiter data (d).

        Returns:
            True for surface loiter data.
        """
        return self._filename[6:7] == "d"

    def up_down_data(self) -> str:
        """The logger data's cast.

        Returns:
            a, b, c or d - or "" when the file isn't cast data.
        """
        if self.is_down_data():
            return "a"
        elif self.is_up_data():
            return "b"
        elif self.is_loiter_data():
            return "c"
        elif self.is_surf_loiter_data():
            return "d"
        else:
            return ""

    # Hybrid
    def is_parm_file(self) -> bool:
        """Whether this is the parameter capture file (kl), outside the normal naming conventions.

        It's generated once, during the glider's very first call in the launch sequence.

        Returns:
            True for the parameter capture file.
        """
        return self._filename[6:8] == "kl"

    # Tranmission state
    def is_xmit(self) -> bool:
        """Whether the file is in transmission form (x).

        Returns:
            True if in transmission form.
        """
        return self._len > 9 and self._filename[9:10] == "x"

    def is_archive(self) -> bool:
        """Whether the file is an archive (a).

        Returns:
            True for an archive.
        """
        return self._len > 9 and self._filename[9:10] == "a"

    def is_received(self) -> bool:
        """Whether the file is received (r).

        Returns:
            True if received.
        """
        return self._len > 9 and self._filename[9:10] == "r"

    # Fragments
    def get_fragment_counter(self) -> int:
        """The fragment's counter (hex, C written as K).

        Returns:
            The counter, or -1 if the name has none (or it isn't hex).
        """
        if len(self._filename) < 12:
            # No counter present
            return -1
        try:
            counter = int(self._filename[10:12].lower().replace("k", "c"), base=16)
        except ValueError:
            return -1
        else:
            return counter

    # Processed files
    def is_processed_seaglider_log(self) -> bool:
        """Whether this is a processed seaglider log (p<sgid><dive>.log).

        Returns:
            True for a processed log.
        """
        return self._filename[0:1] == "p" and pathlib.Path(self._filename).suffix == ".log"

    def is_processed_seaglider_selftest_log(self) -> bool:
        """Whether this is a processed self-test log (pt<sgid><dive>.log).

        Returns:
            True for a processed self-test log.
        """
        return self._filename[0:2] == "pt" and pathlib.Path(self._filename).suffix == ".log"

    # Marker names
    def is_dive_marker(self) -> bool:
        """Whether this is a dive marker file (<prefix><dive>dive...).

        Returns:
            True for a dive marker.
        """
        return self._len > 9 and self._filename[7:11] == "dive"

    # Conversion utilities - produce a name of the new form
    def make_uncompressed(self) -> str:
        """The name of this file's uncompressed encoding (u).

        Returns:
            The new name, with the directory part kept as given.
        """
        # Only the name changes - the directory part stays exactly as given
        directory = self._full_filename[: len(self._full_filename) - len(self._filename)]
        return directory + self._filename[0:7] + "u" + self._filename[8:]

    def make_data(self) -> str:
        """The name of this file's data file encoding (d).

        Returns:
            The new name, with the directory part kept as given.
        """
        directory = self._full_filename[: len(self._full_filename) - len(self._filename)]
        return directory + self._filename[0:6] + "d" + self._filename[7:]

    def mk_base_logfile_name(self) -> pathlib.Path:
        """Log file name of the form on the basestation - as opposed to the transmission name.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for an unrecognized file.
        """
        head = pathlib.Path(self._full_filename).parent
        log_debug(self._filename + ": " + str(self.dive_number()))
        # print instrument_id
        if self.is_seaglider():
            if self.is_network_logfile():
                tail = "p%03d%04d.nlog" % (
                    int(self._instrument_id),
                    int(self.dive_number()),
                )
            else:
                tail = "p%03d%04d.log" % (
                    int(self._instrument_id),
                    int(self.dive_number()),
                )
        elif self.is_seaglider_selftest():
            tail = "pt%03d%04d.log" % (
                int(self._instrument_id),
                int(self.dive_number()),
            )
        elif self.is_logger():
            tail = "p%s%03d%04d.log" % (
                self.logger_prefix(),
                self._instrument_id,
                self.dive_number(),
            )
        else:
            raise ValueError(
                f"Don't know the logfile encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_capfile_name(self) -> pathlib.Path:
        """Capture file name of the form on the basestation - as opposed to the transmission name.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = (
                "p"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".cap"
            )
        elif self.is_seaglider_selftest():
            tail = (
                "pt"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".cap"
            )
        else:
            raise ValueError(
                f"Don't know the capture file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_datfile_name(self) -> pathlib.Path:
        """Data file name of the form on the basestation - as opposed to the transmission name.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            if self.is_network_profile():
                tail = (
                    "p"
                    + "%03d" % (self._instrument_id)
                    + "%04d" % (self.dive_number())
                    + ".npro"
                )
            else:
                tail = (
                    "p"
                    + "%03d" % (self._instrument_id)
                    + "%04d" % (self.dive_number())
                    + ".dat"
                )
        elif self.is_seaglider_selftest():
            tail = (
                "pt"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".dat"
            )
        elif self.is_logger():
            # A cast file (a dive, b climb, c loiter, d surface loiter) carries its cast; a file for the whole
            # dive wouldn't - but a whole-dive data file's type is d too, so it gets the d
            if self.up_down_data():
                tail = "p%s%03d%04d%c.dat" % (
                    self.logger_prefix(),
                    self._instrument_id,
                    self.dive_number(),
                    self.up_down(),
                )
            else:
                tail = "p%s%03d%04d.dat" % (
                    self.logger_prefix(),
                    self._instrument_id,
                    self.dive_number(),
                )
        else:
            raise ValueError(
                f"Don't know the capture file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_ascfile_name(self) -> pathlib.Path:
        """Asc file name of the form on the basestation - as opposed to the transmission name.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = (
                "p"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".asc"
            )
        elif self.is_seaglider_selftest():
            tail = (
                "pt"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".asc"
            )
        else:
            raise ValueError(
                f"Don't know the capture file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_engfile_name(self) -> pathlib.Path:
        """Eng file name of the form on the basestation.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = (
                "p"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".eng"
            )
        elif self.is_seaglider_selftest():
            tail = (
                "pt"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".eng"
            )
        elif self.is_logger():
            tail = "p%s%03d%04d%c.eng" % (
                self.logger_prefix(),
                self._instrument_id,
                self.dive_number(),
                self.up_down(),
            )
        else:
            raise ValueError(
                f"Don't know the eng file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_profile_name(self) -> pathlib.Path:
        """Profile file name of the form on the basestation.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = (
                "p"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".pro"
            )
        else:
            raise ValueError(
                f"Don't know the eng file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_binned_profile_name(self) -> pathlib.Path:
        """Binned profile file name of the form on the basestation.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = (
                "p"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".bpo"
            )
        else:
            raise ValueError(
                f"Don't know the eng file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_netCDF_name(self) -> pathlib.Path:
        """The netCDF file name on the basestation (made by make_netCDF).

        Conforms to CF naming convention, see http://www.cgd.ucar.edu/cms/eaton/cf-metadata/CF-current.html.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = (
                "p"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".nc"
            )
        else:
            raise ValueError(
                f"Don't know the netCDF file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_parm_name(self) -> pathlib.Path:
        """Parm file name of the form on the basestation (made during the glider's first call, in the launch sequence).

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = (
                "p"
                + "%03d" % (self._instrument_id)
                + "%04d" % (self.dive_number())
                + ".prm"
            )
        else:
            raise ValueError(
                f"Don't know the prm file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_base_name(self) -> pathlib.Path:
        """A base file name of the form on the basestation - used for interop with old basestation code.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider file.
        """
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider():
            tail = "p" + "%03d" % (self._instrument_id) + "%04d" % (self.dive_number())
        else:
            raise ValueError(
                f"Don't know the capture file encoding for {self._full_filename}"
            )
        return head / tail

    def mk_base_pdos_logfile_name(self) -> pathlib.Path:
        """Pdos logfile name of the form on the basestation.

        Returns:
            The path, in the same directory.

        Raises:
            ValueError: Called for a non-seaglider non-pdos file.
        """
        ext = pathlib.Path(self._full_filename).suffix
        head = pathlib.Path(self._full_filename).parent
        if self.is_seaglider() and self.is_pdos_log():
            tail = "p%03d%04d%s.pdos" % (
                int(self._instrument_id),
                int(self.dive_number()),
                ext,
            )
        elif self.is_seaglider_selftest() and self.is_pdos_log():
            tail = "pt%03d%04d%s.pdos" % (
                int(self._instrument_id),
                int(self.dive_number()),
                ext,
            )
        else:
            raise ValueError(
                f"Don't know the pdos logfile encoding for {self._full_filename}"
            )
        return head / tail


class FileCollector:
    """Collects a mission directory's files for processing and/or moving, and what needs processing."""

    def __init__(self, homedir: str | pathlib.Path, instrument_id: int) -> None:
        """Collects the files.

        Args:
            homedir: The mission directory.
            instrument_id: The glider's id.
        """
        self._pre_file_list: list[str] = []
        self._post_file_list: list[str] = []
        self._intermediate_file_list: list[str] = []
        self.all_dives: list[int] = []
        self.all_selftests: list[int] = []
        self._instrument_id = instrument_id

        log_debug("FileCollector Using static logger")

        # original (raw) data files "pre_proc"
        for glob_expr in pre_proc_glob_list:
            for match in pathlib.Path(homedir).glob(glob_expr):
                self._pre_file_list.append(str(match))  # the lists hold strs
        # TODO - consider adding the non-transmitted versions here - ie sg[0-9][0-9][0-9][0-9][ldkp][uztg].[xar0-9]
        self._pre_file_list.sort(key=functools.cmp_to_key(sort_dive))

        # intermediate or post-proc files
        filelist: list[str] = []
        for glob_expr in int_or_postproc_glob_list:
            filelist.extend(str(m) for m in pathlib.Path(homedir).glob(f"{glob_expr}*"))

        for filename in filelist:
            if filename not in self._pre_file_list:
                # should it go in the post-production list?
                if sgid_dive_name_pattern.match(pathlib.Path(filename).name):
                    self._post_file_list.append(filename)
                # should it go in the intermediate list?
                elif dive_name_pattern.match(pathlib.Path(filename).name):
                    self._intermediate_file_list.append(filename)
                else:
                    log_debug(f"Unrecognized file: {pathlib.Path(filename).name}")

        # specific post-proc files
        for glob_expr in post_proc_glob_list:
            for match in pathlib.Path(homedir).glob(glob_expr):
                filename = str(match)
                # do we know the extension?
                if match.suffix in post_proc_extensions:
                    self._post_file_list.append(filename)
                else:
                    log_debug(f"Unrecognized file: {pathlib.Path(filename).name}")

        self._intermediate_file_list.sort(key=functools.cmp_to_key(sort_dive))
        self._post_file_list.sort(key=functools.cmp_to_key(sort_dive))

        log_debug("Found the following pre-processed files")
        for filename in self._pre_file_list:
            log_debug(pathlib.Path(filename).name)
        log_debug("Found the following intermediate files")
        for filename in self._intermediate_file_list:
            log_debug(pathlib.Path(filename).name)
        log_debug("Found the following post-processed files")
        for filename in self._post_file_list:
            log_debug(pathlib.Path(filename).name)

        # Build a list of all the dives found
        for i in self._pre_file_list:
            fc = FileCode(i, self._instrument_id)
            if fc.is_seaglider() or fc.is_logger():
                self.all_dives.append(int(pathlib.Path(i).name[2:6]))
        self.all_dives = Utils.unique(self.all_dives)

        # Build a list of all the self-tests found
        for i in self._pre_file_list:
            fc = FileCode(i, self._instrument_id)
            if fc.is_seaglider_selftest():
                self.all_selftests.append(int(pathlib.Path(i).name[2:6]))
        self.all_selftests = Utils.unique(self.all_selftests)

    def get_pdoscmd_log_files(self) -> list[str]:
        """A glider's pdoscmd logs.

        Returns:
            The sorted pdos log names (seaglider and self-test).
        """
        pdoscmd_logs_list = []
        for i in self._pre_file_list:
            fc = FileCode(i, self._instrument_id)
            if (fc.is_seaglider() or fc.is_seaglider_selftest()) and fc.is_pdos_log():
                log_debug(f"pdoslogfile - {i}")
                pdoscmd_logs_list.append(i)
        pdoscmd_logs_list.sort()
        return pdoscmd_logs_list

    def get_pre_proc_selftest_files(self, selftest_num: int) -> list[str]:
        """Returns a sorted list of all the pre-processed (original data/log) files related to a given selftest.

        Args:
            selftest_num: The selftest's number.

        Returns:
            The files.
        """
        selftest_list = []
        for i in self._pre_file_list:
            fc = FileCode(i, self._instrument_id)
            if (
                fc.is_seaglider_selftest()
                and int(pathlib.Path(i).name[2:6]) == selftest_num
            ):
                selftest_list.append(i)
        return selftest_list

    def get_pre_proc_dive_files(self, dive: int) -> list[str]:
        """Returns a sorted list of all the pre-processed (original data/log) files related to a given dive.

        Seaglider selftest files are excluded.

        Args:
            dive: The dive number.

        Returns:
            The files.
        """
        dive_list = []
        for i in self._pre_file_list:
            if int(pathlib.Path(i).name[2:6]) == dive:
                fc = FileCode(i, self._instrument_id)
                if fc.is_seaglider_selftest():
                    continue
                dive_list.append(i)
        return dive_list

    def get_intermediate_dive_files(self, dive: int) -> list[str]:
        """Returns a sorted list of all the intermediate files related to a given dive.

        Args:
            dive: The dive number.

        Returns:
            The files.
        """
        dive_list = []
        for i in self._intermediate_file_list:
            if get_dive(pathlib.Path(i).name) == dive:
                dive_list.append(i)
        return dive_list

    def get_post_proc_dive_files(self, dive: int) -> list[str]:
        """Returns a sorted list of all the post-processed files (products) related to a given dive.

        Args:
            dive: The dive number.

        Returns:
            The files.
        """
        dive_list = []
        for i in self._post_file_list:
            if get_dive(pathlib.Path(i).name) == dive:
                dive_list.append(i)
        return dive_list

    def get_pre_proc_files(self) -> list[str]:
        """All the pre-processed (original data/log) files.

        Returns:
            The sorted names.
        """
        return self._pre_file_list

    def get_intermediate_files(self) -> list[str]:
        """All the intermediate files.

        Returns:
            The sorted names.
        """
        return self._intermediate_file_list

    def get_post_proc_files(self) -> list[str]:
        """All the post-processed files (products).

        Returns:
            The sorted names.
        """
        return self._post_file_list

    def list_dives(self) -> None:
        """Logs all the dives found by the collector."""
        log_info("Found the following dives")
        log_info(self.all_dives)
