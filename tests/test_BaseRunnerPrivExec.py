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

import ctypes
import dataclasses
import os
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import uuid
from collections.abc import Iterator
from typing import NoReturn
from unittest import mock

import orjson
import pytest

import BaseRunnerPrivExec
import SiteConfig


@pytest.fixture
def short_socket_path() -> Iterator[pathlib.Path]:
    """A short-enough AF_UNIX socket path.

    pytest's tmp_path nests deep enough on macOS to exceed AF_UNIX's
    ~104 byte path limit, so socket-server tests need their own shallow
    path under the system temp dir instead.
    """
    path = pathlib.Path(tempfile.gettempdir()) / f"brpe-{uuid.uuid4().hex[:8]}.sock"
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def _recv_response(sock: socket.socket) -> dict:
    data = BaseRunnerPrivExec._recv_frame(sock)
    assert data is not None
    return orjson.loads(data)


def _make_site(
    tmp_path: pathlib.Path,
    *,
    uid: int = 4242,
    gid: int = 4343,
    name: str = "seaglider",
    jail_root: pathlib.Path | None = None,
) -> SiteConfig.SiteConfig:
    watch_dir = tmp_path / name
    watch_dir.mkdir(exist_ok=True)
    return SiteConfig.SiteConfig(
        name=name,
        watch_dir=watch_dir,
        jail_root=jail_root,
        runner_user="ioprunner",
        runner_uid=uid,
        runner_gid=gid,
    )


# --- framing helpers ---


def test_send_and_recv_frame_roundtrip() -> None:
    a, b = socket.socketpair()
    try:
        BaseRunnerPrivExec._send_frame(a, b"hello world")
        assert BaseRunnerPrivExec._recv_frame(b) == b"hello world"
    finally:
        a.close()
        b.close()


def test_recv_frame_returns_none_on_early_close() -> None:
    a, b = socket.socketpair()
    try:
        a.close()
        assert BaseRunnerPrivExec._recv_frame(b) is None
    finally:
        b.close()


def test_recv_frame_returns_none_on_partial_header() -> None:
    a, b = socket.socketpair()
    try:
        a.send(b"\x00\x00")  # 2 of 4 header bytes, then close
        a.close()
        assert BaseRunnerPrivExec._recv_frame(b) is None
    finally:
        b.close()


# --- _peer_uid ---


