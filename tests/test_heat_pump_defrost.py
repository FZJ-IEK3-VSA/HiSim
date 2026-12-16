"""Air/water heat pumps frost and defrost; brine machines and the SCOP rating do not.

The fine-step model keeps one ice mass on the evaporator and melts it in discrete reverse-cycle events that take heat
out of the water circuit; the coarse-step model averages the same event into EnergyPlus's defrost time fraction. Both
are calibrated to a COP multiplier of 0.90 at A2/84 % relative humidity and a defrost heat share of 4 to 7 % of the
seasonal heat (``scripts/fit_heat_pump_defrost.py``). Dry air is the defrost-free reference: no configuration switch
turns the physics off.
"""

from typing import Dict, List, Tuple

import pytest

from hisim import component as cp
from hisim import hydronics
from hisim import loadtypes as lt
from hisim.components.more_advanced_heat_pump.defrost import (
    AirSourceDefrost,
    DefrostAir,
    DefrostContribution,
    DefrostState,
    operation_with_defrost,
)
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpOperation, HeatPumpStepConditions
from hisim.config import ComponentID, SizingContext
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

import pandas as pd

pytestmark = pytest.mark.base

#: The standard rating point of the defrost target: 2 °C outdoor air at 84 % relative humidity and 101325 Pa.
A2_AIR = DefrostAir(outdoor_temperature_in_celsius=2.0, relative_humidity_in_percent=84.0, pressure_in_pascal=101325.0)


class SteadyAir:
    """One air-source heat pump held at a constant weather and circuit state, stepped like the simulator does.

    Every input is a fake output with a fixed value, so a run of hours at A2 measures the machine's own COP with and
    without defrost. ``i_save_state`` and ``i_restore_state`` run around every step as the simulator does.
    """

    def __init__(
        self,
        *,
        seconds_per_timestep: int,
        relative_humidity_in_percent: float,
        outdoor_temperature_in_celsius: float = 2.0,
        brine: bool = False,
        rated_thermal_power_in_watt: float = 8000.0,
    ) -> None:
        """Build an air- or brine-source machine at the given resolution and weather, with a 30 °C return and 35 °C set point."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
            SizingContext(heating_load_in_watt=rated_thermal_power_in_watt, heating_reference_temperature_in_celsius=-7.0)
        )
        config.heating_rod_rated_electrical_power_in_watt = rated_thermal_power_in_watt
        config.with_domestic_hot_water_preparation = False
        if brine:
            config.group_id = 2
            config.fluid_primary_side = "brine"
            config.specific_heat_capacity_of_primary_fluid = 3800.0
            config.electrical_input_power_brine_pump_in_watt = 100.0
        self.heat_pump = MoreAdvancedHeatPumpHPLib(
            config=config,
            my_simulation_parameters=SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep),
        )
        self.heat_pump.state.on_off_previous = 1
        self.heat_pump.state.published_on_off_previous = 1
        self.heat_pump.state.time_on_heating = 600
        self.heat_pump.state.published_time_on_heating = 600
        self.values: Dict[str, float] = {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: outdoor_temperature_in_celsius,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: outdoor_temperature_in_celsius,
            MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius: outdoor_temperature_in_celsius,
            MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent: relative_humidity_in_percent,
            MoreAdvancedHeatPumpHPLib.PressureOutsideInPascal: 101325.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.0,
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: 35.0,
            MoreAdvancedHeatPumpHPLib.CoolingSupplyTemperatureFloorInCelsius: 19.0,
            MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
            MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
        }
        self.fakes: List[cp.ComponentOutput] = []
        for component_input in self.heat_pump.inputs:
            fake = cp.ComponentOutput(
                "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
            )
            component_input.source_output = fake
            self.fakes.append(fake)
        fft.add_global_index_of_components([*self.fakes, self.heat_pump])
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*self.fakes, self.heat_pump]))
        self.publish_values()

    def publish_values(self) -> None:
        """Write the fixed input values into the step's value vector."""
        for fake in self.fakes:
            self.stsv.values[fake.global_index] = self.values.get(fake.field_name, 0.0)

    def step(self) -> Dict[str, float]:
        """Simulate one converged step and return every output by field name, committing the state as the simulator does."""
        self.heat_pump.i_save_state()
        self.heat_pump.i_simulate(timestep=0, stsv=self.stsv, force_convergence=False)
        return {output.field_name: self.stsv.values[output.global_index] for output in self.heat_pump.outputs}


