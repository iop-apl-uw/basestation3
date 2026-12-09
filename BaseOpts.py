#! /usr/bin/env python
# -*- python-fmt -*-

## Copyright (c) 2023, 2024, 2025, 2026  University of Washington.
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

"""Common set of options for all basestation processing.

Default values supplemented by option processing, both config file and command line.
"""

# TODO Review help strings - mark all extensions as extensions not command line
# TODO Final pass - remove all command-line help from docstrings, check that all base_opts.members are covered, any required arguments are marked as sch
# TODO Compare Base.py help vs help output
# TODO Write a script to generate all the help output into files in help directory
# TODO Figure out how to show defaults in option help (https://stackoverflow.com/questions/12151306/argparse-way-to-include-default-values-in-help)

import annotationlib
import argparse
import configparser
import copy
import dataclasses
import importlib.util
import inspect
import itertools
import os
import pathlib
import pdb
import re
import sys
import traceback
import types
import typing
import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from BaseOptsType import (
    DeprecateAction,
    check_options_dict,
    deprecated_options,
    merge_options,
    option_conflicts,
    options_t,
)
from Globals import WhichHalf, extensions_to_skip  # basestation_version


def generate_range_action(arg: str, min_val: float, max_val: float) -> type[argparse.Action]:
    """Creates a range checking action for argparse.

    Args:
        arg: The option's name, for the error message.
        min_val: The smallest value allowed.
        max_val: The largest value allowed.

    Returns:
        The action class.
    """

    class RangeAction(argparse.Action):
        """Range checking action."""

        def __call__(
            self,
            parser: argparse.ArgumentParser,
            namespace: argparse.Namespace,
            values: Any,  # noqa: ANN401 - whatever the option's type converted it to
            option_string: str | None = None,
        ) -> None:
            """Sets the value if it's within [min_val, max_val].

            Args:
                parser: The parser (unused).
                namespace: The namespace being filled in.
                values: The option's value, after its type conversion.
                option_string: The option as given on the command line (unused).

            Raises:
                argparse.ArgumentError: The value is None or out of range.
            """
            if values is None:
                raise argparse.ArgumentError(
                    self, f"None is not valid for argument [{arg}]"
                )

            if not min_val <= values <= max_val:
                raise argparse.ArgumentError(
                    self, f"{values} not in range for argument [{arg}]"
                )
            setattr(namespace, self.dest, values)

    return RangeAction


# def FullPath(x):
#     """Expand user- and relative-paths"""
#     # This catches the case for a nargs=? argument that is FullPath type and the argument
#     # is not specified on the command line.  In this case, the default value is returned,
#     # but since our default is and empty stirng, it gets run through this helper and converted
#     # - so, don't do that.
#     if x == "":
#         return x

#     if isinstance(x, list):
#         return list(map(lambda y: os.path.abspath(os.path.expanduser(y)), x))
#     else:
#         return os.path.abspath(os.path.expanduser(x))


# def FullPathTrailingSlash(x):
#     """Expand user- and relative-paths and include the trailing slash"""
#     if x == "":
#         return x

#     return FullPath(x) + "/"


# class FullPathAction(argparse.Action):
#     """Expand user- and relative-paths"""

#     def __call__(self, parser, namespace, values, option_string=None):
#         if values is not None:
#             setattr(namespace, self.dest, FullPath(values))
#         else:
#             setattr(namespace, self.dest, values)


# class FullPathTrailingSlashAction(argparse.Action):
#     """Expand user- and relative-paths and include the trailing slash"""

#     def __call__(self, parser, namespace, values, option_string=None):
#         if values is not None:
#             setattr(
#                 namespace, self.dest, os.path.abspath(os.path.expanduser(values)) + "/"
#             )
#         else:
#             setattr(namespace, self.dest, values)


# Placeholders a path option's value may use - "${mission_dir}/sg123.yml" - and what each expands to
# (BaseOptions.placeholder_values). Expanded after the command line and the config file are both read, so
# each takes its option's final value.
PATH_PLACEHOLDERS = ("basestation_dir", "basestation_etc", "group_etc", "mission_dir")
# Options that can't use a placeholder: their values are the placeholders' values, or (the config file) are
# needed before anything can be expanded
NO_PLACEHOLDER_OPTIONS = ("basestation_etc", "group_etc", "mission_dir", "config_file_name")
_PLACEHOLDER_RE = re.compile(r"\$\{([^}]*)\}")


def has_placeholder(path: str | pathlib.Path) -> bool:
    """Whether a path uses a ${...} placeholder.

    Args:
        path: The path.

    Returns:
        True if it contains "${".
    """
    return "${" in str(path)


def expand_path_placeholders(text: str, values: Mapping[str, pathlib.Path | None]) -> str:
    """Replaces each ${name} placeholder in a path with its value.

    Args:
        text: The path, e.g. "${mission_dir}/sg123.yml".
        values: Placeholder name -> value (None when that option isn't set);
            BaseOptions.placeholder_values gives the standard ones.

    Returns:
        The path with every placeholder replaced.

    Raises:
        ValueError: A placeholder isn't one of values' names, its value isn't set, or a "${" isn't closed.
    """

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise ValueError(f"unknown placeholder ${{{name}}} (known: {', '.join(f'${{{n}}}' for n in values)})")
        value = values[name]
        if value is None:
            raise ValueError(f"${{{name}}} is used, but {name} isn't set")
        return str(value)

    expanded = _PLACEHOLDER_RE.sub(replace, text)
    if "${" in expanded:
        raise ValueError(f"unclosed placeholder in {text} (expected ${{name}})")
    return expanded


def _full_path(path: str | pathlib.Path) -> pathlib.Path:
    """Expands a user- or relative-path - unless it has a placeholder, which BaseOptions expands first.

    Args:
        path: The path.

    Returns:
        The absolute path, or the path as given if it has a ${...} placeholder.
    """
    if has_placeholder(path):
        # Resolving now would make "${mission_dir}/x" relative to the cwd - BaseOptions expands the
        # placeholder once every option is known, then calls FullPathlib again
        return pathlib.Path(path)
    return pathlib.Path(path).expanduser().resolve()


# Pathlib based
def FullPathlib(x: str | pathlib.Path | list[str | pathlib.Path]) -> pathlib.Path | list[pathlib.Path] | None:
    """Expands user- and relative-paths.

    A path with a ${...} placeholder (PATH_PLACEHOLDERS) is returned as given; BaseOptions
    expands it once the options are all read.

    Args:
        x: A path, or a list of them.

    Returns:
        The absolute path(s); None for "".
    """
    # This catches the case for a nargs=? argument that is FullPath type and the argument
    # is not specified on the command line.  In this case, the default value is returned,
    # but since our default is None, it gets run through this helper and converted
    # - so, don't do that.
    if x == "":
        return None

    if isinstance(x, list):
        return [_full_path(y) for y in x]
    return _full_path(x)


def mission_dir_problem(mission_dir: pathlib.Path) -> str | None:
    """Says what's wrong with a --mission_dir, if anything.

    It must be a directory the user can read and search (r and x). Write access isn't
    required - checkers and plots legitimately run on read-only directories. On NFS,
    os.access asks the server, so the answer matches what the reads will get.

    Args:
        mission_dir: The --mission_dir value.

    Returns:
        A message for the parser's error, or None if it's usable.
    """
    if not mission_dir.exists():
        return f"--mission_dir {mission_dir} does not exist"
    if not mission_dir.is_dir():
        return f"--mission_dir {mission_dir} is not a directory"
    if not os.access(mission_dir, os.R_OK | os.X_OK):
        return f"--mission_dir {mission_dir} is not readable (needs r and x permission)"
    return None


