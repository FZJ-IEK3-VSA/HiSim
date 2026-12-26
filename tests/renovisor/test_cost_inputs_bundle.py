"""The interface bundle's ``cost-inputs.*`` files: the input lists of ``economics_result.json`` and ``result.json``.

``hisim/economics`` may not import ``hisim.renovisor``, so the cost engine validates ``economics_result.json`` against
its own schema, which carries the same definitions as the bundle's ``cost-inputs.schema.json``; these tests hold the two
equal, the bundle's name tables equal to the engine's, and the worked example to the schema and to rule 7 of
``cost-inputs.md`` (every reference resolves inside the document). That the example is what a run writes is
``tests/renovisor/test_staged_economics.py``.
"""

import json
from typing import Any, ClassVar, Dict, Tuple

import pytest
from jsonschema import Draft202012Validator

from hisim.economics.input_labels import InputNames
from hisim.economics.staged_document import StagedDocument
from hisim.loadtypes import ComponentType
from hisim.renovisor.interface import InterfaceFiles
from hisim.renovisor.vocabulary import PartialReason, Provenance

from tests.renovisor.cost_inputs_example import CostInputsExample

pytestmark = pytest.mark.base


class Schemas:
    """The two schemas and the definitions they share."""

    #: The definitions both schemas carry under the same name, which must be equal.
    SHARED_DEFINITIONS: ClassVar[Tuple[str, ...]] = (
        "economicsResultInputValue", "inputValue", "ledgerBand", "derivation", "humanCheck", "inputSource", "sourceExcerpt", "fieldData",
        "energyEffectNotSimulated",
    )

    @staticmethod
    def bundle() -> Dict[str, Any]:
        """Return the bundle's ``cost-inputs.schema.json``."""
        return InterfaceFiles.cost_inputs_schema()

    @staticmethod
    def economics() -> Dict[str, Any]:
        """Return ``economics_result.schema.json``."""
        return StagedDocument.schema()

    @classmethod
    def validator(cls, definition: str) -> Draft202012Validator:
        """Return a validator of one definition of the bundle, whose references resolve inside the bundle."""
        bundle = cls.bundle()
        return Draft202012Validator(bundle).evolve(schema=bundle["$defs"][definition])

    @classmethod
    def economics_sections_validator(cls) -> Draft202012Validator:
        """Return a validator of the three keys of ``economics_result.json``: the bundle's, with its inputs' stage rule."""
        rule = {"allOf": [{"$ref": "#"}], "properties": {"input_values": {"items": {"$ref": "#/$defs/economicsResultInputValue"}}}}
        return Draft202012Validator(cls.bundle()).evolve(schema=rule)


class TestTheSchemaIsTheEconomicsSchemas:
    """The bundle's definitions are the cost engine's, so the content compares like with like."""

    @pytest.mark.parametrize("definition", Schemas.SHARED_DEFINITIONS)
    def test_every_shared_definition_is_equal(self, definition):
        """The bundle defines an input, a source and their parts exactly as economics_result.schema.json does."""
        assert Schemas.bundle()["$defs"][definition] == Schemas.economics()["$defs"][definition]

    def test_the_economics_documents_inputs_name_their_stage(self):
        """economics_result.json's inputs follow the definition with the stage rule."""
        assert Schemas.economics()["properties"]["input_values"]["items"] == {"$ref": "#/$defs/economicsResultInputValue"}

    @pytest.mark.parametrize("key", ["type", "items"])
    def test_the_sources_are_equal(self, key):
        """input_sources is one array of the shared source definition."""
        assert Schemas.bundle()["properties"]["input_sources"][key] == Schemas.economics()["properties"]["input_sources"][key]

    @pytest.mark.parametrize("key", ["type", "propertyNames", "additionalProperties"])
    def test_the_lists_are_equal(self, key):
        """value_inputs maps pointers to ascending, unique ids in both."""
        assert Schemas.bundle()["properties"]["value_inputs"][key] == Schemas.economics()["properties"]["value_inputs"][key]

    def test_the_partial_reasons_are_the_vocabulary(self):
        """The closed set of reasons is HiSim's, in its order."""
        assert Schemas.bundle()["$defs"]["partialReasons"]["items"]["enum"] == [reason.value for reason in PartialReason]

    def test_the_kpi_labels_are_the_vocabulary(self):
        """A KPI leaf is labelled SIMULATED, PARTIAL or MOCKED, and no other word."""
        assert set(Schemas.bundle()["$defs"]["kpiLeaf"]["properties"]["provenance"]["enum"]) == {label.value for label in Provenance}

    def test_a_result_input_names_no_stage(self):
        """result.json answers one request, so an input with a stage is refused there."""
        entry = InterfaceFiles.cost_inputs_example()[CostInputsExample.RESULT_KEY]["input_values"][2]
        Schemas.validator("resultJsonInputValue").validate(entry)
        assert not Schemas.validator("resultJsonInputValue").is_valid({**entry, "request_stage": 1})


class TestTheNameTables:
    """The bundle serves the name tables every label is built from."""

    def test_the_bundles_tables_are_the_engines(self):
        """cost-input-names.json is a copy of hisim/economics/input_names.json; copy it over after editing the engine's."""
        with InputNames.FILE_PATH.open(encoding="utf-8") as handle:
            assert InterfaceFiles.cost_input_names() == json.load(handle)

    @pytest.mark.parametrize("asset_class", list(ComponentType))
    def test_a_published_asset_class_leads_to_its_name(self, asset_class):
        """A by_subject row states the class's value, "HeatPump", while the table is keyed "HEAT_PUMP"; the lookup cost-inputs.md describes must hit once."""
        entries = InterfaceFiles.cost_input_names()["asset_classes"]
        assert [row for row, entry in entries.items() if entry["result_value"] == asset_class.value] == [asset_class.name]


