"""The Rust twins HiSim knows, and the mixed mode that runs one inside the Python simulator.

A twin is a Python extension module, built from ``rust/`` with maturin, that computes one component's step. In
**mixed mode** the Python simulator runs as always, and a component whose twin is switched on hands its step to the
twin: ``HISIM_TWINS=heat_pump`` (comma separated names of :data:`TWINS`) makes every
``MoreAdvancedHeatPumpHPLib`` of a run delegate ``i_simulate``, ``i_save_state`` and ``i_restore_state`` to
``hisim_rust_heat_pump.Twin``. Everything else stays the Python component's: its ports and wiring, its preparation,
its configuration and its KPI and cost hooks, which read the results and the configuration only. Mixed mode is for
the pilot and the component harnesses (``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, §4.3); it is no faster
than Python, since every call crosses into Rust and back.

**The contract a twin module implements**, the same for every twin:

``Twin(handover_json: str)``
    builds the twin from the hand-over (:meth:`TwinSpec.handover`): the configuration, the simulation's step length,
    the input and output names in their order, which inputs are connected (a component may treat an unconnected
    input differently from one that reads 0.0), the component's attributes after preparation, its state paths with
    the kind of each (``state_types``), and what is particular to the class (the heat pump's hplib parameters). It is
    built once the system is wired. The text is strict JSON (:func:`handover_json`): a NaN or an infinity is
    ``null``.
``simulate(timestep: int, inputs: list[float], force_convergence: bool) -> list[float | None]``
    one ``i_simulate``: the inputs in the order of ``input_names`` (0.0 for an unconnected one), the outputs in the
    order of ``output_names``, ``None`` for an output the step does not set. A refusal is a ``ValueError`` whose
    message starts with the Python exception's class name and a colon.
``save_state()`` and ``restore_state()``
    ``i_save_state`` and ``i_restore_state``.
``get_state() -> dict`` and ``set_state(state: dict)``
    the state under the snapshot's dotted paths (:class:`~hisim.rust_engine.snapshot.StateSnapshot`), at least the
    ``state_paths`` of the hand-over; ``set_state`` ignores paths it does not model. The replay of a trace uses them.

**A whole component** (:attr:`TwinSpec.whole`, D18 of the spec) is built from the component's interface only: its
hand-over carries the configuration, the run's simulation parameters (:func:`simulation_parameters_of`) and its ports
as wired (the input and output names, which inputs are connected; for a ``DynamicComponent`` also its grown ports
and what each input reads, :func:`ports_as_wired`), and empty ``attributes``, ``state_paths`` and ``state_types`` and
no extra. What ``__init__`` and ``i_prepare_simulation`` derive, the Rust component derives
itself. It is checked by its behaviour: the harness cases and the traces replayed in order from the start
(:func:`hisim.rust_engine.trace.replay_in_order`), with no state set from Python; ``get_state`` and ``set_state``
stay for debugging and are not part of its check.
"""

import dataclasses
import importlib
import json
import math
import os
import types
import typing
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

from hisim import log
from hisim.rust_engine.snapshot import StateSnapshot
from hisim.rust_engine.trace import ReplayTarget

TWINS_VARIABLE = "HISIM_TWINS"

#: The Python type of a state value, by the name ``state_types`` gives it.
STATE_KINDS: Dict[type, str] = {bool: "bool", int: "int", float: "float", str: "str"}


def _declared_type(parent: Any, name: str) -> Optional[type]:
    """Return the type a dataclass annotates its field ``name`` with, Optional unwrapped, or None if it declares none.

    Only a plain ``bool``, ``int``, ``float`` or ``str`` (or one of them in ``Optional``) counts as declared.
    """
    if not dataclasses.is_dataclass(parent):
        return None
    hint = typing.get_type_hints(type(parent)).get(name)
    arguments = [argument for argument in typing.get_args(hint) if argument is not types.NoneType] if typing.get_origin(hint) is typing.Union else [hint]
    return arguments[0] if len(arguments) == 1 and arguments[0] in STATE_KINDS else None


def _kind_of_value(value: Any) -> Optional[str]:
    """The kind of a state value: ``bool``, ``int``, ``float`` or ``str``, or None for anything else.

    An enum with an int or str mixin counts as its value's kind, as the snapshot keeps it (``HeatPumpSpaceHeatingMode``
    is an int); a bool is a bool, not an int.
    """
    for kind_type in (bool, int, float, str):
        if isinstance(value, kind_type):
            return STATE_KINDS[kind_type]
    return None


def state_types(component: Any, attributes: Dict[str, Any], paths: Sequence[str]) -> Dict[str, str]:
    """Return the kind (``bool``, ``int``, ``float`` or ``str``) of each state path, as Python declares it.

    The kind comes from the annotation of the dataclass field the path ends in, so a field declared ``float`` is a
    float even while its value is the int ``0`` it was initialised with (the heat pump's state starts with ints in
    every field); a path into a plain object, such as hplib's ``delta_t``, or a ``NamedTuple`` takes the kind of its
    value. A path the snapshot left out takes the kind of its live value: the snapshot walks an object once, so of two
    attributes that hold the same record (an explicit-state controller's two state references after a save) only the
    first appears. A twin keeps these kinds in ``get_state``, so its snapshot compares with Python's.

    Args:
        component: The component the paths start at.
        attributes: Its snapshot (:meth:`StateSnapshot.take`).
        paths: The state paths.

    Raises:
        ValueError: If a path's kind is neither declared nor readable from a bool, int, float or str value.
    """
    kinds = {}
    for path in paths:
        *parents, name = path.split(".")
        parent = component
        for step in parents:
            parent = getattr(parent, step)
        declared = _declared_type(parent, name)
        value = attributes[path] if path in attributes else getattr(parent, name, None)
        kind = STATE_KINDS.get(declared) if declared is not None else _kind_of_value(value)
        if kind is None:
            raise ValueError(f"The state path {path} of {type(component).__qualname__} holds {value!r}, whose kind is "
                             f"neither annotated nor one of {sorted(STATE_KINDS.values())}.")
        kinds[path] = kind
    return kinds


