"""A brine/water heat pump's fixed-speed brine pump runs at rated power for the compressor's running-time share.

The compressor's running-time share (``RodAssistedHeating.compressor_running_share``) is split from its capacity share
(``RodAssistedHeating.compressor_capacity_share = min(P / P_cap, 1)``):

* On a modulated step where the compressor runs continuously between its minimum output and its capacity (a 60 s
  modulated step, or a coarse step whose delivered mean heat is at least ``minimum_thermal_output_power_in_watt``), the
  compressor runs for the whole step (running share 1.0) and the fixed-speed brine pump draws 100 % of its rated power.
* On a cycling step below the minimum output above the part-load threshold, the compressor runs for the cycling fraction
  ``P / min(P_min, P_full_out)`` and the brine pump draws that fraction of its rated power.
* On a non-modulating full-output step (an on/off machine or a hot-water charge), the running share is 1.0 on a whole
  step and the part-load fraction above the part-load threshold.
* Air/water setups carry no brine pump and remain unchanged.
"""

from typing import ClassVar, Dict

import pytest

from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod, RodAssistedHeating, RodHeatingCircuit
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpStepConditions
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


class BrineHeatPumpCase:
    """A 10 kW brine/water heat pump with a 100 W fixed-speed brine pump, already started up."""

    #: Rated brine pump electrical power, in W.
    BRINE_PUMP_POWER_IN_WATT: ClassVar[float] = 100.0
    #: Rated thermal power at B0/W52, in W.
    RATED_THERMAL_POWER_IN_WATT: ClassVar[float] = 10000.0
    #: Nominal secondary flow carrying 10 kW over 5 K (2000 W/K), in kg/s.
    NOMINAL_FLOW_IN_KG_PER_SECOND: ClassVar[float] = 10000.0 / (4180.0 * 5.0)
    #: Heat carried per kelvin of lift at nominal flow, in W/K.
    HEAT_PER_KELVIN_IN_WATT_PER_KELVIN: ClassVar[float] = 2000.0
    #: Minimum output of the modulating inverter machine (0.25 of rated), in W.
    INVERTER_MINIMUM_POWER_IN_WATT: ClassVar[float] = 2500.0
    #: Long enough that the start-up ramp has settled to 1.0, in s.
    STARTED_UP_IN_SECONDS: ClassVar[int] = 10**6

    @classmethod
    def heat_pump(
        cls,
        *,
        compressor_control: CompressorControl = CompressorControl.INVERTER,
        minimum_thermal_output_power_in_watt: float = INVERTER_MINIMUM_POWER_IN_WATT,
        seconds_per_timestep: int = 60,
        with_dhw: bool = False,
        maximal_space_heating_supply_temperature_in_celsius: float = 60.0,
    ) -> MoreAdvancedHeatPumpHPLib:
        """Build a started-up brine/water heat pump with a 100 W fixed-speed brine pump."""
        config = MoreAdvancedHeatPumpHPLibConfig(
            component_id=ComponentID("BrineHP"),
            model="Generic",
            fluid_primary_side="brine",
            group_id=2,
            flow_temperature_in_celsius=52.0,
            maximal_space_heating_supply_temperature_in_celsius=maximal_space_heating_supply_temperature_in_celsius,
            cycling_mode=False,
            compressor_control=compressor_control,
            minimum_thermal_output_power_in_watt=minimum_thermal_output_power_in_watt,
            position_hot_water_storage_in_system=PositionHotWaterStorageInSystemSetup.PARALLEL,
            with_domestic_hot_water_preparation=with_dhw,
            passive_cooling_with_brine=False,
            electrical_input_power_brine_pump_in_watt=cls.BRINE_PUMP_POWER_IN_WATT,
            massflow_nominal_secondary_side_in_kg_per_s=cls.NOMINAL_FLOW_IN_KG_PER_SECOND,
            specific_heat_capacity_of_primary_fluid=3800.0,
            heating_reference_temperature_in_celsius=0.0,
            set_thermal_output_power_in_watt=cls.RATED_THERMAL_POWER_IN_WATT,
            heating_rod_rated_electrical_power_in_watt=9000.0,
        )
        heat_pump = MoreAdvancedHeatPumpHPLib(
            config=config,
            my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep),
        )
        heat_pump.state.on_off_previous = 1
        heat_pump.state.published_on_off_previous = 1
        heat_pump.state.time_on_heating = cls.STARTED_UP_IN_SECONDS
        heat_pump.state.published_time_on_heating = cls.STARTED_UP_IN_SECONDS
        return heat_pump

    @staticmethod
    def space_heating_step(
        heat_pump: MoreAdvancedHeatPumpHPLib,
        *,
        return_in_celsius: float = 30.0,
        set_point_in_celsius: float = 32.0,
        part_load_ratio: float = 1.0,
        brine_in_celsius: float = 0.0,
    ) -> Dict[str, float]:
        """Run one space-heating step on ``heat_pump`` and return every output by field name."""
        return SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: brine_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: brine_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_in_celsius,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: set_point_in_celsius,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: set_point_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: part_load_ratio,
            },
        )

    @staticmethod
    def assert_energy_balance_closes(outputs: Dict[str, float]) -> None:
        """Verify electrical + ambient inputs equal thermal output + losses on the step."""
        total_in = (
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal]
            + outputs[MoreAdvancedHeatPumpHPLib.HeatFromAmbientInWatt]
        )
        total_out = (
            outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerTotal]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricityLostInWatt]
            + outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt]
            + outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatToAmbientInWatt]
        )
        assert total_in == pytest.approx(total_out, abs=1e-6)


