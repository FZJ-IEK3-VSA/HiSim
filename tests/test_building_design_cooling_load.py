"""Tests for the cooling a house needs on the days with the highest load (hisim/components/building/design_cooling_load.py)."""

import dataclasses
from typing import Any, ClassVar, Dict, Optional, Tuple

import numpy as np
import pytest

from hisim.components.building import BuildingConfig, BuildingModelParameters
from hisim.components.building.design_cooling_load import CoolingLoadYear, DesignCoolingLoad
from hisim.components.weather import LocationEnum, WeatherConfig
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.step import PreparedKind
from hisim.preparation.store import PreparedSeriesStore
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


class Given:
    """Houses for two people with the weather of their place in 2019."""

    HEATING_LIMIT_IN_CELSIUS: ClassVar[float] = 15.0
    DESIGN_TEMPERATURE_IN_CELSIUS: ClassVar[Dict[str, float]] = {
        "IE": -3.0, "NL": -10.0, "AACHEN": -7.0, "ES_B": 2.7, "ES_BI": 1.2, "ES_L": -2.8,
    }

    @classmethod
    def load_in_watt(cls, station: str, code: str, floor_area_in_m2: float, set_point_in_celsius: float, window_area_in_m2: Optional[float] = None) -> float:
        """Return the design cooling load of a TABULA house at a station."""
        design_in_celsius = cls.DESIGN_TEMPERATURE_IN_CELSIUS[station]
        building = BuildingConfig.for_tabula_code("Building", code, 1.0, floor_area_in_m2)
        building.heating_reference_temperature_in_celsius = design_in_celsius
        if window_area_in_m2 is not None:
            building.window_area_in_m2 = window_area_in_m2
        weather = WeatherConfig.for_location("Weather", LocationEnum[station], design_in_celsius)
        store = PreparedSeriesStore()
        PreparationPhase.run([weather, building], SimulationParameters.full_year(2019, 3600), store)
        series = store.result_for("Weather", PreparedKind.WEATHER_SERIES)
        gains = store.result_for("Building", PreparedKind.BUILDING_SOLAR_GAIN_SERIES)
        year = CoolingLoadYear(
            series.temperature_outside_in_celsius, gains.solar_gain_through_windows_in_watt, gains.solar_gain_through_opaque_elements_in_watt,
            series.previous_three_days_average_temperature_outside_in_celsius <= cls.HEATING_LIMIT_IN_CELSIUS,
        )
        return DesignCoolingLoad.in_watt(BuildingModelParameters(building), year, set_point_in_celsius=set_point_in_celsius, number_of_residents=2)

    @staticmethod
    def information(**fields: Any) -> BuildingModelParameters:
        """Return the Dutch terraced house as built, with the given fields of its configuration."""
        building = BuildingConfig.for_tabula_code("Building", "NL.N.TH.02.Gen.ReEx.001.001", 1.0, 110.0)
        building.heating_reference_temperature_in_celsius = -10.0
        return BuildingModelParameters(dataclasses.replace(building, **fields))

    @staticmethod
    def dark_days(*temperatures_in_celsius: float, heated: Tuple[int, ...] = ()) -> CoolingLoadYear:
        """Return days without sun, each of one temperature; those of the given positions lie in the heating season."""
        hourly_in_celsius = np.repeat(np.array(temperatures_in_celsius), 24)
        is_heated = np.repeat(np.isin(np.arange(len(temperatures_in_celsius)), heated), 24)
        return CoolingLoadYear(hourly_in_celsius, np.zeros_like(hourly_in_celsius), np.zeros_like(hourly_in_celsius), is_heated)


class TestTheLoadOfAHouse:
    """The load of whole houses over a real weather year."""

    @pytest.mark.parametrize(
        "station, code, floor_area_in_m2, window_area_in_m2, expected_in_watt",
        [
            ("IE", "IE.N.SFH.05.Gen.ReEx.001.001", 120.0, None, 0.0),
            ("IE", "IE.N.SFH.05.Gen.ReEx.001.003", 120.0, None, 938.0),
            ("NL", "NL.N.TH.02.Gen.ReEx.001.001", 110.0, None, 3887.0),
            ("NL", "NL.N.AB.02.Gen.ReEx.001.003", 75.0, None, 1826.0),
            ("AACHEN", "DE.N.SFH.05.Gen.ReEx.001.001", 121.2, None, 4087.0),
            ("AACHEN", "DE.N.SFH.05.Gen.ReEx.001.003", 121.2, 45.0, 3068.0),
            ("ES_B", "ES.ME.SFH.04.Gen.ReEx.001.001", 120.0, None, 4566.0),
            ("ES_B", "ES.ME.SFH.04.Gen.ReEx.001.003", 120.0, None, 2085.0),
            ("ES_B", "ES.ME.AB.04.Gen.ReEx.001.003", 75.0, None, 867.0),
            ("ES_BI", "ES.ME.AB.04.Gen.ReEx.001.001", 75.0, None, 1177.0),
            ("ES_L", "ES.ME.AB.04.Gen.ReEx.001.001", 75.0, None, 2459.0),
            ("ES_L", "ES.ME.SFH.04.Gen.ReEx.001.001", 120.0, None, 9315.0),
        ],
        ids=[
            "Dublin detached as built", "Dublin detached refurbished", "Amsterdam terraced as built", "Amsterdam flat refurbished",
            "Aachen detached as built", "Aachen refurbished with 45 m2 of windows", "Barcelona detached as built", "Barcelona detached refurbished",
            "Barcelona flat refurbished", "Bilbao flat as built", "Lleida flat as built", "Lleida detached as built",
        ],
    )
    def test_the_load_at_25_degrees(
        self, station: str, code: str, floor_area_in_m2: float, window_area_in_m2: Optional[float], expected_in_watt: float
    ) -> None:
        """Twelve houses whose sun on windows, walls and roof and whose radiation to the sky differ widely."""
        assert Given.load_in_watt(station, code, floor_area_in_m2, 25.0, window_area_in_m2) == pytest.approx(expected_in_watt, abs=2.0)

    def test_a_lower_set_point_needs_more_power(self) -> None:
        """The Dutch terraced house needs 3887 W at 25 °C and 4717 W at 23 °C."""
        assert Given.load_in_watt("NL", "NL.N.TH.02.Gen.ReEx.001.001", 110.0, 23.0) == pytest.approx(4717.0, abs=2.0)


