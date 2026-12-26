"""Regression tests for the DE 2024 meter fees and the lifecycle result they book.

The two migrated DE/2024 meter rows now book their 240 EUR/a and 360 EUR/a metering fees in
``fixed_operation_cost_in_euro_per_year`` with ``maintenance_rate_per_year = 0``. These tests pin the shipped rows,
the DE/2024 gas-twin totals and rented landlord/tenant split (matching ``roadmap/cost_module_issues.md`` item 1),
provenance recording, ``facts.count`` scaling, and the ``StagedDocument`` ``by_subject[].fixed_operation_in_euro``
column.
"""

from __future__ import annotations

from typing import ClassVar, Dict, Tuple

import pytest

from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.presentation_style import PresentationStyle
from hisim.economics.results import EvaluationMatrix
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.staged_document import StagedDocument
from hisim.economics.timeline import Actor, CostCategory
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.views import fold_categories
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


class GasTwinMeterFees:
    """The two DE 2024 meter rows, their pinned gas-twin assumptions and expected totals."""

    PRICE_BASIS_YEAR = 2024
    HORIZON_IN_YEARS = 20
    ELECTRICITY_FEE_IN_EURO_PER_YEAR = 240.0
    GAS_FEE_IN_EURO_PER_YEAR = 360.0
    FEES_BY_SUBJECT: ClassVar[Dict[str, float]] = {
        "ElectricityMeter": ELECTRICITY_FEE_IN_EURO_PER_YEAR,
        "GasMeter": GAS_FEE_IN_EURO_PER_YEAR,
    }
    ASSET_CLASSES_BY_SUBJECT: ClassVar[Dict[str, ComponentType]] = {
        "ElectricityMeter": ComponentType.ELECTRICITY_METER,
        "GasMeter": ComponentType.GAS_METER,
    }
    ELECTRICITY_BOUGHT_IN_KWH = 4000.0
    NATURAL_GAS_BOUGHT_IN_KWH = 12000.0
    ANNUAL_HEAT_DEMAND_IN_KWH = 12000.0
    LIVING_AREA_IN_M2 = 120.0
    HEATED_FLOOR_AREA_IN_M2 = 130.0
    CURRENT_COLD_RENT_IN_EURO_PER_M2_MONTH = 8.5
    BUILDING_SPECIFIC_EMISSIONS_IN_KG_PER_M2_A = 25.0
    # Pinned gas-twin figures quoted in roadmap/cost_module_issues.md item 1 (20 a, 3 % interest, 2 % escalation):
    SYSTEM_EAC_IN_EURO_PER_YEAR = 4050.641608
    SYSTEM_NPV_IN_EURO = 60263.318686
    FIXED_OPERATION_NPV_IN_EURO = 10636.017291
    LANDLORD_EAC_IN_EURO_PER_YEAR = -3.8353
    TENANT_EAC_IN_EURO_PER_YEAR = 4054.4769
    LANDLORD_NPV_IN_EURO = -57.06
    TENANT_NPV_IN_EURO = 60320.38


def _gas_twin_inputs(meter_count: int = 1) -> EvaluationInputs:
    """Return a whole-year DE 2024 gas-twin extract with both meters and both carriers."""
    cost_facts = [
        SubjectCostFacts(
            subject,
            ComponentCostFacts(asset_class=asset_class, size=1.0, size_unit=Units.ANY, count=meter_count),
        )
        for subject, asset_class in GasTwinMeterFees.ASSET_CLASSES_BY_SUBJECT.items()
    ]
    return EvaluationInputs(
        simulation_year=GasTwinMeterFees.PRICE_BASIS_YEAR,
        simulated_period_fraction=1.0,
        cost_facts=cost_facts,
        billing=[
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=GasTwinMeterFees.ELECTRICITY_BOUGHT_IN_KWH
            ),
            BillingDeterminants(
                carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=GasTwinMeterFees.NATURAL_GAS_BOUGHT_IN_KWH
            ),
        ],
        annual_heat_demand_in_kwh=GasTwinMeterFees.ANNUAL_HEAT_DEMAND_IN_KWH,
        living_area_in_m2=GasTwinMeterFees.LIVING_AREA_IN_M2,
        heated_floor_area_in_m2=GasTwinMeterFees.HEATED_FLOOR_AREA_IN_M2,
        current_cold_rent_in_euro_per_m2_month=GasTwinMeterFees.CURRENT_COLD_RENT_IN_EURO_PER_M2_MONTH,
        building_specific_emissions_in_kg_per_m2_a=GasTwinMeterFees.BUILDING_SPECIFIC_EMISSIONS_IN_KG_PER_M2_A,
    )


