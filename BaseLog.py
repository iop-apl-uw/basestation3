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

"""Basestation wide logging infrastructure."""

import collections
import inspect
import logging
import os
import pathlib
import sys
import time
import traceback
from io import StringIO

from BaseOpts import BaseOptions

# CONSIDER make adding code location an option for debugging
# e.g., BaseLogger.opts.log_code_location
# otherwise drop for released code
# However, Geoff reports much after-the-fact debugging for which the linenos are critical.
#                 debug,    info,      warning, error,    critical
_stack_options = ["caller", "caller", "caller", "caller", "exc"]  # default
# _stack_options = ['caller', None,      None,    None,     'exc'] # relative silence
# _stack_options = ['caller', None,      None,    'caller', 'exc'] # only if we have big issues
# DEBUG _stack_options = ['caller', 'exc',    'exc',   'exc',    'exc'] # exercise


class TracebackFilter(logging.Filter):
    """Passes only the records that carry a traceback or a stack trace (for the traceback stream)."""

    def __init__(self, name: str = "") -> None:
        """A filter.

        Args:
            name: Passed to logging.Filter.
        """
        super().__init__(name)
        self.allowed_messages = (
            "Traceback (most recent call last)",
            "Stacktrace (most recent call last)",
        )

    def filter(self, record: logging.LogRecord) -> bool:
        """Whether the record carries a traceback or a stack trace.

        Args:
            record: The record.

        Returns:
            True to keep it.
        """
        return any(msg in record.getMessage() for msg in self.allowed_messages)


