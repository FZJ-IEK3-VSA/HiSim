"""Tests that an archetype derives its country-specific fields from its own country.

Before the fix every site field of ``ArcheTypeConfig`` defaulted to Aachen: an Irish house that
left them unset was simulated with German weather, German coordinates, a German postal code and a
German DWD TRY region, without a word in the log. These tests pin the German reference values the
change must preserve, prove that Irish and Dutch houses now get their own weather and no TRY
region, and cover each derivation function on its own.

Each test names the regression it catches.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, ClassVar, Dict

import pytest

from hisim.building_sizer_utils.interface_configs.archetype_config import (
    ArcheTypeConfig,
    ResolvedArcheTypeConfig,
    StationCoordinates,
)
from hisim.building_sizer_utils.interface_configs.modular_household_config import ModularHouseholdConfig, read_in_configs
from hisim.components.weather.calculation import WeatherDataSourceEnum
from hisim.components.weather.config import LocationEnum, WeatherConfig

pytestmark = pytest.mark.base


class Sites:
    """The houses under test and the site facts their weather stations state."""

    IRISH_CODE: ClassVar[str] = "IE.N.SFH.05.Gen.ReEx.001.001"
    DUTCH_CODE: ClassVar[str] = "NL.N.SFH.05.Gen.ReEx.001.001"
    IRISH_CITY: ClassVar[str] = "Dublin"
    DUTCH_CITY: ClassVar[str] = "Amsterdam"
    IRISH_LATITUDE: ClassVar[float] = 53.37
    IRISH_LONGITUDE: ClassVar[float] = -6.26
    DUTCH_LATITUDE: ClassVar[float] = 52.37
    DUTCH_LONGITUDE: ClassVar[float] = 4.90
    #: The German values a bare ``ArcheTypeConfig()`` carried on main, field by field.
    GERMAN_POSTAL_CODE: ClassVar[str] = "52062"
    GERMAN_CITY: ClassVar[str] = "Aachen"
    GERMAN_LATITUDE: ClassVar[float] = 50.77664
    GERMAN_LONGITUDE: ClassVar[float] = 6.0834
    GERMAN_TRY_REGION: ClassVar[int] = 6


class PinnedMainDefaults:
    """``ArcheTypeConfig().to_dict()`` as recorded on main before the German defaults were removed."""

    VALUES: ClassVar[Dict[str, object]] = {
        "building_name": "BUI1",
        "building_id": "default_building",
        "pv_azimuth": 180,
        "pv_tilt": 30,
        "pv_rooftop_capacity_in_kilowatt": None,
        "pv_rooftop_generation_in_kilowatthour": None,
        "building_code": "DE.N.SFH.05.Gen.ReEx.001.002",
        "conditioned_floor_area_in_m2": 121.2,
        "number_of_dwellings_per_building": 1,
        "norm_heating_load_in_kilowatt": None,
        "weather_location": "AACHEN",
        "weather_try_region": 6,
        "weather_filepath": None,
        "weather_datasource": None,
        "building_postal_code": "52062",
        "building_location": "Aachen",
        "lpg_households": ["CHR01_Couple_both_at_Work"],
        "commodity": "electric",
        "supply_level": "central_heating",
        "building_density_within_buffer_area_of_100m_radius": 0.09,
        "nearest_neighbor_distance_m": 20.0,
        "construction_year": 1964,
        "coordinates_latitude": 50.77664,
        "coordinates_longitude": 6.0834,
        "building_heat_capacity_class": None,
        "floor_u_value_in_watt_per_m2_per_kelvin": None,
        "floor_area_in_m2": None,
        "facade_u_value_in_watt_per_m2_per_kelvin": None,
        "facade_area_in_m2": None,
        "roof_u_value_in_watt_per_m2_per_kelvin": None,
        "roof_area_in_m2": None,
        "window_u_value_in_watt_per_m2_per_kelvin": None,
        "window_area_in_m2": None,
        "door_u_value_in_watt_per_m2_per_kelvin": None,
        "door_area_in_m2": None,
    }


def test_an_irish_archetype_without_site_fields_resolves_to_dublin_and_no_try_region() -> None:
    """An Irish house that states only its TABULA code must not inherit a single German site default."""
    resolved = ArcheTypeConfig(building_code=Sites.IRISH_CODE).resolved()

    assert resolved.weather_location == "IE"
    assert LocationEnum[resolved.weather_location].value[0] == Sites.IRISH_CITY
    assert resolved.weather_try_region is None
    assert resolved.building_postal_code is None
    assert resolved.building_location == Sites.IRISH_CITY
    assert resolved.coordinates_latitude == pytest.approx(Sites.IRISH_LATITUDE)
    assert resolved.coordinates_longitude == pytest.approx(Sites.IRISH_LONGITUDE)
    serialised = json.dumps(resolved.to_dict())  # type: ignore[attr-defined]
    for german_value in ("52062", "Aachen", "50.77664", "6.0834", "AACHEN"):
        assert german_value not in serialised, f"German default {german_value!r} reached the Irish archetype"


def test_a_dutch_archetype_without_site_fields_resolves_to_amsterdam_and_no_try_region() -> None:
    """A second country RenoVisor serves gets its own station too, not Aachen's or Dublin's."""
    resolved = ArcheTypeConfig(building_code=Sites.DUTCH_CODE).resolved()

    assert resolved.weather_location == "NL"
    assert LocationEnum[resolved.weather_location].value[0] == Sites.DUTCH_CITY
    assert resolved.weather_try_region is None
    assert resolved.building_postal_code is None
    assert resolved.building_location == Sites.DUTCH_CITY
    assert resolved.coordinates_latitude == pytest.approx(Sites.DUTCH_LATITUDE)
    assert resolved.coordinates_longitude == pytest.approx(Sites.DUTCH_LONGITUDE)
    assert Sites.GERMAN_POSTAL_CODE not in json.dumps(resolved.to_dict())  # type: ignore[attr-defined]


def test_a_german_archetype_without_site_fields_resolves_to_exactly_mains_defaults() -> None:
    """A German run must be bit-identical: every field keeps the value the old class default gave."""
    derived = ArcheTypeConfig(building_code=ArcheTypeConfig.GERMAN_REFERENCE_BUILDING_CODE).resolved()
    preset = ArcheTypeConfig.german_reference_house()

    assert isinstance(derived, ResolvedArcheTypeConfig)
    assert isinstance(preset, ResolvedArcheTypeConfig)
    assert derived.to_dict() == PinnedMainDefaults.VALUES  # type: ignore[attr-defined]
    assert preset.to_dict() == PinnedMainDefaults.VALUES  # type: ignore[attr-defined]
    plain = ArcheTypeConfig(**preset.to_dict())  # type: ignore[attr-defined]
    assert preset == plain
    assert plain == preset


def test_resolved_archetype_config_refuses_direct_construction_with_unset_fields() -> None:
    """Direct construction of ``ResolvedArcheTypeConfig`` without required identifying fields fails loudly."""
    with pytest.raises(ValueError, match="building_code"):
        ResolvedArcheTypeConfig()
    with pytest.raises(ValueError, match="weather_location"):
        ResolvedArcheTypeConfig(building_code=Sites.IRISH_CODE)


def test_the_default_household_config_of_a_building_sizer_setup_is_unchanged() -> None:
    """The gas building-sizer factory still hands the setups the German reference house of main."""
    household = ModularHouseholdConfig.get_default_config_for_household_gas()

    assert household.to_dict()["archetype_config_"] == PinnedMainDefaults.VALUES  # type: ignore[attr-defined]
    assert household.resolved_archetype_config().to_dict() == PinnedMainDefaults.VALUES  # type: ignore[attr-defined]


def test_a_german_try_region_stated_on_an_irish_house_is_refused_naming_both() -> None:
    """A caller cannot give an Irish house a region of the German DWD test reference years."""
    household = ModularHouseholdConfig(archetype_config_=ArcheTypeConfig(building_code=Sites.IRISH_CODE, weather_try_region=Sites.GERMAN_TRY_REGION))

    with pytest.raises(ValueError) as refusal:
        household.resolved_archetype_config()

    message = str(refusal.value)
    assert "IE" in message
    assert str(Sites.GERMAN_TRY_REGION) in message
    assert "TRY region" in message


def test_a_german_try_station_stated_on_a_foreign_house_is_refused_naming_both() -> None:
    """A German TRY station cannot be forced onto a house whose building code names another country."""
    with pytest.raises(ValueError) as refusal:
        ArcheTypeConfig(building_code=Sites.DUTCH_CODE, weather_location=LocationEnum.AACHEN.name).resolved()

    message = str(refusal.value)
    assert "NL" in message
    assert LocationEnum.AACHEN.name in message


def test_a_try_region_that_disagrees_with_its_german_station_is_refused() -> None:
    """A stated TRY region has to be the region its German station's own catalogue entry names."""
    with pytest.raises(ValueError, match="disagrees with region 12"):
        ArcheTypeConfig(building_code="DE.N.SFH.09.Gen.ReEx.001.001", weather_location="MANNHEIM", weather_try_region=6).resolved()


