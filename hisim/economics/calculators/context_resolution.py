"""Context resolution: what a cost subject is priced with and whether it is bought.

A cost subject is one costed item on the timeline (a component instance or a measure). Per subject this module picks
each cost building block from a component override or the database entry, records its provenance, and decides the
installation context: a new investment, a kept existing asset, or a replacement of one, with the
replaced asset's sunk cost and anyway credit. `evaluator.build_timeline` calls `resolve_device` first and hands the
resulting `DeviceCosting` to the investment, maintenance and subsidy calculators, which only do arithmetic on it.

Years are relative to year 0. Ages are measured at the ageing reference year, the timeline's year 0: the price basis
year (the economic "today"), or a staged plan's own year 0; never the weather year. An asset whose register entry states
its age has that age instead: one that a later stage of a plan replaces is as old as it is in the year it is replaced.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import ClassVar, Dict, Mapping, Optional, Tuple

from hisim import log
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.escalation import EscalationRecords, escalate, escalation_factor, investment_escalation_rate
from hisim.economics.database import CostDatabase, CostDataError, DeviceEntry, ResolvedDeviceEntry
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister, InstallationYearOrigin, StageStart
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import AnywayBasisKinds
from hisim.economics.service_life import LifeOrigin, ServiceLife, ServiceLifeLookup
from hisim.economics.timeline import CashFlowEntry, CostCategory
from hisim.loadtypes import ComponentType


class ContextResolutionConstants:
    """The fallback service life for a replaced asset the database does not price.

    Used only when the register supplies the price through `ExistingAsset.replacement_cost_override_in_euro`; without
    that override `resolve_replaced_asset` raises instead of inventing a sunk cost.
    """

    #: Service life assumed for a replaced asset that is priced by an override but has no
    #: database entry to read a service life from; an engine default, recorded as such.
    FALLBACK_SERVICE_LIFE_IN_YEARS = EngineDefaults.FALLBACK_SERVICE_LIFE_IN_YEARS


class RegisterCostField(str, enum.Enum):
    """A euro amount the existing-asset register may state for a replaced asset; the value is the `ExistingAsset` field.

    A stated amount wins over the class's device row and is recorded as the register's statement (`record`).
    """

    #: The like-for-like price, the basis of the sunk cost and the anyway credit.
    REPLACEMENT_PRICE = "replacement_cost_override_in_euro"
    #: What removing the asset costs when it is replaced.
    REMOVAL_COST = "removal_cost_in_euro"

    @property
    def source_text(self) -> str:
        """Return the source a stated amount cites in words, e.g. "existing-asset register (removal_cost_in_euro)"."""
        return f"{RegisterStatement.SOURCE_TEXT} ({self.value})"

    def record(self, asset: ExistingAsset, value: UncertainValue) -> ParameterProvenance:
        """Return the CONFIG_OVERRIDE record of an amount the register states for one asset, in euro.

        Example: a gas heater entry stating a removal cost of 0 EUR becomes the record
        ``existing_assets.GAS_HEATER.removal_cost_in_euro`` = 0 EUR with the source text "existing-asset register
        (removal_cost_in_euro)". The register carries no source of its own, so its statement is the source.

        Args:
            asset: The register entry.
            value: The amount it states.

        Returns:
            The record, not yet interned.
        """
        return ParameterProvenance(
            parameter=f"existing_assets.{asset.asset_class.name}.{self.value}",
            value=value,
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            unit="EUR",
            source_text=self.source_text,
        )


class RegisterStatement:
    """The ledger records of what the existing-asset register states about an asset's age and size.

    The age dates a kept asset's first replacement and a replaced asset's remaining life, so its sunk cost and its
    anyway credit; the size prices a replaced asset like for like from its class's row. The register carries no
    source of its own, so each record states the register as its source in words; where the installation year is an assumption of the
    translator, the record's detail says which, and the mid-life default also cites the service life it halves.
    """

    #: The source text of every register statement recorded here.
    SOURCE_TEXT: ClassVar[str] = "existing-asset register"
    #: What a record says about an installation year, by where the year came from (`ExistingAsset.installation_year_origin`).
    YEAR_DETAILS: ClassVar[Mapping[Optional[InstallationYearOrigin], str]] = MappingProxyType({
        None: "the installation year the register states",
        InstallationYearOrigin.REQUEST: "the installation year the request states",
        InstallationYearOrigin.MID_LIFE_DEFAULT: (
            "assumed at mid-life: the price basis year less half the asset class's service life, never before the "
            "building's construction year, as the request states no year"
        ),
        InstallationYearOrigin.CONSTRUCTION_YEAR_DEFAULT: "assumed to be the building's construction year, as no year is stated",
        InstallationYearOrigin.STAGE: "the year the stage that bought it starts",
    })
    #: What a record says about the stated age of an asset that is replaced, and of one that is kept.
    REPLACED_AGE_DETAIL: ClassVar[str] = "the age, in the year it is replaced, of the unit then in the house, since it was installed or last renewed"
    KEPT_AGE_DETAIL: ClassVar[str] = "the age at the plan's year 0 of a subject an earlier stage of the plan bought"

    @staticmethod
    def age_record(asset: ExistingAsset) -> ParameterProvenance:
        """Return the record of the age a register asset is priced at: its stated age, else its installation year.

        Example: a boiler the request dates to 2008 becomes ``existing_assets.GAS_HEATER.installation_year`` = 2008,
        origin REQUEST, with the request pointer the register states for it; one dated by the mid-life default is
        CONFIG_OVERRIDE with the default named in `detail`, since the translator set it. An asset a staged plan states
        the age of is recorded with it as ``existing_assets.<class>.stated_age_in_years`` in years; an installation year
        has the unit `ParameterProvenance.CALENDAR_YEAR_UNIT`.

        Args:
            asset: The register entry.

        Returns:
            The record, not yet interned.
        """
        prefix = f"existing_assets.{asset.asset_class.name}"
        if asset.stated_age_in_years is not None:
            return ParameterProvenance(
                parameter=f"{prefix}.stated_age_in_years",
                value=float(asset.stated_age_in_years),
                origin=ParameterOrigin.CONFIG_OVERRIDE,
                detail=RegisterStatement.REPLACED_AGE_DETAIL if asset.replaced_by_asset_classes else RegisterStatement.KEPT_AGE_DETAIL,
                unit="a",
                source_text=RegisterStatement.SOURCE_TEXT,
            )
        origin = asset.installation_year_origin
        return ParameterProvenance(
            parameter=f"{prefix}.installation_year",
            value=float(asset.installation_year),
            origin=ParameterOrigin.REQUEST if origin is InstallationYearOrigin.REQUEST else ParameterOrigin.CONFIG_OVERRIDE,
            detail=RegisterStatement.YEAR_DETAILS[origin],
            unit=ParameterProvenance.CALENDAR_YEAR_UNIT,
            source_text=RegisterStatement.SOURCE_TEXT,
            request_pointer=asset.installation_year_request_pointer,
        )

    @staticmethod
    def size_record(asset: ExistingAsset) -> ParameterProvenance:
        """Return the record of a register asset's size, e.g. ``existing_assets.GAS_HEATER.size`` = 24 kW."""
        return ParameterProvenance(
            parameter=f"existing_assets.{asset.asset_class.name}.size",
            value=float(asset.size),
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            unit=asset.size_unit.value,
            source_text=RegisterStatement.SOURCE_TEXT,
        )

    @staticmethod
    def count_record(asset: ExistingAsset) -> ParameterProvenance:
        """Return the record of how many units a register asset is, e.g. ``existing_assets.CAR_BATTERY.count`` = 2."""
        return ParameterProvenance(
            parameter=f"existing_assets.{asset.asset_class.name}.count",
            value=float(asset.count),
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            unit="1",
            source_text=RegisterStatement.SOURCE_TEXT,
        )

    @staticmethod
    def service_life_record(asset: ExistingAsset, life_in_years: float) -> ParameterProvenance:
        """Return the record of a service life the register entry states, ``existing_assets.GAS_HEATER.stated_service_life_in_years`` = 25 a."""
        return ParameterProvenance(
            parameter=f"existing_assets.{asset.asset_class.name}.stated_service_life_in_years",
            value=float(life_in_years),
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            detail="the service life the replaced asset is written down over, stated for this asset instead of that of its asset class",
            unit="a",
            source_text=RegisterStatement.SOURCE_TEXT,
        )

    @staticmethod
    def age_record_ids(
        asset: ExistingAsset, database: CostDatabase, country: str, price_basis_year: int, ledger: ProvenanceLedger
    ) -> Tuple[int, ...]:
        """Record a register asset's age (`age_record`) and, for a mid-life year, the service life it halves.

        A part of the house that is replaced after year 0 of a plan has both a stated age and an installation year of its
        own, and both are recorded: the age is counted from that year or from the last renewal. One replaced in year 0
        has its installation year alone, which says its age.

        The translator dates an undated asset with `ServiceLifeLookup.of_asset_class` at the price basis year; the same
        lookup here records the class's row, or the engine's fallback life, so the year cites what it was derived
        from.

        Args:
            asset: The register entry, kept or replaced.
            database: The cost database the run is priced with.
            country: The country of the device file.
            price_basis_year: The year the class's row must be valid at.
            ledger: The evaluation's ledger.

        Returns:
            The id of the stated age, if there is one, then that of the installation year, unless the plan bought the
            asset, followed by the service life's ids for a mid-life year.

        Raises:
            CostDataError: If a mid-life year's class has rows in the country but none valid at the price basis year.
        """
        record_ids: Tuple[int, ...] = (ledger.record(RegisterStatement.age_record(asset)),)
        if asset.stated_age_in_years is not None and asset.installation_year_origin is not InstallationYearOrigin.STAGE:
            dated = replace(asset, stated_age_in_years=None)
            return record_ids + RegisterStatement.age_record_ids(dated, database, country, price_basis_year, ledger)
        if asset.stated_age_in_years is None and asset.installation_year_origin is InstallationYearOrigin.MID_LIFE_DEFAULT:
            record_ids += ServiceLifeLookup.of_asset_class(database, asset.asset_class, price_basis_year, country, ledger).provenance_ids
        return record_ids


