"""Serialization of evaluator inputs and stored results, for re-pricing without re-simulating.

Everything the evaluator needs about one simulated variant is written to ``economic_inputs.json`` and read back, so an
archived run can be re-priced under new rates or catalogs and evaluate to the same result. A field that does not
round-trip would make an archived run re-price differently from the original. The one deliberate exception is the
default tariff contract built from the price entries: it is written but not restored, because the evaluator
regenerates it at the price basis year. The second half of the module reads ``lifecycle_costs.json``,
``cash_flow_timeline.csv`` and ``cost_provenance.json`` back into an `EvaluationMatrix`, so ``python -m hisim.economics
report`` renders a stored evaluation instead of re-evaluating.
"""

from __future__ import annotations

import csv
import json
import math
import os
from contextlib import contextmanager
from typing import Any, ClassVar, Dict, Iterator, List, Mapping, Optional

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.kpi_structure import KpiSource, KpiTagEnumClass
from hisim.contracts.port_energies import AnnualPortEnergies, PortEnergies
from hisim.contracts.provenance import StatedProvenance
from hisim.contracts.tariffs import TariffContract
from hisim.contracts.uncertainty import PerSlot, UncertainValue
from hisim.economics import heat_flows
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts, UnresolvedSubject
from hisim.economics.exports import CashFlowTimelineColumns, ExportFileNames
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister, InstallationYearOrigin
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.result_records import AnnualEnergyQuantities, EmbodiedCo2Basis, LifecycleCo2Result, SubjectMetadata
from hisim.economics.results import AnywayBasisKinds, AnywayCredit, EconomicAssumptions, EvaluationMatrix, LifecycleCostResult, ModernizationLevySummary, ReferenceAreas
from hisim.economics.subsidies import (
    ApplicantActor,
    ApplicantProfile,
    DwellingType,
    HeritageStatus,
    PayoutKind,
    SubsidyAward,
    SubsidyBuildingContext,
    SubsidyContext,
    SubsidyDecision,
)
from hisim.economics.tariffs import contract_from_json, contract_to_json, load_tariff_contract
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType, Units


class SerializationFileNames:
    """Names of the files the input and provenance serialization writes.

    Export file names are in `exports.ExportFileNames`.
    """

    ECONOMIC_INPUTS_FILE_NAME = "economic_inputs.json"
    PROVENANCE_FILE_NAME = "cost_provenance.json"

    #: Top-level key of `economic_inputs.json` holding the country the run was priced for. A re-pricing consumer
    #: cannot derive or default it.
    COUNTRY_KEY = "country"

    #: Top-level key holding the resolved price basis year the run priced at: `EconomicParameters.price_basis_year`
    #: when set, else what `evaluator.effective_price_basis_year` picked. A consumer holding only this file would
    #: otherwise re-derive a possibly different year.
    PRICE_BASIS_YEAR_KEY = "price_basis_year"


def facts_to_json(facts: ComponentCostFacts) -> dict:
    """Serialize `ComponentCostFacts`, including per-field overrides, `override_source` and the stated origins.

    Enums are stored by name (asset class, size unit) and the KPI tag by its value; `technical_attributes` passes
    through unchanged, so it must be JSON-serializable. `stated_provenance` is an object of
    `StatedProvenance.to_json` per field.
    """
    return {
        "asset_class": facts.asset_class.name,
        "size": facts.size,
        "size_unit": facts.size_unit.name,
        "kpi_tag": facts.kpi_tag.value if facts.kpi_tag else None,
        "count": facts.count,
        "investment_cost_override_in_euro": UncertainValue.optional_to_json(facts.investment_cost_override_in_euro),
        "installation_cost_override_in_euro": UncertainValue.optional_to_json(facts.installation_cost_override_in_euro),
        "lifetime_override_in_years": facts.lifetime_override_in_years,
        "maintenance_rate_override": UncertainValue.optional_to_json(facts.maintenance_rate_override),
        "fixed_operation_cost_override_in_euro_per_year": UncertainValue.optional_to_json(
            facts.fixed_operation_cost_override_in_euro_per_year
        ),
        "embodied_co2_override_in_kg": facts.embodied_co2_override_in_kg,
        "purchase_cost_override_in_euro": UncertainValue.optional_to_json(facts.purchase_cost_override_in_euro),
        "override_source": facts.override_source,
        "lifetime_is_engine_fallback": facts.lifetime_is_engine_fallback,
        "price_is_unknown": facts.price_is_unknown,
        "renewal_priced_by_successor": facts.renewal_priced_by_successor,
        "lifetime_of_asset_class": facts.lifetime_of_asset_class.name if facts.lifetime_of_asset_class else None,
        "own_register_entry": facts.own_register_entry,
        "share_of_energy_sold": facts.share_of_energy_sold,
        "purchase_share": facts.purchase_share,
        "share_is_beside_subject": facts.share_is_beside_subject,
        "one_off": facts.one_off,
        "technical_attributes": facts.technical_attributes,
        "stated_provenance": {name: statement.to_json() for name, statement in facts.stated_provenance.items()},
    }


def facts_from_json(raw: dict) -> ComponentCostFacts:
    """Deserialize `ComponentCostFacts`, the inverse of `facts_to_json`.

    Optional keys fall back to their dataclass defaults. Construction runs `ComponentCostFacts.__post_init__`, so a
    hand-edited file with an implausible size or unknown size unit is rejected here.
    """
    kpi_tag = None
    if raw.get("kpi_tag"):
        kpi_tag = KpiTagEnumClass(raw["kpi_tag"])
    return ComponentCostFacts(
        asset_class=ComponentType[raw["asset_class"]],
        size=raw["size"],
        size_unit=Units[raw["size_unit"]],
        kpi_tag=kpi_tag,
        count=raw.get("count", 1),
        investment_cost_override_in_euro=UncertainValue.optional_from_json(raw.get("investment_cost_override_in_euro")),
        installation_cost_override_in_euro=UncertainValue.optional_from_json(
            raw.get("installation_cost_override_in_euro")
        ),
        lifetime_override_in_years=raw.get("lifetime_override_in_years"),
        maintenance_rate_override=UncertainValue.optional_from_json(raw.get("maintenance_rate_override")),
        fixed_operation_cost_override_in_euro_per_year=UncertainValue.optional_from_json(
            raw.get("fixed_operation_cost_override_in_euro_per_year")
        ),
        embodied_co2_override_in_kg=raw.get("embodied_co2_override_in_kg"),
        purchase_cost_override_in_euro=UncertainValue.optional_from_json(raw.get("purchase_cost_override_in_euro")),
        override_source=raw.get("override_source"),
        lifetime_is_engine_fallback=bool(raw.get("lifetime_is_engine_fallback", False)),
        price_is_unknown=bool(raw.get("price_is_unknown", False)),
        # Optional key; a file written before the rule existed holds none, and its parts keep an unknown price.
        renewal_priced_by_successor=bool(raw.get("renewal_priced_by_successor", False)),
        lifetime_of_asset_class=(
            ComponentType[raw["lifetime_of_asset_class"]] if raw.get("lifetime_of_asset_class") else None
        ),
        # Both keys are optional; older files lack them.
        own_register_entry=bool(raw.get("own_register_entry", False)),
        share_of_energy_sold=float(raw.get("share_of_energy_sold", 1.0)),
        # Both keys are optional; a file without them pays every purchase whole.
        purchase_share=float(raw.get("purchase_share", 1.0)),
        share_is_beside_subject=raw.get("share_is_beside_subject"),
        # Optional key; a file written before one-off purchases existed holds none.
        one_off=bool(raw.get("one_off", False)),
        technical_attributes=raw.get("technical_attributes", {}),
        # Optional key; a file written before the origins were stated loads with none.
        stated_provenance={name: StatedProvenance.from_json(item) for name, item in raw.get("stated_provenance", {}).items()},
    )