def test_peer_uid_none_without_so_peercred(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(socket, "SO_PEERCRED", raising=False)
    a, b = socket.socketpair()
    try:
        assert BaseRunnerPrivExec._peer_uid(a) is None
    finally:
        a.close()
        b.close()


def test_peer_uid_reads_so_peercred(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)

    def fake_getsockopt(self: socket.socket, level: int, optname: int, buflen: int) -> bytes:
        return struct.pack("3i", 1234, 4242, 5555)

    monkeypatch.setattr(socket.socket, "getsockopt", fake_getsockopt)
    a, b = socket.socketpair()
    try:
        assert BaseRunnerPrivExec._peer_uid(a) == 4242
    finally:
        a.close()
        b.close()


# --- _set_child_subreaper ---


class _FakeLibc:
    def __init__(self, ret: int) -> None:
        self.ret = ret
        self.calls: list[tuple[object, ...]] = []

    def prctl(self, *args: object) -> int:
        self.calls.append(args)
        return self.ret


def test_set_child_subreaper_noop_on_non_linux(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    BaseRunnerPrivExec._set_child_subreaper()
    assert any(r.levelname == "WARNING" for r in caplog.records)


def test_set_child_subreaper_success_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    fake = _FakeLibc(0)
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: fake)
    BaseRunnerPrivExec._set_child_subreaper()
    assert fake.calls == [(36, 1, 0, 0, 0)]


def test_set_child_subreaper_failure_logs_warning(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    fake = _FakeLibc(-1)
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: fake)
    monkeypatch.setattr(ctypes, "get_errno", lambda: 1)
    BaseRunnerPrivExec._set_child_subreaper()
    assert any(r.levelname == "WARNING" for r in caplog.records)


# --- PrivilegeDropper ---


def test_privilege_dropper_call_order(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(
        os, "initgroups", lambda user, gid: calls.append(("initgroups", user, gid))
    )
    monkeypatch.setattr(os, "setgid", lambda gid: calls.append(("setgid", gid)))
    monkeypatch.setattr(os, "setuid", lambda uid: calls.append(("setuid", uid)))
    monkeypatch.setattr(
        BaseRunnerPrivExec.Capabilities,
        "drop_all_capabilities",
        lambda: calls.append(("drop_all_capabilities",)),
    )
    monkeypatch.setattr(
        os, "execve", lambda path, argv, env: calls.append(("execve", path, argv, env))
    )

    BaseRunnerPrivExec.PrivilegeDropper().drop_and_exec(
        "sg090-runner", 4242, 4343, ["/bin/true"], {"PATH": "/bin"}
    )

    assert calls == [
        ("initgroups", "sg090-runner", 4343),
        ("setgid", 4343),
        ("setuid", 4242),
        ("drop_all_capabilities",),
        ("execve", "/bin/true", ["/bin/true"], {"PATH": "/bin"}),
    ]


def test_privilege_dropper_never_execs_if_capabilities_remain(monkeypatch: pytest.MonkeyPatch) -> None:
    """If the capability drop fails, the job must not be exec'd at all."""
    calls = []
    monkeypatch.setattr(os, "initgroups", lambda user, gid: None)
    monkeypatch.setattr(os, "setgid", lambda gid: None)
    monkeypatch.setattr(os, "setuid", lambda uid: None)

    def _fail() -> None:
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(BaseRunnerPrivExec.Capabilities, "drop_all_capabilities", _fail)
    monkeypatch.setattr(os, "execve", lambda *a: calls.append("execve"))

    with pytest.raises(OSError):
        BaseRunnerPrivExec.PrivilegeDropper().drop_and_exec(
            "sg090-runner", 4242, 4343, ["/bin/true"], {"PATH": "/bin"}
        )
    assert calls == []


# --- ChildTable ---


def test_child_table_status_before_reap() -> None:
    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=lambda *_: (0, 0))
    table.note_started(111)
    assert table.status(111) == (False, None)


def test_child_table_reaps_and_reports_returncode() -> None:
    responses = iter([(111, 0), (0, 0)])

    def fake_waitpid(pid: int, opts: int) -> tuple[int, int]:
        return next(responses)

    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=fake_waitpid)
    table.note_started(111)
    assert table.status(111) == (True, 0)


def test_child_table_reports_nonzero_returncode() -> None:
    # 3 << 8 encodes a normal exit with status 3.
    responses = iter([(222, 3 << 8), (0, 0)])

    def fake_waitpid(pid: int, opts: int) -> tuple[int, int]:
        return next(responses)

    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=fake_waitpid)
    table.note_started(222)
    assert table.status(222) == (True, 3)


def test_child_table_unknown_pid_raises() -> None:
    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=lambda *_: (0, 0))
    with pytest.raises(KeyError):
        table.status(999)


def test_child_table_reap_stops_on_child_process_error() -> None:
    def fake_waitpid(pid: int, opts: int) -> tuple[int, int]:
        raise ChildProcessError()

    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=fake_waitpid)
    table.reap_available()  # must not raise


def test_child_table_removes_job_cgroup_on_reap(tmp_path: pathlib.Path) -> None:
    responses = iter([(111, 0), (0, 0)])

    def fake_waitpid(pid: int, opts: int) -> tuple[int, int]:
        return next(responses)

    cgroup_root = tmp_path / "cgroup"
    job_cgroup = cgroup_root / "site-seaglider" / "job-abc123"
    job_cgroup.mkdir(parents=True)

    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=fake_waitpid, cgroup_root=cgroup_root)
    table.note_started(111, site_name="seaglider", job_id="abc123")
    table.status(111)

    assert not job_cgroup.exists()


def test_child_table_no_cleanup_when_cgroup_root_unset() -> None:
    responses = iter([(111, 0), (0, 0)])

    def fake_waitpid(pid: int, opts: int) -> tuple[int, int]:
        return next(responses)

    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=fake_waitpid)  # cgroup_root=None
    table.note_started(111, site_name="seaglider", job_id="abc123")
    table.status(111)  # must not raise


def test_child_table_no_cleanup_when_location_not_supplied(tmp_path: pathlib.Path) -> None:
    responses = iter([(111, 0), (0, 0)])

    def fake_waitpid(pid: int, opts: int) -> tuple[int, int]:
        return next(responses)

    table = BaseRunnerPrivExec.ChildTable(
        waitpid_fn=fake_waitpid, cgroup_root=tmp_path / "cgroup"
    )
    table.note_started(111)  # bare, as every pre-existing caller does
    table.status(111)  # must not raise, nothing to clean up


