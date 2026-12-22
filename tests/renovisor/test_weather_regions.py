"""The weather region table: its rows, the refusals of a missing or unknown region, and what the translator writes."""

import copy
from typing import Any, Dict

import pytest

from hisim.components.weather.config import LocationEnum, WeatherDataSourceEnum
from hisim.renovisor.constants import DesignTemperatures
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import ProblemCode, Request, RequestError, SemanticChecks
from hisim.renovisor.translate import Targets, Translator
from hisim.renovisor.translate_editor import TranslateError
from hisim.renovisor.weather_regions import WeatherRegions, WeatherSite
from tests.renovisor.test_translate import baseline, constructor_of, translate

pytestmark = pytest.mark.base


class TestTable:
    """The rows of the table."""

    def test_the_spanish_regions_are_the_eleven_provinces_of_the_owner_decision(self) -> None:
        """Bilbao to Barcelona, as listed in renovisorissues #147."""
        assert set(WeatherRegions.codes("ES")) == {
            "ES-BI", "ES-SS", "ES-VI", "ES-NA", "ES-LO", "ES-HU", "ES-Z", "ES-L", "ES-T", "ES-GI", "ES-B",
        }

    def test_the_codes_of_a_country_are_sorted_and_unique(self) -> None:
        """A refusal lists them in this order."""
        for country in WeatherRegions.BY_COUNTRY:
            codes = WeatherRegions.codes(country)
            assert list(codes) == sorted(set(codes))

    def test_a_country_with_one_station_has_no_codes(self) -> None:
        """Ireland is not chosen by region."""
        assert WeatherRegions.codes("IE") == ()

    @pytest.mark.parametrize("region", WeatherRegions.BY_COUNTRY["ES"], ids=lambda region: region.code)
    def test_a_row_names_its_own_station_and_a_plausible_temperature(self, region: Any) -> None:
        """A row pointing at the neighbour's station or carrying a mistyped number fails here."""
        assert region.station.name == region.code.replace("-", "_")
        assert region.station.value[4] is WeatherDataSourceEnum.OPEN_METEO
        assert -5.0 < region.design_temperature_in_celsius < 5.0
        assert "99 %" in region.design_temperature_source

    def test_every_climate_zone_is_one_the_contract_knows(self) -> None:
        """The zone is compared with the request's, so both have to be spelled alike."""
        def zones_of(node: Any) -> Any:
            """Return the enum of the first ``climate_zone`` property below a schema node."""
            if isinstance(node, dict):
                if "climate_zone" in node:
                    return node["climate_zone"]["enum"]
                node = list(node.values())
            if isinstance(node, list):
                return next((found for found in map(zones_of, node) if found), None)
            return None

        listed = zones_of(ContractFiles.resolved_inventory())

        assert {region.climate_zone for region in WeatherRegions.BY_COUNTRY["ES"]} <= set(listed)

    def test_the_countries_with_weather_are_those_of_both_tables(self) -> None:
        """Ireland and the Netherlands by country, Spain by region."""
        assert WeatherRegions.countries_with_weather() == {"IE", "NL", "ES"}

    def test_a_country_is_in_one_of_the_two_tables_only(self) -> None:
        """Two design temperatures for one dwelling would be a contradiction."""
        assert not set(WeatherRegions.BY_COUNTRY) & set(DesignTemperatures.BY_COUNTRY)


class TestFind:
    """:meth:`WeatherRegions.find`."""

    def test_a_code_finds_its_region(self) -> None:
        """Bizkaia runs on Bilbao airport at 1.2 °C."""
        region = WeatherRegions.find("ES", {"region": "ES-BI"})

        assert region is not None
        assert (region.station, region.design_temperature_in_celsius) == (LocationEnum.ES_BI, 1.2)

    @pytest.mark.parametrize("location", [{}, {"region": None}, {"region": "es-bi"}, {"region": "Bizkaia"}, {"region": "ES-M"}])
    def test_anything_but_a_listed_code_finds_nothing(self, location: Dict[str, Any]) -> None:
        """The match is exact."""
        assert WeatherRegions.find("ES", location) is None


