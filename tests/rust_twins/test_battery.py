"""The component harness of the AC-coupled battery: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump, the building and the storages. Every
case steps a ``Battery`` (``hisim/components/advanced_battery_bslib.py``, on bslib's ``ACBatMod``) through a sequence of
set points and asserts that the implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`);
the ``python`` case makes that trivial and exists for the physical assertions, which hold for every implementation.

The cases cover the battery's configurations (:data:`CONFIGURATIONS`: bslib's generic system ``SG1`` at several sizes,
both step lengths and the three installation locations, and the Siemens system ``S2``, bslib's other AC-coupled
system, whose standby and peripheral consumption and stationary deviations are not 0) and, for each, operating points
(charging and discharging offers below, at and above the minimum and the rated power, zero, NaN and infinite ones),
multi-step sequences with repeated and forced passes, a battery charged until full and one discharged until bslib takes
its state of charge below 0, an unconnected set point and generated sequences. Recorded traces
(``tests/rust_twins/traces/battery/*.jsonl.gz``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim import loadtypes as lt
from hisim.components.advanced_battery_bslib import Battery, BatteryConfig
from hisim.config import ComponentID
from hisim.rust_engine import trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

SET_POINT = Battery.LoadingPowerInput


def battery_factory(
    *,
    system_id: str = "SG1",
    seconds_per_timestep: int = 900,
    capacity_in_kilowatt_hour: float = 10.0,
    inverter_power_in_watt: float = 5000.0,
    location: lt.InstallationLocation = lt.InstallationLocation.UNHEATED_SPACE,
) -> Callable[[], Battery]:
    """A factory of batteries of one configuration, a fresh one per call."""

    def make() -> Battery:
        config = BatteryConfig(
            component_id=ComponentID(name="Battery"),
            system_id=system_id,
            custom_battery_capacity_generic_in_kilowatt_hour=capacity_in_kilowatt_hour,
            custom_pv_inverter_power_generic_in_watt=inverter_power_in_watt,
            installation_location=location,
        )
        return Battery(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Battery]] = {
    "sg1_10kwh_900s": battery_factory(),
    "sg1_10kwh_60s": battery_factory(seconds_per_timestep=60),
    # The fleet's battery: the size the eleven building sizers resolve to on the archetype roof.
    "sg1_fleet_heated_900s": battery_factory(capacity_in_kilowatt_hour=22.27, inverter_power_in_watt=11136.14,
                                             location=lt.InstallationLocation.HEATED_ZONE),
    "sg1_small_outdoors_60s": battery_factory(seconds_per_timestep=60, capacity_in_kilowatt_hour=1.03, inverter_power_in_watt=480.0,
                                              location=lt.InstallationLocation.OUTDOORS),
    # S2 takes its sizes from bslib's database; the two custom sizes only price it.
    "s2_900s": battery_factory(system_id="S2"),
    "s2_60s": battery_factory(system_id="S2", seconds_per_timestep=60, location=lt.InstallationLocation.HEATED_ZONE),
}

#: The rated and minimum charging powers of each configuration, for offers around them.
POWERS = {}
for _name, _make in CONFIGURATIONS.items():
    _battery = _make()
    POWERS[_name] = (_battery.charging_parameters.rated_charging_power_in_watt, _battery.charging_parameters.minimum_charging_power_in_watt)


def offer(rng: random.Random, configuration: str) -> float:
    """One set point: charging or discharging, around the minimum and the rated power, sometimes zero."""
    rated, minimum = POWERS[configuration]
    magnitude = rng.choice([
        0.0, minimum, rng.uniform(0.0, minimum), rng.uniform(minimum, rated), rated, rated * rng.uniform(1.0, 3.0),
        rng.uniform(0.0, rated), rng.uniform(0.0, rated),
    ])
    return magnitude if rng.random() < 0.5 else -magnitude


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of set points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = offer(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.6:  # a set point often holds for a few steps, as the energy manager's does
            point = offer(rng, configuration)
        steps.append(Step({SET_POINT: point}, force_convergence=rng.random() < 0.1, passes=rng.choice([1, 1, 2, 3])))
    return steps


def held(set_point: float, length: int, seed: int) -> List[Step]:
    """One set point held for ``length`` steps, with repeated passes whose earlier ones offer something else."""
    rng = random.Random(seed)
    return [Step({SET_POINT: set_point}, force_convergence=rng.random() < 0.1, passes=rng.choice([1, 2])) for _ in range(length)]


def steps_to_cross(configuration: str) -> int:
    """How many steps of the rated power take a battery from its initial half charge past full or empty, and some."""
    battery = CONFIGURATIONS[configuration]()
    rated, _ = POWERS[configuration]
    hours = battery.my_simulation_parameters.seconds_per_timestep / 3600.0
    return int(battery.charging_parameters.capacity_in_watt_hour * 0.5 / (rated * hours) * 1.5) + 40


def draining(configuration: str) -> List[Step]:
    """Draws that take a battery below empty: the rated power down to 2 %, then draws just above the minimum.

    The set points are chosen on a bslib model of the same battery, so the sequence reaches the step where bslib's
    conversion losses take the state of charge below 0, and ends 20 steps after it.
    """
    battery = CONFIGURATIONS[configuration]()
    model = battery.ac_coupled_battery_object
    seconds = battery.my_simulation_parameters.seconds_per_timestep
    rated, minimum = POWERS[configuration]
    draws, passes = random.Random(17), random.Random(19)
    steps: List[Step] = []
    state_of_charge, after_negative = Battery.INITIAL_STATE_OF_CHARGE, None
    while after_negative is None or len(steps) < after_negative + 20:
        draw = -rated if state_of_charge > 0.02 else -minimum * draws.uniform(1.05, 6.0)
        state_of_charge = model.simulate(p_load=draw, soc=state_of_charge, dt=seconds).soc
        steps.append(Step({SET_POINT: draw}, force_convergence=passes.random() < 0.1, passes=passes.choice([1, 2])))
        if state_of_charge < 0.0 and after_negative is None:
            after_negative = len(steps)
        if len(steps) > 4000:
            raise AssertionError(f"{configuration}: no draw took the battery below empty within 4000 steps")
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 set points per seed, each from a fresh battery at its initial half charge."""
    rng = random.Random(1000 * seed + 7)
    for _ in range(20):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step({SET_POINT: offer(rng, configuration)})])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("set_point", [math.nan, math.inf, -math.inf, -0.0, 1e-300, -1e-300, 1e12, -1e12])
