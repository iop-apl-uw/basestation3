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
import sys

import netCDF4
import numpy as np
import pytest
import testutils
import xarray as xr

import BaseNetCDF
import BaseNetwork
import BaseOpts
import FileMgr

REAL_LOG_DECOMPRESSOR = pathlib.Path("/usr/local/bin/log")
REAL_PROFILE_DECOMPRESSOR = pathlib.Path("/usr/local/bin/x3decode_ts")


def _main_with_argv(cmd_line: list[str]) -> int:
    """Invokes BaseNetwork.main() the way the real CLI does - via sys.argv."""
    old_argv = sys.argv
    sys.argv = ["BaseNetwork.py", *cmd_line]
    try:
        return BaseNetwork.main()
    finally:
        sys.argv = old_argv


def _make_base_opts(**cmdline_overrides: str) -> BaseOpts.BaseOptions:
    args = []
    for k, v in cmdline_overrides.items():
        args.extend([f"--{k}", v])
    return BaseOpts.BaseOptions("", cmdline_args=args, calling_module="BaseNetwork")


# ---------------------------------------------------------------------------
# Tier 1 - pure unit tests, no I/O
# ---------------------------------------------------------------------------


def test_is_processed_network_profile_recognizes_all_formats() -> None:
    """Covers the legacy bare .npro format and the newer per-sensor
    .npro_ct.dat/.npro_wl.dat formats - regression guard for the gap where
    only the legacy format was recognized, silently dropping newer network
    profile files from both the standalone cdf command and live per-dive
    processing (Base.py's gating on this same predicate)."""
    assert FileMgr.is_processed_network_profile("p2560005.npro")
    assert FileMgr.is_processed_network_profile("p2560005.npro_ct.dat")
    assert FileMgr.is_processed_network_profile("p2560005.npro_wl.dat")
    assert not FileMgr.is_processed_network_profile("p2560005.nlog")
    assert not FileMgr.is_processed_network_profile("p2560005.log")
    assert not FileMgr.is_processed_network_profile("p2560005.npro_ct.datx")
    assert not FileMgr.is_processed_network_profile("random.txt")


def test_is_processed_network_log_recognizes_nlog() -> None:
    assert FileMgr.is_processed_network_log("p2560005.nlog")
    assert not FileMgr.is_processed_network_log("p2560005.npro")
    assert not FileMgr.is_processed_network_log("p2560005.log")


def test_fix_ints() -> None:
    attrs = {"_FillValue": -999, "flag_values": [0, 1, 2], "comment": "hello"}
    result = BaseNetwork.fix_ints(np.int32, attrs)
    assert result["flag_values"].dtype == np.int32
    assert result["flag_values"].tolist() == [0, 1, 2]
    assert result["comment"] == "hello"


def test_fix_ints_matches_variable_type() -> None:
    """valid_min/valid_max are cast to the variable's type, whatever the yml gave"""
    attrs = {"valid_min": -5, "valid_max": "40", "units": "Celsius"}
    result = BaseNetwork.fix_ints("f8", attrs)
    assert type(result["valid_min"]) is np.float64 and result["valid_min"] == -5.0
    assert type(result["valid_max"]) is np.float64 and result["valid_max"] == 40.0
    assert result["units"] == "Celsius"

    result = BaseNetwork.fix_ints("b", {"valid_min": 0, "valid_max": 9})
    assert type(result["valid_min"]) is np.int8
    assert type(result["valid_max"]) is np.int8

    # Non-numeric variable types are left alone
    assert BaseNetwork.fix_ints("c", {"valid_min": "a"}) == {"valid_min": "a"}


def test_create_ds_var_scalar() -> None:
    template = {
        "variables": {
            "dive_number": {
                "type": "i2",
                "attributes": {"_FillValue": -999, "comment": "test"},
            },
        }
    }
    dso = xr.Dataset()
    da = BaseNetwork.create_ds_var(dso, template, "dive_number", 5)
    assert da.item() == 5
    assert dso["dive_number"].item() == 5


def test_create_ds_var_array_with_dims() -> None:
    template = {
        "variables": {
            "depth": {
                "type": "f4",
                "num_digits": 2,
                "dimensions": ["depth_data_point"],
                "attributes": {"_FillValue": -999},
            },
        }
    }
    dso = xr.Dataset()
    da = BaseNetwork.create_ds_var(
        dso, template, "depth", np.array([1.234, 5.678], dtype=np.float64)
    )
    assert da.dims == ("depth_data_point",)
    np.testing.assert_allclose(da.values, [1.23, 5.68])


def test_create_ds_var_string() -> None:
    template = {
        "variables": {
            "name": {"type": "c"},
        }
    }
    dso = xr.Dataset()
    da = BaseNetwork.create_ds_var(dso, template, "name", "hello")
    assert bytes(da.values).decode().rstrip("\x00") == "hello"


