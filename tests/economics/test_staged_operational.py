"""A per-kWh payment a staged plan rebases to a piece's share cites the energy and the share it was rebased to.

`OperationalRebasing` books each piece of a subject a later stage enlarges on its size share of the energy the
active stage sells (owner decision 2026-10-01). Cost provenance spec §4.5: the energy sold and the share are
SIMULATION_OUTPUT records in the plan's ledger, cited by the rebased entries. The plan is the one of
`test_staged_increments.py`: 5 kWp in year 0, 8 kWp from year 2, 1,500 kWh sold a year, EUR 0.05 per kWh.
"""

from dataclasses import replace
from typing import List

import pytest

from hisim.economics.carriers import EnergyCarrier
from hisim.contracts.provenance import ParameterOrigin
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.staged_operational import OperationalRebasing, RebasedPayment
from hisim.economics.subsidies import BenefitKind, OperationalBenefit, PayoutKind, SubsidyCatalog
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType
from tests.economics.synthetic_stages import SyntheticPlan, always_eligible_scheme, brownfield_perspective, synthetic_catalog
from tests.economics.test_staged_increments import INCREMENT, PV, _parameters, _stage, fixture_database  # noqa: F401  # pylint: disable=unused-import

pytestmark = pytest.mark.base

SCHEME = "SYNTHETIC_PV_PREMIUM"
SOLD_IN_KWH = 1500.0


def _catalog() -> SubsidyCatalog:
    """One operational premium of EUR 0.05 per kWh for twenty years, every PV array qualifying."""
    benefit = OperationalBenefit(rate_per_kwh=0.05, carrier=EnergyCarrier.ELECTRICITY, duration_years=20)
    scheme = always_eligible_scheme(SCHEME, BenefitKind.OPERATIONAL, benefit, PayoutKind.OPERATIONAL)
    return synthetic_catalog([replace(scheme, asset_classes=[ComponentType.PV])])


def _split_plan() -> List[Stage]:
    """No array, 5 kWp in year 0, 8 kWp from year 2, each stage selling 1,500 kWh a year."""
    return [_stage(0.0, 0, "baseline"), _stage(5.0, 0, "stage 1", sold=SOLD_IN_KWH), _stage(8.0, 2, "stage 2", sold=SOLD_IN_KWH)]


@pytest.fixture(name="result", scope="module")
def fixture_result(database):
    """The split plan, evaluated with the premium."""
    return StagedEvaluator(database).evaluate(_split_plan(), _parameters(subsidies=True), brownfield_perspective(subsidies=True), _catalog())


class TestTheStaticParts:
    """`OperationalRebasing.awards`, `.annual_energy_sold` and `.share` read one stage."""

    def test_the_awards_are_the_per_kwh_ones_by_subject_and_scheme(self, result):
        """Stage 1 buys the array and earns the premium on electricity."""
        assert OperationalRebasing.awards(result.per_stage[1]) == {(PV, SCHEME): EnergyCarrier.ELECTRICITY}
        assert not OperationalRebasing.awards(result.per_stage[0])

    def test_the_energy_sold_is_annualized(self):
        """375 kWh over a quarter year is 1,500 kWh a year; a carrier selling nothing is absent."""
        inputs = replace(_stage(5.0, 0, "s", sold=375.0).inputs, simulated_period_fraction=0.25)
        assert OperationalRebasing.annual_energy_sold(inputs) == {EnergyCarrier.ELECTRICITY: pytest.approx(1500.0)}
        assert not OperationalRebasing.annual_energy_sold(_stage(5.0, 0, "s").inputs)

    def test_the_share_is_the_subjects_or_none(self):
        """A whole array's share is 1; a stage without the subject has none."""
        assert OperationalRebasing.share(_stage(5.0, 0, "s").inputs, PV) == 1.0
        assert OperationalRebasing.share(_stage(0.0, 0, "s").inputs, PV) is None


class TestRebasing:
    """`OperationalRebasing.rebasing`: the factor of each rebased year and the records behind it."""

    def test_stage_ones_payment_is_rebased_to_five_eighths_from_year_three(self, result):
        """Years 0 to 2 are stage 1's own; from year 3, after the purchase of year 2, the 5 kWp unit is paid on 5/8 of stage 2's energy."""
        ledger = ProvenanceLedger()
        stages = [stage.inputs for stage in result.stages]
        stage_two = replace(stages[2], cost_facts=[replace(item, facts=replace(item.facts, share_of_energy_sold=5 / 8)) for item in stages[2].cost_facts])
        rebased = OperationalRebasing.rebasing([stages[0], stages[1], stage_two], 1, {(PV, SCHEME): EnergyCarrier.ELECTRICITY}, result.active_stage_by_year, ledger)
        payments = rebased[(PV, SCHEME)]
        assert sorted(payments) == list(range(3, SyntheticPlan.HORIZON + 1))
        payment = payments[3]
        assert isinstance(payment, RebasedPayment) and payment.factor == pytest.approx(5 / 8)
        assert {ledger.get(record_id).parameter for record_id in payment.provenance_ids} == {f"{PV}.share_of_energy_sold", "simulation.ELECTRICITY.energy_sold"}

    def test_a_stage_selling_nothing_is_not_rebased(self, result):
        """Nothing valued, nothing to scale."""
        stages = [replace(stage.inputs, billing=[]) for stage in result.stages]
        assert not OperationalRebasing.rebasing(stages, 1, {(PV, SCHEME): EnergyCarrier.ELECTRICITY}, result.active_stage_by_year, ProvenanceLedger())


class TestTheRebasedEntriesCiteTheirRecords:
    """End to end: each piece's payment cites its share and the energy sold."""

    def test_each_piece_cites_its_own_share(self, result):
        """The unit cites 5/8, the increment 3/8; both cite the 1,500 kWh."""
        ledger = result.ledger
        assert ledger is not None
        for subject, share in ((PV, 5 / 8), (INCREMENT, 3 / 8)):
            entry = next(
                entry
                for entry in result.plan.timeline.entries
                if entry.category is CostCategory.SUBSIDY and entry.subject == subject and entry.year == SyntheticPlan.HORIZON
            )
            records = {ledger.get(record_id).parameter: ledger.get(record_id) for record_id in entry.provenance_ids}
            assert records[f"{subject}.share_of_energy_sold"].value == pytest.approx(share)
            assert records["simulation.ELECTRICITY.energy_sold"].value == pytest.approx(SOLD_IN_KWH)
            assert records["simulation.ELECTRICITY.energy_sold"].origin is ParameterOrigin.SIMULATION_OUTPUT
