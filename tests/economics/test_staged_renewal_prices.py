"""An old part whose renewal has no price is renewed at what the plan pays for the part that replaces it.

The plans run twelve years without price escalation. The old windows were installed in 2019 for ten years, so they wear out
in plan year 5.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest

from hisim.contracts.provenance import ParameterOrigin, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.__main__ import main
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.exports import ExportFileNames
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.serialization import facts_from_json, facts_to_json, write_inputs
from hisim.economics.staged import InvestmentOverride, Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_cli import StageMapping
from hisim.economics.staged_record import StageCatalogue
from hisim.economics.staged_renewal_prices import PriceStatement, RenewalPrices, SuccessorPrice
from hisim.economics.timeline import CashFlowTimeline, CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.economics.synthetic_stages import StageReports, SyntheticPlan, brownfield_perspective, device_facts, state_inputs, write_database

pytestmark = pytest.mark.base


class Windows:
    """A house with 10 m2 of old windows, and a plan that replaces them by 20 m2 of new ones for 12,000 euro."""

    OLD = "envelope_window"
    NEW = "windows"
    CLASS = ComponentType.WINDOWS_TRIPLE_GLAZED
    REPLACES: ClassVar = {NEW: [OLD]}
    ORIGIN = StatedProvenance(ParameterOrigin.REQUEST, source_text="the request's cost block", request_pointer="/package/measures/0/cost")
    #: Why the old windows have no price, as their cost facts and their note say.
    REASON = "HiSim holds no price for them"
    #: The yearly escalation of window prices the quotes are brought to year 0 with.
    ESCALATION_RATE = 0.02

    @classmethod
    def old(cls, **changes: Any) -> SubjectCostFacts:
        """Return the old windows: no price, no known embodied CO2, a life of ten years."""
        facts = replace(
            device_facts(cls.CLASS, 10.0, 0.0), size_unit=Units.SQUARE_METER, lifetime_override_in_years=10.0, embodied_co2_override_in_kg=0.0,
            maintenance_rate_override=UncertainValue.exact(0.0), price_is_unknown=True, renewal_priced_by_successor=True, override_source=cls.REASON,
        )
        return SubjectCostFacts(cls.OLD, replace(facts, **changes))

    @classmethod
    def new(cls, **changes: Any) -> SubjectCostFacts:
        """Return the new windows with the price the request states."""
        facts = replace(
            device_facts(cls.CLASS, 20.0, 0.0), size_unit=Units.SQUARE_METER, lifetime_override_in_years=30.0,
            investment_cost_override_in_euro=UncertainValue(best_estimate=12000.0, minimum=10000.0, maximum=14000.0),
            embodied_co2_override_in_kg=1000.0, maintenance_rate_override=UncertainValue.exact(0.0),
            stated_provenance={"investment_cost_override_in_euro": cls.ORIGIN},
        )
        return SubjectCostFacts(cls.NEW, replace(facts, **changes))

    @classmethod
    def stage(cls, from_year: int, *parts: SubjectCostFacts) -> Stage:
        """Return one stage of the house, whose register dates the old windows to 2019."""
        asset = ExistingAsset(
            cls.CLASS, size=10.0, size_unit=Units.SQUARE_METER, installation_year=2019, replaced_by_asset_classes=[cls.CLASS],
            replacement_cost_override_in_euro=UncertainValue.exact(0.0), removal_cost_in_euro=UncertainValue.exact(0.0),
        )
        kept = replace(asset, replaced_by_asset_classes=[]) if any(part.subject == cls.OLD for part in parts) else asset
        inputs = state_inputs([], 0.0, register=ExistingAssetRegister(assets=[kept]))
        return Stage(inputs=replace(inputs, cost_facts=list(parts)), from_year=from_year, label=f"year {from_year}")

    @classmethod
    def unpriced_new(cls) -> SubjectCostFacts:
        """Return the new windows as the translator writes them without a price: zero euro and zero CO2, both placeholders."""
        return cls.new(
            investment_cost_override_in_euro=UncertainValue.exact(0.0), embodied_co2_override_in_kg=0.0, price_is_unknown=True, stated_provenance={}
        )

    @classmethod
    def quote(cls, stage: int = 1, amount_in_euro: float = 15000.0) -> InvestmentOverride:
        """Return the reader's quote for the new windows of one stage."""
        return InvestmentOverride(stage=stage, measure_id=cls.NEW, amount_in_euro=amount_in_euro, source="glazier", main_subject=cls.NEW)

    @classmethod
    def parameters(cls) -> EconomicParameters:
        """Return the assumptions, in which window prices rise by 2 % a year."""
        return EconomicParameters(investment_price_escalation_rates={cls.CLASS: cls.ESCALATION_RATE})

    @classmethod
    def plan(
        cls, *stages: Stage, replaces: Optional[Mapping[str, Sequence[str]]] = None, quotes: Sequence[InvestmentOverride] = (), note: str = REASON
    ) -> RenewalPrices:
        """Return the plan with the renewal of its old windows priced."""
        return RenewalPrices.of_plan(
            stages, cls.REPLACES if replaces is None else replaces, {cls.OLD: note}, quotes, cls.parameters(), CostDatabase()
        )

    @classmethod
    def old_facts(cls, plan: RenewalPrices, stage: int = 0) -> Any:
        """Return the cost facts of the old windows in one stage of a priced plan."""
        return next(part.facts for part in plan.stages[stage].inputs.cost_facts if part.subject == cls.OLD)


