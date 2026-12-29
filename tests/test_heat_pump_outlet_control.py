"""The heat pump holds its outlet at the set point its controller gives it, modulating down to its minimum output.

In space heating the machine's secondary pump runs the nominal flow ``m`` and the compressor aims at ``P = max(m c
(T_set - T_ret), P_min)``, up to its capacity at the outlet that power gives; the backup rod, unless its controller
releases it (tests/test_heat_pump_backup_rod_release.py), adds only the lift beyond the compressor's maximal outlet.
The set point is the space-heating controller's target, wired by default in every arrangement. The tests check the law at
its edges on single steps, the capacity looked up per outlet, the wiring, the sized fields (compressor control, minimum
output, nominal flow), the start-up ramp and the refusals.
"""

import math
from typing import ClassVar, Dict, List, Tuple

import pytest

from hisim import component as cp
from hisim.component import Component, ComponentConnection
from hisim.component_system import BuiltSystem
from hisim.component_wrapper import ComponentWrapper
from hisim.components.more_advanced_heat_pump.controller_dhw import MoreAdvancedHeatPumpHPLibControllerDHW, MoreAdvancedHeatPumpHPLibControllerDHWConfig
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, StartUpProfile
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpStepConditions, OperatingTrack
from hisim.config import ComponentID, SizingContext, concrete, describe_config
from hisim.contracts.compressor_running_time import HeatPumpMode
from hisim.contracts.setup_kind import SetupKind
from hisim.loadtypes import HeatDistributionSystemType
from hisim.setup_rules.components import MandatoryInputConnected
from hisim.setup_rules.rule import RuleStage, SetupRuleViolation
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pumps import ConstantFlowPump
from tests import functions_for_testing as fft
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


class OutletControlCase:
    """Steps of the 10 kW air/water heat pump of :class:`SingleStep` that has heated for long enough to be started up.

    Its nominal flow is 0.333 kg/s, which carries 1391.94 W per kelvin, and its minimum output 1500 W.
    """

    #: The heat the nominal flow carries per kelvin, in W/K.
    HEAT_PER_KELVIN_IN_WATT_PER_KELVIN: ClassVar[float] = 0.333 * 4180.0
    #: The minimum output of :class:`SingleStep`'s machine, in W.
    MINIMUM_OUTPUT_IN_WATT: ClassVar[float] = 1500.0
    #: How long the machine has heated before the step, in s: long enough that the start-up ramp is spent.
    STARTED_UP_IN_SECONDS: ClassVar[int] = 10**6

    @staticmethod
    def config() -> MoreAdvancedHeatPumpHPLibConfig:
        """Return the configuration of :class:`SingleStep`'s machine, for a test to state other fields on."""
        config = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL).config
        assert isinstance(config, MoreAdvancedHeatPumpHPLibConfig)
        return config

    @classmethod
    def heat_pump(
        cls, *, compressor_control: CompressorControl = CompressorControl.INVERTER, seconds_per_timestep: int = 60
    ) -> MoreAdvancedHeatPumpHPLib:
        """Return the machine with a parallel buffer, started up, as an inverter or an on/off machine.

        An on/off machine's minimum output is its rated 10 kW, as its sizing law gives it.

        Args:
            compressor_control: How the compressor follows a load below its capacity.
            seconds_per_timestep: The step length, in s.

        Returns:
            The heat pump.
        """
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        if compressor_control == CompressorControl.ON_OFF:
            config = cls.config()
            config.compressor_control = CompressorControl.ON_OFF
            config.minimum_thermal_output_power_in_watt = 10000.0
            state = heat_pump.state
            heat_pump = MoreAdvancedHeatPumpHPLib(
                config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep)
            )
            heat_pump.state = state
        heat_pump.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, cls.STARTED_UP_IN_SECONDS)
        return heat_pump

    @classmethod
    def step(
        cls,
        heat_pump: MoreAdvancedHeatPumpHPLib,
        *,
        source_in_celsius: float,
        return_in_celsius: float,
        set_point_in_celsius: float,
        part_load_ratio: float = 1.0,
    ) -> Dict[str, float]:
        """Return every output of one space-heating step.

        Args:
            heat_pump: The machine.
            source_in_celsius: The outdoor (source and ambient) temperature, in °C.
            return_in_celsius: The buffer's return, in °C.
            set_point_in_celsius: The outlet the controller asks the machine to hold, in °C.
            part_load_ratio: The requested space-heating ratio.

        Returns:
            The outputs by field name.
        """
        return SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: source_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_in_celsius,
                MoreAdvancedHeatPumpHPLib.EmitterReturnTemperatureSH: return_in_celsius,  # no colder water behind a buffer
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: set_point_in_celsius,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: part_load_ratio,
            },
        )

    @staticmethod
    def conditions(*, source_in_celsius: float, return_in_celsius: float) -> HeatPumpStepConditions:
        """Return a step's temperatures with the given source and space-heating return, for a direct lookup.

        Args:
            source_in_celsius: The outdoor (source and ambient) temperature, in °C.
            return_in_celsius: The space-heating return, in °C.

        Returns:
            The step's temperatures.
        """
        return HeatPumpStepConditions(
            source_temperature_in_celsius=source_in_celsius,
            ambient_temperature_in_celsius=source_in_celsius,
            space_heating_return_temperature_in_celsius=return_in_celsius,
            hot_water_return_temperature_in_celsius=45.0,
            space_heating_set_temperature_in_celsius=return_in_celsius,
            hot_water_supply_set_temperature_in_celsius=None,
            minimal_cooling_supply_temperature_in_celsius=19.0,  # a heating step: the cooling floor is unused
            space_heating_set_temperature_without_raise_in_celsius=return_in_celsius,
            hot_water_supply_set_temperature_without_raise_in_celsius=None,
        )