def _perspectives() -> Tuple[Perspective, ...]:
    """Return the system and the two rented-actor scopes, all without subsidies or financing."""
    return (
        Perspective(
            id="greenfield_gross",
            installation_context=InstallationContext.GREENFIELD,
            actor_scope=ActorScope.SYSTEM,
            subsidy_mode=SubsidyMode.none(),
        ),
        Perspective(
            id="landlord",
            installation_context=InstallationContext.GREENFIELD,
            actor_scope=ActorScope.LANDLORD,
            subsidy_mode=SubsidyMode.none(),
        ),
        Perspective(
            id="tenant",
            installation_context=InstallationContext.GREENFIELD,
            actor_scope=ActorScope.TENANT,
            subsidy_mode=SubsidyMode.none(),
        ),
    )


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """Load the shipped cost database once for the whole module."""
    return CostDatabase()


@pytest.fixture(name="gas_twin_matrix", scope="module")
def fixture_gas_twin_matrix(database: CostDatabase) -> EvaluationMatrix:
    """Evaluate the shipped DE 2024 gas twin across system, landlord and tenant perspectives."""
    evaluator = EconomicEvaluator(
        database, EconomicParameters(country="DE", price_basis_year=GasTwinMeterFees.PRICE_BASIS_YEAR)
    )
    inputs = _gas_twin_inputs()
    matrix = EvaluationMatrix()
    for perspective in _perspectives():
        matrix.results[perspective.id] = evaluator.evaluate(inputs, perspective)
    return matrix


class TestShippedMeterRows:
    """The two migrated rows state a fee, not a percentage of the investment."""

    @pytest.mark.parametrize(
        ("asset_class", "fee_in_euro_per_year"),
        [
            (ComponentType.ELECTRICITY_METER, GasTwinMeterFees.ELECTRICITY_FEE_IN_EURO_PER_YEAR),
            (ComponentType.GAS_METER, GasTwinMeterFees.GAS_FEE_IN_EURO_PER_YEAR),
        ],
    )
    def test_the_2024_row_states_the_fee_and_zero_maintenance_rate(
        self, database: CostDatabase, asset_class: ComponentType, fee_in_euro_per_year: float
    ) -> None:
        """A rate above one returning to the row, or a lost fee/note, fails here."""
        entry = database.get_device_entry(asset_class, GasTwinMeterFees.PRICE_BASIS_YEAR, "DE")

        assert entry.maintenance_rate_per_year == UncertainValue.exact(0.0)
        assert entry.fixed_operation_cost_in_euro_per_year == UncertainValue.exact(fee_in_euro_per_year)
        assert entry.notes is not None and entry.notes.strip()