def run_hours(
    hours: float,
    seconds_per_timestep: int,
    relative_humidity_in_percent: float,
    brine: bool = False,
    rated_thermal_power_in_watt: float = 8000.0,
) -> Tuple[float, float, float, int]:
    """Return the heat, electricity, defrost heat and defrost events of a steady run, in kWh, kWh, kWh and events."""
    steady = SteadyAir(
        seconds_per_timestep=seconds_per_timestep,
        relative_humidity_in_percent=relative_humidity_in_percent,
        brine=brine,
        rated_thermal_power_in_watt=rated_thermal_power_in_watt,
    )
    steps = round(hours * 3600 / seconds_per_timestep)
    heat_in_watt = electricity_in_watt = defrost_in_watt = 0.0
    events = 0
    for _ in range(steps):
        outputs = steady.step()
        heat_in_watt += outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerTotal]
        electricity_in_watt += outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal]
        defrost_in_watt += outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt]
        events = int(outputs[MoreAdvancedHeatPumpHPLib.DefrostEvents])
    factor = seconds_per_timestep / hydronics.UnitConversion.JOULES_PER_WATT_HOUR / 1000.0
    return heat_in_watt * factor, electricity_in_watt * factor, defrost_in_watt * factor, events


@pytest.mark.parametrize(
    ("outdoor_temperature_in_celsius", "expected_in_celsius"),
    [(2.0, -6.949), (0.0, -8.589), (8.589 / 0.82, 0.0)],
)
def test_the_coil_temperature_follows_energyplus_correlation(outdoor_temperature_in_celsius: float, expected_in_celsius: float) -> None:
    """A missing 0.82 slope or the wrong offset moves the whole frosting window."""
    assert AirSourceDefrost.coil_temperature_in_celsius(outdoor_temperature_in_celsius) == pytest.approx(expected_in_celsius, abs=1e-9)


def test_magnus_saturation_and_the_humidity_ratio_of_a2_air() -> None:
    """Catches a saturation pressure or a vapour-pressure ratio that would put the frosting threshold at the wrong humidity."""
    assert AirSourceDefrost.saturation_vapour_pressure_in_pascal(0.0) == pytest.approx(610.94, rel=1e-12)
    assert AirSourceDefrost.saturation_vapour_pressure_in_pascal(2.0) == pytest.approx(705.8, rel=1e-3)
    ratio = AirSourceDefrost.humidity_ratio_in_kg_per_kg(
        relative_humidity_in_percent=84.0, temperature_in_celsius=2.0, pressure_in_pascal=101325.0
    )
    assert ratio == pytest.approx(0.0036591, rel=1e-5)
    assert AirSourceDefrost.humidity_ratio_in_kg_per_kg(
        relative_humidity_in_percent=0.0, temperature_in_celsius=2.0, pressure_in_pascal=101325.0
    ) == 0.0
    assert AirSourceDefrost.dew_point_temperature_in_celsius(
        relative_humidity_in_percent=100.0, temperature_in_celsius=2.0
    ) == pytest.approx(2.0, abs=1e-9)
    with pytest.raises(ValueError, match="relative humidity"):
        AirSourceDefrost.humidity_ratio_in_kg_per_kg(
            relative_humidity_in_percent=101.0, temperature_in_celsius=2.0, pressure_in_pascal=101325.0
        )
    with pytest.raises(ValueError, match="station pressure is positive"):
        AirSourceDefrost.humidity_ratio_in_kg_per_kg(
            relative_humidity_in_percent=84.0, temperature_in_celsius=2.0, pressure_in_pascal=0.0
        )