class TestTheOutletControlLaw:
    """One space-heating step: ``P = clamp(m c (T_set - T_ret), P_min, P_cap)``, the outlet ``T_ret + P / (m c)``."""

    def test_inside_the_modulation_range_the_outlet_is_the_set_point(self) -> None:
        """A 31 °C return held at 33 °C: 2783.9 W, the outlet exactly 33 °C, the electricity at the COP of 33 °C.

        Catches a law that still holds the rated 5 K lift, or that draws the electricity at another outlet's COP.
        """
        heat_pump = OutletControlCase.heat_pump()
        outputs = OutletControlCase.step(heat_pump, source_in_celsius=2.0, return_in_celsius=31.0, set_point_in_celsius=33.0)
        thermal_power_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(33.0, abs=1e-9)
        assert outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH] == 0.333
        assert thermal_power_in_watt == pytest.approx(OutletControlCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 2.0, rel=1e-9)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(
            thermal_power_in_watt
            / heat_pump.compressor_cop_at_outlet(source_temperature_in_celsius=2.0, outlet_temperature_in_celsius=33.0),
            rel=1e-6,
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0

    @pytest.mark.parametrize("return_in_celsius", [33.0, 35.0])
    def test_a_return_at_or_above_the_set_point_runs_the_minimum_output_and_overheats(self, return_in_celsius: float) -> None:
        """A return at or above the 33 °C set point asks for nothing; the running machine holds its 1500 W minimum.

        Catches a machine that runs at 0 W while its controller keeps it on, which would never end the run: the outlet
        must rise above the set point so that the buffer reaches the controller's switch-off point.
        """
        outputs = OutletControlCase.step(
            OutletControlCase.heat_pump(), source_in_celsius=2.0, return_in_celsius=return_in_celsius, set_point_in_celsius=33.0
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(1500.0, rel=1e-9)
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(
            return_in_celsius + 1500.0 / OutletControlCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN, rel=1e-12
        )

    def test_a_return_far_below_the_set_point_runs_the_capacity_without_the_rod(self) -> None:
        """At -7 °C a 20 °C return asked for 45 °C without BackupRodReleased gets the compressor's capacity and no rod.

        Catches a rod that fills a cold return's request above the capacity without controller release (without
        ``BackupRodReleased=1``, it runs only above the configured maximal space-heating supply, 60 °C here) and a
        capacity taken anywhere but at the outlet the step asks for.
        """
        heat_pump = OutletControlCase.heat_pump()
        outputs = OutletControlCase.step(heat_pump, source_in_celsius=-7.0, return_in_celsius=20.0, set_point_in_celsius=45.0)
        capacity_in_watt = heat_pump.capacity_at_outlet(
            OutletControlCase.conditions(source_in_celsius=-7.0, return_in_celsius=20.0), outlet_temperature_in_celsius=45.0
        ).thermal_power_in_watt
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(capacity_in_watt, rel=1e-9)
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] < OutletControlCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 25.0
        assert 20.0 < outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] < 45.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0

    @pytest.mark.parametrize("return_in_celsius", [31.0, 33.0])
    def test_an_on_off_machine_runs_its_full_output_whenever_it_runs(self, return_in_celsius: float) -> None:
        """An on/off machine's minimum output is its rated 10 kW: a 2 K or a 0 K request both get 10 kW.

        Catches an on/off machine that modulates like an inverter.
        """
        outputs = OutletControlCase.step(
            OutletControlCase.heat_pump(compressor_control=CompressorControl.ON_OFF),
            source_in_celsius=2.0,
            return_in_celsius=return_in_celsius,
            set_point_in_celsius=33.0,
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(10000.0, rel=1e-9)

    def test_above_600_s_the_ratio_runs_its_share_of_the_law_s_power_at_the_law_s_outlet(self) -> None:
        """At 900 s and a ratio of 0.5 the step books half of 2783.9 W, at half the flow and the 33 °C outlet.

        Catches a part-loaded step that runs at full load instead of at the power its outlet control sets.
        """
        outputs = OutletControlCase.step(
            OutletControlCase.heat_pump(seconds_per_timestep=900),
            source_in_celsius=2.0,
            return_in_celsius=31.0,
            set_point_in_celsius=33.0,
            part_load_ratio=0.5,
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(
            0.5 * OutletControlCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN * 2.0, rel=1e-9
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH] == pytest.approx(0.5 * 0.333)
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(33.0, abs=1e-9)


class TestTheCapacityAtTheOutlet:
    """:meth:`MoreAdvancedHeatPumpHPLib.capacity_at_outlet`: the capacity law evaluated per outlet, not per return."""

    def test_two_lifts_at_one_return_get_two_capacities(self) -> None:
        """A 30 °C return asked for 35 °C and for 40 °C: two outlets, two capacities and two COPs.

        Catches a cache keyed on the return alone, which would answer the second lift with the first lift's capacity.
        """
        heat_pump = OutletControlCase.heat_pump()
        conditions = OutletControlCase.conditions(source_in_celsius=2.0, return_in_celsius=30.0)
        at_35 = heat_pump.capacity_at_outlet(conditions, outlet_temperature_in_celsius=35.0)
        at_40 = heat_pump.capacity_at_outlet(conditions, outlet_temperature_in_celsius=40.0)
        assert at_35.thermal_power_in_watt != pytest.approx(at_40.thermal_power_in_watt, rel=1e-3)
        assert at_35.cop > at_40.cop

    def test_the_capacity_at_an_outlet_is_the_same_whatever_the_return(self) -> None:
        """The capacity at a 40 °C outlet is the capacity law at A2/W40, whatever the circuit's return.

        Catches a grid or a cache keyed on the return: the law is closed-form in the outlet itself.
        """
        heat_pump = OutletControlCase.heat_pump()
        expected = heat_pump.compressor_result(
            OutletControlCase.conditions(source_in_celsius=2.0, return_in_celsius=35.0),
            outlet_temperature_in_celsius=40.0,
            mode=1,
        )
        for return_in_celsius in (25.0, 38.0):
            at_40 = heat_pump.capacity_at_outlet(
                OutletControlCase.conditions(source_in_celsius=2.0, return_in_celsius=return_in_celsius),
                outlet_temperature_in_celsius=40.0,
            )
            assert at_40 == expected
            assert at_40.outlet_temperature_in_celsius == pytest.approx(40.0)


class TestTheSpaceHeatingOutletLimit:
    """The configured maximal space-heating supply temperature: the compressor stops there and the rod covers the rest."""

    def test_the_default_limit_is_75_degrees_and_describe_explains_it(self) -> None:
        """Catches a missing or different default: 75 °C without a refrigerant, computed by a law that describe spells out."""
        description = describe_config(MoreAdvancedHeatPumpHPLibConfig)
        fields = {field.name: field for field in description.fields}
        field_name = "maximal_space_heating_supply_temperature_in_celsius"
        assert field_name in fields
        assert fields[field_name].sizable is True
        law_text = {field.name: field.law for field in description.sizable_fields}[field_name]
        assert law_text is not None and "75 °C when unset" in law_text and "R32 60 °C" in law_text
        preset = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
            SizingContext(heating_load_in_watt=8000.0, heating_reference_temperature_in_celsius=-7.0)
        )
        assert preset.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(75.0)

    @pytest.mark.parametrize(
        "invalid_limit_in_celsius", [-1.0, 0.0, 1.0, 26.0, 90.1, 150.0, math.nan, math.inf]
    )
    def test_a_non_physical_limit_is_refused_at_config_and_build(self, invalid_limit_in_celsius: float) -> None:
        """Catches a supply limit at or below a plausible room set point, above 90 °C, or non-finite."""
        field_name = "maximal_space_heating_supply_temperature_in_celsius"
        with pytest.raises(ValueError, match=field_name):
            MoreAdvancedHeatPumpHPLibConfig(
                component_id=ComponentID("HeatPump"),
                maximal_space_heating_supply_temperature_in_celsius=invalid_limit_in_celsius,
            )
        config = OutletControlCase.config()
        config.maximal_space_heating_supply_temperature_in_celsius = invalid_limit_in_celsius
        with pytest.raises(ValueError, match=field_name):
            MoreAdvancedHeatPumpHPLib(
                config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
            )

    @pytest.mark.parametrize("valid_limit_in_celsius", [26.1, 60.0, 90.0])
    def test_a_physical_limit_at_the_bounds_is_accepted(self, valid_limit_in_celsius: float) -> None:
        """Catches a bound that refuses a limit just above 26 °C or the 90 °C upper bound itself."""
        config = MoreAdvancedHeatPumpHPLibConfig(
            component_id=ComponentID("HeatPump"),
            maximal_space_heating_supply_temperature_in_celsius=valid_limit_in_celsius,
        )
        assert config.maximal_space_heating_supply_temperature_in_celsius == pytest.approx(valid_limit_in_celsius)

    def test_the_compressor_stops_at_60_and_the_rod_covers_the_lift(self) -> None:
        """A 55 °C return asked for 65 °C at 0 °C outside: the compressor stops at 60 °C, the rod lifts the other 5 K."""
        heat_pump = OutletControlCase.heat_pump()
        outputs = OutletControlCase.step(
            heat_pump, source_in_celsius=0.0, return_in_celsius=55.0, set_point_in_celsius=65.0
        )
        mass_flow_in_kg_per_second = outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH]
        heat_per_kelvin_in_watt_per_kelvin = mass_flow_in_kg_per_second * 4180.0
        compressor_heat_in_watt = (
            outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
            - outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        )
        assert compressor_heat_in_watt == pytest.approx(heat_per_kelvin_in_watt_per_kelvin * (60.0 - 55.0), rel=1e-6)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == pytest.approx(
            heat_per_kelvin_in_watt_per_kelvin * (65.0 - 60.0), rel=1e-6
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(65.0, abs=1e-6)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(
            compressor_heat_in_watt
            / heat_pump.compressor_cop_at_outlet(source_temperature_in_celsius=0.0, outlet_temperature_in_celsius=60.0),
            rel=1e-6,
        )

    def test_a_configured_limit_of_65_changes_the_trigger(self) -> None:
        """A 63 °C set point uses no rod at a configured 65 °C limit but does at 60 °C."""
        at_60 = OutletControlCase.step(
            OutletControlCase.heat_pump(), source_in_celsius=0.0, return_in_celsius=55.0, set_point_in_celsius=63.0
        )
        config = OutletControlCase.config()
        config.maximal_space_heating_supply_temperature_in_celsius = 65.0
        raised = MoreAdvancedHeatPumpHPLib(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
        )
        raised.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, OutletControlCase.STARTED_UP_IN_SECONDS)
        custom = OutletControlCase.step(
            raised, source_in_celsius=0.0, return_in_celsius=55.0, set_point_in_celsius=63.0
        )
        assert at_60[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] > 0.0
        assert custom[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0

    @pytest.mark.parametrize(
        ("return_in_celsius", "set_point_in_celsius", "outlet_in_celsius"),
        [(59.5, 60.0, 60.0), (59.5, 58.0, 60.0), (60.5, 60.0, 60.5), (40.0, 40.5, 41.08)],
    )
    def test_the_minimum_output_never_switches_the_rod_on(
        self, return_in_celsius: float, set_point_in_celsius: float, outlet_in_celsius: float
    ) -> None:
        """Catches a rod that lifts the water to the outlet of the compressor's minimum output instead of the set point.

        The minimum output of 1500 W lifts the nominal flow by 1.08 K. Above 58.92 °C that would pass the 60 °C limit.
        The set point lies within the limit, so the compressor stops there and the rod stays off. Far below the limit
        the compressor alone overheats the return by its 1.08 K.
        """
        outputs = OutletControlCase.step(
            OutletControlCase.heat_pump(),
            source_in_celsius=0.0,
            return_in_celsius=return_in_celsius,
            set_point_in_celsius=set_point_in_celsius,
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(outlet_in_celsius, abs=0.01)

    def test_what_the_rod_cannot_cover_is_not_delivered(self) -> None:
        """A 1 kW rod above the 60 °C limit delivers compressor plus rod only, below the 70 °C set point, balance closed."""
        heat_pump = SingleStep.heat_pump(
            PositionHotWaterStorageInSystemSetup.PARALLEL,
            heating_rod_rated_electrical_power_in_watt=1000.0,
        )
        heat_pump.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, OutletControlCase.STARTED_UP_IN_SECONDS)
        outputs = OutletControlCase.step(
            heat_pump, source_in_celsius=0.0, return_in_celsius=55.0, set_point_in_celsius=70.0
        )
        mass_flow_in_kg_per_second = outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH]
        heat_per_kelvin_in_watt_per_kelvin = mass_flow_in_kg_per_second * 4180.0
        compressor_heat_in_watt = heat_per_kelvin_in_watt_per_kelvin * (60.0 - 55.0)
        rod_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        thermal_power_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
        assert rod_in_watt == pytest.approx(1000.0)
        assert thermal_power_in_watt == pytest.approx(compressor_heat_in_watt + rod_in_watt, rel=1e-6)
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(
            55.0 + thermal_power_in_watt / heat_per_kelvin_in_watt_per_kelvin, rel=1e-9
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] < 70.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] + rod_in_watt
        )