class TestSplitRunningShareAndCapacityShare:
    """Direct tests of :meth:`BackupHeatingRod.heating` separating running-time share from capacity share."""

    @staticmethod
    def heating(
        *,
        lift_in_kelvin: float,
        part_load_ratio: float = 1.0,
        capacity_in_watt: float = 10000.0,
        minimum_power_in_watt: float | None = 2500.0,
        maximal_outlet_in_celsius: float = 75.0,
        return_in_celsius: float = 30.0,
    ) -> RodAssistedHeating:
        """Evaluate one heating step at 2000 W/K nominal flow."""
        return BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            RodHeatingCircuit(
                part_load_ratio=part_load_ratio,
                mass_flow_in_kg_per_second=BrineHeatPumpCase.NOMINAL_FLOW_IN_KG_PER_SECOND,
                return_temperature_in_celsius=return_in_celsius,
                required_outlet_temperature_in_celsius=return_in_celsius + lift_in_kelvin,
                required_outlet_temperature_without_raise_in_celsius=return_in_celsius + lift_in_kelvin,
            ),
            compressor_thermal_capacity_in_watt=capacity_in_watt,
            compressor_maximal_outlet_temperature_in_celsius=maximal_outlet_in_celsius,
            compressor_cop=4.0,
            compressor_minimum_thermal_power_in_watt=minimum_power_in_watt,
        )

    def test_modulated_whole_step_at_quarter_capacity_runs_full_step(self) -> None:
        """At 2500 W of 10 kW capacity (P_min = 2500 W), capacity share is 0.25 while running share is 1.0."""
        result = self.heating(lift_in_kelvin=1.25, part_load_ratio=1.0, capacity_in_watt=10000.0, minimum_power_in_watt=2500.0)
        assert result.compressor_thermal_power_in_watt == pytest.approx(2500.0)
        assert result.compressor_capacity_share == pytest.approx(0.25)
        assert result.compressor_running_share == pytest.approx(1.0)

    def test_coarse_step_modulated_above_minimum_output_runs_full_step(self) -> None:
        """At ratio 0.5 of 6000 W (3000 W delivered >= 2500 W minimum), capacity share is 0.30 and running share 1.0."""
        result = self.heating(lift_in_kelvin=3.0, part_load_ratio=0.5, capacity_in_watt=10000.0, minimum_power_in_watt=2500.0)
        assert result.compressor_thermal_power_in_watt == pytest.approx(3000.0)
        assert result.compressor_capacity_share == pytest.approx(0.30)
        assert result.compressor_running_share == pytest.approx(1.0)

    def test_coarse_step_below_minimum_output_reports_cycling_fraction(self) -> None:
        """Below 2500 W minimum, running share is P / P_min (not P / P_cap and not part_load_ratio when full flow > P_min)."""
        at_minimum = self.heating(lift_in_kelvin=1.25, part_load_ratio=0.4, capacity_in_watt=10000.0, minimum_power_in_watt=2500.0)
        assert at_minimum.compressor_thermal_power_in_watt == pytest.approx(1000.0)
        assert at_minimum.compressor_capacity_share == pytest.approx(0.10)
        assert at_minimum.compressor_running_share == pytest.approx(0.40)

        above_minimum_full_flow = self.heating(
            lift_in_kelvin=3.0, part_load_ratio=0.2, capacity_in_watt=10000.0, minimum_power_in_watt=2500.0
        )
        assert above_minimum_full_flow.compressor_thermal_power_in_watt == pytest.approx(1200.0)
        assert above_minimum_full_flow.compressor_capacity_share == pytest.approx(0.12)
        assert above_minimum_full_flow.compressor_running_share == pytest.approx(1200.0 / 2500.0)

    def test_non_modulating_step_uses_full_output_share(self) -> None:
        """Without a minimum output (full-output step such as hot water), running share is 1.0 whole and r part-loaded."""
        whole = self.heating(lift_in_kelvin=1.25, part_load_ratio=1.0, capacity_in_watt=10000.0, minimum_power_in_watt=None)
        assert whole.compressor_capacity_share == pytest.approx(0.25)
        assert whole.compressor_running_share == pytest.approx(1.0)

        partial = self.heating(lift_in_kelvin=1.25, part_load_ratio=0.4, capacity_in_watt=10000.0, minimum_power_in_watt=None)
        assert partial.compressor_capacity_share == pytest.approx(0.10)
        assert partial.compressor_running_share == pytest.approx(0.40)

    def test_zero_minimum_output_runs_whole_step_when_heating_and_zero_when_idle(self) -> None:
        """A compressor with 0 W minimum output never cycles while heating and books 0 when idle."""
        heating = self.heating(lift_in_kelvin=1.0, part_load_ratio=0.3, capacity_in_watt=10000.0, minimum_power_in_watt=0.0)
        assert heating.compressor_running_share == pytest.approx(1.0)
        assert heating.compressor_capacity_share == pytest.approx(0.06)

        idle = self.heating(lift_in_kelvin=1.0, part_load_ratio=0.0, capacity_in_watt=10000.0, minimum_power_in_watt=0.0)
        assert idle.compressor_running_share == 0.0
        assert idle.compressor_capacity_share == 0.0

    def test_negative_minimum_output_is_refused(self) -> None:
        """A negative minimum thermal power is refused."""
        with pytest.raises(ValueError, match="minimum thermal power must be 0 W or more"):
            self.heating(lift_in_kelvin=1.25, minimum_power_in_watt=-100.0)


