"""Configuration of a building *archetype* for the modular household model.

An *archetype* is a standardized building type with predefined thermal and
electrical characteristics.  An :class:`ArcheTypeConfig` does **not** store the
underlying physics quantities itself; instead it identifies the building and
the downstream :class:`~hisim.components.building.Building` component resolves
the predefined characteristics from the EPISCOPE/TABULA building-typology
database.  Concretely, the envelope U-values (W/m\u00b2K), the surface areas
(m\u00b2), the heat-capacity class, and hence the normative heating load are
looked up from the TABULA table via ``building_code``; the occupancy schedules
and internal electrical loads are likewise not modelled here but supplied by
the load-profile generator (LPG) household identifiers in ``lpg_households``.

Supported archetypes
--------------------

``building_code`` follows the TABULA generic-example scheme
``<CC>.N.<TYPE>.<band>.Gen.ReEx.001.<variant>``:

- ``<CC>`` -- ISO country code of the typology dataset (e.g. ``DE``, ``IE``,
  ``AT``); the processed table ships with several European countries.
- ``<TYPE>`` -- building typology: ``SFH`` (single-family house), ``TH``
  (terraced house), ``MFH`` (multi-family house) or ``AB`` (apartment block).
- ``<band>`` -- two-digit TABULA construction-year age band.
- ``<variant>`` -- refurbishment level: ``.001`` existing / unrenovated,
  ``.002`` usual refurbishment, ``.003`` advanced refurbishment.

The named German reference factory :meth:`ArcheTypeConfig.german_reference_house` builds the
German single-family house ``DE.N.SFH.05.Gen.ReEx.001.002``, age band ``05``
(construction years 1958-1968), in the usual-refurbishment variant. The bare
``building_code`` field defaults to ``None``: it is refused when
:meth:`ArcheTypeConfig.resolved` is called, because every country-specific field
is derived from it.

Country-specific fields
-----------------------

``weather_location``, ``weather_try_region``, ``building_postal_code``,
``building_location``, ``coordinates_latitude`` and ``coordinates_longitude``
are left unset by the class. :meth:`ArcheTypeConfig.resolved` derives them from
the country prefix of ``building_code`` and from the station's entry in
:class:`~hisim.components.weather.config.LocationEnum`, and logs each derived
field with its source. A TRY region exists only for a German DWD test-reference-year
station; every other country keeps ``None``. A postal code is pinned only for
``LocationEnum.AACHEN``, and coordinates are derived only for
``LocationEnum.AACHEN`` and the ``NSRDB_15MIN`` and ``OPEN_METEO`` stations; all other stations (including
the fifteen regional German DWD TRY stations) keep ``None`` by design. The former
Aachen site values live as pinned class constants that the named German reference
factory and the derivation read, not as class field defaults.

Parameter units
---------------

- ``pv_azimuth``, ``pv_tilt`` -- degrees (azimuth clockwise from north,
  valid range 0°-360°; tilt from the horizontal plane, valid range
  0°-90°); see the class docstring.
- ``pv_rooftop_capacity_in_kilowatt`` -- installed PV peak power in kW.
- ``pv_rooftop_generation_in_kilowatthour`` -- PV energy yield in kWh.
- ``conditioned_floor_area_in_m2`` -- conditioned (heated) floor area in m\u00b2.
- ``number_of_dwellings_per_building`` -- dwelling count (dimensionless).
- ``norm_heating_load_in_kilowatt`` -- normative heating load in kW.
- ``building_density_within_buffer_area_of_100m_radius`` -- built-up fraction
  within a 100 m buffer (dimensionless, 0-1).
- ``nearest_neighbor_distance_m`` -- distance to the nearest neighbouring
  building in metres.
- ``construction_year`` -- calendar year of construction (CE).
- ``coordinates_latitude``, ``coordinates_longitude`` -- geographic
  coordinates in decimal degrees.
- ``weather_location`` -- a member name of ``LocationEnum``, or a free label
  when ``weather_filepath`` and ``weather_datasource`` are stated (dimensionless).
- ``weather_try_region`` -- the dimensionless index of a German DWD TRY region,
  or ``None`` for every other weather source.

Physical assumptions
--------------------

The thermal behaviour is computed by a dynamic single-node RC model following
EN ISO 13790 (implemented in :class:`~hisim.components.building.Building`),
not by a steady-state energy balance: the building's thermal mass is
integrated over each simulation time step.  Results are therefore dependent
on the selected climate zone (``weather_location`` / ``weather_try_region``)
and on the simulation time resolution.  Envelope and thermal-mass parameters
are those of the TABULA archetype selected by ``building_code``; this config
holds no per-element U-value overrides.

References
----------
The envelope U-values, surface areas and heat-capacity data resolved from
``building_code`` originate from the EPISCOPE/TABULA building-typology
project; the underlying datasets and web tool are available at
https://episcope.eu/building-typology/webtool/. The dynamic single-node RC
thermal model follows EN ISO 13790 (implemented in
:class:`~hisim.components.building.Building`).
"""

