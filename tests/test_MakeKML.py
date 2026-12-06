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

import logging
import pathlib
import shutil
import time
import zipfile

import numpy as np
import pandas as pd
import pytest
import testutils

import BaseOpts
import GPS
import MakeKML
import Utils

TRACK_VARS = ["ctd_depth", "longitude", "latitude", "ctd_time"]


def test_complete_track_points_drops_rows_with_any_nan() -> None:
    """NaNs in different rows per column must not leave the columns different lengths.

    Dropping them column by column made depth shorter than time, and
    printDive indexed past its end (IndexError, sg274 2026-09-21).
    """
    nan = np.nan
    dive_track = pd.DataFrame(
        {
            "ctd_depth": [1.0, nan, 3.0, 4.0, 5.0],
            "longitude": [-122.1, -122.2, nan, -122.4, -122.5],
            "latitude": [47.1, 47.2, 47.3, 47.4, nan],
            "ctd_time": [10.0, 20.0, 30.0, 40.0, 50.0],
        }
    )
    vectors = MakeKML.complete_track_points(dive_track, TRACK_VARS)

    assert vectors is not None
    depth, lon, lat, time_vals = vectors
    assert len(depth) == len(lon) == len(lat) == len(time_vals) == 2
    np.testing.assert_array_equal(time_vals, [10.0, 40.0])
    np.testing.assert_array_equal(depth, [1.0, 4.0])


def test_complete_track_points_none_when_no_complete_row() -> None:
    dive_track = pd.DataFrame(
        {
            "ctd_depth": [1.0, np.nan],
            "longitude": [np.nan, -122.2],
            "latitude": [47.1, 47.2],
            "ctd_time": [10.0, 20.0],
        }
    )
    assert MakeKML.complete_track_points(dive_track, TRACK_VARS) is None


def test_print_targets_skips_bad_target_line(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A target with blank coordinates is warned about and skipped, the rest are written.

    sg676 ARIA2026_backup (2026-02-02, release 3.0.6) had `ESCAPE lat= lon= ...`, which raised
    a ValueError in printTargets before d110515 added the input checks.
    """
    import io

    import Base  # noqa: F401 - normal import order

    targets = tmp_path / "targets"
    targets.write_text(
        "T1 lat=-6805.787 lon=-6956.447 radius=500 goto=T1 escape=T2\n"
        "ESCAPE lat= lon= radius=1000 goto=ESCAPE escape=ESCAPE\n"
    )
    fo = io.StringIO()
    with caplog.at_level(logging.WARNING):
        MakeKML.printTargets("T1", False, targets, 676, True, fo)
    kml = fo.getvalue()
    assert "<name>T1</name>" in kml
    assert "<name>ESCAPE</name>" not in kml
    assert f"Failed to convert lat= (could not convert string to float: '') (file:{targets}, lineno:2" in caplog.text
    assert "Traceback" not in caplog.text


def test_main_without_parquet_reads_the_netcdf_files(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """With kml_use_parquet off, the dive netCDF files (Paths) are read - printDive only took a str
    and sent each Path down the parquet branch (AttributeError)."""
    mission_dir = tmp_path / "mission_dir"
    shutil.copytree("testdata/sg236_NANOOS_May23_netcdfs", mission_dir)
    shutil.copy(pathlib.Path("testdata/sg236_NANOOS_May23") / "sg_calib_constants.m", mission_dir)
    base_opts = BaseOpts.BaseOptions(
        "test", cmdline_args=["--mission_dir", str(mission_dir), "--no-kml_use_parquet"], calling_module="MakeKML"
    )
    processed: list[pathlib.Path] = []
    with caplog.at_level(logging.ERROR):
        assert MakeKML.main(base_opts, None, processed) == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    with zipfile.ZipFile(mission_dir / "sg236.kmz") as kmz:
        kml = kmz.read(kmz.namelist()[0]).decode()
    assert all(f"SG236 dive {d:03d} end" in kml for d in range(1, 6))


def test_find_dive_df_follows_the_dive() -> None:
    """The frame with the dive's displacements, when they change dimension during the mission."""
    nan = np.nan
    a = pd.DataFrame({"trajectory": [1, 2], "north_displacement": [10.0, nan]})
    b = pd.DataFrame({"trajectory": [1, 2], "north_displacement": [nan, 20.0]})
    pq_df_c = Utils.PandasCollection({"sg_data_point": a, "ctd_data_point": b})
    for dive, value in ((1, 10.0), (2, 20.0)):
        pq_df = MakeKML.find_dive_df(pq_df_c, dive, "north_displacement")
        assert MakeKML.get_df_var(pq_df, dive, "north_displacement").tolist() == [value]
    assert MakeKML.find_dive_df(pq_df_c, 1, "east_displacement") is None


def test_kml_is_the_same_when_the_ctd_changes_dimension(tmp_path: pathlib.Path) -> None:
    """The KML from the parquet files doesn't depend on which dimension each dive's CTD results are on."""
    kmls = []
    for name, moved in (("moved", (360, 361)), ("not_moved", ())):
        mission_dir = tmp_path / name
        testutils.migrated_mission(mission_dir, moved)
        (mission_dir / "sg_calib_constants.m").write_text("id_str='283';\nmission_title='test';\n")
        testutils.write_parquet(mission_dir)
        base_opts = BaseOpts.BaseOptions(
            "test",
            cmdline_args=["--mission_dir", str(mission_dir), "--parquet_directory", str(mission_dir / "parquet")],
            calling_module="MakeKML",
        )
        assert MakeKML.main(base_opts, None, []) == 0
        with zipfile.ZipFile(next(mission_dir.glob("*.kmz"))) as kmz:
            kmls.append(kmz.read(kmz.namelist()[0]).decode())
    assert "dive 361 end" in kmls[0]
    assert kmls[0] == kmls[1]


@pytest.mark.parametrize(
    ("fix_type", "description", "row"),
    [
        (None, "GPS fix at {t}", None),
        (GPS.FixType.GPS, "GPS fix at {t}", None),
        (GPS.FixType.NO_FIX, "Position at {t} (no fix - last position)", "no fix"),
        (GPS.FixType.ACOUSTIC, "Position at {t} (acoustic fix)", "acoustic"),
    ],
)
def test_surface_placemark_names_a_fix_that_is_not_gps(
    fix_type: GPS.FixType | None, description: str, row: str | None
) -> None:
    """A surface placemark says when its position isn't a GPS fix, in the description and a balloon row."""
    position = MakeKML.surface_pos(-152.095, 71.863, 1754617200.0, 100, 3, None, fix_type)
    text, pairs = MakeKML.surface_placemark_text(position, 250)
    # The zone name of a UTC time is "UTC" on macOS, "GMT" on Linux
    assert text == description.format(t=time.strftime("%H:%M:%S %m/%d/%y %Z", time.gmtime(1754617200.0)))
    assert "01:40:00 08/08/25" in text
    assert dict(pairs).get("Fix type") == row
    last_text, _ = MakeKML.surface_placemark_text(position, 250, last=True)
    assert last_text.startswith("Last GPS fix at" if row is None else "Last position at")


def test_last_position_placemark_shows_its_own_sms() -> None:
    """The last position's ViaSMS row is its own (it read a leftover loop variable)."""
    position = MakeKML.surface_pos(-152.095, 71.863, 1754617200.0, 100, 3, "FixType:Iridium", GPS.FixType.IRIDIUM)
    _, pairs = MakeKML.surface_placemark_text(position, 250, last=True)
    assert dict(pairs)["ViaSMS"] == "FixType:Iridium"
