# -*- python-fmt -*-

## Copyright (c) 2024, 2025, 2026  University of Washington.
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

import pathlib
from collections.abc import Callable

import pytest
import testutils

import tools.GetCodaMeta
import tools.GetLegatoPressCorr
import tools.GetOptodeConstants
import tools.GetQSPConstants
import tools.GetTridenteChannels
import tools.PlotBathy

test_cases = (
    (
        tools.GetCodaMeta.main,
        "pt2720005.cap",
        [
            "calibcomm_codaTODO='RBRcoda serialnum:237923 temp15:2025-03-15T13:54:16Z doxy24:2025-03-20T11:35:41Z opt_05:2025-03-03T14:18:09Z';",
            "codaTODO_c0=0.000032;",
        ],
        [""],
    ),
    (
        tools.GetLegatoPressCorr.main,
        "pt2720005.cap",
        ["legato_cond_press_correction = 0;"],
        [""],
    ),
    (
        tools.GetTridenteChannels.main,
        "pt2720005.cap",
        [
            "calibcomm_tridentebb700bb470chla470='RBRtridente serialnum:238008 backscatter_00:2025-03-12T13:01:47Z backscatter_01:2025-03-12T13:06:10Z chlorophyll_00:2025-03-11T12:40:47Z';"
        ],
        [""],
    ),
    (
        tools.GetOptodeConstants.main,
        "pt2630012.cap",
        [
            "calibcomm_optode = 'Optode 4831 SN: 940  Foil ID: 1824M calibrated ??/??/????';",
            "optode_PhaseCoef0 = -2.734;",
        ],
        [""],
    ),
)


@pytest.mark.parametrize(
    "entry_point,selftest,required_msgs,allowed_msgs",
    test_cases,
)
def test_selftest(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], entry_point: Callable[[list[str]], int], selftest: str, required_msgs: list[str], allowed_msgs: list[str]) -> None:
    data_dir = pathlib.Path("testdata/sg272_NANOOS_Feb26_tools")
    mission_dir = tmp_path / "mission_dir"
    st = mission_dir / selftest

    testutils.run_mission(
        data_dir,
        mission_dir,
        entry_point,
        f"--verbose  {st}".split(),
        caplog,
        allowed_msgs,
        required_msgs=required_msgs,
        capsys=capsys,
    )


def test_plot_bathymap(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    data_dir = pathlib.Path("testdata/sg272_NANOOS_Feb26_tools")
    mission_dir = tmp_path / "mission_dir"

    bathy_maps = ""
    for ii in range(1, 4):
        b_map = mission_dir / f"bathymap.00{ii}"
        bathy_maps += f"{b_map} "

    testutils.run_mission(
        data_dir,
        mission_dir,
        tools.PlotBathy.main,
        f"--verbose  {bathy_maps}".split(),
        caplog,
        [""],
    )
    # One PNG and KML overlay per bathymap (all three were written to bathymap.png)
    kml = (mission_dir / "bathymap.kml").read_text()
    for ii in range(1, 4):
        assert (mission_dir / f"bathymap.00{ii}.png").exists()
        assert f"<href>bathymap.00{ii}.png</href>" in kml
    assert not (mission_dir / "bathymap.png").exists()


# A pre-launch sensor metadata capture: each sensor's selftest run from its
# "------ <name> ------" menu rather than the "*** <name> * <type>" sections of a
# glider selftest. The tridente's menu is named "trident".
sensor_menu_cases = (
    (
        tools.GetOptodeConstants.main,
        [
            "calibcomm_optode = 'Optode 4831 SN: 595  Foil ID: 1517 calibrated ??/??/????';",
            "optode_PhaseCoef0 = -0.925;",
            "optode_FoilCoefA0 = -2.67928e-06;",
            "optode_SVU_enabled = 1;",
        ],
        [""],
    ),
    (
        tools.GetQSPConstants.main,
        [
            "calibcomm_qsp = 'Biospherical QSP2150A SN 50225, mode C (in water), cal 0.001034 V/(uE/m2/sec)';",
            "qsp_mode = 'C';",
            "qsp_cal_factor = 0.001034;",
            "qsp_immersion = 0.566400;",
            "qsp_dark = 0.010313;",
            "qsp_units = 'uE/m2/sec';",
        ],
        [""],
    ),
    (
        tools.GetTridenteChannels.main,
        [
            "calibcomm_tridentebb700chla470fdom365='RBRtridente serialnum:241985 backscatter_00:2026-03-27T15:08:51Z chlorophyll_00:2026-03-25T19:53:46Z fdom_00:2026-03-26T13:57:37Z';"
        ],
        [""],
    ),
    (tools.GetCodaMeta.main, ["No Coda channels found"], [""]),
    (tools.GetLegatoPressCorr.main, ["Did not find legato meta data"], ["Did not find legato meta data"]),
)


@pytest.mark.parametrize(
    "entry_point,required_msgs,allowed_msgs",
    sensor_menu_cases,
)
def test_sensor_menu_capture(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], entry_point: Callable[[list[str]], int], required_msgs: list[str], allowed_msgs: list[str]) -> None:
    data_dir = pathlib.Path("testdata/sg627_sensormetadata")
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        entry_point,
        ["--verbose", str(mission_dir / "sg627_sensormetadata.cap")],
        caplog,
        allowed_msgs,
        required_msgs=required_msgs,
        capsys=capsys,
    )


def test_qsp_section_skips_other_sensor_menus() -> None:
    lines = [
        "------ AA4831 ------",
        "Calibration Mode = A",
        "------ QSP2150 ------",
        "Biospherical Instruments Inc: Digital Log Engine v: 2.07",
        "Calibration Mode = C",
        "------ QSP2150 ------",
        "Calibration Mode = D",
    ]
    assert tools.GetQSPConstants.parse_settings(tools.GetQSPConstants.qsp_section(lines)) == {"mode": "C"}


def test_qsp_section_menu_at_end_of_capture() -> None:
    lines = ["------ QSP2150 ------", "Calibration Factor for digital output: 0.001", "Calibration Mode = B"]
    assert tools.GetQSPConstants.parse_settings(tools.GetQSPConstants.qsp_section(lines)) == {
        "cal_factor": "0.001",
        "mode": "B",
    }


def test_tridente_sections_split_on_both_header_styles() -> None:
    lines = ["a", "*** tridente * tridente", "b", "------ trident ------", "c", "------ Sensors menu ------"]
    assert tools.GetTridenteChannels.capture_sections(lines) == [["a"], ["b"], ["c"], []]
