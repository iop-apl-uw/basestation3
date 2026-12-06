# Coding Standards

The basestation targets Python 3.14. New and changed code follows the rules below; `ruff`, `ty` and
`pydoclint` enforce most of them, and CI runs all three on every push.

## Checking your changes

| Command          | What it checks                                                                 |
|------------------|--------------------------------------------------------------------------------|
| `make rufflint`  | ruff: style, imports, annotations (ANN), Google docstrings (D), pathlib (PTH)  |
| `make typecheck` | ty: type checking                                                              |
| `make doclint`   | pydoclint: docstring `Args:`/`Returns:`/`Raises:` match the signature and body |
| `make testcov`   | the full test suite, in parallel, with coverage                                |
| `make doc`       | builds the documentation site (the API reference comes from the docstrings)   |

The tool versions are pinned in `pyproject.toml` (and `uv.lock`), so everyone and CI get the same results.
Run the full suite before pushing; plain `make` runs it too.

## Type hints

- Every function, method and argument is annotated.
- Use the built-in collections (`list`, `dict`, `set`, `tuple`) and `|` for unions: `list[str] | None`,
  not `Optional[List[str]]`.
- Generics use PEP 695 syntax: `def first[T](items: list[T]) -> T:`, not `TypeVar("T")`.
- Annotations are evaluated lazily (Python 3.14), so `from __future__ import annotations` isn't used.
- When a type error can't be refactored away (dynamic code), silence that one rule with
  `# ty: ignore[rule-name]` - never a bare `# type: ignore`.

## Docstrings

Google style. Every public function has:

- a one-line summary;
- `Args:` for its parameters;
- `Returns:` (or `Yields:`) when it returns something;
- `Raises:` listing each exception a caller may need to handle, as `ExceptionType: when`. Leave the section
  out when the function raises nothing - no `Raises: None.`

Types go in the signature, not the docstring. A function that raises and catches its own exception (a
bail-out) marks it with `# noqa: DOC501,DOC503 - why` on the docstring's closing line rather than being
restructured for the linter.

## Paths

- Filesystem paths are `pathlib.Path`: join with `/`, check with `.exists()`/`.is_file()`/`.is_dir()`, read
  and write with `.read_text()`/`.write_text()`/`.read_bytes()`, and glob with `.glob()`/`.rglob()`.
  No `os.path`, string concatenation, or raw strings to `os.system`/`shutil`.
- Where a third-party API needs a `str`, convert at the call with `str(path)` and a short comment.
- **Exception - glider file names** (FileMgr, Base, Sensors): names are `str`, locations are `Path`. Code
  that builds one name from another (`.1a.`, `.b.`, `.PARTIAL.n`, `root + ".1a" + ext`) stays string
  work (`os.path.splitext` with `# noqa: PTH122`): those names are compared with other names, and going
  through `Path` normalizes them (`./x`, `a//b`).

## Times

