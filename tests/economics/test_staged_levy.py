"""A rent increase after a renovation is permanent: a later stage of the plan adds to it and does not end it.

The German modernization levy lets a landlord raise the rent by 8 % of the modernization cost a year (10 % for a heating
measure), up to 3 euro (0.50 euro) per m2 and month for all increases that begin within six years together. The plans
here run twelve years in Germany without price escalation, so each expected figure is a price times a rate, or a cap.
"""

from dataclasses import replace
from typing import ClassVar, FrozenSet, List, Optional, Sequence, Tuple

import pytest

from hisim.economics.actors import (
    AllocationContext, DE2024Ruleset, ModernizationLevyOutcome, ModernizationLevyParameters, OwnerOccupierRuleset, RentIncrease,
)
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, SubjectCostFacts
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, Perspective
from hisim.economics.results import LevyBindingMechanism, LifecycleCostResult
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.timeline import Actor, CashFlowEntry, CostCategory
from hisim.economics.uncertainty import PerSlot, UncertainValue
from hisim.loadtypes import ComponentType, Units

from tests.economics.synthetic_stages import brownfield_perspective, device_facts, state_inputs

pytestmark = pytest.mark.base


class RentedHouse:
    """Builds and prices the plans of this module: a rented German house that uses no energy."""

    HORIZON: ClassVar[int] = 12
    PARAMETERS: ClassVar[EconomicParameters] = EconomicParameters(
        observation_period_in_years=HORIZON, interest_rate=0.03, country="DE", price_basis_year=2026, co2_price_scenario="none",
        apply_subsidies=False, investment_price_escalation_rate=0.0,
    )
    LANDLORD: ClassVar[Perspective] = replace(brownfield_perspective(), id="landlord", actor_scope=ActorScope.LANDLORD)

    @staticmethod
    def part(subject: str, price_in_euro: float, asset_class: ComponentType = ComponentType.WALL_EXTERNAL_INSULATION) -> SubjectCostFacts:
        """One part that outlives the plan and needs no maintenance."""
        facts = replace(
            device_facts(asset_class, 10.0, price_in_euro), lifetime_override_in_years=40.0, maintenance_rate_override=UncertainValue.exact(0.0),
        )
        return SubjectCostFacts(subject, facts)

    @staticmethod
    def stage(
        from_year: int, parts: Sequence[SubjectCostFacts], living_area_in_m2: float = 100.0, inventory: Sequence[ExistingAsset] = (),
    ) -> Stage:
        """One stage with the given parts."""
        inputs = state_inputs([], 0.0, register=ExistingAssetRegister(assets=list(inventory)))
        return Stage(inputs=replace(inputs, cost_facts=list(parts), living_area_in_m2=living_area_in_m2), from_year=from_year, label=f"year {from_year}")

    @classmethod
    def plan(cls, *purchases: Tuple[int, SubjectCostFacts], living_area_in_m2: float = 100.0, price_escalation_rate: float = 0.0) -> StagedResult:
        """The landlord's view of the empty house followed by one stage per purchase, each keeping the parts before it."""
        stages = [cls.stage(0, [], living_area_in_m2)]
        parts: List[SubjectCostFacts] = []
        for from_year, part in purchases:
            parts = [*parts, part]
            stages.append(cls.stage(from_year, parts, living_area_in_m2))
        parameters = replace(cls.PARAMETERS, investment_price_escalation_rate=price_escalation_rate)
        return StagedEvaluator(CostDatabase()).evaluate(stages, parameters, cls.LANDLORD)

    @staticmethod
    def levy_entries(result: StagedResult, payer: Actor = Actor.TENANT) -> List[CashFlowEntry]:
        """One payer's levy entries of the plan."""
        return [entry for entry in result.plan.timeline.entries if entry.category is CostCategory.MODERNIZATION_LEVY and entry.payer is payer]

    @staticmethod
    def cited(result: LifecycleCostResult, entry: CashFlowEntry) -> FrozenSet[str]:
        """The parameters whose records an entry cites."""
        assert result.ledger is not None
        return frozenset(result.ledger.get(record_id).parameter for record_id in entry.provenance_ids)

    @classmethod
    def rent_increase(cls, result: StagedResult) -> List[float]:
        """What the tenant pays more in years 1 to 12, in euro."""
        by_year = {entry.year: entry.amount_in_euro.best_estimate for entry in cls.levy_entries(result)}
        return [round(by_year.get(year, 0.0), 6) for year in range(1, cls.HORIZON + 1)]