class BaseLogger:
    """BaseLog: for use by all basestation code and utilities."""

    self = None  # the global instance
    is_initialized = False
    opts = None  # whatever starting options
    log = None  # the logger
    # for transient string logging
    stringHandler = None
    stringBuffer: None | StringIO = None
    # Turns out that calling the logging calls is expensive
    # it always generates its own line info for a logging record before
    # finally handing it off to each handler
    # But we know what we want so record locallyand use to short-circuit these calls

    # warnings, errors, and criticals are always enabled
    # -v turns on log_info, ---debug turns on log_debug
    # debug_enabled = info_enabled = False
    log_level = logging.WARNING
    debug_loc, info_loc, warning_loc, error_loc, critical_loc = _stack_options

    # support adding messages to a set of final alerts to send to pilots
    # these are keyed by a section and  are an appended list of strings
    alerts_d: dict[str, list[str]] = {}
    conversion_alerts_d: dict[str, list[tuple[str, str]]] = {}

    # Stream to catch WARN-CRITICAL errors
    warn_error_stream: StringIO = StringIO()

    # List of all logs calls that requested an "exc" or "stack"
    traceback_stream: StringIO = StringIO()

    # Every handler setHandler() has added (to log and py.warnings), so reset() can undo them
    _handlers: list[logging.Handler] = []

    def __init__(self, opts: BaseOptions, include_time: bool = False) -> None:
        """Initializes a logging.Logger object, according to options (opts).

        Args:
            opts: The options (log file, verbosity) - None for console logging only.
            include_time: Put timestamps on the console lines.
        """
        if not BaseLogger.is_initialized:
            BaseLogger.self = self
            BaseLogger.opts = opts

            calling_module = pathlib.Path(inspect.stack()[1].filename).stem

            # create logger
            BaseLogger.log = logging.getLogger(calling_module)
            BaseLogger.log.setLevel(logging.DEBUG)

            # create a file handler if log filename is specified in opts
            if opts is not None and opts.base_log is not None and opts.base_log != "":
                fh = logging.FileHandler(opts.base_log)
                # fh.setLevel(logging.NOTSET) # messages of all levels will be recorded
                self.setHandler(fh, opts, include_time)

            # always create a console handler
            sh = logging.StreamHandler()
            self.setHandler(sh, opts, include_time)

            # Catch warning, error and critical
            self.setHandler(
                logging.StreamHandler(stream=BaseLogger.warn_error_stream),
                None,
                include_time,
                log_llevel=logging.WARNING,
            )

            # Catch warning, error and critical log messages with tracebacks or stack traces
            self.setHandler(
                logging.StreamHandler(stream=BaseLogger.traceback_stream),
                None,
                include_time,
                log_filter=TracebackFilter(),
                log_llevel=logging.WARNING,
            )

            BaseLogger.is_initialized = True
            log_info("Process id = %d" % os.getpid())  # report our process id
            try:
                if opts.config_file_not_found:
                    log_warning(f"Config file {opts.config_file_name} was not found")
            except AttributeError:
                pass

            for k, v in opts.deprecated_options.items():
                log_error(
                    f"Option {k} is deprecated and is ignored {v}",
                    alert="DEPRECATED_OPTION",
                )

    def setHandler(
        self,
        handle: logging.Handler,
        opts: BaseOptions | None,
        include_time: bool,
        log_filter: logging.Filter | None = None,
        log_llevel: int | None = None,
    ) -> None:
        """Sets up a logging handler and attaches it.

        Args:
            handle: The handler.
            opts: The options (verbosity sets the level) - None for the default level.
            include_time: Put timestamps on the lines.
            log_filter: A filter to add to the handler.
            log_llevel: The handler's level, overriding the options.

        Raises:
            RuntimeError: BaseLogger.log is not set (no BaseLogger was created).
        """
        formatter = log_formatter(include_time)

        if log_llevel is not None:
            handle.setLevel(log_llevel)
        else:
            # Sets the main logging level
            if opts is not None:
                # pdb.set_trace()
                if opts.debug:
                    BaseLogger.log_level = logging.DEBUG
                    handle.setLevel(logging.DEBUG)
                elif opts.verbose:
                    BaseLogger.log_level = logging.INFO
                    handle.setLevel(logging.INFO)
                else:
                    BaseLogger.log_level = logging.WARNING
                    handle.setLevel(logging.WARNING)
            else:
                handle.setLevel(logging.WARNING)

        handle.setFormatter(formatter)

        if log_filter is not None:
            handle.addFilter(log_filter)

        if BaseLogger.log is None:
            raise RuntimeError(
                "BaseLogger.log is not set - BaseLogger() was not created"
            )
        BaseLogger.log.addHandler(handle)

        logging.captureWarnings(True)
        warnings_logger = logging.getLogger("py.warnings")
        warnings_logger.addHandler(handle)
        BaseLogger._handlers.append(handle)

    @classmethod
    def reset(cls) -> None:
        """Returns BaseLog to its just-imported state, as if in a fresh process.

        BaseLogger is a process-wide singleton: only the first BaseLogger(opts)
        takes effect, fixing the log level, logger name and --base_log file for
        the life of the process. Production runs one job per process, so it
        never needs this. Tests that run several main()s in one pytest process
        call it (via tests/testutils.py:run_mission()) so each run gets its own
        logging setup and alert/stream state instead of the first test's.

        Removes and closes every handler setHandler() added (from the logger
        and from py.warnings), clears alerts, the WARNING+/traceback capture
        streams and the log_*() max-count counters, and marks the logger
        uninitialized so the next BaseLogger(opts) configures it afresh.

        Returns:
            None.
        """
        warnings_logger = logging.getLogger("py.warnings")
        for handle in cls._handlers:
            if cls.log is not None:
                cls.log.removeHandler(handle)
            warnings_logger.removeHandler(handle)
            handle.close()
        cls._handlers = []

        cls.is_initialized = False
        cls.self = None
        cls.opts = None
        cls.log = None
        cls.stringHandler = None
        cls.stringBuffer = None
        cls.log_level = logging.WARNING
        cls.alerts_d = {}
        cls.conversion_alerts_d = {}
        cls.warn_error_stream = StringIO()
        cls.traceback_stream = StringIO()

        for counts in (
            log_error_max_count,
            log_warning_max_count,
            log_info_max_count,
            log_debug_max_count,
        ):
            counts.clear()

    def getLogger(self) -> logging.Logger:
        """Access function to log (static member).

        Returns:
            The logger.

        Raises:
            RuntimeError: BaseLogger.log is not set (no BaseLogger was created).
        """
        if not BaseLogger.is_initialized:
            # error condition
            pass
        if BaseLogger.log is None:
            raise RuntimeError(
                "BaseLogger.log is not set - BaseLogger() was not created"
            )
        return BaseLogger.log

    def startStringCapture(self, include_time: bool = False) -> None:
        """Starts capturing all logging traffic to a string.

        Args:
            include_time: Put timestamps on the captured lines.
        """
        if self.stringHandler:
            # already capturing...probably not closed properly from previous call due to bailing out or exception handling
            self.stopStringCapture()  # close handler and drop string on the floor

        self.stringBuffer = StringIO()  # start a string stream
        self.stringHandler = logging.StreamHandler(self.stringBuffer)
        self.setHandler(self.stringHandler, self.opts, include_time)

    def stopStringCapture(self) -> str:
        """Stops capturing logging traffic to a string.

        Returns:
            The captured text ("" if no capture was running).

        Raises:
            RuntimeError: a capture is running but BaseLogger.log is not set.
        """
        if self.stringHandler is None:
            return ""  # not capturing, return an empty string
        else:
            if self.log is None:
                raise RuntimeError(
                    "BaseLogger.log is not set - BaseLogger() was not created"
                )
            self.log.removeHandler(self.stringHandler)
            # setHandler() also attached it to py.warnings - detach it there too
            logging.getLogger("py.warnings").removeHandler(self.stringHandler)
            # Stop tracking it too, so repeated captures (FlightModel restarts
            # one per dive) don't accumulate handlers for reset()
            if self.stringHandler in BaseLogger._handlers:
                BaseLogger._handlers.remove(self.stringHandler)
            self.stringHandler.flush()
            self.stringHandler = None

            if self.stringBuffer is None:
                return ""

            self.stringBuffer.flush()
            value = self.stringBuffer.getvalue()
            self.stringBuffer = None
            return value


