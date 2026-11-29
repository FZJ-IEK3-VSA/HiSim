"""The wired system a run without Python computes its loop plan from, and Python's plan to check it against.

The loop plan (:func:`hisim.rust_engine.rust_loop.plan_of`) is what the Rust loop runs from: the slot of every
output, the slot every input reads, the order a pass evaluates the components in and the loop's limits. Today Python
computes it from a built simulator. A run without Python (``roadmap/rust_ideas/renovisor_rust_engine_spec.md``
§4.8, bead 4fhq.35) computes it from the components it built and the wires it made. This module writes down, as
JSON, exactly what that computation starts from (:func:`wired_system_of`), and the part of Python's plan it has to
reproduce (:func:`loop_plan_of`).

The *wired system* holds, read off a built and connected simulator:

- ``seconds_per_timestep``: the step length, which sets the pass limit;
- ``components``: every component in the order added, each with its ``name``, its ``class_name``
  (:meth:`~hisim.component.Component.get_classname`), its ``kind`` (the kind base class's name,
  :meth:`~hisim.component.ComponentKinds.of`), its ``outputs`` in the order the component holds them, each with its
  ``field_name`` and its ``source_component_class`` (the class name of the component a dynamic output stands for,
  None for most outputs), and its ``inputs`` in the order declared, each with its ``field_name`` and its ``source``:
  the ``component`` and ``output`` it reads (the source component's name and the output's field name), or None for
  an input that stayed unconnected.

Everything else in the plan is computed from that, and is what a Rust implementation computes:

- the slots: outputs are registered component by component in the order added, each in the order the component
  holds them, and an output gets the next slot unless its ``source_component_class`` names a class no component
  added before it has (:meth:`hisim.component_wrapper.ComponentWrapper.register_component_outputs`); a skipped
  output keeps the slot -1 (``ComponentOutput.global_index`` as constructed). ``number_of_values`` is the number of
  slots given;
- the input sources: the slot of the output an input reads, None where it reads none;
- the evaluation order and its cycles (:meth:`hisim.simulator.Simulator.evaluation_order_of`,
  :mod:`hisim.evaluation_order`);
- the pass limit (:meth:`hisim.simulator.Simulator.maximum_passes_for_step_length`), the convergence threshold and
  the pass after which a step is forced.

An energy-system file connects every wire before it adds the components (``EnergySystemExecutor.connect``), so every
output a component grows while it is wired exists when it is registered. A Python setup that connects automatically
registers the outputs grown while wiring afterwards
(:meth:`~hisim.component_wrapper.ComponentWrapper.register_outputs_grown_while_wiring`); this module describes the
files' systems and refuses a simulator built that way.
"""

from typing import Any, Dict, List, Optional

from hisim import component as cp
from hisim.rust_engine.reference_loop import LoopPlan


def wired_system_of(simulator: Any) -> Dict[str, Any]:
    """Return the wired system of a built and connected simulator (module docstring), JSON-ready.

    Args:
        simulator: A simulator built from an energy-system file (``build_energy_system``), not yet run.

    Returns:
        The step length and every component in the order added, with its kind, outputs and connected inputs.

    Raises:
        ValueError: If a component was added with automatic connection, whose grown outputs register after the others.
    """
    automatic = [wrapper.my_component.component_name for wrapper in simulator.wrapped_components if wrapper.connect_automatically]
    if automatic:
        raise ValueError(f"The wired system describes systems wired before they are added; these connect automatically: {automatic}.")
    return {
        "seconds_per_timestep": simulator._simulation_parameters.seconds_per_timestep,  # pylint: disable=protected-access
        "components": [component_entry(wrapper.my_component) for wrapper in simulator.wrapped_components],
    }


def component_entry(component: cp.Component) -> Dict[str, Any]:
    """Return one component of the wired system: its name, class, kind, outputs and inputs."""
    return {
        "name": component.component_name,
        "class_name": component.get_classname(),
        "kind": cp.ComponentKinds.of(type(component)).__name__,
        "outputs": [
            {"field_name": output.field_name, "source_component_class": output.source_component_class} for output in component.outputs
        ],
        "inputs": [{"field_name": component_input.field_name, "source": source_of(component_input)} for component_input in component.inputs],
    }


def source_of(component_input: cp.ComponentInput) -> Optional[Dict[str, str]]:
    """Return the output an input reads, by its component's name and its field name; None for an unconnected input."""
    output = component_input.source_output
    if output is None:
        return None
    return {"component": output.component_name, "output": output.field_name}