class TestThePriceOfTheRenewal:
    """What the old part costs, and when it keeps its unknown price."""

    def test_the_old_part_costs_its_successor_s_price_per_unit(self) -> None:
        """12,000 euro for 20 m2 price 10 m2 at 6,000 euro, with the band, the CO2 and the origin of the new windows."""
        plan = Windows.plan(Windows.stage(0, Windows.old()), Windows.stage(4, Windows.new()))
        facts = Windows.old_facts(plan)

        assert facts.investment_cost_override_in_euro == UncertainValue(best_estimate=6000.0, minimum=5000.0, maximum=7000.0)
        assert facts.embodied_co2_override_in_kg == 500.0 and not facts.price_is_unknown
        assert "what the plan states for its successor 'windows' in stage 1: 600 EUR/m2" in plan.notes[Windows.OLD]
        assert "embodied CO2" not in plan.notes[Windows.OLD] and Windows.REASON not in plan.notes[Windows.OLD]

    def test_the_origin_of_the_price_has_no_pointer_into_the_request_of_another_stage(self) -> None:
        """The ledger would read "/package/measures/0/cost" in the request of the comparison, which has no measures."""
        origin = Windows.old_facts(Windows.plan(Windows.stage(0, Windows.old()), Windows.stage(4, Windows.new()))).stated_provenance[
            "investment_cost_override_in_euro"
        ]

        assert origin == replace(Windows.ORIGIN, request_pointer=None)

    def test_every_stage_before_the_replacement_is_priced_and_the_rest_is_untouched(self) -> None:
        """The first stage of the plan still has the old windows; the new ones keep their own facts."""
        stages = [Windows.stage(0, Windows.old()), Windows.stage(2, Windows.old()), Windows.stage(4, Windows.new())]
        plan = Windows.plan(*stages)

        assert [Windows.old_facts(plan, stage).investment_cost_override_in_euro.best_estimate for stage in (0, 1)] == [6000.0, 6000.0]
        assert plan.stages[2] == stages[2]

    def test_the_first_replacement_decides(self) -> None:
        """A later stage with a dearer window does not change what the comparison pays."""
        dearer = Windows.new(investment_cost_override_in_euro=UncertainValue.exact(40000.0))
        plan = Windows.plan(Windows.stage(0, Windows.old()), Windows.stage(4, Windows.new()), Windows.stage(6, dearer))

        assert Windows.old_facts(plan).investment_cost_override_in_euro.best_estimate == 6000.0

    def test_another_class_leaves_the_embodied_co2_unknown(self) -> None:
        """The price of clay tiles is a fair guess for a slate roof; their CO2 is not that of slate, and the note says so."""
        plan = Windows.plan(Windows.stage(0, Windows.old(asset_class=ComponentType.EXTERIOR_DOOR)), Windows.stage(4, Windows.new()))

        assert Windows.old_facts(plan).embodied_co2_override_in_kg == 0.0
        assert plan.notes[Windows.OLD].endswith("its embodied CO2 is unknown, not zero, and left out of every total")

    @pytest.mark.parametrize(
        "old, new, replaces",
        [
            (Windows.old(renewal_priced_by_successor=False), Windows.new(), Windows.REPLACES),
            (Windows.old(), Windows.new(price_is_unknown=True), Windows.REPLACES),
            (Windows.old(), Windows.new(investment_cost_override_in_euro=None), Windows.REPLACES),
            (Windows.old(), Windows.new(size_unit=Units.ANY), Windows.REPLACES),
            (Windows.old(), Windows.new(), {Windows.NEW: []}),
            (Windows.old(price_is_unknown=False), Windows.new(), Windows.REPLACES),
        ],
        ids=["insulation", "an unpriced successor", "a successor priced by the database", "another unit", "no replacement", "a part with a price"],
    )
    def test_a_part_that_keeps_what_it_had(self, old: SubjectCostFacts, new: SubjectCostFacts, replaces: Dict[str, List[str]]) -> None:
        """Nothing is priced, noted or changed."""
        stages = [Windows.stage(0, old), Windows.stage(4, new)]
        plan = Windows.plan(*stages, replaces=replaces)

        assert not plan.notes and list(plan.stages) == stages

    def test_the_rest_of_the_old_note_stays(self) -> None:
        """What the note says beside the missing price, such as the scope of the part, was lost with it."""
        plan = Windows.plan(
            Windows.stage(0, Windows.old()), Windows.stage(4, Windows.new()), note=f"the house has them; {Windows.REASON}; two panes"
        )

        assert plan.notes[Windows.OLD].startswith("the house has them; its renewal at the end")
        assert plan.notes[Windows.OLD].endswith("no price for renewing it; two panes")

    def test_the_mapping_calls_the_part_priced(self) -> None:
        """Its row then has a price and the new note, and the plan's own unpriced measure keeps its flag and note."""
        mapping = StageMapping(
            measure_ids={}, unpriced=[Windows.OLD, "external_insulation"], costless=[], notes={Windows.OLD: "no price", "external_insulation": "no price"},
            reference_notes={Windows.OLD: "no price"},
            catalogue=StageCatalogue(measure_ids=(), costless_measure_ids=(), main_subjects={}), records=[],
        ).with_priced({Windows.OLD: "the price of the new windows"})

        assert mapping.unpriced == ["external_insulation"]
        assert mapping.notes == {Windows.OLD: "the price of the new windows", "external_insulation": "no price"}

    @pytest.mark.parametrize("stated", [True, False, None])
    def test_the_flag_is_stored_with_the_inputs(self, stated: Optional[bool]) -> None:
        """A file written before the rule existed holds no flag, and its parts keep an unknown price."""
        raw = json.loads(json.dumps(facts_to_json(Windows.old(renewal_priced_by_successor=bool(stated)).facts)))
        if stated is None:
            del raw["renewal_priced_by_successor"]

        assert facts_from_json(raw).renewal_priced_by_successor is bool(stated)


