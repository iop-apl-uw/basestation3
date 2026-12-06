# -*- python-fmt -*-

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

"""BaseTime.convert_commline_to_utc: comm.log time stamps in a named zone to UTC."""

import time

import BaseTime


def _utc(ts: str, zone: str) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", BaseTime.convert_commline_to_utc(ts, zone))


def test_standard_and_daylight_time() -> None:
    assert _utc("Thu Jan 4 12:59:13 2007", "PST") == "2007-01-04 20:59:13"
    assert _utc("Mon Jul 2 12:00:00 2007", "pdt") == "2007-07-02 19:00:00"  # any case; DST in July
    assert _utc("Mon Jul 2 12:00:00 2007", "HST") == "2007-07-02 22:00:00"  # no DST in Hawaii
    assert _utc("Mon Jul 2 12:00:00 2007", "GMT") == "2007-07-02 12:00:00"


def test_dst_bounds() -> None:
    """The (pre-2007) US rules: first Sunday in April at 2am to the last Sunday in October."""
    assert _utc("Sun Apr 1 01:59:00 2007", "EST") == "2007-04-01 06:59:00"
    assert _utc("Sun Apr 1 02:00:00 2007", "EST") == "2007-04-01 06:00:00"
    assert _utc("Sun Oct 28 00:59:00 2007", "EST") == "2007-10-28 04:59:00"
    assert _utc("Sun Oct 28 01:00:00 2007", "EST") == "2007-10-28 06:00:00"


def test_unknown_zone_is_utc() -> None:
    assert _utc("Thu Jan 4 12:59:13 2007", "FOO") == "2007-01-04 12:59:13"


def test_zone_names() -> None:
    import datetime

    summer = datetime.datetime(2007, 7, 2, 12, tzinfo=BaseTime.Pacific)
    winter = datetime.datetime(2007, 1, 2, 12, tzinfo=BaseTime.Pacific)
    assert (summer.tzname(), winter.tzname(), repr(BaseTime.Pacific)) == ("PDT", "PST", "Pacific")
    assert BaseTime.Pacific.dst(None) == BaseTime.ZERO
    # A wall-clock date: no zone involved
    assert BaseTime.first_sunday_on_or_after(datetime.datetime(2007, 4, 1)) == datetime.datetime(2007, 4, 1)  # noqa: DTZ001
