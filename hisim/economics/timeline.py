"""The canonical cash-flow timeline: dated, categorized, payer-tagged cash flows of one variant.

Every perspective, actor view and KPI is a filter, allocation or discounting of this one list of `CashFlowEntry`
objects, so `sum(component NPVs) == perspective NPV` and `landlord + tenant == system` hold by construction.

Sign convention for the whole package: cost is positive, money arriving is negative (subsidies, feed-in revenue,
residual value, anyway credits, loan disbursements). An NPV is therefore a net present cost; lower is better. This
module holds only the kernel types; the calculators in `hisim/economics/calculators/` produce the entries.
"""

from __future__ import annotations

import enum
import types
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from hisim.contracts.uncertainty import UncertainValue


class CostCategory(str, enum.Enum):
    """Categories of timeline entries.

    Every cash flow carries exactly one category, and downstream rules key off it: which flows a perspective drops,
    which are revenue-type, which sign they must carry, which a subsidy may count as eligible cost, and which display
    group they stack into. Energy and loans are split finely (working, standing, CO2 price, capacity charge; interest,
    principal, disbursement) because the parts escalate differently. A new member gets exactly one `CategorySpec` row
    in `CategorySpecs.BY_CATEGORY`; the kernel, engine, staged, allocation, actor-flow, display, document, statement
    and burden sets are derived from that table. A few local category selections in reporting, plausibility,
    subsidies and the evaluator remain hand-declared.
    """

    INVESTMENT = "INVESTMENT"
    PLANNING = "PLANNING"
    REMOVAL = "REMOVAL"
    REPLACEMENT = "REPLACEMENT"
    RESIDUAL_VALUE = "RESIDUAL_VALUE"
    MAINTENANCE = "MAINTENANCE"
    FIXED_OPERATION = "FIXED_OPERATION"
    ENERGY_WORKING = "ENERGY_WORKING"
    ENERGY_STANDING = "ENERGY_STANDING"
    ENERGY_CO2_PRICE = "ENERGY_CO2_PRICE"
    ENERGY_CAPACITY_CHARGE = "ENERGY_CAPACITY_CHARGE"
    FEED_IN_REVENUE = "FEED_IN_REVENUE"
    SUBSIDY = "SUBSIDY"
    LOAN_INTEREST = "LOAN_INTEREST"
    LOAN_PRINCIPAL = "LOAN_PRINCIPAL"
    LOAN_DISBURSEMENT = "LOAN_DISBURSEMENT"
    CO2_DAMAGE = "CO2_DAMAGE"  # macroeconomic only
    ANYWAY_COST_CREDIT = "ANYWAY_COST_CREDIT"  # avoided like-for-like replacement (§4.1)
    REPLACEMENT_RESERVE = "REPLACEMENT_RESERVE"  # sinking fund of the operating view (§4.2)
    MODERNIZATION_LEVY = "MODERNIZATION_LEVY"  # tenant pays, landlord receives (§6.4)


class SignExpectation:
    """The sign expectations an entry can carry, as string constants for violation messages.

    Zero is allowed under both, so a subsidy that resolved to nothing is legitimate. `PAYER_DEPENDENT` is the
    marker a `CategorySpec` uses for the one category whose sign is decided by the payer.
    """

    NON_NEGATIVE = "non-negative"
    NON_POSITIVE = "non-positive"
    PAYER_DEPENDENT = "payer-dependent"


class DisplayGroup(str, enum.Enum):
    """The eight display groups every report chart stacks and legends, in fixed drawing order."""

    INVESTMENT_AND_FINANCING = "Investment & financing"
    FEED_IN_REVENUE = "Feed-in revenue"
    RESIDUAL_VALUE_AND_ANYWAY_CREDIT = "Residual value & anyway credit"
    SUBSIDIES = "Subsidies"
    REPLACEMENTS = "Replacements"
    ENERGY = "Energy"
    CO2 = "CO2"
    MAINTENANCE_AND_OPERATION = "Maintenance & operation"


