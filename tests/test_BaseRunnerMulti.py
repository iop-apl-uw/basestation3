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

import os
import pathlib
import signal
import socket
import sys
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterator

import orjson
import pytest

import BaseRunnerMulti
import SiteConfig
import Utils


@pytest.fixture
def short_socket_path() -> Iterator[pathlib.Path]:
    """A short-enough AF_UNIX socket path (see test_BaseRunnerPrivExec.py)."""
    path = pathlib.Path(tempfile.gettempdir()) / f"brm-{uuid.uuid4().hex[:8]}.sock"
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def _site(
    watch_dir: pathlib.Path,
    *,
    name: str = "seaglider",
    jail_root: pathlib.Path | None = None,
    jailed: bool | None = None,
    archive: bool = False,
    ignore_lock: bool = True,
) -> SiteConfig.SiteConfig:
    watch_dir.mkdir(parents=True, exist_ok=True)
    if jailed is None:
        jailed = jail_root is not None
    return SiteConfig.SiteConfig(
        name=name,
        watch_dir=watch_dir,
        jail_root=jail_root,
        jailed=jailed,
        runner_user="ioprunner",
        runner_uid=1,
        runner_gid=1,
        archive=archive,
        ignore_lock=ignore_lock,
    )


def _write_run_file(
    watch_dir: pathlib.Path,
    filename: str,
    seaglider_home_dir: pathlib.Path | str,
    seaglider_mission_dir: pathlib.Path | str,
    log_file: pathlib.Path | str,
    cmd_line: str,
) -> pathlib.Path:
    run_file = watch_dir / filename
    run_file.write_text(f"{seaglider_home_dir} {seaglider_mission_dir} {log_file} {cmd_line}\n")
    return run_file


class FakePrivExecClient:
    """In-memory PrivExecClient used to exercise Dispatcher without a real socket."""

    def __init__(self) -> None:
        self.dispatched: list[tuple[str, list[str], pathlib.Path, str]] = []
        self._next_pid = 1000
        self._statuses: dict[int, tuple[bool, int | None]] = {}
        self.raise_on_dispatch: Exception | None = None
        self.raise_on_status: Exception | None = None
        # Optional hooks so individual tests can override behavior without
        # reassigning (and thereby shadowing) the dispatch/status methods.
        self.dispatch_override: Callable[[str, list[str], pathlib.Path, str], int] | None = None
        self.status_override: Callable[[int], tuple[bool, int | None]] | None = None

    def dispatch(self, site: str, argv: list[str], log_file: pathlib.Path, job_id: str) -> int:
        if self.dispatch_override:
            return self.dispatch_override(site, argv, log_file, job_id)
        if self.raise_on_dispatch:
            raise self.raise_on_dispatch
        pid = self._next_pid
        self._next_pid += 1
        self.dispatched.append((site, argv, log_file, job_id))
        self._statuses[pid] = (False, None)
        return pid

    def status(self, pid: int) -> tuple[bool, int | None]:
        if self.status_override:
            return self.status_override(pid)
        if self.raise_on_status:
            raise self.raise_on_status
        return self._statuses[pid]

    def set_status(self, pid: int, done: bool, returncode: int | None) -> None:
        self._statuses[pid] = (done, returncode)


class _FakeInotify:
    """Stand-in for inotify_simple.INotify - real INotify() doesn't work off-Linux."""

    def __init__(self) -> None:
        self._next_wd = 1
        self.watches: dict[int, str] = {}
        self.fail_paths: set[str] = set()

    def add_watch(self, path: pathlib.Path | str, mask: int) -> int:
        if str(path) in self.fail_paths:
            raise OSError(f"simulated add_watch failure for {path}")
        wd = self._next_wd
        self._next_wd += 1
        self.watches[wd] = str(path)
        return wd


# --- quit_func ---


def test_quit_func_sets_exit_event() -> None:
    BaseRunnerMulti.exit_event.clear()
    try:
        BaseRunnerMulti.quit_func(signal.SIGTERM, None)
        assert BaseRunnerMulti.exit_event.is_set()
    finally:
        BaseRunnerMulti.exit_event.clear()


# --- _try_activate_site ---


def test_try_activate_site_missing_watch_dir(tmp_path: pathlib.Path) -> None:
    site = SiteConfig.SiteConfig(
        name="seaglider",
        watch_dir=tmp_path / "does-not-exist",
        jail_root=None,
        runner_user="ioprunner",
        runner_uid=1,
        runner_gid=1,
    )
    assert BaseRunnerMulti._try_activate_site(site) is False


