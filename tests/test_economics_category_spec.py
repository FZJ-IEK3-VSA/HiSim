"""The CostCategory taxonomy is declared once, in `timeline.CategorySpecs.BY_CATEGORY`.

Every property the engine and presentation ask about a category is a field of its `CategorySpec`; the old per-module
tables are derived views over that one table. These tests assert the table is total over `CostCategory`, that the
derived views keep today's literal memberships and labels, and that every allocation target has its declared outcome.
"""

import enum
import types
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from hisim.economics import actors, plausibility, presentation_style, staged, staged_document, staged_figures, timeline, views
from hisim.economics.actors import AllocationContext, DE2024Ruleset, Co2CostSplitTier, allocation_entries_for_target
from hisim.economics.calculators.categories import EngineCategoryRules
from hisim.economics.catalog_entries import CostDataError
from hisim.economics.timeline import (
    Actor,
    AllocationTarget,
    CashFlowEntry,
    CashFlowTimeline,
    CategoryRules,
    CategorySpec,
    CategorySpecs,
    CostCategory,
    CostGroup,
    SignExpectation,
)
from hisim.economics.uncertainty import UncertainValue

pytestmark = pytest.mark.base


def _values(categories) -> List[str]:
    """Return the enum values of a category collection, for compact assertions."""
    return [category.value for category in categories]


class TestCategorySpecTable:
    """Completeness and shape of the one declaration table."""

    def test_every_cost_category_has_exactly_one_spec(self):
        """Adding a `CostCategory` without its `CategorySpec` row must fail here."""
        assert set(CategorySpecs.BY_CATEGORY) == set(CostCategory)
        assert len(CategorySpecs.BY_CATEGORY) == len(CostCategory)
        assert all(isinstance(spec, CategorySpec) for spec in CategorySpecs.BY_CATEGORY.values())
        assert isinstance(CategorySpecs.BY_CATEGORY, types.MappingProxyType)
        assert not hasattr(timeline, "CATEGORY_SPECS")

    def test_table_is_read_only(self):
        """The single source of truth cannot be reassigned or cleared at runtime."""
        with pytest.raises(TypeError):
            CategorySpecs.BY_CATEGORY[CostCategory.INVESTMENT] = CategorySpecs.BY_CATEGORY[  # type: ignore[index]  # intentional runtime immutability probe
                CostCategory.PLANNING
            ]

    def test_spec_is_frozen(self):
        """A category property cannot be changed after declaration."""
        with pytest.raises(FrozenInstanceError):
            CategorySpecs.BY_CATEGORY[CostCategory.INVESTMENT].sign = SignExpectation.NON_POSITIVE  # type: ignore[misc]  # intentional frozen-dataclass probe

    def test_ordered_memberships_have_unique_contiguous_ranks(self):
        """Bill, year-zero and society-transfer rows are ordered without gaps or duplicates."""
        for field_name in ("bill_order", "year_zero_order", "society_transfer_order"):
            ranks = sorted(
                getattr(spec, field_name)
                for spec in CategorySpecs.BY_CATEGORY.values()
                if getattr(spec, field_name) is not None
            )
            assert ranks == list(range(1, len(ranks) + 1)), field_name

    def test_band_mirroring_and_entry_sign_are_two_fields(self):
        """W3.7: LOAN_DISBURSEMENT is negative-signed but its band is not mirrored."""
        disbursement = CategorySpecs.BY_CATEGORY[CostCategory.LOAN_DISBURSEMENT]
        assert disbursement.sign == SignExpectation.NON_POSITIVE
        assert disbursement.band_mirroring is False
        assert CostCategory.LOAN_DISBURSEMENT in CategoryRules.NEGATIVE_SIGN_CATEGORIES
        assert CostCategory.LOAN_DISBURSEMENT not in CategoryRules.REVENUE_CATEGORIES

    def test_display_and_document_groups_keep_their_distinct_legacy_memberships(self):
        """FEED_IN_REVENUE is its own display group but stays in document group Energy."""
        feed_in = CategorySpecs.BY_CATEGORY[CostCategory.FEED_IN_REVENUE]
        assert feed_in.display_group is presentation_style.DisplayGroup.FEED_IN_REVENUE
        assert feed_in.document_cost_group is CostGroup.ENERGY