class CostGroup(str, enum.Enum):
    """The eight cost groups of the staged economics document, in the fixed published order."""

    INVESTMENT_AND_FINANCING = "Investment & financing"
    RESIDUAL_VALUE_AND_ANYWAY_CREDIT = "Residual value & anyway credit"
    SUBSIDIES = "Subsidies"
    REPLACEMENTS = "Replacements"
    ENERGY = "Energy"
    CO2 = "CO2"
    MAINTENANCE_AND_OPERATION = "Maintenance & operation"
    LEVY_AND_TRANSFERS = "Levy & transfers"


class FlowCounterparty:
    """The external counterparty nodes of the actor-flow Sankey, as string constants."""

    MARKET = "market"
    SUPPLIERS = "suppliers"
    STATE = "state"
    BANK = "bank"
    GRID_OPERATOR = "grid operator"


class StagedSpliceSource(str, enum.Enum):
    """Where the staged splice takes a category's entries from."""

    STAGE_START = "stage_start"
    LOAN_SCHEDULE = "loan_schedule"
    OWN_PURCHASE_AGEING = "own_purchase_ageing"
    ACTIVE_STAGE = "active_stage"
    COMPUTED = "computed"


class AllocationTarget:
    """How the German allocation ruleset assigns a category to a payer."""

    LANDLORD = "landlord"
    TENANT = "tenant"
    CO2_SPLIT = "co2_split"
    MAINTENANCE_SPLIT = "maintenance_split"
    SYSTEM = "system"
    TRANSFER_PAIR = "transfer_pair"


@dataclass(frozen=True)
class CategorySpec:
    """Every property of one `CostCategory`, declared once in `CategorySpecs.BY_CATEGORY`.

    `sign` and `band_mirroring` are deliberately separate fields: LOAN_DISBURSEMENT is negative-signed but its band
    follows the investment band, while revenue categories mirror their band. `display_group` (report charts) and
    `document_cost_group` (staged result document) are separate too, because the two outputs keep their historical
    groupings. Ordered memberships carry an explicit rank, 1-based, with None when the category is not a member.
    """

    sign: str
    band_mirroring: bool
    investment_caused: bool
    subsidy_flow: bool
    bill_part: bool
    bill_order: Optional[int]
    display_group: DisplayGroup
    document_cost_group: CostGroup
    actor_flow_counterparty: Optional[str]
    actor_flow_transfer: bool
    accounting_credit: bool
    statement_label: str
    recurring: bool
    replacement_capital: bool
    investment_gross: bool
    financing_year0_principal: bool
    year_zero_order: Optional[int]
    society_transfer: bool
    society_transfer_order: Optional[int]
    staged_splice_source: StagedSpliceSource
    residual_basis: bool
    allocation_target: str
    statement_label_overrides: Tuple[Tuple[str, str], ...] = ()