@pytest.mark.parametrize(
    "air",
    [
        DefrostAir(2.0, 0.0, 101325.0),  # dry air
        DefrostAir(6.0, 84.0, 101325.0),  # at or above the 5 °C window
        DefrostAir(12.0, 84.0, 101325.0),  # coil above 0 °C
        DefrostAir(-5.0, 10.0, 101325.0),  # coil below 0 °C but below the dew point
    ],
)
def test_ice_does_not_grow_in_dry_air_or_where_the_coil_cannot_frost(air: DefrostAir) -> None:
    """A frost growth on a warm coil, above 5 °C or in dry air would frost the machine all summer."""
    difference = AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(air)
    assert difference == 0.0
    assert AirSourceDefrost.ice_growth_in_kilogram(
        humidity_ratio_difference_in_kg_per_kg=difference, evaporator_heat_in_watt=6000.0, duration_in_seconds=60.0
    ) == 0.0


def test_a2_air_grows_ice_and_the_capacity_and_cop_fall_with_it() -> None:
    """A frosted coil loses capacity and COP; a clean one loses none."""
    difference = AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(A2_AIR)
    assert difference == pytest.approx(0.00141864, rel=1e-5)
    assert AirSourceDefrost.capacity_and_cop_factor(0.0) == 1.0
    assert AirSourceDefrost.capacity_and_cop_factor(AirSourceDefrost.ICE_MASS_THRESHOLD_IN_KILOGRAM) == pytest.approx(
        1.0 - AirSourceDefrost.MAXIMUM_FROST_DERATE_DIMENSIONLESS
    )
    assert AirSourceDefrost.ice_growth_in_kilogram(
        humidity_ratio_difference_in_kg_per_kg=difference, evaporator_heat_in_watt=6000.0, duration_in_seconds=60.0
    ) > 0.0


@pytest.mark.parametrize(
    ("difference_in_kg_per_kg", "outdoor_temperature_in_celsius", "expected"),
    [
        (0.01446, 2.0, AirSourceDefrost.DEFROST_TIME_FRACTION_SCALE / 2.0),
        (0.0014186420233074123, 2.0, 0.09184),
        (0.0014186420233074123, 5.0, 0.0),
        (0.0014186420233074123, 8.0, 0.0),
        (0.0, 2.0, 0.0),
    ],
)
def test_the_energyplus_time_fraction_and_its_five_degree_window(
    difference_in_kg_per_kg: float, outdoor_temperature_in_celsius: float, expected: float
) -> None:
    """Catches the constant 0.917 derate, a missing scale or a defrost fraction above 5 °C."""
    assert AirSourceDefrost.defrost_time_fraction(
        humidity_ratio_difference_in_kg_per_kg=difference_in_kg_per_kg,
        outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
    ) == pytest.approx(expected, rel=1e-3)


