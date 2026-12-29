"""How a grant the dwelling gets only once is shared out over the measures and the stages of a plan.

The schemes are made up, so that each amount can be computed by hand: a scheme pays a stated amount for stated asset
classes. What the shipped catalogs pay is tested in ``test_subsidy_once_per_dwelling.py``.
"""

from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.annualization import annual_energy_sold
from hisim.economics.calculators.subsidy_application import build_subsidy_flows
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.subsidies import (
    Benefit,
    BenefitKind,
    Condition,
    EarlierGrants,
    EligibleCostSpec,
    LoanTermsBenefit,
    LumpSumBenefit,
    MeasureForSubsidy,
    PayoutKind,
    PerUnitBenefit,
    ShareBenefit,
    SubsidyCatalog,
    SubsidyContext,
    SubsidyDataError,
    SubsidyDecision,
    SubsidyScheme,
    TaxCreditBenefit,
    solve_dwelling_cumulation,
)
from hisim.economics.subsidies.dwelling import GrantReasons
from hisim.economics.timeline import CostCategory
from hisim.economics.validation import validate_subsidy_catalog
from hisim.loadtypes import ComponentType, Units
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, state_inputs, synthetic_catalog, write_database
from tests.test_economics_data_serialization import write_subsidy_catalog

pytestmark = pytest.mark.base


class Made:
    """Builds the made-up schemes and measures, and solves them."""

    OUTER = ComponentType.WALL_EXTERNAL_INSULATION
    INNER = ComponentType.WALL_INTERNAL_INSULATION
    ROOF = ComponentType.WARM_ROOF_INSULATION

    #: A question no test answers, so a scheme with this condition stays open.
    OPEN = Condition(kind="leaf", fieldname="applicant.household_size", op=">=", value=1)

    PAYOUTS: ClassVar[Dict[type, Tuple[BenefitKind, PayoutKind]]] = {
        TaxCreditBenefit: (BenefitKind.TAX_CREDIT, PayoutKind.TAX_CREDIT_SCHEDULE),
        LoanTermsBenefit: (BenefitKind.SOFT_LOAN, PayoutKind.LOAN_TERMS),
    }
    KINDS: ClassVar[Dict[type, BenefitKind]] = {
        LumpSumBenefit: BenefitKind.LUMP_SUM,
        PerUnitBenefit: BenefitKind.PER_UNIT,
        ShareBenefit: BenefitKind.SHARE_OF_ELIGIBLE_COST,
    }

    @classmethod
    def scheme(cls, scheme_id: str, benefit: Any, *classes: ComponentType, once: bool = True, excludes: Sequence[str] = (), is_open: bool = False,
               not_after: Sequence[str] = ()) -> SubsidyScheme:
        """Return a scheme for the asset classes; a number as `benefit` is a fixed amount in euro."""
        payload: Benefit = benefit if isinstance(benefit, Benefit) else LumpSumBenefit(float(benefit))
        kind, payout = cls.PAYOUTS.get(type(payload)) or (cls.KINDS[type(payload)], PayoutKind.UPFRONT_GRANT)
        return SubsidyScheme(
            id=scheme_id, display_name=scheme_id, country=SyntheticPlan.COUNTRY, region=None, valid_from="1900-01-01", valid_to=None,
            legal_basis="test", url="https://example.invalid", asset_classes=list(classes), measure_kinds=["INSTALL", "REPLACE"],
            eligibility=cls.OPEN if is_open else Condition(kind="all"), benefit_kind=kind, benefit=payload, eligible_cost=EligibleCostSpec(),
            cumulation_group=None, combined_rate_cap=None,
            excludes=list(excludes), payout_kind=payout, once_per_dwelling=once, not_after=tuple(not_after),
        )

    @staticmethod
    def measure(subject: str, asset_class: ComponentType, cost_in_euro: float = 20000.0, area_in_m2: float = 10.0,
                cost: Optional[UncertainValue] = None) -> MeasureForSubsidy:
        """Return one measure of the given cost, a band when `cost` is given."""
        return MeasureForSubsidy(
            subject=subject, facts=ComponentCostFacts(asset_class=asset_class, size=area_in_m2, size_unit=Units.SQUARE_METER), measure_kind="INSTALL",
            cost_by_category={CostCategory.INVESTMENT: cost or UncertainValue.exact(cost_in_euro)}, vat_rate=0.0,
        )

    @staticmethod
    def solve(schemes: List[SubsidyScheme], measures: List[MeasureForSubsidy], interest_rate: float = 0.0, **settings: Any) -> List[SubsidyDecision]:
        """Solve the measures as one evaluation."""
        return solve_dwelling_cumulation(
            synthetic_catalog(schemes), measures, SubsidyContext(), 2026, lambda year: (1.0 + interest_rate) ** -year, **settings
        )

    @staticmethod
    def applied(decisions: List[SubsidyDecision]) -> Dict[str, set]:
        """Return subject -> the ids of the schemes it gets."""
        return {decision.measure_subject: {award.scheme_id for award in decision.applied} for decision in decisions}

    @staticmethod
    def rejected(decision: SubsidyDecision) -> Dict[str, str]:
        """Return the id of each scheme the measure does not get -> the reason."""
        return {row["scheme_id"]: row["reason"] for row in decision.rejected}


