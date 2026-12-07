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

import ftplib
import logging
import os
import pathlib
import sys
import types
from typing import Literal
from unittest.mock import MagicMock, patch

import pytest
import requests
from _pytest.logging import LogCaptureFixture

import BaseDotFiles

# Assuming your function lives in a module named BaseDotFiles
import BaseLog
import Utils


@pytest.fixture
def mock_base_opts() -> MagicMock:
    """Fixture to create a dummy options instance."""
    return MagicMock()

@pytest.mark.parametrize(
    "status_code, response_text, expected_result, expected_log, log_level",
    [
        (200, "ok", 0, "instrument_id:123", "INFO"),
        (400, "Bad Request", 1, "Request to slack returned an error 400", "ERROR"),
        (404, "Not Found", 1, "Request to slack returned an error 404", "ERROR"),
        (500, "Internal Error", 1, "Request to slack returned an error 500", "ERROR"),
    ]
)
def test_post_slack_status_codes(
    caplog: LogCaptureFixture,
    mock_base_opts: MagicMock,
    status_code: int,
    response_text: str,
    expected_result: Literal[0, 1],
    expected_log: str,
    log_level: str
) -> None:
    """Test various HTTP status codes and verify the function's return values and logs."""
    # Arrange
    mock_response: MagicMock = MagicMock()
    mock_response.status_code = status_code
    mock_response.text = response_text

    # Adjust the level output to be info
    save_log_level = BaseLog.BaseLogger.log_level
    BaseLog.BaseLogger.log_level = getattr(logging, log_level.upper(), logging.INFO)
    
    # Act
    with patch("requests.post", return_value=mock_response), caplog.at_level(log_level):
        result: Literal[0, 1] = BaseDotFiles.post_slack(
            base_opts=mock_base_opts,
            instrument_id=123,
            slack_hook_url="https://slack.com",
            subject_line="Alert",
            message_body="System update"
        )

    BaseLog.BaseLogger.log_level = save_log_level
            
    # Assert
    assert result == expected_result
    assert expected_log in caplog.text

def test_post_slack_network_exception(
    caplog: LogCaptureFixture, 
    mock_base_opts: MagicMock
) -> None:
    """Test that a network exception returns 1 and logs the failure."""
    # Arrange & Act
    with patch("requests.post", side_effect=requests.exceptions.ConnectionError("Timeout")), caplog.at_level("ERROR"):
        result: Literal[0, 1] = BaseDotFiles.post_slack(
            base_opts=mock_base_opts,
            instrument_id=123,
            slack_hook_url="https://slack.com",
            subject_line="Alert",
            message_body="Network dropping"
        )
            
    # Assert
    assert result == 1
    assert "Error in post" in caplog.text


# --- process_ftp_line / process_sftp_line / process_ftp -------------------


@pytest.fixture
def ftp_base_opts(tmp_path: pathlib.Path) -> MagicMock:
    """Fixture with a real mission_dir containing a file to send.

    The "file_test.eng" ftp/sftp tag matches this file via a filesystem
    glob against base_opts.mission_dir, so mission_dir has to be real.
    """
    (tmp_path / "test.eng").write_text("data")
    base_opts = MagicMock()
    base_opts.mission_dir = tmp_path
    return base_opts


FTP_LINE = "someone:passwd@ftp.example.com/remote/path,file_test.eng"


def test_process_ftp_line_plain_ftp_success(ftp_base_opts: MagicMock) -> None:
    """Plain (non-TLS) FTP should use FTP, not FTP_TLS, and send the matched file."""
    mock_ftp = MagicMock()
    with (
        patch("BaseDotFiles.FTP", return_value=mock_ftp) as mock_ftp_cls,
        patch("BaseDotFiles.FTP_TLS") as mock_ftp_tls_cls,
    ):
        result = BaseDotFiles.process_ftp_line(
            ftp_base_opts, [], None, None, FTP_LINE, []
        )

    assert result == 0
    mock_ftp_cls.assert_called_once_with(timeout=30)
    mock_ftp_tls_cls.assert_not_called()
    mock_ftp.connect.assert_called_once_with(host="ftp.example.com", port=21)
    mock_ftp.login.assert_called_once_with("someone", "passwd")
    mock_ftp.storbinary.assert_called_once()
    assert mock_ftp.storbinary.call_args.args[0] == "STOR test.eng"
    mock_ftp.quit.assert_called_once()
    mock_ftp.auth.assert_not_called()
    mock_ftp.prot_p.assert_not_called()


def test_process_ftp_line_ftps_success(ftp_base_opts: MagicMock) -> None:
    """use_ftps=True should use FTP_TLS and negotiate TLS on both channels."""
    mock_ftp_tls = MagicMock()
    with (
        patch("BaseDotFiles.FTP_TLS", return_value=mock_ftp_tls) as mock_ftp_tls_cls,
        patch("BaseDotFiles.FTP") as mock_ftp_cls,
    ):
        result = BaseDotFiles.process_ftp_line(
            ftp_base_opts, [], None, None, FTP_LINE, [], use_ftps=True
        )

    assert result == 0
    mock_ftp_tls_cls.assert_called_once_with(timeout=30)
    mock_ftp_cls.assert_not_called()
    mock_ftp_tls.auth.assert_called_once()
    mock_ftp_tls.login.assert_called_once_with("someone", "passwd")
    mock_ftp_tls.prot_p.assert_called_once()
    mock_ftp_tls.storbinary.assert_called_once()
    mock_ftp_tls.quit.assert_called_once()


