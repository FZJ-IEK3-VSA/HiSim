"""Synthetic stages and a synthetic cost database for the staged-evaluator tests.

The staged evaluator is a pure function of stored ``economic_inputs.json`` records, so its tests
need neither a simulation nor the shipped price data — they need one cost database that
contributes no price of its own and a handful of hand-built
:class:`~hisim.economics.evaluator.EvaluationInputs` records. Both live here rather than in the
test module so that the invariant tests read as statements about the evaluator and not as fixture
plumbing, and so that the document tests of ``test_staged_document.py`` drive the same plan.

Everything the database carries is zero or an explicit override: the device figures come from
:class:`~hisim.contracts.cost_facts.ComponentCostFacts` overrides, the energy price entry exists only
so that the country passes the "has price data" check and the energy calculator has a carrier to
bill, and no escalation defaults file is written, so the parameter fallback chain stays at the
rates a test declares.
"""

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.kpi_structure import KpiSource
from hisim.contracts.port_energies import PeerKind, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import DeviceEntry, EnergyPriceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineDefaults
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.sources import RowEvidence
from hisim.economics.staged import Stage
from hisim.economics.subsidies import Benefit, BenefitKind, Condition, EligibleCostSpec, LoanTermsBenefit, PayoutKind, ShareBenefit, SubsidyCatalog, SubsidyScheme
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units
from tests.fake_component_source import plain_component_source


class SyntheticPlan:
    """The constants the synthetic plan is built from, in one reviewable place.

    Every number here is invented for the tests and describes nothing in the world: the point of
    the fixture is that each figure reaches the engine as an explicit override, so an assertion
    about the staged evaluator can never be satisfied or broken by a shipped price. They are class
    attributes rather than free module constants because they describe one object — the synthetic
    plan — and are read from two test modules.
    """

    #: A country code no shipped data file uses, so nothing can leak in.
    COUNTRY = "XX"

    #: The year the synthetic simulations are dated to, and the database's only price year.
    YEAR = 2024

    #: The year of the weather data every synthetic state was simulated with; another one than :attr:`YEAR`, so that a
    #: document that mixes the two up shows.
    WEATHER_YEAR = 2019

    #: Horizon of every synthetic evaluation, in years.
    HORIZON = 12

    #: Nominal discount rate of every synthetic evaluation.
    INTEREST_RATE = 0.03

    #: The baseline generator's purchase price in euro, as an override.
    BOILER_INVESTMENT_IN_EURO = 6000.0

    #: The staged generator's purchase price in euro, as an override.
    HEAT_PUMP_INVESTMENT_IN_EURO = 18000.0

    #: The envelope measure's price in euro, as an override.
    ENVELOPE_INVESTMENT_IN_EURO = 24000.0

    #: Service life of every synthetic subject, in years — inside the horizon on purpose, so the
    #: replacement and residual-value flows the ageing register schedules are actually exercised.
    LIFETIME_IN_YEARS = 10.0

    #: Annual maintenance as a share of the purchase price.
    MAINTENANCE_RATE = 0.02

    #: Electricity bought per year in the baseline state, in kWh.
    BASELINE_ELECTRICITY_IN_KWH = 9000.0

    #: Electricity bought per year once the plan has been carried out, in kWh.
    RENOVATED_ELECTRICITY_IN_KWH = 4000.0

    #: The synthetic electricity price, in euro per kWh, written into the database.
    ELECTRICITY_PRICE_IN_EURO_PER_KWH = 0.30

    #: The synthetic feed-in remuneration band, in euro per kWh: ``(min, best, max)``. A band
    #: rather than one figure, so a test can see that the revenue is mirrored (§3.9).
    FEED_IN_RATE_IN_EURO_PER_KWH = (0.06, 0.08, 0.10)

    #: Electricity a selling stage feeds into the grid per year, in kWh. Every stage sells nothing
    #: unless a test asks for this.
    SOLD_ELECTRICITY_IN_KWH = 1500.0

    #: Subject name of the baseline generator.
    BOILER_SUBJECT = "GenericBoiler"

    #: Subject name of the staged generator.
    HEAT_PUMP_SUBJECT = "HeatPump"

    #: Subject name of the envelope measure.
    ENVELOPE_SUBJECT = "facade_insulation"

    #: The subjects that are HiSim components, as a simulation records them
    #: (``EvaluationInputs.component_sources``); the envelope measure is none.
    COMPONENT_SUBJECTS = (BOILER_SUBJECT, HEAT_PUMP_SUBJECT)

    @staticmethod
    def component_source(subject: str) -> KpiSource:
        """The KPI source a simulated component of that name records (:func:`plain_component_source`)."""
        return plain_component_source(subject)

    #: Id of the one scheme of :func:`always_eligible_catalog`.
    GRANT_SCHEME = "SYNTHETIC_GRANT"

    #: Id of the soft-loan scheme of :func:`grant_and_soft_loan_catalog`.
    SOFT_LOAN_SCHEME = "SYNTHETIC_SOFT_LOAN"

    #: Nominal interest rate of the synthetic soft loan.
    SOFT_LOAN_INTEREST_RATE = 0.01

    #: Term of the synthetic soft loan, in years.
    SOFT_LOAN_TERM_IN_YEARS = 10

    #: Installation year of the inventory generator, i.e. the house's own starting point.
    INVENTORY_INSTALLATION_YEAR = 2010


