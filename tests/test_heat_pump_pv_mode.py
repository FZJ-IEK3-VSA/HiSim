"""The heat pump and its two controllers tell the energy manager what PV mode may use, and follow its target.

The heat pump publishes its space-heating electricity at full and at minimum load, from the step's start temperatures.
The space-heating controller publishes its own need, the electricity it would run without the energy manager's raise,
from the state at the step's start, and in PV mode turns the energy manager's power target into a part-load ratio. The
hot-water controller publishes whether its charge would run without the raise. The tests check the pure rules, a
hand-stepped heat pump and hand-stepped controllers.
"""

from typing import Dict, List

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.more_advanced_heat_pump.backup_rod import RodHeatingCircuit
from hisim.components.more_advanced_heat_pump.controller_dhw import (
    MoreAdvancedHeatPumpHPLibControllerDHW,
    MoreAdvancedHeatPumpHPLibControllerDHWConfig,
)
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpStepConditions
from hisim.config import ComponentID, SizingContext
from hisim.part_load import StartOfStepPartLoadRule
from hisim.simulationparameters import SimulationParameters
from hisim.loadtypes import HeatDistributionSystemType
from tests import functions_for_testing as fft
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


@pytest.mark.parametrize(
    ("full_electrical_in_watt", "full_thermal_in_watt", "minimum_thermal_in_watt", "expected_in_watt"),
    [
        (1500.0, 6000.0, 1800.0, 450.0),
        (1500.0, 6000.0, 8000.0, 1500.0),
        (1500.0, 6000.0, 0.0, 0.0),
        (0.0, 0.0, 1800.0, 0.0),
        (1500.0, 0.0, 1800.0, 1500.0),
    ],
)
def test_the_minimum_load_is_the_minimum_heat_at_the_full_load_cop(
    full_electrical_in_watt: float, full_thermal_in_watt: float, minimum_thermal_in_watt: float, expected_in_watt: float
) -> None:
    """Catches a minimum load above the full load, or one taken at another COP than the full load's.

    The heat pump modulates by running a fraction of the step at full load, so its minimum load is the minimum heat
    over the full-load COP, at most the full load.
    """
    assert MoreAdvancedHeatPumpHPLib.minimum_load_electrical_power_in_watt(
        full_load_electrical_power_in_watt=full_electrical_in_watt,
        full_load_thermal_power_in_watt=full_thermal_in_watt,
        minimum_thermal_power_in_watt=minimum_thermal_in_watt,
    ) == pytest.approx(expected_in_watt)


@pytest.mark.parametrize(("full_electrical_in_watt", "minimum_thermal_in_watt"), [(-1.0, 1800.0), (1500.0, -1.0)])
def test_a_negative_load_is_refused(full_electrical_in_watt: float, minimum_thermal_in_watt: float) -> None:
    """Catches a negative full load or minimum heat turned into a minimum load the energy manager decides on."""
    with pytest.raises(ValueError, match="must not be negative"):
        MoreAdvancedHeatPumpHPLib.minimum_load_electrical_power_in_watt(
            full_load_electrical_power_in_watt=full_electrical_in_watt,
            full_load_thermal_power_in_watt=6000.0,
            minimum_thermal_power_in_watt=minimum_thermal_in_watt,
        )


def power_range_in_watt(start_temperature_in_celsius: float, return_temperature_in_celsius: float) -> Dict[str, float]:
    """Step a fresh 10 kW parallel-buffer heat pump once and return its full-load and minimum-load electricity, in W.

    Args:
        start_temperature_in_celsius: The buffer's start-of-step temperature, in °C.
        return_temperature_in_celsius: The return temperature the heat pump reads in this pass, in °C.
    """
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    outputs = SingleStep.step(
        heat_pump,
        {
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_temperature_in_celsius,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
            MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: start_temperature_in_celsius,
        },
    )
    return {
        "full": outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt],
        "minimum": outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtMinimumLoadSpaceHeatingInWatt],
    }


def test_the_power_range_follows_the_buffer_s_start_temperature_not_the_return_of_the_pass() -> None:
    """Catches a power range taken at the return of each pass, which moves the energy manager's thresholds in a step.

    Two heat pumps reading different returns but the same buffer start temperature publish the same range; a warmer
    start, at which the heat pump's COP is lower, raises it. The minimum load is the 1,500 W minimum heat at the
    full-load COP, so it lies below the full load.
    """
    at_30 = power_range_in_watt(35.0, 30.0)
    at_40 = power_range_in_watt(35.0, 40.0)
    warmer = power_range_in_watt(45.0, 30.0)
    assert at_30 == at_40
    assert warmer["full"] > at_30["full"]
    assert 0.0 < at_30["minimum"] < at_30["full"]


