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

"""Sensor extension hooks are checked against the call each hook name always gets, once, at load."""

import pathlib
import sys
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from _pytest.logging import LogCaptureFixture

import BaseLog
import BaseNetCDF
import BaseOpts
import Sensors

_REPO = pathlib.Path(__file__).resolve().parent.parent

# Unique module stems - Utils.loadmodule caches by stem across the suite
_SENSOR_GOOD = """
def init_sensor(module_name, init_dict=None):
    init_dict[module_name] = {"logger_prefix": "zz"}
    return 0
def asc2eng(base_opts, module_name, datafile):
    return 0
def sensor_data_processing(*args):
    return 0
"""
_SENSOR_BAD_ASC2ENG = """
def init_sensor(module_name, init_dict=None):
    return 0
def asc2eng(base_opts, module_name):
    return 0
def remap_instrument_names(base_opts, module_name, names, **kwargs):
    return 0
"""
_SENSOR_BAD_INIT = """
def init_sensor(module_name):
    raise AssertionError("called")
def asc2eng(base_opts, module_name, datafile):
    return 0
"""
_LOGGER_BAD_INIT = """
def init_logger(module_name, init_dict, extra):
    raise AssertionError("called")
"""
_LOGGER_BAD_READER = """
def reader(file_names, nc_info_d):
    return None, None
def init_logger(module_name, init_dict=None):
    init_dict[module_name] = {"logger_prefix": "zy", "eng_file_reader": reader}
    return 0
def process_data_files(base_opts, module_name, calib_consts, fc, eng_files, other_files):
    return 0
"""


@pytest.fixture
def install(tmp_path: pathlib.Path) -> Iterator[MagicMock]:
    """A basestation install with an empty Sensors/.sensors, a group etc and a mission dir."""
    (tmp_path / "install" / "Sensors").mkdir(parents=True)
    (tmp_path / "install" / "Sensors" / ".sensors").write_text("# none\n")
    for d in ("group_etc", "mission_dir"):
        (tmp_path / d).mkdir()
    base_opts = MagicMock()
    base_opts.basestation_directory = tmp_path / "install"
    base_opts.group_etc = tmp_path / "group_etc"
    base_opts.mission_dir = tmp_path / "mission_dir"
    yield base_opts
    for name in list(sys.modules):
        if name.startswith("hooksig_"):
            del sys.modules[name]


def _write(where: pathlib.Path, sensors: str, modules: dict[str, str]) -> None:
    (where / ".sensors").write_text(sensors)
    for name, text in modules.items():
        (where / name).write_text(text)


def _errors(caplog: LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]


def test_mismatched_hooks_dropped_at_load(install: MagicMock, caplog: LogCaptureFixture) -> None:
    mission_dir = install.mission_dir
    _write(
        mission_dir,
        "hooksig_good.py,init_sensor,asc2eng,sensor_data_processing\n"
        "hooksig_bad_asc2eng.py,init_sensor,asc2eng,remap_instrument_names\n"
        "hooksig_bad_init.py,init_sensor,asc2eng\n",
        {
            "hooksig_good.py": _SENSOR_GOOD,
            "hooksig_bad_asc2eng.py": _SENSOR_BAD_ASC2ENG,
            "hooksig_bad_init.py": _SENSOR_BAD_INIT,
        },
    )
    with caplog.at_level("INFO"):
        se_dict, ret = Sensors.SensorExtensions(install).init_sensor_extensions()
    assert ret == 0
    good = se_dict[str(mission_dir / "hooksig_good.py")]
    assert {"init_sensor", "asc2eng", "sensor_data_processing"} <= good.keys()
    assert good["logger_prefix"] == "zz"
    bad_asc2eng = se_dict[str(mission_dir / "hooksig_bad_asc2eng.py")]
    assert "asc2eng" not in bad_asc2eng and {"init_sensor", "remap_instrument_names"} <= bad_asc2eng.keys()
    assert str(mission_dir / "hooksig_bad_init.py") not in se_dict
    errors = _errors(caplog)
    assert len(errors) == 2
    assert "hooksig_bad_asc2eng.py asc2eng() can't be called: too many positional arguments" in errors[0]
    assert errors[0].endswith("- skipping asc2eng")
    assert "hooksig_bad_init.py init_sensor() can't be called: too many positional arguments" in errors[1]
    assert errors[1].endswith("- skipping the extension")
    assert "Traceback" not in caplog.text