class CostingInput(str, enum.Enum):
    """One input of a subject's costing whose ledger records a cash-flow entry may cite (cost provenance spec D19).

    `resolve_device` records each input once and keeps its ids under its member (`DeviceCosting.input_ids`); a
    calculator asks for the inputs its formula uses (`DeviceCosting.ids_of`), so an entry cites only those. Example:
    a heat pump's INVESTMENT entry cites `PRICE` (the row's `specific_investment`, the size, the count and the scaling
    exponent) and `INSTALLATION`; it does not cite `MAINTENANCE_RATE` or `SERVICE_LIFE`, which its amount does not use.
    """

    #: The device price: the row's specific investment with the size, the count and the scaling exponent it is priced
    #: on, or the investment override with the count it is multiplied by.
    PRICE = "price"
    #: The fixed installation cost of the row, or its override.
    INSTALLATION = "installation"
    #: The planning cost of the row.
    PLANNING = "planning"
    #: The maintenance rate of the row, or its override.
    MAINTENANCE_RATE = "maintenance_rate"
    #: The fixed operation cost of the row, or its override, with the count it is multiplied by.
    FIXED_OPERATION = "fixed_operation"
    #: The service life the subject is renewed on (`ServiceLifeLookup.of_subject`).
    SERVICE_LIFE = "service_life"
    #: The stated price of the whole year-0 purchase (`purchase_cost_override_in_euro`).
    PURCHASE_QUOTE = "purchase_quote"
    #: The share of the year-0 purchase paid beside another subject's (`ComponentCostFacts.purchase_share`).
    PURCHASE_SHARE = "purchase_share"
    #: The age of a kept existing asset, which dates its first replacement.
    KEPT_ASSET_AGE = "kept_asset_age"
    #: The removal cost of the asset the subject replaces: the register's statement or the replaced asset's row.
    REMOVAL = "removal"
    #: The embodied CO2 per installation: the row's `embodied_co2` with the size and count, or the override.
    EMBODIED_CO2 = "embodied_co2"
    #: The VAT rate: the row's, or the engine's for a subject without a row.
    VAT_RATE = "vat_rate"
    #: The energy-related cost share and the anyway threshold, which decide a replacement's anyway credit.
    ANYWAY_RULE = "anyway_rule"


