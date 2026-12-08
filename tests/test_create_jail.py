"""Tests for jail/create_jail.py's tree copying."""

import importlib.util
import pathlib
import sys
import types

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
