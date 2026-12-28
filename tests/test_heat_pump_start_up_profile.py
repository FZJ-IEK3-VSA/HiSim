"""Tests of a compressor's start: its heat rises over some minutes while its electricity does not (:class:`StartUpProfile`)."""

import math
from typing import ClassVar, Dict, List, Tuple

import pytest

from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, StartUpProfile
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import OperatingTrack
from hisim.contracts.compressor_running_time import HeatPumpMode
from tests.test_heat_pump_flow_booking import SingleStep
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE

pytestmark = pytest.mark.base


class TestTheRampOfTheHeat:
    """:meth:`StartUpProfile.thermal_ramp_share`: the mean of ``1 - e^(-t / 120 s)`` over a stretch of the run."""

    @pytest.mark.parametrize(
        ("elapsed_seconds", "duration_in_seconds", "expected"),
        [(0.0, 60.0, 0.213061), (60.0, 60.0, 0.522698), (0.0, 900.0, 0.866740), (0.0, 0.0, 0.0), (120.0, 0.0, 0.632121)],
    )
    def test_the_share_is_the_mean_of_the_rise(self, elapsed_seconds: float, duration_in_seconds: float, expected: float) -> None:
        """``1 - 2 (1 - e^-0.5)`` over the first minute, ``1 - (1 - e^-7.5) / 7.5`` over 15 min, ``1 - e^-1`` at 2 min."""
        share = StartUpProfile.thermal_ramp_share(elapsed_seconds=elapsed_seconds, duration_in_seconds=duration_in_seconds)
        assert share == pytest.approx(expected, abs=1e-6)

    @pytest.mark.parametrize(("elapsed_seconds", "duration_in_seconds"), [(-1.0, 60.0), (math.nan, 60.0), (0.0, -1.0), (0.0, math.nan)])
    def test_a_time_below_zero_or_nan_is_refused(self, elapsed_seconds: float, duration_in_seconds: float) -> None:
        """Such a time would give a share outside 0 to 1."""
        with pytest.raises(ValueError, match="0 s or more"):
            StartUpProfile.thermal_ramp_share(elapsed_seconds=elapsed_seconds, duration_in_seconds=duration_in_seconds)

    @pytest.mark.parametrize(
        ("elapsed_seconds", "duration_in_seconds", "expected_in_seconds"),
        [(0.0, 60.0, 47.2163), (60.0, 60.0, 28.6381), (0.0, 600.0, 119.1914), (0.0, 0.0, 0.0)],
    )
    def test_the_late_heat_is_what_the_ramp_withholds(self, elapsed_seconds: float, duration_in_seconds: float, expected_in_seconds: float) -> None:
        """``120 s (1 - e^-0.5)``, ``120 s (e^-0.5 - e^-1)`` and ``120 s (1 - e^-5)`` of steady heat."""
        late_in_seconds = StartUpProfile.late_heat_in_seconds(elapsed_seconds=elapsed_seconds, duration_in_seconds=duration_in_seconds)
        assert late_in_seconds == pytest.approx(expected_in_seconds, abs=1e-4)

    def test_late_heat_of_a_negative_time_is_refused(self) -> None:
        """A stretch of negative length would give heat back."""
        with pytest.raises(ValueError, match="0 s or more"):
            StartUpProfile.late_heat_in_seconds(elapsed_seconds=0.0, duration_in_seconds=-1.0)


