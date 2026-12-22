"""Row types of the cost database: one dataclass per data-file entry.

Holds `CostDataError`, the dataclasses mirroring one row of `devices_*.json`, `energy_prices_*.json`,
`co2_price_paths.json` and `escalation_defaults_*.json`, `FeedInKind` (which a feed-in row declares and a tariff
contract carries), the resolved wrappers carrying a row's provenance ids, and the parsing helpers. Only single-row
derivations live here; picking the entry for a year, overlays and caching are `database.py`'s job. `ProvenancedEntry`
derives from a row type the fields that each need a provenance block in the file. At run time it imports nothing
from `sources` or `database`; both import from here.
"""

from __future__ import annotations

import copy
import dataclasses
import enum
import os
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from hisim.economics.carriers import EnergyCarrier
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import CalorificBasis, ComponentType, Units

if TYPE_CHECKING:
    # `sources` and `evidence_vocabulary` import this module for `CostDataError`, so their types are named for the type
    # checker only.
    from hisim.economics.evidence_vocabulary import PriceScope
    from hisim.economics.sources import EvidenceStatement


class CostDataError(ValueError):
    """Raised when cost data files are missing, malformed or unsourced.

    The one error type of the data layer, so callers can tell bad data from programming errors. A `ValueError`
    subclass. Data errors are fatal, since a run continuing with a missing price would publish a wrong number.
    """


def _uncertainty_band(entry: dict, key: str, context: str, default: Optional[float] = None) -> UncertainValue:
    """Read an uncertainty band field of a data row; a bare number means an exact value.

    Every monetary field of every row is read through this. Passing `default` makes the field optional (a missing
    removal cost is zero); omitting it makes it mandatory.

    Args:
        entry: The raw JSON object of one data row.
        key: Field name to read.
        context: Human-readable location of the row, for error messages.
        default: Value used when the field is absent or null; None makes the field mandatory.

    Returns:
        The parsed band.

    Raises:
        CostDataError: If a mandatory field is missing.
        ValueError: If the value is not a number or a well-formed band.
    """
    if key not in entry or entry[key] is None:
        if default is None:
            raise CostDataError(f"{context} misses mandatory field {key!r}.")
        return UncertainValue.exact(default)
    return UncertainValue.from_json(entry[key], context=f"{context}.{key}")