class TestTheHeatingBandAtTheSupplyLimit:
    """The space-heating controller's targets and switch points near the heat pump's 75 °C supply limit."""

    @staticmethod
    def controller(mode: int = 1) -> MoreAdvancedHeatPumpHPLibControllerSpaceHeating:
        """Return a floor-heating controller with the default offsets, 5 K above and 0 K below the flow temperature."""
        config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("Controller").resolve(
            SizingContext(
                set_heating_temperature_in_celsius=20.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            )
        )
        config.mode = mode
        return MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
        )

    #: The flow temperature in °C, the energy manager's raise in K, and the band: target, charge end, switch-on and
    #: switch-off point in °C.
    ROWS: ClassVar[List[Tuple[float, float, Tuple[float, float, float, float]]]] = [
        (35.0, 0.0, (37.5, 37.5, 35.0, 40.0)),
        (35.0, 10.0, (47.5, 47.5, 45.0, 50.0)),
        (68.0, 0.0, (70.5, 70.5, 68.0, 73.0)),
        (65.0, 10.0, (75.0, 70.5, 68.0, 73.0)),
        (72.0, 0.0, (74.5, 70.5, 68.0, 73.0)),
        (75.0, 0.0, (75.0, 70.5, 68.0, 73.0)),
        (80.0, 0.0, (82.5, 78.0, 75.5, 80.5)),
        (80.0, 10.0, (82.5, 78.0, 75.5, 80.5)),
    ]

    @pytest.mark.parametrize(("flow_in_celsius", "raise_in_kelvin", "expected_in_celsius"), ROWS)
    def test_the_band_stops_below_the_hottest_water_the_buffer_gets(
        self, flow_in_celsius: float, raise_in_kelvin: float, expected_in_celsius: Tuple[float, float, float, float]
    ) -> None:
        """Catches a target above the limit, a switch-off point the buffer cannot reach and a band narrower than 5 K.

        Far below the limit the band is the flow temperature plus the raise plus the offsets. A flow above the limit
        keeps its target, which the backup rod reaches, and no raise moves it.
        """
        band = self.controller().heating_band(
            set_heating_flow_temperature_in_celsius=flow_in_celsius,
            storage_temperature_modifier=raise_in_kelvin,
            maximal_supply_temperature_in_celsius=75.0,
        )
        assert tuple(band) == pytest.approx(expected_in_celsius)

    @pytest.mark.parametrize("mode", [1, 2])
    @pytest.mark.parametrize("flow_in_celsius", [65.0, 71.0, 75.0])
    def test_heating_ends_although_the_supply_stops_at_the_limit(self, mode: int, flow_in_celsius: float) -> None:
        """Catches a controller that heats for the whole season because the buffer never passes its switch-off point.

        The buffer gets water at 75 °C at most, closes 2 % of the gap in each step and never reaches 75 °C.
        """
        controller = self.controller(mode)
        band = controller.heating_band(
            set_heating_flow_temperature_in_celsius=flow_in_celsius,
            storage_temperature_modifier=10.0,
            maximal_supply_temperature_in_celsius=75.0,
        )
        buffer_in_celsius = 60.0
        heating = HeatPumpSpaceHeatingMode.HEATING
        for _ in range(1000):
            buffer_in_celsius += 0.02 * (75.0 - buffer_in_celsius)
            if mode == 1:
                heating = controller.conditions_on_off(
                    heating, water_temperature_input_in_celsius=buffer_in_celsius, heating_band=band, summer_heating_mode="on"
                )
            else:
                heating = controller.conditions_heating_cooling_off(
                    heating,
                    water_temperature_input_in_celsius=buffer_in_celsius,
                    heating_band=band,
                    cooling_set_temperature_in_celsius=flow_in_celsius,
                    summer_heating_mode="on",
                    summer_cooling_mode="off",
                    condensation_floor_in_celsius=19.0,
                )
            if heating == HeatPumpSpaceHeatingMode.OFF:
                break
        assert heating == HeatPumpSpaceHeatingMode.OFF


