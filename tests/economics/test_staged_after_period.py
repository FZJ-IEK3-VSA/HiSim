"""A stage that starts after the observation period changes no figure of the plan.

A stage in year ``T + 1`` is accepted as the degenerate "never within the horizon" plan. Because it
never starts inside ``0..T``, it buys nothing, replaces nothing, writes off no sunk cost, adds no
embodied CO2, emits no operational CO2 and produces no subsidy decisions or document rows: every
figure of ``plan`` and ``comparison`` must equal the plan without the after-period stages.
"""

from dataclasses import replace
from pathlib import Path
from typing import Dict

import pytest

from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_energy_effect import MissingEnergyEffect
from hisim.economics.staged_inputs import PlanAttribution
from hisim.economics.subsidies import BenefitKind, OperationalBenefit, PayoutKind, ShareBenefit, SubsidyCatalog, TaxCreditBenefit
from tests.economics.synthetic_stages import (
    SyntheticPlan,
    always_eligible_scheme,
    baseline_stage,
    brownfield_perspective,
    entry_signature,
    envelope_stage,
    heat_pump_stage,
    synthetic_catalog,
    write_database,
)
from tests.economics.test_missing_energy_effect import LetHome

pytestmark = pytest.mark.base


def _with_embodied_mass(stage: Stage) -> Stage:
    """Return a copy of `stage` with nonzero embodied CO2 on every cost subject."""
    masses = {
        SyntheticPlan.BOILER_SUBJECT: 461.0,
        SyntheticPlan.ENVELOPE_SUBJECT: 2000.0,
        SyntheticPlan.HEAT_PUMP_SUBJECT: 1000.0,
    }
    facts = [
        replace(item, facts=replace(item.facts, embodied_co2_override_in_kg=masses.get(item.subject, 500.0)))
        for item in stage.inputs.cost_facts
    ]
    return replace(stage, inputs=replace(stage.inputs, cost_facts=facts))


def _assert_plans_equal_in_every_figure(actual: StagedResult, expected: StagedResult) -> None:
    """Assert that two evaluated plans agree in every cash flow, CO2, sunk-cost and subsidy figure."""
    left, right = actual.plan, expected.plan
    assert entry_signature(left.timeline.entries) == entry_signature(right.timeline.entries)
    assert left.total_npv_in_euro == right.total_npv_in_euro
    assert left.equivalent_annual_cost_in_euro == right.equivalent_annual_cost_in_euro
    assert left.monthly_equivalent_cost_in_euro == right.monthly_equivalent_cost_in_euro
    assert left.monthly_cost_year1_in_euro == right.monthly_cost_year1_in_euro
    assert left.levelized_cost_of_heat_in_euro_per_kwh == right.levelized_cost_of_heat_in_euro_per_kwh
    assert left.npv_by_category == right.npv_by_category
    assert left.npv_by_component == right.npv_by_component
    assert left.npv_by_payer == right.npv_by_payer
    assert left.annual_cost_series_nominal_in_euro == right.annual_cost_series_nominal_in_euro
    assert left.sunk_cost_written_off_in_euro == right.sunk_cost_written_off_in_euro
    assert left.sunk_cost_provenance_ids_by_subject == right.sunk_cost_provenance_ids_by_subject
    assert left.subsidy_decisions == right.subsidy_decisions
    assert left.anyway_credits == right.anyway_credits
    assert left.modernization_levy == right.modernization_levy
    assert left.annual_energy_quantities_by_carrier == right.annual_energy_quantities_by_carrier
    assert left.reference_areas == right.reference_areas

    left_co2, right_co2 = left.lifecycle_co2_result, right.lifecycle_co2_result
    assert left_co2.embodied_co2_in_kg == pytest.approx(right_co2.embodied_co2_in_kg)
    assert left_co2.embodied_by_subject_in_kg == pytest.approx(right_co2.embodied_by_subject_in_kg)
    assert left_co2.operational_co2_by_year_in_kg == pytest.approx(right_co2.operational_co2_by_year_in_kg)
    assert left_co2.operational_co2_by_carrier_in_kg == pytest.approx(right_co2.operational_co2_by_carrier_in_kg)
    assert left_co2.total_co2_in_kg == pytest.approx(right_co2.total_co2_in_kg)
    assert left_co2.emission_factor_by_carrier_in_kg_per_kwh == right_co2.emission_factor_by_carrier_in_kg_per_kwh