def test_group_etc_logger_checked(install: MagicMock, caplog: LogCaptureFixture) -> None:
    """Group etc modules (e.g. noaaosu's wispr_ext.py) get the same check."""
    group_etc = install.group_etc
    _write(
        group_etc,
        "hooksig_logger_bad_init.py,init_logger\nhooksig_logger_bad_reader.py,init_logger,process_data_files\n",
        {"hooksig_logger_bad_init.py": _LOGGER_BAD_INIT, "hooksig_logger_bad_reader.py": _LOGGER_BAD_READER},
    )
    with caplog.at_level("INFO"):
        se_dict, ret = Sensors.SensorExtensions(install).init_sensor_extensions()
    assert ret == 0
    assert str(group_etc / "hooksig_logger_bad_init.py") not in se_dict
    reader_ext = se_dict[str(group_etc / "hooksig_logger_bad_reader.py")]
    assert reader_ext["logger_prefix"] == "zy" and "process_data_files" in reader_ext
    assert "eng_file_reader" not in reader_ext  # from init_logger's dict, but it can't take 3 arguments
    errors = _errors(caplog)
    assert len(errors) == 2
    assert "hooksig_logger_bad_init.py init_logger() can't be called" in errors[0]
    assert "hooksig_logger_bad_reader.py eng_file_reader() can't be called" in errors[1]


def test_check_hooks_skips_unknown_and_non_callable() -> None:
    hooks: dict[str, object] = {"logger_prefix": "zz", "not_a_hook": lambda: 0, "asc2eng": None}
    assert Sensors.check_hooks("m", hooks, list(hooks))
    assert set(hooks) == {"logger_prefix", "not_a_hook", "asc2eng"}


def test_shipped_sensor_hooks_fit(tmp_path: pathlib.Path, caplog: LogCaptureFixture) -> None:
    """Every hook the shipped Sensors/.sensors lists (and every eng_file_reader an init_logger registers) takes
    the call its name gets - nothing is dropped."""
    Sensors.set_globals()
    BaseNetCDF.set_globals()
    BaseLog.BaseLogger.reset()
    mission_dir = tmp_path / "mission_dir"
    mission_dir.mkdir()
    base_opts = BaseOpts.BaseOptions("t", cmdline_args=["--mission_dir", str(mission_dir)], calling_module="Base")
    try:
        with caplog.at_level("INFO"):
            se_dict, ret = Sensors.init_extensions(base_opts)
        assert ret == 0
        assert "can't be called" not in caplog.text
        listed = [
            line.split(",")
            for line in (_REPO / "Sensors" / ".sensors").read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
        assert listed
        for name, *hooks in listed:
            ext = se_dict[str(_REPO / "Sensors" / name)]
            assert set(hooks) <= ext.keys(), name
        readers = [ext["eng_file_reader"] for ext in se_dict.values() if "eng_file_reader" in ext]
        assert readers  # the payload/cp/legato logdev loggers register one
    finally:
        Sensors.set_globals()
        BaseNetCDF.set_globals()


def test_conf_file_process_data_files_takes_base_call(tmp_path: pathlib.Path) -> None:
    """Regression: the .cnf handler (echo.cnf) didn't take the calib_consts Base.py passes every logger's
    process_data_files, so a logdev .cnf logger's data file raised a TypeError."""
    src = tmp_path / "es1234a.x"
    src.write_text("data")
    fc = MagicMock()
    fc.is_down_data.return_value = True
    fc.full_filename.return_value = str(src)
    fc.mk_base_datfile_name.return_value = str(tmp_path / "es1234a.dat")
    other: list[str] = []
    # The call Base.py makes, through process_logger_func: (base_opts, module_name, calib_consts, fc, eng, other)
    assert Sensors.conf_file_process_data_files(MagicMock(), "echo.cnf", {}, fc, [], other) == 0
    assert other == [str(tmp_path / "es1234a.dat")] and (tmp_path / "es1234a.dat").exists()