def test_process_ftp_line_ftps_auth_failure_aborts(
    caplog: LogCaptureFixture, ftp_base_opts: MagicMock
) -> None:
    """If the TLS upgrade of the control channel fails, abort rather than fall back to plaintext."""
    mock_ftp_tls = MagicMock()
    mock_ftp_tls.auth.side_effect = Exception("TLS not supported")

    with (
        patch("BaseDotFiles.FTP_TLS", return_value=mock_ftp_tls),
        caplog.at_level("ERROR"),
    ):
        result = BaseDotFiles.process_ftp_line(
            ftp_base_opts, [], None, None, FTP_LINE, [], use_ftps=True
        )

    assert result == 1
    assert "Unable to negotiate TLS" in caplog.text
    mock_ftp_tls.login.assert_not_called()
    mock_ftp_tls.storbinary.assert_not_called()


def test_process_ftp_line_ftps_prot_p_failure_continues(
    caplog: LogCaptureFixture, ftp_base_opts: MagicMock
) -> None:
    """A failure securing just the data channel is a warning, not a hard failure."""
    mock_ftp_tls = MagicMock()
    mock_ftp_tls.prot_p.side_effect = Exception("no PROT support")

    with (
        patch("BaseDotFiles.FTP_TLS", return_value=mock_ftp_tls),
        caplog.at_level("WARNING"),
    ):
        result = BaseDotFiles.process_ftp_line(
            ftp_base_opts, [], None, None, FTP_LINE, [], use_ftps=True
        )

    assert result == 0
    assert "Could not secure data channel" in caplog.text
    mock_ftp_tls.storbinary.assert_called_once()


@pytest.fixture
def known_hosts_file(tmp_path: pathlib.Path) -> os.PathLike[str]:
    f = tmp_path / "known_hosts"
    f.write_text("")
    return f


def test_process_sftp_line_success(ftp_base_opts: MagicMock, known_hosts_file: os.PathLike[str]) -> None:
    mock_sftp = MagicMock()
    mock_client = MagicMock()
    mock_client.open_sftp.return_value = mock_sftp

    sftp_line = f"host.example.com,someuser,somepass,,{known_hosts_file},,remote/dir,file_test.eng"

    with patch("BaseDotFiles.paramiko.SSHClient", return_value=mock_client):
        result = BaseDotFiles.process_sftp_line(
            ftp_base_opts, [], None, None, sftp_line, []
        )

    assert result == 0
    mock_client.load_host_keys.assert_called_once_with(known_hosts_file)
    mock_client.connect.assert_called_once_with(
        "host.example.com",
        port=22,
        username="someuser",
        password="somepass",
        key_filename=None,
    )
    mock_sftp.put.assert_called_once_with(
        ftp_base_opts.mission_dir / "test.eng",
        "remote/dir/test.eng",
    )
    mock_client.close.assert_called_once()


def test_process_sftp_line_incomplete_spec(ftp_base_opts: MagicMock) -> None:
    """Fewer than 7 comma-separated fields is a malformed line, not a connect attempt."""
    result = BaseDotFiles.process_sftp_line(
        ftp_base_opts, [], None, None, "host.example.com,someuser", []
    )
    assert result == 1


def test_process_sftp_line_connect_failure(
    caplog: LogCaptureFixture, ftp_base_opts: MagicMock, known_hosts_file: os.PathLike[str]
) -> None:
    mock_client = MagicMock()
    mock_client.connect.side_effect = Exception("connection refused")

    sftp_line = f"host.example.com,someuser,somepass,,{known_hosts_file},,remote/dir,file_test.eng"

    with (
        patch("BaseDotFiles.paramiko.SSHClient", return_value=mock_client),
        caplog.at_level("ERROR"),
    ):
        result = BaseDotFiles.process_sftp_line(
            ftp_base_opts, [], None, None, sftp_line, []
        )

    assert result == 1
    assert "Could not connect" in caplog.text