def _non_finite_as_null(value: Any) -> Any:
    """Return ``value`` with every NaN and infinity, in any list or dict below it, replaced by None."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _non_finite_as_null(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_non_finite_as_null(item) for item in value]
    return value


def handover_json(handover: Dict[str, Any]) -> str:
    """Return a hand-over as strict JSON, a NaN or an infinity written as ``null``.

    ``json.dumps`` writes a NaN as the bare token ``NaN``, which strict parsers such as Rust's ``serde_json`` refuse;
    hplib's parameter row holds NaN for the columns a model lacks. A twin reads ``null`` as NaN where it expects a
    number.
    """
    return json.dumps(_non_finite_as_null(handover), allow_nan=False)


def heat_pump_extra(component: Any) -> Dict[str, Any]:
    """What the heat pump's twin needs beyond the common hand-over: the SCOP calibration.

    ``scop_calibration_factors`` maps each application to its factor; empty for a machine without a stated SCOP.
    hplib's fitted coefficients are not repeated here: the attributes hold them as hplib's ``HeatPump`` does after
    ``__init__`` (``heatpump.hplib_heat_pump.p1_cop``, ...), the values the Python step computes with.
    """
    return {
        "scop_calibration_factors": {application.value: factor for application, factor in component.scop_calibration.factors.items()},
    }


def dynamic_inputs(component: Any) -> List[Dict[str, Any]]:
    """The dynamic inputs of a ``DynamicComponent`` in the order they were created, so a stand-in can grow them again.

    Each entry holds the input's field name, its own load type and unit (the ``ComponentInput``'s, by member names,
    which a component may check against its channel's, as the gas meter does), its source component and output, its
    weight and its tags (``InandOutputType.HEAT_TO_BUILDING``); the summation order of a channel follows from them
    (``DynamicComponent.get_dynamic_inputs``).
    """
    entries = []
    for element in getattr(component, "my_component_inputs", []):
        created = getattr(component, element.source_component_class)
        entries.append({
            "field_name": created.field_name,
            "load_type": created.loadtype.name,
            "unit": created.unit.name,
            "source_object_name": created.src_object_name,
            "source_field_name": element.source_component_field_name,
            "weight": element.source_weight,
            "tags": [f"{type(tag).__name__}.{tag.name}" for tag in element.source_tags],
        })
    return entries


def _energy_port_entry(port: Any) -> Optional[Dict[str, Any]]:
    """An energy port as the hand-over carries it, by enum names, or None for no port."""
    if port is None:
        return None
    return {
        "role": port.role.name,
        "carrier": port.carrier.name,
        "environment": None if port.environment is None else port.environment.name,
        "negated": bool(port.negated),
    }


def input_sources(component: Any) -> List[Dict[str, Any]]:
    """What each input of a component reads, in the order of its inputs: the far end of every wire.

    Each entry holds the source component's and output's names the input was wired to (None for an input wired to
    nothing), and, for a connected input, the load type and unit of the output it reads and that output's energy port
    (:class:`hisim.energy_port.EnergyPort`, None when it declares none). These are facts of the wiring, not of the
    component: the electricity meter reads each input with the factor its source's port implies (-1 for a port
    published with the opposite sign of its role), and refuses a port it does not meter.
    """
    entries = []
    for component_input in component.inputs:
        source = component_input.source_output
        entries.append({
            "source_object_name": component_input.src_object_name,
            "source_field_name": component_input.src_field_name,
            "load_type": None if source is None else source.load_type.name,
            "unit": None if source is None else source.unit.name,
            "energy_port": None if source is None else _energy_port_entry(source.energy_port),
        })
    return entries


def ports_as_wired(component: Any) -> Dict[str, Any]:
    """What a whole dynamic component's hand-over carries of its wiring beyond the port names (D18, §4.9 of the spec).

    A ``DynamicComponent``'s ports grow with the wiring: ``dynamic_inputs`` and ``dynamic_outputs`` are the grown
    ports in the order they were created, with their tags and weights, from which the component's channels and its
    ranking follow (:meth:`hisim.dynamic_component.DynamicComponent.get_dynamic_inputs`); ``input_sources`` is what
    every input reads (:func:`input_sources`). A component that is not dynamic carries none of them: its ports are its
    own declaration.
    """
    from hisim.dynamic_component import DynamicComponent  # pylint: disable=import-outside-toplevel

    if not isinstance(component, DynamicComponent):
        return {}
    return {
        "dynamic_inputs": dynamic_inputs(component),
        "dynamic_outputs": dynamic_outputs(component),
        "input_sources": input_sources(component),
    }


def building_extra(component: Any) -> Dict[str, Any]:
    """What the building's twin needs beyond the common hand-over: its solar gains and its device-heat inputs.

    ``solar_heat_gain_through_windows_in_watt`` is the series the Python step indexes by timestep, one value per
    timestep of the run. The building fetches it at its first step; the hand-over fetches it now and sets it on the
    component, as that step would, so that a trace's baseline holds it once instead of every call recording it as
    changed. The attributes leave it out (:attr:`TwinSpec.not_attributes`). ``device_heat_input_names`` are the
    inputs of the device-heat channel in the order the step sums them; ``dynamic_inputs`` lets a stand-in grow them
    again.
    """
    if component.solar_heat_gain_through_windows is None:
        component.solar_heat_gain_through_windows = component.fetch_solar_heat_gains_through_windows()
    series = component.solar_heat_gain_through_windows
    return {
        "solar_heat_gain_through_windows_in_watt": [float(value) for value in series],
        "device_heat_input_names": [port.field_name for port in component.get_channel_inputs(component.DEVICE_HEAT_CHANNEL)],
        "dynamic_inputs": dynamic_inputs(component),
    }


def building_rebuild(component: Any, handover: Dict[str, Any]) -> None:
    """Give a building rebuilt from its hand-over the solar gains of the hand-over instead of fetching them."""
    component.solar_heat_gain_through_windows = list(handover["solar_heat_gain_through_windows_in_watt"])


def dhw_storage_extra(component: Any) -> Dict[str, Any]:
    """What the hot-water tank's twin needs beyond the common hand-over: the input its standby loss is computed against.

    ``surrounding_temperature_input`` is the one of the tank's three temperature inputs that its installation location
    picks (``SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION``), a mapping of the class the attributes do
    not hold. The tank's constants (``tank.*``) and its location are in the attributes.
    """
    return {"surrounding_temperature_input": component.surrounding_temperature_channel.field_name}


def hot_water_storage_extra(component: Any) -> Dict[str, Any]:
    """What the space-heating buffer's twin needs beyond the common hand-over: where it stands, said in two facts.

    ``surrounding_temperature_input_name`` is the one of the three temperature inputs the installation location picks
    (``SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION``), the temperature the standby loss is computed against;
    ``releases_into_heated_zone`` says whether that loss goes on ``HeatToHeatedZoneInWatt`` (true) or on
    ``HeatLossInWatt``.
    """
    return {
        "surrounding_temperature_input_name": component.surrounding_temperature_channel.field_name,
        "releases_into_heated_zone": bool(component.installation_location.releases_into_heated_zone),
    }


def hot_water_storage_rebuild(component: Any, handover: Dict[str, Any]) -> None:
    """Give a buffer rebuilt from its hand-over the model its run chose, which follows from the run's part-load threshold."""
    component.runs_start_of_step_node = bool(handover["attributes"]["runs_start_of_step_node"])


def dynamic_outputs(component: Any) -> List[Dict[str, Any]]:
    """The dynamic outputs of a ``DynamicComponent`` in the order they were created, so a stand-in can grow them again.

    Each entry holds the output's field name, its load type and unit, its tags and weight (what the dispatch lookups
    ``get_all_dynamic_outputs`` search), the class of the participant it steers, the prefix it was named from and
    whether a default connection grew it (:class:`hisim.dynamic_component.DynamicConnectionOutput`).
    """
    entries = []
    for element in getattr(component, "my_component_outputs", []):
        created = getattr(component, element.source_component_label)
        entries.append({
            "field_name": created.field_name,
            "load_type": created.load_type.name,
            "unit": created.unit.name,
            "weight": element.source_weight,
            "tags": [f"{type(tag).__name__}.{tag.name}" for tag in element.source_tags],
            "source_component_class": element.source_component_class,
            "name_prefix": element.source_output_name_prefix,
            "grown_by_a_default_connection": element.grown_by_a_default_connection,
        })
    return entries


#: The attributes the energy manager derives from its wiring at its first step (``i_simulate`` at timestep 0):
#: :func:`ems_wiring` sets them when the hand-over is taken, and the hand-over carries them by name instead.
EMS_WIRING_ATTRIBUTES = (
    "inputs_sorted",
    "component_types_sorted",
    "outputs_sorted",
    "production_inputs",
    "consumption_uncontrolled_inputs",
    "consumption_ems_controlled_inputs",
    "battery_charging_limit_inputs",
    "heat_pump_information",
)


def ems_wiring(component: Any) -> Optional[str]:
    """Do what the energy manager's first step does with its wiring, now; return the refusal it raises, or None.

    ``L2GenericEnergyManagementSystem.i_simulate`` ranks its participants and pairs its battery-limit and heat-pump
    inputs at timestep 0 (``sort_source_weights_and_components``, ``pair_battery_charging_limit_inputs``,
    ``pair_heat_pump_information_inputs``), from the wiring alone. Doing it when the hand-over is taken gives the
    twin the result by name, and a component rebuilt from the hand-over the same lists as the step would, so a trace
    that starts after timestep 0 replays on it; the first step then computes the same lists again. A wiring the step
    refuses is not set: the refusal (``"ValueError: ..."``) goes into the hand-over, and the twin raises it at
    timestep 0 as the step does.
    """
    try:
        (inputs_sorted, component_types_sorted, outputs_sorted, production_inputs, consumption_uncontrolled_inputs,
         consumption_ems_controlled_inputs) = component.sort_source_weights_and_components()
        battery_charging_limit_inputs = component.pair_battery_charging_limit_inputs(inputs_sorted, component_types_sorted)
        heat_pump_information = component.pair_heat_pump_information_inputs(inputs_sorted, component_types_sorted)
    except ValueError as error:
        return f"{type(error).__name__}: {error}"
    component.inputs_sorted = inputs_sorted
    component.component_types_sorted = component_types_sorted
    component.outputs_sorted = outputs_sorted
    component.production_inputs = production_inputs
    component.consumption_uncontrolled_inputs = consumption_uncontrolled_inputs
    component.consumption_ems_controlled_inputs = consumption_ems_controlled_inputs
    component.battery_charging_limit_inputs = battery_charging_limit_inputs
    component.heat_pump_information = heat_pump_information
    return None


