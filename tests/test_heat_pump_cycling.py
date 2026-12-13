"""The cycling term of the heat-pump model rework, step (b): Cdh in the rating and a loss at every start.

The certified A12/W24 and A12/W30 points are the part-load points of the EN 14825 rating, where an on/off machine
cycles and an inverter does not. The Keymark population file of hisim-x2mu is not in the repository, so this module
uses the medians quoted in ``roadmap/heat_pump_model_rework_spec.md`` and in step (a)'s tests
(``tests/test_heat_pump_carnot_cop.py``): air 1,743 units, brine 176 units, brine at 0 °C. Comparing the model with
them means calibrating to the population's SCOP pair and applying the rating's Cdh at the bin's capacity ratio.

Every compressor start of a simulation books ``P_el,full * t_start_loss`` of electricity that never becomes heat, on its
own consumption and loss ports, where ``P_el,full`` is the compressor's full-load electricity of the step in the mode the
start enters. The step-length-independent test here drives the heat pump with commanded starts, which is how the
space-heating controller's fractional hysteresis-cycle estimate reaches the device.
"""

import dataclasses
import math
from typing import ClassVar, Dict, List, Tuple

import pytest
from hplib import hplib as hpl

from hisim import hydronics
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, En14825Cycling, PartLoadRating
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.hplib_operation import HeatPumpOperation
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopApplication, ScopCalibration, StandardizedSeasonalCop
from tests.test_heat_pump_flow_booking import SingleStep, flow_thermal_power_in_watt

pytestmark = pytest.mark.base


def generic(group_id: int) -> CarnotCopHeatPump:
    """Return hplib's generic 10 kW machine of group 1 (air) or 2 (brine), at the 5 K lift."""
    heatpump = CarnotCopHeatPump(
        hpl.HeatPump(hpl.get_parameters("Generic", group_id, -7 if group_id == 1 else 0, 52, 10000))
    )
    heatpump.delta_t = 5
    return heatpump


class TestTheStartUpLossTime:
    """The equivalent full-power time of one start, derived from EN 14825's Cdh test cycle."""

    def test_the_whole_cdh_deficit_gives_sixty_seconds(self) -> None:
        """A 600 s on-time at CR 0.5 with Cdh 0.9 gives t_start_loss = 600 * 0.1 * 0.5 / 0.5 = 60 s."""
        assert En14825Cycling.CDH_TEST_CYCLE_ON_TIME_IN_SECONDS == 600.0
        assert En14825Cycling.CDH_TEST_PART_LOAD_RATIO == 0.5
        assert En14825Cycling.DEGRADATION_COEFFICIENT[CompressorControl.ON_OFF] == 0.9
        assert En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS == pytest.approx(60.0)

    def test_the_rating_formula_reproduces_the_test_cycles_cop(self) -> None:
        """A start whose loss is 60 s of full-power electricity gives the standard's cyclic COP at CR 0.5.

        Catches a derivation that subtracts the start-up ramp's withheld heat from the deficit: the ramp is a delay at
        the law's COP, not a loss, and the Cdh test cycle's whole deficit is the loss.
        """
        full_load_cop = 4.0
        on_time = En14825Cycling.CDH_TEST_CYCLE_ON_TIME_IN_SECONDS
        loss_time = En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS
        from_deficit = full_load_cop * on_time / (on_time + loss_time)
        from_rating = StandardizedSeasonalCop.cycling_cop(
            full_load_cop=full_load_cop,
            capacity_ratio=En14825Cycling.CDH_TEST_PART_LOAD_RATIO,
            cycling_degradation_coefficient=En14825Cycling.DEGRADATION_COEFFICIENT[CompressorControl.ON_OFF],
        )
        assert from_deficit == pytest.approx(from_rating)