def loop_plan_of(simulator: Any) -> Dict[str, Any]:
    """Return the part of the loop plan a run without Python computes from the wired system, JSON-ready.

    The fields of :func:`hisim.rust_engine.rust_loop.plan_of` that follow from the wiring, without the run's length
    and the native twins' hand-overs, plus the cycles of the evaluation order, which the setup rules ``CB-12`` and
    ``CB-13`` report.

    Args:
        simulator: A simulator built from an energy-system file, not yet run.

    Returns:
        ``number_of_values``, ``components`` (name, kind, output slots, input sources), ``evaluation_order``,
        ``physics_cycles``, ``l2_cycles``, ``maximum_passes``, ``convergence_threshold`` and ``forced_after_passes``.
    """
    plan = LoopPlan.of(simulator)
    order = simulator.evaluation_order_of([wrapper.my_component for wrapper in simulator.wrapped_components])
    components: List[Dict[str, Any]] = [
        {
            "name": component.name,
            "kind": component.kind,
            "output_slots": list(component.output_slots),
            "input_sources": list(component.input_sources),
        }
        for component in plan.components
    ]
    return {
        "number_of_values": plan.number_of_values,
        "components": components,
        "evaluation_order": list(plan.evaluation_order),
        "physics_cycles": [list(cycle) for cycle in order.physics_cycles],
        "l2_cycles": [list(cycle) for cycle in order.l2_cycles],
        "maximum_passes": plan.maximum_passes,
        "convergence_threshold": plan.convergence_threshold,
        "forced_after_passes": plan.forced_after_passes,
    }


def plan_from_wired_system(wired_system: Dict[str, Any]) -> Dict[str, Any]:
    """Return the loop plan computed from a wired system alone, as a run without Python computes it (the stand-in).

    The Python statement of the computation a Rust implementation makes (module docstring), written only from the
    JSON, so that its agreement with :func:`loop_plan_of` on every golden setup proves that the wired system holds
    everything the plan needs. The evaluation order is Python's own (:meth:`Simulator.evaluation_positions`).

    Args:
        wired_system: A wired system (:func:`wired_system_of`).

    Returns:
        The plan of :func:`loop_plan_of`.

    Raises:
        ValueError: If a kind is none of the simulator's, or an input reads an output no component of the system has.
    """
    from hisim.simulator import Simulator  # pylint: disable=import-outside-toplevel  # the simulator imports this package

    entries = wired_system["components"]
    kind_of = {kind.__name__: kind for kind in Simulator.EVALUATION_ORDER_OF_KINDS}
    unknown = sorted({entry["kind"] for entry in entries} - set(kind_of))
    if unknown:
        raise ValueError(f"The wired system names kinds the simulator does not evaluate: {unknown}.")
    slots: List[List[int]] = []
    number_of_values = 0
    classes_so_far: set = set()
    for entry in entries:
        component_slots = []
        for output in entry["outputs"]:
            source_class = output["source_component_class"]
            if source_class is not None and source_class not in classes_so_far:
                component_slots.append(-1)
                continue
            component_slots.append(number_of_values)
            number_of_values += 1
        slots.append(component_slots)
        classes_so_far.add(entry["class_name"])
    output_at = {
        (entry["name"], output["field_name"]): (position, slots[position][index])
        for position, entry in enumerate(entries)
        for index, output in enumerate(entry["outputs"])
    }
    input_sources: List[List[Optional[int]]] = []
    sources: List[frozenset] = []
    for entry in entries:
        component_sources: List[Optional[int]] = []
        positions = set()
        for component_input in entry["inputs"]:
            source = component_input["source"]
            if source is None:
                component_sources.append(None)
                continue
            key = (source["component"], source["output"])
            if key not in output_at:
                raise ValueError(f"The input {entry['name']} # {component_input['field_name']} reads {key[0]} # {key[1]}, which no component has.")
            position, slot = output_at[key]
            component_sources.append(slot)
            positions.add(position)
        input_sources.append(component_sources)
        sources.append(frozenset(positions))
    order = Simulator.evaluation_positions([kind_of[entry["kind"]] for entry in entries], sources)
    return {
        "number_of_values": number_of_values,
        "components": [
            {"name": entry["name"], "kind": entry["kind"], "output_slots": slots[position], "input_sources": input_sources[position]}
            for position, entry in enumerate(entries)
        ],
        "evaluation_order": list(order.positions),
        "physics_cycles": [list(cycle) for cycle in order.physics_cycles],
        "l2_cycles": [list(cycle) for cycle in order.l2_cycles],
        "maximum_passes": Simulator.maximum_passes_for_step_length(wired_system["seconds_per_timestep"]),
        "convergence_threshold": cp.SingleTimeStepValues.CONVERGENCE_THRESHOLD,
        "forced_after_passes": Simulator.FORCED_CONVERGENCE_AFTER_PASSES,
    }