class TestDerivedCategoryViews:
    """The old tables are views over `CategorySpecs.BY_CATEGORY` and keep today's literal memberships."""

    def test_kernel_and_engine_sets(self):
        """Sign, revenue, investment, bill and year-0 sets match the old declarations literally."""
        assert _values(CategoryRules.BILL_CATEGORIES) == [
            "ENERGY_WORKING", "ENERGY_STANDING", "ENERGY_CAPACITY_CHARGE", "ENERGY_CO2_PRICE"
        ]
        assert CategoryRules.INVESTMENT_CATEGORIES == frozenset(
            {
                CostCategory.INVESTMENT, CostCategory.PLANNING, CostCategory.REMOVAL,
                CostCategory.REPLACEMENT, CostCategory.RESIDUAL_VALUE, CostCategory.SUBSIDY,
                CostCategory.LOAN_INTEREST, CostCategory.LOAN_PRINCIPAL, CostCategory.LOAN_DISBURSEMENT,
                CostCategory.ANYWAY_COST_CREDIT,
            }
        )
        assert CategoryRules.NEGATIVE_SIGN_CATEGORIES == frozenset(
            {
                CostCategory.RESIDUAL_VALUE, CostCategory.FEED_IN_REVENUE, CostCategory.SUBSIDY,
                CostCategory.LOAN_DISBURSEMENT, CostCategory.ANYWAY_COST_CREDIT,
            }
        )
        assert CategoryRules.REVENUE_CATEGORIES == frozenset(
            {
                CostCategory.RESIDUAL_VALUE, CostCategory.FEED_IN_REVENUE, CostCategory.SUBSIDY,
                CostCategory.ANYWAY_COST_CREDIT,
            }
        )
        assert CategoryRules.SUBSIDY_FLOW_CATEGORIES == frozenset({CostCategory.SUBSIDY})
        assert _values(EngineCategoryRules.FINANCING_YEAR0_PRINCIPAL_CATEGORIES) == [
            "INVESTMENT", "PLANNING", "REMOVAL", "SUBSIDY"
        ]
        assert _values(EngineCategoryRules.BREAKDOWN_INVESTMENT_GROSS_CATEGORIES) == [
            "INVESTMENT", "PLANNING", "REMOVAL"
        ]
        assert _values(views.ViewCategories.YEAR_ZERO_CATEGORIES) == [
            "INVESTMENT", "PLANNING", "REMOVAL", "SUBSIDY", "LOAN_DISBURSEMENT"
        ]
        assert views.ViewCategories.BILL_CATEGORIES is CategoryRules.BILL_CATEGORIES
        assert plausibility.PlausibilityCategories.BILL_CATEGORIES is CategoryRules.BILL_CATEGORIES

    def test_every_cost_category_has_a_group(self):
        """A category added to the engine without a stack breaks the document's sums (moved from test_staged_document)."""
        for category in CostCategory:
            assert isinstance(staged_figures.CostGroups.of(category), staged_document.CostGroup)

    def test_document_groups_and_display_groups_cover_every_category(self):
        """Both group maps are total and keep their published group orders."""
        assert set(staged_figures.CostGroups.BY_CATEGORY) == set(CostCategory)
        assert set(presentation_style.PresentationStyle.CATEGORY_TO_GROUP) == set(CostCategory)
        assert [group.value for group in staged_document.CostGroup] == [
            "Investment & financing",
            "Residual value & anyway credit",
            "Subsidies",
            "Replacements",
            "Energy",
            "CO2",
            "Maintenance & operation",
            "Levy & transfers",
        ]
        assert [_name for _name, _categories in presentation_style.PresentationStyle.DISPLAY_GROUPS] == [
            "Investment & financing",
            "Feed-in revenue",
            "Residual value & anyway credit",
            "Subsidies",
            "Replacements",
            "Energy",
            "CO2",
            "Maintenance & operation",
        ]
        assert [
            (name, tuple(category.value for category in categories))
            for name, categories in presentation_style.PresentationStyle.DISPLAY_GROUPS
        ] == [
            (
                "Investment & financing",
                (
                    "INVESTMENT", "PLANNING", "REMOVAL", "LOAN_INTEREST", "LOAN_PRINCIPAL",
                    "LOAN_DISBURSEMENT",
                ),
            ),
            ("Feed-in revenue", ("FEED_IN_REVENUE",)),
            ("Residual value & anyway credit", ("RESIDUAL_VALUE", "ANYWAY_COST_CREDIT")),
            ("Subsidies", ("SUBSIDY",)),
            ("Replacements", ("REPLACEMENT", "REPLACEMENT_RESERVE")),
            ("Energy", ("ENERGY_WORKING", "ENERGY_STANDING", "ENERGY_CAPACITY_CHARGE")),
            ("CO2", ("ENERGY_CO2_PRICE", "CO2_DAMAGE")),
            ("Maintenance & operation", ("MAINTENANCE", "FIXED_OPERATION", "MODERNIZATION_LEVY")),
        ]
        assert presentation_style.PresentationStyle.CATEGORY_TO_GROUP == {
            CostCategory.INVESTMENT: 0,
            CostCategory.PLANNING: 0,
            CostCategory.REMOVAL: 0,
            CostCategory.LOAN_INTEREST: 0,
            CostCategory.LOAN_PRINCIPAL: 0,
            CostCategory.LOAN_DISBURSEMENT: 0,
            CostCategory.FEED_IN_REVENUE: 1,
            CostCategory.RESIDUAL_VALUE: 2,
            CostCategory.ANYWAY_COST_CREDIT: 2,
            CostCategory.SUBSIDY: 3,
            CostCategory.REPLACEMENT: 4,
            CostCategory.REPLACEMENT_RESERVE: 4,
            CostCategory.ENERGY_WORKING: 5,
            CostCategory.ENERGY_STANDING: 5,
            CostCategory.ENERGY_CAPACITY_CHARGE: 5,
            CostCategory.ENERGY_CO2_PRICE: 6,
            CostCategory.CO2_DAMAGE: 6,
            CostCategory.MAINTENANCE: 7,
            CostCategory.FIXED_OPERATION: 7,
            CostCategory.MODERNIZATION_LEVY: 7,
        }
        assert staged_figures.CostGroups.BY_CATEGORY == {
            CostCategory.INVESTMENT: staged_document.CostGroup.INVESTMENT_AND_FINANCING,
            CostCategory.PLANNING: staged_document.CostGroup.INVESTMENT_AND_FINANCING,
            CostCategory.REMOVAL: staged_document.CostGroup.INVESTMENT_AND_FINANCING,
            CostCategory.LOAN_INTEREST: staged_document.CostGroup.INVESTMENT_AND_FINANCING,
            CostCategory.LOAN_PRINCIPAL: staged_document.CostGroup.INVESTMENT_AND_FINANCING,
            CostCategory.LOAN_DISBURSEMENT: staged_document.CostGroup.INVESTMENT_AND_FINANCING,
            CostCategory.RESIDUAL_VALUE: staged_document.CostGroup.RESIDUAL_VALUE_AND_ANYWAY_CREDIT,
            CostCategory.ANYWAY_COST_CREDIT: staged_document.CostGroup.RESIDUAL_VALUE_AND_ANYWAY_CREDIT,
            CostCategory.SUBSIDY: staged_document.CostGroup.SUBSIDIES,
            CostCategory.REPLACEMENT: staged_document.CostGroup.REPLACEMENTS,
            CostCategory.REPLACEMENT_RESERVE: staged_document.CostGroup.REPLACEMENTS,
            CostCategory.ENERGY_WORKING: staged_document.CostGroup.ENERGY,
            CostCategory.ENERGY_STANDING: staged_document.CostGroup.ENERGY,
            CostCategory.ENERGY_CAPACITY_CHARGE: staged_document.CostGroup.ENERGY,
            CostCategory.FEED_IN_REVENUE: staged_document.CostGroup.ENERGY,
            CostCategory.ENERGY_CO2_PRICE: staged_document.CostGroup.CO2,
            CostCategory.CO2_DAMAGE: staged_document.CostGroup.CO2,
            CostCategory.MAINTENANCE: staged_document.CostGroup.MAINTENANCE_AND_OPERATION,
            CostCategory.FIXED_OPERATION: staged_document.CostGroup.MAINTENANCE_AND_OPERATION,
            CostCategory.MODERNIZATION_LEVY: staged_document.CostGroup.LEVY_AND_TRANSFERS,
        }
        assert staged_figures.CostGroups.of(CostCategory.MODERNIZATION_LEVY) is staged_document.CostGroup.LEVY_AND_TRANSFERS
        assert presentation_style.group_of(CostCategory.MODERNIZATION_LEVY) == 7

    def test_statement_view_tables(self):
        """Counterparties, labels, cash/credit split, transfers and recurring sets are pinned literally."""
        assert views.FlowCounterparties.TRANSFER_CATEGORIES == frozenset({CostCategory.MODERNIZATION_LEVY})
        assert views.FlowCounterparties.BY_CATEGORY == {
            CostCategory.INVESTMENT: views.FlowCounterparties.MARKET,
            CostCategory.PLANNING: views.FlowCounterparties.MARKET,
            CostCategory.REMOVAL: views.FlowCounterparties.MARKET,
            CostCategory.REPLACEMENT: views.FlowCounterparties.MARKET,
            CostCategory.RESIDUAL_VALUE: views.FlowCounterparties.MARKET,
            CostCategory.ANYWAY_COST_CREDIT: views.FlowCounterparties.MARKET,
            CostCategory.REPLACEMENT_RESERVE: views.FlowCounterparties.MARKET,
            CostCategory.MAINTENANCE: views.FlowCounterparties.SUPPLIERS,
            CostCategory.FIXED_OPERATION: views.FlowCounterparties.SUPPLIERS,
            CostCategory.ENERGY_WORKING: views.FlowCounterparties.SUPPLIERS,
            CostCategory.ENERGY_STANDING: views.FlowCounterparties.SUPPLIERS,
            CostCategory.ENERGY_CAPACITY_CHARGE: views.FlowCounterparties.SUPPLIERS,
            CostCategory.ENERGY_CO2_PRICE: views.FlowCounterparties.STATE,
            CostCategory.CO2_DAMAGE: views.FlowCounterparties.STATE,
            CostCategory.SUBSIDY: views.FlowCounterparties.STATE,
            CostCategory.LOAN_DISBURSEMENT: views.FlowCounterparties.BANK,
            CostCategory.LOAN_INTEREST: views.FlowCounterparties.BANK,
            CostCategory.LOAN_PRINCIPAL: views.FlowCounterparties.BANK,
            CostCategory.FEED_IN_REVENUE: views.FlowCounterparties.GRID_OPERATOR,
        }
        assert views.LandlordStatementCategories.ACCOUNTING_CREDIT_CATEGORIES == (
            CostCategory.RESIDUAL_VALUE,
            CostCategory.ANYWAY_COST_CREDIT,
        )
        assert views.LandlordStatementCategories.LABELS == {
            CostCategory.INVESTMENT: "investment paid",
            CostCategory.PLANNING: "planning paid",
            CostCategory.REMOVAL: "removal of the old system",
            CostCategory.REPLACEMENT: "replacements paid",
            CostCategory.MAINTENANCE: "maintenance paid",
            CostCategory.FIXED_OPERATION: "fixed operation paid",
            CostCategory.MODERNIZATION_LEVY: "levy income (from the tenant)",
            CostCategory.SUBSIDY: "subsidies received",
            CostCategory.ENERGY_WORKING: "energy, working price",
            CostCategory.ENERGY_STANDING: "energy, standing charge",
            CostCategory.ENERGY_CO2_PRICE: "energy, CO2 price",
            CostCategory.ENERGY_CAPACITY_CHARGE: "energy, capacity charge",
            CostCategory.REPLACEMENT_RESERVE: "replacement reserve paid in",
            CostCategory.CO2_DAMAGE: "CO2 at damage cost",
            CostCategory.FEED_IN_REVENUE: "feed-in revenue",
            CostCategory.LOAN_INTEREST: "loan interest paid",
            CostCategory.LOAN_PRINCIPAL: "loan principal repaid",
            CostCategory.LOAN_DISBURSEMENT: "loan disbursed",
            CostCategory.RESIDUAL_VALUE: "residual value at the horizon",
            CostCategory.ANYWAY_COST_CREDIT: "anyway credit (avoided renovation)",
        }
        assert views.StatementPartitions.LANDLORD.labels == {}
        assert views.StatementPartitions.OWNER.labels == {
            CostCategory.INVESTMENT: "investment paid (gross)",
            CostCategory.SUBSIDY: "subsidies received (deducted from the investment)",
            CostCategory.MODERNIZATION_LEVY: "modernization levy",
        }
        assert views.StatementPartitions.TENANT.labels == {
            CostCategory.MODERNIZATION_LEVY: "modernization levy (added to the rent)",
            CostCategory.ENERGY_WORKING: "energy, working price",
            CostCategory.ENERGY_STANDING: "energy, standing charge",
            CostCategory.ENERGY_CO2_PRICE: "energy, CO2 price",
            CostCategory.MAINTENANCE: "apportioned operating costs",
            CostCategory.FIXED_OPERATION: "apportioned fixed operation",
        }
        assert views.StatementPartitions.SOCIETY.labels == {
            CostCategory.INVESTMENT: "hardware and installation",
            CostCategory.REPLACEMENT: "replacements",
            CostCategory.MAINTENANCE: "maintenance performed",
            CostCategory.RESIDUAL_VALUE: "residual value at the horizon",
            CostCategory.ANYWAY_COST_CREDIT: "anyway credit (avoided renovation)",
            CostCategory.CO2_DAMAGE: "CO2 at damage cost",
            CostCategory.SUBSIDY: "subsidies (transfer)",
            CostCategory.MODERNIZATION_LEVY: "modernization levy (transfer)",
            CostCategory.FEED_IN_REVENUE: "feed-in remuneration (transfer)",
            CostCategory.ENERGY_CO2_PRICE: "CO2 price on the bill (transfer)",
        }
        assert _values(views.StatementPartitions.SOCIETY_TRANSFER_CATEGORIES) == [
            "SUBSIDY", "MODERNIZATION_LEVY", "FEED_IN_REVENUE", "ENERGY_CO2_PRICE"
        ]
        assert views.BurdenCategories.RECURRING == frozenset(
            {
                CostCategory.LOAN_INTEREST, CostCategory.LOAN_PRINCIPAL,
                CostCategory.ENERGY_WORKING, CostCategory.ENERGY_STANDING,
                CostCategory.ENERGY_CAPACITY_CHARGE, CostCategory.ENERGY_CO2_PRICE,
                CostCategory.MAINTENANCE, CostCategory.FIXED_OPERATION,
                CostCategory.MODERNIZATION_LEVY, CostCategory.FEED_IN_REVENUE,
            }
        )
        assert views.BurdenCategories.REPLACEMENT == frozenset(
            {CostCategory.REPLACEMENT, CostCategory.REPLACEMENT_RESERVE}
        )

    def test_staged_and_allocation_sets(self):
        """Staged splice roles and German allocation sets come from the specs."""
        assert staged.StagedCategories.STAGE_START == frozenset(
            {
                CostCategory.INVESTMENT, CostCategory.PLANNING, CostCategory.REMOVAL,
                CostCategory.SUBSIDY, CostCategory.ANYWAY_COST_CREDIT,
                CostCategory.LOAN_DISBURSEMENT,
            }
        )
        assert staged.StagedCategories.LOAN_SCHEDULE == frozenset(
            {CostCategory.LOAN_INTEREST, CostCategory.LOAN_PRINCIPAL}
        )
        assert staged.StagedCategories.OWN_PURCHASE_AGEING == frozenset({CostCategory.REPLACEMENT})
        assert staged.StagedCategories.RESIDUAL_BASIS == frozenset(
            {CostCategory.INVESTMENT, CostCategory.PLANNING, CostCategory.REPLACEMENT}
        )
        assert actors.DE2024Ruleset.LANDLORD_CATEGORIES == frozenset(
            {
                CostCategory.INVESTMENT, CostCategory.PLANNING, CostCategory.REMOVAL,
                CostCategory.REPLACEMENT, CostCategory.RESIDUAL_VALUE, CostCategory.SUBSIDY,
                CostCategory.LOAN_INTEREST, CostCategory.LOAN_PRINCIPAL,
                CostCategory.LOAN_DISBURSEMENT, CostCategory.FEED_IN_REVENUE,
                CostCategory.ANYWAY_COST_CREDIT, CostCategory.REPLACEMENT_RESERVE,
            }
        )
        assert actors.DE2024Ruleset.TENANT_CATEGORIES == frozenset(
            {
                CostCategory.ENERGY_WORKING, CostCategory.ENERGY_STANDING,
                CostCategory.ENERGY_CAPACITY_CHARGE, CostCategory.FIXED_OPERATION,
            }
        )


