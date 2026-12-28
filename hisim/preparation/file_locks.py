"""Exclusive locks on files, which keep two processes from doing the same work or using one installation at once."""

import contextlib
import importlib.util
import os
from typing import Iterator, Sequence

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class FileLocks:
    """Holds exclusive ``flock`` locks on files or directories that exist."""

    @staticmethod
    def are_available() -> bool:
        """Return whether the system has ``fcntl``, with which files are locked: Windows has not, Linux and macOS have."""
        return importlib.util.find_spec("fcntl") is not None

    @classmethod
    @contextlib.contextmanager
    def held(cls, paths: Sequence[str], open_flags: int) -> Iterator[None]:
        """Wait for the exclusive lock of every path, in the order given, and hold them all during the block.

        The operating system releases the locks of a process that ends, however it ends. A lock belongs to one opening
        of the file, so a second lock on the same path waits for the first even within one process, and for ever if the
        block itself asks for it. Without ``fcntl`` (:meth:`are_available`) nothing is opened or locked. With it, a
        lock that cannot be taken is an error, and so is an ``fcntl`` that cannot be imported.

        Args:
            paths: the files or directories to lock, each stated once.
            open_flags: how they are opened, ``os.O_RDONLY`` or ``os.O_RDWR``; a network file system may lock only what
                is open for writing.

        Raises:
            ValueError: if a path is stated twice; its second lock would wait for its first for ever.
            OSError: if a path cannot be opened or locked.
        """
        if len(set(paths)) != len(paths):
            raise ValueError(f"Each path to lock must be stated once: {list(paths)}")
        if not cls.are_available():
            yield
            return
        import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows

        with contextlib.ExitStack() as opened:
            for path in paths:
                descriptor = os.open(path, open_flags)
                opened.callback(os.close, descriptor)
                fcntl.flock(descriptor, fcntl.LOCK_EX)  # released when the descriptor is closed
            yield