class TestTheIncreaseStays:
    """Each stage's purchases raise the rent from the year after the stage's start to the end of the period."""

    WALL = RentedHouse.part("wall", 5000.0)
    PUMP = RentedHouse.part("pump", 1200.0, ComponentType.HEAT_PUMP)

    def test_insulation_then_a_heat_pump(self):
        """By hand: 8 % of 5,000 = 400 a year from year 1, plus 10 % of 1,200 = 120 a year from year 5.

        Four years of 400 and eight of 520 are 1,600 + 4,160 = 5,760 euro. Without the heat pump it is 12 x 400 = 4,800, so
        the second measure may not lower the sum. The landlord receives what the tenant pays.
        """
        plan = RentedHouse.plan((0, self.WALL), (4, self.PUMP))
        assert RentedHouse.rent_increase(plan) == [400.0] * 4 + [520.0] * 8
        assert sum(RentedHouse.rent_increase(plan)) == 5760.0
        assert sum(RentedHouse.rent_increase(RentedHouse.plan((0, self.WALL)))) == 4800.0
        received = [entry.amount_in_euro.best_estimate for entry in RentedHouse.levy_entries(plan, Actor.LANDLORD)]
        assert received == pytest.approx([-400.0] * 4 + [-520.0] * 8)

    def test_the_increase_follows_the_price_of_its_year(self):
        """The heat pump of year 4 costs 1,200 x 1.02^4 = 1,298.92 at 2 % a year, so it raises the rent by 129.89."""
        plan = RentedHouse.plan((0, self.WALL), (4, self.PUMP), price_escalation_rate=0.02)
        assert RentedHouse.rent_increase(plan)[4] == pytest.approx(400.0 + 0.1 * 1200.0 * 1.02**4)

    def test_a_stage_that_buys_nothing_ends_nothing(self):
        """A third stage with the same parts leaves the rent as it is."""
        stages = [RentedHouse.stage(year, parts) for year, parts in ((0, []), (0, [self.WALL]), (5, [self.WALL]))]
        plan = StagedEvaluator(CostDatabase()).evaluate(stages, RentedHouse.PARAMETERS, RentedHouse.LANDLORD)
        assert RentedHouse.rent_increase(plan) == [400.0] * 12

    @pytest.mark.parametrize("year", [5, 8, 12])
    def test_moving_a_stage_changes_nothing_before_it(self, year):
        """The rent up to year 4 is the same whether the heat pump comes in year 4 or later."""
        early, late = (RentedHouse.rent_increase(RentedHouse.plan((0, self.WALL), (start, self.PUMP))) for start in (4, year))
        assert early[:4] == late[:4] == [400.0] * 4 and set(late[4:year]) <= {400.0}

    @pytest.mark.parametrize("year", [12, 13])
    def test_a_stage_at_the_end_of_the_period_raises_nothing(self, year):
        """A heat pump of year 13 is never bought, and one of year 12 would raise the rent from year 13 on."""
        plan = RentedHouse.plan((0, self.WALL), (year, self.PUMP))
        assert RentedHouse.rent_increase(plan) == [400.0] * 12
        assert plan.plan.modernization_levy == plan.per_stage[1].modernization_levy

    @pytest.mark.parametrize("scope, country", [(ActorScope.OWNER_OCCUPIER, "DE"), (ActorScope.SYSTEM, "DE"), (ActorScope.LANDLORD, "IE")])
    def test_who_books_no_increase(self, scope, country):
        """An owner-occupier pays no rent, the whole system has no payers, and Ireland has no such levy."""
        stages = [RentedHouse.stage(0, []), RentedHouse.stage(0, [self.WALL]), RentedHouse.stage(4, [self.WALL, self.PUMP])]
        view = replace(RentedHouse.LANDLORD, actor_scope=scope)
        plan = StagedEvaluator(CostDatabase()).evaluate(stages, replace(RentedHouse.PARAMETERS, country=country), view).plan
        assert plan.modernization_levy is None
        assert not [entry for entry in plan.timeline.entries if entry.category is CostCategory.MODERNIZATION_LEVY]

    def test_two_stages_of_one_year_are_one_renovation(self):
        """Insulation and heat pump, both of year 0, raise the rent as one stage buying both does: 520 euro."""
        apart = RentedHouse.plan((0, self.WALL), (0, self.PUMP))
        stages = [RentedHouse.stage(0, []), RentedHouse.stage(0, [self.WALL, self.PUMP])]
        together = StagedEvaluator(CostDatabase()).evaluate(stages, RentedHouse.PARAMETERS, RentedHouse.LANDLORD)
        assert RentedHouse.rent_increase(apart) == RentedHouse.rent_increase(together) == [520.0] * 12

    @pytest.mark.parametrize("financing", [None, FinancingPlan(financed_share=1.0, nominal_interest_rate=0.04, term_in_years=10)])
    def test_one_package_of_year_0_is_its_own_evaluation(self, financing):
        """A plan of one stage, and the house as it is with one package of year 0, book the evaluator's levy entry for entry."""
        view = replace(RentedHouse.LANDLORD, financing=financing)
        boiler = ExistingAsset(
            asset_class=ComponentType.GAS_HEATER, size=10.0, size_unit=Units.KILOWATT, installation_year=2010,
            replacement_cost_override_in_euro=UncertainValue.exact(3000.0), replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
        )
        package = RentedHouse.stage(0, [self.WALL, self.PUMP], inventory=[boiler])
        evaluator = EconomicEvaluator(CostDatabase(), RentedHouse.PARAMETERS, plan_year_zero=2026, book_anyway_credit=False)
        plain = evaluator.evaluate(package.inputs, view)
        for stages in ([package], [RentedHouse.stage(0, [], inventory=[boiler]), package]):
            plan = StagedEvaluator(CostDatabase()).evaluate(stages, RentedHouse.PARAMETERS, view).plan
            found, expected = (
                [
                    (entry.year, entry.payer, entry.amount_in_euro, RentedHouse.cited(result, entry))
                    for entry in result.timeline.entries if entry.category is CostCategory.MODERNIZATION_LEVY
                ]
                for result in (plan, plain)
            )
            assert found == expected and len(expected) == 24
            assert plan.modernization_levy == plain.modernization_levy

    def test_the_repayment_grant_of_each_loan_is_deducted(self):
        """A grant of a tenth of each loan, at 2 % a year: 8 % of (5,000 - 500) = 360, and 360 x 1.02^4 for the roof of year 4.

        The roof's loan is taken out on its price of year 4, 5,000 x 1.02^4, so its grant is a tenth of that.
        """
        loan = FinancingPlan(financed_share=1.0, nominal_interest_rate=0.04, term_in_years=10, repayment_grant_share=0.1)
        stages = [RentedHouse.stage(0, []), RentedHouse.stage(0, [self.WALL]), RentedHouse.stage(4, [self.WALL, RentedHouse.part("roof", 5000.0)])]
        plan = StagedEvaluator(CostDatabase()).evaluate(
            stages, replace(RentedHouse.PARAMETERS, investment_price_escalation_rate=0.02), replace(RentedHouse.LANDLORD, financing=loan)
        )
        assert RentedHouse.rent_increase(plan) == pytest.approx([360.0] * 4 + [360.0 + 360.0 * 1.02**4] * 8)

    def test_the_entries_cite_every_increase_they_contain(self):
        """Year 5 rests on both purchases, the heat pump's price level and the levy rule; year 4 on the insulation only."""
        plan = RentedHouse.plan((0, self.WALL), (4, self.PUMP))
        cited = {entry.year: RentedHouse.cited(plan.plan, entry) for entry in RentedHouse.levy_entries(plan)}
        assert {"wall.investment_cost_override_in_euro", "allocation_DE_2024.modernization_levy.cap_window_in_years"} <= cited[4]
        assert not any(parameter.startswith("pump") for parameter in cited[4])
        assert cited[4] | {"pump.investment_cost_override_in_euro", "parameters.investment_price_escalation_rate"} <= cited[5]

    def test_the_entries_belong_to_the_last_stage_that_raised_the_rent(self):
        """The stage each entry came from: the insulation's until year 4, then the heat pump's."""
        plan = RentedHouse.plan((0, self.WALL), (4, self.PUMP))
        owners = [
            stage for stage, entry in zip(plan.stage_by_entry, plan.plan.timeline.entries, strict=True)
            if entry.category is CostCategory.MODERNIZATION_LEVY and entry.payer is Actor.TENANT
        ]
        assert owners == [1] * 4 + [2] * 8

    def test_the_summary_states_all_increases_together(self):
        """520 euro a year, of which 120 are the heating measure's; no cap binds."""
        levy = RentedHouse.plan((0, self.WALL), (4, self.PUMP)).plan.modernization_levy
        assert levy is not None and not levy.cap_binding_in_best_estimate
        amounts = (levy.annual_amount_in_euro, levy.general_leg_in_euro, levy.heating_leg_in_euro)
        assert [amount.best_estimate for amount in amounts] == pytest.approx([520.0, 400.0, 120.0])


