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
import os
import types
from typing import Any, Callable, Dict, List, Optional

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
        load_type, unit = lt.LoadTypes[entry["load_type"]], lt.Units[entry["unit"]]
        created = ComponentInput(component.component_name, entry["field_name"], load_type, unit, False)
        created.src_object_name = entry["source_object_name"]
        created.src_field_name = entry["source_field_name"]
        component.inputs.append(created)
        setattr(component, entry["field_name"], created)
        component.my_component_inputs.append(
            DynamicConnectionInput(
                source_component_class=entry["field_name"],
                source_component_field_name=entry["source_field_name"],
                source_load_type=load_type,
                source_unit=unit,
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


def connect_recorded_sources(component: Any, entries: List[Dict[str, Any]]) -> None:
    """Feed every input of a rebuilt component from an output like the one it read (:func:`twins.input_sources`).

    The output stands in for the wire's far end: it carries the recorded load type, unit and energy port, so that a
    component reading its sources' ports (the electricity meter's factors and refusals) derives from them what it did
    in the run. An input the run wired to nothing keeps no source.
    """
    from hisim import loadtypes as lt  # pylint: disable=import-outside-toplevel
    from hisim.component import ComponentOutput  # pylint: disable=import-outside-toplevel
    from hisim.config import ComponentID  # pylint: disable=import-outside-toplevel
    from hisim.energy_port import EnergyPort  # pylint: disable=import-outside-toplevel

    for component_input, entry in zip(component.inputs, entries):
        if entry["load_type"] is None:
            component_input.source_output = None
            continue
        recorded = entry["energy_port"]
        port = None if recorded is None else EnergyPort(
            role=lt.EnergyRole[recorded["role"]],
            carrier=lt.EnergyBalanceCarrier[recorded["carrier"]],
            environment=None if recorded["environment"] is None else lt.EnvironmentNode[recorded["environment"]],
            negated=recorded["negated"],
        )
        component_input.source_output = ComponentOutput("Source", component_input.field_name, lt.LoadTypes[entry["load_type"]],
                                                        lt.Units[entry["unit"]], component_id=ComponentID("Source"), energy_port=port)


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
        cache_directories=list(entry.get("cache_directories") or []) or None,
    )



#: The keys under which ``Weather.i_prepare_simulation`` publishes its series over the run's window, by the attribute
#: ``Weather.read_series`` fills from the processed series' columns.
WEATHER_RUN_WINDOW_ATTRIBUTES: Dict[str, str] = {
    "weather_run_window_temperature_outside_in_celsius": "temperature_list",
    "weather_run_window_diffuse_horizontal_irradiance_in_watt_per_square_meter": "dhi_list",
    "weather_run_window_direct_normal_irradiance_in_watt_per_square_meter": "dni_list",
    "weather_run_window_direct_normal_irradiance_extra_in_watt_per_square_meter": "dniextra_list",
    "weather_run_window_global_horizontal_irradiance_in_watt_per_square_meter": "ghi_list",
    "weather_run_window_azimuth_in_degrees": "azimuth_list",
    "weather_run_window_apparent_zenith_in_degrees": "apparent_zenith_list",
    "weather_run_window_wind_speed_in_meter_per_second": "wind_speed_list",
}


def weather_run_window_from_cache(component: Any, handover: Dict[str, Any]) -> Dict[str, Any]:
    """The weather's run-window series, as its preparation publishes them, read from its cache entry by the digest the
    hand-over carries (D19, D20).

    A whole PV system or building rebuilt in Python from its hand-over prepares as Python's does, and that reads the
    eight series from the simulation repository (as the producer's payload; the key holds only the weather's digest).
    The hand-over does not carry them: D20 keeps tables out of the repository, and the Rust side reads them only to
    compute a missing entry. They are the processed series of the weather whose key digest the hand-over carries, cut
    to the run's window as ``Weather.i_prepare_simulation`` cuts them, with Python's own reader and window lookup.

    Raises:
        ValueError: If no cache directory of the run holds a validated entry under the digest.
    """
    # pylint: disable=import-outside-toplevel
    import pandas as pd

    from hisim.caching.local import CacheEntryMetadata
    from hisim.window_offset import WindowOffset

    # The stand-in names the component modules it rebuilds by string, as it loads every component class it stands in for.
    ProducedFrame = importlib.import_module("hisim.components.weather.calculation").ProducedFrame  # pylint: disable=invalid-name
    Weather = importlib.import_module("hisim.components.weather.weather").Weather  # pylint: disable=invalid-name

    digest = handover["repository"][Weather.SERIES_ARTIFACT_KEY]
    parameters = component.my_simulation_parameters
    filename = f"weather_series_{digest}.cache"
    paths = [os.path.join(directory, filename) for directory in parameters.cache_locations().directories]
    path = next((candidate for candidate in paths if CacheEntryMetadata.describes(candidate)), None)
    if path is None:
        raise ValueError(f"No cache directory of the run holds the weather's series {filename}: looked in {paths}.")
    frame = pd.read_csv(path, sep=",", decimal=".", encoding="cp1252", index_col=ProducedFrame.INDEX_NAME,
                        parse_dates=[ProducedFrame.INDEX_NAME])
    weather = types.SimpleNamespace(LIST_ATTRIBUTE_PER_COLUMN=Weather.LIST_ATTRIBUTE_PER_COLUMN, my_simulation_parameters=parameters)
    Weather.read_series(weather, frame, path)  # type: ignore[arg-type]
    weather.window_offset_in_timesteps = WindowOffset.resolve(
        labels=weather.standard_time_labels, window_start=parameters.start_date, timesteps=parameters.timesteps,
        seconds_per_timestep=parameters.seconds_per_timestep, source=f"The weather series of {path}")
    return {key: Weather.run_window_of(weather, getattr(weather, attribute))  # type: ignore[arg-type]
            for key, attribute in WEATHER_RUN_WINDOW_ATTRIBUTES.items()}


#: The stand-in's repository hooks by the name :attr:`hisim.rust_engine.twins.TwinSpec.standin_repository` gives them.
STANDIN_REPOSITORIES: Dict[str, Callable[[Any, Dict[str, Any]], Dict[str, Any]]] = {
    "weather_run_window": weather_run_window_from_cache,
}


def is_whole(handover: Dict[str, Any]) -> bool:
    """Whether a hand-over is a whole component's: it carries the simulation parameters instead of Python's internals."""
    return "simulation_parameters" in handover


def component_from_handover(handover: Dict[str, Any]) -> Any:
    """Build the component a hand-over describes, from its configuration and step length (a whole component's: from
    its simulation parameters), with its dynamic inputs and outputs and, if it is whole, its inputs fed from outputs like
    the ones they read (:func:`connect_recorded_sources`), else what its twin's :attr:`TwinSpec.rebuild` sets."""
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
    if is_whole(handover) and "input_sources" in handover:
        connect_recorded_sources(component, handover["input_sources"])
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
        self.target = PythonReplayTarget(self.component, self.handover["connected_inputs"])
        if is_whole(self.handover):
            # A whole component prepares itself from its configuration, as the run prepared the one it stands for. What
            # it publishes into the simulation repository (the weather's run-window series) is for the run's other
            # components, which read the run's own: the stand-in's goes into a repository of its own.
            from hisim.sim_repository import SimRepository  # pylint: disable=import-outside-toplevel

            repository = SimRepository()
            # The entries it declares it reads, as the run's repository held them (D20).
            for key, value in self.handover.get("repository", {}).items():
                repository.set_entry(key, value)
            spec = TWINS.get(self.handover.get("twin", ""))
            if spec is not None and spec.standin_repository is not None:
                for key, value in STANDIN_REPOSITORIES[spec.standin_repository](self.component, self.handover).items():
                    repository.set_entry(key, value)
            self.component.set_sim_repo(repository)
            self.component.i_prepare_simulation()

    def published(self) -> str:
        """The simulation repository entries the component declares it publishes (D20), as JSON object text, as a twin gives them."""
        spec = TWINS.get(self.handover.get("twin", ""))
        repository = getattr(self.component, "simulation_repository", None)
        keys = spec.publishes if spec is not None else ()
        return json.dumps({key: repository.get_entry(key) for key in keys if repository is not None and repository.entry_exists(key)})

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