class TestAllocationTargets:
    """Every declared `AllocationTarget` has an explicit payer or split outcome."""

    @staticmethod
    def _entry(category: CostCategory = CostCategory.INVESTMENT) -> CashFlowEntry:
        """One unallocated 100 EUR entry of the given category."""
        return CashFlowEntry(
            year=1,
            amount_in_euro=UncertainValue.exact(100.0),
            category=category,
            subject="subject",
        )

    def test_every_target_maps_to_its_declared_payer_or_split(self):
        """Every allocation target value has an explicit branch; unknown values fail fast."""
        entry = self._entry()
        outcomes = {
            AllocationTarget.LANDLORD: [(Actor.LANDLORD, 100.0)],
            AllocationTarget.TENANT: [(Actor.TENANT, 100.0)],
            AllocationTarget.CO2_SPLIT: [(Actor.TENANT, 40.0), (Actor.LANDLORD, 60.0)],
            AllocationTarget.MAINTENANCE_SPLIT: [(Actor.TENANT, 25.0), (Actor.LANDLORD, 75.0)],
            AllocationTarget.SYSTEM: [(Actor.SYSTEM, 100.0)],
        }
        declared = {
            value
            for name, value in vars(AllocationTarget).items()
            if name.isupper() and isinstance(value, str)
        }
        assert set(outcomes) | {AllocationTarget.TRANSFER_PAIR} == declared
        for target, expected in outcomes.items():
            produced = allocation_entries_for_target(entry, target, 0.4, 0.25)
            assert [
                (item.payer, item.amount_in_euro.best_estimate) for item in produced
            ] == expected, target
        with pytest.raises(CostDataError, match="transfer pair"):
            allocation_entries_for_target(entry, AllocationTarget.TRANSFER_PAIR, 0.4, 0.25)
        with pytest.raises(CostDataError, match="Unknown allocation target"):
            allocation_entries_for_target(entry, "not-a-target", 0.4, 0.25)

    def test_allocate_matches_every_categories_declared_target(self):
        """Changing a category's target changes the produced payer or split in DE2024Ruleset.allocate."""
        ruleset = DE2024Ruleset(
            co2_tiers=[Co2CostSplitTier(max_emissions_in_kg_per_m2_a=None, tenant_share=0.4)],
            maintenance_apportionable_share=0.25,
            apply_modernization_levy=False,
        )
        context = AllocationContext(horizon_years=1, building_specific_emissions_in_kg_per_m2_a=5.0)
        expected_by_target = {
            AllocationTarget.LANDLORD: [(Actor.LANDLORD, 100.0)],
            AllocationTarget.TENANT: [(Actor.TENANT, 100.0)],
            AllocationTarget.CO2_SPLIT: [(Actor.TENANT, 40.0), (Actor.LANDLORD, 60.0)],
            AllocationTarget.MAINTENANCE_SPLIT: [(Actor.TENANT, 25.0), (Actor.LANDLORD, 75.0)],
            AllocationTarget.SYSTEM: [(Actor.SYSTEM, 100.0)],
        }
        for category, spec in CategorySpecs.BY_CATEGORY.items():
            cash_flow_timeline = CashFlowTimeline(validate=False)
            cash_flow_timeline.add(self._entry(category))
            if spec.allocation_target == AllocationTarget.TRANSFER_PAIR:
                with pytest.raises(CostDataError, match="transfer pair"):
                    ruleset.allocate(cash_flow_timeline, context)
                continue
            allocated = ruleset.allocate(cash_flow_timeline, context)
            assert [
                (item.payer, item.amount_in_euro.best_estimate) for item in allocated.entries
            ] == expected_by_target[spec.allocation_target], category


