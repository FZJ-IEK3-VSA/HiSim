"""The ledger records of an explicit tariff contract's terms, by the bill category each term prices.

A carrier billed under an explicit contract (`EvaluationInputs.tariff_contracts`, e.g. the dynamic tariff a
`TariffProvider` reads) is priced from the contract's terms, not from the cost database's price row, so the entries of
its bill cite records of those terms. A contract loaded from ``cost_database/tariffs/`` carries its file's evidence
statement and its terms are DATABASE_ENTRY records with it; a contract built in memory (tests, worked examples, the
provider's ``SYNTHETIC_TEST``) carries none, and its terms are IN_MEMORY_DEFINITION records naming its citation.
"""

from __future__ import annotations

from typing import ClassVar, Dict, List, NamedTuple, Optional, Tuple, Union

from hisim.economics.catalog_entries import FeedInKind
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.tariffs import CapacityChargeKind, ControllabilityKind, SupplyKind, TariffContract
from hisim.economics.timeline import CostCategory
from hisim.contracts.uncertainty import UncertainValue


class ContractTerm(NamedTuple):
    """One term of a contract as recorded: its path in the tariff schema, its value and its unit (None if categorical)."""

    path: str
    value: Union[UncertainValue, float, str]
    unit: Optional[str]


class ContractTermRecords:
    """Builds and records the terms of one explicit tariff contract, grouped by the bill category they price.

    Example: a FLAT contract ``DE_FLAT_2024`` with a working price of 0.32 EUR/kWh and a standing charge of 120 EUR/a
    gives the ENERGY_WORKING records ``tariffs.DE_FLAT_2024.supply.working_price_in_euro_per_kwh`` and the three
    additive components, and the ENERGY_STANDING record ``tariffs.DE_FLAT_2024.standing_charge_in_euro_per_year``.
    """

    #: The dotted path of a term's record: the contract id, then the term's path in the tariff schema.
    PARAMETER_PATH: ClassVar[str] = "tariffs.{contract_id}.{term}"
    #: The unit of a price per kWh, of a capacity price and of an annual amount.
    EURO_PER_KWH: ClassVar[str] = "EUR/kWh"
    EURO_PER_KW: ClassVar[str] = "EUR/kW"
    EURO_PER_YEAR: ClassVar[str] = "EUR/a"

    @staticmethod
    def terms_by_category(contract: TariffContract) -> Dict[CostCategory, List[ContractTerm]]:
        """Return the terms `tariffs.apply_tariff` bills each category with.

        Example: a DYNAMIC supply prices ENERGY_WORKING with its spot series, its spot factor and the three additive
        components; a GRID_FEE_SHARE discount adds its share. The standing charge carries a FIXED_ANNUAL credit, a
        capacity charge its price per kW, and the feed-in its rate (plus its duration for FIXED_TARIFF) or, for
        SPOT_REFERENCED, its spot factor and markup. A category the contract does not bill (no capacity charge, no
        feed-in) has no terms.

        Args:
            contract: The explicit contract.

        Returns:
            Bill category -> the terms, in the order the schema lists them.
        """
        supply = contract.supply
        unit = ContractTermRecords.EURO_PER_KWH
        working: List[ContractTerm] = []
        if supply.kind == SupplyKind.FLAT:
            working.append(ContractTerm("supply.working_price_in_euro_per_kwh", supply.working_price_in_euro_per_kwh, unit))
        elif supply.kind == SupplyKind.TIME_OF_USE:
            working.extend(ContractTerm(f"supply.bands.{band.name}.price_in_euro_per_kwh", band.price_in_euro_per_kwh, unit) for band in supply.bands)
        else:
            working.extend([ContractTerm("supply.spot_series", supply.spot_series or "", None), ContractTerm("supply.formula.spot_factor", supply.spot_factor, "1")])
        working.extend([
            ContractTerm("supply.formula.markup_in_euro_per_kwh", supply.markup_in_euro_per_kwh, unit),
            ContractTerm("supply.grid_fee_in_euro_per_kwh", supply.grid_fee_in_euro_per_kwh, unit),
            ContractTerm("supply.taxes_and_levies_in_euro_per_kwh", supply.taxes_and_levies_in_euro_per_kwh, unit),
        ])
        discount = contract.controllability_discount
        if discount.kind == ControllabilityKind.GRID_FEE_SHARE:
            working.append(ContractTerm("controllability_discount.grid_fee_reduction_share", discount.grid_fee_reduction_share, "1"))
        standing: List[ContractTerm] = [ContractTerm("standing_charge_in_euro_per_year", contract.standing_charge_in_euro_per_year, ContractTermRecords.EURO_PER_YEAR)]
        if discount.kind == ControllabilityKind.FIXED_ANNUAL:
            standing.append(ContractTerm("controllability_discount.annual_amount_in_euro", discount.annual_amount_in_euro, ContractTermRecords.EURO_PER_YEAR))
        capacity: List[ContractTerm] = []
        if contract.capacity_charge.kind != CapacityChargeKind.NONE:
            capacity.append(ContractTerm("capacity_charge.price_in_euro_per_kw", contract.capacity_charge.price_in_euro_per_kw, ContractTermRecords.EURO_PER_KW))
        feed_in: List[ContractTerm] = []
        remuneration = contract.feed_in
        if remuneration.kind.pays_rate_per_kwh:
            feed_in.append(ContractTerm("feed_in.rate_in_euro_per_kwh", remuneration.rate_in_euro_per_kwh, unit))
            if remuneration.kind is FeedInKind.FIXED_TARIFF:
                feed_in.append(ContractTerm("feed_in.duration_in_years", float(remuneration.fixed_period_in_years), "a"))
        elif remuneration.kind != FeedInKind.NONE:
            feed_in.extend([
                ContractTerm("feed_in.spot_factor", remuneration.spot_factor, "1"),
                ContractTerm("feed_in.markup_in_euro_per_kwh", remuneration.markup_in_euro_per_kwh, unit),
            ])
        return {
            CostCategory.ENERGY_WORKING: working,
            CostCategory.ENERGY_STANDING: standing,
            CostCategory.ENERGY_CAPACITY_CHARGE: capacity,
            CostCategory.FEED_IN_REVENUE: feed_in,
        }

    @staticmethod
    def record(contract: TariffContract, term: ContractTerm) -> ParameterProvenance:
        """Return the record of one term: a DATABASE_ENTRY with the contract file's statement, or an in-memory definition.

        Example: the standing charge of the catalog contract ``DE_DYNAMIC_SYNTHETIC_2024`` is a DATABASE_ENTRY of
        ``tariffs/DE_DYNAMIC_SYNTHETIC_2024.json`` citing the file's `source_ids` with its class and author. The same
        term of ``SYNTHETIC_TEST``, built in memory and citing ``inline:synthetic reference profile ...``, is an
        IN_MEMORY_DEFINITION whose detail names that citation and which cites no source id.

        Args:
            contract: The explicit contract.
            term: One of its terms (`terms_by_category`).

        Returns:
            The record, not yet interned.
        """
        parameter = ContractTermRecords.PARAMETER_PATH.format(contract_id=contract.id, term=term.path)
        value, unit = term.value, term.unit
        statement = contract.evidence
        if statement is not None:
            return ParameterProvenance(
                parameter=parameter,
                value=value,
                origin=ParameterOrigin.DATABASE_ENTRY,
                data_file=f"tariffs/{contract.id}.json",
                source_ids=tuple(contract.source_ids),
                unit=unit,
                evidence_class=statement.evidence_class,
                author=statement.authorship.author,
                checked=statement.authorship.checked,
                band_basis=statement.band_basis,
                derivation=statement.derivation,
            )
        prefix = ParameterProvenance.ARCHIVED_INLINE_PREFIX
        citations = [source_id[len(prefix):] for source_id in contract.source_ids if source_id.startswith(prefix)]
        return ParameterProvenance(
            parameter=parameter,
            value=value,
            origin=ParameterOrigin.IN_MEMORY_DEFINITION,
            source_ids=tuple(source_id for source_id in contract.source_ids if not source_id.startswith(prefix)),
            detail=f"a term of the tariff contract {contract.id}, defined in memory" + (f": {'; '.join(citations)}" if citations else ""),
            unit=unit,
        )

    @staticmethod
    def record_all(contract: TariffContract, ledger: ProvenanceLedger) -> Dict[CostCategory, Tuple[int, ...]]:
        """Record every term of the contract and return the ids by the bill category the terms price.

        Args:
            contract: The explicit contract.
            ledger: The evaluation's ledger.

        Returns:
            Bill category -> the ids of its terms; empty for a category the contract does not bill.
        """
        return {
            category: tuple(ledger.record(ContractTermRecords.record(contract, term)) for term in terms)
            for category, terms in ContractTermRecords.terms_by_category(contract).items()
        }
