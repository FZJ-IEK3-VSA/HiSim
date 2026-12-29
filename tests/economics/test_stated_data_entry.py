"""A value its caller priced from a rated row of a HiSim data file is recorded as that row's DATABASE_ENTRY.

`StatedDataEntry`: the RenoVisor translator prices an envelope measure without a cost
block from HiSim's envelope cost overlay, a data file the engine does not load, and states the row's location and
rating beside the override; the engine records the override with them, as it records a row of the cost database.
"""

import datetime
import json
from dataclasses import replace
from typing import Any, Dict

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass, HumanCheck, PriceScope
from hisim.contracts.provenance import ParameterOrigin, StatedDataEntry, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.serialization import InputCodecs
from hisim.economics.staged import InvestmentOrigin, Stage, StagedEvaluator
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.test_economics_report_goldens import PARAMETERS

pytestmark = pytest.mark.base


class Entries:
    """The entries and statements the tests use."""

    ROW = StatedDataEntry(
        data_file="envelope_cost_overlay.yaml#NL.windows[any]",
        source_ids=("src_ai_estimates",),
        evidence_class=EvidenceClass.JUDGEMENT,
        author=EvidenceAuthor.AI,
        band_basis=BandBasis.JUDGEMENT,
        price_scope=PriceScope.INSTALLED,
    )
    CHECK = HumanCheck(checked_by="A. Person", checked_on=datetime.date(2027, 1, 15), what_was_checked="the band against two offers")

    @classmethod
    def statement(cls) -> StatedProvenance:
        """The DATABASE_ENTRY statement of :attr:`ROW`."""
        return StatedProvenance(ParameterOrigin.DATABASE_ENTRY, data_entry=cls.ROW)


class TestTheEntry:
    """`StatedDataEntry` itself."""

    def test_it_round_trips_through_json(self) -> None:
        """`economic_inputs.json` carries it, so a re-priced archive records the same row."""
        checked = StatedDataEntry(
            data_file="x.yaml#a",
            source_ids=("src_ai_estimates",),
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.AI_CHECKED_BY_HUMAN,
            checked=Entries.CHECK,
        )
        for entry in (Entries.ROW, checked):
            assert StatedDataEntry.from_json(json.loads(json.dumps(entry.to_json()))) == entry

    @pytest.mark.parametrize(
        "fields, message",
        [
            ({"data_file": "  "}, "names the row"),
            ({"source_ids": ()}, "cites no source"),
            ({"source_ids": ("",)}, "cites no source"),
            ({"checked": Entries.CHECK}, "person's check"),
            ({"author": EvidenceAuthor.AI_CHECKED_BY_HUMAN}, "person's check"),
        ],
    )
    def test_an_incomplete_entry_is_refused(self, fields, message) -> None:
        """A row HiSim sourced names itself and its sources, and a check stands exactly beside a checked AI value."""
        raw: Dict[str, Any] = {"data_file": "x.yaml#a", "source_ids": ("src_ai_estimates",), "evidence_class": EvidenceClass.JUDGEMENT, "author": EvidenceAuthor.AI}
        raw.update(fields)
        with pytest.raises(ValueError, match=message):
            StatedDataEntry(**raw)


