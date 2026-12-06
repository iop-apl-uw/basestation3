#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2024, 2025  University of Washington.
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

"""Contains all routines for extracting data from a glider's comm logfile."""

import calendar
import io
import math
import re
import sys
import time
import typing
from enum import IntEnum, StrEnum

import Utils
from BaseLog import log_debug, log_error, log_info, log_warning


class GPS_I(IntEnum):
    """Standard indexes for the GPS arrays."""

    GPS1 = 0  # $GPS1
    GPS2 = 1  # $GPS2
    GPSE = 2  # $GPS


class FixType(StrEnum):
    """What kind of position a GPS line reports, from its HDOP - see fix_type_from_hdop."""

    GPS = "GPS"
    NO_FIX = "no fix"  # HDOP 99 - the line carries the receiver's last position
    POST_PROCESSED = "post-processed"  # HDOP 100 - estimated afterwards (EstimatePos_Using_RAFOS)
    IRIDIUM = "Iridium"  # HDOP 9999
    ACOUSTIC = "acoustic"  # HDOP >= 2000 (not 9999) - an under-ice nav fix (RAFOS or the newer system)
    UNKNOWN = "unknown"  # any other HDOP, or none


def fix_type_from_hdop(hdop: float | None) -> FixType:
    """Decodes a GPS line's HDOP into the kind of fix it reports.

    The rule agreed for basestation3 (2026-11-23, review/docs/2026-11-23-under-ice-hdop.org, from every dive
    .log on the mirrors):

    - ``0 <= hdop < 99``: a GPS fix, and the HDOP is the receiver's.
    - ``99``: no fix. The firmware seeds its fix loop with HDOP 99 and keeps it when no fix read had an HDOP
      below 99. Pilots call it a GPS timeout, but the actual timeout test is the time to fix against
      ``$T_GPS``. The line still carries the receiver's last position.
    - ``100``: a position estimated afterwards from acoustic fixes (EstimatePos_Using_RAFOS.py).
    - ``9999``: an Iridium position (10000 is *not* Iridium).
    - ``>= 2000`` (other than 9999): an acoustic navigation fix - ``nhit*1000 + corr`` for real RAFOS
      (firmware <= 66.12), ``(nhit+1)*1000 + meanC`` for the newer system.
    - Anything else (99.9, 101-999, 901-903, 1001 = an acoustic attempt with no hits, ...) or no HDOP: unknown,
      not a usable position.

    >>> fix_type_from_hdop(1.1)
    <FixType.GPS: 'GPS'>
    >>> fix_type_from_hdop(99.0)
    <FixType.NO_FIX: 'no fix'>
    >>> fix_type_from_hdop(69535.0)
    <FixType.ACOUSTIC: 'acoustic'>

    Args:
        hdop: The line's HDOP field, or None when it couldn't be parsed.

    Returns:
        The kind of fix.
    """
    if hdop is None or math.isnan(hdop):
        return FixType.UNKNOWN
    if 0.0 <= hdop < 99.0:
        return FixType.GPS
    if hdop == 99.0:
        return FixType.NO_FIX
    if hdop == 100.0:
        return FixType.POST_PROCESSED
    if hdop == 9999.0:
        return FixType.IRIDIUM
    if hdop >= 2000.0:
        return FixType.ACOUSTIC
    return FixType.UNKNOWN


_FIX_TYPE_NOTES = {
    FixType.GPS: "",
    FixType.NO_FIX: "(no fix - last position)",
    FixType.POST_PROCESSED: "(post-processed)",
    FixType.IRIDIUM: "(Iridium fix)",
    FixType.ACOUSTIC: "(acoustic fix)",
    FixType.UNKNOWN: "(unknown fix type)",
}