class TestTheChoiceWithinAStage:
    """The measures together get the most they can."""

    def test_a_grant_that_shares_only_a_variant_with_the_paid_one_is_paid(self) -> None:
        """FIRST and LAST each exclude MIDDLE but not each other: 500 and 400 EUR are both paid, and MIDDLE is not."""
        schemes = [
            Made.scheme("FIRST", 500, Made.OUTER),
            Made.scheme("MIDDLE", 100, Made.OUTER, Made.INNER, excludes=["FIRST", "LAST"]),
            Made.scheme("LAST", 400, Made.INNER),
        ]
        decisions = Made.solve(schemes, [Made.measure("outer", Made.OUTER), Made.measure("inner", Made.INNER)])
        assert Made.applied(decisions) == {"outer": {"FIRST"}, "inner": {"LAST"}}

    def test_a_grant_is_free_again_when_its_holder_ends_up_without_it(self) -> None:
        """The outer wall alone would take A and B (130 EUR); it gets OTHER (105 EUR) instead when the inner wall takes both, 235 EUR in all."""
        schemes = [
            Made.scheme("A", 50, Made.OUTER, Made.INNER),
            Made.scheme("B", 80, Made.OUTER, Made.INNER),
            Made.scheme("OTHER", 105, Made.OUTER, once=False, excludes=["A", "B"]),
        ]
        decisions = Made.solve(schemes, [Made.measure("outer", Made.OUTER), Made.measure("inner", Made.INNER)])
        assert Made.applied(decisions) == {"outer": {"OTHER"}, "inner": {"A", "B"}}

    def test_a_loan_goes_where_it_is_worth_most_beside_the_other_grants(self) -> None:
        """Half of the loan is written off: 500 EUR for the outer wall, whose own grant pays 9,000 of its 10,000 EUR, and 4,500 EUR for the inner one."""
        schemes = [
            Made.scheme("LOAN", LoanTermsBenefit(interest_rate=0.01, term=10, repayment_grant_rate=0.5), Made.OUTER, Made.INNER),
            Made.scheme("GRANT", 9000, Made.OUTER, once=False),
        ]
        decisions = Made.solve(schemes, [Made.measure("outer", Made.OUTER, 10000.0), Made.measure("inner", Made.INNER, 9000.0)])
        assert Made.applied(decisions) == {"outer": {"GRANT"}, "inner": {"LOAN"}}

    def test_a_tie_is_settled_by_what_the_measures_get_in_the_end(self) -> None:
        """SHARED is worth 100 EUR on either wall; the outer wall loses BY_AREA (100 EUR) to the roof (200 EUR), so the inner wall has more and keeps it."""
        schemes = [
            Made.scheme("SHARED", 100, Made.OUTER, Made.INNER),
            Made.scheme("BY_AREA", PerUnitBenefit(10.0, Units.SQUARE_METER), Made.OUTER, Made.ROOF),
            Made.scheme("OWN", 150, Made.INNER, once=False),
        ]
        measures = [Made.measure("outer", Made.OUTER), Made.measure("inner", Made.INNER), Made.measure("roof", Made.ROOF, area_in_m2=20.0)]
        assert Made.applied(Made.solve(schemes, measures)) == {"outer": set(), "inner": {"SHARED", "OWN"}, "roof": {"BY_AREA"}}

    def test_a_full_tie_goes_to_the_first_measure(self) -> None:
        """Two equal measures: the first in order gets the grant, so a report is the same on every run."""
        decisions = Made.solve([Made.scheme("GRANT", 100, Made.OUTER)], [Made.measure("first", Made.OUTER), Made.measure("second", Made.OUTER)])
        assert Made.applied(decisions) == {"first": {"GRANT"}, "second": set()}
        assert "first" in Made.rejected(decisions[1])["GRANT"]

    @pytest.mark.parametrize("interest_rate, holder", [(0.0, "outer"), (0.05, "inner")])
    def test_later_payments_count_for_less(self, interest_rate: float, holder: str) -> None:
        """A credit of 1,100 EUR over ten years beats a variant of 1,000 EUR today only without interest; at 5 % it is worth 849 EUR."""
        schemes = [
            Made.scheme("CREDIT", TaxCreditBenefit(rate=0.11, years=10), Made.OUTER),
            Made.scheme("TODAY", 1000, Made.INNER, excludes=["CREDIT"]),
        ]
        decisions = Made.solve(schemes, [Made.measure("outer", Made.OUTER, 10000.0), Made.measure("inner", Made.INNER)], interest_rate)
        assert [subject for subject, applied in Made.applied(decisions).items() if applied] == [holder]

    def test_the_best_estimate_decides_and_not_the_maximum(self) -> None:
        """10 % of 10,000 EUR (at most 30,000 EUR) is less than 10 % of 12,000 EUR."""
        band = UncertainValue(minimum=9000.0, best_estimate=10000.0, maximum=30000.0)
        measures = [Made.measure("wide", Made.OUTER, cost=band), Made.measure("sure", Made.INNER, 12000.0)]
        assert Made.applied(Made.solve([Made.scheme("SHARE", ShareBenefit(0.1), Made.OUTER, Made.INNER)], measures)) == {"wide": set(), "sure": {"SHARE"}}

    def test_an_open_grant_is_promised_to_one_measure_only(self) -> None:
        """Whether 3,000 EUR are paid is open for both walls: only one of them reports them as possible."""
        measures = [Made.measure("outer", Made.OUTER), Made.measure("inner", Made.INNER)]
        decisions = Made.solve([Made.scheme("GRANT", 3000, Made.OUTER, Made.INNER, is_open=True)], measures)
        assert [decision.undetermined_upper_bound_in_euro for decision in decisions] == [3000.0, 0.0]
        assert Made.rejected(decisions[1]) == {"GRANT": GrantReasons.open_for("outer")}

    def test_a_measure_without_a_shared_grant_is_solved_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Two walls compete for one grant; the roof beside them has its own and is not decided a second time."""
        from hisim.economics.subsidies import dwelling  # pylint: disable=import-outside-toplevel

        solved: List[str] = []
        original = dwelling.solve_cumulation

        def counted(catalog: SubsidyCatalog, measure: MeasureForSubsidy, *args: Any, **kwargs: Any) -> SubsidyDecision:
            """Note the measure and solve it."""
            solved.append(measure.subject)
            return original(catalog, measure, *args, **kwargs)

        monkeypatch.setattr(dwelling, "solve_cumulation", counted)
        schemes = [Made.scheme("WALL", 100, Made.OUTER, Made.INNER), Made.scheme("ROOF", 100, Made.ROOF)]
        Made.solve(schemes, [Made.measure("outer", Made.OUTER), Made.measure("inner", Made.INNER), Made.measure("roof", Made.ROOF)])
        assert solved.count("roof") == 1


class TestEarlierStages:
    """What an earlier stage received is not paid again."""

    def test_the_first_stage_keeps_the_grant_and_its_variants_and_followers_are_not_paid(self) -> None:
        """After GRANT neither its variant nor the scheme that names it in `not_after` is paid; a scheme of its own is."""
        schemes = [
            Made.scheme("GRANT", 100, Made.OUTER),
            Made.scheme("VARIANT", 200, Made.OUTER, excludes=["GRANT"]),
            Made.scheme("BONUS", 50, Made.OUTER, once=False, not_after=["GRANT"]),
            Made.scheme("OWN", 10, Made.OUTER, once=False),
        ]
        decision = Made.solve(schemes, [Made.measure("later", Made.OUTER)], earlier_grants=EarlierGrants({"GRANT": "wall (stage 1)"}))[0]
        assert {award.scheme_id for award in decision.applied} == {"OWN"}
        assert Made.rejected(decision) == dict.fromkeys(("GRANT", "VARIANT", "BONUS"), GrantReasons.awarded_to("wall (stage 1)"))

    def test_not_after_does_not_hold_within_one_stage(self) -> None:
        """Both are paid in one stage, since the works can be done in the order that is paid."""
        schemes = [Made.scheme("OUTER", 100, Made.OUTER), Made.scheme("INNER", 50, Made.INNER, not_after=["OUTER"])]
        decisions = Made.solve(schemes, [Made.measure("outer", Made.OUTER), Made.measure("inner", Made.INNER)])
        assert Made.applied(decisions) == {"outer": {"OUTER"}, "inner": {"INNER"}}

    def test_a_scheme_that_is_not_met_keeps_its_own_reason(self) -> None:
        """A tenant's grant is refused because of the condition, not because an earlier stage got it; an open one is no longer open."""
        tenants_only = Condition(kind="leaf", fieldname="applicant.actor", op="==", value="TENANT")
        not_met = Made.scheme("NOT_MET", 100, Made.OUTER)
        schemes = [SubsidyScheme(**{**vars(not_met), "eligibility": tenants_only}), Made.scheme("OPEN", 100, Made.OUTER, is_open=True)]
        earlier = EarlierGrants({"NOT_MET": "wall (stage 1)", "OPEN": "wall (stage 1)"})
        decision = Made.solve(schemes, [Made.measure("later", Made.OUTER)], earlier_grants=earlier)[0]
        assert "wall (stage 1)" not in Made.rejected(decision)["NOT_MET"]
        assert Made.rejected(decision)["OPEN"] == GrantReasons.awarded_to("wall (stage 1)")
        assert decision.undetermined_upper_bound_in_euro == 0.0

    def test_an_open_grant_of_an_earlier_stage_is_paid_when_it_can_be_and_not_promised_twice(self) -> None:
        """The later stage gets a grant the earlier one left open when it is eligible; when it is open there too, it stays with the first."""
        earlier = EarlierGrants(left_open={"GRANT": "wall (stage 1)"})
        paid = Made.solve([Made.scheme("GRANT", 100, Made.OUTER)], [Made.measure("later", Made.OUTER)], earlier_grants=earlier)[0]
        still_open = Made.solve([Made.scheme("GRANT", 100, Made.OUTER, is_open=True)], [Made.measure("later", Made.OUTER)], earlier_grants=earlier)[0]
        assert [award.scheme_id for award in paid.applied] == ["GRANT"]
        assert Made.rejected(still_open) == {"GRANT": GrantReasons.open_for("wall (stage 1)")}

    def test_an_unknown_scheme_is_refused(self) -> None:
        """A misspelled id would let the grant be paid again."""
        with pytest.raises(SubsidyDataError, match="GRNAT"):
            Made.solve([Made.scheme("GRANT", 100, Made.OUTER)], [Made.measure("later", Made.OUTER)], earlier_grants=EarlierGrants({"GRNAT": "wall"}))

    def test_of_stages_names_the_first_holder_of_each_grant(self) -> None:
        """Three stages: the grant of the first stage is still held after a second stage that got another one."""
        schemes = [Made.scheme("WALL", 100, Made.OUTER), Made.scheme("ROOF", 100, Made.ROOF), Made.scheme("ASKED", 100, Made.INNER, is_open=True)]
        stages = [Made.solve(schemes, [Made.measure(name, kind)]) for name, kind in (("wall", Made.OUTER), ("roof", Made.ROOF), ("inner", Made.INNER))]
        earlier = EarlierGrants.of_stages(stages)
        assert earlier.received == {"WALL": "wall (stage 0)", "ROOF": "roof (stage 1)"}
        assert earlier.left_open == {"ASKED": "inner (stage 2)"}

    def test_an_open_grant_is_withdrawn_when_a_later_stage_receives_it(self) -> None:
        """The first stage may get GRANT (3,000 EUR) and OTHER (500 EUR). A later stage gets GRANT, so only 500 EUR stay possible."""
        both_open = [Made.scheme("GRANT", 3000, Made.OUTER, is_open=True), Made.scheme("OTHER", 500, Made.OUTER, is_open=True)]
        first = Made.solve(both_open, [Made.measure("first", Made.OUTER)])
        met = [Made.scheme("GRANT", 3000, Made.INNER), Made.scheme("OTHER", 500, Made.OUTER)]
        second = Made.solve(met, [Made.measure("second", Made.INNER)])

        EarlierGrants.withdraw_open(synthetic_catalog(met), [first, second])

        assert first[0].undetermined_upper_bound_in_euro == 500.0
        assert [row["scheme_id"] for row in first[0].undetermined] == ["OTHER"]
        assert Made.rejected(first[0]) == {"GRANT": GrantReasons.awarded_to("second (stage 1)")}
        assert [award.scheme_id for award in second[0].applied] == ["GRANT"]

    def test_without_a_catalog_nothing_is_withdrawn(self) -> None:
        """A plan priced without subsidies has no decisions."""
        EarlierGrants.withdraw_open(None, [[]])


