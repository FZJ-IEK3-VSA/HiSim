"""Economics-internal cost-subject, billing, quoted-purchase, and brownfield asset register models.

Component-facing cost-fact contracts (:class:`~hisim.contracts.cost_facts.CostRelevance`,
:class:`~hisim.contracts.cost_facts.ComponentCostFacts` and their helper functions) live in
:mod:`hisim.contracts.cost_facts`. This module keeps the economics-internal input records: :class:`SubjectCostFacts`,
:class:`QuotedPurchase`, :class:`StageStart`, :class:`BillingDeterminants`, :class:`InstallationYearOrigin`, :class:`ExistingAsset`, and
:class:`ExistingAssetRegister`.
"""

from __future__ import annotations

import enum
import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Dict, List, Mapping, Optional

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts, coerce_uncertain
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units


@dataclass
class SubjectCostFacts:
    """A component's cost facts together with its timeline subject name.

    The subject is the key every cash flow, pivot and export row of this component is filed under: the HiSim component
    name assigned by `bridge.py`, or a free name for subjects that are not simulation components, such as envelope
    measures. Keeping the name here leaves `ComponentCostFacts` without an identity, so the same facts can come from a
    component, a system setup or `economic_inputs.json`.
    """

    subject: str
    facts: ComponentCostFacts


@dataclass(frozen=True)
class QuotedPurchase:
    """A purchase the engine has no cost facts for, priced as a whole by a stated amount.

    Example: lagging a hot-water cylinder has no asset class or price in HiSim, so it is a cost subject only when
    someone states its cost, e.g. a reader's quote. It is one INVESTMENT entry in year 0, never replaced, maintained or
    written down, and no subsidy is assessed for it. It is booked before financing, so a loan covers it.

    Args:
        subject: The cost subject it is booked under (the measure id).
        amount_in_euro: The stated amount as a band; exact for a quote.
        source: Where the amount comes from, recorded in the provenance ledger.
    """

    subject: str
    amount_in_euro: UncertainValue
    source: str

    def __post_init__(self) -> None:
        """Refuse a negative amount and a purchase that cites nothing."""
        if self.amount_in_euro.minimum < 0:
            raise ValueError(f"QuotedPurchase {self.subject!r}: the amount must be non-negative in every slot.")
        if not self.source:
            raise ValueError(f"QuotedPurchase {self.subject!r}: a stated amount cites its source (§3.10).")


@dataclass(frozen=True)
class StageStart:
    """When a stage of a renovation plan starts, and at which price level the plan books what the stage buys.

    A stage is evaluated as if it started in year 0, at the prices of year 0. The plan books its purchases in `from_year`,
    so what depends on their price there (a grant, the basis of a rent increase) is valued at the prices of that year.
    Example: a heat pump bought in year 4 at 2 % a year has the price level 1.02 ** 4. The age of what the stage replaces
    is not derived from it: the stage's register states it (`ExistingAsset.stated_age_in_years`).

    Args:
        from_year: The year the stage starts in, counted from the start of the plan; no calendar year. 0 for an
            evaluation that is no later stage of a plan.
        booked_price_levels: Subject -> the price level its purchase is booked at, relative to year 0; copied, so the
            caller's mapping may change later. A subject that is missing is booked at the price the evaluation computes, as
            a reader's quote is.
    """

    from_year: int = 0
    booked_price_levels: Mapping[str, float] = MappingProxyType({})

    def __post_init__(self) -> None:
        """Refuse a year before the plan, a price level that is no price, and prices of a later year for a stage of year 0."""
        levels = dict(self.booked_price_levels)
        object.__setattr__(self, "booked_price_levels", MappingProxyType(levels))
        if self.from_year < 0:
            raise ValueError(f"StageStart.from_year counts from the start of the plan and must be >= 0, got {self.from_year}.")
        if not all(0.0 < level < math.inf for level in levels.values()):
            raise ValueError(f"A price level must be finite and > 0, got {levels}.")
        if self.from_year == 0 and any(level != 1.0 for level in levels.values()):
            raise ValueError(f"A stage of year 0 books nothing at the prices of a later year, got {levels}.")

    def price_level(self, subject: str) -> float:
        """Return the price level the purchase of one subject is booked at, 1.0 for the price the evaluation computes."""
        return self.booked_price_levels.get(subject, 1.0)