def write_database(directory: str, with_heat_pump_entry: bool = False) -> CostDatabase:
    """Write a minimal synthetic cost database pricing electricity (plus an optional heat-pump entry).

    Args:
        directory: A directory the three JSON files are written into; normally a ``tmp_path``.
            It is created when it does not exist, so a caller can name a fresh path.
        with_heat_pump_entry: When true, one synthetic heat-pump device entry priced at 1 EUR/kW
            is written too, for a test whose replacement flow reads the like-for-like device
            price from the catalog. Every synthetic subject otherwise overrides its price.

    Returns:
        The loaded database, with one source, one electricity and one feed-in price entry for
        :attr:`SyntheticPlan.COUNTRY` and no device entries unless a heat-pump entry was asked
        for. The feed-in rate books nothing for a stage that sells nothing, which is every stage
        but the one a test builds with ``electricity_sold_in_kwh``.
    """
    os.makedirs(directory, exist_ok=True)
    sources = {
        "sources": [
            {
                "id": "src_staged_test",
                "citation": "Synthetic staged-evaluator test data",
                "publication_year": SyntheticPlan.YEAR,
                "retrieved": "2026-09-19",
                "kind": "EXPERT_ESTIMATE",
                "author": "human",
                "notes": "Invented for tests/economics/test_staged.py; never a research input.",
            },
            engine_default_source(),
        ]
    }
    prices = {
        "entries": [
            {
                "carrier": "ELECTRICITY",
                "year": SyntheticPlan.YEAR,
                "working_price_in_euro_per_kwh": SyntheticPlan.ELECTRICITY_PRICE_IN_EURO_PER_KWH,
                "standing_charge_in_euro_per_year": 0.0,
                "emission_factor_in_kg_per_kwh": 0.3,
                "co2_price_exposure": 0.0,
                "tax_and_levy_share": 0.0,
                "quantity_unit": "kWh",
                "notes": "The only purchase price the synthetic database carries.",
            },
            {
                "carrier": "ELECTRICITY_FEED_IN",
                "year": SyntheticPlan.YEAR,
                "working_price_in_euro_per_kwh": {
                    "min": SyntheticPlan.FEED_IN_RATE_IN_EURO_PER_KWH[0],
                    "best_estimate": SyntheticPlan.FEED_IN_RATE_IN_EURO_PER_KWH[1],
                    "max": SyntheticPlan.FEED_IN_RATE_IN_EURO_PER_KWH[2],
                },
                "standing_charge_in_euro_per_year": 0.0,
                "emission_factor_in_kg_per_kwh": 0.0,
                "co2_price_exposure": 0.0,
                "tax_and_levy_share": 0.0,
                "quantity_unit": "kWh",
                "notes": "The feed-in remuneration a selling stage is credited at.",
            },
        ]
    }
    for row in prices["entries"]:
        row["provenance"] = human_judgement_provenance(row, EnergyPriceEntry.provenance_keys_for(EnergyCarrier(row["carrier"])), "src_staged_test")
    with open(f"{directory}/sources.json", "w", encoding="utf-8") as handle:
        json.dump(sources, handle)
    with open(f"{directory}/energy_prices_{SyntheticPlan.COUNTRY}.json", "w", encoding="utf-8") as handle:
        json.dump(prices, handle)
    if with_heat_pump_entry:
        devices = {
            "entries": [
                {
                    "component_type": "HEAT_PUMP",
                    "valid_from_year": SyntheticPlan.YEAR,
                    "specific_investment": {"value": 1.0, "per_unit": "kW"},
                    "scaling_exponent": None,
                    "fixed_installation_cost_in_euro": 0,
                    "planning_cost_in_euro": 0,
                    "removal_cost_in_euro": 0,
                    "maintenance_rate_per_year": SyntheticPlan.MAINTENANCE_RATE,
                    "fixed_operation_cost_in_euro_per_year": 0,
                    "service_life_in_years": SyntheticPlan.LIFETIME_IN_YEARS,
                    "embodied_co2": {"value": 0.0, "per_unit": "kW"},
                    "vat_rate": 0.0,
                    "price_basis": "AS_LEGACY",
                    "price_scope": "installed",
                    "notes": "Synthetic heat-pump price for the staged replacement test.",
                }
            ]
        }
        for row in devices["entries"]:
            row["provenance"] = human_judgement_provenance(row, DeviceEntry.provenance_keys(), "src_staged_test")
        with open(f"{directory}/devices_{SyntheticPlan.COUNTRY}.json", "w", encoding="utf-8") as handle:
            json.dump(devices, handle)
    return CostDatabase(directory)