def _field_name(port: Any) -> Optional[str]:
    """A port's field name, or None for no port."""
    return None if port is None else port.field_name


def ems_extra(component: Any) -> Dict[str, Any]:
    """What the energy manager's twin needs beyond the common hand-over: what its first step derives from the wiring.

    All by input and output name: the ranked participants (``ranked_input_names``, their component types by enum
    name, the component each input reads from, and ``ranked_output_names``, the dispatch outputs in the order the
    step pairs them by position); the inputs of the production, uncontrolled and controlled consumption channels in
    their summation order; each battery's charging-limit inputs by the battery's component name; the heat pump's
    information inputs (None without a ranked space-heating heat pump); and ``wiring_refusal``, the error the first
    step raises instead (None when it raises none), in which case the lists are empty. ``dynamic_inputs`` and
    ``dynamic_outputs`` let a stand-in grow the ports again.
    """
    refusal = ems_wiring(component)
    information = None if refusal is not None else component.heat_pump_information
    ranked = [] if refusal is not None else component.inputs_sorted
    return {
        "wiring_refusal": refusal,
        "ranked_input_names": [port.field_name for port in ranked],
        "ranked_component_types": [] if refusal is not None else [component_type.name for component_type in component.component_types_sorted],
        "ranked_input_sources": [port.src_object_name for port in ranked],
        "ranked_output_names": [] if refusal is not None else [port.field_name for port in component.outputs_sorted],
        "production_input_names": [] if refusal is not None else [port.field_name for port in component.production_inputs],
        "consumption_uncontrolled_input_names": [] if refusal is not None else [port.field_name for port in component.consumption_uncontrolled_inputs],
        "consumption_ems_controlled_input_names": [] if refusal is not None else [port.field_name for port in component.consumption_ems_controlled_inputs],
        "battery_charging_limit_input_names": {} if refusal is not None else {
            battery: {"maximum": limits.maximum_charging_power_in_watt.field_name, "minimum": limits.minimum_charging_power_in_watt.field_name}
            for battery, limits in component.battery_charging_limit_inputs.items()
        },
        "heat_pump_information": None if information is None else {
            "full_load": information.full_load_electrical_power_in_watt.field_name,
            "minimum_load": information.minimum_load_electrical_power_in_watt.field_name,
            "own_need": information.own_need_electrical_power_in_watt.field_name,
            "hot_water_charge_is_own_need": _field_name(information.hot_water_charge_is_own_need),
            "hot_water_draw": _field_name(information.hot_water_draw_in_watt),
        },
        "dynamic_inputs": dynamic_inputs(component),
        "dynamic_outputs": dynamic_outputs(component),
    }


def ems_rebuild(component: Any, handover: Dict[str, Any]) -> None:
    """Give an energy manager rebuilt from its hand-over the wiring its first step derives (:func:`ems_wiring`)."""
    del handover
    ems_wiring(component)


#: The attributes the electricity meter derives from its wiring at its first step (``readings_sorted`` false):
#: :func:`meter_wiring` sets them when the hand-over is taken, and the hand-over carries them by name instead.
METER_WIRING_ATTRIBUTES = (
    "production_readings",
    "consumption_readings",
    "readings_sorted",
    "production_inputs_building",
    "consumption_inputs_building",
)


def meter_wiring(component: Any) -> Optional[str]:
    """Do what the electricity meter's first step does with its wiring, now; return the refusal it raises, or None.

    ``ElectricityMeter.i_simulate`` reads its two channels at its first step (``readings_of_channel``): each input in
    the channel's summation order with the factor its value is read with, -1 for a port published with the opposite
    sign of its role (the battery's ``DischargingPower``), from the energy port of the output the input reads, which
    only the wiring knows. It also looks up the building-tagged inputs a district meter sums. Doing it when the
    hand-over is taken gives the twin the result by name, and a component rebuilt from the hand-over the same lists
    (:func:`meter_rebuild`). A wiring the step refuses (an input that reads a port the meter does not read) is not
    set: the refusal (``"ValueError: ..."``) goes into the hand-over, and the twin raises it at every step, as the
    Python step does.
    """
    from hisim import loadtypes as lt  # pylint: disable=import-outside-toplevel

    try:
        production = component.readings_of_channel(component.PRODUCTION_CHANNEL)
        consumption = component.readings_of_channel(component.CONSUMPTION_UNCONTROLLED_CHANNEL)
    except ValueError as error:
        return f"{type(error).__name__}: {error}"
    component.production_readings = production
    component.consumption_readings = consumption
    component.production_inputs_building = component.get_dynamic_inputs(tags=[lt.InandOutputType.ELECTRICITY_PRODUCTION, lt.ComponentType.BUILDINGS])
    component.consumption_inputs_building = component.get_dynamic_inputs(
        tags=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED, lt.ComponentType.BUILDINGS])
    component.readings_sorted = True
    return None


def meter_extra(component: Any) -> Dict[str, Any]:
    """What the electricity meter's twin needs beyond the common hand-over: what its first step derives from the wiring.

    All by input name, in the order the step sums them: ``production_readings`` and ``consumption_readings``, each an
    input with its factor (1.0, or -1.0 for a port published with the opposite sign of its role), summed with
    ``math.fsum``; ``production_inputs_building`` and ``consumption_inputs_building``, the inputs a district meter
    sums with a plain ``sum`` into its two building outputs; ``is_district``, whether the meter's building is a
    district (``lt.DistrictNames.is_district``), which adds those two outputs; and ``wiring_refusal``, the error the
    first step raises instead (None when it raises none), in which case the lists are empty. ``dynamic_inputs`` lets
    a stand-in grow the inputs again.
    """
    from hisim import loadtypes as lt  # pylint: disable=import-outside-toplevel

    refusal = meter_wiring(component)

    def readings(entries: List[Any]) -> List[Dict[str, Any]]:
        return [] if refusal is not None else [{"input": port.field_name, "factor": float(factor)} for port, factor in entries]

    def names(ports: List[Any]) -> List[str]:
        return [] if refusal is not None else [port.field_name for port in ports]

    return {
        "wiring_refusal": refusal,
        "production_readings": readings(component.production_readings),
        "consumption_readings": readings(component.consumption_readings),
        "production_inputs_building": names(component.production_inputs_building),
        "consumption_inputs_building": names(component.consumption_inputs_building),
        "is_district": bool(lt.DistrictNames.is_district(component.config.component_id.building)),
        "dynamic_inputs": dynamic_inputs(component),
    }


def meter_rebuild(component: Any, handover: Dict[str, Any]) -> None:
    """Give an electricity meter rebuilt from its hand-over the readings its first step derives (:func:`meter_wiring`).

    A rebuilt meter's inputs read no output, so it cannot find the energy ports the factors come from; it takes the
    readings from the hand-over by input name. For a wiring the step refuses, its step raises the recorded refusal.
    """
    refusal = handover["wiring_refusal"]
    if refusal is not None:
        message = refusal.split(": ", 1)[1]

        def refuse(channel_key: str) -> List[Any]:
            del channel_key
            raise ValueError(message)

        component.readings_of_channel = refuse
        return
    by_name = {port.field_name: port for port in component.inputs}
    component.production_readings = [(by_name[entry["input"]], entry["factor"]) for entry in handover["production_readings"]]
    component.consumption_readings = [(by_name[entry["input"]], entry["factor"]) for entry in handover["consumption_readings"]]
    component.production_inputs_building = [by_name[name] for name in handover["production_inputs_building"]]
    component.consumption_inputs_building = [by_name[name] for name in handover["consumption_inputs_building"]]
    component.readings_sorted = True


