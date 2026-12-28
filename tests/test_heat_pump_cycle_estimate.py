"""The space-heating controller estimates the heat pump's starts above the part-load threshold from the hysteresis cycle.

Above 600 s a step is longer than the heat pump's cycles, so its on/off state cannot show them. The controller computes
``t_on = Q / (P_min - P)`` and ``t_off = Q / P`` from the delivered mean power ``P``, the minimum output ``P_min`` and
the heat ``Q`` the buffer takes across its hysteresis band, each at least the heat pump's minimum time, and counts
``dt / (t_on + t_off)`` starts per step through an accumulator in its state. The heat pump adds the whole starts to its
counters, and its KPIs read the counter. The buffer's heat capacity and the heat pump's minimum times reach the
controller as sizing facts.
"""

import math
from typing import Any, ClassVar, Dict, List, Optional, Tuple

import numpy as np
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    AccumulatedStarts,
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibState,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.more_advanced_heat_pump.heat_pump_operation import OperatingTrack
from hisim.components.simple_water_storage import HotWaterStorageSizingEnum, SimpleHotWaterStorageConfig
from hisim.config import ComponentID, SizingContext, resolve_all
from hisim.config.laws import ConfigSizingError, SizingError
from hisim.contracts.compressor_running_time import CompressorRunningTime, HeatPumpMode
from hisim.loadtypes import HeatDistributionSystemType, InstallationLocation
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_energy_system_explicit_sizes import PinnedTwin
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base

Controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating


class Cycle:

    """A 389.04 l buffer beside a 7.78 kW machine, its 1945 W minimum output and the 600 s minimum times."""

    #: The heat the buffer takes across a 10 K band (5 K either side of the flow temperature), in J.
    BAND_HEAT_IN_JOULE: ClassVar[float] = SimpleHotWaterStorageConfig.heat_capacity_in_joule_per_kelvin_of(389.04) * 10.0
    #: The heat pump's minimum output, in W.
    MINIMUM_THERMAL_POWER_IN_WATT: ClassVar[float] = 1945.0

    @staticmethod
    def starts(
        delivered_thermal_power_in_watt: float,
        *,
        band_heat_in_joule: float = BAND_HEAT_IN_JOULE,
        minimum_time_in_seconds: float = 600.0,
        seconds_per_timestep: float = 900.0,
    ) -> float:
        """The starts of one step of the hysteresis cycle at a delivered power."""
        return Controller.starts_per_step_of_hysteresis_cycle(
            delivered_thermal_power_in_watt=delivered_thermal_power_in_watt,
            minimum_thermal_power_in_watt=Cycle.MINIMUM_THERMAL_POWER_IN_WATT,
            band_heat_in_joule=band_heat_in_joule,
            minimum_running_time_in_seconds=minimum_time_in_seconds,
            minimum_idle_time_in_seconds=minimum_time_in_seconds,
            seconds_per_timestep=seconds_per_timestep,
        )


def test_the_cycle_estimate_is_the_hysteresis_cycle_below_the_minimum_output() -> None:
    """At 900 W of 1945 W, 16.13 MJ of band heat: 15435 s on, 17922 s off, 0.0270 starts in 900 s.

    Catches an estimate that uses the minimum times instead of the band, or swaps the on and the off phase.
    """
    band_heat_in_joule = Cycle.BAND_HEAT_IN_JOULE
    expected = 900.0 / (band_heat_in_joule / (1945.0 - 900.0) + band_heat_in_joule / 900.0)
    assert Cycle.starts(900.0) == pytest.approx(expected)
    assert Cycle.starts(900.0) == pytest.approx(0.02698, rel=1e-3)


@pytest.mark.parametrize("delivered_thermal_power_in_watt", [1945.0, 3000.0, 0.0, -500.0])
def test_a_step_at_or_above_the_minimum_output_or_without_load_has_no_start(delivered_thermal_power_in_watt: float) -> None:
    """At or above the minimum output the machine runs continuously; without load, or cooling, it does not cycle.

    Catches an estimate that counts starts for continuous running or divides by a zero load.
    """
    assert Cycle.starts(delivered_thermal_power_in_watt) == 0.0