def test_process_ftp_dispatch_selects_line_processor_and_type(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """process_ftp() must route .ftp/.sftp/.ftps to the right handler, with .ftps using use_ftps=True."""
    base_opts = MagicMock()
    base_opts.basestation_etc = tmp_path / "etc"
    base_opts.basestation_etc.mkdir()
    base_opts.group_etc = None
    base_opts.mission_dir = tmp_path / "mission"
    base_opts.mission_dir.mkdir()

    calls = []

    def fake_ftp_line(
        base_opts: MagicMock,
        processed_file_names: list[pathlib.Path],
        mission_timeseries_name: pathlib.Path | None,
        mission_profile_name: pathlib.Path | None,
        ftp_line: str,
        known_ftp_tags: list[str],
        use_ftps: bool = False,
    ) -> int:
        calls.append(("ftp", ftp_line.strip(), use_ftps))
        return 0

    def fake_sftp_line(
        base_opts: MagicMock,
        processed_file_names: list[pathlib.Path],
        mission_timeseries_name: pathlib.Path | None,
        mission_profile_name: pathlib.Path | None,
        sftp_line: str,
        known_ftp_tags: list[str],
    ) -> int:
        calls.append(("sftp", sftp_line.strip()))
        return 0

    monkeypatch.setattr(BaseDotFiles, "process_ftp_line", fake_ftp_line)
    monkeypatch.setattr(BaseDotFiles, "process_sftp_line", fake_sftp_line)

    (base_opts.mission_dir / ".ftp").write_text("plainhost/path,nc\n")
    (base_opts.mission_dir / ".sftp").write_text("host,user,pwd,,,,path,nc\n")
    (base_opts.mission_dir / ".ftps").write_text("secure.host/path,nc\n")

    assert BaseDotFiles.process_ftp(base_opts, [], None, None, [], ftp_type=".ftp") == 0
    assert (
        BaseDotFiles.process_ftp(base_opts, [], None, None, [], ftp_type=".sftp") == 0
    )
    assert (
        BaseDotFiles.process_ftp(base_opts, [], None, None, [], ftp_type=".ftps") == 0
    )

    assert ("ftp", "plainhost/path,nc", False) in calls
    assert ("sftp", "host,user,pwd,,,,path,nc") in calls
    assert ("ftp", "secure.host/path,nc", True) in calls


def test_process_ftp_unsupported_type(caplog: LogCaptureFixture) -> None:
    base_opts = MagicMock()
    with caplog.at_level("ERROR"):
        result = BaseDotFiles.process_ftp(
            base_opts, [], None, None, [], ftp_type=".bogus"
        )
    assert result == 1
    assert "Unsupported ftp type" in caplog.text


# --- credential redaction in logged ftp/sftp lines --------------------------


@pytest.mark.parametrize(
    "line, expected",
    [
        (
            "someone:passwd@ftp.example.com/remote/path,nc",
            "someone:****@ftp.example.com/remote/path,nc",
        ),
        # Characters that break the line parser must still be masked
        ("someone:pa:ss,wd@host/path,nc", "someone:****@host/path,nc"),
        ("someone:pa_AT_ss@host/path,nc", "someone:****@host/path,nc"),
        ("someone@host/path,nc", "someone@host/path,nc"),
        ("host:2121/path,nc", "host:2121/path,nc"),
        ("host/path,nc", "host/path,nc"),
    ],
)
def test_redact_ftp_line(line: str, expected: str) -> None:
    assert BaseDotFiles.redact_ftp_line(line) == expected


@pytest.mark.parametrize(
    "line, expected",
    [
        (
            "host,user,secret,~/.ssh/key,,22,remote,nc",
            "host,user,****,~/.ssh/key,,22,remote,nc",
        ),
        ("host,user,,~/.ssh/key,,22,remote,nc", "host,user,,~/.ssh/key,,22,remote,nc"),
        ("host,user", "host,user"),
    ],
)
def test_redact_sftp_line(line: str, expected: str) -> None:
    assert BaseDotFiles.redact_sftp_line(line) == expected


@pytest.mark.parametrize("ftp_type", [".ftp", ".ftps", ".sftp"])
def test_process_ftp_never_logs_password(
    caplog: LogCaptureFixture, tmp_path: pathlib.Path, ftp_type: str
) -> None:
    """No log line may carry the password, including the per-line failure traceback.

    Mirrors the sg263 2026-09-11 leak: the transfer raised out of the line
    processor and process_ftp logged the full line at ERROR, which then
    went out in the Mattermost alert.
    """
    base_opts = MagicMock()
    base_opts.basestation_etc = tmp_path / "etc"
    base_opts.basestation_etc.mkdir()
    base_opts.group_etc = None
    base_opts.mission_dir = tmp_path / "mission"
    base_opts.mission_dir.mkdir()
    (base_opts.mission_dir / "test.eng").write_text("data")

    secret = "s3cr3t"
    if ftp_type == ".sftp":
        known_hosts = tmp_path / "known_hosts"
        known_hosts.write_text("")
        line = f"host.example.com,someuser,{secret},,{known_hosts},,remote,file_test.eng,bogus_tag"
    else:
        line = f"someone:{secret}@ftp.example.com/remote/path,file_test.eng,bogus_tag"
    (base_opts.mission_dir / ftp_type).write_text(line + "\n")

    mock_ftp = MagicMock()
    mock_ftp.quit.side_effect = Exception("451 Failure writing to local file.")
    mock_client = MagicMock()
    mock_client.open_sftp.return_value.put.side_effect = Exception("write failed")

    with (
        patch("BaseDotFiles.FTP", return_value=mock_ftp),
        patch("BaseDotFiles.FTP_TLS", return_value=mock_ftp),
        patch("BaseDotFiles.paramiko.SSHClient", return_value=mock_client),
        caplog.at_level("DEBUG"),
    ):
        BaseDotFiles.process_ftp(base_opts, [], None, None, [], ftp_type=ftp_type)

    assert "Could not process" in caplog.text
    assert BaseDotFiles.REDACTED_PASSWORD in caplog.text
    assert secret not in caplog.text


# --- redaction of webhook URLs, topics and endpoint passwords ---------------


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://sahale.example.edu/mattermost/hooks/m6uu7n3pctdq",
            "https://sahale.example.edu/****",
        ),
        ("https://hooks.slack.com/services/T000/B000/XXXX", "https://hooks.slack.com/****"),
        ("https://user:pw@post.example.com:8443/in?token=abc", "https://post.example.com:8443/****"),
        ("https://post.example.com/?token=abc", "https://post.example.com/****"),
        ("https://slack.com", "https://slack.com"),
        ("not a url", "****"),
    ],
)
def test_redact_url(url: str, expected: str) -> None:
    assert BaseDotFiles.redact_url(url) == expected


