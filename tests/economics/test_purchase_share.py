"""A subject whose first purchase shares its work with another one: cladding beside outer insulation priced with its scaffold.

The cladding costs 15,000 EUR, a quarter of it beside the insulation, and wears out after ten years of a twelve-year plan.
Prices rise by 2 % a year.
"""

from dataclasses import replace
from typing import ClassVar, Dict, Sequence

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.economics.serialization import InputCodecs
from hisim.economics.staged import InvestmentOverride, Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_shared_purchases import SharedPurchases
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType
from tests.economics.synthetic_stages import SyntheticPlan, brownfield_perspective, device_facts, inventory_register, write_database

pytestmark = pytest.mark.base


class Facade:
    """The two subjects and the plans that buy them."""

    INSULATION: ClassVar[str] = "external_insulation"
    CLADDING: ClassVar[str] = "facade_surface"
    PRICE_IN_EURO: ClassVar[float] = 15000.0
    SHARE: ClassVar[float] = 0.25
    RATE: ClassVar[float] = 0.02
    REASON: ClassVar[StatedProvenance] = StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text="cladding less render")

    @classmethod
    def cladding(cls) -> ComponentCostFacts:
        """Return the cladding at its share beside the insulation."""
        facts = device_facts(ComponentType.WALL_EXTERNAL_INSULATION, 100.0, cls.PRICE_IN_EURO)
        return replace(facts, purchase_share=cls.SHARE, share_is_beside_subject=cls.INSULATION, stated_provenance={"purchase_share": cls.REASON})

    @classmethod
    def stage(cls, from_year: int, *subjects: str) -> Stage:
        """Return a state of the house with some of the two subjects."""
        facts = {cls.CLADDING: cls.cladding(), cls.INSULATION: device_facts(ComponentType.WALL_INTERNAL_INSULATION, 100.0, 20000.0)}
        return Stage(
            inputs=EvaluationInputs(
                simulation_year=SyntheticPlan.YEAR, simulated_period_fraction=1.0,
                cost_facts=[SubjectCostFacts(subject, facts[subject]) for subject in subjects], billing=[],
                existing_assets=inventory_register(), annual_heat_demand_in_kwh=11000.0, component_sources={},
            ),
            from_year=from_year, label=f"{len(subjects)} measures", measures=subjects,
        )

    @classmethod
    def result(cls, directory: str, stages: Sequence[Stage], quotes: Sequence[InvestmentOverride] = ()) -> StagedResult:
        """Price a plan."""
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", apply_subsidies=False, investment_price_escalation_rate=cls.RATE,
        )
        return StagedEvaluator(write_database(directory)).evaluate(list(stages), parameters, brownfield_perspective(), investment_overrides=quotes)

    @classmethod
    def paid(cls, result: StagedResult) -> Dict[CostCategory, Dict[int, float]]:
        """Return what the plan pays for the cladding, by category and year; two entries of one kind in a year fail."""
        paid: Dict[CostCategory, Dict[int, float]] = {}
        for entry in result.plan.timeline.entries:
            if entry.subject == cls.CLADDING:
                assert entry.year not in paid.get(entry.category, {}), f"{entry.category} is booked twice in year {entry.year}"
                paid.setdefault(entry.category, {})[entry.year] = entry.amount_in_euro.best_estimate
        return paid


