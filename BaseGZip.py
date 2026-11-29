#!/usr/bin/env python
# -*- python-fmt -*-

#
# Derived from the minigzip.py in the Python distribution
#

# Demo program for zlib; it compresses or decompresses files, but *doesn't*
# delete the original.  This doesn't support all of gzip's options.
#
# The 'gzip' module in the standard library provides a more complete
# implementation of gzip-format files.

# We use this in the basestation instead of the standard gzip because we have
# more control over the error conditions with this module.  The standard gzip
# module is pickier then the command line gzip on CRC checks and trailing extra
# garbage - both of which show up in the typical glider uploads.

## THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
## AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
## IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
## ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
## LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
## CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
## SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
## INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
## CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
## ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
## POSSIBILITY OF SUCH DAMAGE.

"""Basestation implimentation of gzip and gunzip."""

import cProfile
import gzip
import io
import os
import pathlib
import pstats
import shutil
import sys
import time
import typing
import zlib

import BaseOpts
import BaseOptsType
import Utils
from BaseLog import BaseLogger, log_critical, log_debug, log_error, log_info

FTEXT, FHCRC, FEXTRA, FNAME, FCOMMENT = 1, 2, 4, 8, 16


def read32(input_file: typing.BinaryIO) -> int:
    """Reads a little-endian 32 bit value.

    Args:
        input_file: The open (binary) file.

    Returns:
        The value.
    """
    v = ord(input_file.read(1))
    v += ord(input_file.read(1)) << 8
    v += ord(input_file.read(1)) << 16
    v += ord(input_file.read(1)) << 24
    return v


def _gzip_to(input_file: typing.BinaryIO, output_file: typing.BinaryIO, name: str, mtime: float) -> None:
    """Writes input_file to output_file gzipped, with name and mtime in the header."""
    with gzip.GzipFile(filename=name, mode="wb", compresslevel=9, fileobj=output_file, mtime=int(mtime)) as gz:
        shutil.copyfileobj(input_file, gz)


def compress(
    input_file_name: str | pathlib.Path, output_file_or_file_name: str | pathlib.Path | typing.BinaryIO
) -> int:
    """Gzips one file into another.

    The header records the input file's name and modification time.

    Args:
        input_file_name: The file to compress.
        output_file_or_file_name: Where the compressed data goes - a file name, or an open (binary) file.

    Returns:
        0 for success, 1 for failure (logged).
    """
    input_path = pathlib.Path(input_file_name)
    try:
        mtime = input_path.stat().st_mtime
        with input_path.open("rb") as input_file:
            if isinstance(output_file_or_file_name, (str, pathlib.Path)):
                with pathlib.Path(output_file_or_file_name).open("wb") as output_file:
                    _gzip_to(input_file, output_file, input_path.name, mtime)
            elif hasattr(output_file_or_file_name, "write"):
                _gzip_to(input_file, output_file_or_file_name, input_path.name, mtime)
            else:
                log_error("Unknown type %s for output argument" % type(output_file_or_file_name))
                return 1
    except OSError as exception:
        log_error("Could not compress %s to %s (%s)" % (input_file_name, output_file_or_file_name, exception.args))
        return 1
    return 0


# def unsigned(n):
#    return n & 4294967295


def U32(i: int) -> int:
    """Returns i as an unsigned integer, assuming it fits in 32 bits.

    Args:
        i: The value (possibly negative, as a signed 32-bit int).

    Returns:
        The unsigned value.
    """
    if i < 0:
        i += 1 << 32
    return i