class TestTheLossPowerOfAStep:
    """The pure mean-power law of the start-up loss, and its edges."""

    #: A compressor's full-load electricity for the hand numbers, in W: the household twin's machine on a mild April
    #: day (median at its start steps, 1-8 April 2021).
    FULL_LOAD_IN_WATT: ClassVar[float] = 1237.0

    @pytest.mark.parametrize(
        ("number_of_starts", "seconds_per_timestep", "expected_in_watt"),
        [(0, 60, 0.0), (1, 60, 1237.0), (2, 60, 2474.0), (1, 900, 82.4667), (3, 900, 247.4)],
    )
    def test_the_step_books_its_starts_as_a_mean_power(
        self, number_of_starts: int, seconds_per_timestep: int, expected_in_watt: float
    ) -> None:
        """N starts in dt seconds book N * 1237 W * 60 s / dt: one start is 20.6 Wh, spread thinner over a longer step."""
        assert MoreAdvancedHeatPumpHPLib.start_up_loss_power_in_watt(
            number_of_starts=number_of_starts,
            full_load_electrical_power_in_watt=self.FULL_LOAD_IN_WATT,
            seconds_per_timestep=seconds_per_timestep,
        ) == pytest.approx(expected_in_watt, abs=1e-4)

    def test_a_compressor_without_full_load_books_nothing(self) -> None:
        """A full load of 0 W, where the backup rod alone would carry a whole step, books no loss for its start."""
        assert MoreAdvancedHeatPumpHPLib.start_up_loss_power_in_watt(
            number_of_starts=1, full_load_electrical_power_in_watt=0.0, seconds_per_timestep=60
        ) == 0.0

    @pytest.mark.parametrize(
        ("number_of_starts", "full_load", "seconds_per_timestep", "message"),
        [
            (-1, 1237.0, 60, "0 or more compressor starts"),
            (1, -1.0, 60, "0 W or more"),
            (1, math.nan, 60, "0 W or more"),
            (1, 1237.0, 0, "more than 0 s"),
        ],
    )
    def test_impossible_arguments_are_refused(
        self, number_of_starts: int, full_load: float, seconds_per_timestep: int, message: str
    ) -> None:
        """A negative start count, a negative or missing full load or no step would book a negative, NaN or infinite loss.

        The NaN case is hplib's group-3 Generic row, whose every parameter is NaN: the loss refuses it loudly.
        """
        with pytest.raises(ValueError, match=message):
            MoreAdvancedHeatPumpHPLib.start_up_loss_power_in_watt(
                number_of_starts=number_of_starts,
                full_load_electrical_power_in_watt=full_load,
                seconds_per_timestep=seconds_per_timestep,
            )


