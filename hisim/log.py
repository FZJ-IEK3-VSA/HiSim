# noqa
# flake8: noqa
# noqa: D400, D415, D413, D407
# pylint: skip-file
"""Logging functionality for all of HiSim."""
from __future__ import annotations

import contextlib
import contextvars
import sys
from datetime import datetime, timezone
from enum import IntEnum
from pathlib import Path
from typing import ClassVar, Iterator, TextIO

LOGGING_DEFAULT_LEVEL: int = 3


class LogPrio(IntEnum):
    """Define a logging priority."""

    ERROR = 1
    WARNING = 2
    INFORMATION = 3
    DEBUG = 4
    PROFILE = 5
    TRACE = 6

    @staticmethod
    def get_prio_string(prio: int) -> str:
        """Get the string representation of the priority."""

        prio_strings: dict[int, str] = {
            LogPrio.ERROR: "ERR",
            LogPrio.WARNING: "WRN",
            LogPrio.INFORMATION: "IFO",
            LogPrio.DEBUG: "DBG",
            LogPrio.PROFILE: "PRF",
            LogPrio.TRACE: "TRC",
        }
        return prio_strings.get(prio, "???")


class Logger:
    """The log of one calculation, or of the process outside every calculation.

    Each calculation (:meth:`hisim.calculation_scope.CalculationScope.open`) has a logger of its own, bound by
    :func:`scoped_logger`. Until :meth:`setup` names the run's result directory, messages are printed and kept in a
    buffer; :meth:`setup` writes the buffer into the result directory.

    Every message carries the time it was logged, in UTC as the lines of a CI log do, on the console and in the log
    file. Example: ``IFO:2026-12-22 16:08:31 Finished postprocessing``.
    """

    #: How the time in front of a message is written, for ``strftime``.
    TIME_FORMAT: ClassVar[str] = "%Y-%m-%d %H:%M:%S"

    #: The running calculation's logger, bound by :func:`scoped_logger`.
    _active: ClassVar[contextvars.ContextVar[Logger | None]] = contextvars.ContextVar("hisim_active_logger", default=None)
    #: The logger of the process outside every calculation, created when it is first asked for.
    _ambient: ClassVar[Logger | None] = None

    @classmethod
    def current(cls) -> Logger:
        """Return the running calculation's logger, or the one outside every calculation."""
        return cls._active.get() or cls.ambient()

    @classmethod
    def ambient(cls) -> Logger:
        """Return the logger outside every calculation."""
        if cls._ambient is None:
            cls._ambient = cls()
        return cls._ambient

    def __init__(self) -> None:
        """Create a logger with the default level, no directory and empty buffers."""
        self.logging_path: str | None = None
        self.logging_level: int = LOGGING_DEFAULT_LEVEL
        self.before_result_dir_created: bool = True
        self.log_buffer: str = ""
        self.profile_buffer: str = ""

    def setup(self, logging_path: str) -> None:
        """Create actual logging path and files and move the buffered logs there.

        Args:
            logging_path: The output directory. Get from simulation parameters.
        """
        if not self.before_result_dir_created:
            print("WARNING! Logging seems to be already initialized.")
        self.logging_path = logging_path
        if not Path(logging_path).exists():
            Path(logging_path).mkdir(parents=True, exist_ok=True)
        for filename, buffer in [["hisim_simulation", self.log_buffer], ["profiling_timeuse", self.profile_buffer]]:
            file_path = str(Path(logging_path) / (filename + ".log"))
            # OSError only: a write guard's StrayWriteError (hisim.write_guard) must reach the
            # calculation at the write that strayed, not be printed away here.
            try:
                with open(file_path, "a", encoding="utf-8") as filestream:
                    filestream.write(buffer)
            except OSError as error:
                print(f"The log file {file_path} could not be appended: {error}")
        self.before_result_dir_created = False
        self.log_buffer = ""
        self.profile_buffer = ""

    def reset(self) -> None:
        """Put the logger back to the state it was created in."""
        self.logging_path = None
        self.logging_level = LOGGING_DEFAULT_LEVEL
        self.before_result_dir_created = True
        self.log_buffer = ""
        self.profile_buffer = ""

    def log(
        self,
        prio: int,
        message: str,
        logging_message_path: str | None = None,
        use_profile_file: bool = False,
    ) -> None:
        """Write and print a log message.

        If the parameter logging_message_path is not provided, the instance attribute
        self.logging_path, which is set during the Logger setup, is used. A message waiting in the
        buffer keeps the time it was logged. The profile file holds the bare messages.
        """
        if prio > self.logging_level:
            return
        if not use_profile_file:
            message = f"{datetime.now(timezone.utc).strftime(self.TIME_FORMAT)} {message}"
            print(str(LogPrio.get_prio_string(prio)) + ":" + message)
        if logging_message_path is None:
            logging_message_path = self.logging_path
        if logging_message_path is None:
            # No result directory yet: keep the message for setup() to write there.
            if use_profile_file:
                self.profile_buffer += message + "\n"
            else:
                self.log_buffer += message + "\n"
            return
        if not Path(logging_message_path).exists():
            Path(logging_message_path).mkdir(parents=True, exist_ok=True)
        filename = "profiling_timeuse.log" if use_profile_file else "hisim_simulation.log"
        file_path = str(Path(logging_message_path) / filename)
        # OSError only, as in setup(): a StrayWriteError propagates from the write that strayed.
        try:
            with open(file_path, "a", encoding="utf-8") as filestream:
                filestream.write(message + "\n")
        except OSError as error:
            print(f"The log file {file_path} could not be appended: {error}")


