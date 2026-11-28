"""The component harness of the energy manager: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump and the building. Every case steps an
energy manager (``L2GenericEnergyManagementSystem``) through a sequence of inputs and asserts that the implementation
gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and
exists for the assertions that hold for every implementation.

The energy manager's ports are grown by the wiring, so every configuration (:data:`CONFIGURATIONS`) wires one: from
the manager's own default connections, as a system setup that adds it with ``connect_automatically`` does (a heat pump
with and without hot water, a battery, PV, an electric heater, a solar-thermal system), and by hand, as a system setup
or a declarative file does (two batteries, a CHP, a car, a district surplus controller, ports named without a
prefix). One configuration's heat pump lacks the inputs PV mode needs, so its first step refuses. For each: operating
points, multi-step sequences with repeated and forced passes, the hysteresis band around zero surplus, refusals,
unconnected inputs and generated sequences. Recorded traces (``tests/rust_twins/traces/ems/*.jsonl.gz``, or the
directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim import dynamic_component
from hisim import loadtypes as lt
from hisim.components.controller_l2_energy_management_system import EMSConfig, L2GenericEnergyManagementSystem
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

EMS = L2GenericEnergyManagementSystem
Tag = lt.InandOutputType
Kind = lt.ComponentType

#: The participants a configuration wires from the manager's default connections: (source class, instance name).
HEAT_PUMP_SYSTEM = (
    ("UtspLpgConnector", "UTSPConnector"),
    ("PVSystem", "PVSystem"),
    ("MoreAdvancedHeatPumpHPLib", "HeatPumpHPLib"),
    ("MoreAdvancedHeatPumpHPLibControllerSpaceHeating", "HeatPumpControllerSpaceHeating"),
    ("MoreAdvancedHeatPumpHPLibControllerDHW", "HeatPumpControllerDHW"),
    ("Battery", "Battery"),
)


def wire_defaults(ems: EMS, sources: Sequence[Tuple[str, str]], without_hot_water: bool = False) -> None:
    """Grow the ports the manager's default connections describe for the given participants, as the simulator does.

    ``without_hot_water`` leaves out the connections a participant publishes only in some configurations
    (``allow_unconnected_mandatory``: the heat pump's hot-water draw), as for a heat pump that prepares no hot water.
    """
    for class_name, instance_name in sources:
        connections = []
        for connection in ems.dynamic_default_connections[class_name]:
            if without_hot_water and connection.allow_unconnected_mandatory:
                continue
            connections.append(dataclasses.replace(connection, source_instance_name=instance_name))
        ems.connect_with_dynamic_connections_list(connections)


def add_battery_output(ems: EMS, weight: int, prefix: str = "LoadingPowerInputForBattery_") -> None:
    """The battery's dispatch output, which a system setup adds by hand: the default connection grows none."""
    ems.add_component_output(source_output_name=prefix, source_tags=[Kind.BATTERY, Tag.ELECTRICITY_TARGET], source_weight=weight,
                             source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT, output_description="battery target")


def add_participant(ems: EMS, source: str, output: str, kind: lt.ComponentType, weight: int, dispatch_prefix: Optional[str]) -> None:
    """A ranked participant wired by hand: its measured input and, with a prefix, its dispatch output."""
    ems.add_component_input_and_connect(source_component_output=output, source_object_name=source, source_load_type=lt.LoadTypes.ELECTRICITY,
                                        source_unit=lt.Units.WATT, source_tags=[kind, Tag.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED], source_weight=weight)
    if dispatch_prefix is not None:
        ems.add_component_output(source_output_name=dispatch_prefix, source_tags=[kind, Tag.ELECTRICITY_TARGET], source_weight=weight,
                                 source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT, output_description="target")


def add_measured(ems: EMS, source: str, output: str, tags: List, weight: int = dynamic_component.DynamicConnectionChannel.MONITORED_ONLY_WEIGHT) -> None:
    """An input the manager only measures: production, a battery's charging limit."""
    ems.add_component_input_and_connect(source_component_output=output, source_object_name=source, source_load_type=lt.LoadTypes.ELECTRICITY,
                                        source_unit=lt.Units.WATT, source_tags=tags, source_weight=weight)


def heat_pump_system(ems: EMS) -> None:
    """Residents, PV, a heat pump for space heating and hot water with both controllers, a battery."""
    wire_defaults(ems, HEAT_PUMP_SYSTEM)
    add_battery_output(ems, EMS.DEFAULT_WEIGHTS[Kind.BATTERY])


def space_heating_only(ems: EMS) -> None:
    """Residents, PV and a heat pump that prepares no hot water, with its space-heating controller; no battery."""
    wire_defaults(ems, [source for source in HEAT_PUMP_SYSTEM if source[0] not in ("MoreAdvancedHeatPumpHPLibControllerDHW", "Battery")],
                  without_hot_water=True)


def electric_heater_solar_thermal(ems: EMS) -> None:
    """Residents, PV, an electric heater for space heating and hot water, a solar-thermal pump, a battery; no heat pump."""
    wire_defaults(ems, [("UtspLpgConnector", "UTSPConnector"), ("PVSystem", "PVSystem"), ("ElectricHeating", "ElectricHeater"),
                        ("SolarThermalSystem", "SolarThermalSystem"), ("Battery", "Battery")])
    add_battery_output(ems, EMS.DEFAULT_WEIGHTS[Kind.BATTERY])


def hand_wired(ems: EMS) -> None:
    """Two batteries, a CHP, a car, a district surplus controller and two PV systems, all wired by hand.

    Every branch of the participant step: a battery and a car are offered the surplus, a CHP adds to it, the
    district controller takes from a surplus only; the second battery's output has the generic prefix the
    ``dynamic_components`` setup uses. A heat pump of the generic kind (``HEAT_PUMP``) without a space-heating one
    makes the raise the hysteresis decision on the surplus after the battery, published on the hot-water modifier.
    A fuel cell is ranked but no branch of the step knows it.
    """
    for battery, weight, prefix in (("Battery1", 1, "LoadingPowerInputForBattery_"), ("Battery2", 2, "ElectricityTarget")):
        add_participant(ems, battery, "AcBatteryPowerUsed", Kind.BATTERY, weight, None)
        add_battery_output(ems, weight, prefix)
        add_measured(ems, battery, "MaximumChargingPowerInWatt", [Kind.BATTERY, Tag.MAXIMUM_CHARGING_POWER])
        add_measured(ems, battery, "MinimumChargingPowerInWatt", [Kind.BATTERY, Tag.MINIMUM_CHARGING_POWER])
    add_participant(ems, "CHP", "ElectricityOutput", Kind.CHP, 3, "ElectricityFromCHPTarget_")
    add_participant(ems, "Car", "ElectricityOutput", Kind.CAR_BATTERY, 4, "CarTarget_")
    add_participant(ems, "District", "ElectricityOutput", Kind.SURPLUS_CONTROLLER_DISTRICT, 5, "DistrictTarget_")
    add_participant(ems, "HotWaterHeatPump", "ElectricityOutput", Kind.HEAT_PUMP, 6, "HotWaterHeatPumpTarget_")
    add_participant(ems, "FuelCell", "ElectricityOutput", Kind.FUEL_CELL, 7, "FuelCellTarget_")
    add_participant(ems, "SmartDevice", "ElectricityOutput", Kind.SMART_DEVICE, 8, "SmartDeviceTarget_")
    add_measured(ems, "PVSystemEast", "ElectricityOutput", [Kind.PV, Tag.ELECTRICITY_PRODUCTION])
    add_measured(ems, "PVSystemWest", "ElectricityOutput", [Kind.PV, Tag.ELECTRICITY_PRODUCTION])
    add_measured(ems, "Fridge", "ElectricityOutput", [Kind.RESIDENTS, Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED])
    add_measured(ems, "Lights", "ElectricityOutput", [Kind.RESIDENTS, Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED])


def heat_pump_without_information(ems: EMS) -> None:
    """A space-heating heat pump ranked without the inputs PV mode needs: the first step refuses the wiring."""
    add_participant(ems, "HeatPumpHPLib", "ElectricalInputPowerSH", Kind.HEAT_PUMP_BUILDING, 2, "ElectricityToOrFromGridOfSH_")
    add_measured(ems, "PVSystem", "ElectricityOutput", [Kind.PV, Tag.ELECTRICITY_PRODUCTION])


def ems_factory(wiring: Callable[[EMS], None], seconds_per_timestep: int = 900, **config_changes: Any) -> Callable[[], EMS]:
    """A factory of energy managers of one wiring and configuration, a fresh one per call."""

    def make() -> EMS:
        config = dataclasses.replace(EMSConfig.preset_optimize_own_consumption("EMS"), **config_changes)
        ems: EMS = EMS(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)
        wiring(ems)
        return ems

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], EMS]] = {
    "heat_pump_battery_900s": ems_factory(heat_pump_system),
    "heat_pump_battery_60s": ems_factory(heat_pump_system, 60),
    "space_heating_only_900s": ems_factory(space_heating_only),
    "electric_heater_solar_thermal_900s": ems_factory(
        electric_heater_solar_thermal, building_indoor_temperature_offset_in_kelvin=1.5,
        domestic_hot_water_storage_temperature_offset_value=5.0, space_heating_water_storage_temperature_offset_value=7.5),
    "hand_wired_900s": ems_factory(hand_wired),
    "refused_wiring_900s": ems_factory(heat_pump_without_information),
}