@dataclass(frozen=True)
class DeviceCosting:
    """The resolved year-0 cost building blocks of one subject, per slot.

    Euro amounts are bands (`UncertainValue`, one value per uncertainty slot) at price-basis-year prices,
    cost-positive, already sized and multiplied by `facts.count`. It is what `investment.py`, `maintenance.py` and
    `subsidy_application.py` compute from, and its `input_ids` let `explain` trace a euro back to its data file.

    Units: `device_cost`, `installation_cost`, `planning_cost` and `removal_cost_of_replaced` are euro bands;
    `maintenance_rate` is a share of gross investment per year; `fixed_operation_cost` is euro per year;
    `service_life_years` is years; `embodied_co2_kg` is kilograms for the whole installation; `vat_rate` is a fraction;
    `energy_related_cost_share` is the coupled-cost share (1.0 = fully energy-related). `first_replacement_year` is
    years from year 0, already shortened by a kept asset's age.

    `input_ids` holds the ledger ids of each input (`CostingInput`) the subject was resolved with; an input the subject
    does not have (no planning row, nothing replaced) has none. Every entry built from the costing cites the ids of
    exactly the inputs its formula uses (`ids_of` and the formulas below), not the whole row.
    """

    subject: str
    facts: ComponentCostFacts
    entry: Optional[DeviceEntry]
    device_cost: UncertainValue
    installation_cost: UncertainValue
    planning_cost: UncertainValue
    removal_cost_of_replaced: UncertainValue
    maintenance_rate: UncertainValue
    fixed_operation_cost: UncertainValue
    service_life_years: float
    embodied_co2_kg: float
    vat_rate: float
    input_ids: Mapping[CostingInput, Tuple[int, ...]]
    is_new_investment: bool  # charged at year 0 in this installation context
    first_replacement_year: int  # relative year of the first replacement
    # Coupled-cost share and anyway threshold, resolved from the device entry:
    energy_related_cost_share: UncertainValue
    anyway_threshold_years: float
    replaced_asset: Optional[ExistingAsset] = None
    #: The whole year-0 purchase as the facts state it (`purchase_cost_override_in_euro`, a
    #: reader's quote), or None when the purchase is priced from its building blocks. It replaces
    #: device, installation, planning and removal *of this purchase only*: replacements, the
    #: residual of a replacement and the maintenance base stay `gross_investment`.
    purchase_override: Optional[UncertainValue] = None
    #: The inputs of the year-0 investment, device plus installation.
    INVESTMENT_INPUTS: ClassVar[Tuple[CostingInput, ...]] = (CostingInput.PRICE, CostingInput.INSTALLATION)
    #: The inputs of `gross_investment`: device, installation and planning.
    GROSS_INVESTMENT_INPUTS: ClassVar[Tuple[CostingInput, ...]] = (*INVESTMENT_INPUTS, CostingInput.PLANNING)
    #: The inputs of a stated purchase price split in the proportions of the three year-0 blocks (`purchase_blocks`).
    QUOTED_PURCHASE_INPUTS: ClassVar[Tuple[CostingInput, ...]] = (
        CostingInput.PURCHASE_QUOTE, *GROSS_INVESTMENT_INPUTS, CostingInput.REMOVAL,
    )
    #: The inputs that date the replacements and the part of the last unit left at the horizon.
    DATING_INPUTS: ClassVar[Tuple[CostingInput, ...]] = (CostingInput.SERVICE_LIFE, CostingInput.KEPT_ASSET_AGE)

    def ids_of(self, *inputs: CostingInput) -> Tuple[int, ...]:
        """Return the ledger ids of the given inputs, each once, ascending; an input the subject lacks adds none.

        Example: ``costing.ids_of(CostingInput.MAINTENANCE_RATE, *DeviceCosting.GROSS_INVESTMENT_INPUTS)`` are the
        records a maintenance entry cites: the rate and the gross investment it is a share of.

        Args:
            inputs: The inputs a formula uses.

        Returns:
            The ids of their records.
        """
        return ProvenanceLedger.union_of_ids(self.input_ids.get(costing_input, ()) for costing_input in inputs)

    def purchase_ids_by_category(self) -> Dict[CostCategory, Tuple[int, ...]]:
        """Return the ids each of the three year-0 blocks of `purchase_blocks` is computed from, by its category.

        Without a stated purchase price the investment cites device and installation, planning its row field, both the
        share of the price where only one is paid, and removal the replaced asset's record. A stated price is split in the proportions of all three blocks, so each
        part cites the quote and every block.

        Returns:
            INVESTMENT, PLANNING and REMOVAL, each mapped to the ids its amount uses.
        """
        if self.purchase_override is not None:
            quoted = self.ids_of(*self.QUOTED_PURCHASE_INPUTS)
            return {CostCategory.INVESTMENT: quoted, CostCategory.PLANNING: quoted, CostCategory.REMOVAL: quoted}
        return {
            CostCategory.INVESTMENT: self.ids_of(*self.INVESTMENT_INPUTS, CostingInput.PURCHASE_SHARE),
            CostCategory.PLANNING: self.ids_of(CostingInput.PLANNING, CostingInput.PURCHASE_SHARE),
            CostCategory.REMOVAL: self.ids_of(CostingInput.REMOVAL),
        }

    @property
    def gross_investment_ids(self) -> Tuple[int, ...]:
        """The ids `gross_investment` is computed from: device, installation and planning."""
        return self.ids_of(*self.GROSS_INVESTMENT_INPUTS)

    @property
    def purchased_gross_ids(self) -> Tuple[int, ...]:
        """The ids `purchased_gross` is computed from: the gross investment's and the share paid, or with a stated price the quote's split."""
        if self.purchase_override is None:
            return self.ids_of(*self.GROSS_INVESTMENT_INPUTS, CostingInput.PURCHASE_SHARE)
        return self.ids_of(*self.QUOTED_PURCHASE_INPUTS)

    def purchase_blocks(self) -> Tuple[UncertainValue, UncertainValue, UncertainValue]:
        """Return the year-0 purchase as `(investment, planning, removal)`, the three year-0 categories.

        Without a stated purchase price these are the building blocks themselves, the first two times the share paid
        beside another subject's purchase (`ComponentCostFacts.purchase_share`, 1.0 for most). A stated price (a reader's quote)
        covers the whole job, so it is split in the proportions of the database's best-estimate blocks; a scheme
        funding planning alone still sees a planning share. When the database's blocks sum to zero, the whole quote is
        investment.

        Returns:
            The investment (device plus installation), planning and removal bands of the purchase.
        """
        investment = self.device_cost + self.installation_cost
        if self.purchase_override is None:
            if self.facts.purchase_share == 1.0:
                return investment, self.planning_cost, self.removal_cost_of_replaced
            return investment.scale(self.facts.purchase_share), self.planning_cost.scale(self.facts.purchase_share), self.removal_cost_of_replaced
        total = (
            investment.best_estimate
            + self.planning_cost.best_estimate
            + self.removal_cost_of_replaced.best_estimate
        )
        if total <= 0.0:
            zero = UncertainValue.exact(0.0)
            return self.purchase_override, zero, zero
        return (
            self.purchase_override.scale(investment.best_estimate / total),
            self.purchase_override.scale(self.planning_cost.best_estimate / total),
            self.purchase_override.scale(self.removal_cost_of_replaced.best_estimate / total),
        )

    @property
    def purchased_gross(self) -> UncertainValue:
        """The gross investment of the year-0 purchase: investment plus planning, removal excluded.

        Equals `gross_investment` times the share paid without a stated purchase price, else the quote less its removal share. The year-0
        purchase is written down from it, and a coupled-cost anyway credit is a share of it.
        """
        if self.purchase_override is None and self.facts.purchase_share == 1.0:
            return self.gross_investment
        investment, planning, _removal = self.purchase_blocks()
        return investment + planning

    @property
    def gross_investment(self) -> UncertainValue:
        """I_gross = device + installation + planning.

        Replacements re-purchase it escalated, the residual value writes it down straight-line (rule 3),
        and maintenance is a rate of it (rule 4). The removal cost of a replaced asset is not part of it; it is a
        one-off charge.
        """
        return self.device_cost + self.installation_cost + self.planning_cost


