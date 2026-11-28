"""The Rust loop: the simulator's time steps run by the engine module, every component without a native twin called back.

``HISIM_ENGINE=rust`` replaces :meth:`Simulator.run_timestep_loop` by the engine module ``hisim_rust_engine``, built
from ``rust/hisim-engine`` and ``rust/python/hisim-rust-engine`` (roadmap/rust_ideas/renovisor_rust_engine_spec.md,
§4.7). ``HISIM_ENGINE=rust-standin`` uses :mod:`hisim.rust_engine.engine_standin` instead, which keeps the same
contract in Python, so this half is tested without Rust. Both must give the Python loop's result rows and pass counts
bit for bit. A run that asks for what only the Python loop offers (detailed iteration logging, the trace recorder, the
loop census) runs on the Python loop, with a log line.

Python builds a **loop plan** once, after the components are connected and the twins attached (:func:`plan_of`): the
number of values; per component in the order added its name, kind, output slots and input sources, and, for one the
engine runs natively, its twin's name and hand-over; the evaluation order; the number of steps and the pass limits.
A *slot* is a position in the step values, the ``global_index`` of an output.

**The engine module's contract**, kept by ``hisim_rust_engine`` and its stand-in alike:

``native_twins() -> list[str]``
    the names of the registered twins (:data:`hisim.rust_engine.twins.TWINS`) the engine runs natively.
``Loop(plan_json: str, components: list, hooks)``
    the loop of a plan (:func:`plan_json`). ``components[i]`` is the :class:`CallbackComponent` of the i-th component
    in the order added, or None where the plan runs it natively; ``hooks`` is a :class:`LoopHooks`.
``Loop.run() -> tuple[bytes, list[int]]``
    runs every time step and returns the result rows, row-major native-endian float64 (``timesteps`` rows of
    ``number_of_values``), and the passes each step took. An exception a callback or a hook raises propagates
    unchanged; a native twin's refusal raises ``ValueError("<Python class>: <message>")`` as in mixed mode; Ctrl-C
    (a pending ``KeyboardInterrupt``) is checked once per step.

**One time step**, as ``Simulator.process_one_timestep``:

1. The values are a copy of the row the step before converged to (all 0.0 for step 0); the previous values a second
   copy.
2. ``save_state()`` of every component in the order added.
3. A pass: for every position of the evaluation order, ``restore_state()``, then the step. For a callback component,
   first the slots it reads (its connected input sources and its own output slots) are written into its
   ``values`` list, then ``simulate(timestep, force_convergence)``, then its output slots are read back from
   ``values``. For a native twin, its inputs are the values of its input sources in order, 0.0 for an unconnected
   one; every output it sets is written into its slot, an output it leaves unset keeps its value.
4. The pass converged when no value moved by more than the threshold: ``abs(previous - current) > threshold`` for
   none, so a NaN counts as converged.
5. Then, converged or not: if the pass counter (0 for the first pass) exceeds ``forced_after_passes``,
   ``force_convergence`` is true from the next pass on; if it exceeds ``maximum_passes``,
   ``hooks.pass_limit(timestep, current, previous)`` raises the simulator's error (a hook that returns is a
   ``RuntimeError``); the current values become the previous ones; the counter grows by one. A converged pass ends the
   step.
6. ``hooks.doublecheck(timestep, row)`` once, with the converged values.
7. The converged values are the step's row. When more than 5 s of wall time passed since the loop started or since the
   last progress message, and the step is not step 0, ``hooks.progress(step, passes, last_step, force_convergence)``
   with the passes of the steps since the last message, and the step of the last message (0 at first).
"""

import datetime
import importlib
import json
import os
from types import ModuleType
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from hisim import component as cp
from hisim import log
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.rust_engine import census, trace, twins
from hisim.rust_engine.reference_loop import ENGINE_VARIABLE, LoopPlan

#: The values of ``HISIM_ENGINE`` this module serves, and the engine module each loads.
ENGINE_MODULES: Dict[str, str] = {"rust": "hisim_rust_engine", "rust-standin": "hisim.rust_engine.engine_standin"}