def test_a_german_region_with_a_non_try_source_is_refused() -> None:
    """A TRY region is used only with a German DWD TRY weather source."""
    with pytest.raises(ValueError, match="TRY region 6 is stated"):
        ArcheTypeConfig(
            building_code=ArcheTypeConfig.GERMAN_REFERENCE_BUILDING_CODE,
            weather_location=LocationEnum.DE.name,
            weather_try_region=Sites.GERMAN_TRY_REGION,
        ).resolved()


def test_a_config_without_a_building_code_is_refused_when_resolved() -> None:
    """No class default may decide the country: a config that names none is refused by ``resolved()``."""
    with pytest.raises(ValueError, match="building_code"):
        ArcheTypeConfig().resolved()

    with pytest.raises(ValueError, match="archetype_config_"):
        ModularHouseholdConfig().resolved_archetype_config()


def test_a_module_config_file_without_site_fields_resolves_from_its_building_code(tmp_path: Path) -> None:
    """A non-German config read from JSON resolves to its own country's weather via ``resolved_archetype_config()``."""
    path = tmp_path / "irish_house.json"
    household = ModularHouseholdConfig.get_default_config_for_household_gas()
    assert household.archetype_config_ is not None
    payload = household.to_dict()  # type: ignore[attr-defined]
    payload["archetype_config_"] = {"building_code": Sites.IRISH_CODE}
    path.write_text(json.dumps(payload), encoding="utf8")

    read_back = read_in_configs(str(path))
    assert read_back is not None
    resolved = read_back.resolved_archetype_config()

    assert resolved.weather_location == "IE"
    assert resolved.weather_try_region is None
    assert resolved.building_postal_code is None