@dataclass(frozen=True)
class BillingDeterminants:
    """Billing basis for flat, time-of-use, dynamic and capacity tariffs.

    Besides annual kWh it holds what only the simulation can supply: energy per time-of-use band, the integral of load ×
    spot price, peaks per billing period and per year, and the unweighted mean spot price. The mean spot price lets the
    bill separate the volume effect from the flexibility value, which escalate differently. `EvaluationInputs` carries
    only determinants, so all billing goes through `tariffs.apply_tariff`. For a flat contract the energies alone are enough.
    """

    carrier: EnergyCarrier
    #: Always kilowatt-hours, for every carrier, including pellets, wood chips and oil; their prices are
    #: converted from EUR/t or EUR/l to EUR/kWh when the price is resolved.
    energy_bought_in_kwh: float
    #: What left the house through the meter. It earns only what the feed-in terms of the carrier's contract pay, which
    #: by default only electricity has: hydrogen an electrolyzer passes out is counted here and brings no revenue.
    energy_sold_in_kwh: float = 0.0
    energy_bought_per_band_in_kwh: Dict[str, float] = field(default_factory=dict)  # ToU tariffs
    cost_integrated_in_euro: Optional[float] = None  # integral of load*price for DYNAMIC supply
    revenue_integrated_in_euro: Optional[float] = None
    peak_per_billing_period_in_kw: List[float] = field(default_factory=list)  # billing-interval means
    annual_peak_in_kw: float = 0.0
    # Unweighted mean spot price of the simulated year (energy-only), so the billing engine can
    # separate the volume effect from the flexibility value (§8.5):
    mean_spot_price_in_euro_per_kwh: Optional[float] = None

    def __post_init__(self) -> None:
        """Refuse a NaN or infinite energy, which would spread into every figure of the costs.

        Raises:
            CostDataError: If the energy bought or sold is NaN or infinite.
        """
        if not math.isfinite(self.energy_bought_in_kwh) or not math.isfinite(self.energy_sold_in_kwh):
            raise CostDataError(
                f"The energy billed as {self.carrier.value} must be finite, not {self.energy_bought_in_kwh} kWh bought and "
                f"{self.energy_sold_in_kwh} kWh sold."
            )


class InstallationYearOrigin(str, enum.Enum):
    """Where an existing asset's installation year came from, as ``economics_result.json`` states it.

    The engine derives the asset's age from the year (its due replacement, the book value a measure writes off), so a
    reader needs to know whether the year was stated or assumed. Values are the document's lower-case spelling. The
    arithmetic never reads the origin.

    - ``REQUEST``: the request states the year.
    - ``MID_LIFE_DEFAULT``: the RenoVisor translator assumed mid-life for an undated device or envelope element (price
      basis year minus half the service life, never before the construction year;
      ``hisim.renovisor.economics.UnknownAge``).
    - ``CONSTRUCTION_YEAR_DEFAULT``: the construction year, used for undated envelope elements in older stored
      registers; the translator does not write it.
    - ``STAGE``: bought by an earlier stage of a staged plan, installed in the calendar year that stage starts (plan
      year 0 plus its ``from_year``). Written by ``hisim.economics.staged``; the age itself is in
      :attr:`ExistingAsset.stated_age_in_years`.
    """

    REQUEST = "request"
    MID_LIFE_DEFAULT = "mid_life_default"
    CONSTRUCTION_YEAR_DEFAULT = "construction_year_default"
    STAGE = "stage"


