"""The heating curve: the supply temperature it sets, the three-day past heating season, and its sourced heating limit."""

import datetime
import math
from typing import ClassVar, List, Tuple

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components import building
from hisim.components.heating_curve import HeatingCurveController, HeatingCurveControllerConfig
from hisim.components.weather import Weather, WeatherConfig
from hisim.components.weather.calculation import calculate_previous_three_days_average_outside_temperature
from hisim.config import ComponentID, SizingContext
from hisim.loadtypes import HeatDistributionSystemType
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.emitters import EmitterDesign
from tests import functions_for_testing as fft


@pytest.mark.base
@pytest.mark.parametrize(
    ("emitter", "outside_temperature_in_celsius", "raise_in_kelvin", "expected_supply_temperature_in_celsius"),
    [
        (HeatDistributionSystemType.FLOORHEATING, -7.0, 0.0, 35.0),  # the design day: the emitter's design supply
        (HeatDistributionSystemType.FLOORHEATING, 5.0, 0.0, 28.79073817878373),
        (HeatDistributionSystemType.FLOORHEATING, 20.0, 0.0, 20.0),  # no load: the room set temperature
        (HeatDistributionSystemType.FLOORHEATING, 25.0, 0.0, 20.0),  # cooling: the room set temperature, at least 19 °C
        (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, -7.0, 0.0, 55.0),
        (HeatDistributionSystemType.RADIATOR, 0.0, 0.0, 59.69293923798236),
        (
            HeatDistributionSystemType.RADIATOR,
            0.0,
            2.0,
            60.81079437589793,
        ),  # the energy manager's raise, in the thermostat's effective set point, lifts the curve
    ],
)
def test_the_supply_temperature_follows_the_curve_of_the_emitter(
    emitter: HeatDistributionSystemType,
    outside_temperature_in_celsius: float,
    raise_in_kelvin: float,
    expected_supply_temperature_in_celsius: float,
) -> None:
    """Catches a curve that misses the emitter's design point, drops the effective set point, or falls below the room."""
    assert HeatingCurveController.supply_temperature_set_in_celsius(
        daily_average_outside_temperature_in_celsius=outside_temperature_in_celsius,
        room_set_temperature_in_celsius=20.0,
        effective_room_set_temperature_in_celsius=20.0 + raise_in_kelvin,
        heating_reference_temperature_in_celsius=-7.0,
        emitter_design=EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL),
        emitter_load_scale=1.0,
    ) == pytest.approx(expected_supply_temperature_in_celsius, rel=1e-15)


@pytest.mark.base
def test_the_cooling_supply_never_falls_below_19_celsius() -> None:
    """Catches a cooling supply below the dew-point floor of 19 °C, which would let room air condense on the floor."""
    assert (
        HeatingCurveController.supply_temperature_set_in_celsius(
            daily_average_outside_temperature_in_celsius=30.0,
            room_set_temperature_in_celsius=18.0,
            effective_room_set_temperature_in_celsius=18.0,
            heating_reference_temperature_in_celsius=-7.0,
            emitter_design=EmitterDesign.for_type_and_class(HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL),
            emitter_load_scale=0.5,
        )
        == HeatingCurveController.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS
    )


@pytest.mark.base
def test_the_cooling_branch_follows_the_configured_set_point_and_not_the_effective_one() -> None:
    """Catches a cooling branch that follows the raised set point: a 21 °C day in a 20 °C house raised to 22 °C cools.

    The branch compares the day mean with the configured room set temperature, as before the effective set point
    replaced the raise, so a raise while the day is warmer than the room changes nothing.
    """
    assert HeatingCurveController.supply_temperature_set_in_celsius(
        daily_average_outside_temperature_in_celsius=21.0,
        room_set_temperature_in_celsius=20.0,
        effective_room_set_temperature_in_celsius=22.0,
        heating_reference_temperature_in_celsius=-7.0,
        emitter_design=EmitterDesign.for_type_and_class(HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL),
        emitter_load_scale=1.0,
    ) == 20.0


@pytest.mark.base
@pytest.mark.parametrize(
    ("three_day_mean_in_celsius", "expected"),
    [(14.9, True), (15.0, True), (15.1, False), (-10.0, True), (30.0, False)],
)
def test_the_heating_season_includes_a_day_exactly_at_the_heating_limit(
    three_day_mean_in_celsius: float, expected: bool
) -> None:
    """Catches the crash a day exactly at the heating limit used to raise, and a season on the wrong side of it."""
    assert (
        HeatingCurveController.is_heating_season(
            previous_three_days_average_outside_temperature_in_celsius=three_day_mean_in_celsius,
            heating_threshold_in_celsius=HeatingCurveControllerConfig.HEATING_LIMIT_TEMPERATURE_IN_CELSIUS,
        )
        is expected
    )


@pytest.mark.base
def test_the_heating_limit_is_15_celsius_for_every_building_and_an_explicit_limit_is_kept() -> None:
    """Catches a load-dependent threshold returning or a plain default overriding an explicitly configured limit."""
    assert HeatingCurveControllerConfig.HEATING_LIMIT_TEMPERATURE_IN_CELSIUS == 15.0
    default_building = building.BuildingConfig.preset_german_single_family_home("Building")
    default_building.heating_reference_temperature_in_celsius = -7.0
    resolved = HeatingCurveControllerConfig.preset_building_derived("HeatingCurveController").resolve(
        default_building.sizing_context().with_facts(
            heating_reference_temperature_in_celsius=-7.0,
            set_heating_temperature_in_celsius=20.0,
            heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            emitter_design_supply_temperature_in_celsius=35.0,
            emitter_design_return_temperature_in_celsius=28.0,
            emitter_design_load_in_watt=8000.0,
        )
    )
    assert resolved.set_heating_threshold_outside_temperature_in_celsius == 15.0

    explicit = HeatingCurveControllerConfig.preset_building_derived("HeatingCurveController")
    explicit.set_heating_threshold_outside_temperature_in_celsius = 12.0
    resolved_explicit = explicit.resolve(
        default_building.sizing_context().with_facts(
            heating_reference_temperature_in_celsius=-7.0,
            set_heating_temperature_in_celsius=20.0,
            heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            emitter_design_supply_temperature_in_celsius=35.0,
            emitter_design_return_temperature_in_celsius=28.0,
            emitter_design_load_in_watt=8000.0,
        )
    )
    assert resolved_explicit.set_heating_threshold_outside_temperature_in_celsius == 12.0


