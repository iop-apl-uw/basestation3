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

"""MissionCallStats with a comm.log that has no dive numbers yet."""

import time
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import numpy as np
import pytest

import BaseOpts
import CommLog
import PlotUtilsPlotly
import RudicsLog
from Plotting import MissionCallStats


def test_no_dive_numbers_skips_plot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Calls without a dive number (e.g. a new deployment's selftests) don't raise.

    sg627 2026-10-09: interp1d was handed empty arrays (ValueError in scipy's _reshape_yi).
    """
    comm_log = SimpleNamespace(sessions=[SimpleNamespace(dive_num=None), SimpleNamespace(dive_num=None)])
    monkeypatch.setattr(CommLog, "process_comm_log", lambda *_args, **_kw: (comm_log, None, None, None, None))
    messages: list[str] = []
    monkeypatch.setattr(MissionCallStats, "log_info", messages.append, raising=False)
    base_opts = cast("BaseOpts.BaseOptions", SimpleNamespace(mission_dir=tmp_path))
    assert MissionCallStats.mission_callstats(base_opts, "sg627") == ([], [])
    assert messages == ["No calls with a dive number in comm.log yet - skipping mission_callstats"]


def test_tally_transfers_mixed_protocols() -> None:
    """Each file's seconds come from its own bytes - raw and X/YMODEM files can share a session.

    X/YMODEM seconds used to be the type's running total over bps, so each later fragment of a type counted
    the earlier ones again.
    """
    block = CommLog.file_transfered_nt
    stats = CommLog.file_stats_nt
    session = {
        "sg0042dz.x00": 8192,  # raw
        "sg0042dz.x01": [block(1, 4096), block(2, 4096)],  # X/YMODEM
        "sg0042dz.x02": [block(1, 1024)],  # X/YMODEM
        "sg0042pz.x00": [block(1, 2048)],  # a pdoscmds transfer, X/YMODEM
    }
    session_stats = {
        "sg0042dz.x00": stats(8192, 8192, 8192, 1024),
        "sg0042dz.x01": stats(8192, 8192, 8192, 512),
        "sg0042dz.x02": stats(1024, 1024, 1024, 512),
        "sg0042pz.x00": stats(2048, 2048, 2048, 256),
    }
    tots, counts, secs, bytes_v, secs_v = MissionCallStats.tally_transfers([session], [session_stats])
    assert list(tots) == ["sgd", "sgp"]
    assert tots["sgd"][0] == 8192 + 8192 + 1024 and counts["sgd"][0] == 3
    assert secs["sgd"][0] == 8192 / 1024 + 8192 / 512 + 1024 / 512  # 8 + 16 + 2 (was 8 + 16 + 34)
    assert secs["sgp"][0] == 2048 / 256
    assert bytes_v[0] == 8192 + 8192 + 1024 + 2048 and secs_v[0] == 8 + 16 + 2 + 8


def test_file_type_tag() -> None:
    assert MissionCallStats.file_type_tag("sg0042dz.x01") == "sgd"
    assert MissionCallStats.file_type_tag("sc0042az.x00") == "scd"  # a/b casts count as data
    assert MissionCallStats.file_type_tag("sg0042lz.x00") == "sgl"
    assert MissionCallStats.file_type_tag("cmdfile") is None


# sg686 2026_09_18_TH_Line, 2026-12-09 03:35Z: the whole call, and its rudicsd lines
_SG686_COMM_LOG = (
    "Connected at 2026-12-09T03:35:05Z (sg686)\n"
    "logged in\n"
    "486:0:2:0:14:281:-2:162:2052:1415:-60.6:1.19:12.1:15.00:15.09:8.16:61.5:16.3:33.4:24.5 GPS,091226,033121,4102.480,-12500.285,40,0.8,43,15.0\n"
    "ver=67.01,rev=7354M,frag=8,launch=180926:145006\n"
    "Iridium bars: 5 geolocation: 4104.680176,-12459.053711,030316,180345\n"
    "2026-12-09T03:35:31Z [sg686] Sending 351 bytes of cmdfile\n"
    "2026-12-09T03:35:31Z [sg686] Sent 351 bytes of cmdfile\n"
    "Parsed GO from cmdfile\n"
    "2026-12-09T03:35:43Z [sg686] ready to receive 5 files\n"
    "2026-12-09T03:35:47Z [sg686] Receiving 8192 bytes of sg0486dz.x00\n"
    "2026-12-09T03:36:11Z [sg686] Received 8192 bytes of sg0486dz.x00 (342.7 Bps)\n"
    "2026-12-09T03:36:11Z [sg686] OK\n"
    "2026-12-09T03:36:13Z [sg686] Receiving 8192 bytes of sg0486dz.x01\n"
    "2026-12-09T03:36:37Z [sg686] Received 8192 bytes of sg0486dz.x01 (344.3 Bps)\n"
    "2026-12-09T03:36:37Z [sg686] OK\n"
    "2026-12-09T03:36:39Z [sg686] Receiving 3280 bytes of sg0486dz.x02\n"
    "2026-12-09T03:36:49Z [sg686] Received 3280 bytes of sg0486dz.x02 (339.6 Bps)\n"
    "2026-12-09T03:36:49Z [sg686] OK\n"
    "2026-12-09T03:36:50Z [sg686] Receiving 8192 bytes of sg0486lz.x00\n"
    "2026-12-09T03:37:16Z [sg686] Received 8192 bytes of sg0486lz.x00 (326.9 Bps)\n"
    "2026-12-09T03:37:16Z [sg686] OK\n"
    "2026-12-09T03:37:18Z [sg686] Receiving 1699 bytes of sg0486lz.x01\n"
    "2026-12-09T03:37:22Z [sg686] Received 1699 bytes of sg0486lz.x01 (344.8 Bps)\n"
    "2026-12-09T03:37:22Z [sg686] OK\n"
    "2026-12-09T03:37:27Z [sg686] ready to receive 2 files\n"
    "2026-12-09T03:37:29Z [sg686] Receiving 7168 bytes of sc0486ag.x\n"
    "2026-12-09T03:37:52Z [sg686] Received 7168 bytes of sc0486ag.x (311.4 Bps)\n"
    "2026-12-09T03:37:52Z [sg686] OK\n"
    "2026-12-09T03:37:54Z [sg686] Receiving 8192 bytes of sc0486bg.x\n"
    "2026-12-09T03:38:18Z [sg686] Received 8192 bytes of sc0486bg.x (338.8 Bps)\n"
    "2026-12-09T03:38:18Z [sg686] OK\n"
    "486:0:2:0:14:281:1 logout\n"
    "Disconnected at 2026-12-09T03:38:24Z (normal)\n"
    "\n"
    "\n"
)
_SG686_RUDICS = """\
2026-12-09T03:35:00.401758+00:00 seaglider rudicsd[701110]: Starting up
2026-12-09T03:35:08.297871+00:00 seaglider rudicsd[701110]: /dev/pts/0: user sg686 logged in (uid 3906) UnixEpoch: 1796787308s
2026-12-09T03:38:24.856416+00:00 seaglider rudicsd[701110]: Rudics daemon shutdown[12.47.179.51]: User: sg686 Ended: logout UnixEpoch: 1796787504s Duration: 204s Received: 45820 bytes Sent: 1214 bytes
"""


def _sg686_mission(tmp_path: Path, rudics: bool) -> tuple[Path, list[CommLog.ConnectSession]]:
    mission_dir = tmp_path / "mission_dir"
    mission_dir.mkdir()
    (mission_dir / "comm.log").write_text(_SG686_COMM_LOG)
    if rudics:
        (mission_dir / RudicsLog.MISSION_RUDICS_LOG).write_text(_SG686_RUDICS)
    base_opts = MagicMock()
    base_opts.mission_dir = mission_dir
    comm_log, *_ = CommLog.process_comm_log(mission_dir / "comm.log", base_opts)
    assert comm_log is not None
    return mission_dir, comm_log.sessions


def test_call_overhead(tmp_path: Path) -> None:
    """The 03:35Z call: of the 905 bytes from the glider that aren't files, comm.log accounts for 680."""
    mission_dir, sessions = _sg686_mission(tmp_path, rudics=True)
    calls = RudicsLog.read_mission_calls(mission_dir)
    overhead = MissionCallStats.call_overhead(sessions + sessions, [calls[0], None])
    assert overhead.received[0] == 45820 and overhead.sent[0] == 1214
    assert overhead.from_text[0] == 316
    assert overhead.from_framing[0] == 7 * CommLog.RAWRCV_HEADER_BYTES  # 364
    assert overhead.from_other[0] == 45820 - 44915 - 316 - 364  # 225
    assert overhead.to_framing[0] == 36
    assert overhead.to_other[0] == 1214 - 351 - 36  # 827
    assert all(np.isnan(getattr(overhead, part)[1]) for part in MissionCallStats.CallOverhead._fields)


def test_call_overhead_more_than_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """comm.log accounting for more than rudicsd counted is kept (negative), and logged."""
    messages: list[str] = []
    monkeypatch.setattr(MissionCallStats, "log_debug", messages.append)
    session = CommLog.ConnectSession(time.gmtime(0), None)
    session.transfered_size = {"cmdfile": 500}
    session.transfer_direction = {"cmdfile": "received"}
    call = RudicsLog.RudicsCall(1, received=10, sent=100)
    overhead = MissionCallStats.call_overhead([session], [call])
    assert overhead.to_other[0] == -400 and overhead.from_other[0] == 10
    assert len(messages) == 1 and "accounts for more than rudicsd counted" in messages[0]


@pytest.mark.parametrize("rudics", [True, False])
def test_plot_overhead_traces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rudics: bool) -> None:
    """The Overhead traces and button come with the mission's rudics.log byte counts; without them, nothing."""
    mission_dir, _ = _sg686_mission(tmp_path, rudics)
    monkeypatch.setattr(PlotUtilsPlotly, "write_output_files", lambda *_args, **_kw: [])
    base_opts = MagicMock()
    base_opts.mission_dir = mission_dir
    figs, _ = MissionCallStats.mission_callstats(base_opts, "sg686")
    names = [trace.name for trace in figs[0].data if trace.name.startswith("Overhead")]
    buttons = [button.label for button in figs[0].layout.updatemenus[0].buttons]
    if rudics:
        assert names == [
            "Overhead glider text (bytes)",
            "Overhead framing from glider (bytes)",
            "Overhead other from glider (bytes)",
            "Overhead framing to glider (bytes)",
            "Overhead other to glider (bytes)",
        ]
        assert "Overhead" in buttons
        assert figs[0].data[[t.name for t in figs[0].data].index(names[2])].y[0] == 225
    else:
        assert names == []
        assert "Overhead" not in buttons