def test_the_minimum_times_floor_the_on_and_the_off_phase() -> None:
    """With 10 kJ of band heat both phases last seconds; the minimum times stretch them to 600 s each.

    At 1000 W of 1945 W the band gives 10.6 s on and 10 s off; floored, a 900 s step holds 900 / 1200 = 0.75 starts.
    Without the floors it would hold 43.7. Catches an estimate that ignores the heat pump's minimum times.
    """
    assert Cycle.starts(1000.0, band_heat_in_joule=1e4) == pytest.approx(0.75)
    assert Cycle.starts(1000.0, band_heat_in_joule=1e4, minimum_time_in_seconds=0.0) == pytest.approx(
        900.0 / (1e4 / 945.0 + 1e4 / 1000.0)
    )


@pytest.mark.parametrize(
    ("arguments", "match"),
    [
        ({"band_heat_in_joule": 0.0}, "band heat"),
        ({"minimum_running_time_in_seconds": -1.0}, "0 or more"),
        ({"minimum_thermal_power_in_watt": -1.0}, "0 or more"),
    ],
)
def test_the_cycle_estimate_refuses_impossible_inputs(arguments: Dict[str, float], match: str) -> None:
    """A band of no heat or a negative minimum time or output is refused, not estimated."""
    values = {
        "delivered_thermal_power_in_watt": 900.0,
        "minimum_thermal_power_in_watt": 1945.0,
        "band_heat_in_joule": Cycle.BAND_HEAT_IN_JOULE,
        "minimum_running_time_in_seconds": 600.0,
        "minimum_idle_time_in_seconds": 600.0,
        "seconds_per_timestep": 900.0,
        **arguments,
    }
    with pytest.raises(ValueError, match=match):
        Controller.starts_per_step_of_hysteresis_cycle(**values)


def test_whole_starts_carry_the_fraction_on() -> None:
    """0.95 and 0.1 give one start and 0.05 carried; 0.2 and 2.9 give three and 0.1; 0.3 and 0.2 none and 0.5."""
    one = Controller.whole_starts_of(accumulated_starts=0.95, starts_in_step=0.1)
    assert one.whole_starts == 1 and one.remainder == pytest.approx(0.05)
    three = Controller.whole_starts_of(accumulated_starts=0.2, starts_in_step=2.9)
    assert three.whole_starts == 3 and three.remainder == pytest.approx(0.1)
    assert Controller.whole_starts_of(accumulated_starts=0.3, starts_in_step=0.2) == AccumulatedStarts(0, 0.5)


def test_a_six_hour_cycle_at_900_s_gives_one_start_every_24_steps() -> None:
    """1/24 start per step crosses a whole start at the 24th, 48th and 72nd step, not one step late.

    Catches a rounding loss of the accumulator: 24 times 1/24 adds up to 0.9999999999999999.
    """
    accumulated = 0.0
    steps_with_a_start: List[int] = []
    for step in range(1, 73):
        result = Controller.whole_starts_of(accumulated_starts=accumulated, starts_in_step=900.0 / 21600.0)
        accumulated = result.remainder
        if result.whole_starts:
            steps_with_a_start.append(step)
    assert steps_with_a_start == [24, 48, 72]


@pytest.mark.parametrize(("accumulated", "in_step"), [(-0.1, 0.1), (0.1, -0.1)])
def test_the_accumulator_refuses_a_negative_count(accumulated: float, in_step: float) -> None:
    """A negative count would publish a wrong whole start; it is refused."""
    with pytest.raises(ValueError, match="Carried and estimated starts"):
        Controller.whole_starts_of(accumulated_starts=accumulated, starts_in_step=in_step)


