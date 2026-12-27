"""Tests of the timeline calculators: their order, what they leave on the build record, and how a subject is prepared."""

from __future__ import annotations

from typing import List, Tuple

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.escalation import EscalationRecords
from hisim.economics.calculators.subsidy_application import stage_purchases_of
from hisim.economics.calculators.timeline_calculators import (
    Co2DamageCalculator,
    EnergyCalculator,
    FinancingCalculator,
    InvestmentRenewalCalculator,
    InvestmentYearZeroCalculator,
    MaintenanceCalculator,
    QuotedPurchaseCalculator,
    ReplacedAssetCalculator,
    ReplacementReserveCalculator,
    SubsidyCalculator,
    TimelineBuildResult,
    TimelineEvaluationContext,
    TimelinePipeline,
    YearZeroPriceLevelShift,
    resolve_subject,
)
from hisim.economics.calculators.year_zero_price_level import YearZeroPriceLevel
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister, QuotedPurchase
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import Accounting, ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import ApplicantActor, ApplicantProfile, SubsidyBuildingContext, SubsidyCatalog, SubsidyContext
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


@pytest.fixture(scope="module", name="database")
def fixture_database() -> CostDatabase:
    """Return the shipped cost database shared across tests in this module."""
    return CostDatabase()


@pytest.fixture(scope="module", name="catalog")
def fixture_catalog() -> SubsidyCatalog:
    """Return the shipped German subsidy catalog shared across tests in this module."""
    return SubsidyCatalog.load("DE")


def _parameters(horizon: int = 25) -> EconomicParameters:
    """Return pinned 2026 German economic parameters with a horizon long enough for replacements."""
    return EconomicParameters(country="DE", price_basis_year=2026, observation_period_in_years=horizon)


def _rich_inputs() -> EvaluationInputs:
    """Return a two-subject brownfield extract with replaced assets, billing and subsidy context."""
    return EvaluationInputs(
        simulation_year=2026,
        simulated_period_fraction=1.0,
        cost_facts=[
            SubjectCostFacts(
                subject="HeatPump",
                facts=ComponentCostFacts(
                    asset_class=ComponentType.HEAT_PUMP,
                    size=10.0,
                    size_unit=Units.KILOWATT,
                    investment_cost_override_in_euro=UncertainValue(16000.0, 14000.0, 18000.0),
                    lifetime_override_in_years=18.0,
                    override_source="unit test fixture",
                    technical_attributes={"scop": 4.2, "refrigerant": "R290"},
                ),
            ),
            SubjectCostFacts(
                subject="Envelope.Windows",
                facts=ComponentCostFacts(
                    asset_class=ComponentType.WINDOWS_TRIPLE_GLAZED,
                    size=28.0,
                    size_unit=Units.SQUARE_METER,
                ),
            ),
        ],
        billing=[
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY,
                energy_bought_in_kwh=4500.0,
                energy_sold_in_kwh=1200.0,
            ),
        ],
        existing_assets=ExistingAssetRegister(
            assets=[
                ExistingAsset(
                    asset_class=ComponentType.GAS_HEATER,
                    size=18.0,
                    size_unit=Units.KILOWATT,
                    installation_year=2007,
                    replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
                ),
                ExistingAsset(
                    asset_class=ComponentType.WINDOWS_TRIPLE_GLAZED,
                    size=28.0,
                    size_unit=Units.SQUARE_METER,
                    installation_year=1993,
                    replaced_by_asset_classes=[ComponentType.WINDOWS_TRIPLE_GLAZED],
                ),
            ]
        ),
        subsidy_context=SubsidyContext(
            applicant=ApplicantProfile(
                actor=ApplicantActor.OWNER_OCCUPIER,
                taxable_household_income_in_euro=35000.0,
                main_residence=True,
            ),
            building=SubsidyBuildingContext(
                construction_year=1985,
                dwelling_units=1,
                residential_floor_area_in_m2=150.0,
                commercial_floor_area_in_m2=0.0,
            ),
        ),
        heated_floor_area_in_m2=160.0,
        living_area_in_m2=150.0,
        annual_heat_demand_in_kwh=15000.0,
    )