def test_redact_secret_and_endpoint() -> None:
    assert BaseDotFiles.redact_secret("sg263-pilots-x7f3k") == "sg2****"
    assert BaseDotFiles.redact_secret("short") == "****"
    endpoint = {
        "hook": "https://mm.example.com/hooks/SECRET",
        "topic": "glider-alerts-SECRET",
        "usr": "pilot",
        "pwd": "SECRET",
        "filters": ["gps"],
    }
    safe = BaseDotFiles.redact_endpoint(endpoint)
    assert "SECRET" not in str(safe)
    assert safe["usr"] == "pilot" and safe["filters"] == ["gps"]
    assert endpoint["pwd"] == "SECRET"  # the caller's dict is untouched


@pytest.mark.parametrize(
    "post_kwargs",
    [
        {"return_value": MagicMock(status_code=200, text="ok")},
        # requests' message carries the full URL - token and all
        {
            "side_effect": requests.exceptions.ConnectionError(
                "HTTPSConnectionPool(host='hooks.slack.com', port=443): Max retries "
                "exceeded with url: /services/T000/B000/SECRETTOKEN"
            )
        },
    ],
)
def test_post_slack_never_logs_hook_token(
    caplog: LogCaptureFixture, mock_base_opts: MagicMock, post_kwargs: dict
) -> None:
    save_log_level = BaseLog.BaseLogger.log_level
    BaseLog.BaseLogger.log_level = logging.DEBUG
    with patch("requests.post", **post_kwargs), caplog.at_level("DEBUG"):
        BaseDotFiles.post_slack(
            base_opts=mock_base_opts,
            instrument_id=123,
            slack_hook_url="https://hooks.slack.com/services/T000/B000/SECRETTOKEN",
            subject_line="Alert",
            message_body="body",
        )
    BaseLog.BaseLogger.log_level = save_log_level
    assert "hooks.slack.com" in caplog.text
    assert "SECRETTOKEN" not in caplog.text


# --- FTP failures are one-line errors naming the host, not tracebacks -------


def test_process_ftp_line_connect_timeout_names_host(
    caplog: LogCaptureFixture, ftp_base_opts: MagicMock
) -> None:
    mock_ftp = MagicMock()
    mock_ftp.connect.side_effect = TimeoutError("timed out")
    with patch("BaseDotFiles.FTP", return_value=mock_ftp), caplog.at_level("ERROR"):
        result = BaseDotFiles.process_ftp_line(ftp_base_opts, [], None, None, FTP_LINE, [])
    assert result == 1
    assert "Unable to connect to ftp.example.com:21 (TimeoutError: timed out)" in caplog.text
    assert "Traceback" not in caplog.text


def test_process_ftp_line_login_refused_closes(
    caplog: LogCaptureFixture, ftp_base_opts: MagicMock
) -> None:
    mock_ftp = MagicMock()
    mock_ftp.login.side_effect = ftplib.error_perm("530 Login incorrect.")
    with patch("BaseDotFiles.FTP", return_value=mock_ftp), caplog.at_level("ERROR"):
        result = BaseDotFiles.process_ftp_line(ftp_base_opts, [], None, None, FTP_LINE, [])
    assert result == 1
    assert "Unable to login to ftp.example.com as someone (530 Login incorrect.)" in caplog.text
    assert "passwd" not in caplog.text
    assert "Traceback" not in caplog.text
    mock_ftp.close.assert_called_once()


@pytest.mark.parametrize(
    ("error", "logged"),
    [
        (TimeoutError("timed out"), "[TimeoutError('timed out')]"),
        (ftplib.error_perm("500 OOPS: invalid pasv_address"), "[error_perm('500 OOPS: invalid pasv_address')]"),
        # ftplib raises a bare EOFError when the server has closed the connection
        # (aoml sg649 2026-11-17, after the 500 OOPS) - logged as "[()]" before
        (EOFError(), "[EOFError()]"),
    ],
)
def test_process_ftp_line_send_error_names_the_exception(
    caplog: LogCaptureFixture, ftp_base_opts: MagicMock, error: Exception, logged: str
) -> None:
    """A failed STOR logs the exception's type as well as its message, then carries on."""
    mock_ftp = MagicMock()
    mock_ftp.storbinary.side_effect = error
    with patch("BaseDotFiles.FTP", return_value=mock_ftp), caplog.at_level("ERROR"):
        result = BaseDotFiles.process_ftp_line(ftp_base_opts, [], None, None, FTP_LINE, [])
    assert result == 1
    assert f"test.eng {logged}- skipping" in caplog.text
    assert "Traceback" not in caplog.text
    mock_ftp.quit.assert_called_once()


def test_process_ftp_line_quit_error_is_a_warning(
    caplog: LogCaptureFixture, ftp_base_opts: MagicMock
) -> None:
    """451 on QUIT after the files were handled (sg263 2026-09-11): warn, keep the result."""
    mock_ftp = MagicMock()
    mock_ftp.quit.side_effect = ftplib.error_temp("451 Failure writing to local file.")
    with patch("BaseDotFiles.FTP", return_value=mock_ftp), caplog.at_level("WARNING"):
        result = BaseDotFiles.process_ftp_line(ftp_base_opts, [], None, None, FTP_LINE, [])
    assert result == 0
    mock_ftp.storbinary.assert_called_once()
    assert (
        "Error closing the connection to ftp.example.com (451 Failure writing to local file.)"
        in caplog.text
    )
    assert "Traceback" not in caplog.text
    mock_ftp.close.assert_called_once()


