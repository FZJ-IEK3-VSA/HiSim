"""The Building's two degree-hour KPIs under fixed names (hisim-sska, renovisorissues #29), and its heating-season comfort.

The RenoVisor comfort grades read them by name, so the names must not depend on the setpoints;
the heating sum ignores the first kelvin below the setpoint (controller ripple), and the summer sum
is taken against 26 °C, not against the cooling setpoint. The two sums are pure functions of a
temperature series and are tested as such; one test goes through the Building's KPI method, called
on a stand-in carrying only the attributes it reads, which keeps it free of weather data and sizing.

The heating-season comfort (:meth:`Building.heating_season_comfort`) counts only the days the heating curve heats:
the hours and degree-hours below a threshold, the minimum and the 5th percentile of the air. It is tested as a pure
function over a table, and once through its KPI method on a stand-in.

Both underheating sums measure against the step's set temperature lowered by a night setback and not raised by the
energy manager (:meth:`Building.lowered_heating_set_temperatures_in_celsius`, owner decision 2026-12-07); a stand-in
run with the building's published set temperature per step tests that.

Scope: nothing here runs a simulation. The chain Building -> all_kpis.json -> KpiBuilder ->
result.json over a real full year is left to a slow job (bead hisim-evw9).
"""

import math
from types import SimpleNamespace
from typing import ClassVar, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.building.building import Building, HeatingSeasonComfort, degree_hours_above, degree_hours_below
from hisim.components.heating_curve import HeatingCurveController
from hisim.config import ComponentID
from hisim.contracts.kpi_names import ComfortKpiNames

pytestmark = pytest.mark.base

#: One hour and one quarter of an hour, in seconds.
HOURLY = 3600
QUARTER_HOURLY = 900


def kpis_of(temperatures: List[float], set_heating: float = 20.0, set_cooling: float = 25.0) -> Dict[str, float]:
    """Return the building KPIs of an hourly indoor air temperature series, by name, with the set temperatures held."""
    stand_in = SimpleNamespace(
        TemperatureIndoorAir=Building.TemperatureIndoorAir,
        UNDERHEATING_DEGREE_HOURS_KPI=Building.UNDERHEATING_DEGREE_HOURS_KPI,
        OVERHEATING_DEGREE_HOURS_KPI=Building.OVERHEATING_DEGREE_HOURS_KPI,
        OVERHEATING_THRESHOLD_IN_CELSIUS=Building.OVERHEATING_THRESHOLD_IN_CELSIUS,
        UNDERHEATING_TOLERANCE_IN_KELVIN=Building.UNDERHEATING_TOLERANCE_IN_KELVIN,
        DEGREE_HOURS_UNIT=Building.DEGREE_HOURS_UNIT,
        set_heating_temperature_in_celsius=set_heating,
        set_cooling_temperature_in_celsius=set_cooling,
        seconds_per_timestep=HOURLY,
        component_name="Building",
    )
    output = SimpleNamespace(field_name=Building.TemperatureIndoorAir)
    frame = pd.DataFrame({0: temperatures})
    entries = Building.get_building_temperature_deviation_from_set_temperatures(
        stand_in, output, 0, frame, [], lowered_heating_set_temperatures_in_celsius=np.full(len(temperatures), set_heating)
    )
    return {entry.name: entry.value for entry in entries}


def test_below_counts_only_what_lies_below_the_threshold() -> None:
    """Against 19 °C, 19.5 °C adds nothing; 18.5 °C and 17.5 °C add 0.5 + 1.5 K*h."""
    assert degree_hours_below(pd.Series([19.5, 18.5, 17.5, 21.0]), 19.0, HOURLY) == pytest.approx(2.0)


def test_above_counts_only_what_lies_above_the_threshold() -> None:
    """Against 26 °C, 25.5 °C adds nothing; 27 °C and 28.5 °C add 1 + 2.5 K*h."""
    assert degree_hours_above(pd.Series([25.5, 27.0, 28.5, 22.0]), 26.0, HOURLY) == pytest.approx(3.5)


