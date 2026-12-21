"""A one-off purchase is booked once and never renewed (`ComponentCostFacts.one_off`, bead hisim-economics-only-cost-facts-x4n6).

An assessment, a survey or the removal of a chimney is bought once: nothing wears out, so the engine books no
replacement at the end of a service life and credits no residual value at the horizon, whatever life the cost row
states. Every other subject keeps the replacement and residual rules of §3.6. The rule holds in a single evaluation
(`build_investment_schedule`) and in a staged plan, whose residual values are recomputed on the spliced timeline
(`StagedEvaluator._residual_entries`).
"""

from dataclasses import replace

import pytest

from hisim.economics.calculators.context_resolution import DeviceCosting
from hisim.economics.calculators.escalation import RecordedRate
from hisim.economics.calculators.investment import build_investment_schedule
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.economics.serialization import facts_from_json, facts_to_json
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.timeline import CostCategory

from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, heat_pump_stage, write_database
from tests.test_economics_unrecorded_reads import _heat_pump, _resolve

pytestmark = pytest.mark.base


class OneOffCase:
    """The figures of the single-evaluation cases: a five-year life inside a twenty-year horizon."""

    #: The service life the costing states, in years; a renewed subject is bought again at 5, 10 and 15.
    SERVICE_LIFE_IN_YEARS = 5.0
    #: The observation period, in years.
    HORIZON_IN_YEARS = 20
    #: The asset rate, which only dates and escalates the renewals.
    ASSET_RATE = 0.02


@pytest.fixture(name="costing", scope="module")
def fixture_costing() -> DeviceCosting:
    """The German 10 kW heat pump, newly bought, with a five-year service life."""
    costing: DeviceCosting = _resolve(CostDatabase(), _heat_pump())[0]
    return replace(costing, service_life_years=OneOffCase.SERVICE_LIFE_IN_YEARS)


def schedule_of(costing: DeviceCosting):
    """The costing's investment schedule over the case's horizon."""
    return build_investment_schedule(
        costing, costing.gross_investment, RecordedRate(OneOffCase.ASSET_RATE, 7), OneOffCase.HORIZON_IN_YEARS, include_investment=True
    )


def one_off(costing: DeviceCosting) -> DeviceCosting:
    """The same costing, its facts marked one-off."""
    return replace(costing, facts=replace(costing.facts, one_off=True))


class TestASingleEvaluation:
    """`build_investment_schedule` books a one-off purchase in year 0 and nothing after it."""

    def test_a_renewed_subject_is_bought_again_every_service_life_and_written_down(self, costing):
        """The control case: replacements at 5, 10 and 15, and the year-15 unit has nothing left at 20."""
        schedule = schedule_of(costing)

        assert [entry.year for entry in schedule.replacement_entries] == [5, 10, 15]
        assert [entry.category for entry in schedule.year_zero_entries][0] is CostCategory.INVESTMENT

    def test_a_one_off_purchase_has_its_year_zero_investment_and_no_replacement(self, costing):
        """The same costing marked one-off keeps every year-0 entry and loses the three replacements."""
        renewed, once = schedule_of(costing), schedule_of(one_off(costing))

        assert once.year_zero_entries == renewed.year_zero_entries
        assert once.replacement_entries == []
        assert once.reserve_flows == []

    def test_a_one_off_purchase_earns_no_residual_value(self, costing):
        """A life that outlasts the horizon would earn a residual; a one-off purchase earns none.

        With a 30-year life and a 20-year horizon the renewed subject keeps a third of its price at year 20.
        """
        long_lived = replace(costing, service_life_years=30.0)

        assert schedule_of(long_lived).residual_entry is not None
        assert schedule_of(one_off(long_lived)).residual_entry is None

    def test_a_kept_one_off_purchase_is_not_renewed_either(self, costing):
        """A one-off subject that an earlier stage bought and this one keeps is due nothing at all."""
        kept = replace(one_off(costing), is_new_investment=False, first_replacement_year=2)
        schedule = schedule_of(kept)

        assert (schedule.year_zero_entries, schedule.replacement_entries, schedule.residual_entry) == ([], [], None)


class TestAStagedPlan:
    """A one-off purchase of a later stage earns no residual value on the spliced timeline either."""

    @staticmethod
    def entries(result, category: str):
        """The ``(year, best estimate)`` pairs of the heat pump's entries in one category."""
        return [
            (entry.year, entry.amount_in_euro.best_estimate)
            for entry in result.plan.timeline.entries
            if entry.subject == SyntheticPlan.HEAT_PUMP_SUBJECT and entry.category.value == category
        ]

    @staticmethod
    def marked_one_off(stage: Stage) -> Stage:
        """The stage with the heat pump's facts marked one-off."""
        facts = [
            SubjectCostFacts(item.subject, replace(item.facts, one_off=True)) if item.subject == SyntheticPlan.HEAT_PUMP_SUBJECT else item
            for item in stage.inputs.cost_facts
        ]
        return replace(stage, inputs=replace(stage.inputs, cost_facts=facts))

    @pytest.fixture(name="evaluate")
    def fixture_evaluate(self, tmp_path):
        """Evaluate the baseline and one later stage on the synthetic database."""
        database = write_database(str(tmp_path))
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
        )
        return lambda stage: StagedEvaluator(database).evaluate([baseline_stage(), stage], parameters, brownfield_perspective())

    def test_a_purchase_in_year_one_is_renewed_and_written_down_unless_it_is_one_off(self, evaluate):
        """Bought in year 1 with a 10-year life over 12 years: renewed at 11 and written down, or neither.

        The control plan books the replacement at year 11 and the residual of its nine years left at year 12. The
        one-off plan books the same year-1 investment and nothing else.
        """
        renewed, once = evaluate(heat_pump_stage(1)), evaluate(self.marked_one_off(heat_pump_stage(1)))

        assert [year for year, _amount in self.entries(renewed, "REPLACEMENT")] == [11]
        assert [year for year, _amount in self.entries(renewed, "RESIDUAL_VALUE")] == [SyntheticPlan.HORIZON]
        assert self.entries(once, "INVESTMENT") == self.entries(renewed, "INVESTMENT")
        assert (self.entries(once, "REPLACEMENT"), self.entries(once, "RESIDUAL_VALUE")) == ([], [])


class TestTheInputsFile:
    """`economic_inputs.json` carries the flag, so a re-pricing consumer renews what the run renewed."""

    def test_the_flag_survives_a_round_trip(self):
        """Written as ``one_off`` and read back as it was."""
        facts = _heat_pump(one_off=True)

        assert facts_to_json(facts)["one_off"] is True
        assert facts_from_json(facts_to_json(facts)).one_off is True

    def test_a_file_without_the_key_reads_as_renewed(self):
        """A file written before one-off purchases existed holds no key; its subjects are renewed as before."""
        raw = facts_to_json(_heat_pump())
        del raw["one_off"]

        assert facts_from_json(raw).one_off is False