def engine_default_source() -> Dict[str, Any]:
    """Return the shipped registry entry of the engine's default table, for a synthetic `sources.json`.

    Every evaluation records its engine defaults citing ``src_expert_engine_defaults`` and fails when the cost
    database's registry does not hold it (`EngineDefaults.require_registered`), so a synthetic database registers the
    entry as the shipped one states it. Example: ``{"sources": [own_entry, engine_default_source()]}``.

    Returns:
        The entry as `hisim/cost_database/sources.json` writes it.
    """
    with open(os.path.join(CostDatabase.DEFAULT_PATH, "sources.json"), encoding="utf-8") as handle:
        entries = json.load(handle)["sources"]
    entry: Dict[str, Any] = next(item for item in entries if item["id"] == EngineDefaults.SOURCE_ID)
    return entry


def human_judgement_provenance(row: Dict[str, Any], field_names: Sequence[str], source_id: str) -> Dict[str, Any]:
    """Return the provenance blocks of a synthetic data row: every named field rated judgement by a human, citing one source.

    A field that holds a band (min != max) gets the band basis judgement, which the loader demands of a band and refuses
    elsewhere. Example: ``human_judgement_provenance(row, DeviceEntry.provenance_keys(), "src_staged_test")``.
    """
    return {
        field_name: {
            "evidence_class": "judgement",
            "author": "human",
            **({"band_basis": "judgement"} if RowEvidence.holds_band(row.get(field_name)) else {}),
            "source_ids": [source_id],
        }
        for field_name in field_names
    }


def always_eligible_scheme(
    scheme_id: str, benefit_kind: BenefitKind, benefit: Benefit, payout_kind: PayoutKind
) -> SubsidyScheme:
    """One scheme every synthetic measure qualifies for, paying ``benefit`` as ``payout_kind``.

    Args:
        scheme_id: The scheme's id.
        benefit_kind: The mechanism tag, matching ``benefit``'s type.
        benefit: The typed benefit payload.
        payout_kind: How the benefit reaches the timeline.

    Returns:
        The scheme, for :attr:`SyntheticPlan.COUNTRY`, covering the heat pump and the envelope
        measure, installed or replacing, with no condition. It is named "Synthetic scheme <id>", since a
        published input of a scheme is labelled with the scheme's display name.
    """
    return SubsidyScheme(
        id=scheme_id,
        display_name=f"Synthetic scheme {scheme_id}",
        country=SyntheticPlan.COUNTRY,
        region=None,
        valid_from="1900-01-01",
        valid_to=None,
        legal_basis="synthetic staged-evaluator test scheme",
        url="https://example.invalid/staged",
        asset_classes=[ComponentType.HEAT_PUMP, ComponentType.WALL_EXTERNAL_INSULATION],
        measure_kinds=["INSTALL", "REPLACE"],
        eligibility=Condition(kind="all"),
        benefit_kind=benefit_kind,
        benefit=benefit,
        eligible_cost=EligibleCostSpec(),
        cumulation_group=None,
        combined_rate_cap=None,
        excludes=[],
        payout_kind=payout_kind,
    )