def test_a_quarter_hour_step_weighs_a_quarter() -> None:
    """The same kelvins over 15-minute steps are a quarter of the hourly degree-hours."""
    series = pd.Series([27.0, 28.5, 17.5])

    assert degree_hours_above(series, 26.0, QUARTER_HOURLY) == pytest.approx(3.5 / 4)
    assert degree_hours_below(series, 19.0, QUARTER_HOURLY) == pytest.approx(1.5 / 4)


def test_a_missing_temperature_makes_the_sum_nan() -> None:
    """A gap in the series is not a comfortable hour: the sum propagates it rather than skip it."""
    series = pd.Series([27.0, float("nan"), 17.5])

    assert math.isnan(degree_hours_above(series, 26.0, HOURLY))
    assert math.isnan(degree_hours_below(series, 19.0, HOURLY))


def test_the_building_publishes_both_sums_under_names_that_ignore_its_setpoints() -> None:
    """Heating: 1 K tolerance below the own setpoint, whatever it is; summer: 26 °C, not the cooling setpoint."""
    at_20 = kpis_of([19.5, 18.5, 17.5, 25.5, 27.0, 28.5])
    at_18 = kpis_of([19.5, 18.5, 16.5, 25.5, 27.0, 28.5], set_heating=18.0)

    assert at_20[Building.UNDERHEATING_DEGREE_HOURS_KPI] == pytest.approx(0.5 + 1.5)
    assert at_18[Building.UNDERHEATING_DEGREE_HOURS_KPI] == pytest.approx(0.5)
    assert at_20[Building.OVERHEATING_DEGREE_HOURS_KPI] == pytest.approx(1.0 + 2.5)
    assert at_20["Degree-hours of building indoor air temperature more than 1.0 K below its heating set temperature"] == pytest.approx(2.0)
    assert at_20[ComfortKpiNames.MINIMUM_INDOOR_AIR_TEMPERATURE] == 17.5


class HeatingSeasonComfortCases:
    """Air temperature series with their heating-season masks and the comfort each must give."""

    #: (air temperatures in °C, heating-season mask, threshold in °C, seconds per step, expected comfort).
    CASES: ClassVar[List[Tuple[List[float], List[bool], float, int, HeatingSeasonComfort]]] = [
        # the docstring's example: 19.0 and 18.5 °C lie below 19.5 °C, 0.5 + 1.0 K for a quarter hour each
        ([20.0, 19.0, 19.5, 18.5], [True] * 4, 19.5, 900, HeatingSeasonComfort(0.5, 0.375, 18.5, 18.575)),
        # a cold step outside the heating season changes nothing
        ([20.0, 19.0, 19.5, 18.5, 15.0], [True] * 4 + [False], 19.5, 900, HeatingSeasonComfort(0.5, 0.375, 18.5, 18.575)),
        # hourly steps weigh an hour: 0.5 + 1.5 K*h; the 5th percentile lies 5 % of the way from 18.0 to 19.0 °C
        ([19.0, 18.0], [True, True], 19.5, 3600, HeatingSeasonComfort(2.0, 2.0, 18.0, 18.05)),
        # air exactly at the threshold is not below it
        ([19.5, 20.0], [True, True], 19.5, 900, HeatingSeasonComfort(0.0, 0.0, 19.5, 19.525)),
        # a run without a heating-season step has no minimum and no percentile
        ([15.0, 16.0], [False, False], 19.5, 900, HeatingSeasonComfort(0.0, 0.0, None, None)),
    ]

    #: The docstring's second example: the same air against a 4 K setback's 15.5 °C in the second and fourth step.
    PER_STEP_THRESHOLDS_IN_CELSIUS: ClassVar[List[float]] = [19.5, 15.5, 19.5, 15.5]