@pytest.mark.parametrize(
    "derive, expected",
    [
        (lambda: ArcheTypeConfig.country_from_building_code(Sites.IRISH_CODE), "IE"),
        (lambda: ArcheTypeConfig.weather_location_for_country("IE"), "IE"),
        (lambda: ArcheTypeConfig.weather_location_for_country("DE"), "AACHEN"),
        (lambda: ArcheTypeConfig.station_coordinates(LocationEnum.IE), StationCoordinates(Sites.IRISH_LATITUDE, Sites.IRISH_LONGITUDE)),
        (lambda: ArcheTypeConfig.station_coordinates(LocationEnum.AACHEN), None),
        (lambda: ArcheTypeConfig.data_source_of(LocationEnum.AACHEN), WeatherDataSourceEnum.DWD_TRY),
        (lambda: ArcheTypeConfig.data_source_of(LocationEnum.IE), WeatherDataSourceEnum.NSRDB_15MIN),
        (lambda: ArcheTypeConfig.weather_try_region_for_station(country="DE", station=LocationEnum.AACHEN), 6),
        (lambda: ArcheTypeConfig.weather_try_region_for_station(country="DE", station=LocationEnum.MANNHEIM), 12),
        (lambda: ArcheTypeConfig.weather_try_region_for_station(country="DE", station=LocationEnum.DE), None),
        (lambda: ArcheTypeConfig.weather_try_region_for_station(country="IE", station=LocationEnum.IE), None),
        (lambda: ArcheTypeConfig.weather_try_region_for_station(country="IE", station=LocationEnum.AACHEN), None),
        (lambda: ArcheTypeConfig.postal_code_for_station(LocationEnum.AACHEN), Sites.GERMAN_POSTAL_CODE),
        (lambda: ArcheTypeConfig.postal_code_for_station(LocationEnum.IE), None),
        (lambda: ArcheTypeConfig.building_location_for_station(LocationEnum.AACHEN), Sites.GERMAN_CITY),
        (lambda: ArcheTypeConfig.building_location_for_station(LocationEnum.BREMERHAVEN), "Bremerhaven"),
        (lambda: ArcheTypeConfig.building_location_for_station(LocationEnum.MANNHEIM), "Mannheim"),
        (lambda: ArcheTypeConfig.building_location_for_station(LocationEnum.GARMISCH_PARTENKIRCHEN), "Garmisch Partenkirchen"),
        (lambda: ArcheTypeConfig.building_location_for_station(LocationEnum.NL), Sites.DUTCH_CITY),
        (lambda: ArcheTypeConfig.latitude_for_station(LocationEnum.AACHEN), Sites.GERMAN_LATITUDE),
        (lambda: ArcheTypeConfig.latitude_for_station(LocationEnum.IE), Sites.IRISH_LATITUDE),
        (lambda: ArcheTypeConfig.latitude_for_station(LocationEnum.MANNHEIM), None),
        (lambda: ArcheTypeConfig.longitude_for_station(LocationEnum.AACHEN), Sites.GERMAN_LONGITUDE),
        (lambda: ArcheTypeConfig.longitude_for_station(LocationEnum.NL), Sites.DUTCH_LONGITUDE),
        (lambda: ArcheTypeConfig.longitude_for_station(LocationEnum.MANNHEIM), None),
    ],
    ids=[
        "country_from_building_code",
        "weather_location_for_irish_country",
        "weather_location_for_german_country",
        "station_coordinates_of_dublin",
        "station_coordinates_of_aachen",
        "data_source_of_aachen",
        "data_source_of_dublin",
        "try_region_of_aachen",
        "try_region_of_mannheim",
        "try_region_of_a_non_try_german_station",
        "try_region_of_an_irish_station",
        "try_region_of_a_german_station_on_an_irish_house",
        "postal_code_of_aachen",
        "postal_code_of_dublin",
        "building_location_of_aachen",
        "building_location_of_bremerhaven",
        "building_location_of_mannheim",
        "building_location_of_garmisch_partenkirchen",
        "building_location_of_amsterdam",
        "latitude_of_aachen",
        "latitude_of_dublin",
        "latitude_of_mannheim",
        "longitude_of_aachen",
        "longitude_of_amsterdam",
        "longitude_of_mannheim",
    ],
)
def test_each_derivation_function_on_its_own(derive: Callable[[], object], expected: object) -> None:
    """Every field's derivation is a pure function whose answer can be checked without a config or a simulation."""
    assert derive() == expected