def log_formatter(include_time: bool) -> logging.Formatter:
    """The formatter for basestation log lines.

    Times are UTC whatever the process time zone is, and say so with a literal "UTC" (strftime's %Z of a UTC time
    reads "GMT" on Linux).

    Args:
        include_time: Put timestamps on the lines.

    Returns:
        The formatter.
    """
    if not include_time:
        # Remove timestamps for easier log comparison and reading
        return logging.Formatter(fmt="{levelname}: {message}", style="{")
    formatter = logging.Formatter(
        fmt="{asctime}: {levelname}: {message}",
        style="{",
        datefmt="%H:%M:%S %d %b %Y UTC",
    )
    formatter.converter = time.gmtime
    return formatter


def __log_caller_info(s: object, loc: str | None) -> str:
    """Adds where-from detail to a message.

    Args:
        s: The message (str() of it).
        loc: "caller" or "parent" (module(line) of the log_* caller, or of its caller), "exc" (the current
            traceback, if any), "stack" (the call stack), or None for none.

    Returns:
        The message with the detail added.
    """
    s = str(s)
    if loc == "exc" and sys.exc_info()[1] is None:
        # Not called while handling an exception: format_exc() would only add "NoneType: None"
        # (and "exc" adds no location), so log where it was called from instead
        loc = "caller"
    if loc:
        try:
            # skip our local callers
            offset = 3
            # __log_caller_info(); log_XXXX; <caller>
            if loc in ["caller", "parent"]:
                if loc == "parent":  # A utlity routine
                    offset = offset + 1
                frame = traceback.extract_stack(None, offset)[0]
                module, lineno, function, _ = frame
                module = pathlib.Path(module).name  # lose the directory
                s = "%s(%d): %s" % (module, lineno, s)
            elif loc == "exc":
                exc = traceback.format_exc()
                if exc:  # if no exception, nothing added
                    s = "%s:\n%s" % (s, exc)
            elif loc == "stack":
                # frame_num = 0
                prefix = ">"
                stack = ""
                frames = traceback.extract_stack()
                # normally from bottom to top; reverse this so most recent call first
                frames.reverse()
                s = f"{s}\nStacktrace (most recent call last)"
                for frame in frames[offset - 1 : -1]:  # drop our callers
                    module, lineno, function, _ = frame  # avoid the source code text
                    module = pathlib.Path(module).name  # lose the directory
                    stack = "%s\n%s %s(%d) %s()" % (
                        stack,
                        prefix,
                        module,
                        lineno,
                        function,
                    )
                    prefix = " "
                s = "%s:%s" % (s, stack)
            else:  # unknown location request
                s = "(%s?): %s" % (loc, s)
        except Exception:
            pass
    return s