class ControllerRun:

    """The space-heating controller of a floor-heated house over several steps, its inputs fake outputs."""

    #: A heating step at 900 s: the buffer at its 37.5 °C target, the heat pump delivering 900 W of 1945 W.
    VALUES: ClassVar[Dict[str, float]] = {
        Controller.WaterTemperatureInput: 37.0,
        Controller.SpaceHeatingSupplyTemperatureSetInCelsius: 35.0,
        Controller.HeatingSeason: 1.0,
        Controller.DailyAverageOutsideTemperature: 0.0,
        Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: 38.0,
        Controller.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: 36.0,
        Controller.ActualPartLoadRatioSh: 0.5,
        Controller.DeliveredThermalPowerSpaceHeatingInWatt: 900.0,
        Controller.ThermalPowerAtMinimumLoadSpaceHeatingInWatt: 1945.0,
        Controller.MaximalSpaceHeatingSupplyTemperatureInCelsius: 60.0,
    }

    def __init__(self, *, seconds_per_timestep: int = 900, storage_heat_capacity_in_joule_per_kelvin: Optional[float] = 1.0e6):
        """Build the controller, starting in heating, with every input wired to a fake output."""
        config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(
            SizingContext(
                set_heating_temperature_in_celsius=21.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
                minimum_running_time_in_seconds=600.0,
                minimum_idle_time_in_seconds=600.0,
            )
        )
        config.storage_heat_capacity_in_joule_per_kelvin = storage_heat_capacity_in_joule_per_kelvin
        self.controller = Controller(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep)
        )
        self.controller.state_at_step_start = self.controller.state_at_step_start._replace(
            mode=HeatPumpSpaceHeatingMode.HEATING
        )
        fakes: List[cp.ComponentOutput] = []
        for component_input in self.controller.inputs:
            fake = cp.ComponentOutput(
                "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
            )
            component_input.source_output = fake
            fakes.append(fake)
        self.fakes = fakes
        fft.add_global_index_of_components([*fakes, self.controller])
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, self.controller]))
        for fake in fakes:
            self.stsv.values[fake.global_index] = ControllerRun.VALUES.get(fake.field_name, 0.0)

    def starts(self) -> float:
        """The starts the controller publishes in the pass just run."""
        return self.stsv.values[self.controller.compressor_starts_channel.global_index]

    def step(self) -> float:
        """Run one converged step, one pass and the save, and return its published starts."""
        self.controller.i_simulate(timestep=0, stsv=self.stsv, force_convergence=False)
        starts = self.starts()
        self.controller.i_save_state()
        return starts


def test_the_controller_publishes_a_whole_start_once_the_accumulated_cycles_reach_one() -> None:
    """At 900 W of 1945 W on a 1 MJ/K buffer over the default 5 K band, a step holds 0.0870 starts: one start in step 12.

    The default band runs from the 35 °C flow temperature (switch-on, lower offset 0 K) to 40 °C (switch-off, upper
    offset 5 K), so the buffer takes 5 MJ across it.

    Catches a controller that publishes the fraction, that loses its accumulator between steps or never resets it.
    """
    run = ControllerRun()
    per_step = Cycle.starts(900.0, band_heat_in_joule=5.0e6)
    published = [run.step() for _ in range(46)]
    expected_first = math.ceil(1.0 / per_step)
    assert published[expected_first - 1] == 1
    assert sum(published) == math.floor(46 * per_step)
    assert all(starts in (0, 1) for starts in published)
    assert run.controller.state_at_step_start.cycle_starts_accumulated == pytest.approx(46 * per_step - sum(published))


def test_the_accumulator_survives_the_passes_of_a_step_and_only_the_save_advances_it() -> None:
    """Three passes of one step decide from the same saved fraction; only i_save_state commits the new one.

    Catches an accumulator that advances in every pass of a step, which would count one cycle per pass.
    """
    run = ControllerRun()
    run.controller.state_at_step_start = run.controller.state_at_step_start._replace(cycle_starts_accumulated=0.98)
    for _ in range(3):
        run.controller.i_simulate(timestep=0, stsv=run.stsv, force_convergence=False)
        run.controller.i_restore_state()
        assert run.starts() == 1
    assert run.controller.state_at_step_start.cycle_starts_accumulated == 0.98
    run.controller.i_save_state()
    assert run.controller.state_at_step_start.cycle_starts_accumulated == pytest.approx(
        0.98 + Cycle.starts(900.0, band_heat_in_joule=5.0e6) - 1.0
    )