def test_a_reverse_cycle_event_books_its_melt_heat_electricity_and_ambient_rejection() -> None:
    """Half of a 180 s event in a 360 s step draws half its heat and electricity; the whole event closes the balance."""
    coil_temperature_in_celsius = AirSourceDefrost.coil_temperature_in_celsius(A2_AIR.outdoor_temperature_in_celsius)
    coil_heat_in_joule = AirSourceDefrost.melt_heat_in_joule(
        ice_mass_in_kilogram=2.0, coil_temperature_in_celsius=coil_temperature_in_celsius
    )
    heat_in_watt, electrical_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=coil_heat_in_joule)
    assert coil_heat_in_joule == pytest.approx(994551.14, rel=1e-6)
    assert heat_in_watt == pytest.approx(4143.96, rel=1e-5)
    assert electrical_in_watt == pytest.approx(1381.32, rel=1e-5)
    state = DefrostState(
        ice_mass_in_kilogram=2.0,
        remaining_defrost_time_in_seconds=AirSourceDefrost.DEFROST_DURATION_IN_SECONDS,
        event_coil_heat_in_joule=coil_heat_in_joule,
    )
    next_state, contribution = AirSourceDefrost.fine_step(
        state=state,
        humidity_ratio_difference_in_kg_per_kg=0.0,
        coil_temperature_in_celsius=coil_temperature_in_celsius,
        evaporator_heat_in_watt=0.0,
        duration_in_seconds=360.0,
    )
    assert contribution.share_of_step == pytest.approx(0.5)
    assert contribution.heat_drawn_from_circuit_in_watt == pytest.approx(heat_in_watt / 2.0)
    assert contribution.electrical_power_in_watt == pytest.approx(electrical_in_watt / 2.0)
    assert contribution.duration_in_seconds == 180.0
    assert next_state == DefrostState.idle()

    conditions = HeatPumpStepConditions(
        source_temperature_in_celsius=2.0,
        ambient_temperature_in_celsius=2.0,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=0.0,
        space_heating_set_temperature_in_celsius=35.0,
        hot_water_supply_set_temperature_in_celsius=None,
        minimal_cooling_supply_temperature_in_celsius=19.0,
        space_heating_set_temperature_without_raise_in_celsius=35.0,
        hot_water_supply_set_temperature_without_raise_in_celsius=None,
    )
    whole_event = DefrostContribution(
        share_of_step=1.0,
        heat_drawn_from_circuit_in_watt=heat_in_watt,
        electrical_power_in_watt=electrical_in_watt,
        duration_in_seconds=60.0,
        events=0,
        heating_scale=0.0,
    )
    operation = operation_with_defrost(
        operation=HeatPumpOperation.idle(conditions),
        contribution=whole_event,
        nominal_mass_flow_in_kg_per_second=0.333,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=0.0,
    )
    carried = hydronics.circuit_power_w(
        mass_flow_kg_per_s=operation.mass_flow_space_heating_in_kg_per_second,
        t_supply_c=operation.outlet_temperature_space_heating_in_celsius,
        t_return_c=30.0,
    )
    assert operation.thermal_power_space_heating_in_watt == pytest.approx(-heat_in_watt)
    assert carried == pytest.approx(-heat_in_watt)
    assert operation.electrical_power_space_heating_in_watt == pytest.approx(electrical_in_watt)
    assert operation.electrical_power_cooling_in_watt == 0.0
    assert operation.total_electrical_power_in_watt == pytest.approx(electrical_in_watt)
    assert operation.cop == 0.0
    assert operation.eer == 0.0
    assert not operation.cools
    assert operation.defrost_heat_to_ambient_in_watt == pytest.approx(heat_in_watt + electrical_in_watt)
    assert operation.heat_to_ambient_in_watt == 0.0
    assert operation.heat_from_ambient_in_watt == 0.0
    assert operation.electricity_lost_in_watt == 0.0
    assert operation.heat_from_ambient_in_watt - operation.heat_to_ambient_in_watt - operation.electricity_lost_in_watt == pytest.approx(
        operation.thermal_power_from_environment_in_watt
    )


def test_the_ice_mass_is_saved_and_restored_with_the_component_state() -> None:
    """An unrestored ice mass makes a converged step grow ice on every pass and defrost far too often."""
    steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
    steady.heat_pump.state.defrost = DefrostState(ice_mass_in_kilogram=0.7)
    steady.heat_pump.i_save_state()
    steady.heat_pump.i_simulate(timestep=0, stsv=steady.stsv, force_convergence=False)
    assert steady.heat_pump.state.defrost.ice_mass_in_kilogram > 0.7
    steady.heat_pump.i_restore_state()
    assert steady.heat_pump.state.defrost.ice_mass_in_kilogram == 0.7
    # A restored state followed by a dry step gives the same outputs as a fresh machine with the same saved state.
    expected = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=0.0)
    expected.heat_pump.state.defrost = DefrostState(ice_mass_in_kilogram=0.7)
    steady.values[MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent] = 0.0
    steady.publish_values()
    steady.heat_pump.i_save_state()
    steady.heat_pump.i_simulate(timestep=0, stsv=steady.stsv, force_convergence=False)
    restored = {output.field_name: steady.stsv.values[output.global_index] for output in steady.heat_pump.outputs}
    assert restored == expected.step()


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_a2_defrosting_keeps_ninety_percent_of_the_defrost_free_cop(seconds_per_timestep: int) -> None:
    """Both modes must reach 0.90 +/- 0.02 of the dry-air COP at A2/84 % humidity over a steady day."""
    dry_heat, dry_electricity, _, _ = run_hours(24.0, seconds_per_timestep, 0.0)
    humid_heat, humid_electricity, defrost_heat, events = run_hours(24.0, seconds_per_timestep, 84.0)
    ratio = (humid_heat / humid_electricity) / (dry_heat / dry_electricity)
    assert 0.88 <= ratio <= 0.92
    assert defrost_heat > 0.0
    assert 100.0 * defrost_heat / humid_heat == pytest.approx(5.5, abs=1.0)
    assert (events > 0) is (seconds_per_timestep == 60)