@pytest.mark.base
@pytest.mark.parametrize("bad_limit_in_celsius", [-10.0, -7.0, 20.0, 25.0, 288.15])
def test_a_heating_limit_outside_the_design_day_to_room_range_is_refused_when_built(
    bad_limit_in_celsius: float,
) -> None:
    """Catches a swapped design-day/limit pair or Kelvin spelling silently building a broken heating season."""
    config = HeatingCurveControllerConfig(
        component_id=ComponentID(name="HeatingCurveController"),
        set_heating_threshold_outside_temperature_in_celsius=bad_limit_in_celsius,
        heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        heating_reference_temperature_in_celsius=-7.0,
        set_heating_temperature_for_building_in_celsius=20.0,
        building_heating_load_in_watt=6000.0,
        emitter_design_load_in_watt=6600.0,
    )
    with pytest.raises(ValueError, match="heating limit must lie strictly between"):
        HeatingCurveController(my_simulation_parameters=SimulationParameters.one_day_only(2021, 60), config=config)


class TestWiredCurve:

    """The heating curve as a component: what it publishes from its inputs, and that forced convergence freezes it."""

    @staticmethod
    def curve_with_inputs(
        *, heating_threshold_in_celsius: float = HeatingCurveControllerConfig.HEATING_LIMIT_TEMPERATURE_IN_CELSIUS
    ) -> tuple:
        """Build a floor-heating curve with its three mandatory inputs wired to stand-in outputs.

        Returns:
            The curve, day-mean output, three-day-mean output, thermostat effective set-point output and step values.
        """
        config = HeatingCurveControllerConfig(
            component_id=ComponentID(name="HeatingCurveController"),
            set_heating_threshold_outside_temperature_in_celsius=heating_threshold_in_celsius,
            heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            emitter_design_supply_temperature_in_celsius=35.0,
            emitter_design_return_temperature_in_celsius=28.0,
            heating_reference_temperature_in_celsius=-7.0,
            set_heating_temperature_for_building_in_celsius=20.0,
            building_heating_load_in_watt=6000.0,
            emitter_design_load_in_watt=6600.0,
        )
        curve = HeatingCurveController(my_simulation_parameters=SimulationParameters.one_day_only(2021, 60), config=config)
        day_mean = cp.ComponentOutput(
            "Weather", "DayMean", lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID(name="Weather")
        )
        three_day_mean = cp.ComponentOutput(
            "Weather",
            "PreviousThreeDaysMean",
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            component_id=ComponentID(name="Weather"),
        )
        set_point_output = cp.ComponentOutput(
            "RoomThermostat",
            "EffectiveSetHeatingTemperatureInCelsius",
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            component_id=ComponentID(name="RoomThermostat"),
        )
        curve.daily_average_outside_temperature_channel.source_output = day_mean
        curve.previous_three_days_average_outside_temperature_channel.source_output = three_day_mean
        curve.effective_room_set_temperature_channel.source_output = set_point_output
        outputs = [day_mean, three_day_mean, set_point_output, *curve.outputs]
        for index, output in enumerate(outputs):
            output.global_index = index
        return curve, day_mean, three_day_mean, set_point_output, cp.SingleTimeStepValues(len(outputs))

    @pytest.mark.base
    def test_it_publishes_the_supply_temperature_and_the_season(self) -> None:
        """Catches a curve whose outputs do not follow its inputs: a missing set point, or a season on the wrong side."""
        curve, day_mean, three_day_mean, set_point_output, stsv = self.curve_with_inputs()
        stsv.set_output_value(day_mean, 5.0)
        stsv.set_output_value(three_day_mean, 5.0)
        stsv.set_output_value(set_point_output, 20.0)
        curve.i_simulate(0, stsv, False)
        assert stsv.values[curve.supply_temperature_set_channel.global_index] == pytest.approx(
            28.79073817878373, rel=1e-15
        )
        assert stsv.values[curve.heating_season_channel.global_index] == 1.0
        stsv.set_output_value(three_day_mean, 15.5)
        curve.i_simulate(0, stsv, False)
        assert stsv.values[curve.heating_season_channel.global_index] == 0.0

    @pytest.mark.base
    def test_a_building_raise_reaches_the_supply_set_point_only_in_the_heating_season(self) -> None:
        """Catches an energy-manager raise on the thermostat reaching the supply set point on an off-season day."""
        curve, day_mean, three_day_mean, set_point_output, stsv = self.curve_with_inputs()
        stsv.set_output_value(day_mean, 14.0)
        stsv.set_output_value(three_day_mean, 18.0)  # off-season
        stsv.set_output_value(set_point_output, 20.0)
        curve.i_simulate(0, stsv, False)
        off_season_unraised = stsv.values[curve.supply_temperature_set_channel.global_index]

        stsv.set_output_value(set_point_output, 22.0)  # +2 K PV raise
        curve.i_simulate(0, stsv, False)
        assert stsv.values[curve.heating_season_channel.global_index] == 0.0
        assert stsv.values[curve.supply_temperature_set_channel.global_index] == off_season_unraised

        stsv.set_output_value(three_day_mean, 10.0)  # in-season
        stsv.set_output_value(set_point_output, 20.0)
        curve.i_simulate(0, stsv, False)
        in_season_unraised = stsv.values[curve.supply_temperature_set_channel.global_index]
        stsv.set_output_value(set_point_output, 22.0)
        curve.i_simulate(0, stsv, False)
        assert stsv.values[curve.heating_season_channel.global_index] == 1.0
        assert stsv.values[curve.supply_temperature_set_channel.global_index] > in_season_unraised

    @pytest.mark.base
    def test_it_publishes_its_condensation_floor_in_every_step(self) -> None:
        """Catches a floor that lives only as a constant: the curve, its one owner, publishes it for the L1 controllers."""
        curve, day_mean, three_day_mean, set_point_output, stsv = self.curve_with_inputs()
        stsv.set_output_value(set_point_output, 20.0)
        for day_mean_in_celsius in (5.0, 25.0):
            stsv.set_output_value(day_mean, day_mean_in_celsius)
            stsv.set_output_value(three_day_mean, day_mean_in_celsius)
            curve.i_simulate(0, stsv, False)
            assert stsv.values[curve.condensation_floor_temperature_channel.global_index] == (
                HeatingCurveController.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS
            )

    @pytest.mark.base
    def test_it_is_frozen_under_forced_convergence(self) -> None:
        """Catches a curve that keeps moving the set point after the simulator froze the controllers of a step."""
        curve, day_mean, three_day_mean, set_point_output, stsv = self.curve_with_inputs()
        stsv.set_output_value(day_mean, 5.0)
        stsv.set_output_value(three_day_mean, 5.0)
        stsv.set_output_value(set_point_output, 20.0)
        curve.i_simulate(0, stsv, False)
        stsv.set_output_value(set_point_output, 22.0)
        curve.i_simulate(0, stsv, True)
        assert stsv.values[curve.supply_temperature_set_channel.global_index] == pytest.approx(
            28.79073817878373, rel=1e-15
        )