def test_at_60_s_and_without_a_buffer_the_controller_estimates_nothing() -> None:
    """At 60 s the heat pump counts its own starts; without a buffer's heat capacity there is no cycle to estimate."""
    fine = ControllerRun(seconds_per_timestep=60)
    no_buffer = ControllerRun(storage_heat_capacity_in_joule_per_kelvin=None)
    no_buffer.controller.state_at_step_start = no_buffer.controller.state_at_step_start._replace(
        cycle_starts_accumulated=0.99
    )
    assert [fine.step() for _ in range(5)] == [0] * 5
    assert [no_buffer.step() for _ in range(5)] == [0] * 5


class HeatPumpCounters:

    """The heat pump's switch counters after one step, from a state before it."""

    @staticmethod
    def state(*, control_before: int, published_before: int) -> MoreAdvancedHeatPumpHPLibState:
        """A state with counters at 0 and the two modes of the step before."""
        return MoreAdvancedHeatPumpHPLibState(
            control=OperatingTrack(HeatPumpMode(control_before), 0),
            published=OperatingTrack(HeatPumpMode(published_before), 0),
            cumulative_thermal_energy_tot_in_watt_hour=0.0, cumulative_thermal_energy_space_heating_in_watt_hour=0.0,
            cumulative_thermal_energy_dhw_in_watt_hour=0.0, cumulative_electrical_energy_tot_in_watt_hour=0.0,
            cumulative_electrical_energy_space_heating_in_watt_hour=0.0,
            cumulative_electrical_energy_dhw_in_watt_hour=0.0, counter_switch_space_heating=0, counter_switch_dhw=0,
            counter_onoff=0, delta_t_secondary_side=5.0, delta_t_primary_side=0.0,
        )


@pytest.mark.parametrize(
    ("control_before", "published_before", "control_now", "published_now", "commanded", "hot_water_starts", "on_off", "space_heating", "hot_water"),
    [
        (0, 0, 1, 1, 0, 0, 1, 1, 0),  # a start from off into space heating
        (1, 0, 1, 1, 0, 0, 0, 0, 0),  # space heating resumed after a ratio-0 step: the estimate's
        (1, 0, 1, 1, 2, 0, 2, 2, 0),  # the same with two commanded starts
        (1, 1, 1, 1, 1, 0, 1, 1, 0),  # continuous running with one commanded start
        (1, 0, 2, 2, 0, 0, 1, 0, 1),  # a hot-water start after a ratio-0 space-heating step
        (1, 1, 2, 2, 0, 1, 1, 0, 1),  # space heating to hot water with one estimated start: a switch and a start
        (2, 2, 1, 1, 0, 0, 0, 1, 0),  # hot water to space heating: a switch, no start
    ],
)
def test_the_heat_pump_adds_the_commanded_starts_and_does_not_count_a_resumed_charge(
    control_before: int, published_before: int, control_now: int, published_now: int, commanded: int,
    hot_water_starts: int, on_off: int, space_heating: int, hot_water: int,
) -> None:
    """The on/off and space-heating counters grow by the commanded starts; resumed space heating is no start of its own.

    An estimated hot-water start grows the on/off counter alone: the hot-water counter counts the switch already.

    Catches a heat pump that counts a ratio-0 step's end as a start beside the controller's estimate (twice the starts)
    or that drops the estimate.
    """
    counters = MoreAdvancedHeatPumpHPLib.switch_counters(
        on_off=HeatPumpMode(published_now),
        control_on_off=HeatPumpMode(control_now),
        state=HeatPumpCounters.state(control_before=control_before, published_before=published_before),
        commanded_starts=commanded,
        hot_water_starts=hot_water_starts,
    )
    assert (counters.on_off, counters.space_heating, counters.hot_water) == (on_off, space_heating, hot_water)


def test_the_heat_pump_refuses_negative_commanded_starts() -> None:
    """A negative start would shrink a counter; it is refused."""
    with pytest.raises(ValueError, match="0 or more compressor starts"):
        MoreAdvancedHeatPumpHPLib.switch_counters(
            on_off=HeatPumpMode.SPACE_HEATING, control_on_off=HeatPumpMode.SPACE_HEATING, state=HeatPumpCounters.state(control_before=1, published_before=1),
            commanded_starts=-1, hot_water_starts=0,
        )


