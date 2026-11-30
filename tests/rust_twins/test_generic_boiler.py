"""The component harness of the generic boiler: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps a ``GenericBoiler``
(``hisim/components/generic_boiler.py``) through a sequence of inputs and asserts that the implementation gives Python's
outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists for the
assertions that hold for every implementation.

The boiler builds its combustion efficiency curve, its burner's power band on the fuel's reported basis, its pump's
largest flow and its burner's minimum times from its configuration and the step length. The configurations
(:data:`CONFIGURATIONS`) cover every fuel (gas, oil, pellets, wood chips, hydrogen), both boiler types, the presets
sized for a building and the 12 kW catalogue devices, each vintage of the IWU rows, a stated seasonal efficiency, a low
flow-temperature limit and a small minimal lift, and the space-heating circuit on the heat distribution system's flow
(``pumps_space_heating_loop`` false), at 60 s, 900 s and 3600 s. For each: operating points, multi-step sequences with
repeated and forced passes, the burner's minimum times holding it lit or out, the high limit putting a held burner out,
hot-water steps with a space-heating remainder, unconnected inputs, the step's and the construction's refusals, and
generated sequences. Recorded traces (``tests/rust_twins/traces/generic_boiler/*.jsonl.gz``, or the directories
``HISIM_TWIN_TRACES`` names) are replayed in order as well.
"""

import dataclasses
import importlib
import json
import math
import os
import random
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.dual_circuit_system import HeatingMode
from hisim.components.generic_boiler import BoilerType, GenericBoiler, GenericBoilerConfig
from hisim.config import SizingContext
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "generic_boiler"
Boiler = GenericBoiler

OFF = float(HeatingMode.OFF.value)
SPACE_HEATING = float(HeatingMode.SPACE_HEATING.value)
HOT_WATER = float(HeatingMode.DOMESTIC_HOT_WATER.value)

#: The heating load the building-sized presets are sized for, in W: 8.8 kW of burner power with one apartment.
HEATING_LOAD_IN_WATT = 8000.0


@dataclasses.dataclass(frozen=True)
class Configuration:
    """One configuration of the boiler: a preset, the changes to it, and the step length."""

    preset: str
    seconds_per_timestep: int = 900
    changes: Tuple[Tuple[str, Any], ...] = ()

    def config(self) -> GenericBoilerConfig:
        """The realized configuration: the preset sized for the building, then the changes."""
        config = getattr(GenericBoilerConfig, f"preset_{self.preset}")("Boiler").resolve(
            SizingContext(heating_load_in_watt=HEATING_LOAD_IN_WATT, number_of_apartments=1)
        )
        realized: GenericBoilerConfig = dataclasses.replace(config, **dict(self.changes))
        return realized

    def parameters(self) -> SimulationParameters:
        """A day of 2021 at the step length."""
        return SimulationParameters.one_day_only(2021, self.seconds_per_timestep)

    def make(self) -> Boiler:
        """A fresh boiler of this configuration."""
        return Boiler(my_simulation_parameters=self.parameters(), config=self.config())


NO_PUMP = (("pumps_space_heating_loop", False),)

