#! /usr/bin/env python
# -*- python-fmt -*-
## Copyright (c) 2023, 2025  University of Washington.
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

import argparse
import glob
import os
import pathlib
import shutil
import subprocess
import sys

# pip install pylddwrap
import lddwrap

# Needs to be run as root to create jails

# Note: this script does not setup glider accounts (passwd, shadow, group and shadow group)
# See ReadMe.md for those instructions


# Copied whole into the jail. /etc/pam.d first: a missing optional tree must not stop it.
TREE_COPY = ("/etc/pam.d",)

# Terminal definitions, so the jail's tcsh finds the "dumb" terminal and stays quiet. Each that exists is
# copied to the same path in the jail - where the jail's libtinfo looks. Ubuntu 26.04 has only /etc/terminfo
# and /usr/share/terminfo (no /lib/terminfo, which older releases used).
TERMINFO_DIRS = ("/etc/terminfo", "/lib/terminfo", "/usr/share/terminfo")


def copy_trees(jail_root, f_create, trees=TREE_COPY, terminfo_dirs=TERMINFO_DIRS):
    """Copies the whole trees, then the terminfo directories that exist, into the jail.

    Args:
        jail_root: The jail's root directory (a pathlib.Path).
        f_create: Copy (True) or only print what would be copied (False).
        trees: Directories that must exist and are copied whole.
        terminfo_dirs: Terminal definition directories; the missing ones are skipped.

    Raises:
        FileNotFoundError: None of terminfo_dirs exists, or one of trees doesn't.
    """
    present = [d for d in terminfo_dirs if pathlib.Path(d).is_dir()]
    for missing in sorted(set(terminfo_dirs) - set(present)):
        print(f"{missing} not on this system - skipping")
    if not present:
        raise FileNotFoundError(f"No terminfo directory found (looked for {', '.join(terminfo_dirs)})")

    for tree in (*trees, *present):
        tgt_tree = jail_root.joinpath(str(tree)[1:])
        print(tree, tgt_tree)
        if f_create:
            shutil.copytree(tree, tgt_tree, dirs_exist_ok=True)


def _install(src, tgt):
    """Copies src to tgt. A regular file is replaced by a rename, not rewritten in place.

    A library rewritten in place under a process that has it mapped (a glider's tcsh, mid-call) can crash
    that process; the rename leaves the old file to running processes. A symlink in the jail is written
    through, as before.
    """
    if tgt.is_symlink() or not tgt.exists():
        shutil.copy2(src, tgt)
        return
    tmp = tgt.with_name(f".{tgt.name}.create_jail")
    shutil.copy2(src, tmp)
    stat_info = os.stat(tgt)
    os.chown(tmp, stat_info.st_uid, stat_info.st_gid)
    os.replace(tmp, tgt)


def lib_twin(jail_root, path):
    """The same file in the jail's other library directory: /lib/... <-> /usr/lib/....

    Since usrmerge the host's /lib is a link to /usr/lib, and ldd names a library by either path (Ubuntu
    26.04: /usr/lib). A jail built before then has a real /lib directory, searched first, so an older copy
    there would shadow the one just copied to /usr/lib (2026-12-08 iopbase3: tcsh "GLIBC_2.42 not found").

    Args:
        jail_root: The jail's root directory (a pathlib.Path).
        path: The host path being copied (a pathlib.Path).

    Returns:
        The twin path in the jail, or None if path isn't under /lib or /usr/lib.
    """
    parts = path.parts
    if parts[1:2] == ("lib",):
        return jail_root.joinpath("usr", *parts[1:])
    if parts[1:3] == ("usr", "lib"):
        return jail_root.joinpath(*parts[2:])
    return None


def copy_file(jail_root, src, f_create):
    """Copies one host file into the jail - and over a same-named copy in the other library directory.

    Args:
        jail_root: The jail's root directory (a pathlib.Path).
        src: The host file (a pathlib.Path).
        f_create: Copy (True) or only print what would be copied (False).
    """
    tgt = jail_root.joinpath(str(src)[1:])
    print(src, tgt)
    if f_create:
        _install(src, tgt)
    twin = lib_twin(jail_root, src)
    # Only a real file of its own: a link, or the same file (the jail's /lib a link to usr/lib), is left alone
    if twin is None or twin.is_symlink() or not twin.is_file():
        return
    if tgt.exists() and twin.samefile(tgt):
        return
    print(src, twin, "(other library directory)")
    if f_create:
        _install(src, twin)