class TestTheHoldEnergy:
    """:meth:`StartUpProfile.hold_energy_in_joule`: what the hold power of the first minute adds."""

    @pytest.mark.parametrize(
        ("control", "elapsed_seconds", "running_time_in_seconds", "commanded_in_watt", "expected_in_joule"),
        [
            (CompressorControl.INVERTER, 0.0, 60.0, 500.0, 30000.0),
            (CompressorControl.INVERTER, 0.0, 900.0, 500.0, 30000.0),
            (CompressorControl.INVERTER, 0.0, 20.0, 500.0, 10000.0),
            (CompressorControl.INVERTER, 45.0, 60.0, 500.0, 7500.0),
            (CompressorControl.INVERTER, 60.0, 60.0, 500.0, 0.0),
            (CompressorControl.INVERTER, 0.0, 60.0, 1200.0, 0.0),
            (CompressorControl.ON_OFF, 0.0, 60.0, 500.0, 90000.0),
        ],
    )
    def test_the_hold_adds_up_to_60_s_of_the_power_missing_to_it(
        self, control: CompressorControl, elapsed_seconds: float, running_time_in_seconds: float, commanded_in_watt: float, expected_in_joule: float
    ) -> None:
        """At 2000 W of full load an inverter holds 1000 W and a fixed-speed compressor 2000 W."""
        energy_in_joule = StartUpProfile.hold_energy_in_joule(
            compressor_control=control,
            elapsed_seconds=elapsed_seconds,
            running_time_in_seconds=running_time_in_seconds,
            commanded_electrical_power_in_watt=commanded_in_watt,
            full_load_electrical_power_in_watt=2000.0,
        )
        assert energy_in_joule == pytest.approx(expected_in_joule)

    @pytest.mark.parametrize(
        ("argument", "value"),
        [
            ("elapsed_seconds", math.nan), ("running_time_in_seconds", -1.0), ("commanded_electrical_power_in_watt", -1.0),
            ("full_load_electrical_power_in_watt", math.nan),
        ],
    )
    def test_an_argument_outside_its_range_is_refused(self, argument: str, value: float) -> None:
        """A negative commanded power would raise the energy, and a NaN would pass through."""
        arguments = {
            "elapsed_seconds": 0.0, "running_time_in_seconds": 60.0, "commanded_electrical_power_in_watt": 500.0,
            "full_load_electrical_power_in_watt": 2000.0, argument: value,
        }
        with pytest.raises(ValueError, match=f"{argument}={value!r}"):
            StartUpProfile.hold_energy_in_joule(compressor_control=CompressorControl.INVERTER, **arguments)


