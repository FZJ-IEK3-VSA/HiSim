"""One calculation's lifetime: a fresh result directory, the registry of where it may write, and a guard.

Every entry point that runs a calculation -- ``hisim_main`` in both of its modes, ``run_energy_system``
(and with it ``hisim energy-system run``), the RenoVisor ``Calculation`` and the economics CLI's
writing commands -- opens exactly one :meth:`CalculationScope.open` around the whole of it. The
scope does four things (bead hisim-renovisor-translator-epc.23, owner decisions of 2026-09-26):

1. **A fresh result directory.** :class:`~hisim.result_path_provider.ResultPathProviderSingleton` is
   process-global, and a worker that runs several calculations in one process must never hand the
   second one the first one's directory. At the start of the scope the provider drops what an
   earlier calculation left in it (:meth:`~hisim.result_path_provider.ResultPathProviderSingleton.reset_if_stale`),
   and keeps a configuration a caller made *for this calculation* that nothing has used yet (a test
   choosing its directory, a building-sizer harness choosing a hash layout). At the end of the
   scope -- however it ends -- the provider is reset again, so a configuration is used by exactly
   one calculation. The logger, module-global as well, is reset with it. A directory the caller
   names (a RenoVisor job directory) is adopted into the provider, so the provider answers with it
   for the whole calculation.

2. **The registry.** The scope creates the calculation's
   :class:`~hisim.write_guard.CalculationDirectories`, the one list of the directories it may write
   in. The result path provider registers the result directory there as it creates or adopts it,
   the simulator and :class:`~hisim.caching.locations.CacheLocations` the cache directories. One
   calculation has one result directory of its own: a second simulator asking the provider for a
   fresh one within the same scope is refused (a directory the caller adopted is not such a claim).

3. **The write guard.** :class:`~hisim.write_guard.WriteGuard` refuses every write outside the
   registry's directories for the length of the scope; see that module for the rules.
4. **The in-memory state.** Files are not the only thing a calculation leaves behind: a logger
   target, a result path, a warn-once flag, a guard's context and a counter live in modules and
   survive the calculation that set them. :mod:`hisim.calculation_state` surveys every such piece
   of process-wide state, classifies it and holds the registry of resets. Each owner module
   registers its own reset there at import time (the logger's is recorded by the registry module,
   for the reason stated there); :func:`~hisim.calculation_state.reset_per_calculation_state`
   is the single call at the start of this scope that runs them all. The registry is a ``leaves``
   module because this scope's group may not import the components, the postprocessing, the
   economics or the RenoVisor translator that own most of that state. The end-of-calculation reset
   of the result path provider and the logger stays in the ``finally`` below, so a calculation also
   leaves nothing behind when a caller keeps the process alive without opening another scope.

A scope opened inside another is the same calculation: it registers its directory with the running
calculation's registry and changes nothing else -- no in-memory state is reset.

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
from hisim.calculation_state import reset_per_calculation_state
from hisim.result_path_provider import ResultPathProviderSingleton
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
        # One reset point for every per-calculation item of the survey: the logger, the result path
        # provider, the guard, the instance counter and the warn-once flags. Each owner registered
        # its own reset when its module was imported, so the scope reaches into no other module.
        reset_per_calculation_state()
        directories = CalculationDirectories()
        try:
            # contextlib drives this generator to its end on exit and on error alike, so the guard's
            # own exit always runs.
            with WriteGuard.calculation(  # pylint: disable=contextmanager-generator-missing-cleanup
                label=label, directories=directories, mode=mode
            ) as guard:
                directories.add_cache_directories(cache_directories)
                if run_directory is not None:
                    ResultPathProviderSingleton().adopt_directory(run_directory)
                yield guard
        finally:
            # The existing end-of-calculation reset stays: a process may never open another scope.
            ResultPathProviderSingleton.reset()
            log.reset_for_calculation()