def test_a_defrost_event_counts_as_running_time_and_not_as_a_start() -> None:
    """The reverse cycle keeps the compressor on: TimeOnHeating grows and the start counter does not."""
    steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
    previous_time_on: float = steady.heat_pump.state.published_time_on_heating
    counters = []
    defrost_steps = 0
    for step in range(40 * 30):
        outputs = steady.step()
        assert outputs[MoreAdvancedHeatPumpHPLib.TimeOnHeating] == previous_time_on + 60, step
        previous_time_on = outputs[MoreAdvancedHeatPumpHPLib.TimeOnHeating]
        counters.append(outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff])
        defrost_steps += outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt] > 0.0
    assert defrost_steps > 0
    assert set(counters) == {0.0}


def test_a_brine_machine_never_defrosts_and_its_answers_are_bit_identical() -> None:
    """Humid air must not change a brine machine's result by one bit."""
    dry_heat, dry_electricity, dry_defrost, dry_events = run_hours(1.0, 60, 0.0, brine=True)
    humid_heat, humid_electricity, humid_defrost, humid_events = run_hours(1.0, 60, 84.0, brine=True)
    assert dry_heat == humid_heat
    assert dry_electricity == humid_electricity
    assert dry_defrost == humid_defrost == 0.0
    assert dry_events == humid_events == 0


def test_the_scop_calibration_is_defrost_free() -> None:
    """The rating and its calibration are built from the defrost-free machine, whatever the weather later does."""
    dry = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=0.0)
    humid = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
    assert humid.heat_pump.scop_calibration.factors == dry.heat_pump.scop_calibration.factors
    humid.step()
    assert humid.heat_pump.scop_calibration.factors == dry.heat_pump.scop_calibration.factors


def test_negative_relative_humidity_is_refused() -> None:
    """Negative humidity must raise rather than silently pretending the air is dry."""
    with pytest.raises(ValueError, match="relative humidity"):
        AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(DefrostAir(2.0, -5.0, 101325.0))


@pytest.mark.parametrize("rated_thermal_power_in_watt", [4000.0, 8000.0, 16000.0, 24000.0])
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_a2_defrost_cop_and_share_are_invariant_across_machine_sizes(
    rated_thermal_power_in_watt: float, seconds_per_timestep: int
) -> None:
    """Scaling the frost threshold linearly with rated power keeps A2 COP ratio and defrost share size-invariant."""
    dry_heat, dry_el, _, _ = run_hours(24.0, seconds_per_timestep, 0.0, rated_thermal_power_in_watt=rated_thermal_power_in_watt)
    humid_heat, humid_el, defrost_heat, _ = run_hours(
        24.0, seconds_per_timestep, 84.0, rated_thermal_power_in_watt=rated_thermal_power_in_watt
    )
    ratio = (humid_heat / humid_el) / (dry_heat / dry_el)
    assert 0.88 <= ratio <= 0.92
    assert 100.0 * defrost_heat / humid_heat == pytest.approx(5.5, abs=1.5)