class TestThreeDayPastHeatingSeason:
    """The three-day past outdoor mean on Weather and the resulting heating season on HeatingCurveController."""

    @staticmethod
    def daily_seasons_from_constant_days(
        daily_means_in_celsius: List[float],
        *,
        seconds_per_timestep: int = 900,
        heating_threshold_in_celsius: float = HeatingCurveControllerConfig.HEATING_LIMIT_TEMPERATURE_IN_CELSIUS,
    ) -> Tuple[bool, ...]:
        """Run the Weather three-day past calculation and HeatingCurveController over constant-temperature days."""
        steps_per_day = 86400 // seconds_per_timestep
        temperatures = [temp for temp in daily_means_in_celsius for _ in range(steps_per_day)]
        three_day_series = calculate_previous_three_days_average_outside_temperature(temperatures, seconds_per_timestep)
        curve, day_mean, three_day_mean, set_point_output, stsv = TestWiredCurve.curve_with_inputs(
            heating_threshold_in_celsius=heating_threshold_in_celsius
        )
        stsv.set_output_value(set_point_output, 20.0)
        seasons: List[bool] = []
        for day_index, temp in enumerate(daily_means_in_celsius):
            day_seasons: List[bool] = []
            for step_in_day in range(steps_per_day):
                timestep = day_index * steps_per_day + step_in_day
                stsv.set_output_value(day_mean, temp)
                stsv.set_output_value(three_day_mean, three_day_series[timestep])
                curve.i_simulate(timestep, stsv, False)
                day_seasons.append(stsv.values[curve.heating_season_channel.global_index] > 0.5)
            assert len(set(day_seasons)) == 1, f"HeatingSeason moved within day {day_index}"
            seasons.append(day_seasons[0])
        return tuple(seasons)

    @pytest.mark.base
    @pytest.mark.parametrize("seconds_per_timestep", [900, 3600, 86400])
    def test_three_warm_days_then_a_cold_one_leave_the_cold_day_outside_the_season(
        self, seconds_per_timestep: int
    ) -> None:
        """Catches a season that reads the cold day's own mean or shifts by a day at 86400 s."""
        assert self.daily_seasons_from_constant_days(
            [20.0, 20.0, 20.0, 0.0, 0.0], seconds_per_timestep=seconds_per_timestep
        ) == (False, False, False, False, True)

    @pytest.mark.base
    def test_a_single_cool_july_day_does_not_open_the_season(self) -> None:
        """Catches a three-day window that one cool day can pull below the 15 °C heating limit."""
        assert self.daily_seasons_from_constant_days([20.0, 20.0, 20.0, 10.0, 20.0, 20.0, 20.0]) == (False,) * 7

    @pytest.mark.base
    def test_the_first_days_of_a_year_use_only_the_earlier_days_available(self) -> None:
        """Catches a wrong shoulder window on days 0, 1 and 2 before three finished days exist."""
        assert self.daily_seasons_from_constant_days([0.0, 20.0, 20.0, 20.0, 20.0]) == (
            True,
            True,
            True,
            True,
            False,
        )

    @pytest.mark.base
    def test_a_configured_heating_threshold_changes_the_season(self) -> None:
        """Catches a configured heating limit that the component ignores in favour of the default."""
        assert self.daily_seasons_from_constant_days(
            [20.0, 20.0, 20.0, 0.0, 0.0, 0.0], heating_threshold_in_celsius=12.0
        ) == (False, False, False, False, False, True)

    @pytest.mark.base
    def test_aachen_try_2021_has_no_july_or_august_heating_days_and_pins_june_and_switches(self) -> None:
        """Pins the Aachen TRY 2021 season through the real cached Weather component and HeatingCurveController.

        Under the 15 °C heating limit and three-day past window (owner decision 2026-12-10), July and August have 0
        heating days; 8 cool June days remain (1--3, 11--13 and 20--21 June, three-day means 13.66--14.40 °C), with
        244 heating days and 22 season switches over the year.
        """
        parameters = SimulationParameters.full_year(2021, 900)
        weather = Weather(config=WeatherConfig.preset_aachen("Weather"), my_simulation_parameters=parameters)
        fft.prepare_alone(weather)
        steps_per_day = parameters.timesteps_per_day
        series = weather.year_series.previous_three_days_average_temperature_outside_in_celsius
        seasons = [
            HeatingCurveController.is_heating_season(
                previous_three_days_average_outside_temperature_in_celsius=series[day_index * steps_per_day],
                heating_threshold_in_celsius=HeatingCurveControllerConfig.HEATING_LIMIT_TEMPERATURE_IN_CELSIUS,
            )
            for day_index in range(parameters.duration.days)
        ]
        switches = sum(seasons[index] != seasons[index - 1] for index in range(1, len(seasons)))
        dates = [datetime.date(2021, 1, 1) + datetime.timedelta(days=day_index) for day_index in range(len(seasons))]
        june_heating_days = [d.isoformat() for d, on in zip(dates, seasons, strict=True) if on and d.month == 6]

        assert len(seasons) == 365
        assert sum(seasons) == 244
        assert switches == 22
        assert not any(on for d, on in zip(dates, seasons, strict=True) if d.month in (7, 8))
        # The golden gate's October week (SimulationParameters.one_week_october) is chosen for these two switches.
        assert [on for d, on in zip(dates, seasons, strict=True) if d.month == 10][:7] == [True, True, False, False, True, True, True]
        assert june_heating_days == [
            "2021-06-01",
            "2021-06-02",
            "2021-06-03",
            "2021-06-11",
            "2021-06-12",
            "2021-06-13",
            "2021-06-20",
            "2021-06-21",
        ]

    @pytest.mark.base
    def test_a_mid_year_july_week_uses_the_real_previous_three_days_and_stays_off_season(self) -> None:
        """Catches a mid-year run reading only June 30 (14.70 °C) and turning July 1 into winter heating season."""
        parameters = SimulationParameters.one_week_july(2021, 60)
        weather = Weather(config=WeatherConfig.preset_aachen("Weather"), my_simulation_parameters=parameters)
        fft.prepare_alone(weather)
        curve, day_mean, three_day_mean, set_point_output, stsv = TestWiredCurve.curve_with_inputs()
        stsv.set_output_value(set_point_output, 20.0)
        offset = weather.window_offset_in_timesteps
        # Day 0 of July week is 2021-07-01: mean of June 28-30 is ~15.60 °C > 15.0 °C, so every step is off-season.
        assert weather.year_series.previous_three_days_average_temperature_outside_in_celsius[offset] == pytest.approx(
            15.60, abs=0.05
        )
        for timestep in range(0, parameters.timesteps, 60):
            row = offset + timestep
            stsv.set_output_value(day_mean, weather.year_series.daily_average_temperature_outside_in_celsius[row])
            stsv.set_output_value(
                three_day_mean, weather.year_series.previous_three_days_average_temperature_outside_in_celsius[row]
            )
            curve.i_simulate(timestep, stsv, False)
            assert stsv.values[curve.heating_season_channel.global_index] == 0.0