@pytest.mark.parametrize(("return_temperature_in_celsius", "rod_runs"), [(35.0, False), (58.0, True)])
def test_the_full_load_is_the_compressor_s_draw_at_its_capacity_without_the_rod(
    return_temperature_in_celsius: float, rod_runs: bool
) -> None:
    """Catches a full load that counts the backup heating rod, or one taken at another operating point.

    The full load is a whole step at the compressor's capacity at the rated 5 K lift above the buffer's start
    temperature, at the nominal flow. At 0 °C outside the compressor stops at its configured 60 °C limit, so a
    58 °C start asking for 63 °C needs the rod; the published full load is then still the compressor's share alone,
    the part the controller's ratio scales.
    """
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    outputs = SingleStep.step(
        heat_pump,
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 0.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 0.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: return_temperature_in_celsius,
            MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: return_temperature_in_celsius,
        },
    )
    conditions = HeatPumpStepConditions(
        source_temperature_in_celsius=0.0,
        ambient_temperature_in_celsius=0.0,
        space_heating_return_temperature_in_celsius=return_temperature_in_celsius,
        hot_water_return_temperature_in_celsius=0.0,
        space_heating_set_temperature_in_celsius=0.0,
        hot_water_supply_set_temperature_in_celsius=None,
        minimal_cooling_supply_temperature_in_celsius=19.0,  # a heating step: the cooling floor is unused
        space_heating_set_temperature_without_raise_in_celsius=0.0,
        hot_water_supply_set_temperature_without_raise_in_celsius=None,
    )
    outlet_in_celsius = return_temperature_in_celsius + MoreAdvancedHeatPumpHPLib.NOMINAL_LIFT_IN_KELVIN
    results = heat_pump.capacity_at_outlet(conditions, outlet_temperature_in_celsius=outlet_in_celsius)
    full_capacity_flow_in_kg_per_second = results.thermal_power_in_watt / (
        4180.0 * MoreAdvancedHeatPumpHPLib.NOMINAL_LIFT_IN_KELVIN
    )
    full_load = heat_pump.rod_assisted_heating(
        conditions,
        results,
        RodHeatingCircuit(
            part_load_ratio=1.0,
            mass_flow_in_kg_per_second=full_capacity_flow_in_kg_per_second,
            return_temperature_in_celsius=return_temperature_in_celsius,
            required_outlet_temperature_in_celsius=outlet_in_celsius,
            required_outlet_temperature_without_raise_in_celsius=outlet_in_celsius,
        ),
        compressor_maximal_outlet_temperature_in_celsius=(
            heat_pump.config.maximal_space_heating_supply_temperature_in_celsius
        ),
    )
    assert (full_load.heating_rod_electrical_power_in_watt > 0.0) == rod_runs
    assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt] == pytest.approx(
        full_load.compressor_electrical_power_in_watt, rel=1e-12
    )


def test_the_heat_pump_computes_its_power_range_once_per_step() -> None:
    """Catches a power range recomputed in every pass, which costs one more rating per pass for a value that cannot move.

    A second pass at the same temperatures returns the memo the first pass stored.
    """
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    values = {
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 35.0,
    }
    SingleStep.step(heat_pump, values)
    memo = heat_pump.space_heating_power_range_memo
    assert memo is not None
    SingleStep.step(heat_pump, values)
    assert heat_pump.space_heating_power_range_memo is memo


@pytest.mark.parametrize(
    ("own_ratio", "target_in_watt", "full_in_watt", "raised_ratio", "expected_ratio"),
    [
        (0.2, 900.0, 1500.0, 1.0, 0.6),
        (0.2, 900.0, 1500.0, 0.4, 0.4),
        (0.7, 900.0, 1500.0, 1.0, 0.7),
        (0.0, 1500.0, 1500.0, 1.0, 1.0),
        (0.0, 0.0, 1500.0, 0.8, 0.8),
        (0.3, 0.0, 0.0, 0.0, 0.0),
    ],
)
def test_every_pv_mode_ratio(
    own_ratio: float, target_in_watt: float, full_in_watt: float, raised_ratio: float, expected_ratio: float
) -> None:
    """Catches a PV-mode ratio below the own need, above the buffer's raised limit, or one applied outside PV mode.

    In PV mode (a target above 0) the ratio is ``max(own, min(target / full load, raised))``; outside it the ratio the
    controller decided stays.
    """
    assert MoreAdvancedHeatPumpHPLibControllerSpaceHeating.pv_mode_part_load_ratio(
        own_part_load_ratio=own_ratio,
        electrical_power_target_in_watt=target_in_watt,
        full_load_electrical_power_in_watt=full_in_watt,
        raised_part_load_ratio=raised_ratio,
    ) == pytest.approx(expected_ratio)