def _perspective(
    *,
    installation_context: InstallationContext = InstallationContext.BROWNFIELD,
    accounting: Accounting = Accounting.FINANCIAL,
    subsidy_mode: SubsidyMode = SubsidyMode.full(),
    financing: FinancingPlan | None = None,
) -> Perspective:
    """Build a test perspective with explicit installation context, accounting, subsidy mode and financing."""
    return Perspective(
        id="test_perspective",
        installation_context=installation_context,
        actor_scope=ActorScope.SYSTEM,
        subsidy_mode=subsidy_mode,
        financing=financing,
        accounting=accounting,
    )


class TestTimelinePipelineOrder:
    """Catch accidental reordering or omission of calculators in `TimelinePipeline`."""

    def test_subject_calculator_order_pins_canonical_sequence(self) -> None:
        """Fail if the per-subject calculator order drifts from year-0 -> replaced -> renewals -> maintenance -> subsidies."""
        types = tuple(type(calculator) for calculator in TimelinePipeline.SUBJECT_CALCULATORS)
        assert types == (
            InvestmentYearZeroCalculator,
            ReplacedAssetCalculator,
            InvestmentRenewalCalculator,
            MaintenanceCalculator,
            SubsidyCalculator,
        )

    def test_system_calculator_order_pins_canonical_sequence(self) -> None:
        """Fail if the whole-system calculator order drifts relative to the year-0 price-level shift."""
        types = tuple(type(calculator) for calculator in TimelinePipeline.SYSTEM_CALCULATORS)
        assert types == (
            QuotedPurchaseCalculator,
            EnergyCalculator,
            YearZeroPriceLevelShift,
            ReplacementReserveCalculator,
            Co2DamageCalculator,
            FinancingCalculator,
        )


class TestResolveSubject:
    """Catch a subject that reaches its calculators without its schedule, its price level or its levy record."""

    def test_subject_carries_its_schedule_its_booked_level_and_is_known_to_the_price_level(self, database: CostDatabase) -> None:
        """Fail if the schedule, the stage's price level, the shifted rate or the levy asset class of a subject gets lost."""
        inputs = _rich_inputs()
        params = _parameters(horizon=25)
        perspective = _perspective(installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.none())
        ledger = ProvenanceLedger()
        context = TimelineEvaluationContext(
            database=database,
            parameters=params,
            subsidy_catalog=None,
            perspective=perspective,
            ledger=ledger,
            rates=EscalationRecords(ledger, params, database),
            level=YearZeroPriceLevel(years=3, parameters=params, database=database, price_basis_year=2026, ledger=ledger),
            price_basis_year=2026,
            ageing_reference_year=2029,
            existing_assets=None,
            billing=[],
            tariff_contracts={},
            simulated_period_fraction=1.0,
            subsidy_context=inputs.subsidy_context,
            stage_purchases=stage_purchases_of(inputs.cost_facts, perspective.installation_context, None),
            quoted_purchases=(),
            booked_price_levels={"HeatPump": 1.1},
            replacement_year=0,
            book_anyway_credit=True,
        )
        build = TimelineBuildResult.empty(params.observation_period_in_years)

        heat_pump, windows = (resolve_subject(index, facts, context, build) for index, facts in enumerate(inputs.cost_facts))

        assert (heat_pump.subject_index, heat_pump.booked_price_level, heat_pump.is_booked_later) == (0, 1.1, True)
        assert (windows.subject_index, windows.booked_price_level, windows.is_booked_later) == (1, 1.0, False)
        # The heat pump lives 18 years, so a horizon of 25 years buys it once more.
        assert [entry.year for entry in heat_pump.schedule.replacement_entries] == [18]
        assert context.level.purchase("HeatPump") == pytest.approx((1.0 + heat_pump.asset_rate.rate) ** 3)
        assert [record.asset_class_name for record in build.levy_subjects.values()] == ["HEAT_PUMP", "WINDOWS_TRIPLE_GLAZED"]
        assert not build.timeline.entries