class TestGasTwinLifecycleCosts:
    """A 2024 gas twin pins its totals, provenance, actor split, count scaling and staged-document row."""

    def test_each_meter_books_its_yearly_fee_in_fixed_operation_with_provenance(
        self, gas_twin_matrix: EvaluationMatrix
    ) -> None:
        """Each meter emits 20 FIXED_OPERATION entries with database provenance for the fee."""
        result = gas_twin_matrix.results["greenfield_gross"]
        horizon = result.parameters.observation_period_in_years
        for subject, fee_in_euro_per_year in GasTwinMeterFees.FEES_BY_SUBJECT.items():
            maintenance_entries = [
                entry
                for entry in result.timeline.entries
                if entry.subject == subject and entry.category is CostCategory.MAINTENANCE
            ]
            fixed_op_entries = [
                entry
                for entry in result.timeline.entries
                if entry.subject == subject and entry.category is CostCategory.FIXED_OPERATION
            ]
            assert maintenance_entries == []
            assert len(fixed_op_entries) == horizon
            assert fixed_op_entries[0].amount_in_euro == UncertainValue.exact(fee_in_euro_per_year)
            assert CostCategory.FIXED_OPERATION in result.component_breakdowns[subject].npv_by_category
            assert result.ledger is not None
            parameter_names = {
                result.ledger.get(pid).parameter for pid in fixed_op_entries[0].provenance_ids
            }
            assert any(name.endswith(".fixed_operation_cost_in_euro_per_year") for name in parameter_names), (
                subject,
                parameter_names,
            )

    def test_the_system_totals_and_display_group_match_the_pinned_figures(
        self, gas_twin_matrix: EvaluationMatrix
    ) -> None:
        """System EAC, total NPV and FIXED_OPERATION NPV match roadmap/cost_module_issues.md item 1."""
        result = gas_twin_matrix.results["greenfield_gross"]

        assert result.equivalent_annual_cost_in_euro.best_estimate == pytest.approx(
            GasTwinMeterFees.SYSTEM_EAC_IN_EURO_PER_YEAR, abs=0.01
        )
        assert result.total_npv_in_euro.best_estimate == pytest.approx(GasTwinMeterFees.SYSTEM_NPV_IN_EURO, abs=0.01)
        assert result.npv_by_category.get(CostCategory.MAINTENANCE) is None
        assert result.npv_by_category[CostCategory.FIXED_OPERATION].best_estimate == pytest.approx(
            GasTwinMeterFees.FIXED_OPERATION_NPV_IN_EURO, abs=0.01
        )
        folded = fold_categories(result.npv_by_category, PresentationStyle.CATEGORY_TO_GROUP)
        maintenance_group = PresentationStyle.CATEGORY_TO_GROUP[CostCategory.FIXED_OPERATION]
        assert folded[maintenance_group].best_estimate == pytest.approx(
            GasTwinMeterFees.FIXED_OPERATION_NPV_IN_EURO, abs=0.01
        )

    def test_the_rented_actor_allocation_charges_fixed_operation_fully_to_the_tenant(
        self, gas_twin_matrix: EvaluationMatrix
    ) -> None:
        """FIXED_OPERATION is 100 % tenant-paid, keeping landlord + tenant equal to the system total."""
        system = gas_twin_matrix.results["greenfield_gross"]
        landlord = gas_twin_matrix.results["landlord"]
        tenant = gas_twin_matrix.results["tenant"]

        assert landlord.equivalent_annual_cost_in_euro.best_estimate == pytest.approx(
            GasTwinMeterFees.LANDLORD_EAC_IN_EURO_PER_YEAR, abs=0.01
        )
        assert tenant.equivalent_annual_cost_in_euro.best_estimate == pytest.approx(
            GasTwinMeterFees.TENANT_EAC_IN_EURO_PER_YEAR, abs=0.01
        )
        assert landlord.total_npv_in_euro.best_estimate == pytest.approx(GasTwinMeterFees.LANDLORD_NPV_IN_EURO, abs=0.01)
        assert tenant.total_npv_in_euro.best_estimate == pytest.approx(GasTwinMeterFees.TENANT_NPV_IN_EURO, abs=0.01)
        assert landlord.total_npv_in_euro.best_estimate + tenant.total_npv_in_euro.best_estimate == pytest.approx(
            system.total_npv_in_euro.best_estimate, abs=0.005
        )
        fee_payers = {
            entry.payer
            for entry in tenant.timeline.entries
            if entry.category is CostCategory.FIXED_OPERATION
        }
        assert fee_payers == {Actor.TENANT}

    def test_fixed_operation_cost_scales_with_device_count(
        self, database: CostDatabase, gas_twin_matrix: EvaluationMatrix
    ) -> None:
        """Two counted meters pay twice the yearly metering fee, matching how count-scaled rates behaved."""
        evaluator = EconomicEvaluator(
            database, EconomicParameters(country="DE", price_basis_year=GasTwinMeterFees.PRICE_BASIS_YEAR)
        )
        single = gas_twin_matrix.results["greenfield_gross"]
        doubled = evaluator.evaluate(_gas_twin_inputs(meter_count=2), _perspectives()[0])

        for subject, fee in GasTwinMeterFees.FEES_BY_SUBJECT.items():
            year1 = next(
                entry
                for entry in doubled.timeline.entries
                if entry.subject == subject and entry.category is CostCategory.FIXED_OPERATION and entry.year == 1
            )
            assert year1.amount_in_euro == UncertainValue.exact(2.0 * fee)
        assert doubled.npv_by_category[CostCategory.FIXED_OPERATION].best_estimate == pytest.approx(
            2.0 * single.npv_by_category[CostCategory.FIXED_OPERATION].best_estimate, abs=0.01
        )

    def test_staged_document_by_subject_reports_fixed_operation_separately(self, database: CostDatabase) -> None:
        """Schema v13 carries fixed_operation_in_euro on every by_subject row so category columns sum to npv."""
        parameters = EconomicParameters(
            country="DE",
            price_basis_year=GasTwinMeterFees.PRICE_BASIS_YEAR,
            apply_subsidies=False,
        )
        perspective = _perspectives()[0]
        inputs = _gas_twin_inputs()
        staged = StagedEvaluator(database).evaluate(
            [Stage(from_year=0, label="Baseline", inputs=inputs)],
            parameters,
            perspective,
        )
        document = StagedDocument(staged, parameters, perspective).to_json()
        StagedDocument.validate(document)

        assert document["schema_version"] == 14
        rows = {row["subject"]: row for row in document["plan"]["by_subject"]}
        for subject in GasTwinMeterFees.FEES_BY_SUBJECT:
            row = rows[subject]
            assert row["maintenance_in_euro"]["best"] == pytest.approx(0.0, abs=1e-9)
            assert row["fixed_operation_in_euro"]["best"] > 0.0
            listed = sum(
                row[column]["best"]
                for column in (
                    "investment_in_euro",
                    "subsidy_in_euro",
                    "replacements_in_euro",
                    "maintenance_in_euro",
                    "fixed_operation_in_euro",
                    "residual_value_in_euro",
                )
            )
            assert row["npv_in_euro"]["best"] == pytest.approx(listed, abs=0.01)