class TestTheStatement:
    """`StatedProvenance` with a data entry."""

    def test_it_records_the_rows_location_and_rating(self) -> None:
        """The record is a DATABASE_ENTRY with the row's sources, rating and price scope, which was dropped, and the ledger accepts it."""
        investment = UncertainValue(5500.0, 4000.0, 8000.0)
        record = Entries.statement().record("windows.investment_cost_override_in_euro", investment, "EUR", default_detail="the overlay over 20 m2")
        assert (record.origin, record.data_file, record.source_ids) == (ParameterOrigin.DATABASE_ENTRY, Entries.ROW.data_file, ("src_ai_estimates",))
        assert (record.evidence_class, record.author, record.band_basis, record.checked) == (EvidenceClass.JUDGEMENT, EvidenceAuthor.AI, BandBasis.JUDGEMENT, None)
        assert (record.detail, record.source_text, record.price_scope) == ("the overlay over 20 m2", None, PriceScope.INSTALLED)
        assert ProvenanceLedger().record(record) == 0

    @pytest.mark.parametrize(
        "origin, source_text, with_entry",
        [
            (ParameterOrigin.DATABASE_ENTRY, None, False),
            (ParameterOrigin.DATABASE_ENTRY, "a text", True),
            (ParameterOrigin.REQUEST, "a text", True),
            (ParameterOrigin.SIMULATION_OUTPUT, None, True),
        ],
    )
    def test_an_entry_stands_exactly_beside_a_database_origin(self, origin, source_text, with_entry) -> None:
        """A DATABASE_ENTRY needs its row and no source in words; no other origin carries a row."""
        with pytest.raises(ValueError):
            StatedProvenance(origin, source_text=source_text, detail="d", data_entry=Entries.ROW if with_entry else None)

    def test_it_round_trips_through_json_and_others_keep_their_four_keys(self) -> None:
        """Only a statement with a row writes `data_entry`, so files written before read and write back unchanged."""
        statement = Entries.statement()
        assert StatedProvenance.from_json(json.loads(json.dumps(statement.to_json()))) == statement
        assert set(StatedProvenance(ParameterOrigin.REQUEST, source_text="x").to_json()) == {"origin", "source_text", "detail", "request_pointer"}


class TestTheEngine:
    """The engine records an override priced from a data row with the row's rating."""

    @staticmethod
    def _facts() -> ComponentCostFacts:
        """Windows over 20 m2 priced at 5500 EUR from a stated overlay row."""
        return ComponentCostFacts(
            asset_class=ComponentType.WINDOWS_TRIPLE_GLAZED,
            size=20.0,
            size_unit=Units.SQUARE_METER,
            investment_cost_override_in_euro=UncertainValue(5500.0, 4000.0, 8000.0),
            installation_cost_override_in_euro=UncertainValue.exact(0.0),
            override_source="the overlay over 20 m2",
            stated_provenance={"investment_cost_override_in_euro": Entries.statement()},
        )

    def test_the_facts_survive_the_inputs_file(self) -> None:
        """`economic_inputs.json` and the economics stage record carry the statement with its row."""
        assert InputCodecs.COST_FACTS.from_json(json.loads(json.dumps(InputCodecs.COST_FACTS.as_json(self._facts())))) == self._facts()

    @pytest.mark.parametrize(
        "statement, expected",
        [
            (Entries.statement(), (InvestmentOrigin.COST_DATABASE, None)),
            (StatedProvenance(ParameterOrigin.REQUEST, source_text="the materials table"), (InvestmentOrigin.REQUEST, "the overlay over 20 m2")),
        ],
    )
    def test_the_result_row_says_who_stated_the_price(self, statement: StatedProvenance, expected: Any) -> None:
        """A price of HiSim's own overlay was published as the request's; the request's own stays `request` with its source."""
        facts = replace(self._facts(), stated_provenance={"investment_cost_override_in_euro": statement})
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("windows", facts)])
        view = Perspective(id="greenfield", installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.none())
        result = StagedEvaluator(CostDatabase()).evaluate([Stage(inputs=inputs, from_year=0, label="windows")], PARAMETERS, view)
        assert result.investment_origin("windows", staged=True) == expected

    def test_the_investment_cites_the_row(self) -> None:
        """The investment entry cites the override's DATABASE_ENTRY record with the row's location and rating."""
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("windows", self._facts())])
        view = Perspective(id="greenfield", installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.full())
        result = EconomicEvaluator(CostDatabase(), PARAMETERS).evaluate(inputs, view)
        assert result.ledger is not None
        entries = [entry for entry in result.timeline.entries if entry.category is CostCategory.INVESTMENT and entry.subject == "windows"]
        records = [result.ledger.get(record_id) for entry in entries for record_id in entry.provenance_ids]
        investment = [record for record in records if record.parameter == "windows.investment_cost_override_in_euro"]
        assert investment and all(record.data_file == Entries.ROW.data_file and record.evidence_class is EvidenceClass.JUDGEMENT for record in investment)
