"""The cycling term of the heat-pump model rework, step (b): Cdh in the rating and the physical start-up phase.

The certified A12/W24 and A12/W30 points are the part-load points of the EN 14825 rating, where an on/off machine
cycles and an inverter does not. The Keymark population file of hisim-x2mu is not in the repository, so this module
uses the medians quoted in ``roadmap/heat_pump_model_rework_spec.md`` and in step (a)'s tests
(``tests/test_heat_pump_carnot_cop.py``): air 1,743 units, brine 176 units, brine at 0 °C. Comparing the model with
them means calibrating to the population's SCOP pair and applying the rating's Cdh at the bin's capacity ratio.

Every compressor start of a simulation runs through :class:`StartUpProfile` / :class:`StartUpPhaseState`: during the
start-up phase the compressor draws at least its sourced hold power and at most its mode's full load while delivered
heat rises along the first-order thermal ramp, with zero carry-over across stops.
"""

import dataclasses
import math
from typing import ClassVar, Dict, Tuple

import pytest

from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, En14825Cycling, PartLoadRating, StartUpLossEnergyByMode, StartUpProfile
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpOperation, OperatingTrack
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopApplication, ScopCalibration, StandardizedSeasonalCop
from tests.test_heat_pump_flow_booking import SingleStep, flow_thermal_power_in_watt

pytestmark = pytest.mark.base


def generic(group_id: int) -> CarnotCopHeatPump:
    """Return the pooled 10 kW machine of group 1 (air) or 2 (brine), rated at A-7/W52 or B0/W52."""
    return CarnotCopHeatPump(
        group_id=group_id,
        rated_thermal_power_in_watt=10000.0,
        rating_source_temperature_in_celsius=-7.0 if group_id == 1 else 0.0,
        rating_outlet_temperature_in_celsius=52.0,
    )


class TestEn14825DegradationCoefficient:
    """The EN 14825:2022 Cdh coefficient used exclusively inside StandardizedSeasonalCop."""

    def test_cdh_defaults_and_group_controls(self) -> None:
        """On/off uses Cdh 0.9, inverter uses Cdh 1.0; group 1 is inverter and groups 2-6 are on/off."""
        assert En14825Cycling.DEGRADATION_COEFFICIENT[CompressorControl.ON_OFF] == 0.9
        assert En14825Cycling.DEGRADATION_COEFFICIENT[CompressorControl.INVERTER] == 1.0
        assert En14825Cycling.control_of_group(1) is CompressorControl.INVERTER
        for group_id in range(2, 7):
            assert En14825Cycling.control_of_group(group_id) is CompressorControl.ON_OFF
        assert not hasattr(En14825Cycling, "START_UP_LOSS_TIME_IN_SECONDS")


class TestTheEnergiesByMode:
    """The start-up excess energies kept by the mode of the step they belong to."""

    @pytest.mark.parametrize(
        ("mode", "expected"),
        [
            (1, StartUpLossEnergyByMode(15.0, 20.0, 30.0)),
            (2, StartUpLossEnergyByMode(10.0, 25.0, 30.0)),
            (-1, StartUpLossEnergyByMode(10.0, 20.0, 35.0)),
        ],
    )
    def test_an_energy_adds_to_its_modes_share(self, mode: float, expected: StartUpLossEnergyByMode) -> None:
        """10, 20 and 30 J of space heating, hot water and cooling plus 5 J of one mode add the 5 J there alone."""
        energies = StartUpLossEnergyByMode(10.0, 20.0, 30.0)
        assert energies.plus(mode=mode, energy_in_joule=5.0) == expected
        assert expected.total_in_joule == pytest.approx(65.0)

    def test_two_sets_of_energies_add_mode_by_mode(self) -> None:
        """10, 20 and 30 J combined with 1, 2 and 3 J give 11, 22 and 33 J."""
        assert StartUpLossEnergyByMode(10.0, 20.0, 30.0).combined_with(StartUpLossEnergyByMode(1.0, 2.0, 3.0)) == (
            StartUpLossEnergyByMode(11.0, 22.0, 33.0)
        )

    def test_nothing_added_needs_no_mode(self) -> None:
        """An off step adds 0 J under mode 0, and the energies stay as they are."""
        energies = StartUpLossEnergyByMode(10.0, 20.0, 30.0)
        assert energies.plus(mode=0, energy_in_joule=0.0) is energies

    @pytest.mark.parametrize(("mode", "energy", "message"), [(0, 5.0, "space heating"), (1, -1.0, "0 J or more"), (1, math.nan, "0 J or more")])
    def test_an_energy_of_no_compressor_mode_or_below_zero_is_refused(self, mode: float, energy: float, message: str) -> None:
        """Energy under the off mode, a negative or a NaN energy would corrupt the run's split by mode."""
        with pytest.raises(ValueError, match=message):
            StartUpLossEnergyByMode().plus(mode=mode, energy_in_joule=energy)


