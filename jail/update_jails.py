#!/opt/basestation/bin/python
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

"""Updates every jailed site's glider jail, as listed in a BaseRunnerMulti sites file.

The sites file defaults to /home/admin/sites.yml (same format as
BaseRunnerMulti's sites.yaml); override it with --sites_config.

By default each jail gets a full update (create_jail.py --update): system
binaries (tcsh, rawrcv/rawsend, lrzsz, ...) and their shared libraries, PAM
libs, terminfo, and /usr/local/basestation3/glider_login/logout, then a
check from inside the jail (chroot) that each binary finds its libraries and
tcsh runs - a jail that fails it is reported as FAILED. With
--glider_scripts_only, only glider_login/logout are copied
(create_jail.py --update_glider_scripts).

Neither mode touches a jail's /usr/local/basestation/glider_login/logout,
since those can carry per-group/jail customizations. Generally safe to run
after system updates.

Run as root, from the basestation install (it loads SiteConfig and
create_jail.py from the install it sits in, unless --basestation_dir says
otherwise):

    # Full update of every jailed site in /home/admin/sites.yml
    sudo /opt/basestation/bin/python /usr/local/basestation3/jail/update_jails.py

    # Only the named sites
    sudo /opt/basestation/bin/python /usr/local/basestation3/jail/update_jails.py aoml pmel

    # Only glider_login/glider_logout
    sudo /opt/basestation/bin/python /usr/local/basestation3/jail/update_jails.py --glider_scripts_only

    # List what would be updated (no root needed)
    /opt/basestation/bin/python /usr/local/basestation3/jail/update_jails.py --dry_run

    # Use a different sites file
    sudo /opt/basestation/bin/python /usr/local/basestation3/jail/update_jails.py \\
        --sites_config /usr/local/basestation3/etc/sites.yaml
"""

import argparse
import importlib
import importlib.util
import logging
import os
import sys
import traceback
from pathlib import Path
from types import ModuleType
from typing import Any

# The install this script is part of (jail/update_jails.py)
DEFAULT_BASESTATION_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SITES_CONFIG = Path("/home/admin/sites.yml")


class JailMissingError(Exception):
    """Raised when a site's jail_root doesn't exist on this host."""


class JailCheckError(Exception):
    """Raised when an updated jail fails create_jail's check (its binaries don't run inside it)."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parses the command line.

    Args:
        argv: Arguments to parse (sys.argv[1:] if None).

    Returns:
        The parsed arguments.

    Raises:
        SystemExit: On invalid arguments or --help.
    """
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "sites",
        nargs="*",
        help="Only update these sites (names in the sites file). Default: every jailed site",
    )
    ap.add_argument(
        "--basestation_dir",
        type=Path,
        default=DEFAULT_BASESTATION_DIR,
        help=f"Basestation install to load SiteConfig/create_jail from (default: {DEFAULT_BASESTATION_DIR})",
    )
    ap.add_argument(
        "--sites_config",
        type=Path,
        default=DEFAULT_SITES_CONFIG,
        help=f"Path to the sites file (default: {DEFAULT_SITES_CONFIG})",
    )
    ap.add_argument(
        "--glider_scripts_only",
        action="store_true",
        help="Only copy glider_login/glider_logout, not system binaries/libraries",
    )
    ap.add_argument(
        "--dry_run",
        action="store_true",
        help="List the jails that would be updated and exit (does not need root)",
    )
    return ap.parse_args(argv)


def load_site_config_module(basestation_dir: Path) -> ModuleType:
    """Imports SiteConfig from the basestation install.

    Args:
        basestation_dir: Root of the basestation3 install.

    Returns:
        The SiteConfig module.

    Raises:
        ImportError: If SiteConfig (or one of its imports) can't be loaded.
    """
    sys.path.insert(0, str(basestation_dir))  # sys.path requires str
    return importlib.import_module("SiteConfig")