@pytest.mark.parametrize(
    "derive, fragment",
    [
        (lambda: ArcheTypeConfig.country_from_building_code("not-a-tabula-code"), "names no country"),
        (lambda: ArcheTypeConfig.weather_location_for_country("XX"), "No weather station"),
        (lambda: ArcheTypeConfig.required_building_code(None), "building_code"),
        (
            lambda: ArcheTypeConfig(building_code=ArcheTypeConfig.GERMAN_REFERENCE_BUILDING_CODE, weather_location="NOWHERE").resolved(),
            "no station of LocationEnum",
        ),
    ],
    ids=["malformed_building_code", "unsupported_country", "missing_building_code", "unknown_weather_location"],
)
def test_the_derivations_refuse_invalid_input_naming_it(derive: Callable[[], object], fragment: str) -> None:
    """A derivation never falls back silently: each refusal names what the caller must correct."""
    with pytest.raises(ValueError, match=fragment):
        derive()


def test_resolution_logs_every_derived_field_and_its_source_once(capsys: pytest.CaptureFixture[str]) -> None:
    """The one log line names each field and what it was derived from; a second build derives nothing."""
    resolved = ArcheTypeConfig(building_code=Sites.IRISH_CODE).resolved()

    output = capsys.readouterr().out
    for field_name in ("weather_location", "building_location", "coordinates_latitude", "coordinates_longitude"):
        assert field_name in output
    assert Sites.IRISH_CODE in output
    assert output.count("IFO:") == 1

    resolved_again = resolved.resolved()
    assert resolved_again == resolved
    assert capsys.readouterr().out == ""