def test_make_netcdf_network_files_groups_by_dive_number(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    calls = []

    def fake_make_netcdf_network_file(
        network_logfile: pathlib.Path,
        network_profile_ct: pathlib.Path,
        network_profile_wl: pathlib.Path | None = None,
        ts_outputfile: bool = False,
    ) -> pathlib.Path:
        calls.append((network_logfile, network_profile_ct, network_profile_wl))
        return network_logfile.with_suffix(".ncdf")

    monkeypatch.setattr(
        BaseNetwork, "make_netcdf_network_file", fake_make_netcdf_network_file
    )

    network_files = [
        tmp_path / "p2720002.nlog",
        tmp_path / "p2720002.npro",
        tmp_path / "p2720003.nlog",
    ]
    processed: list[pathlib.Path] = []
    ret_val = BaseNetwork.make_netcdf_network_files(network_files, processed)
    assert ret_val == 0
    # One call per dive number (2 and 3), not per file
    assert len(calls) == 2
    assert len(processed) == 2


def test_make_netcdf_network_files_ct_only_uses_dive_log_name(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """A run that gets only p<SSS><DDDD>.npro_ct.dat must pair it with p<SSS><DDDD>.nlog.

    with_suffix(".nlog") gave .npro_ct.nlog, so the network file was built
    without the log and written as .npro_ct.ncdf (sg261 dive 150, 2026-10-04).
    """
    calls = []

    def fake_make_netcdf_network_file(
        network_logfile: pathlib.Path,
        network_profile_ct: pathlib.Path,
        network_profile_wl: pathlib.Path | None = None,
        ts_outputfile: bool = False,
    ) -> pathlib.Path:
        calls.append((network_logfile, network_profile_ct, network_profile_wl))
        return network_logfile.with_suffix(".ncdf")

    monkeypatch.setattr(
        BaseNetwork, "make_netcdf_network_file", fake_make_netcdf_network_file
    )

    processed: list[pathlib.Path] = []
    ret_val = BaseNetwork.make_netcdf_network_files(
        [tmp_path / "p2610150.npro_ct.dat"], processed
    )
    assert ret_val == 0
    assert calls == [
        (tmp_path / "p2610150.nlog", tmp_path / "p2610150.npro_ct.dat", None)
    ]
    assert processed == [tmp_path / "p2610150.ncdf"]


def test_make_netcdf_network_files_warns_on_unknown_suffix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(
        BaseNetwork, "make_netcdf_network_file", lambda *a, **k: None
    )
    bogus = tmp_path / "p2720002.txt"
    processed: list[pathlib.Path] = []
    with caplog.at_level(logging.WARNING):
        ret_val = BaseNetwork.make_netcdf_network_files([bogus], processed)
    assert ret_val == 0
    assert any("is not a network file" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# check_nlog_sanity - guards against a broken en.r -> nlog conversion
# producing garbled telemetry that otherwise crashes or silently corrupts
# downstream netcdf output (e.g. a bogus single $STATE row).
# ---------------------------------------------------------------------------


def test_check_nlog_sanity_accepts_well_formed_file(tmp_path: pathlib.Path) -> None:
    nlog_path = tmp_path / "p2720002.nlog"
    nlog_path.write_text(
        "1788683967 191 0 0 0\nstart: 9 6 126 8 39 27\n$ID,272.000000\n"
    )
    assert BaseNetwork.check_nlog_sanity(nlog_path, expected_sgid=272) is None


def test_check_nlog_sanity_tolerates_leading_debug_output(tmp_path: pathlib.Path) -> None:
    """Some builds emit a "<nparams> <tag byte>" header and the debug epoch line
    before the start: line (e.g. sg252 AMOS_Aug23)."""
    nlog_path = tmp_path / "p2720002.nlog"
    nlog_path.write_text(
        "185 210\n1788683967 191 0 0 0\nstart: 9 6 126 8 39 27\n$ID,272.000000\n"
    )
    assert BaseNetwork.check_nlog_sanity(nlog_path, expected_sgid=272) is None


def test_check_nlog_sanity_rejects_missing_start_line(tmp_path: pathlib.Path) -> None:
    """Reproduces the real garbled network log for sg261 dive 40: the
    decompressor's output has no start: line at all."""
    nlog_path = tmp_path / "p2610040.nlog"
    nlog_path.write_text("$NAV_MODE,0.000000\n$NAV_MODE,0.000000\n$ID,-378.516602\n")
    reason = BaseNetwork.check_nlog_sanity(nlog_path, expected_sgid=261)
    assert reason == "first line is not a timestamp: '$NAV_MODE,0.000000'"


def test_check_nlog_sanity_rejects_implausible_start_date(tmp_path: pathlib.Path) -> None:
    """Reproduces a real garbled network log where a start: line is
    present, but decodes to a nonsense date (year 70 -> ~1970)."""
    nlog_path = tmp_path / "p2610033.nlog"
    nlog_path.write_text("start: 3 22 70 20 43 42\n$ID,0.000000\n")
    reason = BaseNetwork.check_nlog_sanity(nlog_path, expected_sgid=261)
    assert reason is not None
    assert "implausible" in reason


def test_check_nlog_sanity_rejects_wrong_glider_id(tmp_path: pathlib.Path) -> None:
    nlog_path = tmp_path / "p2610014.nlog"
    nlog_path.write_text("start: 9 6 126 8 39 27\n$ID,406426222592.000000\n")
    reason = BaseNetwork.check_nlog_sanity(nlog_path, expected_sgid=261)
    assert reason == "$ID,406426222592.000000 is not a glider number"


def test_check_nlog_sanity_skips_id_check_when_no_expected_sgid(tmp_path: pathlib.Path) -> None:
    nlog_path = tmp_path / "p2610014.nlog"
    nlog_path.write_text("start: 9 6 126 8 39 27\n$ID,406426222592.000000\n")
    assert BaseNetwork.check_nlog_sanity(nlog_path, expected_sgid=None) is None


def test_make_netcdf_network_files_skips_garbled_nlog(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Integration guard: a garbled .nlog is excluded from processing
    entirely (rather than reaching make_netcdf_network_file and either
    crashing or producing a netcdf from bogus data), while a well-formed
    sibling dive still gets processed normally."""
    calls = []
    monkeypatch.setattr(
        BaseNetwork,
        "make_netcdf_network_file",
        lambda log, ct, wl=None, ts_outputfile=False: calls.append(log)
        and log.with_suffix(".ncdf"),
    )

    garbled = tmp_path / "p2610040.nlog"
    garbled.write_text("$NAV_MODE,0.000000\n$ID,-378.516602\n")
    good = tmp_path / "p2610014.nlog"
    good.write_text("start: 9 6 126 8 39 27\n$ID,261.000000\n")

    processed: list[pathlib.Path] = []
    with caplog.at_level(logging.ERROR):
        ret_val = BaseNetwork.make_netcdf_network_files([garbled, good], processed)
    assert ret_val == 0
    assert calls == [good]
    assert any(
        "does not look like a valid nlog" in r.message for r in caplog.records
    )


# ---------------------------------------------------------------------------
# Tier 2 - guard-clause tests, no decompressor binary needed
# ---------------------------------------------------------------------------


def test_convert_network_logfile_missing_convertor(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    base_opts = _make_base_opts(network_log_decompressor=str(tmp_path / "nope"))
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_logfile(base_opts, in_file, None)
    assert result is None
    assert any("does not exit" in r.message for r in caplog.records)


def test_convert_network_logfile_non_executable_convertor(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    convertor = tmp_path / "fake_log"
    convertor.write_text("#!/bin/sh\n")
    convertor.chmod(0o644)
    base_opts = _make_base_opts(network_log_decompressor=str(convertor))
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_logfile(base_opts, in_file, None)
    assert result is None
    assert any("not marked as executable" in r.message for r in caplog.records)


def test_convert_network_logfile_missing_input(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    convertor = tmp_path / "fake_log"
    convertor.write_text("#!/bin/sh\ncat\n")
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_log_decompressor=str(convertor))
    missing = tmp_path / "does_not_exist.x"
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_logfile(base_opts, missing, None)
    assert result is None
    assert any("does not exist" in r.message for r in caplog.records)


def test_convert_network_profile_missing_convertor(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    base_opts = _make_base_opts(
        network_profile_decompressor=str(tmp_path / "nope")
    )
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_profile(base_opts, in_file, None)
    assert result is None
    assert any("does not exit" in r.message for r in caplog.records)


def test_convert_network_profile_non_executable_convertor(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    convertor = tmp_path / "fake_profile"
    convertor.write_text("#!/bin/sh\n")
    convertor.chmod(0o644)
    base_opts = _make_base_opts(network_profile_decompressor=str(convertor))
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_profile(base_opts, in_file, None)
    assert result is None
    assert any("not marked as executable" in r.message for r in caplog.records)


def test_convert_network_profile_missing_input(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    convertor = tmp_path / "fake_profile"
    convertor.write_text("#!/bin/sh\ncat\n")
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_profile_decompressor=str(convertor))
    missing = tmp_path / "does_not_exist.x"
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_profile(base_opts, missing, None)
    assert result is None
    assert any("does not exists" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# Tier 5 - fake shell-script decompressors, exercising the success path
# without the proprietary binaries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind", "reason"),
    [
        # Good decodes - the shapes found in all 4,698 .nlog files on the mirrors (2026-10-10)
        ("start: 9 6 126 8 39 27\n$ID,244.000000\n", None, None),
        ("1788683967 191 0 0 0\nstart: 9 6 126 8 39 27\n$ID,244.000000\n", None, None),
        ("185 210\n1788683967 191 0 0 0\nstart: 9 6 126 8 39 27\n$ID,244.000000\n", None, None),
        ("start: 1648748617, 3 31 122 17 43 37\n$TGT_NAME,SE\n", None, None),  # no $ID: 2022 firmware
        # Bad decodes
        ("$STATE,1754603463,begin dive\n", "decoder_mismatch", "first line is not a timestamp: '$STATE,1754603463,begin dive'"),
        ("185 210\n$STATE,1754603463,begin dive\n", "decoder_mismatch", "first line is not a timestamp: '$STATE,1754603463,begin dive'"),
        ("", "decoder_mismatch", "no timestamp line - the file is empty"),
        ("1788683967 191 0 0 0\n$ID,244\n", "decoder_mismatch", "first line is not a timestamp: '$ID,244'"),
        ("1788683968 191 0 0 0\nstart: 9 6 126 8 39 27\n", "decoder_mismatch", "debug epoch 1788683968 doesn't match the start: time 1788683967"),
        ("start: 9 6 126 8 39\n", "decoder_mismatch", "unparseable start: line 'start: 9 6 126 8 39' (expected 6 fields, got 5)"),
        ("start: 9 6 126 8 39 27\n$ID,-378.516602\n", "decoder_mismatch", "$ID,-378.516602 is not a glider number"),
        # Misplaced file: sg244 AMOS_Nov23 p2440009 named sg245
        ("185 210\n1699615878 134 0 0 0\nstart: 11 10 123 11 31 18\n$ID,245.000000\n", "wrong_glider", "$ID names sg245, expected sg244"),
    ],
)
def test_check_nlog(tmp_path: pathlib.Path, text: str, kind: str | None, reason: str | None) -> None:
    nlog = tmp_path / "p2440009.nlog"
    nlog.write_text(text)
    problem = BaseNetwork.check_nlog(nlog, expected_sgid=244)
    if kind:
        assert problem is not None
        assert (problem.kind, problem.reason) == (kind, reason)
    else:
        assert problem is None


@pytest.mark.parametrize(
    ("output", "alert", "what"),
    [
        ("$NAV_MODE,0.000000\\n$ID,-378.516602\\n", "NLOG_DECODER_MISMATCH", "does not look like a good decode"),
        ("start: 9 6 126 8 39 27\\n$ID,245.000000\\n", "NLOG_WRONG_GLIDER", "is for another glider"),
    ],
)
def test_convert_network_logfile_alerts_on_bad_decode(tmp_path: pathlib.Path, output: str, alert: str, what: str) -> None:
    """A bad decode is alerted naming the decoder, left on disk, and not passed on."""
    import BaseLog

    BaseLog.BaseLogger.alerts_d = {}
    convertor = tmp_path / "fake_log"
    # Single quotes: the shell would expand "$ID" as a variable
    convertor.write_text(f"#!/bin/sh\nprintf '{output}'\n")
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_log_decompressor=str(convertor))
    in_file = tmp_path / "sg0009en.x"
    in_file.write_bytes(b"data")
    out_file = tmp_path / "p2440009.nlog"
    assert BaseNetwork.convert_network_logfile(base_opts, in_file, out_file) is None
    assert out_file.exists()
    (msg,) = BaseLog.log_alerts()[alert]
    assert f"{out_file} (from {in_file}, decoded by {convertor} {in_file}) {what}" in msg
    BaseLog.BaseLogger.alerts_d = {}


def test_make_netcdf_network_file_summarizes_unknown_params(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Unknown parameters are one error per file, not one per line."""
    nlog = tmp_path / "p2620008.nlog"
    nlog.write_text(
        "start: 9 5 126 8 42 33\n$ID,262.000000\n$DIVE,8.000000\n"
        "$NEW_PARAM_A,1\n$NEW_PARAM_B,2\n$NEW_PARAM_A,3\n$NEW_PARAM_C,4\n"
    )
    ct = tmp_path / "p2620008.npro_ct.dat"
    ct.write_text("%first_bin_depth: 7.50\n%bin_width: 5.00\n%columns: temperature salinity \n10.5 34.2 \n")
    with caplog.at_level(logging.ERROR):
        assert BaseNetwork.make_netcdf_network_file(nlog, ct) == tmp_path / "p2620008.ncdf"
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors == [
        f"BaseNetwork.py({errors[0].split('(')[1].split(')')[0]}): 4 unknown logfile param(s) in {nlog} - "
        "skipped: $NEW_PARAM_A (x2), $NEW_PARAM_B, $NEW_PARAM_C"
    ]


def test_convert_network_logfile_success_with_fake_decompressor(tmp_path: pathlib.Path) -> None:
    convertor = tmp_path / "fake_log"
    convertor.write_text('#!/bin/sh\ncat "$1"\n')
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_log_decompressor=str(convertor))
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"start: 9 6 126 8 39 27\n$ID,272\n$DIVE,2\n")
    out_file = tmp_path / "p2720002.nlog"
    result = BaseNetwork.convert_network_logfile(base_opts, in_file, out_file)
    assert result == out_file
    assert out_file.read_bytes() == b"start: 9 6 126 8 39 27\n$ID,272\n$DIVE,2\n"


def test_convert_network_logfile_auto_names_dive_zero(tmp_path: pathlib.Path) -> None:
    """Regression guard: dive 0 (e.g. sg0000en.r pre-dive/self-test data) is
    a legitimate dive number, not a sentinel for "couldn't parse" - the
    auto-naming guard must accept it rather than silently returning None."""
    convertor = tmp_path / "fake_log"
    convertor.write_text('#!/bin/sh\ncat "$1"\n')
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_log_decompressor=str(convertor))
    in_file = tmp_path / "sg0000en.x"
    in_file.write_bytes(b"start: 9 6 126 8 39 27\n$ID,261.000000\n$DIVE,0.000000\n")
    result = BaseNetwork.convert_network_logfile(base_opts, in_file, None)
    assert result == tmp_path / "p2610000.nlog"
    assert result is not None
    assert result.read_bytes() == b"start: 9 6 126 8 39 27\n$ID,261.000000\n$DIVE,0.000000\n"


def _write_fake_sglog(sglog_pkg: pathlib.Path, cli_body: str) -> None:
    sglog_pkg.mkdir(parents=True)
    (sglog_pkg / "__init__.py").write_text("")
    (sglog_pkg / "cli.py").write_text(cli_body)
    (sglog_pkg / "__main__.py").write_text(
        "from sglog.cli import main\n"
        "if __name__ == '__main__':\n"
        "    raise SystemExit(main())\n"
    )


def test_convert_network_logfile_uses_sglog_when_available(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bsd = tmp_path / "bsd"
    _write_fake_sglog(
        fake_bsd / "log" / "src" / "sglog",
        "import sys, pathlib\n"
        "def main(argv=None):\n"
        "    argv = argv if argv is not None else sys.argv[1:]\n"
        "    sys.stdout.write(pathlib.Path(argv[0]).read_text())\n"
        "    return 0\n",
    )

    base_opts = _make_base_opts()
    monkeypatch.setattr(base_opts, "basestation_directory", fake_bsd)

    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"start: 9 6 126 8 39 27\n$ID,272\n$DIVE,2\n")
    out_file = tmp_path / "p2720002.nlog"

    result = BaseNetwork.convert_network_logfile(base_opts, in_file, out_file)
    assert result == out_file
    assert out_file.read_bytes() == b"start: 9 6 126 8 39 27\n$ID,272\n$DIVE,2\n"


def test_convert_network_logfile_explicit_decompressor_overrides_sglog(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bsd = tmp_path / "bsd"
    _write_fake_sglog(
        fake_bsd / "log" / "src" / "sglog",
        "import sys\n"
        "def main(argv=None):\n"
        "    sys.stdout.write('start: 9 6 126 8 39 27\\nSGLOG_OUTPUT\\n')\n"
        "    return 0\n",
    )

    explicit_convertor = tmp_path / "fake_log"
    explicit_convertor.write_text('#!/bin/sh\nprintf "start: 9 6 126 8 39 27\\nEXPLICIT_OUTPUT\\n"\n')
    explicit_convertor.chmod(0o755)

    base_opts = _make_base_opts(network_log_decompressor=str(explicit_convertor))
    monkeypatch.setattr(base_opts, "basestation_directory", fake_bsd)

    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    out_file = tmp_path / "p2720002.nlog"

    result = BaseNetwork.convert_network_logfile(base_opts, in_file, out_file)
    assert result == out_file
    assert out_file.read_bytes() == b"start: 9 6 126 8 39 27\nEXPLICIT_OUTPUT\n"


@pytest.mark.skipif(
    REAL_LOG_DECOMPRESSOR.is_file(),
    reason="test asserts fallback behavior when the real decompressor is absent",
)
def test_convert_network_logfile_falls_back_to_real_binary_when_sglog_unavailable(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake_bsd = tmp_path / "bsd"  # deliberately has no log/ subdir
    fake_bsd.mkdir()
    base_opts = _make_base_opts()
    monkeypatch.setattr(base_opts, "basestation_directory", fake_bsd)

    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_logfile(base_opts, in_file, None)
    assert result is None
    assert any(
        "/usr/local/bin/log" in r.message and "does not exit" in r.message
        for r in caplog.records
    )


def test_convert_network_logfile_reports_nonzero_exit_status(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Regression guard: Utils.run_cmd_shell returns a plain exit code (not
    an os.wait()-style encoded status), so the failure check must test
    `sts` directly rather than `sts >> 8` - the latter zeroes out any
    normal exit code (1-255) and silently treats real failures as
    success."""
    convertor = tmp_path / "fake_log"
    convertor.write_text('#!/bin/sh\necho "boom" >&2\nexit 1\n')
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_log_decompressor=str(convertor))
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_logfile(base_opts, in_file, None)
    assert result is None
    assert any("boom" in r.message for r in caplog.records)


def test_convert_network_profile_reports_nonzero_exit_status(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    convertor = tmp_path / "fake_profile"
    convertor.write_text('#!/bin/sh\necho "boom" >&2\nexit 1\n')
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_profile_decompressor=str(convertor))
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"data")
    out_file = tmp_path / "p2720002.npro"
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_profile(base_opts, in_file, out_file)
    assert result is None
    assert any("boom" in r.message for r in caplog.records)


def test_convert_network_profile_success_with_fake_decompressor(tmp_path: pathlib.Path) -> None:
    convertor = tmp_path / "fake_profile"
    convertor.write_text(
        "#!/bin/sh\n"
        "while [ $# -gt 0 ]; do\n"
        '  case "$1" in\n'
        '    -i) in_file="$2"; shift 2;;\n'
        '    -o) out_file="$2"; shift 2;;\n'
        "    *) shift;;\n"
        "  esac\n"
        "done\n"
        'cp "$in_file" "$out_file"\n'
    )
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_profile_decompressor=str(convertor))
    in_file = tmp_path / "p2720002.pro_raw"
    in_file.write_bytes(b"raw profile data")
    out_file = tmp_path / "p2720002.npro"
    result = BaseNetwork.convert_network_profile(base_opts, in_file, out_file)
    assert result == [out_file]


# A decompressor that behaves like x3decode_ts >= r7560 on a new-style
# ("#..#" header) file packing ct and wetlabs data sets: exits 0, writes one
# "<out>_<inst>.dat" per data set, and never creates <out> itself.
_NEW_STYLE_DECOMPRESSOR = (
    "#!/bin/sh\n"
    "while [ $# -gt 0 ]; do\n"
    '  case "$1" in\n'
    '    -i) in_file="$2"; shift 2;;\n'
    '    -o) out_file="$2"; shift 2;;\n'
    "    *) shift;;\n"
    "  esac\n"
    "done\n"
    'printf "%%first_bin_depth: 7.50\\n%%bin_width: 5.00\\n%%columns: temperature salinity \\n'
    '10.5 34.2 \\n10.3 34.1 \\n" > "${out_file}_ct.dat"\n'
    'printf "%%first_bin_depth: 2.50\\n%%bin_width: 5.00\\n%%columns: 470sig 700sig Chlsig temp \\n'
    '74.0 74.0 53.0 572.0 \\n73.0 73.0 54.0 571.0 \\n" > "${out_file}_wl.dat"\n'
)


def test_convert_network_profile_new_style_returns_per_instrument_outputs(tmp_path: pathlib.Path) -> None:
    """Regression (2026-09-29): once x3decode_ts r7560 started exiting 0,
    returning out_file_name (never created for new-style files) put a
    nonexistent .npro into processed_other_files - MakePlotTSProfile
    crashed on it and make_netcdf_network_files dropped T/S from the .ncdf."""
    convertor = tmp_path / "fake_x3decode_ts"
    convertor.write_text(_NEW_STYLE_DECOMPRESSOR)
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_profile_decompressor=str(convertor))
    in_file = tmp_path / "sg0004rn.r"
    in_file.write_bytes(b"#7.50 5.00#SG256#sc0004b#ct#...\n")
    out_file = tmp_path / "p2560004.npro"
    result = BaseNetwork.convert_network_profile(base_opts, in_file, out_file)
    assert result == [tmp_path / "p2560004.npro_ct.dat", tmp_path / "p2560004.npro_wl.dat"]
    assert not out_file.exists()


def test_convert_network_profile_success_without_output(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    convertor = tmp_path / "fake_profile"
    convertor.write_text("#!/bin/sh\nexit 0\n")
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_profile_decompressor=str(convertor))
    in_file = tmp_path / "sg0004rn.r"
    in_file.write_bytes(b"data")
    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.convert_network_profile(base_opts, in_file, tmp_path / "p2560004.npro")
    assert result is None
    assert any("produced no output files" in r.message for r in caplog.records)


def test_new_style_network_profile_reaches_ncdf_with_ct_and_wl(tmp_path: pathlib.Path) -> None:
    """End to end through the same selection Base.py makes: the .ncdf built
    from a new-style network profile keeps temperature/salinity as well as
    the wetlabs channels."""
    convertor = tmp_path / "fake_x3decode_ts"
    convertor.write_text(_NEW_STYLE_DECOMPRESSOR)
    convertor.chmod(0o755)
    base_opts = _make_base_opts(network_profile_decompressor=str(convertor))
    nlog = tmp_path / "p2560004.nlog"
    nlog.write_text("start:01 01 26 00 00 00\n$ID,256\n$DIVE,4\n")
    in_file = tmp_path / "sg0004rn.r"
    in_file.write_bytes(b"#7.50 5.00#SG256#sc0004b#ct#...\n")

    processed_other_files = [nlog]
    converted = BaseNetwork.convert_network_profile(base_opts, in_file, tmp_path / "p2560004.npro")
    assert converted is not None
    processed_other_files.extend(converted)
    network_files = [
        f
        for f in processed_other_files
        if FileMgr.is_processed_network_log(f) or FileMgr.is_processed_network_profile(f)
    ]
    created: list[pathlib.Path] = []
    assert BaseNetwork.make_netcdf_network_files(network_files, created) == 0
    assert created == [tmp_path / "p2560004.ncdf"]
    ds = xr.open_dataset(created[0])
    try:
        assert np.allclose(ds["temperature"][0], [10.5, 10.3])
        assert np.allclose(ds["salinity"][0], [34.2, 34.1])
        assert np.allclose(ds["sig470nm"], [74.0, 73.0])
    finally:
        ds.close()


# ---------------------------------------------------------------------------
# Tier 6 - skip-guarded real-binary tests (only run where the proprietary
# decompressors are actually installed)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not REAL_LOG_DECOMPRESSOR.is_file(),
    reason="requires proprietary log decompressor binary",
)
def test_convert_network_logfile_real_decompressor_smoke(tmp_path: pathlib.Path) -> None:
    base_opts = _make_base_opts()
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"")
    result = BaseNetwork.convert_network_logfile(base_opts, in_file, None)
    # Just confirm it runs to completion without raising - the binary's
    # actual behavior against a real compressed file isn't reproducible here.
    assert result is None or isinstance(result, pathlib.Path)


@pytest.mark.skipif(
    not REAL_PROFILE_DECOMPRESSOR.is_file(),
    reason="requires proprietary ct profile decompressor binary",
)
def test_convert_network_profile_real_decompressor_smoke(tmp_path: pathlib.Path) -> None:
    base_opts = _make_base_opts()
    in_file = tmp_path / "p2720002.x"
    in_file.write_bytes(b"")
    result = BaseNetwork.convert_network_profile(base_opts, in_file, None)
    assert result is None or isinstance(result, list)


# ---------------------------------------------------------------------------
# Tier 3 - integration tests reusing the existing per-dive netcdf fixture,
# no decompressor binary needed
# ---------------------------------------------------------------------------


def test_make_netcdf_network_file_from_perdive(tmp_path: pathlib.Path) -> None:
    src = pathlib.Path("testdata/sg272_NANOOS_Feb26_lowlevelcli/p2720002.nc")
    dst = tmp_path / "p2720002.nc"
    shutil.copy(src, dst)

    result = BaseNetwork.make_netcdf_network_file_from_perdive(dst)

    assert result == dst.with_suffix(".ncdf")
    assert result is not None
    assert result.exists()
    ds = xr.open_dataset(result)
    try:
        assert "depth" in ds.variables
        assert "temperature" in ds.variables
        assert "salinity" in ds.variables
        assert int(ds["dive_number"].item()) == 2
    finally:
        ds.close()


def test_make_netcdf_network_file_from_perdive_char_var_with_time_units(tmp_path: pathlib.Path) -> None:
    """A character variable with "seconds since" units must not stop the build.

    Opening with CF time decoding raised ValueError on such a variable
    (compass_timeouts_times_truck, sg244 p2440895.nc, 2026-09-21).
    """
    src = pathlib.Path("testdata/sg272_NANOOS_Feb26_lowlevelcli/p2720002.nc")
    dst = tmp_path / "p2720002.nc"
    shutil.copy(src, dst)
    # Path -> str: netCDF4.Dataset wants a string path
    with netCDF4.Dataset(str(dst), "a") as nc:
        if "string_15" not in nc.dimensions:
            nc.createDimension("string_15", 15)
        var = nc.createVariable("compass_timeouts_times_truck", "S1", ("string_15",))
        var.units = "seconds since 1970-1-1 00:00:00"
        var.set_auto_chartostring(False)
        var[:] = np.array(list("1789000000,1789"), dtype="S1")

    result = BaseNetwork.make_netcdf_network_file_from_perdive(dst)

    assert result == dst.with_suffix(".ncdf")
    assert result is not None
    ds = xr.open_dataset(result, decode_times=False)
    try:
        assert "temperature" in ds.variables
        # Times stay epoch seconds - not nanoseconds, not 1e-9 of them
        times = ds["time"].values[np.isfinite(ds["time"].values)]
        assert times.size and np.all((times > 1.5e9) & (times < 2.5e9))
    finally:
        ds.close()


def test_compass_timeouts_times_metadata_has_no_units() -> None:
    """Char variable: "seconds since" units make xarray try to decode it as a time."""
    md = BaseNetCDF.nc_var_metadata["compass_timeouts_times_truck"]
    nc_type, attrs = md.nc_data_type, md.attributes
    assert nc_type == "c"
    assert "units" not in attrs


def test_ncf_subparser_end_to_end(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    data_dir = pathlib.Path("testdata/sg272_NANOOS_Feb26_lowlevelcli")
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "ncf",
            str(mission_dir / "p2720002.nc"),
        ],
        caplog,
        [""],
    )

    assert (mission_dir / "p2720002.ncdf").exists()


# ---------------------------------------------------------------------------
# Tier 4 - synthetic .nlog/.npro pair driving the "cdf" subparser end to
# end: this is the direct regression test for the reported crash
# (AttributeError: 'str' object has no attribute 'suffix').
# ---------------------------------------------------------------------------


def test_cdf_subparser_reproduces_and_fixes_crash(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    nlog_path = data_dir / "p2720002.nlog"
    nlog_path.write_text("start:01 01 26 00 00 00\n$ID,272\n$DIVE,2\n")
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "cdf",
            str(mission_dir / "p2720002.nlog"),
        ],
        caplog,
        [
            "not found - skipping",  # expected: no paired .npro file
            "Empty GC table - skipping",  # expected: no $GC lines in fixture
            "no depth",  # expected: BaseDB, minimal fixture has no depth data
            "gc time not in",  # expected: BaseDB, minimal fixture has no GC table
            "gps fixes not in",  # expected: BaseDB, minimal fixture has no GPS fixes
        ],
    )

    ncdf_file = mission_dir / "p2720002.ncdf"
    assert ncdf_file.exists()
    ds = xr.open_dataset(ncdf_file)
    try:
        assert int(ds["dive_number"].item()) == 2
    finally:
        ds.close()


def test_cdf_subparser_state_only_dive_no_gc_table(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """Regression test for a `.nlog` with $STATE lines but zero $GC lines
    (e.g. a pressure-timeout/aborted dive) - previously crashed with
    `ValueError: ... array at index 0 has size 1 and the array at index 1
    has size 12` because `full_gc_table` was still `None` when the
    state-table loop ran its first `np.vstack`.
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    nlog_path = data_dir / "p2720002.nlog"
    nlog_path.write_text(
        "start:01 01 26 00 00 00\n"
        "$ID,272\n"
        "$DIVE,2\n"
        "$STATE,10.0,begin dive,CONTROL_FINISHED_OK\n"
        "$STATE,20.0,end dive,CONTROL_FINISHED_OK\n"
    )
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "cdf",
            str(mission_dir / "p2720002.nlog"),
        ],
        caplog,
        [
            "not found - skipping",  # expected: no paired .npro file
            "no depth",  # expected: BaseDB, minimal fixture has no depth data
            "gps fixes not in",  # expected: BaseDB, minimal fixture has no GPS fixes
        ],
    )

    ncdf_file = mission_dir / "p2720002.ncdf"
    assert ncdf_file.exists()
    ds = xr.open_dataset(ncdf_file)
    try:
        assert int(ds["dive_number"].item()) == 2
        assert "log_GC" in ds.variables
        gc = ds["log_GC"].values
        assert gc.shape == (2, 12)
        # time (col 0) is populated; the 9 GC columns (1-9) are nan for a
        # state-only dive with no $GC lines.
        assert not np.any(np.isnan(gc[:, 0]))
        assert np.all(np.isnan(gc[:, 1:10]))
        # state (col 10) and eop_code (col 11) are populated, not nan.
        assert not np.any(np.isnan(gc[:, 10:12]))
    finally:
        ds.close()


def test_cdf_subparser_state_and_gc_table_merge(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A dive with both $GC and $STATE lines must merge both into log_GC -
    guards against a regression re-introducing the workaround that
    commented out the $STATE merge entirely (which silently dropped
    state/eop_code data even for normal dives that do have GC data).
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    nlog_path = data_dir / "p2720002.nlog"
    nlog_path.write_text(
        "start:01 01 26 00 00 00\n"
        "$ID,272\n"
        "$DIVE,2\n"
        "$GC,5.0,1,2,3,4,5,6,7,8,9\n"
        "$STATE,10.0,begin dive,CONTROL_FINISHED_OK\n"
        "$STATE,20.0,end dive,CONTROL_FINISHED_OK\n"
    )
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "cdf",
            str(mission_dir / "p2720002.nlog"),
        ],
        caplog,
        [
            "not found - skipping",  # expected: no paired .npro file
            "no depth",  # expected: BaseDB, minimal fixture has no depth data
            "gps fixes not in",  # expected: BaseDB, minimal fixture has no GPS fixes
        ],
    )

    ncdf_file = mission_dir / "p2720002.ncdf"
    assert ncdf_file.exists()
    ds = xr.open_dataset(ncdf_file)
    try:
        gc = ds["log_GC"].values
        # One GC row plus two STATE rows, sorted by time.
        assert gc.shape == (3, 12)
        # The single $GC row has real values in columns 1-9, and nan
        # state/eop_code columns.
        is_gc_row = ~np.isnan(gc[:, 1])
        assert is_gc_row.sum() == 1
        gc_row = gc[is_gc_row][0]
        assert not np.any(np.isnan(gc_row[1:10]))
        assert np.all(np.isnan(gc_row[10:12]))
        # The two $STATE rows have nan GC columns and populated
        # state/eop_code columns.
        state_rows = gc[~is_gc_row]
        assert state_rows.shape == (2, 12)
        assert np.all(np.isnan(state_rows[:, 1:10]))
        assert not np.any(np.isnan(state_rows[:, 10:12]))
    finally:
        ds.close()


def test_cdf_subparser_with_nlog_and_npro(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    nlog_path = data_dir / "p2720002.nlog"
    nlog_path.write_text("start:01 01 26 00 00 00\n$ID,272\n$DIVE,2\n")
    npro_path = data_dir / "p2720002.npro"
    npro_path.write_text(
        "%first_bin_depth:7.5\n%bin_width:5.0\n10.5 34.2\n10.3 34.1\n"
    )
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "cdf",
            str(mission_dir / "p2720002.nlog"),
            str(mission_dir / "p2720002.npro"),
        ],
        caplog,
        [""],
    )

    ncdf_file = mission_dir / "p2720002.ncdf"
    assert ncdf_file.exists()
    ds = xr.open_dataset(ncdf_file)
    try:
        assert "temperature" in ds.variables
        assert "salinity" in ds.variables
        assert "depth" in ds.variables
    finally:
        ds.close()