@pytest.mark.parametrize(
    ("own_ratio", "target_in_watt", "full_in_watt", "raised_ratio", "message"),
    [
        (1.2, 900.0, 1500.0, 1.0, "own need"),
        (0.2, 900.0, 1500.0, -0.1, "raised"),
        (0.2, -1.0, 1500.0, 1.0, "must not be negative"),
        (0.2, 900.0, 0.0, 1.0, "full-load electricity above 0 W"),
    ],
)
def test_an_impossible_pv_mode_input_is_refused(
    own_ratio: float, target_in_watt: float, full_in_watt: float, raised_ratio: float, message: str
) -> None:
    """Catches a ratio outside [0, 1], a negative target, or a target the heat pump has no full load to follow."""
    with pytest.raises(ValueError, match=message):
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.pv_mode_part_load_ratio(
            own_part_load_ratio=own_ratio,
            electrical_power_target_in_watt=target_in_watt,
            full_load_electrical_power_in_watt=full_in_watt,
            raised_part_load_ratio=raised_ratio,
        )


class SpaceHeatingControllerPasses:
    """A floor-heating space-heating controller stepped by hand, its inputs fake outputs the test sets per pass."""

    #: The heat pump's full-load space-heating electricity the tests publish, in W.
    FULL_LOAD_IN_WATT = 2000.0

    #: The inputs of a pass unless a test names others: a 35 °C supply temperature in the heating season, the buffer
    #: starting at 29 °C, 6 K below the 35 °C switch-on point, and a buffer that a whole step of the heat pump would end at
    #: 38 °C and would end at 30 °C without it.
    VALUES: Dict[str, float] = {
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureInput: 29.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.SpaceHeatingSupplyTemperatureSetInCelsius: 35.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.HeatingSeason: 1.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: 38.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: 30.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.ActualPartLoadRatioSh: 1.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.ElectricalPowerAtFullLoadSpaceHeatingInWatt: FULL_LOAD_IN_WATT,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.MaximalSpaceHeatingSupplyTemperatureInCelsius: 60.0,
    }

    def __init__(self, seconds_per_timestep: int) -> None:
        """Build the controller at this step length and wire every input to a fake output.

        Args:
            seconds_per_timestep: The step length, in s; above 600 s the controller runs part-load ratios.
        """
        config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(
            SizingContext(
                set_heating_temperature_in_celsius=21.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            )
        )
        self.controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep)
        )
        self.fakes: List[cp.ComponentOutput] = []
        for component_input in self.controller.inputs:
            fake = cp.ComponentOutput(
                "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
            )
            component_input.source_output = fake
            self.fakes.append(fake)
        fft.add_global_index_of_components([*self.fakes, self.controller])
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*self.fakes, self.controller]))

    def one_pass(self, **values: float) -> Dict[str, float]:
        """Run one unforced pass with the inputs of :attr:`VALUES`, overridden by field name, and return the outputs."""
        for fake in self.fakes:
            self.stsv.values[fake.global_index] = {**self.VALUES, **values}.get(fake.field_name, 0.0)
        self.controller.i_simulate(timestep=0, stsv=self.stsv, force_convergence=False)
        return {output.field_name: self.stsv.values[output.global_index] for output in self.controller.outputs}