class TestThePublishedStep:
    """One step of the component books its compressor starts on two energy ports and closes its balance."""

    #: Inputs of a whole space-heating step at 2 °C outside, a 30 °C return, a 30 °C buffer at the start of the step and
    #: a 35 °C set point.
    HEATING_STEP: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.0,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
    }

    #: The test machine's full-load space-heating electricity at :attr:`HEATING_STEP`, in W: hplib's generic 10 kW
    #: air/water machine at A2, a 30 °C return and its 5 K lift, 10,673 W of heat at the Carnot-efficiency COP of
    #: 3.71 (``ElectricalPowerAtFullLoadSpaceHeatingInWatt``).
    FULL_LOAD_IN_WATT: ClassVar[float] = 2863.44

    @staticmethod
    def step(number_of_starts: int, seconds_per_timestep: int = 60) -> Tuple[MoreAdvancedHeatPumpHPLib, Dict[str, float]]:
        """Return the heat pump and the outputs of one step with ``number_of_starts`` commanded starts."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        outputs = SingleStep.step(
            heat_pump,
            {**TestThePublishedStep.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: float(number_of_starts)},
        )
        return heat_pump, outputs

    @staticmethod
    def started_from_off(heat_pump: MoreAdvancedHeatPumpHPLib) -> MoreAdvancedHeatPumpHPLib:
        """Return the heat pump with the state of a machine that has been off for ten minutes, so its next run starts."""
        heat_pump.state = dataclasses.replace(
            heat_pump.state,
            on_off_previous=0,
            published_on_off_previous=0,
            time_on_heating=0,
            published_time_on_heating=0,
            time_off=600,
            published_time_off=600,
        )
        return heat_pump

    @pytest.mark.parametrize(("seconds_per_timestep", "expected_in_watt"), [(60, 2863.44), (900, 2863.44 * 60.0 / 900.0)])
    def test_one_start_books_sixty_seconds_of_the_steps_full_load_electricity(
        self, seconds_per_timestep: int, expected_in_watt: float
    ) -> None:
        """One start of the test machine costs 2863.44 W * 60 s = 47.72 Wh: 2863.44 W over 60 s, 190.90 W over 900 s.

        Catches a loss scaled by anything but the step's full-load electricity, hplib's ``p_el_ref`` of 7,193 W above
        all, and a loss not spread over the step's length.
        """
        _heat_pump, outputs = self.step(1, seconds_per_timestep)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt] == pytest.approx(
            self.FULL_LOAD_IN_WATT, abs=0.01
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(expected_in_watt, abs=0.01)
        loss_in_watt_hour = (
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
            * seconds_per_timestep
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )
        assert loss_in_watt_hour == pytest.approx(47.72, abs=0.01)

    def test_three_starts_book_three_losses_and_the_ports_agree(self) -> None:
        """Three estimated starts in one 60 s step book 3 * P_el,full * 60 s on both ports and in the total."""
        _heat_pump, outputs = self.step(3)
        expected_in_watt = 3 * outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(expected_in_watt)
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] == pytest.approx(expected_in_watt)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
            + expected_in_watt
        )

    def test_a_hot_water_start_books_the_hot_water_full_load(self) -> None:
        """A hot-water charge started from off books 60 s of the compressor's full hot-water draw at the tank's return.

        With a parallel storage at ratio 1 the charge runs at hplib's operating point for the 45 °C return, so its
        own compressor electricity is that full load, and one start in a 60 s step books exactly it.
        """
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL))
        outputs = SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
            },
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW], rel=1e-9
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(3959.74, abs=0.01)

    def test_an_active_cooling_start_books_the_loss(self) -> None:
        """An air/water machine that starts cooling runs its compressor, so the start costs 60 s of its full cooling draw.

        The counterpart of the passive-cooling test in ``tests/test_heat_pump_flow_booking.py``, whose start runs no
        compressor and books nothing: what decides is the compressor's electricity, not the mode.
        """
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL))
        outputs = SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 28.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 28.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 25.0,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 20.0,
            },
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling] > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling], rel=1e-9
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
        )

    def test_the_declared_ports_close_the_components_energy_balance(self) -> None:
        """Electricity and ambient heat in equal the circuit's heat, the heat rejected and both losses out.

        Catches a start-up loss with only a loss port (or only a consumption port): either would leave the balance
        open by the step's whole loss.
        """
        _heat_pump, outputs = self.step(2)
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] > 0.0
        delivered_heat_in_watt = flow_thermal_power_in_watt(
            outputs,
            MoreAdvancedHeatPumpHPLib.MassFlowOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSH,
        )
        consumption_in_watt = sum(
            outputs[field]
            for field in (
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss,
                MoreAdvancedHeatPumpHPLib.HeatFromAmbientInWatt,
            )
        )
        production_and_loss_in_watt = sum(
            outputs[field]
            for field in (
                MoreAdvancedHeatPumpHPLib.HeatToAmbientInWatt,
                MoreAdvancedHeatPumpHPLib.ElectricityLostInWatt,
                MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt,
            )
        ) + delivered_heat_in_watt
        assert consumption_in_watt == pytest.approx(production_and_loss_in_watt, rel=1e-9)

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_a_run_with_n_starts_books_n_times_e_start(self, seconds_per_timestep: int) -> None:
        """Over five steps with 1, 0, 2, 0 and 1 commanded starts the loss energy is 4 * 47.724 Wh at both resolutions."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        starts_per_step: List[int] = [1, 0, 2, 0, 1]
        loss_energy_in_watt_hour = 0.0
        for starts in starts_per_step:
            outputs = SingleStep.step(
                heat_pump,
                {**self.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: float(starts)},
            )
            loss_energy_in_watt_hour += (
                outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] * seconds_per_timestep / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
            )
        expected_in_watt_hour = (
            sum(starts_per_step)
            * self.FULL_LOAD_IN_WATT
            * En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )
        assert expected_in_watt_hour == pytest.approx(4 * 47.724, abs=0.01)
        assert loss_energy_in_watt_hour == pytest.approx(expected_in_watt_hour, rel=1e-5)


