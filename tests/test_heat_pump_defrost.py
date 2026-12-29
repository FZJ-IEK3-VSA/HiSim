"""Air/water heat pumps frost and defrost; brine machines and the SCOP rating do not.

The fine-step model keeps one ice mass on the evaporator and melts it in discrete reverse-cycle events that take heat
out of the water circuit; the coarse-step model averages the same event into EnergyPlus's defrost time fraction. Both
are calibrated to a COP multiplier of 0.90 at A2/84 % relative humidity, net heat over electricity, with the average
frost derate inside (``scripts/fit_heat_pump_defrost.py``), and both scale with the machine's rated power. Dry air is
the defrost-free reference: no configuration switch turns the physics off.
"""

import dataclasses
import math
from typing import Callable, ClassVar, Dict, List, NamedTuple

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp, hydronics, loadtypes as lt
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost, DefrostAir, DefrostContribution, DefrostState, FrostConditions, operation_with_defrost
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpOperation, HeatPumpStepConditions, OperatingTrack
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopCalibration
from hisim.config import ComponentID, SizingContext
from hisim.contracts.compressor_running_time import HeatPumpMode
from hisim.simulationparameters import SimulationParameters
from scripts.fit_heat_pump_defrost import Fit, duty_for_cop_ratio, fit, seasonal_share
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class Air:
    """The outdoor air states the tests use."""

    #: The standard rating point of the defrost target: 2 °C outdoor air at 84 % relative humidity and 101325 Pa.
    A2: ClassVar[DefrostAir] = DefrostAir(outdoor_temperature_in_celsius=2.0, relative_humidity_in_percent=84.0, pressure_in_pascal=101325.0)
    #: The humidity-ratio difference of :attr:`A2`, in kg/kg.
    A2_DIFFERENCE_IN_KG_PER_KG: ClassVar[float] = 0.0014186420233074123
    #: The frost conditions of :attr:`A2`.
    A2_FROST: ClassVar[FrostConditions] = FrostConditions(0.0014186420233074123, -6.949, 2.0)
    #: The coil heat of the 2 kg threshold of an 8 kW machine at A2, in J.
    A2_EVENT_COIL_HEAT_IN_JOULE: ClassVar[float] = 994551.1428571428
    #: The evaporator heat of an 8 kW machine at full load at A2 with the average frost derate, in W: 0.99 * 8000 W
    #: less 8000 W over the COP of 3.711.
    A2_FULL_LOAD_EVAPORATOR_HEAT_IN_WATT: ClassVar[float] = 5764.2
    #: The rated evaporator heat of an 8 kW machine, in W: 0.73 * 8000 W.
    RATED_EVAPORATOR_HEAT_IN_WATT: ClassVar[float] = 5840.0
    #: The A2 time fraction at the rated evaporator load.
    A2_TIME_FRACTION: ClassVar[float] = 0.0913977


class SteadyAir:
    """One air-source heat pump held at a constant weather and circuit state, stepped like the simulator does.

    Every input is a fake output with a fixed value, so a run of hours at A2 measures the machine's own COP with and
    without defrost. ``i_save_state`` runs before every step as the simulator does.
    """

    def __init__(
        self,
        *,
        seconds_per_timestep: int,
        relative_humidity_in_percent: float,
        outdoor_temperature_in_celsius: float = 2.0,
        brine: bool = False,
        heating_load_in_watt: float = 8000.0,
        part_load_ratio: float = 1.0,
        scop_pair: bool = False,
    ) -> None:
        """Build a machine sized to a heating load at the given resolution and weather, with a 30 °C return and a 35 °C set point."""
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump").resolve(
            SizingContext(heating_load_in_watt=heating_load_in_watt, heating_reference_temperature_in_celsius=-7.0)
        )
        config.heating_rod_rated_electrical_power_in_watt = heating_load_in_watt
        config.with_domestic_hot_water_preparation = False
        if scop_pair:
            config.standardized_scop_en14825_w35 = 4.5
            config.standardized_scop_en14825_w55 = 3.3
        if brine:
            config.group_id = 2
            config.fluid_primary_side = "brine"
            config.specific_heat_capacity_of_primary_fluid = 3800.0
            config.electrical_input_power_brine_pump_in_watt = 100.0
        self.heat_pump = MoreAdvancedHeatPumpHPLib(
            config=config,
            my_simulation_parameters=SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep),
        )
        started_track = OperatingTrack(HeatPumpMode.SPACE_HEATING, 600)
        self.heat_pump.state.control = started_track
        self.heat_pump.state.published = started_track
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
            MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: part_load_ratio,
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


class SteadyRun(NamedTuple):
    """The sums of a steady run, in kWh, and its defrost events."""

    heat_in_kilowatt_hour: float
    electricity_in_kilowatt_hour: float
    defrost_heat_in_kilowatt_hour: float
    defrost_events: int