def explicit_state_paths(fields: Sequence[str]) -> List[str]:
    """The state paths of an explicit-state controller whose state record has ``fields``: both of its references.

    :class:`hisim.explicit_state_controller.ExplicitStateController` keeps its whole memory in two references to one
    ``NamedTuple`` type, the state every unforced pass decides from (``state_at_step_start``) and the state of the last
    unforced pass (``state_of_last_free_pass``), which a forced pass republishes and the next save commits. A field of
    a dataclass inside the record is one path per field (``hot_water_priority_timer.charge_time_in_seconds``).
    """
    return [f"{reference}.{name}" for reference in ("state_at_step_start", "state_of_last_free_pass") for name in fields]


#: The fields of the space-heating controller's state record, ``HeatPumpSpaceHeatingControllerState``.
HEAT_PUMP_CONTROLLER_SH_STATE_FIELDS = (
    "mode",
    "requested_part_load_ratio_sh",
    "target_temperature_sh_in_celsius",
    "mode_without_raise",
    "part_load_ratio_without_raise_sh",
    "own_need_electrical_power_in_watt",
)

#: The fields of the hot-water controller's state record, ``HeatPumpDhwControllerState``, its priority timer by field.
HEAT_PUMP_CONTROLLER_DHW_STATE_FIELDS = (
    "charge",
    "commanded_charge",
    "hot_water_priority_timer.charge_time_in_seconds",
    "hot_water_priority_timer.space_heating_interval_left_in_seconds",
    "hot_water_priority_timer.charge_interrupted",
    "supply_temperature_set_for_dhw_in_celsius",
    "charge_without_raise",
)


def heat_pump_controller_sh_extra(component: Any) -> Dict[str, Any]:
    """What the space-heating controller's twin needs beyond the common hand-over: the name its ratio refusal gives.

    ``actual_ratio_input_fullname`` is the full name of the actual-ratio input (``"<component> # ActualPartLoadRatioSh"``),
    which the refusal of an actual ratio outside [0, 1] names (``StartOfStepPartLoadControl.actual_ratio``). Whether
    the step runs part load is in the attributes (``space_heating_part_load.runs_part_load``), whether the buffer is
    wired in ``connected_inputs`` (both end-temperature inputs connected), the control law, the band and the building's
    set temperature in the attributes and the configuration.
    """
    return {"actual_ratio_input_fullname": component.space_heating_part_load.actual_ratio_channel.fullname}


def heat_pump_controller_dhw_extra(component: Any) -> Dict[str, Any]:
    """What the hot-water controller's twin needs beyond the common hand-over: nothing; it is a function taking the
    component, as every :attr:`TwinSpec.extra` is. The band, the charge end and the priority times are in the
    configuration, the step length in ``seconds_per_timestep``."""
    del component
    return {}


#: The parameters of bslib's ``ACBatMod`` the AC-coupled battery's step computes with, by their bslib attribute names.
BSLIB_MODEL_PARAMETERS = (
    "_E_BAT",
    "_P_AC2BAT_IN",
    "_P_BAT2AC_OUT",
    "_ETA_BAT",
    "_AC2BAT_A_IN",
    "_AC2BAT_B_IN",
    "_AC2BAT_C_IN",
    "_BAT2AC_A_OUT",
    "_BAT2AC_B_OUT",
    "_BAT2AC_C_OUT",
    "_SOC_THRESHOLD",
    "_P_AC2BAT_DEV",
    "_P_BAT2AC_DEV",
    "_P_SYS_SOC0_DC",
    "_P_SYS_SOC0_AC",
    "_P_SYS_SOC1_DC",
    "_P_SYS_SOC1_AC",
    "_P_PERI_AC",
    "_P_AC2BAT_MIN",
    "_P_BAT2AC_MIN",
    "_CORR_FACTOR",
)


def battery_extra(component: Any) -> Dict[str, Any]:
    """What the battery's twin needs beyond the common hand-over: bslib's model of it and where its losses go.

    ``bslib_parameters`` are the numbers bslib's ``ACBatMod`` computes with, read from its private attributes after
    ``__init__`` (the snapshot leaves private attributes out), so a generic system's custom capacity and inverter
    power are already applied: ``E_BAT`` in Wh, the powers in W, ``ETA_BAT`` from 0 to 1. ``bslib_generic`` says
    whether the system is generic, which scales the conversion losses by the inverter power in kW;
    ``bslib_recharge_hysteresis_set`` is bslib's own ``_threshold`` flag, which lives in the bslib object and not in the
    component's state; ``bslib_version`` names the release whose equations the twin mirrors.
    ``releases_into_heated_zone`` says whether the losses go on ``HeatToHeatedZoneInWatt`` (true) or ``HeatLossInWatt``.
    """
    from importlib import metadata  # pylint: disable=import-outside-toplevel

    battery = component.ac_coupled_battery_object
    # pylint: disable=protected-access
    parameters = {name.lstrip("_"): float(getattr(battery, name)) for name in BSLIB_MODEL_PARAMETERS}
    generic = battery._ACBatMod__parameter["Manufacturer (PE)"] == "Generic"
    hysteresis = bool(battery._threshold)
    # pylint: enable=protected-access
    return {
        "bslib_version": metadata.version("bslib"),
        "bslib_generic": generic,
        "bslib_parameters": parameters,
        "bslib_recharge_hysteresis_set": hysteresis,
        "releases_into_heated_zone": bool(component.installation_location.releases_into_heated_zone),
    }


def heating_curve_extra(component: Any) -> Dict[str, Any]:
    """What the heating curve's twin needs beyond the common hand-over: nothing; it is a function taking the component,
    as every :attr:`TwinSpec.extra` is. The resolved room set temperature, design day and threshold and the emitter's
    design point are in the attributes (``room_set_temperature_in_celsius``, ``emitter_design.*``), the floor of the
    cooling branch is the class constant ``MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS`` (19 °C)."""
    del component
    return {}


#: The fields of the heat distribution controller's state record, ``HeatDistributionControllerState``.
HEAT_DISTRIBUTION_CONTROLLER_STATE_FIELDS = ("valve_mode", "state")

#: The fields of the boiler controller's state record, ``GenericBoilerControllerState``, its priority timer by field.
GENERIC_BOILER_CONTROLLER_STATE_FIELDS = (
    "mode",
    "hot_water_priority_timer.charge_time_in_seconds",
    "hot_water_priority_timer.space_heating_interval_left_in_seconds",
    "hot_water_priority_timer.charge_interrupted",
    "activation_timestep",
    "deactivation_timestep",
    "control_signal",
    "temperature_delta_in_kelvin",
    "requested_part_load_ratio_dhw",
    "requested_part_load_ratio_sh",
    "target_temperature_sh_in_celsius",
    "control_signal_for_space_heating_remainder",
    "temperature_delta_for_space_heating_remainder_in_kelvin",
)


def heat_distribution_controller_extra(component: Any) -> Dict[str, Any]:
    """What the heat distribution controller's twin needs beyond the common hand-over: the name its ratio refusal gives.

    ``actual_ratio_input_fullname`` is the full name of the actual-ratio input (``"<component> # ActualPartLoadRatio"``),
    which the refusal of an actual ratio outside [0, 1] names (``StartOfStepPartLoadControl.actual_ratio``). Whether
    the step runs part load is in the attributes (``part_load.runs_part_load``), whether the buffer is wired in
    ``connected_inputs`` (both end-temperature inputs connected), whether cooling is enabled in the configuration.
    """
    return {"actual_ratio_input_fullname": component.part_load.actual_ratio_channel.fullname}