@pytest.mark.parametrize(
    "ftp_line, port",
    [
        ("someone:passwd@ftp.example.com:2121/remote/path,file_test.eng", 2121),
        ("ftp.example.com:990/remote/path,file_test.eng", 990),
        ("someone:passwd@ftp.example.com/remote/path,file_test.eng", 21),
    ],
)
def test_process_ftp_line_uses_port(ftp_base_opts: MagicMock, ftp_line: str, port: int) -> None:
    """The port in [user[:password]@]host[:port]/path was parsed but never used."""
    mock_ftp = MagicMock()
    with patch("BaseDotFiles.FTP", return_value=mock_ftp), patch("netrc.netrc") as mock_netrc:
        mock_netrc.return_value.authenticators.return_value = None  # no .netrc entry
        assert BaseDotFiles.process_ftp_line(ftp_base_opts, [], None, None, ftp_line, []) == 0
    mock_ftp.connect.assert_called_once_with(host="ftp.example.com", port=port)


def test_process_ftp_line_bad_port(caplog: LogCaptureFixture, ftp_base_opts: MagicMock) -> None:
    mock_ftp = MagicMock()
    with patch("BaseDotFiles.FTP", return_value=mock_ftp), caplog.at_level("ERROR"):
        result = BaseDotFiles.process_ftp_line(
            ftp_base_opts, [], None, None, "someone:passwd@ftp.example.com:ftp/remote,nc", []
        )
    assert result == 1
    assert "Bad port (ftp) for ftp.example.com" in caplog.text
    assert "passwd" not in caplog.text
    mock_ftp.connect.assert_not_called()


# --- .pagers -> pagers.yml --------------------------------------------------

_DOT_PAGERS = """# a comment
pilot@example.com,gps,critical,alerts
pilot@example.com,html,recovddmmss,lategpsdd,comp
https://mm.example.com/hooks/SECRETTOKEN,slack,alerts,critical
other@example.com, gps, bogus

nobody@example.com
"""


def test_convert_pagers_to_yml() -> None:
    contents, warnings = BaseDotFiles.convert_pagers_to_yml(_DOT_PAGERS.splitlines())
    assert contents["pilot_example_com"] == {
        "email": [
            {"address": "pilot@example.com", "filters": ["gps", "critical", "alerts"]},
            {"address": "pilot@example.com", "format": "html", "filters": ["recov"], "latlon": "ddmmss"},
            {"address": "pilot@example.com", "format": "html", "filters": ["lategps"], "latlon": "dd"},
            {"address": "pilot@example.com", "format": "html", "filters": ["comp"]},
        ]
    }
    assert contents["hook_1"] == {
        "slack": [{"hook": "https://mm.example.com/hooks/SECRETTOKEN", "filters": ["alerts", "critical"]}]
    }
    assert contents["gps"] == ["pilot_example_com", "other_example_com"]
    assert contents["critical"] == ["pilot_example_com", "hook_1"]
    assert warnings == ["line 5: unknown tag 'bogus' - skipped", "line 7: no address or no tags - skipped"]


def test_pagers_to_yml_round_trip_validates(tmp_path: pathlib.Path) -> None:
    import BaseCtrlFiles

    src = tmp_path / ".pagers"
    src.write_text(_DOT_PAGERS)
    out = tmp_path / "pagers.yml"
    assert BaseDotFiles.main(["pagers_to_yml", "--pagers_file", str(src), "--pagers_yml_out", str(out)]) == 0
    assert out.read_text().startswith(f"# pagers.yml converted from {src}")
    contents, errors, warnings = BaseCtrlFiles.check_pagers_file(out)
    assert contents is not None and not errors and not warnings
    assert sorted(contents) == sorted(BaseDotFiles.convert_pagers_to_yml(_DOT_PAGERS.splitlines())[0])


def test_pagers_to_yml_never_overwrites(tmp_path: pathlib.Path) -> None:
    src = tmp_path / ".pagers"
    src.write_text(_DOT_PAGERS)
    out = tmp_path / "pagers.yml"
    out.write_text("keep me\n")
    assert BaseDotFiles.main(["pagers_to_yml", "--pagers_file", str(src), "--pagers_yml_out", str(out)]) == 1
    assert out.read_text() == "keep me\n"


def test_pagers_to_yml_needs_a_source(tmp_path: pathlib.Path) -> None:
    assert BaseDotFiles.main(["pagers_to_yml", "--pagers_file", str(tmp_path / "missing")]) == 1


def _urls_opts(tmp_path: pathlib.Path, lines: str) -> MagicMock:
    """base_opts whose mission .urls holds `lines` (no etc/group .urls)."""
    mission = tmp_path / "mission"
    mission.mkdir()
    (mission / ".urls").write_text(lines)
    opts = MagicMock()
    opts.basestation_etc = tmp_path / "etc"
    opts.group_etc = None
    opts.mission_dir = mission
    return opts


