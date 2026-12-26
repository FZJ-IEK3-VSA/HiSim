"""Cost database: loads and validates the versioned cost data files.

Reads ``devices_<COUNTRY>.json``, ``energy_prices_<COUNTRY>.json``, ``co2_price_paths.json``,
``escalation_defaults_<COUNTRY>.json`` and ``sources.json`` from ``hisim/cost_database/``. Every value of a device,
price or escalation row states its evidence in its own provenance block (`sources.FieldEvidence`), a CO2 path once
for the path (`sources.RowEvidence`); each cites at least one source in ``sources.json``. A lookup for
year Y returns the entry with the greatest `valid_from_year` (devices) or `year` (prices) not exceeding Y, so
repricing means adding a row, never editing one. Bad data raises `CostDataError`. Tariffs and the subsidy catalog
have their own modules.
"""

from __future__ import annotations

import copy
import json
import os
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from hisim import log
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import (
    Co2PricePath,
    Co2PriceSegment,
    CostDataError,
    DeviceEntry,
    EnergyContent,
    EnergyPriceEntry,
    EscalationDefaults,
    FeedInKind,
    ResolvedDeviceEntry,
    ResolvedPriceEntry,
    _uncertainty_band,
)
from hisim.economics.evidence_vocabulary import PriceScope
from hisim.economics.provenance import ParameterOrigin, ParameterProvenance, ProvenanceLedger
from hisim.economics.sources import EvidenceStatement, FieldEvidence, RowEvidence, SourceEntry, SourceRegistry
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import CalorificBasis, ComponentType, LoadTypes

#: The row types and the source registry live in `catalog_entries` / `sources`; they stay importable from here so
#: the data layer keeps one public import surface.
__all__ = [
    "Co2PricePath",
    "CostDatabase",
    "CostDataError",
    "DeviceEntry",
    "EnergyPriceEntry",
    "EscalationDefaults",
    "ResolvedDeviceEntry",
    "ResolvedPriceEntry",
    "SourceEntry",
    "SourceRegistry",
]


def _component_type_from_name(name: str, context: str) -> ComponentType:
    """Resolve a `ComponentType` from its enum name or value.

    Example: both ``"HEAT_PUMP"`` and the enum's value resolve to `ComponentType.HEAT_PUMP`.

    Raises:
        CostDataError: On an unknown name, naming the offending row (`context`).
    """
    for member in ComponentType:
        if name in (member.name, member.value):
            return member
    raise CostDataError(f"{context}: unknown component_type {name!r}.")


def _energy_carrier_from_name(name: Any, context: str) -> EnergyCarrier:
    """Resolve an `EnergyCarrier` from its enum value or member name.

    Args:
        name: The `carrier` field as it stands in the file; a non-string fails too.
        context: The `file:carrier@year` location string, quoted in the error.

    Returns:
        The matching carrier.

    Raises:
        CostDataError: On an unknown or non-string carrier, naming the location and the value.
    """
    for member in EnergyCarrier:
        if name in (member.name, member.value):
            return member
    known = ", ".join(member.value for member in EnergyCarrier)
    raise CostDataError(f"{context}: unknown carrier {name!r} (known carriers: {known}).")


def _feed_in_kind_of_row(item: Dict[str, Any], carrier: EnergyCarrier, context: str) -> FeedInKind:
    """Return the remuneration structure an energy price row declares, FIXED_TARIFF when it declares none.

    Example: Ireland's `ELECTRICITY_FEED_IN` row states `"feed_in_kind": "MARKET_LINKED"` (the Clean Export
    Guarantee), Germany's states nothing and is an EEG fixed tariff. Only the two kinds that pay a flat rate per kWh
    can be declared by a price row; a spot-referenced remuneration needs a tariff contract with its spot series.

    Args:
        item: The raw JSON object of the row.
        carrier: The row's carrier, already resolved.
        context: The `file:carrier@year` location string, quoted in the error.

    Returns:
        The declared kind, or FIXED_TARIFF.

    Raises:
        CostDataError: If a row of another carrier than ELECTRICITY_FEED_IN states a kind, or the kind is not one a
            price row can declare.
    """
    raw = item.get("feed_in_kind")
    if raw is None:
        return FeedInKind.FIXED_TARIFF
    if carrier != EnergyCarrier.ELECTRICITY_FEED_IN:
        raise CostDataError(
            f"{context}: feed_in_kind is stated on a {carrier.value} row; only an ELECTRICITY_FEED_IN row is paid "
            "for exported electricity."
        )
    admissible = [kind for kind in FeedInKind if kind.pays_rate_per_kwh]
    for kind in admissible:
        if raw == kind.value:
            return kind
    raise CostDataError(
        f"{context}: feed_in_kind {raw!r} is not one a price row can declare "
        f"({', '.join(kind.value for kind in admissible)}); a spot-referenced remuneration needs a tariff contract."
    )


