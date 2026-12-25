"""One calculation's lifetime: a fresh result directory, logger, write registry, and guard.

Every entry point that runs a calculation -- ``hisim_main``, ``run_energy_system`` (and with it
``hisim energy-system run``), the RenoVisor ``Calculation`` and the economics CLI's writing
commands -- opens exactly one :meth:`CalculationScope.open` around the whole of it. The scope does
four things:

1. **A result path provider and a logger of its own.** Both are bound for the length of the scope
   (:meth:`~hisim.result_path_provider.ResultPathProvider.scoped`, :func:`~hisim.log.scoped_logger`), so nothing
   passes from one calculation to the next. What a caller set up before the scope is taken over once: a provider
   configured for this calculation, the logging level and the messages logged so far. A directory the caller names
   (``run_directory``, a RenoVisor job directory) becomes the provider's answer for the whole calculation.
   A thread started inside the scope does not see them, unless it is started with ``contextvars.copy_context().run``.

2. **The registry.** The scope creates the calculation's
   :class:`~hisim.write_guard.CalculationDirectories`, the one list of the directories it may write
   in. The result path provider registers the result directory there as it creates or adopts it,
   the simulator and :class:`~hisim.caching.locations.CacheLocations` the cache directories. One
   calculation has one result directory of its own: a second simulator asking the provider for a
   fresh one within the same scope is refused (a directory the caller adopted is not such a claim).

3. **The write guard.** :class:`~hisim.write_guard.WriteGuard` refuses every write outside the
   registry's directories for the length of the scope; see that module for the rules.

4. **The list of in-memory state.** :mod:`hisim.calculation_state` lists every process-wide state under ``hisim/``. The
   part that belongs to one calculation is bound here and by :meth:`~hisim.write_guard.WriteGuard.calculation`.

A scope opened inside another is the same calculation: it registers its directory with the running
calculation's registry and changes nothing else -- its provider, logger and guard stay unchanged.

**The contract the caller relies on:** everything a calculation writes lands in its result directory
or in the cache directories, and nothing a later calculation needs is in the result directory -- the
caches, which a later calculation does need, live in the cache directories. A caller may therefore
copy what it wants out of the result directory and delete the directory whole.
"""

import contextlib
from pathlib import Path
from typing import Iterator, Optional, Sequence, Union

from hisim import log
from hisim.caching.settings import CacheSettings
from hisim.result_path_provider import ResultPathProvider
from hisim.write_guard import CalculationDirectories, GuardMode, WriteGuard


class CalculationScope:

    """Opens and closes one calculation; see the module docstring."""

    @classmethod
    @contextlib.contextmanager
    def open(
        cls,
        label: str,
        run_directory: Optional[Union[str, Path]] = None,
        cache_directories: Sequence[Optional[str]] = (),
        mode: Optional[Union[GuardMode, str]] = None,
        result_path_provider: Optional[ResultPathProvider] = None,
    ) -> Iterator[WriteGuard]:
        """Run the body as one calculation.

        Args:
            label: What the calculation is, for the guard's messages.
            run_directory: The directory the caller chose for the calculation (a RenoVisor job
                directory). It is created, adopted into the result path provider and registered.
                Without it the simulator obtains the directory from the provider as it always did,
                and the provider registers it.
            cache_directories: Cache directories the caller already knows.
            mode: The guard's mode; ``HISIM_WRITE_GUARD`` when omitted.
            result_path_provider: Optional pre-configured :class:`ResultPathProvider` instance to
                bind for this calculation instead of creating a fresh one.

        Yields:
            The active write guard; its ``directories`` are the calculation's registry.

        Raises:
            StrayWriteError: When the calculation wrote outside its directories.
            CalculationDirectoryError: When the run directory lies below ``hisim/inputs``.
            CacheSettingsError: When the environment sets a retired cache variable (``HISIM_CACHE_DIR``,
                ``HISIM_CACHE_SHARED_DIR``) or a cache variable holds a value that cannot be used.
        """
        # The cache settings are read once before anything else, so a stale or malformed cache
        # variable fails the calculation before it builds or simulates anything, not at the first
        # cache lookup deep inside a component.
        CacheSettings.from_environment()
        running = WriteGuard.active()
        if running is not None:
            # Already inside a calculation (an entry point calling another): this is the same
            # calculation, which keeps its provider, its logger and its guard.
            if run_directory is not None:
                running.directories.add_result_directory(run_directory)
            running.directories.add_cache_directories(cache_directories)
            yield running
            return
        directories = CalculationDirectories()
        # contextlib drives this generator to its end on exit and on error alike, so all three are released.
        with (  # pylint: disable=contextmanager-generator-missing-cleanup
            log.scoped_logger(inherit_ambient=True),
            ResultPathProvider.scoped(result_path_provider) as provider,
            WriteGuard.calculation(label=label, directories=directories, mode=mode) as guard,
        ):
            directories.add_cache_directories(cache_directories)
            if run_directory is not None:
                provider.adopt_directory(run_directory)
            yield guard