@pytest.mark.base
@pytest.mark.parametrize(
    ("outside_temperature_in_celsius", "raise_in_kelvin", "reference_temperature_in_celsius"),
    [
        (19.0, -2.0, -7.0),  # a setback puts the effective room below the day mean: a negative load fraction
        (5.0, math.nan, -7.0),  # a NaN set point
        (5.0, 0.0, 20.0),  # a design day as warm as the room: a division by zero
    ],
)
def test_a_curve_point_off_the_curve_is_refused(
    outside_temperature_in_celsius: float, raise_in_kelvin: float, reference_temperature_in_celsius: float
) -> None:
    """Catches a supply set point that is complex, infinite or NaN instead of a refusal that names the values."""
    with pytest.raises(ValueError, match="heating curve"):
        HeatingCurveController.supply_temperature_set_in_celsius(
            daily_average_outside_temperature_in_celsius=outside_temperature_in_celsius,
            room_set_temperature_in_celsius=20.0,
            effective_room_set_temperature_in_celsius=20.0 + raise_in_kelvin,
            heating_reference_temperature_in_celsius=reference_temperature_in_celsius,
            emitter_design=EmitterDesign.for_type_and_class(HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL),
            emitter_load_scale=1.0,
        )


@pytest.mark.base
def test_a_curve_whose_design_day_is_not_colder_than_the_room_is_refused_when_built() -> None:
    """Catches a curve built for a design day at the room set temperature, which would divide by zero in the run."""
    config = HeatingCurveControllerConfig(
        component_id=ComponentID(name="HeatingCurveController"),
        set_heating_threshold_outside_temperature_in_celsius=18.0,
        heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        heating_reference_temperature_in_celsius=20.0,
        set_heating_temperature_for_building_in_celsius=20.0,
        building_heating_load_in_watt=6000.0,
        emitter_design_load_in_watt=6600.0,
    )
    with pytest.raises(ValueError, match="design day must be colder"):
        HeatingCurveController(my_simulation_parameters=SimulationParameters.one_day_only(2021, 60), config=config)


