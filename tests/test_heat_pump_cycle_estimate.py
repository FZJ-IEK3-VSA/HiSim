"""The space-heating controller estimates the heat pump's starts above the part-load threshold from the hysteresis cycle.

Above 600 s a step is longer than the heat pump's cycles, so its on/off state cannot show them. The controller computes
``t_on = Q / (P_min - P)`` and ``t_off = Q / P`` from the delivered mean power ``P``, the minimum output ``P_min`` and
the heat ``Q`` the buffer takes across its hysteresis band, each at least the heat pump's minimum time, and counts
``dt / (t_on + t_off)`` starts per step through an accumulator in its state. The heat pump adds the whole starts to its
counters, and its KPIs read the counter. The buffer's heat capacity and the heat pump's minimum times reach the
controller as sizing facts.
"""

import math
from typing import ClassVar, Dict, List, Optional

import numpy as np
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    AccumulatedStarts,
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.cycling import CompressorRunningTime, HotWaterSwitchOverTracker
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibState,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.simple_water_storage import HotWaterStorageSizingEnum, SimpleHotWaterStorageConfig
from hisim.config import ComponentID, SizingContext, resolve_all
from hisim.config.laws import ConfigSizingError, SizingError
from hisim.loadtypes import HeatDistributionSystemType, InstallationLocation
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_energy_system_explicit_sizes import PinnedTwin
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base

Controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating


class Cycle:

    """The numbers of the twin's 389.04 l buffer, its 1945 W minimum output and the 600 s minimum times."""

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
    def state(*, control_before: float, published_before: float) -> MoreAdvancedHeatPumpHPLibState:
        """A state with counters at 0 and the two modes of the step before."""
        return MoreAdvancedHeatPumpHPLibState(
            time_on_heating=0, time_off=0, time_on_cooling=0, on_off_previous=control_before,
            published_time_on_heating=0, published_time_on_cooling=0, published_time_off=0, published_on_off_previous=published_before,
            cumulative_thermal_energy_tot_in_watt_hour=0.0, cumulative_thermal_energy_space_heating_in_watt_hour=0.0,
            cumulative_thermal_energy_dhw_in_watt_hour=0.0, cumulative_electrical_energy_tot_in_watt_hour=0.0,
            cumulative_electrical_energy_space_heating_in_watt_hour=0.0,
            cumulative_electrical_energy_dhw_in_watt_hour=0.0, counter_switch_space_heating=0, counter_switch_dhw=0,
            counter_onoff=0, delta_t_secondary_side=5.0, delta_t_primary_side=0.0,
        )


@pytest.mark.parametrize(
    ("control_before", "published_before", "control_now", "published_now", "commanded", "on_off", "space_heating"),
    [
        (0, 0, 1, 1, 0, 1, 1),  # a start from off into space heating
        (1, 0, 1, 1, 0, 0, 0),  # space heating resumed after a ratio-0 step: the estimate's
        (1, 0, 1, 1, 2, 2, 2),  # the same with two commanded starts
        (1, 1, 1, 1, 1, 1, 1),  # continuous running with one commanded start
        (1, 0, 2, 2, 0, 1, 0),  # a hot-water start after a ratio-0 space-heating step
        (2, 2, 1, 1, 0, 0, 1),  # hot water to space heating: a switch, no start
    ],
)
def test_the_heat_pump_adds_the_commanded_starts_and_does_not_count_a_resumed_charge(
    control_before: float, published_before: float, control_now: float, published_now: float, commanded: int,
    on_off: int, space_heating: int,
) -> None:
    """The on/off and space-heating counters grow by the commanded starts; resumed space heating is no start of its own.

    Catches a heat pump that counts a ratio-0 step's end as a start beside the controller's estimate (twice the starts)
    or that drops the estimate.
    """
    counters = MoreAdvancedHeatPumpHPLib.switch_counters(
        on_off=published_now,
        control_on_off=control_now,
        state=HeatPumpCounters.state(control_before=control_before, published_before=published_before),
        commanded_starts=commanded,
    )
    assert (counters.on_off, counters.space_heating) == (on_off, space_heating)