class TestTheLossOfAStart:
    """:meth:`StartUpProfile.start_up_loss_in_joule` of a machine with 2000 W of full load."""

    #: A whole start of an inverter asked for 500 W over 10 min, in J: 60 s * 500 W of hold and 500 W * 120 s * (1 - e^-5).
    WHOLE_START_IN_JOULE: ClassVar[float] = 89595.7

    @staticmethod
    def loss_in_joule(  # pylint: disable=too-many-arguments
        *,
        commanded_in_watt: float = 500.0,
        elapsed_seconds: float = 0.0,
        running_time_in_seconds: float = 60.0,
        seconds_per_timestep: float = 60.0,
        estimated_starts: int = 0,
        control: CompressorControl = CompressorControl.INVERTER,
        full_load_in_watt: float = 2000.0,
    ) -> float:
        """Return the loss of a step that asks for a power while it runs, its heat reduced by the start-up."""
        share = StartUpProfile.thermal_ramp_share(elapsed_seconds=elapsed_seconds, duration_in_seconds=running_time_in_seconds)
        return StartUpProfile.start_up_loss_in_joule(
            compressor_control=control,
            elapsed_seconds=elapsed_seconds,
            running_time_in_seconds=running_time_in_seconds,
            electrical_power_in_watt=commanded_in_watt * share * running_time_in_seconds / seconds_per_timestep,
            steady_electrical_power_in_watt=commanded_in_watt * running_time_in_seconds / seconds_per_timestep,
            full_load_electrical_power_in_watt=full_load_in_watt,
            estimated_starts=estimated_starts,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=seconds_per_timestep,
        )

    @pytest.mark.parametrize(
        ("control", "commanded_in_watt", "expected_in_joule"),
        [
            (CompressorControl.INVERTER, 500.0, 53608.2),
            (CompressorControl.INVERTER, 1600.0, 75546.1),
            (CompressorControl.INVERTER, 2000.0, 94432.6),
            (CompressorControl.ON_OFF, 500.0, 113608.2),
        ],
    )
    def test_the_first_minute(self, control: CompressorControl, commanded_in_watt: float, expected_in_joule: float) -> None:
        """The minute draws the larger of hold and command, 1000, 1600, 2000 and 2000 W, and books 0.2131 of the command with heat."""
        assert self.loss_in_joule(control=control, commanded_in_watt=commanded_in_watt) == pytest.approx(expected_in_joule, abs=0.1)

    @pytest.mark.parametrize("seconds_per_timestep", [60, 300, 600, 900, 3600])
    def test_a_start_costs_the_same_at_every_step_length(self, seconds_per_timestep: int) -> None:
        """The steps of one start add up to it: a step longer than 10 min books only what its first 10 min withhold."""
        loss_in_joule = sum(
            self.loss_in_joule(elapsed_seconds=start, running_time_in_seconds=seconds_per_timestep, seconds_per_timestep=seconds_per_timestep)
            for start in range(0, 3600, seconds_per_timestep)
        )
        assert loss_in_joule == pytest.approx(self.WHOLE_START_IN_JOULE, abs=0.1)

    def test_a_partial_step_loses_what_its_running_time_loses(self) -> None:
        """360 s of a 900 s step lose what six 60 s steps lose, although the step books the electricity as a mean over 900 s."""
        coarse_in_joule = self.loss_in_joule(running_time_in_seconds=360.0, seconds_per_timestep=900.0)
        fine_in_joule = sum(self.loss_in_joule(elapsed_seconds=start) for start in range(0, 360, 60))
        assert coarse_in_joule == pytest.approx(30000.0 + 60000.0 * (1.0 - math.exp(-3.0)))
        assert coarse_in_joule == pytest.approx(fine_in_joule)

    def test_ten_minutes_after_the_start_nothing_is_lost(self) -> None:
        """The last step with a loss begins at 540 s."""
        assert self.loss_in_joule(elapsed_seconds=540.0) > 0.0
        assert self.loss_in_joule(elapsed_seconds=600.0) == 0.0

    def test_an_estimated_start_costs_a_whole_run(self) -> None:
        """A step that runs 360 of 900 s holds one start of a 10 min run, the minimum running time, and two cost twice that."""
        one, two = (
            self.loss_in_joule(elapsed_seconds=86400.0, running_time_in_seconds=360.0, seconds_per_timestep=900.0, estimated_starts=starts)
            for starts in (1, 2)
        )
        assert one == pytest.approx(self.WHOLE_START_IN_JOULE, abs=0.1)
        assert two == pytest.approx(2.0 * one)

    def test_a_start_at_the_begin_of_the_step_costs_its_own_beside_an_estimated_one(self) -> None:
        """The estimate adds up fractions of earlier steps, so both are counted and both cost: 2 * 89.6 kJ in a step of 900 s."""
        loss_in_joule = self.loss_in_joule(running_time_in_seconds=900.0, seconds_per_timestep=900.0, estimated_starts=1)
        assert loss_in_joule == pytest.approx(2.0 * self.WHOLE_START_IN_JOULE, abs=0.2)

    def test_heat_at_a_better_cop_than_the_steady_one_loses_the_rest_of_the_commanded_power(self) -> None:
        """At 1600 W commanded a minute whose heat takes 300 W loses 1300 W: the compressor draws 1600 W whatever the COP."""
        loss_in_joule = StartUpProfile.start_up_loss_in_joule(
            compressor_control=CompressorControl.INVERTER, elapsed_seconds=0.0, running_time_in_seconds=60.0, electrical_power_in_watt=300.0,
            steady_electrical_power_in_watt=1600.0, full_load_electrical_power_in_watt=2000.0, estimated_starts=0,
            minimum_running_time_in_seconds=600.0, seconds_per_timestep=60.0,
        )
        assert loss_in_joule == pytest.approx(60.0 * 1300.0)

    def test_the_electricity_stays_within_the_full_load(self) -> None:
        """Three estimated starts of a step at 1900 of 2000 W book the 100 W that are left over 900 s, not three starts."""
        loss_in_joule = self.loss_in_joule(
            commanded_in_watt=1900.0, elapsed_seconds=86400.0, running_time_in_seconds=900.0, seconds_per_timestep=900.0, estimated_starts=3
        )
        assert loss_in_joule == pytest.approx(90000.0)

    @pytest.mark.parametrize("estimated_starts", [0, 1])
    def test_a_draw_above_the_full_load_loses_nothing(self, estimated_starts: int) -> None:
        """Water hotter than the buffer costs more than the full load at the buffer's temperature, and a start adds nothing to it."""
        assert self.loss_in_joule(full_load_in_watt=100.0, estimated_starts=estimated_starts) == 0.0

    @pytest.mark.parametrize(("running_time_in_seconds", "commanded_in_watt"), [(0.0, 500.0), (60.0, 0.0)])
    def test_a_compressor_that_does_not_run_loses_nothing(self, running_time_in_seconds: float, commanded_in_watt: float) -> None:
        """A step that only defrosts has no running time left for heat, and a step without electricity no compressor."""
        assert self.loss_in_joule(running_time_in_seconds=running_time_in_seconds, commanded_in_watt=commanded_in_watt) == 0.0

    @pytest.mark.parametrize(
        ("argument", "value"),
        [
            ("elapsed_seconds", -1.0), ("elapsed_seconds", math.nan), ("running_time_in_seconds", 61.0), ("seconds_per_timestep", math.inf),
            ("electrical_power_in_watt", -1.0), ("steady_electrical_power_in_watt", math.nan), ("full_load_electrical_power_in_watt", math.nan), ("estimated_starts", -1),
            ("minimum_running_time_in_seconds", -1.0),
        ],
    )
    def test_an_argument_outside_its_range_is_refused(self, argument: str, value: float) -> None:
        """A NaN or a negative power would reach the electricity bill, a running time longer than the step the balance."""
        arguments: Dict[str, float] = {
            "elapsed_seconds": 0.0, "running_time_in_seconds": 60.0, "electrical_power_in_watt": 100.0, "steady_electrical_power_in_watt": 500.0,
            "full_load_electrical_power_in_watt": 2000.0, "estimated_starts": 0, "minimum_running_time_in_seconds": 600.0,
            "seconds_per_timestep": 60.0, argument: value,
        }
        with pytest.raises(ValueError, match=f"{argument}={value!r}"):
            StartUpProfile.start_up_loss_in_joule(compressor_control=CompressorControl.INVERTER, **arguments)  # type: ignore[arg-type]