@dataclass
class ReplacedAssetOutcome:
    """The consequences of replacing an existing asset, for one subject.

    `sunk_cost` is the replaced asset's written-off residual book value; it is reported but kept out of decision KPIs.
    `credit_entry` is the ANYWAY_COST_CREDIT timeline entry, present only when a credit is due; the anyway credit is
    the avoided cost of a replacement that would have been paid anyway. `credit_amount` is that credit as a positive
    figure, which feeds the modernization-levy basis. For a later stage of a plan it is at the price level of the year
    the plan would have paid it in; the entry is dated and priced as if the stage started in year 0. All stored amounts
    are cost-positive euro bands; only the entry itself is negative.
    """

    sunk_cost: UncertainValue
    #: The ledger ids the sunk cost is computed from: the replaced asset's price and size (or the register's price),
    #: its service life (or the fallback life) and its age. Empty without a ledger.
    sunk_cost_provenance_ids: Tuple[int, ...] = ()
    credit_entry: Optional[CashFlowEntry] = None
    credit_amount: UncertainValue = UncertainValue.exact(0.0)
    #: The anyway (Sowieso) share the credit was computed at, for the audit trail and captions.
    #: 1.0, a like-for-like replacement, when the register declares none.
    anyway_share: float = 1.0
    #: The cost the share was applied to, in nominal euro of the credit year, best-estimate slot:
    #: the escalated like-for-like replacement price, or on the coupled-cost branch the non-energy
    #: share of the new measure. `share x this = credit`, which the report shows. 0.0 when no
    #: credit is due.
    credit_basis_in_euro: float = 0.0
    #: Which of the two quantities that basis is, from `results.AnywayBasisKinds`, so the caption
    #: does not have to re-derive it.
    credit_basis_kind: str = AnywayBasisKinds.LIKE_FOR_LIKE


@dataclass(frozen=True)
class InstallationVerdict:
    """Whether one asset class is bought, kept or replacing something, decided before any price.

    A replacement is a new investment naming the register entry it replaces; a kept asset is no investment and names
    the register entry it is; otherwise the subject is a new investment of nothing registered (GREENFIELD, or
    BROWNFIELD without a match) or, under STATUS_QUO, no investment.

    Attributes:
        is_new_investment: Whether the subject is charged at year 0.
        replaced_asset: The register entry the subject replaces, if any.
        kept_asset: The register entry the subject is, if it is a kept existing asset.

    Raises:
        ValueError: On a replacement that is not an investment, a kept asset that is an investment, or both a
            replacement and kept.
    """

    is_new_investment: bool
    replaced_asset: Optional[ExistingAsset] = None
    kept_asset: Optional[ExistingAsset] = None

    def __post_init__(self) -> None:
        """Refuse the combinations `installation_verdict` never produces."""
        if self.replaced_asset is not None and self.kept_asset is not None:
            raise ValueError("an installation verdict is a replacement or a kept asset, never both")
        if self.replaced_asset is not None and not self.is_new_investment:
            raise ValueError("a replacement is a new investment; a verdict that is not one replaces nothing")
        if self.kept_asset is not None and self.is_new_investment:
            raise ValueError("a kept existing asset is not a new investment")


def installation_verdict(
    asset_class: ComponentType,
    context: InstallationContext,
    register: Optional[ExistingAssetRegister],
    subject: Optional[str] = None,
    own_register_entry: bool = False,
) -> InstallationVerdict:
    """Decide the installation context of one asset class without touching prices or the ledger.

    Under BROWNFIELD the replacement check runs first, so new windows replacing old windows count as an investment, not
    as kept. Under STATUS_QUO nothing is a new investment and nothing is replaced; a matching entry is a kept asset
    ageing toward its like-for-like replacement. The evaluator uses this before pricing to learn which asset classes an
    evaluation installs (the subsidy conditions' `package.*` fields).

    The register is asked by name first: a subject with entries bound to it (`ExistingAsset.subject`) sees only those,
    and no other subject sees them. Any other subject is answered by its asset class from the entries bound to nobody,
    as in the register of a house, except one with `own_register_entry`, which is then bought. Example: with an entry
    bound to "facade_north", "facade_south" of the same class is a new investment.

    Args:
        asset_class: The subject's asset class.
        context: The perspective's installation context.
        register: The existing-asset register, or None for a greenfield run.
        subject: The subject asked about; compared with the names entries are bound to.
        own_register_entry: The subject's `ComponentCostFacts.own_register_entry`.

    Returns:
        The verdict.

    Raises:
        ValueError: When more than one register entry is declared replaced by `asset_class`.
    """
    replaced_asset: Optional[ExistingAsset] = None
    kept_asset: Optional[ExistingAsset] = None
    is_new_investment = True
    if register is not None:
        visible = [asset for asset in register.assets if asset.subject is not None and asset.subject == subject]
        if not visible and not own_register_entry:
            visible = [asset for asset in register.assets if asset.subject is None]
        register = ExistingAssetRegister(assets=visible)
    if context == InstallationContext.BROWNFIELD and register is not None:
        replaced = [asset for asset in register.assets if asset_class in asset.replaced_by_asset_classes]
        if len(replaced) > 1:
            raise ValueError(
                f"{len(replaced)} register entries are replaced by {asset_class.value!r}: "
                + " and ".join(
                    f"{asset.asset_class.value!r} ({asset.size:g} {asset.size_unit.value}, installed "
                    f"{asset.installation_year})"
                    for asset in replaced
                )
                + "; one subject replaces one asset, so the register must name one."
            )
        replaced_asset = replaced[0] if replaced else None
    if context in (InstallationContext.BROWNFIELD, InstallationContext.STATUS_QUO) and register is not None:
        if replaced_asset is None:
            kept_asset = register.find(asset_class)
            if kept_asset is not None:
                is_new_investment = False
    if context == InstallationContext.STATUS_QUO:
        is_new_investment = False
    return InstallationVerdict(
        is_new_investment=is_new_investment, replaced_asset=replaced_asset, kept_asset=kept_asset
    )


def _age(asset: ExistingAsset, ageing_reference_year: int) -> int:
    """Return the age a kept or replaced register asset is priced at.

    The age the register states (`ExistingAsset.stated_age_in_years`, set by the staged evaluator) if there is one, else
    the floored age at the timeline's year 0 (`ExistingAsset.age_in_years`).
    """
    if asset.stated_age_in_years is not None:
        return asset.stated_age_in_years
    return asset.age_in_years(ageing_reference_year)


