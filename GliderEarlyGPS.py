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

"""Runs a monitor of the comm log traffic for the duration of the call - quits on disconnect or reconnect."""

import argparse
import inspect
import os
import pathlib
import shutil
import signal
import sys
import time
import traceback
import typing
from collections.abc import Callable
from urllib.parse import urlencode

import orjson

import BaseCtrlFiles
import BaseDB
import BaseDotFiles
import BaseOpts
import BaseOptsType
import CommLog
import Daemon
import Sensors
import Utils
from BaseLog import BaseLogger, log_critical, log_error, log_info, log_warning
from Globals import known_files

# Early process for gps - call back for ver= line in comm.log - at that point, recovery condition has been seen
# Form up the GPS line and call proceess .pagers

gliderearlygps_lockfile_name = ".gliderearlygps_lockfile"


class GliderEarlyGPSClient:
    """Client to handle connection to jabber server and comm callbacks."""

    def __init__(
        self,
        comm_log_file_name: pathlib.Path,
        base_opts: BaseOpts.BaseOptions,
        known_files: list[str],
        first_time: bool = True,
    ) -> None:
        """Sets up the client and its CommLog callbacks (the callback_* methods).

        Args:
            comm_log_file_name: The comm.log to follow.
            base_opts: Options object.
            known_files: Files the glider may send that are backed up when they arrive.
            first_time: Scan back over the comm.log for the session in progress, without
                notifications.
        """
        self.__comm_log_file_name = comm_log_file_name
        self.__base_opts = base_opts
        self.__known_files = known_files
        self._start_pos = 0
        self._commlog_session = None
        self._commlog_linecount = 0
        self.__comm_log = None
        self._first_time = first_time
        # Sessions whose calls-table insert failed because the mission db was
        # locked (e.g. Base.py still processing the previous, dropped call) -
        # retried each pass of the main loop instead of blocking callbacks
        self._pending_sessions: list[CommLog.ConnectSession] = []

        # Callback functions for the CommLog processor
        self.callbacks: dict[str, Callable[..., None]] = {}
        for name, val in inspect.getmembers(self):
            if inspect.ismethod(val) and name.startswith("callback_"):
                self.callbacks[name[len("callback_") :]] = val

    def run(self) -> bool:
        """Main processing loop - runs until keyboard interrupt is caught.

        Returns:
            False - failed to start; True - connection terminated by operator.
        """
        shell_missing_count = 0
        comm_log_error_count = 0
        closeout_issued = False
        closeout_wait_count = 0
        while True:
            try:
                if self.process_comm_log_wrapper():
                    comm_log_error_count += 1
                    if comm_log_error_count > 5:
                        log_error(
                            f"Error processing comm.log {comm_log_error_count} times - bailing out"
                        )
                        self.cleanup_shutdown()
                self._retry_pending_sessions()
                if self._first_time:
                    log_info(f"First time finished - start_pos:{self._start_pos}")
                    if (
                        not self.__base_opts.instrument_id
                        and self._commlog_session is not None
                    ):
                        # If the session object is set, it should contain the sg_id,
                        # either from sg_id from the Connect line, or uses the name
                        # of the mission_directory, which for an active mission should be
                        # of the form sgXXX.
                        #
                        # This situation arises when GliderEarlyGPS launches and catches the
                        # initial Connected line from this active session.  In that case, the
                        # scan back will stop at the initial Connected, so the session list in the
                        # comm.log will be empty
                        #
                        if self._commlog_session.sg_id is None:
                            log_error(
                                "Session object does not have sg_id set - not setting instrument_id"
                            )
                        else:
                            self.__base_opts.instrument_id = self._commlog_session.sg_id
                            log_info(
                                f"Setting instrument_id from session object {self._commlog_session.sg_id}"
                            )

                    if (
                        not self.__base_opts.instrument_id
                        and self.__comm_log is not None
                    ):
                        # This situation arrises when GliderEarlyGPS launches fast enough
                        # that only the previous session (not the current session) is in the log file.
                        # In this case, the session object is None because we are outside of a session proper
                        self.__base_opts.instrument_id = (
                            self.__comm_log.get_instrument_id()
                        )
                        if self.__base_opts.instrument_id:
                            log_info(
                                f"Setting instrument_id from session list {self.__base_opts.instrument_id}"
                            )

                    if not self.__base_opts.instrument_id:
                        log_error(
                            f"Failed to set the instrument id ({self.__base_opts.instrument_id})"
                        )
                self._first_time = False
                if self.__base_opts.csh_pid and not Utils.check_for_pid(
                    self.__base_opts.csh_pid
                ):
                    shell_missing_count += 1
                    logout_seen = (
                        self._commlog_session.logout_seen
                        if self._commlog_session is not None
                        else "unknown - no session"
                    )
                    log_info(
                        f"login shell has gone away ({shell_missing_count}, logout_seen:{logout_seen})"
                    )
                    # Wait 4 seconds before doing anything
                    if shell_missing_count >= 4:
                        if not closeout_issued:
                            self.closeout_session()
                            closeout_issued = True
                        else:
                            # Let the normal disconnect code will handle the rest of closeout and shutdown -
                            # but if that never arrives (no valid session to pair the disconnect with), don't
                            # spin here forever re-issuing closeout_session() and re-appending to comm.log.
                            closeout_wait_count += 1
                            if closeout_wait_count > 10:
                                log_error(
                                    "Shell gone and no disconnect processed after closeout - forcing shutdown"
                                )
                                self.cleanup_shutdown()
                time.sleep(1)

            except KeyboardInterrupt:
                log_error("Interupted by operator")
                break
            except Exception:
                log_error("Unexpected error in main processing loop", "exc")
                comm_log_error_count += 1
                if comm_log_error_count > 5:
                    log_error(
                        f"Error processing comm.log {comm_log_error_count} times - bailing out"
                    )
                    self.cleanup_shutdown()
                try:
                    time.sleep(1)
                except KeyboardInterrupt:
                    log_error("Interupted by operator")
                    break

        log_info("Disconnected ....")
        return True

    # Functions
    def process_comm_log_wrapper(self) -> int:
        """Called to process the comm log.

        Returns:
            error code from comm.log processing
        """
        # log_info(f"start_pos in:{self._start_pos}")
        # pylint: disable=C0301
        try:
            (
                comm_log,
                start_pos,
                commlog_session,
                commlog_linecount,
                err_code,
            ) = CommLog.process_comm_log(
                self.__comm_log_file_name,
                self.__base_opts,
                known_commlog_files=self.__known_files,
                start_pos=self._start_pos,
                call_back=self,
                session=self._commlog_session,
                scan_back=self._first_time,
            )
        except Exception:
            log_error("comm_log processing failed", "exc")
            return 1
        else:
            # An error gives no position - keep the last one, so the next call carries on from it (rather
            # than passing None back, which failed every later call)
            if start_pos is not None:
                self.__comm_log = comm_log
                self._start_pos = start_pos
                self._commlog_session = commlog_session
                self._commlog_linecount = commlog_linecount
            return err_code
        # log_info(f"start_pos out:{self._start_pos}")

    def closeout_session(self) -> None:
        """Closes out the comm.log and removes the .connected file."""
        # If we have a path to the logout script - run that
        if self.__base_opts.path_to_logout and self.__base_opts.path_to_logout.exists():
            try:
                my_env = os.environ.copy()
                my_env["logout"] = "shell_disappeared_logout"
                (_, fo) = Utils.run_cmd_shell(
                    f"/usr/bin/tcsh {self.__base_opts.path_to_logout}", env=my_env
                )
            except Exception:
                log_error(f"Error running {self.__base_opts.path_to_logout}", "exc")
            else:
                if fo is not None:
                    ts = fo.readline().decode().rstrip()
                    log_info(ts)
                    fo.close()
                return

        # If above fails, fall through to here and do what is possible
        connected_file = self.__base_opts.mission_dir / ".connected"
        if connected_file.exists():
            try:
                connected_file.unlink()
            except Exception:
                log_error(f"Unable to remove {connected_file} -- permissions?", "exc")

        try:
            # (_, fo) = Utils.run_cmd_shell("date")
            # (_, fo) = Utils.run_cmd_shell('date +"%a %b %d %R:%S %Z %Y"')
            (_, fo) = Utils.run_cmd_shell('date -u +"%Y-%m-%dT%H:%M:%SZ"')
        except Exception:
            log_error("Error running date", "exc")
        else:
            if fo is not None:
                ts = fo.readline().decode().rstrip()
                log_info(ts)
                fo.close()

            comm_log_filename = self.__base_opts.mission_dir / "comm.log"
            try:
                with comm_log_filename.open("a") as fo:
                    fo.write(f"Disconnected at {ts} (shell_disappeared)\n\n\n")
            except Exception:
                log_error(f"Could not update {comm_log_filename}", "exc")

    def _log_session(self, session: CommLog.ConnectSession) -> None:
        """Adds a session to the mission db calls table without blocking.

        If the db is locked, the session is queued and retried on the next
        pass of the main loop (see _retry_pending_sessions), so the rest of
        the comm.log callbacks (url/vis notifications) aren't delayed. Any other
        failure (e.g. a read-only db) won't clear by retrying: addSession logged
        it once and the session is dropped.

        Args:
            session: The comm.log session to record.
        """
        if BaseDB.addSession(self.__base_opts, session, retry_on_lock=True) is BaseDB.SessionWrite.LOCKED:
            self._pending_sessions.append(session)

    def _retry_pending_sessions(self, final: bool = False) -> None:
        """Retries sessions whose calls-table insert failed earlier.

        Args:
            final: Last chance before shutdown - report any that still fail.
        """
        if not self._pending_sessions:
            return
        still_pending = []
        for session in self._pending_sessions:
            result = BaseDB.addSession(self.__base_opts, session, retry_on_lock=True)
            if result is BaseDB.SessionWrite.WRITTEN:
                log_info(
                    f"Logged queued session dive:{session.dive_num} call:{session.calls_made} to the mission db"
                )
            elif result is BaseDB.SessionWrite.LOCKED:
                still_pending.append(session)
            # FAILED: addSession logged it; retrying won't help
        self._pending_sessions = still_pending
        if final and still_pending:
            log_warning(
                f"Could not log {len(still_pending)} session(s) to the mission db (database locked)"
            )

    def cleanup_shutdown(self) -> typing.NoReturn:
        """Terminates the process.

        Returns:
            Doesn't - the process exits here (os._exit, so no clean up handlers run).
        """
        # Last chance to record any sessions queued behind a locked db
        self._retry_pending_sessions(final=True)
        # Clean up and shutdown
        Utils.cleanup_lock_file(self.__base_opts, gliderearlygps_lockfile_name)
        log_info(
            "Ended processing "
            # + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
            + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time()))
        )
        # sys.exit(0)
        # pylint: disable=W0212
        os._exit(0)  # Don't run any clean up code

    # CommLog callbacks
    def callback_connected(self, connect_ts: time.struct_time) -> None:
        """Callback for a comm.log Connected line.

        Args:
            connect_ts: When the glider connected.
        """
        if not self._first_time:
            # msg = "Connected: %s" % time.strftime("%a %b %d %H:%M:%S %Z %Y", connect_ts)
            msg = "Connected: %s" % time.strftime("%Y-%m-%dT%H:%M:%SZ", connect_ts)
            log_info(msg)

    def callback_reconnected(self, reconnect_ts: time.struct_time) -> None:
        """Callback for a comm.log ReConnected line.

        Args:
            reconnect_ts: When the glider reconnected.
        """
        if not self._first_time:
            msg = "Reconnected: %s" % time.strftime(
                # "%a %b %d %H:%M:%S %Z %Y", reconnect_ts
                "%Y-%m-%dT%H:%M:%SZ",
                reconnect_ts,
            )
            log_info(msg)

    def callback_disconnected(self, session: CommLog.ConnectSession | None) -> None:
        """Callback for a comm.log Disconnected line - shuts the process down.

        Args:
            session: The session that ended.
        """
        if not self._first_time:
            if session is None:
                log_warning("disconnected callback called with empty session")
            else:
                if session.logout_seen:
                    logout_msg = "Logout received"
                else:
                    logout_msg = "Did not see a logout"

                assert session.disconnect_ts is not None  # CommLog sets it before this callback
                msg = "Disconnected:%s %s" % (
                    # time.strftime("%a %b %d %H:%M:%S %Z %Y", session.disconnect_ts),
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", session.disconnect_ts),
                    logout_msg,
                )
                log_info(msg)

                send_str = urlencode(
                    {
                        "status": "disconnected - logout%s seen"
                        % ("" if session.logout_seen else " not")
                    }
                )
                log_info(send_str)
                if session.dive_num is None:
                    session.dive_num = -1
                BaseDotFiles.process_urls(
                    self.__base_opts, send_str, session.sg_id, session.dive_num
                )
                try:
                    if self.__base_opts.notify_vis:
                        msg = {
                            "glider": session.sg_id,
                            "dive": session.dive_num,
                            "content": "status=disconnected",
                            "time": time.time(),
                        }
                        Utils.notifyVis(
                            # None only if neither the Connected line's user nor the directory names
                            # the glider - notifyVis then fails, caught below
                            session.sg_id,  # ty: ignore[invalid-argument-type]
                            "urls-status",
                            orjson.dumps(msg).decode("utf-8"),
                        )
                except Exception:
                    log_error("notifyVis failed", "exc")
                self.cleanup_shutdown()

    def callback_transfered(self, filename: str, receivedsize: int) -> None:
        """Callback for comm.log transfer line.

        Args:
            filename: The file transferred.
            receivedsize: Its size (bytes).
        """
        if not self._first_time:
            msg = "Transfered %d bytes of %s" % (receivedsize, filename)
            log_info(msg)

    def callback_received(self, filename: str, receivedsize: int) -> None:
        """Callback for comm.log received line - backs up a known file the glider sent.

        Args:
            filename: The file received.
            receivedsize: Its size (bytes).
        """
        if not self._first_time:
            log_info( f"Received file {filename} ({receivedsize} bytes)")
            if not self.__base_opts.base_backup:
                if filename not in self.__known_files:
                    return
                backup_filename = self.__base_opts.mission_dir / filename
                if backup_filename.exists():
                    if (
                        self._commlog_session is not None
                        and self._commlog_session.dive_num is not None
                        and self._commlog_session.call_cycle is not None
                    ):
                        backup_target_filename = backup_filename.with_suffix(backup_filename.suffix + f".{self._commlog_session.dive_num:04d}.{self._commlog_session.call_cycle:04d}")
                        log_info(
                            f"Backing up {backup_filename} to {backup_target_filename}"
                        )
                        shutil.copyfile(backup_filename, backup_target_filename)
                        if backup_filename.name != "cmdfile":
                            BaseDB.logControlFile(
                                self.__base_opts,
                                self._commlog_session.dive_num,
                                self._commlog_session.call_cycle,
                                backup_filename.name,
                                backup_target_filename.name,
                            )
                    else:
                        log_error(
                            f"Could not find a dive number in the comm.log - not backing up file {backup_filename}"
                        )


    def callback_recovery(self, recovery_msg: str | None) -> None:
        """Callback for a comm.log In Recovery line.

        Args:
            recovery_msg: The recovery reason, or None (out of recovery).
        """
        if not self._first_time and recovery_msg is not None:
            msg = "In Recovery: %s" % recovery_msg
            log_info(msg)

    def callback_counter_line(self, session: CommLog.ConnectSession | None) -> None:
        """Callback for comm.log counter line (beginning and end of session).

        Args:
            session: The session in progress.
        """
        if not self._first_time:
            if session is None:
                log_warning("counter_line callback called with empty session")
            else:
                self.process_counter_line(session)

    def callback_iridium(self, session: CommLog.ConnectSession | None) -> None:
        """Callback for comm.log Iridium geolocation line.

        Args:
            session: The session in progress.
        """
        if not self._first_time:
            if session is None:
                log_warning("iridium callback called with empty session")
            else:
                self._log_session(session)

    def _notify_call(self, session: CommLog.ConnectSession, sg_id: int) -> None:
        """Runs the commloggps extensions and the GPS pagers for a call.

        Args:
            session: The session in progress.
            sg_id: The glider's id (from the session's counter line).
        """
        BaseDotFiles.process_extensions(
            ("commloggps",),
            self.__base_opts,
            session=session,
        )
        BaseDotFiles.process_pagers(self.__base_opts, sg_id, ("gps",), session=session)
        BaseCtrlFiles.process_pagers_yml(self.__base_opts, sg_id, ("gps",), session=session)

    def process_counter_line(self, session: CommLog.ConnectSession, force: bool = False) -> None:
        """Sends a counter line's GPS fix on - extensions, pagers, the mission db, urls and vis.

        Problems are logged. The second counter line of a session (after the logout) is ignored.

        Args:
            session: The session in progress.
            force: Process it even if the logout has been seen.
        """
        ret_val = None
        fix = session.gps_fix.position() if session.gps_fix is not None else None
        if session.gps_fix is None and session.unusable_gps_line is None:
            # The glider's state (indoors, on deck, a self test), not a failure
            log_warning("No GPS fix in most recent counter line - skipping")
        elif session.dive_num is None:
            ret_val = "No dive number in most recent counter line - skipping"
        elif session.sg_id is None:
            ret_val = "No glider id for the most recent counter line - skipping"
        elif session.logout_seen is True and not force:
            # ret_val = "Logout seen - must be second counter line - skipping"
            # Ignore second counter line
            pass
        elif fix is None:
            # The glider called in, but its GPS line gave no usable fix (e.g. an under-ice nav fix with a
            # malformed time) - the GPS pagers are the "called in" notice, so they still go out, without a
            # position. Everything that needs a position (urls, vis, the mission db) is skipped.
            gps_line = session.gps_fix.raw_line if session.gps_fix is not None else session.unusable_gps_line
            log_info(f"No usable GPS fix in the most recent counter line ({gps_line}) - GPS pagers sent without a position")
            if not self._first_time:
                self._notify_call(session, session.sg_id)
        else:
            if not self._first_time:
                self._notify_call(session, session.sg_id)

            try:
                gliderLat = Utils.ddmm2dd(fix.lat)
                gliderLon = Utils.ddmm2dd(fix.lon)
                gliderTime = time.mktime(fix.datetime)

                send_str = '"%s %s %s"' % (
                    Utils.format_lat_lon_dd(gliderLat, "ddmm", True),
                    Utils.format_lat_lon_dd(gliderLon, "ddmm", False),
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(gliderTime)),
                )

                log_info(
                    f"Adding session to basestation (sg{self.__base_opts.instrument_id:03d})"
                )
                self._log_session(session)

                payload = session.to_message_dict()
                BaseDotFiles.process_urls(
                    self.__base_opts,
                    send_str,
                    session.sg_id,
                    session.dive_num,
                    payload=payload,
                )
                try:
                    if self.__base_opts.notify_vis:
                        # old school gpsstr, just the string - not used
                        # Utils.notifyVis(session.sg_id, "urls-gpsstr", f"gpsstr={send_str}")
                        # new school send the whole session as a json dict
                        Utils.notifyVis(
                            session.sg_id,
                            "urls-gpsstr",
                            orjson.dumps(payload).decode("utf-8"),
                        )
                except Exception:
                    log_error("notifyVis failed", "exc")

            except Exception:
                ret_val = "Failed to process gps position (%s)" % traceback.format_exc()

        if ret_val is not None:
            log_error(ret_val)


