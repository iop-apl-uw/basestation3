# For source checking and testing

all: rufflint typecheck testcov

rufflint:
	uv run ruff check .

# pydoclint (docstring Args/Returns/Raises - what ruff's D rules don't check); settings and exclude in pyproject.toml
doclint:
	uv run pydoclint --config pyproject.toml --quiet *.py Plotting Sensors tools ssh mkdocs

# To turn on checks for pathlib - add --select PTH to the above
rufflintpath:
	uv run ruff --select PTH
# Not yet
#rufffmt:
#	uv run ruff check --select I --fix .
#	uv run ruff format .

typecheck:
	uv run ty check --output-format github 2>/dev/null

# Tests run in parallel across all cores (pytest-xdist). --dist worksteal lets
# idle workers take queued tests from busy ones, so the few very slow tests
# (test_FlightModelCLI.py's ~70-110s each) don't all end up queued behind each
# other on one worker, as they did with --dist load. Tests must build their
# mission_dir under tmp_path (see .claude/CLAUDE.md) for this to be safe.
PYTEST_PARALLEL = -n auto --dist worksteal

test:
	uv run pytest -rsx $(PYTEST_PARALLEL) tests/

# Serial run - for debugging ordering/state issues, or comparing with parallel
test-serial:
	uv run pytest -rsx tests/

# --pdb needs a single process
testpdb:
	uv run pytest --pdb -rsx tests/

testcov:
	uv run pytest -rsx $(PYTEST_PARALLEL) --cov --cov-report term-missing tests/

testhtml:
	uv run pytest -rsx $(PYTEST_PARALLEL) --cov --cov-report html tests/

# Slow, Docker-based validation of the Dockerfile and install/ scripts.
# Not part of the normal check-in/CI pipeline - run manually.
test-long:
	-uv run pytest -rsx testlong/

# Starts a throwaway Docker container pre-staged through Readme.md's
# "Basestation source" section, for live-demoing the "## Installation"
# steps (uv/venv/Chromium) by hand over SSH. Not part of CI - see demo/Readme.md.
demo-start:
	demo/start_demo_container.sh

demo-stop:
	demo/stop_demo_container.sh

# Runs github workflow locally
# Requires act tool to be installed.  Act requires docker to be installed.

# For MacOS
# brew install act
# Note: --container-architecture is for ARM mac
# Plotly6/kaleido1.0 - need to change to amd64 and run container under rosetta because there
# is no good way to get a ARM64 chrome/chromium browswer install on a ARM64 runner container
act:
	act -j check --container-daemon-socket -  --container-architecture linux/aarch64 push

# For Ubuntu:
# curl https://raw.githubusercontent.com/nektos/act/master/install.sh | sudo bash
# The following is also needed:
#
# sudo chown $USER:docker /var/run/docker.sock
#
# Assuming the docker post-install script has been run
# Obviously, this needs to be set after every reboot/restart of docker
actlinux:
	act -j check --container-daemon-socket -  push


# Documentation site: mkdocs/gen_pages.py writes the pages into docs_build/, then Zensical builds site/.
# doc-serve watches docs_build/ only - rerun gen_pages.py (or make doc) after editing docs/ or the Readme.
doc:
	uv run python mkdocs/gen_pages.py
	uv run zensical build

doc-serve:
	uv run python mkdocs/gen_pages.py
	uv run zensical serve