@pytest.mark.base
@pytest.mark.parametrize(
    "field_name",
    [
        "set_heating_threshold_outside_temperature_in_celsius",
        "heating_reference_temperature_in_celsius",
        "set_heating_temperature_for_building_in_celsius",
    ],
)
@pytest.mark.parametrize("temperature_in_celsius", [float("nan"), float("inf")])
def test_a_curve_temperature_that_is_not_finite_is_refused_when_built(
    field_name: str, temperature_in_celsius: float
) -> None:
    """Catches a NaN threshold that would silently keep every day out of the heating season."""
    fields = {
        "set_heating_threshold_outside_temperature_in_celsius": 18.0,
        "heating_reference_temperature_in_celsius": -7.0,
        "set_heating_temperature_for_building_in_celsius": 20.0,
    }
    fields[field_name] = temperature_in_celsius
    config = HeatingCurveControllerConfig(
        component_id=ComponentID(name="HeatingCurveController"),
        heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        building_heating_load_in_watt=6000.0,
        emitter_design_load_in_watt=6600.0,
        **fields,
    )
    with pytest.raises(ValueError, match=rf"{field_name} must be a finite temperature"):
        HeatingCurveController(my_simulation_parameters=SimulationParameters.one_day_only(2021, 60), config=config)


class TestEmitterDesign:
    """The design point's log-mean excess over a room, and the conversion of an emitter's heat from one room to another."""

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize(
        ("emitter", "design_supply_class", "expected_supply_in_celsius", "expected_return_in_celsius", "expected_exponent"),
        [
            (HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL, 70.0, 55.0, 1.3),
            (HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE, 55.0, 45.0, 1.3),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.CONVENTIONAL, 55.0, 45.0, 1.2),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE, 45.0, 35.0, 1.2),
            (HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL, 35.0, 28.0, 1.1),
            (HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.LOW_TEMPERATURE, 35.0, 28.0, 1.1),
        ],
    )
    def test_the_design_point_follows_the_table_of_the_emitter_type_and_the_design_supply_class(
        emitter: HeatDistributionSystemType,
        design_supply_class: lt.DesignSupplyClass,
        expected_supply_in_celsius: float,
        expected_return_in_celsius: float,
        expected_exponent: float,
    ) -> None:
        """Catches a cell of the owner's table of 2026-12-10 that drifted, or an exponent that follows the generator."""
        assert EmitterDesign.for_type_and_class(emitter, design_supply_class) == EmitterDesign(
            maximal_supply_temperature_in_celsius=expected_supply_in_celsius,
            maximal_return_temperature_in_celsius=expected_return_in_celsius,
            exponent=expected_exponent,
        )

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize("emitter", list(HeatDistributionSystemType))
    def test_a_design_point_at_stated_temperatures_keeps_the_exponent_of_its_type(emitter: HeatDistributionSystemType) -> None:
        """Catches a design point built from two temperatures that loses the type's exponent or swaps the temperatures."""
        design = EmitterDesign.at(emitter, maximal_supply_temperature_in_celsius=52.5, maximal_return_temperature_in_celsius=41.0)
        assert design.maximal_supply_temperature_in_celsius == 52.5
        assert design.maximal_return_temperature_in_celsius == 41.0
        assert design.exponent == EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL).exponent

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize(
        ("emitter", "room_temperature_in_celsius", "expected_in_kelvin"),
        [
            (HeatDistributionSystemType.RADIATOR, 20.0, 15.0 / math.log(50.0 / 35.0)),
            (HeatDistributionSystemType.RADIATOR, 22.0, 15.0 / math.log(48.0 / 33.0)),
            (HeatDistributionSystemType.FLOORHEATING, 20.0, 7.0 / math.log(15.0 / 8.0)),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, 24.0, 10.0 / math.log(31.0 / 21.0)),
        ],
    )
    def test_the_log_mean_excess_is_that_of_the_design_supply_and_return_over_the_room(
        emitter: HeatDistributionSystemType, room_temperature_in_celsius: float, expected_in_kelvin: float
    ) -> None:
        """Catches a log-mean excess taken over 20 °C whatever the room, or with supply and return swapped."""
        design = EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL)
        assert design.log_mean_excess_in_kelvin(room_temperature_in_celsius=room_temperature_in_celsius) == pytest.approx(expected_in_kelvin, rel=1e-15)

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize("room_temperature_in_celsius", [28.0, 30.0, 40.0, math.nan])
    def test_a_room_not_below_the_design_return_is_refused(room_temperature_in_celsius: float) -> None:
        """Catches an undefined log-mean excess, such as floor heating returning at 28 °C into a 28 °C room."""
        with pytest.raises(ValueError, match="design return"):
            EmitterDesign.for_type_and_class(HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL).log_mean_excess_in_kelvin(
                room_temperature_in_celsius=room_temperature_in_celsius
            )

    @staticmethod
    @pytest.mark.base
    def test_the_conversion_follows_the_log_mean_excess_to_the_exponent() -> None:
        """Catches a conversion without the exponent, inverted, or in the wrong direction: floor heating 7,000 W at 20 °C."""
        floor_heating = EmitterDesign.for_type_and_class(HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL)
        ratio = floor_heating.log_mean_excess_in_kelvin(room_temperature_in_celsius=22.0) / floor_heating.log_mean_excess_in_kelvin(room_temperature_in_celsius=20.0)
        in_the_warmer_room_in_watt = floor_heating.rating_for_room_in_watt(
            rating_in_watt=7000.0, rated_room_temperature_in_celsius=20.0, room_temperature_in_celsius=22.0
        )
        assert in_the_warmer_room_in_watt == pytest.approx(7000.0 * ratio**1.1, rel=1e-15)
        assert in_the_warmer_room_in_watt == pytest.approx(5574.4, abs=0.05)
        assert floor_heating.rating_for_room_in_watt(
            rating_in_watt=7000.0, rated_room_temperature_in_celsius=22.0, room_temperature_in_celsius=20.0
        ) == pytest.approx(8790.1, abs=0.05)
        assert floor_heating.rating_for_room_in_watt(
            rating_in_watt=in_the_warmer_room_in_watt, rated_room_temperature_in_celsius=22.0, room_temperature_in_celsius=20.0
        ) == pytest.approx(7000.0, rel=1e-14)

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize("emitter", list(HeatDistributionSystemType))
    def test_between_equal_rooms_the_heat_is_bit_identical(emitter: HeatDistributionSystemType) -> None:
        """Catches a conversion that moves the heat at 20 °C by a rounding, which would move every twin and golden."""
        for rating_in_watt in (6633.000000000001, 8558.825, 16270.0):
            assert (
                EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL).rating_for_room_in_watt(
                    rating_in_watt=rating_in_watt,
                    rated_room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
                    room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
                )
                == rating_in_watt
            )