class TestTheRules:
    """Which day counts and what heats the house, on days without sun."""

    def test_the_day_with_the_fourth_highest_load_counts(self) -> None:
        """Three days with a load change nothing, a fourth one does."""
        load_in_watt = [
            DesignCoolingLoad.in_watt(
                Given.information(), Given.dark_days(*([10.0] * 5 + [30.0, 10.0, 10.0, 10.0, 10.0] * hot_days)), set_point_in_celsius=25.0, number_of_residents=2,
            )
            for hot_days in (0, 3, 4)
        ]
        assert load_in_watt[0] == load_in_watt[1] == 0.0 and load_in_watt[2] > 1000.0

    def test_a_day_in_the_heating_season_does_not_count(self) -> None:
        """Of four equal hot days one lies in the heating season, so the fourth highest day has no load."""
        days = Given.dark_days(30.0, 30.0, 30.0, 30.0, heated=(1,))
        assert DesignCoolingLoad.in_watt(Given.information(), days, set_point_in_celsius=25.0, number_of_residents=2) == 0.0

    def test_the_hours_after_the_heating_season_do_not_cool_down_a_warm_house(self) -> None:
        """The load of a day is the same whether the hot days before it lie in the heating season or not."""
        inside, outside = Given.dark_days(*[30.0] * 9, heated=(0, 1, 2)), Given.dark_days(*[30.0] * 9)
        load = [DesignCoolingLoad.in_watt(Given.information(), days, set_point_in_celsius=25.0, number_of_residents=2) for days in (inside, outside)]
        assert load[0] == pytest.approx(load[1], rel=0.001) and load[0] > 1000.0

    def test_the_unit_removes_the_heat_of_people_and_devices(self) -> None:
        """At 25 °C outside the air's half of 400 W has to be removed whole; of the other half a part leaves through the warmer walls."""
        information = Given.information(sky_temperature_difference_in_kelvin=0.0)
        load_in_watt = DesignCoolingLoad(information).hourly_load_in_watt(Given.dark_days(*[25.0] * 20), 400.0, 25.0)
        assert 200.0 < load_in_watt[-1] < 400.0

    def test_the_sun_on_walls_and_roof_counts_like_the_sun_through_the_windows(self) -> None:
        """300 W through the walls and the roof need the unit 300 W through the windows need, and more than no sun does."""
        dark, sun_in_watt = Given.dark_days(*[30.0] * 9), np.full(9 * 24, 300.0)
        years = (
            dark,
            dataclasses.replace(dark, solar_gains_through_windows_in_watt=sun_in_watt),
            dataclasses.replace(dark, solar_gains_through_opaque_elements_in_watt=sun_in_watt),
        )
        load = [DesignCoolingLoad.in_watt(Given.information(), year, set_point_in_celsius=25.0, number_of_residents=2) for year in years]
        assert load[0] + 100.0 < load[1] == load[2]

    def test_the_heat_radiated_to_the_sky_makes_the_unit_smaller(self) -> None:
        """The house loses the sky term of its model parameters in every hour, so the unit removes less heat."""
        days = Given.dark_days(*[30.0] * 9)
        load = [
            DesignCoolingLoad.in_watt(
                Given.information(sky_temperature_difference_in_kelvin=difference), days, set_point_in_celsius=25.0, number_of_residents=2
            )
            for difference in (0.0, 11.0)
        ]
        sky_radiation_loss_in_watt = Given.information().sky_radiation_loss_in_watt
        assert sky_radiation_loss_in_watt > 50.0
        assert 0.5 * sky_radiation_loss_in_watt < load[0] - load[1] <= sky_radiation_loss_in_watt

    def test_a_house_below_the_set_point_is_not_cooled(self) -> None:
        """At 10 °C outside there is no load."""
        assert not DesignCoolingLoad(Given.information()).hourly_load_in_watt(Given.dark_days(10.0, 10.0), 400.0, 25.0).any()

    @pytest.mark.parametrize("floor_area_in_m2, number_of_residents, expected_in_watt", [(120.0, 2, 444.0), (120.0, 4, 488.0), (75.0, 1, 323.0)])
    def test_the_heat_of_people_and_devices(self, floor_area_in_m2: float, number_of_residents: int, expected_in_watt: float) -> None:
        """136 W for the dwelling, 2.2 W per m2 and 22 W per person."""
        assert DesignCoolingLoad.internal_gains_in_watt(floor_area_in_m2, number_of_residents) == pytest.approx(expected_in_watt)
