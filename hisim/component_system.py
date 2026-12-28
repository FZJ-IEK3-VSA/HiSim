"""Plain system-level records and neutral simulator hooks shared across component_model, simulator, and setup_rules.

``AddedSystem`` describes a simulation's components as they were added to the simulator, before
preparation or input connection. ``BuiltSystem`` describes the components with their inputs
connected, before the first timestep. ``SimulationHooks`` defines the neutral callbacks a driver
installs on :class:`~hisim.simulator.Simulator` so that the simulator invokes setup-rule checks
without importing ``hisim.setup_rules``. All three live in the ``component_model`` module group.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Callable, FrozenSet, Optional, Tuple

if TYPE_CHECKING:
    from hisim.component import Component, ComponentOutput
    from hisim.contracts.setup_kind import SetupKind


@dataclass(frozen=True)
class AddedSystem:
    """The components of one run as they were added to the simulator, before the run prepares or connects them.

    The run hands it over first thing, so that a defect visible in the list of components alone (a class without a
    kind, a name used twice, a lifecycle-cost run with a class no cost model describes) or in what the run is asked for
    (lifecycle costs of more than a year) refuses the run before it prepares a result directory or a component.
    ``components`` are in the order they were added; ``outputs`` are the outputs registered so far, in the order of the
    result columns (a dynamic component grows more while it is connected); ``duration`` is the time the run simulates,
    for example 365 days, and has no default, because a missing one would pass as a run of no length;
    ``post_processing_options`` are the options the run's parameters request, members of ``PostProcessingOptions`` as
    ``SimulationParameters`` holds them, for example ``COMPUTE_LIFECYCLE_COSTS``.
    """

    components: Tuple[Component, ...]
    outputs: Tuple[ComponentOutput, ...]
    duration: timedelta
    post_processing_options: Tuple[int, ...] = ()


@dataclass(frozen=True)
class BuiltSystem:
    """The components of one run with their inputs connected, before the first step.

    ``components`` are in the order they were added to the simulator, which is the order of the result columns.
    ``outputs`` are the registered outputs, every result column in order, including those a dynamic component grew
    while it was connected; empty when the caller hands over only components (a test of one rule family).
    ``connects_automatically`` holds the names of the components that were added with ``connect_automatically=True``,
    whose default connections the run applied.
    """

    components: Tuple[Component, ...]
    outputs: Tuple[ComponentOutput, ...] = ()
    connects_automatically: FrozenSet[str] = frozenset()


@dataclass(frozen=True)
class SimulationHooks:
    """Neutral lifecycle callbacks attached to a :class:`~hisim.simulator.Simulator` by its driver.

    The simulator invokes these hooks without importing ``hisim.setup_rules``:
    - ``on_system_added(added, setup_kind)`` runs first in ``run_all_timesteps`` before preparing anything;
    - ``on_system_built(built, setup_kind)`` runs after preparation and input connection, before step 0;
    - ``on_results_ready(ppdt)`` runs after the timestep loop and ``prepare_post_processing`` and before
      ``PostProcessor.run``, returning an optional precomputed energy-balance report for post-processing.

    Use :meth:`unchecked` only when opting out of setup rules deliberately.
    """

    on_system_added: Callable[[AddedSystem, Optional[SetupKind]], None]
    on_system_built: Callable[[BuiltSystem, Optional[SetupKind]], None]
    #: Takes the ``PostProcessingDataTransfer`` and returns an ``Optional[EnergyBalanceReport]``; written as ``Any``
    #: because this module lies below the post-processing and may not name its types.
    on_results_ready: Callable[[Any], Any]

    @classmethod
    def unchecked(cls) -> SimulationHooks:
        """Return hooks that perform no checks; use only when explicitly opting out of setup rules."""
        return cls(
            on_system_added=lambda _added, _kind: None,
            on_system_built=lambda _built, _kind: None,
            on_results_ready=lambda _ppdt: None,
        )
