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

"""Runs through a glider's `current` symlink (the jailed-glider layout) match runs on the real path.

Jailed gliders run in /home/sgNNN/current, a relative symlink NewMission.py makes to the mission directory.
--mission_dir goes through BaseOpts.FullPathlib (expanduser().resolve()), so Base.py works on the real path
either way; these tests check that end to end, and NewMission's link building.
"""

import logging
import os
import pathlib
import re
import sys

import pytest
import testutils
import xarray as xr

import Base
import BaseNetCDF
import Bogue
import FlightModel
import NewMission
import Sensors
from BaseLog import BaseLogger

FIXTURE = pathlib.Path("testdata/sg272_NANOOS_Feb26_base")
BASE_ARGS = (
    "--verbose --local --no-notify_vis --plot_types none --skip_flight_model --force"
)


def _new_mission(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    glider_home: pathlib.Path,
    name: str,
) -> None:
    """Runs NewMission.py for glider_home/name, as a pilot would (it reads sys.argv).

    Args:
        monkeypatch: pytest's monkeypatch fixture.
        caplog: pytest's log capture - NewMission must log no warnings or errors.
        glider_home: The glider's home directory.
        name: The new mission directory, relative to glider_home.
    """
    monkeypatch.setattr(
        sys, "argv", ["NewMission.py", str(glider_home), name, "--no-initdb"]
    )
    # A fresh process in production - undo an earlier main()'s module state, as run_mission does
    Sensors.set_globals()
    BaseNetCDF.set_globals()
    FlightModel.set_globals()
    Base.set_globals()
    BaseLogger.reset()
    caplog.clear()
    assert NewMission.main() == 0
    BaseLogger.reset()
    assert [
        r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING
    ] == []


def _outputs(mission_dir: pathlib.Path) -> list[str]:
    """Lists a mission's files, relative to it, with run timestamps taken out of the names.

    Args:
        mission_dir: The mission directory.

    Returns:
        The sorted relative names.
    """
    return sorted(
        re.sub(r"baselog_\d+", "baselog_<time>", str(p.relative_to(mission_dir)))
        for p in mission_dir.rglob("*")
        if p.is_file()
    )


def _cache(mission_dir: pathlib.Path) -> str:
    """Reads a mission's processed_files.cache with the run times taken out.

    Args:
        mission_dir: The mission directory.

    Returns:
        The cache text.
    """
    text = (mission_dir / "processed_files.cache").read_text()
    return re.sub(r"\d\d:\d\d:\d\d \d+ \w+ \d{4} [A-Z]+", "<time>", text)


def test_new_mission_current_link(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """NewMission makes `current` a relative link to the mission, and moves it for the next one."""
    glider_home = tmp_path / "home" / "sg272"
    glider_home.mkdir(parents=True)
    current = glider_home / "current"

    _new_mission(monkeypatch, caplog, glider_home, "M1")
    assert current.is_symlink()
    assert current.readlink() == pathlib.Path("M1")
    assert current.resolve() == (glider_home / "M1").resolve()

    # A file in the current mission is carried forward to the next one
    (glider_home / "M1" / "sg_calib_constants.m").write_text("id_str = '272';\n")
    _new_mission(monkeypatch, caplog, glider_home, "M2")
    assert current.readlink() == pathlib.Path("M2")
    assert (
        glider_home / "M2" / "sg_calib_constants.m"
    ).read_text() == "id_str = '272';\n"


def test_base_through_current_matches_real_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Base.py run with --mission_dir <home>/current gives the same outputs as a run on the real path."""
    # Run A: the real path
    real_dir = tmp_path / "real" / "M1"
    real_dir.parent.mkdir()
    testutils.run_mission(
        FIXTURE,
        real_dir,
        Base.main,
        f"{BASE_ARGS} --mission_dir {real_dir}".split(),
        caplog,
        [""],
    )

    # Run B: the jailed layout - NewMission makes M1 and current; the runner passes current, unresolved
    glider_home = tmp_path / "home" / "sg272"
    glider_home.mkdir(parents=True)
    _new_mission(monkeypatch, caplog, glider_home, "M1")
    current = glider_home / "current"
    linked_dir = glider_home / "M1"
    for made in list(
        linked_dir.iterdir()
    ):  # run_mission copies the fixture into a fresh directory
        made.unlink()
    linked_dir.rmdir()
    caplog.clear()
    testutils.run_mission(
        FIXTURE,
        linked_dir,
        Base.main,
        f"{BASE_ARGS} --mission_dir {current}".split(),
        caplog,
        [""],
    )
    assert current.is_symlink()  # still the link, not replaced by a directory

    assert _outputs(linked_dir) == _outputs(real_dir)
    assert _cache(linked_dir) == _cache(real_dir)
    nc_names = sorted(p.name for p in real_dir.glob("*.nc"))
    assert nc_names
    for name in nc_names:
        with (
            xr.open_dataset(real_dir / name) as a,
            xr.open_dataset(linked_dir / name) as b,
        ):
            assert a.equals(b), name

    # Base worked on the real path (FullPathlib resolves it), not on .../current
    assert str(linked_dir.resolve()) in caplog.text
    assert f"{current}/" not in caplog.text


def test_bogue_through_current(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Bogue's .b. file lands in the real mission, named through the link (absolute(), not resolve() - as
    os.path.abspath was), for a relative name given from the glider's home."""
    glider_home = tmp_path / "home" / "sg272"
    (glider_home / "M1").mkdir(parents=True)
    (glider_home / "current").symlink_to("M1", target_is_directory=True)
    padding_block = bytes([26] * 128)  # a full block of ^Zs - Bogue drops it
    (glider_home / "M1" / "sg0002dz.x00").write_bytes(
        bytes(range(256)) + padding_block + bytes(range(100))
    )

    monkeypatch.chdir(glider_home)
    cleaned = Bogue.Bogue(os.path.join("current", "sg0002dz.x00"))  # noqa: PTH118 - a str name, as FileMgr passes

    assert cleaned == str(glider_home / "current" / "sg0002dz.b.x00")
    assert (
        glider_home / "M1" / "sg0002dz.b.x00"
    ).is_file()  # in the real directory, beside the original