class TestThePricedFacts:
    """`RenewalPrices.priced`: the sizes, the counts, the CO2 and what the source says."""

    @staticmethod
    def priced(old: SubjectCostFacts, new: SubjectCostFacts) -> Any:
        """Return the facts of the old part priced by the band of the new one."""
        price = SuccessorPrice.of_band(new, 1)
        assert price is not None
        return RenewalPrices.priced(old.facts, price)

    def test_the_price_is_scaled_by_the_size_of_a_unit_and_the_co2_by_the_size_of_all(self) -> None:
        """The engine multiplies the price by the count and not the CO2.

        Two new windows of 20 m2 at 12,000 euro each hold 1,000 kg. Three old ones of 10 m2 cost 6,000 euro each, 18,000
        euro in all, and hold 750 kg.
        """
        facts = self.priced(Windows.old(count=3), Windows.new(count=2))

        assert facts.investment_cost_override_in_euro.best_estimate == pytest.approx(6000.0)
        assert facts.embodied_co2_override_in_kg == pytest.approx(750.0)
        assert "600 EUR/m2" in facts.override_source

    def test_a_placeholder_co2_of_the_successor_stays_unknown_and_the_source_says_so(self) -> None:
        """A successor priced by its band whose class has no row carries zero CO2, which the old part took over silently."""
        facts = self.priced(Windows.old(), Windows.new(embodied_co2_override_in_kg=0.0))

        assert facts.embodied_co2_override_in_kg == 0.0 and facts.override_source.endswith(RenewalPrices.UNKNOWN_CARBON_NOTE)

    def test_a_co2_figure_of_the_database_is_read_for_the_old_part_too(self) -> None:
        """Without an override the engine takes the row of the class over the old part's own size."""
        facts = self.priced(Windows.old(), Windows.new(embodied_co2_override_in_kg=None))

        assert facts.embodied_co2_override_in_kg is None and "embodied CO2" not in facts.override_source

    def test_a_fallback_service_life_is_still_named(self) -> None:
        """The year of the renewal rests on it, whatever the renewal costs."""
        facts = self.priced(Windows.old(lifetime_is_engine_fallback=True), Windows.new())

        assert facts.override_source.endswith("its service life is the engine's fallback of 10 years, not a figure of the data")

    def test_an_unstated_origin_adds_none(self) -> None:
        """The old part's other statements stay, and the price is recorded with the note as its source."""
        size = {"size": StatedProvenance(ParameterOrigin.REQUEST, source_text="the request")}
        facts = self.priced(Windows.old(stated_provenance=size), Windows.new(stated_provenance={}))

        assert facts.stated_provenance == size and not facts.price_is_unknown