@pytest.mark.base
def test_no_energy_manager_raise_reaches_the_buffer_or_the_heat_pump_outside_the_heating_season() -> None:
    """Catches a PV-mode raise that lifts the heat pump's target or starts a charge on an off-season day.

    The building's own gate is tested with the building; here the space-heating controller is the L1 receiver of the
    buffer raise. At a 38 °C buffer against a 35 °C supply, a +10 K raise starts heating in the heating season (raised
    switch-on 45 °C), whereas outside the season the mode, requested ratio, own need and published target must equal
    an unraised off-season pass even with a PV-mode power target.
    """
    passes = SpaceHeatingControllerPasses(900)
    unraised = passes.one_pass(HeatingSeason=0.0, WaterTemperatureInput=38.0)
    raised = passes.one_pass(
        HeatingSeason=0.0,
        WaterTemperatureInput=38.0,
        SimpleHotWaterStorageTemperatureModifier=10.0,
        ElectricalPowerTargetFromEnergyManagerInWatt=1200.0,
    )

    assert raised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH] == HeatPumpSpaceHeatingMode.OFF.value
    assert raised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh] == 0.0
    assert raised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.OwnNeedElectricalPowerInWatt] == 0.0
    assert raised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius] == unraised[
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius
    ]

    in_season_unraised = passes.one_pass(HeatingSeason=1.0, WaterTemperatureInput=38.0)
    in_season_raised = passes.one_pass(
        HeatingSeason=1.0,
        WaterTemperatureInput=38.0,
        SimpleHotWaterStorageTemperatureModifier=10.0,
        ElectricalPowerTargetFromEnergyManagerInWatt=1200.0,
    )
    assert in_season_unraised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH] == HeatPumpSpaceHeatingMode.OFF.value
    assert in_season_raised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH] == HeatPumpSpaceHeatingMode.HEATING.value
    assert in_season_raised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius] > (
        in_season_unraised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius]
    )


class TestOwnNeed:
    """The space-heating controller's own need: its decision without the raise, from the state at the step's start."""

    OWN_NEED = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.OwnNeedElectricalPowerInWatt
    RATIO = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh

    def test_at_60_s_the_own_need_is_the_full_load_while_the_unraised_hysteresis_heats(self) -> None:
        """Catches an own need that ignores the controller's own hysteresis, or follows the raised one.

        A buffer at 29 °C, 6 K below the 35 °C switch-on point, heats without a raise: the own need is the full load. A
        buffer at 38 °C with a 10 K raise heats only because of the raise (raised switch-on at 45 °C): the own need is
        0, and a 600 W target runs the heat pump at 0.3 of the step.
        """
        assert SpaceHeatingControllerPasses(60).one_pass()[self.OWN_NEED] == SpaceHeatingControllerPasses.FULL_LOAD_IN_WATT
        raised = SpaceHeatingControllerPasses(60).one_pass(
            WaterTemperatureInput=38.0, SimpleHotWaterStorageTemperatureModifier=10.0, ElectricalPowerTargetFromEnergyManagerInWatt=600.0
        )
        assert raised[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH] == HeatPumpSpaceHeatingMode.HEATING.value
        assert raised[self.OWN_NEED] == 0.0
        assert raised[self.RATIO] == pytest.approx(0.3)

    def test_above_600_s_the_own_need_comes_from_the_step_s_start_and_not_from_the_pass(self) -> None:
        """Catches an own need that follows the buffer readings of each pass, which the raise moves within the step.

        The first step's own need is the full load, the ratio the state starts with; two passes with different buffer
        readings both report it. The step commits the ratio without the raise of its last pass, the raising rule's
        ratio to the unraised 37.5 °C target for 40 °C with and 30 °C without the heat pump, and the next step's own
        need is that ratio times the full load, whatever its own passes read.
        """
        passes = SpaceHeatingControllerPasses(900)
        full_load_in_watt = SpaceHeatingControllerPasses.FULL_LOAD_IN_WATT
        assert passes.one_pass()[self.OWN_NEED] == full_load_in_watt
        end_temperature_field = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius
        assert passes.one_pass(**{end_temperature_field: 40.0})[self.OWN_NEED] == full_load_in_watt
        passes.controller.i_save_state()
        _, expected_ratio = StartOfStepPartLoadRule.raising_signal_and_ratio(
            actual_signal=1.0,
            actual_ratio=1.0,
            end_temperature_in_celsius=40.0,
            end_temperature_without_circuit_in_celsius=30.0,
            target_temperature_in_celsius=37.5,
            minimal_signal=1.0,
        )
        assert 0.0 < expected_ratio < 1.0
        for end_temperature_in_celsius in (38.0, 45.0):
            own_need = passes.one_pass(**{end_temperature_field: end_temperature_in_celsius})[self.OWN_NEED]
            assert own_need == pytest.approx(expected_ratio * full_load_in_watt)

    def test_in_pv_mode_the_heat_pump_covers_its_own_need_and_adds_the_target_up_to_the_raised_limit(self) -> None:
        """Catches a PV-mode ratio that drops the own need or runs past the buffer's raised limit.

        At 900 s with the own need's ratio 1 (the state's start), a 600 W target cannot lower the ratio below 1;
        after a step that committed a ratio of 0.25, the 1,200 W target asks for 0.6, capped by the ratio to the raised
        target.
        """
        passes = SpaceHeatingControllerPasses(900)
        modifier = {"SimpleHotWaterStorageTemperatureModifier": 10.0}
        assert passes.one_pass(ElectricalPowerTargetFromEnergyManagerInWatt=600.0, **modifier)[self.RATIO] == 1.0
        passes.controller.state_at_step_start = passes.controller.state_at_step_start._replace(part_load_ratio_without_raise_sh=0.25)
        outputs = passes.one_pass(ElectricalPowerTargetFromEnergyManagerInWatt=1200.0, **modifier)
        _, raised_ratio = StartOfStepPartLoadRule.raising_signal_and_ratio(
            actual_signal=1.0,
            actual_ratio=1.0,
            end_temperature_in_celsius=38.0,
            end_temperature_without_circuit_in_celsius=30.0,
            target_temperature_in_celsius=47.5,
            minimal_signal=1.0,
        )
        assert outputs[self.OWN_NEED] == pytest.approx(0.25 * SpaceHeatingControllerPasses.FULL_LOAD_IN_WATT)
        assert outputs[self.RATIO] == pytest.approx(max(0.25, min(0.6, raised_ratio)))


