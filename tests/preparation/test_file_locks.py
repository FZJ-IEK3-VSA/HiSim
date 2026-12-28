"""Tests for the exclusive file locks (hisim/preparation/file_locks.py)."""

import importlib.abc
import importlib.machinery
import os
import pathlib
import sys
from types import ModuleType
from typing import Any, Iterator, Optional

import pytest

from hisim.preparation.file_locks import FileLocks
from tests.preparation.doubles import TimeLimit

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base

#: Windows has no such module, and the tests of the locks and of the disk cache are skipped there.
fcntl = pytest.importorskip("fcntl")


@pytest.fixture(name="time_limit", autouse=True)
def fixture_time_limit() -> Iterator[None]:
    """End a test that waits for a lock for ever."""
    with TimeLimit.on_the_block():
        yield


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


class BrokenFcntl(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """An ``fcntl`` that is there and cannot be imported, because a module it needs is missing."""

    def find_spec(self, fullname: str, _path: Any, _target: Any = None) -> Optional[importlib.machinery.ModuleSpec]:
        """Answer for ``fcntl`` only."""
        return importlib.machinery.ModuleSpec(fullname, self) if fullname == "fcntl" else None

    def exec_module(self, module: ModuleType) -> None:
        """Fail as the import of a missing module does."""
        raise ModuleNotFoundError(f"No module named 'something', which {module.__name__} needs")


def test_a_lock_that_cannot_be_taken_is_an_error_and_frees_the_others(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a block that runs without its lock, for a missing file or an ``fcntl`` that cannot be imported."""
    first = tmp_path / "a.lock"
    first.touch()

    with pytest.raises(FileNotFoundError):
        with FileLocks.held([str(first), str(tmp_path / "missing.lock")], os.O_RDWR):
            pytest.fail("the block ran without its second lock")
    assert not is_locked(first)

    monkeypatch.delitem(sys.modules, "fcntl")
    monkeypatch.setattr(sys, "meta_path", [BrokenFcntl(), *sys.meta_path])
    with pytest.raises(ModuleNotFoundError, match="something"):
        with FileLocks.held([str(first)], os.O_RDWR):
            pytest.fail("the block ran without a lock")


def test_a_path_stated_twice_is_refused(tmp_path: pathlib.Path) -> None:
    """Catches a process that waits for ever for a lock it holds itself."""
    path = tmp_path / "a.lock"
    path.touch()
    with pytest.raises(ValueError, match="stated once"):
        with FileLocks.held([str(path), str(path)], os.O_RDWR):
            pytest.fail("the block ran")


def test_a_system_without_fcntl_runs_the_block_and_opens_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a Windows run that fails: it has no ``fcntl`` and cannot open a directory."""
    assert FileLocks.are_available()
    monkeypatch.setitem(sys.modules, "fcntl", None)
    assert not FileLocks.are_available()
    with FileLocks.held(["no such file"], os.O_RDONLY):
        pass