def synthetic_catalog(schemes: List[SubsidyScheme]) -> SubsidyCatalog:
    """A catalogue of the given schemes for :attr:`SyntheticPlan.COUNTRY`, undated."""
    return SubsidyCatalog(
        schemes=schemes,
        questions={},
        snapshot_date=None,
        overall_cap_share=None,
        base_path="",
        country=SyntheticPlan.COUNTRY,
    )


def always_eligible_catalog(rate: float) -> SubsidyCatalog:
    """A catalogue of one upfront grant every synthetic measure qualifies for.

    One scheme covering both the heat pump and the envelope measure is the case a per-scheme
    lookup gets wrong: the two measures' rows must each state their own grant.

    Args:
        rate: The share of the eligible cost the grant pays.

    Returns:
        The catalogue, for :attr:`SyntheticPlan.COUNTRY`, with the scheme id
        :attr:`SyntheticPlan.GRANT_SCHEME`.
    """
    return synthetic_catalog(
        [
            always_eligible_scheme(
                SyntheticPlan.GRANT_SCHEME,
                BenefitKind.SHARE_OF_ELIGIBLE_COST,
                ShareBenefit(rate=rate),
                PayoutKind.UPFRONT_GRANT,
            )
        ]
    )


def grant_and_soft_loan_catalog(rate: float, repayment_grant_rate: float) -> SubsidyCatalog:
    """The upfront grant of :func:`always_eligible_catalog` plus a soft loan with a repayment grant.

    The soft loan pays no cash of its own: its award overrides the financing plan of a perspective
    whose ``subsidized_by_scheme_id`` names it, and the repayment grant it carries is booked by
    financing under the ``financing`` subject rather than under any measure.

    Args:
        rate: The share of the eligible cost the grant pays.
        repayment_grant_rate: The share of the loan principal written off.

    Returns:
        The catalogue, with the scheme ids :attr:`SyntheticPlan.GRANT_SCHEME` and
        :attr:`SyntheticPlan.SOFT_LOAN_SCHEME`.
    """
    return synthetic_catalog(
        [
            always_eligible_scheme(
                SyntheticPlan.GRANT_SCHEME,
                BenefitKind.SHARE_OF_ELIGIBLE_COST,
                ShareBenefit(rate=rate),
                PayoutKind.UPFRONT_GRANT,
            ),
            always_eligible_scheme(
                SyntheticPlan.SOFT_LOAN_SCHEME,
                BenefitKind.SOFT_LOAN,
                LoanTermsBenefit(
                    interest_rate=SyntheticPlan.SOFT_LOAN_INTEREST_RATE,
                    term=SyntheticPlan.SOFT_LOAN_TERM_IN_YEARS,
                    repayment_grant_rate=repayment_grant_rate,
                ),
                PayoutKind.LOAN_TERMS,
            ),
        ]
    )


def device_facts(
    asset_class: ComponentType, size: float, investment_in_euro: float
) -> ComponentCostFacts:
    """One fully overridden set of cost facts, so no database figure reaches the result.

    Args:
        asset_class: The cost-database key the subject would be priced under, if anything were
            looked up. Nothing is: every monetary field is overridden here.
        size: The subject's capacity, in kilowatts for the generators and square metres for the
            envelope measure.
        investment_in_euro: The purchase price the override states.

    Returns:
        The facts, with the override source recorded as strict mode requires.
    """
    return ComponentCostFacts(
        asset_class=asset_class,
        size=size,
        size_unit=Units.SQUARE_METER if asset_class == ComponentType.WALL_EXTERNAL_INSULATION else Units.KILOWATT,
        investment_cost_override_in_euro=UncertainValue.exact(investment_in_euro),
        installation_cost_override_in_euro=UncertainValue.exact(0.0),
        lifetime_override_in_years=SyntheticPlan.LIFETIME_IN_YEARS,
        maintenance_rate_override=UncertainValue.exact(SyntheticPlan.MAINTENANCE_RATE),
        fixed_operation_cost_override_in_euro_per_year=UncertainValue.exact(0.0),
        embodied_co2_override_in_kg=0.0,
        override_source="synthetic staged-evaluator test",
    )


