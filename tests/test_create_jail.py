"""Tests for jail/create_jail.py's tree copying."""

import importlib.util
import pathlib
import sys
import types
from collections.abc import Callable

import pytest

JAIL_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "jail" / "create_jail.py"


@pytest.fixture(scope="module")
def create_jail() -> types.ModuleType:
    # lddwrap (pylddwrap) is only installed where jails are built; copy_trees doesn't use it
    sys.modules.setdefault("lddwrap", types.ModuleType("lddwrap"))
    spec = importlib.util.spec_from_file_location("create_jail", JAIL_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(root: pathlib.Path, name: str, files: dict[str, str]) -> str:
    for rel, text in files.items():
        (root / name / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / name / rel).write_text(text)
    return str(root / name)


def test_copy_trees_skips_missing_terminfo(
    create_jail: types.ModuleType, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture
) -> None:
    """Ubuntu 26.04: no /lib/terminfo - the others are copied, the missing one reported."""
    host = tmp_path / "host"
    pam = _tree(host, "etc/pam.d", {"login": "auth required pam_unix.so\n"})
    etc_ti = _tree(host, "etc/terminfo", {"README": "local\n"})
    share_ti = _tree(host, "usr/share/terminfo", {"d/dumb": "dumb\n"})
    lib_ti = str(host / "lib/terminfo")  # not there
    jail = tmp_path / "jail"

    create_jail.copy_trees(jail, True, trees=(pam,), terminfo_dirs=(etc_ti, lib_ti, share_ti))

    def in_jail(path: str) -> pathlib.Path:
        return jail.joinpath(path[1:])

    assert (in_jail(pam) / "login").read_text() == "auth required pam_unix.so\n"
    assert (in_jail(share_ti) / "d/dumb").read_text() == "dumb\n"
    assert (in_jail(etc_ti) / "README").exists()
    assert not in_jail(lib_ti).exists()
    assert f"{lib_ti} not on this system - skipping" in capsys.readouterr().out


def test_copy_trees_no_terminfo_at_all(create_jail: types.ModuleType, tmp_path: pathlib.Path) -> None:
    with pytest.raises(FileNotFoundError, match="No terminfo directory found"):
        create_jail.copy_trees(tmp_path / "jail", True, trees=(), terminfo_dirs=(str(tmp_path / "none"),))


def test_copy_trees_dry_run(create_jail: types.ModuleType, tmp_path: pathlib.Path) -> None:
    """Without --create/--update nothing is written."""
    share_ti = _tree(tmp_path / "host", "usr/share/terminfo", {"d/dumb": "dumb\n"})
    create_jail.copy_trees(tmp_path / "jail", False, trees=(), terminfo_dirs=(share_ti,))
    assert not (tmp_path / "jail").exists()


def test_lib_twin(create_jail: types.ModuleType, tmp_path: pathlib.Path) -> None:
    jail = tmp_path / "jail"
    twin = create_jail.lib_twin
    assert twin(jail, pathlib.Path("/usr/lib/aarch64-linux-gnu/libc.so.6")) == jail / "lib/aarch64-linux-gnu/libc.so.6"
    assert twin(jail, pathlib.Path("/lib/ld-linux-aarch64.so.1")) == jail / "usr/lib/ld-linux-aarch64.so.1"
    assert twin(jail, pathlib.Path("/usr/bin/tcsh")) is None
    assert twin(jail, pathlib.Path("/usr/libexec/x")) is None


def _host_lib(tmp_path: pathlib.Path, text: str) -> pathlib.Path:
    """A stand-in for the host's /usr/lib/<arch>/libc.so.6, at that path under tmp_path."""
    src = tmp_path / "host/usr/lib/aarch64-linux-gnu/libc.so.6"
    src.parent.mkdir(parents=True)
    src.write_text(text)
    return src


def test_copy_file_replaces_shadowing_lib(
    create_jail: types.ModuleType, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A jail built before usrmerge: its real /lib/<arch> copy is replaced too, not left to shadow the new one."""
    src = _host_lib(tmp_path, "glibc 2.42")
    jail = tmp_path / "jail"
    # the jail paths are the host path under the jail root; lib_twin works on the host path's parts
    host_path = pathlib.Path("/usr/lib/aarch64-linux-gnu/libc.so.6")
    for d in ("usr/lib/aarch64-linux-gnu", "lib/aarch64-linux-gnu"):
        (jail / d).mkdir(parents=True)
    old = jail / "lib/aarch64-linux-gnu/libc.so.6"
    old.write_text("glibc 2.35")
    old_inode = old.stat().st_ino
    monkeypatch.setattr(create_jail.shutil, "copy2", _copy_from(src, create_jail.shutil.copy2))

    create_jail.copy_file(jail, host_path, True)

    assert (jail / "usr/lib/aarch64-linux-gnu/libc.so.6").read_text() == "glibc 2.42"
    assert old.read_text() == "glibc 2.42"
    assert old.stat().st_ino != old_inode  # replaced by a rename, not rewritten under running processes
    assert not list((jail / "lib/aarch64-linux-gnu").glob(".*"))  # no temporary file left


def test_copy_file_twin_symlink_or_missing_left_alone(
    create_jail: types.ModuleType, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = _host_lib(tmp_path, "glibc 2.42")
    host_path = pathlib.Path("/usr/lib/aarch64-linux-gnu/libc.so.6")
    monkeypatch.setattr(create_jail.shutil, "copy2", _copy_from(src, create_jail.shutil.copy2))

    # the jail's /lib is a link to usr/lib (built after usrmerge): one file, copied once
    merged = tmp_path / "merged"
    (merged / "usr/lib/aarch64-linux-gnu").mkdir(parents=True)
    (merged / "lib").symlink_to("usr/lib")
    create_jail.copy_file(merged, host_path, True)
    assert (merged / "lib/aarch64-linux-gnu/libc.so.6").read_text() == "glibc 2.42"

    # no copy in the other directory: nothing created there
    plain = tmp_path / "plain"
    (plain / "usr/lib/aarch64-linux-gnu").mkdir(parents=True)
    create_jail.copy_file(plain, host_path, True)
    assert not (plain / "lib").exists()


def test_copy_file_dry_run(create_jail: types.ModuleType, tmp_path: pathlib.Path) -> None:
    jail = tmp_path / "jail"
    (jail / "lib/aarch64-linux-gnu").mkdir(parents=True)
    old = jail / "lib/aarch64-linux-gnu/libc.so.6"
    old.write_text("glibc 2.35")
    create_jail.copy_file(jail, pathlib.Path("/usr/lib/aarch64-linux-gnu/libc.so.6"), False)
    assert old.read_text() == "glibc 2.35"


def _copy_from(src: pathlib.Path, real_copy2: Callable[..., object]) -> Callable[[object, object], object]:
    """shutil.copy2 that reads the stand-in host file whatever host path it's given."""

    def copy2(_host: object, dst: object) -> object:
        return real_copy2(src, dst)

    return copy2


def _fake_run(outputs: dict[str, tuple[int, str]], calls: list[list[str]]) -> Callable[..., object]:
    """subprocess.run stand-in: the result for a chroot command is picked by the binary it names (last arg
    for the loader's --list, "tcsh" for the shell)."""

    def run(cmd: list[str], **_kwargs: object) -> types.SimpleNamespace:
        calls.append(cmd)
        key = "tcsh" if cmd[-2:] == ["-c", "echo ok"] else cmd[-1]
        code, out = outputs.get(key, (0, "\tlibc.so.6 => /lib/aarch64-linux-gnu/libc.so.6\n"))
        return types.SimpleNamespace(returncode=code, stdout=out, stderr="")

    return run


def test_check_jail_passes(
    create_jail: types.ModuleType, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(create_jail.subprocess, "run", _fake_run({"tcsh": (0, "ok\n")}, calls))
    failures = create_jail.check_jail(tmp_path, ["/usr/bin/tcsh", "/usr/local/bin/rawrcv2"], "/lib/ld-linux-aarch64.so.1")
    assert failures == []
    assert calls[0] == ["chroot", str(tmp_path), "/lib/ld-linux-aarch64.so.1", "--list", "/usr/bin/tcsh"]
    assert calls[-1] == ["chroot", str(tmp_path), "/usr/bin/tcsh", "-c", "echo ok"]
    assert "Jail check passed" in capsys.readouterr().out


def test_check_jail_old_libc(
    create_jail: types.ModuleType, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The 2026-12-08 iopbase3 failure: tcsh needs a newer glibc than the jail's /lib copy."""
    glibc = "/usr/bin/tcsh: /lib/aarch64-linux-gnu/libc.so.6: version `GLIBC_2.42' not found (required by /usr/bin/tcsh)"
    outputs = {"/usr/bin/tcsh": (127, glibc), "tcsh": (1, glibc)}
    monkeypatch.setattr(create_jail.subprocess, "run", _fake_run(outputs, []))
    failures = create_jail.check_jail(tmp_path, ["/usr/bin/tcsh", "/usr/bin/cat"], "/lib/ld-linux-aarch64.so.1")
    assert len(failures) == 2
    assert failures[0].startswith("/usr/bin/tcsh: libraries don't resolve in the jail (exit 127)")
    assert failures[1].startswith("/usr/bin/tcsh doesn't run in the jail (exit 1)")
    assert "JAIL CHECK FAILED" in capsys.readouterr().out


def test_check_jail_missing_library_exit_zero(
    create_jail: types.ModuleType, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loader's --list can exit 0 while naming a library it can't find."""
    outputs = {"/usr/local/bin/lsx": (0, "\tlibfoo.so.1 => not found\n"), "tcsh": (0, "ok\n")}
    monkeypatch.setattr(create_jail.subprocess, "run", _fake_run(outputs, []))
    (failure,) = create_jail.check_jail(tmp_path, ["/usr/local/bin/lsx"], "/lib/ld-linux-aarch64.so.1")
    assert "libfoo.so.1 => not found" in failure


def test_run_check_no_loader(create_jail: types.ModuleType, tmp_path: pathlib.Path) -> None:
    assert create_jail.run_check(tmp_path, ["/usr/bin/tcsh"], None) == 1