class TestTheSetPointWiring:
    """The set point ``SetHeatingTemperatureSH`` in every arrangement, from the space-heating controller's target."""

    @pytest.mark.parametrize("position", list(PositionHotWaterStorageInSystemSetup))
    def test_every_arrangement_reads_the_controller_s_target_as_its_set_point(
        self, position: PositionHotWaterStorageInSystemSetup
    ) -> None:
        """Catches an arrangement without the set point, or one wired to anything but the controller's target."""
        heat_pump = SingleStep.heat_pump(position)
        controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname()
        assert (
            ComponentConnection(
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH,
                controller,
                MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius,
            )
            in heat_pump.default_connections[controller]
        )
        set_point = heat_pump.set_temperature_hp_space_heating
        assert set_point.field_name == MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH
        assert set_point.is_mandatory

    @pytest.mark.parametrize("position", list(PositionHotWaterStorageInSystemSetup))
    def test_every_arrangement_reads_both_unraised_set_points_from_their_controllers(
        self, position: PositionHotWaterStorageInSystemSetup
    ) -> None:
        """Catches a heat pump that would have to read the energy manager's modifier to know its rod's shortfall.

        Both inputs are mandatory, so a system that leaves one unwired is refused at build instead of running the rod
        on the raise again.
        """
        heat_pump = SingleStep.heat_pump(position)
        space_heating_controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname()
        hot_water_controller = MoreAdvancedHeatPumpHPLibControllerDHW.get_classname()
        assert (
            ComponentConnection(
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius,
                space_heating_controller,
                MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureWithoutRaiseInCelsius,
            )
            in heat_pump.default_connections[space_heating_controller]
        )
        assert (
            ComponentConnection(
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius,
                hot_water_controller,
                MoreAdvancedHeatPumpHPLibControllerDHW.SupplyTemperatureSetWithoutRaiseInCelsius,
            )
            in heat_pump.default_connections[hot_water_controller]
        )
        assert heat_pump.set_temperature_without_raise_hp_space_heating.is_mandatory
        assert heat_pump.supply_temperature_set_without_raise_in_celsius_channel.is_mandatory

    def test_every_arrangement_reads_the_configured_space_heating_limit_from_the_heat_pump(self) -> None:
        """Catches a space-heating controller without the heat pump's configured supply limit."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        limit_input = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.MaximalSpaceHeatingSupplyTemperatureInCelsius
        assert limit_input == MoreAdvancedHeatPumpHPLib.MaximalSpaceHeatingSupplyTemperatureInCelsius
        assert (
            ComponentConnection(
                limit_input,
                MoreAdvancedHeatPumpHPLib.get_classname(),
                MoreAdvancedHeatPumpHPLib.MaximalSpaceHeatingSupplyTemperatureInCelsius,
            )
            in MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_default_connections_from_more_advanced_heat_pump()
        )
        assert heat_pump.maximal_space_heating_supply_temperature_channel.field_name == limit_input


class WiredBuild:
    """A component wired to fake sources on every input but the ones a test leaves out, then judged by CB-06, a namespace."""

    #: The name of the fake component every wired input reads from.
    SOURCE_NAME: ClassVar[str] = "FakeSource"

    @classmethod
    def build(cls, component: Component, *, left_out: Tuple[str, ...] = ()) -> None:
        """Wire ``component`` to fakes less ``left_out``, prepare and connect it, and run the setup rule CB-06.

        Args:
            component: The component under test, not yet wired.
            left_out: The inputs that stay unconnected.

        Raises:
            SetupRuleViolation: If a mandatory input stays unconnected (``MandatoryInputConnected``, CB-06).
        """
        fakes: List[cp.ComponentOutput] = []
        for component_input in component.inputs:
            if component_input.field_name in left_out:
                continue
            fakes.append(
                cp.ComponentOutput(
                    cls.SOURCE_NAME,
                    component_input.field_name,
                    component_input.loadtype,
                    component_input.unit,
                    component_id=ComponentID(cls.SOURCE_NAME),
                )
            )
            component.connect_input(component_input.field_name, cls.SOURCE_NAME, component_input.field_name)
        wrapper = ComponentWrapper(component, is_cachable=False, connect_automatically=False)
        wrapper.prepare_calculation()
        wrapper.connect_inputs(fakes)
        fft.ComponentRules.registry([MandatoryInputConnected]).run(
            RuleStage.BUILD, BuiltSystem(components=(component,), outputs=tuple(fakes)), SetupKind.RESIDENTIAL
        )


class TestAnUnwiredSetPointIsRefused:
    """The unraised set points and the hot-water limit are mandatory: a system without one does not build."""

    @pytest.mark.parametrize(
        "unwired_input",
        [
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius,
            MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius,
        ],
    )
    def test_a_heat_pump_without_an_unraised_set_point_is_refused(self, unwired_input: str) -> None:
        """Catches an optional unraised set point: unwired, it reads 0 °C and the rod silently stops covering a shortfall."""
        with pytest.raises(SetupRuleViolation, match=f"{unwired_input} .*is not connected"):
            WiredBuild.build(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL), left_out=(unwired_input,))

    def test_a_hot_water_controller_without_the_heat_pumps_limit_is_refused(self) -> None:
        """Catches an optional limit: unwired, it reads 0 °C and every raised charge silently ends at the unraised 58 °C."""
        controller = MoreAdvancedHeatPumpHPLibControllerDHW(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 60),
            config=MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard("HeatPumpControllerDHW"),
        )
        unwired_input = MoreAdvancedHeatPumpHPLibControllerDHW.MaximalOutletTemperatureForDHWInCelsius
        with pytest.raises(SetupRuleViolation, match=f"{unwired_input} .*is not connected"):
            WiredBuild.build(controller, left_out=(unwired_input,))

    def test_a_heat_pump_wired_on_every_input_builds(self) -> None:
        """Catches a refusal that comes from the harness, not from the input left out."""
        WiredBuild.build(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL))


class TestTheSizedFields:
    """The compressor control, the minimum output and the nominal flow, sized from the machine's own fields."""

    #: Device groups and the compressor control each has by default.
    GROUPS: ClassVar[List[Tuple[int, CompressorControl]]] = [
        (1, CompressorControl.INVERTER),
        (2, CompressorControl.ON_OFF),
        (3, CompressorControl.ON_OFF),
        (4, CompressorControl.ON_OFF),
        (5, CompressorControl.ON_OFF),
        (6, CompressorControl.ON_OFF),
    ]

    @pytest.mark.parametrize(("group_id", "compressor_control"), GROUPS)
    def test_an_air_water_machine_is_an_inverter_and_every_other_group_on_off(
        self, group_id: int, compressor_control: CompressorControl
    ) -> None:
        """Catches a brine/water machine sized as an inverter, or an air/water machine as on/off."""
        assert MoreAdvancedHeatPumpHPLibConfig.compressor_control_of_group(group_id) == compressor_control

    @pytest.mark.parametrize("group_id", [0, 7])
    def test_a_group_the_laws_do_not_know_is_refused(self, group_id: int) -> None:
        """Catches a group outside 1 to 6 that would silently be sized as on/off."""
        with pytest.raises(ValueError, match="group is 1 to 6"):
            MoreAdvancedHeatPumpHPLibConfig.compressor_control_of_group(group_id)

    @pytest.mark.parametrize(
        ("share_of_rated_power", "minimum_output_in_watt"), [(0.25, 1945.1875), (1.0, 7780.75), (1e-9, 7.78075e-06)]
    )
    def test_the_minimum_output_is_its_share_of_the_rated_power(
        self, share_of_rated_power: float, minimum_output_in_watt: float
    ) -> None:
        """0.25 of 7780.75 W is 1945.19 W, the whole of it 7780.75 W."""
        assert MoreAdvancedHeatPumpHPLibConfig.minimum_thermal_output_power_in_watt_of(
            rated_thermal_power_in_watt=7780.75, share_of_rated_power=share_of_rated_power
        ) == pytest.approx(minimum_output_in_watt, rel=1e-12)

    @pytest.mark.parametrize("share_of_rated_power", [0.0, -0.25, 1.01, math.nan])
    def test_a_share_outside_zero_to_one_is_refused(self, share_of_rated_power: float) -> None:
        """Catches a minimum output of nothing, of more than the machine, or of NaN."""
        with pytest.raises(ValueError, match=r"share of the rated power lies in \(0, 1\]"):
            MoreAdvancedHeatPumpHPLibConfig.minimum_thermal_output_power_in_watt_of(
                rated_thermal_power_in_watt=7780.75, share_of_rated_power=share_of_rated_power
            )

    @pytest.mark.parametrize("rated_thermal_power_in_watt", [0.0, -7780.75, math.nan, math.inf])
    def test_a_rated_power_that_is_not_finite_and_positive_is_refused(self, rated_thermal_power_in_watt: float) -> None:
        """Catches a minimum output or a nominal flow sized from an impossible rated power."""
        with pytest.raises(ValueError, match="finite power above 0 W"):
            MoreAdvancedHeatPumpHPLibConfig.minimum_thermal_output_power_in_watt_of(
                rated_thermal_power_in_watt=rated_thermal_power_in_watt, share_of_rated_power=0.25
            )
        with pytest.raises(ValueError, match="finite power above 0 W"):
            MoreAdvancedHeatPumpHPLibConfig.nominal_mass_flow_in_kg_per_second_of(rated_thermal_power_in_watt)

    def test_the_nominal_flow_carries_the_rated_power_over_five_kelvin(self) -> None:
        """7780.75 W over 4180 J/(kg K) times 5 K is 0.37228 kg/s."""
        assert MoreAdvancedHeatPumpHPLibConfig.nominal_mass_flow_in_kg_per_second_of(7780.75) == pytest.approx(
            7780.75 / (4180.0 * 5.0), rel=1e-12
        )

    @staticmethod
    def resolved(**stated: object) -> MoreAdvancedHeatPumpHPLibConfig:
        """Return the air/water preset with the given fields stated, resolved for a 7780.75 W building at -7 °C."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        for name, value in stated.items():
            setattr(config, name, value)
        return config.resolve(
            SizingContext(heating_load_in_watt=7780.75, heating_reference_temperature_in_celsius=-7.0)
        )

    def test_the_preset_sizes_an_inverter_at_a_quarter_of_its_power_and_its_flow_from_it(self) -> None:
        """Catches a preset that keeps the old 1800 W and 0.333 kg/s instead of sizing both from the machine."""
        config = self.resolved()
        rated_power_in_watt = float(concrete(config.set_thermal_output_power_in_watt))
        assert config.compressor_control == CompressorControl.INVERTER
        assert rated_power_in_watt == pytest.approx(8304.0418, rel=1e-6)
        assert config.minimum_thermal_output_power_in_watt == pytest.approx(0.25 * rated_power_in_watt, rel=1e-12)
        assert config.massflow_nominal_secondary_side_in_kg_per_s == pytest.approx(
            rated_power_in_watt / (4180.0 * 5.0), rel=1e-12
        )

    def test_a_brine_water_machine_is_sized_on_off_at_its_whole_power(self) -> None:
        """A brine/water machine (group 2) has no modulation range: its minimum output is its rated 7780.75 W."""
        config = self.resolved(group_id=2)
        assert config.compressor_control == CompressorControl.ON_OFF
        assert config.minimum_thermal_output_power_in_watt == pytest.approx(7780.75, rel=1e-12)

    def test_stated_values_win(self) -> None:
        """A stated minimum output, flow and control are kept; an on/off control states the minimum output's law."""
        config = self.resolved(minimum_thermal_output_power_in_watt=2500.0, massflow_nominal_secondary_side_in_kg_per_s=0.5)
        assert config.minimum_thermal_output_power_in_watt == 2500.0
        assert config.massflow_nominal_secondary_side_in_kg_per_s == 0.5
        on_off = self.resolved(compressor_control=CompressorControl.ON_OFF)
        assert on_off.minimum_thermal_output_power_in_watt == pytest.approx(8304.0418, rel=1e-6)

    def test_the_compressor_control_does_not_change_the_capacity_law(self) -> None:
        """Catches a compressor control that raises the capacity to its minimum output, as the old library did.

        The minimum output belongs to the component's outlet control, not to the compressor's full-load capacity:
        an inverter and an on/off unit of the same rated power have identical full-load capacity at A2/W35.
        """
        inverter_config = OutletControlCase.config()
        inverter_config.compressor_control = CompressorControl.INVERTER
        on_off_config = OutletControlCase.config()
        on_off_config.compressor_control = CompressorControl.ON_OFF
        inverter = MoreAdvancedHeatPumpHPLib(
            config=inverter_config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
        )
        on_off = MoreAdvancedHeatPumpHPLib(
            config=on_off_config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
        )
        conditions = OutletControlCase.conditions(source_in_celsius=2.0, return_in_celsius=30.0)
        inverter_cap = inverter.capacity_at_outlet(conditions, outlet_temperature_in_celsius=35.0).thermal_power_in_watt
        on_off_cap = on_off.capacity_at_outlet(conditions, outlet_temperature_in_celsius=35.0).thermal_power_in_watt
        assert inverter_cap == pytest.approx(on_off_cap)
        assert inverter_cap == pytest.approx(
            10000.0 * (1.0 + 0.01517 * (2.0 - (-7.0)) - 0.00376 * (35.0 - 52.0)), rel=1e-4
        )

    @pytest.mark.parametrize("minimum_output_in_watt", [-1.0, math.nan, math.inf])
    def test_a_minimum_output_that_is_negative_or_not_finite_is_refused_when_the_heat_pump_is_built(
        self, minimum_output_in_watt: float
    ) -> None:
        """Catches a stated minimum output that would run the compressor at a negative or undefined power."""
        config = OutletControlCase.config()
        config.minimum_thermal_output_power_in_watt = minimum_output_in_watt
        with pytest.raises(ValueError, match="minimum_thermal_output_power_in_watt must be a finite power"):
            MoreAdvancedHeatPumpHPLib(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60))