def billing_to_json(determinants: BillingDeterminants) -> dict:
    """Serialize `BillingDeterminants`: one record per carrier that crossed the system boundary.

    Holds annual volumes bought and sold, the time-of-use band split, the peaks for capacity charges, and for
    dynamic tariffs the integrated cost, revenue and mean spot price. Every quantity is in kWh for every carrier;
    conversion from EUR/t or EUR/l happens on the price side.
    """
    return {
        "carrier": determinants.carrier.value,
        "energy_bought_in_kwh": determinants.energy_bought_in_kwh,
        "energy_sold_in_kwh": determinants.energy_sold_in_kwh,
        "energy_bought_per_band_in_kwh": determinants.energy_bought_per_band_in_kwh,
        "cost_integrated_in_euro": determinants.cost_integrated_in_euro,
        "revenue_integrated_in_euro": determinants.revenue_integrated_in_euro,
        "peak_per_billing_period_in_kw": determinants.peak_per_billing_period_in_kw,
        "annual_peak_in_kw": determinants.annual_peak_in_kw,
        "mean_spot_price_in_euro_per_kwh": determinants.mean_spot_price_in_euro_per_kwh,
    }


def billing_from_json(raw: dict) -> BillingDeterminants:
    """Deserialize `BillingDeterminants`; only carrier and bought volume are required.

    Every other determinant defaults to "not measured", so a test input can state a bare annual consumption.
    """
    return BillingDeterminants(
        carrier=EnergyCarrier(raw["carrier"]),
        energy_bought_in_kwh=raw["energy_bought_in_kwh"],
        energy_sold_in_kwh=raw.get("energy_sold_in_kwh", 0.0),
        energy_bought_per_band_in_kwh=raw.get("energy_bought_per_band_in_kwh", {}),
        cost_integrated_in_euro=raw.get("cost_integrated_in_euro"),
        revenue_integrated_in_euro=raw.get("revenue_integrated_in_euro"),
        peak_per_billing_period_in_kw=raw.get("peak_per_billing_period_in_kw", []),
        annual_peak_in_kw=raw.get("annual_peak_in_kw", 0.0),
        mean_spot_price_in_euro_per_kwh=raw.get("mean_spot_price_in_euro_per_kwh"),
    )


def asset_to_json(asset: ExistingAsset) -> dict:
    """Serialize one existing asset, i.e. a piece of the building as it was before the measure.

    The fields are what the brownfield arithmetic needs: installation year (remaining life, first replacement,
    anyway credit), functionality, carrier, an optional like-for-like replacement price and removal cost,
    `anyway_share` (the share of the avoided like-for-like replacement credited, "Sowieso" share),
    `replaced_by_asset_classes`, which marks it as replaced by the measure, and the age, service life and number of units it
    states where they are not derived from the year, the class and one unit. Used for register entries and for the subsidy context's `existing_heating`.
    """
    return {
        "asset_class": asset.asset_class.name,
        "size": asset.size,
        "size_unit": asset.size_unit.name,
        "installation_year": asset.installation_year,
        "replacement_cost_override_in_euro": UncertainValue.optional_to_json(asset.replacement_cost_override_in_euro),
        "removal_cost_in_euro": UncertainValue.optional_to_json(asset.removal_cost_in_euro),
        "is_functional": asset.is_functional,
        "energy_carrier": asset.energy_carrier.value if asset.energy_carrier else None,
        "replaced_by_asset_classes": [asset_class.name for asset_class in asset.replaced_by_asset_classes],
        "anyway_share": asset.anyway_share,
        "installation_year_origin": (
            asset.installation_year_origin.value if asset.installation_year_origin is not None else None
        ),
        "installation_year_request_pointer": asset.installation_year_request_pointer,
        "subject": asset.subject,
        "stated_age_in_years": asset.stated_age_in_years,
        "stated_service_life_in_years": asset.stated_service_life_in_years,
        "lifetime_of_asset_class": asset.lifetime_of_asset_class.name if asset.lifetime_of_asset_class else None,
        "count": asset.count,
    }


def asset_from_json(item: dict) -> ExistingAsset:
    """Deserialize one existing asset, the inverse of `asset_to_json`.

    `is_functional` defaults to True and the replacement declarations to empty: an old but working device that stays.
    """
    return ExistingAsset(
        asset_class=ComponentType[item["asset_class"]],
        size=item["size"],
        size_unit=Units[item["size_unit"]],
        installation_year=item["installation_year"],
        replacement_cost_override_in_euro=UncertainValue.optional_from_json(
            item.get("replacement_cost_override_in_euro")
        ),
        # Optional key; older files lack it, and the device row then states the removal cost.
        removal_cost_in_euro=UncertainValue.optional_from_json(item.get("removal_cost_in_euro")),
        is_functional=item.get("is_functional", True),
        energy_carrier=EnergyCarrier(item["energy_carrier"]) if item.get("energy_carrier") else None,
        replaced_by_asset_classes=[ComponentType[name] for name in item.get("replaced_by_asset_classes", [])],
        # Optional key; older files lack it, and 1.0 is the full like-for-like credit.
        anyway_share=item.get("anyway_share", 1.0),
        # Optional key; older files lack it.
        installation_year_origin=(
            InstallationYearOrigin(item["installation_year_origin"])
            if item.get("installation_year_origin")
            else None
        ),
        # Optional key; older files lack it.
        installation_year_request_pointer=item.get("installation_year_request_pointer"),
        # Optional key; older files lack it.
        subject=item.get("subject"),
        # Optional keys; older files lack them.
        stated_age_in_years=item.get("stated_age_in_years"),
        stated_service_life_in_years=item.get("stated_service_life_in_years"),
        lifetime_of_asset_class=ComponentType[item["lifetime_of_asset_class"]] if item.get("lifetime_of_asset_class") else None,
        count=item.get("count", 1),
    )


def register_to_json(register: Optional[ExistingAssetRegister]) -> Optional[list]:
    """Serialize the existing-asset register, keeping None distinct from an empty list.

    None means greenfield; an empty list means brownfield with nothing registered. Each selects different perspectives
    (`perspectives.select_applicable`).
    """
    if register is None:
        return None
    return [asset_to_json(asset) for asset in register.assets]


def register_from_json(raw: Optional[list]) -> Optional[ExistingAssetRegister]:
    """Deserializes the existing-asset register, keeping null distinct from an empty list."""
    if raw is None:
        return None
    return ExistingAssetRegister(assets=[asset_from_json(item) for item in raw])