def test_caller_stated_site_fields_are_preserved_by_resolved() -> None:
    """Caller-supplied local site fields (for example Cork under IE weather) are never overwritten."""
    resolved = ArcheTypeConfig(
        building_code=Sites.IRISH_CODE,
        building_postal_code="T12",
        building_location="Cork",
        coordinates_latitude=51.8985,
        coordinates_longitude=-8.4756,
    ).resolved()

    assert resolved.weather_location == "IE"
    assert resolved.building_postal_code == "T12"
    assert resolved.building_location == "Cork"
    assert resolved.coordinates_latitude == pytest.approx(51.8985)
    assert resolved.coordinates_longitude == pytest.approx(-8.4756)


@pytest.mark.parametrize(
    "building_code, weather_location, heating_reference_temperature_in_celsius",
    [
        (Sites.IRISH_CODE, "IE", -7.0),
        (ArcheTypeConfig.GERMAN_REFERENCE_BUILDING_CODE, "MANNHEIM", -11.0),
    ],
    ids=["irish_station", "mannheim_station"],
)
def test_weather_config_selects_the_resolved_catalogue_station(
    building_code: str,
    weather_location: str,
    heating_reference_temperature_in_celsius: float,
) -> None:
    """The resolved archetype's weather config must read its own catalogue station, not Aachen's.

    Every building-sizer setup builds its weather through this helper, so a station-selection
    regression would otherwise simulate Irish or regional German houses with Aachen weather silently.
    """
    resolved = ArcheTypeConfig(building_code=building_code, weather_location=weather_location).resolved()

    weather_config = resolved.weather_config(heating_reference_temperature_in_celsius)

    station = LocationEnum[resolved.weather_location]
    display_name, _, _, _, data_source = station.value
    assert weather_config == WeatherConfig.for_location(
        "Weather", station, heating_reference_temperature_in_celsius
    )
    assert weather_config.location == display_name
    assert weather_config.data_source is data_source
    assert weather_config.heating_reference_temperature_in_celsius == pytest.approx(
        heating_reference_temperature_in_celsius
    )
    assert weather_config.source_path != WeatherConfig.for_location(
        "Weather", LocationEnum.AACHEN, heating_reference_temperature_in_celsius
    ).source_path


def test_a_regional_german_try_station_resolves_clean_location_and_none_postal_code() -> None:
    """A regional German TRY station derives its TRY region and clean city name without borrowing Aachen's postal code."""
    resolved = ArcheTypeConfig(
        building_code="DE.N.SFH.09.Gen.ReEx.001.001",
        weather_location="MANNHEIM",
    ).resolved()

    assert resolved.weather_location == "MANNHEIM"
    assert resolved.weather_try_region == 12
    assert resolved.building_location == "Mannheim"
    assert resolved.building_postal_code is None
    assert resolved.coordinates_latitude is None
    assert resolved.coordinates_longitude is None


