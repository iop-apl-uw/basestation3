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


"""Package setup for plotting routines."""

import annotationlib
import collections.abc
import importlib.util
import inspect
import pathlib
import sys
import typing

from BaseLog import log_error
from BaseOptsType import merge_options, options_t

# Avoid circular input for type checking
if typing.TYPE_CHECKING:
    import sqlite3

    import plotly.graph_objects
    import scipy

    import BaseOpts



class PlotFunc(typing.Protocol):
    """A plotting function: named (the registries are keyed by name), returning (figures, output files)."""

    __name__: str
    __module__: str

    def __call__(
        self,
        *args: typing.Any,  # noqa: ANN401 - any plot signature; plotdivesingle/plotmissionsingle check it
        **kwargs: typing.Any,  # noqa: ANN401
    ) -> tuple[list, list[pathlib.Path]]:
        """Makes the plot.

        Args:
            *args: The plot's positional arguments (plot_dive_single's or plot_mission_single's).
            **kwargs: The plot's keyword arguments.

        Returns:
            (figures, output files).
        """
        ...


dive_plot_funcs: dict[str, PlotFunc] = {}
mission_plot_funcs: dict[str, PlotFunc] = {}
plotting_additional_arguments: dict[str, options_t] = {}


# pylint: disable=unused-argument
def plot_dive_single(
    base_opts: BaseOpts.BaseOptions,
    dive_nc_file_name: scipy.io._netcdf.netcdf_file,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Signature for per-dive plotting routines.

    Args:
        base_opts: Options object.
        dive_nc_file_name: The dive's netCDF file, open.
        generate_plots: Make the figures (else just any side outputs).
        dbcon: The mission database, if open.

    Returns:
        (figures, output files written).
    """
    return ([], [])


# pylint: disable=unused-argument
def plot_mission_single(
    base_opts: BaseOpts.BaseOptions,
    mission_str: str,
    dive: int | None = None,
    generate_plots: bool = True,
    dbcon: sqlite3.Connection | None = None,
) -> tuple[list[plotly.graph_objects.Figure], list[pathlib.Path]]:
    """Signature for whole mission plotting routines.

    Args:
        base_opts: Options object.
        mission_str: The mission title, for the plot titles.
        dive: The dive to plot up to; None for all of them.
        generate_plots: Make the figures (else just any side outputs).
        dbcon: The mission database, if open.

    Returns:
        (figures, output files written).
    """
    return ([], [])


# Annotations as written (strings): the types are only imported for type checking, so evaluating them
# would fail (compare_sigs doesn't compare them)
plot_dive_sig = inspect.signature(plot_dive_single, annotation_format=annotationlib.Format.STRING)
plot_mission_sig = inspect.signature(plot_mission_single, annotation_format=annotationlib.Format.STRING)


def compare_sigs(sig_a: inspect.Signature, sig_b: inspect.Signature) -> bool:
    """Compares a plotting routine's signature with the one BasePlot calls.

    The parameters must match in number, kind and default. Those with a default are
    passed by keyword (BasePlot), so their names must match too; the others are
    positional and can be named anything. Annotations aren't compared - they
    document the parameters, and comparing their text unregistered a plot
    whenever one was corrected (mission_str: list -> str).

    Args:
        sig_a: The reference signature (plot_dive_single or plot_mission_single).
        sig_b: The plotting routine's signature.

    Returns:
        Whether the plotting routine can be called as BasePlot calls it.
    """
    params_a = list(sig_a.parameters.values())
    params_b = list(sig_b.parameters.values())
    if len(params_a) != len(params_b):
        return False

    for p_a, p_b in zip(params_a, params_b, strict=True):
        if p_a.kind != p_b.kind or p_a.default != p_b.default:
            return False
        if p_a.default is not inspect.Parameter.empty and p_a.name != p_b.name:
            return False
    return True


def add_arguments[F: PlotFunc](
    _func: F | None = None, *, additional_arguments: dict[str, options_t] | None = None
) -> F | collections.abc.Callable[[F], F]:
    """Specifies any additional arguments to be added to BaseOpts.

    Args:
        _func: the decorated function, when used without arguments
        additional_arguments: dict of option name to options_t

    The decorator raises (via merge_options, at import) TypeError if additional_arguments isn't a dict
    of name to options_t, and ValueError if an option conflicts with one another plot already defined.

    Returns:
        The decorator, or the decorated function.
    """

    def add_arguments_dec(
        func: F, additional_arguments: dict[str, options_t] | None = additional_arguments
    ) -> F:
        # A bad definition is a coding error in the plot - raise at import, so it shows in
        # the tests, not when an option silently replaces another
        if additional_arguments is not None:
            merge_options(
                plotting_additional_arguments,
                additional_arguments,
                f"{func.__module__}.{func.__name__}",
            )
        # Pass the function through - without this the decorated name was bound to
        # None (only the dive_plot_funcs/mission_plot_funcs registries had it)
        return func

    if _func is None:
        return add_arguments_dec
    else:
        return add_arguments_dec(_func, additional_arguments=None)


def plotdivesingle[F: PlotFunc](func: F) -> F:
    """Registers a per-dive plotting function.

    Args:
        func: The plotting function; it must match plot_dive_single()'s signature.

    Returns:
        func.
    """
    sig = inspect.signature(func, annotation_format=annotationlib.Format.STRING)
    if compare_sigs(plot_dive_sig, sig):
        # print(f"Addiing {func.__name__}")
        dive_plot_funcs[func.__name__] = func
    else:
        log_error(f"{func.__module__}.{func.__name__} does not match the plotting signature - not registered")
    return func


def plotmissionsingle[F: PlotFunc](func: F) -> F:
    """Registers a whole mission plotting function.

    Args:
        func: The plotting function; it must match plot_mission_single()'s signature.

    Returns:
        func.
    """
    sig = inspect.signature(func, annotation_format=annotationlib.Format.STRING)
    if compare_sigs(plot_mission_sig, sig):
        # print(f"Addiing {func.__name__}")
        mission_plot_funcs[func.__name__] = func
    else:
        log_error(f"{func.__module__}.{func.__name__} does not match the plotting signature - not registered")
    return func


from . import (  # noqa : E402, F401, I001
    # Per-dive plotting routines
    DiveCoda,
    DiveCompassCompare,
    DiveCTD,
    DiveCTDCorrections,
    DiveCTW,
    # DiveCOG # deprecated in favor of the COG trace on the CTW plot
    DiveLegatoData,
    DiveLegatoPressure,
    DiveMagCal,
    DiveOCR504i,
    DiveOptode,
    DivePitchRoll,
    DivePlot,
    DivePMAR,
    DiveQSP2150,
    DiveSBE43,
    DiveTMICL,
    DiveTridente,
    DiveTS,
    # DiveVertVelocity    # deprecated in favor of the DiveVertVelocityNew
    DiveVertVelocityNew,
    DiveWetlabs,
    DiveWkbSchedule,
    DiveScience,
    # Whole mission plotting routines
    MissionCallStats,
    MissionCommLog,
    MissionDepthAngle,
    MissionDisk,
    MissionEnergy,
    MissionIntSensors,
    MissionMap,
    MissionMotors,
    MissionPMAR,
    MissionProfiles,
    MissionVolume,
)

# Load any other plotting routines located in the local directory
# Note: symlinks to other modules will be followed
l_dir = pathlib.Path(__file__).parent.joinpath("local")
if l_dir.exists() and l_dir.is_dir():
    for l_file in l_dir.iterdir():
        if l_file.suffix == ".py":  # noqa: SIM102
            if l_file.stem not in sys.modules:
                spec = importlib.util.spec_from_file_location(l_file.stem, l_file)
                if spec is None or spec.loader is None:
                    log_error(f"Unable to generate spec from location {l_file.stem}, {l_file}")
                    continue
                mod = importlib.util.module_from_spec(spec)
                if mod is None:
                    log_error(f"Unable to generate mod from spec {spec}")
                    continue
                sys.modules[l_file.stem] = mod
                spec.loader.exec_module(mod)
