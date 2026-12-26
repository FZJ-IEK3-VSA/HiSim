"""A value read from one field of a calculation request carries that field's JSON Pointer into the ledger.

Step 4 of the cost provenance spec lists every input of a published cost value; the frontend asked that an input the
calculation request states point at its field (RFC 6901), e.g. ``/home_inventory/building_config/general/construction_year``,
so it can show the value where the user entered it. The builder of the inputs states the pointer beside the origin
(`StatedProvenance.request_pointer`, `ExistingAsset.installation_year_request_pointer`), the ledger records it
(`ParameterProvenance.request_pointer`) and `cost_provenance.json` writes it. These tests hold the engine's half: the
checks, the serialization, and that a statement covering other values does not lend them its pointer.
"""

import json

import pytest

from hisim.economics.calculators.context_resolution import RegisterStatement
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.facts import ExistingAsset, InstallationYearOrigin
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.serialization import asset_from_json, asset_to_json
from hisim.economics.subsidies import SubsidyContext
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


class Pointers:
    """The pointers the tests use."""

    YEAR = "/home_inventory/already_performed_measures/heating_system/installation_year"
    TYPE = "/home_inventory/already_performed_measures/heating_system/type_of_system"
    AREA = "/home_inventory/building_config/envelope_details/facade/area_in_m2"


def _request_statement(pointer: str = Pointers.AREA) -> StatedProvenance:
    """A REQUEST statement naming one field."""
    return StatedProvenance(ParameterOrigin.REQUEST, source_text="the calculation request", request_pointer=pointer)


class TestRequestPointerProblem:
    """`ParameterProvenance.request_pointer_problem`, called directly."""

    @pytest.mark.parametrize("pointer", [None, "/applicant/main_residence", "/package/measures/2/cost", "/a~1b/c~0d", "/x/"])
    def test_a_pointer_beside_a_request_value_is_fine(self, pointer):
        """No pointer, or an RFC 6901 pointer below the root, may stand beside a REQUEST value."""
        assert ParameterProvenance.request_pointer_problem(pointer, ParameterOrigin.REQUEST) is None

    @pytest.mark.parametrize("pointer", ["", "applicant.main_residence", "/a~2b", "/a~", "home_inventory/x"])
    def test_a_malformed_pointer_is_named(self, pointer):
        """The root itself, a dotted path, a stray "~" and a pointer without its leading "/" are no pointers below the root."""
        problem = ParameterProvenance.request_pointer_problem(pointer, ParameterOrigin.REQUEST)
        assert problem is not None and "JSON Pointer" in problem

    @pytest.mark.parametrize("origin", [origin for origin in ParameterOrigin if origin is not ParameterOrigin.REQUEST])
    def test_a_pointer_beside_another_origin_is_named(self, origin):
        """A request field is named only for a value the request stated."""
        problem = ParameterProvenance.request_pointer_problem("/applicant/role", origin)
        assert problem is not None and "only beside a REQUEST value" in problem

    def test_no_pointer_is_fine_beside_any_origin(self):
        """Most values have none."""
        assert all(ParameterProvenance.request_pointer_problem(None, origin) is None for origin in ParameterOrigin)


class TestTheRecord:
    """`ParameterProvenance` and `ProvenanceLedger` with a pointer."""

    def test_the_ledger_refuses_a_pointer_beside_another_origin(self):
        """A CONFIG_OVERRIDE naming a request field would send the reader to a field that does not hold the value."""
        record = ParameterProvenance(
            parameter="HP.size", value=9.0, origin=ParameterOrigin.CONFIG_OVERRIDE, unit="kW", source_text="a setup", request_pointer="/x"
        )
        with pytest.raises(ValueError, match="only beside a REQUEST value"):
            ProvenanceLedger().record(record)

    def test_the_ledger_refuses_a_malformed_pointer(self):
        """A dotted path is the mapping report's spelling, not a pointer."""
        record = ParameterProvenance(
            parameter="HP.size", value=9.0, origin=ParameterOrigin.REQUEST, unit="kW", source_text="the request", request_pointer="a.b"
        )
        with pytest.raises(ValueError, match="JSON Pointer"):
            ProvenanceLedger().record(record)

    def test_the_pointer_is_written_before_the_stage_and_read_back(self):
        """`cost_provenance.json` gains the key; reading it back gives an equal record, so ids keep their records."""
        record = _request_statement().record("Envelope.size", 140.0, "m2")
        written = record.to_json()
        assert list(written)[-4] == "request_pointer" and written["request_pointer"] == Pointers.AREA
        assert ParameterProvenance.from_json(json.loads(json.dumps(written))) == record

    def test_an_archived_record_without_the_key_reads_as_none(self):
        """A ledger written before step 4 has no pointer."""
        raw = _request_statement().record("Envelope.size", 140.0, "m2").to_json()
        del raw["request_pointer"]
        assert ParameterProvenance.from_json(raw).request_pointer is None


