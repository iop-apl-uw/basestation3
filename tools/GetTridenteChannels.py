#! /usr/bin/env python
# -*- python-fmt -*-
## Copyright (c) 2023, 2024, 2025, 2026  University of Washington.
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

"""Prints the Tridente channels and their calibration from a selftest capture, for sg_calib_constants.m."""

import collections
import pathlib
import pdb
import re
import sys
import time
import traceback

sys.path.append(str(pathlib.Path(__file__).resolve().parent.parent))

import BaseOpts
import Utils2
from BaseLog import BaseLogger, log_error

# Options
DEBUG_PDB = False

known_labels = (
    "backscatter_00",
    "backscatter_01",
    "backscatter_02",
    "chlorophyll_00",
    "chlorophyll_01",
    "chlorophyll_02",
    "fdom_00",
    "fdom_01",
    "fdom_03",
    "turbidity_00",
    "turbidity_01",
    "turbidity_02",
)
known_typs = ("turb15", "turb21", "turb23", "fluo49", "fluo46")

# A section header in a selftest capture: "*** <name> * <type>" (older selftests) or
# "------ <name> ------" (the sensor menus, e.g. a pre-launch sensor metadata capture)
SECTION_HEADER = re.compile(r"^(\*\*\*|-{3,}\s.*\s-{3,}\s*$)")
TRIDENTE_ID = re.compile(r"id model\s*=\s*RBRtridente\b")


def capture_sections(lines: list[str]) -> list[list[str]]:
    """Splits a capture into its sections.

    The sensor's name in a header is set when the glider is configured ("tridente",
    "trident", "tridentebb700..."), so callers pick a section by its content.

    Args:
        lines: The capture, one string per line.

    Returns:
        The lines between consecutive section headers (headers left out); the lines
        before the first header are the first section.
    """
    sections: list[list[str]] = [[]]
    for line in lines:
        if SECTION_HEADER.match(line):
            sections.append([])
        else:
            sections[-1].append(line)
    return sections


def main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """Prints a capture's Tridente channel lines for sg_calib_constants.m.

    Args:
        cmdline_args: The command line arguments.

    Returns:
        0 for success, 1 for an error.
    """
    base_opts = BaseOpts.BaseOptions(
        "Get Tridente channels and calibration from a Seaglider selftest capture file",
        cmdline_args=cmdline_args,
        additional_arguments={
            "capture": BaseOpts.options_t(
                None,
                {
                    "GetTridenteChannels",
                },
                ("capture",),
                BaseOpts.FullPathlib,
                {
                    "help": "Seaglider self-test capture",
                    "action": BaseOpts.FullPathlibAction,
                },
            ),
        },
    )

    global DEBUG_PDB
    DEBUG_PDB = base_opts.debug_pdb

    BaseLogger(base_opts)

    channels: dict[int, dict[str, str]] = collections.defaultdict(dict)
    model = serial_num = None
    try:
        lines = base_opts.capture.read_bytes().decode("utf-8", errors="replace").splitlines()
        for section in capture_sections(lines):
            if not any(TRIDENTE_ID.search(line) for line in section):
                continue
            for raw in section:
                s = raw.rstrip().removeprefix("Ready:").lstrip()
                if s.startswith("calibration "):
                    for sensor_line in s.split("||"):
                        try:
                            sensor_str, tail = sensor_line.split(" ", 2)[1:]
                            sensor = int(sensor_str)
                        except Exception:
                            continue
                        if not tail:
                            continue
                        splits = tail.split(",")
                        for ss in splits:
                            k, v = (x.strip() for x in ss.split("="))
                            if k == "label" and v not in known_labels:
                                break
                            if k == "datetime":
                                channels[sensor]["datetime"] = time.strftime(
                                    "%Y-%m-%dT%H:%M:%SZ",
                                    time.strptime(v, "%Y%m%d%H%M%S"),
                                )
                elif s.startswith("channel "):
                    for channel_line in s.split("||"):
                        try:
                            channel_str, tail = channel_line.split(" ", 2)[1:]
                            channel = int(channel_str)
                        except Exception:
                            continue
                        splits = tail.split(",")
                        for ss in splits:
                            k, v = (x.strip() for x in ss.split("="))
                            if k == "type":
                                if v not in known_typs:
                                    break
                                channels[channel]["typ"] = v
                            if k == "label":
                                channels[channel]["label"] = v
                elif s.startswith("sensor "):
                    for sensor_line in s.split("||"):
                        try:
                            sensor_str, tail = sensor_line.split(" ", 2)[1:]
                            sensor = int(sensor_str)
                        except Exception:
                            continue
                        if not tail:
                            continue
                        if sensor not in channels:
                            break
                        splits = tail.split(",")
                        for ss in splits:
                            k, v = (x.strip() for x in ss.split("="))
                            if k == "wavelength":
                                channels[sensor]["wavelength"] = v
                elif s.startswith("id model"):
                    for ss in s.split(","):
                        k, v = (x.rstrip().lstrip() for x in ss.split("="))
                        if k == "id model" and v == "RBRtridente":
                            model = v
                        elif k == "serial":
                            serial_num = v
                    if model is None or serial_num is None:
                        model = serial_num = None
        calib_comm = ""
        if model is not None:
            calib_comm += f"{model} "
        if serial_num is not None:
            calib_comm += f"serialnum:{serial_num} "
        found_one = None
        instrument_name = ""

        for channel, values in channels.items():
            if all(x in values for x in ("typ", "label", "wavelength", "datetime")):
                if not found_one:
                    found_one = True
                    print("Tridente channels found")
                print(f"{channel}:{values}")
                calib_comm += f"{values['label']}:{values['datetime']} "
                wl = values["wavelength"][:3]
                if values["label"].startswith("back"):
                    instrument_name += f"bb{wl}"
                elif values["label"].startswith("chlo"):
                    instrument_name += f"chla{wl}"
                elif values["label"].startswith("fdom"):
                    instrument_name += f"fdom{wl}"
                elif values["label"].startswith("tu"):
                    instrument_name += f"tu{wl}"
                else:
                    instrument_name += "UNKNOWN"

        if not found_one:
            print("No Tridente channels found")

        if calib_comm:
            print("Add to sg_calib_constants.m")
            print(f"calibcomm_tridente{instrument_name}='{calib_comm.rstrip()}';")

        if instrument_name not in Utils2.known_tridente_channels():
            print(
                f"WARNING!! {instrument_name} not in list of known tridente channel combinations - please contact the maintainers of https://github.com/iop-apl-uw/basestation3"
            )

    except Exception:
        if DEBUG_PDB:
            _, _, tb = sys.exc_info()
            traceback.print_exc()
            pdb.post_mortem(tb)
        else:
            log_error("Untrapped error", "exc")
        return 1
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception:
        if DEBUG_PDB:
            _, __, tb = sys.exc_info()
            traceback.print_exc()
            pdb.post_mortem(tb)
        else:
            log_error("Untrapped error", "exc")
