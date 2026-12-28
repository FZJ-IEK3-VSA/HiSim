"""Exclusive locks on files, which keep two processes from doing the same work or using one installation at once."""

import contextlib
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
    @contextlib.contextmanager
    def held(paths: Sequence[str], open_flags: int) -> Iterator[None]:
        """Wait for the exclusive lock of every path, in the order given, and hold them all during the block.

        The operating system releases the locks of a process that ends, however it ends. A lock belongs to one opening
        of the file, so a second lock on the same path waits for the first even within one process, and for ever if the
        block itself asks for it. Windows has no ``fcntl``: nothing is opened or locked there. On any other system a
        lock that cannot be taken is an error.

        Args:
            paths: the files or directories to lock, each stated once.
            open_flags: how they are opened, ``os.O_RDONLY`` or ``os.O_RDWR``; a network file system may lock only what
                is open for writing.

        Raises:
            OSError: if a path cannot be opened or locked.
        """
        try:
            import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows
        except ModuleNotFoundError:
            yield
            return
        with contextlib.ExitStack() as opened:
            for path in paths:
                descriptor = os.open(path, open_flags)
                opened.callback(os.close, descriptor)
                fcntl.flock(descriptor, fcntl.LOCK_EX)  # released when the descriptor is closed
            yield