def decompress(
    input_file_name: str | pathlib.Path, output_file_or_file_name: str | pathlib.Path | io.IOBase
) -> int:
    """Decompresses a gzipped file (as the glider writes them), checking its CRC and length.

    Args:
        input_file_name: The gzipped file.
        output_file_or_file_name: Where the data goes - a file name, or an open (binary) file.

    Returns:
        0 for success, -1 for a warning, 1 for failure (logged).
    """
    # set up logging
    retval = 0

    try:
        input_file = pathlib.Path(input_file_name).open("rb")
    except OSError as exception:
        log_error("Could not open %s (%s)" % (input_file_name, exception.args))
        return 1

    if isinstance(output_file_or_file_name, (str, pathlib.Path)):
        try:
            output_file = pathlib.Path(output_file_or_file_name).open("wb")
        except OSError as exception:
            log_error(
                "Could not open %s (%s)" % (output_file_or_file_name, exception.args)
            )
            return 1
    elif isinstance(output_file_or_file_name, io.IOBase):
        output_file = output_file_or_file_name
    else:
        log_error(
            "Unknown type %s for output argument" % type(output_file_or_file_name)
        )
        return 1

    magic = input_file.read(2)
    # if magic != '\037\213':
    if len(magic) < 2:
        log_error(
            "Could not read first two (magic) bytes from %s - not a gzipped file/file too short"
            % input_file_name
        )
        return 1
    if magic[0] != 0x1F or magic[1] != 0x8B:
        log_error("%s not a gzipped file" % input_file_name)
        return 1
    if ord(input_file.read(1)) != 8:
        log_error("Unknown compression method for %s" % input_file_name)
        return 1
    flag = ord(input_file.read(1))
    input_file.read(4 + 1 + 1)  # Discard modification time,
    # extra flags, and OS byte.
    if flag & FEXTRA:
        # Read & discard the extra field, if present
        xlen = ord(input_file.read(1))
        xlen += 256 * ord(input_file.read(1))
        input_file.read(xlen)
    if flag & FNAME:
        # Read and discard a null-terminated string containing the filename
        while True:
            s = input_file.read(1)
            if s == "\0" or s == b"\x00":
                break

    if flag & FCOMMENT:
        # Read and discard a null-terminated string containing a comment
        while True:
            s = input_file.read(1)
            if s == "\0" or s == b"\x00":
                break
    if flag & FHCRC:
        input_file.read(2)  # Read & discard the 16-bit header CRC

    decompobj = zlib.decompressobj(-zlib.MAX_WBITS)
    crcval = zlib.crc32(b"")

    length = 0
    data_block = 0
    while True:
        data = input_file.read(1024)
        if not data:
            break
        try:
            decompdata = decompobj.decompress(data)
        except zlib.error as exception:
            log_error(
                "Error while decompressing %s (%s) on data block %d"
                % (input_file_name, exception.args, data_block)
            )
            retval = 1
        else:
            output_file.write(decompdata)
            length += len(decompdata)
            crcval = zlib.crc32(decompdata, crcval)
        data_block = data_block + 1

    decompdata = decompobj.flush()
    output_file.write(decompdata)
    length += len(decompdata)
    crcval = zlib.crc32(decompdata, crcval)
    log_debug(
        "Computed CRC = 0x%08x, Outfile file length = 0x%x" % (U32(crcval), length)
    )

    # We've read to the end of the file, so we have to rewind in order
    # to reread the 8 bytes containing the CRC and the file size.  The
    # decompressor is smart and knows when to stop, so feeding it
    # extra data is harmless.
    input_file.seek(-8, 2)
    crc32 = read32(input_file)
    isize = read32(input_file)
    #
    # HACK ALERT - this deals with the files that have the extra \x1a at the end of them
    #
    if (crc32 != U32(crcval)) and (isize != length):
        input_file.seek(-1, 2)
        check_1a = input_file.read(1)
        if check_1a == b"\x1a":
            # Found a trailing 1a - try to re-calc the crc and filelen w/o this value
            log_info(
                "Bad CRC and file len and %s has a trailing 1a - trying to recalc the crc and file length without it"
                % input_file_name
            )
            input_file.seek(-9, 2)
            crc32 = read32(input_file)
            isize = read32(input_file)
            # Fall through to the normal checks

    log_debug("File provided CRC = 0x%x, File provided length = 0x%x" % (crc32, isize))
    if crc32 != U32(crcval):
        log_error(
            "CRC check failed on %s - expected 0x%x, generated 0x%x"
            % (input_file_name, crc32, U32(crcval))
        )
        retval |= 1
    if isize != length:
        log_error(
            "Incorrect length of data produced from %s - expected 0x%x, generated 0x%x"
            % (input_file_name, isize, length)
        )
        retval |= 2
    else:
        log_debug(
            "Data produced from decompression of %s - expected 0x%x, generated 0x%x"
            % (input_file_name, isize, length)
        )
    input_file.close()
    output_file.close()
    return retval


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Decompresses files from the glider to stdout.

    Args:
        cmdline_args: The command line arguments (default sys.argv[1:]).

    Returns:
        0 for success (although there may have been individual errors in
            file processing).
        Non-zero for critical problems.
    """
    base_opts = BaseOpts.BaseOptions(
        "Decompresses files from the glider to stdout",
        cmdline_args=cmdline_args,
        add_to_arguments=["mission_dir"],
        add_to_required=["mission_dir"],
        additional_arguments={
            "compressed_files": BaseOptsType.options_t(
                [],
                {
                    "BaseGZip",
                },
                ("compressed_files",),
                str,
                {
                    "help": "Files to decompress",
                    "nargs": "*",
                },
            ),
        },
    )

    BaseLogger(base_opts)

    for cmp_file in base_opts.compressed_files:
        inp_file = base_opts.mission_dir / cmp_file
        out_file = (base_opts.mission_dir / cmp_file).with_suffix(".decomp")
        log_info(f"Decompressing {inp_file} to {out_file}")
        decompress(inp_file, out_file)

    return 0


if __name__ == "__main__":
    ret_val = 1

    # Force to be in UTC
    os.environ["TZ"] = "UTC"
    time.tzset()

    try:
        if "--profile" in sys.argv:
            sys.argv.remove("--profile")
            profile_file_name = (
                pathlib.Path(sys.argv[0]).stem
                + "_"
                + Utils.ensure_basename(
                    time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
                )
                + ".cprof"
            )
            # Generate line timings
            ret_val = cProfile.run("main()", filename=profile_file_name)
            stats = pstats.Stats(profile_file_name)
            stats.sort_stats("time", "calls")
            stats.print_stats()
        else:
            ret_val = main()
    except Exception:
        log_critical("Unhandled exception in main -- exiting")

    sys.exit(ret_val)