def load_create_jail_module(basestation_dir: Path) -> ModuleType:
    """Imports jail/create_jail.py from the basestation install.

    jail/ isn't a package, so the module is loaded by file path.

    Args:
        basestation_dir: Root of the basestation3 install.

    Returns:
        The create_jail module.

    Raises:
        ImportError: If create_jail.py is missing or fails to import (e.g.
            pylddwrap isn't installed in this interpreter).
    """
    create_jail_py = basestation_dir / "jail" / "create_jail.py"
    spec = importlib.util.spec_from_file_location("create_jail", create_jail_py)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {create_jail_py}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def select_jailed_sites(sites: dict[str, Any], names: list[str]) -> list[Any] | None:
    """Picks the jailed sites to update, in sites file order.

    Args:
        sites: Site name -> SiteConfig.SiteConfig, as loaded from the sites file.
        names: Site names to restrict to; empty means every site.

    Returns:
        The jailed SiteConfigs to update, or None if names contains a site
        not in the sites file. Non-jailed sites are skipped with a note.

    """
    unknown = [name for name in names if name not in sites]
    if unknown:
        logging.error(f"Unknown site(s): {', '.join(unknown)} - known: {', '.join(sites)}")
        return None

    selected = []
    for name, site in sites.items():
        if names and name not in names:
            continue
        if not site.jailed or site.jail_root is None:
            logging.warning(f"{name}: not jailed - skipping")
            continue
        selected.append(site)
    return selected


def update_jail(create_jail: ModuleType, jail_root: Path, glider_scripts_only: bool) -> None:
    """Updates one existing jail.

    Args:
        create_jail: The loaded create_jail module.
        jail_root: Root of the jail to update.
        glider_scripts_only: Copy only glider_login/logout if True, else do
            create_jail's full --update.

    Raises:
        JailMissingError: If jail_root doesn't exist. Checked up front
            because create_jail.mk_jail would otherwise create a new jail
            there.
        JailCheckError: After a full update, the jail failed create_jail's
            check: a binary's libraries don't resolve inside it, or tcsh
            doesn't run (glider logins would fail).
        Exception: Whatever create_jail raises while copying.
    """
    if not jail_root.is_dir():
        raise JailMissingError(f"{jail_root} does not exist - not creating a new jail")

    if glider_scripts_only:
        create_jail.update_glider_scripts(str(jail_root))  # create_jail takes str paths
    else:
        # jail_root, glider_home_dir, glider_home_dir_target, f_create, f_update
        copied = create_jail.mk_jail(str(jail_root), None, None, False, True)
        # create_jail.py runs this check itself only from its command line; mk_jail returns
        # (binaries, loader) for it since ed562e9 - an older create_jail returns None
        if not hasattr(create_jail, "run_check") or copied is None:
            logging.warning(f"{jail_root}: create_jail has no jail check (before ed562e9) - not checked")
            return
        binaries, loader = copied
        if create_jail.run_check(str(jail_root), binaries, loader):
            raise JailCheckError(f"{jail_root} failed the jail check - glider logins will fail")


def main(argv: list[str] | None = None) -> int:
    """Updates the jails selected on the command line.

    Args:
        argv: Arguments to parse (sys.argv[1:] if None).

    Returns:
        0 if every selected jail was updated (or --dry_run), 1 otherwise.

    """
    logging.basicConfig(format="%(levelname)s: %(message)s", level=logging.INFO)
    args = parse_args(argv)

    if not args.dry_run and os.geteuid() != 0:
        logging.error("Must be run as root (use sudo), or pass --dry_run")
        return 1

    try:
        SiteConfig = load_site_config_module(args.basestation_dir)
    except ImportError:
        logging.exception(f"Could not load SiteConfig from {args.basestation_dir}")
        return 1

    sites = SiteConfig.load_sites_config(args.sites_config)
    if sites is None:
        logging.error(f"Could not load {args.sites_config}")
        return 1

    selected = select_jailed_sites(sites, args.sites)
    if selected is None:
        return 1
    if not selected:
        logging.warning("No jailed sites selected - nothing to do")
        return 0

    mode = "glider_login/logout only" if args.glider_scripts_only else "full update"
    if args.dry_run:
        for site in selected:
            state = "" if site.jail_root.is_dir() else "  (MISSING - would be skipped)"
            print(f"{site.name}: {site.jail_root}{state}")
        print(f"Would update {len(selected)} jail(s) ({mode})")
        return 0

    try:
        create_jail = load_create_jail_module(args.basestation_dir)
    except ImportError:
        logging.exception(f"Could not load create_jail from {args.basestation_dir}")
        return 1

    failed: list[str] = []
    for site in selected:
        logging.info(f"{site.name}: updating {site.jail_root} ({mode})")
        try:
            update_jail(create_jail, site.jail_root, args.glider_scripts_only)
        except (JailMissingError, JailCheckError) as exc:
            logging.error(f"{site.name}: {exc}")
            failed.append(site.name)
        except Exception:
            logging.error(f"{site.name}: update of {site.jail_root} failed")
            traceback.print_exc()
            failed.append(site.name)

    print(f"Updated {len(selected) - len(failed)} of {len(selected)} jail(s) ({mode})")
    if failed:
        print(f"FAILED: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