class TestProblems:
    """:meth:`WeatherRegions.problems`, and the request check that calls it."""

    @pytest.mark.parametrize(
        "location, code",
        [
            ({}, ProblemCode.REQUIRED_MISSING),
            ({"region": "ES-M"}, ProblemCode.LOCATION_REGION_UNSUPPORTED),
            ({"region": "Bizkaia"}, ProblemCode.LOCATION_REGION_UNSUPPORTED),
            ({"region": ""}, ProblemCode.LOCATION_REGION_UNSUPPORTED),
        ],
    )
    def test_a_missing_or_unknown_region_is_refused_with_the_valid_codes(self, location: Dict[str, Any], code: ProblemCode) -> None:
        """The codes stand in the message for a person and under ``accepted`` for the frontend."""
        (problem,) = WeatherRegions.problems("ES", location)

        assert (problem.path, problem.code) == ("home_inventory.location.region", code)
        assert problem.accepted == WeatherRegions.codes("ES")
        assert all(valid in problem.message for valid in WeatherRegions.codes("ES"))

    def test_a_listed_region_is_no_problem(self) -> None:
        """Every code the refusal offers is accepted."""
        assert not [code for code in WeatherRegions.codes("ES") if WeatherRegions.problems("ES", {"region": code})]

    @pytest.mark.parametrize("location", [{}, {"region": "Leinster"}])
    def test_a_country_with_one_station_takes_any_region(self, location: Dict[str, Any]) -> None:
        """An Irish request may say what it likes, as before."""
        assert not WeatherRegions.problems("IE", location)

    def test_spain_is_still_refused_as_a_country_and_only_that(self) -> None:
        """Its prices are missing, so a complaint about the region would mislead."""
        document = baseline()
        document["home_inventory"]["location"] = {"country_code": "ES"}

        with pytest.raises(RequestError) as caught:
            Request.parse(document)

        assert [problem.code for problem in caught.value.problems] == [ProblemCode.LOCATION_COUNTRY_UNSUPPORTED]

    def test_the_request_check_asks_for_the_region_once_the_country_is_accepted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The refusal Spain gets the day it is accepted."""
        monkeypatch.setattr(SemanticChecks, "NOT_SERVED_YET", {})
        document = baseline()
        document["home_inventory"]["location"] = {"country_code": "ES"}

        with pytest.raises(RequestError) as caught:
            Request.parse(document)

        assert (InventoryPaths.LOCATION + ".region", ProblemCode.REQUIRED_MISSING) in [
            (problem.path, problem.code) for problem in caught.value.problems
        ]


class TestClimateZoneRemark:
    """:meth:`WeatherRegions.climate_zone_remark`."""

    def test_a_house_in_another_zone_than_its_station_is_remarked_on(self) -> None:
        """A house in the hills above Huesca."""
        region = WeatherRegions.find("ES", {"region": "ES-HU"})
        assert region is not None

        remark = WeatherRegions.climate_zone_remark(region, {"climate_zone": "E"})

        assert "climate zone E" in remark and "zone D" in remark

    @pytest.mark.parametrize("location", [{}, {"climate_zone": None}, {"climate_zone": "D"}])
    def test_the_same_or_no_zone_says_nothing(self, location: Dict[str, Any]) -> None:
        """Nothing to compare, or nothing to say."""
        region = WeatherRegions.find("ES", {"region": "ES-HU"})
        assert region is not None

        assert WeatherRegions.climate_zone_remark(region, location) == ""


class TestSite:
    """:meth:`WeatherSite.of`, and the weather stage that writes it."""

    def test_a_country_with_one_station_is_selected_by_the_country(self) -> None:
        """Ireland, whatever region it states."""
        site = WeatherSite.of("IE", {"region": "Leinster"})

        assert (site.station, site.design_temperature_in_celsius) == ("IE", DesignTemperatures.BY_COUNTRY["IE"])
        assert (site.path, site.value) == (InventoryPaths.COUNTRY, "IE")

    def test_a_region_selects_station_and_temperature(self) -> None:
        """Lleida, the coldest of the eleven."""
        site = WeatherSite.of("ES", {"region": "ES-L"})

        assert (site.station, site.design_temperature_in_celsius) == ("ES_L", -2.8)
        assert (site.path, site.value) == (WeatherRegions.PATH, "ES-L")
        assert "Lleida" in site.note and "IDAE" in site.design_temperature_origin

    @pytest.mark.parametrize("country, location", [("ES", {}), ("ES", {"region": "ES-M"}), ("XX", {}), ("AACHEN", {})])
    def test_what_the_validation_should_have_refused_stops_the_translation(self, country: str, location: Dict[str, Any]) -> None:
        """No region, an unknown one, no station, and a station without a design temperature."""
        with pytest.raises(TranslateError):
            WeatherSite.of(country, location)

    def test_the_translated_house_runs_on_its_regions_station(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The table is filled for Ireland here, whose houses HiSim has, so the whole translation runs with a region.

        The weather, the panels' label, the building and the heat pump all follow the region, and the report says
        which leaf chose it.
        """
        monkeypatch.setattr(WeatherRegions, "BY_COUNTRY", {"IE": WeatherRegions.BY_COUNTRY["ES"]})
        document = copy.deepcopy(baseline())
        document["home_inventory"]["location"].update({"region": "ES-HU", "climate_zone": "E"})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]

        system = translate(document)

        assert constructor_of(system, Targets.WEATHER) == {
            "location": "ES_HU", "heating_reference_temperature_in_celsius": -2.5,
        }
        configs = {name: config for name, _, config in RealizedTwin.of(system.model).components}
        for name in ("Weather", "Building", "HeatingCurveController", "MoreAdvancedHeatPumpHPLib"):
            assert configs[name].heating_reference_temperature_in_celsius == -2.5, name
        region_line = system.report.line(WeatherRegions.PATH)
        assert region_line is not None and region_line.value == "ES-HU"
        assert "Huesca" in (region_line.note or "") and "climate zone E" in (region_line.note or "")
        temperature_line = system.report.line(Translator.DESIGN_TEMPERATURE_PATH)
        assert temperature_line is not None and "IDAE" in (temperature_line.note or "")
        country_line = system.report.line(InventoryPaths.COUNTRY)
        assert country_line is not None and WeatherRegions.PATH in (country_line.note or "")