def test_whitespace_padded_weather_location_is_stripped_on_resolution() -> None:
    """Surrounding whitespace in ``weather_location`` is stripped so setups indexing ``LocationEnum[...]`` succeed."""
    resolved = ArcheTypeConfig(building_code=Sites.IRISH_CODE, weather_location=" IE ").resolved()

    assert resolved.weather_location == "IE"
    assert LocationEnum[resolved.weather_location] is LocationEnum.IE
    assert resolved.building_location == Sites.IRISH_CITY


def test_custom_weather_file_works_with_unsupported_or_supported_country_without_overriding_file() -> None:
    """A custom weather file keeps a non-catalogue label instead of failing or deriving a station that hides the file."""
    unsupported = ArcheTypeConfig(
        building_code="XX.N.SFH.05.Gen.ReEx.001.001",
        weather_filepath="/tmp/custom_site.epw",
        weather_datasource=WeatherDataSourceEnum.EPW.name,
    ).resolved()
    assert unsupported.weather_location == ArcheTypeConfig.CUSTOM_WEATHER_LOCATION_LABEL
    assert ArcheTypeConfig.station_for_location_name(unsupported.weather_location) is None
    assert unsupported.weather_try_region is None

    supported = ArcheTypeConfig(
        building_code=Sites.IRISH_CODE,
        weather_filepath="/tmp/custom_ireland.epw",
        weather_datasource=WeatherDataSourceEnum.EPW.name,
    ).resolved()
    assert supported.weather_location == ArcheTypeConfig.CUSTOM_WEATHER_LOCATION_LABEL
    assert ArcheTypeConfig.station_for_location_name(supported.weather_location) is None

    labelled = ArcheTypeConfig(
        building_code="XX.N.SFH.05.Gen.ReEx.001.001",
        weather_location="  CorkAirport  ",
        weather_filepath="/tmp/cork.epw",
        weather_datasource=WeatherDataSourceEnum.EPW.name,
    ).resolved()
    assert labelled.weather_location == "CorkAirport"


@pytest.mark.parametrize("weather_location", ["AACHEN", "IE"])
def test_a_catalogue_station_combined_with_a_custom_weather_file_is_refused(weather_location: str) -> None:
    """Naming both a catalogue station and a custom weather file is ambiguous and refused.

    The building-sizer defaults used to start from the Aachen reference house, so setting only
    ``weather_filepath`` and ``weather_datasource`` silently ignored the file because the catalogue
    station won. A caller has to clear ``weather_location`` (or use a non-catalogue label) to read
    the custom file, and the refusal says both sides.
    """
    with pytest.raises(ValueError, match="Ambiguous weather configuration") as refusal:
        ArcheTypeConfig(
            building_code=Sites.IRISH_CODE,
            weather_location=weather_location,
            weather_filepath="/tmp/custom_site.epw",
            weather_datasource=WeatherDataSourceEnum.EPW.name,
        ).resolved()

    message = str(refusal.value)
    assert weather_location in message
    assert "/tmp/custom_site.epw" in message
    assert WeatherDataSourceEnum.EPW.name in message


def test_invalid_or_half_specified_custom_weather_is_refused() -> None:
    """Unknown ``weather_datasource`` names and half-specified custom weather configurations fail at ``resolved()``."""
    with pytest.raises(ValueError, match="Unknown weather_datasource 'BOGUS'"):
        ArcheTypeConfig(
            building_code=Sites.IRISH_CODE,
            weather_location="custom",
            weather_filepath="/tmp/x.csv",
            weather_datasource="BOGUS",
        ).resolved()

    with pytest.raises(ValueError, match="both 'weather_filepath' and 'weather_datasource'"):
        ArcheTypeConfig(
            building_code=Sites.IRISH_CODE,
            weather_filepath="/tmp/x.epw",
        ).resolved()

    with pytest.raises(ValueError, match="both 'weather_filepath' and 'weather_datasource'"):
        ArcheTypeConfig(
            building_code=Sites.IRISH_CODE,
            weather_datasource=WeatherDataSourceEnum.EPW.name,
        ).resolved()
