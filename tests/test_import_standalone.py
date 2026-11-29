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

"""Every module imports on its own, first, in a fresh interpreter.

An import cycle only breaks when a module needs something from a half-loaded one while
loading - a `from X import y`, or module-level code using X - and which module is loaded
first decides whether that happens. The suite always loads modules in roughly the same
order, so a broken order (e.g. a tool run as `python CalibConst.py`) can hide; this tries
each one first.

Each chunk runs this file as a script in a fresh interpreter, which imports the heavy
third-party libraries once and then forks a child per module, so a child starts with no
basestation module loaded. (A fresh interpreter, not the pytest worker, because forking a
process with threads isn't safe.)
"""

import contextlib
import importlib
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Scripts that do their work on import (they read sys.argv)
SCRIPTS = {"mkpass", "smssign", "vishelp"}

# Imported once in the parent, so each child only pays for basestation's own modules
THIRD_PARTY = (
    "numpy", "scipy", "scipy.interpolate", "scipy.io", "scipy.signal", "pandas", "pyarrow",
    "netCDF4", "plotly", "plotly.graph_objects", "yaml", "pydantic", "zmq", "zmq.asyncio",
    "matplotlib", "seawater", "gsw", "xarray",
)  # fmt: skip

CHUNKS = 8


def modules() -> list[str]:
    """Every module, as it is imported: top level, Plotting.<name>, and Sensors/ and ssh/ by bare name."""
    names = [p.stem for p in sorted(ROOT.glob("*.py"))]
    names += ["Plotting"] + [f"Plotting.{p.stem}" for p in sorted((ROOT / "Plotting").glob("*.py")) if p.stem != "__init__"]
    for sub in ("Sensors", "ssh"):
        names += [p.stem for p in sorted((ROOT / sub).glob("*.py")) if p.stem != "__init__"]
    return [n for n in dict.fromkeys(names) if n not in SCRIPTS]


def _import_each(names: list[str]) -> list[str]:
    """Imports each module in a forked child of this process; returns "module: error" for each failure."""
    warnings.simplefilter("ignore")
    for name in THIRD_PARTY:
        # Not installed here? The children import it themselves (or fail on it)
        with contextlib.suppress(ImportError):
            importlib.import_module(name)
    failures = []
    for name in names:
        read_fd, write_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(read_fd)
            try:
                importlib.import_module(name)
                message = b""
            except BaseException as e:  # noqa: BLE001 - reporting whatever the import raised
                message = f"{type(e).__name__}: {e}".encode()[:1000]
            os.write(write_fd, message)
            os._exit(0)
        os.close(write_fd)
        message = os.read(read_fd, 2000).decode(errors="replace")
        os.close(read_fd)
        os.waitpid(pid, 0)
        if message:
            failures.append(f"{name}: {message}")
    return failures


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_each_module_imports_first(chunk: int) -> None:
    names = modules()[chunk::CHUNKS]
    # Without coverage (pytest-cov passes it on to subprocesses through these): the check only
    # imports, and tracing every child made it ~5x slower
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE_", "COVERAGE_"))}
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / d) for d in ("", "Sensors", "ssh"))
    result = subprocess.run(
        [sys.executable, __file__, *names], cwd=ROOT, env=env, capture_output=True, text=True, timeout=600
    )
    assert result.returncode == 0, result.stderr[-3000:]
    assert result.stdout == "", f"modules that don't import on their own:\n{result.stdout}"


def test_modules_found() -> None:
    names = modules()
    assert {"Base", "BaseOpts", "CalibConst", "QC", "Plotting", "Plotting.DiveCTD"} <= set(names)
    assert not SCRIPTS & set(names)


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / d) for d in ("", "Sensors", "ssh")]
    print("\n".join(_import_each(sys.argv[1:])), end="")