#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Configuration] = {
    "condensing_gas_900s": Configuration("condensing_gas"),
    "condensing_gas_60s": Configuration("condensing_gas", 60),
    "condensing_gas_12kw_900s": Configuration("condensing_gas_12kw"),
    "condensing_gas_12kw_60s": Configuration("condensing_gas_12kw", 60),
    "oil_900s": Configuration("oil"),
    "oil_12kw_60s": Configuration("oil_12kw", 60),
    "pellets_900s": Configuration("pellets"),
    "pellets_60s": Configuration("pellets", 60),
    "pellets_3600s": Configuration("pellets", 3600),
    "wood_chips_900s": Configuration("wood_chips"),
    "wood_chips_60s": Configuration("wood_chips", 60),
    "hydrogen_900s": Configuration("hydrogen"),
    "hydrogen_60s": Configuration("hydrogen", 60),
    "conventional_hydrogen_900s": Configuration("hydrogen", changes=(("boiler_type", BoilerType.CONVENTIONAL),)),
    "conventional_gas_1975_900s": Configuration("condensing_gas", changes=(("boiler_type", BoilerType.CONVENTIONAL),
                                                                          ("installation_year", 1975))),
    "conventional_oil_1985_60s": Configuration("oil", 60, changes=(("installation_year", 1985),)),
    "conventional_oil_1975_900s": Configuration("oil_12kw", changes=(("installation_year", 1975),)),
    "condensing_gas_1985_eta_900s": Configuration("condensing_gas", changes=(("installation_year", 1985),
                                                                            ("seasonal_efficiency", 0.92))),
    "condensing_oil_1995_900s": Configuration("oil", changes=(("boiler_type", BoilerType.CONDENSING),
                                                             ("installation_year", 1995))),
    "condensing_oil_current_60s": Configuration("oil_12kw", 60, changes=(("boiler_type", BoilerType.CONDENSING),)),
    "oil_eta_60s": Configuration("oil", 60, changes=(("seasonal_efficiency", 0.88),)),
    "pellets_eta_900s": Configuration("pellets", changes=(("seasonal_efficiency", 0.85),)),
    "low_limit_gas_900s": Configuration("condensing_gas_12kw", changes=(("maximal_flow_temperature_in_celsius", 65.0),
                                                                       ("minimal_lift_at_maximal_power_in_kelvin", 2.0))),
    "distribution_flow_gas_900s": Configuration("condensing_gas_12kw", changes=NO_PUMP),
    "distribution_flow_gas_60s": Configuration("condensing_gas", 60, changes=NO_PUMP),
    "distribution_flow_pellets_900s": Configuration("pellets", changes=NO_PUMP),
    "distribution_flow_wood_chips_60s": Configuration("wood_chips", 60, changes=NO_PUMP),
}

MAKERS: Dict[str, Callable[[], Boiler]] = {name: configuration.make for name, configuration in CONFIGURATIONS.items()}
#: The configurations whose burner keeps minimum times longer than a step.
BURNER_TIMES = sorted(name for name in CONFIGURATIONS if "pellets" in name or "wood_chips" in name)
#: The configurations whose space-heating circuit heats the distribution system's flow.
DISTRIBUTION_FLOW = sorted(name for name, configuration in CONFIGURATIONS.items() if configuration.changes == NO_PUMP)


def limit(configuration: str) -> float:
    """The configuration's maximal flow temperature, in °C, which a hot-water set temperature must not exceed."""
    return float(CONFIGURATIONS[configuration].config().maximal_flow_temperature_in_celsius)