def subsidy_context_to_json(context: SubsidyContext) -> dict:
    """Serialize the subsidy context: the applicant and building answers the eligibility conditions read.

    Every field is written even when None, because an unanswered field is undetermined in the condition language, not
    false. `building.existing_heating` matters for the DE catalog's BEG speed bonus. `stated_origins` is written as
    an object of condition field -> statement, so a staged plan re-priced from the stored file records each answer
    with the origin its caller stated.
    """
    building = context.building
    return {
        "applicant": {
            "actor": context.applicant.actor.value,
            "taxable_household_income_in_euro": context.applicant.taxable_household_income_in_euro,
            "household_size": context.applicant.household_size,
            "main_residence": context.applicant.main_residence,
            "region": context.applicant.region,
            "receives_means_tested_benefit": context.applicant.receives_means_tested_benefit,
            "first_time_buyer": context.applicant.first_time_buyer,
            "managed_full_retrofit": context.applicant.managed_full_retrofit,
        },
        "building": {
            "construction_year": building.construction_year,
            "dwelling_units": building.dwelling_units,
            "dwelling_type": building.dwelling_type.value if building.dwelling_type else None,
            "heated_floor_area_in_m2": building.heated_floor_area_in_m2,
            "residential_floor_area_in_m2": building.residential_floor_area_in_m2,
            "commercial_floor_area_in_m2": building.commercial_floor_area_in_m2,
            "heritage_status": building.heritage_status.value if building.heritage_status else None,
            "energy_performance_class": building.energy_performance_class,
            "existing_heating": asset_to_json(building.existing_heating) if building.existing_heating else None,
            "has_renovation_roadmap": building.has_renovation_roadmap,
        },
        "stated_origins": {name: statement.to_json() for name, statement in context.stated_origins.items()},
    }


def subsidy_context_from_json(raw: dict) -> SubsidyContext:
    """Deserialize the subsidy context; an empty dict yields an owner-occupier context with nothing answered.

    Only `heritage_status` gets a concrete default (NONE), as in `SubsidyBuildingContext`. A file without
    `stated_origins` states none.
    """
    applicant_raw = raw.get("applicant", {})
    building_raw = raw.get("building", {})
    # Optional key; older files lack it and the value stays None.
    existing_heating_raw = building_raw.get("existing_heating")
    return SubsidyContext(
        applicant=ApplicantProfile(
            actor=ApplicantActor(applicant_raw.get("actor", "OWNER_OCCUPIER")),
            taxable_household_income_in_euro=applicant_raw.get("taxable_household_income_in_euro"),
            household_size=applicant_raw.get("household_size"),
            main_residence=applicant_raw.get("main_residence"),
            region=applicant_raw.get("region"),
            receives_means_tested_benefit=applicant_raw.get("receives_means_tested_benefit"),
            first_time_buyer=applicant_raw.get("first_time_buyer"),
            managed_full_retrofit=applicant_raw.get("managed_full_retrofit"),
        ),
        building=SubsidyBuildingContext(
            construction_year=building_raw.get("construction_year"),
            dwelling_units=building_raw.get("dwelling_units", 1),
            dwelling_type=DwellingType(building_raw["dwelling_type"])
            if building_raw.get("dwelling_type")
            else None,
            heated_floor_area_in_m2=building_raw.get("heated_floor_area_in_m2"),
            residential_floor_area_in_m2=building_raw.get("residential_floor_area_in_m2"),
            commercial_floor_area_in_m2=building_raw.get("commercial_floor_area_in_m2", 0.0),
            heritage_status=HeritageStatus(building_raw["heritage_status"])
            if building_raw.get("heritage_status")
            else HeritageStatus.NONE,
            energy_performance_class=building_raw.get("energy_performance_class"),
            existing_heating=asset_from_json(existing_heating_raw) if existing_heating_raw else None,
            has_renovation_roadmap=building_raw.get("has_renovation_roadmap"),
        ),
        stated_origins={name: StatedProvenance.from_json(item) for name, item in raw.get("stated_origins", {}).items()},
    )


def inputs_to_json(inputs: EvaluationInputs) -> dict:
    """Serialize `EvaluationInputs` to the ``economic_inputs.json`` structure.

    Every field of `EvaluationInputs` appears and no economic assumption does (no prices, rates or perspectives); the
    price basis year is derived downstream from `simulation_year`. `write_inputs` adds the country and the resolved
    price basis year beside this payload. A field added to `EvaluationInputs` but not here is lost on re-pricing; the
    round-trip tests in ``tests/test_economics_data_and_integration.py`` catch that.
    """
    return {
        "simulation_year": inputs.simulation_year,
        "weather_year": inputs.weather_year,
        "simulated_period_fraction": inputs.simulated_period_fraction,
        "cost_facts": [
            {"subject": subject_facts.subject, "facts": facts_to_json(subject_facts.facts)}
            for subject_facts in inputs.cost_facts
        ],
        "billing": [billing_to_json(determinants) for determinants in inputs.billing],
        # Extraction failures travel with the extract, so re-pricing an archived run fails the same way as the
        # original instead of pricing a smaller system.
        "unresolved_subjects": [
            {"subject": unresolved.subject, "reason": unresolved.reason}
            for unresolved in inputs.unresolved_subjects
        ],
        "existing_assets": register_to_json(inputs.existing_assets),
        "subsidy_context": subsidy_context_to_json(inputs.subsidy_context),
        # Contracts are embedded in full, so re-pricing uses the same contract data rather than whatever the
        # tariffs directory holds.
        "tariff_contracts": {
            carrier.value: contract_to_json(contract) for carrier, contract in inputs.tariff_contracts.items()
        },
        "consumed_tariff_ids": inputs.consumed_tariff_ids,
        "annual_heat_demand_in_kwh": inputs.annual_heat_demand_in_kwh,
        "useful_heat_of_simulated_period_in_kwh": inputs.useful_heat_of_simulated_period_in_kwh,
        "useful_heat_of_simulated_period_by_kind_in_kwh": dict(
            inputs.useful_heat_of_simulated_period_by_kind_in_kwh
        ),
        "building_specific_emissions_in_kg_per_m2_a": inputs.building_specific_emissions_in_kg_per_m2_a,
        "heated_floor_area_in_m2": inputs.heated_floor_area_in_m2,
        "living_area_in_m2": inputs.living_area_in_m2,
        "current_cold_rent_in_euro_per_m2_month": inputs.current_cold_rent_in_euro_per_m2_month,
        "stated_origins": {name: statement.to_json() for name, statement in inputs.stated_origins.items()},
        # Which subjects are HiSim components, and their KPI source (kpi_address_spec.md); the staged document's
        # rows carry it. None only for a record read from an older file.
        "component_sources": (
            None
            if inputs.component_sources is None
            else {subject: source.to_dict() for subject, source in inputs.component_sources.items()}
        ),
        # The energy of every declared port, loop tag and meter exchange the energy balance computed; totals only.
        "port_energies": None if inputs.port_energies is None else inputs.port_energies.to_json(),
    }