def test_try_activate_site_with_ignore_lock(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider", ignore_lock=True)
    assert BaseRunnerMulti._try_activate_site(site) is True
    assert (site.watch_dir / BaseRunnerMulti.base_runner_lockfile_name).exists()


def test_try_activate_site_stays_pending_when_lock_held_by_live_pid(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider", ignore_lock=False)
    lock_file = site.watch_dir / BaseRunnerMulti.base_runner_lockfile_name
    lock_file.write_text(str(os.getpid()))  # a real, live pid (ourselves)

    assert BaseRunnerMulti._try_activate_site(site) is False
    assert any(r.levelname == "ERROR" for r in caplog.records)
    # The stale lock is left untouched - the operator, not this process,
    # is responsible for stopping whatever still holds it.
    assert lock_file.read_text() == str(os.getpid())


# --- SiteRegistry ---


def test_site_registry_activates_available_sites(tmp_path: pathlib.Path) -> None:
    ready = _site(tmp_path / "seaglider")
    missing = SiteConfig.SiteConfig(
        name="caricoos",
        watch_dir=tmp_path / "caricoos-missing",
        jail_root=None,
        runner_user="runner-caricoos",
        runner_uid=1,
        runner_gid=1,
        ignore_lock=True,
    )
    inotify = _FakeInotify()
    registry = BaseRunnerMulti.SiteRegistry({"seaglider": ready, "caricoos": missing}, inotify)

    active_names = {s.name for s in registry.active_sites}
    assert active_names == {"seaglider"}
    assert len(inotify.watches) == 1


def test_site_registry_retries_pending_sites(tmp_path: pathlib.Path) -> None:
    site = SiteConfig.SiteConfig(
        name="caricoos",
        watch_dir=tmp_path / "caricoos",
        jail_root=None,
        runner_user="runner-caricoos",
        runner_uid=1,
        runner_gid=1,
        ignore_lock=True,
    )
    inotify = _FakeInotify()
    registry = BaseRunnerMulti.SiteRegistry({"caricoos": site}, inotify)
    assert registry.active_sites == []

    site.watch_dir.mkdir()
    registry.activate_pending()
    assert {s.name for s in registry.active_sites} == {"caricoos"}


def test_site_registry_add_watch_failure_stays_pending(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    inotify = _FakeInotify()
    inotify.fail_paths.add(str(site.watch_dir))
    registry = BaseRunnerMulti.SiteRegistry({"seaglider": site}, inotify)
    assert registry.active_sites == []


def test_site_registry_site_for_wd(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    inotify = _FakeInotify()
    registry = BaseRunnerMulti.SiteRegistry({"seaglider": site}, inotify)
    wd = next(iter(inotify.watches))
    assert registry.site_for_wd(wd) is site
    assert registry.site_for_wd(9999) is None


# --- _update_queue_length ---


def test_update_queue_length_replaces_placeholder() -> None:
    argv = ["Base.py", "--queue_length", "0", "--job_id", "x"]
    assert BaseRunnerMulti._update_queue_length(argv, 3) == [
        "Base.py",
        "--queue_length",
        "3",
        "--job_id",
        "x",
    ]


def test_update_queue_length_noop_when_absent() -> None:
    argv = ["Base.py", "--job_id", "x"]
    assert BaseRunnerMulti._update_queue_length(argv, 3) == argv


# --- Dispatcher.handle_run_file_event ---


def test_handle_run_file_event_ignores_missing_file(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    dispatcher.handle_run_file_event(site, site.watch_dir / "does-not-exist.run")
    assert not dispatcher.job_queues


def test_handle_run_file_event_ignores_non_run_suffix(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    stray = site.watch_dir / "not-a-run-file.txt"
    stray.write_text("irrelevant")
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    dispatcher.handle_run_file_event(site, stray)
    assert not dispatcher.job_queues
    assert stray.exists()  # untouched - never recognized as a .run file


def test_handle_run_file_event_enqueues_known_script(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir,
        "sg272.run",
        "/home/sg272",
        "/home/sg272/current",
        "/home/sg272/current/baselog.log",
        "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    assert not run_file.exists()  # cleaned up (unlinked, archive=False)
    que = ("seaglider", "/home/sg272/current", "Base.py", 272)
    assert que in dispatcher.job_queues
    assert len(dispatcher.job_queues[que]) == 1
    job = dispatcher.job_queues[que][0]
    assert job.argv[0] == site.python_version
    assert job.argv[1].endswith("Base.py")
    assert "--job_id" in job.argv
    assert "--queue_length" in job.argv
    assert job.argv[job.argv.index("--queue_length") + 1] == "0"
    assert str(job.log_file) == "/home/sg272/current/baselog.log"


def test_handle_run_file_event_archives_when_configured(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider", archive=True)
    run_file = _write_run_file(
        site.watch_dir,
        "sg272.run",
        "/home/sg272",
        "/home/sg272/current",
        "/home/sg272/current/baselog.log",
        "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    assert not run_file.exists()
    assert (site.watch_dir / "archive" / "sg272.run").exists()


def test_handle_run_file_event_unknown_script(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir,
        "sg272.run",
        "/home/sg272",
        "/home/sg272/current",
        "/home/sg272/current/baselog.log",
        "NotAScript.py --foo",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    assert not run_file.exists()
    assert not dispatcher.job_queues
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_handle_run_file_event_malformed_content_still_cleans_up(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = site.watch_dir / "sg272.run"
    run_file.write_text("not enough fields\n")
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    assert not run_file.exists()
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_handle_run_file_event_bad_glider_id_defaults_to_zero(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir,
        "weird.run",
        "/home/not-a-glider-dir",
        "/home/sg272/current",
        "/home/sg272/current/baselog.log",
        "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    que = ("seaglider", "/home/sg272/current", "Base.py", 0)
    assert que in dispatcher.job_queues


def test_handle_run_file_event_jail_root_rewrites_paths(tmp_path: pathlib.Path) -> None:
    jail_root = tmp_path / "jail"
    site = _site(tmp_path / "seaglider", jail_root=jail_root)
    run_file = _write_run_file(
        site.watch_dir,
        "sg272.run",
        "/home/sg272",
        "/home/sg272/current",
        "/home/sg272/current/baselog.log",
        "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    expected_mission_dir = str(jail_root / "home/sg272/current")
    que = ("seaglider", expected_mission_dir, "Base.py", 272)
    assert que in dispatcher.job_queues
    job = dispatcher.job_queues[que][0]
    assert expected_mission_dir in job.argv
    assert str(job.log_file) == str(jail_root / "home/sg272/current/baselog.log")


def test_handle_run_file_event_unjailed_site_does_not_rewrite_paths(tmp_path: pathlib.Path) -> None:
    """jail_root widens the containment tree without a real jail when jailed=False.

    Paths in the .run file are already real, absolute host paths for an
    unjailed site - rewriting them against jail_root (as if they were
    written from inside a jail's own view) would double-prefix them.
    """
    site_root = tmp_path / "home"
    site = _site(site_root / "rundir", jail_root=site_root, jailed=False)
    run_file = _write_run_file(
        site.watch_dir,
        "sg090.run",
        "/home/sg090",
        "/home/sg090/current",
        "/home/sg090/current/baselog.log",
        "Base.py --mission_dir /home/sg090/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    que = ("seaglider", "/home/sg090/current", "Base.py", 90)
    assert que in dispatcher.job_queues
    job = dispatcher.job_queues[que][0]
    assert "/home/sg090/current" in job.argv
    assert str(job.log_file) == "/home/sg090/current/baselog.log"


def test_cleanup_run_file_refuses_path_outside_site_tree(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    outside_dir = tmp_path / "elsewhere"
    outside_dir.mkdir()
    outside_file = outside_dir / "sneaky.run"
    outside_file.write_text("x")
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher._cleanup_run_file(site, outside_file)

    assert outside_file.exists()  # left untouched
    assert any(r.levelname == "CRITICAL" for r in caplog.records)


# --- Dispatcher dispatch/poll roundtrip ---


def test_dispatch_queued_and_poll_completion_roundtrip(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir,
        "sg272.run",
        "/home/sg272",
        "/home/sg272/current",
        "/home/sg272/current/baselog.log",
        "Base.py --mission_dir /home/sg272/current",
    )
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    dispatcher.handle_run_file_event(site, run_file)

    que = ("seaglider", "/home/sg272/current", "Base.py", 272)
    dispatcher.dispatch_queued()

    assert len(client.dispatched) == 1
    assert que in dispatcher.running_jobs
    pid = dispatcher.running_jobs[que].pid

    # Still running - poll is a no-op.
    dispatcher.poll_completions()
    assert que in dispatcher.running_jobs

    client.set_status(pid, True, 0)
    dispatcher.poll_completions()
    assert que not in dispatcher.running_jobs


def test_dispatch_queued_updates_queue_length_for_second_job(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)

    run_file_1 = _write_run_file(
        site.watch_dir, "a.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher.handle_run_file_event(site, run_file_1)
    run_file_2 = _write_run_file(
        site.watch_dir, "b.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher.handle_run_file_event(site, run_file_2)

    que = ("seaglider", "/home/sg272/current", "Base.py", 272)
    assert len(dispatcher.job_queues[que]) == 2

    dispatcher.dispatch_queued()  # dispatches the first-queued job

    # --queue_length reports how many more jobs are still waiting behind
    # this one, i.e. the queue's length *after* popping this job - one
    # job remains behind the one just dispatched.
    argv = client.dispatched[0][1]
    assert argv[argv.index("--queue_length") + 1] == "1"


def test_poll_completions_writes_timing_line_for_timing_scripts(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    mission_dir = tmp_path / "sg272" / "current"
    mission_dir.mkdir(parents=True)
    log_file_path = mission_dir / "baselog.log"
    log_file_path.write_text("")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", str(tmp_path / "sg272"), str(mission_dir),
        str(log_file_path), f"BaseLogin.py --mission_dir {mission_dir}",
    )
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    pid = dispatcher.running_jobs[que].pid
    log_file = dispatcher.running_jobs[que].log_file

    client.set_status(pid, True, 0)
    dispatcher.poll_completions()

    contents = log_file.read_text()
    assert "BaseLogin.py" in contents
    assert "returncode=0" in contents


def test_poll_completions_appends_job_completion_log(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    mission_dir = tmp_path / "sg272" / "current"
    mission_dir.mkdir(parents=True)
    log_file_path = mission_dir / "baselog.log"
    log_file_path.write_text("")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", str(tmp_path / "sg272"), str(mission_dir),
        str(log_file_path), f"Base.py --mission_dir {mission_dir}",
    )
    completions_log = tmp_path / "job_completions.jsonl"
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client, job_completions_log=completions_log)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    pid = dispatcher.running_jobs[que].pid
    job_id = dispatcher.running_jobs[que].job_id

    client.set_status(pid, True, 0)
    dispatcher.poll_completions()

    lines = completions_log.read_text().splitlines()
    assert len(lines) == 1
    record = orjson.loads(lines[0])
    assert record["site_name"] == site.name
    assert record["job_id"] == job_id
    assert record["script_name"] == "Base.py"
    assert record["returncode"] == 0
    assert record["peak_memory_bytes"] is None  # no --cgroup_root configured
    assert record["duration_seconds"] >= 0


def test_poll_completions_no_job_completion_log_by_default(tmp_path: pathlib.Path) -> None:
    """job_completions_log is opt-in - unset (the default) writes nothing."""
    site = _site(tmp_path / "seaglider")
    mission_dir = tmp_path / "sg272" / "current"
    mission_dir.mkdir(parents=True)
    log_file_path = mission_dir / "baselog.log"
    log_file_path.write_text("")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", str(tmp_path / "sg272"), str(mission_dir),
        str(log_file_path), f"Base.py --mission_dir {mission_dir}",
    )
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    pid = dispatcher.running_jobs[que].pid
    client.set_status(pid, True, 0)
    dispatcher.poll_completions()  # must not raise with job_completions_log unset

    assert not (tmp_path / "job_completions.jsonl").exists()


def test_poll_completions_job_completion_log_write_failure_is_caught_and_logged(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    mission_dir = tmp_path / "sg272" / "current"
    mission_dir.mkdir(parents=True)
    log_file_path = mission_dir / "baselog.log"
    log_file_path.write_text("")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", str(tmp_path / "sg272"), str(mission_dir),
        str(log_file_path), f"Base.py --mission_dir {mission_dir}",
    )
    # A path whose parent doesn't exist - the open("a") inside
    # _log_job_completion will raise, and must be caught, not propagate.
    bad_completions_log = tmp_path / "no-such-dir" / "job_completions.jsonl"
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client, job_completions_log=bad_completions_log)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    pid = dispatcher.running_jobs[que].pid
    client.set_status(pid, True, 0)
    dispatcher.poll_completions()  # must not raise

    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_poll_completions_handles_status_rpc_failure(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    client.raise_on_status = BaseRunnerMulti.PrivExecError("transient failure")
    dispatcher.poll_completions()  # must not raise; job stays running for retry

    que = next(iter(dispatcher.running_jobs))
    assert que in dispatcher.running_jobs
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_poll_completions_drops_job_on_unknown_pid_rejection(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """A privexec restart mid-job: ChildTable is in-memory and per-process,
    so the new helper authoritatively rejects status() for the survivor's
    pid. That must drop the queue entry, not leave it stuck forever.
    """
    site = _site(tmp_path / "seaglider")
    mission_dir = tmp_path / "sg272" / "current"
    mission_dir.mkdir(parents=True)
    log_file_path = mission_dir / "baselog.log"
    log_file_path.write_text("")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", str(tmp_path / "sg272"), str(mission_dir),
        str(log_file_path), f"Base.py --mission_dir {mission_dir}",
    )
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    pid = dispatcher.running_jobs[que].pid
    client.raise_on_status = BaseRunnerMulti.PrivExecRejected(f"unknown pid {pid}")
    dispatcher.poll_completions()  # must not raise, and must not leave que stuck

    assert que not in dispatcher.running_jobs
    assert any(r.levelname == "WARNING" for r in caplog.records)
    assert "can no longer be tracked" in log_file_path.read_text()


def test_dispatch_queued_recovers_after_poll_drops_rejected_job(tmp_path: pathlib.Path) -> None:
    """Once the stuck job is dropped, its queue must accept new jobs again."""
    site = _site(tmp_path / "seaglider")
    mission_dir = tmp_path / "sg272" / "current"
    mission_dir.mkdir(parents=True)
    log_file_path = mission_dir / "baselog.log"
    log_file_path.write_text("")
    seaglider_home = str(tmp_path / "sg272")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", seaglider_home, str(mission_dir),
        str(log_file_path), f"Base.py --mission_dir {mission_dir}",
    )
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    pid = dispatcher.running_jobs[que].pid
    client.raise_on_status = BaseRunnerMulti.PrivExecRejected(f"unknown pid {pid}")
    dispatcher.poll_completions()
    assert que not in dispatcher.running_jobs

    client.raise_on_status = None
    run_file_2 = _write_run_file(
        site.watch_dir, "sg272b.run", seaglider_home, str(mission_dir),
        str(log_file_path), f"Base.py --mission_dir {mission_dir}",
    )
    dispatcher.handle_run_file_event(site, run_file_2)
    dispatcher.dispatch_queued()

    assert que in dispatcher.running_jobs
    assert len(client.dispatched) == 2


def test_dispatch_queued_skips_que_already_running(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    run_file_1 = _write_run_file(
        site.watch_dir, "a.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher.handle_run_file_event(site, run_file_1)
    dispatcher.dispatch_queued()
    assert len(client.dispatched) == 1

    run_file_2 = _write_run_file(
        site.watch_dir, "b.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher.handle_run_file_event(site, run_file_2)
    dispatcher.dispatch_queued()  # que already running - must not dispatch a second job

    assert len(client.dispatched) == 1


def test_dispatch_queued_requeues_job_on_dispatch_failure(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher.handle_run_file_event(site, run_file)

    que = ("seaglider", "/home/sg272/current", "Base.py", 272)
    client.raise_on_dispatch = BaseRunnerMulti.PrivExecError("helper unreachable")
    dispatcher.dispatch_queued()  # must not raise; the job goes back into the queue

    assert len(client.dispatched) == 0
    assert que not in dispatcher.running_jobs
    assert len(dispatcher.job_queues[que]) == 1
    assert any(r.levelname == "ERROR" for r in caplog.records)

    client.raise_on_dispatch = None
    dispatcher.dispatch_queued()  # helper recovers - the requeued job dispatches

    assert len(client.dispatched) == 1
    assert que in dispatcher.running_jobs


def test_dispatch_queued_drops_job_on_rejection(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    log_file = tmp_path / "baselog.log"
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        str(log_file), "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher.handle_run_file_event(site, run_file)

    que = ("seaglider", "/home/sg272/current", "Base.py", 272)
    client.raise_on_dispatch = BaseRunnerMulti.PrivExecRejected(
        f"log_file {log_file} is not contained within site 'seaglider''s tree"
    )
    dispatcher.dispatch_queued()  # must not raise, and must not requeue

    assert len(client.dispatched) == 0
    assert que not in dispatcher.running_jobs
    assert que not in dispatcher.job_queues or len(dispatcher.job_queues[que]) == 0
    assert any(r.levelname == "ERROR" for r in caplog.records)
    assert "not contained within site" in log_file.read_text()

    # A later tick must not re-raise the same rejection - the job is gone.
    caplog.clear()
    dispatcher.dispatch_queued()
    assert len(caplog.records) == 0


# --- Dispatcher: queue_scripts=False is refused, not run blocking ---


def test_process_run_file_refuses_when_queue_scripts_false(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    """queue_scripts=False is refused loudly - nothing queued or dispatched inline."""
    site = _site(tmp_path / "seaglider")
    object.__setattr__(site, "queue_scripts", False)
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )

    dispatcher.handle_run_file_event(site, run_file)

    assert not dispatcher.job_queues  # never queued
    assert not client.dispatched  # never dispatched inline either
    assert any(r.levelname == "CRITICAL" for r in caplog.records)


# --- UnixSocketPrivExecClient ---


def test_unix_socket_priv_exec_client_dispatch_success(short_socket_path: pathlib.Path) -> None:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(short_socket_path))
    listener.listen(1)

    def _server() -> None:
        conn, _ = listener.accept()
        with conn:
            data = BaseRunnerMulti._recv_frame(conn)
            assert data is not None
            request = orjson.loads(data)
            assert request["site"] == "seaglider"
            assert request["job_id"] == "job1"
            BaseRunnerMulti._send_frame(conn, orjson.dumps({"ok": True, "pid": 4242}))

    thread = threading.Thread(target=_server)
    thread.start()
    client = BaseRunnerMulti.UnixSocketPrivExecClient(str(short_socket_path))
    pid = client.dispatch("seaglider", ["/bin/true"], pathlib.Path("/tmp/x.log"), "job1")
    thread.join(timeout=5)
    listener.close()

    assert pid == 4242


def test_unix_socket_priv_exec_client_status(short_socket_path: pathlib.Path) -> None:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(short_socket_path))
    listener.listen(1)

    def _server() -> None:
        conn, _ = listener.accept()
        with conn:
            BaseRunnerMulti._recv_frame(conn)
            BaseRunnerMulti._send_frame(
                conn, orjson.dumps({"ok": True, "done": True, "returncode": 1})
            )

    thread = threading.Thread(target=_server)
    thread.start()
    client = BaseRunnerMulti.UnixSocketPrivExecClient(str(short_socket_path))
    done, returncode = client.status(4242)
    thread.join(timeout=5)
    listener.close()

    assert (done, returncode) == (True, 1)


def test_unix_socket_priv_exec_client_raises_on_error_response(short_socket_path: pathlib.Path) -> None:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(short_socket_path))
    listener.listen(1)

    def _server() -> None:
        conn, _ = listener.accept()
        with conn:
            BaseRunnerMulti._recv_frame(conn)
            BaseRunnerMulti._send_frame(
                conn, orjson.dumps({"ok": False, "error": "nope"})
            )

    thread = threading.Thread(target=_server)
    thread.start()
    client = BaseRunnerMulti.UnixSocketPrivExecClient(str(short_socket_path))
    with pytest.raises(BaseRunnerMulti.PrivExecError, match="nope"):
        client.status(1)
    thread.join(timeout=5)
    listener.close()


def test_unix_socket_priv_exec_client_raises_when_unreachable(tmp_path: pathlib.Path) -> None:
    client = BaseRunnerMulti.UnixSocketPrivExecClient(str(tmp_path / "no-such.sock"))
    with pytest.raises(BaseRunnerMulti.PrivExecError):
        client.status(1)


def test_unix_socket_priv_exec_client_raises_on_no_response(short_socket_path: pathlib.Path) -> None:
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(short_socket_path))
    listener.listen(1)

    def _server() -> None:
        conn, _ = listener.accept()
        conn.close()  # close without responding

    thread = threading.Thread(target=_server)
    thread.start()
    client = BaseRunnerMulti.UnixSocketPrivExecClient(str(short_socket_path))
    with pytest.raises(BaseRunnerMulti.PrivExecError, match="no response"):
        client.status(1)
    thread.join(timeout=5)
    listener.close()


# --- main() ---


# --- Additional error-branch coverage ---


def test_check_lock_file_access_error_is_non_fatal(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = _site(tmp_path / "seaglider", ignore_lock=False)
    monkeypatch.setattr(Utils, "check_lock_file", lambda *_a, **_k: -1)
    assert BaseRunnerMulti._try_activate_site(site) is True


def test_handle_run_file_event_keyboard_interrupt_sets_exit_event(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    def _raise(*_a: object, **_k: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(dispatcher, "_process_run_file", _raise)
    BaseRunnerMulti.exit_event.clear()
    try:
        dispatcher.handle_run_file_event(site, run_file)
        assert BaseRunnerMulti.exit_event.is_set()
    finally:
        BaseRunnerMulti.exit_event.clear()


def test_handle_run_file_event_docker_branch(tmp_path: pathlib.Path) -> None:
    site = SiteConfig.SiteConfig(
        name="seaglider",
        watch_dir=tmp_path / "seaglider",
        jail_root=None,
        runner_user="ioprunner",
        runner_uid=1,
        runner_gid=1,
        ignore_lock=True,
        docker_image="basestation:latest",
        use_docker_basestation=True,
    )
    site.watch_dir.mkdir()
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    que = ("seaglider", "/home/sg272/current", "Base.py", 272)
    job = dispatcher.job_queues[que][0]
    assert job.argv[1] == "/usr/local/basestation3/Base.py"


def test_enqueue_strips_daemon_flag(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/gps.log",
        "GliderEarlyGPS.py --daemon --mission_dir /home/sg272/current",
    )
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher.handle_run_file_event(site, run_file)

    que = ("seaglider", "/home/sg272/current", "GliderEarlyGPS.py", 272)
    job = dispatcher.job_queues[que][0]
    assert "--daemon" not in job.argv


def test_cleanup_run_file_missing_file_is_noop(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    dispatcher._cleanup_run_file(site, site.watch_dir / "does-not-exist.run")  # no raise


def test_cleanup_run_file_archive_mkdir_failure_falls_back_to_unlink(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider", archive=True)
    run_file = site.watch_dir / "sg272.run"
    run_file.write_text("x")

    def fake_mkdir(self: pathlib.Path, *a: object, **k: object) -> None:
        raise OSError("simulated mkdir failure")

    monkeypatch.setattr(pathlib.Path, "mkdir", fake_mkdir)
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher._cleanup_run_file(site, run_file)

    assert not run_file.exists()  # fell back to plain unlink
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_cleanup_run_file_archive_move_failure_falls_back_to_unlink(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider", archive=True)
    (site.watch_dir / "archive").mkdir()
    run_file = site.watch_dir / "sg272.run"
    run_file.write_text("x")

    def fake_move(*a: object, **k: object) -> None:
        raise OSError("simulated move failure")

    monkeypatch.setattr("shutil.move", fake_move)
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher._cleanup_run_file(site, run_file)

    assert not run_file.exists()
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_cleanup_run_file_unlink_failure_logs_critical(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = site.watch_dir / "sg272.run"
    run_file.write_text("x")

    def fake_unlink(self: pathlib.Path, *a: object, **k: object) -> None:
        raise OSError("simulated unlink failure")

    monkeypatch.setattr(pathlib.Path, "unlink", fake_unlink)
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())

    dispatcher._cleanup_run_file(site, run_file)

    assert any(r.levelname == "CRITICAL" for r in caplog.records)


def test_poll_completions_outer_exception_is_caught(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    dispatcher.running_jobs[("seaglider", "x", "Base.py", 1)] = BaseRunnerMulti.RunningJob(
        "job1", 1, ["argv"], tmp_path / "log", 0.0
    )

    def _raise(que: tuple) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(dispatcher, "_poll_one_completion", _raise)
    dispatcher.poll_completions()  # must not raise
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_poll_one_completion_logs_warning_on_nonzero_returncode(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    client = FakePrivExecClient()
    dispatcher = BaseRunnerMulti.Dispatcher(client)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    pid = dispatcher.running_jobs[que].pid
    client.set_status(pid, True, 1)
    dispatcher.poll_completions()

    assert que not in dispatcher.running_jobs


def test_write_timing_line_failure_is_logged(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    # A directory, not a file - open("a") on it raises.
    bad_log_file = tmp_path / "a-directory"
    bad_log_file.mkdir()
    running = BaseRunnerMulti.RunningJob("job1", 1, ["argv"], bad_log_file, 0.0)

    dispatcher._write_timing_line("seaglider", "BaseLogin.py", running, 0)

    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_write_timing_line_includes_peak_memory(tmp_path: pathlib.Path) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    log_file = tmp_path / "baselog.log"
    log_file.write_text("")
    running = BaseRunnerMulti.RunningJob("job1", 1, ["argv"], log_file, 0.0)

    dispatcher._write_timing_line("seaglider", "BaseLogin.py", running, 0, 512 * 1024 * 1024)

    assert "peak_memory_mb=512.0" in log_file.read_text()


def test_write_timing_line_omits_peak_memory_when_none(tmp_path: pathlib.Path) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    log_file = tmp_path / "baselog.log"
    log_file.write_text("")
    running = BaseRunnerMulti.RunningJob("job1", 1, ["argv"], log_file, 0.0)

    dispatcher._write_timing_line("seaglider", "BaseLogin.py", running, 0, None)

    assert "peak_memory_mb" not in log_file.read_text()


def test_notify_vis_complete_includes_peak_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient(), notify_vis=True)
    payloads = []
    monkeypatch.setattr(
        Utils, "notifyVis", lambda glider_id, kind, payload: payloads.append(payload)
    )

    dispatcher._notify_vis(
        ("seaglider", "sg272", "Base.py", 272), 272, ["job1"], "complete", "job1", 0,
        512 * 1024 * 1024,
    )

    assert len(payloads) == 1
    msg = orjson.loads(payloads[0])
    assert msg["peak_memory_bytes"] == 512 * 1024 * 1024


def test_notify_vis_complete_peak_memory_none_when_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient(), notify_vis=True)
    payloads = []
    monkeypatch.setattr(
        Utils, "notifyVis", lambda glider_id, kind, payload: payloads.append(payload)
    )

    dispatcher._notify_vis(
        ("seaglider", "sg272", "Base.py", 272), 272, ["job1"], "complete", "job1", 0
    )

    msg = orjson.loads(payloads[0])
    assert msg["peak_memory_bytes"] is None


def test_sample_job_memory_reads_memory_current(tmp_path: pathlib.Path) -> None:
    cgroup_root = tmp_path / "cgroup"
    job_cgroup = cgroup_root / "site-seaglider" / "job-abc123"
    job_cgroup.mkdir(parents=True)
    (job_cgroup / "memory.current").write_text("12345\n")

    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient(), cgroup_root=cgroup_root)

    assert dispatcher._sample_job_memory("seaglider", "abc123") == 12345


def test_sample_job_memory_missing_file_returns_none(tmp_path: pathlib.Path) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(
        FakePrivExecClient(), cgroup_root=tmp_path / "cgroup"
    )

    assert dispatcher._sample_job_memory("seaglider", "abc123") is None


def test_sample_job_memory_no_cgroup_root_returns_none() -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())  # cgroup_root=None

    assert dispatcher._sample_job_memory("seaglider", "abc123") is None


def test_final_job_memory_bytes_prefers_memory_peak(tmp_path: pathlib.Path) -> None:
    cgroup_root = tmp_path / "cgroup"
    job_cgroup = cgroup_root / "site-seaglider" / "job-abc123"
    job_cgroup.mkdir(parents=True)
    (job_cgroup / "memory.peak").write_text("99999\n")

    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient(), cgroup_root=cgroup_root)

    assert dispatcher._final_job_memory_bytes("seaglider", "abc123", 111) == 99999


def test_final_job_memory_bytes_falls_back_to_running_max(tmp_path: pathlib.Path) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(
        FakePrivExecClient(), cgroup_root=tmp_path / "cgroup"
    )  # no memory.peak file created

    assert dispatcher._final_job_memory_bytes("seaglider", "abc123", 111) == 111


def test_final_job_memory_bytes_none_when_nothing_available(tmp_path: pathlib.Path) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(
        FakePrivExecClient(), cgroup_root=tmp_path / "cgroup"
    )

    assert dispatcher._final_job_memory_bytes("seaglider", "abc123", 0) is None


def test_poll_completion_updates_peak_memory_across_ticks(tmp_path: pathlib.Path) -> None:
    site = _site(tmp_path / "seaglider")
    run_file = _write_run_file(
        site.watch_dir, "sg272.run", "/home/sg272", "/home/sg272/current",
        "/home/sg272/current/baselog.log", "Base.py --mission_dir /home/sg272/current",
    )
    client = FakePrivExecClient()
    cgroup_root = tmp_path / "cgroup"
    dispatcher = BaseRunnerMulti.Dispatcher(client, cgroup_root=cgroup_root)
    dispatcher.handle_run_file_event(site, run_file)
    dispatcher.dispatch_queued()

    que = next(iter(dispatcher.running_jobs))
    job_id = dispatcher.running_jobs[que].job_id
    job_cgroup = cgroup_root / "site-seaglider" / f"job-{job_id}"
    job_cgroup.mkdir(parents=True)

    (job_cgroup / "memory.current").write_text("1000\n")
    dispatcher.poll_completions()
    assert dispatcher.running_jobs[que].peak_memory_bytes == 1000

    (job_cgroup / "memory.current").write_text("500\n")  # drops - peak must not decrease
    dispatcher.poll_completions()
    assert dispatcher.running_jobs[que].peak_memory_bytes == 1000

    (job_cgroup / "memory.current").write_text("2000\n")
    dispatcher.poll_completions()
    assert dispatcher.running_jobs[que].peak_memory_bytes == 2000


def test_dispatch_queued_outer_exception_is_caught(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    dispatcher.job_queues[("seaglider", "x", "Base.py", 1)].append(
        BaseRunnerMulti.QueuedJob("job1", ["argv"], tmp_path / "log")
    )

    def _raise(que: tuple) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(dispatcher, "_dispatch_one_queued", _raise)
    dispatcher.dispatch_queued()  # must not raise
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_dispatch_one_queued_empty_queue_is_noop(tmp_path: pathlib.Path) -> None:
    dispatcher = BaseRunnerMulti.Dispatcher(FakePrivExecClient())
    dispatcher._dispatch_one_queued(("seaglider", "x", "Base.py", 1))  # nothing queued - no raise
    assert not dispatcher.running_jobs


def test_main_returns_1_on_bad_sites_config(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    bad_config = tmp_path / "sites.yaml"
    bad_config.write_text("[\n")  # syntactically invalid YAML
    monkeypatch.setattr(
        sys, "argv", ["BaseRunnerMulti.py", "--sites_config", str(bad_config)]
    )
    assert BaseRunnerMulti.main() == 1