class ProvenancedEntry:
    """Base of the row types whose every value carries its own provenance block in the data file.

    A provenance block states the evidence class, the author, the band basis and the sources of one field
    (`sources.FieldEvidence`). A subclass is a dataclass; its provenance fields are its dataclass fields except
    `provenance` itself and those in `ROW_FIELDS`, which identify the row or say in which unit its values are stated.
    For example, a device row's `service_life_in_years` needs a block and its `component_type` does not. The list is
    derived from the dataclass, so a field added to a row type needs a block in every row before the file loads.

    `FILE_KEY_OF_FIELD` maps a field the file stores under another key (`per_unit` is part of
    ``"specific_investment"``); `FIELD_UNITS` holds each field's unit as the ledger records it, divided by the row's
    size unit for the fields in `PER_SIZE_UNIT_FIELDS` (a heat pump's specific investment is "EUR" / "kW").
    """

    #: Dataclass fields that identify or qualify the row rather than hold a value a calculation reads.
    ROW_FIELDS: ClassVar[FrozenSet[str]] = frozenset()
    #: Dataclass fields the data file stores under another key; their block is keyed by the file's name.
    FILE_KEY_OF_FIELD: ClassVar[Mapping[str, str]] = MappingProxyType({})
    #: Unit of each provenance field as the ledger records it ("1" dimensionless, "a" years); None if categorical.
    FIELD_UNITS: ClassVar[Mapping[str, Optional[str]]] = MappingProxyType({})
    #: Fields whose unit is per unit of size, mapped to the field naming that size unit (None: per device).
    PER_SIZE_UNIT_FIELDS: ClassVar[Mapping[str, str]] = MappingProxyType({})

    #: The provenance block of each field, keyed by the field's name in the file; declared by every subclass.
    provenance: Mapping[str, "EvidenceStatement"]
    #: Set by `@dataclass` on every subclass; declared here so the type checker knows a subclass is a dataclass.
    __dataclass_fields__: ClassVar[Dict[str, "dataclasses.Field[Any]"]]

    @classmethod
    def provenance_fields(cls) -> Tuple[str, ...]:
        """Return the dataclass fields of this row type that a provenance block covers, in declaration order.

        Example: for `EscalationDefaults` that is ``("carrier_rates", "asset_class_rates")``; `country` is a row field.

        Raises:
            TypeError: If the class is not a dataclass (raised by `dataclasses.fields`).
        """
        return tuple(item.name for item in dataclasses.fields(cls) if item.name != "provenance" and item.name not in cls.ROW_FIELDS)

    @classmethod
    def provenance_keys(cls) -> Tuple[str, ...]:
        """Return the keys of the provenance blocks a row of this type needs: its provenance fields by their file names.

        Example: `DeviceEntry` maps `per_unit` into ``"specific_investment"`` and `embodied_co2_value` and
        `embodied_co2_per_unit` into ``"embodied_co2"``, each key listed once, in declaration order.
        """
        keys: List[str] = []
        for field_name in cls.provenance_fields():
            key = cls.FILE_KEY_OF_FIELD.get(field_name, field_name)
            if key not in keys:
                keys.append(key)
        return tuple(keys)

    def statement_for(self, field_name: str) -> "EvidenceStatement":
        """Return the provenance block that covers one dataclass field of this row.

        Raises:
            CostDataError: If the row has no block for the field, e.g. `feed_in_kind` of a gas price row.
        """
        key = self.FILE_KEY_OF_FIELD.get(field_name, field_name)
        if key not in self.provenance:
            raise CostDataError(f"{type(self).__name__} row has no provenance block for {field_name!r} (blocks: {list(self.provenance)}).")
        return self.provenance[key]

    def unit_of(self, field_name: str) -> Optional[str]:
        """Return the unit of one provenance field's value, e.g. "EUR/kW", "EUR/a", "1/a", "a", or None if categorical.

        Raises:
            CostDataError: If the row type declares no unit for the field.
        """
        if field_name not in self.FIELD_UNITS:
            raise CostDataError(f"{type(self).__name__} declares no unit for {field_name!r}.")
        unit = self.FIELD_UNITS[field_name]
        size_field = self.PER_SIZE_UNIT_FIELDS.get(field_name)
        size_unit = getattr(self, size_field) if size_field is not None else None
        return f"{unit}/{size_unit}" if size_unit is not None else unit

    def cited_source_ids(self, field_names: Optional[Sequence[str]] = None) -> Tuple[str, ...]:
        """Return the source ids of the named fields' blocks, each once, in order of first citation.

        Example: a price row's default contract cites the sources of its working price and its standing charge.

        Args:
            field_names: Dataclass fields whose sources are wanted; None for every block of the row.

        Returns:
            The union of the blocks' source ids.

        Raises:
            CostDataError: If a named field has no block.
        """
        statements = list(self.provenance.values()) if field_names is None else [self.statement_for(name) for name in field_names]
        cited: List[str] = []
        for statement in statements:
            cited.extend(source_id for source_id in statement.source_ids if source_id not in cited)
        return tuple(cited)


