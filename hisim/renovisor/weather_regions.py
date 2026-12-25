"""Which weather station and outside design temperature a dwelling's location selects.

Ireland and the Netherlands have one station each, named by the country. Spain has one per province, named by
``home_inventory.location.region``, because a design temperature of -2.8 °C in Lleida and 2.7 °C in Barcelona cannot be
one number. :class:`WeatherRegions` holds that table; :class:`WeatherSite` is what the translator writes for a dwelling.

Nothing else in the package knows how a region is spelled. To key the table by postcode instead, change
:attr:`WeatherRegions.LOCATION_KEY` and :meth:`WeatherRegions.find` (the first two digits of a Spanish postcode are the
province, ``48`` is Bizkaia), and what a refusal offers as valid: :meth:`WeatherRegions.codes` and the message in
:meth:`WeatherRegions.problems`.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Tuple

from hisim.components.weather.config import LocationEnum
from hisim.renovisor.constants import DesignTemperatures
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import Problem, ProblemCode
from hisim.renovisor.translate_editor import TranslateError


@dataclass(frozen=True)
class WeatherRegion:
    """One region of a country and the weather its dwellings are simulated with.

    Args:
        code: The region as the request spells it, an ISO 3166-2 code such as ``ES-BI``.
        name: The region's name, for messages.
        station: The weather station, a member of HiSim's station catalogue.
        design_temperature_in_celsius: The outside temperature the heating system is sized for.
        design_temperature_source: Where that number is published.
        climate_zone: The winter climate zone of the building code at the station's height, one of the values of the
            contract's ``location.climate_zone``.
    """

    code: str
    name: str
    station: LocationEnum
    design_temperature_in_celsius: float
    design_temperature_source: str
    climate_zone: str


class WeatherRegions:
    """The countries whose weather is chosen by region, and their regions.

    Example: ``WeatherRegions.find("ES", {"region": "ES-BI"})`` is Bizkaia, simulated with Bilbao airport's weather and
    sized for 1.2 °C.
    """

    #: The key of ``home_inventory.location`` that names the region, and its request path.
    LOCATION_KEY: ClassVar[str] = "region"
    PATH: ClassVar[str] = f"{InventoryPaths.LOCATION}.{LOCATION_KEY}"

    #: The key of ``home_inventory.location`` that states the building's own winter climate zone.
    CLIMATE_ZONE_KEY: ClassVar[str] = "climate_zone"

    #: The guide prescribes its 99 % value for every building except hospitals, care homes and the like. It forbids
    #: reproduction, so only the values used are quoted.
    IDAE: ClassVar[str] = (
        "IDAE/ATECYR, 'Guía técnica: Condiciones climáticas exteriores de proyecto' (2010), 99 % winter value of the station, 1998-2007"
    )

    #: Country code -> its regions. A country that is missing here has one station, named by the country.
    #:
    #: Spain: the eleven provinces between Bilbao and Barcelona, one station each, at the
    #: guide's own station. The climate zone is CTE DB-HE Annex B's for the province at the station's height.
    BY_COUNTRY: ClassVar[Dict[str, Tuple[WeatherRegion, ...]]] = {
        "ES": (
            WeatherRegion("ES-B", "Barcelona", LocationEnum.ES_B, 2.7, IDAE, "C"),
            WeatherRegion("ES-BI", "Bizkaia", LocationEnum.ES_BI, 1.2, IDAE, "C"),
            WeatherRegion("ES-GI", "Girona", LocationEnum.ES_GI, -1.9, IDAE, "D"),
            WeatherRegion("ES-HU", "Huesca", LocationEnum.ES_HU, -2.5, IDAE, "D"),
            WeatherRegion("ES-L", "Lleida", LocationEnum.ES_L, -2.8, IDAE, "D"),
            WeatherRegion("ES-LO", "La Rioja", LocationEnum.ES_LO, -1.1, IDAE, "D"),
            WeatherRegion("ES-NA", "Navarra", LocationEnum.ES_NA, -2.0, IDAE, "D"),
            WeatherRegion("ES-SS", "Gipuzkoa", LocationEnum.ES_SS, 1.0, IDAE, "D"),
            WeatherRegion("ES-T", "Tarragona", LocationEnum.ES_T, 0.5, IDAE, "B"),
            WeatherRegion("ES-VI", "Álava", LocationEnum.ES_VI, -2.4, IDAE, "D"),
            WeatherRegion("ES-Z", "Zaragoza", LocationEnum.ES_Z, -1.1, IDAE, "D"),
        ),
    }

    @classmethod
    def countries_with_weather(cls) -> FrozenSet[str]:
        """Return the countries HiSim has a station and a design temperature for, one per country or one per region."""
        return frozenset(DesignTemperatures.BY_COUNTRY) | frozenset(cls.BY_COUNTRY)

    @classmethod
    def codes(cls, country: str) -> Tuple[str, ...]:
        """Return the region codes a request may state for a country, empty when the country has one station."""
        return tuple(region.code for region in cls.BY_COUNTRY.get(country, ()))

    @classmethod
    def find(cls, country: str, location: Mapping[str, Any]) -> Optional[WeatherRegion]:
        """Return the region a request's location names, or ``None`` when it names none of the country's.

        The code has to match exactly: ``es-bi`` and ``Bizkaia`` find nothing.

        Args:
            country: The dwelling's country code.
            location: The request's ``home_inventory.location``.

        Returns:
            The region, or ``None``.
        """
        stated = location.get(cls.LOCATION_KEY)
        return next((region for region in cls.BY_COUNTRY.get(country, ()) if region.code == stated), None)

    @classmethod
    def problems(cls, country: str, location: Mapping[str, Any]) -> List[Problem]:
        """Refuse a location without a known region in a country whose weather is chosen by region.

        Args:
            country: The dwelling's country code, one HiSim accepts.
            location: The request's ``home_inventory.location``.

        Returns:
            One problem listing the valid codes: ``required.missing`` without a region and
            ``location.region.unsupported`` with an unknown one. Nothing for a country with one station, whose region
            may be any text.
        """
        codes = cls.codes(country)
        if not codes or cls.find(country, location) is not None:
            return []
        stated = location.get(cls.LOCATION_KEY)
        valid = ", ".join(f"{region.code} ({region.name})" for region in cls.BY_COUNTRY[country])
        if stated is None:
            code = ProblemCode.REQUIRED_MISSING
            reason = f"'{cls.PATH}' is required for a dwelling in {country}: it selects the weather and the design temperature"
        else:
            code = ProblemCode.LOCATION_REGION_UNSUPPORTED
            reason = f"HiSim has no weather for the region {stated!r} of {country}"
        return [Problem(path=cls.PATH, code=code, message=f"{reason}. Valid: {valid}", accepted=codes)]

    @classmethod
    def climate_zone_remark(cls, region: WeatherRegion, location: Mapping[str, Any]) -> str:
        """Return the sentence for a house whose climate zone is not its station's, or an empty string.

        The building code sets the zone by province and height, so a house in the hills can be in a colder zone than the
        station in the valley. Example: a house of zone ``E`` in Huesca runs on the airfield's weather of zone ``D``. Its
        heating demand is then too low, and the reader should know.

        Args:
            region: The region the dwelling is in.
            location: The request's ``home_inventory.location``.

        Returns:
            The sentence with a leading ``"; "``, or ``""`` when the zones agree or the request states none.
        """
        zone = location.get(cls.CLIMATE_ZONE_KEY)
        if zone is None or zone == region.climate_zone:
            return ""
        return (
            f"; the house is stated in climate zone {zone} and the station lies in zone {region.climate_zone}, "
            "so the weather and the design temperature at the house may differ from the simulated ones"
        )


@dataclass(frozen=True)
class WeatherSite:
    """The station and the design temperature the translator writes for one dwelling, and what the report says of them.

    Args:
        station: The ``LocationEnum`` name ``Weather.for_location`` takes.
        design_temperature_in_celsius: The outside temperature the heating system is sized for.
        design_temperature_origin: The phrase naming that number and its source in the mapping report.
        path: The request path that selected the station.
        value: What the request states there.
        note: The mapping report's note on that path.
    """

    station: str
    design_temperature_in_celsius: float
    design_temperature_origin: str
    path: str
    value: str
    note: str

    #: The origin of every station's data, which its licence asks to be named.
    DATASET: ClassVar[str] = "Open-Meteo's hourly weather of 2019 (CC BY 4.0, https://open-meteo.com/)"

    @classmethod
    def of(cls, country: str, location: Mapping[str, Any]) -> "WeatherSite":
        """Return the site of a dwelling: its region's in a country with regions, else the country's one station.

        Args:
            country: The dwelling's country code.
            location: The request's ``home_inventory.location``.

        Returns:
            The site.

        Raises:
            TranslateError: When the region, the station or the design temperature is missing, all of which the request
                validation refuses first.
        """
        if WeatherRegions.codes(country):
            region = WeatherRegions.find(country, location)
            if region is None:
                raise TranslateError(
                    f"no weather region for {location.get(WeatherRegions.LOCATION_KEY)!r} in '{country}'",
                    "the request validation refuses a missing or unknown region (WeatherRegions.problems)",
                )
            return cls(
                station=region.station.name,
                design_temperature_in_celsius=region.design_temperature_in_celsius,
                design_temperature_origin=(
                    f"the outside design temperature of {region.code}, {region.name} ({region.design_temperature_source})"
                ),
                path=WeatherRegions.PATH,
                value=region.code,
                note=(
                    f"one weather station per region, here {region.station.value[0]}; {cls.DATASET}"
                    f"{WeatherRegions.climate_zone_remark(region, location)}"
                ),
            )
        if country not in LocationEnum.__members__:
            raise TranslateError(
                f"no weather station of LocationEnum is named '{country}'",
                "the request validation and HiSim's station catalogue disagree, which the request validation should have caught",
            )
        design_temperature = DesignTemperatures.BY_COUNTRY.get(country)
        if design_temperature is None:
            raise TranslateError(
                f"no reviewed outside design temperature for country '{country}'",
                "Weather.for_location requires one since the weather owns that sizing fact (HiSim #771); add the "
                "country to DesignTemperatures.BY_COUNTRY with its source rather than sizing for Aachen's -7 °C",
            )
        return cls(
            station=country,
            design_temperature_in_celsius=design_temperature,
            design_temperature_origin=(
                f"the reviewed outside design temperature of {country} (DesignTemperatures.BY_COUNTRY, to be reviewed)"
            ),
            path=InventoryPaths.COUNTRY,
            value=country,
            note=f"this country has one weather station; {cls.DATASET}",
        )