def test_edge_set_points_agree_with_python(implementation: str, configuration: str, set_point: float) -> None:
    """Set points no energy manager sends: bslib's comparisons decide them (NaN is idle, an infinite one is capped)."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, held(set_point, 3, 5))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the state of charge carried from step to step, saved and restored between passes."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96, configuration))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_battery_charged_until_full_agrees_with_python(implementation: str, configuration: str) -> None:
    """The rated power offered until full: bslib caps the charge at what fills the battery, which never passes 1.

    It approaches full ever more slowly: the filling power shrinks towards the minimum charging power, below which
    bslib takes nothing. The state of charge staying at or below 1 is why bslib's recharge hysteresis (its
    ``_threshold``) is never set with the systems bslib 0.7 ships: a charge is raised to the minimum only when it
    already exceeds it, and the stationary deviations (0 W for SG1, -1.5 W for S2) never raise it above the filling
    power.
    """
    rated, _ = POWERS[configuration]
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, held(rated * 2.0, steps_to_cross(configuration), 11))
    states = [outputs[Battery.StateOfCharge] for outputs in result.outputs]
    assert 0.99 < states[-1] <= 1.0 and max(states) <= 1.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_battery_discharged_until_empty_agrees_with_python(implementation: str, configuration: str) -> None:
    """The rated power drawn until empty, then a small draw: bslib's conversion losses take the state of charge below 0.

    bslib caps the AC power at 90 % of the content, but the cells then give the AC power plus the converter's loss, so
    a nearly empty battery ends a step slightly below 0 (a finding of the conversion protocol). The step then logs its
    once-only warning and clears ``negative_soa_warning``, which no restore sets back: the twin keeps it the same way.
    """
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, draining(configuration))
    assert min(outputs[Battery.StateOfCharge] for outputs in result.outputs) < 0.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_battery_balance_closes(implementation: str, configuration: str) -> None:
    """AC power is the stored energy's increase plus both losses, and the losses go where the battery stands."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(99, 48, configuration))
    battery = CONFIGURATIONS[configuration]()
    hours = battery.my_simulation_parameters.seconds_per_timestep / 3600.0
    in_the_zone = battery.installation_location.releases_into_heated_zone
    for outputs in result.outputs:
        ac = outputs[Battery.AcBatteryPowerUsed]
        stored_in_watt = outputs[Battery.StoredEnergyIncreaseInWattHour] / hours
        losses = outputs[Battery.InverterLossInWatt] + outputs[Battery.CellLossInWatt]
        assert math.isclose(ac, stored_in_watt + losses, rel_tol=1e-9, abs_tol=1e-6)
        assert outputs[Battery.ChargingPower] + outputs[Battery.DischargingPower] == ac
        released = (outputs[Battery.HeatToHeatedZoneInWatt], outputs[Battery.HeatLossInWatt])
        assert released == ((losses, 0.0) if in_the_zone else (0.0, losses))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_an_offer_above_the_published_maximum_is_not_taken_in_full(implementation: str, configuration: str) -> None:
    """The published maximum, from the state at the step's start, bounds what the battery takes (AC side)."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(5, 64, configuration))
    for outputs in result.outputs:
        maximum = outputs[Battery.MaximumChargingPowerInWatt]
        assert maximum == 0.0 or maximum > outputs[Battery.MinimumChargingPowerInWatt]
        assert outputs[Battery.ChargingPower] <= maximum + POWERS[configuration][1] + 1e-6


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_an_unconnected_set_point_agrees_with_python(implementation: str, configuration: str) -> None:
    """A battery whose set point no one wires reads 0.0: it idles in standby."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(17, 24, configuration), unconnected=(SET_POINT,))


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 40 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 40))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def test_a_set_point_drawn_by_hypothesis_agrees_with_python(implementation: str) -> None:
    """Single set points over the whole float range, finite or not, on every configuration."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=60, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), set_point=strategies.floats(allow_nan=True))
    def check(configuration: str, set_point: float) -> None:
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, held(set_point, 2, 1))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names the battery's twin, else ``tests/rust_twins/traces/battery/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / "battery"] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "battery"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"


def test_the_handover_carries_bslib_as_the_step_computes_with_it() -> None:
    """The hand-over's bslib parameters are the ``ACBatMod``'s own, generic sizing applied, and name bslib's release."""
    for name, make in CONFIGURATIONS.items():
        battery = make()
        extra = twins.battery_extra(battery)
        model = battery.ac_coupled_battery_object
        for key, value in extra["bslib_parameters"].items():
            assert value == float(getattr(model, "_" + key)), (name, key)
        assert extra["bslib_generic"] == name.startswith("sg1")
        assert extra["bslib_recharge_hysteresis_set"] is False
        assert extra["releases_into_heated_zone"] == battery.installation_location.releases_into_heated_zone
        assert dataclasses.is_dataclass(battery.charging_parameters)


def test_the_rust_battery_carries_the_installed_bslib_database() -> None:
    """The Rust battery reads bslib 0.7's database from its own copy (``rust/components/advanced_battery_bslib/data``); an upgraded bslib
    would make Python read another table, so the copy must be the installed package's file, byte for byte."""
    from importlib import metadata  # pylint: disable=import-outside-toplevel

    import bslib  # pylint: disable=import-outside-toplevel

    installed = Path(bslib.__file__).parent / "bslib_database.csv"
    copy = Path(__file__).resolve().parents[2] / "rust" / "components" / "advanced_battery_bslib" / "data" / "bslib_database.csv"
    assert metadata.version("bslib") == "0.7", "the Rust battery mirrors bslib 0.7; port the new release before upgrading"
    assert copy.read_bytes() == installed.read_bytes(), f"{copy} is not the installed {installed}"