class TestCalculatorSideOutputsAndEntryOrder:
    """Catch regressions in entry ordering and `TimelineBuildResult` side outputs across perspectives."""

    def test_per_subject_entry_order_places_anyway_credit_between_year_zero_and_renewals(
        self, database: CostDatabase, catalog: SubsidyCatalog
    ) -> None:
        """Fail if per-subject entries are emitted out of canonical order or side outputs are missing."""
        inputs = _rich_inputs()
        evaluator = EconomicEvaluator(database, _parameters(horizon=25), catalog)
        perspective = _perspective(
            installation_context=InstallationContext.BROWNFIELD,
            subsidy_mode=SubsidyMode.full(),
            financing=FinancingPlan(financed_share=0.5, nominal_interest_rate=0.04, term_in_years=15),
        )
        ledger = ProvenanceLedger()
        build = evaluator.build_timeline(
            inputs,
            perspective,
            ledger,
            quoted_purchases=(QuotedPurchase(subject="EnergyAudit", amount_in_euro=UncertainValue.exact(800.0), source="quote"),),
        )

        # Verify subject 0 ("HeatPump") completes all its categories before subject 1 ("Envelope.Windows") starts.
        hp_indices = [idx for idx, entry in enumerate(build.timeline.entries) if entry.subject == "HeatPump"]
        windows_indices = [idx for idx, entry in enumerate(build.timeline.entries) if entry.subject == "Envelope.Windows"]
        audit_indices = [idx for idx, entry in enumerate(build.timeline.entries) if entry.subject == "EnergyAudit"]
        energy_indices = [idx for idx, entry in enumerate(build.timeline.entries) if entry.subject == EnergyCarrier.ELECTRICITY.value]
        financing_indices = [idx for idx, entry in enumerate(build.timeline.entries) if entry.subject == "financing"]

        assert hp_indices and windows_indices and audit_indices and energy_indices and financing_indices
        assert max(hp_indices) < min(windows_indices)
        assert max(windows_indices) < min(audit_indices)
        assert max(audit_indices) < min(energy_indices)
        assert max(energy_indices) < min(financing_indices)

        # Inside HeatPump: year-0 INVESTMENT -> ANYWAY_COST_CREDIT -> REPLACEMENT -> RESIDUAL_VALUE -> MAINTENANCE -> SUBSIDY.
        hp_categories = [build.timeline.entries[idx].category for idx in hp_indices]
        first_pos = {cat: hp_categories.index(cat) for cat in set(hp_categories)}
        assert first_pos[CostCategory.INVESTMENT] < first_pos[CostCategory.ANYWAY_COST_CREDIT]
        assert first_pos[CostCategory.ANYWAY_COST_CREDIT] < first_pos[CostCategory.REPLACEMENT]
        assert first_pos[CostCategory.REPLACEMENT] < first_pos[CostCategory.RESIDUAL_VALUE]
        assert first_pos[CostCategory.RESIDUAL_VALUE] < first_pos[CostCategory.MAINTENANCE]
        assert first_pos[CostCategory.MAINTENANCE] < first_pos[CostCategory.SUBSIDY]

        # Side outputs on TimelineBuildResult are populated and consistent.
        assert "HeatPump" in build.anyway_credits
        assert build.sunk_cost.best_estimate >= 0.0
        assert build.decisions
        assert build.co2_result.embodied_co2_in_kg > 0.0
        assert build.co2_result.total_co2_in_kg == pytest.approx(
            build.co2_result.embodied_co2_in_kg + sum(build.co2_result.operational_co2_by_year_in_kg),
            rel=1e-12,
        )
        assert build.tariffs_applied
        assert build.replacement_flows
        assert "EnergyAudit" in {record.subject for record in build.basis.by_subject}
        assert build.basis.modernization_cost.best_estimate > 0.0
        # The levy basis counts the support on the finished timeline, whichever calculator booked it.
        support = sum(-entry.amount_in_euro.best_estimate for entry in build.timeline.entries if entry.category == CostCategory.SUBSIDY)
        assert build.basis.subsidies.best_estimate == pytest.approx(support, rel=1e-12)
        assert support > 0.0
        assert build.basis.avoided_maintenance.best_estimate > 0.0

    def test_operating_only_emits_replacement_reserve_and_suppresses_capex_and_financing(
        self, database: CostDatabase, catalog: SubsidyCatalog
    ) -> None:
        """Fail if OPERATING_ONLY drops replacement reserve or leaks investment/financing entries."""
        inputs = _rich_inputs()
        evaluator = EconomicEvaluator(database, _parameters(horizon=25), catalog)
        perspective = _perspective(
            installation_context=InstallationContext.OPERATING_ONLY,
            subsidy_mode=SubsidyMode.full(),
            financing=FinancingPlan(financed_share=0.5, nominal_interest_rate=0.04, term_in_years=15),
        )
        build = evaluator.build_timeline(inputs, perspective, ProvenanceLedger())

        categories = {entry.category for entry in build.timeline.entries}
        assert CostCategory.REPLACEMENT_RESERVE in categories
        assert CostCategory.INVESTMENT not in categories
        assert CostCategory.REPLACEMENT not in categories
        assert CostCategory.SUBSIDY not in categories
        assert CostCategory.LOAN_DISBURSEMENT not in categories
        assert build.replacement_flows

    def test_macroeconomic_accounting_emits_co2_damage_and_suppresses_subsidies(
        self, database: CostDatabase, catalog: SubsidyCatalog
    ) -> None:
        """Fail if MACROECONOMIC accounting omits CO2 damage entries or books subsidies."""
        inputs = _rich_inputs()
        evaluator = EconomicEvaluator(database, _parameters(horizon=20), catalog)
        perspective = _perspective(
            installation_context=InstallationContext.BROWNFIELD,
            accounting=Accounting.MACROECONOMIC,
            subsidy_mode=SubsidyMode.full(),
        )
        build = evaluator.build_timeline(inputs, perspective, ProvenanceLedger())

        categories = {entry.category for entry in build.timeline.entries}
        assert CostCategory.CO2_DAMAGE in categories
        assert CostCategory.SUBSIDY not in categories
        assert not build.decisions

    def test_year_zero_price_level_shift_runs_before_financing(
        self, database: CostDatabase
    ) -> None:
        """Fail if financing sizes its loan from unshifted entries instead of year-0-shifted entries."""
        inputs = _rich_inputs()
        params = _parameters(horizon=20)
        perspective = _perspective(
            installation_context=InstallationContext.GREENFIELD,
            subsidy_mode=SubsidyMode.none(),
            financing=FinancingPlan(financed_share=1.0, nominal_interest_rate=0.04, term_in_years=10),
        )
        base_build = EconomicEvaluator(database, params, plan_year_zero=2026).build_timeline(
            inputs, perspective, ProvenanceLedger()
        )
        shifted_build = EconomicEvaluator(database, params, plan_year_zero=2029).build_timeline(
            inputs, perspective, ProvenanceLedger()
        )

        base_disbursement = next(
            entry for entry in base_build.timeline.entries if entry.category == CostCategory.LOAN_DISBURSEMENT
        )
        shifted_disbursement = next(
            entry for entry in shifted_build.timeline.entries if entry.category == CostCategory.LOAN_DISBURSEMENT
        )
        # With default 2% investment escalation over 3 years, year-0 investment and loan principal scale by 1.02**3.
        expected_factor = (1.0 + params.investment_price_escalation_rate) ** 3
        assert shifted_disbursement.amount_in_euro.best_estimate == pytest.approx(
            base_disbursement.amount_in_euro.best_estimate * expected_factor,
            rel=1e-9,
        )

    def test_repeated_builds_produce_identical_entries_and_provenance_ledger_ids(
        self, database: CostDatabase, catalog: SubsidyCatalog
    ) -> None:
        """Fail if calculator execution introduces non-determinism in entry order or ledger record IDs."""
        inputs = _rich_inputs()
        evaluator = EconomicEvaluator(database, _parameters(horizon=25), catalog)
        perspective = _perspective(
            installation_context=InstallationContext.BROWNFIELD,
            subsidy_mode=SubsidyMode.full(),
            financing=FinancingPlan(financed_share=0.5, nominal_interest_rate=0.04, term_in_years=15),
        )

        def _snapshot() -> Tuple[
            List[Tuple[int, CostCategory, str, UncertainValue, str | None, Tuple[int, ...]]],
            List[ParameterProvenance],
        ]:
            ledger = ProvenanceLedger()
            build = evaluator.build_timeline(inputs, perspective, ledger)
            entries = [
                (
                    entry.year,
                    entry.category,
                    entry.subject,
                    entry.amount_in_euro,
                    entry.subsidy_scheme_id,
                    entry.provenance_ids,
                )
                for entry in build.timeline.entries
            ]
            for entry in build.timeline.entries:
                for record_id in entry.provenance_ids:
                    assert 0 <= record_id < len(ledger)
            return entries, ledger.records

        first_entries, first_records = _snapshot()
        second_entries, second_records = _snapshot()
        assert first_entries == second_entries
        assert first_records == second_records