class TestTheStatement:
    """`StatedProvenance` with a pointer."""

    def test_the_record_carries_the_pointer(self):
        """The statement's pointer goes into the record it makes."""
        assert _request_statement().record("Envelope.size", 140.0, "m2").request_pointer == Pointers.AREA

    def test_a_pointer_beside_another_origin_is_refused(self):
        """Refused where it is stated, not only when it reaches a ledger."""
        with pytest.raises(ValueError, match="only beside a REQUEST value"):
            StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text="a setup", request_pointer="/x")

    def test_a_malformed_pointer_is_refused(self):
        """Refused where it is stated."""
        with pytest.raises(ValueError, match="JSON Pointer"):
            StatedProvenance(ParameterOrigin.REQUEST, source_text="the request", request_pointer="home_inventory.x")

    def test_for_another_value_drops_only_the_pointer(self):
        """The copy keeps the origin and the words, and a statement without a pointer is itself."""
        statement = StatedProvenance(ParameterOrigin.REQUEST, source_text="the request", detail="d", request_pointer="/x")
        other = statement.for_another_value()
        assert (other.origin, other.source_text, other.detail, other.request_pointer) == (ParameterOrigin.REQUEST, "the request", "d", None)
        plain = StatedProvenance(ParameterOrigin.REQUEST, source_text="the request")
        assert plain.for_another_value() is plain

    def test_it_round_trips_through_economic_inputs(self):
        """`economic_inputs.json` stores the pointer; an older file without the key reads as None."""
        statement = _request_statement()
        assert StatedProvenance.from_json(json.loads(json.dumps(statement.to_json()))) == statement
        assert StatedProvenance.from_json({"origin": "REQUEST", "source_text": "the request", "detail": None}).request_pointer is None


class TestValuesAStatementCoversBesideItsOwn:
    """A statement covering more than its field records the others without its pointer."""

    def test_the_count_shares_the_sizes_statement_but_not_its_pointer(self):
        """The size of three balconies is the request's area; their number is not the field the pointer names."""
        facts = ComponentCostFacts(
            asset_class=ComponentType.WALL_EXTERNAL_INSULATION, size=5.0, size_unit=Units.SQUARE_METER, count=3, stated_provenance={"size": _request_statement()}
        )
        size, count = facts.size_records("external_insulation")
        assert (size.request_pointer, size.origin) == (Pointers.AREA, ParameterOrigin.REQUEST)
        assert (count.request_pointer, count.origin, count.source_text) == (None, ParameterOrigin.REQUEST, size.source_text)

    def test_a_field_below_a_stated_one_inherits_the_statement_without_the_pointer(self):
        """``building.existing_heating`` stated with a pointer covers its fields, which are not that field."""
        context = SubsidyContext(stated_origins={"building.existing_heating": _request_statement(Pointers.TYPE)})
        inherited = context.stated_origin("building.existing_heating.energy_carrier")
        assert inherited is not None and (inherited.source_text, inherited.request_pointer) == ("the calculation request", None)
        assert context.stated_origin("building.existing_heating") == _request_statement(Pointers.TYPE)


class TestTheRegistersInstallationYear:
    """`ExistingAsset.installation_year_request_pointer` and the record of the year."""

    @staticmethod
    def _boiler(origin=InstallationYearOrigin.REQUEST, pointer=Pointers.YEAR) -> ExistingAsset:
        """A gas boiler dated 2008."""
        return ExistingAsset(
            asset_class=ComponentType.GAS_HEATER,
            size=24.0,
            size_unit=Units.KILOWATT,
            installation_year=2008,
            installation_year_origin=origin,
            installation_year_request_pointer=pointer,
        )

    def test_a_stated_year_is_recorded_with_its_pointer(self):
        """``existing_assets.GAS_HEATER.installation_year`` = 2008, REQUEST, pointing at the field."""
        record = RegisterStatement.age_record(self._boiler())
        assert (record.parameter, record.origin, record.request_pointer) == (
            "existing_assets.GAS_HEATER.installation_year", ParameterOrigin.REQUEST, Pointers.YEAR,
        )

    @pytest.mark.parametrize("origin", [None, InstallationYearOrigin.MID_LIFE_DEFAULT, InstallationYearOrigin.CONSTRUCTION_YEAR_DEFAULT, InstallationYearOrigin.STAGE])
    def test_a_pointer_beside_a_year_the_request_did_not_state_is_refused(self, origin):
        """A defaulted year is no request field's."""
        with pytest.raises(ValueError, match="only beside a REQUEST value"):
            self._boiler(origin=origin)

    def test_a_malformed_pointer_is_refused(self):
        """Refused when the register is built."""
        with pytest.raises(ValueError, match="JSON Pointer"):
            self._boiler(pointer="home_inventory.already_performed_measures.heating_system.installation_year")

    def test_it_round_trips_through_economic_inputs(self):
        """The register entry stores the pointer; an older entry without the key reads as None."""
        stored = asset_to_json(self._boiler())
        assert stored["installation_year_request_pointer"] == Pointers.YEAR
        assert asset_from_json(json.loads(json.dumps(stored))).installation_year_request_pointer == Pointers.YEAR
        del stored["installation_year_request_pointer"]
        assert asset_from_json(stored).installation_year_request_pointer is None