def test_coarse_part_load_blending_does_not_double_scale_heating() -> None:
    """At part-load ratio r and defrost fraction f, heating runs (1-f)*r and defrost runs f*r (total active share r)."""
    part_load_ratio = 0.5
    nominal_flow = 0.333
    base_op = HeatPumpOperation(
        thermal_power_space_heating_in_watt=part_load_ratio * 8000.0,
        thermal_power_hot_water_in_watt=0.0,
        electrical_power_space_heating_in_watt=part_load_ratio * 2000.0,
        electrical_power_hot_water_in_watt=0.0,
        electrical_power_cooling_in_watt=0.0,
        electrical_power_brine_pump_in_watt=0.0,
        electrical_power_heating_rod_in_watt=0.0,
        cop=4.0,
        eer=0.0,
        outlet_temperature_space_heating_in_celsius=35.0,
        outlet_temperature_hot_water_in_celsius=45.0,
        mass_flow_space_heating_in_kg_per_second=part_load_ratio * nominal_flow,
        mass_flow_hot_water_in_kg_per_second=0.0,
    )
    diff = AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(A2_AIR)
    fraction = AirSourceDefrost.defrost_time_fraction(
        humidity_ratio_difference_in_kg_per_kg=diff, outdoor_temperature_in_celsius=2.0
    )
    contrib = AirSourceDefrost.coarse_step(
        humidity_ratio_difference_in_kg_per_kg=diff,
        outdoor_temperature_in_celsius=2.0,
        coil_temperature_in_celsius=AirSourceDefrost.coil_temperature_in_celsius(2.0),
        running_share=part_load_ratio,
        duration_in_seconds=900.0,
    )
    assert contrib.share_of_step == pytest.approx(fraction * part_load_ratio)
    assert contrib.heating_scale == pytest.approx(1.0 - fraction)
    blended = operation_with_defrost(
        operation=base_op,
        contribution=contrib,
        nominal_mass_flow_in_kg_per_second=nominal_flow,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=45.0,
    )
    # Total active pump share equals part_load_ratio: (1 - f) * r * m + (f * r) * m = r * m
    assert blended.mass_flow_space_heating_in_kg_per_second == pytest.approx(part_load_ratio * nominal_flow)
    # Exact energy balance closure
    assert blended.heat_from_ambient_in_watt - blended.heat_to_ambient_in_watt - blended.electricity_lost_in_watt == pytest.approx(
        blended.thermal_power_from_environment_in_watt
    )
    assert blended.thermal_power_from_environment_in_watt == pytest.approx((1.0 - fraction) * base_op.thermal_power_from_environment_in_watt)


def test_dhw_defrost_books_electricity_on_sh_loop_and_keeps_positive_coarse_cop() -> None:
    """During DHW + defrost, defrost electricity sits on SH (matching the SH melt loop) and coarse COP stays positive."""
    dhw_op = HeatPumpOperation(
        thermal_power_space_heating_in_watt=0.0,
        thermal_power_hot_water_in_watt=8000.0,
        electrical_power_space_heating_in_watt=0.0,
        electrical_power_hot_water_in_watt=2500.0,
        electrical_power_cooling_in_watt=0.0,
        electrical_power_brine_pump_in_watt=0.0,
        electrical_power_heating_rod_in_watt=0.0,
        cop=3.2,
        eer=0.0,
        outlet_temperature_space_heating_in_celsius=30.0,
        outlet_temperature_hot_water_in_celsius=50.75,
        mass_flow_space_heating_in_kg_per_second=0.0,
        mass_flow_hot_water_in_kg_per_second=0.333,
    )
    # Fine full defrost step: DHW flow & DHW electricity both 0, SH carries melt heat & defrost electricity
    full_defrost = DefrostContribution(
        share_of_step=1.0,
        heat_drawn_from_circuit_in_watt=4000.0,
        electrical_power_in_watt=1333.33,
        duration_in_seconds=60.0,
        events=0,
        heating_scale=0.0,
    )
    fine_op = operation_with_defrost(
        operation=dhw_op,
        contribution=full_defrost,
        nominal_mass_flow_in_kg_per_second=0.333,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=45.0,
    )
    assert fine_op.mass_flow_hot_water_in_kg_per_second == 0.0
    assert fine_op.electrical_power_hot_water_in_watt == 0.0
    assert fine_op.mass_flow_space_heating_in_kg_per_second == 0.333
    assert fine_op.electrical_power_space_heating_in_watt == pytest.approx(1333.33)
    assert fine_op.cop == 0.0

    # Coarse DHW + defrost step: DHW heats while SH draws melt heat; COP is positive net heating COP
    diff = AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(A2_AIR)
    coarse_contrib = AirSourceDefrost.coarse_step(
        humidity_ratio_difference_in_kg_per_kg=diff,
        outdoor_temperature_in_celsius=2.0,
        coil_temperature_in_celsius=AirSourceDefrost.coil_temperature_in_celsius(2.0),
        running_share=1.0,
        duration_in_seconds=900.0,
    )
    coarse_op = operation_with_defrost(
        operation=dhw_op,
        contribution=coarse_contrib,
        nominal_mass_flow_in_kg_per_second=0.333,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=45.0,
    )
    assert coarse_op.electrical_power_space_heating_in_watt == pytest.approx(coarse_contrib.electrical_power_in_watt)
    assert coarse_op.electrical_power_hot_water_in_watt == pytest.approx(
        coarse_contrib.heating_scale * dhw_op.electrical_power_hot_water_in_watt
    )
    assert coarse_op.cop > 0.0
    assert coarse_op.total_thermal_power_in_watt / coarse_op.cop == pytest.approx(
        coarse_op.electrical_power_space_heating_in_watt + coarse_op.electrical_power_hot_water_in_watt
    )


