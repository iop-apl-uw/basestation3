"""Tests for the rawxfer C programs (rawxfer/rawrcv.c, rawsend.c): built here and driven through pipes."""

import hashlib
import os
import pathlib
import shutil
import signal
import struct
import subprocess
from unittest.mock import MagicMock

import pytest

import CommLog

RAWXFER = pathlib.Path(__file__).resolve().parent.parent / "rawxfer"
TIMEOUT = 20  # seconds - the old rawsend spun forever on a read error

pytestmark = pytest.mark.skipif(
    shutil.which("cc") is None or shutil.which("make") is None, reason="needs a C compiler and make"
)


@pytest.fixture(scope="module")
def bin_dir(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """Builds rawrcv2 and rawsend from a copy of rawxfer/ (so the tree's own .o files aren't touched)."""
    build = tmp_path_factory.mktemp("rawxfer")
    for src in RAWXFER.glob("*.[ch]"):
        shutil.copy(src, build)
    shutil.copy(RAWXFER / "Makefile", build)
    subprocess.run(
        ["make", "-C", str(build), "CC=cc", "CFLAGS=-Wall", "rawrcv2", "rawsend"],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return build


def _env() -> dict[str, str]:
    return {**os.environ, "USER": "sg686"}


def _rawrcvb(bin_dir: pathlib.Path, cwd: pathlib.Path, n_files: int, data: bytes) -> subprocess.CompletedProcess:
    # rawrcv2 picks batch mode from argv[0], as when the glider runs it by its rawrcvb link
    return subprocess.run(
        ["rawrcvb", str(n_files)],
        executable=bin_dir / "rawrcv2",
        input=data,
        cwd=cwd,
        env=_env(),
        capture_output=True,
        timeout=TIMEOUT,
        check=False,
    )


def _batch_file(name: str, body: bytes) -> bytes:
    """One file as the glider sends it to rawrcvb: a 52-byte header (size, name, MD5), then the data."""
    return (
        struct.pack(">I", len(body))
        + name.encode().ljust(16, b"\0")
        + hashlib.md5(body).hexdigest().encode()  # noqa: S324 - rawxfer's own integrity check, not security
        + body
    )


def _comm_log(cwd: pathlib.Path) -> list[str]:
    """The comm.log lines rawxfer wrote, without their time stamp and [sgNNN] tag."""
    return [line.split(" ", 2)[2] for line in (cwd / "comm.log").read_text().splitlines()]


def _raw_status(cwd: pathlib.Path) -> dict[str, list[str]]:
    """Parses rawxfer's comm.log lines, wrapped in a call, with CommLog."""
    comm_log = cwd / "comm.log"
    comm_log.write_text(
        "Connected at 2026-12-07T10:00:00Z (sg686)\nlogged in\n"
        + comm_log.read_text()
        + "Disconnected at 2026-12-07T10:05:00Z (normal)\n"
    )
    base_opts = MagicMock()
    base_opts.mission_dir = cwd
    commlog, _, _, _, _ = CommLog.process_comm_log(comm_log, base_opts)
    assert commlog is not None
    return commlog.sessions[0].raw_status


def test_rawrcvb_ok(bin_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    body = bytes(range(256)) * 10
    result = _rawrcvb(bin_dir, tmp_path, 1, _batch_file("sg0042dz.x00", body))
    assert (result.returncode, result.stdout) == (0, b"READY!OK")
    assert (tmp_path / "sg0042dz.x00").read_bytes() == body
    log = _comm_log(tmp_path)
    assert log[0] == "ready to receive 1 files"
    assert log[1] == "Receiving 2560 bytes of sg0042dz.x00"
    assert log[2].startswith("Received 2560 bytes of sg0042dz.x00 (")
    assert log[3] == "OK"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")
def test_rawrcvb_uncreatable_file(bin_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """A file rawrcvb can't create is read and dropped (E0), and the run goes on to the next one.

    The old rawrcvb wrote to a NULL FILE * and crashed, with nothing in comm.log.
    """
    stuck = tmp_path / "sg0042dz.x00"
    stuck.write_bytes(b"left by someone else")
    stuck.chmod(0o400)
    first, second = b"a" * 1000, b"b" * 500
    result = _rawrcvb(
        bin_dir, tmp_path, 2, _batch_file("sg0042dz.x00", first) + _batch_file("sg0042dz.x01", second)
    )
    # E0 leaves x00 owed: this "glider" never resends it, so the run ends waiting for it
    assert (result.returncode, result.stdout) == (1, b"READY!E0OK")
    assert stuck.read_bytes() == b"left by someone else"
    assert (tmp_path / "sg0042dz.x01").read_bytes() == second
    log = _comm_log(tmp_path)
    assert log[2].startswith("cannot create sg0042dz.x00: ") and log[2].endswith(" - file discarded")
    assert log[3].startswith("Received 1000 bytes of sg0042dz.x00 (")
    assert log[4] == "E0 1000 0"
    assert log[-2:] == ["OK", "did not receive 52 header bytes"]
    assert _raw_status(tmp_path) == {"sg0042dz.x00": ["E0"], "sg0042dz.x01": ["OK"]}


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")
def test_rawrcv_single_uncreatable_file(bin_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    stuck = tmp_path / "sg0042dz.x00"
    stuck.write_bytes(b"")
    stuck.chmod(0o400)
    result = subprocess.run(
        ["rawrcv", "sg0042dz.x00"],
        executable=bin_dir / "rawrcv2",
        input=b"",
        cwd=tmp_path,
        env=_env(),
        capture_output=True,
        timeout=TIMEOUT,
        check=False,
    )
    assert (result.returncode, result.stdout) == (1, b"NO!")
    (line,) = _comm_log(tmp_path)
    assert line.startswith("cannot create sg0042dz.x00: ")


def _rawsend(
    bin_dir: pathlib.Path, cwd: pathlib.Path, name: str, stdout: int, *, ignore_sigpipe: bool = False
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["rawsend", name],
        executable=bin_dir / "rawsend",
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=_env(),
        timeout=TIMEOUT,
        check=False,
        # as on a dropped line, a write fails (EPIPE here) rather than killing the process
        preexec_fn=(lambda: signal.signal(signal.SIGPIPE, signal.SIG_IGN)) if ignore_sigpipe else None,
    )


def test_rawsend_ok(bin_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    body = os.urandom(5000)
    (tmp_path / "cmdfile").write_bytes(body)
    result = _rawsend(bin_dir, tmp_path, "cmdfile", subprocess.PIPE)
    assert result.returncode == 0
    assert result.stdout == b"READY!" + struct.pack(">I", 5000) + body
    assert _comm_log(tmp_path) == ["Sending 5000 bytes of cmdfile", "Sent 5000 bytes of cmdfile"]


def test_rawsend_read_error(bin_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """A read error ends the send (the old rawsend looped on it forever)."""
    (tmp_path / "adir").mkdir()  # opens, but reading it fails (EISDIR)
    result = _rawsend(bin_dir, tmp_path, "adir", subprocess.PIPE)
    assert result.returncode == 1
    log = _comm_log(tmp_path)
    assert log[1].startswith("read error after 0 bytes of adir: ")
    assert log[2] == "Sent 0 bytes of adir"


def test_rawsend_write_error_closed_line(bin_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    (tmp_path / "cmdfile").write_bytes(b"x" * 5000)
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        result = _rawsend(bin_dir, tmp_path, "cmdfile", write_end, ignore_sigpipe=True)
    finally:
        os.close(write_end)
    assert result.returncode == 1
    log = _comm_log(tmp_path)
    assert log[1].startswith("write error after 0 bytes of cmdfile: ")
    assert log[2] == "Sent 0 bytes of cmdfile"


@pytest.mark.skipif(not pathlib.Path("/dev/full").exists(), reason="no /dev/full (Linux only)")
def test_rawsend_write_error_disk_full(bin_dir: pathlib.Path, tmp_path: pathlib.Path) -> None:
    (tmp_path / "cmdfile").write_bytes(b"x" * 5000)
    with pathlib.Path("/dev/full").open("wb") as full:
        result = _rawsend(bin_dir, tmp_path, "cmdfile", full.fileno())
    assert result.returncode == 1
    assert _comm_log(tmp_path)[1].startswith("write error after 0 bytes of cmdfile: ")
