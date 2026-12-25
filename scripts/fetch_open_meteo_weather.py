#!/usr/bin/env python3
r"""Download one place's hourly weather year from Open-Meteo and write it as a weather file HiSim reads.

The files under ``hisim/inputs/weather/open_meteo/`` were made with it; their README lists the command of each. It needs
no account. Open-Meteo's free service is for non-commercial use; the data is licensed CC BY 4.0.

Example::

    python scripts/fetch_open_meteo_weather.py --name "Bilbao airport" --latitude 43.298 --longitude -2.906 \
        --elevation 39 --utc-offset 1 --directory hisim/inputs/weather/open_meteo/spain
"""

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional


class OpenMeteoYear:
    """One weather year of one place: the request, and the file HiSim's ``OPEN_METEO`` reader reads."""

    #: The service for past weather.
    ADDRESS: ClassVar[str] = "https://archive-api.open-meteo.com/v1/archive"

    #: The weather model: ECMWF's operational forecast model at 9 km, which Open-Meteo has from 2017 on.
    MODEL: ClassVar[str] = "ecmwf_ifs"

    #: The file's column -> Open-Meteo's variable. The unit is the one the reader expects: °C, %, hPa, m/s, degrees and
    #: W/m2. The irradiances are on a horizontal surface and are means of the hour before the time stamp.
    VARIABLE_OF_COLUMN: ClassVar[Mapping[str, str]] = {
        "temperature": "temperature_2m",
        "relative_humidity": "relative_humidity_2m",
        "pressure": "surface_pressure",
        "wind_speed": "wind_speed_10m",
        "wind_direction": "wind_direction_10m",
        "global_irradiance": "shortwave_radiation",
        "direct_irradiance": "direct_radiation",
    }

    @classmethod
    def address_of(cls, *, latitude_in_degrees: float, longitude_in_degrees: float, elevation_in_m: float, year: int) -> str:
        """Return the request for one place and year, with the temperature corrected to the given elevation, in UTC."""
        return f"{cls.ADDRESS}?" + urllib.parse.urlencode(
            {
                "latitude": latitude_in_degrees,
                "longitude": longitude_in_degrees,
                "elevation": elevation_in_m,
                "start_date": f"{year}-01-01",
                "end_date": f"{year}-12-31",
                "hourly": ",".join(cls.VARIABLE_OF_COLUMN.values()),
                "wind_speed_unit": "ms",
                "timezone": "GMT",
                "models": cls.MODEL,
            }
        )

    @classmethod
    def file_text(cls, answer: Mapping[str, Any], *, name: str, latitude_in_degrees: float, longitude_in_degrees: float, utc_offset_in_hours: int) -> str:
        """Return the weather file of one answer: the place's header, then one row per hour, values as delivered.

        Example: the first hour of Bilbao becomes ``2019,1,1,0,0,`` followed by the seven values.

        Args:
            answer: Open-Meteo's answer, parsed from JSON.
            name: The place's name, which the file's header states.
            latitude_in_degrees: The place's latitude, as asked for, not the grid cell's.
            longitude_in_degrees: The place's longitude, likewise.
            utc_offset_in_hours: How far the place's standard time is ahead of UTC. The rows stay in UTC.

        Returns:
            The text of the CSV file.

        Raises:
            ValueError: If a value is missing.
        """
        hourly: Dict[str, List[Any]] = answer["hourly"]
        lines = ["location,longitude,latitude,utc_offset_in_hours", f"{name},{longitude_in_degrees},{latitude_in_degrees},{utc_offset_in_hours}"]
        lines.append(",".join(["year", "month", "day", "hour", "minute", *cls.VARIABLE_OF_COLUMN]))
        columns = [hourly[variable] for variable in cls.VARIABLE_OF_COLUMN.values()]
        for stamp, *values in zip(hourly["time"], *columns, strict=True):
            if None in values:
                raise ValueError(f"Open-Meteo has no complete weather for {name} at {stamp}: {values}")
            date, clock = stamp.split("T")
            lines.append(",".join(str(value) for value in [*(int(part) for part in (*date.split("-"), *clock.split(":"))), *values]))
        return "\n".join(lines) + "\n"

    @staticmethod
    def file_name(*, name: str, latitude_in_degrees: float, longitude_in_degrees: float, year: int) -> str:
        """Return the file's name, e.g. ``bilbao-airport_43.298_-2.906_2019.csv``; HiSim reads the place and the year from it."""
        return f"{name.lower().replace(' ', '-')}_{latitude_in_degrees}_{longitude_in_degrees}_{year}.csv"


def main(argv: Optional[List[str]] = None) -> int:
    """Download one place's year and write its file."""
    parser = argparse.ArgumentParser(description="Download one place's hourly weather year from Open-Meteo as a HiSim weather file.")
    parser.add_argument("--name", required=True, help="the place's name in plain letters, e.g. 'Bilbao airport'")
    parser.add_argument("--latitude", required=True, type=float, help="in degrees")
    parser.add_argument("--longitude", required=True, type=float, help="in degrees")
    parser.add_argument("--elevation", required=True, type=float, help="in m above sea level")
    parser.add_argument("--utc-offset", required=True, type=int, help="how many hours the place's standard time is ahead of UTC")
    parser.add_argument("--year", type=int, default=2019)
    parser.add_argument("--directory", required=True, type=Path, help="where the file goes")
    arguments = parser.parse_args(argv)
    place = {"latitude_in_degrees": arguments.latitude, "longitude_in_degrees": arguments.longitude}
    address = OpenMeteoYear.address_of(**place, elevation_in_m=arguments.elevation, year=arguments.year)
    with urllib.request.urlopen(address, timeout=120) as answer:
        text = OpenMeteoYear.file_text(json.load(answer), name=arguments.name, **place, utc_offset_in_hours=arguments.utc_offset)
    path = arguments.directory / OpenMeteoYear.file_name(name=arguments.name, **place, year=arguments.year)
    arguments.directory.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(f"{path}\n{address}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