@pytest.mark.parametrize(("air_in_celsius", "is_heating_season", "threshold_in_celsius", "seconds_per_timestep", "expected"), HeatingSeasonComfortCases.CASES)
def test_heating_season_comfort_counts_only_heating_season_steps_below_the_threshold(
    air_in_celsius: List[float], is_heating_season: List[bool], threshold_in_celsius: float, seconds_per_timestep: int, expected: HeatingSeasonComfort
) -> None:
    """Catches a step outside the season counted, a step at the threshold counted, a wrong step weight or percentile."""
    comfort = Building.heating_season_comfort(
        air_temperatures_in_celsius=np.array(air_in_celsius),
        is_heating_season=np.array(is_heating_season),
        thresholds_in_celsius=np.full(len(air_in_celsius), threshold_in_celsius),
        seconds_per_timestep=seconds_per_timestep,
    )

    assert comfort.hours_below_threshold_in_hours == pytest.approx(expected.hours_below_threshold_in_hours)
    assert comfort.degree_hours_below_threshold_in_kelvin_hours == pytest.approx(expected.degree_hours_below_threshold_in_kelvin_hours)
    for value, expected_value in (
        (comfort.minimal_air_temperature_in_celsius, expected.minimal_air_temperature_in_celsius),
        (comfort.fifth_percentile_air_temperature_in_celsius, expected.fifth_percentile_air_temperature_in_celsius),
    ):
        assert value == (None if expected_value is None else pytest.approx(expected_value))


def test_heating_season_comfort_counts_each_step_against_its_own_threshold() -> None:
    """Catches one threshold applied to every step: the 4 K setback's 15.5 °C leaves 19.0 and 18.5 °C uncounted."""
    comfort = Building.heating_season_comfort(
        air_temperatures_in_celsius=np.array([20.0, 19.0, 19.5, 18.5]),
        is_heating_season=np.array([True] * 4),
        thresholds_in_celsius=np.array(HeatingSeasonComfortCases.PER_STEP_THRESHOLDS_IN_CELSIUS),
        seconds_per_timestep=QUARTER_HOURLY,
    )

    assert comfort.hours_below_threshold_in_hours == 0.0
    assert comfort.degree_hours_below_threshold_in_kelvin_hours == 0.0