class CategorySpecs:
    """The single declaration table of the `CostCategory` taxonomy.

    Adding a member to `CostCategory` means adding its `CategorySpec` here; `tests/test_economics_category_spec.py`
    asserts the table is total over the enum and that it is a read-only mapping.
    """

    BY_CATEGORY: Mapping[CostCategory, CategorySpec] = types.MappingProxyType({
        CostCategory.INVESTMENT: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.INVESTMENT_AND_FINANCING,
            document_cost_group=CostGroup.INVESTMENT_AND_FINANCING,
            actor_flow_counterparty=FlowCounterparty.MARKET,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="investment paid",
            recurring=False,
            replacement_capital=False,
            investment_gross=True,
            financing_year0_principal=True,
            year_zero_order=1,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.STAGE_START,
            residual_basis=True,
            allocation_target=AllocationTarget.LANDLORD,
            statement_label_overrides=(
                ("owner", "investment paid (gross)"),
                ("society", "hardware and installation"),
            ),
        ),
        CostCategory.PLANNING: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.INVESTMENT_AND_FINANCING,
            document_cost_group=CostGroup.INVESTMENT_AND_FINANCING,
            actor_flow_counterparty=FlowCounterparty.MARKET,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="planning paid",
            recurring=False,
            replacement_capital=False,
            investment_gross=True,
            financing_year0_principal=True,
            year_zero_order=2,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.STAGE_START,
            residual_basis=True,
            allocation_target=AllocationTarget.LANDLORD,
        ),
        CostCategory.REMOVAL: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.INVESTMENT_AND_FINANCING,
            document_cost_group=CostGroup.INVESTMENT_AND_FINANCING,
            actor_flow_counterparty=FlowCounterparty.MARKET,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="removal of the old system",
            recurring=False,
            replacement_capital=False,
            investment_gross=True,
            financing_year0_principal=True,
            year_zero_order=3,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.STAGE_START,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
        ),
        CostCategory.REPLACEMENT: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.REPLACEMENTS,
            document_cost_group=CostGroup.REPLACEMENTS,
            actor_flow_counterparty=FlowCounterparty.MARKET,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="replacements paid",
            recurring=False,
            replacement_capital=True,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.OWN_PURCHASE_AGEING,
            residual_basis=True,
            allocation_target=AllocationTarget.LANDLORD,
            statement_label_overrides=(("society", "replacements"),),
        ),
        CostCategory.RESIDUAL_VALUE: CategorySpec(
            sign=SignExpectation.NON_POSITIVE,
            band_mirroring=True,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.RESIDUAL_VALUE_AND_ANYWAY_CREDIT,
            document_cost_group=CostGroup.RESIDUAL_VALUE_AND_ANYWAY_CREDIT,
            actor_flow_counterparty=FlowCounterparty.MARKET,
            actor_flow_transfer=False,
            accounting_credit=True,
            statement_label="residual value at the horizon",
            recurring=False,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.COMPUTED,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
            statement_label_overrides=(
                ("society", "residual value at the horizon"),
            ),
        ),
        CostCategory.MAINTENANCE: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.MAINTENANCE_AND_OPERATION,
            document_cost_group=CostGroup.MAINTENANCE_AND_OPERATION,
            actor_flow_counterparty=FlowCounterparty.SUPPLIERS,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="maintenance paid",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.MAINTENANCE_SPLIT,
            statement_label_overrides=(
                ("tenant", "apportioned operating costs"),
                ("society", "maintenance performed"),
            ),
        ),
        CostCategory.FIXED_OPERATION: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.MAINTENANCE_AND_OPERATION,
            document_cost_group=CostGroup.MAINTENANCE_AND_OPERATION,
            actor_flow_counterparty=FlowCounterparty.SUPPLIERS,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="fixed operation paid",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.TENANT,
            statement_label_overrides=(("tenant", "apportioned fixed operation"),),
        ),
        CostCategory.ENERGY_WORKING: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=True,
            bill_order=1,
            display_group=DisplayGroup.ENERGY,
            document_cost_group=CostGroup.ENERGY,
            actor_flow_counterparty=FlowCounterparty.SUPPLIERS,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="energy, working price",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.TENANT,
            statement_label_overrides=(("tenant", "energy, working price"),),
        ),
        CostCategory.ENERGY_STANDING: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=True,
            bill_order=2,
            display_group=DisplayGroup.ENERGY,
            document_cost_group=CostGroup.ENERGY,
            actor_flow_counterparty=FlowCounterparty.SUPPLIERS,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="energy, standing charge",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.TENANT,
            statement_label_overrides=(("tenant", "energy, standing charge"),),
        ),
        CostCategory.ENERGY_CO2_PRICE: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=True,
            bill_order=4,
            display_group=DisplayGroup.CO2,
            document_cost_group=CostGroup.CO2,
            actor_flow_counterparty=FlowCounterparty.STATE,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="energy, CO2 price",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=True,
            society_transfer_order=4,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.CO2_SPLIT,
            statement_label_overrides=(
                ("tenant", "energy, CO2 price"),
                ("society", "CO2 price on the bill (transfer)"),
            ),
        ),
        CostCategory.ENERGY_CAPACITY_CHARGE: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=True,
            bill_order=3,
            display_group=DisplayGroup.ENERGY,
            document_cost_group=CostGroup.ENERGY,
            actor_flow_counterparty=FlowCounterparty.SUPPLIERS,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="energy, capacity charge",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.TENANT,
        ),
        CostCategory.FEED_IN_REVENUE: CategorySpec(
            sign=SignExpectation.NON_POSITIVE,
            band_mirroring=True,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.FEED_IN_REVENUE,
            document_cost_group=CostGroup.ENERGY,
            actor_flow_counterparty=FlowCounterparty.GRID_OPERATOR,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="feed-in revenue",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=True,
            society_transfer_order=3,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
            statement_label_overrides=(("society", "feed-in remuneration (transfer)"),),
        ),
        CostCategory.SUBSIDY: CategorySpec(
            sign=SignExpectation.NON_POSITIVE,
            band_mirroring=True,
            investment_caused=True,
            subsidy_flow=True,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.SUBSIDIES,
            document_cost_group=CostGroup.SUBSIDIES,
            actor_flow_counterparty=FlowCounterparty.STATE,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="subsidies received",
            recurring=False,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=True,
            year_zero_order=4,
            society_transfer=True,
            society_transfer_order=1,
            staged_splice_source=StagedSpliceSource.STAGE_START,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
            statement_label_overrides=(
                ("owner", "subsidies received (deducted from the investment)"),
                ("society", "subsidies (transfer)"),
            ),
        ),
        CostCategory.LOAN_INTEREST: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.INVESTMENT_AND_FINANCING,
            document_cost_group=CostGroup.INVESTMENT_AND_FINANCING,
            actor_flow_counterparty=FlowCounterparty.BANK,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="loan interest paid",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.LOAN_SCHEDULE,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
        ),
        CostCategory.LOAN_PRINCIPAL: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.INVESTMENT_AND_FINANCING,
            document_cost_group=CostGroup.INVESTMENT_AND_FINANCING,
            actor_flow_counterparty=FlowCounterparty.BANK,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="loan principal repaid",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.LOAN_SCHEDULE,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
        ),
        CostCategory.LOAN_DISBURSEMENT: CategorySpec(
            sign=SignExpectation.NON_POSITIVE,
            band_mirroring=False,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.INVESTMENT_AND_FINANCING,
            document_cost_group=CostGroup.INVESTMENT_AND_FINANCING,
            actor_flow_counterparty=FlowCounterparty.BANK,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="loan disbursed",
            recurring=False,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=5,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.STAGE_START,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
        ),
        CostCategory.CO2_DAMAGE: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.CO2,
            document_cost_group=CostGroup.CO2,
            actor_flow_counterparty=FlowCounterparty.STATE,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="CO2 at damage cost",
            recurring=False,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.SYSTEM,
            statement_label_overrides=(("society", "CO2 at damage cost"),),
        ),
        CostCategory.ANYWAY_COST_CREDIT: CategorySpec(
            sign=SignExpectation.NON_POSITIVE,
            band_mirroring=True,
            investment_caused=True,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.RESIDUAL_VALUE_AND_ANYWAY_CREDIT,
            document_cost_group=CostGroup.RESIDUAL_VALUE_AND_ANYWAY_CREDIT,
            actor_flow_counterparty=FlowCounterparty.MARKET,
            actor_flow_transfer=False,
            accounting_credit=True,
            statement_label="anyway credit (avoided renovation)",
            recurring=False,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.STAGE_START,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
            statement_label_overrides=(("society", "anyway credit (avoided renovation)"),),
        ),
        CostCategory.REPLACEMENT_RESERVE: CategorySpec(
            sign=SignExpectation.NON_NEGATIVE,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.REPLACEMENTS,
            document_cost_group=CostGroup.REPLACEMENTS,
            actor_flow_counterparty=FlowCounterparty.MARKET,
            actor_flow_transfer=False,
            accounting_credit=False,
            statement_label="replacement reserve paid in",
            recurring=False,
            replacement_capital=True,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=False,
            society_transfer_order=None,
            staged_splice_source=StagedSpliceSource.ACTIVE_STAGE,
            residual_basis=False,
            allocation_target=AllocationTarget.LANDLORD,
        ),
        CostCategory.MODERNIZATION_LEVY: CategorySpec(
            sign=SignExpectation.PAYER_DEPENDENT,
            band_mirroring=False,
            investment_caused=False,
            subsidy_flow=False,
            bill_part=False,
            bill_order=None,
            display_group=DisplayGroup.MAINTENANCE_AND_OPERATION,
            document_cost_group=CostGroup.LEVY_AND_TRANSFERS,
            actor_flow_counterparty=None,
            actor_flow_transfer=True,
            accounting_credit=False,
            statement_label="levy income (from the tenant)",
            recurring=True,
            replacement_capital=False,
            investment_gross=False,
            financing_year0_principal=False,
            year_zero_order=None,
            society_transfer=True,
            society_transfer_order=2,
            staged_splice_source=StagedSpliceSource.COMPUTED,
            residual_basis=False,
            allocation_target=AllocationTarget.TRANSFER_PAIR,
            statement_label_overrides=(
                ("owner", "modernization levy"),
                ("tenant", "modernization levy (added to the rent)"),
                ("society", "modernization levy (transfer)"),
            ),
        ),
    })