@pytest.mark.parametrize(
    "exception",
    [
        requests.exceptions.ConnectTimeout("HTTPSConnectionPool(host='vis.example.org', port=443): Max retries exceeded with url: /sg/notify?secret=abc"),
        requests.exceptions.ReadTimeout("read timed out"),
        requests.exceptions.ConnectionError("connection refused"),
    ],
)
def test_process_urls_post_error_is_one_line(tmp_path: pathlib.Path, caplog: LogCaptureFixture, exception: Exception) -> None:
    """A .urls POST that times out or can't connect is one error line, URL redacted, no traceback."""
    opts = _urls_opts(tmp_path, "5 https://vis.example.org/sg/notify?secret=abc\n")
    with patch.object(BaseDotFiles.requests, "post", side_effect=exception), caplog.at_level(logging.INFO):
        BaseDotFiles.process_urls(opts, 1, 283, 42)
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert errors[0].endswith(
        f"Error posting .urls pass(1) to https://vis.example.org/{BaseDotFiles.REDACTED_PASSWORD} "
        f"({type(exception).__name__}) - continuing"
    )
    assert "Traceback" not in caplog.text


@pytest.mark.parametrize("line", ["https://vis.example.org/sg/notify", "five https://vis.example.org/sg/notify"])
def test_process_urls_bad_line_skipped(tmp_path: pathlib.Path, caplog: LogCaptureFixture, line: str) -> None:
    """A malformed .urls line is reported and skipped; the next line is still posted."""
    opts = _urls_opts(tmp_path, f"{line}\n5 https://vis.example.org/ok\n")
    post = MagicMock(return_value=MagicMock(text="ok"))
    with patch.object(BaseDotFiles.requests, "post", post), caplog.at_level(logging.INFO):
        BaseDotFiles.process_urls(opts, 2, 283, 42)
    assert f"({line}) - expected '<timeout secs> <url> [cert file]', skipping it" in caplog.text
    post.assert_called_once()
    assert post.call_args.args[0] == "https://vis.example.org/ok?instrument_name=SG283&dive=42&files=all"
    assert "Traceback" not in caplog.text