class HeatingSeasonStandIn:
    """A run of a building and its heating curve, reduced to the outputs and results the underheating KPIs read."""

    #: The building's air temperature in the five quarter-hour steps of :meth:`results`, in °C: four in the heating
    #: season, a 15.0 °C step after it.
    AIR_IN_CELSIUS: ClassVar[List[float]] = [20.0, 19.0, 19.5, 18.5, 15.0]

    @staticmethod
    def outputs(*, with_curve: bool) -> List[cp.ComponentOutput]:
        """Return the outputs of the run: the building's air and set temperatures and, with a curve, its heating season.

        Args:
            with_curve: Whether the building has a heating curve.

        Returns:
            The outputs, in the order of the result columns of :meth:`results`.
        """
        outputs = [
            cp.ComponentOutput("Building", Building.TemperatureIndoorAir, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID("Building")),
            cp.ComponentOutput(
                "Building", Building.SetHeatingTemperatureOfStepInCelsius, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID("Building")
            ),
        ]
        if with_curve:
            outputs.append(
                cp.ComponentOutput(
                    "HeatingCurve", HeatingCurveController.HeatingSeason, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("HeatingCurve")
                )
            )
        return outputs

    @classmethod
    def results(cls, air_in_celsius: Optional[List[float]] = None, set_temperatures_of_step_in_celsius: Optional[List[float]] = None) -> pd.DataFrame:
        """Return five quarter-hour steps, the last outside the heating season: the air, the building's step set temperature and the season.

        Args:
            air_in_celsius: The air temperature per step, in °C; None takes :attr:`AIR_IN_CELSIUS`.
            set_temperatures_of_step_in_celsius: The set temperature the building published per step, in °C; None
                holds the configured 20 °C, as a building without a modifier does.

        Returns:
            One column per output of :meth:`outputs` with a curve.
        """
        return pd.DataFrame(
            {
                0: cls.AIR_IN_CELSIUS if air_in_celsius is None else air_in_celsius,
                1: [20.0] * 5 if set_temperatures_of_step_in_celsius is None else set_temperatures_of_step_in_celsius,
                2: [1.0, 1.0, 1.0, 1.0, 0.0],
            }
        )

    @staticmethod
    def building() -> SimpleNamespace:
        """Return a stand-in carrying only what the Building's underheating KPI methods read, heated to 20 °C."""
        return SimpleNamespace(
            component_id=ComponentID("Building"),
            component_name="Building",
            TemperatureIndoorAir=Building.TemperatureIndoorAir,
            SetHeatingTemperatureOfStepInCelsius=Building.SetHeatingTemperatureOfStepInCelsius,
            set_heating_temperature_in_celsius=20.0,
            set_cooling_temperature_in_celsius=25.0,
            HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN=Building.HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN,
            HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE=Building.HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE,
            HEATING_SEASON_UNDERHEATING_HOURS_KPI=Building.HEATING_SEASON_UNDERHEATING_HOURS_KPI,
            HEATING_SEASON_UNDERHEATING_DEGREE_HOURS_KPI=Building.HEATING_SEASON_UNDERHEATING_DEGREE_HOURS_KPI,
            HEATING_SEASON_MINIMAL_AIR_TEMPERATURE_KPI=Building.HEATING_SEASON_MINIMAL_AIR_TEMPERATURE_KPI,
            HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE_KPI=Building.HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE_KPI,
            UNDERHEATING_TOLERANCE_IN_KELVIN=Building.UNDERHEATING_TOLERANCE_IN_KELVIN,
            UNDERHEATING_DEGREE_HOURS_KPI=Building.UNDERHEATING_DEGREE_HOURS_KPI,
            OVERHEATING_DEGREE_HOURS_KPI=Building.OVERHEATING_DEGREE_HOURS_KPI,
            OVERHEATING_THRESHOLD_IN_CELSIUS=Building.OVERHEATING_THRESHOLD_IN_CELSIUS,
            DEGREE_HOURS_UNIT=Building.DEGREE_HOURS_UNIT,
            heating_season_comfort=Building.heating_season_comfort,
            seconds_per_timestep=QUARTER_HOURLY,
            my_simulation_parameters=SimpleNamespace(seconds_per_timestep=QUARTER_HOURLY),
        )

    @classmethod
    def underheating(cls, *, air_in_celsius: List[float], set_temperatures_of_step_in_celsius: List[float]) -> Dict[str, Optional[float]]:
        """Return both families of underheating KPIs of a run, by name, read the way the Building reads them after a run.

        The set temperatures go through :meth:`Building.lowered_heating_set_temperatures_in_celsius`, then into the
        heating-season comfort and the whole-run degree-hours (:attr:`Building.UNDERHEATING_DEGREE_HOURS_KPI`).

        Args:
            air_in_celsius: The air temperature per step, in °C.
            set_temperatures_of_step_in_celsius: The set temperature the building published per step, in °C.

        Returns:
            The value of every underheating entry, by name.
        """
        building = cls.building()
        all_outputs = cls.outputs(with_curve=True)
        results = cls.results(air_in_celsius, set_temperatures_of_step_in_celsius)
        lowered = Building.lowered_heating_set_temperatures_in_celsius(building, all_outputs=all_outputs, postprocessing_results=results)
        entries = Building.heating_season_comfort_kpi_entries(
            building, all_outputs=all_outputs, postprocessing_results=results, lowered_heating_set_temperatures_in_celsius=lowered
        )
        entries += Building.get_building_temperature_deviation_from_set_temperatures(
            building, all_outputs[0], 0, results, [], lowered_heating_set_temperatures_in_celsius=lowered
        )
        return {entry.name: entry.value for entry in entries if "below its heating set temperature" in entry.name}