def current_logger() -> Logger:
    """Return the running calculation's logger, or the one outside every calculation."""
    return Logger.current()


@contextlib.contextmanager
def scoped_logger(logging_level: int | None = None, *, inherit_ambient: bool = False) -> Iterator[Logger]:
    """Bind a new logger for the ``with`` block and give the previous one back at its end.

    Example: a calculation takes over what was logged while its parameters were read, so the lines stand in its log file.

    A thread does not see the logger of the block that started it. Start it with ``contextvars.copy_context().run``;
    otherwise its lines go to the logger outside, and from there into the log of the next calculation.

    Args:
        logging_level: The new logger's level; the default level when omitted.
        inherit_ambient: Take over the level and the waiting messages of the logger outside every calculation. The logger
            outside starts anew then, with the default level. One that writes into a directory was used by an earlier run:
            nothing is taken over from it, and it lets go of that directory.

    Yields:
        The new logger.
    """
    fresh = Logger()
    outside = Logger.ambient()
    if inherit_ambient and outside.before_result_dir_created:
        fresh.logging_level = outside.logging_level
        fresh.log_buffer = outside.log_buffer
        fresh.profile_buffer = outside.profile_buffer
    if inherit_ambient:
        outside.reset()
    if logging_level is not None:
        fresh.logging_level = logging_level
    token = Logger._active.set(fresh)
    try:
        yield fresh
    finally:
        Logger._active.reset(token)


def console(message: str, *, error: bool = False, stream: TextIO | None = None) -> None:
    """Write a command's output line unchanged, without a log prefix or a log-file copy.

    Appends a trailing newline (as ``print`` does). Pass ``error=True`` to write to ``sys.stderr``
    instead of ``sys.stdout``, or pass ``stream`` to write to an explicit ``TextIO`` handle;
    combining ``error=True`` with an explicit ``stream`` raises ``ValueError``.
    """
    if error and stream is not None:
        raise ValueError("log.console() accepts either error=True or stream=..., not both")
    if stream is not None:
        print(message, file=stream)
    else:
        print(message, file=sys.stderr if error else sys.stdout)


def error(message: str, logging_message_path: str | None = None) -> None:
    """Log an error message."""
    current_logger().log(LogPrio.ERROR, message, logging_message_path, False)


def warning(message: str, logging_message_path: str | None = None) -> None:
    """Log a warning message."""
    current_logger().log(LogPrio.WARNING, message, logging_message_path, False)


def information(message: str, logging_message_path: str | None = None) -> None:
    """Log an information message."""
    current_logger().log(LogPrio.INFORMATION, message, logging_message_path, False)


def trace(message: str, logging_message_path: str | None = None) -> None:
    """Log a trace message."""
    current_logger().log(LogPrio.TRACE, message, logging_message_path, False)


def debug(message: str, logging_message_path: str | None = None) -> None:
    """Log a debug message."""
    current_logger().log(LogPrio.DEBUG, message, logging_message_path, False)


def profile(message: str, logging_message_path: str | None = None) -> None:
    """Log a profile message."""
    active = current_logger()
    active.log(LogPrio.PROFILE, message, logging_message_path, False)
    active.log(LogPrio.PROFILE, message, logging_message_path, True)


def log(prio: int, message: str, logging_message_path: str | None = None) -> None:
    """Write and print a log message."""
    current_logger().log(prio, message, logging_message_path)


def log_profile_file(message: str, logging_message_path: str | None = None) -> None:
    """Write log message to logfile."""
    current_logger().log(LogPrio.PROFILE, message, logging_message_path, True)