class CategoryRules:
    """Category sets derived from `CategorySpecs.BY_CATEGORY`; each answers a question the engine and views ask.

    `BAND_MIRRORING` and `sign` are deliberately separate: `REVENUE_CATEGORIES` are the categories whose parameter bands
    are mirrored (`band_mirroring`), while `NEGATIVE_SIGN_CATEGORIES` are those whose entries are negative-signed
    (`sign == NON_POSITIVE`). LOAN_DISBURSEMENT is negative-signed without band mirroring.
    """

    #: Categories whose parameters are revenue-type for band assembly: the optimistic world takes their band maximum,
    #: so the band is mirrored with `as_revenue()`.
    REVENUE_CATEGORIES = frozenset(
        category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.band_mirroring
    )

    #: Categories whose entries are negative-signed, money arriving rather than leaving.
    NEGATIVE_SIGN_CATEGORIES = frozenset(
        category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.sign == SignExpectation.NON_POSITIVE
    )

    #: Categories dropped when a perspective excludes investment (OPERATING_ONLY): everything caused by investment,
    #: including the subsidies and loan flows paying for it and the residual value and anyway credit netted against it.
    INVESTMENT_CATEGORIES = frozenset(
        category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.investment_caused
    )

    #: The support flows that a perspective with `subsidy_mode = NONE` and MACROECONOMIC accounting report none of.
    SUBSIDY_FLOW_CATEGORIES = frozenset(
        category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.subsidy_flow
    )

    #: The four charge categories `apply_tariff` produces for one energy carrier's bill, in the order consumers render
    #: them. Feed-in revenue is not one of them: it is what exports earn, not part of what a bought kWh costs.
    BILL_CATEGORIES = tuple(
        sorted(
            (category for category, spec in CategorySpecs.BY_CATEGORY.items() if spec.bill_part),
            key=lambda category: CategorySpecs.BY_CATEGORY[category].bill_order or 0,
        )
    )