class TestEmitterScale:
    """The curve drawn for the emitters a house has: its scale, its design-day supply and the sizing margin."""

    #: The table of the curve's design-day supply: the emitter type, its rating, the house's heating load, the supply
    #: without the sizing margin (scale L / Q_n) and with it (scale L / Q_n x 1.1), each in °C to one decimal.
    #: Radiators kept from an unrenovated house (16,270 W) in refurbished houses of 6,030 W and 3,596 W; emitters
    #: rated exactly at the load; and new emitters sized at 1.1 times the load, which reach their design supply.
    DESIGN_DAY_TABLE: ClassVar = [
        (HeatDistributionSystemType.RADIATOR, 16270.0, 6030.0, 43.3, 45.1),
        (HeatDistributionSystemType.RADIATOR, 16270.0, 3596.0, 35.7, 36.8),
        (HeatDistributionSystemType.RADIATOR, 8000.0, 8000.0, 70.0, 73.8),
        (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, 8000.0, 8000.0, 55.0, 57.9),
        (HeatDistributionSystemType.FLOORHEATING, 8000.0, 8000.0, 35.0, 36.4),
        (HeatDistributionSystemType.RADIATOR, 8800.0, 8000.0, 66.5, 70.0),
        (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, 8800.0, 8000.0, 52.3, 55.0),
        (HeatDistributionSystemType.FLOORHEATING, 8800.0, 8000.0, 33.8, 35.0),
    ]

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize(
        ("emitter", "rating_in_watt", "load_in_watt", "without_margin_in_celsius", "with_margin_in_celsius"),
        DESIGN_DAY_TABLE,
    )
    def test_the_design_day_supply_follows_the_table(
        emitter: HeatDistributionSystemType,
        rating_in_watt: float,
        load_in_watt: float,
        without_margin_in_celsius: float,
        with_margin_in_celsius: float,
    ) -> None:
        """Catches a curve that ignores the emitters' size, applies the margin twice or not at all, or inverts L / Q_n."""
        emitter_design = EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL)
        assert HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=load_in_watt,
            emitter_design_load_in_watt=rating_in_watt,
            room_set_temperature_in_celsius=20.0,
            emitter_design=emitter_design,
        ) == pytest.approx(with_margin_in_celsius, abs=0.05)
        assert HeatingCurveController.supply_temperature_for_load_fraction_in_celsius(
            scaled_load_fraction=load_in_watt / rating_in_watt,
            room_temperature_in_celsius=20.0,
            emitter_design=emitter_design,
        ) == pytest.approx(without_margin_in_celsius, abs=0.05)

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize("emitter", list(HeatDistributionSystemType))
    def test_a_new_emitter_reaches_exactly_its_design_supply_on_the_design_day(emitter: HeatDistributionSystemType) -> None:
        """Catches a sizing margin that does not cancel for a new emitter: a curve above the type's design supply."""
        emitter_design = EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL)
        load_in_watt = 6030.0
        rating_in_watt = EmitterDesign.EMITTER_SIZING_MARGIN * load_in_watt
        scale = HeatingCurveController.emitter_load_scale(
            building_heating_load_in_watt=load_in_watt,
            emitter_design_load_in_watt=rating_in_watt,
            room_set_temperature_in_celsius=20.0,
            emitter_design=emitter_design,
        )
        on_the_design_day_in_celsius = HeatingCurveController.supply_temperature_set_in_celsius(
            daily_average_outside_temperature_in_celsius=-7.0,
            room_set_temperature_in_celsius=20.0,
            effective_room_set_temperature_in_celsius=20.0,
            heating_reference_temperature_in_celsius=-7.0,
            emitter_design=emitter_design,
            emitter_load_scale=scale,
        )
        assert on_the_design_day_in_celsius == pytest.approx(emitter_design.maximal_supply_temperature_in_celsius, rel=1e-12)
        assert on_the_design_day_in_celsius == pytest.approx(
            HeatingCurveController.design_day_supply_temperature_in_celsius(
                building_heating_load_in_watt=load_in_watt,
                emitter_design_load_in_watt=rating_in_watt,
                room_set_temperature_in_celsius=20.0,
                emitter_design=emitter_design,
            ),
            rel=1e-12,
        )

    @staticmethod
    @pytest.mark.base
    def test_new_low_temperature_radiators_stay_below_the_heat_pump_rod_switch() -> None:
        """Catches a design-day supply of new 55/45 °C radiators above the former rod-only switch of 56.8 °C at -7 °C.

        Above that outlet temperature the heat pump runs on its rod alone; new low-temperature radiators sized with the
        margin must not ask for it on the design day.
        """
        assert (
            HeatingCurveController.design_day_supply_temperature_in_celsius(
                building_heating_load_in_watt=6030.0,
                emitter_design_load_in_watt=EmitterDesign.EMITTER_SIZING_MARGIN * 6030.0,
                room_set_temperature_in_celsius=20.0,
                emitter_design=EmitterDesign.for_type_and_class(HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.CONVENTIONAL),
            )
            < 56.8
        )

    @staticmethod
    @pytest.mark.base
    def test_the_scale_is_the_load_over_the_rating_times_the_margin() -> None:
        """Catches a scale without the margin or with the ratio inverted: oversized radiators would get a hotter curve."""
        assert HeatingCurveController.emitter_load_scale(
            building_heating_load_in_watt=6030.0,
            emitter_design_load_in_watt=16270.0,
            room_set_temperature_in_celsius=20.0,
            emitter_design=EmitterDesign.for_type_and_class(HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL),
        ) == pytest.approx(6030.0 / 16270.0 * 1.1, rel=1e-15)

    @staticmethod
    @pytest.mark.base
    def test_in_a_warmer_room_the_scale_divides_by_the_emitters_heat_in_that_room() -> None:
        """Catches a scale that divides by the rating at 20 °C, which leaves kept radiators in a 22 °C house too cool.

        70/55 °C radiators rated 16,270 W at 20 °C give 16270 x (40.0327 / 42.0551) ** 1.3 = 15,260 W at their design
        supply and return in a 22 °C room, so the house of 6,030 W gets the scale 6030 / 15260 x 1.1 = 0.4347.
        """
        radiator = EmitterDesign.for_type_and_class(HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL)
        heat_in_the_room_in_watt = 16270.0 * (
            radiator.log_mean_excess_in_kelvin(room_temperature_in_celsius=22.0) / radiator.log_mean_excess_in_kelvin(room_temperature_in_celsius=20.0)
        ) ** 1.3
        scale = HeatingCurveController.emitter_load_scale(
            building_heating_load_in_watt=6030.0,
            emitter_design_load_in_watt=16270.0,
            room_set_temperature_in_celsius=22.0,
            emitter_design=radiator,
        )
        assert scale == pytest.approx(6030.0 / heat_in_the_room_in_watt * 1.1, rel=1e-15)
        assert scale == pytest.approx(0.4347, abs=5e-5)

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize("emitter", list(HeatDistributionSystemType))
    @pytest.mark.parametrize("room_set_temperature_in_celsius", [21.0, 22.0, 24.0])
    def test_a_new_emitter_reaches_its_design_supply_in_a_warmer_room_too(
        emitter: HeatDistributionSystemType, room_set_temperature_in_celsius: float
    ) -> None:
        """Catches a curve whose scale for emitters sized to a warmer room drops below 1 and the supply with it."""
        emitter_design = EmitterDesign.for_type_and_class(emitter, lt.DesignSupplyClass.CONVENTIONAL)
        rating_in_watt = emitter_design.rating_for_room_in_watt(
            rating_in_watt=EmitterDesign.EMITTER_SIZING_MARGIN * 6030.0,
            rated_room_temperature_in_celsius=room_set_temperature_in_celsius,
            room_temperature_in_celsius=20.0,
        )
        assert HeatingCurveController.design_day_supply_temperature_in_celsius(
            building_heating_load_in_watt=6030.0,
            emitter_design_load_in_watt=rating_in_watt,
            room_set_temperature_in_celsius=room_set_temperature_in_celsius,
            emitter_design=emitter_design,
        ) == pytest.approx(emitter_design.maximal_supply_temperature_in_celsius, rel=1e-12)

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize(("load_in_watt", "rating_in_watt"), [(0.0, 6000.0), (6000.0, 0.0), (-1.0, 6000.0), (6000.0, math.nan)])
    def test_a_scale_without_a_load_or_a_rating_is_refused(load_in_watt: float, rating_in_watt: float) -> None:
        """Catches a division by zero or a NaN curve from a missing building load or emitter rating."""
        with pytest.raises(ValueError, match="above 0 W"):
            HeatingCurveController.emitter_load_scale(
                building_heating_load_in_watt=load_in_watt,
                emitter_design_load_in_watt=rating_in_watt,
                room_set_temperature_in_celsius=20.0,
                emitter_design=EmitterDesign.for_type_and_class(HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL),
            )

    @staticmethod
    @pytest.mark.base
    @pytest.mark.parametrize(
        ("scaled_load_fraction", "expected_in_celsius"),
        [(0.0, 20.0), (1.0, 35.0), (15.0 / 27.0, 28.79073817878373), (1.21, 20.0 + 1.21 ** (1 / 1.1) * 15.0)],
    )
    def test_the_supply_for_a_load_fraction_follows_the_emitter_characteristic(
        scaled_load_fraction: float, expected_in_celsius: float
    ) -> None:
        """Catches a characteristic that misses the room at no load, the design supply at full load, or clamps above it."""
        assert HeatingCurveController.supply_temperature_for_load_fraction_in_celsius(
            scaled_load_fraction=scaled_load_fraction,
            room_temperature_in_celsius=20.0,
            emitter_design=EmitterDesign.for_type_and_class(HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL),
        ) == pytest.approx(expected_in_celsius, rel=1e-14)

    @staticmethod
    @pytest.mark.base
    def test_the_wired_curve_runs_oversized_radiators_cooler() -> None:
        """Catches a curve component that drops its emitter scale: 16,270 W radiators in a 6,030 W house at 45.1 °C."""
        config = HeatingCurveControllerConfig(
            component_id=ComponentID(name="HeatingCurveController"),
            set_heating_threshold_outside_temperature_in_celsius=18.0,
            heat_distribution_system_type=HeatDistributionSystemType.RADIATOR,
            emitter_design_supply_temperature_in_celsius=70.0,
            emitter_design_return_temperature_in_celsius=55.0,
            heating_reference_temperature_in_celsius=-7.0,
            set_heating_temperature_for_building_in_celsius=20.0,
            building_heating_load_in_watt=6030.0,
            emitter_design_load_in_watt=16270.0,
        )
        curve = HeatingCurveController(my_simulation_parameters=SimulationParameters.one_day_only(2021, 60), config=config)
        day_mean = cp.ComponentOutput(
            "Weather", "DayMean", lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID(name="Weather")
        )
        three_day_mean = cp.ComponentOutput(
            "Weather",
            "PreviousThreeDaysMean",
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            component_id=ComponentID(name="Weather"),
        )
        set_point_output = cp.ComponentOutput(
            "RoomThermostat",
            "EffectiveSetHeatingTemperatureInCelsius",
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            component_id=ComponentID(name="RoomThermostat"),
        )
        curve.daily_average_outside_temperature_channel.source_output = day_mean
        curve.previous_three_days_average_outside_temperature_channel.source_output = three_day_mean
        curve.effective_room_set_temperature_channel.source_output = set_point_output
        outputs = [day_mean, three_day_mean, set_point_output, *curve.outputs]
        for index, output in enumerate(outputs):
            output.global_index = index
        stsv = cp.SingleTimeStepValues(len(outputs))
        stsv.set_output_value(day_mean, -7.0)
        stsv.set_output_value(three_day_mean, -7.0)
        stsv.set_output_value(set_point_output, 20.0)
        curve.i_simulate(0, stsv, False)
        assert stsv.values[curve.supply_temperature_set_channel.global_index] == pytest.approx(45.07367766359432, rel=1e-12)

    @staticmethod
    @pytest.mark.base
    def test_direct_room_heating_sizes_its_rating_with_the_margin() -> None:
        """Catches a direct-room-heating curve that cannot resolve without a heat-distribution controller.

        Its emitter is a radiator at the ``CONVENTIONAL`` design point, 70/55 °C: a room heater has no generator with a
        design-supply class.
        """
        resolved = HeatingCurveControllerConfig.preset_direct_room_heating("HeatingCurveController").resolve(
            SizingContext(
                heating_load_in_watt=6000.0,
                conditioned_floor_area_in_m2=100.0,
                heating_reference_temperature_in_celsius=-7.0,
                set_heating_temperature_in_celsius=20.0,
            )
        )
        assert resolved.emitter_design_load_in_watt == pytest.approx(6600.0, rel=1e-15)
        assert resolved.building_heating_load_in_watt == 6000.0
        assert (resolved.emitter_design_supply_temperature_in_celsius, resolved.emitter_design_return_temperature_in_celsius) == (
            70.0,
            55.0,
        )