class FullPathlibAction(argparse.Action):
    """Expand user- and relative-paths."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> None:
        """Sets the option to the expanded path(s).

        Args:
            parser: The parser (unused).
            namespace: The namespace being filled in.
            values: The option's value(s).
            option_string: The option as given on the command line (unused).
        """
        if values is not None:
            # A str or Path - or, with nargs, a list of them
            setattr(namespace, self.dest, FullPathlib(typing.cast("str | pathlib.Path | list[str | pathlib.Path]", values)))
        else:
            setattr(namespace, self.dest, values)


def mark_deprecated_help_strings(parser: argparse.ArgumentParser, prefix: str = "DEPRECATED") -> None:
    """Prefixes the help of every deprecated option.

    Args:
        parser: The parser.
        prefix: The prefix.
    """
    for action in parser._actions:
        if isinstance(action, DeprecateAction):
            h = action.help
            if h is None:
                action.help = prefix
            else:
                action.help = prefix + ": " + h


def generate_sample_conf_file(options_dict: dict[str, options_t], calling_module: str) -> None:
    """Generates a sample .conf file (to stdout).

    Args:
        options_dict: The options.
        calling_module: The program the file is for (only its options are listed).
    """
    sort_options_dict = dict(
        sorted(
            options_dict.items(),
            # key=lambda x: x[1].kwargs["section"] if "section" in x[1].kwargs else "",
            key=lambda x: x[1].kwargs.get("section", ""),
        )
    )

    seen_sections = set()

    print(f"#\n# Sample conf file for {calling_module}.py\n#")
    print(f"# Generated with python {calling_module}.py --generate_sample_conf\n#")
    print(
        "# A path may start with a placeholder: "
        + ", ".join(f"${{{n}}}" for n in PATH_PLACEHOLDERS)
        + "\n# e.g. ${mission_dir}/sg123.yml\n#"
    )
    print("[base]")

    for opt_n, opt_v in sort_options_dict.items():
        if opt_n in ("config_file_name", "generate_sample_conf"):
            continue
        if opt_v.group is None or calling_module in opt_v.group:
            # section_name = opt_v.kwargs["section"] if "section" in opt_v.kwargs else ""
            section_name = opt_v.kwargs.get("section", "")
            if section_name not in seen_sections and section_name:
                print(f"#\n[{section_name}]")
                seen_sections.add(section_name)
            print(f"#\n# {opt_v.kwargs['help']}")
            # pdb.set_trace()
            print(f"#{opt_n} = ", end="")
            if opt_v.var_type is bool:
                print(f"{int(opt_v.default_val)}")
            elif opt_v.var_type is FullPathlib:
                print("<path_to_file>")
            elif isinstance(opt_v.default_val, list):
                # or isinstance(
                #     opt_v.default_val, collections.abc.KeysView
                # ):
                for itm in opt_v.default_val:
                    print(f"{itm},", end="")
                print("")
            else:
                print(f"{opt_v.default_val}")


def loadmodule(pathname: str | pathlib.Path) -> types.ModuleType | None:
    """Loads a module from a file (once - a second call returns the loaded module).

    Errors go to stderr: logging isn't set up yet when options are processed.

    Args:
        pathname: Full path to the module.

    Returns:
        The module, or None on error.
    """
    # Fast path: see if the module has already been imported.
    pathname = pathlib.Path(pathname)
    directory = str(pathname.parent)  # sys.path holds strs
    name = pathname.stem

    try:
        return sys.modules[name]
    except Exception:
        pass

    if not pathname.exists():
        # log_error(f"Module {pathname} does not exists - skipping")
        return None

    if directory not in sys.path:
        sys.path.append(directory)

    # If any of the following calls raises an exception,
    # there's a problem we can't handle -- let the caller handle it.
    try:
        spec = importlib.util.spec_from_file_location(name, pathname)
        if spec is None or spec.loader is None:
            sys.stderr.write(f"Failed generating spec from file location {pathname}")
            return None
        mod = importlib.util.module_from_spec(spec)
        if mod is None:
            sys.stderr.write(f"Failed generating mod from spec {pathname}")
            return None
        sys.modules[name] = mod  # so the fast path above finds it next time (and Utils.loadmodule reuses it)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        # Don't leave a half-imported module for the fast path to return next time
        sys.modules.pop(name, None)
        # log_error(f"Error loading {pathname}", "exc")
        sys.stderr.write(f"Error loading {pathname} {traceback.format_exc()}")
        # log_info("No module loaded")
    return None


def add_extension_options(
    options: dict[str, options_t], ext_options: dict, source: str
) -> None:
    """Adds an extension's options, skipping any that are invalid or conflict.

    An extension is loaded from an etc or mission directory at run time, so a bad
    option is reported (logging isn't set up yet, so on stderr) and skipped, rather
    than stopping processing.

    Args:
        options: the options already defined - updated in place
        ext_options: the extension's options, as it returned them
        source: the extension, for the message

    Returns:
        Nothing.
    """
    for name, opt in ext_options.items():
        try:
            check_options_dict({name: opt}, source)
        except TypeError as e:
            sys.stderr.write(f"{e} - option skipped\n")
            continue
        conflict = option_conflicts(options, name, opt)
        if conflict:
            sys.stderr.write(f"{source}: {conflict} - option skipped\n")
            continue
        options[name] = opt


def find_additional_options(
    basestation_directory: pathlib.Path, cmdline_args: list[str]
) -> tuple[dict[str, list[str]], dict[str, str], dict[str, options_t]]:
    """Collects the extensions' additional options, from the .extensions files.

    This code partially duplicates functions in Sensor.py and BaseDotFiles.py, but
    is re-written here to be free of any calls to the logginer infrastructure, which
    have not yet been initialized when this routine is called.

    Args:
        basestation_directory: The basestation's install directory (its etc/ is searched).
        cmdline_args: The command line (for --mission_dir and --group_etc, also searched).

    Returns:
        (add_to_arguments, option_groups, options): per extension, the existing options it uses;
        the extensions' new option groups; and their new options.
    """
    new_arguments = {}
    new_option_groups = {}
    add_arguments = {}
    tmp_ap = argparse.ArgumentParser(description="find_additional_options")
    tmp_ap.add_argument("--mission_dir", action=FullPathlibAction)
    tmp_ap.add_argument("--group_etc", action=FullPathlibAction)
    tmp_argv = []
    for arg in cmdline_args:
        if "-h" in arg:
            continue
        tmp_argv.append(arg)
    args = tmp_ap.parse_known_args(tmp_argv)[0]

    basestation_etc = basestation_directory / "etc"

    for extension_directory, additional_search_path in (
        (basestation_etc, None),
        (args.group_etc, args.group_etc),
        (args.mission_dir, args.mission_dir),
    ):
        if extension_directory and extension_directory.exists():
            extensions_file_name = extension_directory / ".extensions"
            if extensions_file_name.exists():
                # log_info(f"Starting processing on {extension_file_name} section(s):{sections}")
                cp = configparser.ConfigParser(
                    allow_no_value=True, inline_comment_prefixes="#"
                )
                # Make option names case sensitive
                cp.optionxform = str  # ty: ignore[invalid-assignment]
                try:
                    # Anything not inside a section tag is in [global] section
                    with extensions_file_name.open() as fi:
                        cp.read_file(
                            itertools.chain(["[global]"], fi),
                            source=str(extensions_file_name),
                        )
                except OSError, PermissionError:
                    sys.stderr.write(
                        f"Could not open extensions_file_name {traceback.format_exc()}"
                    )
                    continue
                else:
                    for section in cp.sections():
                        for extension_line in cp[section]:
                            extension_line.lstrip().rstrip()
                            if len(extension_line) < 1:
                                continue
                            # log_info(
                            #     f"Processing:{extension_file_name} section:{section} line:{extension_line}"
                            # )
                            extension_elts = extension_line.split(" ")
                            # First element - extension name, with .py file extension
                            if extension_elts[0] in extensions_to_skip:
                                continue

                            for search_path in (
                                basestation_directory,
                                additional_search_path,
                            ):
                                if search_path is None:
                                    continue
                                extension_module_name = search_path / extension_elts[0]
                                extension_module = loadmodule(extension_module_name)
                                if extension_module is None or not hasattr(
                                    extension_module, "load_additional_arguments"
                                ):
                                    continue
                                else:
                                    # A hook that can't be called with no arguments is skipped, not a
                                    # traceback (logging isn't set up yet - hence stderr)
                                    try:
                                        inspect.signature(
                                            extension_module.load_additional_arguments,
                                            annotation_format=annotationlib.Format.FORWARDREF,
                                        ).bind()
                                    except (TypeError, ValueError) as exc:
                                        sys.stderr.write(
                                            f"Extension {extension_module_name} load_additional_arguments() "
                                            f"can't be called with no arguments: {exc} - skipping\n"
                                        )
                                        continue
                                    try:
                                        extension_ret_val = (
                                            extension_module.load_additional_arguments()
                                        )
                                    except Exception:
                                        sys.stderr.write(
                                            f"Extension {extension_module_name} raised an exception {traceback.format_exc()}"
                                        )
                                        continue

                                    if (
                                        isinstance(extension_ret_val, tuple)
                                        and len(extension_ret_val) == 3
                                    ):
                                        if isinstance(extension_ret_val[0], list):
                                            add_arguments[extension_module_name.stem] = extension_ret_val[0]
                                        if isinstance(extension_ret_val[1], dict):
                                            new_option_groups |= extension_ret_val[1]
                                        if isinstance(extension_ret_val[2], dict):
                                            add_extension_options(
                                                new_arguments,
                                                extension_ret_val[2],
                                                str(extension_module_name),
                                            )
    return (add_arguments, new_option_groups, new_arguments)


# The kwargs in this type is overloaded.  Everything that is legit for argparse is allowed.
# Additionally, there is:
#
# range:list - two element list of the min and max allowed for an argument (inclusive).
# section:str - name of the section where the argument is loaded in the config file
# option_group:str - name of the option group to include the option in (for help)
# required:list of str - modules names for which thie option is required.  Also implies the option
#                        group "required"
# subparsers: list of str - list of sub-commands this argument belongs to
#


global_options_dict: dict[str, options_t] = {
    "generate_sample_conf": options_t(
        False,
        None,
        ("--generate_sample_conf",),
        bool,
        {
            "help": "Generates a sample conf file to stdout",
            "action": "store_true",
        },
    ),
    "config_file_name": options_t(
        None,  # Okay to be None - this is never added to the options object, just used by the argparse
        None,
        ("--config", "-c"),
        FullPathlib,
        {"help": "script configuration file", "action": FullPathlibAction},
    ),
    "base_log": options_t(
        None,
        None,
        ("--base_log",),
        FullPathlib,
        {
            "help": "basestation log file, records all levels of notifications",
            "action": FullPathlibAction,
        },
    ),
    "debug": options_t(
        False,
        None,
        ("--debug",),
        bool,
        {
            "action": "store_true",
            "help": "log/display debug messages",
        },
    ),
    "verbose": options_t(
        False,
        None,
        (
            "--verbose",
            "-v",
        ),
        bool,
        {
            "action": "store_true",
            "help": "print status messages to stdout",
        },
    ),
    "quiet": options_t(
        False,
        None,
        (
            "--quiet",
            "-q",
        ),
        bool,
        {"action": "store_false", "help": "don't print status messages to stdout"},
    ),
    "basestation_etc": options_t(
        None,  # Updated below
        None,
        ("--basestation_etc",),
        FullPathlib,
        {
            "help": "Basestation etc dirctory (master config)",
            "action": FullPathlibAction,
        },
    ),
    "group_etc": options_t(
        None,  # Updated below
        None,
        ("--group_etc",),
        FullPathlib,
        {
            "help": "etc dirctory for a collection of Seagliders",
            "action": FullPathlibAction,
        },
    ),
    "debug_pdb": options_t(
        False,
        None,
        ("--debug_pdb",),
        bool,
        {
            "help": "Enter the debugger for selected exceptions",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "sc2mat_convertor": options_t(
        "sc2mat",
        {
            "Base",
        },
        ("--sc2mat_convertor",),
        str,
        {
            "help": "Name for the ADCP data file convertor (must be in Sensor sub-directory)",
        },
    ),
    "add_sqlite": options_t(
        True,
        {
            "Base",
        },
        ("--add_sqlite",),
        bool,
        {
            "help": "Add netcdf files to mission sqlite db",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "run_bogue": options_t(
        False,
        {
            "Base",
        },
        ("--run_bogue",),
        bool,
        {
            "help": "Run Bogue processing on files transferred via XMODEM",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "rudics_log": options_t(
        pathlib.Path("/var/log/rudics.log"),
        {
            "Base",
        },
        ("--rudics_log",),
        FullPathlib,
        {
            "help": "The RUDICS server's log; the mission's calls are copied to the mission's rudics.log and merged into comm_merged.log",
            "action": FullPathlibAction,
        },
    ),
    "job_id": options_t(
        str(uuid.uuid4()),
        {
            "Base",
        },
        ("--job_id",),
        str,
        {
            "help": "Job id - used to track processes in vis",
        },
    ),
    #
    "mission_dir": options_t(
        None,
        {
            "Base",
            "BaseCtrlFiles",
            "BaseDB",
            "BaseDotFiles",
            "BaseParquet",
            "BasePlot",
            "BaseSMS",
            "CommLog",
            "DataFiles",
            "FTPPush",
            "FlightModelCLI",
            "GliderEarlyGPS",
            "GliderTrack",
            "LogFile",
            "MakeDiveProfiles",
            "MakeKML",
            "MakeMissionEngPlots",
            "MakeMissionProfile",
            "MakeMissionTimeSeries",
            "MakePositions",
            "MakePlotMission",
            "MoveData",
            "Reprocess",
            "ValidateDirectives",
            "Ver65",
            "RegressVBD",
            "Magcal",
        },
        (
            "-m",
            "--mission_dir",
        ),
        FullPathlib,
        {
            "help": "glider mission directory",
            "action": FullPathlibAction,
            "required": {
                "Base",
                # Not BaseCtrlFiles / BaseDotFiles: "check FILE" and "pagers_to_yml
                # --pagers_file F" need no mission (their mains check the rest)
                "BaseDB",
                "BaseParquet",
                "BasePlot",
                "BaseSMS",
                "CommLog",
                "DataFiles",
                "FTPPush",
                "FlightModelCLI",
                "GliderTrack",
                "LogFile",
                "MakeDiveProfiles",
                "MakeKML",
                "MakeMissionEngPlots",
                "MakeMissionProfile",
                "MakeMissionTimeSeries",
                "MakePositions",
                "MoveData",
                "MakePlotMission",
                "Reprocess",
                "ValidateDirectives",
                "Ver65",
                "RegressVBD",
                "Magcal",
            },
        },
    ),
    "delete_upload_files": options_t(
        False,
        {
            "Base",
        },
        ("--delete_upload_files",),
        bool,
        {
            "action": "store_true",
            "help": "Delete any successfully uploaded input files",
        },
    ),
    "dive_specs": options_t(
        "",
        {
            "Base",
            "FlightModelCLI",
            "MakeDiveProfiles",
            "Reprocess",
        },
        ("dive_specs",),
        str,
        {
            "help": "dive numbers to reprocess - either single dive nums or a range in the form X:Y",
            "nargs": "*",
        },
    ),
    #
    "magcalfile": options_t(
        "",
        {
            "Base",
            "MakeDiveProfiles",
            "Reprocess",
        },
        ("--magcalfile",),
        FullPathlib,
        {
            "help": "compass cal file or search to use most recent version of tcm2mat.cal",
            "action": FullPathlibAction,
        },
    ),
    "auxmagcalfile": options_t(
        "",
        {"Base", "MakeDiveProfiles", "Reprocess"},
        ("--auxmagcalfile",),
        FullPathlib,
        {
            "help": "compass cal file or search to use most recent version of scicon.tcm",
            "action": FullPathlibAction,
        },
    ),
    "allow_insufficient_dives": options_t(
        False,
        {"Base", "MakeDiveProfiles", "Reprocess"},
        ("--allow_insufficient_dives",),
        bool,
        {
            "help": "Allows dives with an insufficient number of good CTD data points to attempt CTD corrections",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    #
    "instrument_id": options_t(
        0,
        {
            "Base",
            "BaseDB",
            "BasePlot",
            "CommLog",
            "GliderEarlyGPS",
            "FligthModel",
            "MakeDiveProfiles",
            "MakeKML",
            "MakeMissionProfile",
            "MakeMissionTimeSeries",
            "MakePlotMission",
            "MoveData",
            "NewMission",
            "Reprocess",
            "RegressVBD",
            "Magcal",
        },
        (
            "-i",
            "--instrument_id",
        ),
        int,
        {"help": "force instrument (glider) id"},
    ),
    "nice": options_t(
        0,
        {
            "Base",
            "BasePlot",
            "FlightModelCLI",
            "MakeDiveProfiles",
            "MakeMissionProfile",
            "MakeMissionTimeSeries",
            "Reprocess",
        },
        ("--nice",),
        int,
        {"help": "processing priority level (niceness)"},
    ),
    "gzip_netcdf": options_t(
        False,
        {
            "Base",
            "MakeDiveProfiles",
            "MakeMissionProfile",
            "MakeMissionTimeSeries",
            "Reprocess",
        },
        ("--gzip_netcdf",),
        bool,
        {
            "action": "store_true",
            "help": "gzip netcdf files",
        },
    ),
    #
    "profile": options_t(
        False,
        None,
        ("--profile",),
        bool,
        {"action": "store_true", "help": "Profiles time to process"},
    ),
    #
    "ver_65": options_t(
        False,
        None,
        ("--ver_65",),
        bool,
        {
            "action": "store_true",
            "help": "Processes Version 65 glider format",
        },
    ),
    "bin_width": options_t(
        1.0,
        {"Base", "MakeMissionProfile", "MakePlotMission", "Reprocess"},
        ("--bin_width",),
        float,
        {
            "help": "Width of bins",
        },
    ),
    "which_half": options_t(
        WhichHalf(3),
        {"Base", "MakeMissionProfile", "MakePlotMission", "Reprocess"},
        ("--which_half",),
        WhichHalf,
        {
            "help": "Which half of the profile to use - 1 down, 2 up, 3 both, 4 combine down and up",
        },
    ),
    "daemon": options_t(
        False,
        {"Base", "GliderEarlyGPS", "GliderTrack"},
        ("--daemon",),
        bool,
        {"help": "Launch conversion as a daemon process", "action": "store_true"},
    ),
    "queue_length": options_t(
        0,
        {"Base"},
        ("--queue_length",),
        int,
        {"help": "Length of processing queue from BaseRunner"},
    ),
    "csh_pid": options_t(
        0,
        {
            "GliderEarlyGPS",
        },
        ("--csh_pid",),
        int,
        {
            "help": "PID of the login shell",
        },
    ),
    "base_backup": options_t(
        False,
        {
            "Base",
            "GliderEarlyGPS",
        },
        ("--base_backup",),
        bool,
        {
            "help": "Are backup files created by Base.py or GliderEarlyGPS.py",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "glider_timeout_alert_threshold": options_t(
        3,
        {"Base", "DataFiles"},
        ("--glider_timeout_alert_threshold",),
        int,
        {
            "help": "Raise an alert only when a dive's log has more than this many "
            "of one kind of glider timeout ($WARN,<name> timeout - e.g. pressure, PPS) (fewer are still logged as a warning)",
            "range": [0, 1000000],
        },
    ),
    "fuel_gauge_alert_threshold": options_t(
        3,
        {"Base", "DataFiles"},
        ("--fuel_gauge_alert_threshold",),
        int,
        {
            "help": "Raise an alert only when a dive's log has more than this many "
            "missed fuel gauge reads from one logger ($WARN,H<logger> missed fuel gauge read) (fewer are still logged as a warning)",
            "range": [0, 1000000],
        },
    ),
    "ct_parse_errors_alert_threshold": options_t(
        3,
        {"Base", "DataFiles"},
        ("--ct_parse_errors_alert_threshold",),
        int,
        {
            "help": "Raise an alert only when a dive's log has more than this many "
            "CT parse errors ($WARN,N ct parse errors, summed) (fewer are still logged as a warning)",
            "range": [0, 1000000],
        },
    ),
    "tcm2mat_error_alert_threshold": options_t(
        3,
        {"Base", "DataFiles"},
        ("--tcm2mat_error_alert_threshold",),
        int,
        {
            "help": "Raise an alert only when a dive's log has more than this many "
            "compass calibration errors ($WARN,tcm2mat error) (fewer are still logged as a warning)",
            "range": [0, 1000000],
        },
    ),
    "timeout_alert_threshold": options_t(
        5,
        {"Base", "DataFiles"},
        ("--timeout_alert_threshold",),
        int,
        {
            "help": "Raise a TIMEOUT alert only when a sensor has more than this many timeouts "
            "in a data file or scicon cast (fewer are still logged as a warning)",
            "range": [0, 1000000],
        },
    ),
    "ignore_lock": options_t(
        False,
        {"Base", "BaseRunner", "GliderEarlyGPS"},
        ("--ignore_lock",),
        bool,
        {
            "help": "Ignore the lock file, if present",
            "action": "store_true",
        },
    ),
    "use_gsw": options_t(
        True,
        {"Base", "BasePlot", "FlightModelCLI", "MakeDiveProfiles", "Reprocess"},
        ("--use_gsw",),
        bool,
        {
            "help": "Uses the GSW toolbox for all oceanographic calculations.  False uses the seawater toolkit",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "divetarballs": options_t(
        0,
        {
            "Base",
        },
        ("--divetarballs",),
        int,
        {
            "help": "Creates per-dive tarballs of processed files - 0 don't create, -1 create, > create fragments of specified size",
        },
    ),
    "local": options_t(
        False,
        {
            "Base",
        },
        ("--local",),
        bool,
        {
            "help": "Performs no remote operations (no .urls, .pagers, .mailer, etc.)",
            "action": "store_true",
        },
    ),
    "clean": options_t(
        False,
        {
            "Base",
        },
        ("--clean",),
        bool,
        {
            "help": "Clean up (delete) intermediate files from working (mission) directory after processing.",
            "action": "store_true",
        },
    ),
    "reply_addr": options_t(
        "",
        {
            "Base",
            "BaseCtrlFiles",
            "BaseDotFiles",
            "BaseSMS",
            "BaseSMS_IMAP",
            "GliderEarlyGPS",
        },
        ("--reply_addr",),
        str,
        {
            "help": "Optional email address to be inserted into the reply to field email messages",
        },
    ),
    "domain_name": options_t(
        "",
        {
            "Base",
            "BaseCtrlFiles",
            "BaseDotFiles",
            "BaseSMS",
            "BaseSMS_IMAP",
            "GliderEarlyGPS",
        },
        ("--domain_name",),
        str,
        {
            "help": "Optional domain name to use for email messages",
        },
    ),
    "web_file_location": options_t(
        "",
        {"Base", "Reprocess", "MakeKML"},
        ("--web_file_location",),
        str,
        {
            "help": "Use --vis_base_url",
            "action": DeprecateAction,
        },
    ),
    "vis_base_url": options_t(
        "",
        {"Base", "Reprocess", "MakeKML", "BaseCtrlFiles", "CommLog", "GliderEarlyGPS"},
        ("--vis_base_url",),
        str,
        {
            "help": "Base URL of visualization server for building links in KML and notifications",
        },
    ),
    "notify_vis": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
            "BaseCtrlFiles",
            "CommLog",
            "GliderEarlyGPS",
            "BaseRunner",
            "BaseRunnerMulti",
        },
        ("--notify_vis",),
        bool,
        {
            "help": "Send notifications to vis",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    #
    "force": options_t(
        False,
        {
            "Base",
            "MakeDiveProfiles",
            "MakeMissionTimeSeries",
            "Reprocess",
        },
        ("--force",),
        bool,
        {
            "help": "Forces conversion of all dives",
            "action": "store_true",
        },
    ),
    "make_mission_profile": options_t(
        False,
        {
            "Base",
            "Reprocess",
        },
        ("--make_mission_profile",),
        bool,
        {
            "help": "Create mission profile output file",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "make_mission_timeseries": options_t(
        False,
        {"Base", "Reprocess"},
        ("--make_mission_timeseries",),
        bool,
        {
            "help": "Create mission timeseries output file",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "whole_mission_config": options_t(
        None,
        {
            "Base",
            "BaseParquet",
            "Reprocess",
            "MakeMissionTimeSeries",
            "MakeMissionProfile",
        },
        ("--whole_mission_config",),
        FullPathlib,
        {
            "help": "Configuration file for whole mission netCDF products",
            "action": FullPathlibAction,
        },
    ),
    "dump_whole_mission_config": options_t(
        False,
        {
            "Base",
            "BaseParquet",
            "Reprocess",
            "MakeMissionTimeSeries",
            "MakeMissionProfile",
        },
        ("--dump_whole_mission_config",),
        bool,
        {
            "help": "Dumps a sample configuration file for whole mission netCDF products and exits",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    # DOC Skips running the flight model system.  FMS is still consulted for flight
    # DOC values such as volmax hd_a, hd_b, hd_c etc. - if there is a previous previous estimates
    # DOC in flight, those are used - otherwise the system defaults are used.  Normally, this option
    # DOC is used when calling Reprocess.py or MakeDiveProfiles.py during post pocessing to regenerated
    # DOC netcdf files with already generated data in the flight directory
    "skip_flight_model": options_t(
        False,
        {"Base", "FlightModelCLI", "Reprocess"},
        ("--skip_flight_model",),
        bool,
        {
            "help": "Skip running flight model system (FMS) - honor all sg_calib_constants.m variables",
            "action": "store_true",
        },
    ),
    # DOC FMS is not consulted for flight variables.  The user must supply
    # DOC volmax, vbdbias, hd_a, hd_b, hd_c and optionally hd_s, rho0, abs_compress, therm_expan, temp_ref
    # DOC in sg_calib_constants.m.
    "ignore_flight_model": options_t(
        False,
        {
            "Base",
            "BasePlot",
            "FlightModelCLI",
            "MakeDiveProfiles",
            "MakeMissionProfile",
            "MakeMissionTimeSeries",
            "Reprocess",
            "BaseDB",
        },
        ("--ignore_flight_model",),
        bool,
        {
            "help": "Ignore values derived from FlightModel - honor all sg_calib_constants.m variables.  Setting this option implies --skip_flight_model",
            "action": "store_true",
        },
    ),
    # DOC Used in re-processing glider test missions for the purpose of generating a volmax compatible with previous
    # DOC regression scripts.
    "fm_isopycnal": options_t(
        False,
        {"Base", "Reprocess", "FlightModelCLI", "MakeDiveProfiles"},
        ("--fm_isopycnal",),
        bool,
        {
            "help": "Run flight model using potential density (instead of in-situ) and ignore compressibilty and thermal effects",
            "action": "store_true",
        },
    ),
    # DOC Moving the flight directory out of the way initiates a clean slate for subsequent processing
    "backup_flight": options_t(
        False,
        {"Base", "Reprocess"},
        ("--backup_flight",),
        bool,
        {
            "help": "Back up flight directory prior to run",
            "action": "store_true",
        },
    ),
    "fm_reprocess_dives": options_t(
        True,
        {"Base", "FlightModelCLI", "Reprocess"},
        ("--fm_reprocess_dives",),
        bool,
        {
            "help": "Allow FlightModel to reprocess dives when it calculates new parameters",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "fm_plot_engine": options_t(
        "plotly",
        {"Base", "FlightModelCLI", "Reprocess"},
        ("--fm_plot_engine",),
        str,
        {
            "help": "Plotting engine used for FlightModel calibration plots",
            "section": "plotting",
            "option_group": "plotting",
            "choices": ["matplotlib", "plotly"],
        },
    ),
    "replot": options_t(
        False,
        {"FlightModelCLI"},
        ("--replot",),
        bool,
        {
            "help": "Regenerate FlightModel plots from an existing flight/flight.pkl instead of running the flight model",
            "action": "store_true",
        },
    ),
    "skip_kml": options_t(
        False,
        {"Base", "Reprocess"},
        ("--skip_kml",),
        bool,
        {
            "help": "Skip generation of the KML output",
            "action": "store_true",
            "option_group": "kml generation",
        },
    ),
    #
    "reprocess_plots": options_t(
        False,
        {
            "Reprocess",
        },
        ("--reprocess_plots",),
        bool,
        {
            "help": "Force reprocessing of plots",
            "action": "store_true",
        },
    ),
    "reprocess_dive_extensions": options_t(
        True,
        {
            "Reprocess",
        },
        ("--reprocess_dive_extensions",),
        bool,
        {
            "help": "Run [dive] extensions during reprocessing",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "reprocess_mission_extensions": options_t(
        True,
        {
            "Reprocess",
        },
        ("--reprocess_mission_extensions",),
        bool,
        {
            "help": "Run [mission] (global) extensions during reprocessing",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    #
    "target_dir": options_t(
        "",
        {"MoveData"},
        ("--target_dir", "-t"),
        FullPathlib,
        {
            "help": "target directory, used by MoveData.py",
            "action": FullPathlibAction,
            "required": {
                "MoveData",
            },
        },
    ),
    # Used by a number of extensions when being run via the CLI
    "netcdf_filename": options_t(
        "",
        set(),
        ("netcdf_filename",),
        FullPathlib,
        {
            "help": "Name of netCDF file to process (only honored when --mission_dir is not specified)",
            "nargs": "?",
            "action": FullPathlibAction,
        },
    ),
    # Plotting related
    "plot_raw": options_t(
        False,
        {"Base", "BasePlot", "Reprocess"},
        ("--plot_raw",),
        bool,
        {
            "help": "Plot raw tmicl and pmar data,if available",
            "action": "store_true",
            "section": "plotting",
            "option_group": "plotting",
        },
    ),
    "save_svg": options_t(
        False,
        {
            "Base",
            "BasePlot",
            "Reprocess",
            "MakeMissionEngPlot",
            "FlightModelCLI",
        },
        ("--save_svg",),
        bool,
        {
            "help": "Save SVG versions of plots (matplotlib output only)",
            "section": "plotting",
            "action": "store_true",
            "option_group": "plotting",
        },
    ),
    "save_png": options_t(
        False,
        {
            "Base",
            "BasePlot",
            "Reprocess",
            "FlightModelCLI",
        },
        ("--save_png",),
        bool,
        {
            "help": "Save PNG versions of plots (plotly output only)",
            "section": "plotting",
            "action": argparse.BooleanOptionalAction,
            "option_group": "plotting",
        },
    ),
    "save_jpg": options_t(
        False,
        {"Base", "BasePlot", "Reprocess", "FlightModelCLI"},
        ("--save_jpg",),
        bool,
        {
            "help": "Save JPEG versions of plots (plotly output only)",
            "section": "plotting",
            "action": argparse.BooleanOptionalAction,
            "option_group": "plotting",
        },
    ),
    "save_webp": options_t(
        True,
        {"Base", "BasePlot", "Reprocess", "FlightModelCLI"},
        ("--save_webp",),
        bool,
        {
            "help": "Save  versions of plots (plotly output only)",
            "section": "plotting",
            "action": argparse.BooleanOptionalAction,
            "option_group": "plotting",
        },
    ),
    "thumbnail_webp": options_t(
        True,
        {"Base", "BasePlot", "Reprocess", "FlightModelCLI"},
        ("--thumbnail_webp",),
        bool,
        {
            "help": "Generates webp files of thumbnail size",
            "section": "plotting",
            "action": argparse.BooleanOptionalAction,
            "option_group": "plotting",
        },
    ),
    "thumbnail_engine": options_t(
        "matplotlib",
        {"Base", "BasePlot", "Reprocess", "FlightModelCLI"},
        ("--thumbnail_engine",),
        str,
        {
            "help": "Rendering engine used for thumbnail-size webp plots",
            "section": "plotting",
            "option_group": "plotting",
            "choices": ["matplotlib", "kaleido"],
        },
    ),
    "compress_div": options_t(
        True,
        {"Base", "BasePlot", "Reprocess", "FlightModelCLI"},
        ("--compress_div",),
        bool,
        {
            "help": "Save stand alone html files (plotly output only)",
            "section": "plotting",
            "action": argparse.BooleanOptionalAction,
            "option_group": "plotting",
        },
    ),
    "full_html": options_t(
        # "darwin" in sys.platform,
        False,
        {
            "Base",
            "BasePlot",
            "Reprocess",
            "FlightModelCLI",
        },
        ("--full_html",),
        bool,
        {
            "help": "Save stand alone html files (plotly output only)",
            "section": "plotting",
            "action": argparse.BooleanOptionalAction,
            "option_group": "plotting",
        },
    ),
    "plot_freeze_pt": options_t(
        False,
        {"Base", "BasePlot", "Reprocess"},
        ("--plot_freeze_pt",),
        bool,
        {
            "help": "Plot the freezing point in TS diagrams",
            "section": "plotting",
            "option_group": "plotting",
            "action": "store_true",
        },
    ),
    "plot_legato_use_glider_pressure": options_t(
        False,
        {"Base", "BasePlot", "Reprocess"},
        ("--plot_legato_use_glider_pressure",),
        bool,
        {
            "help": "Use glider pressure for legato debug plots",
            "section": "plotting",
            "action": "store_true",
            "option_group": "plotting",
        },
    ),
    "plot_directory": options_t(
        None,
        {
            "Base",
            "BaseDB",
            "BasePlot",
            "FlightModelCLI",
            "MakeMissionEngPlots",
            "Reprocess",
        },
        ("--plot_directory",),
        FullPathlib,
        {
            "help": "Override default plot directory location",
            "section": "plotting",
            "action": FullPathlibAction,
            "option_group": "plotting",
        },
    ),
    "pmar_logavg_max": options_t(
        1e2,
        {"Base", "BasePlot", "Reprocess"},
        ("--pmar_logavg_max",),
        float,
        {
            "help": "Maximum value for pmar logavg plots y-range",
            "section": "plotting",
            "range": [0.0, 1e10],
            "option_group": "plotting",
        },
    ),
    "pmar_logavg_min": options_t(
        1e-4,
        {"Base", "BasePlot", "Reprocess"},
        ("--pmar_logavg_min",),
        float,
        {
            "help": "Minimum value for pmar logavg plots y-range",
            "section": "plotting",
            "range": [0.0, 1e10],
            "option_group": "plotting",
        },
    ),
    # Core plotting routines
    # The default and the choices are every registered plot - filled in by BaseOptions, so that
    # importing BaseOpts doesn't import Plotting (and with it every plot module)
    "dive_plots": options_t(
        [],
        {
            "Base",
            "BaseDB",
            "BasePlot",
            "Reprocess",
        },
        ("--dive_plots",),
        str,
        {
            "help": "Which dive plots to produce",
            "nargs": "*",
            "section": "plotting",
            "option_group": "plotting",
        },
    ),
    "mission_plots": options_t(
        [],
        {"Base", "BaseDB", "BasePlot", "Reprocess"},
        ("--mission_plots",),
        str,
        {
            "help": "Which mission plots to produce",
            "nargs": "*",
            "section": "plotting",
            "option_group": "plotting",
        },
    ),
    "plot_types": options_t(
        [
            "dives",
            "mission",
        ],
        {"Base", "BasePlot", "Reprocess"},
        ("--plot_types",),
        str,
        {
            "help": "Which type of plots to generate",
            "option_group": "plotting",
            "section": "plotting",
            "nargs": "+",
            "choices": ["none", "dives", "mission"],
        },
    ),
    "mission_energy_reserve_percent": options_t(
        0.15,
        {"Base", "BaseDB", "BasePlot", "Reprocess"},
        ("--mission_energy_reserve_percent",),
        float,
        {
            "help": "For Mission Energy projection, what is the battery reserve",
            "option_group": "plotting",
        },
    ),
    "mission_energy_dives_back": options_t(
        10,
        {"Base", "BaseDB", "BasePlot", "Reprocess"},
        ("--mission_energy_dives_back",),
        int,
        {
            "help": "For Mission Energy projection, how many dives back to fit",
            "option_group": "plotting",
        },
    ),
    "mission_trends_dives_back": options_t(
        10,
        {"Base", "BaseDB", "BasePlot", "Reprocess"},
        ("--mission_trends_dives_back",),
        int,
        {
            "help": "For diagnostic change detectors (int P, volmax), ..., how many dives back to fit",
            "option_group": "plotting",
        },
    ),
    "plotting_use_parquet": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "BasePlot",
        },
        ("--plotting_use_parquet",),
        bool,
        {
            "help": "Use parquet files to generate plots",
            "section": "plotting",
            "action": argparse.BooleanOptionalAction,
            "option_group": "plotting",
        },
    ),
    "plot_mission_timeout": options_t(
        600,
        {
            "Base",
            "Reprocess",
            "BasePlot",
            "BaseDB",
        },
        ("--plot_mission_timeout",),
        int,
        {
            "option_group": "plotting",
            "section": "plotting",
            "help": "No longer used - static-image timeout protection was removed "
            "along with kaleido/Chrome server management",
            "action": DeprecateAction,
        },
    ),
    "plot_dive_timeout": options_t(
        120,
        {
            "Base",
            "Reprocess",
            "BasePlot",
            "BaseDB",
        },
        ("--plot_dive_timeout",),
        int,
        {
            "section": "plotting",
            "option_group": "plotting",
            "help": "No longer used - static-image timeout protection was removed "
            "along with kaleido/Chrome server management",
            "action": DeprecateAction,
        },
    ),
    # End plotting related
    # MakeKML related
    "skip_points": options_t(
        10,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--skip_points",),
        float,
        {
            "help": "Number of points to skip from gliders through the water track",
            "range": [0, 100],
            "section": "makekml",
            "option_group": "kml generation",
        },
    ),
    "color": options_t(
        "00ffff",
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--color",),
        str,
        {
            "help": "KML color string for color track",
            "section": "makekml",
            "option_group": "kml generation",
        },
    ),
    "targets": options_t(
        "all",
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--targets",),
        str,
        {
            "help": "What targets to plot",
            "choices": ["all", "current", "none", "hide_non_active"],
            "section": "makekml",
            "option_group": "kml generation",
        },
    ),
    "surface_track": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--surface_track",),
        bool,
        {
            "help": "Plot the gliders course as a surface track",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "subsurface_track": options_t(
        False,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--subsurface_track",),
        bool,
        {
            "help": "Plot the gliders course as a subsurface track",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "drift_track": options_t(
        True,
        {
            "Base",
            "MakeKML",
        },
        ("--drift_track",),
        bool,
        {
            "help": "Plot the gliders drift track",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "proposed_targets": options_t(
        False,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--proposed_targets",),
        bool,
        {
            "help": "Use the targets file instead of searching for the latest backup targets file",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "target_radius": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--target_radius",),
        bool,
        {
            "help": "Plot radius circle around targets",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "compress_output": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--compress_output",),
        bool,
        {
            "help": "Create KMZ output",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "use_inmemory": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--use_inmemory",),
        bool,
        {
            "help": "Use an inmemory file to build the KML output",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "plot_dives": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--plot_dives",),
        bool,
        {
            "help": "Plot data from per-dive netcdf files",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "simplified": options_t(
        False,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--simplified",),
        bool,
        {
            "help": "Produces a slightly simplified version of the dive track",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "use_glider_target": options_t(
        False,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--use_glider_target",),
        bool,
        {
            "help": "Use the glider's TGT_LAT/TGT_LON/TGT_RADIUS",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "add_kml": options_t(
        [],
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--add_kml",),
        str,
        {
            "help": "list of python module.func that provide additional KML",
            "nargs": "*",
            "section": "makekml",
            "option_group": "kml generation",
        },
    ),
    "merge_ssh": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--merge_ssh",),
        bool,
        {
            "help": "Merge in glider SSH kmz",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    "kml_use_parquet": options_t(
        True,
        {
            "Base",
            "Reprocess",
            "MakeKML",
        },
        ("--kml_use_parquet",),
        bool,
        {
            "help": "Use parquet files to generate kml",
            "section": "makekml",
            "action": argparse.BooleanOptionalAction,
            "option_group": "kml generation",
        },
    ),
    # End MakeKML
    # Start parquet
    "generate_parquet": options_t(
        True,
        {
            "Base",
            "Reprocess",
        },
        ("--generate_parquet",),
        bool,
        {
            "help": "Generate parquet files from per-dive netCDF files",
            "action": argparse.BooleanOptionalAction,
        },
    ),
    "parquet_directory": options_t(
        None,
        {
            "Base",
            "BaseParquet",
            "BasePlot",
            "MakeKML",
            "Reprocess",
        },
        ("--parquet_directory",),
        FullPathlib,
        {
            "help": "Override default parquet directory location",
            "action": FullPathlibAction,
        },
    ),
    # End parquet
    "network_log_decompressor": options_t(
        "",
        {
            "Base",
            "BaseNetwork",
            "NetworkWatch",
        },
        ("--network_log_decompressor",),
        FullPathlib,
        {
            "help": "Compressed logfile decompressor path",
            "section": "network",
            "action": FullPathlibAction,
        },
    ),
    "network_profile_decompressor": options_t(
        "",
        {
            "Base",
            "BaseNetwork",
        },
        ("--network_profile_decompressor",),
        FullPathlib,
        {
            "help": "Compressed ct profile decompressor path",
            "section": "network",
            "action": FullPathlibAction,
        },
    ),
    # Hook script timeouts
    "pre_login_timeout": options_t(
        3,
        {
            "GliderEarlyGPS",
        },
        ("--pre_login_timeout",),
        int,
        {
            "help": "Timeout in seconds for the .pre_login hook script",
        },
    ),
    "post_dive_timeout": options_t(
        120,
        {
            "Base",
        },
        ("--post_dive_timeout",),
        int,
        {
            "help": "Timeout in seconds for the .post_dive hook script",
        },
    ),
    "post_mission_timeout": options_t(
        360,
        {
            "Base",
        },
        ("--post_mission_timeout",),
        int,
        {
            "help": "Timeout in seconds for the .post_mission_hook script",
        },
    ),
    "logger_script_timeout": options_t(
        120,
        {
            "Base",
        },
        ("--logger_script_timeout",),
        int,
        {
            "help": "Timeout in seconds for each logger hook script",
        },
    ),
}

# Note: All option_group kwargs listed above must have an entry in this dictionary
option_group_description = {
    "required named arguments": None,
    "plotting": "Basestation plotting extension options",
    "kml generation": "Basestation KML extension options",
}


class CustomFormatter(
    argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter
):
    """Allow for multiple formatters for help."""


def _own(options_dict: dict[str, options_t], name: str, owned: set[str]) -> options_t:
    """This call's own copy of an option, made the first time the call changes it.

    options_dict is a shallow copy of global_options_dict (and of Plotting's and the
    extensions' options), so changing an option's group or required set in place would
    change it for every later BaseOptions in the process. The copy has its own group set
    and kwargs (with its own required set).

    Args:
        options_dict: This call's options (updated in place with the copy).
        name: The option to change.
        owned: Names already copied by this call (updated).

    Returns:
        The call's copy of the option.
    """
    if name not in owned:
        opt = options_dict[name]
        kwargs = dict(opt.kwargs)
        if isinstance(kwargs.get("required"), set):
            kwargs["required"] = set(kwargs["required"])
        options_dict[name] = dataclasses.replace(
            opt, group=set(opt.group) if opt.group is not None else None, kwargs=kwargs
        )
        owned.add(name)
    return options_dict[name]


class BaseOptions:
    """BaseOptions: for use by all basestation code and utilities.

    Defaults are trumped by options listed in configuration file;
    config file options are trumped by command-line arguments.
    """

    if TYPE_CHECKING:
        # Avoids  errors surrounding dynamically added attributes
        def __getattr__(self, name: str) -> Any: ...  # noqa: ANN401, D105 - every option is an attribute

        def __setattr__(self, name: str, value: Any) -> None: ...  # noqa: ANN401, D105

    def __init__(
        self,
        description: str,
        additional_arguments: dict[str, options_t] | None = None,
        cmdline_args: list[str] | None = None,
        add_to_arguments: list[str] | None = None,
        add_option_groups: dict[str, str] | None = None,
        calling_module: str | None = None,
        add_to_required: list[str] | None = None,
    ) -> None:
        """Parses the options: defaults, then the config file, then the command line.

        Args:
            description: The program's description, for --help.
            additional_arguments: Options specific to the calling module.
            cmdline_args: The command line (default sys.argv[1:]).
            add_to_arguments: Existing options the calling module uses (added to their .group).
            add_option_groups: New option groups and their descriptions.
            calling_module: The calling module's name (default: from the caller's file name).
            add_to_required: Options the calling module requires (they must also be in
                add_to_arguments).

        Raises:
            ValueError: add_to_arguments names an unknown option, or a config file value doesn't convert
                (to a boolean, a path or the option's type).
            RuntimeError: The config file can't be parsed.
            IndexError: A config file value is outside the option's range.
        """
        # This call's own copy - added groups mustn't outlive the call
        option_group_description = dict(globals()["option_group_description"])

        if cmdline_args is None:
            cmdline_args = sys.argv[1:]

        self._opts = None  # Retained for debugging
        self._ap = None  # Retailed for debugging

        self._subparsers = {}
        self._subparser = None

        if calling_module is None:
            calling_module = pathlib.Path(inspect.stack()[1].filename).stem

        options_dict = dict(global_options_dict)
        owned: set[str] = set()  # options this call has its own copy of (see _own)
        if additional_arguments is not None:
            # The caller's own options must not redefine a core one
            merge_options(options_dict, additional_arguments, calling_module)

        if add_to_arguments is not None:
            for add_arg in add_to_arguments:
                if add_arg not in options_dict:
                    raise ValueError(
                        f"{calling_module}: add_to_arguments names unknown option {add_arg}"
                    )
                if options_dict[add_arg].group is not None and (
                    group := _own(options_dict, add_arg, owned).group
                ) is not None:
                    group.add(calling_module)

        if add_to_required is not None:
            for add_arg in add_to_required:
                opt = _own(options_dict, add_arg, owned)
                if isinstance(opt.kwargs.get("required"), set):
                    opt.kwargs["required"].add(calling_module)
                else:
                    opt.kwargs["required"] = {calling_module}

        if add_option_groups is not None:
            option_group_description |= add_option_groups

        basestation_directory = pathlib.Path(__file__).parent

        self.basestation_directory = basestation_directory  # make avaiable
        # add path to load common basestation modules from subdirectories
        if str(basestation_directory) not in sys.path:
            sys.path.append(str(basestation_directory))

        # Update default config location
        options_dict["basestation_etc"] = dataclasses.replace(
            options_dict["basestation_etc"],
            **{
                "default_val": FullPathlib(self.basestation_directory / "etc"),
            },
        )

        # The plot registry is imported here, not at module level: importing it loads every plot
        # module, which import most of basestation - and much of that imports BaseOpts
        import Plotting

        # Every registered plot is a choice for, and the default of, --dive_plots/--mission_plots
        for plots_option, plot_funcs in (
            ("dive_plots", Plotting.dive_plot_funcs),
            ("mission_plots", Plotting.mission_plot_funcs),
        ):
            options_dict[plots_option] = dataclasses.replace(
                options_dict[plots_option],
                default_val=list(plot_funcs),
                kwargs={**options_dict[plots_option].kwargs, "choices": list(plot_funcs)},
            )

        # Anything added from the plot functions - before the extensions, so a conflict
        # between the two drops the extension's option, not the plot's
        merge_options(
            options_dict, Plotting.plotting_additional_arguments, "Plotting"
        )

        # TODO - add ext_add_to_required
        ext_add_to_arguments, ext_add_option_groups, ext_add_options = (
            find_additional_options(self.basestation_directory, cmdline_args)
        )
        add_extension_options(options_dict, ext_add_options, "extensions")
        option_group_description |= ext_add_option_groups
        for module, add_arg_list in ext_add_to_arguments.items():
            for add_arg in add_arg_list:
                if not isinstance(add_arg, str) or add_arg not in options_dict:
                    sys.stderr.write(
                        f"Extension {module}: add_to_arguments names unknown option {add_arg!r} - skipped\n"
                    )
                    continue
                if options_dict[add_arg].group is not None and (
                    group := _own(options_dict, add_arg, owned).group
                ) is not None:
                    group.add(module)

        if "--generate_sample_conf" in cmdline_args:
            # Generate a sample conf file and exit
            generate_sample_conf_file(options_dict, calling_module)
            sys.exit(0)

        # options_dict["group_etc"] = dataclasses.replace(
        #     options_dict["group_etc"],
        #     **{
        #         "default_val": FullPathTrailingSlash(
        #             os.path.join(self.basestation_directory, "etc")
        #         ),
        #     },
        # )

        cp_default = {}
        for k, v in options_dict.items():
            if v.group is None or calling_module in v.group:
                setattr(self, k, v.default_val)  # Set the default for the object
            # cp_default[k] = v.default_val
            cp_default[k] = None

        cp = configparser.RawConfigParser(cp_default)  # ty: ignore[invalid-argument-type] - None defaults work; typeshed says str

        ap = argparse.ArgumentParser(
            description=description, formatter_class=CustomFormatter
        )

        # Build up group dictionary
        option_group_set = set()
        for _, v in options_dict.items():
            if v.group is None or calling_module in v.group:
                if "option_group" in v.kwargs:
                    option_group_set.add(v.kwargs["option_group"])
                if (
                    "required" in v.kwargs
                    and isinstance(v.kwargs["required"], set)
                    and calling_module in v.kwargs["required"]
                ):
                    option_group_set.add("required named arguments")

        option_group_dict = {}
        for gg in option_group_set:
            option_group_dict[gg] = ap.add_argument_group(
                gg, option_group_description[gg]
            )

        # Loop over potential arguments and add what is approriate
        parser = None
        for k, v in options_dict.items():
            if v.group is None or calling_module in v.group:
                kwargs_tmp = copy.deepcopy(v.kwargs)

                if "subparsers" in kwargs_tmp:
                    parsers = []
                    if not self._subparser:
                        self._subparser = ap.add_subparsers(
                            help="sub-command help", dest="subparser_name"
                        )
                    for subparser in kwargs_tmp["subparsers"]:
                        if subparser not in self._subparsers:
                            self._subparsers[subparser] = self._subparser.add_parser(
                                subparser
                            )
                        parsers.append(self._subparsers[subparser])
                    del kwargs_tmp["subparsers"]
                else:
                    parsers = [ap]

                for parser in parsers:
                    kwargs = copy.deepcopy(kwargs_tmp)
                    if not (v.var_type == bool and "action" in v.kwargs):  # noqa: E721 This is a class, not instance compare
                        kwargs["type"] = v.var_type
                    if v.args and v.args[0].startswith("-"):
                        kwargs["dest"] = k
                    # GBS 2022/12/12 Added in the default value to the --help output would look
                    # appropriate.
                    #
                    # kwargs["default"] = None
                    kwargs["default"] = v.default_val
                    if "section" in kwargs:
                        del kwargs["section"]
                    if "required" in kwargs and isinstance(kwargs["required"], set):
                        kwargs["required"] = calling_module in kwargs["required"]
                    if (
                        "range" in kwargs
                        and isinstance(kwargs["range"], list)
                        and len(kwargs["range"]) == 2
                    ):
                        min_val = kwargs["range"][0]
                        max_val = kwargs["range"][1]
                        kwargs["action"] = generate_range_action(k, min_val, max_val)
                        del kwargs["range"]
                        kwargs["metavar"] = f"{{{min_val}..{max_val}}}"

                    arg_list = v.args
                    if "option_group" in kwargs:
                        og = kwargs["option_group"]
                        del kwargs["option_group"]
                        option_group_dict[og].add_argument(*arg_list, **kwargs)
                    elif "required" in kwargs and kwargs["required"]:
                        option_group_dict["required named arguments"].add_argument(
                            *arg_list, **kwargs
                        )
                    else:
                        parser.add_argument(*arg_list, **kwargs)
                    del kwargs

            if self._subparsers:
                sub_cmd_help_list = "sub-commands usage:\n"
                for _, sb in self._subparsers.items():
                    sub_cmd_help_list += f"  {sb.format_usage()[7:]}"
                ap.epilog = sub_cmd_help_list

        self._ap = ap

        mark_deprecated_help_strings(ap)

        self._opts = ap.parse_args(cmdline_args)

        if "subparser_name" in self._opts:
            self.subparser_name = self._opts.subparser_name

        # Change from previous - config file trumps command line
        # Two reasons:
        # 1) Change to display default values in the --help messages by setting the default value
        #    means there is now way to determine if a option was a default or explictly set.  Thus
        #    the config file values would be overridden in the event there was a non-None default value
        # 2) In practical terms, current useage is - set a master set of command line options for all gliders
        #    on a basestation, but customize with the config file in each glider directory.  Given the previous
        #    setup, this is not possible to override a global command line option.

        # Initialize the object with the results of the command line parse
        for opt in dir(self._opts):
            if opt in options_dict:
                setattr(self, opt, getattr(self._opts, opt))

        # Process the config file, updating the object
        if self._opts.config_file_name is not None:
            if not self._opts.config_file_name.exists():
                # setattr(self, "config_file_not_found", True)
                self.config_file_not_found = True
                # raise FileNotFoundError(
                #    f"Config file {self._opts.config_file_name} does not exist"
                # )
            try:
                cp.read(self._opts.config_file_name)
            except Exception as exc:
                raise RuntimeError(
                    f"ERROR parsing {self._opts.config_file_name}"
                ) from exc
            else:
                for k, v in options_dict.items():
                    if k == "config_file_name":
                        continue
                    if v.group is None or calling_module in v.group:
                        section_name = v.kwargs.get("section", "base")
                        # Only "not in the file" is skipped - a value that won't convert is an error, as
                        # for the other types below (it used to be dropped silently, keeping the default)
                        try:
                            value = cp.get(section_name, k)
                        except (configparser.NoSectionError, configparser.NoOptionError):
                            continue
                        if value is None:  # not in the file - cp_default gives every option None
                            continue
                        if v.var_type == bool:  # noqa: E721 This is a class, not instance compare
                            try:
                                value = cp.getboolean(section_name, k)
                            except ValueError as exc:
                                raise ValueError(
                                    f"Could not convert {k} from {self._opts.config_file_name} to boolean"
                                ) from exc
                        elif isinstance(v.default_val, list):
                            value = [x.strip() for x in value.split(",")]
                        elif v.var_type is FullPathlib:
                            try:
                                value = FullPathlib(value)
                            except (RuntimeError, OSError) as exc:  # e.g. ~nosuchuser
                                raise ValueError(
                                    f"Could not convert {k} from {self._opts.config_file_name} to a path"
                                ) from exc
                        if value is None:
                            continue
                        if isinstance(v.default_val, list):
                            # Code above has converted list types into an appropriate list
                            setattr(self, k, value)
                        else:
                            try:
                                val = v.var_type(value)
                            except ValueError as exc:
                                # raise f"Could not convert {k} from {self._opts.config_file_name} to requested type" from exc
                                raise ValueError(
                                    f"Could not convert {k} from {self._opts.config_file_name} to requested type"
                                ) from exc
                            else:
                                if (
                                    "range" in v.kwargs
                                    and isinstance(v.kwargs["range"], list)
                                    and len(v.kwargs["range"]) == 2
                                ):
                                    min_val = v.kwargs["range"][0]
                                    max_val = v.kwargs["range"][1]
                                    if not min_val <= val <= max_val:
                                        raise IndexError(
                                            f"{val} outside of range {min_val} {max_val}"
                                        )

                                setattr(self, k, val)

        # Check for deprecated options set in config
        for k, v in options_dict.items():
            if (
                hasattr(self, k)
                and "action" in v.kwargs
                and v.kwargs["action"] is DeprecateAction
                and getattr(self, k) != v.default_val
            ):
                if "help" in v.kwargs:
                    deprecated_options[v.args[0]] = v.kwargs["help"]
                else:
                    deprecated_options[v.args[0]] = "deprecated option"
        self.deprecated_options = deprecated_options
        # Update any options that affect other options
        if (
            hasattr(self, "ignore_flight_model")
            and hasattr(self, "skip_flight_model")
            and self.ignore_flight_model
        ):
            self.skip_flight_model = True

        self._expand_placeholders(options_dict, calling_module, ap)

        # One check for every module, whether --mission_dir came from the command line or the
        # config file (exits with usage, status 2, like any bad argument)
        if getattr(self, "mission_dir", None):
            problem = mission_dir_problem(pathlib.Path(self.mission_dir))
            if problem:
                ap.error(problem)

        # Previous version anything set on the command line or via default value trumps config file
        # for opt in dir(self._opts):
        #    if opt in options_dict.keys() and getattr(self._opts, opt) is not None:
        #        setattr(self, opt, getattr(self._opts, opt))

        # DEBUG - dump the objects contents
        # for opt in dir(self):
        #     if opt in options_dict.keys():
        #         value = getattr(self, opt)
        #         print(f"{opt}:{value}")


    def placeholder_values(self) -> dict[str, pathlib.Path | None]:
        """The values the path placeholders (PATH_PLACEHOLDERS) expand to.

        Returns:
            Placeholder name -> value; None for an option that isn't set (or isn't one of the caller's).
        """
        return {
            "basestation_dir": self.basestation_directory,
            "basestation_etc": getattr(self, "basestation_etc", None),
            "group_etc": getattr(self, "group_etc", None),
            "mission_dir": getattr(self, "mission_dir", None),
        }

    def _expand_placeholders(
        self, options_dict: dict[str, options_t], calling_module: str, ap: argparse.ArgumentParser
    ) -> None:
        """Expands the ${...} placeholders in the caller's path options.

        Runs after the command line and the config file are both read, so a placeholder
        takes its option's final value wherever either was set. A problem exits with
        usage, status 2, like any bad argument.

        Args:
            options_dict: The options.
            calling_module: The calling module (only its options are expanded).
            ap: The parser, for its error exit.
        """
        path_options: dict[str, pathlib.Path | list[pathlib.Path]] = {}
        for k, v in options_dict.items():
            if v.var_type is not FullPathlib or not (v.group is None or calling_module in v.group):
                continue
            value = getattr(self, k, None)
            if value is None:
                continue
            items = value if isinstance(value, list) else [value]
            if any(has_placeholder(x) for x in items):
                if k in NO_PLACEHOLDER_OPTIONS:
                    ap.error(f"{k} can't use a ${{...}} placeholder ({value})")
                path_options[k] = value

        values = self.placeholder_values()
        for k, value in path_options.items():
            items = value if isinstance(value, list) else [value]
            try:
                expanded = [_full_path(expand_path_placeholders(str(x), values)) for x in items]
            except (ValueError, RuntimeError, OSError) as exc:  # RuntimeError/OSError: e.g. ~nosuchuser
                ap.error(f"{k}: {exc}")
            setattr(self, k, expanded if isinstance(value, list) else expanded[0])


if __name__ == "__main__":
    return_val = 1


    try:
        additional_args = {
            # "netcdf_filename": options_t(
            #     None,
            #     ("BaseOpts",),
            #     ("netcdf_filename",),
            #     str,
            #     {
            #         "help": "Name of netCDF file to process (only used if --mission_dir is not specified)",
            #         "nargs": "?",
            #     },
            # ),
            "port": options_t(
                1234,
                {
                    "BaseOpts",
                },
                ("port",),
                int,
                {"help": "Network Port", "nargs": "?", "range": [0, 6000]},
            ),
        }
        base_opts = BaseOptions(
            "Basestation Options Test", additional_arguments=additional_args
        )
    except Exception:
        _, _, traceb = sys.exc_info()
        traceback.print_exc()
        pdb.post_mortem(traceb)
    else:
        print("Quiet value ", base_opts.quiet)
        print("Verbose value ", base_opts.verbose)
        # print("netcdf_filename ", base_opts.netcdf_filename)
        print("port", base_opts.port)
