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

"""Strip1A.py: Strips '1A's from files, called by basestation code."""

import os
import pathlib
import pdb
import sys
import time
import traceback

import BaseOpts
import BaseOptsType
from BaseLog import BaseLogger, log_critical, log_debug, log_error, log_warning

DEBUG_PDB = False


def DEBUG_PDB_F() -> None:
    """Enter the debugger on exceptions."""
    if DEBUG_PDB:
        _, __, traceb = sys.exc_info()
        traceback.print_exc()
        pdb.post_mortem(traceb)


def strip1A(in_filename: str, out_filename: str, size: int = 0) -> int:
    """Copies a file, then truncates the copy to remove the glider's 1A padding.

    For a log file, the caller gives the size to keep; for a data file, no size - pairs of trailing
    1As are removed. Any exception is a critical error, not expected.

    Args:
        in_filename: The file.
        out_filename: The stripped copy.
        size: The size to truncate to (log files), or 0.

    Returns:
        0 for success, 1 for error (logged).
    """
    try:
        in_file = pathlib.Path(in_filename).open("rb")
    except OSError:
        log_error("Could not open %s for reading" % in_filename)
        return 1
    try:
        out_file = pathlib.Path(out_filename).open("wb")
    except OSError:
        log_error("Could not open %s for writing" % out_filename)
        return 1

    data = in_file.read()

    # Actual padding always comes in blocks of 128 bytes
    # unless it is the last file in a series.

    # For LOG FILES, the number of bytes can be odd or even.  In this case, we might
    # have, at worst, a singe 0x1a character at the end of the file.  You can deal with that
    # by passing the size parameter, in which case we copy up to that many bytes.
    # However, warn if we drop any non-padding bytes in the truncated tail.
    # (This can happen, e.g., if we pass a default fragment_size of 4kb but NFILEKB is set to 8kb).
    if size != 0:
        tail_size = len(data) - size
        if tail_size > 0:
            tail_padding_i_v = [i for i in range(size, len(data)) if data[i] == 26]
            lost_data_size = tail_size - len(tail_padding_i_v)
            if lost_data_size > 0:  # if it isn't all padding, warn
                log_warning(
                    "Removing %d non-padding bytes from truncated %d-byte tail of %s"
                    % (lost_data_size, tail_size, in_filename)
                )
        # Write data as commanded
        out_file.write(data[0:size])

    # For DATA FILES we are guaranteed that the original file size is even (since the
    # data structures are and all the rest of the data are shorts).  Thus padding will
    # always be PAIRS of 0x1a characters.  And they will be at the end of the file.
    else:
        # The last place we saw non-padding chars
        strip1a_bytes = -1

        # Always look for pairs of 0x1a.
        # This prevents stripping valid singleton 0x1a chars in data blocks
        # which, yes, do happen with surprising regularity
        for i in range(0, len(data) - 1):
            if data[i] == 26 and data[i + 1] == 26:
                if strip1a_bytes < 0:
                    # Record the high water mark
                    strip1a_bytes = i
                else:
                    pass
            else:
                # Reset the high water mark
                strip1a_bytes = -1

        if strip1a_bytes < 0:
            # No bytes found to strip
            strip1a_bytes = len(data)

        log_debug(
            "Len(%s) = 0x%x, strip size = 0x%x"
            % (in_filename, len(data), strip1a_bytes)
        )
        out_file.write(data[0:strip1a_bytes])

    # Clean up
    out_file.close()
    in_file.close()
    return 0


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Processes a seaglider file for 1a padding (test entry point).

    Any exception is a critical error, not expected.

    Args:
        cmdline_args: The command line.

    Returns:
        0 for success, 1 for failure.
    """
    base_opts = BaseOpts.BaseOptions(
        "Test entry point for Strip1a processing",
        cmdline_args=cmdline_args,
        additional_arguments={
            "infile": BaseOptsType.options_t(
                None,
                {
                    "Strip1A",
                },
                ("infile",),
                str,
                {
                    "help": "Name of file to strip",
                    "action": BaseOpts.FullPathlibAction,
                },
            ),
            "outfile": BaseOptsType.options_t(
                None,
                {
                    "Strip1A",
                },
                ("outfile",),
                str,
                {
                    "help": "Name of output file",
                    "action": BaseOpts.FullPathlibAction,
                },
            ),
            "strip_size": BaseOptsType.options_t(
                None,
                {
                    "Strip1A",
                },
                ("strip_size",),
                int,
                {
                    "help": "File size to strip to",
                    "nargs": "?",
                },
            ),
        },
    )

    BaseLogger(base_opts)  # initializes BaseLog

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    if base_opts.strip_size:
        strip1A(base_opts.infile, base_opts.outfile, base_opts.strip_size)
    else:
        strip1A(base_opts.infile, base_opts.outfile)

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
        DEBUG_PDB_F()
        log_critical("Unhandled exception in main -- exiting")

    sys.exit(retval)