#: The PV system's three series of ratios to its peak power, one value per timestep of the run, which its hand-over
#: carries in its extra (:func:`pv_system_extra`) and its attributes leave out.
PV_SYSTEM_SERIES = (
    "ac_power_ratios_for_all_timesteps_output",
    "dc_power_ratios_for_all_timesteps",
    "solar_power_ratios_for_all_timesteps",
)


def pv_system_extra(component: Any) -> Dict[str, Any]:
    """What the PV system's twin needs beyond the common hand-over: its three series, where its inverter's loss goes,
    and whether it publishes a forecast.

    The series are the ratios of the AC, the DC and the solar power on the modules to the peak power, one per timestep
    of the run, as ``i_prepare_simulation`` computed or read them (:data:`PV_SYSTEM_SERIES`); the step multiplies the
    one of its timestep by ``peak_power_in_watt``, which is in the attributes. ``releases_into_heated_zone`` says
    whether the inverter's loss goes on ``HeatToHeatedZoneInWatt`` (true) or ``HeatLossInWatt``.
    ``publishes_a_forecast`` is true when predictive control writes the rolling forecast into the simulation
    repository every step, which a twin cannot reach: its twin refuses such a hand-over. No recorded system does.
    """
    return {
        **{name: [float(value) for value in getattr(component, name)] for name in PV_SYSTEM_SERIES},
        "releases_into_heated_zone": bool(component.installation_location.releases_into_heated_zone),
        "publishes_a_forecast": bool(component.pvconfig.predictive_control and component.pvconfig.prediction_horizon is not None),
    }


def pv_system_rebuild(component: Any, handover: Dict[str, Any]) -> None:
    """Give a PV system rebuilt from its hand-over the series and the peak power its preparation resolved; a null in a
    series is NaN, as strict JSON carries it (:func:`handover_json`)."""
    for name in PV_SYSTEM_SERIES:
        setattr(component, name, [math.nan if value is None else float(value) for value in handover[name]])
    component.peak_power_in_watt = float(handover["attributes"]["peak_power_in_watt"])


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
    from hisim.components.weather.calculation import ProducedFrame
    from hisim.components.weather.weather import Weather
    from hisim.window_offset import WindowOffset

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


def heat_distribution_extra(component: Any) -> Dict[str, Any]:
    """What the heat distribution system's twin needs beyond the common hand-over: nothing; it is a function taking the
    component, as every :attr:`TwinSpec.extra` is. The attributes hold what the step reads: the position
    (``position_hot_water_storage_in_system``), whether it pumps its design flow (``pumps_its_design_flow``) and that
    flow (``heating_distribution_system_water_mass_flow_rate_in_kg_per_second``), ``cooling_enabled``, the floor area,
    the water's specific heat capacity and density, and the state record (``state.*``, ``previous_state.*``)."""
    del component
    return {}


#: The weather's twelve series, one value per row of the source's year, which its hand-over carries over the run's
#: window in its extra (:func:`weather_extra`) and its attributes leave out, with the row the window starts at. They
#: are the values of ``Weather.LIST_ATTRIBUTE_PER_COLUMN``, which this module does not import;
#: ``tests/rust_twins/test_weather.py`` asserts the two agree.
WEATHER_SERIES = (
    "temperature_list",
    "dni_list",
    "dniextra_list",
    "dhi_list",
    "ghi_list",
    "altitude_list",
    "azimuth_list",
    "apparent_zenith_list",
    "wind_speed_list",
    "pressure_list",
    "daily_average_outside_temperature_list_in_celsius",
    "relative_humidity_list_in_percent",
)
WEATHER_NOT_ATTRIBUTES = (*WEATHER_SERIES, "window_offset_in_timesteps")


def weather_extra(component: Any) -> Dict[str, Any]:
    """What the weather's twin needs beyond the common hand-over: its twelve series over the run's window, and whether
    it publishes a forecast.

    The step reads row ``window_offset_in_timesteps + timestep`` of each series; the hand-over carries each series from
    that offset on, ``timesteps`` values (:meth:`Weather.run_window_of`), so the twin reads row ``timestep`` of the window,
    and a timestep past the window is refused. The series are named by the attributes they fill
    (:data:`WEATHER_SERIES`). ``publishes_a_forecast`` is true when predictive control writes the 24 h temperature
    forecast into the simulation repository every step, which a twin cannot reach: its twin refuses such a hand-over.
    No recorded system does.
    """
    return {
        **{name: [float(value) for value in component.run_window_of(getattr(component, name))] for name in WEATHER_SERIES},
        "publishes_a_forecast": bool(component.weather_config.predictive_control),
    }


def weather_rebuild(component: Any, handover: Dict[str, Any]) -> None:
    """Give a weather rebuilt from its hand-over its series over the run's window, starting at row 0; a null in a series
    is NaN, as strict JSON carries it (:func:`handover_json`)."""
    for name in WEATHER_SERIES:
        setattr(component, name, [math.nan if value is None else float(value) for value in handover[name]])
    component.window_offset_in_timesteps = 0


#: The occupancy's five series, one value per timestep of the run, which its hand-over carries in its extra
#: (:func:`utsp_connector_extra`) and its attributes leave out.
UTSP_CONNECTOR_SERIES = (
    "number_of_residents",
    "heating_by_residents",
    "heating_by_devices",
    "electricity_consumption",
    "water_consumption",
)


def utsp_connector_extra(component: Any) -> Dict[str, Any]:
    """What the occupancy's twin needs beyond the common hand-over: its five series, the constants of its warm-water
    branch, and whether it publishes a forecast.

    The series are the LoadProfileGenerator's profiles cut to the run, one value per timestep, as ``build`` read or
    computed them (:data:`UTSP_CONNECTOR_SERIES`); the step publishes the one of its timestep. The warm-water branch,
    taken where ``WarmWaterMassInput`` is wired (``connected_inputs``), publishes nothing but divides by the difference
    between the supply and the return temperature, and so raises where they are equal; its constants are
    ``warm_water``: the demanded and the fresh water's temperature, the return's difference to the fresh water, the
    placeholder supply temperature and mass flow it reads before the storage has published, and the water's specific
    heat capacity. ``publishes_a_forecast`` is true when predictive control writes the 24 h electricity forecast into
    the simulation repository every step, which a twin cannot reach: its twin refuses such a hand-over. No recorded
    system does.
    """
    # pylint: disable=import-outside-toplevel  # this module imports no component; the component's module is loaded
    from hisim.components import loadprofilegenerator_utsp_connector as connector
    from hisim.components.configuration import HouseholdWarmWaterDemandConfig, PhysicsConfig
    from hisim import loadtypes

    return {
        **{name: [float(value) for value in getattr(component, name)] for name in UTSP_CONNECTOR_SERIES},
        "warm_water": {
            "ww_temperature_demand_in_celsius": float(HouseholdWarmWaterDemandConfig.ww_temperature_demand),
            "freshwater_temperature_in_celsius": float(HouseholdWarmWaterDemandConfig.freshwater_temperature),
            "temperature_difference_cold_in_kelvin": float(HouseholdWarmWaterDemandConfig.temperature_difference_cold),
            "default_ww_temperature_input_in_celsius": float(connector.DEFAULT_WW_TEMPERATURE_INPUT),
            "default_ww_mass_input_in_kg_per_second": float(connector.DEFAULT_WW_MASS_INPUT),
            "specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin": float(
                PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=loadtypes.LoadTypes.WATER).specific_heat_capacity_in_joule_per_kg_per_kelvin
            ),
        },
        "publishes_a_forecast": bool(component.config.predictive_control),
    }


def utsp_connector_rebuild(component: Any, handover: Dict[str, Any]) -> None:
    """Give an occupancy rebuilt from its hand-over the series its build read; a null in a series is NaN, as strict JSON
    carries it (:func:`handover_json`)."""
    for name in UTSP_CONNECTOR_SERIES:
        setattr(component, name, [math.nan if value is None else float(value) for value in handover[name]])