def test_process_mailer_fnmatch_matches_paths(
    tmp_path: pathlib.Path, caplog: LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A .mailer fnmatch_ tag matches the processed files, which are Paths (was Path.lower() - AttributeError)."""
    monkeypatch.setattr(BaseLog.BaseLogger, "log_level", logging.INFO)
    mission = tmp_path / "mission"
    mission.mkdir()
    (mission / ".mailer").write_text("pilot@example.com,fnmatch_*.eng\n")
    eng = mission / "p2830042.eng"
    eng.write_text("eng\n")
    opts = MagicMock(basestation_etc=tmp_path / "etc", group_etc=None, mission_dir=mission, domain_name=None, reply_addr=None)
    with patch.object(BaseDotFiles.smtplib, "SMTP") as smtp, caplog.at_level(logging.INFO):
        BaseDotFiles.process_mailer(opts, 283, ["eng"], [eng, mission / "p2830042.log"], None, None)
    assert f"Matched {eng}" in caplog.text
    assert "Could not process" not in caplog.text
    smtp.return_value.sendmail.assert_called()


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("nc", ["p2830042.nc", "p2830042.nc.gz"]),
        ("eng", ["p2830042.eng"]),
        ("mission_ts", ["sg283_ts.nc"]),
        ("mission_pro", ["sg283_pro.nc"]),
    ],
)
def test_process_ftp_tags_matches_paths(tmp_path: pathlib.Path, tag: str, expected: list[str]) -> None:
    """The processed files are Paths: extension tags, "nc" (incl. compressed .nc) and the mission files."""
    ts, pro = tmp_path / "sg283_ts.nc", tmp_path / "sg283_pro.nc"
    processed = [tmp_path / n for n in ("p2830042.nc", "p2830042.nc.gz", "p2830042.eng", "p2830042.log")]
    opts = MagicMock(mission_dir=tmp_path)
    sent = BaseDotFiles.process_ftp_tags(opts, [*processed, ts, pro], ts, pro, [tag], [tag], "line")
    assert sent == [tmp_path / n for n in expected]


def test_process_urls_cert_file_is_a_str(tmp_path: pathlib.Path) -> None:
    """The optional cert file goes to requests as an expanded str - requests ignores a Path for verify."""
    opts = _urls_opts(tmp_path, "5 https://vis.example.org/ok ~/certs/vis.pem\n")
    post = MagicMock(return_value=MagicMock(text="ok"))
    with patch.object(BaseDotFiles.requests, "post", post):
        BaseDotFiles.process_urls(opts, 1, 283, 42)
    verify = post.call_args.kwargs["verify"]
    assert isinstance(verify, str)
    assert verify == str(pathlib.Path("~/certs/vis.pem").expanduser())


@pytest.mark.parametrize(
    "tag, name, attached",
    [("eng", "p2830042.eng", "p2830042.eng.gz"), ("fnmatch_*.gz", "p2830042.tar.gz", "p2830042.tar.gz")],
    ids=["compressed-here", "already-gz"],
)
def test_process_mailer_gzip_attaches(
    tmp_path: pathlib.Path, caplog: LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tag: str, name: str, attached: str
) -> None:
    """A gzip .mailer line attaches the .gz (was Path + ".gz" - TypeError, attachment dropped; an
    already-.gz file never set the name to send)."""
    monkeypatch.setattr(BaseLog.BaseLogger, "log_level", logging.INFO)
    mission = tmp_path / "mission"
    mission.mkdir()
    (mission / ".mailer").write_text(f"pilot@example.com,{tag},gzip\n")
    f = mission / name
    f.write_bytes(b"data\n")
    opts = MagicMock(basestation_etc=tmp_path / "etc", group_etc=None, mission_dir=mission, domain_name=None, reply_addr=None)
    with patch.object(BaseDotFiles.smtplib, "SMTP") as smtp, caplog.at_level(logging.INFO):
        BaseDotFiles.process_mailer(opts, 283, ["eng"], [f], None, None)
    assert "Error processing" not in caplog.text
    assert f'attachment; filename="{attached}"' in smtp.return_value.sendmail.call_args.args[2]


# --- control characters in notifications (sg238 2026-10-30: NULs from a tar header) ---------

TAR_HEADER_BODY = "first line did not contain a version string ustar" + "\x00" * 1812 + "\nnext line"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("plain text", "plain text"),
        ("tab\there\nnew line\r\n", "tab\there\nnew line\r\n"),
        ("ustar" + "\x00" * 1812 + "end", "ustar�end"),
        ("esc\x1b[0mdel\x7f", "esc�[0mdel�"),
        ("", ""),
    ],
    ids=["plain", "whitespace-kept", "nul-run", "esc-del", "empty"],
)
def test_printable_text(text: str, expected: str) -> None:
    assert BaseDotFiles.printable_text(text) == expected


def test_post_slack_strips_control_characters(mock_base_opts: MagicMock) -> None:
    with patch("requests.post", return_value=MagicMock(status_code=200)) as post:
        BaseDotFiles.post_slack(mock_base_opts, 238, "https://hooks.example.com/x", "Subject\x00", TAR_HEADER_BODY)
    data = post.call_args.kwargs["data"]
    assert "\\u0000" not in data and "\x00" not in data and "\\ufffd" in data


def test_send_email_text_strips_control_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BaseDotFiles.sys, "platform", "linux")  # the localhost SMTP path
    opts = MagicMock(reply_addr=None)
    with patch.object(BaseDotFiles.smtplib, "SMTP") as smtp:
        assert BaseDotFiles.send_email_text(opts, "sg238@x", "pilot@x", "SG238", "Subject\x00", TAR_HEADER_BODY) == 0
    sent = smtp.return_value.sendmail.call_args.args[2]
    assert "\x00" not in sent



@pytest.mark.parametrize("error", [ConnectionRefusedError(111, "Connection refused"), TimeoutError("timed out")])
def test_send_email_text_unreachable_server_logs_one_line(monkeypatch: pytest.MonkeyPatch, error: OSError) -> None:
    monkeypatch.setattr(BaseDotFiles.sys, "platform", "linux")  # the localhost SMTP path
    opts = MagicMock(reply_addr=None)
    with (
        patch.object(BaseDotFiles.smtplib, "SMTP", side_effect=error),
        patch.object(BaseDotFiles, "log_error") as log_error,
    ):
        assert BaseDotFiles.send_email_text(opts, "sg686@x", "pilot@x", "SG686", "ALERTS", "line 1\nline 2") == 1
    (message,), kwargs = log_error.call_args
    assert not kwargs and log_error.call_count == 1  # no "exc" - no traceback
    assert "ALERTS" in message and "pilot@x" in message and "localhost" in message and repr(error) in message
    assert "\n" not in message


def test_send_email_text_other_failure_keeps_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BaseDotFiles.sys, "platform", "linux")
    opts = MagicMock(reply_addr=None)
    with patch.object(BaseDotFiles.smtplib, "SMTP") as smtp, patch.object(BaseDotFiles, "log_error") as log_error:
        smtp.return_value.sendmail.side_effect = BaseDotFiles.smtplib.SMTPRecipientsRefused({"pilot@x": (550, b"no")})
        assert BaseDotFiles.send_email_text(opts, "sg686@x", "pilot@x", "SG686", "ALERTS", "body") == 1
    assert log_error.call_args.args[1] == "exc"

# --- extension hooks checked before they're called ---------------------------

_STANDARD_MAIN = (
    "base_opts=None, sg_calib_file_name=None, dive_nc_file_names=None, nc_files_created=None,"
    " processed_other_files=None, known_mailer_tags=None, known_ftp_tags=None, processed_file_names=None"
)


def _extension_mission(tmp_path: pathlib.Path, extensions: str, modules: dict[str, str]) -> MagicMock:
    """A mission dir with a .extensions file and extension modules; base_opts pointing at it.

    Module stems must be unique across the suite - loadmodule caches by stem.
    """
    mission_dir = tmp_path / "mission_dir"
    mission_dir.mkdir()
    (mission_dir / ".extensions").write_text(extensions)
    for name, text in modules.items():
        (mission_dir / name).write_text(text)
    etc = tmp_path / "etc"
    etc.mkdir()
    base_opts = MagicMock()
    base_opts.basestation_directory = tmp_path / "no_install"
    base_opts.basestation_etc = etc
    base_opts.group_etc = None
    base_opts.mission_dir = mission_dir
    return base_opts


def test_process_extensions_skips_mismatched_main(tmp_path: pathlib.Path, caplog: LogCaptureFixture) -> None:
    """A main that can't take its section's call is logged in one line and skipped - no traceback; a good
    one (exact, or **kwargs) still runs."""
    base_opts = _extension_mission(
        tmp_path,
        "[commloggps]\nextsig_good.py\nextsig_nosession.py\nextsig_varkw.py\n",
        {
            "extsig_good.py": f"import sys\ndef main({_STANDARD_MAIN}, session=None):\n"
            "    sys.extsig_good = session\n    return 0\n",
            "extsig_nosession.py": f"def main({_STANDARD_MAIN}):\n    raise AssertionError('called')\n",
            "extsig_varkw.py": "import sys\ndef main(**kwargs):\n    sys.extsig_varkw = kwargs['session']\n"
            "    return 0\n",
        },
    )
    try:
        with caplog.at_level("INFO"):
            ret = BaseDotFiles.process_extensions(("commloggps",), base_opts, session="the session")
        assert ret == 1
        assert sys.extsig_good == "the session"  # ty: ignore[unresolved-attribute]
        assert sys.extsig_varkw == "the session"  # ty: ignore[unresolved-attribute]
        errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert len(errors) == 1
        assert "extsig_nosession.py main() can't be called for section [commloggps]" in errors[0]
        assert "unexpected keyword argument 'session'" in errors[0]
        assert "Traceback" not in caplog.text and "raised an exception" not in caplog.text
    finally:
        for name in ("extsig_good", "extsig_nosession", "extsig_varkw"):
            sys.modules.pop(name, None)
            if hasattr(sys, name):
                delattr(sys, name)


def test_process_extensions_no_main(tmp_path: pathlib.Path, caplog: LogCaptureFixture) -> None:
    base_opts = _extension_mission(tmp_path, "[dive]\nextsig_nomain.py\n", {"extsig_nomain.py": "X = 1\n"})
    try:
        with caplog.at_level("ERROR"):
            assert BaseDotFiles.process_extensions(("dive",), base_opts) == 1
        assert "extsig_nomain.py has no main() - skipping" in caplog.text
    finally:
        sys.modules.pop("extsig_nomain", None)


def test_process_extensions_skips_mismatched_init_extension(
    tmp_path: pathlib.Path, caplog: LogCaptureFixture
) -> None:
    base_opts = _extension_mission(
        tmp_path,
        "[dive]\nextsig_init_bad.py\nextsig_init_good.py\n",
        {
            "extsig_init_bad.py": "def init_extension(module_name, base_opts=None):\n"
            "    raise AssertionError('called')\n",
            "extsig_init_good.py": "import sys\ndef init_extension(module_name, base_opts=None, init_dict=None):\n"
            "    sys.extsig_init_good = init_dict\n    return 0\n",
        },
    )
    try:
        with caplog.at_level("INFO"):
            ret = BaseDotFiles.process_extensions(("init_extension",), base_opts, init_dict={"k": 1})
        assert ret == 1
        assert sys.extsig_init_good == {"k": 1}  # ty: ignore[unresolved-attribute]
        errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert len(errors) == 1
        assert "extsig_init_bad.py init_extension() can't be called" in errors[0]
        assert "unexpected keyword argument 'init_dict'" in errors[0]
    finally:
        for name in ("extsig_init_bad", "extsig_init_good"):
            sys.modules.pop(name, None)
        if hasattr(sys, "extsig_init_good"):
            del sys.extsig_init_good


# --- the shipped extensions take the calls their sections make --------------

_REPO = pathlib.Path(__file__).resolve().parent.parent
_MAIN_KEYWORDS = (
    "base_opts",
    "sg_calib_file_name",
    "dive_nc_file_names",
    "nc_files_created",
    "processed_other_files",
    "known_mailer_tags",
    "known_ftp_tags",
    "processed_file_names",
)
_POSTLOADPROFILEDATA_KEYWORDS = ("nc_dive_file_name", "stats", "globals_d", "log_f", "eng_f", "results_d")

# module (relative to the repo) -> the keywords its main must take beyond the standard set
_SHIPPED_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "KKYY.py": (),
    "SimpleNetCDF.py": (),
    "GliderDAC.py": (),
    "MakePositions.py": (),
    "MakePlotTSProfile.py": (),
    "BaseNetwork.py": (),
    "SimpleExtension.py": ("session",),
    "SimplePlotExtension.py": (),
    "CTDAdjustment.py": (),
    "tools/CorrectSciconTime.py": _POSTLOADPROFILEDATA_KEYWORDS,
    "adcp/BaseADCP.py": (),
    "adcp/BaseADCPMission.py": ("session",),
}


def _shipped(rel: str) -> types.ModuleType:
    path = _REPO / rel
    if not path.exists():
        pytest.skip(f"{rel} isn't in this checkout")  # ty: ignore[too-many-positional-arguments]
    module = Utils.loadmodule(path)
    assert module is not None
    return module


@pytest.mark.parametrize("rel", list(_SHIPPED_EXTENSIONS))
def test_shipped_extension_hooks_bind(rel: str) -> None:
    module = _shipped(rel)
    assert Utils.call_mismatch(module.main, 0, (*_MAIN_KEYWORDS, *_SHIPPED_EXTENSIONS[rel])) is None
    if hasattr(module, "init_extension"):
        assert Utils.call_mismatch(module.init_extension, 1, ("base_opts", "init_dict")) is None
    if hasattr(module, "load_additional_arguments"):
        assert Utils.call_mismatch(module.load_additional_arguments, 0, ()) is None
