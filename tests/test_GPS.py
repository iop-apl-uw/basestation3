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

"""Tests for GPS.py - GPS line date/time checks."""

import logging
import time

import pytest

import GPS


@pytest.mark.parametrize(
    ("date_field", "time_field", "sms_line", "expected"),
    [
        ("260506", "151750", False, True),
        ("260506", "1517", True, True),  # the truncated SMS form
        ("260506", "1517", False, False),  # HHMM only on an SMS line
        ("2111", "0016", False, False),  # sg262 under-ice nav fix (DDMM,HHMM)
        ("0611", "2016", False, False),
        ("260506", "151750.5", False, False),
        ("26O506", "151750", False, False),
    ],
)
def test_gps_timestamp_well_formed(
    date_field: str, time_field: str, sms_line: bool, expected: bool
) -> None:
    """Only DDMMYY,HHMMSS (HHMM on an SMS line) is well formed."""
    assert GPS.gps_timestamp_well_formed(date_field, time_field, sms_line) is expected


def test_well_formed_line_is_valid() -> None:
    """A normal fix parses its date and time."""
    fix = GPS.GPSFix("GPS,260506,151750,4807.211,-12223.095,34,1.1,34,18.0")
    assert fix.isvalid
    assert not fix.timestamp_malformed
    assert fix.datetime is not None
    assert time.strftime("%Y-%m-%d %H:%M:%S", fix.datetime) == "2006-05-26 15:17:50"


def test_sms_line_hhmm() -> None:
    """The 7 field SMS form reports HHMM and still parses."""
    fix = GPS.GPSFix("GPS,260506,1517,4807.211,-12223.095,1.1,34")
    assert fix.isvalid
    assert fix.datetime is not None
    assert time.strftime("%Y-%m-%d %H:%M", fix.datetime) == "2006-05-26 15:17"


@pytest.mark.parametrize(
    "line",
    [
        # sg262 BBOS_Sep26 comm.log, dive 255 (2026-11-21) - parsed as 21 Nov 2000, then a TypeError
        "GPS,2111,0016,7152.144,-6758.859,0,69535.0,0,-30.8",
        # sg262 p2620237.log - silently parsed as 6 Nov 2020 01:06
        "$GPS,0611,2016,7151.293,-6759.892,0,69535.0,0,-30.8",
        "$GPS1,0511,1616,7151.793,-6757.713,0,69535.0,0,-30.8,0.0,0.0,0,0.0",
        # six digits each, but no such month
        "GPS,261306,151750,4807.211,-12223.095,34,1.1,34,18.0",
    ],
)
def test_malformed_timestamp_marks_fix_invalid(
    line: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A malformed date/time marks the fix invalid with no time - not guessed at - and keeps the position."""
    with caplog.at_level(logging.WARNING):
        fix = GPS.GPSFix(line)
    assert not fix.isvalid
    assert fix.timestamp_malformed
    assert fix.datetime is None
    assert fix.lat is not None and fix.lon is not None and fix.hdop is not None
    assert "Malformed date/time" in caplog.text
    assert "fix marked invalid" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize(
    ("hdop", "expected"),
    [
        (0.0, GPS.FixType.GPS),
        (1.1, GPS.FixType.GPS),
        (98.9, GPS.FixType.GPS),
        (99.0, GPS.FixType.NO_FIX),
        (99.9, GPS.FixType.UNKNOWN),  # sg528 NASCAR_Dec16, unexplained
        (100.0, GPS.FixType.POST_PROCESSED),
        (101.0, GPS.FixType.UNKNOWN),  # 2005-2008 missions
        (902.0, GPS.FixType.UNKNOWN),
        (1001.0, GPS.FixType.UNKNOWN),  # newer acoustic system, no hits
        (1999.0, GPS.FixType.UNKNOWN),
        (2000.0, GPS.FixType.ACOUSTIC),
        (2069.0, GPS.FixType.ACOUSTIC),  # real RAFOS, 2 hits
        (4255.0, GPS.FixType.ACOUSTIC),  # newer system, 3 hits
        (9999.0, GPS.FixType.IRIDIUM),
        (10000.0, GPS.FixType.ACOUSTIC),  # not Iridium
        (69535.0, GPS.FixType.ACOUSTIC),  # sg262 BBOS, 3 hits
        (-1.0, GPS.FixType.UNKNOWN),
        (None, GPS.FixType.UNKNOWN),
        (float("nan"), GPS.FixType.UNKNOWN),
    ],
)
def test_fix_type_from_hdop(hdop: float | None, expected: GPS.FixType) -> None:
    """The agreed HDOP rule (2026-11-23; 99 = no fix, 2026-12-05)."""
    assert GPS.fix_type_from_hdop(hdop) is expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("GPS,260506,151750,4807.211,-12223.095,34,1.1,34,18.0", GPS.FixType.GPS),
        ("GPS,080825,014256,7151.857,-15205.947,181,99.0,181,12.7", GPS.FixType.NO_FIX),
        ("GPS,290826,001545,7555.271,-14348.290,0,4255.0,0,13.4", GPS.FixType.ACOUSTIC),
        # Invalid (malformed time), but the HDOP still says what it was
        ("GPS,2111,0016,7152.144,-6758.859,0,69535.0,0,-30.8", GPS.FixType.ACOUSTIC),
        ("GPS,260506,151750,4807.211,-12223.095,34,x,34,18.0", GPS.FixType.UNKNOWN),
        ("NOTGPS,1,2,3", GPS.FixType.UNKNOWN),
    ],
)
def test_gpsfix_fix_type(line: str, expected: GPS.FixType) -> None:
    """GPSFix.fix_type decodes the line's HDOP, including lines that didn't parse."""
    assert GPS.GPSFix(line).fix_type is expected


@pytest.mark.parametrize(
    ("fix_type", "note"),
    [
        (GPS.FixType.GPS, ""),
        (GPS.FixType.NO_FIX, "(no fix - last position)"),
        (GPS.FixType.POST_PROCESSED, "(post-processed)"),
        (GPS.FixType.IRIDIUM, "(Iridium fix)"),
        (GPS.FixType.ACOUSTIC, "(acoustic fix)"),
        (GPS.FixType.UNKNOWN, "(unknown fix type)"),
    ],
)
def test_fix_type_note(fix_type: GPS.FixType, note: str) -> None:
    """Every fix type has a note; a GPS fix's is empty."""
    assert GPS.fix_type_note(fix_type) == note