def resolve_device(
    subject: str,
    facts: ComponentCostFacts,
    context: InstallationContext,
    existing_assets: Optional[ExistingAssetRegister],
    ledger: ProvenanceLedger,
    database: CostDatabase,
    parameters: EconomicParameters,
    price_basis_year: int,
    ageing_reference_year: int,
) -> DeviceCosting:
    """Resolve one subject's cost building blocks and its installation context.

    For each building block (investment, installation, planning, maintenance rate, fixed operation cost, service life,
    embodied CO2) a component override wins over the country's device entry for the price basis year, and the winner is
    recorded in the provenance ledger. A replacement also records the removal cost of the asset it replaces. The
    installation context comes from `installation_verdict`: a new investment, a replacement of a registered asset, or a
    kept asset that costs nothing at year 0 and is first replaced at its remaining life. An unregistered class under
    STATUS_QUO gets its full service life as first replacement year.

    Args:
        subject: Timeline subject name (component instance or measure).
        facts: What the component declared: asset class, size, count, optional per-field overrides. No prices.
        context: The perspective's installation context.
        existing_assets: Register of what is already installed; None for a greenfield run.
        ledger: Provenance ledger; every priced field resolved here is recorded in it.
        database: Loaded cost database.
        parameters: Economic parameters; supply the country and the default `anyway_threshold_years`.
        price_basis_year: The economic "today" the device entries are looked up for, not the weather year.
        ageing_reference_year: Calendar year of the timeline's year 0, at which a kept asset's age is measured; the
            price basis year except for a staged plan (`StagedEvaluator.plan_year_zero`).

    Returns:
        A `DeviceCosting` with every block banded and sized, the installation verdict (`is_new_investment`,
            `first_replacement_year`, `replaced_asset`) and the ledger ids of each input (`DeviceCosting.input_ids`).

    Raises:
        CostDataError: If no device entry exists for the asset class, country and year and the component does not
            override both the investment cost and the lifetime, or if the subject replaces a registered asset whose
            removal cost neither the register nor a device row states (`resolve_removal_cost`).
    """
    year = price_basis_year
    entry: Optional[DeviceEntry] = None
    input_ids: Dict[CostingInput, Tuple[int, ...]] = {}
    # The entry is resolved with the provenance of every field this subject is priced from. Fields
    # an override supersedes are not requested; the override's own record replaces them.
    priced_fields = [
        field_name
        for field_name, is_overridden in (
            ("specific_investment", facts.investment_cost_override_in_euro is not None),
            ("fixed_installation_cost_in_euro", facts.installation_cost_override_in_euro is not None),
            ("planning_cost_in_euro", False),
            ("maintenance_rate_per_year", facts.maintenance_rate_override is not None),
            ("fixed_operation_cost_in_euro_per_year", facts.fixed_operation_cost_override_in_euro_per_year is not None),
            (
                "service_life_in_years",
                facts.lifetime_override_in_years is not None or facts.lifetime_of_asset_class is not None,
            ),
            ("embodied_co2_value", facts.embodied_co2_override_in_kg is not None),
        )
        if not is_overridden
    ]
    resolved: Optional[ResolvedDeviceEntry] = None
    try:
        resolved = database.resolve_device_entry(
            facts.asset_class, year, parameters.country, ledger, priced_fields
        )
        entry = resolved.entry
    except CostDataError:
        if facts.investment_cost_override_in_euro is None or facts.lifetime_override_in_years is None:
            raise

    def override_record(field_name: str, value) -> Tuple[int]:
        return (ledger.record(facts.override_record(subject, field_name, value)),)

    # The size and, where it says something, the count that amounts are multiplied with; their origin is the builder's.
    size_ids = tuple(ledger.record(record) for record in facts.size_records(subject))
    count_ids = size_ids[1:]
    if facts.investment_cost_override_in_euro is not None:
        device_cost = facts.investment_cost_override_in_euro.scale(float(facts.count))
        input_ids[CostingInput.PRICE] = (*override_record("investment_cost_override_in_euro", device_cost), *size_ids)
    else:
        assert resolved is not None
        device_cost = resolved.entry.investment_for_size(facts.size).scale(float(facts.count))
        input_ids[CostingInput.PRICE] = (resolved.provenance_id("specific_investment"), *size_ids)
        if resolved.entry.per_unit is not None and resolved.entry.scaling_exponent is not None:
            # The price grows with the size to this power instead of linearly.
            input_ids[CostingInput.PRICE] += (database.provenance_for_device(resolved.entry, ledger, "scaling_exponent"),)
    if facts.installation_cost_override_in_euro is not None:
        installation_cost = facts.installation_cost_override_in_euro
        input_ids[CostingInput.INSTALLATION] = override_record("installation_cost_override_in_euro", installation_cost)
    elif resolved is not None:
        installation_cost = resolved.entry.fixed_installation_cost_in_euro
        input_ids[CostingInput.INSTALLATION] = (resolved.provenance_id("fixed_installation_cost_in_euro"),)
    else:
        installation_cost = UncertainValue.exact(0.0)
    planning_cost = UncertainValue.exact(0.0)
    if resolved is not None:
        planning_cost = resolved.entry.planning_cost_in_euro
        input_ids[CostingInput.PLANNING] = (resolved.provenance_id("planning_cost_in_euro"),)
    if facts.maintenance_rate_override is not None:
        maintenance_rate = facts.maintenance_rate_override
        input_ids[CostingInput.MAINTENANCE_RATE] = override_record("maintenance_rate_override", maintenance_rate)
    elif resolved is not None:
        maintenance_rate = resolved.entry.maintenance_rate_per_year
        input_ids[CostingInput.MAINTENANCE_RATE] = (resolved.provenance_id("maintenance_rate_per_year"),)
    else:
        maintenance_rate = UncertainValue.exact(0.0)
    if facts.fixed_operation_cost_override_in_euro_per_year is not None:
        fixed_operation = facts.fixed_operation_cost_override_in_euro_per_year.scale(float(facts.count))
        input_ids[CostingInput.FIXED_OPERATION] = (
            *override_record("fixed_operation_cost_override_in_euro_per_year", fixed_operation), *count_ids,
        )
    elif resolved is not None:
        fixed_operation = resolved.entry.fixed_operation_cost_in_euro_per_year.scale(float(facts.count))
        input_ids[CostingInput.FIXED_OPERATION] = (resolved.provenance_id("fixed_operation_cost_in_euro_per_year"), *count_ids)
    else:
        fixed_operation = UncertainValue.exact(0.0)
    # An override wins; a part of another subject's system is renewed on that class's life.
    life = ServiceLifeLookup.of_subject(database, subject, facts, year, parameters.country, ledger)
    service_life = life.years
    input_ids[CostingInput.SERVICE_LIFE] = life.provenance_ids
    purchase_override = facts.purchase_cost_override_in_euro
    if purchase_override is not None:
        input_ids[CostingInput.PURCHASE_QUOTE] = override_record("purchase_cost_override_in_euro", purchase_override)
    share_record = facts.purchase_share_record(subject)
    if share_record is not None:
        input_ids[CostingInput.PURCHASE_SHARE] = (ledger.record(share_record),)
    if facts.embodied_co2_override_in_kg is not None:
        embodied_co2 = facts.embodied_co2_override_in_kg
        input_ids[CostingInput.EMBODIED_CO2] = override_record("embodied_co2_override_in_kg", embodied_co2)
    elif resolved is not None:
        embodied_co2 = resolved.entry.embodied_co2_for_size(facts.size) * facts.count
        input_ids[CostingInput.EMBODIED_CO2] = (resolved.provenance_id("embodied_co2_value"), *size_ids)
    else:
        embodied_co2 = 0.0

    # Installation context: matched-kept vs new measure vs replacement (§4.1), decided by
    # `installation_verdict`; only the replacement schedule of a kept asset is computed here.
    register = existing_assets
    verdict = installation_verdict(facts.asset_class, context, register, subject, facts.own_register_entry)
    is_new_investment = verdict.is_new_investment
    replaced_asset = verdict.replaced_asset
    first_replacement_year = int(round(service_life))
    if verdict.kept_asset is not None:
        # Kept asset: no investment; first replacement at service_life - current_age. Ages are
        # measured at the timeline's year 0 (the price basis year, or a staged plan's own year 0),
        # never at the weather year.
        age = _age(verdict.kept_asset, ageing_reference_year)
        first_replacement_year = max(1, int(round(service_life - age)))
        input_ids[CostingInput.KEPT_ASSET_AGE] = RegisterStatement.age_record_ids(verdict.kept_asset, database, parameters.country, year, ledger)
    if context == InstallationContext.STATUS_QUO and register is None:
        log.warning(
            f"STATUS_QUO without an existing-asset register: treating {subject} "
            "as an existing asset of age 0."
        )
    if context == InstallationContext.STATUS_QUO and register is not None and verdict.kept_asset is None:
        first_replacement_year = int(round(service_life))

    removal_cost = UncertainValue.exact(0.0)
    energy_related_cost_share = UncertainValue.exact(EngineDefaults.ROWLESS_ENERGY_RELATED_COST_SHARE)
    anyway_threshold_years = parameters.anyway_threshold_years
    if is_new_investment and replaced_asset is not None:
        # Disposal of the replaced device type (§3.5 removal_cost), from the replaced asset's own row.
        removal_cost, input_ids[CostingInput.REMOVAL] = resolve_removal_cost(replaced_asset, database, parameters.country, year, ledger)
        input_ids[CostingInput.ANYWAY_RULE] = _anyway_rule_record_ids(entry, database, parameters, ledger)
        if entry is not None:
            energy_related_cost_share = entry.energy_related_cost_share
            if entry.anyway_threshold_years_override is not None:
                anyway_threshold_years = entry.anyway_threshold_years_override
    vat_rate = EngineDefaults.ROWLESS_VAT_RATE
    if is_new_investment:
        if entry is not None:
            vat_rate = entry.vat_rate
            input_ids[CostingInput.VAT_RATE] = (database.provenance_for_device(entry, ledger, "vat_rate"),)
        else:
            input_ids[CostingInput.VAT_RATE] = (ledger.record(EngineDefaults.default_record(EngineParameter.ROWLESS_VAT_RATE)),)

    return DeviceCosting(
        subject=subject,
        facts=facts,
        entry=entry,
        device_cost=device_cost,
        installation_cost=installation_cost,
        planning_cost=planning_cost,
        removal_cost_of_replaced=removal_cost,
        maintenance_rate=maintenance_rate,
        fixed_operation_cost=fixed_operation,
        service_life_years=service_life,
        embodied_co2_kg=embodied_co2,
        vat_rate=vat_rate,
        input_ids=MappingProxyType(input_ids),
        is_new_investment=is_new_investment,
        first_replacement_year=first_replacement_year,
        energy_related_cost_share=energy_related_cost_share,
        anyway_threshold_years=anyway_threshold_years,
        replaced_asset=replaced_asset,
        purchase_override=purchase_override,
    )


