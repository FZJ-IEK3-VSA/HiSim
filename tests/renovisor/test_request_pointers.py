"""The translator states the JSON Pointer of the request field each REQUEST value it hands the cost engine was read from.

Step 4 of the cost provenance spec: every input of a published cost value whose origin is the calculation request names
its field as an RFC 6901 JSON Pointer (`request_pointer`), e.g. ``/home_inventory/building_config/general/construction_year``.
The request paths are spelled once (`InventoryPaths`); `InventoryPaths.pointer` turns one into a pointer. A value no
single field states (a battery's rated capacity, the technical attributes) carries none, and its source text says what
it was read from. The decisive check reads every pointer the built context states back out of the request it was built
from.
"""

from typing import Any, Dict, Iterator, List, Tuple

import pytest

from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.renovisor.cost_origins import RequestCostOrigins
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.layers import ElementAreas
from hisim.renovisor.vocabulary import ThermalElement

from tests.renovisor.test_economics_context import _builder, _mockup
from tests.renovisor.test_embodied_co2_inputs import _layer
from tests.renovisor.test_kpis import layers_of

pytestmark = pytest.mark.base


def resolve(document: Any, pointer: str) -> Any:
    """Return the value an RFC 6901 pointer names in a document, for the checks below.

    Raises:
        KeyError: If a key of the pointer is missing.
        IndexError: If a list index is out of range.
    """
    value = document
    for raw_token in pointer.split("/")[1:]:
        token = raw_token.replace("~1", "/").replace("~0", "~")
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value


class TestPointer:
    """`InventoryPaths.pointer`, called directly."""

    @pytest.mark.parametrize(
        "path, pointer",
        [
            ("applicant.main_residence", "/applicant/main_residence"),
            ("package.measures[2].cost", "/package/measures/2/cost"),
            ("home_inventory.already_performed_measures.photovoltaic_system.faces[1].installation_year",
             "/home_inventory/already_performed_measures/photovoltaic_system/faces/1/installation_year"),
            ("a[0][3]", "/a/0/3"),
            ("a~b.c/d", "/a~0b/c~1d"),
        ],
    )
    def test_a_path_becomes_its_pointer(self, path, pointer):
        """Keys and list indices become reference tokens; "~" and "/" are escaped as RFC 6901 says."""
        assert InventoryPaths.pointer(path) == pointer

    @pytest.mark.parametrize("path", ["…photovoltaic_system.faces[].installation_year", "a..b", "measures[x]", ""])
    def test_a_path_naming_no_one_field_is_refused(self, path):
        """``faces[]`` names every record, and an empty segment names nothing."""
        with pytest.raises(ValueError, match="names no one field"):
            InventoryPaths.pointer(path)


class TestPackageMeasureOf:
    """`InventoryPaths.package_measure_of`, called directly."""

    def test_the_measure_is_found_by_its_id(self):
        """The mockup's facade insulation is its third measure."""
        document = _mockup()
        index = [measure["id"] for measure in document["package"]["measures"]].index("external_insulation")
        assert InventoryPaths.package_measure_of(document, "external_insulation") == f"package.measures[{index}]"

    @pytest.mark.parametrize("count", [0, 2])
    def test_none_or_two_entries_are_refused(self, count):
        """The request checks refuse a duplicate; a measure not in the package has no path."""
        document = {"package": {"measures": [{"id": "windows"}] * count}}
        with pytest.raises(ValueError, match=f"{count} entries"):
            InventoryPaths.package_measure_of(document, "windows")


class TestTheStatements:
    """The statements of `RequestCostOrigins` and `ElementAreas`, called directly."""

    def test_request_field_names_and_points_at_its_field(self):
        """REQUEST, the words naming the path, the pointer of the path."""
        statement = RequestCostOrigins.request_field(InventoryPaths.CONSTRUCTION_YEAR, "a detail")
        assert statement == StatedProvenance(
            ParameterOrigin.REQUEST,
            source_text=f"the calculation request ({InventoryPaths.CONSTRUCTION_YEAR})",
            detail="a detail",
            request_pointer="/home_inventory/building_config/general/construction_year",
        )

    def test_a_year_of_a_block_points_at_its_field(self):
        """One year per occurrence: the path's own pointer."""
        path = InventoryPaths.occurrence_option("heating_system", "installation_year")
        assert RequestCostOrigins.year_pointer({}, path) == "/home_inventory/already_performed_measures/heating_system/installation_year"

    @pytest.mark.parametrize(
        "faces, index",
        [
            ([{"installation_year": 2015}, {"installation_year": 2009}], 1),
            ([{"installation_year": 2009}, {"installation_year": 2009.0}], 0),
            ([{"power_in_watt": 3000}, {"installation_year": 2012}], 1),
            ([{"installation_year": True}, {"installation_year": 2020}], 1),
        ],
    )
    def test_a_record_dated_asset_points_at_its_oldest_record(self, faces, index):
        """The oldest face record dates the array, so its year is the one the register used; the first of equal years."""
        document = {"home_inventory": {"already_performed_measures": {"photovoltaic_system": {"faces": faces}}}}
        path = "home_inventory.already_performed_measures.photovoltaic_system.faces[].installation_year"
        assert RequestCostOrigins.year_pointer(document, path) == (
            f"/home_inventory/already_performed_measures/photovoltaic_system/faces/{index}/installation_year"
        )

    def test_a_record_dated_asset_without_a_dated_record_is_refused(self):
        """The register said the request dates the asset; no record doing so is a contradiction."""
        document = {"home_inventory": {"already_performed_measures": {"photovoltaic_system": {"faces": [{"power_in_watt": 3000}]}}}}
        with pytest.raises(ValueError, match="no record"):
            RequestCostOrigins.year_pointer(document, "home_inventory.already_performed_measures.photovoltaic_system.faces[].installation_year")

    def test_a_stated_element_area_points_at_its_field(self):
        """The KPI ledger's area record points where the economic context's does."""
        statement = ElementAreas.request_area(ThermalElement.WINDOW, "a detail")
        assert (statement.origin, statement.request_pointer) == (
            ParameterOrigin.REQUEST, "/home_inventory/building_config/envelope_details/window/area_in_m2",
        )

    def test_the_footprint_points_at_the_measures_material(self):
        """The request names the material, whose materials.yaml row states the footprint."""
        record = layers_of(_layer()).all()[0].footprint_record()
        assert record is not None and record.request_pointer == "/package/measures/0/options/material"