def simulation_parameters_of(parameters: Any) -> Dict[str, Any]:
    """What a whole component's hand-over carries of the run's :class:`~hisim.simulationparameters.SimulationParameters`.

    The window (ISO dates, the end excluded), the step length, the year and the number of timesteps, the country, the
    weather year (None for the window's own), the part-load threshold, the two switches a component may read, the
    cache directories the run reads its prepared data from, in order (:meth:`SimulationParameters.cache_locations`:
    the parameters' own list, else ``HISIM_CACHE_DIRECTORIES``, else the single default), where a data source finds
    its entry by key (D19), and the inputs directory the run's shipped data lies in (:func:`hisim.utils.get_input_directory`),
    where the occupancy finds its predefined profile. For example, ``{"start_date": "2021-01-01T00:00:00", "end_date":
    "2022-01-01T00:00:00", "seconds_per_timestep": 900, "year": 2021, "timesteps": 35040, ..., "cache_directories":
    ["/cache"], "inputs_directory": "/hisim/inputs"}``.
    """
    from hisim import utils  # pylint: disable=import-outside-toplevel  # this module imports nothing of a run at import

    return {
        "start_date": parameters.start_date.isoformat(),
        "end_date": parameters.end_date.isoformat(),
        "seconds_per_timestep": int(parameters.seconds_per_timestep),
        "year": int(parameters.year),
        "timesteps": int(parameters.timesteps),
        "country": str(parameters.country),
        "weather_year": parameters.weather_year,
        "part_load_above_seconds": float(parameters.part_load_above_seconds),
        "surplus_control": bool(parameters.surplus_control),
        "multiple_buildings": bool(parameters.multiple_buildings),
        "cache_directories": [str(directory) for directory in parameters.cache_locations().directories],
        "inputs_directory": utils.get_input_directory(),
    }


def no_extra(component: Any) -> Dict[str, Any]:  # pylint: disable=unused-argument
    """The extra of a twin registered whole from the start: a whole hand-over is the interface alone (:attr:`TwinSpec.whole`)."""
    return {}


@dataclass(frozen=True)
class TwinSpec:
    """One registered twin: the Python class it mirrors, the module that implements it, and its hand-over."""

    #: The name ``HISIM_TWINS`` switches it on by.
    name: str
    #: The mirrored class, ``module.ClassName``.
    class_path: str
    #: The Python extension module built from ``rust/`` that holds ``Twin``.
    module: str
    #: The state paths the twin must model, beyond the ones a trace shows changing.
    state_paths: Sequence[str]
    #: What the class's hand-over adds to the common one.
    extra: Callable[[Any], Dict[str, Any]]
    #: What a component rebuilt from the hand-over (:mod:`hisim.rust_engine.standin`) needs set beyond its
    #: configuration and state, such as a series the step reads that the class fetches at its first step.
    rebuild: Optional[Callable[[Any, Dict[str, Any]], None]] = None
    #: Attribute paths the hand-over's attributes leave out, with every path below them, because its extra carries
    #: them, such as a series.
    not_attributes: Sequence[str] = ()
    #: Whether the Rust side is the whole component (module docstring): its hand-over carries the configuration, the
    #: simulation parameters and the ports, and nothing of Python's internals.
    whole: bool = False
    #: The simulation repository keys the component publishes while it prepares (D20 of the spec), such as the weather's
    #: key digest. A Rust publisher's entries are checked against Python's when it is attached (:func:`attach`).
    publishes: Sequence[str] = ()
    #: The simulation repository keys the component reads (D20): a whole component's hand-over carries exactly these
    #: entries, as the run's repository holds them when the hand-over is written.
    reads: Sequence[str] = ()
    #: What a whole component rebuilt from its hand-over in Python (:mod:`hisim.rust_engine.standin`) needs in its
    #: simulation repository beyond :attr:`reads`, derived from data a whole component may read itself, such as a cache
    #: entry found by a key the hand-over carries: the PV's and the building's Python preparation reads the weather's
    #: run-window series, which the Rust side needs only to compute a missing entry (:func:`weather_run_window_from_cache`).
    standin_repository: Optional[Callable[[Any, Dict[str, Any]], Dict[str, Any]]] = None

    def mirrors(self, component: Any) -> bool:
        """Whether the component is of the mirrored class itself, not a subclass."""
        return f"{type(component).__module__}.{type(component).__qualname__}" == self.class_path

    def handover(self, component: Any) -> Dict[str, Any]:
        """The hand-over a twin of this component is built from (module docstring), JSON-ready; for a whole component
        only its interface: configuration, simulation parameters and ports."""
        interface = {
            "twin": self.name,
            "class": self.class_path,
            "component_name": component.component_name,
            "config_class": f"{type(component.config).__module__}.{type(component.config).__qualname__}",
            "config": json.loads(component.config.to_json()),
            "seconds_per_timestep": component.my_simulation_parameters.seconds_per_timestep,
            "input_names": [component_input.field_name for component_input in component.inputs],
            "connected_inputs": [component_input.source_output is not None for component_input in component.inputs],
            "output_names": [output.field_name for output in component.outputs],
        }
        if self.whole:
            return {**interface, **ports_as_wired(component),
                    "simulation_parameters": simulation_parameters_of(component.my_simulation_parameters),
                    "repository": self.repository_reads(component),
                    "attributes": {}, "state_paths": [], "state_types": {}}
        attributes = {key: value for key, value in StateSnapshot.take(component).items() if not self.leaves_out(key)}
        return {
            **interface,
            "attributes": attributes,
            "state_paths": list(self.state_paths),
            "state_types": state_types(component, attributes, [*self.state_keys(attributes), *self.state_paths]),
            **self.extra(component),
        }

    def repository_reads(self, component: Any) -> Dict[str, Any]:
        """The simulation repository entries the component declares it reads (:attr:`reads`), JSON-ready (D20).

        Raises:
            KeyError: If an entry is not in the run's repository: nothing published it before the hand-over was written.
        """
        if not self.reads:
            return {}
        repository = component.simulation_repository
        entries = {}
        for key in self.reads:
            if not repository.entry_exists(key):
                raise KeyError(f"{component.component_name} reads the simulation repository entry '{key}', which no "
                               "component has published yet: the publisher must be added and prepared before it.")
            entries[key] = repository.get_entry(key)
        return entries

    def leaves_out(self, key: str) -> bool:
        """Whether the hand-over's attributes leave a snapshot path out: it is one of :attr:`not_attributes` or below one."""
        return any(key == path or key.startswith(path + ".") for path in self.not_attributes)

    @staticmethod
    def state_keys(attributes: Dict[str, Any]) -> List[str]:
        """Return the paths of a snapshot that belong to the component's state dataclasses, ``state.*`` and ``previous_state.*``."""
        return [key for key in attributes if key.startswith(("state.", "previous_state."))]