def log_warn_errors() -> StringIO:
    """Fetches the stream capturing WARN/ERROR/CRITICAL.

    Returns:
        The stream.
    """
    return BaseLogger.warn_error_stream


def log_tracebacks() -> StringIO:
    """Fetches the stream capturing all tracebacks.

    Returns:
        The stream.
    """
    return BaseLogger.traceback_stream


def log_alerts() -> dict[str, list[str]]:
    """Fetches the alerts dictionary.

    Returns:
        Alert tag -> messages.
    """
    return BaseLogger.alerts_d


def log_conversion_alerts() -> dict[str, list[tuple[str, str]]]:
    """Fetches the conversion alerts dictionary.

    Returns:
        Key -> (message, resend) pairs.
    """
    return BaseLogger.conversion_alerts_d


def log_conversion_alert(key: str, msg: str, resend: str) -> None:
    """Logs a conversion alert.

    Args:
        key: The alert's key (e.g. the file that failed to convert).
        msg: The alert message.
        resend: The resend request for the glider.
    """
    conversion_alerts_d = BaseLogger.conversion_alerts_d
    if key not in conversion_alerts_d:
        conversion_alerts_d[key] = []
    conversion_alerts_d[key].append((msg, resend))


def _log_alert(key: str, s: str) -> None:
    """Log a genreral alert."""
    if not isinstance(key, str):
        log_warning(f"{type(key)} in alerts", "exc")
        return
    alerts_d = BaseLogger.alerts_d
    if key not in alerts_d:
        alerts_d[key] = []
    alerts_d[key].append(s)


# alert=None argument is optional to the log_X functions
# for easy searching, call like:
# log_warning("You got issues boss",alert='Salinity processing')


def log_critical(
    s: object, loc: str = BaseLogger.critical_loc, alert: str | None = None
) -> None:
    """Logs a CRITICAL message.

    Args:
        s: What to log (str() of it).
        loc: Where-from detail to add (see log_error).
        alert: An alert class to also record the message under (see log_alerts), or None.
    """
    if alert:
        _log_alert(alert, "CRITICAL: %s" % s)
    s = __log_caller_info(s, loc)
    if BaseLogger.log:
        BaseLogger.log.critical(s)
    else:
        # sys.stderr.write("CRITICAL: %s\n" % s)
        logging.critical(s)


log_error_max_count: collections.defaultdict[str, int] = collections.defaultdict(int)


def log_error(
    s: object,
    loc: str = BaseLogger.error_loc,
    alert: str | None = None,
    max_count: int | None = None,
) -> None:
    """Logs an ERROR message.

    Args:
        s: What to log (str() of it).
        loc: Where-from detail to add - "caller" or "parent" (module(line) of the caller, or of its caller),
            "exc" (the current traceback), "stack" (the call stack), or None for none.
        alert: An alert class to also record the message under (see log_alerts), or None.
        max_count: Log at most this many messages from the same module(line); the last one says so.
    """
    # if BaseLogger.log_level > logging.ERROR:
    #    return

    if alert:
        alert_str = f"ERROR: {s}"

    s = __log_caller_info(s, loc)

    if max_count:
        k = s.split(":")[0]
        log_error_max_count[k] += 1
        if log_error_max_count[k] == max_count:
            s += " (Max message count exceeded)"
        elif log_error_max_count[k] > max_count:
            return

    if alert:
        _log_alert(alert, alert_str)

    if BaseLogger.log:
        BaseLogger.log.error(s)
    else:
        # sys.stderr.write("ERROR: %s\n" % s)
        logging.error(s)