def inventory_register() -> ExistingAssetRegister:
    """The house's starting point: one ageing gas boiler that a heat pump would replace.

    The register is what switches the engine into its brownfield accounting, and its
    ``replaced_by_asset_classes`` is what tells the engine that a heat pump supersedes the boiler
    rather than joining it. Both are the state of the world before any stage.

    ``replacement_cost_override_in_euro`` is here for the same reason every other figure of this
    fixture is an override: the synthetic database carries no device prices at all, and the engine
    needs the boiler's *like-for-like* price to write off its remaining book value and to size the
    anyway-cost credit when the heat pump replaces it (``calculators/context_resolution.py``
    ``resolve_replaced_asset``). Without it the run is refused rather than priced on a guess, which
    is the engine's own rule (issue #25c). The price is the boiler's own purchase price, and the
    service life the engine then assumes is
    :attr:`~hisim.economics.calculators.context_resolution.ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS`,
    because an override states a price and not a lifetime.
    """
    return ExistingAssetRegister(
        assets=[
            ExistingAsset(
                asset_class=ComponentType.GAS_HEATER,
                size=15.0,
                size_unit=Units.KILOWATT,
                installation_year=SyntheticPlan.INVENTORY_INSTALLATION_YEAR,
                is_functional=True,
                energy_carrier=EnergyCarrier.NATURAL_GAS,
                replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
                replacement_cost_override_in_euro=UncertainValue.exact(
                    SyntheticPlan.BOILER_INVESTMENT_IN_EURO
                ),
                # Stated for the same reason: without a row the removal cost must be stated, and 0 is it.
                removal_cost_in_euro=UncertainValue.exact(0.0),
            )
        ]
    )


def _port_energies_for(
    subjects: List[Tuple[str, ComponentType, float, float]],
    electricity_in_kwh: float,
) -> PortEnergies:
    """Build declared ports matching the synthetic state's heating devices and electricity demand."""
    ports: List[PortEnergy] = []
    heat_pumps = [
        subject for subject, asset_class, _, _ in subjects if asset_class is ComponentType.HEAT_PUMP
    ]
    for subject, asset_class, _, _ in subjects:
        if asset_class in (ComponentType.GAS_HEATER, ComponentType.HEAT_PUMP, ComponentType.BUFFER):
            ports.append(
                PortEnergy(
                    subject, "ThermalPower", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT,
                    None, "Building", PeerKind.COMPONENT, 11000.0,
                )
            )
    if heat_pumps and electricity_in_kwh > 0.0:
        heat_share = 0.75 * electricity_in_kwh / len(heat_pumps)
        for subject in heat_pumps:
            ports.append(
                PortEnergy(
                    subject, "ElectricalInputPowerSH", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY,
                    None, "ElectricityMeter", PeerKind.METER, heat_share,
                )
            )
        ports.append(
            PortEnergy(
                "Occupancy", "ElectricalPowerConsumption", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY,
                None, "ElectricityMeter", PeerKind.METER, 0.25 * electricity_in_kwh,
            )
        )
    elif electricity_in_kwh > 0.0:
        ports.append(
            PortEnergy(
                "Occupancy", "ElectricalPowerConsumption", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY,
                None, "ElectricityMeter", PeerKind.METER, electricity_in_kwh,
            )
        )
    return PortEnergies(ports=tuple(ports))


def burning(inputs: EvaluationInputs, fuel_in_kwh: Mapping[EnergyCarrier, float]) -> EvaluationInputs:
    """Return the state with the boiler burning the given fuels, which are then all the house is billed for.

    Args:
        inputs: The state, with the synthetic boiler among its devices.
        fuel_in_kwh: What the boiler burns, by carrier; the carrier's name on the bill is its name on the port.
    """
    assert inputs.port_energies is not None
    made = tuple(port for port in inputs.port_energies.ports if port.role is EnergyRole.PRODUCTION)
    burned = tuple(
        PortEnergy(
            SyntheticPlan.BOILER_SUBJECT, "FuelInput", EnergyRole.CONSUMPTION, EnergyBalanceCarrier[carrier.name], None, "FuelMeter", PeerKind.METER, energy_in_kwh
        )
        for carrier, energy_in_kwh in fuel_in_kwh.items()
    )
    billing = [BillingDeterminants(carrier=carrier, energy_bought_in_kwh=energy_in_kwh) for carrier, energy_in_kwh in fuel_in_kwh.items()]
    return replace(inputs, billing=billing, port_energies=PortEnergies(ports=made + burned))