def test_the_start_kpis_read_the_counter() -> None:
    """The counter 0, 1, 1, 3, 3, 4 over the states 0, 1, 1, 1, 0, 2 holds four starts, three of them in space heating.

    Catches a starts KPI that still counts the ``TimeOff`` transitions and so misses the commanded starts of a step in
    which the heat pump heated throughout.
    """
    counter = np.array([0.0, 1.0, 1.0, 3.0, 3.0, 4.0])
    state = np.array([0.0, 1.0, 1.0, 1.0, 0.0, 2.0])
    assert MoreAdvancedHeatPumpHPLib.heat_pump_starts(counter) == 4
    assert MoreAdvancedHeatPumpHPLib.heat_pump_starts(np.array([])) == 0
    assert MoreAdvancedHeatPumpHPLib.space_heating_starts(counter_on_off=counter, on_off_state=state) == 3
    with pytest.raises(ValueError, match="same steps"):
        MoreAdvancedHeatPumpHPLib.space_heating_starts(counter_on_off=counter, on_off_state=state[:-1])


@pytest.mark.parametrize(
    ("heat_in_watt", "share_of_full_output", "minimum_output_in_watt", "expected"),
    [
        (4000.0, 0.5, 2000.0, 1.0),  # modulated above the minimum: one continuous run, although the ratio is 0.5
        (1000.0, 0.125, 2000.0, 0.5),  # below the minimum: it cycles
        (1500.0, 1.0, 2000.0, 1.0),  # the full output of a machine that starts up lies below its minimum
        (600.0, 0.4, 2000.0, 0.4),  # the same machine for 0.4 of the step
        (10.0, 0.1, 0.0, 1.0),  # without a minimum output it never cycles
        (0.0, 0.0, 0.0, 0.0),  # it delivers nothing
        (-500.0, 1.0, 2000.0, 1.0),  # a defrost drew more heat from the circuit than the machine delivered
    ],
)
def test_the_share_of_a_space_heating_step_the_compressor_runs(
    heat_in_watt: float, share_of_full_output: float, minimum_output_in_watt: float, expected: float
) -> None:
    """The heat over the smaller of the minimum and the full output, at most the whole step."""
    assert CompressorRunningTime.share_of_space_heating_step(
        heat_in_watt=heat_in_watt, share_of_full_output=share_of_full_output, minimum_output_in_watt=minimum_output_in_watt
    ) == pytest.approx(expected)


def test_the_heating_time_counts_the_running_share_of_every_heating_step() -> None:
    """Two whole steps, a cycling step of 0.5, a hot-water step of 0.4, a cooling and an off step: 2.9 steps of 900 s.

    Catches a hot-water step counted whole, and a machine that starts up below its minimum output counted as cycling.
    """
    hours = CompressorRunningTime.heating_time_in_hours(
        on_off_state=np.array([1.0, 1.0, 1.0, 2.0, -1.0, 0.0]),
        space_heating_thermal_power_in_watt=np.array([3000.0, 1700.0, 1000.0, 0.0, -3000.0, 0.0]),
        space_heating_ratio=np.array([0.6, 1.0, 0.2, 0.0, 1.0, 0.0]),
        hot_water_ratio=np.array([0.0, 0.0, 0.0, 0.4, 0.0, 0.0]),
        minimum_output_in_watt=2000.0,
        seconds_per_timestep=900,
    )
    assert hours == pytest.approx(2.9 * 900 / 3600)


def test_a_run_lasts_from_a_start_to_the_stop() -> None:
    """Hot water does not end a run, starts within a stretch divide it, and cooling is no run that heats.

    The steps are 15 min long. The first run is under way at the beginning and counts from there; the second stretch has two
    starts in 20 min of running time; the last run heats only the hot water.
    """
    states = np.array([1.0, 2.0, 0.0, 1.0, 1.0, 0.0, -1.0, 0.0, 2.0])
    shares = CompressorRunningTime.share_of_each_step(
        on_off_state=states,
        space_heating_thermal_power_in_watt=np.array([3000.0, 0.0, 0.0, 2000.0, 666.0, 0.0, -3000.0, 0.0, 0.0]),
        space_heating_ratio=np.array([0.6, 0.0, 0.0, 0.5, 0.1, 0.0, 1.0, 0.0, 0.0]),
        hot_water_ratio=np.array([0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.4]),
        minimum_output_in_watt=2000.0,
    )
    np.testing.assert_allclose(shares, [1.0, 1.0, 0.0, 1.0, 0.333, 0.0, 0.0, 0.0, 0.4])
    runs = CompressorRunningTime.heating_runs(
        on_off_state=states, counter_on_off=np.array([0.0, 0.0, 0.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0]), running_minutes=shares * 15.0
    )
    assert runs.for_the_rooms_in_minutes == pytest.approx((30.0, 9.9975, 9.9975))
    assert runs.for_hot_water_only_in_minutes == pytest.approx((6.0,))