def _calorific_basis_of_row(item: Dict[str, Any], carrier: EnergyCarrier, context: str) -> Optional[CalorificBasis]:
    """Return the calorific basis an energy price row declares: required on a fuel row, refused on any other.

    A fuel's price and emission factor per kWh mean nothing until the basis of the kWh is named, and HiSim reports
    each fuel on one basis (`CalorificBasis.reported_for`). A fuel row must therefore state the basis its working
    price and emission factor are on, and it must be that one; the loader never assumes a basis. Example: a
    `NATURAL_GAS` row states `"calorific_basis": "GROSS"`, a `HEATING_OIL` row `"NET"`, an `ELECTRICITY` row nothing.

    Args:
        item: The raw JSON object of the row.
        carrier: The row's carrier, already resolved.
        context: The `file:carrier@year` location string, quoted in the error.

    Returns:
        The declared basis of a fuel row, None for a row of a carrier that burns nothing.

    Raises:
        CostDataError: If a fuel row states no basis, an unknown one or another than HiSim reports the fuel on, or a
            row of a carrier that burns nothing states one.
    """
    raw = item.get("calorific_basis")
    fuel = CostDatabase.FUEL_LOAD_TYPES.get(carrier)
    if fuel is None:
        if raw is not None:
            raise CostDataError(
                f"{context}: calorific_basis is stated on a {carrier.value} row; only a fuel row has one."
            )
        return None
    reported = CalorificBasis.reported_for(fuel)
    if raw is None:
        raise CostDataError(
            f"{context}: a {carrier.value} row must state its calorific_basis, the calorific value its working price "
            f"and emission factor are stated on; HiSim reports {carrier.value} on {reported.value}."
        )
    if raw not in [basis.value for basis in CalorificBasis]:
        raise CostDataError(
            f"{context}: calorific_basis {raw!r} is neither {' nor '.join(basis.value for basis in CalorificBasis)}."
        )
    if raw != reported.value:
        raise CostDataError(
            f"{context}: the row states its price and emission factor on the {raw} calorific value, but HiSim reports "
            f"{carrier.value} on {reported.value}; convert the row to {reported.value}."
        )
    return reported