def fix_type_note(fix_type: FixType) -> str:
    """A short note naming a fix type for messages and labels - empty for a GPS fix.

    >>> fix_type_note(FixType.NO_FIX)
    '(no fix - last position)'
    >>> fix_type_note(FixType.GPS)
    ''

    Args:
        fix_type: The fix type.

    Returns:
        The note, in parentheses, or "" for a GPS fix.
    """
    return _FIX_TYPE_NOTES[fix_type]


#
# Optional components
#


def is_valid_gps_line(gps_line:str) -> bool:
    """Determines if a line is a GPS line.

    Logs nothing: CommLog uses this as a check (and warns about an unknown line itself), and
    GPSFix logs its own error for an invalid line.

    >>> is_valid_gps_line("GPS,260506,151750,4807.211,-12223.095,34,1.1,34,18.0")
    True

    Args:
        gps_line: the line, comm.log counter-line form (GPS,...) or log-file form ($GPS,...)

    Returns:
        True if the line is a GPS line
    """
    gps_fields = gps_line.split(",")
    return gps_fields[0] in ("GPS", "$GPS", "$GPS1", "$GPS2")


class FixPosition(typing.NamedTuple):
    """A fix's position and time, all present."""

    lat: float  # ddmm.mmm
    lon: float  # ddmm.mmm
    datetime: time.struct_time | tuple[int, int, int, int, int, int, int, int, int]


_GPS_DATE_RE = re.compile(r"\d{6}")  # DDMMYY
_GPS_TIME_RE = re.compile(r"\d{6}")  # HHMMSS
_GPS_SMS_TIME_RE = re.compile(r"\d{4}")  # HHMM - the truncated SMS form


def gps_timestamp_well_formed(date_field: str, time_field: str, sms_line: bool) -> bool:
    """Whether a GPS line's date and time fields have the expected shape.

    Only the shape is checked (digit counts); strptime checks the values.  Every date/time
    GPS line on the mirrors (2026-11) is DDMMYY,HHMMSS except sg262's under-ice nav fixes,
    which drop the year and seconds (DDMM,HHMM).

    >>> gps_timestamp_well_formed("260506", "151750", False)
    True
    >>> gps_timestamp_well_formed("0611", "2016", False)
    False

    Args:
        date_field: the DDMMYY field
        time_field: the HHMMSS field (HHMM on an SMS line)
        sms_line: True for the 7 field SMS form, which reports HHMM

    Returns:
        True if both fields are well formed
    """
    time_re = _GPS_SMS_TIME_RE if sms_line else _GPS_TIME_RE
    return bool(_GPS_DATE_RE.fullmatch(date_field) and time_re.fullmatch(time_field))


