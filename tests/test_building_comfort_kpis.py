"""The Building's two degree-hour KPIs under fixed names (hisim-sska, renovisorissues #29), and its heating-season comfort.

The RenoVisor comfort grades read them by name, so the names must not depend on the setpoints;
the heating sum ignores the first kelvin below the setpoint (controller ripple), and the summer sum
is taken against 26 °C, not against the cooling setpoint. The two sums are pure functions of a
temperature series and are tested as such; one test goes through the Building's KPI method, called
on a stand-in carrying only the attributes it reads, which keeps it free of weather data and sizing.

The heating-season comfort (:meth:`Building.heating_season_comfort`) counts only the days the heating curve heats:
the hours and degree-hours below a threshold, the minimum and the 5th percentile of the air. It is tested as a pure
function over a table, and once through its KPI method on a stand-in.

Scope: nothing here runs a simulation. The chain Building -> all_kpis.json -> KpiBuilder ->
result.json over a real full year is left to a slow job (bead hisim-evw9).
"""

import math
from types import SimpleNamespace
from typing import ClassVar, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.building.building import Building, HeatingSeasonComfort, degree_hours_above, degree_hours_below
from hisim.components.heating_curve import HeatingCurveController
from hisim.config import ComponentID

pytestmark = pytest.mark.base

#: One hour and one quarter of an hour, in seconds.
HOURLY = 3600
QUARTER_HOURLY = 900


def kpis_of(temperatures: List[float], set_heating: float = 20.0, set_cooling: float = 25.0) -> Dict[str, float]:
    """Return the building KPIs of an hourly indoor air temperature series, by name."""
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
    entries = Building.get_building_temperature_deviation_from_set_temperatures(stand_in, output, 0, frame, [])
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


@pytest.mark.parametrize(("air_in_celsius", "is_heating_season", "threshold_in_celsius", "seconds_per_timestep", "expected"), HeatingSeasonComfortCases.CASES)
def test_heating_season_comfort_counts_only_heating_season_steps_below_the_threshold(
    air_in_celsius: List[float], is_heating_season: List[bool], threshold_in_celsius: float, seconds_per_timestep: int, expected: HeatingSeasonComfort
) -> None:
    """Catches a step outside the season counted, a step at the threshold counted, a wrong step weight or percentile."""
    comfort = Building.heating_season_comfort(
        air_temperatures_in_celsius=np.array(air_in_celsius),
        is_heating_season=np.array(is_heating_season),
        threshold_in_celsius=threshold_in_celsius,
        seconds_per_timestep=seconds_per_timestep,
    )

    assert comfort.hours_below_threshold_in_hours == pytest.approx(expected.hours_below_threshold_in_hours)
    assert comfort.degree_hours_below_threshold_in_kelvin_hours == pytest.approx(expected.degree_hours_below_threshold_in_kelvin_hours)
    for value, expected_value in (
        (comfort.minimal_air_temperature_in_celsius, expected.minimal_air_temperature_in_celsius),
        (comfort.fifth_percentile_air_temperature_in_celsius, expected.fifth_percentile_air_temperature_in_celsius),
    ):
        assert value == (None if expected_value is None else pytest.approx(expected_value))


class HeatingSeasonStandIn:
    """A run of a building and its heating curve, reduced to the outputs and results the comfort KPIs read."""

    @staticmethod
    def outputs(*, with_curve: bool) -> List[cp.ComponentOutput]:
        """Return the outputs of the run: the building's air temperature and, with a curve, its heating season.

        Args:
            with_curve: Whether the building has a heating curve.

        Returns:
            The outputs, in the order of the result columns of :meth:`results`.
        """
        outputs = [
            cp.ComponentOutput("Building", Building.TemperatureIndoorAir, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, component_id=ComponentID("Building"))
        ]
        if with_curve:
            outputs.append(
                cp.ComponentOutput(
                    "HeatingCurve", HeatingCurveController.HeatingSeason, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("HeatingCurve")
                )
            )
        return outputs

    @staticmethod
    def results() -> pd.DataFrame:
        """Return five quarter-hour steps: four in the heating season, 20.0, 19.0, 19.5, 18.5 °C, and a 15.0 °C step after it."""
        return pd.DataFrame({0: [20.0, 19.0, 19.5, 18.5, 15.0], 1: [1.0, 1.0, 1.0, 1.0, 0.0]})

    @staticmethod
    def building() -> SimpleNamespace:
        """Return a stand-in carrying only what :meth:`Building.heating_season_comfort_kpi_entries` reads, heated to 20 °C."""
        return SimpleNamespace(
            component_id=ComponentID("Building"),
            component_name="Building",
            TemperatureIndoorAir=Building.TemperatureIndoorAir,
            set_heating_temperature_in_celsius=20.0,
            HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN=Building.HEATING_SEASON_UNDERHEATING_TOLERANCE_IN_KELVIN,
            HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE=Building.HEATING_SEASON_AIR_TEMPERATURE_PERCENTILE,
            DEGREE_HOURS_UNIT=Building.DEGREE_HOURS_UNIT,
            heating_season_comfort=Building.heating_season_comfort,
            my_simulation_parameters=SimpleNamespace(seconds_per_timestep=900),
        )


def test_the_building_publishes_its_heating_season_comfort_against_its_set_temperature_less_half_a_kelvin() -> None:
    """Catches a KPI read from the wrong column, against another threshold, or over steps outside the heating season."""
    entries = Building.heating_season_comfort_kpi_entries(
        HeatingSeasonStandIn.building(), all_outputs=HeatingSeasonStandIn.outputs(with_curve=True), postprocessing_results=HeatingSeasonStandIn.results()
    )

    published: Dict[str, Tuple[str, Optional[float]]] = {entry.name: (entry.unit, entry.value) for entry in entries}
    below = "more than 0.5 K below its heating set temperature in the heating season"
    assert published == {
        f"Hours of building indoor air temperature {below}": ("h", pytest.approx(0.5)),
        f"Degree-hours of building indoor air temperature {below}": (Building.DEGREE_HOURS_UNIT, pytest.approx(0.375)),
        "Minimum building indoor air temperature in the heating season": ("°C", pytest.approx(18.5)),
        "5th percentile of building indoor air temperature in the heating season": ("°C", pytest.approx(18.575)),
    }


def test_a_building_without_a_heating_curve_publishes_no_heating_season_comfort() -> None:
    """Catches comfort KPIs invented for a building that has no heating season, such as one cooled by an air conditioner alone."""
    entries = Building.heating_season_comfort_kpi_entries(
        HeatingSeasonStandIn.building(), all_outputs=HeatingSeasonStandIn.outputs(with_curve=False), postprocessing_results=HeatingSeasonStandIn.results()
    )

    assert entries == []