def test_cdf_subparser_with_npro_ct_dat(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """The newer .npro_ct.dat format (with a %columns: header line, unlike
    the legacy bare .npro) must parse the same as the legacy format."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    nlog_path = data_dir / "p2560005.nlog"
    nlog_path.write_text("start:01 01 26 00 00 00\n$ID,256\n$DIVE,5\n")
    ct_path = data_dir / "p2560005.npro_ct.dat"
    ct_path.write_text(
        "%first_bin_depth: 7.50\n%bin_width: 5.00\n%container: SG256\n"
        "%comment: sc0005b\n%columns: temperature salinity \n"
        "10.5 34.2 \n10.3 34.1 \n"
    )
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "cdf",
            str(mission_dir / "p2560005.nlog"),
            str(mission_dir / "p2560005.npro_ct.dat"),
        ],
        caplog,
        [""],
    )

    ncdf_file = mission_dir / "p2560005.ncdf"
    assert ncdf_file.exists()
    ds = xr.open_dataset(ncdf_file)
    try:
        assert "temperature" in ds.variables
        assert "salinity" in ds.variables
        assert "depth" in ds.variables
        assert np.allclose(ds["temperature"][0], [10.5, 10.3])
        assert np.allclose(ds["salinity"][0], [34.2, 34.1])
    finally:
        ds.close()


def test_cdf_subparser_with_npro_ct_and_wl(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A dive with both a ct and a wl network profile must produce a single
    .ncdf with all 5 variables (temperature/salinity plus the 3 WetLabs
    channels, remapped from their raw column names to canonical ones)."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    nlog_path = data_dir / "p2560005.nlog"
    nlog_path.write_text("start:01 01 26 00 00 00\n$ID,256\n$DIVE,5\n")
    ct_path = data_dir / "p2560005.npro_ct.dat"
    ct_path.write_text(
        "%first_bin_depth: 7.50\n%bin_width: 5.00\n%columns: temperature salinity \n"
        "10.5 34.2 \n10.3 34.1 \n"
    )
    wl_path = data_dir / "p2560005.npro_wl.dat"
    wl_path.write_text(
        "%first_bin_depth: 2.50\n%bin_width: 5.00\n"
        "%columns: 470sig 700sig Chlsig temp \n"
        "74.0 74.0 53.0 572.0 \n73.0 73.0 54.0 571.0 \n"
    )
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "cdf",
            str(mission_dir / "p2560005.nlog"),
            str(mission_dir / "p2560005.npro_ct.dat"),
            str(mission_dir / "p2560005.npro_wl.dat"),
        ],
        caplog,
        [""],
    )

    ncdf_file = mission_dir / "p2560005.ncdf"
    assert ncdf_file.exists()
    ds = xr.open_dataset(ncdf_file)
    try:
        assert np.allclose(ds["temperature"][0], [10.5, 10.3])
        assert np.allclose(ds["salinity"][0], [34.2, 34.1])
        assert np.allclose(ds["sig470nm"], [74.0, 73.0])
        assert np.allclose(ds["sig700nm"], [74.0, 73.0])
        assert np.allclose(ds["sig695nm"], [53.0, 54.0])
        assert np.allclose(ds["temp"], [572.0, 571.0])
        assert np.allclose(ds["wl_depth"], [2.5, 7.5])
    finally:
        ds.close()


def test_cdf_subparser_npro_wl_without_ct(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A dive with only a .nlog and a .npro_wl.dat (no ct profile at all)
    must still produce an .ncdf with the wl channels - missing ct is logged
    (matches the legacy "not found" behavior), missing wl is not (most
    dives have no optical puck installed at all)."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    nlog_path = data_dir / "p2560006.nlog"
    nlog_path.write_text("start:01 01 26 00 00 00\n$ID,256\n$DIVE,6\n")
    wl_path = data_dir / "p2560006.npro_wl.dat"
    wl_path.write_text(
        "%first_bin_depth: 2.50\n%bin_width: 5.00\n"
        "%columns: 470sig 700sig Chlsig temp \n74.0 74.0 53.0 572.0 \n"
    )
    mission_dir = tmp_path / "mission_dir"

    testutils.run_mission(
        data_dir,
        mission_dir,
        _main_with_argv,
        [
            "--verbose",
            "cdf",
            str(mission_dir / "p2560006.nlog"),
            str(mission_dir / "p2560006.npro_wl.dat"),
        ],
        caplog,
        [""],
        required_msgs=["not found - skipping"],  # confirms ct's absence is logged
    )

    ncdf_file = mission_dir / "p2560006.ncdf"
    assert ncdf_file.exists()
    ds = xr.open_dataset(ncdf_file)
    try:
        assert "temperature" not in ds.variables
        assert np.allclose(ds["sig470nm"], [74.0])
    finally:
        ds.close()


def test_make_netcdf_network_file_skips_malformed_lines(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A bad field or a short line costs that line only - one error, no traceback.

    sg262 p2620008.nlog (2026-09-05) had a $GPS time ending "-28": ValueError
    in gps_cnv, logged with a traceback. A short line raised IndexError, which
    the unknown-tag (LookupError) handler then mishandled, failing the whole file.
    """
    nlog = tmp_path / "p2620008.nlog"
    nlog.write_text(
        "start: 9 5 126 8 42 33\n"
        "$ID,262.000000\n"
        "$DIVE,8.000000\n"
        "$GPS,050926,115202,7110.594,-6731.655,1.5\n"
        "$GPS,050926-28,115202,7110.594,-6731.655,1.5\n"
        "$GPS,050926,115202\n"
    )
    ct = tmp_path / "p2620008.npro_ct.dat"
    ct.write_text(
        "%first_bin_depth: 7.50\n%bin_width: 5.00\n%columns: temperature salinity \n"
        "10.5 34.2 \n10.3 34.1 \n"
    )

    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.make_netcdf_network_file(nlog, ct)

    assert result == tmp_path / "p2620008.ncdf"
    assert result is not None
    assert result.exists()
    assert f"Bad value in line 5 of {nlog} (unconverted data remains: -28)" in caplog.text
    assert f"Bad value in line 6 of {nlog} (list index out of range)" in caplog.text
    assert "Failed processing" not in caplog.text
    assert "Traceback" not in caplog.text
    ds = xr.open_dataset(result, decode_times=False)
    try:
        assert "temperature" in ds.variables
    finally:
        ds.close()


def test_make_netcdf_network_file_skips_bad_log_values(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A garbled value that parses but can't be stored costs that variable only.

    sg244 AMOS_Jul25 (2026-08): a non-ASCII $TGT_NAME (UnicodeEncodeError) and a
    fixed-column parameter with the wrong number of values (CoordinateValidationError)
    each failed the whole network file in create_ds_var.
    """
    nlog = tmp_path / "p2620008.nlog"
    nlog.write_bytes(
        b"start: 9 5 126 8 42 33\n$ID,262.000000\n$DIVE,8.000000\n"
        b"$TGT_NAME,AB\xdf\xadC\n$24V_AH,24.5,1.2,9\n$10V_AH,10.5,0.8\n"
    )
    ct = tmp_path / "p2620008.npro_ct.dat"
    ct.write_text(
        "%first_bin_depth: 7.50\n%bin_width: 5.00\n%columns: temperature salinity \n"
        "10.5 34.2 \n10.3 34.1 \n"
    )

    with caplog.at_level(logging.ERROR):
        result = BaseNetwork.make_netcdf_network_file(nlog, ct)

    assert result == tmp_path / "p2620008.ncdf"
    assert result is not None
    assert f"Bad value for $TGT_NAME in {nlog} (UnicodeEncodeError:" in caplog.text
    assert f"Bad value for $24V_AH in {nlog} (CoordinateValidationError:" in caplog.text
    assert "Failed to create" not in caplog.text
    assert "Traceback" not in caplog.text
    ds = xr.open_dataset(result, decode_times=False)
    try:
        assert "log_TGT_NAME" not in ds.variables and "log_24V_AH" not in ds.variables
        np.testing.assert_allclose(ds["log_10V_AH"], [10.5, 0.8])
        assert "temperature" in ds.variables
    finally:
        ds.close()


def test_make_netcdf_network_file_from_perdive_partial_climb(tmp_path: pathlib.Path) -> None:
    """A dive file processed before its climb was all in: the later ctd_depths are NaN.

    sg244 AMOS_Jul25 dive 890 (2026-09-20): interp1_extend didn't extend past the
    NaN tail and interp1d raised "below the interpolation range's minimum".
    """
    src = pathlib.Path("testdata/sg272_NANOOS_Feb26_lowlevelcli/p2720002.nc")
    full = tmp_path / "full" / "p2720002.nc"
    partial = tmp_path / "partial" / "p2720002.nc"
    for dst in (full, partial):
        dst.parent.mkdir()
        shutil.copy(src, dst)
    # Path -> str: netCDF4.Dataset wants a string path
    with netCDF4.Dataset(str(partial), "a") as nc:
        depth = nc.variables["ctd_depth"][:]
        max_i = int(np.ma.argmax(depth))
        tail = max_i + (depth.size - max_i) // 2  # the second half of the climb not in yet
        depth[tail:] = np.nan
        nc.variables["ctd_depth"][:] = depth

    full_ncf = BaseNetwork.make_netcdf_network_file_from_perdive(full)
    partial_ncf = BaseNetwork.make_netcdf_network_file_from_perdive(partial)

    assert partial_ncf == partial.with_suffix(".ncdf")
    assert full_ncf is not None and partial_ncf is not None
    ds_full = xr.open_dataset(full_ncf, decode_times=False)
    ds_part = xr.open_dataset(partial_ncf, decode_times=False)
    try:
        np.testing.assert_array_equal(ds_part["depth"].values, ds_full["depth"].values)
        # The dive (first profile) is untouched by the missing climb
        np.testing.assert_array_equal(ds_part["time"].values[0], ds_full["time"].values[0])
        climb = ds_part["time"].values[1]
        assert np.all(np.isfinite(climb))
        # Stored deep to shallow, so time increases; bins shallower than the last depth
        # that came in get that point's time (the flat run at the end)
        assert np.all(np.diff(climb) >= 0)
    finally:
        ds_full.close()
        ds_part.close()