class _SyntheticCostCategory(str, enum.Enum):
    """Test-only extra category used to prove one table row suffices to render views."""

    CLIMATE_BONUS = "CLIMATE_BONUS"


def test_adding_one_synthetic_table_row_renders_derived_views():
    """Design §5: adding a category to a copy of the spec table lets views fold and state it."""
    synthetic = _SyntheticCostCategory.CLIMATE_BONUS
    extended_table: Dict[Any, CategorySpec] = dict(CategorySpecs.BY_CATEGORY)
    extended_table[synthetic] = CategorySpec(
        sign=SignExpectation.NON_POSITIVE,
        band_mirroring=True,
        investment_caused=False,
        subsidy_flow=True,
        bill_part=False,
        bill_order=None,
        display_group=presentation_style.DisplayGroup.SUBSIDIES,
        document_cost_group=CostGroup.SUBSIDIES,
        actor_flow_counterparty=timeline.FlowCounterparty.STATE,
        actor_flow_transfer=False,
        accounting_credit=False,
        statement_label="climate bonus received",
        recurring=False,
        replacement_capital=False,
        investment_gross=False,
        financing_year0_principal=False,
        year_zero_order=None,
        society_transfer=False,
        society_transfer_order=None,
        staged_splice_source=timeline.StagedSpliceSource.ACTIVE_STAGE,
        residual_basis=False,
        allocation_target=AllocationTarget.LANDLORD,
    )

    display_groups = list(presentation_style.DisplayGroup)
    category_to_group: Dict[Any, int] = {
        category: display_groups.index(spec.display_group) for category, spec in extended_table.items()
    }
    npv_by_category: Dict[Any, UncertainValue] = {
        CostCategory.SUBSIDY: UncertainValue.exact(-500.0),
        synthetic: UncertainValue.exact(-250.0),
    }
    folded = views.fold_categories(npv_by_category, category_to_group)
    subsidies_group = display_groups.index(presentation_style.DisplayGroup.SUBSIDIES)
    assert folded == {subsidies_group: UncertainValue.exact(-750.0)}

    partition = views.StatementPartition(
        id="landlord",
        party_label="landlord",
        primary_label="cash flows",
        secondary_label="accounting credits",
        secondary_categories=tuple(
            category for category, spec in extended_table.items() if spec.accounting_credit
        ),
        labels={category: spec.statement_label for category, spec in extended_table.items()},
    )
    stub_result: Any = SimpleNamespace(
        perspective_id="landlord_synthetic",
        scope_payer=Actor.LANDLORD,
        npv_by_category=npv_by_category,
        total_npv_in_euro=UncertainValue.exact(-750.0),
        modernization_levy=None,
    )
    statement = views.perspective_statement(stub_result, partition)
    assert [(line.category, line.label, line.npv_in_euro) for line in statement.cash_lines] == [
        (CostCategory.SUBSIDY, "subsidies received", -500.0),
        (synthetic, "climate bonus received", -250.0),
    ]
    assert statement.net_position_in_euro == -750.0