log_warning_max_count: collections.defaultdict[str, int] = collections.defaultdict(int)


def log_warning(
    s: object,
    loc: str = BaseLogger.warning_loc,
    alert: str | None = None,
    max_count: int | None = None,
) -> None:
    """Logs a WARNING message.

    Args:
        s: What to log (str() of it).
        loc: Where-from detail to add - "caller" or "parent" (module(line) of the caller, or of its caller),
            "exc" (the current traceback), "stack" (the call stack), or None for none.
        alert: An alert class to also record the message under (see log_alerts), or None.
        max_count: Log at most this many messages from the same module(line); the last one says so.
            A negative max_count counts each distinct message from a module(line) separately.
    """
    # if BaseLogger.log_level > logging.WARNING:
    #    return

    if alert:
        alert_str = f"WARNING: {s}"

    s = __log_caller_info(s, loc)

    if max_count:
        k = s.split(":")[0]
        if max_count < 0:
            k = f"{k}:{s}"
        log_warning_max_count[k] += 1
        if log_warning_max_count[k] == abs(max_count):
            s += " (Max message count exceeded)"
        elif log_warning_max_count[k] > abs(max_count):
            return

    if alert:
        _log_alert(alert, alert_str)

    if BaseLogger.log:
        BaseLogger.log.warning(s)
    else:
        # sys.stderr.write("WARNING: %s\n" % s)
        logging.warning(s)


log_info_max_count: collections.defaultdict[str, int] = collections.defaultdict(int)


def log_info(
    s: object,
    loc: str = BaseLogger.info_loc,
    alert: str | None = None,
    max_count: int | None = None,
) -> None:
    """Logs an INFO message (if the log level lets INFO through).

    Args:
        s: What to log (str() of it).
        loc: Where-from detail to add - "caller" or "parent" (module(line) of the caller, or of its caller),
            "exc" (the current traceback), "stack" (the call stack), or None for none.
        alert: An alert class to also record the message under (see log_alerts), or None.
        max_count: Log at most this many messages from the same module(line); the last one says so.
    """
    if BaseLogger.log_level > logging.INFO:
        return

    if alert:
        alert_str = f"INFO: {s}"

    s = __log_caller_info(s, loc)

    if max_count:
        k = s.split(":")[0]
        log_info_max_count[k] += 1
        if log_info_max_count[k] == max_count:
            s += " (Max message count exceeded)"
        elif log_info_max_count[k] > max_count:
            return

    if alert:
        _log_alert(alert, alert_str)

    if BaseLogger.log:
        BaseLogger.log.info(s)
    else:
        # sys.stderr.write("INFO: %s\n" % s)
        logging.info(s)


log_debug_max_count: collections.defaultdict[str, int] = collections.defaultdict(int)


def log_debug(
    s: object,
    loc: str | None = BaseLogger.debug_loc,
    alert: str | None = None,
    max_count: int | None = None,
) -> None:
    """Logs a DEBUG message (if the log level lets DEBUG through).

    Args:
        s: What to log (str() of it).
        loc: Where-from detail to add - "caller" or "parent" (module(line) of the caller, or of its caller),
            "exc" (the current traceback), "stack" (the call stack), or None for none.
        alert: An alert class to also record the message under (see log_alerts), or None.
        max_count: Log at most this many messages from the same module(line); the last one says so.
    """
    if BaseLogger.log_level > logging.DEBUG:
        return

    if alert:
        alert_str = f"DEBUG: {s}"

    s = __log_caller_info(s, loc)

    if max_count:
        k = s.split(":")[0]
        log_debug_max_count[k] += 1
        if log_debug_max_count[k] == max_count:
            s += " (Max message count exceeded)"
        elif log_debug_max_count[k] > max_count:
            return

    if alert:
        _log_alert(alert, alert_str)

    if BaseLogger.log:
        BaseLogger.log.debug(s)
    else:
        # sys.stderr.write("DEBUG: %s\n" % s)
        logging.debug(s)