class TestTheUpdatedNote:
    """`RenewalPrices.updated_note`: the reason for the missing price goes, everything else stays."""

    @pytest.mark.parametrize(
        "note, reason, expected",
        [
            (None, "no price", "new"),
            ("no price", "no price", "new"),
            ("the house has it; no price; one job", "no price", "the house has it; new; one job"),
            ("the house has it", "no price", "the house has it; new"),
            ("the house has it", None, "the house has it; new"),
        ],
        ids=["no note", "only the reason", "the reason among others", "a note without the reason", "no reason"],
    )
    def test_it_replaces_the_reason_only(self, note: Optional[str], reason: Optional[str], expected: str) -> None:
        """A note that still said "unpriced" would contradict the price; one cut short would hide the rest."""
        assert RenewalPrices.updated_note(note, reason, "new") == expected


class TestAReadersQuote:
    """`RenewalPrices.successors` and `SuccessorPrice.of_quote`: the quote wins over the band, at the prices of year 0."""

    #: 15,000 euro of year 4 at the prices of year 0, for 20 m2: 15,000 / 1.02**4.
    QUOTE_IN_YEAR_ZERO_IN_EURO = 13857.68

    @staticmethod
    def successors(*stages: Stage, quotes: Sequence[InvestmentOverride]) -> Dict[str, SuccessorPrice]:
        """Return what the plan pays for the parts that replace old ones."""
        return RenewalPrices.successors(stages, Windows.REPLACES, quotes, Windows.parameters(), CostDatabase())

    @pytest.mark.parametrize(
        "new", [Windows.new(), Windows.unpriced_new(), Windows.new(investment_cost_override_in_euro=None)], ids=["a band", "no price", "a database price"]
    )
    def test_the_quote_wins_over_whatever_price_the_part_has(self, new: SubjectCostFacts) -> None:
        """The plan pays the quote, so a comparison paying the band or nothing would compare two different windows."""
        price = self.successors(Windows.stage(0, Windows.old()), Windows.stage(4, new), quotes=[Windows.quote()])[Windows.OLD]

        assert price.price_per_unit_in_euro.best_estimate == pytest.approx(self.QUOTE_IN_YEAR_ZERO_IN_EURO, abs=0.01)
        assert (price.stage, price.stated_by) == (1, PriceStatement.BY_QUOTE)
        assert price.origin == StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text="reader's quote for windows (stage 1): glazier")

    def test_a_quote_covers_every_unit(self) -> None:
        """A quote of 15,000 euro for three windows is 5,000 euro each; the engine multiplies by the count again."""
        price = SuccessorPrice.of_quote(Windows.new(count=3), Windows.quote(), from_year=0, escalation_rate=0.02)

        assert price.price_per_unit_in_euro == UncertainValue.exact(5000.0)

    def test_a_quote_for_a_later_enlargement_is_not_the_price_of_the_whole_part(self) -> None:
        """5,000 euro for 5 m2 more in stage 2 say nothing of the 20 m2 bought in stage 1."""
        stages = [Windows.stage(0, Windows.old()), Windows.stage(2, Windows.new()), Windows.stage(4, Windows.new(size=25.0))]
        price = self.successors(*stages, quotes=[Windows.quote(stage=2, amount_in_euro=5000.0)])[Windows.OLD]

        assert (price.stage, price.price_per_unit_in_euro.best_estimate) == (1, 12000.0)

    def test_a_part_bought_within_the_quote_for_another_prices_nothing(self) -> None:
        """The plan pays zero for it beside the quote, and its own band would be paid on top of the quote."""
        shutters = replace(Windows.quote(), measure_id="shutters", main_subject="shutters", other_subjects=(Windows.NEW,))

        assert not self.successors(Windows.stage(0, Windows.old()), Windows.stage(4, Windows.new()), quotes=[shutters])

    def test_the_old_windows_cost_the_quote_per_m2_with_an_unknown_co2(self) -> None:
        """Half the size costs half the quote, 692.88 EUR/m2; the quote states no CO2, and the zero of the new part is a placeholder."""
        plan = Windows.plan(Windows.stage(0, Windows.old()), Windows.stage(4, Windows.unpriced_new()), quotes=[Windows.quote()])

        assert Windows.old_facts(plan).investment_cost_override_in_euro.best_estimate == pytest.approx(self.QUOTE_IN_YEAR_ZERO_IN_EURO / 2.0, abs=0.01)
        assert "what the reader's quote states for its successor 'windows' in stage 1: 692.884 EUR/m2" in plan.notes[Windows.OLD]
        assert plan.notes[Windows.OLD].endswith(RenewalPrices.UNKNOWN_CARBON_NOTE)


