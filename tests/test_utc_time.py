## Copyright (c) 2026  University of Washington.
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

"""Glider times convert to the same epoch whatever the process time zone is.

conftest.py runs the whole suite under a non-UTC zone (see there); these pin the conversions that used
time.mktime/time.localtime and were right only under TZ=UTC.
"""

import calendar
import logging
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import BaseLog
import CommLog
import GPS
import Utils

# 2025-08-08T01:42:56Z
_EPOCH = 1754617376


def test_suite_runs_in_a_non_utc_zone() -> None:
    """The guard itself: conftest.py set a zone with an offset, so local-time conversions show up."""
    if os.environ.get("BASESTATION_TEST_TZ"):
        pytest.skip("BASESTATION_TEST_TZ chose the zone")  # ty: ignore[too-many-positional-arguments]
    assert time.localtime(_EPOCH).tm_gmtoff != 0  # noqa: TID251 - checking the process zone itself


def test_parse_time_is_utc() -> None:
    """A .log/.eng/.dat header time."""
    assert Utils.parse_time("08 08 125 01 42 56") == _EPOCH


def test_format_time_is_the_inverse_of_parse_time() -> None:
    """Utils.format_time writes UTC, so it round-trips with parse_time."""
    assert Utils.parse_time(Utils.format_time(_EPOCH)) == _EPOCH


def test_gps_fix_time_is_utc() -> None:
    """A GPS line's time."""
    fix = GPS.GPSFix("GPS,080825,014256,7151.857,-15205.947,181,99.0,181,12.7")
    assert fix.datetime is not None and calendar.timegm(fix.datetime) == _EPOCH


def test_comm_log_times_are_utc(tmp_path: Path) -> None:
    """A comm.log call's connect time and fix time, as the mission db and vis get them."""
    comm_log = tmp_path / "comm.log"
    comm_log.write_text(
        "Connected at 2025-08-08T01:42:56Z (sg250)\nlogged in\n"
        "10:0:2:0:6:286:-3:39:2194:201:-60.9:-0.01:20.4:15.33:0.00:8.59:42.7:16.4:0.0:-1.1 "
        "GPS,080825,014256,7151.857,-15205.947,181,99.0,181,12.7\n"
        "Disconnected at 2025-08-08T01:50:00Z (normal)\n"
    )
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    commlog, _, _, _, _ = CommLog.process_comm_log(comm_log, base_opts)
    assert commlog is not None
    message = commlog.sessions[0].to_message_dict()
    assert message["connected"] == _EPOCH
    assert message["epoch"] == _EPOCH


def test_log_lines_are_stamped_in_utc() -> None:
    """Basestation log lines read "HH:MM:SS dd Mon YYYY UTC" in UTC, whatever the process zone."""
    formatter = BaseLog.log_formatter(include_time=True)
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "msg", None, None)
    record.created = _EPOCH
    assert formatter.format(record).startswith("01:42:56 08 Aug 2025 UTC: INFO: msg")