def contracts_from_json(raw: dict, tariffs_base_path: Optional[str] = None) -> Dict[EnergyCarrier, Any]:
    """Read the tariff contracts of an inputs file.

    ``tariff_contracts`` holds full contract objects; older files hold ``tariff_contract_ids``, resolved against the
    tariffs directory. Contracts generated from the price entries are skipped in both forms, because the evaluator
    regenerates them at the price basis year (which keeps scenario price overlays effective). An embedded contract is
    recognized by its ``is_default_contract`` flag, an id by `TariffContract.is_default_contract_id`; a loaded id-only
    contract whose flag is set is skipped too.
    """
    contracts: Dict[EnergyCarrier, Any] = {}
    embedded = raw.get("tariff_contracts")
    if embedded:
        for carrier_name, contract_raw in embedded.items():
            contract = contract_from_json(contract_raw)
            if contract.is_default_contract:
                continue
            contracts[EnergyCarrier(carrier_name)] = contract
        return contracts
    for carrier_name, contract_id in (raw.get("tariff_contract_ids") or {}).items():
        if TariffContract.is_default_contract_id(contract_id):
            continue  # never had a file; regenerated from the price entries at the basis year
        contract = load_tariff_contract(contract_id, tariffs_base_path)
        if contract.is_default_contract:
            continue
        contracts[EnergyCarrier(carrier_name)] = contract
    return contracts


def inputs_from_json(raw: dict, tariffs_base_path: Optional[str] = None) -> EvaluationInputs:
    """Deserialize `EvaluationInputs`; only `simulation_year` and `simulated_period_fraction` are required.

    Used by every consumer that did not run the simulation: the `evaluate`, `explain` and `report` CLI commands and
    tests with hand-written input files. Other fields fall back to their dataclass defaults.
    The fraction is the only trace of the run's length. A run of more than a year has to be refused when its file is
    written: here, energy of two years stored with a fraction of 1.0 reads as that of one.

    Args:
        raw: The parsed ``economic_inputs.json`` payload.
        tariffs_base_path: Directory to resolve contract ids against; needed only for older files that store ids.

    Returns:
        The reconstructed record; evaluating it must reproduce the original result.
    """
    contracts = contracts_from_json(raw, tariffs_base_path)
    return EvaluationInputs(
        simulation_year=raw["simulation_year"],
        simulated_period_fraction=raw["simulated_period_fraction"],
        cost_facts=[
            SubjectCostFacts(subject=item["subject"], facts=facts_from_json(item["facts"]))
            for item in raw.get("cost_facts", [])
        ],
        billing=[billing_from_json(item) for item in raw.get("billing", [])],
        unresolved_subjects=[
            UnresolvedSubject(subject=item["subject"], reason=item["reason"])
            for item in raw.get("unresolved_subjects", [])
        ],
        existing_assets=register_from_json(raw.get("existing_assets")),
        subsidy_context=subsidy_context_from_json(raw.get("subsidy_context", {})),
        tariff_contracts=contracts,
        consumed_tariff_ids=raw.get("consumed_tariff_ids", []),
        annual_heat_demand_in_kwh=raw.get("annual_heat_demand_in_kwh"),
        useful_heat_of_simulated_period_in_kwh=raw.get("useful_heat_of_simulated_period_in_kwh"),
        # Optional key; older files lack it. Carriers use their member names; the two legacy kind
        # names are mapped onto them, and any other key is refused rather than silently ignored.
        useful_heat_of_simulated_period_by_kind_in_kwh=_useful_heat_by_carrier_in_kwh_from_json(raw),
        building_specific_emissions_in_kg_per_m2_a=raw.get("building_specific_emissions_in_kg_per_m2_a"),
        heated_floor_area_in_m2=raw.get("heated_floor_area_in_m2"),
        living_area_in_m2=raw.get("living_area_in_m2"),
        current_cold_rent_in_euro_per_m2_month=raw.get("current_cold_rent_in_euro_per_m2_month"),
        # Optional key; older files load with no stated origin, so their facts are recorded as the setup's.
        stated_origins={name: StatedProvenance.from_json(item) for name, item in raw.get("stated_origins", {}).items()},
        component_sources=_component_sources_from_json(raw),
        # Optional key; an older file, and inputs built without a run, read as None.
        port_energies=None if raw.get("port_energies") is None else PortEnergies.from_json(raw["port_energies"]),
        # Optional key; older files lack it and read back as None.
        weather_year=_weather_year_from_json(raw),
    )


def _weather_year_from_json(raw: dict) -> Optional[int]:
    """Read ``weather_year`` from an ``economic_inputs.json`` payload, returning ``None`` when absent or null.

    Args:
        raw: The parsed ``economic_inputs.json`` payload.

    Returns:
        The integer weather year, or ``None``.

    Raises:
        ValueError: If the stored value is neither ``None`` nor an integer (booleans are refused).
    """
    value = raw.get("weather_year")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"economic_inputs.json: weather_year must be an integer or null, got {value!r}.")
    return value


def _useful_heat_by_carrier_in_kwh_from_json(raw: dict) -> Dict[str, float]:
    """Read the delivered-heat split of an inputs file, accepting the legacy kind names.

    Files written before the ports became the heat source key the map by ``UsefulHeatKind`` value
    (``ROOM_HEATING``, ``HOT_WATER``); current files use the carriers' member names
    (``SPACE_HEATING_HEAT``, ``DOMESTIC_HOT_WATER_HEAT``). A legacy key is mapped onto its carrier,
    and an unknown key or a file naming the same carrier twice is refused instead of dropped.

    Args:
        raw: The parsed ``economic_inputs.json`` payload.

    Returns:
        Carrier member name -> useful heat in kWh over the simulated period; empty when the key is absent.

    Raises:
        ValueError: If the split is not an object, names a carrier other than the two heat carriers or
            their legacy aliases, or states the same carrier under both its current and legacy key.
    """
    entries = raw.get("useful_heat_of_simulated_period_by_kind_in_kwh")
    if entries is None:
        return {}
    if not isinstance(entries, dict):
        raise ValueError(
            "economic_inputs.json: useful_heat_of_simulated_period_by_kind_in_kwh is not an object: "
            f"{entries!r}"
        )
    aliases = {
        heat_flows.HeatFlowRules.ROOM_HEAT_CARRIER.name: heat_flows.HeatFlowRules.ROOM_HEAT_CARRIER.name,
        heat_flows.HeatFlowRules.HOT_WATER_CARRIER.name: heat_flows.HeatFlowRules.HOT_WATER_CARRIER.name,
        "ROOM_HEATING": heat_flows.HeatFlowRules.ROOM_HEAT_CARRIER.name,
        "HOT_WATER": heat_flows.HeatFlowRules.HOT_WATER_CARRIER.name,
    }
    by_carrier: Dict[str, float] = {}
    for key, kwh in entries.items():
        carrier = aliases.get(key)
        if carrier is None:
            raise ValueError(
                "economic_inputs.json: unknown heat carrier key "
                f"{key!r} in useful_heat_of_simulated_period_by_kind_in_kwh; expected one of "
                f"{sorted(aliases)}"
            )
        if carrier in by_carrier:
            raise ValueError(
                "economic_inputs.json: useful_heat_of_simulated_period_by_kind_in_kwh states the "
                f"carrier {carrier!r} more than once (current and legacy keys both present)"
            )
        by_carrier[carrier] = float(kwh)
    return by_carrier