def test_the_heat_pump_refuses_negative_commanded_starts() -> None:
    """A negative start would shrink a counter; it is refused."""
    with pytest.raises(ValueError, match="0 or more compressor starts"):
        MoreAdvancedHeatPumpHPLib.switch_counters(
            on_off=1, control_on_off=1, state=HeatPumpCounters.state(control_before=1, published_before=1), commanded_starts=-1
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
    """The buffer of 389.04 l contributes 1.613 MJ/K; the controller resolves to it and to the heat pump's 600 s times.

    Catches a fact that is not declared, computed from the wrong volume, or not bound to the controller's sized field.
    """
    heat_pump, buffer, controller = resolve_all(
        [MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump"), Sizing.buffer("Buffer"), Sizing.controller()],
        seed=Sizing.SEED,
    )
    volume_in_liter = buffer.volume_heating_water_storage_in_liter
    assert volume_in_liter == pytest.approx(389.04)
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


def test_hot_water_switch_over_tracker_accumulates_idle_share_on_cycling_sh_to_dhw() -> None:
    """At 0.3 of P_min (idle share 0.7), ten fresh SH->DHW charges emit 7 whole starts with 0 remainder."""
    tracker = HotWaterSwitchOverTracker()
    emitted: List[int] = []
    for _ in range(10):
        sh_starts, tracker = tracker.after_step(
            runs_part_load=True,
            previous_published_mode=0,
            published_mode=1,
            space_heating_actual_ratio=0.3,
            hot_water_actual_ratio=0.0,
            space_heating_thermal_power_in_watt=0.3 * 1945.0,
            minimum_thermal_power_in_watt=1945.0,
        )
        assert sh_starts == 0
        assert tracker.preceding_cycling_idle_share == pytest.approx(0.7)
        dhw_starts, tracker = tracker.after_step(
            runs_part_load=True,
            previous_published_mode=1,
            published_mode=2,
            space_heating_actual_ratio=0.0,
            hot_water_actual_ratio=0.6,
            space_heating_thermal_power_in_watt=0.0,
            minimum_thermal_power_in_watt=1945.0,
        )
        emitted.append(dhw_starts)
    assert emitted == [0, 1, 1, 0, 1, 1, 0, 1, 1, 1]
    assert sum(emitted) == 7
    assert tracker.accumulated_starts == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("runs_part_load", "sh_prev_mode", "sh_ratio", "sh_power_w", "dhw_ratio"),
    [
        (False, 0, 0.3, 583.5, 1.0),  # <= 600 s: never estimates switch-over starts
        (True, 0, 1.0, 1500.0, 1.0),  # whole-step SH (e.g. defrost lowered net heat below P_min): continuous, not cycling
        (True, 0, 0.5, 2500.0, 1.0),  # partial SH above P_min (e.g. PV modulation): not cycling
        (True, 2, 0.3, 583.5, 1.0),  # 2 -> 1 -> 2 priority-limit pause: not a new DHW charge beginning
        (True, 0, 0.3, 583.5, 0.0),  # DHW step that ran nothing (ratio 0): no compressor start
    ],
)
def test_hot_water_switch_over_tracker_ignores_non_cycling_and_fine_steps(
    runs_part_load: bool, sh_prev_mode: float, sh_ratio: float, sh_power_w: float, dhw_ratio: float
) -> None:
    """Fine steps, continuous SH, non-cycling partial SH, priority bounces and zero-ratio DHW emit 0 starts."""
    tracker = HotWaterSwitchOverTracker(accumulated_starts=0.95)
    starts_sh, tracker = tracker.after_step(
        runs_part_load=runs_part_load,
        previous_published_mode=sh_prev_mode,
        published_mode=1,
        space_heating_actual_ratio=sh_ratio,
        hot_water_actual_ratio=0.0,
        space_heating_thermal_power_in_watt=sh_power_w,
        minimum_thermal_power_in_watt=1945.0,
    )
    starts_dhw, tracker = tracker.after_step(
        runs_part_load=runs_part_load,
        previous_published_mode=1,
        published_mode=2,
        space_heating_actual_ratio=0.0,
        hot_water_actual_ratio=dhw_ratio,
        space_heating_thermal_power_in_watt=0.0,
        minimum_thermal_power_in_watt=1945.0,
    )
    assert (starts_sh, starts_dhw) == (0, 0)
    assert tracker.accumulated_starts == pytest.approx(0.95)


def test_hot_water_switch_over_tracker_refuses_negative_minimum_power() -> None:
    """Negative minimum thermal power is refused."""
    with pytest.raises(ValueError, match="0 W or more"):
        HotWaterSwitchOverTracker().after_step(
            runs_part_load=True,
            previous_published_mode=1,
            published_mode=2,
            space_heating_actual_ratio=0.0,
            hot_water_actual_ratio=1.0,
            space_heating_thermal_power_in_watt=0.0,
            minimum_thermal_power_in_watt=-1.0,
        )


def test_switch_counters_add_hot_water_switch_over_start_only_to_on_off() -> None:
    """A 1->2 hot-water switch-over start increments CounterOnOff without double-counting DHW or SH switches."""
    counters = MoreAdvancedHeatPumpHPLib.switch_counters(
        on_off=2,
        control_on_off=2,
        state=HeatPumpCounters.state(control_before=1, published_before=1),
        commanded_starts=0,
        hot_water_switch_over_starts=1,
    )
    assert (counters.on_off, counters.hot_water, counters.space_heating) == (1, 1, 0)
    with pytest.raises(ValueError, match="0 or more compressor starts"):
        MoreAdvancedHeatPumpHPLib.switch_counters(
            on_off=2,
            control_on_off=2,
            state=HeatPumpCounters.state(control_before=1, published_before=1),
            commanded_starts=0,
            hot_water_switch_over_starts=-1,
        )


def test_heat_pump_component_counts_hot_water_switch_over_starts_above_600_s_only() -> None:
    """At 900 s, cycling SH -> DHW adds a CounterOnOff start and books start-up loss; at 60 s it adds none.

    Also checks that multi-pass i_restore_state does not double-accumulate the switch-over tracker within a step.
    """
    base_inputs: Dict[str, float] = {
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.04,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.03,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 33.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: 33.0,
        MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: 60.0,
        MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: 60.0,
    }
    sh_cycling = {**base_inputs, MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1, MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 0.1}
    dhw_charge = {**base_inputs, MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1, MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2}

    hp_900 = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=900, cycling_mode=False)
    hp_900.state.hot_water_switch_over = HotWaterSwitchOverTracker(accumulated_starts=0.5)
    hp_900.previous_state = hp_900.state.self_copy()

    # Step 1: cycling space-heating step (SingleStep.heat_pump starts already in mode 1; 0.1 ratio -> idle share ~0.73)
    out_sh = SingleStep.step(hp_900, sh_cycling)
    hp_900.i_save_state()
    assert out_sh[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState] == 1
    assert out_sh[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] < hp_900.minimum_thermal_output_power_in_watt
    assert out_sh[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 0
    assert hp_900.state.hot_water_switch_over.preceding_cycling_idle_share > 0.5

    # Step 2: fresh DHW charge (1 -> 2): 0.5 + >0.5 crosses 1.0 -> adds 1 CounterOnOff start and books start-up loss.
    # Run twice with i_restore_state between passes to prove no per-pass accumulation.
    out_dhw_pass1 = SingleStep.step(hp_900, dhw_charge)
    hp_900.i_restore_state()
    out_dhw_pass2 = SingleStep.step(hp_900, dhw_charge)
    hp_900.i_save_state()
    assert out_dhw_pass1[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
    assert out_dhw_pass2[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
    assert out_dhw_pass2[MoreAdvancedHeatPumpHPLib.CounterSwitchToDHW] == 1
    assert out_dhw_pass2[MoreAdvancedHeatPumpHPLib.CounterSwitchToSH] == 0
    assert out_dhw_pass2[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] > 0.0

    # At 60 s (below part-load threshold): identical 1 -> 2 transition adds no switch-over start or loss.
    hp_60 = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=60, cycling_mode=False)
    out_sh_60 = SingleStep.step(hp_60, sh_cycling)
    hp_60.i_save_state()
    assert out_sh_60[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 0
    out_dhw_60 = SingleStep.step(hp_60, dhw_charge)
    assert out_dhw_60[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 0
    assert out_dhw_60[MoreAdvancedHeatPumpHPLib.CounterSwitchToDHW] == 1
    assert out_dhw_60[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == 0.0