def run_hours(
    hours: float,
    seconds_per_timestep: int,
    relative_humidity_in_percent: float,
    *,
    brine: bool = False,
    heating_load_in_watt: float = 8000.0,
    part_load_ratio: float = 1.0,
) -> SteadyRun:
    """Return the net heat, electricity, defrost heat and defrost events of a steady run."""
    steady = SteadyAir(
        seconds_per_timestep=seconds_per_timestep,
        relative_humidity_in_percent=relative_humidity_in_percent,
        brine=brine,
        heating_load_in_watt=heating_load_in_watt,
        part_load_ratio=part_load_ratio,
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
    return SteadyRun(heat_in_watt * factor, electricity_in_watt * factor, defrost_in_watt * factor, events)


def cop_multiplier(seconds_per_timestep: int, *, heating_load_in_watt: float = 8000.0, part_load_ratio: float = 1.0) -> float:
    """Return the COP of a steady day at A2/84 % over the COP of the same day in dry air, net heat over electricity."""
    dry = run_hours(24.0, seconds_per_timestep, 0.0, heating_load_in_watt=heating_load_in_watt, part_load_ratio=part_load_ratio)
    humid = run_hours(24.0, seconds_per_timestep, 84.0, heating_load_in_watt=heating_load_in_watt, part_load_ratio=part_load_ratio)
    return (humid.heat_in_kilowatt_hour / humid.electricity_in_kilowatt_hour) / (dry.heat_in_kilowatt_hour / dry.electricity_in_kilowatt_hour)


def a2_conditions(hot_water_return_temperature_in_celsius: float = 0.0) -> HeatPumpStepConditions:
    """Return the step conditions of an A2 space-heating step with a 30 °C return and a 35 °C set point."""
    return HeatPumpStepConditions(
        source_temperature_in_celsius=2.0,
        ambient_temperature_in_celsius=2.0,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=hot_water_return_temperature_in_celsius,
        space_heating_set_temperature_in_celsius=35.0,
        hot_water_supply_set_temperature_in_celsius=None,
        minimal_cooling_supply_temperature_in_celsius=18.0,
        space_heating_set_temperature_without_raise_in_celsius=35.0,
        hot_water_supply_set_temperature_without_raise_in_celsius=None,
        temperature_outside_in_celsius=2.0,
        relative_humidity_in_percent=84.0,
        pressure_in_pascal=101325.0,
    )


def humidity_ratio(*, relative_humidity_in_percent: float, temperature_in_celsius: float, pressure_in_pascal: float) -> float:
    """Return :meth:`AirSourceDefrost.humidity_ratio_in_kg_per_kg` of an air state, in kg/kg."""
    return AirSourceDefrost.humidity_ratio_in_kg_per_kg(
        relative_humidity_in_percent=relative_humidity_in_percent, temperature_in_celsius=temperature_in_celsius, pressure_in_pascal=pressure_in_pascal
    )


def eight_kilowatt() -> AirSourceDefrost:
    """Return the defrost model of an 8 kW machine, the size the constants were fitted on."""
    return AirSourceDefrost.for_rated_thermal_power(8000.0)


class TestThePsychrometrics:
    """The coil temperature, Magnus's saturation pressure, the humidity ratio, the dew point and their difference."""

    @pytest.mark.parametrize(
        ("outdoor_temperature_in_celsius", "expected_in_celsius"),
        [(2.0, -6.949), (0.0, -8.589), (8.589 / 0.82, 0.0)],
    )
    def test_the_coil_temperature_follows_energyplus_correlation(self, outdoor_temperature_in_celsius: float, expected_in_celsius: float) -> None:
        """A missing 0.82 slope or the wrong offset moves the whole frosting window."""
        assert AirSourceDefrost.coil_temperature_in_celsius(outdoor_temperature_in_celsius) == pytest.approx(expected_in_celsius, abs=1e-9)

    def test_magnus_saturation_the_humidity_ratio_and_the_dew_point_of_a2_air(self) -> None:
        """Catches a saturation pressure, a vapour-pressure ratio or a dew point that would put frost at the wrong humidity."""
        assert AirSourceDefrost.saturation_vapour_pressure_in_pascal(0.0) == pytest.approx(610.94, rel=1e-12)
        assert AirSourceDefrost.saturation_vapour_pressure_in_pascal(2.0) == pytest.approx(705.8, rel=1e-3)
        assert AirSourceDefrost.humidity_ratio_in_kg_per_kg(
            relative_humidity_in_percent=84.0, temperature_in_celsius=2.0, pressure_in_pascal=101325.0
        ) == pytest.approx(0.0036591, rel=1e-5)
        assert AirSourceDefrost.humidity_ratio_in_kg_per_kg(
            relative_humidity_in_percent=0.0, temperature_in_celsius=2.0, pressure_in_pascal=101325.0
        ) == 0.0
        assert AirSourceDefrost.dew_point_temperature_in_celsius(relative_humidity_in_percent=84.0, temperature_in_celsius=2.0) == pytest.approx(
            -0.41984, abs=1e-5
        )
        assert AirSourceDefrost.dew_point_temperature_in_celsius(relative_humidity_in_percent=100.0, temperature_in_celsius=2.0) == pytest.approx(
            2.0, abs=1e-9
        )

    @pytest.mark.parametrize(
        ("call", "message"),
        [
            (lambda: AirSourceDefrost.saturation_vapour_pressure_in_pascal(-243.04), "above -243.04"),
            (lambda: humidity_ratio(relative_humidity_in_percent=101.0, temperature_in_celsius=2.0, pressure_in_pascal=101325.0), "relative humidity"),
            (lambda: humidity_ratio(relative_humidity_in_percent=84.0, temperature_in_celsius=2.0, pressure_in_pascal=0.0), "station pressure is positive"),
            (lambda: humidity_ratio(relative_humidity_in_percent=100.0, temperature_in_celsius=99.0, pressure_in_pascal=50000.0), "reached the station pressure"),
            (lambda: AirSourceDefrost.dew_point_temperature_in_celsius(relative_humidity_in_percent=0.0, temperature_in_celsius=2.0), "dew point"),
            (lambda: AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(DefrostAir(2.0, -1.0, 101325.0)), "relative humidity"),
            (lambda: AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(DefrostAir(2.0, 101.0, 101325.0)), "relative humidity"),
        ],
        ids=[
            "below the Magnus pole",
            "humidity above 100 %",
            "pressure 0",
            "vapour at the station pressure",
            "dry dew point",
            "negative humidity",
            "difference above 100 %",
        ],
    )
    def test_impossible_air_is_refused(self, call: Callable[[], object], message: str) -> None:
        """A negative humidity read as dry air, or a humidity above 100 %, would hide a weather fault."""
        with pytest.raises(ValueError, match=message):
            call()

    def test_a2_air_frosts_by_its_humidity_ratio_difference(self) -> None:
        """The A2/84 % point's difference is the number the whole fit rests on."""
        assert AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(Air.A2) == pytest.approx(Air.A2_DIFFERENCE_IN_KG_PER_KG, rel=1e-12)
        assert AirSourceDefrost.frost_conditions(Air.A2) == pytest.approx(Air.A2_FROST)

    @pytest.mark.parametrize(
        "air",
        [
            DefrostAir(2.0, 0.0, 101325.0),  # dry air
            DefrostAir(5.0, 84.0, 101325.0),  # at the 5 °C window
            DefrostAir(12.0, 84.0, 101325.0),  # far above it
            DefrostAir(-5.0, 10.0, 101325.0),  # coil below 0 °C but above the dew point
        ],
        ids=["dry air", "at 5 °C", "at 12 °C", "coil above the dew point"],
    )
    def test_ice_does_not_grow_in_dry_air_or_where_the_coil_cannot_frost(self, air: DefrostAir) -> None:
        """A frost growth above 5 °C or in dry air would frost the machine all summer."""
        difference = AirSourceDefrost.humidity_ratio_difference_in_kg_per_kg(air)
        assert difference == 0.0
        assert AirSourceDefrost.ice_growth_in_kilogram(
            humidity_ratio_difference_in_kg_per_kg=difference, evaporator_heat_in_watt=6000.0, duration_in_seconds=60.0
        ) == 0.0


class TestTheSizeAndTheDerate:
    """The machine's size, its capacity and COP derate, and the average derate of a coarse step."""

    @pytest.mark.parametrize(
        ("rated_thermal_power_in_watt", "threshold_in_kilogram", "evaporator_heat_in_watt"),
        [(8000.0, 2.0, 5840.0), (4000.0, 1.0, 2920.0), (30000.0, 7.5, 21900.0)],
    )
    def test_the_threshold_and_the_evaporator_heat_scale_with_the_rated_power(
        self, rated_thermal_power_in_watt: float, threshold_in_kilogram: float, evaporator_heat_in_watt: float
    ) -> None:
        """Owner decision D1: 0.25 kg per kW, so the fitted 8 kW machine keeps its 2 kg."""
        model = AirSourceDefrost.for_rated_thermal_power(rated_thermal_power_in_watt)
        assert model.ice_mass_threshold_in_kilogram == pytest.approx(threshold_in_kilogram, rel=1e-12)
        assert model.rated_evaporator_heat_in_watt == pytest.approx(evaporator_heat_in_watt, rel=1e-12)

    @pytest.mark.parametrize("rated_thermal_power_in_watt", [0.0, -8000.0, math.nan, math.inf])
    def test_a_machine_without_a_positive_rated_power_is_refused(self, rated_thermal_power_in_watt: float) -> None:
        """A threshold of 0 kg would defrost on every step."""
        with pytest.raises(ValueError, match="rated thermal power above 0 W"):
            AirSourceDefrost.for_rated_thermal_power(rated_thermal_power_in_watt)

    @pytest.mark.parametrize(
        ("threshold", "evaporator_heat", "message"),
        [
            (0.0, 5840.0, "ice-mass threshold"),
            (math.nan, 5840.0, "ice-mass threshold"),
            (2.0, 0.0, "rated evaporator heat"),
            (2.0, math.inf, "rated evaporator heat"),
        ],
    )
    def test_direct_construction_refuses_non_positive_or_non_finite_parameters(
        self, threshold: float, evaporator_heat: float, message: str
    ) -> None:
        """Direct construction guards the same build-time invariants as for_rated_thermal_power."""
        with pytest.raises(ValueError, match=message):
            AirSourceDefrost(ice_mass_threshold_in_kilogram=threshold, rated_evaporator_heat_in_watt=evaporator_heat)

    @pytest.mark.parametrize(("ice_mass_in_kilogram", "expected"), [(0.0, 1.0), (0.5, 0.995), (2.0, 0.98), (4.0, 0.98)])
    def test_the_capacity_and_cop_fall_linearly_to_the_threshold(self, ice_mass_in_kilogram: float, expected: float) -> None:
        """2 % at the threshold, derived from the Keymark A2 dip of about 1 %; capped beyond it."""
        assert eight_kilowatt().capacity_and_cop_factor(ice_mass_in_kilogram) == pytest.approx(expected, abs=1e-12)

    def test_a_negative_ice_mass_is_refused_and_nan_propagates_to_post_run_ar_01(self) -> None:
        """Negative ice is refused immediately; NaN is not swallowed by the cap so AR-01 catches it after the run."""
        with pytest.raises(ValueError, match="mass of 0 kg or more"):
            eight_kilowatt().capacity_and_cop_factor(-0.1)
        assert math.isnan(eight_kilowatt().capacity_and_cop_factor(math.nan))

    def test_a_coarse_step_runs_at_the_average_derate_where_frost_grows(self) -> None:
        """The mean of a linear derate over a build-up from a clean coil is half its maximum."""
        assert AirSourceDefrost.average_frost_factor(Air.A2_DIFFERENCE_IN_KG_PER_KG) == pytest.approx(0.99, abs=1e-12)
        assert AirSourceDefrost.average_frost_factor(0.0) == 1.0
        with pytest.raises(ValueError, match="humidity-ratio difference is 0 or more"):
            AirSourceDefrost.average_frost_factor(-1e-6)


class TestTheDefrostLaws:
    """Ice growth, the time fraction, the melt heat and the reversed cycle's rates."""

    def test_ice_grows_with_the_difference_the_evaporator_heat_and_the_time(self) -> None:
        """0.00142 kg/kg, 5764 W and 60 s grow 0.0662 kg at the fitted coefficient; half the heat grows half the ice."""
        full = AirSourceDefrost.ice_growth_in_kilogram(
            humidity_ratio_difference_in_kg_per_kg=Air.A2_DIFFERENCE_IN_KG_PER_KG,
            evaporator_heat_in_watt=Air.A2_FULL_LOAD_EVAPORATOR_HEAT_IN_WATT,
            duration_in_seconds=60.0,
        )
        half = AirSourceDefrost.ice_growth_in_kilogram(
            humidity_ratio_difference_in_kg_per_kg=Air.A2_DIFFERENCE_IN_KG_PER_KG,
            evaporator_heat_in_watt=Air.A2_FULL_LOAD_EVAPORATOR_HEAT_IN_WATT / 2.0,
            duration_in_seconds=60.0,
        )
        assert full == pytest.approx(0.0661923, rel=1e-5)
        assert half == pytest.approx(full / 2.0, rel=1e-12)

    @pytest.mark.parametrize(
        ("difference", "evaporator_heat_in_watt", "duration_in_seconds"),
        [(-1e-6, 5840.0, 60.0), (1e-3, -1.0, 60.0), (1e-3, 5840.0, 0.0)],
    )
    def test_impossible_ice_growth_is_refused(self, difference: float, evaporator_heat_in_watt: float, duration_in_seconds: float) -> None:
        """A negative difference or heat would melt ice without heat; a step of 0 s has no growth."""
        with pytest.raises(ValueError, match="Ice growth needs"):
            AirSourceDefrost.ice_growth_in_kilogram(
                humidity_ratio_difference_in_kg_per_kg=difference, evaporator_heat_in_watt=evaporator_heat_in_watt, duration_in_seconds=duration_in_seconds
            )

    @pytest.mark.parametrize(
        ("difference_in_kg_per_kg", "outdoor_temperature_in_celsius", "load_ratio", "expected"),
        [
            (0.01446, 2.0, 1.0, 0.5115),
            (0.02892, 2.0, 0.5, 0.5115),
            (Air.A2_DIFFERENCE_IN_KG_PER_KG, 2.0, 1.0, Air.A2_TIME_FRACTION),
            (Air.A2_DIFFERENCE_IN_KG_PER_KG, 2.0, 0.5, 0.0478357),
            (Air.A2_DIFFERENCE_IN_KG_PER_KG, 2.0, 0.0, 0.0),
            (Air.A2_DIFFERENCE_IN_KG_PER_KG, 5.0, 1.0, 0.0),
            (Air.A2_DIFFERENCE_IN_KG_PER_KG, 8.0, 1.0, 0.0),
            (0.0, 2.0, 1.0, 0.0),
            (10.0, 2.0, 1.0, 1.0),
        ],
        ids=["dw at the constant", "the same dw L at half load", "A2", "A2 at half load", "no load", "at 5 °C", "above 5 °C", "no difference", "capped at 1"],
    )
    def test_the_energyplus_time_fraction_its_load_and_its_five_degree_window(
        self, difference_in_kg_per_kg: float, outdoor_temperature_in_celsius: float, load_ratio: float, expected: float
    ) -> None:
        """Catches the constant 0.917 derate, a missing scale or load, a fraction above 5 °C or above 1."""
        assert AirSourceDefrost.defrost_time_fraction(
            humidity_ratio_difference_in_kg_per_kg=difference_in_kg_per_kg,
            outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
            evaporator_load_ratio=load_ratio,
        ) == pytest.approx(expected, rel=1e-5)

    @pytest.mark.parametrize(("difference_in_kg_per_kg", "load_ratio"), [(-1e-6, 1.0), (1e-3, -0.1)])
    def test_a_negative_difference_or_load_has_no_time_fraction(self, difference_in_kg_per_kg: float, load_ratio: float) -> None:
        """A negative humidity-ratio difference or load is a fault upstream, not a frost-free hour."""
        with pytest.raises(ValueError, match="evaporator load ratio are 0 or more"):
            AirSourceDefrost.defrost_time_fraction(
                humidity_ratio_difference_in_kg_per_kg=difference_in_kg_per_kg, outdoor_temperature_in_celsius=2.0, evaporator_load_ratio=load_ratio
            )

    def test_the_melt_heat_is_latent_plus_sensible_over_the_efficiency(self) -> None:
        """2 kg at -6.949 °C: (333,500 + 2,100 * 6.949) * 2 / 0.7 J."""
        assert AirSourceDefrost.melt_heat_in_joule(ice_mass_in_kilogram=2.0, coil_temperature_in_celsius=-6.949) == pytest.approx(
            Air.A2_EVENT_COIL_HEAT_IN_JOULE, rel=1e-12
        )
        with pytest.raises(ValueError, match="ice mass is 0 kg or more"):
            AirSourceDefrost.melt_heat_in_joule(ice_mass_in_kilogram=-1.0, coil_temperature_in_celsius=-6.949)
        with pytest.raises(ValueError, match="coil below 0 °C"):
            AirSourceDefrost.melt_heat_in_joule(ice_mass_in_kilogram=1.0, coil_temperature_in_celsius=0.0)

    def test_the_reversed_cycle_runs_at_the_carnot_law_s_minimal_lift(self) -> None:
        """Heat flows downhill from the water to a 0 °C coil, so the law holds its 12 K lift: 0.451 * 273.15 / 16.45."""
        assert AirSourceDefrost.reverse_cycle_cop() == pytest.approx(0.451 * 273.15 / (12.0 + 4.45), rel=1e-12)
        assert AirSourceDefrost.reverse_cycle_cop() == pytest.approx(7.48879, rel=1e-6)
        assert AirSourceDefrost.reverse_cycle_cop() == pytest.approx(CarnotEfficiencyCop.cop(HeatSourceType.AIR, 35.0, 0.0), rel=1e-12)

    def test_a_defrost_s_rates_split_the_coil_heat_by_the_reversed_cycle_s_cop(self) -> None:
        """994.6 kJ over 180 s at a COP of 7.49: 4787 W from the water, 738 W of electricity, together the coil's heat."""
        heat_in_watt, electrical_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        assert heat_in_watt == pytest.approx(4787.477, rel=1e-6)
        assert electrical_in_watt == pytest.approx(737.807, rel=1e-6)
        assert (heat_in_watt + electrical_in_watt) * 180.0 == pytest.approx(Air.A2_EVENT_COIL_HEAT_IN_JOULE, rel=1e-12)
        with pytest.raises(ValueError, match="coil heat is 0 J or more"):
            AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=-1.0)