def _mixed_subsidy_catalog() -> SubsidyCatalog:
    """Return a synthetic catalogue with an upfront grant, a tax credit and an operational payment."""
    return synthetic_catalog(
        [
            always_eligible_scheme("TEST_GRANT", BenefitKind.SHARE_OF_ELIGIBLE_COST, ShareBenefit(rate=0.2), PayoutKind.UPFRONT_GRANT),
            always_eligible_scheme("TEST_CREDIT", BenefitKind.TAX_CREDIT, TaxCreditBenefit(rate=0.1, years=3), PayoutKind.TAX_CREDIT_SCHEDULE),
            always_eligible_scheme(
                "TEST_OPERATIONAL",
                BenefitKind.OPERATIONAL,
                OperationalBenefit(rate_per_kwh=0.05, carrier=EnergyCarrier.ELECTRICITY, duration_years=5),
                PayoutKind.OPERATIONAL,
            ),
        ]
    )


class TestStageAfterObservationPeriod:
    """A plan whose later stages all start in year ``T + 1`` equals its first stage in every figure."""

    @pytest.mark.parametrize("scope", [ActorScope.SYSTEM, ActorScope.TENANT, ActorScope.LANDLORD])
    def test_let_home_with_all_later_stages_after_period_equals_stage_zero(self, tmp_path: Path, scope: ActorScope) -> None:
        """LetHome with stages 1 and 2 in year T+1 must match stage 0 alone in sunk cost, CO2, subsidies and document."""
        horizon = LetHome.PARAMETERS.observation_period_in_years
        base_stages = [_with_embodied_mass(stage) for stage in LetHome.stages((1.0, 1.0, 1.0))]
        stage_0 = base_stages[0]
        after_stages = [stage_0, replace(base_stages[1], from_year=horizon + 1), replace(base_stages[2], from_year=horizon + 1)]
        perspective = LetHome.perspective(scope)
        evaluator = StagedEvaluator(CostDatabase())

        alone = evaluator.evaluate([stage_0], LetHome.PARAMETERS, perspective)
        with_after = evaluator.evaluate(after_stages, LetHome.PARAMETERS, perspective)

        _assert_plans_equal_in_every_figure(with_after, alone)
        assert with_after.plan.sunk_cost_written_off_in_euro == UncertainValue.exact(0.0)
        assert with_after.stage_starts_within_horizon(0) is True
        assert with_after.stage_starts_within_horizon(1) is False
        assert with_after.stage_starts_within_horizon(2) is False

        doc_alone = StagedDocument(alone, LetHome.PARAMETERS, perspective, measure_ids=LetHome.MEASURE_IDS).write(tmp_path / "alone.json")
        doc_after = StagedDocument(with_after, LetHome.PARAMETERS, perspective, measure_ids=LetHome.MEASURE_IDS).write(tmp_path / "after.json")
        assert doc_after["plan"] == doc_alone["plan"]
        assert doc_after["comparison"] == doc_alone["comparison"]

    def test_subsidised_stage_after_period_books_no_write_off_co2_or_subsidies(self, tmp_path: Path) -> None:
        """With a subsidy catalogue active, a stage at T+1 must add no subsidy decisions, sunk cost or embodied CO2."""
        database = write_database(str(tmp_path / "db"))
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=True,
        )
        perspective = brownfield_perspective(subsidies=True)
        catalog = _mixed_subsidy_catalog()
        baseline = _with_embodied_mass(baseline_stage())
        after_hp = _with_embodied_mass(heat_pump_stage(SyntheticPlan.HORIZON + 1, electricity_sold_in_kwh=1500.0))
        evaluator = StagedEvaluator(database)

        alone = evaluator.evaluate([baseline], parameters, perspective, catalog)
        with_after = evaluator.evaluate([baseline, after_hp], parameters, perspective, catalog)

        _assert_plans_equal_in_every_figure(with_after, alone)
        assert with_after.plan.sunk_cost_written_off_in_euro == UncertainValue.exact(0.0)
        assert with_after.plan.subsidy_decisions == []
        assert PlanAttribution.decisions(with_after, with_after.plan, staged=True) == []
        assert with_after.stage_of_subject(SyntheticPlan.HEAT_PUMP_SUBJECT) is None

        doc_alone = StagedDocument(alone, parameters, perspective).write(tmp_path / "alone.json")
        doc_after = StagedDocument(with_after, parameters, perspective).write(tmp_path / "after.json")
        assert doc_after["plan"] == doc_alone["plan"]
        assert doc_after["comparison"] == doc_alone["comparison"]

    def test_after_period_stage_leaves_earlier_in_period_stage_unchanged(self, tmp_path: Path) -> None:
        """Appending a stage at T+1 after an in-period stage must leave every figure of the in-period plan unchanged."""
        database = write_database(str(tmp_path / "db"))
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=True,
        )
        perspective = brownfield_perspective(subsidies=True)
        catalog = _mixed_subsidy_catalog()
        baseline = _with_embodied_mass(baseline_stage())
        env_0 = _with_embodied_mass(envelope_stage(0))
        hp_after = _with_embodied_mass(heat_pump_stage(SyntheticPlan.HORIZON + 1, electricity_sold_in_kwh=1500.0))
        evaluator = StagedEvaluator(database)

        in_period = evaluator.evaluate([baseline, env_0], parameters, perspective, catalog)
        with_after = evaluator.evaluate([baseline, env_0, hp_after], parameters, perspective, catalog)

        _assert_plans_equal_in_every_figure(with_after, in_period)
        assert with_after.stage_of_subject(SyntheticPlan.ENVELOPE_SUBJECT) == 1
        assert with_after.stage_of_subject(SyntheticPlan.HEAT_PUMP_SUBJECT) is None

        measure_ids: Dict[str, str] = {
            SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation",
            SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system",
        }
        doc_in = StagedDocument(in_period, parameters, perspective, measure_ids=measure_ids).write(tmp_path / "in.json")
        doc_after = StagedDocument(with_after, parameters, perspective, measure_ids=measure_ids).write(tmp_path / "after.json")
        assert doc_after["plan"] == doc_in["plan"]
        assert doc_after["comparison"] == doc_in["comparison"]

    def test_after_period_stage_does_not_withhold_unpriced_figures_or_mark_missing_energy_effect(self, tmp_path: Path) -> None:
        """An unpriced measure-only subject or unsimulated energy effect in stage T+1 must not affect the plan."""
        horizon = LetHome.PARAMETERS.observation_period_in_years
        base_stages = LetHome.stages((1.0, 1.0, 1.0))
        stage_0 = base_stages[0]
        after_stage = replace(base_stages[2], from_year=horizon + 1, measures=("heating_system", "hydraulic_balancing"))
        perspective = LetHome.perspective(ActorScope.SYSTEM)
        evaluator = StagedEvaluator(CostDatabase())

        alone = evaluator.evaluate([stage_0], LetHome.PARAMETERS, perspective)
        with_after = evaluator.evaluate([stage_0, after_stage], LetHome.PARAMETERS, perspective)
        measure_ids = {**LetHome.MEASURE_IDS, "hydraulic_balancing": "hydraulic_balancing"}

        doc_alone = StagedDocument(alone, LetHome.PARAMETERS, perspective, measure_ids=measure_ids).write(tmp_path / "alone.json")
        doc_after = StagedDocument(
            with_after,
            LetHome.PARAMETERS,
            perspective,
            measure_ids=measure_ids,
            unpriced_subjects=["hydraulic_balancing"],
            energy_effect_not_simulated=[[], ["hydraulic_balancing"]],
        ).write(tmp_path / "after.json")

        assert doc_after["unpriced_investment"] is None
        assert doc_after[MissingEnergyEffect.KEY] is None
        assert doc_after["plan"] == doc_alone["plan"]
        assert doc_after["comparison"] == doc_alone["comparison"]

    def test_stage_starting_in_last_year_of_period_still_books_write_off_and_subsidies(self, tmp_path: Path) -> None:
        """Boundary check: a stage at year T (not T+1) is bought inside the period and keeps its write-off and subsidies."""
        database = write_database(str(tmp_path / "db"))
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=True,
        )
        perspective = brownfield_perspective(subsidies=True)
        catalog = _mixed_subsidy_catalog()
        baseline = _with_embodied_mass(baseline_stage())
        hp_at_t = _with_embodied_mass(heat_pump_stage(SyntheticPlan.HORIZON))
        result = StagedEvaluator(database).evaluate([baseline, hp_at_t], parameters, perspective, catalog)

        assert result.stage_starts_within_horizon(1) is True
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate > 0.0
        assert result.plan.sunk_cost_provenance_ids_by_subject
        assert result.plan.subsidy_decisions
        assert PlanAttribution.decisions(result, result.plan, staged=True)
        assert result.plan.lifecycle_co2_result.embodied_by_subject_in_kg[SyntheticPlan.HEAT_PUMP_SUBJECT] == pytest.approx(1000.0)
