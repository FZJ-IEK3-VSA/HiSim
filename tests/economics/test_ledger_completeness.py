"""The completeness test of the cost provenance spec, step 3 (§4.5).

Every entry cites, every record is rated or states its origin, and no calculator reads a cost database value without a
record.

The reference setups here are the in-memory ones: the report fixture under three parameter sets, with and without a
gas bill, in every perspective of the report goldens and in the operating-only, financed, landlord, macroeconomic
and greenfield views; the synthetic staged plans of `test_year_zero_prices.py`; staged plans on the shipped database in
five views; and the split plan whose per-kWh payments are rebased (`test_staged_operational.py`). The economic
examples and the RenoVisor runs simulate first and are covered by `tests/test_ledger_completeness_runs.py`.
"""

import tempfile
from dataclasses import replace
from typing import Iterator, List

import pytest

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import evaluator as evaluator_module
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.facts import BillingDeterminants
from hisim.economics.financing import FinancingPlan
from hisim.economics.perspectives import Accounting, ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.subsidies import SubsidyCatalog
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory
from hisim.loadtypes import ComponentType
from tests.economics import test_year_zero_prices as year_zero
from tests.economics.ledger_completeness import DatabaseReadTracker, LedgerCompleteness
from tests.economics.synthetic_stages import brownfield_perspective, write_database
from tests.economics.test_staged_increments import _parameters, fixture_database  # noqa: F401  # pylint: disable=unused-import
from tests.economics.test_staged_operational import _catalog, _split_plan
from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES, make_inputs

pytestmark = pytest.mark.base

BROWNFIELD = InstallationContext.BROWNFIELD
#: The views beyond the report goldens' perspectives: operating only, three loans, the landlord, macro and greenfield.
EXTRA_VIEWS = [
    Perspective(id="operating", installation_context=InstallationContext.OPERATING_ONLY, subsidy_mode=SubsidyMode.full()),
    Perspective(id="default_loan", installation_context=BROWNFIELD, subsidy_mode=SubsidyMode.full(), financing=FinancingPlan()),
    Perspective(
        id="kfw_loan",
        installation_context=BROWNFIELD,
        subsidy_mode=SubsidyMode.full(),
        financing=FinancingPlan(financed_share=0.6, subsidized_by_scheme_id="DE_KFW_358_LOAN_2024"),
    ),
    Perspective(
        id="landlord_loan",
        installation_context=BROWNFIELD,
        actor_scope=ActorScope.LANDLORD,
        subsidy_mode=SubsidyMode.full(),
        financing=FinancingPlan(financed_share=0.5, nominal_interest_rate=0.05, term_in_years=10),
    ),
    Perspective(id="macro", installation_context=BROWNFIELD, accounting=Accounting.MACROECONOMIC),
    Perspective(id="greenfield", installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.full()),
]
#: The parameter sets of the report fixture: the defaults, configured rates, and Ireland.
PARAMETER_SETS = {
    "default": PARAMETERS,
    "configured": replace(
        PARAMETERS,
        interest_rate=0.05,
        general_price_escalation_rate=0.025,
        spread_escalation_rate=0.01,
        grid_fee_escalation_rate=0.015,
        co2_damage_cost_in_euro_per_ton=300.0,
    ),
    "ie": replace(PARAMETERS, country="IE"),
}


@pytest.fixture(name="tracker")
def fixture_tracker() -> Iterator[DatabaseReadTracker]:
    """A read tracker installed for the test."""
    with DatabaseReadTracker().installed() as tracker:
        yield tracker


def _entry(provenance_ids=(0,)) -> CashFlowEntry:
    """An investment of 100 EUR in year 0 citing the given ids."""
    return CashFlowEntry(
        year=0,
        category=CostCategory.INVESTMENT,
        subject="HeatPump",
        amount_in_euro=UncertainValue.exact(100.0),
        payer=Actor.SYSTEM,
        provenance_ids=provenance_ids,
    )


class TestLedgerCompleteness:
    """`LedgerCompleteness.problems`: checks (a) and (b) on one timeline."""

    def test_an_entry_without_an_id_is_a_problem(self):
        """Check (a)."""
        problems = LedgerCompleteness.problems("view", CashFlowTimeline(entries=[_entry(())]), ProvenanceLedger())
        assert problems == ["view: entry year 0 INVESTMENT HeatPump cites no record"]

    def test_a_legacy_shim_record_is_a_problem(self):
        """Check (b): an origin that needs a class and is no D13 origin; the ledger itself refuses an unrated sourced one."""
        ledger = ProvenanceLedger()
        ledger.record(ParameterProvenance(parameter="x", value=1.0, origin=ParameterOrigin.LEGACY_MIGRATION_SHIM, unit="1"))
        assert LedgerCompleteness.problems("view", CashFlowTimeline(entries=[_entry()]), ledger) == [
            "view: LEGACY_MIGRATION_SHIM record x has no class and an origin that needs one"
        ]
        with pytest.raises(ValueError, match="states no evidence class"):
            ledger.record(ParameterProvenance(parameter="y", value=1.0, origin=ParameterOrigin.DATABASE_ENTRY, source_ids=("s",)))

    def test_a_request_value_goes_without_a_class(self):
        """D13: a value HiSim did not source states its origin and its source text, no class."""
        ledger = ProvenanceLedger()
        ledger.record(ParameterProvenance(parameter="x", value=1.0, origin=ParameterOrigin.REQUEST, source_text="the request", unit="1"))
        assert not LedgerCompleteness.problems("view", CashFlowTimeline(entries=[_entry()]), ledger)

    def test_an_out_of_range_record_id_is_a_problem(self):
        """An entry citing a record id outside [0, len(ledger)) is reported."""
        ledger = ProvenanceLedger()
        ledger.record(ParameterProvenance(parameter="x", value=1.0, origin=ParameterOrigin.REQUEST, source_text="the request", unit="1"))
        problems = LedgerCompleteness.problems("view", CashFlowTimeline(entries=[_entry((1,))]), ledger)
        assert problems == ["view: entry year 0 INVESTMENT HeatPump cites out-of-range record id 1 (ledger has 1)"]