Glider and comm.log times are UTC, and the code converts them without depending on the process time zone (the
programs don't set `TZ`): `calendar.timegm` (not `time.mktime`), `time.gmtime` (not `time.localtime`), and
tz-aware `datetime`s (`datetime.fromtimestamp(t, tz=UTC)`, `.replace(tzinfo=UTC)`). ruff enforces this (`TID251`
banned local-time calls, `DTZ` naive datetimes); a deliberate local time - shown to a person in their own zone -
takes a `noqa` with the reason. The test suite runs in a non-UTC zone (tests/conftest.py), so a local-time
conversion fails a test.

## Values not yet set

For attributes and module globals that start out without a value:

1. **Empty container** (`[]`, `{}`) when empty means the same as unset, so processing falls through.
   Prefer this for collections. Never use `0` or `0.0` as "unset" for numbers or times - they silently
   take wrong branches.
2. Otherwise **`x: T | None = None`**, with a real check at each use. Don't hide it with a bare `x: T` or
   `x: T = None  # ty: ignore`.

A missing value is handled by logging and returning where the caller can carry on; otherwise raise an
error that names the variable. Don't use a bare `assert` - `python -O` strips it.

ty only makes each use say what happens if the value is missing - it doesn't catch a use before it's set.
One guard covers the rest of a function, except inner functions and lambdas; `None in (a, b)` doesn't
narrow either value.

Values assigned at import (`set_globals()`), and required fields of dataclasses, `NamedTuple`s and
`TypedDict`s, aren't "not yet set" and stay as they are. Building an object whole is better still, but
that's a refactor of its own.

## Functions returning a collection

- Return **`None`** when the result means failure and the caller has to stop - the type checker then
  makes every caller handle it. Also `None` when empty is a valid, different answer (a file with nothing in
  it, nothing active).
- Return **empty** when the caller just loops over the result, so processing falls through.

## Logging

Code run by `Base.py` and `GliderEarlyGPS.py` reports through the `log_*` functions (`log_info`,
`log_warning`, `log_error`, ...), never `print` - each line then carries `File.py(line)`. Command-line
tools may print, but `log_*` is preferred.

## Tests

- pytest with pytest-cov; new behavior comes with a test, and a bug fix with a regression test.
- Tests build their mission directory under pytest's `tmp_path` (`tmp_path / "mission_dir"`), never
  inside `testdata/<fixture>/` - fixtures are shared and the suite runs in parallel, so another worker
  could wipe it mid-test. Never commit a `testdata/*/mission_dir/` left over from older runs - it's a
  build artifact, not fixture source.
- Glider upload file names follow `aaddddxy.x[cc]` (see `FileMgr.py`): `aa` the logger prefix (`sg` main
  controller, `sc` scicon, `pc` payload controller, ...), `dddd` the dive number, `x` a type/profile code,
  `y` a compression/structure code, and `cc` a 2-digit **hex** fragment counter (`.x00`, `.x01`, ...).
  Files copied straight from the SD card, or from the pre-launch selftest, have a bare `.x`.
- A fixture that runs `Base.main` needs only `comm.log`, `sg_calib_constants.m` and the raw upload files
  (`*.x` and `*.x[0-9a-fA-F][0-9a-fA-F]`) for the dives under test. Leave out the `.1a.`/`.b.` variants -
  they're retry copies of the plain fragments - and everything `Base.py` regenerates (`.r`, `.log`,
  `.eng`, `.dat`, `.asc`, `.nc`, per-sensor files). Before committing a new or trimmed fixture, run the
  pipeline on it and check the output is unchanged (same netCDF variables and values, same plot data).

## Files not held to these standards

These files are exempt. **`pyproject.toml` is the authoritative list** - it keeps three matching lists,
which must be kept in step: `[tool.ruff.lint.per-file-ignores]`, `[tool.ty.src] exclude` and
`[tool.pydoclint] exclude`. As of 3.0.9:

- **Maintained by others** (mostly the vis web interface and its helpers) - no ANN, D or PTH checks, and
  not type-checked or doc-linted: `vis.py`, `summary.py`, `SelftestHTML.py`, `parms.py`, `visauth.py`,
  `pilot.py`, `validate.py`, `LogHTML.py`, `capture.py`, `sandwell.py`, `vishelp.py`, `BaseDB.py`,
  `RegressVBD.py`, `parmdata.py`, `scicon.py`, `bathymap.py`, `compare.py`, `rafos.py`, `smssign.py` and
  `Plotting/DiveVertVelocityNew.py`. Changes to these follow their maintainers' style.
- **Their own packages or scripts** (separate passes, not yet done) - no ANN, D or PTH: `ctd_sampling/`,
  `testlong/`, `jail/`.
- **Other repositories:** `Plotting/local/` (site plots) and adcp's basestation extensions follow the same
  standards but live in their own repositories, so these lists and the `make` targets don't cover them.
- **Tests** (`tests/`) don't need docstrings (no D); everything else applies.
- **`Ver65.py`** keeps its `os.path`/`glob` (PTH) until its conversion code gets tests.

A new file is checked automatically - the lists only exclude.
