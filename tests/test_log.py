"""Tests for :mod:`hisim.log` priority helpers and :func:`hisim.log.console`.

Covers :meth:`LogPrio.get_prio_string` (mapping an ``int`` priority to its short
abbreviation, falling back to ``"???"`` for unknown keys), the :class:`LogPrio`
enum and ``LOGGING_DEFAULT_LEVEL`` constants, and :func:`hisim.log.console`
(stdout/stderr/stream routing, keyword-only options, and isolation from
``log.logger`` buffers and ``hisim_simulation.log``).
"""

import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from hisim import log
from hisim.log import LOGGING_DEFAULT_LEVEL, LogPrio


@pytest.mark.base
@pytest.mark.parametrize(
    ("prio", "expected"),
    [
        (LogPrio.ERROR, "ERR"),
        (LogPrio.WARNING, "WRN"),
        (LogPrio.INFORMATION, "IFO"),
        (LogPrio.DEBUG, "DBG"),
        (LogPrio.PROFILE, "PRF"),
        (LogPrio.TRACE, "TRC"),
    ],
)
def test_get_prio_string_known_priorities(prio: int, expected: str) -> None:
    """Each defined ``LogPrio`` value maps to its abbreviation."""

    assert LogPrio.get_prio_string(prio) == expected


@pytest.mark.base
@pytest.mark.parametrize(
    "unknown",
    [0, 7, -1, 999],
)
def test_get_prio_string_unknown_priorities(unknown: int) -> None:
    """Unknown / out-of-range integers return the ``"???"`` fallback."""

    assert LogPrio.get_prio_string(unknown) == "???"


@pytest.mark.base
def test_logprio_enum_and_default_level_contract() -> None:
    """Pin the numeric contract of the enum and default level constant."""

    assert int(LogPrio.ERROR) == 1
    assert int(LogPrio.TRACE) == 6
    assert LOGGING_DEFAULT_LEVEL == 3


@pytest.mark.base
def test_get_prio_string_accepts_bare_int_for_enum_members() -> None:
    """``get_prio_string`` is keyed on the enum member's ``int`` value.

    Passing the raw integer should produce the same result as passing the
    enum member, since the lookup dict uses ``LogPrio`` members (which are
    ``IntEnum`` instances) as keys.
    """

    for member in LogPrio:
        assert LogPrio.get_prio_string(int(member)) == LogPrio.get_prio_string(member)


@pytest.mark.base
def test_get_prio_string_is_side_effect_free() -> None:
    """``get_prio_string`` must not depend on or mutate module/class state."""

    level_before = log.Logger.logging_level
    path_before = log.Logger.logging_path
    buffer_before = log.Logger.log_buffer

    # Call with a known and an unknown value.
    LogPrio.get_prio_string(LogPrio.INFORMATION)
    LogPrio.get_prio_string(42)

    assert log.Logger.logging_level == level_before
    assert log.Logger.logging_path == path_before
    assert log.Logger.log_buffer == buffer_before


@pytest.mark.base
def test_console_writes_unchanged_text_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    """Console prints a command result without a prefix or a log-file copy."""
    before = (
        log.logger.logging_path,
        log.logger.log_buffer,
        log.logger.profile_buffer,
        log.logger.before_result_dir_created,
    )

    log.console("a result")

    captured = capsys.readouterr()
    assert captured.out == "a result\n"
    assert captured.err == ""
    assert (
        log.logger.logging_path,
        log.logger.log_buffer,
        log.logger.profile_buffer,
        log.logger.before_result_dir_created,
    ) == before


@pytest.mark.base
def test_console_writes_error_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    """Console sends error=True to stderr unchanged without touching logger state."""
    before = (log.logger.logging_path, log.logger.log_buffer, log.logger.profile_buffer)

    log.console("a problem", error=True)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "a problem\n"
    assert (log.logger.logging_path, log.logger.log_buffer, log.logger.profile_buffer) == before


@pytest.mark.base
def test_console_writes_to_given_stream_without_using_the_logger(capsys: pytest.CaptureFixture[str]) -> None:
    """Console writes to an explicit stream instead of stdout or stderr."""
    before = (log.logger.logging_path, log.logger.log_buffer, log.logger.profile_buffer)
    stream = io.StringIO()

    log.console("to the caller", stream=stream)

    assert stream.getvalue() == "to the caller\n"
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert (log.logger.logging_path, log.logger.log_buffer, log.logger.profile_buffer) == before


@pytest.mark.base
def test_console_does_not_write_to_log_file_after_setup(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Even after Logger.setup() opens hisim_simulation.log, log.console writes no log-file copy."""
    saved_state = (
        log.logger.logging_path,
        log.logger.logging_level,
        log.logger.before_result_dir_created,
        log.logger.log_buffer,
        log.logger.profile_buffer,
    )
    try:
        log.logger.reset()
        log.logger.setup(str(tmp_path))
        log_file = tmp_path / "hisim_simulation.log"
        before_text = log_file.read_text(encoding="utf-8")

        log.console("stdout line")
        log.console("stderr line", error=True)
        stream = io.StringIO()
        log.console("stream line", stream=stream)

        captured = capsys.readouterr()
        assert captured.out == "stdout line\n"
        assert captured.err == "stderr line\n"
        assert stream.getvalue() == "stream line\n"
        assert log_file.read_text(encoding="utf-8") == before_text
        assert log.logger.log_buffer == ""
    finally:
        (
            log.logger.logging_path,
            log.logger.logging_level,
            log.logger.before_result_dir_created,
            log.logger.log_buffer,
            log.logger.profile_buffer,
        ) = saved_state


@pytest.mark.base
def test_console_rejects_positional_options_and_conflicting_error_and_stream() -> None:
    """Keyword-only options prevent binding a stream to error, and error+stream raises ValueError."""
    stream = io.StringIO()
    console_fn: Any = log.console
    with pytest.raises(TypeError):
        console_fn("oops", stream)  # pylint: disable=too-many-function-args
    with pytest.raises(ValueError, match="error=True"):
        log.console("conflict", error=True, stream=stream)


@pytest.mark.base
def test_every_message_carries_the_time_it_was_logged(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """The console and the log file show the UTC time of the call, also for a message buffered before ``setup``."""

    class Clock(datetime):
        """A clock the test sets."""

        current = datetime(2026, 12, 22, 16, 8, 31, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz: Any = None) -> Any:
            """Return the set time; the logger must ask for UTC."""
            assert tz is timezone.utc
            return cls.current

    monkeypatch.setattr(log, "datetime", Clock)
    logger = log.Logger()
    logger.log(LogPrio.INFORMATION, "buffered")
    Clock.current = datetime(2026, 12, 22, 16, 9, 0, tzinfo=timezone.utc)
    logger.setup(str(tmp_path))
    logger.log(LogPrio.WARNING, "written")

    assert capsys.readouterr().out == "IFO:2026-12-22 16:08:31 buffered\nWRN:2026-12-22 16:09:00 written\n"
    assert (tmp_path / "hisim_simulation.log").read_text(encoding="utf-8") == "2026-12-22 16:08:31 buffered\n2026-12-22 16:09:00 written\n"