class TestDatabaseReadTracker:
    """`DatabaseReadTracker`: check (c) is enforced, and only inside evaluations."""

    def test_the_parameter_of_a_device_field_is_its_records(self):
        """A field stored under another file key is recorded under that key."""
        entry = CostDatabase().get_device_entry(ComponentType.HEAT_PUMP, 2026, "DE")
        assert DatabaseReadTracker.parameter_of(entry, "vat_rate") == f"{entry.entry_key}.vat_rate"

    def test_an_unrecorded_read_inside_an_evaluation_is_a_problem(self, tracker, monkeypatch):
        """A calculator reading the battery row's VAT rate, which the fixture never prices, leaves no record."""
        database = CostDatabase()
        original = evaluator_module.annual_energy_quantities

        def reading_quantities(*args, **kwargs):
            assert database.get_device_entry(ComponentType.BATTERY, 2026, "DE").vat_rate is not None
            return original(*args, **kwargs)

        monkeypatch.setattr(evaluator_module, "annual_energy_quantities", reading_quantities)
        EconomicEvaluator(database, PARAMETERS).evaluate(make_inputs(), PERSPECTIVES[0])
        assert len(tracker.problems) == 1 and "BATTERY" in tracker.problems[0] and "vat_rate without a record" in tracker.problems[0]

    def test_a_read_outside_an_evaluation_is_not_counted(self, tracker):
        """An audit table may inspect the data freely."""
        assert CostDatabase().get_device_entry(ComponentType.BATTERY, 2026, "DE").vat_rate is not None
        assert not tracker.reads and not tracker.problems


class TestTheReferenceSetups:
    """Every in-memory reference setup passes (a), (b) and (c)."""

    @staticmethod
    def _flat_problems(tracker: DatabaseReadTracker) -> List[str]:
        """Evaluate the report fixture in every parameter set, bill and view."""
        problems: List[str] = []
        database = CostDatabase()
        for label, parameters in PARAMETER_SETS.items():
            evaluator = EconomicEvaluator(database, parameters, SubsidyCatalog.load(parameters.country))
            for with_gas in (False, True):
                inputs = make_inputs()
                if with_gas:
                    inputs.billing.append(BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=12000.0))
                for view in PERSPECTIVES + EXTRA_VIEWS:
                    problems += LedgerCompleteness.problems_of_result(f"{label}/gas={with_gas}/{view.id}", evaluator.evaluate(inputs, view))
        return problems + tracker.problems

    def test_the_report_fixture_in_every_view(self, tracker):
        """Three parameter sets, with and without gas, fourteen views."""
        assert self._flat_problems(tracker) == []

    def test_the_synthetic_staged_plans(self, tracker):
        """A plan starting two years after the basis year, one a year before it, and one without a start year."""
        problems: List[str] = []
        with tempfile.TemporaryDirectory() as directory:
            synthetic = write_database(directory)
            for label, start in (("plus_two", year_zero.BASIS + 2), ("minus_one", year_zero.BASIS - 1), ("none", None)):
                result = year_zero._price(synthetic, start, catalog=year_zero._lump_sum_catalog())  # pylint: disable=protected-access
                problems += LedgerCompleteness.problems_of_result(label, result)
        assert problems + tracker.problems == []

    def test_staged_plans_on_the_shipped_database(self, tracker):
        """The report fixture as a package in year 0 and in year 3, in five views, with the German catalogue."""
        problems: List[str] = []
        database = CostDatabase()
        catalog = SubsidyCatalog.load("DE")
        views = [PERSPECTIVES[1], *(view for view in EXTRA_VIEWS if view.id in ("kfw_loan", "operating", "landlord_loan", "macro"))]
        for view in views:
            for from_year, start in ((0, None), (3, 2027)):
                stages = [Stage(inputs=make_inputs(), from_year=0, label="reference"), Stage(inputs=make_inputs(), from_year=from_year, label="package")]
                result = StagedEvaluator(database).evaluate(stages, PARAMETERS, view, catalog, plan_start_year=start)
                problems += LedgerCompleteness.problems_of_result(f"{view.id}/from_year={from_year}", result)
        assert problems + tracker.problems == []

    def test_the_split_plan_with_rebased_payments(self, tracker, database):
        """The per-kWh premium on an array a later stage enlarges."""
        result = StagedEvaluator(database).evaluate(_split_plan(), _parameters(subsidies=True), brownfield_perspective(subsidies=True), _catalog())
        assert LedgerCompleteness.problems_of_result("split", result) + tracker.problems == []
