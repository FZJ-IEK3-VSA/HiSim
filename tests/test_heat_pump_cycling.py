"""The cycling term of the heat-pump model rework, step (b): Cdh in the rating and a loss at every start.

The certified A12/W24 and A12/W30 points are the part-load points of the EN 14825 rating, where an on/off machine
cycles and an inverter does not. The Keymark population file of hisim-x2mu is not in the repository, so this module
uses the medians quoted in ``roadmap/heat_pump_model_rework_spec.md`` and in step (a)'s tests
(``tests/test_heat_pump_carnot_cop.py``): air 1,743 units, brine 176 units, brine at 0 °C. Comparing the model with
them means calibrating to the population's SCOP pair and applying the rating's Cdh at the bin's capacity ratio.

Every start of a simulation books ``P_el,nominal * t_start_loss`` of electricity that never becomes heat, on its own
consumption and loss ports. The step-length-independent test here drives the heat pump with commanded starts, which is
how the space-heating controller's fractional hysteresis-cycle estimate reaches the device.
"""

from typing import Any, ClassVar, Dict, List, Tuple

import pytest
from hplib import hplib as hpl

from hisim import hydronics
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, En14825Cycling, PartLoadRating
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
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

    @pytest.mark.parametrize(
        ("number_of_starts", "seconds_per_timestep", "expected_in_watt"),
        [(0, 60, 0.0), (1, 60, 5000.0), (2, 60, 10000.0), (1, 900, 5000.0 * 60.0 / 900.0), (3, 900, 1000.0)],
    )
    def test_the_step_books_its_starts_as_a_mean_power(
        self, number_of_starts: int, seconds_per_timestep: int, expected_in_watt: float
    ) -> None:
        """N starts in dt seconds book N * 5000 W * 60 s / dt; a longer step spreads the same energy thinner."""
        assert MoreAdvancedHeatPumpHPLib.start_up_loss_power_in_watt(
            number_of_starts=number_of_starts,
            nominal_electrical_power_in_watt=5000.0,
            seconds_per_timestep=seconds_per_timestep,
        ) == pytest.approx(expected_in_watt)

    @pytest.mark.parametrize(
        ("number_of_starts", "nominal_power", "seconds_per_timestep", "message"),
        [(-1, 5000.0, 60, "0 or more compressor starts"), (1, 0.0, 60, "above 0 W"), (1, 5000.0, 0, "more than 0 s")],
    )
    def test_impossible_arguments_are_refused(
        self, number_of_starts: int, nominal_power: float, seconds_per_timestep: int, message: str
    ) -> None:
        """A negative start count, no nominal power or no step would book a negative or infinite loss."""
        with pytest.raises(ValueError, match=message):
            MoreAdvancedHeatPumpHPLib.start_up_loss_power_in_watt(
                number_of_starts=number_of_starts,
                nominal_electrical_power_in_watt=nominal_power,
                seconds_per_timestep=seconds_per_timestep,
            )


class TestThePublishedStep:
    """One step of the component books its starts on two energy ports and closes its balance."""

    #: Inputs of a whole space-heating step at 2 °C outside, a 30 °C return and a 35 °C set point.
    HEATING_STEP: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.0,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
    }

    @staticmethod
    def step(number_of_starts: int, seconds_per_timestep: int = 60) -> Tuple[MoreAdvancedHeatPumpHPLib, Dict[str, float]]:
        """Return the heat pump and the outputs of one step with ``number_of_starts`` commanded starts."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        outputs = SingleStep.step(
            heat_pump,
            {**TestThePublishedStep.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: float(number_of_starts)},
        )
        return heat_pump, outputs

    def test_three_starts_book_three_losses_and_the_ports_agree(self) -> None:
        """Three estimated starts in one 60 s step book 3 * P_el,nominal * 60 s on both ports and in the total."""
        heat_pump, outputs = self.step(3)
        expected_in_watt = 3 * heat_pump.nominal_electrical_power_in_watt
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

    def test_the_declared_ports_close_the_components_energy_balance(self) -> None:
        """Electricity and ambient heat in equal the circuit's heat, the heat rejected and both losses out.

        Catches a start-up loss with only a loss port (or only a consumption port): either would leave the balance
        open by the step's whole loss.
        """
        _heat_pump, outputs = self.step(2)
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
        """Over five steps with 1, 0, 2, 0 and 1 commanded starts the loss energy is 4 * E_start at both resolutions."""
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
            * heat_pump.nominal_electrical_power_in_watt
            * En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )
        assert loss_energy_in_watt_hour == pytest.approx(expected_in_watt_hour, rel=1e-9)


class TestTheKeymarkA12Points:
    """The calibrated law at the certified A12 points, with the rating's Cdh by machine type.

    The population file is on the owner's machine, outside the repository, so the medians below are the ones the
    rework spec and step (a)'s tests quote. "Before" is the pre-step-(b) rating without a cycling term (Cdh 1.0
    everywhere); "after" is the default of each machine's hplib group, on/off for brine and inverter for air.
    """

    #: The population's stated SCOP pair, W35 and W55, by hplib group.
    STATED_SCOPS: ClassVar[Dict[int, Tuple[float, float]]] = {1: (4.60, 3.39), 2: (5.20, 3.90)}

    #: Group, application, outlet at A12, median certified COP, and the machine's compressor control.
    A12_POINTS: ClassVar[Tuple[Tuple[int, ScopApplication, float, float, CompressorControl], ...]] = (
        (1, ScopApplication.W35, 24.0, 7.920, CompressorControl.INVERTER),
        (1, ScopApplication.W55, 30.0, 6.230, CompressorControl.INVERTER),
        (2, ScopApplication.W35, 24.0, 5.755, CompressorControl.ON_OFF),
        (2, ScopApplication.W55, 30.0, 4.660, CompressorControl.ON_OFF),
    )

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

    @pytest.mark.parametrize(("group_id", "application", "outlet", "certified", "control"), A12_POINTS)
    def test_the_brine_error_moves_towards_zero_and_the_air_error_is_not_worse(
        self, group_id: int, application: ScopApplication, outlet: float, certified: float, control: CompressorControl
    ) -> None:
        """The on/off brine unit's A12 error falls by about 6 points; an inverter's Cdh of 1.0 changes nothing.

        Catches a Cdh applied to inverters (their air points would worsen) or a calibration that still absorbs the
        mild-bin cycling loss (the brine points would stay at their old error).
        """
        before, after = self.errors_in_percent(group_id, application, outlet, certified, control)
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
