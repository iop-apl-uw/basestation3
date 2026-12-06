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

"""Validates install/lib_install.sh's patch_pam_login on each Ubuntu release.

Runs only the PAM step (not the whole install) in a bare container of each
release, against that release's own /etc/pam.d files. From systemd 258
(Ubuntu 26.04) pam_systemd writes an OSC 3008 escape sequence to the terminal
at login, which breaks the glider's login handshake - see Readme.md's PAM
section.
"""

from pathlib import Path

import dockerutils
import pytest

PATCH_CMD = "source /src/install/lib_install.sh && patch_pam_login"


def _active_lines(container_id: str, path: str) -> str:
    """Returns the lines of a file in the container that aren't comments or blank.

    Args:
        container_id: Container to read from.
        path: File path inside the container.

    Returns:
        The active lines, newline-joined.
    """
    result = dockerutils.exec_in(container_id, ["grep", "-vE", r"^[[:space:]]*(#|$)", path])
    return result.stdout


@pytest.mark.parametrize("image", ["ubuntu:22.04", "ubuntu:24.04", "ubuntu:26.04"])
def test_patch_pam_login(docker_available: None, repo_root: Path, image: str) -> None:
    """patch_pam_login removes the session modules that write to the glider, and is idempotent.

    Args:
        docker_available: Ensures Docker is usable before starting.
        repo_root: Host repo path, bind-mounted read-only into the container.
        image: Ubuntu image to run the PAM step in.

    Raises:
        AssertionError: If the step fails, leaves pam_motd/pam_lastlog/pam_systemd
            or the common-session include active, drops common-session's other
            session modules, or changes the file on a second run.
    """
    container_id = dockerutils.start_detached(image, {str(repo_root): "/src"})
    try:
        # Bare images leave out libpam-systemd; a server has it, and its
        # pam-auth-update profile is what puts pam_systemd in common-session
        install = dockerutils.exec_in(
            container_id,
            [
                "bash",
                "-c",
                "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libpam-systemd",
            ],
        )
        assert install.returncode == 0, install.stdout + install.stderr
        common_session = _active_lines(container_id, "/etc/pam.d/common-session")
        assert "pam_systemd.so" in common_session, "image has no pam_systemd - nothing to test"

        first = dockerutils.exec_in(container_id, ["bash", "-c", PATCH_CMD])
        assert first.returncode == 0, first.stdout + first.stderr
        active = _active_lines(container_id, "/etc/pam.d/login")
        for module in ("pam_motd.so", "pam_lastlog.so", "pam_systemd.so", "@include common-session"):
            assert module not in active, f"{module} still active in /etc/pam.d/login:\n{active}"
        for line in common_session.splitlines():
            if "pam_systemd.so" not in line:
                assert line in active, f"common-session line {line!r} missing:\n{active}"

        second = dockerutils.exec_in(container_id, ["bash", "-c", PATCH_CMD])
        assert second.returncode == 0, second.stdout + second.stderr
        assert "already up to date" in second.stderr, second.stderr
    finally:
        dockerutils.stop(container_id)