class TestHotWaterOwnCharge:
    """The hot-water controller says whether its charge is its own need: whether it would charge without the raise."""

    @staticmethod
    def outputs(storage_temperature_in_celsius: float, raise_in_kelvin: float) -> Dict[str, float]:
        """Run one pass of a fresh hot-water controller and return every output by field name."""
        controller = MoreAdvancedHeatPumpHPLibControllerDHW(
            config=MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard("DHW"),
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 900),
        )
        values = {
            MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage: storage_temperature_in_celsius,
            MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier: raise_in_kelvin,
            # a heat pump that reaches the 75 °C maximal hot-water supply, so it does not limit the raise
            MoreAdvancedHeatPumpHPLibControllerDHW.MaximalOutletTemperatureForDHWInCelsius: 75.0,
        }
        fakes: List[cp.ComponentOutput] = []
        for component_input in controller.inputs:
            fake = cp.ComponentOutput(
                "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
            )
            component_input.source_output = fake
            fakes.append(fake)
        fft.add_global_index_of_components([*fakes, controller])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, controller]))
        for fake in fakes:
            stsv.values[fake.global_index] = values.get(fake.field_name, 0.0)
        controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
        assert stsv.values[controller.state_dhw_channel.global_index] in (0.0, 2.0)
        return {output.field_name: stsv.values[output.global_index] for output in controller.outputs}

    @classmethod
    def charges_without_raise(cls, storage_temperature_in_celsius: float, raise_in_kelvin: float) -> float:
        """Run one pass of a fresh hot-water controller and return its ``ChargesWithoutRaise``."""
        return cls.outputs(storage_temperature_in_celsius, raise_in_kelvin)[
            MoreAdvancedHeatPumpHPLibControllerDHW.ChargesWithoutRaise
        ]

    @pytest.mark.parametrize(
        ("storage_temperature_in_celsius", "raise_in_kelvin", "expected"),
        [(39.0, 0.0, 1.0), (39.0, 10.0, 1.0), (50.0, 10.0, 0.0), (50.0, 0.0, 0.0)],
    )
    def test_only_a_charge_without_the_raise_is_the_own_need(
        self, storage_temperature_in_celsius: float, raise_in_kelvin: float, expected: float
    ) -> None:
        """Catches a charge only the raise starts reported as own need, or an own charge reported as the raise's.

        A tank at 39 °C, below the 40 °C switch-on point, charges on its own, raise or not. A tank at 50 °C charges only
        with a raise, so its charge is not the own need; without a raise it does not charge at all.
        """
        assert self.charges_without_raise(storage_temperature_in_celsius, raise_in_kelvin) == expected