def generate_upload_files(base_opts: BaseOpts.BaseOptions, init_dict: dict) -> int:
    """Runs the .pre_login hook and writes the upload_files manifest.

    Formerly BaseLogin.py's entire job - folded in here so a glider login
    only pays one process/import cost instead of two.

    Args:
        base_opts: Parsed command line options.
        init_dict: Sensor extension init dict from Sensors.init_extensions().

    Returns:
        0 on success, 1 if upload_files could not be written.
    """
    ret_val = 0

    # Run early enough to get into the upload list
    BaseDotFiles.run_extension_script(
        base_opts, ".pre_login", None, base_opts.pre_login_timeout
    )

    # Invoke extensions, if any
    BaseDotFiles.process_extensions(
        ("prelogin",),
        base_opts,
    )

    existing_files = "{"
    base_files = {
        "targets": "T",
        "science": "S",
        "pdoscmds.bat": "P",
        "tcm2mat.cal": "M",
        "rafos.dat": "R",
        "nav1.dat": "r",
        "nav0.scr": "N",
        "nav1.scr": "n",
    }
    for f in list(base_files.keys()):
        if (base_opts.mission_dir / f).exists():
            existing_files = "%s%s" % (existing_files, base_files[f])

    # Now, the loggers
    for key in list(init_dict.keys()):
        d = init_dict[key]
        if "known_files" in d:
            for b in d["known_files"]:
                if (base_opts.mission_dir / b).exists():
                    existing_files = "%s,%s" % (existing_files, b)

    existing_files = "%s}" % existing_files

    log_info("Existing files = %s" % existing_files)

    upload_files_name = base_opts.mission_dir / "upload_files"
    try:
        upload_files_name.write_text('echo "%s"\n' % existing_files)
    except Exception:
        log_error("Unable to open %s for write" % upload_files_name)
        ret_val = 1

    return ret_val


