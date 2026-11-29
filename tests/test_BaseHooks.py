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
from collections.abc import Callable, Sequence

import pytest
import testutils

import Base
import GliderEarlyGPS

known_errors = (
    "Substantial unmodeled flight time",
    "Large mis-match between predicted and observed w",
    "Estimated DAC magnitude",
    "No call data found in database",
    "mpath failed",
)

# Base.main's test cases need to skip flight model/plotting/network work to
# stay fast and side-effect-free - none of that applies to
# GliderEarlyGPS.login_hooks_main, and most of these flags aren't even in
# its BaseOpts scope, so each main_func supplies its own full flag set
# rather than sharing one template.
base_flags = (
    "--local --no-notify_vis --skip_flight_model --plot_types none "
    "--ignore_flight_model"
)

test_cases = (
    (
        Base.main,
        "testdata/sg236_NANOOS_May23_hooks",
        base_flags,
        known_errors,
        (),
    ),
    (
        Base.main,
        "testdata/sg236_NANOOS_May23_hooks",
        f"{base_flags} --post_dive_timeout 1",
        known_errors,
        ("Timeout",),
    ),
    (
        Base.main,
        "testdata/sg236_NANOOS_May23_hooks",
        f"{base_flags} --post_mission_timeout 1",
        known_errors,
        ("Timeout",),
    ),
    (
        GliderEarlyGPS.login_hooks_main,
        "testdata/sg236_NANOOS_May23_hooks",
        # Explicit margin above the fixture's .pre_login 3s sleep - the
        # default pre_login_timeout is also 3, which races the sleep at
        # the boundary rather than reliably completing.
        "--no-notify_vis --pre_login_timeout 10",
        (),
        (),
    ),
    (
        GliderEarlyGPS.login_hooks_main,
        "testdata/sg236_NANOOS_May23_hooks",
        "--no-notify_vis --pre_login_timeout 1",
        (),
        ("Timeout",),
    ),
)

test_inputs = []

for (
    main_func,
    test_data_dir,
    flags,
    allowed_msgs,
    required_msgs,
) in test_cases:
    test_inputs.append(
        (
            main_func,
            test_data_dir,
            # {mission_dir} is filled in per test (a tmp_path, so parallel runs don't collide)
            f"--verbose {flags} --mission_dir {{mission_dir}}".split(),
            allowed_msgs,
            required_msgs,
        )
    )


@pytest.mark.parametrize(
    "main_func,test_data_dir,cmd_line,allowed_msgs,required_msgs", test_inputs
)
def test_BaseHooks(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture, main_func: Callable[[list[str]], int], test_data_dir: str, cmd_line: list[str], allowed_msgs: Sequence[str], required_msgs: Sequence[str]
) -> None:
    data_dir = pathlib.Path(test_data_dir)
    mission_dir = tmp_path / "mission_dir"
    cmd_line = [arg.replace("{mission_dir}", str(mission_dir)) for arg in cmd_line]

    testutils.run_mission(
        data_dir,
        mission_dir,
        main_func,
        cmd_line,
        caplog,
        allowed_msgs,
        required_msgs=required_msgs,
    )