def operating_point(rng: random.Random, limit_in_celsius: float) -> Dict[str, float]:
    """The inputs of one pass: the controller's command, both returns and both flows; the hot-water set temperature at
    most the limit (:func:`test_the_step_refusals_agree_with_python` refuses one above it)."""
    mode = rng.choice([OFF, SPACE_HEATING, SPACE_HEATING, HOT_WATER, HOT_WATER])
    return {
        Boiler.ControlSignal: rng.choice([0.0, 1.0, 1.0, 0.5, 0.05, rng.uniform(0.0, 1.0)]),
        Boiler.OperatingMode: mode,
        Boiler.TemperatureDelta: rng.choice([0.0, 0.1, 5.0, 15.0, 30.0, -1.0, rng.uniform(0.0, 40.0)]),
        Boiler.SupplyTemperatureSetForDHWInCelsius: rng.choice([min(70.0, limit_in_celsius), limit_in_celsius, 60.0,
                                                                rng.uniform(45.0, limit_in_celsius)]),
        Boiler.RequestedPartLoadRatioDhw: rng.choice([1.0, 1.0, 0.0, 0.5, rng.uniform(0.0, 1.0)]),
        Boiler.RequestedPartLoadRatioSh: rng.choice([1.0, 1.0, 0.0, 0.25, rng.uniform(0.0, 1.0)]),
        Boiler.ControlSignalForSpaceHeatingRemainder: rng.choice([0.0, 1.0, 1.0, rng.uniform(0.0, 1.0)]),
        Boiler.TemperatureDeltaForSpaceHeatingRemainderInKelvin: rng.choice([0.0, 0.1, 8.0, rng.uniform(0.0, 30.0)]),
        Boiler.WaterInputTemperatureSh: rng.choice([30.0, 45.0, 79.5, 80.0, 85.0, rng.uniform(15.0, 82.0), rng.uniform(25.0, 60.0)]),
        Boiler.WaterInputMassFlowSh: rng.choice([0.0, 0.27, 0.05, rng.uniform(0.0, 0.6)]),
        Boiler.WaterInputTemperatureDhw: rng.choice([40.0, 55.0, 69.9, 70.0, rng.uniform(10.0, 75.0)]),
        Boiler.WaterInputMassFlowDhw: rng.choice([0.0, 0.2, rng.uniform(0.0, 0.5)]),
    }


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, limit(configuration))
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            fresh = operating_point(rng, limit(configuration))
            for name in rng.sample(sorted(point), 3):
                point[name] = fresh[name]
        else:
            point = operating_point(rng, limit(configuration))
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


def command(mode: float, signal: float = 1.0, lift: float = 15.0, **overrides: float) -> Dict[str, float]:
    """A command of the controller with plausible returns and ratios of 1; ``overrides`` by input name."""
    inputs = {
        Boiler.ControlSignal: signal,
        Boiler.OperatingMode: mode,
        Boiler.TemperatureDelta: lift,
        Boiler.SupplyTemperatureSetForDHWInCelsius: 70.0,
        Boiler.RequestedPartLoadRatioDhw: 1.0,
        Boiler.RequestedPartLoadRatioSh: 1.0,
        Boiler.WaterInputTemperatureSh: 40.0,
        Boiler.WaterInputMassFlowSh: 0.27,
        Boiler.WaterInputTemperatureDhw: 50.0,
        Boiler.WaterInputMassFlowDhw: 0.2,
    }
    inputs.update(overrides)
    return inputs


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh boiler, whose burner starts out."""
    rng = random.Random(1000 * seed + 11)
    for _ in range(20):
        harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(operating_point(rng, limit(configuration)), passes=2)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the burner's state committed at every save and restored before every repeated pass."""
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, 96, configuration))
    assert result.raised is None
    seconds = CONFIGURATIONS[configuration].seconds_per_timestep
    for outputs in result.outputs:
        assert 0.0 <= outputs[Boiler.ActualPartLoadRatioDhw] <= 1.0 and 0.0 <= outputs[Boiler.ActualPartLoadRatioSh] <= 1.0
        heat = outputs[Boiler.ThermalPowerGenerationSh] + outputs[Boiler.ThermalOutputPowerDhw]
        assert outputs[Boiler.TotalFuelConsumption] - heat == pytest.approx(outputs[Boiler.CombustionHeatLoss], abs=1e-6)
        fuel_energy = outputs[Boiler.EnergyDemandSh] + outputs[Boiler.EnergyDemandDhw]
        assert fuel_energy == pytest.approx(outputs[Boiler.TotalFuelConsumption] * seconds / 3600.0, rel=1e-12, abs=1e-9)


