"""The shipped Open-Meteo weather files: the catalogue names them, their climate is the place's, and the script writes their format."""

import csv
import hashlib
import pathlib
import re
from typing import ClassVar, Dict, List, Tuple

import pytest

from hisim.components.weather import LocationEnum
from hisim.components.weather.calculation import WeatherDataSourceEnum
from scripts.fetch_open_meteo_weather import OpenMeteoYear


class ShippedFiles:
    """The Open-Meteo files HiSim ships and the stations of the catalogue that name them."""

    DIRECTORY: ClassVar[pathlib.Path] = pathlib.Path(__file__).resolve().parent.parent / "hisim" / "inputs" / "weather" / "open_meteo"

    #: Station -> heating degree days below 15 °C the station itself measured in 2019 (NOAA, ISD-Lite), and the yearly global
    #: sun of 2019 in kWh/m2: measured at Dublin Airport and Schiphol, PVGIS-SARAH3 in Spain.
    CLIMATE: ClassVar[Dict[str, Tuple[float, float]]] = {
        "IE": (2021, 957),
        "NL": (1773, 1109),
        "ES_BI": (930, 1331),
        "ES_SS": (846, 1346),
        "ES_VI": (1782, 1469),
        "ES_NA": (1621, 1562),
        "ES_LO": (1295, 1621),
        "ES_HU": (1473, 1784),
        "ES_Z": (1023, 1772),
        "ES_L": (1252, 1780),
        "ES_T": (813, 1746),
        "ES_GI": (1190, 1687),
        "ES_B": (622, 1710),
    }

    @classmethod
    def path_of(cls, station: LocationEnum) -> pathlib.Path:
        """Return the file a station of the catalogue names."""
        _, _, country, file_name, _ = station.value
        return cls.DIRECTORY / country / file_name

    @classmethod
    def rows_of(cls, station: LocationEnum) -> List[Dict[str, str]]:
        """Return the hourly rows of a station's file."""
        return list(csv.DictReader(cls.path_of(station).read_text(encoding="utf-8").splitlines()[2:]))


@pytest.mark.base
def test_the_catalogue_names_every_file_and_the_readme_describes_it() -> None:
    """A file without a station, a station without a checked climate and an edited file are each found here."""
    stations = [station for station in LocationEnum if station.value[4] is WeatherDataSourceEnum.OPEN_METEO]
    readme = (ShippedFiles.DIRECTORY / "README.md").read_text(encoding="utf-8")

    assert {station.name for station in stations} == set(ShippedFiles.CLIMATE)
    assert {ShippedFiles.path_of(station) for station in stations} == set(ShippedFiles.DIRECTORY.glob("*/*.csv"))
    for station in stations:
        digest = hashlib.sha256(ShippedFiles.path_of(station).read_bytes()).hexdigest()[:16]
        assert re.search(rf"\| `{station.name}` \|.*`{digest}` \|", readme), station.name


@pytest.mark.base
@pytest.mark.parametrize("name", ShippedFiles.CLIMATE)
def test_the_weather_is_that_of_the_place(name: str) -> None:
    """The degree days lie within 15 % of the station's measurements and the sun within 5 % of the comparison."""
    measured_degree_days, satellite_sun_in_kilowatt_hour_per_m2 = ShippedFiles.CLIMATE[name]
    rows = ShippedFiles.rows_of(LocationEnum[name])

    degree_days = sum(max(0.0, 15.0 - float(row["temperature"])) for row in rows) / 24
    sun_in_kilowatt_hour_per_m2 = sum(float(row["global_irradiance"]) for row in rows) / 1000

    assert len(rows) == 8760
    assert degree_days == pytest.approx(measured_degree_days, rel=0.15)
    assert sun_in_kilowatt_hour_per_m2 == pytest.approx(satellite_sun_in_kilowatt_hour_per_m2, rel=0.05)


@pytest.mark.base
class TestTheScript:
    """``scripts/fetch_open_meteo_weather.py``, without its download."""

    #: Two hours of an answer, each value naming its variable.
    ANSWER: ClassVar[Dict[str, Dict[str, list]]] = {
        "hourly": {
            "time": ["2019-01-01T00:00", "2019-01-01T01:00"],
            "temperature_2m": [3.4, 3.7],
            "relative_humidity_2m": [98, 99],
            "surface_pressure": [1029.1, 1028.9],
            "wind_speed_10m": [1.8, 1.65],
            "wind_direction_10m": [180, 166],
            "shortwave_radiation": [0.0, 5.0],
            "direct_radiation": [0.0, 2.0],
        }
    }

    def test_an_answer_becomes_a_file(self) -> None:
        """The header names the place, longitude first, and each hour is one row of the values as delivered."""
        text = OpenMeteoYear.file_text(self.ANSWER, name="Bilbao airport", latitude_in_degrees=43.298, longitude_in_degrees=-2.906, utc_offset_in_hours=1)

        assert text.splitlines() == [
            "location,longitude,latitude,utc_offset_in_hours",
            "Bilbao airport,-2.906,43.298,1",
            "year,month,day,hour,minute,temperature,relative_humidity,pressure,wind_speed,wind_direction,global_irradiance,direct_irradiance",
            "2019,1,1,0,0,3.4,98,1029.1,1.8,180,0.0,0.0",
            "2019,1,1,1,0,3.7,99,1028.9,1.65,166,5.0,2.0",
        ]

    def test_a_missing_value_is_refused(self) -> None:
        """An hour Open-Meteo has no value for must not reach a file."""
        answer = {"hourly": {**self.ANSWER["hourly"], "surface_pressure": [1029.1, None]}}

        with pytest.raises(ValueError, match="no complete weather for Bilbao airport at 2019-01-01T01:00"):
            OpenMeteoYear.file_text(answer, name="Bilbao airport", latitude_in_degrees=43.298, longitude_in_degrees=-2.906, utc_offset_in_hours=1)

    def test_the_request_states_the_model_the_units_and_the_clock(self) -> None:
        """Without them Open-Meteo picks a model by itself and gives the wind in km/h."""
        address = OpenMeteoYear.address_of(latitude_in_degrees=43.298, longitude_in_degrees=-2.906, elevation_in_m=39, year=2019)

        for part in ("latitude=43.298", "longitude=-2.906", "elevation=39", "start_date=2019-01-01", "end_date=2019-12-31"):
            assert part in address
        for part in ("wind_speed_unit=ms", "timezone=GMT", "models=ecmwf_ifs"):
            assert part in address

    def test_the_file_name_states_the_place_and_the_year(self) -> None:
        """The catalogue's coordinates and the weather year of ``result.json`` are read from it."""
        name = OpenMeteoYear.file_name(name="Bilbao airport", latitude_in_degrees=43.298, longitude_in_degrees=-2.906, year=2019)

        assert name == "bilbao-airport_43.298_-2.906_2019.csv"