class TestAStagedPlan:
    """The staged evaluator hands each stage the grants of all stages before it."""

    WALLS: ClassVar[Dict[str, Tuple[ComponentType, float]]] = {
        "wall_outer": (Made.OUTER, 20000.0),
        "wall_inner": (Made.INNER, 10000.0),
        "wall_second": (Made.OUTER, 20000.0),
    }

    @classmethod
    def evaluate(cls, directory: Any, schemes: List[SubsidyScheme], start_years: Mapping[str, int], price_rate: float = 0.0) -> StagedResult:
        """Evaluate a plan that adds one wall measure after the other, each in the year given for it."""
        base = baseline_stage()
        boiler = (SyntheticPlan.BOILER_SUBJECT, ComponentType.GAS_HEATER, 15.0, SyntheticPlan.BOILER_INVESTMENT_IN_EURO)
        stages, bought = [base], [boiler]
        for year in sorted(set(start_years.values())):
            bought = bought + [(name, cls.WALLS[name][0], 100.0, cls.WALLS[name][1]) for name, start in start_years.items() if start == year]
            stages.append(Stage(inputs=state_inputs(bought, SyntheticPlan.RENOVATED_ELECTRICITY_IN_KWH), from_year=year, label=f"year {year}"))
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", investment_price_escalation_rate=price_rate,
        )
        return StagedEvaluator(write_database(str(directory))).evaluate(stages, parameters, brownfield_perspective(subsidies=True), synthetic_catalog(schemes))

    @staticmethod
    def booked(result: StagedResult) -> List[tuple]:
        """Return year, subject and amount of every subsidy on the plan's timeline."""
        return [
            (entry.year, entry.subject, pytest.approx(-entry.amount_in_euro.best_estimate))
            for entry in result.plan.timeline.entries
            if entry.category is CostCategory.SUBSIDY
        ]

    def test_a_third_stage_does_not_get_the_grant_of_the_first(self, tmp_path: Any) -> None:
        """The first wall gets OUTER, the dry lining INNER, and a second outer wall in the third stage nothing."""
        schemes = [Made.scheme("OUTER", 3000, Made.OUTER), Made.scheme("INNER", 1000, Made.INNER)]
        result = self.evaluate(tmp_path, schemes, {"wall_outer": 0, "wall_inner": 2, "wall_second": 4})
        assert self.booked(result) == [(0, "wall_outer", 3000.0), (2, "wall_inner", 1000.0)]
        last = next(decision for decision in result.per_stage[3].subsidy_decisions if decision.measure_subject == "wall_second")
        assert "wall_outer (stage 1)" in Made.rejected(last)["OUTER"]

    @pytest.mark.parametrize("start_year, paid", [(0, ("wall_inner", 2100.0)), (4, ("wall_outer", 2000.0 * 1.02**4))])
    def test_the_choice_is_made_in_the_money_of_the_stage(self, tmp_path: Any, start_year: int, paid: tuple) -> None:
        """10 % of 20,000 EUR loses to 2,100 EUR today, and wins after four years of 2 %, when the wall costs 21,649 EUR."""
        schemes = [Made.scheme("SHARE", ShareBenefit(0.1), Made.OUTER), Made.scheme("FIXED", 2100, Made.INNER, excludes=["SHARE"])]
        result = self.evaluate(tmp_path, schemes, {"wall_outer": start_year, "wall_inner": start_year}, price_rate=0.02)
        assert self.booked(result) == [(start_year, *paid)]