@dataclass
class DeviceEntry(ProvenancedEntry):
    """One device cost entry per (component_type, valid_from_year).

    What one asset class costs in one price vintage: purchase, installation, planning, removal, maintenance and
    operation, service life, embodied CO2 and VAT basis. Components declare only class and size
    (`facts.ComponentCostFacts`); this row supplies the money. A lookup for year Y takes the entry with the greatest
    `valid_from_year <= Y`, so a price change adds a row instead of editing one.

    Units: monetary fields are euro (or euro per `per_unit`); `maintenance_rate_per_year` is a dimensionless share of
    the gross investment in [0, 1], `fixed_operation_cost_in_euro_per_year` an absolute amount; `service_life_in_years`
    is exact, not banded. Every value field has its own provenance block (`ProvenancedEntry`); `price_basis`, the
    VAT status of the price, and `reference_size`, the size of the job a price per unit was taken from, belong to the
    row as `price_scope` does and have none.
    """

    ROW_FIELDS: ClassVar[FrozenSet[str]] = frozenset(
        {"component_type", "valid_from_year", "price_basis", "price_scope", "reference_size", "notes", "data_file"}
    )
    FILE_KEY_OF_FIELD: ClassVar[Mapping[str, str]] = MappingProxyType(
        {"per_unit": "specific_investment", "embodied_co2_value": "embodied_co2", "embodied_co2_per_unit": "embodied_co2"}
    )
    FIELD_UNITS: ClassVar[Mapping[str, Optional[str]]] = MappingProxyType(
        {
            "specific_investment": "EUR",
            "per_unit": None,
            "scaling_exponent": "1",
            "fixed_installation_cost_in_euro": "EUR",
            "planning_cost_in_euro": "EUR",
            "removal_cost_in_euro": "EUR",
            "maintenance_rate_per_year": "1/a",
            "fixed_operation_cost_in_euro_per_year": "EUR/a",
            "service_life_in_years": "a",
            "embodied_co2_value": "kg",
            "embodied_co2_per_unit": None,
            "vat_rate": "1",
            "energy_related_cost_share": "1",
            "anyway_threshold_years_override": "a",
        }
    )
    PER_SIZE_UNIT_FIELDS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {"specific_investment": "per_unit", "embodied_co2_value": "embodied_co2_per_unit"}
    )

    #: Largest admissible maintenance rate, a dimensionless share of gross investment per year.
    MAX_MAINTENANCE_RATE_PER_YEAR: ClassVar[float] = 1.0

    #: Mapping of `per_unit` strings in device entries to size units of ComponentCostFacts.
    PER_UNIT_TO_SIZE_UNIT: ClassVar[Dict[Optional[str], Units]] = {
        "kW": Units.KILOWATT,
        "kWh": Units.KWH,
        "liter": Units.LITER,
        "m2": Units.SQUARE_METER,
        None: Units.ANY,
    }

    component_type: ComponentType
    valid_from_year: int
    specific_investment: UncertainValue
    per_unit: Optional[str]  # "kW" | "kWh" | "liter" | "m2" | None (absolute per device)
    scaling_exponent: Optional[float]
    fixed_installation_cost_in_euro: UncertainValue
    planning_cost_in_euro: UncertainValue
    removal_cost_in_euro: UncertainValue
    maintenance_rate_per_year: UncertainValue
    fixed_operation_cost_in_euro_per_year: UncertainValue
    service_life_in_years: float
    embodied_co2_value: float
    embodied_co2_per_unit: Optional[str]
    vat_rate: float
    provenance: Mapping[str, "EvidenceStatement"]
    # Share of the investment that is energy-related (coupled cost, Ohnehin-Kosten, for envelope
    # measures): when a replaced element was due anyway, the non-energy share (1 - this) is
    # credited as ANYWAY_COST_CREDIT. 1.0 (the default and shipped value) means the classic
    # like-for-like credit applies instead.
    energy_related_cost_share: UncertainValue = field(default_factory=lambda: UncertainValue.exact(1.0))
    # Per-asset-class anyway-cost threshold in remaining-life years; envelope measures ship
    # ~5 a, None falls back to EconomicParameters.anyway_threshold_years (2 a).
    anyway_threshold_years_override: Optional[float] = None
    # "AS_LEGACY" marks entries migrated 1:1 from configuration.py whose VAT status is
    # undocumented; the FINANCIAL gross-up is a no-op for them (see roadmap/cost_module_issues.md).
    price_basis: str = "NET"
    notes: Optional[str] = None
    data_file: str = ""
    # What `specific_investment` covers, as the row states it; None for an entry defined in code.
    price_scope: Optional["PriceScope"] = None
    # The size, in `per_unit`, of the job `specific_investment` is the price per unit of; the file's
    # `specific_investment.at_size`. A row states it together with a `scaling_exponent` or states neither.
    reference_size: Optional[float] = None

    #: What a row's `specific_investment` may hold.
    SPECIFIC_INVESTMENT_KEYS: ClassVar[FrozenSet[str]] = frozenset({"value", "per_unit", "at_size"})

    @classmethod
    def reference_size_from(cls, specific_investment: Mapping[str, Any], context: str) -> Optional[float]:
        """Return the job size a row's price holds for, or None when it states none.

        Args:
            specific_investment: The row's `specific_investment` as read from the file.
            context: The file and row location quoted in the error.

        Raises:
            CostDataError: If the block holds an unknown key, e.g. a misspelt `at_sizes`, or a size that is no number.
        """
        unknown = sorted(set(specific_investment) - cls.SPECIFIC_INVESTMENT_KEYS)
        if unknown:
            raise CostDataError(f"{context}: specific_investment holds unknown keys {unknown}; known are {sorted(cls.SPECIFIC_INVESTMENT_KEYS)}.")
        size = specific_investment.get("at_size")
        if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float))):
            raise CostDataError(f"{context}: specific_investment.at_size must be a number, got {size!r}.")
        return size

    def check_size_law(self, context: str) -> None:
        """Refuse a scaling exponent or a reference size that no price can follow.

        A whole job gets dearer with its size and the price per unit does not rise, so the exponent lies in (0, 1]. A
        reference size without an exponent would look as if it did something, and an exponent without a reference size would
        take the price for that of the smallest job there is, one unit.

        Args:
            context: The file and row location quoted in the error.

        Raises:
            CostDataError: If the exponent is outside (0, 1], or stated for a price per device, or the reference size
                is not above zero, or one of the two is stated without the other.
        """
        if self.scaling_exponent is not None and (self.per_unit is None or not 0.0 < self.scaling_exponent <= 1.0):
            raise CostDataError(f"{context}: scaling_exponent must lie within (0, 1] and needs a price per unit, got {self.scaling_exponent!r} per {self.per_unit!r}.")
        if (self.reference_size is None) != (self.scaling_exponent is None):
            raise CostDataError(
                f"{context}: specific_investment.at_size and scaling_exponent belong together, got {self.reference_size!r} and {self.scaling_exponent!r}."
            )
        if self.reference_size is not None and self.reference_size <= 0.0:
            raise CostDataError(f"{context}: specific_investment.at_size must be > 0, got {self.reference_size!r}.")

    def size_law_detail(self, field_name: str) -> Optional[str]:
        """Return how the price follows the size, for the records of the two fields that say so; None for a linear price.

        Example: "holds for a job of 8 kW; a job of another size costs that job's price times (size / 8 kW)^0.61".
        """
        if self.scaling_exponent is None or self.reference_size is None or field_name not in ("specific_investment", "scaling_exponent"):
            return None
        job = f"{self.reference_size:g} {self.per_unit}"
        return f"holds for a job of {job}; a job of another size costs that job's price times (size / {job})^{self.scaling_exponent:g}"

    @staticmethod
    def check_maintenance_rate_per_year(rate: UncertainValue, context: str) -> None:
        """Refuse a yearly maintenance rate outside the dimensionless interval [0, 1] in every band slot.

        A maintenance rate is a share of the gross investment; an absolute yearly amount such as a metering fee belongs
        in `fixed_operation_cost_in_euro_per_year`. The band is already ordered, so its minimum and maximum bound the
        best estimate too. For example, 0.015 [0.01 | 0.025] passes and 2.4 is refused.

        Args:
            rate: The parsed rate band, from a data row or a scenario overlay.
            context: The file, row and field location quoted in the error.

        Raises:
            CostDataError: If any slot is negative or above `MAX_MAINTENANCE_RATE_PER_YEAR`.
        """
        if rate.minimum < 0.0 or rate.maximum > DeviceEntry.MAX_MAINTENANCE_RATE_PER_YEAR:
            raise CostDataError(
                f"{context}: maintenance_rate_per_year must lie within [0, "
                f"{DeviceEntry.MAX_MAINTENANCE_RATE_PER_YEAR}] in every band slot, got {rate!r}; an absolute yearly "
                "fee belongs in fixed_operation_cost_in_euro_per_year."
            )

    @staticmethod
    def check_embodied_co2_per_unit(price_per_unit: Optional[str], embodied_co2_per_unit: Optional[str], context: str) -> None:
        """Refuse an embodied-CO2 unit that differs from the unit the row's price is per.

        `embodied_co2_for_size` multiplies the carbon by the same size the price is multiplied by, so both must be per
        the same unit: a heat pump priced per kW states its carbon per kW, a meter priced per device (None) states its
        carbon per device. A row priced per m2 with its carbon per kW would book a wrong carbon without a word.

        Args:
            price_per_unit: The `per_unit` of the row's `specific_investment`, e.g. "kW", or None per device.
            embodied_co2_per_unit: The `per_unit` of the row's `embodied_co2`.
            context: The file and row location quoted in the error.

        Raises:
            CostDataError: If the two units differ.
        """
        if embodied_co2_per_unit != price_per_unit:
            raise CostDataError(
                f"{context}: embodied_co2.per_unit {embodied_co2_per_unit!r} differs from specific_investment.per_unit "
                f"{price_per_unit!r}; the carbon is multiplied by the same size as the price, so both must be per the same unit."
            )

    @staticmethod
    def check_energy_related_cost_share(share: UncertainValue, context: str) -> None:
        """Refuse an energy-related cost share outside the dimensionless interval [0, 1] in every band slot.

        The coupled-cost anyway credit multiplies gross investment by ``1 - energy_related_cost_share``, so any slot
        below 0 or above 1 would fabricate a credit exceeding 100 % or a negative credit.

        Args:
            share: The parsed share band, from a data row or a scenario overlay.
            context: The file, row and field location quoted in the error.

        Raises:
            CostDataError: If any slot is negative or above 1.
        """
        if share.minimum < 0.0 or share.maximum > 1.0:
            raise CostDataError(
                f"{context}: energy_related_cost_share must lie within [0, 1] in every slot, got {share!r}."
            )

    @property
    def size_unit(self) -> Units:
        """The `Units` member this entry prices against, from the data file's `per_unit` string.

        The pre-run check compares it with the component's declared size unit, so a kW price is never applied to an m²
        size. A null `per_unit` maps to `Units.ANY`: the price is per device.

        Raises:
            CostDataError: If `per_unit` is not a supported string.
        """
        if self.per_unit not in DeviceEntry.PER_UNIT_TO_SIZE_UNIT:
            raise CostDataError(f"Device entry {self.component_type} has unknown per_unit {self.per_unit!r}.")
        return DeviceEntry.PER_UNIT_TO_SIZE_UNIT[self.per_unit]

    def investment_for_size(self, size: float) -> UncertainValue:
        """Return the device cost for a given size, with economies of scale.

        Without `per_unit` the price is per device and the size is ignored. With a `scaling_exponent` the price per
        unit holds for a job of the `reference_size`, and the cost is that job's price times
        `(size / reference_size) ** exponent`: 1,725 EUR/kW at 8 kW with the exponent 0.61 is 13,800 EUR for 8 kW and
        21,063 EUR for 16 kW. Otherwise the cost is linear in the size. Installation, planning and removal are separate
        fields, and the caller applies the unit count. Scaling is slot-wise.

        Args:
            size: Capacity in the entry's `per_unit`.

        Returns:
            The gross device cost band, before installation, planning and VAT treatment.
        """
        if self.per_unit is None:
            return self.specific_investment
        if self.scaling_exponent is not None:
            reference = self.reference_size if self.reference_size is not None else 1.0
            return self.specific_investment.scale(reference * (size / reference) ** self.scaling_exponent)
        return self.specific_investment.scale(size)

    def embodied_co2_for_size(self, size: float) -> float:
        """Return the embodied CO2 in kg for one unit of the given size.

        Linear in size, without a scaling exponent, and exact (emission factors are not banded). Feeds the lifecycle
        CO2 result, charged at installation and each replacement.

        Args:
            size: Capacity in the entry's `embodied_co2_per_unit`; ignored when that is null (the value is then per
                device).

        Returns:
            Embodied CO2 in kg.
        """
        if self.embodied_co2_per_unit is None:
            return self.embodied_co2_value
        return self.embodied_co2_value * size

    @property
    def entry_key(self) -> str:
        """Dotted provenance key, e.g. 'devices_DE.HeatPump@2024'.

        Names file, asset class and the vintage the lookup selected, so an explained number leads straight to its JSON
        row.
        """
        stem = os.path.splitext(self.data_file)[0]
        return f"{stem}.{self.component_type.name}@{self.valid_from_year}"