@pytest.mark.parametrize("configuration", BURNER_TIMES)
@pytest.mark.parametrize("period", [1, 2, 3, 5, 31, 61])
def test_the_burner_times_hold_the_burner(implementation: str, configuration: str, period: int) -> None:
    """A controller that switches the burner on and off every ``period`` steps: the minimum firing time keeps it lit,
    sending its heat to the space-heating circuit at the pump's largest flow, and the minimum pause keeps it out."""
    steps = []
    for index in range(130):
        on = (index // period) % 2 == 0
        mode = SPACE_HEATING if index % 7 else HOT_WATER
        inputs = command(mode if on else OFF, signal=0.6 if on else 0.0, lift=10.0 if on else 0.0)
        if index % 11 == 5:
            inputs = command(mode, signal=0.0, lift=0.0)  # a mode with no lift asks for no fire
        steps.append(Step(inputs, force_convergence=index % 13 == 12, passes=1 + index % 3))
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, steps)
    held_lit = [outputs for step, outputs in zip(steps, result.outputs)
                if step.inputs[Boiler.OperatingMode] == OFF and outputs[Boiler.TotalFuelConsumption] > 0.0]
    for outputs in held_lit:
        assert outputs[Boiler.ActualPartLoadRatioSh] == 1.0 and outputs[Boiler.ActualPartLoadRatioDhw] == 0.0


@pytest.mark.parametrize("configuration", ["pellets_900s", "wood_chips_60s", "distribution_flow_pellets_900s"])
@pytest.mark.parametrize("return_temperature", [79.0, 80.0, 84.0])
def test_the_high_limit_puts_a_held_burner_out(implementation: str, configuration: str, return_temperature: float) -> None:
    """A burner held lit whose space-heating return is at or above the maximal flow temperature carries no heat, burns
    no fuel and goes out, starting its minimum pause."""
    steps = [Step(command(SPACE_HEATING, lift=10.0)) for _ in range(2)]
    steps += [Step(command(OFF, signal=0.0, lift=0.0, **{Boiler.WaterInputTemperatureSh: return_temperature}), passes=2)
              for _ in range(3)]
    steps += [Step(command(SPACE_HEATING, lift=10.0)) for _ in range(4)]
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_hot_water_with_a_space_heating_remainder(implementation: str, configuration: str) -> None:
    """Hot-water steps whose rest the controller gives to space heating: both circuits fire and their fuel adds up;
    without a remainder ratio, signal or lift the space-heating circuit idles."""
    steps = []
    for dhw_ratio, sh_ratio, signal, lift in ((0.4, 0.6, 1.0, 8.0), (0.4, 0.0, 1.0, 8.0), (0.4, 0.6, 0.0, 8.0), (0.4, 0.6, 1.0, 0.0),
                                              (0.25, 0.75, 0.7, 0.1), (1.0, 0.3, 1.0, 12.0), (0.0, 1.0, 1.0, 5.0), (0.7, 0.3, 0.3, 30.0)):
        for dhw_lift in (15.0, 0.0):
            steps.append(Step(command(HOT_WATER, lift=dhw_lift, **{
                Boiler.SupplyTemperatureSetForDHWInCelsius: min(70.0, limit(configuration)),
                Boiler.RequestedPartLoadRatioDhw: dhw_ratio, Boiler.RequestedPartLoadRatioSh: sh_ratio,
                Boiler.ControlSignalForSpaceHeatingRemainder: signal,
                Boiler.TemperatureDeltaForSpaceHeatingRemainderInKelvin: lift}), passes=2))
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", DISTRIBUTION_FLOW)
def test_the_distribution_flow_is_heated_and_passed_on(implementation: str, configuration: str) -> None:
    """On the distribution system's flow the space-heating circuit publishes the flow it reads in every step; with no
    flow it does not fire, and a supply above the limit is throttled."""
    steps = []
    for flow in (0.27, 0.0, 0.05, 0.01, 0.6):
        for return_temperature, ratio in ((30.0, 1.0), (76.0, 1.0), (40.0, 0.25), (79.9, 0.5), (85.0, 1.0)):
            steps.append(Step(command(SPACE_HEATING, signal=1.0, lift=10.0, **{
                Boiler.WaterInputMassFlowSh: flow, Boiler.WaterInputTemperatureSh: return_temperature,
                Boiler.RequestedPartLoadRatioSh: ratio})))
        steps.append(Step(command(OFF, signal=0.0, lift=0.0, **{Boiler.WaterInputMassFlowSh: flow})))
        steps.append(Step(command(HOT_WATER, **{Boiler.WaterInputMassFlowSh: flow})))
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, steps)
    for step, outputs in zip(steps, result.outputs):
        assert outputs[Boiler.WaterOutputMassFlowSh] == step.inputs[Boiler.WaterInputMassFlowSh]


