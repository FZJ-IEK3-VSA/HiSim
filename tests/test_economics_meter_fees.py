"""Regression tests for the DE 2024 meter fees and the lifecycle result they book.

The two legacy rows state an absolute metering fee as a rate of the investment. These tests pin the shipped data
and compare a 2024 gas-twin evaluation under the old booking with the same evaluation under the shipped data, so a
change to the total cost, to the category or to the rented allocation cannot pass unnoticed.
"""

from __future__ import annotations

import math
from typing import Dict, Tuple

import pytest

from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import build_lifecycle_kpi_entries
from hisim.economics.facts import BillingDeterminants, ComponentCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.presentation_style import PresentationStyle
from hisim.economics.results import EvaluationMatrix, HeatCostNaming
from hisim.economics.timeline import Actor, CostCategory
from hisim.economics.uncertainty import UncertainValue
from hisim.economics.views import fold_categories
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


class GasTwinMeterFees:
    """The two DE 2024 meter rows, their legacy rates and the gas-twin run that prices them."""

    PRICE_BASIS_YEAR = 2024
    HORIZON_IN_YEARS = 20
    ELECTRICITY_FEE_IN_EURO_PER_YEAR = 240.0
    GAS_FEE_IN_EURO_PER_YEAR = 360.0
    LEGACY_RATES_BY_ASSET_CLASS: Dict[ComponentType, float] = {
        ComponentType.ELECTRICITY_METER: 2.4,
        ComponentType.GAS_METER: 1.8,
    }
    FEES_BY_SUBJECT: Dict[str, float] = {
        "ElectricityMeter": ELECTRICITY_FEE_IN_EURO_PER_YEAR,
        "GasMeter": GAS_FEE_IN_EURO_PER_YEAR,
    }
    ASSET_CLASSES_BY_SUBJECT: Dict[str, ComponentType] = {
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


def _gas_twin_inputs(legacy_meter_rates: bool) -> EvaluationInputs:
    """Return a whole-year DE 2024 gas-twin extract with both meters and both carriers.

    The old booking is expressed through per-field cost overrides, not a second data file: the shipped database supplies
    every other price. That keeps the comparison a difference of exactly the two fields this bead changes.

    Args:
        legacy_meter_rates: True books the fee as the legacy rate of investment, False reads the shipped data.

    Returns:
        A deterministic extract with an electricity and a gas meter, a rented-building context and one year of demand.
    """
    twins = GasTwinMeterFees()
    cost_facts = []
    for subject, asset_class in twins.ASSET_CLASSES_BY_SUBJECT.items():
        if legacy_meter_rates:
            facts = ComponentCostFacts(
                asset_class=asset_class,
                size=1.0,
                size_unit=Units.ANY,
                maintenance_rate_override=UncertainValue.exact(twins.LEGACY_RATES_BY_ASSET_CLASS[asset_class]),
                fixed_operation_cost_override_in_euro_per_year=UncertainValue.exact(0.0),
                override_source="legacy meter booking for comparison",
            )
        else:
            facts = ComponentCostFacts(asset_class=asset_class, size=1.0, size_unit=Units.ANY)
        cost_facts.append(SubjectCostFacts(subject, facts))
    return EvaluationInputs(
        simulation_year=twins.PRICE_BASIS_YEAR,
        simulated_period_fraction=1.0,
        cost_facts=cost_facts,
        billing=[
            BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=twins.ELECTRICITY_BOUGHT_IN_KWH),
            BillingDeterminants(
                carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=twins.NATURAL_GAS_BOUGHT_IN_KWH
            ),
        ],
        annual_heat_demand_in_kwh=twins.ANNUAL_HEAT_DEMAND_IN_KWH,
        living_area_in_m2=twins.LIVING_AREA_IN_M2,
        heated_floor_area_in_m2=twins.HEATED_FLOOR_AREA_IN_M2,
        current_cold_rent_in_euro_per_m2_month=twins.CURRENT_COLD_RENT_IN_EURO_PER_M2_MONTH,
        building_specific_emissions_in_kg_per_m2_a=twins.BUILDING_SPECIFIC_EMISSIONS_IN_KG_PER_M2_A,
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


def _evaluate(database: CostDatabase, legacy_meter_rates: bool) -> EvaluationMatrix:
    """Evaluate the gas twin under all three perspectives with one shared set of assumptions."""
    evaluator = EconomicEvaluator(database, EconomicParameters(country="DE", price_basis_year=GasTwinMeterFees.PRICE_BASIS_YEAR))
    inputs = _gas_twin_inputs(legacy_meter_rates)
    matrix = EvaluationMatrix()
    for perspective in _perspectives():
        matrix.results[perspective.id] = evaluator.evaluate(inputs, perspective)
    return matrix


@pytest.fixture(name="gas_twin_matrices", scope="module")
def fixture_gas_twin_matrices() -> Dict[str, EvaluationMatrix]:
    """The same gas twin evaluated with the old booking and with the shipped booking."""
    database = CostDatabase()
    return {"before": _evaluate(database, legacy_meter_rates=True), "after": _evaluate(database, legacy_meter_rates=False)}


def _kpi_values(matrix: EvaluationMatrix) -> Dict[str, float]:
    """Return the published lifecycle KPI name to best-estimate value mapping of one matrix."""
    return {entry.name: entry.value for entry in build_lifecycle_kpi_entries(matrix)}


def _moved_kpi_names(before: Dict[str, float], after: Dict[str, float]) -> set[str]:
    """Return KPI names whose best estimate moved by more than half a cent."""
    assert set(before) == set(after)
    return {
        name
        for name, value in before.items()
        if not math.isclose(value, after[name], rel_tol=1e-9, abs_tol=0.005)
    }


class TestShippedMeterRows:
    """The two migrated rows state a fee, not a percentage of the investment."""

    @pytest.mark.parametrize(
        ("asset_class", "fee_in_euro_per_year", "legacy_comment"),
        [
            (
                ComponentType.ELECTRICITY_METER,
                GasTwinMeterFees.ELECTRICITY_FEE_IN_EURO_PER_YEAR,
                "2.4 * 100 EUR = 240 EUR/year, i.e. 20 EUR per month",
            ),
            (
                ComponentType.GAS_METER,
                GasTwinMeterFees.GAS_FEE_IN_EURO_PER_YEAR,
                "1.8 * 200 EUR = 360 EUR/year, i.e. 30 EUR per month",
            ),
        ],
    )
    def test_the_2024_row_states_the_fee_and_the_legacy_comment(
        self, asset_class: ComponentType, fee_in_euro_per_year: float, legacy_comment: str
    ) -> None:
        """A rate above one returning to the row, or a note losing its source, fails here."""
        entry = CostDatabase().get_device_entry(asset_class, GasTwinMeterFees.PRICE_BASIS_YEAR, "DE")

        assert entry.maintenance_rate_per_year == UncertainValue.exact(0.0)
        assert entry.fixed_operation_cost_in_euro_per_year == UncertainValue.exact(fee_in_euro_per_year)
        assert entry.notes is not None
        assert "moved to fixed_operation_cost_in_euro_per_year on 2026-12-12" in entry.notes
        assert legacy_comment in entry.notes


class TestGasTwinLifecycleCosts:
    """A 2024 gas twin keeps its total cost while the fee changes category and payer."""

    def test_each_meter_keeps_its_yearly_cost_in_the_fixed_operation_category(self, gas_twin_matrices) -> None:
        """The old MAINTENANCE series and the new FIXED_OPERATION series are equal in every year."""
        before = gas_twin_matrices["before"].results["greenfield_gross"]
        after = gas_twin_matrices["after"].results["greenfield_gross"]
        horizon = after.parameters.observation_period_in_years
        for subject, fee_in_euro_per_year in GasTwinMeterFees.FEES_BY_SUBJECT.items():
            before_entries = [
                entry
                for entry in before.timeline.entries
                if entry.subject == subject and entry.category is CostCategory.MAINTENANCE
            ]
            after_entries = [
                entry
                for entry in after.timeline.entries
                if entry.subject == subject and entry.category is CostCategory.FIXED_OPERATION
            ]
            assert len(before_entries) == len(after_entries) == horizon
            assert after_entries[0].amount_in_euro == UncertainValue.exact(fee_in_euro_per_year)
            for old_entry, new_entry in zip(before_entries, after_entries):
                assert old_entry.year == new_entry.year
                assert new_entry.amount_in_euro.best_estimate == pytest.approx(old_entry.amount_in_euro.best_estimate)
            assert CostCategory.FIXED_OPERATION in after.component_breakdowns[subject].npv_by_category

    def test_the_system_total_and_its_display_group_are_unchanged(self, gas_twin_matrices) -> None:
        """Only the raw category label moves; the eight display groups and the headline KPIs do not."""
        before = gas_twin_matrices["before"].results["greenfield_gross"]
        after = gas_twin_matrices["after"].results["greenfield_gross"]

        assert after.equivalent_annual_cost_in_euro.best_estimate == pytest.approx(
            before.equivalent_annual_cost_in_euro.best_estimate, abs=0.005
        )
        assert after.total_npv_in_euro.best_estimate == pytest.approx(before.total_npv_in_euro.best_estimate, abs=0.005)
        assert before.npv_by_category.get(CostCategory.FIXED_OPERATION) is None
        assert after.npv_by_category.get(CostCategory.MAINTENANCE) is None
        assert before.npv_by_category[CostCategory.MAINTENANCE] == after.npv_by_category[CostCategory.FIXED_OPERATION]
        assert fold_categories(before.npv_by_category, PresentationStyle.CATEGORY_TO_GROUP) == fold_categories(
            after.npv_by_category, PresentationStyle.CATEGORY_TO_GROUP
        )

    def test_only_rented_actor_kpis_move(self, gas_twin_matrices) -> None:
        """A fixed operation fee is fully the tenant's, while half of maintenance stayed with the landlord."""
        twins = GasTwinMeterFees()
        before_kpis = _kpi_values(gas_twin_matrices["before"])
        after_kpis = _kpi_values(gas_twin_matrices["after"])
        heat_cost_name = f"{HeatCostNaming.FULL} [EUR/kWh]"
        expected_moved = {
            "Equivalent annual cost [EUR/a] (landlord)",
            "Equivalent annual cost [EUR/a] (tenant)",
            "Monthly cost year 1 [EUR/month] (landlord)",
            "Monthly cost year 1 [EUR/month] (tenant)",
            "Net present cost of landlord [EUR] (landlord)",
            "Net present cost of landlord [EUR] (tenant)",
            "Net present cost of tenant [EUR] (landlord)",
            "Net present cost of tenant [EUR] (tenant)",
            f"Net present cost over {twins.HORIZON_IN_YEARS} years [EUR] (landlord)",
            f"Net present cost over {twins.HORIZON_IN_YEARS} years [EUR] (tenant)",
            f"{heat_cost_name} (landlord)",
            f"{heat_cost_name} (tenant)",
        }

        assert _moved_kpi_names(before_kpis, after_kpis) == expected_moved

    def test_the_actor_shift_is_half_of_the_meters_present_value(self, gas_twin_matrices) -> None:
        """The 600 EUR/a fee moves from a 50/50 split to the tenant, leaving the system sum intact."""
        fee_npv_in_euro = gas_twin_matrices["after"].results["greenfield_gross"].npv_by_category[
            CostCategory.FIXED_OPERATION
        ].best_estimate
        for scope, expected_share in (("landlord", -0.5), ("tenant", 0.5)):
            before = gas_twin_matrices["before"].results[scope].total_npv_in_euro.best_estimate
            after = gas_twin_matrices["after"].results[scope].total_npv_in_euro.best_estimate
            assert after - before == pytest.approx(expected_share * fee_npv_in_euro, abs=0.005)
        after_timeline = gas_twin_matrices["after"].results["tenant"].timeline
        fee_payers = {
            entry.payer
            for entry in after_timeline.entries
            if entry.category is CostCategory.FIXED_OPERATION
        }
        assert fee_payers == {Actor.TENANT}