def input_tags(make: Callable[[], EMS]) -> Dict[str, List]:
    """Every input's tags by its name; empty for the two static inputs."""
    ems = make()
    tags: Dict[str, List] = {port.field_name: [] for port in ems.inputs}
    for element in ems.my_component_inputs:
        tags[getattr(ems, element.source_component_class).field_name] = list(element.source_tags)
    return tags


INPUT_TAGS = {name: input_tags(make) for name, make in CONFIGURATIONS.items()}


def input_value(rng: random.Random, name: str, tags: List) -> float:  # pylint: disable=too-many-return-statements
    """A plausible value of one input in W (a flag for the own-charge signal), with zeros and round values often."""
    if not tags:
        return rng.choice([0.0, 0.0, 0.0, 800.0, rng.uniform(0.0, 2500.0)]) if name == EMS.ElectricityToBuildingFromDistrict else rng.uniform(0.0, 100.0)
    if Tag.ELECTRICITY_PRODUCTION in tags:
        return rng.choice([0.0, 0.0, 1200.0, 6500.0, rng.uniform(0.0, 9000.0)])
    if Tag.MAXIMUM_CHARGING_POWER in tags:
        return rng.choice([0.0, 1500.0, 5000.0, rng.uniform(0.0, 5000.0)])
    if Tag.MINIMUM_CHARGING_POWER in tags:
        return rng.choice([0.0, 50.0, 200.0, rng.uniform(0.0, 300.0)])
    if Tag.FULL_LOAD_ELECTRICITY in tags:
        return rng.choice([2400.0, rng.uniform(1500.0, 3500.0)])
    if Tag.MINIMUM_LOAD_ELECTRICITY in tags:
        return rng.choice([450.0, rng.uniform(200.0, 1000.0)])
    if Tag.OWN_NEED_ELECTRICITY in tags:
        return rng.choice([0.0, 0.0, 500.0, rng.uniform(0.0, 2500.0)])
    if Tag.OWN_NEED_CHARGE in tags:
        return rng.choice([0.0, 1.0])
    if Kind.BATTERY in tags:
        return rng.choice([0.0, 1000.0, -800.0, rng.uniform(-5000.0, 5000.0)])
    if Kind.CAR_BATTERY in tags:
        return rng.choice([0.0, 11000.0, rng.uniform(0.0, 11000.0)])
    return rng.choice([0.0, 0.0, 350.0, rng.uniform(0.0, 3000.0)])


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step, every input given a value."""
    return {name: input_value(rng, name, tags) for name, tags in INPUT_TAGS[configuration].items()}


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            fresh = operating_point(rng, configuration)
            for name in rng.sample(sorted(point), min(3, len(point))):
                point[name] = fresh[name]
        else:
            point = operating_point(rng, configuration)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh manager."""
    rng = random.Random(1000 * seed + 23)
    for _ in range(20):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the raise decision carried from step to step, held through forced passes."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96, configuration))