class TestTheUnraisedSetPoints:
    """Both L1 controllers publish the set point they would send without the energy manager's raise."""

    SPACE_HEATING = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
    HOT_WATER = MoreAdvancedHeatPumpHPLibControllerDHW

    def test_without_a_raise_both_circuits_publish_equal_raised_and_unraised_set_points(self) -> None:
        """Catches an unraised set point that does not equal the raised one when the modifier is zero."""
        space_heating = SpaceHeatingControllerPasses(900).one_pass()
        hot_water = TestHotWaterOwnCharge.outputs(39.0, 0.0)
        assert space_heating[self.SPACE_HEATING.TargetTemperatureWithoutRaiseInCelsius] == space_heating[
            self.SPACE_HEATING.TargetTemperatureShInCelsius
        ]
        assert hot_water[self.HOT_WATER.SupplyTemperatureSetWithoutRaiseInCelsius] == hot_water[
            self.HOT_WATER.SupplyTemperatureSetForDHWInCelsius
        ]

    def test_a_raise_lifts_only_the_raised_set_points(self) -> None:
        """Catches an unraised set point that follows the energy manager's raise, which would free the rod again."""
        space_heating = SpaceHeatingControllerPasses(900).one_pass(SimpleHotWaterStorageTemperatureModifier=10.0)
        hot_water = TestHotWaterOwnCharge.outputs(39.0, 10.0)
        assert space_heating[self.SPACE_HEATING.TargetTemperatureShInCelsius] == 47.5
        assert space_heating[self.SPACE_HEATING.TargetTemperatureWithoutRaiseInCelsius] == 37.5
        assert hot_water[self.HOT_WATER.SupplyTemperatureSetForDHWInCelsius] == 70.0
        assert hot_water[self.HOT_WATER.SupplyTemperatureSetWithoutRaiseInCelsius] == 60.0

    def test_a_raised_target_and_switch_off_are_capped_at_the_configured_supply_limit(self) -> None:
        """Catches a raise that keeps the controller waiting above the compressor's 60 °C supply limit.

        A 53 °C flow temperature with a +10 K raise would ask for 65.5 °C. Capped at the 60 °C configured limit, the
        buffer target is 60 °C, while the unraised target stays 55.5 °C; a buffer at 61 °C is off, not heating.
        """
        outputs = SpaceHeatingControllerPasses(900).one_pass(
            SpaceHeatingSupplyTemperatureSetInCelsius=53.0,
            SimpleHotWaterStorageTemperatureModifier=10.0,
            MaximalSpaceHeatingSupplyTemperatureInCelsius=60.0,
        )
        assert outputs[self.SPACE_HEATING.TargetTemperatureShInCelsius] == pytest.approx(60.0)
        assert outputs[self.SPACE_HEATING.TargetTemperatureWithoutRaiseInCelsius] == pytest.approx(55.5)
        near_limit = SpaceHeatingControllerPasses(900).one_pass(
            SpaceHeatingSupplyTemperatureSetInCelsius=58.0,
            SimpleHotWaterStorageTemperatureModifier=10.0,
            MaximalSpaceHeatingSupplyTemperatureInCelsius=60.0,
        )
        assert near_limit[self.SPACE_HEATING.TargetTemperatureShInCelsius] == pytest.approx(60.0)
        assert near_limit[self.SPACE_HEATING.TargetTemperatureWithoutRaiseInCelsius] == pytest.approx(60.0)
        above_limit = SpaceHeatingControllerPasses(900).one_pass(
            SpaceHeatingSupplyTemperatureSetInCelsius=53.0,
            SimpleHotWaterStorageTemperatureModifier=10.0,
            MaximalSpaceHeatingSupplyTemperatureInCelsius=60.0,
            WaterTemperatureInput=61.0,
        )
        assert above_limit[self.SPACE_HEATING.State_SH] == HeatPumpSpaceHeatingMode.OFF.value

    def test_a_buffer_at_the_supply_limit_has_a_positive_full_load_for_a_positive_pv_target(self) -> None:
        """Catches a full-load reference collapsing to 0 W at the limit and aborting a positive PV target.

        A buffer starting at the configured 60 °C limit publishes a positive full-load and minimum-load reference
        even though the step itself cannot heat above the limit; the controller then turns the target into a ratio.
        """
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        outputs = SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 0.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 60.0,
                MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 60.0,
            },
        )
        full_load_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
        minimum_load_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtMinimumLoadSpaceHeatingInWatt]
        assert full_load_in_watt > 0.0
        assert 0.0 < minimum_load_in_watt <= full_load_in_watt
        ratio_outputs = SpaceHeatingControllerPasses(900).one_pass(
            WaterTemperatureInput=60.0,
            SpaceHeatingSupplyTemperatureSetInCelsius=58.0,
            SimpleHotWaterStorageTemperatureModifier=10.0,
            ElectricalPowerTargetFromEnergyManagerInWatt=1000.0,
            ElectricalPowerAtFullLoadSpaceHeatingInWatt=full_load_in_watt,
        )
        assert 0.0 <= ratio_outputs[self.SPACE_HEATING.RequestedPartLoadRatioSh] <= 1.0