def login_hooks_main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """CLI entry point for the login-time upload_files/pre_login hook only.

    Mirrors what main() does at startup before entering the persistent
    comm.log monitor loop - split out so it can be exercised directly by
    tests without running GliderEarlyGPS's daemon loop, which never returns.

    Args:
        cmdline_args: Command line arguments, defaults to sys.argv[1:].

    Returns:
        0 on success, 1 on failure.
    """
    base_opts = BaseOpts.BaseOptions(
        "GliderEarlyGPS login-time hook processing",
        cmdline_args=cmdline_args,
    )
    BaseLogger(base_opts, include_time=True)
    (init_dict, init_ret_val) = Sensors.init_extensions(base_opts)
    if init_ret_val > 0:
        log_warning("Sensor initialization failed")
    return generate_upload_files(base_opts, init_dict)


def replay_last_session_main(cmdline_args: list[str] = sys.argv[1:]) -> int:
    """CLI debugging tool: replays the last session in a comm.log through the GPS-fix notifications.

    Runs the notification/pager pipeline on an arbitrary comm.log, without needing a live
    mission_dir/daemon/BaseRunner setup.

    Args:
        cmdline_args: Command line arguments, defaults to sys.argv[1:].

    Returns:
        0 on success, 1 on failure.
    """
    base_opts = BaseOpts.BaseOptions(
        "Replay the last session in a comm.log file for debugging",
        additional_arguments={
            "comm_log": BaseOptsType.options_t(
                "",
                {
                    "GliderEarlyGPS",
                },
                ("comm_log",),
                str,
                {
                    "help": "comm.log file to replay the last session from",
                    "action": BaseOpts.FullPathlibAction,
                },
            ),
        },
        cmdline_args=cmdline_args,
    )
    BaseLogger(base_opts, include_time=True)
    # Set mission_dir before Sensors.init_extensions, unlike the old
    # BaseLogin-era comm_log path this replaces, so mission-level .sensors
    # extension config actually loads.
    base_opts.mission_dir = base_opts.comm_log.parent

    (init_dict, init_ret_val) = Sensors.init_extensions(base_opts)
    if init_ret_val > 0:
        log_warning("Sensor initialization failed")

    replay_known_files: list[str] = []
    for key in list(init_dict.keys()):
        d = init_dict[key]
        if "known_files" in d:
            replay_known_files.extend(d["known_files"])

    (comm_log, _, _, _, _) = CommLog.process_comm_log(base_opts.comm_log, base_opts)
    if comm_log is None or not comm_log.sessions:
        log_error("Could not process %s - bailing out" % base_opts.comm_log)
        return 1

    glider_client = GliderEarlyGPSClient(
        base_opts.comm_log, base_opts, replay_known_files, first_time=False
    )
    try:
        glider_client.process_counter_line(comm_log.sessions[-1], force=True)
    except Exception:
        log_error("Problem in process_counter_line", "exc")
        return 1
    return 0