def test_the_refused_wiring_is_refused_at_the_first_step(implementation: str) -> None:
    """A heat pump ranked without PV mode's inputs: the first step raises a ValueError, for every implementation."""
    result = harness.assert_same_as_python(CONFIGURATIONS["refused_wiring_900s"], implementation, sequence(5, 4, "refused_wiring_900s"))
    assert result.raised == "ValueError"


@pytest.mark.parametrize("seed", range(4))
def test_the_hysteresis_band_agrees_with_python(implementation: str, seed: int) -> None:
    """Without a space-heating heat pump the raise keeps its last decision within 0.01 W of zero surplus.

    Only the production and one uncontrolled consumer are non-zero, so the surplus after the battery is their
    difference: zero, float noise, inside the band, on its edges and beyond them. The hot-water modifier shows the
    decision.
    """
    configuration = "hand_wired_900s"
    rng = random.Random(seed)
    tags = INPUT_TAGS[configuration]
    production = [name for name, its in tags.items() if Tag.ELECTRICITY_PRODUCTION in its]
    consumers = [name for name, its in tags.items() if Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED in its]
    steps = []
    for _ in range(60):
        point = {name: 0.0 for name in tags}
        load = rng.choice([300.0, 512.25, 1000.0])
        point[consumers[0]] = load
        point[production[0]] = load + rng.choice([0.0, 5e-12, -5e-12, 0.005, -0.005, 0.01, -0.01, 0.0100001, -0.0100001, 0.5, -0.5, 200.0, -200.0])
        steps.append(Step(point, force_convergence=rng.random() < 0.1, passes=rng.choice([1, 2])))
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    shown = {outputs[EMS.DomesticHotWaterStorageTemperatureModifier] > 0 for outputs in result.outputs
             if not math.isnan(outputs[EMS.DomesticHotWaterStorageTemperatureModifier])}
    assert shown == {False, True}, "the sequence should raise and not raise the set temperatures"