@pytest.mark.parametrize("configuration", ["condensing_gas_900s", "pellets_60s", "distribution_flow_gas_900s", "oil_12kw_60s"])
@pytest.mark.parametrize("unconnected", ["ratios", "remainder", "flows", "dhw_return", "all_optional"])
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str, unconnected: str) -> None:
    """An unwired requested ratio requests the whole step; an unwired remainder, flow or return reads 0.0."""
    names = {
        "ratios": (Boiler.RequestedPartLoadRatioDhw, Boiler.RequestedPartLoadRatioSh),
        "remainder": (Boiler.ControlSignalForSpaceHeatingRemainder, Boiler.TemperatureDeltaForSpaceHeatingRemainderInKelvin),
        "flows": (Boiler.WaterInputMassFlowSh, Boiler.WaterInputMassFlowDhw),
        "dhw_return": (Boiler.WaterInputTemperatureDhw,),
        "all_optional": (Boiler.RequestedPartLoadRatioDhw, Boiler.RequestedPartLoadRatioSh, Boiler.ControlSignalForSpaceHeatingRemainder,
                         Boiler.TemperatureDeltaForSpaceHeatingRemainderInKelvin, Boiler.WaterInputMassFlowSh, Boiler.WaterInputMassFlowDhw,
                         Boiler.WaterInputTemperatureDhw),
    }[unconnected]
    harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(17, 48, configuration), unconnected=names)


@pytest.mark.parametrize("configuration", ["condensing_gas_900s", "pellets_900s", "distribution_flow_gas_60s"])
@pytest.mark.parametrize(
    "refused",
    [
        {Boiler.ControlSignal: 1.5},
        {Boiler.ControlSignal: -0.01},
        {Boiler.ControlSignal: math.nan},
        {Boiler.OperatingMode: 3.0},
        {Boiler.OperatingMode: -1.0},
        {Boiler.OperatingMode: 1.5},
        {Boiler.RequestedPartLoadRatioSh: 1.2},
        {Boiler.OperatingMode: HOT_WATER, Boiler.RequestedPartLoadRatioDhw: -0.5},
        {Boiler.OperatingMode: HOT_WATER, Boiler.TemperatureDelta: 0.0, Boiler.RequestedPartLoadRatioSh: 2.0},
        {Boiler.OperatingMode: HOT_WATER, Boiler.SupplyTemperatureSetForDHWInCelsius: 80.5},
    ],
    ids=["signal_above_1", "signal_below_0", "signal_nan", "mode_parallel", "mode_negative", "mode_fraction", "sh_ratio_above_1",
         "dhw_ratio_below_0", "remainder_ratio_above_1", "dhw_set_above_the_limit"],
)
def test_the_step_refusals_agree_with_python(implementation: str, configuration: str, refused: Dict[str, float]) -> None:
    """A control signal outside [0, 1], an unknown operating mode, a requested ratio outside [0, 1], a hot-water set
    temperature above the maximal flow temperature (``SetTemperatureAboveMaximumError``, a fired hot-water circuit
    only): each fails the step, after two steps that lit the burner."""
    firing = command(SPACE_HEATING)
    result = harness.assert_same_as_python(MAKERS[configuration], implementation,
                                           [Step(firing), Step(firing), Step({**firing, **refused})])
    assert result.raised is not None