def test_child_table_rmdir_failure_is_caught_and_logged(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    responses = iter([(111, 0), (0, 0)])

    def fake_waitpid(pid: int, opts: int) -> tuple[int, int]:
        return next(responses)

    # No job_cgroup ever created -> rmdir() raises FileNotFoundError.
    cgroup_root = tmp_path / "cgroup"
    table = BaseRunnerPrivExec.ChildTable(waitpid_fn=fake_waitpid, cgroup_root=cgroup_root)
    table.note_started(111, site_name="seaglider", job_id="abc123")

    assert table.status(111) == (True, 0)
    assert any(r.levelname == "WARNING" for r in caplog.records)


# --- validate_dispatch_request ---


def test_validate_dispatch_request_valid(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    sites = {"seaglider": site}
    log_file = site.watch_dir / "baselog.log"
    request = {
        "site": "seaglider",
        "argv": ["/bin/true"],
        "log_file": str(log_file),
        "job_id": "job-abc",
    }

    req = BaseRunnerPrivExec.validate_dispatch_request(sites, request)

    assert req.site is site
    assert req.argv == ["/bin/true"]
    assert req.log_file == log_file
    assert req.job_id == "job-abc"


def test_validate_dispatch_request_missing_job_id(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    log_file = site.watch_dir / "baselog.log"
    request = {"site": "seaglider", "argv": ["/bin/true"], "log_file": str(log_file)}
    with pytest.raises(ValueError, match="job_id"):
        BaseRunnerPrivExec.validate_dispatch_request({"seaglider": site}, request)


def test_validate_dispatch_request_empty_job_id(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    log_file = site.watch_dir / "baselog.log"
    request = {
        "site": "seaglider",
        "argv": ["/bin/true"],
        "log_file": str(log_file),
        "job_id": "",
    }
    with pytest.raises(ValueError, match="job_id"):
        BaseRunnerPrivExec.validate_dispatch_request({"seaglider": site}, request)


def test_validate_dispatch_request_unknown_site(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match="unknown site"):
        BaseRunnerPrivExec.validate_dispatch_request({}, {"site": "nope"})


def test_validate_dispatch_request_missing_site_key(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match="unknown site"):
        BaseRunnerPrivExec.validate_dispatch_request({}, {})


def test_validate_dispatch_request_bad_argv(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    request = {"site": "seaglider", "argv": "not-a-list", "log_file": "x"}
    with pytest.raises(ValueError, match="argv"):
        BaseRunnerPrivExec.validate_dispatch_request({"seaglider": site}, request)


def test_validate_dispatch_request_empty_argv(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    request = {"site": "seaglider", "argv": [], "log_file": "x"}
    with pytest.raises(ValueError, match="argv"):
        BaseRunnerPrivExec.validate_dispatch_request({"seaglider": site}, request)


def test_validate_dispatch_request_bad_log_file_type(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    request = {"site": "seaglider", "argv": ["/bin/true"], "log_file": 12345}
    with pytest.raises(ValueError, match="log_file must be a string"):
        BaseRunnerPrivExec.validate_dispatch_request({"seaglider": site}, request)


def test_validate_dispatch_request_log_file_outside_site_tree(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    outside = tmp_path / "elsewhere" / "baselog.log"
    request = {"site": "seaglider", "argv": ["/bin/true"], "log_file": str(outside)}
    with pytest.raises(ValueError, match="not contained"):
        BaseRunnerPrivExec.validate_dispatch_request({"seaglider": site}, request)


def test_validate_dispatch_request_no_roots_at_all(tmp_path: pathlib.Path) -> None:
    site = SiteConfig.SiteConfig(
        name="seaglider",
        watch_dir=tmp_path / "unused",
        jail_root=None,
        runner_user="ioprunner",
        runner_uid=1,
        runner_gid=1,
    )
    object.__setattr__(site, "watch_dir", None)
    request = {"site": "seaglider", "argv": ["/bin/true"], "log_file": "/tmp/x"}
    with pytest.raises(ValueError, match="not contained"):
        BaseRunnerPrivExec.validate_dispatch_request({"seaglider": site}, request)


# --- PrivExecServer.handle_dispatch / _run_child ---


def test_handle_dispatch_success(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    server = BaseRunnerPrivExec.PrivExecServer(
        {"seaglider": site}, mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper), fork_fn=lambda: 4242
    )
    log_file = site.watch_dir / "baselog.log"
    request = {
        "site": "seaglider",
        "argv": ["/bin/true"],
        "log_file": str(log_file),
        "job_id": "job1",
    }

    response = server.handle_dispatch(request)

    assert response == {"ok": True, "pid": 4242}
    assert server._children.status(4242) == (False, None)
    assert server._children._job_locations[4242] == ("seaglider", "job1")


def test_handle_dispatch_child_branch_calls_run_child(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    server = BaseRunnerPrivExec.PrivExecServer(
        {"seaglider": site},
        mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper),
        fork_fn=lambda: 0,
    )
    calls = []

    def fake_run_child(req: BaseRunnerPrivExec.DispatchRequest, log_fd: int) -> None:
        calls.append((req, log_fd))
        raise SystemExit(0)  # _run_child never returns for real either

    monkeypatch.setattr(server, "_run_child", fake_run_child)

    log_file = site.watch_dir / "baselog.log"
    request = {
        "site": "seaglider",
        "argv": ["/bin/true"],
        "log_file": str(log_file),
        "job_id": "job1",
    }

    with pytest.raises(SystemExit):
        server.handle_dispatch(request)

    assert len(calls) == 1


def test_handle_dispatch_rejects_invalid_request(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    server = BaseRunnerPrivExec.PrivExecServer(
        {}, mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper)
    )
    response = server.handle_dispatch({"site": "nope"})
    assert response["ok"] is False
    assert "unknown site" in response["error"]


def test_handle_dispatch_log_file_open_failure(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    server = BaseRunnerPrivExec.PrivExecServer(
        {"seaglider": site}, mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper)
    )
    # A directory that doesn't exist as a parent -> os.open raises OSError.
    bad_log_file = site.watch_dir / "no" / "such" / "dir" / "baselog.log"
    request = {
        "site": "seaglider",
        "argv": ["/bin/true"],
        "log_file": str(bad_log_file),
        "job_id": "job1",
    }

    response = server.handle_dispatch(request)

    assert response["ok"] is False
    assert "could not open log_file" in response["error"]


def test_handle_dispatch_fork_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)

    def _raise_fork() -> NoReturn:
        raise OSError("out of resources")

    server = BaseRunnerPrivExec.PrivExecServer(
        {"seaglider": site},
        mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper),
        fork_fn=_raise_fork,
    )
    log_file = site.watch_dir / "baselog.log"
    request = {
        "site": "seaglider",
        "argv": ["/bin/true"],
        "log_file": str(log_file),
        "job_id": "job1",
    }

    response = server.handle_dispatch(request)

    assert response["ok"] is False
    assert "fork failed" in response["error"]


class _ExitCalled(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def test_run_child_drops_privilege_and_exits_126(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    dup2_calls = []
    monkeypatch.setattr(os, "dup2", lambda fd, target: dup2_calls.append((fd, target)))
    monkeypatch.setattr(os, "close", lambda fd: dup2_calls.append(("close", fd)))
    monkeypatch.setattr(os, "_exit", lambda code: (_ for _ in ()).throw(_ExitCalled(code)))

    dropper = mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper)
    site = _make_site(tmp_path)
    server = BaseRunnerPrivExec.PrivExecServer({"seaglider": site}, dropper)
    req = BaseRunnerPrivExec.DispatchRequest(
        site=site, argv=["/bin/true"], log_file=site.watch_dir / "baselog.log", job_id="job1"
    )

    with pytest.raises(_ExitCalled) as excinfo:
        server._run_child(req, log_fd=99)

    assert excinfo.value.code == 126
    dropper.drop_and_exec.assert_called_once_with(
        site.runner_user,
        site.runner_uid,
        site.runner_gid,
        ["/bin/true"],
        {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(req.log_file.parent),
        },
    )
    assert (99, 1) in dup2_calls
    assert (99, 2) in dup2_calls


def test_run_child_exits_127_on_exception(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    # Only fail for our synthetic log_fd - a blanket-raising fake would also
    # break pytest's own fd-capture teardown, which calls os.dup2 for real.
    real_dup2 = os.dup2

    def fake_dup2(fd: int, target: int) -> int:
        if fd == 99:
            raise OSError("dup2 fail")
        return real_dup2(fd, target)

    monkeypatch.setattr(os, "dup2", fake_dup2)
    monkeypatch.setattr(os, "_exit", lambda code: (_ for _ in ()).throw(_ExitCalled(code)))

    dropper = mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper)
    site = _make_site(tmp_path)
    server = BaseRunnerPrivExec.PrivExecServer({"seaglider": site}, dropper)
    req = BaseRunnerPrivExec.DispatchRequest(
        site=site, argv=["/bin/true"], log_file=site.watch_dir / "baselog.log", job_id="job1"
    )

    with pytest.raises(_ExitCalled) as excinfo:
        server._run_child(req, log_fd=99)

    assert excinfo.value.code == 127
    dropper.drop_and_exec.assert_not_called()


def test_run_child_joins_cgroup_before_dropping_privilege(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setattr(os, "dup2", lambda fd, target: None)
    monkeypatch.setattr(os, "close", lambda fd: None)
    monkeypatch.setattr(os, "_exit", lambda code: (_ for _ in ()).throw(_ExitCalled(code)))

    calls = []
    dropper = mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper)
    dropper.drop_and_exec.side_effect = lambda *a, **k: calls.append("drop_and_exec")
    joiner = mock.Mock(spec=BaseRunnerPrivExec.CgroupJoiner)
    joiner.join.side_effect = lambda *a, **k: calls.append("join")

    site = _make_site(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    server = BaseRunnerPrivExec.PrivExecServer(
        {"seaglider": site}, dropper, joiner=joiner, cgroup_root=cgroup_root
    )
    req = BaseRunnerPrivExec.DispatchRequest(
        site=site, argv=["/bin/true"], log_file=site.watch_dir / "baselog.log", job_id="job1"
    )

    with pytest.raises(_ExitCalled) as excinfo:
        server._run_child(req, log_fd=99)

    assert excinfo.value.code == 126
    assert calls == ["join", "drop_and_exec"]
    joiner.join.assert_called_once_with(site, "job1", cgroup_root)


def test_run_child_skips_join_when_no_cgroup_root(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setattr(os, "dup2", lambda fd, target: None)
    monkeypatch.setattr(os, "close", lambda fd: None)
    monkeypatch.setattr(os, "_exit", lambda code: (_ for _ in ()).throw(_ExitCalled(code)))

    dropper = mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper)
    joiner = mock.Mock(spec=BaseRunnerPrivExec.CgroupJoiner)
    site = _make_site(tmp_path)
    server = BaseRunnerPrivExec.PrivExecServer(
        {"seaglider": site}, dropper, joiner=joiner, cgroup_root=None
    )
    req = BaseRunnerPrivExec.DispatchRequest(
        site=site, argv=["/bin/true"], log_file=site.watch_dir / "baselog.log", job_id="job1"
    )

    with pytest.raises(_ExitCalled):
        server._run_child(req, log_fd=99)

    joiner.join.assert_not_called()
    dropper.drop_and_exec.assert_called_once()


def test_run_child_still_execs_when_joiner_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(os, "dup2", lambda fd, target: None)
    monkeypatch.setattr(os, "close", lambda fd: None)
    monkeypatch.setattr(os, "_exit", lambda code: (_ for _ in ()).throw(_ExitCalled(code)))

    dropper = mock.Mock(spec=BaseRunnerPrivExec.PrivilegeDropper)
    joiner = mock.Mock(spec=BaseRunnerPrivExec.CgroupJoiner)
    joiner.join.side_effect = RuntimeError("simulated cgroup failure")

    site = _make_site(tmp_path)
    server = BaseRunnerPrivExec.PrivExecServer(
        {"seaglider": site},
        dropper,
        joiner=joiner,
        cgroup_root=tmp_path / "cgroup",
    )
    req = BaseRunnerPrivExec.DispatchRequest(
        site=site, argv=["/bin/true"], log_file=site.watch_dir / "baselog.log", job_id="job1"
    )

    with pytest.raises(_ExitCalled) as excinfo:
        server._run_child(req, log_fd=99)

    # Fail-open: a raising joiner must never prevent the job from launching.
    assert excinfo.value.code == 126
    dropper.drop_and_exec.assert_called_once()
    assert any(r.levelname == "WARNING" for r in caplog.records)


# --- CgroupJoiner ---


def test_cgroup_joiner_writes_cpu_max_for_quota(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    site = dataclasses.replace(site, cpu_quota_pct=60)
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    site_cgroup = cgroup_root / f"site-{site.name}"
    assert (site_cgroup / "cpu.max").read_text() == "60000 100000\n"


def test_cgroup_joiner_no_cpu_max_when_quota_unset(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)  # cpu_quota_pct defaults to None
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    site_cgroup = cgroup_root / f"site-{site.name}"
    assert not (site_cgroup / "cpu.max").exists()


def test_cgroup_joiner_writes_cpu_weight(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    site = dataclasses.replace(site, cpu_weight=50)
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    site_cgroup = cgroup_root / f"site-{site.name}"
    assert (site_cgroup / "cpu.weight").read_text() == "50\n"


def test_cgroup_joiner_no_cpu_weight_when_unset(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)  # cpu_weight defaults to None
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    site_cgroup = cgroup_root / f"site-{site.name}"
    assert not (site_cgroup / "cpu.weight").exists()


def test_cgroup_joiner_creates_job_leaf_cgroup(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)  # no memory limits set
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    # Created unconditionally, even with no memory_high_mb/memory_max_mb -
    # purely so memory.current is readable for tracking.
    assert (cgroup_root / f"site-{site.name}" / "job-job1").is_dir()


def test_cgroup_joiner_writes_memory_high(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    site = dataclasses.replace(site, memory_high_mb=512)
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    job_cgroup = cgroup_root / f"site-{site.name}" / "job-job1"
    assert (job_cgroup / "memory.high").read_text() == f"{512 * 1024 * 1024}\n"


def test_cgroup_joiner_no_memory_high_when_unset(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)  # memory_high_mb defaults to None
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    job_cgroup = cgroup_root / f"site-{site.name}" / "job-job1"
    assert not (job_cgroup / "memory.high").exists()


def test_cgroup_joiner_writes_memory_max(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    site = dataclasses.replace(site, memory_max_mb=1024)
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    job_cgroup = cgroup_root / f"site-{site.name}" / "job-job1"
    assert (job_cgroup / "memory.max").read_text() == f"{1024 * 1024 * 1024}\n"


def test_cgroup_joiner_no_memory_max_when_unset(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)  # memory_max_mb defaults to None
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    job_cgroup = cgroup_root / f"site-{site.name}" / "job-job1"
    assert not (job_cgroup / "memory.max").exists()


def test_cgroup_joiner_enables_memory_controller_at_both_levels(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    site_cgroup = cgroup_root / f"site-{site.name}"
    assert (cgroup_root / "cgroup.subtree_control").read_text() == "+memory\n"
    assert (site_cgroup / "cgroup.subtree_control").read_text() == "+memory\n"


def test_cgroup_joiner_writes_pid_to_job_leaf_not_site_level(tmp_path: pathlib.Path) -> None:
    site = _make_site(tmp_path)
    cgroup_root = tmp_path / "cgroup"

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", cgroup_root)

    site_cgroup = cgroup_root / f"site-{site.name}"
    job_cgroup = site_cgroup / "job-job1"
    assert (job_cgroup / "cgroup.procs").read_text() == f"{os.getpid()}\n"
    # cgroup v2's "no internal process" rule: once "memory" is enabled in
    # site_cgroup's own subtree_control (for job_cgroup's benefit), it can
    # no longer hold member processes directly - the pid must live one
    # level deeper now.
    assert not (site_cgroup / "cgroup.procs").exists()


def test_cgroup_joiner_write_failure_is_caught_and_logged(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _make_site(tmp_path)
    # A file where a directory needs to go - mkdir(parents=True) raises
    # NotADirectoryError (an OSError subclass) instead of succeeding.
    blocker = tmp_path / "cgroup"
    blocker.write_text("not a directory")

    BaseRunnerPrivExec.CgroupJoiner().join(site, "job1", blocker)

    assert any(r.levelname == "WARNING" for r in caplog.records)


# --- PrivExecServer.handle_status / handle_request ---


def test_handle_status_bad_pid_type() -> None:
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    assert server.handle_status({"pid": "not-an-int"})["ok"] is False


def test_handle_status_unknown_pid() -> None:
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    response = server.handle_status({"pid": 999})
    assert response == {"ok": False, "error": "unknown pid 999"}


def test_handle_status_known_running_pid() -> None:
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    server._children.note_started(555)
    response = server.handle_status({"pid": 555})
    assert response == {"ok": True, "done": False, "returncode": None}


def test_handle_request_routes_status() -> None:
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    response = server.handle_request({"query": "status", "pid": 999})
    assert response["ok"] is False
    assert "unknown pid" in response["error"]


def test_handle_request_routes_dispatch() -> None:
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    response = server.handle_request({"site": "nope"})
    assert response["ok"] is False
    assert "unknown site" in response["error"]


# --- PrivExecServer.handle_connection ---


def test_handle_connection_rejects_wrong_peer_uid(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setattr(BaseRunnerPrivExec, "_peer_uid", lambda conn: os.getuid() + 1)
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    a, b = socket.socketpair()
    try:
        BaseRunnerPrivExec._send_frame(b, orjson.dumps({"query": "status", "pid": 1}))
        server.handle_connection(a)
        b.settimeout(0.2)
        with pytest.raises((TimeoutError, OSError)):
            b.recv(4)
    finally:
        a.close()
        b.close()


def test_handle_connection_returns_early_on_no_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BaseRunnerPrivExec, "_peer_uid", lambda conn: None)
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    a, b = socket.socketpair()
    try:
        b.close()
        server.handle_connection(a)  # must not raise
    finally:
        a.close()


def test_handle_connection_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BaseRunnerPrivExec, "_peer_uid", lambda conn: None)
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    a, b = socket.socketpair()
    try:
        BaseRunnerPrivExec._send_frame(b, b"not json{{{")
        server.handle_connection(a)
        response = _recv_response(b)
        assert response["ok"] is False
        assert "invalid JSON" in response["error"]
    finally:
        a.close()
        b.close()


def test_handle_connection_non_dict_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BaseRunnerPrivExec, "_peer_uid", lambda conn: None)
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    a, b = socket.socketpair()
    try:
        BaseRunnerPrivExec._send_frame(b, orjson.dumps([1, 2, 3]))
        server.handle_connection(a)
        response = _recv_response(b)
        assert response["ok"] is False
        assert "must be an object" in response["error"]
    finally:
        a.close()
        b.close()


def test_handle_connection_full_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BaseRunnerPrivExec, "_peer_uid", lambda conn: None)
    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    a, b = socket.socketpair()
    try:
        BaseRunnerPrivExec._send_frame(b, orjson.dumps({"query": "status", "pid": 42}))
        server.handle_connection(a)
        response = _recv_response(b)
        assert response == {"ok": False, "error": "unknown pid 42"}
    finally:
        a.close()
        b.close()


# --- PrivExecServer.serve_forever ---


def test_serve_forever_serves_one_request_then_stops(monkeypatch: pytest.MonkeyPatch, short_socket_path: pathlib.Path) -> None:
    monkeypatch.setattr(BaseRunnerPrivExec, "_peer_uid", lambda conn: None)
    socket_path = short_socket_path
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(socket_path))
    listener.listen(1)

    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    stop_event = threading.Event()
    responses = []

    def _client() -> None:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(str(socket_path))
        BaseRunnerPrivExec._send_frame(client, orjson.dumps({"query": "status", "pid": 1}))
        responses.append(_recv_response(client))
        client.close()
        stop_event.set()

    thread = threading.Thread(target=_client)
    thread.start()
    server.serve_forever(listener, stop_event)
    thread.join(timeout=5)
    listener.close()

    assert responses == [{"ok": False, "error": "unknown pid 1"}]


def test_main_returns_1_on_bad_sites_config(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    bad_config = tmp_path / "sites.yaml"
    bad_config.write_text("[\n")  # syntactically invalid YAML
    monkeypatch.setattr(
        sys, "argv", ["BaseRunnerPrivExec.py", "--sites_config", str(bad_config)]
    )
    assert BaseRunnerPrivExec.main() == 1


def test_serve_forever_reaps_on_accept_timeout(monkeypatch: pytest.MonkeyPatch, short_socket_path: pathlib.Path) -> None:
    socket_path = short_socket_path
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(socket_path))
    listener.listen(1)

    server = BaseRunnerPrivExec.PrivExecServer({}, mock.Mock())
    reap_calls = []
    monkeypatch.setattr(server._children, "reap_available", lambda: reap_calls.append(1))

    stop_event = threading.Event()

    def _stop_soon() -> None:
        import time

        time.sleep(1.5)
        stop_event.set()

    thread = threading.Thread(target=_stop_soon)
    thread.start()
    server.serve_forever(listener, stop_event)
    thread.join(timeout=5)
    listener.close()

    assert reap_calls  # at least one timeout-triggered reap happened