#: Every twin HiSim knows, by the name ``HISIM_TWINS`` uses.
TWINS: Dict[str, TwinSpec] = {
    spec.name: spec
    for spec in [
        TwinSpec(
            name="heat_pump",
            class_path="hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib",
            module="hisim_rust_heat_pump",
            state_paths=("heatpump.hplib_heat_pump.delta_t",),
            extra=heat_pump_extra,
            whole=True,
        ),
        TwinSpec(
            name="building",
            class_path="hisim.components.building.building.Building",
            module="hisim_rust_building",
            # The step sets both outside its state record: the check of its inputs at the first step, and the window.
            state_paths=("internal_heat_gain_inputs_checked", "window_open"),
            extra=building_extra,
            rebuild=building_rebuild,
            not_attributes=("solar_heat_gain_through_windows",),
            # Whole, it derives its envelope from its configuration and the TABULA table and reads its solar gains
            # itself: their key holds the weather's key digest (D20), the entry is read from the run's cache directories
            # (D19).
            whole=True,
            reads=("weather_series_artifact_key",),
            standin_repository=weather_run_window_from_cache,
        ),
        TwinSpec(
            name="dhw_storage",
            class_path="hisim.components.simple_water_storage.SimpleDHWStorage",
            module="hisim_rust_dhw_storage",
            # The step keeps all it carries from step to step in its state record, the tank's start temperature.
            state_paths=(),
            extra=dhw_storage_extra,
            whole=True,
        ),
        TwinSpec(
            name="hot_water_storage",
            class_path="hisim.components.simple_water_storage.SimpleHotWaterStorage",
            module="hisim_rust_hot_water_storage",
            # The step sets the mean temperature the doublecheck reads outside its state record.
            state_paths=("mean_water_temperature_in_water_storage_in_celsius",),
            extra=hot_water_storage_extra,
            rebuild=hot_water_storage_rebuild,
            whole=True,
        ),
        TwinSpec(
            name="ems",
            class_path="hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem",
            module="hisim_rust_ems",
            # The step changes nothing outside its two state records but what its first step derives from the wiring,
            # which the hand-over carries (ems_extra).
            state_paths=(),
            extra=ems_extra,
            rebuild=ems_rebuild,
            not_attributes=EMS_WIRING_ATTRIBUTES,
            whole=True,
        ),
        TwinSpec(
            name="electricity_meter",
            class_path="hisim.components.electricity_meter.ElectricityMeter",
            module="hisim_rust_electricity_meter",
            # The step keeps its two cumulative totals in its state record; what its first step derives from the
            # wiring the hand-over carries (meter_extra).
            state_paths=(),
            extra=meter_extra,
            rebuild=meter_rebuild,
            not_attributes=METER_WIRING_ATTRIBUTES,
            whole=True,
        ),
        TwinSpec(
            name="heat_pump_controller_sh",
            class_path="hisim.components.more_advanced_heat_pump.controller_space_heating.MoreAdvancedHeatPumpHPLibControllerSpaceHeating",
            module="hisim_rust_heat_pump_controller_sh",
            # Its whole memory is the state record behind its two references (ExplicitStateController), which the
            # snapshot names by reference, not under "state.".
            state_paths=tuple(explicit_state_paths(HEAT_PUMP_CONTROLLER_SH_STATE_FIELDS)),
            extra=heat_pump_controller_sh_extra,
            whole=True,
        ),
        TwinSpec(
            name="heat_pump_controller_dhw",
            class_path="hisim.components.more_advanced_heat_pump.controller_dhw.MoreAdvancedHeatPumpHPLibControllerDHW",
            module="hisim_rust_heat_pump_controller_dhw",
            # As the space-heating controller: the state record behind its two references, the priority timer by field.
            state_paths=tuple(explicit_state_paths(HEAT_PUMP_CONTROLLER_DHW_STATE_FIELDS)),
            extra=heat_pump_controller_dhw_extra,
            whole=True,
        ),
        TwinSpec(
            name="heating_curve",
            class_path="hisim.components.heating_curve.HeatingCurveController",
            module="hisim_rust_heating_curve",
            # A stateless controller: a forced pass sets nothing, so its outputs keep the last free pass's values.
            state_paths=(),
            extra=heating_curve_extra,
            whole=True,
        ),
        TwinSpec(
            name="pv_system",
            class_path="hisim.components.generic_pv_system.PVSystem",
            module="hisim_rust_pv_system",
            # The step reads its series by timestep and changes nothing.
            state_paths=(),
            extra=pv_system_extra,
            rebuild=pv_system_rebuild,
            not_attributes=PV_SYSTEM_SERIES,
            # Whole, it reads its series itself: the key of the PV series holds the weather's key digest (D20), and the
            # entry is read from the run's cache directories (D19).
            whole=True,
            reads=("weather_series_artifact_key",),
            standin_repository=weather_run_window_from_cache,
        ),
        TwinSpec(
            name="heat_distribution",
            class_path="hisim.components.heat_distribution_system.HeatDistribution",
            module="hisim_rust_heat_distribution",
            # The step keeps all it carries from step to step in its state record.
            state_paths=(),
            extra=heat_distribution_extra,
            whole=True,
        ),
        TwinSpec(
            name="heat_distribution_controller",
            class_path="hisim.components.heat_distribution_system.HeatDistributionController",
            module="hisim_rust_heat_distribution_controller",
            # Its whole memory is the state record behind its two references (ExplicitStateController).
            state_paths=tuple(explicit_state_paths(HEAT_DISTRIBUTION_CONTROLLER_STATE_FIELDS)),
            extra=heat_distribution_controller_extra,
            whole=True,
        ),
        TwinSpec(
            name="weather",
            class_path="hisim.components.weather.Weather",
            module="hisim_rust_weather",
            # The step sets the timestep it last published outside a state record; save and restore do nothing.
            state_paths=("last_timestep_with_update",),
            extra=weather_extra,
            rebuild=weather_rebuild,
            not_attributes=WEATHER_NOT_ATTRIBUTES,
            # Whole, it finds its series itself: the station header and the data file's hash give the key of the
            # processed series, read from the run's cache directories (D19).
            whole=True,
            # The digest of that key is what the PV and the building put into their own keys (D20).
            publishes=("weather_series_artifact_key",),
        ),
        TwinSpec(
            name="utsp_connector",
            class_path="hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector",
            module="hisim_rust_utsp_connector",
            # The step reads its series by timestep and changes nothing.
            state_paths=(),
            extra=utsp_connector_extra,
            rebuild=utsp_connector_rebuild,
            not_attributes=UTSP_CONNECTOR_SERIES,
            # Whole, it reads its households' minute profiles itself: the shipped profile's files below the inputs
            # directory, or the generator's cache entries by their legacy key (D19).
            whole=True,
        ),
        TwinSpec(
            name="battery",
            class_path="hisim.components.advanced_battery_bslib.Battery",
            module="hisim_rust_battery",
            # The step sets the once-only warning flag outside its state record when the state of charge goes negative,
            # and restoring the state does not reset it.
            state_paths=("negative_soa_warning",),
            extra=battery_extra,
            whole=True,
        ),
        TwinSpec(
            name="gas_meter",
            class_path="hisim.components.gas_meter.GasMeter",
            module="hisim_rust_gas_meter",
            # Whole from the start: its two cumulative totals are its state record, its channels follow from the ports
            # as wired.
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="fuel_meter",
            class_path="hisim.components.fuel_meter.FuelMeter",
            module="hisim_rust_fuel_meter",
            # Whole from the start: its cumulative total is its state record, its channel follows from the ports as
            # wired.
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="generic_boiler",
            class_path="hisim.components.generic_boiler.GenericBoiler",
            module="hisim_rust_generic_boiler",
            # Whole from the start: its efficiency curve, burner band, pump and burner times follow from its
            # configuration and the step length. Its memory is the burner's state, lit or out and since when, kept
            # outside a state record: the one committed at the end of the last step and the one this pass leaves.
            state_paths=(
                "committed_burner_state.is_lit",
                "committed_burner_state.seconds_in_state",
                "burner_state.is_lit",
                "burner_state.seconds_in_state",
            ),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="district_heating",
            class_path="hisim.components.generic_district_heating.DistrictHeating",
            module="hisim_rust_district_heating",
            # Whole from the start: the substation keeps no state between steps (save and restore do nothing); its
            # connected load and its hot-water pump follow from its configuration.
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="generic_boiler_controller",
            class_path="hisim.components.generic_boiler.GenericBoilerController",
            module="hisim_rust_generic_boiler_controller",
            # Whole from the start: an explicit-state controller whose state record is its whole memory; its minimum
            # times in whole steps and its part-load rules follow from its configuration, the simulation parameters
            # and which store inputs are wired.
            state_paths=tuple(explicit_state_paths(GENERIC_BOILER_CONTROLLER_STATE_FIELDS)),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="district_heating_controller",
            class_path="hisim.components.generic_district_heating.DistrictHeatingController",
            module="hisim_rust_district_heating_controller",
            # Whole from the start: its one remembered value is the diverter valve's mode (``controller_mode``, saved
            # into ``previous_controller_mode``), which a whole component carries itself.
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="electric_heating",
            class_path="hisim.components.generic_electric_heating.ElectricHeating",
            module="hisim_rust_electric_heating",
            # Whole from the start: the heater keeps no state between steps (save and restore do nothing); its maximal
            # power and its hot-water pump follow from its configuration.
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="electric_heating_controller",
            class_path="hisim.components.generic_electric_heating.ElectricHeatingController",
            module="hisim_rust_electric_heating_controller",
            # Whole from the start: its one remembered value is the diverter valve's mode (``controller_mode``, saved
            # into ``previous_controller_mode``), which a whole component carries itself.
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="solar_thermal_system",
            class_path="hisim.components.solar_thermal_system.SolarThermalSystem",
            module="hisim_rust_solar_thermal_system",
            # Whole from the start: the weather's irradiance and sun position reach it through its ports, its state
            # record is whether the pump ran, and the plane-of-array irradiance it keeps between passes is a cache of
            # one step's inputs. It reads and publishes nothing in the simulation repository (D20).
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
        TwinSpec(
            name="solar_thermal_system_controller",
            class_path="hisim.components.solar_thermal_system.SolarThermalSystemController",
            module="hisim_rust_solar_thermal_system_controller",
            # Whole from the start: its state record (whether the pump ran, whether the full-storage stop holds) is
            # its whole memory, and its part-load rule follows from the step length and its configuration.
            state_paths=(),
            extra=no_extra,
            whole=True,
        ),
    ]
}


def spec_for(component: Any) -> Optional[TwinSpec]:
    """The registered twin of the component's class, or None."""
    return next((spec for spec in TWINS.values() if spec.mirrors(component)), None)


#: The name that asks for every registered twin whose module is installed.
ALL_TWINS = "*"


def requested_names(parameters: Any) -> List[str]:
    """The twin names a run asks for: ``HISIM_TWINS`` when it is set, else ``SimulationParameters.rust_twins``."""
    variable = os.environ.get(TWINS_VARIABLE)
    if variable is not None:
        return [name.strip() for name in variable.split(",") if name.strip()]
    return list(getattr(parameters, "rust_twins", None) or [])


def switched_on(parameters: Any) -> List[TwinSpec]:
    """The twins a run asks for (:func:`requested_names`); ``*`` stands for every registered twin.

    Raises:
        ValueError: If a name is neither ``*`` nor a registered twin.
    """
    names = requested_names(parameters)
    unknown = [name for name in names if name != ALL_TWINS and name not in TWINS]
    if unknown:
        raise ValueError(f"rust_twins (or {TWINS_VARIABLE}) names {unknown}, which are not registered twins; "
                         f"registered: {sorted(TWINS)}, or '{ALL_TWINS}' for all of them.")
    if ALL_TWINS in names:
        return list(TWINS.values())
    return [TWINS[name] for name in names]


class MixedModeShim:
    """A component's step, save and restore, handed to its Rust twin (module docstring)."""

    def __init__(self, component: Any, spec: TwinSpec, module: Any) -> None:
        self.component = component
        self.spec = spec
        #: The hand-over the twin was built from, taken before the component's methods were shadowed.
        self.handover = spec.handover(component)
        self.twin = module.Twin(handover_json(self.handover))
        self.inputs = list(component.inputs)
        self.outputs = list(component.outputs)

    def i_simulate(self, timestep: int, stsv: Any, force_convergence: bool) -> None:
        """Gather the inputs, run the twin's step, scatter the outputs it set."""
        values = self.twin.simulate(timestep, [float(stsv.get_input_value(i)) for i in self.inputs], force_convergence)
        if len(values) != len(self.outputs):
            raise ValueError(f"The twin {self.spec.module} returned {len(values)} outputs for {len(self.outputs)}.")
        for output, value in zip(self.outputs, values):
            if value is not None:
                stsv.set_output_value(output, value)

    def i_save_state(self) -> None:
        """The twin's ``save_state``."""
        self.twin.save_state()

    def i_restore_state(self) -> None:
        """The twin's ``restore_state``."""
        self.twin.restore_state()


def publish(component: Any, spec: TwinSpec, published: Dict[str, Any]) -> None:
    """Put a Rust publisher's entries into the run's simulation repository, or check them against Python's (D20).

    In mixed mode the Python component has prepared before its twin was attached, so its entries are there already:
    the twin's must be the same, or a Rust reader would compute from other data than the Python one beside it. An
    entry Python has not published is set.

    Raises:
        ValueError: If the twin publishes another set of keys than :attr:`TwinSpec.publishes`, or an entry that differs
            from Python's.
    """
    if sorted(published) != sorted(spec.publishes):
        raise ValueError(f"The twin {spec.module} publishes {sorted(published)}, its twin entry declares {sorted(spec.publishes)}.")
    if not published:
        return
    repository = component.simulation_repository
    for key, value in published.items():
        if repository.entry_exists(key) and repository.get_entry(key) != value:
            raise ValueError(f"{component.component_name}: the twin {spec.module} publishes {key}={value!r}, Python "
                             f"published {repository.get_entry(key)!r}.")
        repository.set_entry(key, value)


def attach(component: Any, spec: TwinSpec, module: Any) -> MixedModeShim:
    """Make the component run its step on its twin, keeping everything else Python's; return the shim.

    The component's own ``i_simulate``, ``i_save_state`` and ``i_restore_state`` are shadowed on the instance, so its
    class, its ports and its hooks stay what they are.
    """
    shim = MixedModeShim(component, spec, module)
    publish(component, spec, json.loads(shim.twin.published()) if spec.publishes else {})
    component.rust_twin = shim
    component.i_simulate = shim.i_simulate
    component.i_save_state = shim.i_save_state
    component.i_restore_state = shim.i_restore_state
    return shim


def attach_switched_on(components: Sequence[Any], parameters: Any) -> List[str]:
    """Attach the twins a run asks for to every component they mirror; return one line per component attached.

    A twin asked for by name must be installed: a run that names a twin does not silently run Python instead. Under
    ``*`` a twin that is not installed leaves its components in Python, with a log line.

    Raises:
        ValueError: If a name is not a registered twin.
        ModuleNotFoundError: If a twin asked for by name is not installed.
    """
    every = ALL_TWINS in requested_names(parameters)
    if os.environ.get(TWINS_VARIABLE) is not None:
        log.information(f"{TWINS_VARIABLE} overrides the simulation parameters' rust_twins.")
    attached = []
    for spec in switched_on(parameters):
        mirrored = [component for component in components if spec.mirrors(component)]
        if not mirrored:
            continue
        try:
            module = importlib.import_module(spec.module)
        except ModuleNotFoundError:
            if not every:
                raise
            log.information(f"The Rust twin {spec.module} is not installed; {len(mirrored)} component(s) run in Python.")
            continue
        for component in mirrored:
            attach(component, spec, module)
            attached.append(f"{component.component_name} -> {spec.module}")
            log.information(f"{component.component_name} runs its step on the Rust twin {spec.module}.")
    return attached


class TwinReplayTarget(ReplayTarget):
    """A twin as a target of :func:`hisim.rust_engine.trace.replay`, built from the hand-over in a trace's header."""

    def __init__(self, module: Any, header: Dict[str, Any]) -> None:
        if "handover" not in header:
            raise ValueError("The trace's header carries no hand-over; it was recorded for a class without a registered twin.")
        self.handover = header["handover"]
        self.twin = module.Twin(handover_json(self.handover))

    def set_state(self, state: Dict[str, Any], keys: Sequence[str]) -> None:
        self.twin.set_state({key: state[key] for key in keys})

    def save_state(self) -> None:
        self.twin.save_state()

    def restore_state(self) -> None:
        self.twin.restore_state()

    def call(self, timestep: int, inputs: Dict[str, float], force_convergence: bool) -> Dict[str, Optional[float]]:
        values = self.twin.simulate(timestep, [float(inputs.get(name, 0.0)) for name in self.handover["input_names"]], force_convergence)
        return {name: value for name, value in zip(self.handover["output_names"], values) if value is not None}

    def get_state(self, keys: Sequence[str]) -> Dict[str, Any]:
        state = self.twin.get_state()
        return {key: state.get(key) for key in keys}