def test_a_set_temperature_above_the_limit_is_read_only_by_a_fired_hot_water_circuit(implementation: str) -> None:
    """The hot-water set temperature caps only a fired hot-water circuit: one above the limit passes in every other
    step, a hot-water step without a lift and a space-heating step among them."""
    above = {Boiler.SupplyTemperatureSetForDHWInCelsius: 95.0}
    steps = [Step(command(HOT_WATER, lift=0.0, **above)), Step(command(SPACE_HEATING, **above)), Step(command(OFF, signal=0.0, **above))]
    result = harness.assert_same_as_python(MAKERS["condensing_gas_900s"], implementation, steps)
    assert result.raised is None


#: Configurations the boiler's own construction refuses (``GenericBoiler.build``), each a ``ValueError``.
REFUSED_CONFIGURATIONS: Dict[str, Configuration] = {
    "pellets_without_minimal_power": Configuration("pellets", changes=(("minimal_thermal_power_in_watt", 0.0),)),
    "wood_chips_without_minimal_power": Configuration("wood_chips", 60, changes=(("minimal_thermal_power_in_watt", 0.0),)),
    "electricity": Configuration("condensing_gas", changes=(("energy_carrier", lt.LoadTypes.ELECTRICITY),)),
    "district_heating": Configuration("oil", changes=(("energy_carrier", lt.LoadTypes.DISTRICTHEATING),)),
    "no_maximal_power": Configuration("condensing_gas", changes=(("maximal_thermal_power_in_watt", 0.0),)),
    "negative_maximal_power": Configuration("oil", changes=(("maximal_thermal_power_in_watt", -5.0),)),
    "condensing_gas_above_its_ceiling": Configuration("condensing_gas", changes=(("seasonal_efficiency", 0.96),)),
    "conventional_oil_above_its_ceiling": Configuration("oil", changes=(("seasonal_efficiency", 0.92),)),
    "old_gas_above_its_ceiling": Configuration("condensing_gas", changes=(("boiler_type", BoilerType.CONVENTIONAL),
                                                                         ("installation_year", 1975), ("seasonal_efficiency", 0.9))),
    "pellets_above_their_ceiling": Configuration("pellets", changes=(("seasonal_efficiency", 0.9),)),
}


def construction_refusal(configuration: Configuration, implementation: str) -> Optional[str]:
    """The class of the exception building a boiler of the configuration raises, or None if it builds.

    The stand-in and the twin are built from the hand-over of a boiler that builds, its configuration replaced by the
    refused one: the hand-over a run would write, had its reader realized that configuration.
    """
    if implementation == "python":
        try:
            configuration.make()
        except Exception as error:  # pylint: disable=broad-except
            return type(error).__name__
        return None
    valid = Boiler(my_simulation_parameters=configuration.parameters(), config=CONFIGURATIONS["condensing_gas_900s"].config())
    handover = twins.TWINS[TWIN].handover(valid)
    handover["config"] = json.loads(configuration.config().to_json())
    text = twins.handover_json(handover)
    if implementation == "standin":
        try:
            standin.Twin(text)
        except Exception as error:  # pylint: disable=broad-except
            return type(error).__name__
        return None
    try:
        module: Any = importlib.import_module(twins.TWINS[TWIN].module)
    except ModuleNotFoundError:
        if os.environ.get(harness.TWIN_REQUIRED_VARIABLE):
            raise
        pytest.skip(f"the Rust twin {twins.TWINS[TWIN].module} is not built")
    try:
        module.Twin(text)
    except ValueError as error:
        return str(error).split(":", 1)[0]
    return None


@pytest.mark.parametrize("name", sorted(REFUSED_CONFIGURATIONS))
def test_the_construction_refusals_agree_with_python(implementation: str, name: str) -> None:
    """A held burner without a minimal power, a fuel with no sourced efficiency, no maximal power, a seasonal
    efficiency above the boiler's ceiling: each refuses the boiler with a ValueError."""
    assert construction_refusal(REFUSED_CONFIGURATIONS[name], implementation) == "ValueError"


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/generic_boiler/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