class CostDatabase:
    """All cost data files of one directory, loaded and validated.

    One instance is one dataset. Countries are discovered from file names, so adding a country is a data change.
    Everything is parsed and validated in `__init__`, so a malformed or unsourced datapoint fails before any simulation
    starts. The engine treats an instance as immutable; `with_overlays` returns a modified copy for scenario
    sweeps.
    """

    #: Stem of the CO2 price path file, also the first element of a CO2 point's record.
    CO2_FILE_STEM = "co2_price_paths"
    #: Key of the EU-wide segments in the CO2 price path file.
    CO2_SHARED_KEY = "eu_shared"

    #: Default on-disk location of the shipped cost database.
    DEFAULT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cost_database")

    def __init__(self, base_path: Optional[str] = None) -> None:
        """Load the database from `base_path` (default: the shipped ``hisim/cost_database``).

        ``sources.json`` is mandatory, since every entry's `source_ids` are validated against it.

        Raises:
            CostDataError: If the directory has no ``sources.json``, or any file in it is malformed, cites an unknown
                or no source, or violates a field constraint (non-positive service life, unknown `per_unit`, a cost
                share outside [0, 1], a maintenance rate outside [0, 1]).
        """
        self.base_path = base_path or CostDatabase.DEFAULT_PATH
        sources_path = os.path.join(self.base_path, "sources.json")
        if not os.path.isfile(sources_path):
            raise CostDataError(f"Cost database at {self.base_path} has no sources.json (§3.10).")
        self.sources = SourceRegistry.load(sources_path)
        self.devices: Dict[str, List[DeviceEntry]] = {}  # country -> entries
        self.energy_prices: Dict[str, List[EnergyPriceEntry]] = {}
        self.co2_price_paths: Dict[Tuple[str, str], Co2PricePath] = {}
        self.escalation_defaults: Dict[str, EscalationDefaults] = {}
        #: Provenance records of applied scenario overlays; empty for the shipped data.
        self.overlay_records: List[ParameterProvenance] = []
        self._load_all()

    # ------------------------------------------------------------------ loading

    def _load_all(self) -> None:
        """Load every recognized data file of the directory, chosen by file-name prefix.

        The country of a device or price file is its file-name suffix. Unrecognized ``.json`` files are ignored. Files
        are read in sorted order, so the entry order is reproducible.
        """
        for file_name in sorted(os.listdir(self.base_path)):
            path = os.path.join(self.base_path, file_name)
            if not file_name.endswith(".json") or not os.path.isfile(path):
                continue
            if file_name.startswith("devices_"):
                country = file_name[len("devices_"):-len(".json")]
                self.devices[country] = self._load_devices(path, file_name)
            elif file_name.startswith("energy_prices_"):
                country = file_name[len("energy_prices_"):-len(".json")]
                self.energy_prices[country] = self._load_energy_prices(path, file_name)
            elif file_name == f"{CostDatabase.CO2_FILE_STEM}.json":
                self._load_co2_price_paths(path)
            elif file_name.startswith("escalation_defaults_"):
                country = file_name[len("escalation_defaults_"):-len(".json")]
                self.escalation_defaults[country] = self._load_escalation_defaults(path, country)

    def _load_devices(self, path: str, file_name: str) -> List[DeviceEntry]:
        """Parse one ``devices_<COUNTRY>.json`` into validated `DeviceEntry` rows.

        Each row must state a provenance block with resolvable sources for every field `DeviceEntry.provenance_keys`
        names (`_read_field_evidence`) and its `price_scope`. Monetary
        fields may be a bare number (an exact band) or a band (minimum, best estimate, maximum). Six constraints are
        enforced: service life must be positive, `per_unit` must be a known unit, a stated `embodied_co2.per_unit` must
        equal it, `energy_related_cost_share` must lie in [0, 1], `maintenance_rate_per_year` must lie in [0, 1], and
        the price has to follow the size as `DeviceEntry.check_size_law` says.
        Optional fields default to zero cost, share 1.0 and no override.

        Args:
            path: Absolute path of the file.
            file_name: Its base name, stored on every entry as `data_file` for provenance.

        Returns:
            The entries in file order; several rows per `component_type` are normal and are selected by
                `valid_from_year`.

        Raises:
            CostDataError: On an unknown component type, a missing or unresolvable source, a missing or invalid
                evidence statement or price scope, a malformed band, or a violated constraint, including a maintenance
                rate above one.
        """
        with open(path, encoding="utf-8") as file:
            raw = json.load(file)
        entries = []
        for item in raw.get("entries", []):
            context = f"{file_name}:{item.get('component_type')}@{item.get('valid_from_year')}"
            component_type = _component_type_from_name(item["component_type"], context)
            evidence = self._read_field_evidence(item, DeviceEntry.provenance_keys(), context)
            # Checked for every row; no calculation reads the scope, the ledger records it beside the price.
            price_scope = PriceScope.from_field(item, "price_scope", context)
            specific_investment_raw = item["specific_investment"]
            entry = DeviceEntry(
                component_type=component_type,
                valid_from_year=int(item["valid_from_year"]),
                specific_investment=UncertainValue.from_json(
                    specific_investment_raw["value"], context=f"{context}.specific_investment"
                ),
                per_unit=specific_investment_raw.get("per_unit"),
                scaling_exponent=item.get("scaling_exponent"),
                fixed_installation_cost_in_euro=_uncertainty_band(item, "fixed_installation_cost_in_euro", context, default=0.0),
                planning_cost_in_euro=_uncertainty_band(item, "planning_cost_in_euro", context, default=0.0),
                removal_cost_in_euro=_uncertainty_band(item, "removal_cost_in_euro", context, default=0.0),
                maintenance_rate_per_year=_uncertainty_band(item, "maintenance_rate_per_year", context, default=0.0),
                fixed_operation_cost_in_euro_per_year=_uncertainty_band(
                    item, "fixed_operation_cost_in_euro_per_year", context, default=0.0
                ),
                service_life_in_years=float(item["service_life_in_years"]),
                embodied_co2_value=float((item.get("embodied_co2") or {}).get("value", 0.0)),
                embodied_co2_per_unit=(item.get("embodied_co2") or {}).get("per_unit"),
                vat_rate=float(item.get("vat_rate", 0.0)),
                provenance=evidence.fields,
                energy_related_cost_share=_uncertainty_band(item, "energy_related_cost_share", context, default=1.0),
                anyway_threshold_years_override=(
                    float(item["anyway_threshold_years_override"])
                    if item.get("anyway_threshold_years_override") is not None
                    else None
                ),
                price_basis=item.get("price_basis", "NET"),
                notes=item.get("notes"),
                data_file=file_name,
                price_scope=price_scope,
                reference_size=DeviceEntry.reference_size_from(specific_investment_raw, context),
            )
            entry.check_size_law(context)
            if entry.service_life_in_years <= 0:
                raise CostDataError(f"{context}: service_life_in_years must be > 0.")
            DeviceEntry.check_maintenance_rate_per_year(
                entry.maintenance_rate_per_year, f"{context}.maintenance_rate_per_year"
            )
            if entry.per_unit not in DeviceEntry.PER_UNIT_TO_SIZE_UNIT:
                raise CostDataError(f"{context}: unknown per_unit {entry.per_unit!r}.")
            if "embodied_co2" in item:
                DeviceEntry.check_embodied_co2_per_unit(entry.per_unit, entry.embodied_co2_per_unit, context)
            DeviceEntry.check_energy_related_cost_share(entry.energy_related_cost_share, context)
            entries.append(entry)
        return entries

    def _load_energy_prices(self, path: str, file_name: str) -> List[EnergyPriceEntry]:
        """Parse one ``energy_prices_<COUNTRY>.json`` into `EnergyPriceEntry` rows.

        Each row holds a working price and a standing charge, the emission factor and `co2_price_exposure` for the CO2
        accounting, `tax_and_levy_share` for the macroeconomic view, and `quantity_unit`, since a price may be quoted
        per liter or per ton. A feed-in row may also state its `feed_in_kind`. The rule that a working price excludes
        the explicit carbon price is not checked here.

        Args:
            path: Absolute path of the file.
            file_name: Its base name, stored on every entry for provenance.

        Returns:
            The entries in file order; the `(carrier, year)` lookup selects between them.

        Raises:
            CostDataError: On an unknown carrier, a missing or unresolvable source, a missing, unknown or invalid
                provenance block, a malformed band, or a `feed_in_kind` a row cannot state.
        """
        with open(path, encoding="utf-8") as file:
            raw = json.load(file)
        entries = []
        for item in raw.get("entries", []):
            context = f"{file_name}:{item.get('carrier')}@{item.get('year')}"
            carrier = _energy_carrier_from_name(item.get("carrier"), context)
            evidence = self._read_field_evidence(item, EnergyPriceEntry.provenance_keys_for(carrier), context)
            entries.append(
                EnergyPriceEntry(
                    carrier=carrier,
                    year=int(item["year"]),
                    working_price_in_euro_per_kwh=_uncertainty_band(item, "working_price_in_euro_per_kwh", context),
                    standing_charge_in_euro_per_year=_uncertainty_band(item, "standing_charge_in_euro_per_year", context, 0.0),
                    grid_exit_fee_in_euro=_uncertainty_band(item, "grid_exit_fee_in_euro", context, 0.0),
                    emission_factor_in_kg_per_kwh=float(item.get("emission_factor_in_kg_per_kwh", 0.0)),
                    co2_price_exposure=float(item.get("co2_price_exposure", 0.0)),
                    tax_and_levy_share=float(item.get("tax_and_levy_share", 0.0)),
                    quantity_unit=item.get("quantity_unit", "kWh"),
                    provenance=evidence.fields,
                    notes=item.get("notes"),
                    data_file=file_name,
                    feed_in_kind=_feed_in_kind_of_row(item, carrier, context),
                    calorific_basis=_calorific_basis_of_row(item, carrier, context),
                )
            )
        return entries

    def _load_co2_price_paths(self, path: str) -> None:
        """Load the named carbon-price paths into `self.co2_price_paths`, keyed by `(country, name)`.

        A path is a list of (year, EUR/t) points per country and scenario name (`low`, `central`, `high`); downstream,
        the last point at or before a year applies. Segments shared by all EU states live once under `eu_shared` and
        are pulled in by `include_eu_shared`; each segment states its own sources and evidence, so a point keeps the
        statement of the segment it comes from (`Co2PricePath.segment_by_year`). Points are sorted after merging.

        Raises:
            CostDataError: On a missing or unresolvable source, a missing or invalid evidence statement of a path or a
                segment, an `include_eu_shared` reference to an unknown segment, or a year defined twice in one path.
        """
        with open(path, encoding="utf-8") as file:
            raw = json.load(file)
        shared: Dict[str, Tuple[List[Tuple[int, float]], Co2PriceSegment]] = {}
        for name, segment_definition in (raw.get("eu_shared") or {}).items():
            location = f"{self.CO2_SHARED_KEY}/{name}"
            shared[name] = (self._co2_points(segment_definition), self._co2_segment(segment_definition, location))
        for country, paths in (raw.get("countries") or {}).items():
            for name, definition in paths.items():
                own = self._co2_segment(definition, f"{country}/{name}")
                points = self._co2_points(definition)
                segment_by_year = {year: own for year, _ in points}
                for include in definition.get("include_eu_shared", []):
                    if include not in shared:
                        raise CostDataError(f"co2_price_paths.json:{own.location}: unknown eu_shared segment {include!r}.")
                    shared_points, segment = shared[include]
                    overlap = sorted(set(segment_by_year) & {year for year, _ in shared_points})
                    if overlap:
                        raise CostDataError(
                            f"co2_price_paths.json:{own.location}: the years {overlap} are defined both by the path and by "
                            f"eu_shared segment {include!r}; each year needs one point."
                        )
                    points.extend(shared_points)
                    segment_by_year.update({year: segment for year, _ in shared_points})
                self.co2_price_paths[(country, name)] = Co2PricePath(
                    country=country, name=name, points=sorted(points), source_ids=own.statement.source_ids, segment_by_year=segment_by_year
                )

    @staticmethod
    def _co2_points(definition: Dict[str, Any]) -> List[Tuple[int, float]]:
        """Return the points of a CO2 path or segment as sorted ``(year, EUR/t)`` pairs, e.g. ``[(2027, 85.0)]``."""
        return sorted((int(year), float(price)) for year, price in (definition.get("points") or {}).items())

    def _co2_segment(self, definition: Dict[str, Any], location: str) -> Co2PriceSegment:
        """Read the evidence statement of a CO2 path or an `eu_shared` segment and resolve its sources.

        Raises:
            CostDataError: If the statement is missing or invalid or cites an unknown source.
        """
        context = f"co2_price_paths.json:{location}"
        evidence = RowEvidence.from_row(definition, context)
        self.sources.resolve_evidence(evidence, context)
        return Co2PriceSegment(location=location, statement=evidence.statement)

    def _read_field_evidence(self, item: Dict[str, Any], field_names: Sequence[str], context: str) -> FieldEvidence:
        """Read a row's provenance blocks and resolve their sources against the registry.

        Every device, price and escalation row goes through here, so a row without a block for one of `field_names`,
        a block without `source_ids`, `evidence_class` or `author`, or a band without `band_basis` fails the load.

        Raises:
            CostDataError: If a block is missing, unknown or invalid, or cites an unknown source or one that cannot
                back its class.
        """
        evidence = FieldEvidence.from_row(item, field_names, context)
        self.sources.resolve_evidence(evidence, context)
        return evidence

    def _load_escalation_defaults(self, path: str, country: str) -> EscalationDefaults:
        """Parse one ``escalation_defaults_<COUNTRY>.json``: the carrier and asset-class rates and their two blocks.

        Raises:
            CostDataError: On a missing, unknown or invalid provenance block, an unresolvable source or an unknown
                asset class.
        """
        with open(path, encoding="utf-8") as file:
            raw = json.load(file)
        context = f"escalation_defaults_{country}.json"
        evidence = self._read_field_evidence(raw, EscalationDefaults.provenance_keys(), context)
        carrier_rates = {
            EnergyCarrier(carrier): float(rate) for carrier, rate in (raw.get("carriers") or {}).items()
        }
        asset_class_rates = {
            _component_type_from_name(name, context): float(rate)
            for name, rate in (raw.get("asset_classes") or {}).items()
        }
        return EscalationDefaults(
            country=country,
            carrier_rates=carrier_rates,
            asset_class_rates=asset_class_rates,
            provenance=evidence.fields,
        )

    # ------------------------------------------------------------------ lookups

    def get_device_entry(self, component_type: ComponentType, year: int, country: str) -> DeviceEntry:
        """Return the device entry with the greatest `valid_from_year` <= year.

        This raw lookup records no provenance, so it is for code that inspects data (checks, audit tables); pricing
        code calls :meth:`resolve_device_entry`. A year before the earliest row is rejected, not extrapolated.

        Args:
            component_type: The asset class to price.
            year: The price basis year, not necessarily the simulated year.
            country: Country code, the ``devices_<COUNTRY>.json`` suffix.

        Returns:
            The single applicable entry.

        Raises:
            CostDataError: If the country has no device file, or no entry of that type is valid in that year; the
                message lists the available years.
        """
        if country not in self.devices:
            raise CostDataError(f"No device cost data for country {country!r} in {self.base_path}.")
        candidates = [
            entry
            for entry in self.devices[country]
            if entry.component_type == component_type and entry.valid_from_year <= year
        ]
        if not candidates:
            available = sorted(
                entry.valid_from_year for entry in self.devices[country] if entry.component_type == component_type
            )
            raise CostDataError(
                f"No device entry for {component_type.value!r} in {country} valid at {year} "
                f"(available valid_from years: {available or 'none'})."
            )
        return max(candidates, key=lambda entry: entry.valid_from_year)

    def has_device_entry(self, component_type: ComponentType, country: str) -> bool:
        """Return whether any entry exists for the type and country, in any year (coverage check)."""
        return any(entry.component_type == component_type for entry in self.devices.get(country, []))

    def earliest_device_year(self, country: str) -> Optional[int]:
        """Return the earliest `valid_from_year` of any device entry of the country, or None without data.

        The price-basis-year policy uses it to find a covered year when the simulation year predates the data.
        """
        years = [entry.valid_from_year for entry in self.devices.get(country, [])]
        return min(years) if years else None

    #: kWh per liter of diesel. Diesel has no `PhysicsConfig` row, so the conversion uses the same 9.8 kWh/l that
    #: `components/generic_car.py` uses to turn simulated liters into kWh; pricing must agree with the model.
    DIESEL_ENERGY_CONTENT_IN_KWH_PER_LITER = 9.8

    #: The fuel each fuel carrier is, for its heating value and its calorific basis (`CalorificBasis.reported_for`).
    #: A carrier missing here burns nothing: electricity, its feed-in and district heating.
    FUEL_LOAD_TYPES: ClassVar[Mapping[EnergyCarrier, LoadTypes]] = MappingProxyType(
        {
            EnergyCarrier.NATURAL_GAS: LoadTypes.GAS,
            EnergyCarrier.HYDROGEN: LoadTypes.GREEN_HYDROGEN,
            # LPG is burned by the simulated gas boiler and its row quotes kWh, on the gross calorific value as natural gas.
            EnergyCarrier.LPG: LoadTypes.GAS,
            EnergyCarrier.HEATING_OIL: LoadTypes.OIL,
            EnergyCarrier.PELLETS: LoadTypes.PELLETS,
            EnergyCarrier.WOOD_CHIPS: LoadTypes.WOOD_CHIPS,
            EnergyCarrier.DIESEL: LoadTypes.DIESEL,
        }
    )

    #: Entry fields quoted per native billing quantity and therefore divided by the energy content; everything else
    #: on the row is per year, one-off or dimensionless.
    CONVERTED_PRICE_FIELDS = ("working_price_in_euro_per_kwh", "emission_factor_in_kg_per_kwh")

    def energy_content_of(self, entry: EnergyPriceEntry) -> Optional[EnergyContent]:
        """Return the energy content of one native billing unit of a fuel-quoted row, or None if it is already per kWh.

        Heating values come from `components.configuration.PhysicsConfig`, on the calorific basis HiSim reports the
        fuel on (`CalorificBasis.reported_for`, the net calorific value for oil, pellets and wood chips), the one the
        boilers and meters report their kWh on, so a bill matches the physics that produced its kWh. Diesel per liter uses
        `DIESEL_ENERGY_CONTENT_IN_KWH_PER_LITER`. The import happens at call time so that `hisim.economics` stays
        importable without `hisim.components`.

        Args:
            entry: The price row as shipped; its `quantity_unit` says how it is quoted.

        Returns:
            The energy content of one native unit, or None when `quantity_unit` is "kWh".

        Raises:
            CostDataError: If the unit cannot be converted: an unknown unit, or a carrier with no heating value.
        """
        unit = entry.quantity_unit.strip().lower()
        if unit in ("kwh", ""):
            return None
        if unit not in ("liter", "ton"):
            raise CostDataError(
                f"Energy price entry {entry.entry_key}: quantity_unit {entry.quantity_unit!r} is "
                "neither 'kWh', 'liter' nor 'ton', so the quote cannot be converted to EUR/kWh."
            )
        if entry.carrier == EnergyCarrier.DIESEL and unit == "liter":
            return EnergyContent(
                quantity_unit="liter",
                unit_symbol="l",
                kwh_per_quantity_unit=self.DIESEL_ENERGY_CONTENT_IN_KWH_PER_LITER,
                source_label="HiSim generic_car diesel heating value",
            )
        # Deferred import: `hisim.economics` must stay importable without `hisim.components`.
        from hisim.components.configuration import PhysicsConfig  # pylint: disable=import-outside-toplevel

        convertible_carriers = (EnergyCarrier.HEATING_OIL, EnergyCarrier.PELLETS, EnergyCarrier.WOOD_CHIPS)
        if entry.carrier not in convertible_carriers:
            raise CostDataError(
                f"Energy price entry {entry.entry_key}: no heating value per {unit} is known for "
                f"{entry.carrier.value}, so its {entry.quantity_unit} quote cannot be converted "
                "to EUR/kWh."
            )
        load_type = self.FUEL_LOAD_TYPES[entry.carrier]
        physics = PhysicsConfig.get_properties_for_energy_carrier(load_type)
        is_gross = CalorificBasis.reported_for(load_type) == CalorificBasis.GROSS
        heating_value_in_joule_per_m3 = (
            physics.higher_heating_value_in_joule_per_m3 if is_gross else physics.lower_heating_value_in_joule_per_m3
        )
        if unit == "liter":
            kwh_per_unit = heating_value_in_joule_per_m3 / 3.6e9  # J/m3 -> kWh/l
        else:
            kwh_per_unit = heating_value_in_joule_per_m3 / physics.density_in_kg_per_m3 * 1000.0 / 3.6e6  # -> kWh/t
        return EnergyContent(
            quantity_unit=unit,
            unit_symbol="l" if unit == "liter" else "t",
            kwh_per_quantity_unit=kwh_per_unit,
            source_label=f"PhysicsConfig {load_type.name}",
        )

    def get_energy_price(self, carrier: EnergyCarrier, year: int, country: str) -> EnergyPriceEntry:
        """Return the price entry with the greatest year <= the requested year, in EUR/kWh.

        Records no provenance; pricing code calls :meth:`resolve_energy_price`. The engine reads this entry once, for
        the price basis year, and then escalates it over the horizon. Rows quoted per ton or per liter
        are returned as a copy whose working price and emission factor are divided by the energy content
        (:meth:`energy_content_of`), with `converted_from` recording the division; the stored row is unchanged.

        Args:
            carrier: The energy carrier billed at the system boundary (`ELECTRICITY_FEED_IN` holds the feed-in
                remuneration as its working price).
            year: The price basis year.
            country: Country code, the ``energy_prices_<COUNTRY>.json`` suffix.

        Returns:
            The single applicable entry, in EUR/kWh and kg/kWh.

        Raises:
            CostDataError: If the country has no price file, no entry for the carrier is valid in that year, or the
                row's unit has no known energy content.
        """
        if country not in self.energy_prices:
            raise CostDataError(f"No energy price data for country {country!r} in {self.base_path}.")
        candidates = [
            entry for entry in self.energy_prices[country] if entry.carrier == carrier and entry.year <= year
        ]
        if not candidates:
            raise CostDataError(f"No energy price entry for {carrier.value} in {country} valid at {year}.")
        entry = max(candidates, key=lambda entry: entry.year)
        content = self.energy_content_of(entry)
        return entry if content is None else entry.in_euro_per_kwh(content)

    def has_energy_price(self, carrier: EnergyCarrier, country: str) -> bool:
        """Return whether any price entry exists for the carrier and country, in any year.

        `evaluator.resolve_check` uses it to report a carrier the meters billed but the dataset never priced before the
        simulation starts.
        """
        return any(entry.carrier == carrier for entry in self.energy_prices.get(country, []))

    def get_co2_price_path(self, country: str, scenario: str) -> Optional[Co2PricePath]:
        """Return the named CO2-price path, or None for scenario ``"none"``.

        ``"none"`` turns carbon pricing off. The path prices the ENERGY_CO2_PRICE part of the energy bill; it is
        unrelated to the macroeconomic CO2 damage cost.

        Raises:
            CostDataError: If `scenario` is not ``"none"`` and no path of that name exists for the country.
        """
        if scenario == "none":
            return None
        key = (country, scenario)
        if key not in self.co2_price_paths:
            raise CostDataError(f"No CO2 price path {scenario!r} for country {country!r}.")
        return self.co2_price_paths[key]

    def get_escalation_defaults(self, country: str) -> EscalationDefaults:
        """Return the country's escalation defaults, or empty defaults if no file ships for the country.

        This is the middle step of the fallback (explicit `EconomicParameters` value, then this file, then the
        general escalation rate), so a missing file is not an error.
        """
        return self.escalation_defaults.get(country, EscalationDefaults(country=country))

    # ------------------------------------------------------------------ resolved entries

    def resolve_device_entry(
        self,
        component_type: ComponentType,
        year: int,
        country: str,
        ledger: ProvenanceLedger,
        fields: Sequence[str],
    ) -> ResolvedDeviceEntry:
        """Return the device entry and record the provenance of the fields the caller will price from.

        Resolving and recording in one step means an entry cannot reach a calculation without its provenance.

        Args:
            component_type: Asset class to resolve.
            year: Price basis year.
            country: Country code.
            ledger: The evaluation's provenance ledger; one record per named field is added.
            fields: Entry attribute names the caller will price from, in recording order.

        Returns:
            The entry paired with the ledger id of each named field.
        """
        entry = self.get_device_entry(component_type, year, country)
        return ResolvedDeviceEntry(
            entry=entry,
            provenance_by_field={
                parameter_field: self.provenance_for_device(entry, ledger, parameter_field)
                for parameter_field in fields
            },
        )

    def resolve_energy_price(
        self,
        carrier: EnergyCarrier,
        year: int,
        country: str,
        ledger: ProvenanceLedger,
        fields: Sequence[str],
    ) -> ResolvedPriceEntry:
        """Return the energy price entry and record the provenance of the named fields in one step.

        The energy counterpart of :meth:`resolve_device_entry`; `calculators/energy.py` calls it once per carrier. The
        entry is the EUR/kWh one (see :meth:`get_energy_price`); for a converted row the record's value is the
        converted figure and its `detail` names the native quote and the heating value used.
        """
        entry = self.get_energy_price(carrier, year, country)
        return ResolvedPriceEntry(
            entry=entry,
            provenance_by_field={
                parameter_field: self.provenance_for_price(entry, ledger, parameter_field)
                for parameter_field in fields
            },
        )

    # ------------------------------------------------------------------ provenance helpers

    def provenance_for_device(self, entry: DeviceEntry, ledger: ProvenanceLedger, parameter_field: str) -> int:
        """Add a DATABASE_ENTRY provenance record for one field of a device entry and return its id.

        The record carries the field's provenance block and unit (`database_record`). Values that are not a band,
        float or string are stringified so the ledger can be serialized.

        Returns:
            The interned ledger id, stored on the cash-flow entries the field contributed to.
        """
        value: Any = getattr(entry, parameter_field, None)
        if not isinstance(value, (UncertainValue, float, str)):
            value = str(value)
        return ledger.record(self.database_record(entry, parameter_field, value, entry.size_law_detail(parameter_field)))

    @staticmethod
    def database_record(
        entry: Union[DeviceEntry, EnergyPriceEntry], parameter_field: str, value: Union[UncertainValue, float, str], detail: Optional[str]
    ) -> ParameterProvenance:
        """Return the DATABASE_ENTRY record of one field of a device or price entry, with its provenance block.

        Example: the specific investment of `devices_DE.HEAT_PUMP@2024` becomes the record
        ``devices_DE.HEAT_PUMP@2024.specific_investment`` = 1600 EUR/kW, citing that block's sources, class and author,
        and the row's `price_scope`, which only a device's specific investment carries. A field the file stores under
        another key is named by that key: `embodied_co2_value` is recorded as ``devices_DE.HEAT_PUMP@2024.embodied_co2``
        in kg/kW, as the row names it.

        Args:
            entry: The entry the value was read from.
            parameter_field: The dataclass field read, e.g. "service_life_in_years".
            value: The value as the ledger stores it.
            detail: The record's explanation, e.g. a unit conversion; None if there is none.

        Returns:
            The record, not yet interned.

        Raises:
            CostDataError: If the entry has no provenance block or no unit for the field.
        """
        statement: EvidenceStatement = entry.statement_for(parameter_field)
        return ParameterProvenance(
            parameter=f"{entry.entry_key}.{entry.FILE_KEY_OF_FIELD.get(parameter_field, parameter_field)}",
            value=value,
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file=f"{entry.data_file}#{entry.entry_key}",
            source_ids=statement.source_ids,
            detail=detail,
            unit=entry.unit_of(parameter_field),
            evidence_class=statement.evidence_class,
            author=statement.authorship.author,
            checked=statement.authorship.checked,
            band_basis=statement.band_basis,
            derivation=statement.derivation,
            price_scope=entry.price_scope if isinstance(entry, DeviceEntry) and parameter_field == "specific_investment" else None,
        )

    def conversion_detail(self, entry: EnergyPriceEntry, parameter_field: str) -> Optional[str]:
        """Return the audit sentence for a field that was divided by an energy content, else None.

        Example: "300 EUR/t ÷ 5000 kWh/t = 0.06 EUR/kWh (LHV: PhysicsConfig PELLETS)". It keeps the native quote
        visible in ``cost_provenance.json`` although the recorded value is in EUR/kWh.

        Args:
            entry: A price entry; only one with `converted_from` set gets a sentence.
            parameter_field: The field being recorded; only the fields in `CONVERTED_PRICE_FIELDS` get a sentence.

        Returns:
            The detail string, or None. Bands are described by their best estimate.
        """
        content = entry.converted_from
        if content is None or parameter_field not in self.CONVERTED_PRICE_FIELDS:
            return None
        converted: Any = getattr(entry, parameter_field)
        converted_value = converted.best_estimate if isinstance(converted, UncertainValue) else float(converted)
        native_value = converted_value * content.kwh_per_quantity_unit
        numerator_unit = "EUR" if parameter_field.startswith("working_price") else "kg"
        symbol = content.unit_symbol
        return (
            f"{native_value:.6g} {numerator_unit}/{symbol} ÷ "
            f"{content.kwh_per_quantity_unit:.6g} kWh/{symbol} = "
            f"{converted_value:.6g} {numerator_unit}/kWh (LHV: {content.source_label})"
        )

    @staticmethod
    def co2_price_record(path: Co2PricePath, year: int) -> ParameterProvenance:
        """Return the DATABASE_ENTRY record of the CO2 path point that prices a calendar year.

        The point is the path's last point at or before the year (`Co2PricePath.point_at`); the record carries the
        statement of the segment the point comes from. Example: the German central path prices 2030 at the 2030
        point of the shared EU segment, recorded as ``co2_price_paths.eu_shared.ets2_central@2030`` = 120 EUR/t with
        that segment's sources.

        Args:
            path: The CO2 price path the evaluation prices carbon with.
            year: The calendar year of the emission.

        Returns:
            The record, not yet interned.

        Raises:
            CostDataError: If the year lies before the path's first point (its price of 0 rests on no point), or the
                path does not say which segment the point comes from.
        """
        point = path.point_at(year)
        if point is None or point[0] not in path.segment_by_year:
            raise CostDataError(f"CO2 price path {path.country}/{path.name} has no recorded point at or before {year}.")
        segment = path.segment_by_year[point[0]]
        statement = segment.statement
        return ParameterProvenance(
            parameter=f"{CostDatabase.CO2_FILE_STEM}.{segment.location.replace('/', '.')}@{point[0]}",
            value=point[1],
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file=f"{CostDatabase.CO2_FILE_STEM}.json#{segment.location}",
            source_ids=statement.source_ids,
            unit=Co2PricePath.UNIT,
            evidence_class=statement.evidence_class,
            author=statement.authorship.author,
            checked=statement.authorship.checked,
            band_basis=statement.band_basis,
            derivation=statement.derivation,
        )

    def provenance_for_co2_price(self, path: Co2PricePath, year: int, ledger: ProvenanceLedger) -> int:
        """Record the CO2 path point that prices a calendar year (`co2_price_record`) and return its ledger id."""
        return ledger.record(self.co2_price_record(path, year))

    def provenance_for_price(self, entry: EnergyPriceEntry, ledger: ProvenanceLedger, parameter_field: str) -> int:
        """Add a DATABASE_ENTRY provenance record for one field of an energy price entry and return its id.

        Same provenance block, unit and return value as :meth:`provenance_for_device`. The record's `detail`
        describes the unit conversion of a row quoted per ton or per liter (:meth:`conversion_detail`). The feed-in
        kind is recorded as its plain string, e.g. "MARKET_LINKED".
        """
        value: Any = getattr(entry, parameter_field, None)
        if isinstance(value, FeedInKind):
            value = value.value
        if not isinstance(value, (UncertainValue, float, str)):
            value = str(value)
        return ledger.record(self.database_record(entry, parameter_field, value, self.conversion_detail(entry, parameter_field)))

    # ------------------------------------------------------------------ scenario overlays (§4.6)

    #: EconomicParameters fields that must not be swept.
    NON_SWEEPABLE_FIELDS = ("cost_database_path", "subsidy_catalog_path", "country")

    def with_overlays(self, overlays: Dict[str, Any], scenario_id: str) -> "CostDatabase":
        """Return a copy of the database with individual datapoints overlaid.

        Example: ``{"devices_DE.HEAT_PUMP.specific_investment": 900}`` changes the specific investment of every heat
        pump row; ``devices_DE.HEAT_PUMP@2030.specific_investment`` pins one row. Everything not named keeps the
        shipped value. Each applied overlay is recorded in `overlay_records` as a SCENARIO_OVERLAY provenance record.
        Values are in the unit the file uses (e.g. EUR/t for pellets), since the EUR/kWh conversion happens later at
        lookup.

        Args:
            overlays: Dotted path to new value. `None` values are skipped, meaning "as shipped".
            scenario_id: Id of the scenario being built; stored in every provenance record.

        Returns:
            A new database. The source registry, CO2 paths and escalation defaults are shared; device and price entries
                are copied. The receiver is unchanged.

        Raises:
            CostDataError: On an unknown file stem, a path that is not ``<stem>.<entry>.<field>``, a path matching no
                entry, a field the entry lacks, or a field that may not be overlaid.
        """
        clone = copy.copy(self)
        clone.devices = {country: [copy.copy(entry) for entry in entries] for country, entries in self.devices.items()}
        clone.energy_prices = {
            country: [copy.copy(entry) for entry in entries] for country, entries in self.energy_prices.items()
        }
        clone.overlay_records = []
        for path, value in overlays.items():
            if value is None:
                continue
            # `clone` is a copy of `self`, i.e. the very class this method belongs to, so the
            # protected call is internal; pylint only sees an access on a foreign name.
            clone._apply_overlay(path, value, scenario_id)  # pylint: disable=protected-access
        return clone

    def _apply_overlay(self, path: str, value: Any, scenario_id: str) -> None:
        """Apply one dotted overlay path in place; called only on the copy made by :meth:`with_overlays`.

        The path is ``<file_stem>.<entry>[@year].<field>``: the stem carries the country (``devices_DE``), the entry is
        a `ComponentType` name or value for device files and an `EnergyCarrier` value for price files. Without
        ``@year`` every matching row is overlaid.

        Raises:
            CostDataError: On a malformed path, an unknown file stem, or a path matching no entry.
        """
        parts = path.split(".")
        if len(parts) != 3:
            raise CostDataError(
                f"Overlay path {path!r} must have the form <file_stem>.<entry>.<field> (optionally <entry>@year)."
            )
        stem, entry_name, field_name = parts
        year_pin: Optional[int] = None
        if "@" in entry_name:
            entry_name, year_str = entry_name.split("@", 1)
            year_pin = int(year_str)
        if stem.startswith("devices_"):
            country = stem[len("devices_"):]
            component_type = _component_type_from_name(entry_name, f"overlay {path}")
            entries = [
                entry
                for entry in self.devices.get(country, [])
                if entry.component_type == component_type and (year_pin is None or entry.valid_from_year == year_pin)
            ]
            if not entries:
                raise CostDataError(f"Overlay {path!r}: no matching device entry.")
            self._overlay_entries(entries, field_name, value, path, scenario_id)
        elif stem.startswith("energy_prices_"):
            country = stem[len("energy_prices_"):]
            carrier = EnergyCarrier(entry_name)
            entries = [
                entry
                for entry in self.energy_prices.get(country, [])
                if entry.carrier == carrier and (year_pin is None or entry.year == year_pin)
            ]
            if not entries:
                raise CostDataError(f"Overlay {path!r}: no matching energy price entry.")
            self._overlay_entries(entries, field_name, value, path, scenario_id)
        else:
            raise CostDataError(f"Overlay {path!r}: unknown data file stem {stem!r}.")

    def _overlay_entries(self, entries: list, field_name: str, value: Any, path: str, scenario_id: str) -> None:
        """Write one overlaid value into every matched entry and record its provenance.

        The sets below are the fields a scenario may overlay. Band fields are parsed with `UncertainValue.from_json` (a
        bare number becomes an exact band); scalar fields are coerced to float. Overlaying `service_life_in_years` logs
        a warning, because it changes the replacement years and the timeline must be rebuilt per scenario. One
        SCENARIO_OVERLAY record is added per path, not per entry.

        Raises:
            CostDataError: If an entry lacks the field, the field may not be overlaid, or a maintenance-rate or
                energy-related-cost-share overlay leaves [0, 1] in any band slot.
        """
        band_fields_device = {
            "specific_investment",
            "fixed_installation_cost_in_euro",
            "planning_cost_in_euro",
            "removal_cost_in_euro",
            "maintenance_rate_per_year",
            "fixed_operation_cost_in_euro_per_year",
            "energy_related_cost_share",
        }
        band_fields_price = {
            "working_price_in_euro_per_kwh",
            "standing_charge_in_euro_per_year",
            "grid_exit_fee_in_euro",
        }
        scalar_fields = {
            "service_life_in_years",
            "emission_factor_in_kg_per_kwh",
            "co2_price_exposure",
            "tax_and_levy_share",
            "vat_rate",
            "scaling_exponent",
            "anyway_threshold_years_override",
        }
        # Subsidy levels are not device data and cannot be overlaid here: they are swept through the subsidy
        # catalog and the perspective's subsidy mode (§5.5). Scenarios that need "no subsidies" use
        # SubsidyMode.none().
        for entry in entries:
            if not hasattr(entry, field_name):
                raise CostDataError(f"Overlay {path!r}: entry has no field {field_name!r}.")
            if field_name in band_fields_device or field_name in band_fields_price:
                new_value: Any = UncertainValue.from_json(value, context=path)
                if field_name == "maintenance_rate_per_year":
                    DeviceEntry.check_maintenance_rate_per_year(new_value, path)
                elif field_name == "energy_related_cost_share":
                    DeviceEntry.check_energy_related_cost_share(new_value, path)
            elif field_name in scalar_fields:
                new_value = float(value)
                if field_name == "service_life_in_years":
                    log.warning(
                        f"Scenario overlay {path!r} changes a service life — timeline structure is "
                        "rebuilt per scenario for this axis (slower, §4.6)."
                    )
            else:
                raise CostDataError(f"Overlay {path!r}: field {field_name!r} is not overlayable.")
            setattr(entry, field_name, new_value)
        self.overlay_records.append(
            ParameterProvenance(
                parameter=path,
                value=UncertainValue.from_json(value, context=path)
                if not isinstance(value, str)
                else value,
                origin=ParameterOrigin.SCENARIO_OVERLAY,
                detail=scenario_id,
                unit=entries[0].unit_of(field_name) if not isinstance(value, str) else None,
                source_text=f"scenario overlay {scenario_id}",
            )
        )