import difflib
import re
from dataclasses import asdict, dataclass, field, fields
from typing import ClassVar, Dict, List, Optional, Tuple, Union, cast

from dataclasses_json import dataclass_json
from pylpg.lpgdata import Households
from pylpg.lpgpythonbindings import JsonReference

from hisim import log
from hisim.components.building.information import BuildingInformation
from hisim.components.weather.calculation import WeatherDataSourceEnum
from hisim.components.weather.config import LocationEnum, WeatherConfig


@dataclass(frozen=True)
class StationCoordinates:
    """A weather station's latitude and longitude in decimal degrees, read from its catalogue file name."""

    latitude_in_degrees: float
    longitude_in_degrees: float


@dataclass_json
@dataclass
class ArcheTypeConfig:
    """Configuration of a single building *archetype* for the modular household.

    An *archetype* is a standardized building type. This dataclass does **not**
    store the underlying physics quantities itself; it identifies the building
    and the downstream :class:`~hisim.components.building.Building` component
    resolves the predefined envelope characteristics (U-values in W/m²K, surface
    areas in m², heat-capacity class and normative heating load) from the
    EPISCOPE/TABULA building-typology table via ``building_code``. The occupancy
    schedules and internal electrical loads are likewise supplied by the Load
    Profile Generator (LPG) household profile names in ``lpg_households``, not
    modelled here. See the module docstring for the full physical-assumptions
    and parameter-units reference.

    Instead this config holds the identifying and geometric quantities the
    downstream resolution needs. The country-specific fields have no class
    default: :meth:`resolved` derives them from ``building_code`` and the
    weather station's :class:`~hisim.components.weather.config.LocationEnum`
    entry, and refuses a configuration that names no ``building_code``. The
    German reference house is built by the named factory
    :meth:`german_reference_house`, which keeps the former Aachen values
    identical but never makes them a class default.

    - ``building_code`` (required): TABULA archetype code selecting country,
      building type, age band and refurbishment level -- the source of the
      envelope U-values and of every country-specific field below.
    - ``conditioned_floor_area_in_m2`` (default ``121.2``): conditioned (heated)
      floor area in m².
    - ``number_of_dwellings_per_building`` (default ``1``): dwelling count.
    - ``norm_heating_load_in_kilowatt`` (default ``None``): optional normative
      heating load in kW; when ``None`` it is derived from the TABULA archetype.
    - ``construction_year`` (default ``1964``): calendar year of construction.
    - ``weather_location``, ``weather_try_region``, ``building_postal_code``,
      ``building_location``, ``coordinates_latitude`` and
      ``coordinates_longitude`` (all default ``None``): derived by
      :meth:`resolved`. A TRY region exists only for a German DWD TRY station;
      postal code is pinned only for ``LocationEnum.AACHEN`` and coordinates
      only for ``LocationEnum.AACHEN``, ``NSRDB_15MIN`` and ``OPEN_METEO`` stations (all other
      stations keep ``None``).
    - ``lpg_households`` (default ``["CHR01_Couple_both_at_Work"]``): LPG
      household profile names; listing several stacks distinct households in one
      building for multi-family modelling.

    Photovoltaic orientation is given by two angle fields whose values are
    always expressed in **degrees**, never radians. This matches the convention
    used by the downstream PV component
    (:class:`~hisim.components.generic_pv_system.PVSystemConfig`), which
    interprets azimuth "from north in °" and tilt "from horizontal":

    - ``pv_azimuth``: panel azimuth angle in degrees, measured clockwise from
      north. The default ``180`` corresponds to a south-facing panel.
    - ``pv_tilt``: panel tilt angle in degrees from the horizontal plane. The
      default ``30`` corresponds to a 30° tilt.
    - ``pv_rooftop_capacity_in_kilowatt`` / ``pv_rooftop_generation_in_kilowatthour``
      (default ``None`` / ``None``): optional PV peak power in kW and annual
      energy yield in kWh.

    Callers must pass these values in degrees; do not mix degrees and radians.

    A minimal usage example::

        >>> from hisim.building_sizer_utils.interface_configs.archetype_config import (
        ...     ArcheTypeConfig,
        ... )
        >>> archetype = ArcheTypeConfig.german_reference_house()  # doctest: +ELLIPSIS
        IFO:ArcheTypeConfig for 'DE.N.SFH.05.Gen.ReEx.001.002': derived ...
        >>> archetype = ArcheTypeConfig(  # an Irish house: Dublin weather, no TRY region
        ...     building_code="IE.N.SFH.05.Gen.ReEx.001.001",
        ... ).resolved()  # doctest: +ELLIPSIS
        IFO:ArcheTypeConfig for 'IE.N.SFH.05.Gen.ReEx.001.001': derived ...

    """

    building_name: str = "BUI1"
    building_id: str = "default_building"
    #: PV panel azimuth in degrees, measured clockwise from north (180° = south).
    pv_azimuth: float = 180
    #: PV panel tilt in degrees from the horizontal plane.
    pv_tilt: float = 30
    pv_rooftop_capacity_in_kilowatt: Optional[float] = None
    pv_rooftop_generation_in_kilowatthour: Optional[float] = None
    building_code: Optional[str] = None
    conditioned_floor_area_in_m2: float = 121.2
    number_of_dwellings_per_building: int = 1
    norm_heating_load_in_kilowatt: Optional[float] = None
    weather_location: Optional[str] = None
    weather_try_region: Optional[int] = None

    weather_filepath: Optional[str] = None
    weather_datasource: Optional[str] = None

    building_postal_code: Optional[str] = None
    building_location: Optional[str] = None
    lpg_households: list[str] = field(default_factory=lambda: ["CHR01_Couple_both_at_Work"])
    commodity: str = "electric"
    supply_level: str = "central_heating"
    building_density_within_buffer_area_of_100m_radius: float = 0.09
    nearest_neighbor_distance_m: float = 20.0
    construction_year: int = 1964
    coordinates_latitude: Optional[float] = None
    coordinates_longitude: Optional[float] = None

    # Optional building-envelope override. If any of these are set, the value is passed through to
    # the Building component and used instead of the TABULA archetype default. If left None (default),
    # the envelope is derived from the TABULA building_code exactly as before (opt-in, backward compatible).
    building_heat_capacity_class: Optional[str] = None
    floor_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    floor_area_in_m2: Optional[float] = None
    facade_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    facade_area_in_m2: Optional[float] = None
    roof_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    roof_area_in_m2: Optional[float] = None
    window_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    window_area_in_m2: Optional[float] = None
    door_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    door_area_in_m2: Optional[float] = None

    #: Module path of the registry that defines every legal ``lpg_households`` entry, quoted in the
    #: refusal below so a caller who mistyped a name is told where the valid ones live.
    LPG_HOUSEHOLD_REGISTRY: ClassVar[str] = "pylpg.lpgdata.Households"

    #: The German reference house and its Aachen site, pinned from this class's former defaults
    #: so a German run resolves to exactly the values it used before. They are named constants,
    #: never field defaults: a caller who wants this house asks for the preset by name.
    GERMAN_REFERENCE_COUNTRY: ClassVar[str] = "DE"
    GERMAN_REFERENCE_BUILDING_CODE: ClassVar[str] = "DE.N.SFH.05.Gen.ReEx.001.002"
    GERMAN_REFERENCE_POSTAL_CODE: ClassVar[str] = "52062"
    GERMAN_REFERENCE_LATITUDE: ClassVar[float] = 50.77664
    GERMAN_REFERENCE_LONGITUDE: ClassVar[float] = 6.0834
    GERMAN_REFERENCE_TRY_REGION: ClassVar[int] = 6
    #: The NSRDB 15-minute and the Open-Meteo station files of ``LocationEnum`` carry their coordinates in the name:
    #: ``<station id or place>_<latitude>_<longitude>_<year>.csv``, in decimal degrees.
    COORDINATES_IN_FILE_NAME_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(
        r"^[^_]+_(?P<latitude>-?\d+(?:\.\d+)?)_(?P<longitude>-?\d+(?:\.\d+)?)_\d{4}\.csv$"
    )
    #: The fifteen regional German DWD TRY stations name their region ``weather_region_<NN>``.
    TRY_REGION_FILE_STEM_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"^weather_region_(?P<region>\d{2})$")
    #: Leading numeric folder prefix carried by the fifteen regional DWD TRY display names
    #: (for example ``"01_Bremerhaven"`` or ``"12Mannheim"``).
    TRY_DISPLAY_NAME_PREFIX_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"^\d+_?")
    #: Fallback ``weather_location`` label used when a custom weather file is stated without one.
    CUSTOM_WEATHER_LOCATION_LABEL: ClassVar[str] = "custom"

    def __post_init__(self) -> None:
        """Hook for subclasses to validate resolved invariants."""

    def __eq__(self, other: object) -> bool:
        """Compare by field values across :class:`ArcheTypeConfig` and :class:`ResolvedArcheTypeConfig`."""
        if not isinstance(other, ArcheTypeConfig):
            return NotImplemented
        return all(
            getattr(self, field_info.name) == getattr(other, field_info.name)
            for field_info in fields(ArcheTypeConfig)
        )

    @classmethod
    def german_reference_house(cls) -> "ResolvedArcheTypeConfig":
        """Build the German reference single-family house with every country-specific field resolved.

        This is the one named German reference factory. It states only the TABULA code; :meth:`resolved`
        derives the Aachen weather location, TRY region, postal code and coordinates from the
        pinned constants above, so the values a caller gets are the former defaults without
        any German value being a class default.

        Returns:
            ResolvedArcheTypeConfig: The reference house, with no identifying field left unset.
        """
        return cls(building_code=cls.GERMAN_REFERENCE_BUILDING_CODE).resolved()

    @staticmethod
    def required_building_code(building_code: Optional[str]) -> str:
        """Return the stated TABULA building code, refusing a configuration that names none.

        The country of every site field comes from this code, so a configuration without one
        cannot be resolved. :meth:`german_reference_house` states it for callers who want the reference house.

        Args:
            building_code: The configured TABULA code, or ``None`` when the caller omitted it.

        Returns:
            str: The TABULA code, unchanged.

        Raises:
            ValueError: If no code was stated. The refusal names the field and the German reference factory.
        """
        if building_code is None:
            raise ValueError(
                "'building_code' is required: every country-specific ArcheTypeConfig field is derived from it. "
                "State the TABULA code of the house, or ask for "
                "ArcheTypeConfig.german_reference_house() explicitly."
            )
        return building_code

    @staticmethod
    def country_from_building_code(building_code: str) -> str:
        """Return the ISO country code at the front of a TABULA building code.

        Args:
            building_code: A TABULA code such as ``"IE.N.SFH.05.Gen.ReEx.001.001"``.

        Returns:
            str: The two-letter country code, for example ``"IE"``.

        Raises:
            ValueError: If the code does not start with a country prefix.
        """
        match = BuildingInformation.COUNTRY_CODE_PATTERN.match(building_code)
        if match is None:
            raise ValueError(
                f"building_code {building_code!r} names no country: a TABULA code starts with a two-letter "
                "ISO country code and a dot, for example 'IE.N.SFH.05.Gen.ReEx.001.001'."
            )
        return match.group("country")

    @staticmethod
    def weather_location_for_country(country: str) -> str:
        """Return the member name of the weather station a country's archetype uses.

        Germany keeps the Aachen test reference year, the repository's reference climate.
        Every other country names the station of ``LocationEnum`` that RenoVisor's translator
        selects for it, whose member name is the country code.

        Args:
            country: The two-letter ISO country code from ``building_code``.

        Returns:
            str: A member name of ``LocationEnum``, for example ``"IE"`` or ``"AACHEN"``.

        Raises:
            ValueError: If ``LocationEnum`` holds no station for the country.
        """
        if country == ArcheTypeConfig.GERMAN_REFERENCE_COUNTRY:
            return LocationEnum.AACHEN.name
        if country not in LocationEnum.__members__:
            raise ValueError(
                f"No weather station of LocationEnum is named '{country}', so a house in country '{country}' has "
                "no weather to derive. Name a supported country, or state weather_location and a weather file."
            )
        return country

    @staticmethod
    def station_for_location_name(weather_location: str) -> Optional[LocationEnum]:
        """Return the catalogue station a weather location names, or ``None`` for a custom weather file.

        Args:
            weather_location: A member name of ``LocationEnum``, or a free label when the
                configuration also names a weather file and its data source.

        Returns:
            Optional[LocationEnum]: The station, or ``None`` when the name is not in the catalogue.
        """
        return LocationEnum.__members__.get(weather_location.strip())

    @staticmethod
    def data_source_of(station: LocationEnum) -> WeatherDataSourceEnum:
        """Return the reader a station's ``LocationEnum`` entry names.

        Args:
            station: The catalogue station to read.

        Returns:
            WeatherDataSourceEnum: The reader of that station's shipped weather file.
        """
        # mypy gives an Enum with tuple values the value type of its first member, so the fifth
        # field looks like DWD_TRY on every station. The catalogue states a data source on each.
        return cast(WeatherDataSourceEnum, station.value[4])

    @staticmethod
    def station_coordinates(station: LocationEnum) -> Optional[StationCoordinates]:
        """Return the coordinates a station's NSRDB 15-minute or Open-Meteo file name states, in decimal degrees.

        Stations of every other data set carry no coordinates in their catalogue entry, so they
        answer ``None`` rather than borrowing another station's site.

        Args:
            station: The catalogue station to read.

        Returns:
            Optional[StationCoordinates]: Latitude and longitude in degrees, or ``None``.
        """
        match = ArcheTypeConfig.COORDINATES_IN_FILE_NAME_PATTERN.match(station.value[3])
        if match is None:
            return None
        return StationCoordinates(float(match.group("latitude")), float(match.group("longitude")))

    @staticmethod
    def weather_try_region_for_station(*, country: str, station: Optional[LocationEnum]) -> Optional[int]:
        """Return the DWD TRY region of a German test-reference-year station, or ``None``.

        A TRY region is an index of the German DWD data set and has no meaning for another
        country or another weather source. The Aachen one-location data set keeps the pinned
        region of the German reference house; the fifteen regional stations spell theirs in
        the file stem of their ``LocationEnum`` entry.

        Args:
            country: The country code from ``building_code``.
            station: The catalogue station, or ``None`` for a custom weather file.

        Returns:
            Optional[int]: The dimensionless region index, or ``None``.
        """
        if country != ArcheTypeConfig.GERMAN_REFERENCE_COUNTRY or station is None:
            return None
        if ArcheTypeConfig.data_source_of(station) is not WeatherDataSourceEnum.DWD_TRY:
            return None
        if station is LocationEnum.AACHEN:
            return ArcheTypeConfig.GERMAN_REFERENCE_TRY_REGION
        match = ArcheTypeConfig.TRY_REGION_FILE_STEM_PATTERN.match(station.value[3])
        return None if match is None else int(match.group("region"))

    @staticmethod
    def postal_code_for_station(station: LocationEnum) -> Optional[str]:
        """Return the postal code a station's site states, or ``None`` when no table holds one.

        Only ``LocationEnum.AACHEN`` carries a pinned postal code in HiSim's tables; every other
        station (both non-German stations and the fifteen regional German DWD TRY stations) answers
        ``None`` rather than inheriting Aachen's ``52062``.

        Args:
            station: The catalogue station to read.

        Returns:
            Optional[str]: The postal code as a string, or ``None``.
        """
        return ArcheTypeConfig.GERMAN_REFERENCE_POSTAL_CODE if station is LocationEnum.AACHEN else None

    @staticmethod
    def building_location_for_station(station: LocationEnum) -> str:
        """Return the human-readable place name a station's catalogue entry gives its location.

        The fifteen regional German DWD TRY entries store directory prefixes such as
        ``"01_Bremerhaven"`` or ``"12Mannheim"`` in ``station.value[0]``; those leading numeric
        prefixes are stripped so callers receive the place name (``"Bremerhaven"``, ``"Mannheim"``).

        Args:
            station: The catalogue station to read.

        Returns:
            str: The location's name, for example ``"Dublin"`` or ``"Mannheim"``.
        """
        display_name: str = station.value[0]
        if ArcheTypeConfig.data_source_of(station) is WeatherDataSourceEnum.DWD_TRY:
            return ArcheTypeConfig.TRY_DISPLAY_NAME_PREFIX_PATTERN.sub("", display_name)
        return display_name

    @staticmethod
    def latitude_for_station(station: LocationEnum) -> Optional[float]:
        """Return a station's latitude in decimal degrees, or ``None`` when its entry states none.

        ``LocationEnum.AACHEN`` returns its pinned reference latitude; ``NSRDB_15MIN`` and ``OPEN_METEO`` stations
        parse theirs from the catalogue file name; all other stations (including the fifteen
        regional German DWD TRY stations) return ``None``.

        Args:
            station: The catalogue station to read.

        Returns:
            Optional[float]: Latitude in degrees.
        """
        if station is LocationEnum.AACHEN:
            return ArcheTypeConfig.GERMAN_REFERENCE_LATITUDE
        coordinates = ArcheTypeConfig.station_coordinates(station)
        return None if coordinates is None else coordinates.latitude_in_degrees

    @staticmethod
    def longitude_for_station(station: LocationEnum) -> Optional[float]:
        """Return a station's longitude in decimal degrees, or ``None`` when its entry states none.

        ``LocationEnum.AACHEN`` returns its pinned reference longitude; ``NSRDB_15MIN`` and ``OPEN_METEO`` stations
        parse theirs from the catalogue file name; all other stations (including the fifteen
        regional German DWD TRY stations) return ``None``.

        Args:
            station: The catalogue station to read.

        Returns:
            Optional[float]: Longitude in degrees.
        """
        if station is LocationEnum.AACHEN:
            return ArcheTypeConfig.GERMAN_REFERENCE_LONGITUDE
        coordinates = ArcheTypeConfig.station_coordinates(station)
        return None if coordinates is None else coordinates.longitude_in_degrees

    @staticmethod
    def validate_country_weather(
        *,
        country: str,
        station: Optional[LocationEnum],
        stated_region: Optional[int],
        derived_region: Optional[int],
    ) -> None:
        """Refuse a German TRY region or station on a foreign house, or a region disagreeing with its station.

        This validation is intentionally asymmetric: German DWD test-reference-year stations and
        TRY region indices are refused on non-German houses (preventing silent Aachen/TRY leakage
        onto foreign archetypes), whereas other cross-country station combinations (for example a
        German TABULA envelope simulated under Irish climate, or an Irish envelope under Dutch
        climate) are intentionally permitted for climate-swap studies. Caller-stated local site
        fields (postal code, location name, coordinates) are likewise left unrestricted so a house
        near a regional station can state its own town.

        Args:
            country: The country code from ``building_code``.
            station: The catalogue station, or ``None`` for a custom weather file.
            stated_region: The TRY region the caller stated, or ``None``.
            derived_region: The region the station's catalogue entry implies, or ``None``.

        Raises:
            ValueError: If a TRY region is stated for another country or for another weather
                source, if it disagrees with the station's own region, or if a German TRY
                station is stated on a house in another country.
        """
        if stated_region is not None and country != ArcheTypeConfig.GERMAN_REFERENCE_COUNTRY:
            raise ValueError(
                f"German TRY region {stated_region} is stated on a house in country '{country}'. A TRY region "
                "belongs to the German DWD test reference years and has no meaning there; leave it unset."
            )
        if stated_region is not None and derived_region is None:
            raise ValueError(
                f"TRY region {stated_region} is stated, but the weather is not a German DWD TRY station. "
                "A TRY region is used only with that data source; leave it unset."
            )
        if stated_region is not None and stated_region != derived_region:
            raise ValueError(
                f"TRY region {stated_region} disagrees with region {derived_region} of the German TRY station in "
                "LocationEnum. State the station's own region, or leave the field unset."
            )
        if (
            station is not None
            and country != ArcheTypeConfig.GERMAN_REFERENCE_COUNTRY
            and ArcheTypeConfig.data_source_of(station) is WeatherDataSourceEnum.DWD_TRY
        ):
            raise ValueError(
                f"German TRY weather station '{station.name}' is stated on a house in country '{country}'. "
                "State a station of that country, or leave weather_location unset to derive it."
            )

    def resolved(self) -> "ResolvedArcheTypeConfig":
        """Return a copy whose country-specific fields are derived from ``building_code`` and its weather station.

        Every derivation is a pure static method above, so it can be tested on its own. Fields
        without a catalogue value -- postal codes outside ``LocationEnum.AACHEN``, coordinates
        outside ``AACHEN``, ``NSRDB_15MIN`` and ``OPEN_METEO``, and TRY regions outside the German DWD data set --
        stay ``None`` by design instead of borrowing a German value. One log line names every field
        that was derived and the source it came from.

        Returns:
            ResolvedArcheTypeConfig: The configuration with its identifying fields concrete.

        Raises:
            ValueError: If ``building_code`` was omitted, if a custom weather file is only
                half-specified or names an unknown ``WeatherDataSourceEnum``, if both a catalogue
                weather station and a custom weather file are stated, if the country has no weather
                station and no custom weather file was named, or if a stated TRY region or German
                TRY station is inconsistent with the house's country or weather station.
        """
        building_code = self.required_building_code(self.building_code)
        country = self.country_from_building_code(building_code)
        if (self.weather_filepath is None) != (self.weather_datasource is None):
            raise ValueError(
                "Custom weather requires both 'weather_filepath' and 'weather_datasource' to be stated together."
            )
        if self.weather_datasource is not None and self.weather_datasource not in WeatherDataSourceEnum.__members__:
            valid_sources = ", ".join(sorted(WeatherDataSourceEnum.__members__))
            raise ValueError(
                f"Unknown weather_datasource '{self.weather_datasource}'. "
                f"Legal values are members of WeatherDataSourceEnum: {valid_sources}."
            )
        has_custom_weather_file = self.weather_filepath is not None and self.weather_datasource is not None
        changes: Dict[str, object] = {}
        sources: Dict[str, str] = {}
        raw_weather_location = self.weather_location
        if raw_weather_location is None:
            if has_custom_weather_file:
                weather_location = self.CUSTOM_WEATHER_LOCATION_LABEL
                changes["weather_location"] = weather_location
                sources["weather_location"] = f"custom weather file '{self.weather_filepath}'"
            else:
                weather_location = self.weather_location_for_country(country)
                changes["weather_location"] = weather_location
                sources["weather_location"] = f"country '{country}' of building_code '{building_code}'"
        else:
            weather_location = raw_weather_location.strip()
            if not weather_location and has_custom_weather_file:
                weather_location = self.CUSTOM_WEATHER_LOCATION_LABEL
                changes["weather_location"] = weather_location
                sources["weather_location"] = f"custom weather file '{self.weather_filepath}'"
            elif weather_location != raw_weather_location:
                changes["weather_location"] = weather_location
        station = self.station_for_location_name(weather_location)
        if station is not None and has_custom_weather_file:
            raise ValueError(
                f"Ambiguous weather configuration: weather_location '{weather_location}' names the catalogue "
                f"station LocationEnum.{station.name}, while weather_filepath '{self.weather_filepath}' with "
                f"weather_datasource '{self.weather_datasource}' names a custom weather file. State either the "
                "catalogue station or the custom weather file, not both."
            )
        if station is None and not has_custom_weather_file:
            raise ValueError(
                f"Weather location '{weather_location}' is no station of LocationEnum, and the archetype names no "
                "weather file with its data source to read instead."
            )
        derived_region = self.weather_try_region_for_station(country=country, station=station)
        self.validate_country_weather(
            country=country, station=station, stated_region=self.weather_try_region, derived_region=derived_region
        )
        if self.weather_try_region is None and derived_region is not None:
            changes["weather_try_region"] = derived_region
            sources["weather_try_region"] = f"the German TRY station '{weather_location}' of LocationEnum"
        if station is not None:
            site_source = (
                f"the pinned German reference site of LocationEnum.{station.name}"
                if station is LocationEnum.AACHEN
                else f"the LocationEnum.{station.name} station entry"
            )
            site_derivations: Dict[str, Tuple[object, object, str]] = {
                "building_postal_code": (self.building_postal_code, self.postal_code_for_station(station), site_source),
                "building_location": (self.building_location, self.building_location_for_station(station), site_source),
                "coordinates_latitude": (self.coordinates_latitude, self.latitude_for_station(station), site_source),
                "coordinates_longitude": (self.coordinates_longitude, self.longitude_for_station(station), site_source),
            }
            for name, (stated, derived, source) in site_derivations.items():
                if stated is None and derived is not None:
                    changes[name] = derived
                    sources[name] = source
        if sources:
            derived_text = ", ".join(f"{name} from {source}" for name, source in sorted(sources.items()))
            log.information(f"ArcheTypeConfig for '{building_code}': derived {derived_text}.")
        values = asdict(self)
        values.update(changes)
        return ResolvedArcheTypeConfig(**values)

    def resolve_lpg_households(self) -> Union[JsonReference, List[JsonReference]]:
        """Turn the configured ``lpg_households`` profile names into LPG household references.

        The names in ``lpg_households`` are attribute names of the Load Profile Generator's
        ``Households`` registry; the occupancy component needs the ``JsonReference`` objects behind
        them. A single configured name resolves to one reference, several names resolve to a list of
        references that the occupancy component stacks into one building. Every building-sizer
        setup calls this instead of resolving the names itself, so an unknown name is refused the
        same way everywhere: the loop the setups used to carry skipped a name the registry did not
        know without any diagnostic, which quietly built a household with fewer occupants than the
        configuration asked for.

        A minimal usage example::

            >>> from hisim.building_sizer_utils.interface_configs.archetype_config import (
            ...     ArcheTypeConfig,
            ... )
            >>> ArcheTypeConfig.german_reference_house().resolve_lpg_households()  # doctest: +ELLIPSIS
            IFO:ArcheTypeConfig for 'DE.N.SFH.05.Gen.ReEx.001.002': derived ...
            JsonReference(...)

        Returns:
            Union[JsonReference, List[JsonReference]]: The single reference for a one-name
            configuration, or the list of references, in configured order, for several names.

        Raises:
            ValueError: If ``lpg_households`` is empty, or if it names a household the registry does
                not define. The refusal quotes the unknown name, names the registry that holds the
                legal ones, and lists the closest known names when there are any.
            TypeError: If ``lpg_households`` is not a list, or if any of its entries is not a
                string. The refusal names the offending index and value.
        """
        if not isinstance(self.lpg_households, list):
            raise TypeError(
                f"Type {type(self.lpg_households)} is incompatible. Should be List[str]."
            )
        if not self.lpg_households:
            raise ValueError(
                "Config list with lpg household is empty. Name at least one household from "
                f"{self.LPG_HOUSEHOLD_REGISTRY} in 'lpg_households'."
            )
        for index, entry in enumerate(self.lpg_households):
            if not isinstance(entry, str):
                raise TypeError(
                    f"lpg_households[{index}] is {entry!r}, of type {type(entry).__name__}. Every entry has "
                    "to be a household profile name. Should be List[str]."
                )

        # A bare string reaches this field as a list of its characters: dataclasses_json coerces
        # "CHR01_..." into ["C", "H", "R", ...] rather than refusing it, and every character then
        # looks like an unknown household. Detect the shape here so the refusal can say so.
        looks_like_a_split_string = all(len(entry) == 1 for entry in self.lpg_households)
        resolved = [
            self._resolve_one_lpg_household(name, looks_like_a_split_string) for name in self.lpg_households
        ]
        if len(resolved) == 1:
            return resolved[0]
        return resolved

    def _resolve_one_lpg_household(self, household_name: str, looks_like_a_split_string: bool) -> JsonReference:
        """Look one LPG household profile name up in the registry, or refuse it.

        Split out of :meth:`resolve_lpg_households` so the single-name and the multi-name case
        cannot drift apart: both go through this lookup and therefore produce the same refusal for
        an unknown name.

        Args:
            household_name: The configured profile name, an attribute name of the LPG ``Households``
                registry such as ``"CHR01_Couple_both_at_Work"``.
            looks_like_a_split_string: Whether every configured entry is a single character, which
                is what a household name given as a bare string rather than a list decodes to. The
                refusal then says so instead of complaining about each character on its own.

        Returns:
            JsonReference: The registry entry the name stands for.

        Raises:
            ValueError: If the registry defines no household of that name.
        """
        known_names = [name for name in vars(Households) if not name.startswith("_")]
        if household_name not in known_names:
            suggestions = difflib.get_close_matches(household_name, known_names, n=3, cutoff=0.5)
            hint = f" Did you mean {', '.join(suggestions)}?" if suggestions else ""
            if looks_like_a_split_string:
                hint = (
                    " This looks like one household name given as a bare string rather than a list of names,"
                    " split into one entry per character."
                )
            raise ValueError(
                f"Unknown LPG household '{household_name}' in 'lpg_households'. The legal names are the "
                f"{len(known_names)} household profiles defined in {self.LPG_HOUSEHOLD_REGISTRY}, for example "
                f"'{known_names[0]}'.{hint} An unknown name used to be skipped without a word, which built a "
                "household with fewer occupants than the configuration asked for."
            )
        registry_entry: JsonReference = getattr(Households, household_name)
        return registry_entry