class FeedInKind(str, enum.Enum):
    """How exported electricity is paid for, and so how the engine projects the payment over the horizon.

    - FIXED_TARIFF: a statutory rate fixed for a contract duration, such as the German EEG tariff. The engine holds
      the year-1 revenue nominally constant for `FeedIn.duration_in_years` and escalates it afterwards at
      `EconomicParameters.feed_in_escalation_rate`.
    - MARKET_LINKED: a rate the supplier sets and may change at any time, but which must reflect the market value of
      the exported electricity, such as Ireland's Clean Export Guarantee (CRU decision CRU202454). Nothing holds it
      fixed, so the engine escalates it from year 1 with the electricity price, at the escalation rate of the
      contract's carrier.
    - SPOT_REFERENCED: direct marketing, a share of the spot proceeds plus a markup.

    A price entry may declare FIXED_TARIFF or MARKET_LINKED for its country's feed-in row
    (`EnergyPriceEntry.feed_in_kind`); a tariff contract may declare any kind.
    """

    NONE = "NONE"
    FIXED_TARIFF = "FIXED_TARIFF"  # EEG, nominally constant for its duration
    SPOT_REFERENCED = "SPOT_REFERENCED"  # direct marketing
    MARKET_LINKED = "MARKET_LINKED"  # supplier-set, follows the electricity market (IE Clean Export Guarantee)

    @property
    def pays_rate_per_kwh(self) -> bool:
        """Return whether every kWh sold earns the contract's flat rate.

        True for FIXED_TARIFF and MARKET_LINKED, the two kinds a price entry can declare; they differ only in how the
        rate evolves over the horizon. SPOT_REFERENCED pays from the spot price, NONE pays nothing.
        """
        return self in (FeedInKind.FIXED_TARIFF, FeedInKind.MARKET_LINKED)