def test_warm_weather_melts_partial_ice_and_idle_cold_pauses_it() -> None:
    """Partial ice stays while idle in cold air, and clears once the weather warms above the frosting window."""
    steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0, outdoor_temperature_in_celsius=2.0)
    steady.heat_pump.state.defrost = DefrostState(ice_mass_in_kilogram=1.5)
    # Idle in cold weather: ice mass stays unchanged
    steady.values[MoreAdvancedHeatPumpHPLib.OnOffSwitchSH] = 0.0
    steady.publish_values()
    steady.step()
    assert steady.heat_pump.state.defrost.ice_mass_in_kilogram == 1.5
    # Warm weather while idle (>= 5 °C): partial ice melts cleanly
    steady.values[MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius] = 8.0
    steady.publish_values()
    steady.step()
    assert steady.heat_pump.state.defrost == DefrostState.idle()
    # Direct fine_step with warm coil (>= 0 °C) also melts partial ice
    next_state, contrib = AirSourceDefrost.fine_step(
        state=DefrostState(ice_mass_in_kilogram=1.2),
        humidity_ratio_difference_in_kg_per_kg=0.0,
        coil_temperature_in_celsius=1.0,
        evaporator_heat_in_watt=5000.0,
        duration_in_seconds=60.0,
    )
    assert next_state == DefrostState.idle()
    assert contrib == DefrostContribution.none()


def test_defrost_is_not_counted_as_cooling_in_outputs_or_kpis() -> None:
    """Heating-only defrost must publish 0 on ThermalPowerDrawnForCooling and 0 kWh cooling KPI, with net heating SPF."""
    steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
    rows = []
    for _ in range(120):
        outputs = steady.step()
        assert outputs[MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling] == 0.0
        rows.append([outputs[out.field_name] for out in steady.heat_pump.outputs])
    df = pd.DataFrame(rows, columns=[out.get_pretty_name() for out in steady.heat_pump.outputs])
    kpis = {entry.name: entry.value for entry in steady.heat_pump.get_component_kpi_entries(steady.heat_pump.outputs, df)}
    assert kpis["Cooling output energy of SH heat pump"] == 0.0
    defrost_kpi = kpis[MoreAdvancedHeatPumpHPLib.DEFROST_HEAT_KPI]
    assert isinstance(defrost_kpi, (int, float)) and defrost_kpi > 0.0
    net_sh_kwh = float(df[steady.heat_pump.p_th_space_heating.get_pretty_name()].sum()) * 60.0 / 3.6e6
    assert kpis["Heating output energy of SH heat pump"] == pytest.approx(net_sh_kwh, rel=1e-9)