def discount_factor(interest_rate: float, year: int) -> float:
    """Return 1 / (1 + i)^year, the discount factor every present value in the package uses.

    `CashFlowTimeline.npv`, `npv_by` and `EconomicParameters.discount_factor` all delegate here. `year` is an offset
    from year 0 under the end-of-year convention, not a calendar year, so year 0 yields 1.0. Negative rates are
    allowed; `EconomicParameters` rejects i <= -1.

    Args:
        interest_rate: Nominal calculation interest rate as a fraction (0.03 = 3 %).
        year: Whole years after year 0.

    Returns:
        The factor that turns a nominal amount in that year into its present value.
    """
    return 1.0 / ((1.0 + interest_rate) ** year)


class Actor(str, enum.Enum):
    """Who pays a cash flow.

    An allocation ruleset (`actors.py`) re-tags or splits entries onto these payers, and a perspective then filters
    with `scoped_to`. Since allocation only re-tags and splits, landlord + tenant (+ owner) NPV equals the SYSTEM NPV
    in every slot. SYSTEM is both the tag every calculator emits before allocation and the total view, so
    `scoped_to(SYSTEM)` returns all entries.
    """

    SYSTEM = "system"  # before allocation / total view
    OWNER_OCCUPIER = "owner_occupier"
    LANDLORD = "landlord"
    TENANT = "tenant"


class SubjectKind(str, enum.Enum):
    """What a timeline subject refers to.

    A subject is the free-form string naming who an entry belongs to: a simulation component or cost subject, or an
    `EnergyCarrier`. The per-subject breakdowns use this to look up an asset class for components and none for
    carriers.
    """

    COMPONENT = "COMPONENT"
    CARRIER = "CARRIER"