def state_inputs(
    subjects: List[Tuple[str, ComponentType, float, float]],
    electricity_in_kwh: float,
    register: Optional[ExistingAssetRegister] = None,
    electricity_sold_in_kwh: float = 0.0,
) -> EvaluationInputs:
    """One simulated state as the evaluator sees it, with one electricity meter.

    Args:
        subjects: ``(subject, asset_class, size, investment)`` per cost subject of the state.
        electricity_in_kwh: What the state's meter bought over the simulated period, which is a
            full year here, so the annualization divisor is one.
        register: The existing-asset register the state was simulated with; the house inventory
            when omitted.
        electricity_sold_in_kwh: What the state's meter fed into the grid over the same period.

    Returns:
        The evaluation inputs.
    """
    return EvaluationInputs(
        simulation_year=SyntheticPlan.YEAR,
        weather_year=SyntheticPlan.WEATHER_YEAR,
        simulated_period_fraction=1.0,
        cost_facts=[
            SubjectCostFacts(subject, device_facts(asset_class, size, investment))
            for subject, asset_class, size, investment in subjects
        ],
        billing=[
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY,
                energy_bought_in_kwh=electricity_in_kwh,
                energy_sold_in_kwh=electricity_sold_in_kwh,
            )
        ],
        existing_assets=register if register is not None else inventory_register(),
        annual_heat_demand_in_kwh=11000.0,
        component_sources={
            subject: SyntheticPlan.component_source(subject)
            for subject, _, _, _ in subjects
            if subject in SyntheticPlan.COMPONENT_SUBJECTS
        },
        port_energies=_port_energies_for(subjects, electricity_in_kwh),
    )


def baseline_stage() -> Stage:
    """Stage 0: the house as it is, one gas boiler and the untouched envelope."""
    return Stage(
        inputs=state_inputs(
            [
                (
                    SyntheticPlan.BOILER_SUBJECT,
                    ComponentType.GAS_HEATER,
                    15.0,
                    SyntheticPlan.BOILER_INVESTMENT_IN_EURO,
                )
            ],
            SyntheticPlan.BASELINE_ELECTRICITY_IN_KWH,
        ),
        from_year=0,
        label="baseline",
    )


def envelope_stage(from_year: int) -> Stage:
    """A stage that insulates the facade and keeps the boiler.

    Args:
        from_year: The year the insulation is built.

    Returns:
        The stage, whose cost facts are the boiler carried over plus the envelope measure.
    """
    return Stage(
        inputs=state_inputs(
            [
                (
                    SyntheticPlan.BOILER_SUBJECT,
                    ComponentType.GAS_HEATER,
                    15.0,
                    SyntheticPlan.BOILER_INVESTMENT_IN_EURO,
                ),
                (
                    SyntheticPlan.ENVELOPE_SUBJECT,
                    ComponentType.WALL_EXTERNAL_INSULATION,
                    120.0,
                    SyntheticPlan.ENVELOPE_INVESTMENT_IN_EURO,
                ),
            ],
            SyntheticPlan.RENOVATED_ELECTRICITY_IN_KWH,
        ),
        from_year=from_year,
        label="stage 1",
        measures=("external_insulation",),
        job_id="job-envelope",
    )