class TestTheExample:
    """``cost-inputs.example.json`` holds to the schema and to rule 7."""

    @staticmethod
    def parts() -> Dict[str, Dict[str, Any]]:
        """Return the example's two excerpts by document."""
        return InterfaceFiles.cost_inputs_example()

    def test_the_economics_excerpt_validates(self):
        """The economics excerpt is the three keys with their stage rule."""
        Schemas.economics_sections_validator().validate(self.parts()[CostInputsExample.ECONOMICS_KEY])

    def test_the_result_excerpt_validates(self):
        """The result excerpt is what result.json gains: version, reasons and the three keys."""
        Schemas.validator("resultJsonAdditions").validate(self.parts()[CostInputsExample.RESULT_KEY])

    @pytest.mark.parametrize("document", [CostInputsExample.ECONOMICS_KEY, CostInputsExample.RESULT_KEY])
    def test_every_reference_resolves_and_everything_is_cited(self, document):
        """Rule 7: ids resolve, every input and source is cited, lists are ascending and unique."""
        part = self.parts()[document]
        ids = [entry["id"] for entry in part["input_values"]]
        cited = [record_id for record_ids in part["value_inputs"].values() for record_id in record_ids]
        assert all(record_ids == sorted(set(record_ids)) for record_ids in part["value_inputs"].values())
        assert ids == sorted(set(ids)) and set(cited) == set(ids)
        source_ids = {source_id.split("#")[0] for entry in part["input_values"] for source_id in entry["source_ids"]}
        assert source_ids == {source["id"] for source in part["input_sources"]}

    def test_it_shows_a_staged_request_input(self):
        """The economics excerpt shows an input read from the request of stage 1, the package."""
        entries = self.parts()[CostInputsExample.ECONOMICS_KEY]["input_values"]
        assert any(entry["request_pointer"] and entry["request_stage"] == 1 for entry in entries)


class TestTheExcerpt:
    """`CostInputsExample`'s helpers, on small documents."""

    ECONOMICS: ClassVar[Dict[str, Any]] = {
        "plan": {
            "by_subject": [
                {"subject": subject}
                for subject in (
                    "pv-azimuth_180_tilt_30-PVSystem", "pv-azimuth_180_tilt_30-PVSystem", "external_insulation",
                    "hot_water_tank_and_pipe_insulation", "envelope_floor",
                )
            ],
            "subsidies": [{"scheme": "OTHER"}, {"scheme": CostInputsExample.SCHEME}, {"scheme": CostInputsExample.SCHEME}],
        },
    }

    def test_the_pointers_name_the_first_row_of_each_subject_and_scheme(self):
        """Rows are found by subject and scheme, the first of each."""
        assert CostInputsExample.pointers(self.ECONOMICS) == [
            "/plan/by_subject/0/investment_in_euro",
            "/plan/by_subject/2/investment_in_euro",
            "/plan/by_subject/3/investment_in_euro",
            "/plan/by_subject/4/npv_in_euro",
            "/plan/subsidies/1",
            *CostInputsExample.POINTERS,
        ]

    def test_a_missing_subject_is_refused(self):
        """A plan without the chosen rows gives no example."""
        with pytest.raises(KeyError):
            CostInputsExample.pointers({"plan": {"by_subject": [], "subsidies": []}})

    def test_the_sections_keep_what_the_pointers_cite(self):
        """Inputs not cited by a kept pointer, and sources only they cite, are left out; an excerpt id names its source."""
        document = {
            "input_values": [{"id": 3, "source_ids": ["s1#e2"]}, {"id": 4, "source_ids": ["s2"]}],
            "input_sources": [{"id": "s1"}, {"id": "s2"}],
            "value_inputs": {"/a": [3], "/b": [4], "/c": []},
        }
        assert CostInputsExample.sections_of(document, ["/a", "/c"]) == {
            "input_values": [{"id": 3, "source_ids": ["s1#e2"]}],
            "input_sources": [{"id": "s1"}],
            "value_inputs": {"/a": [3], "/c": []},
        }

    def test_the_excerpt_of_result_json_keeps_the_chosen_leaves_and_the_sections(self):
        """The result excerpt is the version, the chosen KPI leaves and the three sections whole."""
        sections: Dict[str, Any] = {"input_values": [], "input_sources": [], "value_inputs": {}}
        economics = {**self.ECONOMICS, **sections, "value_inputs": {pointer: [] for pointer in CostInputsExample.pointers(self.ECONOMICS)}}
        result = {"schema_version": 1, "kpis": {field: {"value": 1.0} for field in (*CostInputsExample.KPIS, "other")}, **sections}
        excerpt = CostInputsExample.excerpt(economics, result)
        assert list(excerpt[CostInputsExample.RESULT_KEY]["kpis"]) == list(CostInputsExample.KPIS)
        assert list(excerpt[CostInputsExample.RESULT_KEY]) == ["schema_version", "kpis", *CostInputsExample.SECTION_KEYS]

    @pytest.mark.parametrize(
        "expected, actual, close",
        [
            ({"a": [1.0, "x"]}, {"a": [1.0004, "x"]}, True),
            ({"a": 1.0}, {"a": 1.01}, False),
            ([1000], [1001], False),
            ({"a": 1, "b": 2}, {"b": 2, "a": 1}, False),
            ([True], [1], False),
            (["x"], ["y"], False),
            ([1, 2], [1], False),
            (None, None, True),
        ],
    )
    def test_close_tolerates_only_decimal_noise(self, expected, actual, close):
        """Decimals within the tolerance are close; ids, years, keys, order, strings and booleans must be equal."""
        assert CostInputsExample.close(expected, actual) is close