@pytest.mark.parametrize(
    "configuration, change",
    [
        ("heat_pump_battery_900s", {Tag.MAXIMUM_CHARGING_POWER: -1.0}),
        ("hand_wired_900s", {Tag.MINIMUM_CHARGING_POWER: -0.5}),
        ("heat_pump_battery_900s", {Tag.OWN_NEED_ELECTRICITY: -10.0}),
        ("heat_pump_battery_900s", {Tag.MINIMUM_LOAD_ELECTRICITY: 5000.0}),
    ],
    ids=["negative_maximum_charging", "negative_minimum_charging", "negative_own_need", "minimum_above_full_load"],
)
def test_refusals_agree_with_python(implementation: str, configuration: str, change: Dict) -> None:
    """Inputs the step refuses (a negative charging limit or own need, a minimum load above full load), mid-sequence.

    The refusal comes in the step where the step reads the value: every implementation raises in the same step.
    """
    steps = sequence(31, 12, configuration)
    for step in steps[6:]:
        for name, tags in INPUT_TAGS[configuration].items():
            for tag, value in change.items():
                if tag in tags:
                    step.inputs[name] = value
        # A surplus large enough for the battery and PV mode to read the values.
        for name, tags in INPUT_TAGS[configuration].items():
            if Tag.ELECTRICITY_PRODUCTION in tags:
                step.inputs[name] = 9000.0
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    assert result.raised == "ValueError" and len(result.outputs) == 6


@pytest.mark.parametrize("configuration", sorted(set(CONFIGURATIONS) - {"refused_wiring_900s"}))
def test_the_total_consumption_is_the_uncontrolled_plus_the_controlled(implementation: str, configuration: str) -> None:
    """``TotalElectricityConsumption`` adds the two consumption channels; the grid balance is never NaN."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(77, 24, configuration))
    for outputs in result.outputs:
        assert not math.isnan(outputs[EMS.TotalElectricityToOrFromGrid])
        assert not math.isnan(outputs[EMS.TotalElectricityConsumption])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_optional_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A setup that wires neither district input: the manager reads them as 0.0."""
    unconnected = (EMS.ElectricityToElectrolyzerUnused, EMS.ElectricityToBuildingFromDistrict)
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(17, 48, configuration), unconnected=unconnected)


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names the energy manager's twin, else ``tests/rust_twins/traces/ems/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / "ems"] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "ems"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs and next state."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS["ems"].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
