"""Tariff catalog loaders, JSON codecs, resolver, and the pure billing engine.

The pure tariff contract schema, enums, protocols, and per-timestep price-selection rules live in
:mod:`hisim.contracts.tariffs`, so both the simulation-side price provider
(``hisim/components/tariff_provider.py``) and this module read the same contract types without
importing one another. This module owns catalog file reading (``cost_database/tariffs/*.json``,
``cost_database/spot_series/*.csv``), JSON serialization/deserialization with source-registry and
evidence validation, :class:`DatabaseTariffResolver`, and the pure year-1 billing engine
(:func:`apply_tariff`); escalation over the horizon lives in ``calculators/energy.py``.

Contracts loaded from ``cost_database/tariffs/*.json`` must cite ids from ``sources.json`` and carry the file's evidence
statement. Contracts built in memory (tests, worked examples, the provider's ``SYNTHETIC_TEST``) carry none and cite
sources as ``inline:<citation>``, which never appears in shipped data; the ledger records the terms of such a contract
as an in-memory definition naming the citation (`calculators/contract_terms.py`).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.tariffs import (
    SYNTHETIC_TEST_CONTRACT_ID,
    CapacityCharge,
    CapacityChargeKind,
    ControllabilityDiscount,
    ControllabilityKind,
    FeedIn,
    FeedInKind,
    ResolvedTariff,
    SupplyKind,
    TariffContract,
    TariffSupply,
    TimeOfUseBand,
    marginal_purchase_price_in_euro_per_kwh,
    synthetic_test_resolved_tariff,
    time_of_use_band_for,
)
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.facts import BillingDeterminants
from hisim.economics.sources import RowEvidence, SourceRegistry
from hisim.economics.timeline import CostCategory

#: Default location of shipped tariff contracts (``hisim/cost_database/tariffs``).
DEFAULT_TARIFFS_PATH: str = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cost_database", "tariffs"
)


# =========================================================================== catalog I/O & JSON
# Catalog loading, JSON codec and the cost-database TariffResolver; the pure schema lives in
# `hisim/contracts/tariffs.py`.


def _refuse_missing_amounts(raw: dict, contract_id: str) -> None:
    """Refuse a contract document that chooses a kind and leaves out the amount this kind charges or pays.

    Example: a capacity charge of kind ``ANNUAL_PEAK`` without ``price_in_euro_per_kw`` would bill every peak at 0 euro.
    An amount of zero is accepted when it is stated.

    Args:
        raw: The parsed contract JSON.
        contract_id: The contract's id, for the message.

    Raises:
        CostDataError: If an amount is missing; the message names the block, the kind and the field.
    """
    for block, kind, amount in (
        ("supply", SupplyKind.FLAT, "working_price_in_euro_per_kwh"),
        ("capacity_charge", CapacityChargeKind.ANNUAL_PEAK, "price_in_euro_per_kw"),
        ("capacity_charge", CapacityChargeKind.MONTHLY_PEAK, "price_in_euro_per_kw"),
        ("capacity_charge", CapacityChargeKind.PEAK_WINDOW, "price_in_euro_per_kw"),
        ("feed_in", FeedInKind.FIXED_TARIFF, "rate_in_euro_per_kwh"),
        ("feed_in", FeedInKind.MARKET_LINKED, "rate_in_euro_per_kwh"),
        ("controllability_discount", ControllabilityKind.FIXED_ANNUAL, "annual_amount_in_euro"),
        ("controllability_discount", ControllabilityKind.GRID_FEE_SHARE, "grid_fee_reduction_share"),
    ):
        stated = raw.get(block, {})
        if stated.get("kind") == kind.value and amount not in stated:
            raise CostDataError(f"Tariff {contract_id}: {block} of kind {kind.value} states no {amount}.")


def contract_from_json(raw: dict, registry: Optional[SourceRegistry] = None) -> TariffContract:
    """Parse a tariff contract from its JSON form (the tariff catalog schema).

    Used by the file loader, by ``serialization.py`` and by the data-file checks. Monetary fields may be an exact
    number or a min/best_estimate/max band. Only ``supply``, ``carrier`` and ``source_ids`` are required; an absent
    block means no capacity charge, no feed-in or no discount. A document that states an evidence class or an
    author is read with its evidence statement (`sources.RowEvidence`), a catalog file and its embedded copy in
    ``economic_inputs.json`` alike; one that states neither (a contract built in memory, an older embedded copy)
    has none.

    Args:
        raw: The parsed contract JSON.
        registry: Optional source registry; when given, cited ids are resolved immediately.

    Returns:
        The parsed contract.

    Raises:
        CostDataError: If ``source_ids`` is empty, a cited id is unknown to the registry, a part of the contract lacks
            the amount its kind charges or pays, or a stated evidence statement is incomplete or invalid.
        KeyError / ValueError: On a structurally invalid document (missing ``supply`` or ``carrier``, unknown enum
            member).
    """
    contract_id = raw.get("id", "<missing id>")
    source_ids = tuple(raw.get("source_ids", ()))
    if not source_ids:
        raise CostDataError(f"Tariff {contract_id}: source_ids are mandatory (§3.10).")
    if registry is not None:
        registry.resolve(source_ids, f"tariff {contract_id}")
    _refuse_missing_amounts(raw, contract_id)
    supply_raw = raw["supply"]
    bands = [
        TimeOfUseBand(
            name=band["name"],
            price_in_euro_per_kwh=UncertainValue.from_json(band["price_in_euro_per_kwh"]),
            weekdays=band.get("weekdays", list(range(7))),
            hours=band.get("hours", list(range(24))),
        )
        for band in supply_raw.get("bands", [])
    ]
    formula = supply_raw.get("formula", {})
    supply = TariffSupply(
        kind=SupplyKind(supply_raw["kind"]),
        working_price_in_euro_per_kwh=UncertainValue.from_json(
            supply_raw.get("working_price_in_euro_per_kwh", 0.0)
        ),
        bands=bands,
        spot_series=supply_raw.get("spot_series"),
        spot_factor=float(formula.get("spot_factor", 1.0)),
        markup_in_euro_per_kwh=UncertainValue.from_json(formula.get("markup_in_euro_per_kwh", 0.0)),
        grid_fee_in_euro_per_kwh=UncertainValue.from_json(supply_raw.get("grid_fee_in_euro_per_kwh", 0.0)),
        taxes_and_levies_in_euro_per_kwh=UncertainValue.from_json(
            supply_raw.get("taxes_and_levies_in_euro_per_kwh", 0.0)
        ),
        vat_rate=float(supply_raw.get("vat_rate", 0.0)),
    )
    capacity_raw = raw.get("capacity_charge", {"kind": "NONE"})
    capacity = CapacityCharge(
        kind=CapacityChargeKind(capacity_raw.get("kind", "NONE")),
        price_in_euro_per_kw=UncertainValue.from_json(capacity_raw.get("price_in_euro_per_kw", 0.0)),
        billing_interval_in_minutes=int(capacity_raw.get("billing_interval_in_minutes", 15)),
        window_hours=capacity_raw.get("window_hours", []),
        window_weekdays=capacity_raw.get("window_weekdays", []),
    )
    feed_in_raw = raw.get("feed_in", {"kind": "NONE"})
    feed_in = FeedIn(
        kind=FeedInKind(feed_in_raw.get("kind", "NONE")),
        rate_in_euro_per_kwh=UncertainValue.from_json(feed_in_raw.get("rate_in_euro_per_kwh", 0.0)),
        duration_in_years=int(feed_in_raw.get("duration_in_years", 20)),
        spot_factor=float(feed_in_raw.get("spot_factor", 1.0)),
        markup_in_euro_per_kwh=UncertainValue.from_json(feed_in_raw.get("markup_in_euro_per_kwh", 0.0)),
    )
    discount_raw = raw.get("controllability_discount", {"kind": "NONE"})
    discount = ControllabilityDiscount(
        kind=ControllabilityKind(discount_raw.get("kind", "NONE")),
        annual_amount_in_euro=UncertainValue.from_json(discount_raw.get("annual_amount_in_euro", 0.0)),
        grid_fee_reduction_share=float(discount_raw.get("grid_fee_reduction_share", 0.0)),
    )
    jurisdiction = raw.get("jurisdiction", {})
    return TariffContract(
        id=contract_id,
        carrier=EnergyCarrier(raw["carrier"]),
        country=jurisdiction.get("country", "DE"),
        region=jurisdiction.get("region"),
        valid_from_year=int(raw.get("valid_from_year", 0)),
        supply=supply,
        standing_charge_in_euro_per_year=UncertainValue.from_json(raw.get("standing_charge_in_euro_per_year", 0.0)),
        capacity_charge=capacity,
        feed_in=feed_in,
        controllability_discount=discount,
        source_ids=source_ids,
        is_default_contract=bool(raw.get("is_default_contract", False)),
        evidence=(
            RowEvidence.from_row(raw, f"tariff {contract_id}").statement
            if "evidence_class" in raw or "author" in raw
            else None
        ),
    )


def contract_to_json(contract: TariffContract) -> dict:
    """Serialize a contract in the catalog schema, the exact inverse of :func:`contract_from_json`.

    Embeds contracts in ``economic_inputs.json`` so a stored result can be re-priced without a catalog lookup.
    The output is a ``cost_database/tariffs/*.json`` file; its evidence statement (`evidence_class`, `author`,
    `band_basis`) is written when the contract carries one, so a re-priced result records the terms as the run did.
    """
    supply = contract.supply
    raw: Dict[str, Any] = {
        "id": contract.id,
        "carrier": contract.carrier.value,
        "jurisdiction": {"country": contract.country, "region": contract.region},
        "valid_from_year": contract.valid_from_year,
        "supply": {
            "kind": supply.kind.value,
            "working_price_in_euro_per_kwh": supply.working_price_in_euro_per_kwh.to_json(),
            "bands": [
                {
                    "name": band.name,
                    "price_in_euro_per_kwh": band.price_in_euro_per_kwh.to_json(),
                    "weekdays": list(band.weekdays),
                    "hours": list(band.hours),
                }
                for band in supply.bands
            ],
            "spot_series": supply.spot_series,
            "formula": {
                "spot_factor": supply.spot_factor,
                "markup_in_euro_per_kwh": supply.markup_in_euro_per_kwh.to_json(),
            },
            "grid_fee_in_euro_per_kwh": supply.grid_fee_in_euro_per_kwh.to_json(),
            "taxes_and_levies_in_euro_per_kwh": supply.taxes_and_levies_in_euro_per_kwh.to_json(),
            "vat_rate": supply.vat_rate,
        },
        "standing_charge_in_euro_per_year": contract.standing_charge_in_euro_per_year.to_json(),
        "capacity_charge": {
            "kind": contract.capacity_charge.kind.value,
            "price_in_euro_per_kw": contract.capacity_charge.price_in_euro_per_kw.to_json(),
            "billing_interval_in_minutes": contract.capacity_charge.billing_interval_in_minutes,
            "window_hours": list(contract.capacity_charge.window_hours),
            "window_weekdays": list(contract.capacity_charge.window_weekdays),
        },
        "feed_in": {
            "kind": contract.feed_in.kind.value,
            "rate_in_euro_per_kwh": contract.feed_in.rate_in_euro_per_kwh.to_json(),
            "duration_in_years": contract.feed_in.duration_in_years,
            "spot_factor": contract.feed_in.spot_factor,
            "markup_in_euro_per_kwh": contract.feed_in.markup_in_euro_per_kwh.to_json(),
        },
        "controllability_discount": {
            "kind": contract.controllability_discount.kind.value,
            "annual_amount_in_euro": contract.controllability_discount.annual_amount_in_euro.to_json(),
            "grid_fee_reduction_share": contract.controllability_discount.grid_fee_reduction_share,
        },
        "source_ids": list(contract.source_ids),
    }
    if contract.evidence is not None:
        raw.update({key: value for key, value in contract.evidence.to_json().items() if key != "source_ids"})
    if contract.is_default_contract:
        raw["is_default_contract"] = True
    return raw


def load_tariff_contract(contract_id: str, base_path: Optional[str] = None) -> TariffContract:
    """Load one contract by id from the tariffs directory.

    The id must equal the file's base name. The file must state its evidence class and author beside its
    `source_ids` (`sources.RowEvidence`). No source registry is passed, so citations are not resolved here;
    ``validation.validate_tariff_contracts`` checks the shipped catalog's sources.

    Args:
        contract_id: The contract id, equal to the file's base name.
        base_path: Directory to load from; defaults to the shipped ``cost_database/tariffs``.

    Returns:
        The parsed contract.

    Raises:
        CostDataError: If no file of that name exists, the file is no JSON or fails the schema checks, or its evidence
            statement is missing or invalid.
    """
    base = base_path or DEFAULT_TARIFFS_PATH
    path = os.path.join(base, f"{contract_id}.json")
    if not os.path.isfile(path):
        raise CostDataError(f"No tariff contract {contract_id!r} at {path}.")
    try:
        with open(path, encoding="utf-8") as file:
            raw = json.load(file)
        RowEvidence.from_row(raw, f"tariff {contract_id}")
        return contract_from_json(raw)
    except CostDataError:
        raise
    except (KeyError, ValueError) as err:
        raise CostDataError(f"Tariff contract {path} is malformed: {err!r}") from err


def load_spot_series(series_id: str, base_path: Optional[str] = None) -> List[float]:
    """Load an hourly spot price series in EUR/kWh from ``cost_database/spot_series/<id>.csv``.

    A DYNAMIC contract names its series by id, and :class:`DatabaseTariffResolver` reads it for the price provider,
    checking that it is one year of hourly values (`ResolvedTariff`). Real EPEX series are not
    shipped for licensing reasons, so users supply their own file. The last comma-separated token of each line is read,
    so a one-column file and a ``timestamp,price`` file both work; blank lines and a non-numeric first line (header)
    are skipped. Any other unparsable line fails the load, because dropping it would shift every later price by one hour.

    Args:
        series_id: The series id, equal to the CSV's base name.
        base_path: Directory to load from; defaults to ``cost_database/spot_series``.

    Returns:
        The prices in file order, in EUR/kWh.

    Raises:
        CostDataError: If the file is missing, holds no parsable value, or has a non-empty line past the header that is
            not a price (the message names file and line).
    """
    base = base_path or os.path.join(os.path.dirname(DEFAULT_TARIFFS_PATH), "spot_series")
    path = os.path.join(base, f"{series_id}.csv")
    if not os.path.isfile(path):
        raise CostDataError(f"No spot price series {series_id!r} at {path}.")
    prices: List[float] = []
    with open(path, encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            token = line.strip().split(",")[-1]
            if not token:
                continue
            try:
                prices.append(float(token))
            except ValueError as err:
                if line_number == 1:
                    continue  # the column header, the one non-numeric line a series may have
                raise CostDataError(
                    f"Spot price series {path}, line {line_number}: {token!r} is not a price "
                    "(only blank lines and a header on line 1 are skipped)."
                ) from err
    if not prices:
        raise CostDataError(f"Spot price series {series_id!r} is empty.")
    return prices


class DatabaseTariffResolver:
    """Resolves tariff contract ids and dynamic spot series against ``hisim/cost_database/``.

    Implements :class:`~hisim.contracts.tariffs.TariffResolver` for drivers (CLI, RenoVisor,
    runners, Python setups) so ``hisim.energy_system`` and ``hisim.components.tariff_provider``
    never import ``hisim.economics`` or read the cost database directly.
    """

    def resolve(self, contract_id: str) -> ResolvedTariff:
        """Load the contract and, for DYNAMIC supply, its hourly spot prices as plain contract data.

        ``SYNTHETIC_TEST`` resolves in memory without touching the filesystem. The spot prices of a
        catalog contract come from ``cost_database/spot_series/<spot_series>.csv``.

        Args:
            contract_id: Contract identifier to resolve.

        Returns:
            The resolved contract and any hourly spot prices.

        Raises:
            CostDataError: If the contract or spot series file is missing or malformed, or the
                series is not one year of hourly prices.
        """
        if contract_id == SYNTHETIC_TEST_CONTRACT_ID:
            return synthetic_test_resolved_tariff()
        contract = load_tariff_contract(contract_id)
        if contract.supply.kind != SupplyKind.DYNAMIC:
            return ResolvedTariff(contract)
        series_id = contract.supply.spot_series
        assert series_id is not None  # a DYNAMIC supply without one cannot be built
        return ResolvedTariff(contract, tuple(load_spot_series(series_id)))


# =========================================================================== engine
# The pure year-1 billing engine. Building a default contract from a §3.5 price entry lives with its
# only caller, `calculators/energy.default_contract`.


@dataclass
class Year1Bill:
    """One carrier's bill for one year, by category, as bands; the output of :func:`apply_tariff`.

    Categories are working (energy) cost, standing charge, capacity charge and feed-in revenue, kept apart because each
    escalates at its own rate. An absent category means the contract has no such component, not zero. Costs are
    positive; feed-in revenue is negative (mirrored with ``as_revenue``).

    The three scalar fields are the volume and flexibility decomposition on the best-estimate slot. Only
    ``flexibility_value_in_euro`` is used downstream: ``calculators/energy.py`` escalates it with the spot spread rate
    and subtracts it as a positive saving.
    """

    by_category: Dict[CostCategory, UncertainValue] = field(default_factory=dict)
    # Decomposition for the horizon projection (§8.5), BEST_ESTIMATE-slot figures:
    volume_effect_in_euro: float = 0.0  # E_bought x mean price
    flexibility_value_in_euro: float = 0.0  # savings of load shifting vs the mean price
    mean_energy_price_in_euro_per_kwh: float = 0.0

    def total(self) -> UncertainValue:
        """Return the signed sum of all categories; a building that exports a lot can total below zero.

        Used for the tariff counterfactual and for reporting; the timeline books the categories separately.
        """
        return UncertainValue.sum(self.by_category.values())


def apply_tariff(determinants: BillingDeterminants, contract: TariffContract) -> Year1Bill:
    """Bill one year of one carrier under a contract.

    This pure function (no database, ledger or state) is the only place where measured consumption becomes money, so it
    also re-prices stored results and bills hypothetical contracts (:func:`tariff_counterfactual`). A flat contract
    reproduces kWh × price exactly, and the capacity charge is monotone in every peak.

    Inputs: ``determinants`` describe one full year of one carrier: energy in kWh (bought, sold, and per band name),
    the integrated dynamic cost and revenue in euro, peaks in kW as billing-interval means, and the unweighted mean
    spot price in EUR/kWh. A shorter simulation must be annualized first.

    Billing per supply kind: FLAT multiplies the marginal price by annual energy. TIME_OF_USE prices each band's energy
    at its own price and bills energy assigned to no band at the fallback (first) band's price; energy under an unknown
    band name is refused. DYNAMIC requires the integral computed at native resolution, since kWh times the average
    price is exactly the error a dynamic tariff exploits. Only DYNAMIC reports a flexibility value, and only when the
    mean spot price is given. VAT is never added or removed; ``supply.vat_rate`` has no effect on the bill.

    Args:
        determinants: One carrier's annual billing determinants, already annualized.
        contract: The tariff contract to bill under.

    Returns:
        The year-1 bill: ``ENERGY_WORKING`` (positive), ``ENERGY_STANDING`` (less a FIXED_ANNUAL controllability
            credit), ``ENERGY_CAPACITY_CHARGE`` (only if the contract has one), ``FEED_IN_REVENUE`` (negative, only if
            something was sold), plus the volume and flexibility decomposition.

    Raises:
        CostDataError: For a TIME_OF_USE contract whose determinants name an unknown band, or a DYNAMIC contract whose
            determinants carry no integrated cost.
    """
    bill = Year1Bill()
    energy_bought = determinants.energy_bought_in_kwh
    supply = contract.supply

    if supply.kind == SupplyKind.FLAT:
        working = marginal_purchase_price_in_euro_per_kwh(contract)
        bill.by_category[CostCategory.ENERGY_WORKING] = working.scale(energy_bought)
        bill.mean_energy_price_in_euro_per_kwh = working.best_estimate
        bill.volume_effect_in_euro = energy_bought * working.best_estimate
        bill.flexibility_value_in_euro = 0.0
    elif supply.kind == SupplyKind.TIME_OF_USE:
        known_bands = [band.name for band in supply.bands]
        unknown = sorted(set(determinants.energy_bought_per_band_in_kwh) - set(known_bands))
        if unknown:
            raise CostDataError(
                f"Tariff {contract.id}: the billing determinants file energy under band name(s) "
                f"{unknown}, which this contract does not define; its bands are {known_bands}. "
                "Energy under an unknown name would fall through to the fallback band and be "
                "billed at the wrong price, so a name mismatch between the meter and the contract "
                "is a data error (§8.4). Rename the band in whichever of the two is wrong, or "
                "report the energy without a band name to have it billed at the fallback band."
            )
        total = UncertainValue.exact(0.0)
        banded_energy = 0.0
        for band in supply.bands:
            band_energy = determinants.energy_bought_per_band_in_kwh.get(band.name, 0.0)
            banded_energy += band_energy
            total = total + band.price_in_euro_per_kwh.scale(band_energy)
        unbanded = energy_bought - banded_energy
        if unbanded > 1e-6:
            # Energy the meter assigned to no band at all (total minus the banded sum) is billed at the
            # fallback band. Energy under an unknown band name was rejected above.
            total = total + time_of_use_band_for(supply).price_in_euro_per_kwh.scale(unbanded)
        additive = contract.marginal_purchase_price_components().scale(energy_bought)
        working = total + additive
        bill.by_category[CostCategory.ENERGY_WORKING] = working
        bill.mean_energy_price_in_euro_per_kwh = working.best_estimate / energy_bought if energy_bought else 0.0
        bill.volume_effect_in_euro = working.best_estimate
        bill.flexibility_value_in_euro = 0.0
    else:  # DYNAMIC
        if determinants.cost_integrated_in_euro is None:
            raise CostDataError(
                f"Tariff {contract.id}: DYNAMIC supply needs the natively integrated cost "
                "(load x price series) in the billing determinants (§8.4)."
            )
        # Energy-only integral (spot x factor), exact (§3.9); additive components per slot.
        spot_cost = determinants.cost_integrated_in_euro
        additive = contract.marginal_purchase_price_components().scale(energy_bought)
        bill.by_category[CostCategory.ENERGY_WORKING] = UncertainValue.exact(spot_cost) + additive
        mean_spot = spot_cost / energy_bought if energy_bought else 0.0
        bill.mean_energy_price_in_euro_per_kwh = mean_spot + contract.marginal_purchase_price_components().best_estimate
        # Decomposition (§8.5): volume effect at the year's average price; the difference
        # between paying the average and the integral is the flexibility value.
        # Additive components are volume-proportional and carry no flexibility.
        if determinants.mean_spot_price_in_euro_per_kwh is not None:
            # The meter passed the year's unweighted mean spot price, so the flexibility value
            # (what load shifting saved vs. paying the average price) is separable (§8.5).
            mean_spot_unweighted = determinants.mean_spot_price_in_euro_per_kwh
            bill.volume_effect_in_euro = energy_bought * (
                mean_spot_unweighted + contract.marginal_purchase_price_components().best_estimate
            )
            bill.flexibility_value_in_euro = energy_bought * mean_spot_unweighted - spot_cost
        else:
            mean_price_for_volume = spot_cost / energy_bought if energy_bought else 0.0
            bill.volume_effect_in_euro = energy_bought * mean_price_for_volume
            bill.flexibility_value_in_euro = 0.0

    # Standing charge and controllability discount. The discount is a credit stated positively, so
    # its band is mirrored (`as_revenue`) before being added to a cost — otherwise the LOW slot of
    # the standing charge would combine a cheap charge with a stingy credit (§3.9).
    standing = contract.standing_charge_in_euro_per_year
    if contract.controllability_discount.kind == ControllabilityKind.FIXED_ANNUAL:
        standing = standing + contract.controllability_discount.annual_amount_in_euro.as_revenue()
    bill.by_category[CostCategory.ENERGY_STANDING] = standing

    # Capacity charge: monotone in every peak (§8.4).
    capacity = contract.capacity_charge
    if capacity.kind != CapacityChargeKind.NONE:
        bill.by_category[CostCategory.ENERGY_CAPACITY_CHARGE] = capacity.price_in_euro_per_kw.scale(capacity.billed_peak_in_kw(determinants))

    # Feed-in revenue (negative).
    if contract.feed_in.kind != FeedInKind.NONE and determinants.energy_sold_in_kwh > 0:
        if contract.feed_in.kind.pays_rate_per_kwh:
            revenue = contract.feed_in.rate_in_euro_per_kwh.scale(determinants.energy_sold_in_kwh)
        elif determinants.revenue_integrated_in_euro is not None:  # SPOT_REFERENCED
            # The marketer's share of the spot proceeds (`spot_factor`) applies to the
            # integrated spot term only; the markup is an agreed per-kWh amount beside it.
            revenue = UncertainValue.exact(
                determinants.revenue_integrated_in_euro * contract.feed_in.spot_factor
            ) + (contract.feed_in.markup_in_euro_per_kwh.scale(determinants.energy_sold_in_kwh))
        else:  # SPOT_REFERENCED without natively integrated revenue
            # No natively integrated revenue available (e.g. a meter that only reported
            # annual totals): fall back to the flat rate rather than dropping the revenue.
            revenue = contract.feed_in.rate_in_euro_per_kwh.scale(determinants.energy_sold_in_kwh)
        bill.by_category[CostCategory.FEED_IN_REVENUE] = revenue.as_revenue()

    return bill


def tariff_counterfactual(
    determinants: BillingDeterminants, active: TariffContract, flat: TariffContract
) -> Dict[str, UncertainValue]:
    """Bill the same load profile under a flat contract to show what the tariff choice earned.

    Load profile, control and all physics are held fixed, so no second simulation is needed; the result reads as "the
    tariff difference on this fixed behavior", not as the savings a household would realize with a price-reactive
    controller. That joint effect needs a second simulation compared as a `VariantComparison`.

    Args:
        determinants: The measured annual determinants, billed unchanged under both contracts.
        active: The contract actually in force.
        flat: The flat comparison contract.

    Returns:
        The two totals and their difference as bands; ``tariff_advantage_in_euro`` is positive when the active contract
            is cheaper.
    """
    active_bill = apply_tariff(determinants, active)
    flat_bill = apply_tariff(determinants, flat)
    return {
        "active_total_in_euro": active_bill.total(),
        "flat_total_in_euro": flat_bill.total(),
        "tariff_advantage_in_euro": flat_bill.total() - active_bill.total(),
    }