@dataclass(frozen=True)
class CashFlowEntry:
    """One dated, categorized, payer-tagged cash flow.

    `amount_in_euro` is a band (an `UncertainValue` with minimum, best estimate and maximum slots, one per evaluation
    world) in nominal euros of the entry's year: escalated, not discounted. Cost is positive, revenue and subsidy
    negative. `year` is used for discounting, `category` for perspective filters, `subject` and `subject_kind` for
    per-component pivots, `payer` for the actor split, and `provenance_ids` for `explain`. `heat_cost_share` is the
    share of the amount, 0 to 1, that the levelized cost of heat counts, e.g. 0.667 for the electricity bill of a house
    whose heat pump takes two thirds of it; None on a timeline the aggregation has not marked yet
    (`calculators.heat_cost.HeatCostBasis.marked`) and when the shares are unknown. The dataclass is
    frozen; `with_payer` and `scaled` return copies.
    """

    year: int
    amount_in_euro: UncertainValue
    category: CostCategory
    subject: str  # component name or carrier
    subject_kind: SubjectKind = SubjectKind.COMPONENT
    payer: Actor = Actor.SYSTEM
    subsidy_scheme_id: Optional[str] = None
    provenance_ids: Tuple[int, ...] = ()
    heat_cost_share: Optional[float] = None

    def __post_init__(self) -> None:
        """Refuse a heat-cost share outside 0 to 1, which would count another amount than the entry has.

        Raises:
            ValueError: If `heat_cost_share` is neither None nor between 0 and 1.
        """
        if self.heat_cost_share is not None and not 0.0 <= self.heat_cost_share <= 1.0:
            raise ValueError(f"The heat cost share of {self.subject!r} in year {self.year} is {self.heat_cost_share!r}; a share lies between 0 and 1.")

    def with_payer(self, payer: Actor) -> "CashFlowEntry":
        """Return a copy assigned to another payer.

        All other fields are kept, so re-tagging cannot change any total.
        """
        return replace(self, payer=payer)

    def scaled(self, factor: float) -> "CashFlowEntry":
        """Return a copy with the amount scaled by a non-negative share.

        Splits a shared cost between landlord and tenant into entries whose shares sum to one. Scaling is
        slot-wise and rejects negative factors (see `UncertainValue.scale`), so a split never flips a sign.
        """
        return replace(self, amount_in_euro=self.amount_in_euro.scale(factor))


def expected_sign(entry: CashFlowEntry) -> str:
    """Return the sign this entry must have in every slot under the sign convention.

    Cost is positive, money arriving is negative. The category's `CategorySpec.sign` decides: NEGATIVE_SIGN_CATEGORIES
    must be non-positive (revenues, credits, loan disbursement), MODERNIZATION_LEVY depends on the payer (the tenant
    pays the rent increase, non-negative; the landlord receives it, non-positive; an unallocated levy counts as the
    paying leg), and everything else must be non-negative.

    This is a different question from `CategoryRules.REVENUE_CATEGORIES`, which says whose parameter bands are
    mirrored.
    """
    sign = CategorySpecs.BY_CATEGORY[entry.category].sign
    if sign == SignExpectation.PAYER_DEPENDENT:
        return SignExpectation.NON_POSITIVE if entry.payer == Actor.LANDLORD else SignExpectation.NON_NEGATIVE
    return sign


@dataclass(frozen=True)
class SignViolation:
    """One entry whose sign disagrees with the sign convention.

    Carries the offending entry, so the message shows its category, subject and amount; a violation usually means a
    calculator forgot `as_revenue()` or booked a credit under a cost category.
    """

    entry: CashFlowEntry
    expected_sign: str  # SignExpectation.NON_NEGATIVE / NON_POSITIVE, as decided by `expected_sign`

    def __str__(self) -> str:
        """A one-line description naming the entry and what was expected."""
        amount = self.entry.amount_in_euro
        return (
            f"{self.entry.category.value} entry for {self.entry.subject!r} in year "
            f"{self.entry.year} (payer {self.entry.payer.value}) should be "
            f"{self.expected_sign} but is ({amount.minimum}, {amount.best_estimate}, {amount.maximum})"
        )