class ResolvedArcheTypeConfig(ArcheTypeConfig):
    """An :class:`ArcheTypeConfig` whose identifying country-specific fields have been derived.

    :meth:`ArcheTypeConfig.resolved` returns this type. It adds no fields, compares equal by
    value with an :class:`ArcheTypeConfig` carrying the same fields, and refuses construction
    when ``building_code`` or ``weather_location`` is unset. The two identifying fields the
    system setups hand to typed component configurations are narrowed from ``Optional[str]`` to
    ``str``, so an unresolved config cannot reach a component unnoticed. Fields without a
    catalogue value -- postal codes outside ``LocationEnum.AACHEN``, coordinates outside
    ``AACHEN``, ``NSRDB_15MIN`` and ``OPEN_METEO``, and TRY regions outside the German DWD data set -- remain
    ``None`` by design.
    """

    building_code: str
    weather_location: str

    def __post_init__(self) -> None:
        """Refuse direct construction with unset ``building_code`` or ``weather_location``."""
        super().__post_init__()
        if not self.building_code or not self.weather_location:
            raise ValueError(
                "ResolvedArcheTypeConfig requires non-empty 'building_code' and 'weather_location'; "
                "call ArcheTypeConfig(...).resolved() instead of constructing it with unset fields."
            )

    def weather_config(self, heating_reference_temperature_in_celsius: float) -> WeatherConfig:
        """Build the weather configuration this resolved archetype selects.

        A catalogue ``weather_location`` uses the station's shipped data set; a custom weather file
        (its path and data source stated together) uses those instead. The two are mutually exclusive,
        so an ambiguous configuration is refused rather than silently preferring one of them.

        Args:
            heating_reference_temperature_in_celsius: The outside design condition a heating system
                at this site is sized for, in degrees Celsius.

        Returns:
            WeatherConfig: The configuration reading this archetype's weather.

        Raises:
            ValueError: If the location is neither a catalogue station nor accompanied by a complete
                custom weather file, or if it names both a catalogue station and a custom file.
        """
        station = ArcheTypeConfig.station_for_location_name(self.weather_location)
        if station is not None:
            if self.weather_filepath is not None or self.weather_datasource is not None:
                raise ValueError(
                    f"Ambiguous weather configuration: weather_location '{self.weather_location}' names the "
                    f"catalogue station LocationEnum.{station.name}, while weather_filepath "
                    f"'{self.weather_filepath}' or weather_datasource '{self.weather_datasource}' names a custom "
                    "weather file. State either the catalogue station or the custom weather file, not both."
                )
            return WeatherConfig.for_location(
                "Weather", station, heating_reference_temperature_in_celsius
            )
        if self.weather_filepath is not None and self.weather_datasource is not None:
            data_source = WeatherDataSourceEnum[self.weather_datasource]
            return WeatherConfig.for_data_file(
                "Weather",
                self.weather_filepath,
                data_source,
                heating_reference_temperature_in_celsius,
            )
        raise ValueError(
            f"Weather location '{self.weather_location}' is no station of LocationEnum, and the archetype "
            "names no weather file with its data source to read instead."
        )