def _component_sources_from_json(raw: dict) -> Optional[Dict[str, KpiSource]]:
    """Read the subject-to-KPI-source map of an inputs file.

    A file without the field yields None (unknown), never an empty map (no components), so a reader that needs the
    sources, such as the staged document's ``by_subject[].source``, can refuse it.

    Raises:
        ValueError: If the field is not a map of subject to source object, a source lacks ``name`` or has an unknown
            key (:meth:`KpiSource.from_json_object`), or a source's name differs from its subject.
    """
    if "component_sources" not in raw or raw["component_sources"] is None:
        return None
    entries = raw["component_sources"]
    if not isinstance(entries, dict):
        raise ValueError(f"economic_inputs.json: component_sources is not an object: {entries!r}")
    sources: Dict[str, KpiSource] = {}
    for subject, source_raw in entries.items():
        source = KpiSource.from_json_object(source_raw, f"economic_inputs.json: component_sources['{subject}']")
        if source.name != subject:
            raise ValueError(
                f"economic_inputs.json: component_sources files the source named '{source.name}' under "
                f"the subject '{subject}'; a component's subject is its runtime name."
            )
        sources[subject] = source
    return sources


def write_inputs(
    inputs: EvaluationInputs,
    result_directory: str,
    country: Optional[str] = None,
    price_basis_year: Optional[int] = None,
) -> str:
    """Write ``economic_inputs.json`` into the result directory and return its path.

    `bridge.py` calls it right after extraction, before the cost database is consulted, so the file is a faithful
    extract of the simulation even when nothing can be priced. The JSON is indented for humans to read and diff. Beside
    the extract it writes the country and the resolved price basis year (`SerializationFileNames.COUNTRY_KEY`,
    `SerializationFileNames.PRICE_BASIS_YEAR_KEY`), since a consumer holding only this file, such as a staged plan
    built from finished jobs, cannot derive them. Both values come from the caller.

    Args:
        inputs: The extract to write.
        result_directory: Where ``economic_inputs.json`` goes.
        country: The ISO-3166 alpha-2 code the run was priced for, or None if unknown (e.g. a test extract). The key is
            written either way.
        price_basis_year: The resolved basis year the run priced at, or None if unknown. The key is written either way.

    Returns:
        The path written.
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    payload = inputs_to_json(inputs)
    payload[SerializationFileNames.COUNTRY_KEY] = country
    payload[SerializationFileNames.PRICE_BASIS_YEAR_KEY] = price_basis_year
    with open(path, "w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2)
    return path


def read_stored_country(result_directory: str) -> Optional[str]:
    """Return the country a stored extract was priced for, or None when the file does not say.

    A staged plan reads its stage directories' country from here, since they hold only ``economic_inputs.json`` and the
    mapping report. None is returned for no file, no key, an explicit null or a non-string value; there is deliberately
    no default country.

    Example::

        read_stored_country("jobs/baseline/results")  # -> "IE"

    Args:
        result_directory: A directory holding ``economic_inputs.json``.

    Returns:
        The ISO-3166 alpha-2 code, or None when the file states none.
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as file:
        raw = json.load(file)
    country = raw.get(SerializationFileNames.COUNTRY_KEY)
    return country if isinstance(country, str) else None


def read_stored_price_basis_year(result_directory: str) -> Optional[int]:
    """Return the price basis year a stored extract was priced at, or None when the file does not say.

    The companion of `read_stored_country` for staged plans; re-deriving the year from `simulation_year` could price at
    a different level than the runs behind the plan. None is returned for no file, no key, an explicit null or a
    non-integer value (``True`` counts as non-integer).

    Example::

        read_stored_price_basis_year("jobs/baseline/results")  # -> 2026

    Args:
        result_directory: A directory holding ``economic_inputs.json``.

    Returns:
        The resolved basis year, or None when the file states none.
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as file:
        raw = json.load(file)
    year = raw.get(SerializationFileNames.PRICE_BASIS_YEAR_KEY)
    return year if isinstance(year, int) and not isinstance(year, bool) else None


def read_inputs(result_directory: str, tariffs_base_path: Optional[str] = None) -> EvaluationInputs:
    """Read ``economic_inputs.json`` from a result directory, possibly archived years ago.

    The directory can be re-priced against a newer database or catalog without the original setup, HiSim version or
    weather data. ``tariffs_base_path`` is only used for older files that reference contracts by id.

    Raises:
        OSError: If the directory holds no ``economic_inputs.json``; callers read this as "not a lifecycle-cost run".
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    with open(path, encoding="utf-8") as file:
        return inputs_from_json(json.load(file), tariffs_base_path)


# ---------------------------------------------------------------------- stored results
#
# The inverse of the export set, so `python -m hisim.economics report` can render a stored evaluation without
# rebuilding database, catalog and evaluator. Three files carry a full `EvaluationMatrix`: `lifecycle_costs.json`
# (the context, and the KPIs for other readers), `cash_flow_timeline.csv` (the entries the KPIs are calculated from) and,
# when present, `cost_provenance.json` (the ledger). The result also carries the physical quantities, reference areas, scope and simulation year the
# reports need. A reload cannot reproduce `source_resolver`; the report reads its source list from the stored
# input audit instead (`input_audit.read_input_audit`).


def require_schema_version(raw: Any, *, expected: int, source: str) -> None:
    """Refuse a versioned economics file whose ``schema_version`` is absent or another than the expected one.

    Args:
        raw: The parsed file.
        expected: The version this HiSim reads.
        source: The file, for the error message.

    Raises:
        CostDataError: If `raw` is not an object, or its version is absent or not the integer `expected` (``true``,
            ``1.0`` and ``"1"`` are refused).
    """
    found = raw.get(EvaluationMatrix.SCHEMA_VERSION_KEY) if isinstance(raw, Mapping) else None
    if not isinstance(found, int) or isinstance(found, bool) or found != expected:
        raise CostDataError(
            f"{source}: {EvaluationMatrix.SCHEMA_VERSION_KEY} is {found!r}, this HiSim reads {expected}. "
            "An older HiSim writes none. Run the simulation again, or price the stored inputs again with "
            "`python -m hisim.economics evaluate <directory> --parameters <file>`."
        )


@contextmanager
def _refusing_damage(source: str) -> Iterator[None]:
    """Turn what a missing key or a value of the wrong type raises while `source` is read into one refusal.

    Example: a perspective without its heat subjects ends with ``"lifecycle_costs.json, perspective 'gross' is damaged
    (KeyError: 'heat_subjects'). Run the economic evaluation again."``.

    Args:
        source: The file and the place in it, for the message.

    Raises:
        CostDataError: For every `KeyError`, `AttributeError`, `TypeError` and `ValueError` of the block; a
            `CostDataError` passes as it is.
    """
    try:
        yield
    except CostDataError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise CostDataError(f"{source} is damaged ({type(error).__name__}: {error}). Run the economic evaluation again.") from error


def _no_cash_flows(finding: str) -> CostDataError:
    """Return the refusal of a stored evaluation without the cash flows its figures are calculated from.

    Args:
        finding: What is missing, as a sentence without its full stop.
    """
    return CostDataError(f"{finding}. The figures of a stored evaluation are calculated from its cash flows. Run the economic evaluation again.")