class TestThePlan:
    """What the cladding costs, by the year it is bought in."""

    def test_in_one_job_the_first_purchase_costs_its_share_and_the_renewal_the_whole(self, tmp_path) -> None:
        """3,750 of the 15,000 EUR in year 0; in year 10 new cladding needs its own scaffold."""
        paid = Facade.paid(Facade.result(str(tmp_path), [Facade.stage(0), Facade.stage(0, Facade.INSULATION, Facade.CLADDING)]))

        assert paid[CostCategory.INVESTMENT] == {0: pytest.approx(3750.0)}
        assert paid[CostCategory.REPLACEMENT] == {10: pytest.approx(15000.0 * 1.02 ** 10)}

    def test_in_another_year_than_the_insulation_it_costs_its_whole_price(self, tmp_path) -> None:
        """The insulation is done in year 0 and the cladding in year 5, whose request names both measures."""
        stages = [Facade.stage(0), Facade.stage(0, Facade.INSULATION), Facade.stage(5, Facade.INSULATION, Facade.CLADDING)]
        paid = Facade.paid(Facade.result(str(tmp_path), stages))

        assert paid[CostCategory.INVESTMENT] == {5: pytest.approx(15000.0 * 1.02 ** 5)}

    def test_upkeep_the_finish_takes_over_ends_with_the_year_before_it(self, tmp_path) -> None:
        """The insulation costs 200 EUR of upkeep a year until the cladding of year 5 is on it, whose request states none."""
        stages = [Facade.stage(0), Facade.stage(0, Facade.INSULATION), Facade.stage(5, Facade.INSULATION, Facade.CLADDING)]
        for index, rate in ((1, 0.01), (2, 0.0)):
            insulation, *others = stages[index].inputs.cost_facts
            facts = replace(insulation.facts, maintenance_rate_override=UncertainValue.exact(rate))
            stages[index] = replace(stages[index], inputs=replace(stages[index].inputs, cost_facts=[replace(insulation, facts=facts), *others]))

        entries = Facade.result(str(tmp_path), stages).plan.timeline.entries

        upkeep = {entry.year for entry in entries if entry.subject == Facade.INSULATION and entry.category is CostCategory.MAINTENANCE}
        bought = [entry.year for entry in entries if entry.subject == Facade.INSULATION and entry.category is CostCategory.INVESTMENT]
        assert upkeep == {1, 2, 3, 4, 5} and bought == [0]

    @pytest.mark.parametrize("first", [Facade.INSULATION, Facade.CLADDING])
    def test_two_stages_of_one_year_are_one_job(self, tmp_path, first: str) -> None:
        """The year counts, not the stage nor the order; a request with the cladding alone states no share."""
        earlier = Facade.stage(3, first)
        if first == Facade.CLADDING:
            whole = device_facts(ComponentType.WALL_EXTERNAL_INSULATION, 100.0, Facade.PRICE_IN_EURO)
            earlier = replace(earlier, inputs=replace(earlier.inputs, cost_facts=[SubjectCostFacts(Facade.CLADDING, whole)]))
        result = Facade.result(str(tmp_path), [Facade.stage(0), earlier, Facade.stage(3, Facade.INSULATION, Facade.CLADDING)])

        assert Facade.paid(result)[CostCategory.INVESTMENT] == {3: pytest.approx(3750.0 * 1.02 ** 3)}

    def test_a_later_stage_that_only_keeps_both_changes_nothing(self, tmp_path) -> None:
        """Stage 2 buys nothing for the facade."""
        both = (Facade.INSULATION, Facade.CLADDING)
        paid = Facade.paid(Facade.result(str(tmp_path), [Facade.stage(0), Facade.stage(0, *both), Facade.stage(4, *both)]))

        assert paid[CostCategory.INVESTMENT] == {0: pytest.approx(3750.0)}

    def test_beside_a_quote_for_the_insulation_it_costs_its_whole_price(self, tmp_path) -> None:
        """The quote does not say whether it holds a finish."""
        quote = InvestmentOverride(
            stage=1, measure_id=Facade.INSULATION, amount_in_euro=18000.0, source="installer", main_subject=Facade.INSULATION
        )
        paid = Facade.paid(Facade.result(str(tmp_path), [Facade.stage(0), Facade.stage(0, Facade.INSULATION, Facade.CLADDING)], [quote]))

        assert paid[CostCategory.INVESTMENT] == {0: pytest.approx(15000.0)}

    def test_beside_a_quote_in_another_stage_of_the_year_it_costs_its_whole_price(self, tmp_path) -> None:
        """Stage 1 insulates at a quoted price and stage 2 clads, both in year 3: one job, whose quote may hold a finish."""
        quote = InvestmentOverride(
            stage=1, measure_id=Facade.INSULATION, amount_in_euro=18000.0, source="installer", main_subject=Facade.INSULATION
        )
        stages = [Facade.stage(0), Facade.stage(3, Facade.INSULATION), Facade.stage(3, Facade.INSULATION, Facade.CLADDING)]
        paid = Facade.paid(Facade.result(str(tmp_path), stages, [quote]))

        assert paid[CostCategory.INVESTMENT] == {3: pytest.approx(15000.0 * 1.02 ** 3)}

    @pytest.mark.parametrize("year_of_the_first_part", [0, 5])
    def test_beside_a_quote_for_more_insulation_it_costs_its_whole_price(self, tmp_path, year_of_the_first_part: int) -> None:
        """50 of the 100 m2 are insulated in stage 1; the quote prices the other 50, bought in year 5 with the cladding."""
        first = Facade.stage(year_of_the_first_part, Facade.INSULATION)
        insulation = replace(first.inputs.cost_facts[0].facts, size=50.0)
        first = replace(first, inputs=replace(first.inputs, cost_facts=[SubjectCostFacts(Facade.INSULATION, insulation)]))
        quote = InvestmentOverride(
            stage=2, measure_id=Facade.INSULATION, amount_in_euro=9000.0, source="installer", main_subject=Facade.INSULATION
        )
        paid = Facade.paid(Facade.result(str(tmp_path), [Facade.stage(0), first, Facade.stage(5, Facade.INSULATION, Facade.CLADDING)], [quote]))

        assert paid[CostCategory.INVESTMENT] == {5: pytest.approx(15000.0 * 1.02 ** 5)}

    def test_a_quote_covers_the_further_subjects_of_its_measure(self) -> None:
        """A quote for a measure with two cost subjects prices both, so neither lends its work to a finish."""
        quote = InvestmentOverride(
            stage=1, measure_id="facade", amount_in_euro=9000.0, source="installer", main_subject="scaffold", other_subjects=(Facade.INSULATION,)
        )
        assert SharedPurchases.quoted_by_stage([quote], 2) == (frozenset(), frozenset({"scaffold", Facade.INSULATION}))

    def test_a_quote_for_the_cladding_is_paid_as_stated(self, tmp_path) -> None:
        """The share is no discount on a price somebody stated for this very job."""
        quote = InvestmentOverride(stage=1, measure_id=Facade.CLADDING, amount_in_euro=9000.0, source="installer", main_subject=Facade.CLADDING)
        paid = Facade.paid(Facade.result(str(tmp_path), [Facade.stage(0), Facade.stage(0, Facade.INSULATION, Facade.CLADDING)], [quote]))

        assert paid[CostCategory.INVESTMENT] == {0: pytest.approx(9000.0)}

    def test_the_residual_value_is_that_of_what_was_paid(self, tmp_path) -> None:
        """Bought in year 5 at a share, it has 3 of 10 years left in year 12."""
        paid = Facade.paid(Facade.result(str(tmp_path), [Facade.stage(0), Facade.stage(5, Facade.INSULATION, Facade.CLADDING)]))

        assert paid[CostCategory.RESIDUAL_VALUE] == {12: pytest.approx(-0.3 * 3750.0 * 1.02 ** 5)}

    def test_the_first_purchase_cites_the_share_and_the_renewal_does_not(self, tmp_path) -> None:
        """A reader of the renewal's price would look for a share it was not computed with."""
        result = Facade.result(str(tmp_path), [Facade.stage(0), Facade.stage(0, Facade.INSULATION, Facade.CLADDING)])
        ledger = result.ledger
        assert ledger is not None
        cited = {
            entry.category: {ledger.records[record_id].parameter for record_id in entry.provenance_ids}
            for entry in result.plan.timeline.entries if entry.subject == Facade.CLADDING
        }

        assert "facade_surface.purchase_share" in cited[CostCategory.INVESTMENT]
        assert "facade_surface.purchase_share" not in cited[CostCategory.REPLACEMENT]


