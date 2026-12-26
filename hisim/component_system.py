"""Plain system-level records shared across the component model, simulator, and setup rules.

``AddedSystem`` describes a simulation's components as they were added to the simulator, before
preparation or input connection. ``BuiltSystem`` describes the components with their inputs
connected, before the first timestep. Both live in the ``component_model`` module group so that
both ``hisim.simulator`` and ``hisim.setup_rules`` can exchange them without importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, FrozenSet, Tuple

if TYPE_CHECKING:
    from hisim.component import Component, ComponentOutput


@dataclass(frozen=True)
class AddedSystem:
    """The components of one run as they were added to the simulator, before the run prepares or connects them.

    The run hands it over first thing, so that a defect visible in the list of components alone (a class without a
    kind, a name used twice, a lifecycle-cost run with a class no cost model describes) refuses the run before it
    prepares a result directory or a component. ``components`` are in the order they were added; ``outputs`` are the
    outputs registered so far, in the order of the result columns (a dynamic component grows more while it is
    connected); ``post_processing_options`` are the options the run's parameters request, members of
    ``PostProcessingOptions`` as ``SimulationParameters`` holds them, for example ``COMPUTE_LIFECYCLE_COSTS``.
    """

    components: Tuple[Component, ...]
    outputs: Tuple[ComponentOutput, ...]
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