class TestTheSteppedEnergyTotals:
    """The step's energies and running totals, with the start-up loss in the electrical total only."""

    @staticmethod
    def operation() -> HeatPumpOperation:
        """A 900 s space-heating step's powers: 6,000 W of heat for 1,500 W of compressor and 500 W of rod electricity."""
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=6000.0,
            thermal_power_hot_water_in_watt=0.0,
            electrical_power_space_heating_in_watt=1500.0,
            electrical_power_hot_water_in_watt=0.0,
            electrical_power_cooling_in_watt=0.0,
            electrical_power_brine_pump_in_watt=0.0,
            electrical_power_heating_rod_in_watt=500.0,
            cop=3.0,
            eer=0.0,
            outlet_temperature_space_heating_in_celsius=35.0,
            outlet_temperature_hot_water_in_celsius=45.0,
            mass_flow_space_heating_in_kg_per_second=0.3,
            mass_flow_hot_water_in_kg_per_second=0.0,
        )

    def test_the_loss_enters_the_electrical_total_and_no_circuit(self) -> None:
        """2,000 W of the step and 1,000 W of start-up loss over 900 s: 750 Wh in the total, 375 Wh of space heating.

        Catches a loss left out of the cumulative electrical total (the meter would see more than the heat pump's own
        total) or booked to the space-heating electricity, which feeds the SPF.
        """
        state = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL).state
        state = dataclasses.replace(
            state,
            cumulative_electrical_energy_tot_in_watt_hour=100.0,
            cumulative_electrical_energy_space_heating_in_watt_hour=40.0,
            cumulative_thermal_energy_tot_in_watt_hour=300.0,
        )
        totals = MoreAdvancedHeatPumpHPLib.stepped_energy_totals(
            operation=self.operation(), state=state, seconds_per_timestep=900, start_up_loss_power_in_watt=1000.0
        )
        assert totals.electrical_total_in_watt_hour == pytest.approx(750.0)
        assert totals.cumulative_electrical_total_in_watt_hour == pytest.approx(850.0)
        assert totals.electrical_space_heating_in_watt_hour == pytest.approx(375.0)
        assert totals.cumulative_electrical_space_heating_in_watt_hour == pytest.approx(415.0)
        assert totals.electrical_hot_water_in_watt_hour == 0.0
        assert totals.thermal_total_in_watt_hour == pytest.approx(1500.0)
        assert totals.cumulative_thermal_total_in_watt_hour == pytest.approx(1800.0)

    def test_without_a_loss_the_total_is_the_steps_electricity(self) -> None:
        """No start in the step: the electrical total is the 2,000 W of the step alone, 500 Wh over 900 s."""
        state = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL).state
        totals = MoreAdvancedHeatPumpHPLib.stepped_energy_totals(
            operation=self.operation(), state=state, seconds_per_timestep=900, start_up_loss_power_in_watt=0.0
        )
        assert totals.electrical_total_in_watt_hour == pytest.approx(500.0)


