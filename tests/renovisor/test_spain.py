"""Spanish requests, translated as if Spain were accepted: every house type and state, on the coast and inland.

Real requests are still refused (:attr:`SemanticChecks.NOT_SERVED_YET`); each test empties that table for itself.
"""

from typing import Any, Dict, Iterator, Optional

import pytest

from hisim.renovisor.capabilities import Aggregation, ProbeKind, ProbeRunner, ProbeSet
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.report import ReportStatus
from hisim.renovisor.request import ProblemCode, Request, RequestError, SemanticChecks
from hisim.renovisor.translate import Targets, Translator
from hisim.renovisor.vocabulary import RetrofitStatus, ThermalElement
from tests.renovisor.test_translate import baseline, config_of, constructor_of, translate


@pytest.fixture(name="spain_accepted")
def fixture_spain_accepted(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Accept Spain for one test."""
    monkeypatch.setattr(SemanticChecks, "NOT_SERVED_YET", {})
    yield


def spanish(
    region: str, typology: str = "SFH", construction_year: int = 1970, status: Optional[RetrofitStatus] = None
) -> Dict[str, Any]:
    """Return the mockup's house without a package, moved to Spain, its envelope left to the typology."""
    document = baseline()
    inventory = document[InventoryPaths.ROOT]
    inventory["location"].update({"country_code": "ES", "region": region})
    general = inventory["building_config"]["general"]
    general.update({"tabula_building_type": typology, "construction_year": construction_year})
    if status is not None:
        general["retrofit_status"] = status.value
    inventory["building_config"]["envelope_details"] = {}
    inventory["already_performed_measures"].update({"windows": {}, "external_doors": {}})
    return document


def note_of(system: Any, path: str) -> str:
    """Return the mapping report's note on one path."""
    line = system.report.line(path)
    assert line is not None and line.note is not None, path
    return str(line.note)


@pytest.mark.base
class TestTheRefusal:
    """What a real request gets today."""

    def test_a_complete_spanish_request_is_refused_for_its_unsimulated_summer(self) -> None:
        """Houses, weather and region are there, so the country is the one problem."""
        with pytest.raises(RequestError) as caught:
            Request.parse(spanish("ES-BI"))

        (problem,) = caught.value.problems
        assert problem.code is ProblemCode.LOCATION_COUNTRY_UNSUPPORTED
        assert "does not simulate closed shutters and air conditioning" in problem.message
        assert problem.accepted == ("IE", "NL")


@pytest.mark.base
@pytest.mark.usefixtures("spain_accepted")
class TestTheTranslation:
    """What a Spanish request becomes once Spain is accepted."""

    @pytest.mark.parametrize("region, station, design_temperature_in_celsius", [("ES-BI", "ES_BI", 1.2), ("ES-L", "ES_L", -2.8)])
    @pytest.mark.parametrize("typology", ["SFH", "TH", "MFH", "AB"])
    def test_every_house_type_and_state_translates(
        self, typology: str, region: str, station: str, design_temperature_in_celsius: float
    ) -> None:
        """Six bands in three states, on the coast and inland, each on its own TABULA row and station."""
        for band, year in enumerate((1890, 1920, 1950, 1970, 1995, 2015), start=1):
            for status in RetrofitStatus:
                system = translate(spanish(region, typology, year, status))

                building = constructor_of(system, Targets.BUILDING)
                assert building is not None
                assert building["building_code"] == f"ES.ME.{typology}.0{band}.Gen.ReEx.001.{status.variant}"
                assert constructor_of(system, Targets.WEATHER) == {
                    "location": station, "heating_reference_temperature_in_celsius": design_temperature_in_celsius,
                }

    def test_a_package_translates(self) -> None:
        """The mockup's heat pump, wall insulation and solar panels on a house near Bilbao."""
        document = spanish("ES-BI")
        document["package"]["measures"] = ContractFiles.request_mockup()["package"]["measures"]
        document[InventoryPaths.ROOT]["building_config"]["envelope_details"] = ContractFiles.request_mockup()[InventoryPaths.ROOT][
            "building_config"]["envelope_details"]

        system = translate(document)

        assert "ES.ME.SFH.04" in str(constructor_of(system, Targets.BUILDING))
        assert system.model.imports["heating"].assembly == "heating/air_source_heat_pump"
        # The mockup's wall of 1.78 W/(m2 K) with 120 mm of EPS; the TABULA row's own wall has 1.33.
        assert config_of(system, Targets.BUILDING)[Targets.element_u_value(ThermalElement.FACADE)] == pytest.approx(0.25, abs=0.01)

    def test_the_capability_document_lists_every_accepted_country(self) -> None:
        """Spain's probe states a region, so the document announces the country and its region as used."""
        probes = [probe for probe in ProbeSet.build() if probe.kind is ProbeKind.ANCHOR or probe.subject == InventoryPaths.COUNTRY]

        fields = {entry["path"]: entry for entry in Aggregation.fields(ProbeRunner().run(probes))}

        assert SemanticChecks.accepted_countries() == ("ES", "IE", "NL")
        statuses = {item["value"]: item["status"] for item in fields[InventoryPaths.COUNTRY]["values"]}
        assert statuses == {country: "used" for country in SemanticChecks.accepted_countries()}
        assert fields[f"{InventoryPaths.LOCATION}.region"]["status"] == "used"

    def test_the_report_calls_the_house_mediterranean(self) -> None:
        """Both leaves that chose the house type are approximated and say why."""
        system = translate(spanish("ES-VI"))

        for path in (InventoryPaths.TABULA_BUILDING_TYPE, InventoryPaths.CONSTRUCTION_YEAR):
            line = system.report.line(path)
            assert line is not None and line.status is ReportStatus.APPROXIMATED
            assert "Mediterranean house type" in note_of(system, path)

    def test_the_report_names_each_correction_of_the_row(self) -> None:
        """An advanced apartment block of 1970: the roof, the floor and the window are corrected."""
        note = note_of(translate(spanish("ES-B", "AB", 1970, RetrofitStatus.ADVANCED_REFURB)), InventoryPaths.RETROFIT_STATUS)

        assert "applied to the whole main roof" in note
        assert "keeps its U-value as built" in note
        assert "gets the window of the usual one" in note

    def test_the_report_remarks_on_the_adobe_wall(self) -> None:
        """The oldest detached house, whose wall insulates unusually well."""
        assert "adobe" in note_of(translate(spanish("ES-B", "SFH", 1890)), InventoryPaths.RETROFIT_STATUS)

    def test_the_report_says_that_the_door_is_irish(self) -> None:
        """No Spanish row states a door."""
        path = InventoryPaths.occurrence_option("external_doors", "u_value_in_watt_per_m2_per_kelvin")

        assert "Irish door construction" in note_of(translate(spanish("ES-B")), path)

    def test_the_report_names_the_region_and_its_design_temperature(self) -> None:
        """The number comes from the Spanish guide, not from a country table."""
        system = translate(spanish("ES-L"))

        assert "Lleida" in note_of(system, f"{InventoryPaths.LOCATION}.region")
        assert "IDAE" in note_of(system, Translator.DESIGN_TEMPERATURE_PATH)
