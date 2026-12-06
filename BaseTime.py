#! /usr/bin/env python

## Copyright (c) 2023, 2025  University of Washington.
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

"""Converts comm.log time stamps, written in a named US/NZ time zone, to UTC.

Note: These routines are legacy from running the basestations .login/.logout in local time
In the future, these will be removed.
"""

import datetime
import time

import BaseOpts
from BaseLog import BaseLogger, log_error

ZERO = datetime.timedelta(0)
HOUR = datetime.timedelta(hours=1)

# In the US, DST starts at 2am (standard time) on the first Sunday in April.
DSTSTART = datetime.datetime(1, 4, 1, 2)  # noqa: DTZ001 - a wall-clock rule, used with the zone's tzinfo
# and ends at 2am (DST time; 1am standard time) on the last Sunday of Oct.
# which is the first Sunday on or after Oct 25.
DSTEND = datetime.datetime(1, 10, 25, 1)  # noqa: DTZ001 - a wall-clock rule, used with the zone's tzinfo


def first_sunday_on_or_after(dt: datetime.datetime) -> datetime.datetime:
    """The first Sunday on or after a date.

    Args:
        dt: The date.

    Returns:
        dt, or the Sunday after it (same time of day).
    """
    days_to_go = 6 - dt.weekday()
    if days_to_go:
        dt += datetime.timedelta(days_to_go)
    return dt


class USTimeZone(datetime.tzinfo):
    """A time zone with the (pre-2007) US daylight saving rules: first Sunday in April to the last in October."""

    def __init__(self, hours: int, reprname: str, stdname: str, dstname: str | None) -> None:
        """A time zone.

        Args:
            hours: Standard offset from UTC, in hours east.
            reprname: The zone's name, e.g. "Pacific".
            stdname: Standard time's name, e.g. "PST".
            dstname: Daylight saving time's name, e.g. "PDT", or None if the zone has none.
        """
        self.stdoffset = datetime.timedelta(hours=hours)
        self.reprname = reprname
        self.stdname = stdname
        self.dstname = dstname

    def __repr__(self) -> str:
        """The zone's name.

        Returns:
            The name.
        """
        return self.reprname

    def tzname(self, dt: datetime.datetime | None) -> str:
        """The standard or daylight saving name in effect at dt.

        Args:
            dt: The time.

        Returns:
            The name, e.g. "PST" or "PDT".
        """
        dstname = self.dstname
        return dstname if dstname is not None and self.dst(dt) else self.stdname

    def utcoffset(self, dt: datetime.datetime | None) -> datetime.timedelta:
        """The offset from UTC at dt, daylight saving included.

        Args:
            dt: The time.

        Returns:
            The offset (east of UTC).
        """
        return self.stdoffset + self.dst(dt)

    def dst(self, dt: datetime.datetime | None) -> datetime.timedelta:
        """The daylight saving adjustment at dt.

        Args:
            dt: The time (in this zone).

        Returns:
            An hour inside daylight saving time, else zero (always zero with no dstname).
        """
        if dt is None or dt.tzinfo is None:
            # An exception may be sensible here, in one or both cases.
            # It depends on how you want to treat them.  The default
            # fromutc() implementation (called by the default astimezone()
            # implementation) passes a datetime with dt.tzinfo is self.
            return ZERO
        assert dt.tzinfo is self

        # If there is no DST name specified, then the timezone doesn't have
        # DST
        if self.dstname is None:
            return ZERO
        # TODO - need to figure if we are looking at the old or new
        # way to calculate DST

        # New way
        # Find first Sunday in April & the last in October.
        start = first_sunday_on_or_after(DSTSTART.replace(year=dt.year))
        end = first_sunday_on_or_after(DSTEND.replace(year=dt.year))

        # Can't compare naive to aware objects, so strip the timezone from
        # dt first.
        if start <= dt.replace(tzinfo=None) < end:
            return HOUR
        return ZERO


Eastern = USTimeZone(-5, "Eastern", "EST", "EDT")
Central = USTimeZone(-6, "Central", "CST", "CDT")
Mountain = USTimeZone(-7, "Mountain", "MST", "MDT")
Pacific = USTimeZone(-8, "Pacific", "PST", "PDT")
Hawaii = USTimeZone(-10, "Hawaii", "HST", None)
NewZealand = USTimeZone(13, "NewZeland", "NZST", "NZDT")
UTC = USTimeZone(0, "Greenwich", "UTC", None)

tz_lookup = {
    "EST": Eastern,
    "EDT": Eastern,
    "CST": Central,
    "CDT": Central,
    "MST": Mountain,
    "MDT": Mountain,
    "PST": Pacific,
    "PDT": Pacific,
    "HST": Hawaii,
    "NZST": NewZealand,
    "NZDT": NewZealand,
    "UTC": UTC,
    "GMT": UTC,
}


def convert_commline_to_utc(ts_string: str, time_zone: str | None) -> time.struct_time:
    """Converts a comm.log time stamp in a named time zone to UTC.

    Args:
        ts_string: The time stamp, "%a %b %d %H:%M:%S %Y" (e.g. "Mon Jan 4 12:59:13 2007").
        time_zone: The zone's abbreviation (a key of tz_lookup, any case); an unknown one, or None, is
            logged and taken as UTC.

    Returns:
        The time in UTC.
    """
    loc_t = time.strptime(ts_string, "%a %b %d %H:%M:%S %Y")
    t_zone = tz_lookup.get(time_zone.upper()) if time_zone is not None else None
    if t_zone is None:
        log_error("Unknown timezone %s - assuming UTC" % time_zone, max_count=5)
        t_zone = tz_lookup["UTC"]

    ts = datetime.datetime(
        loc_t.tm_year, loc_t.tm_mon, loc_t.tm_mday, loc_t.tm_hour, loc_t.tm_min, loc_t.tm_sec, tzinfo=t_zone
    )
    return ts.utctimetuple()


if __name__ == "__main__":


    base_opts = BaseOpts.BaseOptions("Testing for timezone handling")
    BaseLogger(base_opts)  # initializes BaseLog

    ts_string = "Mon Jan 4 12:59:13 2007"
    time_zone = "FOO"
    ts = convert_commline_to_utc(ts_string, time_zone)
    print("%s %s" % (ts_string, time_zone))
    print(time.strftime("%a %b %d %H:%M:%S %Y %Z", ts))