class CallbackComponent:
    """A component the engine calls back into Python, against a value store of its own.

    The engine writes the slots the component reads into :attr:`values`, calls :meth:`simulate` and reads the
    component's output slots back from :attr:`values`. The list is the store's own, so the component reads and writes
    it through the store as in the Python loop.
    """

    def __init__(self, wrapper: Any, number_of_values: int) -> None:
        self.wrapper = wrapper
        self.store = cp.SingleTimeStepValues(number_of_values)
        #: The list the engine writes before a call and reads after it.
        self.values: List[float] = self.store.values

    def save_state(self) -> None:
        """The component's ``i_save_state``."""
        self.wrapper.save_state()

    def restore_state(self) -> None:
        """The component's ``i_restore_state``."""
        self.wrapper.restore_state()

    def simulate(self, timestep: int, force_convergence: bool) -> None:
        """The component's ``i_simulate`` against its store."""
        self.wrapper.calculate_component(timestep, self.store, force_convergence)


class LoopHooks:
    """What the engine asks the simulator for: progress messages, the pass-limit error and the end-of-step checks."""

    def __init__(self, simulator: Any) -> None:
        self.simulator = simulator
        self.starttime = datetime.datetime.now()
        self.row_store = cp.SingleTimeStepValues(len(simulator.all_outputs))

    def progress(self, step: int, passes: int, last_step: int, force_convergence: bool) -> None:
        """Log the progress message and notify the progress callbacks (``Simulator.show_progress``)."""
        self.simulator.show_progress(self.starttime, step, passes, last_step, force_convergence)

    def pass_limit(self, timestep: int, current: Sequence[float], previous: Sequence[float]) -> None:
        """Raise the simulator's error of a step that has not converged within the pass limit.

        Raises:
            ValueError: Always (``Simulator.pass_limit_error``).
        """
        current_values = cp.SingleTimeStepValues(len(current))
        current_values.values = list(current)
        previous_values = cp.SingleTimeStepValues(len(previous))
        previous_values.values = list(previous)
        raise self.simulator.pass_limit_error(timestep, current_values, previous_values)

    def doublecheck(self, timestep: int, row: Sequence[float]) -> None:
        """Every component's ``i_doublecheck`` in the order added, with the step's converged values."""
        self.row_store.values = list(row)
        for wrapper in self.simulator.wrapped_components:
            wrapper.doublecheck(timestep, self.row_store)


def native_handover(component: Any, parameters: Any, native_names: Sequence[str]) -> Optional[Dict[str, Any]]:
    """The twin name and hand-over of a component the engine runs natively, or None to call it back.

    A component runs natively when its twin is switched on (``rust_twins``, ``HISIM_TWINS``) and the engine runs that
    twin natively. A component attached in mixed mode keeps the hand-over its shim was built from.
    """
    spec = twins.spec_for(component)
    if spec is None or spec.name not in native_names or spec not in twins.switched_on(parameters):
        return None
    shim = getattr(component, "rust_twin", None)
    handover = shim.handover if isinstance(shim, twins.MixedModeShim) else spec.handover(component)
    return {"twin": spec.name, "handover": handover}


def plan_of(simulator: Any, native_names: Sequence[str]) -> Dict[str, Any]:
    """The loop plan of a connected simulator (module docstring), JSON-ready.

    Raises:
        ValueError: If a native component's hand-over names other inputs or outputs than the plan.
    """
    plan = LoopPlan.of(simulator)
    parameters = simulator._simulation_parameters  # pylint: disable=protected-access
    components = []
    for wrapper, component_plan in zip(simulator.wrapped_components, plan.components):
        component = wrapper.my_component
        native = native_handover(component, parameters, native_names)
        if native is not None:
            handover = native["handover"]
            if handover["input_names"] != [i.field_name for i in component.inputs] or handover["output_names"] != [o.field_name for o in component.outputs]:
                raise ValueError(f"The hand-over of {component.component_name} names other ports than the component.")
        components.append(
            {
                "name": component_plan.name,
                "kind": component_plan.kind,
                "output_slots": list(component_plan.output_slots),
                "input_sources": list(component_plan.input_sources),
                "native": native,
            }
        )
    return {
        "number_of_values": plan.number_of_values,
        "timesteps": parameters.timesteps,
        "seconds_per_timestep": parameters.seconds_per_timestep,
        "maximum_passes": plan.maximum_passes,
        "convergence_threshold": plan.convergence_threshold,
        "forced_after_passes": plan.forced_after_passes,
        "evaluation_order": list(plan.evaluation_order),
        "components": components,
    }