class TestTheStartUpRamp:
    """:meth:`StartUpProfile.thermal_ramp_share` at the operating point: the step's mean of ``1 - e^(-t / 120 s)``."""

    #: The power the operating point aims at, 0.333 kg/s over 5 K, in W.
    AIMED_POWER_IN_WATT: ClassVar[float] = 0.333 * 4180.0 * 5.0

    @classmethod
    def delivered_power_in_watt(cls, *, time_on_heating_in_seconds: float, seconds_per_timestep: float) -> float:
        """Return the power one step delivers after the machine heated for a time, in W.

        Args:
            time_on_heating_in_seconds: How long the machine heated before the step, in s.
            seconds_per_timestep: The step length, in s.

        Returns:
            The step's mean power, in W.
        """
        point = MoreAdvancedHeatPumpHPLib.nominal_flow_operating_point(
            pump=ConstantFlowPump(design_mass_flow_in_kg_per_second=0.333),
            return_temperature_in_celsius=30.0,
            lift_in_kelvin=5.0,
            minimal_thermal_power_in_watt=1500.0,
            started_up_share=StartUpProfile.thermal_ramp_share(
                elapsed_seconds=time_on_heating_in_seconds, duration_in_seconds=seconds_per_timestep
            ),
        )
        return (point.supply_temperature_in_celsius - 30.0) * 0.333 * 4180.0

    @pytest.mark.parametrize("running_time_in_seconds", [0, 60, 120, 600])
    def test_60_s_steps_deliver_the_integral_of_the_ramp(self, running_time_in_seconds: int) -> None:
        """After 0, 60, 120 and 600 s of 60 s steps the heat is ``P (t - tau (1 - e^(-t / tau)))`` with tau 120 s.

        Catches a ramp read at the start or the end of the step instead of over it: its heat would depend on the step
        length. After 60 s that is 21.3 % of a minute at full power, after 600 s 80.1 % of ten minutes.
        """
        heat_in_joule = sum(
            self.delivered_power_in_watt(time_on_heating_in_seconds=started, seconds_per_timestep=60) * 60
            for started in range(0, running_time_in_seconds, 60)
        )
        expected_in_joule = self.AIMED_POWER_IN_WATT * (
            running_time_in_seconds - 120.0 * (1.0 - math.exp(-running_time_in_seconds / 120.0))
        )
        assert heat_in_joule == pytest.approx(expected_in_joule, rel=1e-9, abs=1e-9)

    def test_fifteen_60_s_steps_deliver_the_heat_of_one_900_s_step(self) -> None:
        """Catches a start-up whose heat differs between a 60 s and a 900 s run of the same first quarter hour."""
        fine_in_joule = sum(
            self.delivered_power_in_watt(time_on_heating_in_seconds=started, seconds_per_timestep=60) * 60
            for started in range(0, 900, 60)
        )
        coarse_in_joule = self.delivered_power_in_watt(time_on_heating_in_seconds=0, seconds_per_timestep=900) * 900
        assert fine_in_joule == pytest.approx(coarse_in_joule, rel=1e-12)
        assert coarse_in_joule / (900 * self.AIMED_POWER_IN_WATT) == pytest.approx(1.0 - (120.0 / 900.0) * (1.0 - math.exp(-7.5)))

    def test_a_900_s_step_after_the_first_books_the_full_power(self) -> None:
        """At 900 s the ramp is spent within the first step: the second books 99.99 % of the aimed power."""
        assert self.delivered_power_in_watt(time_on_heating_in_seconds=900, seconds_per_timestep=900) == pytest.approx(
            self.AIMED_POWER_IN_WATT, rel=1e-4
        )