class TestCurveColumnOfBuilding:
    """The lookup of the heating curve's output columns by the KPIs of the components that follow the curve."""

    @staticmethod
    def outputs_of(*curve_names: str) -> tuple:
        """Return the outputs and the results of a run with a building and the named heating curves.

        Args:
            curve_names: The names of the heating curves.

        Returns:
            The outputs and a result table, each curve's season column holding its index plus one.
        """
        outputs = [
            cp.ComponentOutput(
                "Building", "TemperatureIndoorAir", lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID(name="Building")
            )
        ]
        for name in curve_names:
            for field_name in (HeatingCurveController.HeatingSeason, HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius):
                outputs.append(cp.ComponentOutput(name, field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID(name=name)))
        results = pd.DataFrame([[float(index) for index in range(len(outputs))]] * 3)
        return outputs, results

    @staticmethod
    @pytest.mark.base
    def test_a_building_without_a_curve_has_no_column() -> None:
        """Catches a lookup that invents a heating season for a house without a heating curve."""
        outputs, results = TestCurveColumnOfBuilding.outputs_of()
        assert (
            HeatingCurveController.curve_column_of_building(
                all_outputs=outputs,
                postprocessing_results=results,
                field_name=HeatingCurveController.HeatingSeason,
                building_label=outputs[0].building_label,
            )
            is None
        )

    @staticmethod
    @pytest.mark.base
    def test_the_column_of_the_one_curve_is_found() -> None:
        """Catches a lookup that returns the season column for the supply set point, or a column of another output."""
        outputs, results = TestCurveColumnOfBuilding.outputs_of("HeatingCurveController")
        column = HeatingCurveController.curve_column_of_building(
            all_outputs=outputs,
            postprocessing_results=results,
            field_name=HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius,
            building_label=outputs[0].building_label,
        )
        assert column is not None and list(column) == [2.0, 2.0, 2.0]

    @staticmethod
    @pytest.mark.base
    def test_two_curves_in_one_building_are_refused() -> None:
        """Catches a lookup that silently picks one of two heating curves whose signals may differ."""
        outputs, results = TestCurveColumnOfBuilding.outputs_of("CurveA", "CurveB")
        with pytest.raises(ValueError, match="2 heating curves"):
            HeatingCurveController.curve_column_of_building(
                all_outputs=outputs,
                postprocessing_results=results,
                field_name=HeatingCurveController.HeatingSeason,
                building_label=outputs[0].building_label,
            )

    @staticmethod
    @pytest.mark.base
    def test_a_field_the_curve_does_not_publish_is_refused() -> None:
        """Catches a lookup that returns None for a misspelt field, which would drop a KPI without a word."""
        outputs, results = TestCurveColumnOfBuilding.outputs_of("HeatingCurveController")
        with pytest.raises(ValueError, match="has no output"):
            HeatingCurveController.curve_column_of_building(
                all_outputs=outputs,
                postprocessing_results=results,
                field_name="NoSuchOutput",
                building_label=outputs[0].building_label,
            )