class TestTheFacts:
    """`ComponentCostFacts.purchase_share`."""

    def test_the_share_survives_the_stored_inputs(self) -> None:
        """The staged command reads the facts from `economic_inputs.json`."""
        assert InputCodecs.COST_FACTS.from_json(InputCodecs.COST_FACTS.as_json(Facade.cladding())) == Facade.cladding()

    @pytest.mark.parametrize("share", [-0.1, 1.1, float("nan")])
    def test_a_share_outside_its_range_is_refused(self, share: float) -> None:
        """Nobody pays less than nothing or more than the price."""
        with pytest.raises(ValueError, match="purchase_share must lie in"):
            replace(Facade.cladding(), purchase_share=share)

    @pytest.mark.parametrize("missing", [{"share_is_beside_subject": None}, {"stated_provenance": {}}])
    def test_a_share_without_its_subject_or_origin_is_refused(self, missing) -> None:
        """Without the subject no plan can tell whether both are one job."""
        with pytest.raises(ValueError, match="needs share_is_beside_subject"):
            replace(Facade.cladding(), **missing)

    def test_a_whole_price_has_no_record(self) -> None:
        """The ledger holds a share only where one was used."""
        assert replace(Facade.cladding(), purchase_share=1.0).purchase_share_record("facade_surface") is None
        record = Facade.cladding().purchase_share_record("facade_surface")
        assert record is not None and (record.parameter, record.value, record.unit) == ("facade_surface.purchase_share", 0.25, "1")
        assert (record.origin, record.source_text) == (ParameterOrigin.CONFIG_OVERRIDE, "cladding less render")
