"""The loop plan the Rust loop is built from, and a Python reference loop that runs a time step from it.

The Rust loop keeps the step values in one vector of floats and calls a component without a Rust twin back into
Python once per pass (roadmap/rust_ideas/renovisor_rust_engine_spec.md, §4.7). This module states that design in
Python, so it can be checked against the simulator before any Rust exists:

- :class:`LoopPlan` is what Python hands the Rust loop once, after the setup rules: the number of values, every
  component's output slots and input sources, the evaluation order and the loop's limits.
- :class:`ReferenceLoop` runs one time step from the plan as the Rust loop will: the values in a list of floats, and
  each component called with only its input sources and its own output slots copied into a value store of its own,
  its output slots copied back afterwards (gather and scatter).

``HISIM_ENGINE=reference`` makes a run use the reference loop for every time step (:func:`install`). It must give
every golden bit for bit; the Rust loop is then tested against it.

Terms. A *slot* is a position in the step values, the ``global_index`` of an output. A component's *input sources*
are the slots its inputs read, or None for an unconnected input.
"""

import dataclasses
import os
from typing import Any, List, Optional, Sequence, Tuple

from hisim import component as cp

#: The environment variable that chooses the loop: ``reference`` runs every time step through :class:`ReferenceLoop`.
ENGINE_VARIABLE = "HISIM_ENGINE"


@dataclasses.dataclass(frozen=True)
class ComponentPlan:
    """One component as the loop sees it: its name, kind, output slots and input sources."""

    #: The component's name.
    name: str
    #: Its kind base class's name, such as ``PhysicsComponent``.
    kind: str
    #: The slots of its outputs, in the order it declares them.
    output_slots: Tuple[int, ...]
    #: The slot each input reads, in the order it declares them; None for an unconnected input.
    input_sources: Tuple[Optional[int], ...]


@dataclasses.dataclass(frozen=True)
class LoopPlan:
    """What the loop needs to run a simulation's time steps, read once from a connected simulator.

    For example, a setup of a weather source, a controller and a heat pump has ``number_of_values`` equal to their
    outputs together, the components in the order added, and ``evaluation_order`` ``(0, 1, 2)``: the weather first,
    then the controller, then the heat pump.
    """

    #: How many values a time step holds: one per output of the run.
    number_of_values: int
    #: The components in the order added; ``i_save_state`` and ``i_doublecheck`` follow this order.
    components: Tuple[ComponentPlan, ...]
    #: The positions in :attr:`components` in the order a pass evaluates them (``Simulator.evaluation_plan``).
    evaluation_order: Tuple[int, ...]
    #: The most passes a time step may take before the run fails (``Simulator.maximum_passes_for_step_length``).
    maximum_passes: int
    #: How far a value may move in a pass for the step to count as converged.
    convergence_threshold: float
    #: The pass counter (0 for the first pass) above which ``force_convergence`` is true from the next pass on.
    forced_after_passes: int

    @classmethod
    def of(cls, simulator: Any) -> "LoopPlan":
        """Read the plan of a connected simulator."""
        wrappers = simulator.wrapped_components
        position_of = {id(wrapper): position for position, wrapper in enumerate(wrappers)}
        return cls(
            number_of_values=len(simulator.all_outputs),
            components=tuple(
                ComponentPlan(
                    name=wrapper.my_component.component_name,
                    kind=cp.ComponentKinds.of(type(wrapper.my_component)).__name__,
                    output_slots=tuple(output.global_index for output in wrapper.my_component.outputs),
                    input_sources=tuple(
                        None if component_input.source_output is None else component_input.source_output.global_index
                        for component_input in wrapper.my_component.inputs
                    ),
                )
                for wrapper in wrappers
            ),
            evaluation_order=tuple(position_of[id(wrapper)] for wrapper in simulator.evaluation_plan()),
            maximum_passes=simulator.maximum_passes_per_timestep,
            convergence_threshold=cp.SingleTimeStepValues.CONVERGENCE_THRESHOLD,
            forced_after_passes=simulator.FORCED_CONVERGENCE_AFTER_PASSES,
        )


class ReferenceLoop:
    """One time step run from a :class:`LoopPlan`, with every component called back (module docstring)."""

    def __init__(self, plan: LoopPlan, wrappers: Sequence[Any], seconds_per_timestep: int) -> None:
        self.plan = plan
        self.wrappers = list(wrappers)
        self.seconds_per_timestep = seconds_per_timestep
        #: Every component's own value store, reused from call to call as the Rust loop reuses its Python lists.
        self.stores = [cp.SingleTimeStepValues(plan.number_of_values) for _ in wrappers]
        #: The slots a component's call reads: its connected input sources and its own outputs.
        self.gathered = [
            tuple(sorted({slot for slot in component.input_sources if slot is not None} | set(component.output_slots)))
            for component in plan.components
        ]

    def step(self, timestep: int, previous: cp.SingleTimeStepValues) -> Tuple[cp.SingleTimeStepValues, int, bool]:
        """Run one time step from the values the step before converged to, as ``Simulator.process_one_timestep``.

        Returns:
            The converged values, the number of passes and whether the last pass was forced.

        Raises:
            ValueError: If the step has not converged within the plan's pass limit.
        """
        for wrapper in self.wrappers:
            wrapper.save_state()
        values: List[float] = previous.values[:]
        previous_values: List[float] = previous.values[:]
        passes = 0
        force_convergence = False
        while True:
            for position in self.plan.evaluation_order:
                self.call(position, timestep, values, force_convergence)
            converged = not any(abs(before - now) > self.plan.convergence_threshold for before, now in zip(previous_values, values))
            if passes > self.plan.forced_after_passes:
                force_convergence = True
            if passes > self.plan.maximum_passes:
                raise ValueError(
                    f"More than {self.plan.maximum_passes} passes in time step {timestep} ({self.seconds_per_timestep} s "
                    "steps) in the reference loop."
                )
            previous_values = values[:]
            passes += 1
            if converged:
                break
        result = cp.SingleTimeStepValues(self.plan.number_of_values)
        result.values = values
        for wrapper in self.wrappers:
            wrapper.doublecheck(timestep, result)
        return result, passes, force_convergence

    def call(self, position: int, timestep: int, values: List[float], force_convergence: bool) -> None:
        """Call one component back: copy the slots it reads into its store, run it, copy its outputs back."""
        store = self.stores[position]
        for slot in self.gathered[position]:
            store.values[slot] = values[slot]
        wrapper = self.wrappers[position]
        wrapper.restore_state()
        wrapper.calculate_component(timestep, store, force_convergence)
        for slot in self.plan.components[position].output_slots:
            values[slot] = store.values[slot]


def install(simulator: Any) -> Optional[LoopPlan]:
    """Make the simulator run its time steps through the reference loop when ``HISIM_ENGINE=reference``; return the
    plan, or None when the variable asks for nothing."""
    if os.environ.get(ENGINE_VARIABLE) != "reference":
        return None
    plan = LoopPlan.of(simulator)
    loop = ReferenceLoop(plan, simulator.wrapped_components, simulator._simulation_parameters.seconds_per_timestep)  # pylint: disable=protected-access
    simulator.process_one_timestep = loop.step
    return plan
