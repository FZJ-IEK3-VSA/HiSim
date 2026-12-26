"""A plan's embodied CO2, through the whole staged evaluator: the mass of one installation times those the plan makes.

``test_figure_input_ids.py`` tests the rule on results built by hand. Here the evaluator itself hands the rule each stage's
start year and the subjects it pays for.
"""

from dataclasses import replace
from typing import ClassVar, Dict, Tuple

import pytest

from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, heat_pump_stage, write_database

pytestmark = pytest.mark.base

BOILER, HEAT_PUMP, FACADE = SyntheticPlan.BOILER_SUBJECT, SyntheticPlan.HEAT_PUMP_SUBJECT, SyntheticPlan.ENVELOPE_SUBJECT


class EmbodiedPlan:
    """The synthetic plan over 15 years, with a mass for each device; each lives 10 years."""

    HORIZON = 15
    MASS_IN_KG: ClassVar = {BOILER: 461.0, HEAT_PUMP: 1000.0, FACADE: 2000.0}

    @classmethod
    def _with_masses(cls, stage: Stage) -> Stage:
        """Return a stage whose devices state their embodied CO2."""
        facts = [replace(item, facts=replace(item.facts, embodied_co2_override_in_kg=cls.MASS_IN_KG[item.subject])) for item in stage.inputs.cost_facts]
        return replace(stage, inputs=replace(stage.inputs, cost_facts=facts))

    @classmethod
    def evaluate(cls, directory: str, *heat_pump_years: int, context: InstallationContext = InstallationContext.BROWNFIELD) -> StagedResult:
        """Evaluate the house with its old boiler, followed by one stage with a facade and a heat pump per year given."""
        parameters = EconomicParameters(
            observation_period_in_years=cls.HORIZON, interest_rate=SyntheticPlan.INTEREST_RATE, country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR, co2_price_scenario="none", apply_subsidies=False,
        )
        stages = [cls._with_masses(stage) for stage in (baseline_stage(), *(heat_pump_stage(year) for year in heat_pump_years))]
        return StagedEvaluator(write_database(directory)).evaluate(stages, parameters, replace(brownfield_perspective(), installation_context=context))


@pytest.mark.parametrize(
    ("heat_pump_years", "expected_in_kg"),
    [
        # Bought in year 0 and again in year 10. The boiler is never renewed.
        ((0,), {FACADE: 4000.0, HEAT_PUMP: 2000.0}),
        # The second time is year 11.
        ((1,), {FACADE: 4000.0, HEAT_PUMP: 2000.0}),
        # The boiler is renewed once before year 5. The next heat pump would come in year 15, when the plan ends.
        ((5,), {BOILER: 461.0, FACADE: 2000.0, HEAT_PUMP: 1000.0}),
        # The second stage keeps the facade and the heat pump, and renews both in year 10.
        ((0, 5), {FACADE: 4000.0, HEAT_PUMP: 2000.0}),
    ],
    ids=["year 0", "year 1", "year 5", "years 0 and 5"],
)
def test_the_mass_counts_once_per_installation(tmp_path, heat_pump_years: Tuple[int, ...], expected_in_kg: Dict[str, float]):
    """Every device counts as often as the plan buys it, whichever stage does."""
    plan = EmbodiedPlan.evaluate(str(tmp_path), *heat_pump_years).plan
    assert plan.lifecycle_co2_result.embodied_by_subject_in_kg == pytest.approx(expected_in_kg)


def test_a_kept_device_is_bought_once_in_a_new_house_too(tmp_path):
    """Without an inventory each stage's own evaluation buys everything it holds; the plan buys the heat pump in year 0 only."""
    plan = EmbodiedPlan.evaluate(str(tmp_path), 0, 5, context=InstallationContext.GREENFIELD).plan
    masses_in_kg = plan.lifecycle_co2_result.embodied_by_subject_in_kg
    assert (masses_in_kg[FACADE], masses_in_kg[HEAT_PUMP]) == pytest.approx((4000.0, 2000.0))


def test_a_device_two_stages_install_cites_the_records_of_both(tmp_path):
    """The purchase belongs to one stage and the renewal to the next, so its mass rests on the records of both."""
    result = EmbodiedPlan.evaluate(str(tmp_path), 0, 5)
    first, second = (set(stage.lifecycle_co2_result.embodied_provenance_ids_by_subject[HEAT_PUMP]) for stage in result.per_stage[1:])
    assert first != second
    assert set(result.plan.lifecycle_co2_result.embodied_provenance_ids_by_subject[HEAT_PUMP]) == first | second


def test_a_stage_after_the_horizon_adds_nothing(tmp_path):
    """Its purchases are never made, so the plan holds what the old house holds."""
    result = EmbodiedPlan.evaluate(str(tmp_path), EmbodiedPlan.HORIZON + 1)
    plan, reference = (part.lifecycle_co2_result.embodied_by_subject_in_kg for part in (result.plan, result.reference))
    assert plan == reference and set(plan) == {BOILER}