class StoredFigures:
    """Compares the figures written in ``lifecycle_costs.json`` with the ones calculated from the stored timeline."""

    #: The largest relative difference that counts as rounding. The same Python calculates the same figure bit for bit,
    #: but the power function behind the discount factor may differ in the last digit on another operating system.
    RELATIVE_TOLERANCE: ClassVar[float] = 1e-9
    #: The same for figures near zero, such as costs and credits that cancel, in the figure's own unit (EUR, kg).
    ABSOLUTE_TOLERANCE: ClassVar[float] = 1e-6

    @staticmethod
    def _is_number(value: Any) -> bool:
        """Return whether a JSON value is a number; Python counts ``true`` and ``false`` as integers."""
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    @classmethod
    def first_difference(cls, stored: Any, calculated: Any, path: str) -> Optional[str]:
        """Return where and how a stored JSON value first differs from the calculated one, or None if they agree.

        Two numbers agree within rounding, whether the file has them as ``1`` or ``1.0``; ``true`` is no number. All other
        values have to be equal.

        Example: ``"npv_by_component.HeatPump: stored 1.0, calculated 21000.0"``.

        Args:
            stored: The value in the file: a number, a string, None, a list or an object.
            calculated: The value `LifecycleCostResult.to_json` gives now.
            path: The dotted path of the value, for the text.
        """
        if isinstance(stored, dict) and isinstance(calculated, dict) and stored.keys() == calculated.keys():
            pairs = [(stored[key], calculated[key], f"{path}.{key}") for key in calculated]
        elif isinstance(stored, list) and isinstance(calculated, list) and len(stored) == len(calculated):
            pairs = [(old, new, f"{path}[{index}]") for index, (old, new) in enumerate(zip(stored, calculated, strict=True))]
        elif cls._is_number(stored) and cls._is_number(calculated):
            if math.isclose(stored, calculated, rel_tol=cls.RELATIVE_TOLERANCE, abs_tol=cls.ABSOLUTE_TOLERANCE):
                return None
            return f"{path}: stored {stored!r}, calculated {calculated!r}"
        else:
            return None if type(stored) is type(calculated) and stored == calculated else f"{path}: stored {stored!r}, calculated {calculated!r}"
        differences = (cls.first_difference(old, new, inner_path) for old, new, inner_path in pairs)
        return next((difference for difference in differences if difference is not None), None)

    @classmethod
    def require_agreement(cls, raw: Mapping[str, Any], result: LifecycleCostResult) -> None:
        """Refuse a stored perspective whose written KPIs are not the ones its stored cash flows give.

        It finds a file edited by hand, two files of different evaluations, and a file whose figures this HiSim would
        calculate differently.

        Args:
            raw: The perspective's entry of ``lifecycle_costs.json``.
            result: The result rebuilt from the stored timeline and context.

        Raises:
            CostDataError: If a KPI is missing in `raw` or differs by more than rounding.
        """
        calculated = result.to_json()
        for key in LifecycleCostResult.DERIVED_AGGREGATE_KEYS:
            difference = cls.first_difference(raw[key], calculated[key], key) if key in raw else f"{key} is missing"
            if difference is not None:
                raise CostDataError(
                    f"{ExportFileNames.LIFECYCLE_COSTS_FILE_NAME} and {ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} do not "
                    f"belong together, perspective {result.perspective_id!r}: {difference}. Run the economic evaluation again."
                )


def _decision_from_json(raw: dict) -> SubsidyDecision:
    """Rebuild one measure's `SubsidyDecision`, the audit trail, from stored results.

    Restores the applied schemes (payout kind, schedule, loan terms, which caps bound in which slot), the rejected ones
    with their reason, and the undetermined ones with the most an unanswered question could still be worth.
    """
    other_slot_combinations = raw.get("other_slot_optimal_combination") or {}
    return SubsidyDecision(
        measure_subject=raw["measure_subject"],
        applied=[
            SubsidyAward(
                scheme_id=item["scheme_id"],
                payout_kind=PayoutKind(item["payout_kind"]),
                upfront_amount=UncertainValue.from_json(item["upfront_amount"]),
                schedule_amounts=[UncertainValue.from_json(a) for a in item.get("schedule_amounts", [])],
                operational_rate_per_kwh=item.get("operational_rate_per_kwh", 0.0),
                operational_carrier=(
                    EnergyCarrier(item["operational_carrier"]) if item.get("operational_carrier") else None
                ),
                operational_duration_years=item.get("operational_duration_years", 0),
                loan_interest_rate=item.get("loan_interest_rate"),
                loan_term_in_years=item.get("loan_term_in_years"),
                # No default: an absent grant share means "not stated by the award" (inherit the
                # plan's), which is a different instruction than a stated 0.0.
                loan_repayment_grant_share=item.get("loan_repayment_grant_share"),
                reduced_vat_rate=item.get("reduced_vat_rate"),
                caps_binding_per_slot=(
                    PerSlot.from_stored(
                        item["caps_binding_per_slot"],
                        context=f"SubsidyAward[{item.get('scheme_id')}].caps_binding_per_slot",
                    )
                    if item.get("caps_binding_per_slot")
                    else None
                ),
                # Optional key; older results lack it, and the report then states the amount without the
                # multiplication behind it.
                benefit_rate=item.get("benefit_rate"),
                benefit_rate_before_group_cap=item.get("benefit_rate_before_group_cap"),
                benefit_rate_before_overall_cap=item.get("benefit_rate_before_overall_cap"),
                eligible_basis_in_euro=(
                    UncertainValue.from_json(item["eligible_basis_in_euro"])
                    if item.get("eligible_basis_in_euro") is not None
                    else None
                ),
                eligible_basis_cap_in_euro=item.get("eligible_basis_cap_in_euro"),
                # Optional key; older results lack it, and the award's `label` then falls back to the scheme id.
                display_name=item.get("display_name") or "",
            )
            for item in raw.get("applied", [])
        ],
        rejected=list(raw.get("rejected", [])),
        undetermined=list(raw.get("undetermined", [])),
        undetermined_upper_bound_in_euro=raw.get("undetermined_upper_bound_in_euro", 0.0),
        other_slot_optimal_combination=(
            PerSlot.from_stored(
                other_slot_combinations,
                context="SubsidyDecision.other_slot_optimal_combination",
                default=None,
            )
            if other_slot_combinations
            else None
        ),
    )


def read_cash_flow_timelines(result_directory: str) -> Dict[str, CashFlowTimeline]:
    """Read ``cash_flow_timeline.csv`` back into one timeline per perspective.

    The stored timeline is the full allocated one (all payers); the perspective's scope comes from
    `LifecycleCostResult.scope_payer`.

    Raises:
        CostDataError: If ``cash_flow_timeline.csv`` is missing from `result_directory`, lacks a column, or has a row that
            is no cash flow, for example one with a heat-cost share of 2.
    """
    path = os.path.join(result_directory, ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME)
    if not os.path.isfile(path):
        raise _no_cash_flows(f"No {ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} in {result_directory!r}")
    entries: Dict[str, List[CashFlowEntry]] = {}
    with open(path, newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file, delimiter=";")
        missing = [name for name in CashFlowTimelineColumns.ALL if name not in (reader.fieldnames or ())]
        if missing:
            raise CostDataError(f"{path} has no column {', '.join(missing)}. Run the economic evaluation again.")
        for row in reader:
            with _refusing_damage(f"{path}, line {reader.line_num}"):
                entries.setdefault(row["perspective"], []).append(_entry_from_row(row))
    return {perspective: CashFlowTimeline(entries=of_perspective) for perspective, of_perspective in entries.items()}