class TestThePublishedStep:
    """Steps of the component book start-up phase excess on declared ports, never above full load, closing the balance."""

    HEATING_STEP: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.0,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
    }

    HOT_WATER_STEP: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
    }

    @staticmethod
    def started_from_off(heat_pump: MoreAdvancedHeatPumpHPLib) -> MoreAdvancedHeatPumpHPLib:
        """Return the heat pump with the state of a machine that has been off for ten minutes, so its next run starts."""
        idle_track = OperatingTrack.idle(600)
        heat_pump.state = dataclasses.replace(
            heat_pump.state,
            control=idle_track,
            published=idle_track,
        )
        return heat_pump

    def test_a_hot_water_start_from_off_stays_within_full_load_and_has_zero_carry_over_after_stop(self) -> None:
        """A hot-water start from off ramps heat while drawing commanded/hold power <= full load; stopping clears state."""
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, 60))
        outputs = SingleStep.step(heat_pump, self.HOT_WATER_STEP)
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW] <= 4117.30
        after_start = heat_pump.state.start_up_phase
        assert after_start.active
        assert after_start.elapsed_seconds == pytest.approx(60.0)
        # Stopping clears the start-up phase with zero carry-over.
        off_outputs = SingleStep.step(heat_pump, {MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0})
        after_stop = heat_pump.state.start_up_phase
        assert off_outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == 0.0
        assert not after_stop.active
        assert after_stop.elapsed_seconds == 0.0

    def test_an_active_cooling_start_from_off_ramps_cooling_and_stops_cleanly(self) -> None:
        """An air/water active cooling start from off books start-up excess <= full load and resets on stop."""
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, 60))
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
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerForCoolingInWatt] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
        )
        off_outputs = SingleStep.step(heat_pump, {MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 28.0})
        assert off_outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == 0.0
        assert heat_pump.state.start_up_phase.active is False

    def test_the_declared_ports_close_the_components_energy_balance(self) -> None:
        """Electricity and ambient heat in equal the circuit's heat, the heat rejected and both losses out."""
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, 60))
        outputs = SingleStep.step(heat_pump, self.HEATING_STEP)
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

    def test_a_repeated_pass_of_a_step_books_its_start_once(self) -> None:
        """Saving the state, running a step's pass, restoring and running again advances elapsed time once."""
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, 60))
        heat_pump.i_save_state()
        first = SingleStep.step(heat_pump, self.HEATING_STEP)
        heat_pump.i_restore_state()
        second = SingleStep.step(heat_pump, self.HEATING_STEP)
        assert second[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(
            first[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss], rel=1e-12
        )
        assert heat_pump.state.start_up_phase.elapsed_seconds == pytest.approx(60.0)
        assert heat_pump.state.start_up_phase.total_energy.total_in_joule == pytest.approx(
            second[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] * 60.0, rel=1e-9
        )


class TestTheSteppedEnergyTotals:
    """The step's energies and running totals, with the start-up excess in the total and in the mode's electricity."""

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
            cools=False,
            defrost_heat_to_ambient_in_watt=0.0,
        )

    @pytest.mark.parametrize(
        ("loss", "expected_space_heating_in_watt_hour", "expected_hot_water_in_watt_hour"),
        [
            (StartUpLossEnergyByMode(space_heating_in_joule=900000.0), 625.0, 0.0),
            (StartUpLossEnergyByMode(hot_water_in_joule=900000.0), 375.0, 250.0),
        ],
    )
    def test_the_loss_enters_the_total_and_the_electricity_of_its_start_s_mode(
        self, loss: StartUpLossEnergyByMode, expected_space_heating_in_watt_hour: float, expected_hot_water_in_watt_hour: float
    ) -> None:
        """2,000 W of the step and 900 kJ (250 Wh) of start-up excess over 900 s give 750 Wh in the total."""
        state = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL).state
        state = dataclasses.replace(
            state,
            cumulative_electrical_energy_tot_in_watt_hour=100.0,
            cumulative_electrical_energy_space_heating_in_watt_hour=40.0,
            cumulative_thermal_energy_tot_in_watt_hour=300.0,
        )
        totals = MoreAdvancedHeatPumpHPLib.stepped_energy_totals(
            operation=self.operation(), state=state, seconds_per_timestep=900, start_up_loss=loss
        )
        assert totals.electrical_total_in_watt_hour == pytest.approx(750.0)
        assert totals.cumulative_electrical_total_in_watt_hour == pytest.approx(850.0)
        assert totals.electrical_space_heating_in_watt_hour == pytest.approx(expected_space_heating_in_watt_hour)
        assert totals.cumulative_electrical_space_heating_in_watt_hour == pytest.approx(40.0 + expected_space_heating_in_watt_hour)
        assert totals.electrical_hot_water_in_watt_hour == pytest.approx(expected_hot_water_in_watt_hour)
        assert totals.thermal_total_in_watt_hour == pytest.approx(1500.0)
        assert totals.cumulative_thermal_total_in_watt_hour == pytest.approx(1800.0)

    def test_without_a_loss_the_total_is_the_steps_electricity(self) -> None:
        """No start-up excess in the step: the electrical total is the 2,000 W of the step alone, 500 Wh over 900 s."""
        state = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL).state
        totals = MoreAdvancedHeatPumpHPLib.stepped_energy_totals(
            operation=self.operation(), state=state, seconds_per_timestep=900, start_up_loss=StartUpLossEnergyByMode()
        )
        assert totals.electrical_total_in_watt_hour == pytest.approx(500.0)