class TestTheCapsHoldTogether:
    """10 m2 of living area: all increases that begin within six years stay below 3 x 10 x 12 = 360 euro a year."""

    AREA_IN_M2 = 10.0

    @pytest.mark.parametrize(
        "second_year, second_increase", [(4, 160.0), (5, 160.0), (6, 360.0), (9, 360.0)],
    )
    def test_the_general_cap(self, second_year, second_increase):
        """By hand: 2,500 x 8 % = 200 from year 1; 6,250 x 8 % = 500 would follow, of which 360 - 200 = 160 is left.

        A roof of year 6 raises the rent from year 7, six years after the first increase, and has the whole cap of 360 again.
        """
        plan = RentedHouse.plan((0, RentedHouse.part("wall", 2500.0)), (second_year, RentedHouse.part("roof", 6250.0)), living_area_in_m2=self.AREA_IN_M2)
        increase = RentedHouse.rent_increase(plan)
        assert increase == [200.0] * second_year + [pytest.approx(200.0 + second_increase)] * (12 - second_year)
        levy = plan.plan.modernization_levy
        assert levy is not None and levy.cap_binding_in_best_estimate
        assert levy.binding_mechanism_by_slot.best_estimate == f"{LevyBindingMechanism.GENERAL_CAP} 3.00 EUR/m2*mo"

    def test_the_heating_cap(self):
        """0.50 x 10 x 12 = 60 euro for heating measures: 500 x 10 % = 50 for the first, so 10 are left of the second's 50."""
        pump, solar = RentedHouse.part("pump", 500.0, ComponentType.HEAT_PUMP), RentedHouse.part("solar", 500.0, ComponentType.SOLAR_THERMAL_SYSTEM)
        plan = RentedHouse.plan((0, pump), (3, solar), living_area_in_m2=self.AREA_IN_M2)
        assert RentedHouse.rent_increase(plan) == [50.0] * 3 + [60.0] * 9

    def test_an_increase_the_cap_removes_whole_is_named(self):
        """The first renovation uses the cap up; the second adds nothing, and the verdict says that the cap decided it."""
        plan = RentedHouse.plan((0, RentedHouse.part("wall", 4500.0)), (4, RentedHouse.part("roof", 5000.0)), living_area_in_m2=self.AREA_IN_M2)
        assert RentedHouse.rent_increase(plan) == [360.0] * 12
        assert plan.per_stage[1].modernization_levy is not None and not plan.per_stage[1].modernization_levy.cap_binding_in_best_estimate
        assert plan.plan.modernization_levy is not None and plan.plan.modernization_levy.cap_binding_in_best_estimate

    def test_the_caps_hold_in_every_world(self):
        """Costs from 1,250 to 5,000 euro: 100, 200 and 400 (cut to 360) euro, so the second has 260, 160 and 0 left."""
        band = UncertainValue(best_estimate=2500.0, minimum=1250.0, maximum=5000.0)
        ruleset = DE2024Ruleset.load()
        context = AllocationContext(horizon_years=12, living_area_in_m2=self.AREA_IN_M2, modernization_cost_in_euro=band)
        increases = ruleset.rent_increases([(1, context), (4, context)])
        assert [increase.first_year for increase in increases] == [1, 4]
        first, second = increases[0].outcome, increases[1].outcome
        assert first.total_in_euro == UncertainValue(best_estimate=200.0, minimum=100.0, maximum=360.0)
        assert [legs[1] for legs in (second.legs_by_slot.low, second.legs_by_slot.best_estimate, second.legs_by_slot.high)] == [100.0, 160.0, 0.0]
        together = ModernizationLevyOutcome.together([first, second]).total_in_euro
        assert together == UncertainValue(best_estimate=360.0, minimum=200.0, maximum=360.0)