def check_jail(jail_root, binaries, loader):
    """Checks, inside the jail, that each binary finds its libraries and that the glider shell runs.

    Runs as root (chroot): the jail's own loader lists each binary's libraries as it would resolve them in
    the jail, then tcsh is started there. A library missing or too old (2026-12-08 iopbase3: "version
    GLIBC_2.42 not found") fails here instead of at the next glider login.

    Args:
        jail_root: The jail's root directory (a pathlib.Path).
        binaries: Paths in the jail of the binaries to check (e.g. "/usr/bin/tcsh").
        loader: Path in the jail of the dynamic loader (e.g. "/lib/ld-linux-aarch64.so.1").

    Returns:
        A description of each failed check; empty if all passed.
    """
    failures = []
    for binary in binaries:
        result = subprocess.run(
            ["chroot", str(jail_root), loader, "--list", binary], capture_output=True, text=True, check=False
        )
        output = (result.stdout + result.stderr).strip()
        if result.returncode != 0 or "not found" in output:
            failures.append(f"{binary}: libraries don't resolve in the jail (exit {result.returncode}):\n{output}")
    result = subprocess.run(
        ["chroot", str(jail_root), "/usr/bin/tcsh", "-c", "echo ok"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0 or result.stdout.strip() != "ok":
        failures.append(
            f"/usr/bin/tcsh doesn't run in the jail (exit {result.returncode}):\n{(result.stdout + result.stderr).strip()}"
        )
    if failures:
        print(f"JAIL CHECK FAILED for {jail_root} - glider logins will fail:")
        for failure in failures:
            print(f"  {failure}")
    else:
        print(f"Jail check passed for {jail_root}: {len(binaries)} binaries resolve their libraries, tcsh runs")
    return failures


class FullPaths(argparse.Action):
    """Expand user- and relative-paths"""

    def __call__(self, parser, namespace, values, option_string=None):
        if values is not None:
            setattr(namespace, self.dest, os.path.abspath(os.path.expanduser(values)))
        else:
            setattr(namespace, self.dest, values)


def mk_jail(
    jail_root_name, glider_home_dir, glider_home_dir_target, f_create, f_update
):
    """Creates or updates the jail.

    Returns:
        (binaries, loader): the dynamically linked binaries copied in and the loader they use, for
        check_jail; loader is None if none was found.
    """
    if f_update:
        f_create = True

    jail_root = pathlib.Path(jail_root_name)

    arch_lib_dir = f"{os.uname().machine}-linux-gnu"

    ddirs = [
        "/bin",
        "/dev",
        "/etc",
        "/home",
        "/lib",
        f"/lib/{arch_lib_dir}",
        f"/lib/{arch_lib_dir}/security",
        "/usr",
        "/usr/bin",
        "/usr/local",
        "/usr/local/bin",
        "/var",
        "/var/log",
        # "/etc/pam.d",
        "/usr/local/basestation",
        "/usr/local/basestation3",
    ]
    dirs = []
    for dd in ddirs:
        dirs.append(pathlib.Path(dd))

    files_to_copy = set()
    seaglider_files = (
        "/usr/bin/tcsh",
        # Start glider_login/glider_logout
        "/usr/bin/rm",
        "/usr/bin/touch",
        "/usr/bin/date",
        "/usr/bin/printf",
        "/usr/bin/pwd",
        "/usr/bin/sleep",
        # End glider_login/glider_logout
        "/usr/local/bin/rawrcv",
        "/usr/local/bin/rawrcv2",
        "/usr/local/bin/rawrcvb",
        "/usr/local/bin/rawsend",
        # For coompressed log and profile for pilot jail
        # "/usr/local/bin/x3decode",
        # "/usr/local/bin/log",
        "/usr/local/bin/lsx",
        "/usr/local/bin/lrx",
        "/usr/local/bin/lsb",
        "/usr/local/bin/lrb",
        "/usr/bin/cat",
    )

    script_files = [
        "/usr/local/basestation3/glider_login",
        "/usr/local/basestation3/glider_logout",
    ]

    if not f_update:
        script_files.append("/usr/local/basestation/glider_login")
        script_files.append("/usr/local/basestation/glider_logout")

    for script_file in script_files:
        files_to_copy.add(pathlib.Path(script_file))

    binaries = []  # the dynamically linked ones, checked in the jail at the end
    loader = None
    for sgf in seaglider_files:
        path = pathlib.Path(sgf)
        files_to_copy.add(path)
        deps = lddwrap.list_dependencies(path=path)
        if any(dep.path for dep in deps):
            binaries.append(sgf)
        for dep in deps:
            if dep.path and dep.path.name.startswith("ld-linux"):
                loader = str(dep.path)
            if dep.path:
                files_to_copy.add(dep.path)
                # Build a list of directories to be added to the dirs list, adding in descending order
                parts = dep.path.parts[:-1]
                accum = pathlib.Path(parts[0])
                for p in parts[1:]:
                    accum = accum.joinpath(p)
                    if accum not in dirs:
                        dirs.append(accum)

    pam_related_libs = [
        f"/lib/{arch_lib_dir}/libnss_files*",
        f"/lib/{arch_lib_dir}/libnss_compat*",
        f"/lib/{arch_lib_dir}/libnsl*",
        f"/lib/{arch_lib_dir}/security/*",
    ]

    for gg in pam_related_libs:
        for m in glob.glob(gg):
            f_tmp = pathlib.Path(m)
            files_to_copy.add(f_tmp)

    # cp /lib/aarch64-linux-gnu/libnss_files-2.31.so /home/jail/lib/aarch64-linux-gnu/libnss_files-2.31.so
    # cp /lib/aarch64-linux-gnu/libnss_files.so.2 /home/jail/lib/aarch64-linux-gnu/libnss_files.so.2
    # cp /lib/aarch64-linux-gnu/libnss_files.so /home/jail/lib/aarch64-linux-gnu/libnss_files.so
    # cp /lib/aarch64-linux-gnu/libnss_compat-2.31.so /home/jail/lib/aarch64-linux-gnu/libnss_compat-2.31.so
    # cp /lib/aarch64-linux-gnu/libnss_compat.so.2 /home/jail/lib/aarch64-linux-gnu/libnss_compat.so.2
    # cp /lib/aarch64-linux-gnu/libnss_compat.so /home/jail/lib/aarch64-linux-gnu/libnss_compat.so
    # cp /lib/aarch64-linux-gnu/libnsl-2.31.so /home/jail/lib/aarch64-linux-gnu/libnsl-2.31.so
    # cp /lib/aarch64-linux-gnu/libnsl.so.1 /home/jail/lib/aarch64-linux-gnu/libnsl.so.1
    # cp /lib/aarch64-linux-gnu/libnsl.a /home/jail/lib/aarch64-linux-gnu/libnsl.a
    # cp /lib/aarch64-linux-gnu/libnsl.so /home/jail/lib/aarch64-linux-gnu/libnsl.so
    # cp /lib/aarch64-linux-gnu/security/* /home/jail/lib/security/

    print(f"Dirs to create {dirs}")
    print(f"Files to copy {files_to_copy}")

    jail_root.mkdir(exist_ok=True)

    for dd in dirs:
        tgt_dir = jail_root.joinpath(str(dd)[1:])
        print(tgt_dir)
        if f_create:
            tgt_dir.mkdir(exist_ok=True)
            shutil.copymode(dd, tgt_dir)
            stat_info = os.stat(dd)
            os.chown(tgt_dir, stat_info.st_uid, stat_info.st_gid)

    for ff in files_to_copy:
        copy_file(jail_root, ff, f_create)

    copy_trees(jail_root, f_create)

    if glider_home_dir and not f_update:
        if glider_home_dir_target:
            tgt_dir = jail_root.joinpath(str(glider_home_dir_target)[1:])
        else:
            tgt_dir = jail_root.joinpath(str(glider_home_dir)[1:])
        print(glider_home_dir, tgt_dir)
        if f_create:
            tgt_dir.mkdir(exist_ok=True)
            shutil.copymode(glider_home_dir, tgt_dir)
            stat_info = os.stat(glider_home_dir)
            os.chown(tgt_dir, stat_info.st_uid, stat_info.st_gid)
        src_files = []
        for m in glob.glob(os.path.join(glider_home_dir, "*")):
            src_files.append(m)
        for m in glob.glob(os.path.join(glider_home_dir, ".*")):
            src_files.append(m)
        for src_file in src_files:
            tgt_file = os.path.join(tgt_dir, os.path.split(src_file)[1])
            print(src_file, tgt_file)
            if f_create:
                shutil.copy(src_file, tgt_file)
                shutil.copystat(src_file, tgt_file)
                shutil.copymode(src_file, tgt_file)
                stat_info = os.stat(src_file)
                os.chown(tgt_file, stat_info.st_uid, stat_info.st_gid)

    return binaries, loader


def run_check(jail_root, binaries, loader):
    """check_jail, as a final step: returns the exit status (0 passed, 1 failed)."""
    if loader is None:
        print("JAIL CHECK FAILED: no dynamic loader (ld-linux*) found among the binaries' libraries")
        return 1
    return 1 if check_jail(pathlib.Path(jail_root), binaries, loader) else 0


def update_glider_scripts(jail_root_name: str) -> None:
    """Copies only glider_login and glider_logout into an existing jail.

    Unlike --update, this does not touch anything else in the jail (no
    directory tree recreation, no seaglider_files/pam libs recopy) - it's
    for the common case of picking up script-only edits without paying
    the cost of a full jail update.

    Args:
        jail_root_name: Root of the existing jail to update.

    Returns:
        None.

    Raises:
        No exceptions are raised beyond whatever shutil.copy2 itself
        raises (e.g. FileNotFoundError if the jail's
        usr/local/basestation3 directory doesn't exist yet).
    """
    jail_root = pathlib.Path(jail_root_name)
    for script_file in (
        pathlib.Path("/usr/local/basestation3/glider_login"),
        pathlib.Path("/usr/local/basestation3/glider_logout"),
    ):
        tgt_file = jail_root.joinpath(str(script_file)[1:])
        print(script_file, tgt_file)
        shutil.copy2(script_file, tgt_file)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    # Add verbosity arguments

    # ap.add_argument(
    #    "--verbose", default=False, action="store_true", help="enable verbose output"
    # )
    ap.add_argument(
        "jail_root",
        help="Root of the new jail",
        action=FullPaths,
    )
    ap.add_argument(
        "--create",
        help="Create the jail",
        action=argparse.BooleanOptionalAction,
        default=False,
    )
    ap.add_argument(
        "--update",
        help="Update the jail",
        action=argparse.BooleanOptionalAction,
        default=False,
    )
    ap.add_argument(
        "--update_glider_scripts",
        help="Update only glider_login and glider_logout in an existing jail",
        action=argparse.BooleanOptionalAction,
        default=False,
    )
    ap.add_argument(
        "--check",
        help="Only check that the jail's binaries find their libraries and tcsh runs (also done after --create/--update)",
        action=argparse.BooleanOptionalAction,
        default=False,
    )
    ap.add_argument(
        "--glider_dir",
        help="Path to glider directory to include in the jail",
        action=FullPaths,
        default=None,
    )
    ap.add_argument(
        "--glider_dir_target",
        help="Location in jail for glider directory",
        action=FullPaths,
        default=None,
    )

    args = ap.parse_args()

    if args.update_glider_scripts:
        update_glider_scripts(args.jail_root)
        print(f"Updated glider_login/glider_logout in {args.jail_root}")
    else:
        # Add option to include a glider directory in the jail

        # --check alone: work out what would be copied (nothing is), then check what's in the jail
        binaries, loader = mk_jail(
            args.jail_root,
            None if args.check else args.glider_dir,
            args.glider_dir_target,
            False if args.check else args.create,
            False if args.check else args.update,
        )
        if args.create:
            print(f"Jail created in {args.jail_root}")
        if args.check or args.create or args.update:
            exit_status = run_check(args.jail_root, binaries, loader)
            if exit_status:
                sys.exit(exit_status)

        if args.glider_dir:
            jailed_passwd = os.path.join(args.jail_root, "/etc/passwd")
            jailed_group = os.path.join(args.jail_root, "/etc/group")
            print(
                f"{jailed_passwd} and {jailed_group} are not created by this script - they updated by Commission.py for new gliders"
            )
            print("For existing gliders, you need to do the updates yourself")
            print(
                f"Note that for the jail to work, entries /etc/password for glider accounts must have {args.jail_root} for the home directory and /sbin/chrootshell for the shell"
            )