@dataclass(frozen=True)
class EnergyContent:
    """How many kWh one native billing unit (a ton, a litre) of a solid or liquid fuel holds.

    Converts per-ton or per-litre prices to the EUR/kWh basis the engine bills on. A record rather than a float because
    the provenance detail names both the unit divided by and where the heating value came from. `unit_symbol` is the
    short form for those detail strings ("t", "l"); `quantity_unit` is the data files' spelling.
    """

    quantity_unit: str
    unit_symbol: str
    kwh_per_quantity_unit: float
    #: Where the heating value came from, e.g. "PhysicsConfig PELLETS"; goes into the detail string.
    source_label: str


@dataclass
class EnergyPriceEntry(ProvenancedEntry):
    """One energy price entry per (carrier, year): a two-part tariff with explicit CO2.

    Two-part means a working price per quantity and a yearly standing charge (Grundpreis), kept apart because they
    escalate and are allocated differently. `grid_exit_fee_in_euro` is the one-off cost of disconnecting from a
    carrier.

    `quantity_unit` is the unit the row quotes in. Shipped files quote "kWh"; a user file may quote "liter" or "ton",
    and `CostDatabase.get_energy_price` then hands out a copy converted to kWh with `converted_from` set.

    CO2 double counting: when `co2_price_exposure > 0` the working price must exclude the carbon price, because the
    engine adds `emissions * co2_price(country, year)` on top; when the working price already contains it (as the
    migrated pre-2026 entries do) the exposure must be 0. `tax_and_levy_share` is the fraction stripped in the
    MACROECONOMIC view.

    Every value field has its own provenance block (`ProvenancedEntry`), `feed_in_kind` on a feed-in row only;
    `quantity_unit` and `calorific_basis` say in which unit the values are stated and belong to the row.
    """

    ROW_FIELDS: ClassVar[FrozenSet[str]] = frozenset({"carrier", "year", "quantity_unit", "calorific_basis", "notes", "data_file", "converted_from"})
    FIELD_UNITS: ClassVar[Mapping[str, Optional[str]]] = MappingProxyType(
        {
            # The ledger records the EUR/kWh copy the database hands out, also for a row quoted per ton or liter.
            "working_price_in_euro_per_kwh": "EUR/kWh",
            "standing_charge_in_euro_per_year": "EUR/a",
            "grid_exit_fee_in_euro": "EUR",
            "emission_factor_in_kg_per_kwh": "kg/kWh",
            "co2_price_exposure": "1",
            "tax_and_levy_share": "1",
            "feed_in_kind": None,
        }
    )
    #: Fields only a feed-in row has a block for; every other carrier is not paid for exported electricity.
    FEED_IN_FIELDS: ClassVar[FrozenSet[str]] = frozenset({"feed_in_kind"})

    carrier: EnergyCarrier
    year: int
    working_price_in_euro_per_kwh: UncertainValue
    standing_charge_in_euro_per_year: UncertainValue
    grid_exit_fee_in_euro: UncertainValue
    emission_factor_in_kg_per_kwh: float
    co2_price_exposure: float
    tax_and_levy_share: float
    quantity_unit: str
    provenance: Mapping[str, "EvidenceStatement"]
    notes: Optional[str] = None
    data_file: str = ""
    #: Set on the EUR/kWh copy handed out by the database; None on an as-shipped or kWh-quoted row.
    converted_from: Optional[EnergyContent] = None
    #: How the remuneration of an `ELECTRICITY_FEED_IN` row is paid: FIXED_TARIFF (the default, the EEG
    #: convention) or MARKET_LINKED. Only a feed-in row may state it; the loader refuses it anywhere else.
    feed_in_kind: FeedInKind = FeedInKind.FIXED_TARIFF
    #: The calorific value a fuel row's working price and emission factor are stated on, the gross (GCV) or the net
    #: (NCV), or None for a carrier that burns nothing (electricity, its feed-in, district heating). Every fuel row
    #: declares it, and the loader refuses a row whose basis is not the one HiSim reports the fuel on
    #: (`hisim.loadtypes.CalorificBasis.reported_for`), so a price per kWh multiplies kWh of the same basis.
    calorific_basis: Optional[CalorificBasis] = None

    @classmethod
    def provenance_keys_for(cls, carrier: EnergyCarrier) -> Tuple[str, ...]:
        """Return the keys of the provenance blocks a price row of this carrier needs.

        Example: an `ELECTRICITY_FEED_IN` row needs a block for `feed_in_kind`, a `NATURAL_GAS` row has none, since
        only a feed-in row may state the kind.
        """
        return tuple(key for key in cls.provenance_keys() if key not in cls.FEED_IN_FIELDS or carrier == EnergyCarrier.ELECTRICITY_FEED_IN)

    @property
    def entry_key(self) -> str:
        """Dotted provenance key, e.g. 'energy_prices_DE.NATURAL_GAS@2024'; unaffected by the kWh conversion."""
        stem = os.path.splitext(self.data_file)[0]
        return f"{stem}.{self.carrier.value}@{self.year}"

    def in_euro_per_kwh(self, content: EnergyContent) -> "EnergyPriceEntry":
        """Return a copy with the per-quantity fields divided by the carrier's energy content.

        Only the working price and the emission factor are per quantity and divided; the standing charge, grid exit fee
        and the two shares pass through. Since the engine then multiplies by kWh, the products are unchanged.

        Args:
            content: Energy content of one native billing unit, as resolved by the database.

        Returns:
            A new entry with `quantity_unit` "kWh" and `converted_from` set; the receiver is unchanged.
        """
        converted = copy.copy(self)
        converted.working_price_in_euro_per_kwh = self.working_price_in_euro_per_kwh.scale(
            1.0 / content.kwh_per_quantity_unit
        )
        converted.emission_factor_in_kg_per_kwh = (
            self.emission_factor_in_kg_per_kwh / content.kwh_per_quantity_unit
        )
        converted.quantity_unit = "kWh"
        converted.converted_from = content
        return converted