def _entry_from_row(row: Mapping[Optional[str], Any]) -> CashFlowEntry:
    """Return the cash flow of one row of ``cash_flow_timeline.csv``.

    Args:
        row: The cells by column name, as `csv.DictReader` gives them: None as a value for a missing cell, None as a key
            for the cells beyond the last column.

    Raises:
        ValueError: If a cell is missing or left over, or its text is no value of its column.
    """
    if None in row or None in row.values():
        raise ValueError("the row has another number of cells than the header")
    return CashFlowEntry(
        year=int(row["year"]),
        amount_in_euro=UncertainValue(
            best_estimate=float(row["nominal_best_estimate"]),
            minimum=float(row["nominal_min"]),
            maximum=float(row["nominal_max"]),
        ),
        category=CostCategory(row["category"]),
        subject=row["subject"],
        subject_kind=SubjectKind(row["subject_kind"]),
        payer=Actor(row["payer"]),
        subsidy_scheme_id=row["subsidy_scheme_id"] or None,
        provenance_ids=tuple(int(part) for part in row["provenance_ids"].split()),
        heat_cost_share=float(row["heat_cost_share"]) if row["heat_cost_share"] else None,
    )


def anyway_credits_to_json_fields(anyway_credits: Dict[str, AnywayCredit]) -> Dict[str, dict]:
    """Serialize anyway-credit records as the three stored JSON keys.

    Delegates to :meth:`AnywayCredit.to_json_fields`.

    Args:
        anyway_credits: Subject -> the booked anyway credit.

    Returns:
        The three maps ``anyway_share_by_subject``, ``anyway_basis_by_subject`` and
            ``anyway_basis_kind_by_subject`` in that order.
    """
    return AnywayCredit.to_json_fields(anyway_credits)


def anyway_credits_from_json(raw: dict, perspective_id: str = "") -> Dict[str, AnywayCredit]:
    """Rebuild the per-subject anyway-credit records from the three stored JSON keys.

    Args:
        raw: One perspective's entry of ``lifecycle_costs.json``.
        perspective_id: Optional perspective identifier included in validation errors.

    Returns:
        Subject -> the stored anyway credit, in the stored subject order. An absent
            ``anyway_share_by_subject`` (with no orphan basis/kind entries) yields an empty map,
            as for legacy files written before anyway credits existed.

    Raises:
        ValueError: If the stored maps disagree about which subjects carry a credit (a basis or
            basis kind without a share, or a basis kind without a basis), or if a basis kind is
            non-string / unknown.
    """
    prefix = f"Perspective {perspective_id!r}: " if perspective_id else ""
    shares = raw.get("anyway_share_by_subject", {})
    bases = raw.get("anyway_basis_by_subject", {})
    kinds = raw.get("anyway_basis_kind_by_subject", {})
    orphans = (set(bases) | set(kinds)) - set(shares)
    if orphans:
        raise ValueError(
            f"{prefix}Anyway credit records disagree: {sorted(orphans)} carry a basis or a basis kind "
            "but no share. An anyway credit is share x basis, so neither half stands alone."
        )
    nameless = set(kinds) - set(bases)
    if nameless:
        raise ValueError(
            f"{prefix}Anyway credit records disagree: {sorted(nameless)} name a basis kind but record no "
            "basis to apply it to."
        )
    records: Dict[str, AnywayCredit] = {}
    for subject, share in shares.items():
        share_value = float(share)
        basis_value = float(bases[subject]) if subject in bases else None
        if subject in kinds:
            raw_kind = kinds[subject]
            if not isinstance(raw_kind, str):
                raise ValueError(
                    f"{prefix}Anyway credit basis kind for {subject!r} must be a string, got {raw_kind!r}."
                )
            kind_value = raw_kind
        else:
            kind_value = AnywayBasisKinds.UNRECORDED
        records[subject] = AnywayCredit(
            share=share_value,
            basis_in_euro=basis_value,
            basis_kind=kind_value,
        )
    return records


def result_from_json(
    raw: Dict[str, Any],
    timeline: Optional[CashFlowTimeline],
    ledger: Optional[ProvenanceLedger] = None,
) -> LifecycleCostResult:
    """Rebuild one perspective's `LifecycleCostResult` from its ``lifecycle_costs.json`` entry and timeline.

    The KPIs are calculated from the timeline, as on the result the evaluator returned. The ones written in `raw` are
    only compared with them.

    Args:
        raw: One perspective's entry of ``lifecycle_costs.json``. It has no schema version, which stands once at the top
            of the file; `matrix_from_json` checks it.
        timeline: That perspective's cash flows from ``cash_flow_timeline.csv``; None, if there are none, is refused.
        ledger: That perspective's provenance ledger, if ``cost_provenance.json`` was present.

    Returns:
        The reconstructed result, equivalent to what the evaluator produced.

    Raises:
        CostDataError: If there is no timeline, if a key is missing or its value is of the wrong type, or if a KPI
            written in `raw` is not the one the timeline gives.
    """
    perspective_id = raw.get("perspective") if isinstance(raw, dict) else None
    if timeline is None:
        raise _no_cash_flows(f"{ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} has no cash flows of the perspective {perspective_id!r}")
    with _refusing_damage(f"{ExportFileNames.LIFECYCLE_COSTS_FILE_NAME}, perspective {perspective_id!r}"):
        result = _result_of(raw, timeline, ledger)
        StoredFigures.require_agreement(raw, result)
    return result


