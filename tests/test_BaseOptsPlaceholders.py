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

"""${...} placeholders in path options: ${basestation_dir}, ${basestation_etc}, ${group_etc}, ${mission_dir}."""

import pathlib

import pytest

import BaseOpts
import BaseOptsType
import GliderDACModel

MODULE = "PlaceholderTest"
BASESTATION_DIR = pathlib.Path(BaseOpts.__file__).parent

# The test's own options: a path, a list of paths, and a plain string
OPTIONS = {
    "test_path": BaseOptsType.options_t(
        None,
        {MODULE},
        ("--test_path",),
        BaseOpts.FullPathlib,
        {"help": "a path", "action": BaseOpts.FullPathlibAction},
    ),
    "test_paths": BaseOptsType.options_t(
        None,
        {MODULE},
        ("--test_paths",),
        BaseOpts.FullPathlib,
        {"help": "some paths", "nargs": "+", "action": BaseOpts.FullPathlibAction},
    ),
    "test_text": BaseOptsType.options_t(None, {MODULE}, ("--test_text",), str, {"help": "some text"}),
}


def _options(
    tmp_path: pathlib.Path,
    cmdline: list[str],
    conf_text: str | None = None,
    additional: dict[str, BaseOptsType.options_t] | None = None,
    option_groups: dict[str, str] | None = None,
) -> BaseOpts.BaseOptions:
    """Parses the test module's options.

    Args:
        tmp_path: Where the config file goes.
        cmdline: The command line (before --config).
        conf_text: The config file's contents (None: no --config).
        additional: The options to define (default OPTIONS).
        option_groups: Option groups those options use.

    Returns:
        The options.
    """
    if conf_text is not None:
        conf = tmp_path / "sg123.conf"
        conf.write_text(conf_text)
        cmdline = [*cmdline, "--config", str(conf)]
    return BaseOpts.BaseOptions(
        "test",
        additional_arguments=OPTIONS if additional is None else additional,
        add_to_arguments=["mission_dir"],
        add_option_groups=option_groups,
        cmdline_args=cmdline,
        calling_module=MODULE,
    )


def _error(
    capsys: pytest.CaptureFixture[str], tmp_path: pathlib.Path, cmdline: list[str], conf_text: str | None = None
) -> str:
    """Parses options that must fail with a usage error.

    Args:
        capsys: pytest's output capture.
        tmp_path: For _options.
        cmdline: For _options.
        conf_text: For _options.

    Returns:
        The error output.
    """
    with pytest.raises(SystemExit) as exc_info:
        _options(tmp_path, cmdline, conf_text)
    assert exc_info.value.code == 2
    return capsys.readouterr().err


