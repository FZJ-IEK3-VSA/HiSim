"""A Python stand-in for a Rust twin: the twin contract (:mod:`hisim.rust_engine.twins`) served by the Python component.

It rebuilds the component from the hand-over alone and runs its own Python step. It tests the Python half without
any Rust: a run in mixed mode with the stand-in must give the same trace and the same results as a run without
mixed mode, and the component harnesses run their ``rust`` cases against it when no twin is built. For a run, a
module named like the twin that re-exports :class:`Twin` (``hisim_rust_heat_pump.py`` holding
``from hisim.rust_engine.standin import Twin``) on the Python path stands in for the Rust module.
"""

import datetime
import importlib
import json
import math
from typing import Any, Dict, List, Optional

from hisim.rust_engine.snapshot import StateSnapshot
from hisim.rust_engine.trace import PythonReplayTarget
from hisim.rust_engine.twins import TWINS, TwinSpec


def grow_dynamic_inputs(component: Any, entries: List[Dict[str, Any]]) -> None:
    """Create a rebuilt dynamic component's inputs again, under their recorded names (:func:`twins.dynamic_inputs`).

    The inputs are created as the wiring stage creates a resolved feed's, so their channels find them by their tags
    and sum them in the recorded order.
    """
    from hisim import loadtypes as lt  # pylint: disable=import-outside-toplevel
    from hisim.component import ComponentInput  # pylint: disable=import-outside-toplevel
    from hisim.dynamic_component import DynamicConnectionInput  # pylint: disable=import-outside-toplevel

    for entry in entries:
        tags = [getattr(lt, enum_name)[member] for enum_name, member in (tag.split(".") for tag in entry["tags"])]
        created = ComponentInput(component.component_name, entry["field_name"], lt.LoadTypes.ANY, lt.Units.ANY, False)
        created.src_object_name = entry["source_object_name"]
        created.src_field_name = entry["source_field_name"]
        component.inputs.append(created)
        setattr(component, entry["field_name"], created)
        component.my_component_inputs.append(
            DynamicConnectionInput(
                source_component_class=entry["field_name"],
                source_component_field_name=entry["source_field_name"],
                source_load_type=lt.LoadTypes.ANY,
                source_unit=lt.Units.ANY,
                source_tags=tags,
                source_weight=entry["weight"],
            )
        )


def grow_dynamic_outputs(component: Any, entries: List[Dict[str, Any]]) -> None:
    """Create a rebuilt dynamic component's outputs again, under their recorded names (:func:`twins.dynamic_outputs`).

    The outputs are created as the wiring creates them, with the tags and weights the dispatch lookups search.
    """
    from hisim import loadtypes as lt  # pylint: disable=import-outside-toplevel
    from hisim.component import ComponentOutput  # pylint: disable=import-outside-toplevel
    from hisim.dynamic_component import DynamicConnectionOutput  # pylint: disable=import-outside-toplevel

    for entry in entries:
        tags = [getattr(lt, enum_name)[member] for enum_name, member in (tag.split(".") for tag in entry["tags"])]
        load_type, unit = lt.LoadTypes[entry["load_type"]], lt.Units[entry["unit"]]
        created = ComponentOutput(component.component_name, entry["field_name"], load_type, unit,
                                  source_component_class=entry["source_component_class"], component_id=component.config.component_id)
        component.outputs.append(created)
        setattr(component, entry["field_name"], created)
        component.my_component_outputs.append(
            DynamicConnectionOutput(
                source_component_label=entry["field_name"],
                source_output_field_name=entry["field_name"],
                source_tags=tags,
                source_weight=entry["weight"],
                source_load_type=load_type,
                source_unit=unit,
                source_component_class=entry["source_component_class"],
                source_output_name_prefix=entry["name_prefix"],
                grown_by_a_default_connection=entry["grown_by_a_default_connection"],
            )
        )


def simulation_parameters_from(entry: Dict[str, Any]) -> Any:
    """The simulation parameters a whole component's hand-over carries (:func:`twins.simulation_parameters_of`)."""
    from hisim.simulationparameters import SimulationParameters  # pylint: disable=import-outside-toplevel

    return SimulationParameters(
        start_date=datetime.datetime.fromisoformat(entry["start_date"]),
        end_date=datetime.datetime.fromisoformat(entry["end_date"]),
        seconds_per_timestep=entry["seconds_per_timestep"],
        country=entry["country"],
        surplus_control=entry["surplus_control"],
        multiple_buildings=entry["multiple_buildings"],
        weather_year=entry["weather_year"],
        part_load_above_seconds=entry["part_load_above_seconds"],
    )