def plan_json(plan: Dict[str, Any]) -> str:
    """The plan as strict JSON, a NaN or an infinity in a hand-over written as ``null`` (``twins.handover_json``)."""
    return twins.handover_json(plan)


class RustLoop:
    """:meth:`Simulator.run_timestep_loop` on the engine module: the plan crosses once, the rows come back once."""

    def __init__(self, simulator: Any, module: ModuleType) -> None:
        self.simulator = simulator
        self.module = module
        self.plan = plan_of(simulator, list(module.native_twins()))
        number_of_values = self.plan["number_of_values"]
        self.components = [
            None if entry["native"] is not None else CallbackComponent(wrapper, number_of_values)
            for wrapper, entry in zip(simulator.wrapped_components, self.plan["components"])
        ]

    def native_names(self) -> List[str]:
        """The components the engine runs natively, by name."""
        return [entry["name"] for entry in self.plan["components"] if entry["native"] is not None]

    def run(self) -> Tuple[np.ndarray, List[int]]:
        """Run every time step on the engine; return the result rows as a (timesteps, values) array and the pass counts.

        Raises:
            ValueError: If the engine returns another number of rows or values than the plan states.
        """
        loop = self.module.Loop(plan_json(self.plan), self.components, LoopHooks(self.simulator))
        data, pass_counts = loop.run()
        timesteps, number_of_values = self.plan["timesteps"], self.plan["number_of_values"]
        if len(data) != 8 * timesteps * number_of_values or len(pass_counts) != timesteps:
            raise ValueError(f"The engine returned {len(data)} bytes and {len(pass_counts)} pass counts for {timesteps} "
                             f"steps of {number_of_values} values.")
        rows = np.frombuffer(data, dtype=np.float64).reshape(timesteps, number_of_values)
        return rows, [int(passes) for passes in pass_counts]


def python_loop_reasons(simulator: Any) -> List[str]:
    """What the run asks for that only the Python loop offers; empty when the engine may run it."""
    reasons = []
    if PostProcessingOptions.PROVIDE_DETAILED_ITERATION_LOGGING in simulator._simulation_parameters.post_processing_options:  # pylint: disable=protected-access
        reasons.append("detailed iteration logging")
    if trace._RECORDERS:  # pylint: disable=protected-access
        reasons.append(f"the trace recorder ({trace.COMPONENTS_VARIABLE})")
    if census._CENSUSES:  # pylint: disable=protected-access
        reasons.append(f"the loop census ({census.CENSUS_VARIABLE})")
    return reasons


def install(simulator: Any) -> Optional[RustLoop]:
    """Make the simulator run its time steps on the engine module ``HISIM_ENGINE`` names.

    Returns the loop, or None when the variable asks for no engine or the run needs the Python loop.

    Raises:
        ModuleNotFoundError: If the engine module is not installed: a run that names the engine does not silently
            run Python instead.
    """
    name = os.environ.get(ENGINE_VARIABLE)
    if name not in ENGINE_MODULES:
        return None
    reasons = python_loop_reasons(simulator)
    if reasons:
        log.information(f"{ENGINE_VARIABLE}={name} asks for the Rust loop, but the run asks for {', '.join(reasons)}: "
                        "it runs on the Python loop.")
        return None
    loop = RustLoop(simulator, importlib.import_module(ENGINE_MODULES[name]))
    simulator.run_timestep_loop = loop.run
    log.information(f"Every time step runs on the engine {ENGINE_MODULES[name]} ({ENGINE_VARIABLE}={name}): "
                    f"{len(loop.plan['components'])} components, {loop.plan['number_of_values']} values, natively "
                    f"{loop.native_names() or 'none'}.")
    return loop


def describe(plan: Dict[str, Any]) -> str:
    """The plan without its hand-overs, for a log or a test's message."""
    stripped = dict(plan, components=[dict(entry, native=entry["native"] and entry["native"]["twin"]) for entry in plan["components"]])
    return json.dumps(stripped)
