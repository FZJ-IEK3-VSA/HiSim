"""An old part whose renewal has no price is renewed at what the plan pays for the part that replaces it.

The plans run twelve years without price escalation. The old windows were installed in 2019 for ten years, so they wear out
in plan year 5.
"""

import json
from dataclasses import replace
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.economics.serialization import facts_from_json, facts_to_json
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_cli import StageMapping
from hisim.economics.staged_record import StageCatalogue
from hisim.economics.staged_renewal_prices import RenewalPrices
from hisim.economics.timeline import CashFlowTimeline, CostCategory
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units

from tests.economics.synthetic_stages import SyntheticPlan, brownfield_perspective, device_facts, state_inputs, write_database

pytestmark = pytest.mark.base


class Windows:
    """A house with 10 m2 of old windows, and a plan that replaces them by 20 m2 of new ones for 12,000 euro."""

    OLD = "envelope_window"
    NEW = "windows"
    CLASS = ComponentType.WINDOWS_TRIPLE_GLAZED
    REPLACES = {NEW: [OLD]}
    ORIGIN = StatedProvenance(ParameterOrigin.REQUEST, source_text="the request's cost block", request_pointer="/package/measures/0/cost")

    @classmethod
    def old(cls, **changes: Any) -> SubjectCostFacts:
        """Return the old windows: no price, no known embodied CO2, a life of ten years."""
        facts = replace(
            device_facts(cls.CLASS, 10.0, 0.0), size_unit=Units.SQUARE_METER, lifetime_override_in_years=10.0, embodied_co2_override_in_kg=0.0,
            maintenance_rate_override=UncertainValue.exact(0.0), price_is_unknown=True, renewal_priced_by_successor=True,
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
    def old_facts(cls, plan: RenewalPrices, stage: int = 0) -> Any:
        """Return the cost facts of the old windows in one stage of a priced plan."""
        return next(part.facts for part in plan.stages[stage].inputs.cost_facts if part.subject == cls.OLD)


class TestThePriceOfTheRenewal:
    """What the old part costs, and when it keeps its unknown price."""

    def test_the_old_part_costs_its_successor_s_price_per_unit(self) -> None:
        """12,000 euro for 20 m2 price 10 m2 at 6,000 euro, with the band, the CO2 and the origin of the new windows."""
        plan = RenewalPrices.of_plan([Windows.stage(0, Windows.old()), Windows.stage(4, Windows.new())], Windows.REPLACES)
        facts = Windows.old_facts(plan)

        assert facts.investment_cost_override_in_euro == UncertainValue(best_estimate=6000.0, minimum=5000.0, maximum=7000.0)
        assert facts.embodied_co2_override_in_kg == 500.0 and not facts.price_is_unknown
        assert facts.stated_provenance["investment_cost_override_in_euro"] == Windows.ORIGIN
        assert "'windows' (600 EUR/m2)" in plan.notes[Windows.OLD] and "embodied CO2" not in plan.notes[Windows.OLD]

    def test_every_stage_before_the_replacement_is_priced_and_the_rest_is_untouched(self) -> None:
        """The first stage of the plan still has the old windows; the new ones keep their own facts."""
        stages = [Windows.stage(0, Windows.old()), Windows.stage(2, Windows.old()), Windows.stage(4, Windows.new())]
        plan = RenewalPrices.of_plan(stages, Windows.REPLACES)

        assert [Windows.old_facts(plan, stage).investment_cost_override_in_euro.best_estimate for stage in (0, 1)] == [6000.0, 6000.0]
        assert plan.stages[2] == stages[2]

    def test_the_first_replacement_decides(self) -> None:
        """A later stage with a dearer window does not change what the comparison pays."""
        dearer = Windows.new(investment_cost_override_in_euro=UncertainValue.exact(40000.0))
        plan = RenewalPrices.of_plan([Windows.stage(0, Windows.old()), Windows.stage(4, Windows.new()), Windows.stage(6, dearer)], Windows.REPLACES)

        assert Windows.old_facts(plan).investment_cost_override_in_euro.best_estimate == 6000.0

    def test_another_class_leaves_the_embodied_co2_unknown(self) -> None:
        """The price of clay tiles is a fair guess for a slate roof; their CO2 is not that of slate, and the note says so."""
        plan = RenewalPrices.of_plan(
            [Windows.stage(0, Windows.old(asset_class=ComponentType.EXTERIOR_DOOR)), Windows.stage(4, Windows.new())], Windows.REPLACES
        )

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
        plan = RenewalPrices.of_plan(stages, replaces)

        assert plan.notes == {} and list(plan.stages) == stages

    def test_the_mapping_calls_the_part_priced(self) -> None:
        """Its row then has a price and the new note, and the plan's own unpriced measure keeps its flag and note."""
        mapping = StageMapping(
            measure_ids={}, unpriced=[Windows.OLD, "external_insulation"], costless=[], notes={Windows.OLD: "no price", "external_insulation": "no price"},
            catalogue=StageCatalogue(measure_ids=(), costless_measure_ids=(), main_subjects={}),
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
        after = self.evaluate(database, RenewalPrices.of_plan(stages, Windows.REPLACES).stages)

        assert self.purchases(before.reference.timeline) == {}
        assert self.purchases(after.reference.timeline) == {Windows.OLD: [(due_in, 6000.0)]}
        assert self.purchases(after.plan.timeline) == {Windows.NEW: [(due_in - 1, 12000.0)]}