class TestTheFineStep:
    """The ice-mass state of steps up to the part-load threshold."""

    def test_half_of_a_180_s_event_in_a_360_s_step_draws_half_its_heat_and_ends_it(self) -> None:
        """The event's share of the step scales its rates; its end leaves a clean, idle coil."""
        heat_in_watt, electrical_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        state = DefrostState(2.0, 180.0, Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        next_state, contribution = eight_kilowatt().fine_step(state=state, frost=Air.A2_FROST, evaporator_heat_in_watt=0.0, duration_in_seconds=360.0)
        assert contribution == pytest.approx(DefrostContribution(0.5, 0.5, heat_in_watt / 2.0, electrical_in_watt / 2.0, 180.0, 0))
        assert next_state == DefrostState.idle()

    def test_a_60_s_step_of_an_event_draws_a_third_and_keeps_the_rest(self) -> None:
        """The state's docstring example: 60 s of a 180 s event draw 331.5 kJ and leave 120 s."""
        next_state, contribution = eight_kilowatt().fine_step(
            state=DefrostState(2.0, 180.0, Air.A2_EVENT_COIL_HEAT_IN_JOULE), frost=Air.A2_FROST, evaporator_heat_in_watt=5764.2, duration_in_seconds=60.0
        )
        assert (contribution.heat_drawn_from_circuit_in_watt + contribution.electrical_power_in_watt) * 60.0 == pytest.approx(331517.05, rel=1e-6)
        assert next_state == (2.0, 120.0, Air.A2_EVENT_COIL_HEAT_IN_JOULE)

    def test_ice_grows_below_the_threshold_and_the_crossing_step_starts_an_event_for_all_of_it(self) -> None:
        """The 31st 60 s step at A2 crosses 2 kg; the event melts the whole overshooting mass."""
        model = eight_kilowatt()
        state = DefrostState.idle()
        for step in range(30):
            state, contribution = model.fine_step(
                state=state, frost=Air.A2_FROST, evaporator_heat_in_watt=Air.A2_FULL_LOAD_EVAPORATOR_HEAT_IN_WATT, duration_in_seconds=60.0
            )
            assert contribution == DefrostContribution.none(), step
        assert state.ice_mass_in_kilogram == pytest.approx(30 * 0.0661923, rel=1e-5)
        state, contribution = model.fine_step(
            state=state, frost=Air.A2_FROST, evaporator_heat_in_watt=Air.A2_FULL_LOAD_EVAPORATOR_HEAT_IN_WATT, duration_in_seconds=60.0
        )
        assert contribution.events == 1 and contribution.share_of_step == 0.0
        assert state.ice_mass_in_kilogram == pytest.approx(31 * 0.0661923, rel=1e-5)
        assert state.remaining_defrost_time_in_seconds == 180.0
        assert state.event_coil_heat_in_joule == pytest.approx(Air.A2_EVENT_COIL_HEAT_IN_JOULE * 31 * 0.0661923 / 2.0, rel=1e-5)

    def test_a_step_without_frost_keeps_the_same_state(self) -> None:
        """No allocation and no change where the air cannot frost the coil."""
        state = DefrostState(0.7)
        next_state, contribution = eight_kilowatt().fine_step(
            state=state, frost=FrostConditions(0.0, -6.949, 2.0), evaporator_heat_in_watt=5764.2, duration_in_seconds=60.0
        )
        assert next_state is state
        assert contribution == DefrostContribution.none()

    def test_a_step_without_length_is_refused(self) -> None:
        """A fine step of 0 s has no share of an event."""
        with pytest.raises(ValueError, match="positive length"):
            eight_kilowatt().fine_step(state=DefrostState.idle(), frost=Air.A2_FROST, evaporator_heat_in_watt=5764.2, duration_in_seconds=0.0)

    @pytest.mark.parametrize(
        ("state", "outdoor_temperature_in_celsius", "running", "expected"),
        [
            (DefrostState(1.2), 6.0, True, DefrostState.idle()),
            (DefrostState(1.2), 5.0, True, DefrostState.idle()),
            (DefrostState(1.2), 2.0, True, DefrostState(1.2)),
            (DefrostState(2.1, 120.0, 1e6), 6.0, True, DefrostState(2.1, 120.0, 1e6)),
            (DefrostState(2.1, 120.0, 1e6), 6.0, False, DefrostState.idle()),
            (DefrostState(2.1, 120.0, 1e6), 2.0, False, DefrostState(2.1, 120.0, 1e6)),
            (DefrostState.idle(), 6.0, True, DefrostState.idle()),
        ],
        ids=[
            "above 5 °C",
            "at 5 °C",
            "in the frost window",
            "a running event",
            "a paused event while off above 5 °C",
            "a paused event while off below 5 °C",
            "a clean coil",
        ],
    )
    def test_the_air_clears_the_coil_at_and_above_five_degrees(
        self, state: DefrostState, outdoor_temperature_in_celsius: float, running: bool, expected: DefrostState
    ) -> None:
        """Without it the last frosty step's ice or a paused defrost would stay on the coil all summer."""
        melted = AirSourceDefrost.passively_melted(state, outdoor_temperature_in_celsius, running=running)
        assert melted == expected
        if expected == state:
            assert melted is state


class TestTheCoarseStep:
    """The EnergyPlus time fraction of steps above the part-load threshold."""

    @pytest.mark.parametrize(("running_share", "expected_share"), [(1.0, 0.0913977), (0.4, 0.0365591), (0.0, 0.0)])
    def test_the_fraction_is_a_share_of_the_running_time(self, running_share: float, expected_share: float) -> None:
        """At running share r the cycle runs f r of the step and the heating keeps 1 - f of its heat (spec §3.3)."""
        heat_in_watt, electrical_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        contribution = eight_kilowatt().coarse_step(
            frost=Air.A2_FROST,
            evaporator_heat_in_watt=running_share * Air.RATED_EVAPORATOR_HEAT_IN_WATT,
            running_share=running_share,
            duration_in_seconds=900.0,
        )
        assert contribution.share_of_step == pytest.approx(expected_share, rel=1e-4)
        assert contribution.share_of_running_time == pytest.approx(Air.A2_TIME_FRACTION if running_share > 0.0 else 0.0, rel=1e-4)
        assert contribution.heat_drawn_from_circuit_in_watt == pytest.approx(expected_share * heat_in_watt, rel=1e-4)
        assert contribution.electrical_power_in_watt == pytest.approx(expected_share * electrical_in_watt, rel=1e-4)
        assert contribution.duration_in_seconds == pytest.approx(expected_share * 900.0, rel=1e-4)
        assert contribution.events == 0

    def test_the_coarse_heat_scales_with_the_machine(self) -> None:
        """A 30 kW machine draws 3.75 times the heat of an 8 kW one in the same weather (owner decision D1)."""
        small = eight_kilowatt().coarse_step(frost=Air.A2_FROST, evaporator_heat_in_watt=5840.0, running_share=1.0, duration_in_seconds=900.0)
        large = AirSourceDefrost.for_rated_thermal_power(30000.0).coarse_step(
            frost=Air.A2_FROST, evaporator_heat_in_watt=21900.0, running_share=1.0, duration_in_seconds=900.0
        )
        assert large.heat_drawn_from_circuit_in_watt == pytest.approx(3.75 * small.heat_drawn_from_circuit_in_watt, rel=1e-12)
        assert large.share_of_step == small.share_of_step

    @pytest.mark.parametrize(
        ("running_share", "duration_in_seconds", "message"),
        [(1.1, 900.0, "running share"), (-0.1, 900.0, "running share"), (1.0, 0.0, "positive length")],
    )
    def test_impossible_arguments_are_refused(self, running_share: float, duration_in_seconds: float, message: str) -> None:
        """A share outside 0 to 1 or a step of 0 s cannot be averaged."""
        with pytest.raises(ValueError, match=message):
            eight_kilowatt().coarse_step(
                frost=Air.A2_FROST, evaporator_heat_in_watt=5840.0, running_share=running_share, duration_in_seconds=duration_in_seconds
            )


class TestTheBlendedOperation:
    """A step with its defrost share blended into the circuits, the powers and the outlets."""

    @staticmethod
    def hot_water_operation() -> HeatPumpOperation:
        """A hot-water step of 6,000 W at a COP of 3 and 0.3 kg/s from a 45 °C return; the space-heating circuit idles."""
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=0.0,
            thermal_power_hot_water_in_watt=6000.0,
            electrical_power_space_heating_in_watt=0.0,
            electrical_power_hot_water_in_watt=2000.0,
            electrical_power_cooling_in_watt=0.0,
            electrical_power_brine_pump_in_watt=0.0,
            electrical_power_heating_rod_in_watt=0.0,
            cop=3.0,
            eer=4.2,
            outlet_temperature_space_heating_in_celsius=30.0,
            outlet_temperature_hot_water_in_celsius=45.0 + 6000.0 / (0.3 * 4180.0),
            mass_flow_space_heating_in_kg_per_second=0.0,
            mass_flow_hot_water_in_kg_per_second=0.3,
            cools=False,
            defrost_heat_to_ambient_in_watt=0.0,
        )

    def test_a_whole_step_of_defrost_draws_from_the_space_heating_water_and_books_no_cooling(self) -> None:
        """The loop books what its water carries; the electricity is space heating's; the parts and the fourth port close."""
        heat_in_watt, electrical_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        operation = operation_with_defrost(
            operation=HeatPumpOperation.idle(a2_conditions()),
            contribution=DefrostContribution(1.0, 1.0, heat_in_watt, electrical_in_watt, 60.0, 0),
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
        assert operation.outlet_temperature_space_heating_in_celsius == pytest.approx(30.0 - 3.4395, abs=1e-4)
        assert operation.electrical_power_space_heating_in_watt == pytest.approx(electrical_in_watt)
        assert operation.electrical_power_cooling_in_watt == 0.0
        assert operation.cop == 0.0
        assert operation.eer == 0.0
        assert operation.cools is False
        assert operation.defrost_heat_to_ambient_in_watt == pytest.approx(heat_in_watt + electrical_in_watt)
        assert (operation.heat_from_ambient_in_watt, operation.heat_to_ambient_in_watt, operation.electricity_lost_in_watt) == (0.0, 0.0, 0.0)
        assert operation.thermal_power_from_environment_in_watt == pytest.approx(0.0, abs=1e-9)

    def test_a_defrost_during_a_hot_water_charge_books_its_electricity_where_its_heat_leaves(self) -> None:
        """Decision 3 (D2): the melt heat comes from the space-heating water, so its electricity is space heating's."""
        heat_in_watt, electrical_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        third = 1.0 / 3.0
        operation = operation_with_defrost(
            operation=self.hot_water_operation(),
            contribution=DefrostContribution(third, third, third * heat_in_watt, third * electrical_in_watt, 20.0, 0),
            nominal_mass_flow_in_kg_per_second=0.333,
            space_heating_return_temperature_in_celsius=30.0,
            hot_water_return_temperature_in_celsius=45.0,
        )
        assert operation.thermal_power_hot_water_in_watt == pytest.approx(4000.0)
        assert operation.electrical_power_hot_water_in_watt == pytest.approx(2000.0 * 2.0 / 3.0)
        assert operation.mass_flow_hot_water_in_kg_per_second == pytest.approx(0.2)
        assert operation.outlet_temperature_hot_water_in_celsius == pytest.approx(45.0 + 6000.0 / (0.3 * 4180.0))
        assert operation.thermal_power_space_heating_in_watt == pytest.approx(-third * heat_in_watt)
        assert operation.electrical_power_space_heating_in_watt == pytest.approx(third * electrical_in_watt)
        assert operation.mass_flow_space_heating_in_kg_per_second == pytest.approx(0.111)
        assert operation.eer == 4.2
        assert operation.cop == pytest.approx((4000.0 - third * heat_in_watt) / (4000.0 / 3.0 + third * electrical_in_watt))
        assert operation.heat_from_ambient_in_watt == pytest.approx(4000.0 - 4000.0 / 3.0)
        assert operation.heat_from_ambient_in_watt - operation.heat_to_ambient_in_watt - operation.electricity_lost_in_watt == pytest.approx(
            operation.thermal_power_from_environment_in_watt
        )

    def test_a_coarse_part_load_step_keeps_one_minus_the_time_fraction_of_its_heat(self) -> None:
        """At r = 0.4 the heating part is r (1 - f), not r (1 - f r) (spec §3.3)."""
        contribution = eight_kilowatt().coarse_step(
            frost=Air.A2_FROST, evaporator_heat_in_watt=0.4 * Air.RATED_EVAPORATOR_HEAT_IN_WATT, running_share=0.4, duration_in_seconds=900.0
        )
        operation = operation_with_defrost(
            operation=self.hot_water_operation(),
            contribution=contribution,
            nominal_mass_flow_in_kg_per_second=0.333,
            space_heating_return_temperature_in_celsius=30.0,
            hot_water_return_temperature_in_celsius=45.0,
        )
        assert operation.thermal_power_hot_water_in_watt == pytest.approx(6000.0 * (1.0 - Air.A2_TIME_FRACTION), rel=1e-5)

    @pytest.mark.parametrize(
        ("contribution", "nominal_mass_flow_in_kg_per_second", "message"),
        [
            (DefrostContribution(1.5, 1.0, 0.0, 0.0, 0.0, 0), 0.333, "lie from 0 to 1"),
            (DefrostContribution(0.5, -0.1, 0.0, 0.0, 0.0, 0), 0.333, "lie from 0 to 1"),
            (DefrostContribution(0.5, 0.5, 0.0, 0.0, 0.0, 0), 0.0, "nominal flow above 0"),
        ],
    )
    def test_impossible_shares_or_flows_are_refused(
        self, contribution: DefrostContribution, nominal_mass_flow_in_kg_per_second: float, message: str
    ) -> None:
        """A share outside 0 to 1 or no flow cannot carry a defrost's heat."""
        with pytest.raises(ValueError, match=message):
            operation_with_defrost(
                operation=self.hot_water_operation(),
                contribution=contribution,
                nominal_mass_flow_in_kg_per_second=nominal_mass_flow_in_kg_per_second,
                space_heating_return_temperature_in_celsius=30.0,
                hot_water_return_temperature_in_celsius=45.0,
            )


class TestTheFit:
    """The calibration constants are what the fit script gives."""

    def test_the_constants_in_the_code_are_the_fit_s(self) -> None:
        """One target in one place: the script's fit to 0.90 with the average derate gives the two class constants."""
        fitted = fit()
        assert Fit.TARGET_COP_MULTIPLIER == 0.90
        assert fitted.defrost_time_fraction_scale == pytest.approx(AirSourceDefrost.DEFROST_TIME_FRACTION_SCALE, rel=1e-4)
        assert fitted.ice_growth_coefficient_in_kilogram_per_joule == pytest.approx(
            AirSourceDefrost.ICE_GROWTH_COEFFICIENT_IN_KILOGRAM_PER_JOULE, rel=1e-4
        )
        assert fitted.duty == pytest.approx(0.090320, rel=1e-4)

    def test_the_duty_for_a_cop_ratio_closes_the_a2_balance(self) -> None:
        """At the duty, net heat over electricity is 0.90 of the defrost-free COP; a target at the frost factor is refused."""
        duty = duty_for_cop_ratio(
            thermal_power_in_watt=8000.0, cop=3.711, defrost_heat_in_watt=4787.5, defrost_electrical_power_in_watt=737.8, frost_factor=0.99, target=0.90
        )
        net_heat = (1.0 - duty) * 0.99 * 8000.0 - duty * 4787.5
        electricity = (1.0 - duty) * 8000.0 / 3.711 + duty * 737.8
        assert net_heat / electricity / 3.711 == pytest.approx(0.90, rel=1e-12)
        with pytest.raises(ValueError, match="frost factor above it"):
            duty_for_cop_ratio(
                thermal_power_in_watt=8000.0, cop=3.711, defrost_heat_in_watt=4787.5, defrost_electrical_power_in_watt=737.8, frost_factor=0.9, target=0.9
            )

    def test_the_seasonal_estimate_adds_watts_to_watts(self) -> None:
        """Both sums weigh a power in W; the shipped script added a bare weight in frost-free hours (5.02 % instead of 2.57 %)."""
        assert seasonal_share() == pytest.approx(2.96, abs=0.01)


class TestTheMachine:
    """The heat pump stepped at A2, at both step lengths and three sizes."""

    #: The SCOP calibration factors of the 8 kW air/water machine rated W35 4.5 / W55 3.3, by rating application.
    SCOP_CALIBRATION: ClassVar[ScopCalibration] = ScopCalibration(factor_at_w35_anchor=1.0145729, factor_at_w55_anchor=0.9848219)

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_a2_defrosting_keeps_ninety_percent_of_the_defrost_free_cop(self, seconds_per_timestep: int) -> None:
        """Both modes land on 0.90 of the dry-air COP at A2/84 % over a steady day, net heat over electricity (D5)."""
        assert cop_multiplier(seconds_per_timestep) == pytest.approx(0.90, abs=0.003)
        humid = run_hours(24.0, seconds_per_timestep, 84.0)
        assert (humid.defrost_events > 0) is (seconds_per_timestep == 60)
        assert 100.0 * humid.defrost_heat_in_kilowatt_hour / humid.heat_in_kilowatt_hour == pytest.approx(6.33, abs=0.06)

    @pytest.mark.parametrize("heating_load_in_watt", [4000.0, 8000.0, 30000.0])
    def test_the_two_step_lengths_agree_at_every_size(self, heating_load_in_watt: float) -> None:
        """D1: the relative defrost cost of a 4, 8 and 30 kW machine agrees within the 1 % step-length rule."""
        fine = cop_multiplier(60, heating_load_in_watt=heating_load_in_watt)
        coarse = cop_multiplier(900, heating_load_in_watt=heating_load_in_watt)
        assert coarse == pytest.approx(fine, rel=0.01)

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_half_the_load_collects_half_the_frost_per_hour(self, seconds_per_timestep: int) -> None:
        """Owner decision of 2026-12-15: ice grows with the evaporator heat the machine draws, so half the load frosts half as fast.

        At 60 s the ice of one step at ratio 0.5 is half the ice at ratio 1. At 900 s the defrost time of the step is,
        within 5 %: the machine modulates down and runs the whole step at half the evaporator load.
        """
        frost: Dict[float, float] = {}
        for ratio in (1.0, 0.5):
            steady = SteadyAir(seconds_per_timestep=seconds_per_timestep, relative_humidity_in_percent=84.0, part_load_ratio=ratio)
            outputs = steady.step()
            frost[ratio] = steady.heat_pump.state.defrost.ice_mass_in_kilogram if seconds_per_timestep == 60 else outputs[
                MoreAdvancedHeatPumpHPLib.DefrostTimeInSeconds
            ]
        assert frost[1.0] > 0.0
        assert frost[0.5] == pytest.approx(frost[1.0] / 2.0, rel=1e-9 if seconds_per_timestep == 60 else 0.05)

    def test_inverter_modulation_at_full_running_share_reduces_coarse_defrost_fraction(self) -> None:
        """Inverter modulation at running_share=1 lowers evaporator_load_ratio and cuts coarse defrost time."""
        full = SteadyAir(seconds_per_timestep=900, relative_humidity_in_percent=84.0, part_load_ratio=1.0)
        modulated = SteadyAir(seconds_per_timestep=900, relative_humidity_in_percent=84.0, part_load_ratio=1.0)
        modulated.values[MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH] = 32.5
        modulated.values[MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius] = 32.5
        modulated.publish_values()
        full_outputs = full.step()
        modulated_outputs = modulated.step()
        full_time = full_outputs[MoreAdvancedHeatPumpHPLib.DefrostTimeInSeconds]
        modulated_time = modulated_outputs[MoreAdvancedHeatPumpHPLib.DefrostTimeInSeconds]
        assert full_time > 0.0
        assert 0.4 * full_time < modulated_time < 0.6 * full_time

    @pytest.mark.parametrize("part_load_ratio", [0.5, 0.25])
    def test_the_two_step_lengths_agree_at_part_load(self, part_load_ratio: float) -> None:
        """The 1 % step-length rule holds at part load too: the relative defrost cost of 60 s and 900 s agree."""
        fine = cop_multiplier(60, part_load_ratio=part_load_ratio)
        coarse = cop_multiplier(900, part_load_ratio=part_load_ratio)
        assert coarse == pytest.approx(fine, rel=0.01)

    @pytest.mark.parametrize("part_load_ratio", [1.0, 0.5, 0.25])
    def test_the_two_step_lengths_lose_the_same_share_of_their_heat_to_defrosting(self, part_load_ratio: float) -> None:
        """At 60 s and 900 s the heat before the defrost's own draw is the same share of the dry run's: 0.910, 0.953, 0.976.

        Catches a 900 s defrost that takes a machine modulating down for one that runs at full output in part of the step:
        it would lose 9 % of the heat at every ratio.
        """
        gross_shares = []
        for seconds_per_timestep in (60, 900):
            dry = run_hours(72.0, seconds_per_timestep, 0.0, part_load_ratio=part_load_ratio)
            humid = run_hours(72.0, seconds_per_timestep, 84.0, part_load_ratio=part_load_ratio)
            gross_shares.append((humid.heat_in_kilowatt_hour + humid.defrost_heat_in_kilowatt_hour) / dry.heat_in_kilowatt_hour)
        assert gross_shares[1] == pytest.approx(gross_shares[0], abs=0.002)

    def test_the_ice_mass_is_saved_and_restored_with_the_component_state(self) -> None:
        """An unrestored ice mass makes a converged step grow ice on every pass and defrost far too often."""
        steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
        steady.heat_pump.state.defrost = DefrostState(ice_mass_in_kilogram=0.7)
        steady.heat_pump.state.defrost_events = 3
        steady.heat_pump.state.defrost_time_in_seconds = 540.0
        copy = steady.heat_pump.state.self_copy()
        assert (copy.defrost, copy.defrost_events, copy.defrost_time_in_seconds) == (DefrostState(0.7), 3, 540.0)
        steady.heat_pump.i_save_state()
        steady.heat_pump.i_simulate(timestep=0, stsv=steady.stsv, force_convergence=False)
        assert steady.heat_pump.state.defrost.ice_mass_in_kilogram > 0.7
        steady.heat_pump.i_restore_state()
        assert steady.heat_pump.state.defrost == DefrostState(0.7)
        # A restored state followed by a dry step gives the same outputs as a fresh machine with the same saved state.
        expected = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=0.0)
        expected.heat_pump.state.defrost = DefrostState(ice_mass_in_kilogram=0.7)
        expected.heat_pump.state.defrost_events = 3
        expected.heat_pump.state.defrost_time_in_seconds = 540.0
        steady.values[MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent] = 0.0
        steady.publish_values()
        steady.heat_pump.i_save_state()
        steady.heat_pump.i_simulate(timestep=0, stsv=steady.stsv, force_convergence=False)
        restored = {output.field_name: steady.stsv.values[output.global_index] for output in steady.heat_pump.outputs}
        assert restored == expected.step()

    def test_a_warm_step_clears_the_coil_and_its_derate(self) -> None:
        """V5: 1.5 kg of ice at 6 °C outdoor melt, so the step heats at the clean coil's COP."""
        frosted = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0, outdoor_temperature_in_celsius=6.0)
        frosted.heat_pump.state.defrost = DefrostState(1.5)
        clean = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0, outdoor_temperature_in_celsius=6.0)
        assert frosted.step() == clean.step()
        assert frosted.heat_pump.state.defrost == DefrostState.idle()

    def test_an_off_machine_keeps_its_ice_in_the_frost_window(self) -> None:
        """An off machine neither grows ice nor advances an event; its coil stays as it was below 5 °C."""
        steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
        steady.values[MoreAdvancedHeatPumpHPLib.OnOffSwitchSH] = 0.0
        steady.publish_values()
        steady.heat_pump.state.control = OperatingTrack(HeatPumpMode.OFF, 3600)
        steady.heat_pump.state.published = OperatingTrack.idle()
        steady.heat_pump.state.defrost = DefrostState(1.2, 60.0, 5e5)
        outputs = steady.step()
        assert outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt] == 0.0
        assert steady.heat_pump.state.defrost == DefrostState(1.2, 60.0, 5e5)

    def test_an_off_machine_clears_a_paused_defrost_above_five_degrees(self) -> None:
        """A paused fine-step defrost melts passively once the idle machine sees outdoor air at or above 5 °C."""
        steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0, outdoor_temperature_in_celsius=6.0)
        steady.values[MoreAdvancedHeatPumpHPLib.OnOffSwitchSH] = 0.0
        steady.publish_values()
        steady.heat_pump.state.control = OperatingTrack(HeatPumpMode.OFF, 3600)
        steady.heat_pump.state.published = OperatingTrack.idle()
        steady.heat_pump.state.defrost = DefrostState(2.1, 180.0, Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        outputs = steady.step()
        assert outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt] == 0.0
        assert steady.heat_pump.state.defrost == DefrostState.idle()

    def test_a_defrost_event_counts_as_running_time_and_not_as_a_start(self) -> None:
        """The reverse cycle keeps the compressor on: TimeOnHeating grows and the start counter does not."""
        steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
        previous_time_on: float = steady.heat_pump.state.published.time_on_heating_in_seconds
        counters = []
        defrost_steps = 0
        for step in range(40 * 30):
            outputs = steady.step()
            assert outputs[MoreAdvancedHeatPumpHPLib.TimeOnHeating] == previous_time_on + 60, step
            previous_time_on = outputs[MoreAdvancedHeatPumpHPLib.TimeOnHeating]
            counters.append(outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff])
            defrost_steps += outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt] > 0.0
            assert outputs[MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling] == 0.0, step
            assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling] == 0.0, step
        assert defrost_steps > 0
        assert set(counters) == {0.0}

    def test_a_defrost_step_does_not_book_start_up_excess_or_exceed_full_load(self) -> None:
        """A reverse-cycle defrost is no start: even during an active start-up phase it books 0 excess and stays below full load."""
        steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
        steady.heat_pump.state.defrost = DefrostState(2.0, 180.0, Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        steady.heat_pump.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, 60)
        _, defrost_electricity_in_watt = AirSourceDefrost.defrost_rates_in_watt(coil_heat_in_joule=Air.A2_EVENT_COIL_HEAT_IN_JOULE)
        outputs = steady.step()
        full_load_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(defrost_electricity_in_watt, rel=1e-9)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] <= full_load_in_watt
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 0.0

    def test_a_start_up_beside_a_defrost_draws_the_commanded_power_for_the_rest_of_the_step(self) -> None:
        """The last 20 s of a defrost leave 40 s of heating, which cost the same in the second minute of a run as a day later."""
        hp, outputs = MoreAdvancedHeatPumpHPLib, []
        for heated_in_seconds in (60, 86400):
            steady = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0)
            steady.heat_pump.state.defrost = DefrostState(2.0, 20.0, Air.A2_EVENT_COIL_HEAT_IN_JOULE)
            steady.heat_pump.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, heated_in_seconds)
            outputs.append(steady.step())
        assert outputs[0][hp.ElectricalInputPowerSH] == pytest.approx(outputs[1][hp.ElectricalInputPowerSH], rel=1e-9)
        assert outputs[0][hp.ElectricalInputPowerStartUpLoss] > 0.0 == outputs[1][hp.ElectricalInputPowerStartUpLoss]

    def test_a_brine_machine_never_defrosts_and_its_answers_are_bit_identical(self) -> None:
        """Humid air must not change a brine machine's result by one bit."""
        dry = run_hours(1.0, 60, 0.0, brine=True)
        humid = run_hours(1.0, 60, 84.0, brine=True)
        assert dry == humid
        assert humid.defrost_heat_in_kilowatt_hour == 0.0 and humid.defrost_events == 0

    def test_the_scop_calibration_is_defrost_free(self) -> None:
        """The rating and its calibration come from the defrost-free machine, whatever the weather later does."""
        dry = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=0.0, scop_pair=True)
        humid = SteadyAir(seconds_per_timestep=60, relative_humidity_in_percent=84.0, scop_pair=True)
        calibration = dry.heat_pump.scop_calibration
        assert dataclasses.asdict(calibration) == pytest.approx(dataclasses.asdict(self.SCOP_CALIBRATION), rel=1e-6)
        assert humid.heat_pump.scop_calibration == calibration
        humid.step()
        assert humid.heat_pump.scop_calibration == calibration


