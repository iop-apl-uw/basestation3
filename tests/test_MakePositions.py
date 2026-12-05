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

"""Tests for MakePositions.py - the positions file."""

import pathlib

import BaseOpts
import MakePositions


def test_positions_mark_a_fix_that_is_not_gps_as_an_estimate(tmp_path: pathlib.Path) -> None:
    """A GPS fix is a measured position (IsEstimate 0); a no-fix line's last position or an acoustic one is 1."""
    mission_dir = tmp_path / "mission_dir"
    mission_dir.mkdir()
    calls = [
        ("10", "GPS,080825,011000,7151.800,-15205.900,33,1.5,36,12.7", 0),
        ("20", "GPS,080825,012000,7151.800,-15205.700,181,99.0,181,12.7", 1),
        ("30", "GPS,080825,013000,7140.000,-15100.000,0,4255.0,0,12.7", 2),
    ]
    (mission_dir / "comm.log").write_text(
        "".join(
            f"Connected at 2025-08-08T01:{minute}:00Z (sg250)\nlogged in\n"
            f"100:{cycle}:1:0:0:3:0:1549:2194:201:-60.9:-0.01:20.4:15.33:0.00:8.59:42.7:16.4:0.0:-1.1 {gps}\n"
            f"Disconnected at 2025-08-08T01:{minute}:30Z (normal)\n"
            for minute, gps, cycle in calls
        )
    )
    base_opts = BaseOpts.BaseOptions(
        "test", cmdline_args=["--mission_dir", str(mission_dir)], calling_module="MakePositions"
    )

    assert MakePositions.main(base_opts=base_opts) == 0

    lines = next(mission_dir.glob("SG_*_positions.txt")).read_text().splitlines()
    assert lines[0] == "%Fixtime,Latitude,Longitude,IsEstimate"
    # Newest first
    assert [(line.split(",")[0], line.split(",")[3]) for line in lines[1:]] == [
        ("2025-08-08T01:30:00Z", "1"),  # acoustic
        ("2025-08-08T01:20:00Z", "1"),  # no fix
        ("2025-08-08T01:10:00Z", "0"),  # GPS
    ]