class TestTheBand:
    """`SuccessorPrice.of_band`: the price a part's own facts state."""

    def test_a_part_without_a_price_of_its_own_has_none(self) -> None:
        """A placeholder zero is no price, and a price of the cost database is not stated in the plan."""
        assert SuccessorPrice.of_band(Windows.unpriced_new(), 1) is None
        assert SuccessorPrice.of_band(Windows.new(investment_cost_override_in_euro=None), 1) is None


class TestTheStagedCommand:
    """`python -m hisim.economics staged` prices the renewal of the comparison."""

    BOUGHT_IN_YEAR = 4
    WORN_OUT_IN_YEAR = 2019 + 10 - SyntheticPlan.YEAR

    @classmethod
    def document(cls, directory: Path, new: SubjectCostFacts, quoted: bool) -> Dict[str, Any]:
        """Write the two jobs of the plan, run the command on them and return the result document."""
        database = directory / "cost_database"
        write_database(str(database))
        parameters = EconomicParameters(
            observation_period_in_years=12, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", apply_subsidies=False, cost_database_path=str(database),
            investment_price_escalation_rate=Windows.ESCALATION_RATE,
        )
        reports: Dict[str, Dict[str, Any]] = {
            "house": {"subjects": {Windows.OLD: None}, "unpriced_subjects": [Windows.OLD], "subject_notes": {Windows.OLD: Windows.REASON}},
            "renovated": {
                "measures": [{"id": Windows.NEW, "status": "used", "options": [], "targets": []}], "subjects": {Windows.NEW: Windows.NEW},
                "unpriced_subjects": [Windows.NEW] if new.facts.price_is_unknown else [], "replaces_subjects": Windows.REPLACES,
            },
        }
        for (name, report), stage in zip(reports.items(), (Windows.stage(0, Windows.old()), Windows.stage(cls.BOUGHT_IN_YEAR, new)), strict=True):
            job = directory / name
            job.mkdir()
            write_inputs(stage.inputs, str(job))
            from hisim.economics.results import EvaluationMatrix

            (job / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).write_text(
                json.dumps(
                    {
                        EvaluationMatrix.SCHEMA_VERSION_KEY: EvaluationMatrix.SCHEMA_VERSION,
                        "brownfield_gross": {"parameters": parameters.to_dict()},
                    }
                ),
                encoding="utf-8",
            )
            StageReports.write(job, **report)
        quotes = [{"stage": 1, "measure_id": Windows.NEW, "amount_in_euro": 15000.0, "source": "glazier"}] if quoted else []
        (directory / "parameters.json").write_text(json.dumps({"investment_overrides": quotes}), encoding="utf-8")
        out = directory / "out" / "economics_result.json"
        assert main([
            "staged", "--stage", f"{directory / 'house'}:0:house", "--stage", f"{directory / 'renovated'}:{cls.BOUGHT_IN_YEAR}:renovated",
            "--parameters", str(directory / "parameters.json"), "--perspective", "brownfield_gross", "--out", str(out),
        ]) == 0
        document: Dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
        return document

    @pytest.mark.parametrize(
        "new, quoted, price_per_m2_in_euro, stated_by",
        [
            (Windows.new(), False, 600.0, PriceStatement.BY_PLAN),
            (Windows.new(), True, 750.0 / 1.02 ** 4, PriceStatement.BY_QUOTE),
            (Windows.unpriced_new(), True, 750.0 / 1.02 ** 4, PriceStatement.BY_QUOTE),
        ],
        ids=["a band", "a band and a quote", "a quote only"],
    )
    def test_the_comparison_pays_the_plan_s_price_when_its_windows_wear_out(
        self, tmp_path: Path, new: SubjectCostFacts, quoted: bool, price_per_m2_in_euro: float, stated_by: PriceStatement
    ) -> None:
        """10 m2 of old windows wear out in year 5 and cost what the plan pays per m2, one year dearer than the quote of year 4.

        The row states present values, so the 6,624.48 euro (band) and 7,650.00 euro (quote) of year 5 are discounted to year 0.
        """
        document = self.document(tmp_path, new, quoted)
        discount_factor = (1.0 + SyntheticPlan.INTEREST_RATE) ** -self.WORN_OUT_IN_YEAR
        row = next(row for row in document["reference"]["by_subject"] if row["subject"] == Windows.OLD)

        assert row["replacement_years"] == [self.WORN_OUT_IN_YEAR] and not row["unpriced"]
        assert row["replacements_in_euro"]["best"] == pytest.approx(10.0 * price_per_m2_in_euro * 1.02 ** self.WORN_OUT_IN_YEAR * discount_factor)
        assert f"what {stated_by.value} for its successor 'windows' in stage 1: {price_per_m2_in_euro:g} EUR/m2" in row["note"]