@dataclass(frozen=True)
class Co2PriceSegment:
    """One part of `co2_price_paths.json` that states one evidence statement for all its points.

    That is a country's own path or an EU-wide segment under `eu_shared` that several paths include. Example: the
    points 2027 to 2045 of the German central path come from the segment at "eu_shared/ets2_central".

    Attributes:
        location: Where the points stand in the file: "<country>/<path name>" or "eu_shared/<segment name>".
        statement: The segment's evidence statement: its sources, evidence class and author.
    """

    location: str
    statement: "EvidenceStatement"


@dataclass
class Co2PricePath:
    """A named CO2-price trajectory for one country, in EUR per ton CO2.

    Carbon pricing is expressed as named `low`/`central`/`high` paths selected by
    `EconomicParameters.co2_price_scenario` ("none" disables it), not as a band, so a result says which path it
    assumed. A path prices a carrier's emissions only for the share in its `co2_price_exposure`. EU-wide segments are
    shared through `include_eu_shared`; `segment_by_year` says for each point which segment, and so which
    statement, it comes from.
    """

    country: str
    name: str
    points: List[Tuple[int, float]]  # sorted (year, price)
    source_ids: Tuple[str, ...] = ()
    segment_by_year: Mapping[int, Co2PriceSegment] = field(default_factory=dict)

    #: Unit of a path point's price: euro per ton CO2.
    UNIT: ClassVar[str] = "EUR/t"

    def point_at(self, year: int) -> Optional[Tuple[int, float]]:
        """Return the point that sets the price of a calendar year: the last defined point at or before the year.

        Example: with points 2026 (65 EUR/t) and 2027 (85 EUR/t), 2026 yields ``(2026, 65.0)`` and 2040 yields
        ``(2027, 85.0)`` if no later point exists.

        Args:
            year: Calendar year of the emission.

        Returns:
            The point as ``(year, price in EUR per ton)``, or None for a year before the first point.
        """
        found: Optional[Tuple[int, float]] = None
        for point in self.points:
            if point[0] <= year:
                found = point
            else:
                break
        return found

    def price(self, year: int) -> float:
        """Return the price for a calendar year, step-interpolated: the price of `point_at` the year.

        Step interpolation because these are statutory corridors that change on fixed dates. Years before the first
        point yield 0; after the last point its value persists.

        Args:
            year: Calendar year of the emission.

        Returns:
            The carbon price in EUR per ton.
        """
        point = self.point_at(year)
        return 0.0 if point is None else point[1]