@pytest.mark.parametrize(
    ("states", "counter", "for_the_rooms", "for_hot_water_only"),
    [
        ([0, 1, 0, 1, 0, 2], [0, 0, 0, 1, 1, 2], (4.0,), (2.0,)),  # the first stretch has no counted start: one run with the second
        ([0, 1, 0, 2, 0, 0], [0, 0, 0, 1, 1, 1], (4.0,), ()),  # that run heats the rooms, although its counted start is one of hot water
        ([-1, 1, 0, 1, 0, 0], [1, 1, 1, 2, 2, 2], (2.0, 2.0), ()),  # heating right after cooling is a run without a counted start
        ([0, 1, 0, 1, 0, 0], [0, 1, 1, 1, 1, 1], (2.0, 2.0), ()),  # what is left at the end is the part of a run
        ([1, 1, 0, 1, 0, 0], [7, 8, 8, 9, 9, 9], (2.0, 2.0, 2.0), ()),  # under way at first with 7 earlier starts, then two more
        ([0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0], (), ()),
    ],
    ids=["no start, then one", "start of hot water", "after cooling", "open at the end", "under way at first", "always off"],
)
def test_running_time_without_a_counted_start_belongs_to_the_next_run(
    states: List[int], counter: List[int], for_the_rooms: Tuple[float, ...], for_hot_water_only: Tuple[float, ...]
) -> None:
    """The heat pump adds up fractions of starts, so not every stretch of 2 min has a start of its own."""
    runs = CompressorRunningTime.heating_runs(
        on_off_state=np.array(states, dtype=float), counter_on_off=np.array(counter, dtype=float), running_minutes=np.full(6, 2.0)
    )
    assert (runs.for_the_rooms_in_minutes, runs.for_hot_water_only_in_minutes) == (for_the_rooms, for_hot_water_only)


def test_the_running_time_refuses_values_that_do_not_fit() -> None:
    """Values of other steps, ratios beyond 1 and hot water without a ratio are faults of the results; a minimum may differ by step."""
    two_steps: Dict[str, Any] = {
        "on_off_state": np.array([1.0, 2.0]), "space_heating_thermal_power_in_watt": np.array([500.0, 0.0]),
        "space_heating_ratio": np.array([0.1, 0.0]), "hot_water_ratio": np.array([0.0, 0.4]), "minimum_output_in_watt": np.array([1000.0, 0.0]),
    }
    np.testing.assert_allclose(CompressorRunningTime.share_of_each_step(**two_steps), [0.5, 0.4])
    for name, value, message in (
        ("hot_water_ratio", np.array([0.4]), "2, 2, 2, 1 steps"),
        ("hot_water_ratio", np.array([0.0, 1.5]), "from 0 to 1, got 0.1 to 1.5"),
        ("space_heating_ratio", np.array([-0.1, 0.0]), "from 0 to 1, got -0.1 to 0.4"),
        ("hot_water_ratio", None, "is missing"),
    ):
        with pytest.raises(ValueError, match=message):
            CompressorRunningTime.share_of_each_step(**{**two_steps, name: value})
    with pytest.raises(ValueError, match="2, 1, 2 steps"):
        CompressorRunningTime.heating_runs(on_off_state=np.ones(2), counter_on_off=np.ones(1), running_minutes=np.ones(2))
    CompressorRunningTime.refuse_different_lengths(np.ones(2), np.zeros(2))
    with pytest.raises(ValueError, match="3, 2 steps"):
        CompressorRunningTime.refuse_different_lengths(np.ones(3), np.zeros(2))