class TestThePlan:
    """The comparison and the plan with the renewal priced."""

    @staticmethod
    def purchases(timeline: CashFlowTimeline) -> Dict[str, List[Tuple[int, float]]]:
        """Return subject -> `(year, euro)` of every purchase and renewal that costs something."""
        found: Dict[str, List[Tuple[int, float]]] = {}
        for entry in timeline.entries:
            if entry.category in (CostCategory.INVESTMENT, CostCategory.REPLACEMENT) and entry.amount_in_euro.best_estimate:
                found.setdefault(entry.subject, []).append((entry.year, entry.amount_in_euro.best_estimate))
        return found

    @staticmethod
    def evaluate(database: Any, stages: Sequence[Stage]) -> StagedResult:
        """Price the stages over twelve years with constant purchase prices."""
        parameters = EconomicParameters(
            observation_period_in_years=12, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", apply_subsidies=False, investment_price_escalation_rate=0.0,
        )
        return StagedEvaluator(database).evaluate(list(stages), parameters, brownfield_perspective())

    def test_the_comparison_pays_for_its_windows_when_they_wear_out(self, tmp_path: Any) -> None:
        """6,000 euro in the year the old windows wear out; the plan buys the new ones before and pays no renewal."""
        database = write_database(tmp_path)
        due_in = 2019 + 10 - SyntheticPlan.YEAR
        stages = [Windows.stage(0, Windows.old()), Windows.stage(due_in - 1, Windows.new())]
        before = self.evaluate(database, stages)
        after = self.evaluate(database, Windows.plan(*stages).stages)

        assert not self.purchases(before.reference.timeline)
        assert self.purchases(after.reference.timeline) == {Windows.OLD: [(due_in, 6000.0)]}
        assert self.purchases(after.plan.timeline) == {Windows.NEW: [(due_in - 1, 12000.0)]}