def _result_of(raw: Dict[str, Any], timeline: CashFlowTimeline, ledger: Optional[ProvenanceLedger]) -> LifecycleCostResult:
    """Return the result of the stored context and the timeline, without a look at the KPIs written in `raw`."""
    heat_subjects = raw["heat_subjects"]
    if not isinstance(heat_subjects, list) or not all(isinstance(subject, str) for subject in heat_subjects):
        raise ValueError(f"heat_subjects is {heat_subjects!r}, not a list of names")
    co2 = raw.get("lifecycle_co2", {})
    return LifecycleCostResult(
        perspective_id=raw["perspective"],
        parameters=EconomicParameters.from_dict(raw["parameters"]),
        timeline=timeline,
        lifecycle_co2_result=LifecycleCo2Result(
            embodied_co2_in_kg=co2.get("embodied_co2_in_kg", 0.0),
            operational_co2_by_year_in_kg=list(co2.get("operational_co2_by_year_in_kg", [])),
            operational_co2_by_carrier_in_kg=dict(co2.get("operational_co2_by_carrier_in_kg", {})),
            total_co2_in_kg=co2.get("total_co2_in_kg", 0.0),
            embodied_by_subject_in_kg=dict(co2.get("embodied_by_subject_in_kg", {})),
            emission_factor_by_carrier_in_kg_per_kwh=dict(
                co2.get("emission_factor_by_carrier_in_kg_per_kwh", {})
            ),
            embodied_basis_by_subject={
                subject: EmbodiedCo2Basis.from_json(value)
                for subject, value in co2.get("embodied_basis_by_subject", {}).items()
            },
            embodied_provenance_ids_by_subject={
                subject: [int(record_id) for record_id in ids]
                for subject, ids in co2.get("embodied_provenance_ids_by_subject", {}).items()
            },
            operational_provenance_ids_by_carrier={
                carrier: [int(record_id) for record_id in ids]
                for carrier, ids in co2.get("operational_provenance_ids_by_carrier", {}).items()
            },
        ),
        subsidy_decisions=[_decision_from_json(item) for item in raw.get("subsidy_decisions", [])],
        sunk_cost_written_off_in_euro=UncertainValue.from_json(raw["sunk_cost_written_off_in_euro"]),
        sunk_cost_provenance_ids_by_subject={
            subject: [int(record_id) for record_id in ids]
            for subject, ids in raw.get("sunk_cost_provenance_ids_by_subject", {}).items()
        },
        delivered_heat_provenance_ids=[int(record_id) for record_id in raw.get("delivered_heat_provenance_ids", [])],
        ledger=ledger,
        scope_payer=Actor(raw.get("scope_payer", Actor.SYSTEM.value)),
        subject_metadata={subject: SubjectMetadata.from_json(item) for subject, item in raw["subject_metadata"].items()},
        annual_heat_demand_in_kwh=raw["annual_heat_demand_in_kwh"],
        heat_subjects=frozenset(heat_subjects),
        annual_energy_quantities_by_carrier={
            carrier: AnnualEnergyQuantities(
                bought_in_kwh=item.get("bought_in_kwh", 0.0), sold_in_kwh=item.get("sold_in_kwh", 0.0)
            )
            for carrier, item in raw.get("annual_energy_quantities_by_carrier", {}).items()
        },
        reference_areas=ReferenceAreas(
            heated_floor_area_in_m2=raw.get("reference_areas", {}).get("heated_floor_area_in_m2"),
            living_area_in_m2=raw.get("reference_areas", {}).get("living_area_in_m2"),
        ),
        simulated_period_fraction=raw.get("simulated_period_fraction", 1.0),
        simulation_year=raw.get("simulation_year"),
        annual_port_energies=(
            None if raw.get("annual_port_energies") is None else AnnualPortEnergies.from_json(raw["annual_port_energies"])
        ),
        raw_flexibility_value_by_carrier=dict(raw.get("raw_flexibility_value_by_carrier", {})),
        anyway_credits=anyway_credits_from_json(raw, perspective_id=raw.get("perspective", "")),
        modernization_levy=ModernizationLevySummary.from_json(raw.get("modernization_levy")),
        assumptions=EconomicAssumptions.from_json(raw.get("assumptions")),
    )


def matrix_from_json(
    raw: Mapping[str, Any],
    timelines: Optional[Mapping[str, CashFlowTimeline]],
    ledgers: Optional[Dict[str, ProvenanceLedger]] = None,
) -> EvaluationMatrix:
    """Rebuild a full `EvaluationMatrix` (one result per perspective id) from ``lifecycle_costs.json``.

    Args:
        raw: The parsed ``lifecycle_costs.json``: the schema version, and perspective id to result payload.
        timelines: Reloaded timelines by perspective id (from `read_cash_flow_timelines`). A perspective without cash
            flows has no row in the CSV and so no entry here; its written KPIs then name no payer.
        ledgers: Reloaded provenance ledgers by perspective id.

    Raises:
        CostDataError: If the schema version is not the one this HiSim reads, if one of `raw` and `timelines` has a
            perspective with cash flows the other lacks, or as `result_from_json`.
    """
    require_schema_version(raw, expected=EvaluationMatrix.SCHEMA_VERSION, source=ExportFileNames.LIFECYCLE_COSTS_FILE_NAME)
    timelines, ledgers = timelines or {}, ledgers or {}
    unknown = sorted(set(timelines) - set(raw))
    if unknown:
        raise CostDataError(
            f"{ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} has cash flows of {', '.join(map(repr, unknown))}, a perspective that "
            f"{ExportFileNames.LIFECYCLE_COSTS_FILE_NAME} does not have. Run the economic evaluation again."
        )
    matrix = EvaluationMatrix()
    for perspective, item in raw.items():
        if perspective == EvaluationMatrix.SCHEMA_VERSION_KEY:
            continue
        timeline = timelines.get(perspective)
        if timeline is None and isinstance(item, Mapping) and item.get("npv_by_payer") == {}:
            timeline = CashFlowTimeline()
        matrix.results[perspective] = result_from_json(item, timeline, ledgers.get(perspective))
    return matrix


def read_stored_parameters(result_directory: str) -> Optional[EconomicParameters]:
    """Return the economic parameters a stored run was priced under, or None if the directory has none.

    Lets `explain`, `report` and `evaluate` on an archived directory reproduce the run, including the resolved price
    basis year, instead of using engine defaults. The first perspective's parameters are returned; all perspectives of
    one matrix share them.

    Args:
        result_directory: A directory holding ``lifecycle_costs.json``.

    Returns:
        The stored parameters, or None when there is no stored evaluation or it has no perspective.

    Raises:
        CostDataError: If ``lifecycle_costs.json`` carries a missing or unsupported `schema_version` or is damaged.
    """
    path = os.path.join(result_directory, ExportFileNames.LIFECYCLE_COSTS_FILE_NAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as file:
        raw = json.load(file)
    require_schema_version(raw, expected=EvaluationMatrix.SCHEMA_VERSION, source=path)
    for key, item in raw.items():
        if key == EvaluationMatrix.SCHEMA_VERSION_KEY:
            continue
        with _refusing_damage(f"{path}, perspective {key!r}"):
            parameters: EconomicParameters = EconomicParameters.from_dict(item["parameters"])
            return parameters
    return None


def read_results(result_directory: str) -> Optional[EvaluationMatrix]:
    """Read a stored evaluation back, or return None when the directory holds none.

    ``python -m hisim.economics report`` calls it to decide between rendering and re-pricing. Reads
    ``lifecycle_costs.json``, ``cash_flow_timeline.csv``, which must stand beside it, and ``cost_provenance.json``, if
    there is one.

    Raises:
        CostDataError: If the stored evaluation is of another schema version, has no ``cash_flow_timeline.csv``, one of its
            files is damaged, or the two do not belong together.
    """
    path = os.path.join(result_directory, ExportFileNames.LIFECYCLE_COSTS_FILE_NAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as file:
        raw = json.load(file)
    require_schema_version(raw, expected=EvaluationMatrix.SCHEMA_VERSION, source=path)
    timelines = read_cash_flow_timelines(result_directory)
    ledgers: Dict[str, ProvenanceLedger] = {}
    ledger_path = os.path.join(result_directory, SerializationFileNames.PROVENANCE_FILE_NAME)
    if os.path.isfile(ledger_path):
        with open(ledger_path, encoding="utf-8") as file, _refusing_damage(ledger_path):
            ledgers = {
                perspective: ProvenanceLedger.from_json(item)
                for perspective, item in json.load(file).items()
            }
    return matrix_from_json(raw, timelines, ledgers)