class TestTheIncreasesOfARuleset:
    """`rent_increases`, `RentIncrease` and `ModernizationLevyOutcome` on their own."""

    CONTEXT = AllocationContext(horizon_years=12, modernization_cost_in_euro=UncertainValue.exact(5000.0), levy_provenance_ids=(3,))

    def test_a_limited_duration_counts_from_each_start(self):
        """Two years each: the increase of year 1 is paid in years 1 and 2, the one of year 2 in 2 and 3."""
        ruleset = DE2024Ruleset(levy=ModernizationLevyParameters(duration_in_years=2))
        increases = ruleset.rent_increases([(1, self.CONTEXT), (2, replace(self.CONTEXT, levy_provenance_ids=(7,)))])
        assert [(item.first_year, item.last_year, item.provenance_ids) for item in increases] == [(1, 2, (3,)), (2, 3, (3, 7))]
        tenant = [entry for entry in RentIncrease.entries(increases, 12) if entry.payer is Actor.TENANT]
        assert [(entry.year, entry.amount_in_euro.best_estimate) for entry in tenant] == [(1, 400.0), (2, 800.0), (3, 400.0)]
        assert [increases[0].is_paid_in(year) for year in (0, 1, 2, 3)] == [False, True, True, False]
        highest = RentIncrease.largest(increases, 12)
        assert highest is not None and highest.total_in_euro.best_estimate == 800.0

    def test_who_has_no_levy_has_no_increase(self):
        """An owner-occupier, a ruleset without a levy and a modernization that cost nothing."""
        assert not OwnerOccupierRuleset().rent_increases([(1, self.CONTEXT)])
        assert not DE2024Ruleset(apply_modernization_levy=False).rent_increases([(1, self.CONTEXT)])
        assert not DE2024Ruleset().rent_increases([(1, AllocationContext(horizon_years=12))])
        assert not RentIncrease.entries([], 12) and RentIncrease.largest([], 12) is None

    def test_an_increase_past_the_period_is_not_the_largest(self):
        """Nothing is paid within three years when the increase begins in year 4."""
        increases = DE2024Ruleset().rent_increases([(4, self.CONTEXT)])
        assert RentIncrease.largest(increases, 3) is None and not RentIncrease.entries(increases, 3)

    def test_the_legs_together(self):
        """(0, 400) twice is (0, 800) in every world; one increase alone is itself."""
        outcome = DE2024Ruleset().compute_modernization_levy(self.CONTEXT)
        assert ModernizationLevyOutcome.legs_together([outcome, outcome]) == PerSlot((0.0, 800.0), (0.0, 800.0), (0.0, 800.0))
        assert ModernizationLevyOutcome.legs_together([]) == PerSlot((0.0, 0.0), (0.0, 0.0), (0.0, 0.0))
        assert ModernizationLevyOutcome.together([outcome]) is outcome

    def test_the_summary_of_an_increase(self):
        """The amount and its legs of an increase; None without one and for one of zero."""
        ruleset = DE2024Ruleset()
        summary = ModernizationLevyOutcome.summary_of(ruleset.compute_modernization_levy(self.CONTEXT))
        assert summary is not None and summary.annual_amount_in_euro == summary.general_leg_in_euro == UncertainValue.exact(400.0)
        assert ModernizationLevyOutcome.summary_of(None) is None
        assert ModernizationLevyOutcome.summary_of(ruleset.compute_modernization_levy(AllocationContext(horizon_years=12))) is None

    @pytest.mark.parametrize(
        "verdicts, expected",
        [
            (["8% of eligible cost, below cap", "§559 general cap 3.00 EUR/m2*mo"], "§559 general cap 3.00 EUR/m2*mo"),
            (["§559e heating cap 0.50 EUR/m2*mo and §559 general cap 3.00 EUR/m2*mo", "§559 general cap 3.00 EUR/m2*mo"],
             "§559e heating cap 0.50 EUR/m2*mo and §559 general cap 3.00 EUR/m2*mo"),
            (["8% of eligible cost, below cap", "10% of eligible cost, below cap"], "8% of eligible cost, below cap"),
            ([None, None], None),
        ],
    )
    def test_the_verdict_on_several_increases(self, verdicts: List[Optional[str]], expected: Optional[str]):
        """Every cap that cut one of them, else the rate of the first."""
        assert LevyBindingMechanism.of_several(verdicts) == expected