class GPSFix:
    """A wrapper for a single GPS fix."""

    def __init__(self, gps_line:str, start_date_str:str="01 01 70") -> None:
        """Requires a valid gps_line, from which we parse date and time.

        >>> g = GPSFix("GPS,260506,151750,4807.211,-12223.095,34,1.1,34,18.0")

        Args:
            gps_line: The $GPS (or GPS/GPS1/GPS2) line.
            start_date_str: The date (%m %d %y) to use if the line's own date is needed and missing.
                Defaults to the start of the UNIX epoch - this happens for very old GPS failures that
                left "GPS,,,0.000,0.000,901,99.0,901,0.0" in comm.log.
        """
        log_debug("GPS line = " + gps_line)

        self.datetime : time.struct_time | tuple[int, int, int, int, int, int, int, int, int] | None = None

        self.raw_line = gps_line
        # Set when the date/time fields fail gps_timestamp_well_formed (lat/lon/hdop are still parsed)
        self.timestamp_malformed = False

        if is_valid_gps_line(gps_line):
            gps_fields = gps_line.split(",")

            self.isvalid = True
            self.lat = None
            self.lon = None
            self.first_fix_time = None
            self.hdop = None
            self.final_fix_time = None
            self.magvar = None

            self.drift_speed = -1
            self.drift_heading = -1
            self.n_satellites = -1
            self.HPE = -1

            if (
                (gps_fields[0] == "GPS" or gps_fields[0] == "$GPS")
                and len(gps_fields) >= 6
            ) or (
                (gps_fields[0] == "$GPS1" or gps_fields[0] == "$GPS2")
                and len(gps_fields) >= 9
            ):
                if gps_fields[1] != "" and gps_fields[2] != "":
                    # The truncated SMS time stamp (a 7 field line) has no seconds
                    sms_line = len(gps_fields) == 7
                    if not gps_timestamp_well_formed(
                        gps_fields[1], gps_fields[2], sms_line
                    ):
                        # e.g. sg262's under-ice nav fixes, DDMM,HHMM (2026-11) - not guessed at
                        self.isvalid = False
                        self.timestamp_malformed = True
                        log_warning(
                            f"Malformed date/time ({gps_fields[1]},{gps_fields[2]}) in GPS line"
                            f" ({gps_line}) - fix marked invalid"
                        )
                    else:
                        try:
                            if sms_line:
                                self.datetime = Utils.fix_gps_rollover(
                                    time.strptime(
                                        gps_fields[1] + gps_fields[2], "%d%m%y%H%M"
                                    )
                                )
                            else:
                                self.datetime = Utils.fix_gps_rollover(
                                    time.strptime(
                                        gps_fields[1] + gps_fields[2], "%d%m%y%H%M%S"
                                    )
                                )
                            log_debug(
                                "GPS = %f (%s)"
                                % (calendar.timegm(self.datetime), self.datetime)
                            )
                        except ValueError:
                            # Six digits each, but not a date and time (month 13, hour 25...)
                            self.datetime = None
                            self.isvalid = False
                            self.timestamp_malformed = True
                            log_warning(
                                f"Malformed date/time ({gps_fields[1]},{gps_fields[2]}) in GPS line"
                                f" ({gps_line}) - fix marked invalid"
                            )
                else:
                    # This happens with old tank dives when we can't get a good GPS fix
                    # Make up something plausible

                    # Also happens in some RevE code
                    start_datetime = time.strptime(start_date_str, "%m %d %y")
                    start_datetag = "%02d%02d%03d" % (
                        start_datetime.tm_mday,
                        start_datetime.tm_mon,
                        start_datetime.tm_year,
                    )
                    if gps_fields[0] == "$GPS1":
                        start_datetag = (
                            "%s000000" % start_datetag
                        )  # dive starts at midnight
                    elif gps_fields[0] == "$GPS2":
                        start_datetag = "%s001500" % start_datetag  # 15 minutes later
                    else:  # GPS
                        start_datetag = (
                            "%s010000" % start_datetag
                        )  # 45 minutes later at 1am
                    self.datetime = time.strptime(start_datetag, "%d%m%Y%H%M%S")
                    # deliberately report in raw_line format so you can edit the log file if this was a tank dive...
                    log_info(
                        "No datetime for %s; assuming %s"
                        % (gps_fields[0], time.strftime("%m%d%y,%H%M%S", self.datetime))
                    )
                try:
                    if len(gps_fields) == 7:
                        # This is from a SMS message
                        self.lat = float(gps_fields[3])
                        self.lon = float(gps_fields[4])
                        self.hdop = float(gps_fields[5])
                        self.final_fix_time = float(gps_fields[6])
                    else:
                        self.lat = float(gps_fields[3])
                        self.lon = float(gps_fields[4])
                        self.first_fix_time = float(gps_fields[5])
                        self.hdop = float(gps_fields[6])
                        self.final_fix_time = float(gps_fields[7])
                        self.magvar = float(gps_fields[8])
                        try:
                            # As of August, 2014 we report this additional data
                            #  9 - drift speed (m/s)
                            # 10 - drift heading (degrees true)
                            # 11 - number of satellites
                            # 12 - horizontal prediction of error (m)
                            self.drift_speed = float(gps_fields[9])
                            self.drift_heading = float(gps_fields[10])
                            self.n_satellites = int(gps_fields[11])
                            self.HPE = float(gps_fields[12])
                        except (ValueError, IndexError):
                            pass  # old GPS string
                except ValueError:
                    log_error(
                        "Invalid GPS line (%s) (%s)" % (gps_line, gps_fields), "exc"
                    )
                    self.isvalid = False

            elif (
                gps_fields[0] == "$GPS1"
                or gps_fields[0] == "$GPS2"
                and len(gps_fields) >= 6
            ):
                log_debug("%s,%s,%s" % (gps_fields[0], gps_fields[1], start_date_str))
                try:
                    self.datetime = Utils.fix_gps_rollover(
                        time.strptime(gps_fields[1] + start_date_str, "%H%M%S%m %d %y")
                    )
                    self.lat = float(gps_fields[2])
                    self.lon = float(gps_fields[3])
                    self.first_fix_time = int(gps_fields[4])
                    self.hdop = float(gps_fields[5])
                    self.final_fix_time = int(gps_fields[6])
                    if gps_fields[0] == "$GPS2":
                        self.magvar = float(gps_fields[7])
                    else:
                        self.magvar = None
                except ValueError:
                    log_error(
                        "Invalid GPS line (%s) (%s)" % (gps_line, gps_fields), "exc"
                    )
                    self.isvalid = False
            else:
                log_error("Invalid GPS (%s)" % gps_line)
                print("Invalid GPS (%s)" % gps_line)
                self.isvalid = False

        else:
            log_error("Invalid GPS (%s)" % gps_line)
            print("Invalid GPS (%s)" % gps_line)
            self.isvalid = False

    @property
    def fix_type(self) -> FixType:
        """The kind of fix this line reports, from its HDOP (see fix_type_from_hdop).

        Returns:
            The fix type - UNKNOWN when the HDOP couldn't be parsed.
        """
        # A line that isn't a GPS line at all never sets hdop
        return fix_type_from_hdop(getattr(self, "hdop", None))

    def position(self) -> FixPosition | None:
        """The fix's position and time, for code that needs all three.

        Returns:
            The lat, lon (ddmm.mmm) and time, or None when the fix is invalid or one of them
            couldn't be parsed.
        """
        if not self.isvalid or self.lat is None or self.lon is None or self.datetime is None:
            return None
        return FixPosition(self.lat, self.lon, self.datetime)

    def dump(self, fo:typing.TextIO=sys.stdout) -> None:
        """Prints out a GPS object in readable format.

        Args:
            fo: Where to print it.
        """
        if self.isvalid and self.datetime is not None:
            print(
                "  DateTime %s" % time.strftime("%m %d %y %H:%M:%S", self.datetime),
                file=fo,
            )
            print("       Lat %f" % self.lat, file=fo)
            print("       Lat %f" % self.lon, file=fo)
            print(
                " First Fix %s" % int(self.first_fix_time)
                if self.first_fix_time
                else "None",
                file=fo,
            )
            print(" HDOP      %f" % self.hdop, file=fo)
            print(" HPE       %f" % self.HPE, file=fo)
            print(
                " Final Fix %s" % int(self.final_fix_time)
                if self.final_fix_time
                else "None",
                file=fo,
            )
            if self.magvar:
                print("   Mag Var %f" % self.magvar, file=fo)
        else:
            print("Invalid GPS fix", file=fo)

    def __repr__(self) -> str:
        """Formats the fix as dump() prints it.

        Returns:
            The dump() text.
        """
        x = io.StringIO()
        self.dump(x)
        x.seek(0)
        return x.read()


# if __name__ == '__main__':
#     import doctest
#     import sys

#     # Force time and date to be in UTC
#     os.environ['TZ'] = 'UTC'
#     time.tzset()


#     base_opts = BaseOpts.BaseOptions(sys.argv)
#     BaseLogger("DataFiles", base_opts) # initializes BaseLog
#     log_info("performing testmod")

#     doctest.testmod(sys.modules[__name__])