class TestTheCatalog:
    """What a catalog file may say, and what it answers."""

    CATALOG = synthetic_catalog(
        [
            Made.scheme("STANDARD", 100, Made.ROOF),
            Made.scheme("ENHANCED", 200, Made.ROOF, excludes=["STANDARD"]),
            Made.scheme("BONUS", 10, Made.ROOF, once=False, excludes=["STANDARD"], not_after=["ENHANCED"]),
        ]
    )

    def test_an_exclusion_applies_both_ways(self) -> None:
        """ENHANCED names STANDARD, and STANDARD conflicts with it as well."""
        standard, enhanced, bonus = self.CATALOG.schemes
        assert standard.conflicts_with(enhanced) and enhanced.conflicts_with(standard)
        assert not enhanced.conflicts_with(bonus)

    def test_variants_and_followers(self) -> None:
        """Only once-per-dwelling schemes are variants; a later stage loses the followers as well."""
        assert self.CATALOG.once_per_dwelling_variants("STANDARD") == {"STANDARD", "ENHANCED"}
        assert self.CATALOG.once_per_dwelling_variants("BONUS") == frozenset()
        assert self.CATALOG.not_paid_after("ENHANCED") == {"STANDARD", "ENHANCED", "BONUS"}
        with pytest.raises(SubsidyDataError, match="NO_SUCH"):
            self.CATALOG.once_per_dwelling_variants("NO_SUCH")

    @pytest.mark.parametrize("value", ["false", "true", 0, 1, None])
    def test_a_flag_must_be_true_or_false(self, value: Any) -> None:
        """The text "false" would count as true; an absent key is false."""
        flag = SubsidyCatalog._flag  # pylint: disable=protected-access
        assert flag({"once_per_dwelling": True}, "once_per_dwelling") is True
        assert flag({}, "once_per_dwelling") is False
        with pytest.raises(SubsidyDataError, match="once_per_dwelling"):
            flag({"id": "S", "once_per_dwelling": value}, "once_per_dwelling")

    @pytest.mark.parametrize("item", [{"once_per_dweling": True}, {"cumulation": {"not_afterwards": []}}])
    def test_an_unknown_key_is_refused(self, item: Dict[str, Any]) -> None:
        """A misspelled key is named, whether it is the scheme's or its cumulation block's."""
        with pytest.raises(SubsidyDataError, match="once_per_dweling|not_afterwards"):
            SubsidyCatalog._refuse_unknown_keys(item, "S")  # pylint: disable=protected-access

    def test_not_after_must_name_an_existing_scheme(self, tmp_path: Any) -> None:
        """A typo would let a later stage of a plan be paid."""
        base = write_subsidy_catalog(tmp_path, [{"cumulation": {"group": None, "not_after": ["XX_TYPO"]}}])
        report = validate_subsidy_catalog("XX", base)
        assert any("not paid after unknown scheme id 'XX_TYPO'" in error for error in report.errors)

    def test_a_scheme_is_either_paid_once_or_shared(self) -> None:
        """Paying a grant to one purchase and sharing it out contradict each other."""
        fields = {**vars(Made.scheme("S", 100, Made.OUTER)), "aggregate_over_subjects_in_stage": True}
        with pytest.raises(SubsidyDataError, match="cannot both be set"):
            SubsidyScheme(**fields)


class TestTheBooking:
    """The steps between the solver and the timeline."""

    def test_the_reasons_name_the_other_purchase(self) -> None:
        """The reports print these sentences."""
        assert GrantReasons.awarded_to("roof (stage 1)") == "already awarded once per dwelling to roof (stage 1)"
        assert GrantReasons.open_for("roof") == "paid once per dwelling and still open for roof"

    def test_annual_energy_sold(self) -> None:
        """625 kWh in a quarter year are 2,500 kWh a year; gas, which sells nothing, is absent."""
        billing = [
            BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=100.0, energy_sold_in_kwh=625.0),
            BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=100.0),
        ]
        assert annual_energy_sold(billing, 0.25) == {EnergyCarrier.ELECTRICITY: 2500.0}

    def test_a_decision_is_not_booked_for_another_purchase(self) -> None:
        """A mix-up of positions fails instead of paying the wrong purchase."""
        purchase: Any = SimpleNamespace(costing=SimpleNamespace(subject="roof"))
        run: Any = None
        with pytest.raises(ValueError, match="'wall' cannot be booked for 'roof'"):
            build_subsidy_flows(purchase, SubsidyDecision(measure_subject="wall"), run, ProvenanceLedger())