def heat_pump_stage(from_year: int, electricity_sold_in_kwh: float = 0.0) -> Stage:
    """A stage that replaces the boiler with a heat pump and keeps the insulation.

    Args:
        from_year: The year the heat pump is installed.
        electricity_sold_in_kwh: What the stage feeds into the grid per year; nothing by default.

    Returns:
        The stage, whose cost facts are the envelope measure carried over plus the heat pump.
    """
    return Stage(
        inputs=state_inputs(
            [
                (
                    SyntheticPlan.ENVELOPE_SUBJECT,
                    ComponentType.WALL_EXTERNAL_INSULATION,
                    120.0,
                    SyntheticPlan.ENVELOPE_INVESTMENT_IN_EURO,
                ),
                (
                    SyntheticPlan.HEAT_PUMP_SUBJECT,
                    ComponentType.HEAT_PUMP,
                    9.0,
                    SyntheticPlan.HEAT_PUMP_INVESTMENT_IN_EURO,
                ),
            ],
            SyntheticPlan.RENOVATED_ELECTRICITY_IN_KWH,
            electricity_sold_in_kwh=electricity_sold_in_kwh,
        ),
        from_year=from_year,
        label="stage 2",
        measures=("heating_system",),
        job_id="job-heat-pump",
    )


def brownfield_perspective(subsidies: bool = False) -> Perspective:
    """The RenoVisor default frame: brownfield, system scope, cash, subsidies on or off.

    Args:
        subsidies: Whether the perspective admits subsidy schemes at all. Most synthetic tests run
            without a catalogue, so the default is off and no support flow is generated.

    Returns:
        The perspective, with the id the RenoVisor default carries.
    """
    return Perspective(
        id="brownfield_net" if subsidies else "brownfield_gross",
        installation_context=InstallationContext.BROWNFIELD,
        subsidy_mode=SubsidyMode.full() if subsidies else SubsidyMode.none(),
    )


def entry_signature(timeline_entries) -> List[Tuple[int, str, str, float, float, float]]:
    """A comparable fingerprint of a timeline: one tuple per entry, in timeline order.

    Used by the "a plan of one stage equals a plain evaluation entry for entry" invariant, which
    is about the entries themselves and not about any aggregate of them.

    Args:
        timeline_entries: The entries of one :class:`~hisim.economics.timeline.CashFlowTimeline`.

    Returns:
        ``(year, category, subject, low, best, high)`` per entry.
    """
    return [
        (
            entry.year,
            entry.category.value,
            entry.subject,
            entry.amount_in_euro.minimum,
            entry.amount_in_euro.best_estimate,
            entry.amount_in_euro.maximum,
        )
        for entry in timeline_entries
    ]


def flows_by_year(timeline_entries) -> Dict[int, float]:
    """Nominal best-estimate cash flow per year, summed over every entry of that year.

    The "moving a stage later changes no flow before it" invariant compares these maps, because
    the statement is about money per year rather than about which entry carried it.
    """
    totals: Dict[int, float] = {}
    for entry in timeline_entries:
        totals[entry.year] = totals.get(entry.year, 0.0) + entry.amount_in_euro.best_estimate
    return totals


class StageReports:
    """Writes a synthetic stage's ``mapping_report.json`` the way a RenoVisor run writes it.

    The staged command reads each stage's economics stage record out of its mapping report. The
    record is built from the report's own keys by the translator's
    :meth:`~hisim.renovisor.economics.EconomicsStageRecords.completed`, the function a run writes
    the report with, so a test states the report's keys and gets the record a translator would
    have written for them.

    Example::

        StageReports.write(directory, subjects={"HeatPump": "heating_system"})
    """

    @staticmethod
    def write(directory: Union[str, Path], **keys: Any) -> None:
        """Write a mapping report into one stage directory: an empty report with the given keys set.

        Args:
            directory: The stage directory.
            **keys: Report keys to set, e.g. ``subjects`` or ``measures``; the rest keep the empty
                report's values.
        """
        # pylint: disable=import-outside-toplevel  # renovisor is only needed by the tests that write reports
        from hisim.renovisor.report import MappingReport

        StageReports.rewrite(Path(directory) / MappingReport.FILE_NAME, {**MappingReport().to_json(), **keys})

    @staticmethod
    def rewrite(path: Path, report: Dict[str, Any]) -> None:
        """Write a (changed) mapping report back, with its economics stage record rebuilt from its keys.

        Args:
            path: The ``mapping_report.json`` to write.
            report: The report's keys; a record it already carries is replaced.
        """
        # pylint: disable=import-outside-toplevel
        from hisim.renovisor.economics import EconomicsStageRecords

        path.write_text(json.dumps(EconomicsStageRecords.completed(report)), encoding="utf-8")