@dataclass
class ExistingAsset:
    """An asset already installed in the building before any measure (brownfield register).

    The simulation models the result of the retrofit, not its starting point, so this is supplied from outside. From
    `installation_year` the engine derives age and remaining life: a kept asset costs no investment but is replaced at
    `service_life - age`; a replaced one adds its removal cost, reports its written-off book value as sunk cost
    (decision-neutral), and may earn the anyway credit (the avoided cost of a replacement that was due anyway).

    `replacement_cost_override_in_euro` and `removal_cost_in_euro` state the asset's like-for-like price and its
    removal cost where the cost database has no row for its class (or where the register knows better); each wins
    over the row and is recorded as the register's statement.

    `is_functional` and `energy_carrier` feed subsidy conditions such as BEG's bonus for replacing a working fossil
    heating system. `replaced_by_asset_classes` declares which measure replaces the asset; without it a same-class
    entry means "kept". `anyway_share` says how much of the new measure the counterfactual would really have bought.
    """

    asset_class: ComponentType
    size: float
    size_unit: Units
    installation_year: int  # -> age, remaining life, replacement schedule
    replacement_cost_override_in_euro: Optional[UncertainValue] = None  # scalar accepted = exact
    #: What removing this asset costs when a measure replaces it, in euro, as the register states it; None reads
    #: `removal_cost_in_euro` of the class's device row. A replaced asset whose class has no row must state it
    #: (a stated 0 is a value), else the evaluation fails rather than book an invented 0.
    removal_cost_in_euro: Optional[UncertainValue] = None  # scalar accepted = exact
    is_functional: bool = True  # feeds subsidy conditions (e.g. "functioning oil boiler")
    # Carrier the asset burns, for subsidy speed-bonus conditions ("existing fossil heating"):
    energy_carrier: Optional[EnergyCarrier] = None
    # Which measure asset classes replace this asset (filled by the scenario/RenoVisor mapping;
    # a component with one of these classes is charged full investment + this asset's removal
    # cost, and triggers the sunk-cost / anyway-cost logic of §4.1):
    replaced_by_asset_classes: List[ComponentType] = field(default_factory=list)
    #: Anyway-cost ("Sowieso-Kosten") share: the fraction of the new measure's cost that the world without the
    #: renovation would really have spent on this asset. 1.0 is a genuine like-for-like replacement (dead
    #: windows replaced by windows). A first-time improvement must be well below 1: a never-insulated facade
    #: would have been repaired, not insulated, so only the repair share (scaffolding, render, paint) counts.
    #: The default 1.0 is the full like-for-like credit.
    anyway_share: float = 1.0
    #: Where `installation_year` came from; published beside the year in the result document, never read by
    #: the arithmetic. None when the register's author did not say.
    installation_year_origin: Optional[InstallationYearOrigin] = None
    #: The JSON Pointer of the calculation-request field `installation_year` was read from, e.g.
    #: ``/home_inventory/already_performed_measures/heating_system/installation_year``; only beside the origin
    #: REQUEST, and None for a register that does not come from a calculation request. The ledger records the year
    #: with it (`ParameterProvenance.request_pointer`).
    installation_year_request_pointer: Optional[str] = None
    #: The age the engine uses for this asset as it stands, instead of measuring `installation_year` against year 0 of
    #: the timeline (`age_in_years`): nobody ages it further or takes off a renewal. None for every register of a house.
    #: Only the staged evaluator sets it. An asset that is replaced has the age, in the year it is replaced, of the unit
    #: then in the house, so after a renewal the years since that renewal. A kept asset that the plan bought has its age
    #: in year 0, which is negative: bought in year 3 it is -3 years old and due one service life after year 3.
    stated_age_in_years: Optional[int] = None
    #: The service life a replaced asset is written down over, if it is not the one of `lifetime_of_asset_class` or of
    #: its own class (`calculators.context_resolution._replaced_asset_price_and_life` has the order). A register may state it,
    #: e.g. 25 for a boiler that lives longer than its class. The staged evaluator sets it to the life the cost facts of the
    #: old part state, on which the plan renewed it. Refused for an asset that nothing replaces: a kept part is renewed on
    #: the life of its cost facts.
    stated_service_life_in_years: Optional[float] = None
    #: The asset class whose service life a replaced asset is written down over instead of its own class's, as
    #: `ComponentCostFacts.lifetime_of_asset_class` says for the part. Only the staged evaluator sets it.
    lifetime_of_asset_class: Optional[ComponentType] = None
    #: The cost subject this entry is bound to, or None for an entry any subject of its class matches. The register of
    #: a house binds an entry where several parts share one class: the old foundation insulation to the measure that
    #: replaces it, so the basement's external insulation does not replace it too. The staged evaluator binds every entry
    #: of a later stage (`staged_register.StagedRegister`) to the part that is this asset or replaces it, so a second
    #: part of the class is bought.
    subject: Optional[str] = None
    #: How many units of `size` the entry stands for, e.g. 2 for two home chargers of 11 kW; its like-for-like price from
    #: the device row is that of one unit times this. 1 for every register of a house. Only the staged evaluator sets
    #: it, to the count of the part an earlier stage bought.
    count: int = 1

    def __post_init__(self) -> None:
        """Normalize the stated replacement and removal costs to bands and reject impossible inputs.

        Raises:
            ValueError: If the size is not finite and positive, `anyway_share` is outside (0, 1] (a share of zero means
                not declaring the asset as replaced), `installation_year_origin` is neither None nor an
                `InstallationYearOrigin`, or `installation_year_request_pointer` is no JSON Pointer or stands beside
                another origin than REQUEST, or a replaced asset has a negative age, or a stated service life is not
                finite and positive or belongs to an asset that nothing replaces.
        """
        self.replacement_cost_override_in_euro = coerce_uncertain(self.replacement_cost_override_in_euro)
        self.removal_cost_in_euro = coerce_uncertain(self.removal_cost_in_euro)
        if self.removal_cost_in_euro is not None and self.removal_cost_in_euro.minimum < 0:
            raise ValueError(
                f"ExistingAsset.removal_cost_in_euro must be >= 0, got {self.removal_cost_in_euro!r} for "
                f"{self.asset_class.value}."
            )
        if self.size <= 0 or not math.isfinite(self.size):
            raise ValueError("ExistingAsset.size must be finite and > 0.")
        if not math.isfinite(self.anyway_share) or not 0.0 < self.anyway_share <= 1.0:
            raise ValueError(
                f"ExistingAsset.anyway_share must be in (0, 1], got {self.anyway_share!r} for "
                f"{self.asset_class.value}: it is the share of the new measure's cost the "
                "counterfactual would truly have spent (§4.1)."
            )
        if self.stated_age_in_years is not None and self.stated_age_in_years < 0 and self.replaced_by_asset_classes:
            raise ValueError(f"A replaced {self.asset_class.value} cannot be {self.stated_age_in_years} years old: it was not installed yet.")
        if self.stated_service_life_in_years is not None and not 0.0 < self.stated_service_life_in_years < math.inf:
            raise ValueError(
                f"ExistingAsset.stated_service_life_in_years must be finite and > 0, got {self.stated_service_life_in_years} for {self.asset_class.value}."
            )
        if (self.stated_service_life_in_years, self.lifetime_of_asset_class) != (None, None) and not self.replaced_by_asset_classes:
            raise ValueError(f"Nothing replaces the {self.asset_class.value}, so its cost facts state its service life, not the register.")
        if self.installation_year_origin is not None and not isinstance(
            self.installation_year_origin, InstallationYearOrigin
        ):
            raise ValueError(
                f"ExistingAsset.installation_year_origin must be None or an InstallationYearOrigin, got "
                f"{self.installation_year_origin!r} for {self.asset_class.value}."
            )
        pointer_origin = ParameterOrigin.REQUEST if self.installation_year_origin is InstallationYearOrigin.REQUEST else ParameterOrigin.CONFIG_OVERRIDE
        pointer_problem = ParameterProvenance.request_pointer_problem(self.installation_year_request_pointer, pointer_origin)
        if pointer_problem is not None:
            raise ValueError(f"ExistingAsset {self.asset_class.value}, installation year: {pointer_problem}.")

    def age_in_years(self, reference_year: int) -> int:
        """Return the age at the reference (simulation) year, floored at 0.

        Feeds the remaining-life calculation and the anyway-cost test. An asset installed after the reference
        year counts as new rather than getting a negative age.
        """
        return max(0, reference_year - self.installation_year)


@dataclass
class ExistingAssetRegister:
    """The building's existing system, for BROWNFIELD and STATUS_QUO contexts.

    A list of `ExistingAsset` entries. Its presence is a switch: `perspectives.select_applicable` picks the brownfield
    perspectives when a register is attached and the greenfield ones when not. It comes from a
    `bridge.EconomicContext`, a RenoVisor request or a system setup.
    """

    assets: List[ExistingAsset] = field(default_factory=list)

    def find(self, asset_class: ComponentType) -> Optional[ExistingAsset]:
        """Return the first registered asset of the given class, or None.

        With two assets of one class (two boilers, several window batches) only the first matches.
        """
        for asset in self.assets:
            if asset.asset_class == asset_class:
                return asset
        return None