class TestTheKpis:
    """The defrost KPIs and the net heat of the heating KPIs, from a hand-built frame."""

    @staticmethod
    def kpis(*, seconds_per_timestep: int, brine: bool, frame: Dict[str, List[float]]) -> Dict[str, float]:
        """Return the heat pump's KPI values by name over a frame of its outputs."""
        steady = SteadyAir(seconds_per_timestep=seconds_per_timestep, relative_humidity_in_percent=0.0, brine=brine)
        heat_pump = steady.heat_pump
        outputs = [output for output in heat_pump.outputs if output.field_name in frame]
        results = pd.DataFrame({output.field_name: frame[output.field_name] for output in outputs})
        return {entry.name: entry.value for entry in heat_pump.get_component_kpi_entries(all_outputs=outputs, postprocessing_results=results)}

    FRAME: ClassVar[Dict[str, List[float]]] = {
        MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState: [1.0, 1.0, 1.0, -1.0],
        MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH: [4000.0, -2000.0, 6000.0, -3000.0],
        MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling: [0.0, 0.0, 0.0, 3000.0],
        MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh: [1.0, 1.0, 1.0, 1.0],
        MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH: [1000.0, 400.0, 1600.0, 0.0],
        MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling: [0.0, 0.0, 0.0, 1000.0],
        MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt: [0.0, 2000.0, 400.0, 0.0],
        MoreAdvancedHeatPumpHPLib.DefrostEvents: [0.0, 1.0, 1.0, 1.0],
        MoreAdvancedHeatPumpHPLib.DefrostTimeInSeconds: [0.0, 900.0, 1080.0, 1080.0],
    }

    @pytest.mark.parametrize(
        ("seconds_per_timestep", "count_kpi", "count"),
        [(60, MoreAdvancedHeatPumpHPLib.NUMBER_OF_DEFROSTS_KPI, 1), (900, MoreAdvancedHeatPumpHPLib.DEFROST_TIME_KPI, 0.3)],
    )
    def test_an_air_machine_reports_its_defrost_and_its_net_heat(self, seconds_per_timestep: int, count_kpi: str, count: float) -> None:
        """D3: the heating KPIs and the SPF count the heat net of the defrost draw, and a defrost is no cooling."""
        hours = seconds_per_timestep / 3600.0
        values = self.kpis(seconds_per_timestep=seconds_per_timestep, brine=False, frame=self.FRAME)
        assert values["Heating output energy of SH heat pump"] == pytest.approx(8.0 * hours)
        assert values["Cooling output energy of SH heat pump"] == pytest.approx(3.0 * hours)
        assert values["Seasonal performance factor of SH heat pump"] == pytest.approx(8.0 / 3.0)
        assert values["Seasonal energy efficiency ratio of SH heat pump"] == pytest.approx(3.0)
        assert values[MoreAdvancedHeatPumpHPLib.DEFROST_HEAT_KPI] == pytest.approx(2.4 * hours)
        assert values[MoreAdvancedHeatPumpHPLib.DEFROST_SHARE_OF_HEAT_KPI] == pytest.approx(30.0)
        assert values[count_kpi] == pytest.approx(count)

    def test_a_brine_machine_reports_no_defrost(self) -> None:
        """The defrost KPIs are absent for a source that cannot frost."""
        values = self.kpis(seconds_per_timestep=60, brine=True, frame=self.FRAME)
        assert MoreAdvancedHeatPumpHPLib.DEFROST_HEAT_KPI not in values
        assert MoreAdvancedHeatPumpHPLib.NUMBER_OF_DEFROSTS_KPI not in values

    def test_the_mode_decides_heating_and_cooling_never_the_sign(self) -> None:
        """A defrost step's negative heat in a heating mode is subtracted from the heating."""
        heating, cooling = MoreAdvancedHeatPumpHPLib.space_heating_and_cooling_energies_in_kilowatt_hour(
            space_heating_thermal_power_in_watt=np.array([4000.0, -2000.0, -3000.0, 0.0]),
            on_off_state=np.array([1.0, 2.0, -1.0, 0.0]),
            cooling_power_drawn_in_watt=np.array([0.0, 0.0, 3000.0, 0.0]),
            seconds_per_timestep=900.0,
        )
        assert (heating, cooling) == pytest.approx((0.5, 0.75))
        _, no_cooling = MoreAdvancedHeatPumpHPLib.space_heating_and_cooling_energies_in_kilowatt_hour(
            space_heating_thermal_power_in_watt=np.array([4000.0, -2000.0]), on_off_state=np.array([1.0, 1.0]),
            cooling_power_drawn_in_watt=np.zeros(2), seconds_per_timestep=900.0,
        )
        assert no_cooling == 0.0 and math.copysign(1.0, no_cooling) == 1.0, "a machine that never cools reports +0, not -0"
        with pytest.raises(ValueError, match="mode of every step"):
            MoreAdvancedHeatPumpHPLib.space_heating_and_cooling_energies_in_kilowatt_hour(
                space_heating_thermal_power_in_watt=np.array([1.0, 2.0]), on_off_state=np.array([1.0]),
                cooling_power_drawn_in_watt=np.zeros(2), seconds_per_timestep=60.0,
            )
        with pytest.raises(ValueError, match="1 values of the heat drawn for cooling"):
            MoreAdvancedHeatPumpHPLib.space_heating_and_cooling_energies_in_kilowatt_hour(
                space_heating_thermal_power_in_watt=np.array([1.0, 2.0]), on_off_state=np.array([1.0, 1.0]),
                cooling_power_drawn_in_watt=np.zeros(1), seconds_per_timestep=60.0,
            )