@pytest.fixture
def dirs(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Two existing directories for each placeholder option - a and b.

    Args:
        tmp_path: The test's directory.

    Returns:
        "<name>_a" / "<name>_b" -> directory.
    """
    out = {}
    for name in ("mission_dir", "group_etc", "basestation_etc"):
        for which in ("a", "b"):
            d = tmp_path / f"{name}_{which}"
            d.mkdir()
            out[f"{name}_{which}"] = d.resolve()
    return out


PLACEHOLDER_OPTIONS = ("mission_dir", "group_etc", "basestation_etc")


@pytest.mark.parametrize("name", PLACEHOLDER_OPTIONS)
@pytest.mark.parametrize(
    ("value_in", "placeholder_in"),
    [
        ("cmdline", "conf"),
        ("conf", "conf"),
        ("conf", "cmdline"),
        ("cmdline", "cmdline"),
        ("both", "conf"),
    ],
)
def test_placeholder_takes_the_options_final_value(
    tmp_path: pathlib.Path, dirs: dict[str, pathlib.Path], name: str, value_in: str, placeholder_in: str
) -> None:
    """Wherever the option and the placeholder are set, the placeholder expands to the option's final value."""
    cmdline: list[str] = []
    conf_lines = ["[base]"]
    if value_in in ("cmdline", "both"):
        cmdline += [f"--{name}", str(dirs[f"{name}_a"])]
    if value_in in ("conf", "both"):
        conf_lines.append(f"{name} = {dirs[f'{name}_b']}")
    placeholder = "${" + name + "}/sub/file.yml"
    if placeholder_in == "conf":
        conf_lines.append(f"test_path = {placeholder}")
    else:
        cmdline += ["--test_path", placeholder]  # quoted on a real shell command line

    opts = _options(tmp_path, cmdline, "\n".join(conf_lines) + "\n")

    # The config file trumps the command line (BaseOpts), so "both" takes the conf value
    expected_dir = dirs[f"{name}_a"] if value_in == "cmdline" else dirs[f"{name}_b"]
    assert getattr(opts, name) == expected_dir
    assert opts.test_path == expected_dir / "sub" / "file.yml"


def test_basestation_etc_default_and_basestation_dir(tmp_path: pathlib.Path) -> None:
    """Unset, ${basestation_etc} is the install's etc; ${basestation_dir} is always the install."""
    opts = _options(
        tmp_path,
        [],
        "[base]\ntest_path = ${basestation_etc}/x.yml\ntest_paths = ${basestation_dir}/docs/gliderdac/seaglider.yml\n",
    )
    assert opts.test_path == (BASESTATION_DIR / "etc" / "x.yml").resolve()
    # From a config file, a list option with no list default holds one path (as before)
    assert opts.test_paths == (BASESTATION_DIR / "docs" / "gliderdac" / "seaglider.yml").resolve()


@pytest.mark.parametrize("name", ["mission_dir", "group_etc"])
def test_unset_option_is_a_usage_error(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """A placeholder for an option that isn't set names the path option and the placeholder."""
    err = _error(capsys, tmp_path, [], f"[base]\ntest_path = ${{{name}}}/x.yml\n")
    assert f"test_path: ${{{name}}} is used, but {name} isn't set" in err


def test_parent_dir_resolves(tmp_path: pathlib.Path, dirs: dict[str, pathlib.Path]) -> None:
    """A .. after the placeholder is resolved."""
    opts = _options(tmp_path, ["--mission_dir", str(dirs["mission_dir_a"])], "[base]\ntest_path = ${mission_dir}/../project.yml\n")
    assert opts.test_path == dirs["mission_dir_a"].parent / "project.yml"


def test_list_option(tmp_path: pathlib.Path, dirs: dict[str, pathlib.Path]) -> None:
    """Each path of a list option is expanded."""
    m = dirs["mission_dir_a"]
    opts = _options(tmp_path, ["--mission_dir", str(m), "--test_paths", "${mission_dir}/a", "/abs/b", "${group_etc}/c", "--group_etc", str(dirs["group_etc_a"])])
    assert opts.test_paths == [m / "a", pathlib.Path("/abs/b").resolve(), dirs["group_etc_a"] / "c"]


def test_gliderdac_template_options(tmp_path: pathlib.Path, dirs: dict[str, pathlib.Path]) -> None:
    """The GliderDAC template options in [gliderdac] - the case this was built for."""
    m = dirs["mission_dir_a"]
    opts = _options(
        tmp_path,
        ["--mission_dir", str(m), "--group_etc", str(dirs["group_etc_a"])],
        "[gliderdac]\n"
        "gliderdac_base_config = ${basestation_dir}/docs/gliderdac/seaglider.yml\n"
        "gliderdac_project_config = ${group_etc}/project.yml\n"
        "gliderdac_deployment_config = ${mission_dir}/sg123.yml\n",
        additional=GliderDACModel.template_options({MODULE}),
        option_groups={"gliderdac": GliderDACModel.OPTION_GROUP_HELP},
    )
    assert opts.gliderdac_base_config == (BASESTATION_DIR / "docs" / "gliderdac" / "seaglider.yml").resolve()
    assert opts.gliderdac_project_config == dirs["group_etc_a"] / "project.yml"
    assert opts.gliderdac_deployment_config == m / "sg123.yml"


def test_unknown_placeholder(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An unknown name is an error naming the option and the known placeholders."""
    err = _error(capsys, tmp_path, [], "[base]\ntest_path = ${missiondir}/x.yml\n")
    assert "test_path: unknown placeholder ${missiondir}" in err
    assert "${basestation_dir}, ${basestation_etc}, ${group_etc}, ${mission_dir}" in err


def test_unclosed_placeholder(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A "${" with no closing brace is an error."""
    err = _error(capsys, tmp_path, [], "[base]\ntest_path = ${mission_dir/x.yml\n")
    assert "test_path: unclosed placeholder" in err


@pytest.mark.parametrize(
    ("cmdline", "conf_text", "option"),
    [
        ([], "[base]\nmission_dir = ${basestation_dir}/m\n", "mission_dir"),
        (["--group_etc", "${basestation_dir}/etc"], None, "group_etc"),
        (["--basestation_etc", "${group_etc}"], None, "basestation_etc"),
    ],
)
def test_placeholder_options_cant_use_placeholders(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    cmdline: list[str],
    conf_text: str | None,
    option: str,
) -> None:
    """The options the placeholders stand for can't use one themselves."""
    err = _error(capsys, tmp_path, cmdline, conf_text)
    assert f"{option} can't use a ${{...}} placeholder" in err


def test_plain_paths_and_text_unchanged(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Paths without a placeholder still expand ~ and resolve against the cwd; a non-path option is left alone."""
    monkeypatch.chdir(tmp_path)
    opts = _options(tmp_path, ["--test_paths", "~/a", "rel/b"], "[base]\ntest_text = ${mission_dir}/kept\n")
    assert opts.test_paths == [(pathlib.Path.home() / "a").resolve(), (tmp_path / "rel" / "b").resolve()]
    assert opts.test_text == "${mission_dir}/kept"


def test_expand_path_placeholders() -> None:
    """The helper on its own."""
    values = {"mission_dir": pathlib.Path("/m"), "group_etc": None}
    assert BaseOpts.expand_path_placeholders("${mission_dir}/a/${mission_dir}", values) == "/m/a//m"
    assert BaseOpts.expand_path_placeholders("/plain/path", values) == "/plain/path"
    with pytest.raises(ValueError, match=r"\$\{group_etc\} is used, but group_etc isn't set"):
        BaseOpts.expand_path_placeholders("${group_etc}/x", values)
    with pytest.raises(ValueError, match=r"unknown placeholder \$\{foo\} \(known: \$\{mission_dir\}, \$\{group_etc\}\)"):
        BaseOpts.expand_path_placeholders("${foo}/x", values)
    with pytest.raises(ValueError, match="unclosed placeholder"):
        BaseOpts.expand_path_placeholders("${mission_dir", values)


def test_full_pathlib_leaves_placeholders() -> None:
    """FullPathlib doesn't resolve a path with a placeholder - BaseOptions expands it first."""
    assert BaseOpts.FullPathlib("${mission_dir}/x") == pathlib.Path("${mission_dir}/x")
    assert BaseOpts.FullPathlib(["${mission_dir}/x", "/a/../b"]) == [pathlib.Path("${mission_dir}/x"), pathlib.Path("/b")]