def main() -> int:
    """comm.log processor launched as soon as the glider connects.

    Returns:
        0 for success, 1 for failure.
    """
    # Set up the call back here
    base_opts = BaseOpts.BaseOptions(
        "comm.log processor launched as soon as the glider connects",
        additional_arguments={
            "path_to_logout": BaseOptsType.options_t(
                "",
                {
                    "GliderEarlyGPS",
                },
                ("--path_to_logout",),
                str,
                {
                    "help": "Path to the .logout file",
                    "nargs": "?",
                    "action": BaseOpts.FullPathlibAction,
                },
            ),
            "generate_upload_file": BaseOptsType.options_t(
                True,
                {
                    "GliderEarlyGPS",
                },
                ("--generate_upload_file",),
                bool,
                {
                    "help": "Generate the upload_files manifest at startup (formerly BaseLogin.py)",
                    "action": argparse.BooleanOptionalAction,
                },
            ),
        },
    )

    BaseLogger(base_opts, include_time=True)  # initializes BaseLog

    log_info(
        "Started processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )
    # Version + commit only (not Utils.check_versions()) - login-time path,
    # so no subprocess and nothing that can raise
    Utils.log_version_banner(base_opts)

    # Sensor extensions
    (init_dict, init_ret_val) = Sensors.init_extensions(base_opts)
    if init_ret_val > 0:
        log_warning("Sensor initialization failed")

    # Now, the loggers
    for key in list(init_dict.keys()):
        d = init_dict[key]
        if "known_files" in d:
            for b in d["known_files"]:
                known_files.append(b)

    log_info("known files = %s" % known_files)

    # Check for required "options"
    if base_opts.mission_dir:
        comm_log_filename = base_opts.mission_dir / "comm.log"
        if (
            base_opts.generate_upload_file
            and generate_upload_files(base_opts, init_dict) != 0
        ):
            log_warning("Failed to generate upload_files")
    else:
        log_critical("Dive directory must be supplied.")
        return 1

    if base_opts.daemon and Daemon.createDaemon(base_opts.mission_dir, False):
        log_error("Could not launch as a daemon - bailing out")
        return 1

    log_info("PID:%d" % os.getpid())
    log_info("login_shell PID:%d" % base_opts.csh_pid)

    lock_file_pid = Utils.check_lock_file(base_opts, gliderearlygps_lockfile_name)
    if lock_file_pid < 0:
        log_error("Error accessing the lockfile - proceeding anyway...")
    elif lock_file_pid > 0:
        # The PID still exists
        log_warning(
            "Previous GliderEarlyGPS process (pid:%d) still exists - signalling process to complete"
            % lock_file_pid
        )
        os.kill(lock_file_pid, signal.SIGKILL)
        if Utils.wait_for_pid(lock_file_pid, 10):
            # The alternative here is to try and kill the process:
            log_error(
                "Process pid:%d did not respond to sighup after %d seconds - bailing out"
                % (lock_file_pid, 10)
            )
            return 1
        log_info(
            "Previous GliderEarlyGPS process (pid:%d) apparently received the signal - proceeding"
            % lock_file_pid
        )
    else:
        # No lock file - move along
        pass

    Utils.create_lock_file(base_opts, gliderearlygps_lockfile_name)

    # Start up the bot
    glider_client = GliderEarlyGPSClient(comm_log_filename, base_opts, known_files)
    try:
        log_info("Starting the GliderEarlyGPS client....")
        glider_client.run()
    except Exception:
        log_error("GliderEarlyGPS failed", "exc")
        return 1

    # Normally, we never get here
    Utils.cleanup_lock_file(base_opts, gliderearlygps_lockfile_name)
    log_info(
        "Ended processing "
        + time.strftime("%H:%M:%S %d %b %Y %Z", time.gmtime(time.time()))
    )
    return 0


if __name__ == "__main__":
    os.environ["TZ"] = "UTC"
    time.tzset()

    retval = main()
    sys.exit(retval)
