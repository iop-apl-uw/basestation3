"""Tests for jail/update_jails.py."""

import importlib.util
import pathlib
import types

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "jail" / "update_jails.py"


@pytest.fixture(scope="module")
def update_jails() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("update_jails", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_jail(check_status: int | None, calls: list[str]) -> types.ModuleType:
    """A stand-in create_jail: check_status None is one from before the jail check (ed562e9)."""
    module = types.ModuleType("create_jail")

    def mk_jail(*args: object) -> tuple[list[str], str] | None:
        calls.append(f"mk_jail{args}")
        return None if check_status is None else (["/usr/bin/tcsh"], "/lib/ld-linux-aarch64.so.1")

    def update_glider_scripts(jail_root: str) -> None:
        calls.append(f"update_glider_scripts {jail_root}")

    module.mk_jail = mk_jail  # ty: ignore[unresolved-attribute]
    module.update_glider_scripts = update_glider_scripts  # ty: ignore[unresolved-attribute]
    if check_status is not None:

        def run_check(jail_root: str, binaries: list[str], loader: str) -> int:
            calls.append(f"run_check {jail_root} {binaries} {loader}")
            return check_status

        module.run_check = run_check  # ty: ignore[unresolved-attribute]
    return module


def test_default_basestation_dir_is_this_install(update_jails: types.ModuleType) -> None:
    assert update_jails.DEFAULT_BASESTATION_DIR == SCRIPT.parent.parent


def test_update_jail_checks_after_full_update(update_jails: types.ModuleType, tmp_path: pathlib.Path) -> None:
    calls: list[str] = []
    update_jails.update_jail(_create_jail(0, calls), tmp_path, False)
    assert calls == [
        f"mk_jail('{tmp_path}', None, None, False, True)",
        f"run_check {tmp_path} ['/usr/bin/tcsh'] /lib/ld-linux-aarch64.so.1",
    ]


def test_update_jail_check_failure(update_jails: types.ModuleType, tmp_path: pathlib.Path) -> None:
    with pytest.raises(update_jails.JailCheckError, match="failed the jail check"):
        update_jails.update_jail(_create_jail(1, []), tmp_path, False)


def test_update_jail_old_create_jail_not_checked(
    update_jails: types.ModuleType, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    update_jails.update_jail(_create_jail(None, []), tmp_path, False)
    assert "not checked" in caplog.text


def test_update_jail_scripts_only_not_checked(update_jails: types.ModuleType, tmp_path: pathlib.Path) -> None:
    calls: list[str] = []
    update_jails.update_jail(_create_jail(0, calls), tmp_path, True)
    assert calls == [f"update_glider_scripts {tmp_path}"]


def test_update_jail_missing(update_jails: types.ModuleType, tmp_path: pathlib.Path) -> None:
    calls: list[str] = []
    with pytest.raises(update_jails.JailMissingError):
        update_jails.update_jail(_create_jail(0, calls), tmp_path / "nope", False)
    assert calls == []


def test_select_jailed_sites(update_jails: types.ModuleType, tmp_path: pathlib.Path) -> None:
    def site(name: str, jailed: bool) -> types.SimpleNamespace:
        return types.SimpleNamespace(name=name, jailed=jailed, jail_root=tmp_path / name if jailed else None)

    sites = {"aoml": site("aoml", True), "plain": site("plain", False), "pmel": site("pmel", True)}
    assert [s.name for s in update_jails.select_jailed_sites(sites, [])] == ["aoml", "pmel"]
    assert [s.name for s in update_jails.select_jailed_sites(sites, ["pmel"])] == ["pmel"]
    assert update_jails.select_jailed_sites(sites, ["mars"]) is None


def test_main_reports_failed_check(
    update_jails: types.ModuleType,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """A jail that fails the check is listed as FAILED and the run exits 1; the others are still updated."""
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    sites = {
        name: types.SimpleNamespace(name=name, jailed=True, jail_root=root) for name, root in (("good", good), ("bad", bad))
    }
    site_config = types.SimpleNamespace(load_sites_config=lambda _path: sites)
    create_jail = _create_jail(0, [])
    create_jail.run_check = lambda jail_root, *_args: int(jail_root == str(bad))  # ty: ignore[unresolved-attribute]
    monkeypatch.setattr(update_jails.os, "geteuid", lambda: 0)
    monkeypatch.setattr(update_jails, "load_site_config_module", lambda _dir: site_config)
    monkeypatch.setattr(update_jails, "load_create_jail_module", lambda _dir: create_jail)

    assert update_jails.main([]) == 1
    out = capsys.readouterr().out
    assert "Updated 1 of 2 jail(s) (full update)" in out
    assert "FAILED: bad" in out