class TestTheStartOfTheHeatPump:
    """Steps of the 10 kW air/water heat pump of :class:`SingleStep` around a start."""

    HP: ClassVar = MoreAdvancedHeatPumpHPLib

    #: Space heating far below the full load: a 0.5 K lift.
    LOW_LOAD: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 7.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 30.5,
    }
    HOT_WATER: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 15.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
        MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: 60.0,
    }
    COOLING: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 28.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 25.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 20.0,
    }

    @staticmethod
    def heat_pump(
        *, on_off_before: int = 0, seconds_per_timestep: int = 60, control: CompressorControl = CompressorControl.INVERTER
    ) -> MoreAdvancedHeatPumpHPLib:
        """Return the heat pump after a day in one mode, standstill by default."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep, compressor_control=control)
        return SingleStep.after_running(heat_pump, on_off_before)

    @staticmethod
    def steps(heat_pump: MoreAdvancedHeatPumpHPLib, inputs: Dict[str, float], count: int) -> List[Dict[str, float]]:
        """Return the outputs of steps in a row, each run twice as the passes of a step, with its balance checked."""
        outputs = []
        for _ in range(count):
            heat_pump.i_save_state()
            first = SingleStep.step(heat_pump, inputs)
            heat_pump.i_restore_state()
            outputs.append(SingleStep.step(heat_pump, inputs))
            assert outputs[-1] == first
            SingleStep.assert_the_ports_close(outputs[-1])
        return outputs

    @pytest.mark.parametrize(("control", "expected_share"), [(CompressorControl.INVERTER, 0.5), (CompressorControl.ON_OFF, 1.0)])
    def test_a_start_at_low_load_holds_the_hold_power_and_decays_over_ten_minutes(self, control: CompressorControl, expected_share: float) -> None:
        """The first minute draws the hold power's share of the full load; the loss falls and ends after ten steps."""
        outputs = self.steps(self.heat_pump(control=control), self.LOW_LOAD, 11)
        full_load_in_watt = outputs[0][self.HP.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
        assert outputs[0][self.HP.ElectricalInputPowerSH] == pytest.approx(expected_share * full_load_in_watt, rel=1e-9)
        losses_in_watt = [step[self.HP.ElectricalInputPowerStartUpLoss] for step in outputs]
        assert losses_in_watt[:10] == sorted(losses_in_watt[:10], reverse=True) and losses_in_watt[9] > 0.0
        assert losses_in_watt[10] == 0.0
        assert [step[self.HP.CounterOnOff] for step in outputs] == [1] * 11

    @pytest.mark.parametrize("ratio", [1.0, 0.4])
    def test_a_hot_water_start_costs_the_same_at_60_s_and_at_900_s(self, ratio: float) -> None:
        """A charge of 900 or 360 s in one 900 s step delivers the heat of steps of 60 s and draws their electricity, the loss included."""
        fine = self.steps(self.heat_pump(), self.HOT_WATER, round(15 * ratio))
        coarse = self.steps(self.heat_pump(seconds_per_timestep=900), {**self.HOT_WATER, self.HP.RequestedPartLoadRatioDhw: ratio}, 1)[0]
        for output, tolerance in ((self.HP.ElectricalInputPowerDHW, COARSE_STEP_ENERGY_RELATIVE_TOLERANCE), (self.HP.ThermalOutputPowerDHW, 1e-9)):
            assert 900.0 * coarse[output] == pytest.approx(60.0 * sum(step[output] for step in fine), rel=tolerance), output

    @pytest.mark.parametrize(
        ("inputs", "output"),
        [(HOT_WATER, HP.ElectricalInputPowerDHW), (COOLING, HP.ElectricalInputPowerForCooling)],
        ids=["hot water", "cooling"],
    )
    def test_the_compressor_draws_its_commanded_power_from_the_first_second(self, inputs: Dict[str, float], output: str) -> None:
        """Every minute of the start draws what the machine draws a day later, although its cooler outlet has a better COP."""
        steady_in_watt = self.steps(self.heat_pump(on_off_before=2 if inputs is self.HOT_WATER else -1), inputs, 1)[0][output]
        started = self.steps(self.heat_pump(), inputs, 10)
        assert [step[output] for step in started] == pytest.approx([steady_in_watt] * 10, rel=1e-9)

    def test_a_fixed_speed_compressor_holds_the_full_load_of_its_mode(self) -> None:
        """The first minute of hot water draws the full load at the 45 °C return of the tank, not that at the buffer's 30 °C."""
        heat_pump = self.heat_pump(control=CompressorControl.ON_OFF)
        outputs = self.steps(heat_pump, self.HOT_WATER, 1)[0]
        assert outputs[self.HP.ElectricalInputPowerDHW] == pytest.approx(3630.6, abs=0.1)
        assert outputs[self.HP.ElectricalPowerAtFullLoadSpaceHeatingInWatt] < 0.8 * 3630.6

    def test_a_long_step_far_below_the_minimum_output_starts_over_its_running_time(self) -> None:
        """At a ratio of 0.1 of 900 s the compressor runs 90 s at its 1500 W minimum; the heat rises over those 90 s, not over 900 s."""
        inputs = {**self.LOW_LOAD, self.HP.RequestedPartLoadRatioSh: 0.1}
        started, steady = (self.steps(self.heat_pump(on_off_before=before, seconds_per_timestep=900), inputs, 1)[0] for before in (0, 1))
        running_time_in_seconds = 90.0
        share = 1.0 - 120.0 / running_time_in_seconds * (1.0 - math.exp(-running_time_in_seconds / 120.0))
        assert steady[self.HP.ThermalOutputPowerSH] == pytest.approx(150.0)
        assert started[self.HP.ThermalOutputPowerSH] == pytest.approx(share * 150.0)
        commanded_in_watt = steady[self.HP.ElectricalInputPowerSH] * 900.0 / running_time_in_seconds
        hold_in_joule = 60.0 * (0.5 * started[self.HP.ElectricalPowerAtFullLoadSpaceHeatingInWatt] - commanded_in_watt)
        assert 900.0 * started[self.HP.ElectricalInputPowerSH] == pytest.approx(running_time_in_seconds * commanded_in_watt + hold_in_joule)

    def test_a_long_step_with_hot_water_and_cooling_starts_with_the_hot_water(self) -> None:
        """From standstill 360 s of hot water start up like a charge alone; the 540 s of cooling after them run steadily."""
        inputs = {**self.HOT_WATER, **self.COOLING, self.HP.RequestedPartLoadRatioDhw: 0.4, self.HP.RequestedPartLoadRatioSh: 0.6}
        both = self.steps(self.heat_pump(seconds_per_timestep=900), inputs, 1)[0]
        hot_water = self.steps(self.heat_pump(seconds_per_timestep=900), {**inputs, self.HP.OnOffSwitchSH: 0}, 1)[0]
        cooling = self.steps(self.heat_pump(on_off_before=-1, seconds_per_timestep=900), {**inputs, self.HP.OnOffSwitchDHW: 0}, 1)[0]
        for output in (self.HP.ThermalOutputPowerDHW, self.HP.ElectricalInputPowerDHW, self.HP.StartUpLossPowerInWatt):
            assert both[output] == hot_water[output] > 0.0, output
        for output in (self.HP.ThermalPowerDrawnForCooling, self.HP.ElectricalInputPowerForCooling):
            assert both[output] == pytest.approx(cooling[output]) and cooling[output] > 0.0, output
        assert both[self.HP.StartUpLossPowerForCoolingInWatt] == 0.0

    def test_cooling_rises_minute_by_minute_and_starts_again_after_a_stop(self) -> None:
        """5 K below a 25 °C return: 1.065 K in the first minute, 2.613 K in the second, and 1.065 K again after a stop."""
        heat_pump = self.heat_pump()
        started = self.steps(heat_pump, self.COOLING, 2)
        first, second = started[0], started[1]
        stopped = self.steps(heat_pump, {self.HP.TemperatureInputPrimary: 28.0}, 1)[0]
        again = self.steps(heat_pump, self.COOLING, 1)[0]
        assert [round(25.0 - step[self.HP.TemperatureOutputSH], 3) for step in (first, second, again)] == [1.065, 2.613, 1.065]
        assert first[self.HP.StartUpLossPowerForCoolingInWatt] == first[self.HP.StartUpLossPowerInWatt] > second[self.HP.StartUpLossPowerInWatt] > 0.0
        assert stopped[self.HP.StartUpLossPowerInWatt] == 0.0
        assert again[self.HP.StartUpLossPowerInWatt] == first[self.HP.StartUpLossPowerInWatt]

    def test_cooling_rises_to_the_condensation_floor(self) -> None:
        """A 22 °C return and a 19 °C floor leave 3 K, of which the first minute reaches 0.639 K."""
        inputs = {**self.COOLING, self.HP.TemperatureInputSecondarySH: 22.0, self.HP.CoolingSupplyTemperatureFloorInCelsius: 19.0}
        assert self.steps(self.heat_pump(), inputs, 1)[0][self.HP.TemperatureOutputSH] == pytest.approx(22.0 - 3.0 * 0.213061, abs=1e-5)
        assert self.steps(self.heat_pump(on_off_before=-1), inputs, 1)[0][self.HP.TemperatureOutputSH] == 19.0

    @pytest.mark.parametrize(("on_off_before", "inputs"), [(-1, HOT_WATER), (-1, LOW_LOAD), (1, COOLING)])
    def test_a_turned_cycle_starts_up_without_counting_a_start(self, on_off_before: int, inputs: Dict[str, float]) -> None:
        """Between cooling and heating the heat and the loss are those of a start from standstill; the counter keeps its value."""
        turned = self.steps(self.heat_pump(on_off_before=on_off_before), inputs, 1)[0]
        started = self.steps(self.heat_pump(), inputs, 1)[0]
        for output in (self.HP.ThermalOutputPowerSH, self.HP.ThermalOutputPowerDHW, self.HP.ElectricalInputPowerTotal, self.HP.StartUpLossPowerInWatt):
            assert turned[output] == started[output], output
        assert turned[self.HP.StartUpLossPowerInWatt] > 0.0
        assert (turned[self.HP.CounterOnOff], started[self.HP.CounterOnOff]) == (0, 1)

    def test_hot_water_after_space_heating_is_no_start(self) -> None:
        """The compressor runs on, so nothing is lost."""
        assert self.steps(self.heat_pump(on_off_before=1), self.HOT_WATER, 1)[0][self.HP.StartUpLossPowerInWatt] == 0.0

    def test_a_start_after_a_space_heating_step_that_ran_nothing(self) -> None:
        """At 900 s a hot-water charge after a space-heating step at ratio 0 starts up like one after a standstill; space heating goes on."""
        heat_pump = self.heat_pump(on_off_before=1, seconds_per_timestep=900)
        self.steps(heat_pump, {**self.LOW_LOAD, self.HP.RequestedPartLoadRatioSh: 0.0}, 1)
        started = self.steps(self.heat_pump(seconds_per_timestep=900), self.HOT_WATER, 1)[0]
        charge = self.steps(heat_pump, self.HOT_WATER, 1)[0]
        assert charge[self.HP.ThermalOutputPowerDHW] == started[self.HP.ThermalOutputPowerDHW]
        assert charge[self.HP.StartUpLossPowerInWatt] == started[self.HP.StartUpLossPowerInWatt] > 0.0
        heat_pump = self.heat_pump(on_off_before=1, seconds_per_timestep=900)
        self.steps(heat_pump, {**self.LOW_LOAD, self.HP.RequestedPartLoadRatioSh: 0.0}, 1)
        assert self.steps(heat_pump, self.LOW_LOAD, 1)[0][self.HP.StartUpLossPowerInWatt] == 0.0

    @pytest.mark.parametrize(
        ("before", "now", "expected"),
        [((0, 0), (1, 1), True), ((0, 0), (0, 0), False), ((1, 0), (1, 1), False), ((1, 0), (2, 2), True), ((-1, 0), (-1, -1), True), ((1, 1), (-1, -1), False)],
    )
    def test_a_start_from_standstill(self, before: Tuple[int, int], now: Tuple[int, int], expected: bool) -> None:
        """Each pair is the control and the published mode of a step; ``(1, 0)`` is space heating at a ratio of 0."""
        state = self.heat_pump().state
        state.control, state.published = (OperatingTrack(HeatPumpMode(mode), 600) for mode in before)
        assert MoreAdvancedHeatPumpHPLib.starts_from_standstill(control_on_off=HeatPumpMode(now[0]), on_off=HeatPumpMode(now[1]), state=state) is expected