def _anyway_rule_record_ids(
    entry: Optional[DeviceEntry], database: CostDatabase, parameters: EconomicParameters, ledger: ProvenanceLedger
) -> Tuple[int, int]:
    """Record the energy-related cost share and the anyway threshold a replacement's credit is decided by.

    Both come from the subject's device row: the share always, the threshold when the row overrides it; otherwise
    the threshold is the run's `anyway_threshold_years` (an engine default or the caller's value). A subject without
    a row is fully energy-related, an engine default.

    Returns:
        The ids of the share's and the threshold's records.
    """
    if entry is None:
        share_id = ledger.record(EngineDefaults.default_record(EngineParameter.ROWLESS_ENERGY_RELATED_COST_SHARE))
    else:
        share_id = database.provenance_for_device(entry, ledger, "energy_related_cost_share")
    if entry is not None and entry.anyway_threshold_years_override is not None:
        return share_id, database.provenance_for_device(entry, ledger, "anyway_threshold_years_override")
    return share_id, EngineDefaults.record(ledger, parameters, EngineParameter.ANYWAY_THRESHOLD)


def resolve_removal_cost(
    replaced_asset: ExistingAsset, database: CostDatabase, country: str, price_basis_year: int, ledger: ProvenanceLedger
) -> Tuple[UncertainValue, Tuple[int, ...]]:
    """Return the removal cost of a replaced asset and the ledger id of its record.

    The removal cost is what disposing of the old asset costs when it is replaced. The register's
    `ExistingAsset.removal_cost_in_euro` wins when stated; otherwise it is `removal_cost_in_euro` of the replaced
    asset's own device row, not the new subject's. A stated 0, in the register or the row, is a value and is recorded
    as such. A class without a row whose register entry states none fails, since a removal cost of 0 would be
    invented (spec D6).

    Example: a heat pump replacing a registered gas boiler in DE at 2026 reads ``devices_DE.GAS_HEATER@2026`` and
    returns 0 EUR with the id of the record ``devices_DE.GAS_HEATER@2026.removal_cost_in_euro``; a register entry
    stating 300 EUR returns 300 EUR with the id of ``existing_assets.GAS_HEATER.removal_cost_in_euro``.

    Args:
        replaced_asset: The register entry the subject replaces.
        database: Loaded cost database.
        country: Country code of the device file.
        price_basis_year: The year the row must be valid at.
        ledger: The evaluation's provenance ledger; one record is added.

    Returns:
        The removal cost band in euro and the one-element tuple of its record's id.

    Raises:
        CostDataError: If the register states no removal cost and the country has no row for the asset's class valid
            at the price basis year; the message names the class, the country and the year.
    """
    stated = replaced_asset.removal_cost_in_euro
    if stated is not None:
        return stated, (ledger.record(RegisterCostField.REMOVAL_COST.record(replaced_asset, stated)),)
    try:
        resolved = database.resolve_device_entry(
            replaced_asset.asset_class, price_basis_year, country, ledger, ["removal_cost_in_euro"]
        )
    except CostDataError as err:
        raise CostDataError(
            f"The removal cost of the replaced {replaced_asset.asset_class.value!r} ({replaced_asset.asset_class.name}) "
            f"cannot be established: the cost database has no row for it in {country} valid at price basis year "
            f"{price_basis_year}, and its register entry states no removal_cost_in_euro. Add a device row for it or "
            "state removal_cost_in_euro on the register entry (an entry without a row also needs "
            f"replacement_cost_override_in_euro for its sunk cost). Underlying lookup: {err}"
        ) from err
    return resolved.entry.removal_cost_in_euro, (resolved.provenance_id("removal_cost_in_euro"),)