class TestTheBuiltContext:
    """Every pointer the translator states for the mockup reads a value out of the mockup."""

    @staticmethod
    def _statements(document: Dict[str, Any]) -> Iterator[Tuple[str, StatedProvenance]]:
        """Every statement the context built over a document carries, named by where it sits.

        The builder writes the facade measure's price band into the document (`_builder`), so a pointer at the band
        resolves in it afterwards.
        """
        built = _builder(document, with_cost_block=True).build()
        context = built.context
        for name, statement in context.stated_origins.items():
            yield f"context.{name}", statement
        assert context.subsidy_context is not None
        for name, statement in context.subsidy_context.stated_origins.items():
            yield f"subsidy_context.{name}", statement
        for item in context.extra_cost_facts:
            for name, statement in item.facts.stated_provenance.items():
                yield f"{item.subject}.{name}", statement
        for subject, origins in context.technical_attribute_origins.items():
            for name, statement in origins.items():
                yield f"attributes.{subject}.{name}", statement

    @staticmethod
    def _year_pointers(document: Dict[str, Any]) -> List[Tuple[str, str]]:
        """Every register asset's stated installation year pointer."""
        register = _builder(document, with_cost_block=True).build().context.existing_assets
        assert register is not None
        return [(asset.asset_class.name, asset.installation_year_request_pointer) for asset in register.assets if asset.installation_year_request_pointer]

    def test_every_pointer_resolves_in_the_request(self):
        """No pointer names a field the request does not have; the builder adds the facade's band to the document."""
        document = _mockup()
        pointers = [(name, statement.request_pointer) for name, statement in self._statements(document) if statement.request_pointer]
        pointers += self._year_pointers(document)
        assert len(pointers) > 10
        for name, pointer in pointers:
            assert resolve(document, pointer) is not None, (name, pointer)

    def test_the_facade_and_its_price_and_the_boilers_year_point_at_their_fields(self):
        """The values the Irish mockup's plan is priced with, pinned."""
        statements = dict(self._statements(_mockup()))
        index = [measure["id"] for measure in _mockup()["package"]["measures"]].index("external_insulation")
        assert statements["external_insulation.investment_cost_override_in_euro"].request_pointer == f"/package/measures/{index}/cost"
        assert statements["subsidy_context.building.construction_year"].request_pointer == "/home_inventory/building_config/general/construction_year"
        years = dict(self._year_pointers(_mockup()))
        assert years["GAS_HEATER"] == "/home_inventory/already_performed_measures/heating_system/installation_year"

    def test_what_the_translator_computes_is_its_config_override_without_a_pointer(self):
        """The facade layer's placement and the array's peak power are no request field: the translator's CONFIG_OVERRIDE."""
        statements = dict(self._statements(_mockup()))
        for name in ("attributes.external_insulation.placement", "attributes.pv-azimuth_180_tilt_30-PVSystem.peak_power_in_kwp"):
            computed = statements[name]
            assert (computed.origin, computed.request_pointer) == (ParameterOrigin.CONFIG_OVERRIDE, None)
            assert str(computed.source_text).startswith(RequestCostOrigins.TRANSLATOR_COMPUTATION.format(what=""))

    def test_a_stated_installation_year_of_the_existing_generator_points_at_its_field(self):
        """The mockup's boiler states its year: the subsidy answer points where the register's year points."""
        statements = dict(self._statements(_mockup()))
        answer = statements["subsidy_context.building.existing_heating.installation_year"]
        assert answer.request_pointer == dict(self._year_pointers(_mockup()))["GAS_HEATER"]