def test_the_building_publishes_its_heating_season_comfort_against_its_set_temperature_less_half_a_kelvin() -> None:
    """Catches a KPI read from the wrong column, against another threshold, or over steps outside the heating season."""
    building = HeatingSeasonStandIn.building()
    all_outputs = HeatingSeasonStandIn.outputs(with_curve=True)
    results = HeatingSeasonStandIn.results()
    entries = Building.heating_season_comfort_kpi_entries(
        building,
        all_outputs=all_outputs,
        postprocessing_results=results,
        lowered_heating_set_temperatures_in_celsius=Building.lowered_heating_set_temperatures_in_celsius(
            building, all_outputs=all_outputs, postprocessing_results=results
        ),
    )

    published: Dict[str, Tuple[str, Optional[float]]] = {entry.name: (entry.unit, entry.value) for entry in entries}
    below = "more than 0.5 K below its heating set temperature in the heating season"
    assert published == {
        f"Hours of building indoor air temperature {below}": ("h", pytest.approx(0.5)),
        f"Degree-hours of building indoor air temperature {below}": (Building.DEGREE_HOURS_UNIT, pytest.approx(0.375)),
        "Minimum building indoor air temperature in the heating season": ("°C", pytest.approx(18.5)),
        "5th percentile of building indoor air temperature in the heating season": ("°C", pytest.approx(18.575)),
    }


def test_a_room_held_at_a_night_setbacks_lowered_set_temperature_is_not_underheated() -> None:
    """Catches a night setback held exactly counted as underheating, against the configured set temperature.

    The room is held at 16 °C in the four heating-season steps. With the building's set temperature lowered by 4 K to
    16 °C in them, neither family counts a step. Against the unlowered 20 °C the same air lies 3.5 K below 19.5 °C,
    four quarter hours, 1 h and 3.5 K*h, and 3 K below 19 °C for the whole-run degree-hours, 3 K*h.
    """
    held_at_the_setback = [16.0, 16.0, 16.0, 16.0, 20.0]
    below = "more than 0.5 K below its heating set temperature in the heating season"

    lowered = HeatingSeasonStandIn.underheating(air_in_celsius=held_at_the_setback, set_temperatures_of_step_in_celsius=[16.0, 16.0, 16.0, 16.0, 20.0])
    unlowered = HeatingSeasonStandIn.underheating(air_in_celsius=held_at_the_setback, set_temperatures_of_step_in_celsius=[20.0] * 5)

    assert lowered == {
        f"Hours of building indoor air temperature {below}": 0.0,
        f"Degree-hours of building indoor air temperature {below}": 0.0,
        Building.UNDERHEATING_DEGREE_HOURS_KPI: 0.0,
    }
    assert unlowered == {
        f"Hours of building indoor air temperature {below}": pytest.approx(1.0),
        f"Degree-hours of building indoor air temperature {below}": pytest.approx(3.5),
        Building.UNDERHEATING_DEGREE_HOURS_KPI: pytest.approx(3.0),
    }


def test_the_energy_managers_raise_does_not_raise_the_underheating_threshold() -> None:
    """Catches a positive modifier counted: a room at 20 °C that misses a raise to 22 °C is not underheated.

    With the set temperature raised by 2 K in every step, the steps at 20.0 and 19.5 °C count nothing; 19.0 and 18.5 °C
    count against 19.5 °C as without the raise (0.5 h, 0.375 K*h). The whole-run degree-hours count against 19 °C:
    18.5 °C and the 15.0 °C step after the season, 0.5 K and 4 K for a quarter hour each, 1.125 K*h.
    """
    below = "more than 0.5 K below its heating set temperature in the heating season"

    raised = HeatingSeasonStandIn.underheating(air_in_celsius=HeatingSeasonStandIn.AIR_IN_CELSIUS, set_temperatures_of_step_in_celsius=[22.0] * 5)

    assert raised == {
        f"Hours of building indoor air temperature {below}": pytest.approx(0.5),
        f"Degree-hours of building indoor air temperature {below}": pytest.approx(0.375),
        Building.UNDERHEATING_DEGREE_HOURS_KPI: pytest.approx(1.125),
    }


def test_a_building_without_a_heating_curve_publishes_no_heating_season_comfort() -> None:
    """Catches comfort KPIs invented for a building that has no heating season, such as one cooled by an air conditioner alone."""
    entries = Building.heating_season_comfort_kpi_entries(
        HeatingSeasonStandIn.building(),
        all_outputs=HeatingSeasonStandIn.outputs(with_curve=False),
        postprocessing_results=HeatingSeasonStandIn.results().iloc[:, :2],
        lowered_heating_set_temperatures_in_celsius=np.full(5, 20.0),
    )

    assert not entries