def _life_instead_of_the_class(
    replaced: ExistingAsset, database: CostDatabase, parameters: EconomicParameters, price_basis_year: int, ledger: Optional[ProvenanceLedger]
) -> Optional[ServiceLife]:
    """Return the service life a replaced asset is written down over instead of that of its own class, or None for its class's.

    The life its register entry states comes first, then the row of the class the entry names. Example: a boiler stated to
    live 25 years is written down over 25 and cites the register; a controller that is part of a battery is written down
    over the battery row's life and cites that row.

    Raises:
        CostDataError: If the named class has rows in the country but none valid at the price basis year.
    """
    stated = replaced.stated_service_life_in_years
    if stated is not None:
        ids = () if ledger is None else (ledger.record(RegisterStatement.service_life_record(replaced, stated)),)
        return ServiceLife(stated, LifeOrigin.REQUEST, ids)
    if replaced.lifetime_of_asset_class is not None:
        return ServiceLifeLookup.of_asset_class(database, replaced.lifetime_of_asset_class, price_basis_year, parameters.country, ledger)
    return None


def _replaced_asset_price_and_life(
    replaced: ExistingAsset,
    database: CostDatabase,
    parameters: EconomicParameters,
    price_basis_year: int,
    ledger: Optional[ProvenanceLedger],
) -> Tuple[UncertainValue, float, Tuple[int, ...]]:
    """Return the replaced asset's like-for-like price, its service life and the ledger ids of both.

    The price is the register's `replacement_cost_override_in_euro` when it states one (recorded as CONFIG_OVERRIDE
    citing the register), else the class's row priced at the asset's size, times its count, which then
    cites both. Without a row the register's price is used.

    The life is the first of these that is there: the one the entry states (`ExistingAsset.stated_service_life_in_years`),
    that of the class the entry names (`ExistingAsset.lifetime_of_asset_class`), that of the asset's own class, the engine's
    fallback, which cites its ENGINE_DEFAULT record. In a plan the entry of an old part states what the part's cost facts
    do (`staged_standing_units.StandingUnits.leaving`), so a part is written down over the life it was renewed on. A plan of one
    stage does not know the old part's cost facts; there the register states a life that is not the class's.

    Without a ledger (arithmetic-only tests) nothing is recorded and the ids are empty.

    Raises:
        CostDataError: When the class has no row and the register states no price.
    """
    override = replaced.replacement_cost_override_in_euro
    own_life = _life_instead_of_the_class(replaced, database, parameters, price_basis_year, ledger)
    fields = [name for name, known in (("specific_investment", override), ("service_life_in_years", own_life)) if known is None]
    try:
        if ledger is None:
            old_entry = database.get_device_entry(replaced.asset_class, price_basis_year, parameters.country)
            record_ids: Tuple[int, ...] = ()
        else:
            resolved = database.resolve_device_entry(replaced.asset_class, price_basis_year, parameters.country, ledger, fields)
            old_entry, record_ids = resolved.entry, resolved.provenance_ids
            if override is None:
                record_ids += (ledger.record(RegisterStatement.size_record(replaced)),)
                if replaced.count != 1:
                    record_ids += (ledger.record(RegisterStatement.count_record(replaced)),)
                if old_entry.per_unit is not None and old_entry.scaling_exponent is not None:
                    record_ids += (database.provenance_for_device(old_entry, ledger, "scaling_exponent"),)
        like_for_like = override if override is not None else old_entry.investment_for_size(replaced.size).scale(float(replaced.count))
        old_life = own_life.years if own_life is not None else old_entry.service_life_in_years
    except CostDataError as err:
        if override is None:
            # No entry and no declared price: the sunk cost and the anyway threshold would both be
            # invented, so refuse.
            raise CostDataError(
                f"Registered existing asset {replaced.asset_class.value} has no cost database "
                f"entry for {parameters.country} at price basis year {price_basis_year} and no "
                "replacement_cost_override_in_euro: its sunk cost and anyway-cost credit cannot "
                f"be established. Underlying lookup: {err}"
            ) from err
        like_for_like = override
        old_life = own_life.years if own_life is not None else ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS
        record_ids = ()
        if ledger is not None and own_life is None:
            record_ids = (EngineDefaults.record(ledger, parameters, EngineParameter.FALLBACK_SERVICE_LIFE),)
    record_ids += own_life.provenance_ids if own_life is not None else ()
    if override is not None and ledger is not None:
        record_ids = (ledger.record(RegisterCostField.REPLACEMENT_PRICE.record(replaced, override)),) + record_ids
    return like_for_like, old_life, record_ids