class TestBrinePumpPowerInHeatPumpComponent:
    """Component-level tests of brine/water heat pump brine-pump electricity and energy balance."""

    def test_modulated_60_s_step_at_quarter_capacity_books_full_brine_pump_power(self) -> None:
        """At 0.25 of compressor capacity on a 60 s step, the fixed-speed brine pump draws 100 % of rated power (100 W)."""
        heat_pump = BrineHeatPumpCase.heat_pump(seconds_per_timestep=60)
        # Look up capacity at B0/W31.4 so the set point targets exactly 0.25 of capacity (above P_min = 2500 W).
        probe_conditions = HeatPumpStepConditions(
            source_temperature_in_celsius=0.0,
            ambient_temperature_in_celsius=0.0,
            space_heating_return_temperature_in_celsius=30.0,
            hot_water_return_temperature_in_celsius=45.0,
            space_heating_set_temperature_in_celsius=31.4,
            hot_water_supply_set_temperature_in_celsius=None,
            minimal_cooling_supply_temperature_in_celsius=19.0,
            space_heating_set_temperature_without_raise_in_celsius=31.4,
            hot_water_supply_set_temperature_without_raise_in_celsius=None,
        )
        capacity_in_watt = heat_pump.capacity_at_outlet(
            probe_conditions, outlet_temperature_in_celsius=31.4
        ).thermal_power_in_watt
        quarter_capacity_in_watt = 0.25 * capacity_in_watt
        assert quarter_capacity_in_watt >= BrineHeatPumpCase.INVERTER_MINIMUM_POWER_IN_WATT
        set_point_in_celsius = 30.0 + quarter_capacity_in_watt / BrineHeatPumpCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN

        outputs = BrineHeatPumpCase.space_heating_step(
            heat_pump, return_in_celsius=30.0, set_point_in_celsius=set_point_in_celsius, part_load_ratio=1.0
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(quarter_capacity_in_watt, rel=1e-4)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(
            BrineHeatPumpCase.BRINE_PUMP_POWER_IN_WATT
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH]
            + BrineHeatPumpCase.BRINE_PUMP_POWER_IN_WATT
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        )
        BrineHeatPumpCase.assert_energy_balance_closes(outputs)

    def test_modulated_900_s_step_above_minimum_output_books_full_brine_pump_power(self) -> None:
        """Above 600 s, a modulated step delivering 4000 W (>= 2500 W minimum) runs continuously and draws 100 W."""
        heat_pump = BrineHeatPumpCase.heat_pump(seconds_per_timestep=900)
        # 4 K lift gives 8000 W full-flow heat; at part-load ratio 0.5 the delivered mean power is 4000 W >= 2500 W.
        outputs = BrineHeatPumpCase.space_heating_step(
            heat_pump, return_in_celsius=30.0, set_point_in_celsius=34.0, part_load_ratio=0.5
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(4000.0, rel=1e-4)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(
            BrineHeatPumpCase.BRINE_PUMP_POWER_IN_WATT
        )
        BrineHeatPumpCase.assert_energy_balance_closes(outputs)

    def test_cycling_900_s_step_below_minimum_output_books_cycling_fraction_of_brine_pump(self) -> None:
        """Above 600 s and below P_min (2500 W), the brine pump draws P / P_min of its rated power."""
        # Case 1: set point close to return so full-flow target is floored at P_min (2500 W), ratio 0.4 -> 1000 W.
        hp_at_min = BrineHeatPumpCase.heat_pump(seconds_per_timestep=900)
        at_min = BrineHeatPumpCase.space_heating_step(
            hp_at_min, return_in_celsius=30.0, set_point_in_celsius=30.5, part_load_ratio=0.4
        )
        assert at_min[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(1000.0, rel=1e-4)
        assert at_min[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(40.0, rel=1e-4)
        BrineHeatPumpCase.assert_energy_balance_closes(at_min)

        # Case 2: larger lift (8000 W full flow) with ratio 0.125 -> 1000 W delivered, cycling fraction is 1000 / 2500 = 0.4.
        hp_larger_lift = BrineHeatPumpCase.heat_pump(seconds_per_timestep=900)
        larger_lift = BrineHeatPumpCase.space_heating_step(
            hp_larger_lift, return_in_celsius=30.0, set_point_in_celsius=34.0, part_load_ratio=0.125
        )
        assert larger_lift[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(1000.0, rel=1e-4)
        assert larger_lift[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(40.0, rel=1e-4)
        BrineHeatPumpCase.assert_energy_balance_closes(larger_lift)

    def test_on_off_brine_heat_pump_books_whole_power_at_60_s_and_part_load_fraction_at_900_s(self) -> None:
        """An on/off brine/water machine (P_min = P_rated) draws 100 W at 60 s and 40 W at 900 s ratio 0.4."""
        hp_60 = BrineHeatPumpCase.heat_pump(
            compressor_control=CompressorControl.ON_OFF,
            minimum_thermal_output_power_in_watt=BrineHeatPumpCase.RATED_THERMAL_POWER_IN_WATT,
            seconds_per_timestep=60,
        )
        whole = BrineHeatPumpCase.space_heating_step(hp_60, return_in_celsius=30.0, set_point_in_celsius=32.0, part_load_ratio=1.0)
        assert whole[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(100.0)
        BrineHeatPumpCase.assert_energy_balance_closes(whole)

        hp_900 = BrineHeatPumpCase.heat_pump(
            compressor_control=CompressorControl.ON_OFF,
            minimum_thermal_output_power_in_watt=BrineHeatPumpCase.RATED_THERMAL_POWER_IN_WATT,
            seconds_per_timestep=900,
        )
        cycling = BrineHeatPumpCase.space_heating_step(hp_900, return_in_celsius=30.0, set_point_in_celsius=32.0, part_load_ratio=0.4)
        assert cycling[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(40.0, rel=1e-4)
        BrineHeatPumpCase.assert_energy_balance_closes(cycling)

    def test_hot_water_brine_pump_runs_whole_step_at_60_s_and_part_load_fraction_at_900_s(self) -> None:
        """A DHW charge draws 100 % of brine pump power at 60 s even when throttled near end-of-charge, and r at 900 s."""
        hp_60 = BrineHeatPumpCase.heat_pump(seconds_per_timestep=60, with_dhw=True)
        dhw_60 = SingleStep.step(
            hp_60,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 54.0,
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: 55.0,
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: 55.0,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 1.0,
            },
        )
        assert dhw_60[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW] == pytest.approx(2000.0, rel=1e-4)
        assert dhw_60[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(100.0)
        BrineHeatPumpCase.assert_energy_balance_closes(dhw_60)

        hp_900 = BrineHeatPumpCase.heat_pump(seconds_per_timestep=900, with_dhw=True)
        dhw_900 = SingleStep.step(
            hp_900,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: 60.0,
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: 60.0,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 0.4,
            },
        )
        assert dhw_900[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW] == pytest.approx(4000.0, rel=1e-4)
        assert dhw_900[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(40.0, rel=1e-4)
        BrineHeatPumpCase.assert_energy_balance_closes(dhw_900)

    def test_rod_only_and_idle_steps_draw_no_brine_pump_power(self) -> None:
        """When the compressor does not run (return above maximal outlet, or ratio 0), the brine pump draws 0 W."""
        hp_rod = BrineHeatPumpCase.heat_pump(
            seconds_per_timestep=60, maximal_space_heating_supply_temperature_in_celsius=55.0
        )
        rod_only = BrineHeatPumpCase.space_heating_step(
            hp_rod, return_in_celsius=57.0, set_point_in_celsius=60.0, part_load_ratio=1.0
        )
        assert rod_only[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == 0.0
        assert rod_only[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] > 0.0
        assert rod_only[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == 0.0
        BrineHeatPumpCase.assert_energy_balance_closes(rod_only)

        hp_idle = BrineHeatPumpCase.heat_pump(seconds_per_timestep=900)
        idle = BrineHeatPumpCase.space_heating_step(
            hp_idle, return_in_celsius=30.0, set_point_in_celsius=32.0, part_load_ratio=0.0
        )
        assert idle[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == 0.0
        BrineHeatPumpCase.assert_energy_balance_closes(idle)

    def test_air_water_heat_pump_brine_pump_remains_zero(self) -> None:
        """Air/water machines carry no brine pump and remain unaffected on modulated and cycling steps."""
        for seconds_per_timestep, part_load_ratio in ((60, 1.0), (900, 0.3)):
            hp = SingleStep.heat_pump(
                PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=seconds_per_timestep
            )
            outputs = SingleStep.step(
                hp,
                {
                    MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                    MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
                    MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
                    MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
                    MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 32.0,
                    MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                    MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: part_load_ratio,
                },
            )
            assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == 0.0