class Sizing:

    """The heat pump, its buffer and its space-heating controller, resolved together by the sizing engine."""

    #: The facts of the building and the site the three read.
    SEED: ClassVar[SizingContext] = SizingContext(
        heating_load_in_watt=7780.75,
        heating_reference_temperature_in_celsius=-7.0,
        technical_room_location=InstallationLocation.HEATED_ZONE,
        heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
        set_heating_temperature_in_celsius=20.0,
    )

    @staticmethod
    def buffer(name: str) -> SimpleHotWaterStorageConfig:
        """A heat pump's buffer, sized at 50 l/kW."""
        config = SimpleHotWaterStorageConfig.preset_buffer(name)
        config.sizing_option = HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_HEAT_PUMP
        return config

    @staticmethod
    def controller() -> MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig:
        """The preset space-heating controller."""
        return MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("ControllerSH")


def test_the_buffer_contributes_its_heat_capacity_and_the_controller_reads_it() -> None:
    """The buffer of 415.20 l (50 l/kW of the defrost-margined 8.30 kW machine) contributes 1.722 MJ/K; the controller reads it.

    Catches a fact that is not declared, computed from the wrong volume, or not bound to the controller's sized field.
    """
    heat_pump, buffer, controller = resolve_all(
        [MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump"), Sizing.buffer("Buffer"), Sizing.controller()],
        seed=Sizing.SEED,
    )
    volume_in_liter = buffer.volume_heating_water_storage_in_liter
    assert volume_in_liter == pytest.approx(415.20)
    assert SimpleHotWaterStorageConfig.sizing_facts(buffer, SizingContext()) == {
        "storage_heat_capacity_in_joule_per_kelvin": volume_in_liter * 0.992 * 4180.0
    }
    assert controller.storage_heat_capacity_in_joule_per_kelvin == pytest.approx(volume_in_liter * 0.992 * 4180.0)
    assert controller.heat_pump_minimum_running_time_in_seconds == heat_pump.minimum_running_time_in_seconds == 600
    assert controller.heat_pump_minimum_idle_time_in_seconds == heat_pump.minimum_idle_time_in_seconds == 600


def test_a_stated_heat_capacity_wins_and_a_machine_that_does_not_cycle_contributes_no_minimum_times() -> None:
    """A stated 2 MJ/K stays; a heat pump with cycling off contributes 0 s for both minimum times."""
    heat_pump = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    heat_pump.cycling_mode = False
    controller = Sizing.controller()
    controller.storage_heat_capacity_in_joule_per_kelvin = 2.0e6
    _, _, resolved = resolve_all([heat_pump, Sizing.buffer("Buffer"), controller], seed=Sizing.SEED)
    assert resolved.storage_heat_capacity_in_joule_per_kelvin == 2.0e6
    assert resolved.heat_pump_minimum_running_time_in_seconds == 0.0
    assert resolved.heat_pump_minimum_idle_time_in_seconds == 0.0


def test_two_buffers_are_refused_with_the_sources_snippet() -> None:
    """Beside two buffers the controller's bare fact is ambiguous; the engine names both and the sources to write."""
    with pytest.raises(SizingError, match="storage_heat_capacity_in_joule_per_kelvin") as refusal:
        resolve_all(
            [
                MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump"),
                Sizing.buffer("BufferA"),
                Sizing.buffer("BufferB"),
                Sizing.controller(),
            ],
            seed=Sizing.SEED,
        )
    assert "BufferA" in str(refusal.value) and "BufferB" in str(refusal.value)


def test_without_a_buffer_the_auto_field_is_refused_and_a_stated_none_resolves() -> None:
    """No buffer provides the heat capacity: AUTO is refused, a stated None resolves, and its controller estimates nothing."""
    with pytest.raises(ConfigSizingError, match="storage_heat_capacity_in_joule_per_kelvin"):
        resolve_all([MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump"), Sizing.controller()], seed=Sizing.SEED)
    controller = Sizing.controller()
    controller.storage_heat_capacity_in_joule_per_kelvin = None
    _, resolved = resolve_all([MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump"), controller], seed=Sizing.SEED)
    assert resolved.storage_heat_capacity_in_joule_per_kelvin is None
    estimate = Controller(config=resolved, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900))
    assert estimate.storage_heat_capacity_in_joule_per_kelvin is None


def test_the_composed_house_s_controller_reads_its_buffer_s_heat_capacity() -> None:
    """In the composed heat-pump house the controller holds the buffer's heat capacity and the 600 s times.

    Catches a house in which the fact does not bind, for example because a second store declared it.
    """
    configured = PinnedTwin.configure()
    buffer = configured.config_of(PinnedTwin.BUFFER)
    controller = configured.config_of("heating-ControllerSH")
    assert controller.storage_heat_capacity_in_joule_per_kelvin == pytest.approx(
        SimpleHotWaterStorageConfig.heat_capacity_in_joule_per_kelvin_of(buffer.volume_heating_water_storage_in_liter)
    )
    assert controller.heat_pump_minimum_running_time_in_seconds == 600
    assert controller.heat_pump_minimum_idle_time_in_seconds == 600


def test_the_heat_capacity_of_a_vessel_refuses_an_empty_one() -> None:
    """155.6 l take 0.645 MJ/K; a vessel of 0 l or of no finite volume is refused."""
    assert SimpleHotWaterStorageConfig.heat_capacity_in_joule_per_kelvin_of(155.6) == pytest.approx(155.6 * 0.992 * 4180.0)
    for volume_in_liter in (0.0, -1.0, math.nan):
        with pytest.raises(ValueError, match="finite volume above 0 l"):
            SimpleHotWaterStorageConfig.heat_capacity_in_joule_per_kelvin_of(volume_in_liter)


@pytest.mark.parametrize(
    ("seconds_per_timestep", "return_in_celsius", "set_temperature_in_celsius", "ratio", "idle_share"),
    [
        (900, 30.0, 33.0, 0.1, 0.72),  # 418 W of the 1500 W minimum output
        (900, 59.0, 65.0, 0.5, 0.5),  # above the compressor's 60 °C limit: it runs half the step, the rod adds the rest
        (60, 30.0, 33.0, 0.1, 0.0),  # a short step counts its starts from the on/off state alone
    ],
)
def test_a_hot_water_charge_after_a_cycling_step_counts_the_idle_share_as_a_start(
    seconds_per_timestep: int, return_in_celsius: float, set_temperature_in_celsius: float, ratio: float, idle_share: float
) -> None:
    """At 900 s the idle shares before hot-water charges add up to whole starts; the pause of a charge adds nothing.

    The heat pump heats the building for a step, charges hot water, pauses the charge for eight steps (120 min at 900 s)
    and ends it. Then it heats the building for nine steps, has a hot-water step at a ratio of 0, which runs and counts
    nothing, heats once more and charges hot water twice. Each step runs in two passes, so a pass that keeps what the
    pass before it counted fails.
    """
    space_heating = {
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_in_celsius,
        MoreAdvancedHeatPumpHPLib.EmitterReturnTemperatureSH: return_in_celsius,  # no colder water behind a buffer
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: set_temperature_in_celsius,
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: ratio,
    }
    hot_water = {**space_heating, MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2.0}
    no_charge = {**hot_water, MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 0.0}
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=seconds_per_timestep)
    first_charge = [space_heating, hot_water] + 8 * [space_heating] + [hot_water]
    second_charge = 9 * [space_heating] + [no_charge, space_heating] + 2 * [hot_water]
    starts_and_fraction: List[float] = []
    counted = 0.0
    for values in first_charge + second_charge:
        heat_pump.i_save_state()
        SingleStep.step(heat_pump, values)
        heat_pump.i_restore_state()
        outputs = SingleStep.step(heat_pump, values)
        started = outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] > counted
        assert (outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] > 0.0) == started
        counted = outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff]
        assert 0.0 <= heat_pump.state.hot_water_start_fraction < 1.0
        starts_and_fraction.append(counted + heat_pump.state.hot_water_start_fraction)
    assert starts_and_fraction == pytest.approx([0.0] + [idle_share] * 21 + [2 * idle_share] * 2, abs=0.01)