def is_whole(handover: Dict[str, Any]) -> bool:
    """Whether a hand-over is a whole component's: it carries the simulation parameters instead of Python's internals."""
    return "simulation_parameters" in handover


def component_from_handover(handover: Dict[str, Any]) -> Any:
    """Build the component a hand-over describes, from its configuration and step length (a whole component's: from
    its simulation parameters), with its dynamic inputs and outputs and, unless it is whole, what its twin's
    :attr:`TwinSpec.rebuild` sets."""
    from hisim.simulationparameters import SimulationParameters  # pylint: disable=import-outside-toplevel

    module_name, _, class_name = handover["class"].rpartition(".")
    component_class = getattr(importlib.import_module(module_name), class_name)
    config_module, _, config_name = handover["config_class"].rpartition(".")
    config = getattr(importlib.import_module(config_module), config_name).from_dict(handover["config"])
    if is_whole(handover):
        parameters = simulation_parameters_from(handover["simulation_parameters"])
    else:
        parameters = SimulationParameters.one_day_only(2021, handover["seconds_per_timestep"])
    component = component_class(my_simulation_parameters=parameters, config=config)
    grow_dynamic_inputs(component, handover.get("dynamic_inputs", []))
    names = [component_input.field_name for component_input in component.inputs]
    if names != handover["input_names"]:
        raise ValueError(f"The {class_name} rebuilt from its hand-over has the inputs {names}, the hand-over names {handover['input_names']}.")
    grow_dynamic_outputs(component, handover.get("dynamic_outputs", []))
    names = [output.field_name for output in component.outputs]
    if names != handover["output_names"]:
        raise ValueError(f"The {class_name} rebuilt from its hand-over has the outputs {names}, the hand-over names {handover['output_names']}.")
    spec = TWINS.get(handover["twin"])
    # A whole component is built from the run's own parameters, so it needs nothing restored from Python's internals.
    if spec is not None and spec.rebuild is not None and not is_whole(handover):
        spec.rebuild(component, handover)
    return component


class Twin:
    """The twin contract over a Python component built from the hand-over."""

    def __init__(self, handover_json: str) -> None:
        self.handover = json.loads(handover_json)
        self.component = component_from_handover(self.handover)
        kinds = self.handover["state_types"]
        # Strict JSON carries a NaN as null: a float state value that is null was NaN.
        attributes = {key: math.nan if value is None and kinds.get(key) == "float" else value for key, value in self.handover["attributes"].items()}
        StateSnapshot.restore(self.component, attributes, TwinSpec.state_keys(attributes))
        self.target = PythonReplayTarget(self.component)
        for component_input, connected in zip(self.component.inputs, self.handover["connected_inputs"]):
            if not connected:
                component_input.source_output = None
        if is_whole(self.handover):
            # A whole component prepares itself from its configuration, as the run prepared the one it stands for.
            self.component.i_prepare_simulation()

    def simulate(self, timestep: int, inputs: List[float], force_convergence: bool) -> List[Optional[float]]:
        """One step: the inputs in the hand-over's order in, the outputs in its order out, None where not set.

        Raises:
            ValueError: As a twin refuses (:mod:`hisim.rust_engine.twins`): the message starts with the class name of
                the error the Python step raised and a colon.
        """
        try:
            outputs = self.target.call(timestep, dict(zip(self.handover["input_names"], inputs)), force_convergence)
        except ValueError as error:
            raise ValueError(f"{type(error).__name__}: {error}") from error
        return [outputs.get(name) for name in self.handover["output_names"]]

    def save_state(self) -> None:
        """The component's ``i_save_state``."""
        self.component.i_save_state()

    def restore_state(self) -> None:
        """The component's ``i_restore_state``."""
        self.component.i_restore_state()

    def get_state(self) -> Dict[str, Any]:
        """The component's snapshot."""
        return StateSnapshot.take(self.component)

    def set_state(self, state: Dict[str, Any]) -> None:
        """Set the paths the component has; ignore the rest."""
        snapshot = StateSnapshot.take(self.component)
        StateSnapshot.restore(self.component, state, [key for key in state if key in snapshot])