@dataclass
class EscalationDefaults(ProvenancedEntry):
    """Country default escalation rates, the middle step of the fallback chain.

    An explicit `EconomicParameters` value wins, then this country file, then the general rate. `asset_class_rates`
    holds per-class learning curves; it ships empty, so the general investment escalation rate applies to every class.
    Each of the two tables has its provenance block, under the file's keys ``"carriers"`` and ``"asset_classes"``; the
    empty defaults of a country without a file have none.
    """

    ROW_FIELDS: ClassVar[FrozenSet[str]] = frozenset({"country"})
    FILE_KEY_OF_FIELD: ClassVar[Mapping[str, str]] = MappingProxyType({"carrier_rates": "carriers", "asset_class_rates": "asset_classes"})
    FIELD_UNITS: ClassVar[Mapping[str, Optional[str]]] = MappingProxyType({"carrier_rates": "1/a", "asset_class_rates": "1/a"})

    country: str
    carrier_rates: Dict[EnergyCarrier, float] = field(default_factory=dict)
    asset_class_rates: Dict[ComponentType, float] = field(default_factory=dict)
    provenance: Mapping[str, "EvidenceStatement"] = field(default_factory=dict)


@dataclass(frozen=True)
class ResolvedDeviceEntry:
    """A device entry plus the ledger ids recorded for its requested fields at resolution time.

    `CostDatabase` creates it and records the provenance itself, so a pricing path cannot read a value from a lookup
    that recorded nothing.
    """

    entry: DeviceEntry
    #: field name -> ledger record id, in the order the fields were requested.
    provenance_by_field: Dict[str, int]

    @property
    def provenance_ids(self) -> Tuple[int, ...]:
        """Every recorded ledger id, in request order, which keeps exported id lists stable between runs."""
        return tuple(self.provenance_by_field.values())

    def provenance_id(self, parameter_field: str) -> int:
        """Return the ledger id recorded for one field.

        Used where a cash flow draws on one field only, e.g. a maintenance entry citing the maintenance rate.

        Raises:
            CostDataError: If the field was not requested at resolution time and so has no provenance.
        """
        if parameter_field not in self.provenance_by_field:
            raise CostDataError(
                f"{self.entry.entry_key}: no provenance was recorded for {parameter_field!r} — "
                "request the field when resolving the entry (W2.1)."
            )
        return self.provenance_by_field[parameter_field]


@dataclass(frozen=True)
class ResolvedPriceEntry:
    """An energy price entry plus the ledger ids recorded for its requested fields at resolution time.

    The price-side counterpart of `ResolvedDeviceEntry`, with the same contract.
    """

    entry: EnergyPriceEntry
    provenance_by_field: Dict[str, int]

    @property
    def provenance_ids(self) -> Tuple[int, ...]:
        """Every recorded ledger id, in request order."""
        return tuple(self.provenance_by_field.values())

    def provenance_id(self, parameter_field: str) -> int:
        """Return the ledger id recorded for one field, e.g. the working price behind an ENERGY_WORKING entry.

        Raises:
            CostDataError: If the field was not requested at resolution time and so has no provenance.
        """
        if parameter_field not in self.provenance_by_field:
            raise CostDataError(
                f"{self.entry.entry_key}: no provenance was recorded for {parameter_field!r} — "
                "request the field when resolving the entry (W2.1)."
            )
        return self.provenance_by_field[parameter_field]