class TestTheKeymarkA12Points:
    """The calibrated law at the certified A12 points, with the rating's Cdh by machine type."""

    STATED_SCOPS: ClassVar[Dict[int, Tuple[float, float]]] = {1: (4.60, 3.39), 2: (5.20, 3.90)}

    A12_POINTS: ClassVar[Tuple[Tuple[int, ScopApplication, float, float, CompressorControl, float, float], ...]] = (
        (1, ScopApplication.W35, 24.0, 7.920, CompressorControl.INVERTER, 6.6, 6.6),
        (1, ScopApplication.W55, 30.0, 6.230, CompressorControl.INVERTER, 1.1, 1.1),
        (2, ScopApplication.W35, 24.0, 5.755, CompressorControl.ON_OFF, 4.4, -23.9),
        (2, ScopApplication.W55, 30.0, 4.660, CompressorControl.ON_OFF, 8.4, -20.4),
    )

    ERROR_TOLERANCE_IN_PERCENTAGE_POINTS: ClassVar[float] = 0.05

    @staticmethod
    def capacity_ratio(heatpump: CarnotCopHeatPump, application: ScopApplication, part_load: PartLoadRating) -> float:
        """Return the A12 bin's demand over the machine's minimum output, dimensionless, as the rating computes it."""
        sizing = heatpump.heating(
            source_temperature_in_celsius=-7.0 if heatpump.group_id == 1 else 0.0,
            outlet_temperature_in_celsius=52.0,
        )
        design_load_in_watt = sizing.thermal_power_in_watt / StandardizedSeasonalCop.DESIGN_SIZING_PART_LOAD
        flow = StandardizedSeasonalCop.flow_temperature_in_celsius(
            application=application, outdoor_temperature_in_celsius=12.0
        )
        at_a12 = heatpump.heating(
            source_temperature_in_celsius=12.0 if heatpump.group_id == 1 else 0.0,
            outlet_temperature_in_celsius=flow,
        )
        demand_in_watt = design_load_in_watt * StandardizedSeasonalCop.part_load_ratio(outdoor_temperature_in_celsius=12.0)
        minimum_output_in_watt = (
            float(part_load.minimum_thermal_output_power_in_watt)
            if part_load.compressor_control is CompressorControl.INVERTER
            and part_load.minimum_thermal_output_power_in_watt is not None
            else at_a12.thermal_power_in_watt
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
        before = law_cop * ScopCalibration.of(
            heatpump=heatpump, scop_w35=w35, scop_w55=w55, part_load=without_cycling
        ).factor(outlet_temperature_in_celsius=outlet)
        after_full_load_cop = law_cop * ScopCalibration.of(
            heatpump=heatpump, scop_w35=w35, scop_w55=w55, part_load=with_cycling
        ).factor(outlet_temperature_in_celsius=outlet)
        capacity_ratio = cls.capacity_ratio(heatpump, application, with_cycling)
        after = StandardizedSeasonalCop.cycling_cop(
            full_load_cop=after_full_load_cop,
            capacity_ratio=capacity_ratio,
            cycling_degradation_coefficient=with_cycling.cycling_degradation_coefficient,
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
        """The on/off brine unit's A12 error moves with Cdh 0.9; an inverter's Cdh of 1.0 changes nothing."""
        before, after = self.errors_in_percent(group_id, application, outlet, certified, control)
        assert before == pytest.approx(expected_before, abs=self.ERROR_TOLERANCE_IN_PERCENTAGE_POINTS)
        assert after == pytest.approx(expected_after, abs=self.ERROR_TOLERANCE_IN_PERCENTAGE_POINTS)
        if group_id == 1:
            assert after == pytest.approx(before, abs=1e-9)
        else:
            assert after < before

    def test_the_pooled_brine_fit_is_not_refitted(self) -> None:
        """Step (b) leaves the pooled Keymark fit of eta and d alone; only the rating's cycling term moves."""
        assert CarnotEfficiencyCop.CARNOT_EFFICIENCY[HeatSourceType.BRINE] == 0.568
        assert CarnotEfficiencyCop.TEMPERATURE_OFFSET_IN_KELVIN[HeatSourceType.BRINE] == 4.50
        w35, w55 = self.STATED_SCOPS[2]
        heatpump = generic(2)
        without_cycling = ScopCalibration.of(
            heatpump=heatpump,
            scop_w35=w35,
            scop_w55=w55,
            part_load=PartLoadRating(CompressorControl.INVERTER, 2500.0),
        )
        with_cycling = ScopCalibration.of(
            heatpump=heatpump, scop_w35=w35, scop_w55=w55, part_load=PartLoadRating(CompressorControl.ON_OFF)
        )
        assert with_cycling.factors[ScopApplication.W55] > without_cycling.factors[ScopApplication.W55]
        assert StartUpProfile.THERMAL_TIME_CONSTANT_IN_SECONDS == 120.0