class TestTheKeymarkA12Points:
    """The calibrated law at the certified A12 points, with the rating's Cdh by machine type.

    The population file is on the owner's machine, outside the repository, so the medians below are the ones the
    rework spec and step (a)'s tests quote. "Before" is the pre-step-(b) rating without a cycling term (Cdh 1.0
    everywhere); "after" is the default of each machine's hplib group, on/off for brine and inverter for air.
    """

    #: The population's stated SCOP pair, W35 and W55, by hplib group.
    STATED_SCOPS: ClassVar[Dict[int, Tuple[float, float]]] = {1: (4.60, 3.39), 2: (5.20, 3.90)}

    #: Group, application, outlet at A12, median certified COP, the machine's compressor control, and the model's
    #: error against the certified COP before and after the cycling term, in percent (measured 2026-12-12: 5.529 and
    #: 5.213 at brine A12/W30, 6.648 and 6.276 at brine A12/W24, 8.419 and 6.285 for air either way).
    A12_POINTS: ClassVar[Tuple[Tuple[int, ScopApplication, float, float, CompressorControl, float, float], ...]] = (
        (1, ScopApplication.W35, 24.0, 7.920, CompressorControl.INVERTER, 6.3, 6.3),
        (1, ScopApplication.W55, 30.0, 6.230, CompressorControl.INVERTER, 0.9, 0.9),
        (2, ScopApplication.W35, 24.0, 5.755, CompressorControl.ON_OFF, 15.5, 9.1),
        (2, ScopApplication.W55, 30.0, 4.660, CompressorControl.ON_OFF, 18.6, 11.9),
    )

    #: How far a reported error may lie from its pinned value, in percentage points: the rounding of the report.
    ERROR_TOLERANCE_IN_PERCENTAGE_POINTS: ClassVar[float] = 0.05

    @staticmethod
    def capacity_ratio(heatpump: CarnotCopHeatPump, application: ScopApplication, part_load: PartLoadRating) -> float:
        """Return the A12 bin's demand over the machine's minimum output, dimensionless, as the rating computes it."""
        sizing = heatpump.simulate(t_in_primary=-7.0 if heatpump.group_id == 1 else 0.0, t_in_secondary=47.0, t_amb=-7.0, mode=1, p_th_min=0)
        design_load_in_watt = float(sizing["P_th"]) / StandardizedSeasonalCop.DESIGN_SIZING_PART_LOAD
        flow = StandardizedSeasonalCop.flow_temperature(application, 12.0)
        at_a12 = heatpump.simulate(
            t_in_primary=12.0 if heatpump.group_id == 1 else 0.0,
            t_in_secondary=flow - StandardizedSeasonalCop.SECONDARY_TEMPERATURE_RISE,
            t_amb=12.0,
            mode=1,
            p_th_min=0,
        )
        demand_in_watt = design_load_in_watt * StandardizedSeasonalCop.part_load(12.0)
        minimum_output_in_watt = (
            float(part_load.minimum_thermal_output_power_in_watt)
            if part_load.compressor_control is CompressorControl.INVERTER
            and part_load.minimum_thermal_output_power_in_watt is not None
            else float(at_a12["P_th"])
        )
        return demand_in_watt / minimum_output_in_watt

    @classmethod
    def errors_in_percent(cls, group_id: int, application: ScopApplication, outlet: float, certified: float, control: CompressorControl) -> Tuple[float, float]:
        """Return the model's error against the certified COP before and after the cycling term, in percent."""
        heatpump = generic(group_id)
        w35, w55 = cls.STATED_SCOPS[group_id]
        without_cycling = PartLoadRating(CompressorControl.INVERTER, 2500.0)
        with_cycling = PartLoadRating(control, 2500.0 if control is CompressorControl.INVERTER else None)
        source = 12.0 if group_id == 1 else 0.0
        law_cop = CarnotEfficiencyCop.cop(HeatSourceType.AIR if group_id == 1 else HeatSourceType.BRINE, source, outlet)
        before = law_cop * ScopCalibration.of(heatpump, w35, w55, part_load=without_cycling).factor(outlet)
        after_full_load_cop = law_cop * ScopCalibration.of(heatpump, w35, w55, part_load=with_cycling).factor(outlet)
        capacity_ratio = cls.capacity_ratio(heatpump, application, with_cycling)
        after = StandardizedSeasonalCop.cycling_cop(
            full_load_cop=after_full_load_cop,
            capacity_ratio=capacity_ratio,
            cycling_degradation_coefficient=with_cycling.cycling_degradation_coefficient,
        )
        print(
            f"A12 group {group_id} {application.value}: before {before:.3f} ({100 * (before / certified - 1):+.1f} %), "
            f"after {after:.3f} ({100 * (after / certified - 1):+.1f} %), certified {certified:.3f}, CR {capacity_ratio:.3f}"
        )
        return 100.0 * (before / certified - 1.0), 100.0 * (after / certified - 1.0)

    @pytest.mark.parametrize(
        ("group_id", "application", "outlet", "certified", "control", "expected_before", "expected_after"), A12_POINTS
    )
    def test_the_brine_error_moves_towards_zero_and_the_air_error_is_not_worse(
        self,
        group_id: int,
        application: ScopApplication,
        outlet: float,
        certified: float,
        control: CompressorControl,
        expected_before: float,
        expected_after: float,
    ) -> None:
        """The on/off brine unit's A12 error falls by about 6.5 points; an inverter's Cdh of 1.0 changes nothing.

        Brine A12/W30 moves from +18.6 % to +11.9 %, A12/W24 from +15.5 % to +9.1 %; air stays at +6.3 % and +0.9 %.
        Catches a Cdh applied to inverters (their air points would worsen), a calibration that still absorbs the
        cycling loss (the brine points would stay at their old error), and any drift of the reported numbers.
        """
        before, after = self.errors_in_percent(group_id, application, outlet, certified, control)
        assert before == pytest.approx(expected_before, abs=self.ERROR_TOLERANCE_IN_PERCENTAGE_POINTS)
        assert after == pytest.approx(expected_after, abs=self.ERROR_TOLERANCE_IN_PERCENTAGE_POINTS)
        if group_id == 1:
            assert after == pytest.approx(before, abs=1e-9)
        else:
            assert 0.0 < after < before

    def test_the_pooled_brine_fit_is_not_refitted(self) -> None:
        """Step (b) leaves the pooled Keymark fit of eta and d alone; only the rating's cycling term moves."""
        assert CarnotEfficiencyCop.CARNOT_EFFICIENCY[HeatSourceType.BRINE] == 0.568
        assert CarnotEfficiencyCop.TEMPERATURE_OFFSET_IN_KELVIN[HeatSourceType.BRINE] == 4.50
        w35, w55 = self.STATED_SCOPS[2]
        heatpump = generic(2)
        without_cycling = ScopCalibration.of(heatpump, w35, w55, part_load=PartLoadRating(CompressorControl.INVERTER, 2500.0))
        with_cycling = ScopCalibration.of(heatpump, w35, w55, part_load=PartLoadRating(CompressorControl.ON_OFF))
        print(
            "pooled brine fit unchanged; W35/W55 factors before "
            f"{without_cycling.factors[ScopApplication.W35]:.4f}/{without_cycling.factors[ScopApplication.W55]:.4f}, "
            f"after {with_cycling.factors[ScopApplication.W35]:.4f}/{with_cycling.factors[ScopApplication.W55]:.4f}"
        )
        assert with_cycling.factors[ScopApplication.W55] > without_cycling.factors[ScopApplication.W55]