def resolve_replaced_asset(
    costing: DeviceCosting,
    gross: UncertainValue,
    database: CostDatabase,
    parameters: EconomicParameters,
    price_basis_year: int,
    ageing_reference_year: int,
    ledger: Optional[ProvenanceLedger] = None,
    stage_start: StageStart = StageStart(),
) -> ReplacedAssetOutcome:
    """Compute the sunk cost and the anyway credit for the asset a measure replaces.

    Called only for measures charged at year 0 that replace a registered asset; a later stage of a plan is evaluated as
    if it started in year 0, and its register states how old the asset is by then. The sunk cost is the old asset's
    straight-line residual book value, `like_for_like_price * remaining_life / service_life`; it is reported but kept
    out of decision KPIs. The anyway credit applies when the old asset had at most `anyway_threshold_years` left: the
    replacement it would have needed anyway is credited, so only the extra cost of the measure is charged.

    With `energy_related_cost_share < 1` (envelope measures, where scaffolding and render are paid anyway) the credit
    is the non-energy share of the measure's own gross cost; otherwise it is the old asset's like-for-like replacement.
    Either is escalated to `credit_year` (the remaining life, rounded) and then scaled by the anyway share, the
    fraction the counterfactual would really have paid: 1.0 for dead windows replaced by windows, only the repair share
    for a facade that was never insulated.

    A later stage of a plan pays none of this in year 0, so the amount a rent increase deducts (`credit_amount`) is also
    raised to the stage's year: the like-for-like replacement at the old asset's own rate, whether or not the measure is
    quoted, and the share of the measure at the price level the plan books the measure at. Example: a boiler for 6,000 EUR
    that a stage of year 5 replaces 3 years before its end would have been replaced in year 8, at 5 % a year for 6,000 x
    1.05^8 = 8,864.73 EUR.

    Args:
        costing: The replacing measure's costing; supplies `replaced_asset` (with its anyway share), the coupled-cost
            share and the anyway threshold.
        gross: The measure's own gross investment band, used only on the coupled-cost branch.
        database: Loaded cost database, for the replaced asset's price and service life.
        parameters: Economic parameters: the country and the escalation-rate fallbacks.
        price_basis_year: The economic "today" the replaced asset's price is looked up for.
        ageing_reference_year: Calendar year of the timeline's year 0, at which the replaced asset's age is measured
            unless the register states it.
        ledger: Provenance ledger the replaced asset's price, size, age and service life (or the register's price and
            the fallback life), the applied anyway share and the escalation rate of the credit are recorded in, all
            cited by the credit entry with the records of the coupled-cost share and the anyway threshold and, on the
            coupled-cost branch only, the records of the measure's own purchase (`DeviceCosting.purchased_gross_ids`);
            the sunk cost cites the price, size, life and age records. Optional for arithmetic-only tests.
        stage_start: The year the plan's stage starts in and the price levels it books at; the default is year 0.

    Returns:
        A `ReplacedAssetOutcome`. `sunk_cost` is always present (possibly zero) with the ids it is computed from;
            `credit_entry` is None unless a positive credit is due, in which case it is a negative ANYWAY_COST_CREDIT
            entry at `credit_year`.

    Raises:
        CostDataError: When the replaced asset's class has no database entry and the register declares no
            `replacement_cost_override_in_euro` for it.
    """
    replaced = costing.replaced_asset
    assert replaced is not None
    like_for_like, old_life, replaced_asset_ids = _replaced_asset_price_and_life(
        replaced, database, parameters, price_basis_year, ledger
    )
    age = _age(replaced, ageing_reference_year)
    remaining = max(0.0, old_life - age)
    sunk_cost = like_for_like.scale(remaining / old_life if old_life else 0.0)
    # The age dates the sunk cost and the credit alike; the price, size and life are both one's basis and the other's.
    age_ids = () if ledger is None else RegisterStatement.age_record_ids(replaced, database, parameters.country, price_basis_year, ledger)
    sunk_cost_ids = replaced_asset_ids + age_ids
    if remaining > costing.anyway_threshold_years:
        return ReplacedAssetOutcome(sunk_cost=sunk_cost, sunk_cost_provenance_ids=sunk_cost_ids)

    credit_year = int(round(remaining))
    anyway_share = replaced.anyway_share
    share = costing.energy_related_cost_share
    if share.best_estimate < 1.0:
        # Coupled-cost credit: the non-energy share of the measure (scaffolding, render, standard
        # glazing) would have been spent anyway; it replaces the like-for-like credit, so the two
        # never double count.
        non_energy_share = UncertainValue(
            best_estimate=1.0 - share.best_estimate,
            minimum=1.0 - share.maximum,
            maximum=1.0 - share.minimum,
        )
        rate_class = costing.facts.asset_class
        rate = investment_escalation_rate(rate_class, parameters, database)
        credit = escalate(gross.multiply_band(non_energy_share), rate, credit_year)
        stage_level = stage_start.price_level(costing.subject)
    elif like_for_like.maximum > 0:
        rate_class = replaced.asset_class
        old_rate = investment_escalation_rate(rate_class, parameters, database)
        credit = escalate(like_for_like, old_rate, credit_year)
        stage_level = escalation_factor(old_rate, stage_start.from_year)
    else:
        # Nothing to credit: the replaced asset's like-for-like price is zero.
        return ReplacedAssetOutcome(sunk_cost=sunk_cost, sunk_cost_provenance_ids=sunk_cost_ids)
    # The anyway share is applied last, to whichever branch produced the credit, so the report can
    # show the escalated basis and the share as separate factors. The basis is captured before scaling.
    credit_basis = credit.best_estimate
    # The provenance detail names which quantity the basis is: the non-energy share of the new
    # measure on the coupled-cost branch, the escalated like-for-like cost otherwise.
    credit_basis_kind = (
        AnywayBasisKinds.NON_ENERGY_SHARE
        if share.best_estimate < 1.0
        else AnywayBasisKinds.LIKE_FOR_LIKE
    )
    credit_basis_description = (
        credit_basis_kind
        if share.best_estimate < 1.0
        else f"{credit_basis_kind} of {replaced.asset_class.value}"
    )
    credit = credit.scale(anyway_share)
    if credit.maximum <= 0:
        return ReplacedAssetOutcome(sunk_cost=sunk_cost, sunk_cost_provenance_ids=sunk_cost_ids)
    # The coupled-cost credit is a share of this measure's own purchase; the like-for-like credit reads none of it.
    provenance_ids = costing.purchased_gross_ids if credit_basis_kind == AnywayBasisKinds.NON_ENERGY_SHARE else ()
    credit_in_plan = credit.scale(stage_level)
    in_the_plan = (
        f"; the stage starts in year {stage_start.from_year} of the plan, so this is due in year {stage_start.from_year + credit_year} "
        f"at {credit_in_plan.best_estimate:,.2f} EUR if year 0 has the prices of {price_basis_year}"
    ) if stage_start.from_year else ""
    if ledger is not None:
        provenance_ids = provenance_ids + (
            ledger.record(
                ParameterProvenance(
                    parameter=f"{costing.subject}.anyway_share",
                    value=anyway_share,
                    origin=ParameterOrigin.CONFIG_OVERRIDE,
                    unit="1",
                    source_text=f"{RegisterStatement.SOURCE_TEXT} (Sowieso-Kosten share, §4.1)",
                    detail=(
                        f"anyway credit = {anyway_share:.0%} x {credit_basis_description} "
                        f"@ year {credit_year} "
                        f"({credit_basis:,.2f} EUR) = {credit.best_estimate:,.2f} EUR{in_the_plan}"
                    ),
                )
            ),
            # The credit was escalated to its year with this class's investment rate.
            EscalationRecords(ledger, parameters, database).investment(rate_class).provenance_id,
        ) + replaced_asset_ids  # the old asset's life dates the credit; its price is the like-for-like basis
        # Its age dates the credit too; the coupled-cost share chose the branch and the threshold made it due.
        provenance_ids += age_ids
        provenance_ids += costing.ids_of(CostingInput.ANYWAY_RULE)
    return ReplacedAssetOutcome(
        sunk_cost=sunk_cost,
        sunk_cost_provenance_ids=sunk_cost_ids,
        credit_entry=CashFlowEntry(
            year=credit_year,
            amount_in_euro=credit.as_revenue(),
            category=CostCategory.ANYWAY_COST_CREDIT,
            subject=costing.subject,
            provenance_ids=provenance_ids,
        ),
        credit_amount=credit_in_plan,
        anyway_share=anyway_share,
        credit_basis_in_euro=credit_basis,
        credit_basis_kind=credit_basis_kind,
    )