def sign_violation(entry: CashFlowEntry) -> Optional[SignViolation]:
    """Check one entry against the sign convention and return the violation, or None when it complies.

    All three slots must comply; a band straddling zero is a violation.
    """
    amount = entry.amount_in_euro
    slots = (amount.minimum, amount.best_estimate, amount.maximum)
    expected = expected_sign(entry)
    if expected == SignExpectation.NON_POSITIVE:
        if any(value > 0.0 for value in slots):
            return SignViolation(entry=entry, expected_sign=SignExpectation.NON_POSITIVE)
    elif any(value < 0.0 for value in slots):
        return SignViolation(entry=entry, expected_sign=SignExpectation.NON_NEGATIVE)
    return None


@dataclass(frozen=True)
class CashFlowTimeline:
    """The canonical timeline of one variant under one perspective: an ordered list of `CashFlowEntry` objects.

    Offers filtering (`filtered`, `without_categories`, `scoped_to`), discounting (`npv`), pivots (`npv_by`) and the
    undiscounted yearly series (`nominal_annual_series`); methods return new timelines. Entries added through `add` and
    `extend` are sign-checked. Pass `validate=False` for synthetic timelines that carry arbitrary signs; derived
    timelines inherit the flag. A cost result holds a `fixed` one, because its KPIs are calculated once.
    """

    entries: Sequence[CashFlowEntry] = field(default_factory=list)
    #: Whether `add`/`extend` enforce the sign convention. Engine timelines leave this on.
    validate: bool = True

    def add(self, entry: CashFlowEntry) -> None:
        """Append an entry, sign-checking it first unless validation is off.

        Insertion order is kept and is the order exports and audits walk the timeline in.

        Raises:
            ValueError: If validation is on and the entry violates the sign convention.
            TypeError: If the timeline is `fixed`.
        """
        if self.validate:
            violation = sign_violation(entry)
            if violation is not None:
                raise ValueError(f"Timeline entry violates the §3.9 sign convention: {violation}")
        if not isinstance(self.entries, list):
            raise TypeError("The cash flows of a cost result do not change. Build another timeline and give it to dataclasses.replace.")
        self.entries.append(entry)

    def sign_violations(self) -> List["SignViolation"]:
        """Return every entry whose sign disagrees with the sign convention, without raising."""
        violations = [sign_violation(entry) for entry in self.entries]
        return [violation for violation in violations if violation is not None]

    def validate_signs(self) -> None:
        """Check the sign convention over all entries at once.

        Needed only for timelines built with `entries=` in the constructor or with `validate=False`, since `add` and
        `extend` already check each entry. The rules are those of `expected_sign`.

        Raises:
            ValueError: If any entry violates the convention; the message names up to ten of them.
        """
        violations = self.sign_violations()
        if violations:
            details = "; ".join(str(violation) for violation in violations[:10])
            raise ValueError(f"{len(violations)} timeline entries violate the §3.9 sign convention: {details}")

    def extend(self, entries: Iterable[CashFlowEntry]) -> None:
        """Append several entries in order, sign-checking each unless validation is off.

        Delegates to `add`; on a violation the entries before it stay appended.
        """
        for entry in entries:
            self.add(entry)

    def fixed(self) -> "CashFlowTimeline":
        """Return a timeline of the same entries that takes no further one; the entries are shared, not copied."""
        return self if isinstance(self.entries, tuple) else replace(self, entries=tuple(self.entries))

    def filtered(self, predicate: Callable[[CashFlowEntry], bool]) -> "CashFlowTimeline":
        """Return a new timeline with the entries matching the predicate.

        Entries are shared, not copied (they are frozen), and both `validate` and fixedness are inherited.
        """
        return CashFlowTimeline(entries=(tuple if isinstance(self.entries, tuple) else list)(entry for entry in self.entries if predicate(entry)), validate=self.validate)

    def without_categories(self, categories: frozenset) -> "CashFlowTimeline":
        """Return a new timeline without the given categories, e.g. `INVESTMENT_CATEGORIES` for the operating view."""
        return self.filtered(lambda entry: entry.category not in categories)

    def scoped_to(self, payer: "Actor") -> "CashFlowTimeline":
        """Return the entries a perspective scoped to `payer` reports on; SYSTEM means all entries.

        This is the one definition of perspective scoping; the aggregation calculator,
        `LifecycleCostResult.scoped_timeline` and `explain` all use it.
        """
        if payer == Actor.SYSTEM:
            return self
        return self.filtered(lambda entry: entry.payer == payer)

    def npv(self, interest_rate: float) -> UncertainValue:
        """Return the slot-wise net present value at the given discount rate.

        Each entry is discounted from its year to year 0 and summed per slot, giving a net present cost (lower is
        better, negative means the variant earns money). Times `EconomicParameters.annuity_factor()` it is the
        equivalent annual cost.

        Args:
            interest_rate: Nominal discount rate as a fraction, normally `EconomicParameters.interest_rate`.

        Returns:
            The discounted total as a band; an empty timeline yields exact zero.
        """
        total = UncertainValue.exact(0.0)
        for entry in self.entries:
            total = total + entry.amount_in_euro.scale(discount_factor(interest_rate, entry.year))
        return total

    def npv_by(self, interest_rate: float, key: Callable[[CashFlowEntry], Any]) -> Dict[Any, UncertainValue]:
        """Return the slot-wise NPV pivoted by an arbitrary key, such as category, subject or payer.

        Every "NPV by ..." figure uses this, so the buckets always sum to `npv(interest_rate)` per slot.

        Args:
            interest_rate: Nominal discount rate, as for `npv`.
            key: Maps an entry to its bucket; anything hashable works.

        Returns:
            Bucket -> discounted band, in first-appearance order.
        """
        result: Dict[Any, UncertainValue] = {}
        for entry in self.entries:
            discounted = entry.amount_in_euro.scale(discount_factor(interest_rate, entry.year))
            bucket = key(entry)
            result[bucket] = result.get(bucket, UncertainValue.exact(0.0)) + discounted
        return result

    def npv_split_by(
        self,
        interest_rate: float,
        key: Callable[[CashFlowEntry], Any],
    ) -> Tuple[Dict[Any, float], Dict[Any, float]]:
        """Return `npv_by` with each bucket split into its costs and its credits, best-estimate slot only.

        Treemaps and Sankey ribbons cannot draw negative values, so a subject that both costs and earns (a PV system
        with an investment and a feed-in revenue) needs two magnitudes rather than one netted figure. Entries are split
        by sign before summing. Callers that need bands use `npv_by`.

        Args:
            interest_rate: Nominal discount rate, as for `npv`.
            key: Maps an entry to its bucket; anything hashable works. An exception it raises propagates unchanged.

        Returns:
            `(costs, credits)`, each bucket -> positive euros in first-appearance order; `costs[b] - credits[b]` is the
                best-estimate `npv_by` figure. A bucket with only costs is absent from `credits` and vice versa.
        """
        cost_buckets: Dict[Any, float] = {}
        credit_buckets: Dict[Any, float] = {}
        for entry in self.entries:
            discounted = entry.amount_in_euro.best_estimate * discount_factor(interest_rate, entry.year)
            bucket = key(entry)
            side = cost_buckets if discounted >= 0.0 else credit_buckets
            side[bucket] = side.get(bucket, 0.0) + abs(discounted)
        return cost_buckets, credit_buckets

    def nominal_annual_series(self, horizon_years: int) -> List[UncertainValue]:
        """Return the undiscounted euros per year 0..T (index = year), the liquidity view.

        The year-1 monthly figure is derived from it as annual / 12. Entries outside 0..T are ignored.

        Args:
            horizon_years: T; the list has T + 1 elements, index 0 being year 0.

        Returns:
            One band per year, exact zero for years without entries.
        """
        series = [UncertainValue.exact(0.0) for _ in range(horizon_years + 1)]
        for entry in self.entries:
            if 0 <= entry.year <= horizon_years:
                series[entry.year] = series[entry.year] + entry.amount_in_euro
        return series

    def subjects(self) -> List[str]:
        """Return all distinct subjects in first-appearance order.

        Breakdowns, stacked-bar exports and audit tables iterate this, so their row order stays stable across runs.
        """
        seen: Dict[str, None] = {}
        for entry in self.entries:
            seen.setdefault(entry.subject, None)
        return list(seen.keys())
