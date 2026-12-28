"""Tests for the exclusive file locks (hisim/preparation/file_locks.py)."""

import fcntl
import os
import pathlib
import sys
import types

import pytest

from hisim.preparation.file_locks import FileLocks

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


def is_locked(path: pathlib.Path) -> bool:
    """Return whether somebody holds the lock of a file or directory, without waiting for it."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


def test_every_path_is_locked_during_the_block_and_free_after_an_exception(tmp_path: pathlib.Path) -> None:
    """Catches a path left out, or a lock that outlives the block it was taken for."""
    file = tmp_path / "entry.lock"
    file.touch()
    folder = tmp_path / "installation"
    folder.mkdir()

    with pytest.raises(RuntimeError, match="in the block"):
        with FileLocks.held([str(file), str(folder)], os.O_RDONLY):
            assert is_locked(file) and is_locked(folder)
            raise RuntimeError("in the block")

    assert not is_locked(file) and not is_locked(folder)


def test_a_lock_that_cannot_be_taken_is_an_error_and_frees_the_others(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a block that runs without its lock: for a missing file, a file system without locks, or a broken ``fcntl``."""
    first = tmp_path / "a.lock"
    first.touch()

    with pytest.raises(FileNotFoundError):
        with FileLocks.held([str(first), str(tmp_path / "missing.lock")], os.O_RDWR):
            pytest.fail("the block ran without its second lock")
    assert not is_locked(first)

    monkeypatch.setitem(sys.modules, "fcntl", types.ModuleType("fcntl"))
    with pytest.raises(AttributeError):
        with FileLocks.held([str(first)], os.O_RDWR):
            pytest.fail("the block ran without a lock")


def test_a_system_without_fcntl_runs_the_block_and_opens_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a Windows run that fails: it has no ``fcntl`` and cannot open a directory."""
    monkeypatch.setitem(sys.modules, "fcntl", None)
    with FileLocks.held(["no such file"], os.O_RDONLY):
        pass
