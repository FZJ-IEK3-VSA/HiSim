"""Serialization of evaluator inputs and stored results, for re-pricing without re-simulating.

Everything the evaluator needs about one simulated variant is written to ``economic_inputs.json`` (``schema_version: 1``)
and read back through declarative Pydantic v2 codecs, so an archived run can be re-priced under new rates or catalogs
and evaluate to the same result. The one deliberate exception is the default tariff contract built from the price
entries: it is written but not restored, because the evaluator regenerates it at the price basis year. The second half
of the module reads ``lifecycle_costs.json`` (``schema_version: 1``), ``cash_flow_timeline.csv`` and
``cost_provenance.json`` back into an `EvaluationMatrix`, so ``python -m hisim.economics report`` renders a stored
evaluation instead of re-evaluating.
"""

from __future__ import annotations

import csv
import json
import math
import os
from typing import Annotated, Any, ClassVar, Dict, List, Mapping, Optional, Type

from pydantic import BaseModel, BeforeValidator, Field, PlainSerializer, PlainValidator

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.port_energies import PortEnergies
from hisim.contracts.provenance import StatedProvenance
from hisim.contracts.tariffs import TariffContract
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics import heat_flows
from hisim.economics.calculators.heat_cost import HeatCostBasis
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.codec import (
    ContractCodecs,
    DataclassCodec,
    FiniteFloat,
    OptionalComponentSourcesField,
    SchemaVersions,
    StrictInt,
    UncertainField,
    create_codec_model,
    enum_annotated,
    require_schema_version,
)
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts, UnresolvedSubject
from hisim.economics.exports import ExportFileNames
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.result_records import LifecycleCo2Result, ResultRecordCodecs, SubjectMetadata
from hisim.economics.results import AnywayBasisKinds, AnywayCredit, EconomicAssumptions, EvaluationMatrix, LifecycleCostResult, ModernizationLevySummary, ReferenceAreas
from hisim.economics.subsidies import ApplicantProfile, SubsidyBuildingContext, SubsidyContext, SubsidyDecision
from hisim.economics.subsidies.assessment import SubsidyCodecs
from hisim.economics.tariffs import contract_from_json, contract_to_json
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType


class SerializationFileNames:
    """Names and top-level keys of the files the input and provenance serialization writes.

    Export file names are in `exports.ExportFileNames`.
    """

    ECONOMIC_INPUTS_FILE_NAME = "economic_inputs.json"
    PROVENANCE_FILE_NAME = "cost_provenance.json"

    #: Top-level key carrying the integer schema version in ``economic_inputs.json``.
    SCHEMA_VERSION_KEY: ClassVar[str] = SchemaVersions.KEY
    #: Supported schema version of ``economic_inputs.json``.
    ECONOMIC_INPUTS_SCHEMA_VERSION: ClassVar[int] = EvaluationInputs.SCHEMA_VERSION

    #: Top-level key of `economic_inputs.json` holding the country the run was priced for. A re-pricing consumer
    #: cannot derive or default it.
    COUNTRY_KEY = "country"

    #: Top-level key holding the resolved price basis year the run priced at: `EconomicParameters.price_basis_year`
    #: when set, else what `evaluator.effective_price_basis_year` picked. A consumer holding only this file would
    #: otherwise re-derive a possibly different year.
    PRICE_BASIS_YEAR_KEY = "price_basis_year"


# ---------------------------------------------------------------------- field adapters for economic_inputs.json


def _validate_useful_heat_by_carrier(raw: Any) -> Dict[str, float]:
    """Validate ``useful_heat_of_simulated_period_by_kind_in_kwh`` against the two current heat carriers.

    Raises:
        ValueError: If the value is not a mapping or names any key other than the two heat carrier member names.
    """
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(
            "economic_inputs.json: useful_heat_of_simulated_period_by_kind_in_kwh is not an object: "
            f"{raw!r}"
        )
    allowed = {
        heat_flows.HeatFlowRules.ROOM_HEAT_CARRIER.name,
        heat_flows.HeatFlowRules.HOT_WATER_CARRIER.name,
    }
    by_carrier: Dict[str, float] = {}
    for key, kwh in raw.items():
        if key not in allowed:
            raise ValueError(
                "economic_inputs.json: unknown heat carrier key "
                f"{key!r} in useful_heat_of_simulated_period_by_kind_in_kwh; expected one of "
                f"{sorted(allowed)}"
            )
        by_carrier[key] = float(kwh)
    return by_carrier


def _validate_register(raw: Any) -> Optional[ExistingAssetRegister]:
    """Validate an optional existing-asset register, keeping ``None`` distinct from an empty list."""
    if raw is None or isinstance(raw, ExistingAssetRegister):
        return raw
    if not isinstance(raw, list):
        raise ValueError(f"economic_inputs.json: existing_assets must be a list or null, got {raw!r}.")
    return ExistingAssetRegister(assets=[asset_from_json(item) for item in raw])


def _serialize_register(register: Optional[ExistingAssetRegister]) -> Optional[List[Dict[str, Any]]]:
    """Serialize an optional existing-asset register, keeping ``None`` distinct from ``[]``."""
    if register is None:
        return None
    return [asset_to_json(asset) for asset in register.assets]


def _validate_embedded_contracts(raw: Any) -> Dict[EnergyCarrier, TariffContract]:
    """Validate embedded ``tariff_contracts``, skipping default contracts that the evaluator regenerates."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"economic_inputs.json: tariff_contracts must be an object, got {raw!r}.")
    contracts: Dict[EnergyCarrier, TariffContract] = {}
    for carrier_key, contract_raw in raw.items():
        carrier = carrier_key if isinstance(carrier_key, EnergyCarrier) else EnergyCarrier(carrier_key)
        if isinstance(contract_raw, TariffContract):
            contracts[carrier] = contract_raw
            continue
        contract = contract_from_json(contract_raw)
        if contract.is_default_contract:
            continue
        contracts[carrier] = contract
    return contracts


def _serialize_embedded_contracts(contracts: Mapping[EnergyCarrier, TariffContract]) -> Dict[str, Dict[str, Any]]:
    """Serialize all embedded ``tariff_contracts`` (including default contracts, for auditability)."""
    return {carrier.value: contract_to_json(contract) for carrier, contract in contracts.items()}


class _InputCodecs:
    """Declarative Pydantic v2 codecs for ``economic_inputs.json`` and its nested records."""

    BILLING: ClassVar[DataclassCodec[BillingDeterminants]] = DataclassCodec.for_dataclass(BillingDeterminants)
    EXISTING_ASSET: ClassVar[DataclassCodec[ExistingAsset]] = DataclassCodec.for_dataclass(
        ExistingAsset,
        exclude_fields=("stated_age_in_years", "count"),
        enum_by_name_fields=("asset_class", "size_unit", "replaced_by_asset_classes"),
        empty_string_as_none_fields=("energy_carrier", "installation_year_origin"),
    )
    APPLICANT: ClassVar[DataclassCodec[ApplicantProfile]] = DataclassCodec.for_dataclass(
        ApplicantProfile,
        json_defaults={"main_residence": None},
    )
    SUBSIDY_BUILDING: ClassVar[DataclassCodec[SubsidyBuildingContext]] = DataclassCodec.for_dataclass(
        SubsidyBuildingContext,
        nested_codecs={ExistingAsset: EXISTING_ASSET},
        null_as_default_fields=("heritage_status",),
        empty_string_as_none_fields=("dwelling_type", "heritage_status"),
    )
    SUBSIDY_CONTEXT: ClassVar[DataclassCodec[SubsidyContext]] = DataclassCodec.for_dataclass(
        SubsidyContext,
        exclude_fields=("package",),
        nested_codecs={
            ApplicantProfile: APPLICANT,
            SubsidyBuildingContext: SUBSIDY_BUILDING,
            StatedProvenance: ContractCodecs.STATED_PROVENANCE,
        },
        null_as_default_fields=("applicant", "building", "stated_origins"),
    )
    SUBJECT_COST_FACTS: ClassVar[DataclassCodec[SubjectCostFacts]] = DataclassCodec.for_dataclass(
        SubjectCostFacts,
        nested_codecs={ComponentCostFacts: ContractCodecs.COMPONENT_COST_FACTS},
    )
    UNRESOLVED_SUBJECT: ClassVar[DataclassCodec[UnresolvedSubject]] = DataclassCodec.for_dataclass(UnresolvedSubject)
    EVALUATION_INPUTS: ClassVar[DataclassCodec[EvaluationInputs]] = DataclassCodec.for_dataclass(
        EvaluationInputs,
        nested_codecs={
            SubjectCostFacts: SUBJECT_COST_FACTS,
            BillingDeterminants: BILLING,
            UnresolvedSubject: UNRESOLVED_SUBJECT,
            SubsidyContext: SUBSIDY_CONTEXT,
            StatedProvenance: ContractCodecs.STATED_PROVENANCE,
            PortEnergies: ContractCodecs.PORT_ENERGIES,
        },
        custom_fields={
            "existing_assets": Annotated[
                Optional[ExistingAssetRegister],
                PlainValidator(_validate_register),
                PlainSerializer(
                    _serialize_register,
                    return_type=Optional[List[Dict[str, Any]]],
                    when_used="json",
                ),
            ],
            "tariff_contracts": Annotated[
                Dict[EnergyCarrier, TariffContract],
                PlainValidator(_validate_embedded_contracts),
                PlainSerializer(
                    _serialize_embedded_contracts,
                    return_type=Dict[str, Dict[str, Any]],
                    when_used="json",
                ),
            ],
            "useful_heat_of_simulated_period_by_kind_in_kwh": Annotated[
                Dict[str, float],
                BeforeValidator(_validate_useful_heat_by_carrier),
            ],
            "component_sources": OptionalComponentSourcesField,
        },
        json_defaults={"component_sources": None},
        forbid_extra=True,
        extra_fields={
            SerializationFileNames.SCHEMA_VERSION_KEY: (StrictInt, EvaluationInputs.SCHEMA_VERSION),
            SerializationFileNames.COUNTRY_KEY: (Optional[str], None),
            SerializationFileNames.PRICE_BASIS_YEAR_KEY: (Optional[StrictInt], None),
        },
    )


# ---------------------------------------------------------------------- public input serialization helpers


def facts_to_json(facts: ComponentCostFacts) -> dict:
    """Serialize `ComponentCostFacts`, including per-field overrides, `override_source` and the stated origins."""
    return ContractCodecs.COMPONENT_COST_FACTS.to_json(facts)


def facts_from_json(raw: dict) -> ComponentCostFacts:
    """Deserialize `ComponentCostFacts`, the inverse of `facts_to_json`."""
    return ContractCodecs.COMPONENT_COST_FACTS.from_json(raw)


def billing_to_json(determinants: BillingDeterminants) -> dict:
    """Serialize `BillingDeterminants`: one record per carrier that crossed the system boundary."""
    return _InputCodecs.BILLING.to_json(determinants)


def billing_from_json(raw: dict) -> BillingDeterminants:
    """Deserialize `BillingDeterminants`; only carrier and bought volume are required."""
    return _InputCodecs.BILLING.from_json(raw)


def asset_to_json(asset: ExistingAsset) -> dict:
    """Serialize one existing asset, i.e. a piece of the building as it was before the measure."""
    return _InputCodecs.EXISTING_ASSET.to_json(asset)


def asset_from_json(item: dict) -> ExistingAsset:
    """Deserialize one existing asset, the inverse of `asset_to_json`."""
    return _InputCodecs.EXISTING_ASSET.from_json(item)


def register_to_json(register: Optional[ExistingAssetRegister]) -> Optional[list]:
    """Serialize the existing-asset register, keeping None distinct from an empty list."""
    return _serialize_register(register)


def register_from_json(raw: Optional[list]) -> Optional[ExistingAssetRegister]:
    """Deserialize the existing-asset register, keeping null distinct from an empty list."""
    return _validate_register(raw)


def subsidy_context_to_json(context: SubsidyContext) -> dict:
    """Serialize the subsidy context: the applicant and building answers the eligibility conditions read."""
    return _InputCodecs.SUBSIDY_CONTEXT.to_json(context)


def subsidy_context_from_json(raw: dict) -> SubsidyContext:
    """Deserialize the subsidy context; an empty dict yields an owner-occupier context with nothing answered."""
    return _InputCodecs.SUBSIDY_CONTEXT.from_json(raw)


def inputs_to_json(inputs: EvaluationInputs) -> dict:
    """Serialize `EvaluationInputs` to the versioned ``economic_inputs.json`` structure (``schema_version: 1``).

    Every field of `EvaluationInputs` appears and no economic assumption does (no prices, rates or perspectives).
    `write_inputs` adds the country and the resolved price basis year beside this payload.
    """
    payload = _InputCodecs.EVALUATION_INPUTS.to_json(
        inputs,
        extra_values={SerializationFileNames.SCHEMA_VERSION_KEY: EvaluationInputs.SCHEMA_VERSION},
    )
    return {
        SerializationFileNames.SCHEMA_VERSION_KEY: payload.pop(SerializationFileNames.SCHEMA_VERSION_KEY),
        **payload,
    }


def contracts_from_json(raw: Mapping[str, Any]) -> Dict[EnergyCarrier, TariffContract]:
    """Read the embedded ``tariff_contracts`` of an inputs payload, skipping regenerated default contracts.

    Args:
        raw: Parsed ``economic_inputs.json`` mapping carrying optional ``tariff_contracts``.

    Returns:
        Non-default tariff contracts keyed by :class:`EnergyCarrier`.
    """
    return _validate_embedded_contracts(raw.get("tariff_contracts"))


def inputs_from_json(raw: Mapping[str, Any]) -> EvaluationInputs:
    """Deserialize `EvaluationInputs` from a versioned ``economic_inputs.json`` payload.

    Checks ``schema_version`` first (refusing missing or unsupported versions with :class:`CostDataError`), then
    validates every field through the declarative Pydantic v2 codec.

    Args:
        raw: The parsed ``economic_inputs.json`` payload.

    Returns:
        The reconstructed record; evaluating it must reproduce the original result.

    Raises:
        CostDataError: If ``schema_version`` is missing or unsupported.
        ValueError: If any field fails validation or carries an unknown key.
    """
    require_schema_version(
        raw,
        expected=EvaluationInputs.SCHEMA_VERSION,
        source=SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME,
    )
    return _InputCodecs.EVALUATION_INPUTS.from_json(raw)


def write_inputs(
    inputs: EvaluationInputs,
    result_directory: str,
    country: Optional[str] = None,
    price_basis_year: Optional[int] = None,
) -> str:
    """Write ``economic_inputs.json`` into the result directory and return its path.

    Args:
        inputs: The extract to write.
        result_directory: Where ``economic_inputs.json`` goes.
        country: The ISO-3166 alpha-2 code the run was priced for, or None if unknown.
        price_basis_year: The resolved basis year the run priced at, or None if unknown.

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

    Raises:
        CostDataError: If ``economic_inputs.json`` carries a missing or unsupported ``schema_version``.
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as file:
        raw = json.load(file)
    require_schema_version(raw, expected=EvaluationInputs.SCHEMA_VERSION, source=path)
    country = raw.get(SerializationFileNames.COUNTRY_KEY)
    return country if isinstance(country, str) else None


def read_stored_price_basis_year(result_directory: str) -> Optional[int]:
    """Return the price basis year a stored extract was priced at, or None when the file does not say.

    Raises:
        CostDataError: If ``economic_inputs.json`` carries a missing or unsupported ``schema_version``.
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as file:
        raw = json.load(file)
    require_schema_version(raw, expected=EvaluationInputs.SCHEMA_VERSION, source=path)
    year = raw.get(SerializationFileNames.PRICE_BASIS_YEAR_KEY)
    return year if isinstance(year, int) and not isinstance(year, bool) else None


def read_inputs(result_directory: str) -> EvaluationInputs:
    """Read ``economic_inputs.json`` from a result directory.

    Raises:
        OSError: If the directory holds no ``economic_inputs.json``.
        CostDataError: If ``schema_version`` is missing or unsupported.
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    with open(path, encoding="utf-8") as file:
        return inputs_from_json(json.load(file))


# ---------------------------------------------------------------------- stored results (lifecycle_costs.json)


class _StoredResultCodecs:
    """Declarative Pydantic v2 reader for the context fields of one ``lifecycle_costs.json`` perspective entry."""

    STORED_RESULT: ClassVar[Type[BaseModel]] = create_codec_model(
        "StoredLifecycleResultCodec",
        {
            "perspective": (str, ...),
            "parameters": (Dict[str, Any], ...),
            "lifecycle_co2": (ResultRecordCodecs.LIFECYCLE_CO2.as_field(), Field(default_factory=LifecycleCo2Result)),
            "subsidy_decisions": (List[SubsidyCodecs.DECISION.as_field()], Field(default_factory=list)),
            "sunk_cost_written_off_in_euro": (UncertainField, ...),
            "sunk_cost_provenance_ids_by_subject": (Dict[str, List[StrictInt]], Field(default_factory=dict)),
            "delivered_heat_provenance_ids": (List[StrictInt], Field(default_factory=list)),
            "scope_payer": (enum_annotated(Actor), Actor.SYSTEM),
            "component_breakdowns": (Dict[str, Dict[str, Any]], Field(default_factory=dict)),
            "heat_cost_basis": (Dict[str, Any], ...),
            "annual_energy_quantities_by_carrier": (
                Dict[str, ResultRecordCodecs.ANNUAL_ENERGY_QUANTITIES.as_field()],
                Field(default_factory=dict),
            ),
            "reference_areas": (Optional[Dict[str, Any]], None),
            "simulated_period_fraction": (FiniteFloat, 1.0),
            "simulation_year": (Optional[StrictInt], None),
            "annual_port_energies": (Optional[ContractCodecs.PORT_ENERGIES.as_field()], None),
            "raw_flexibility_value_by_carrier": (Dict[str, FiniteFloat], Field(default_factory=dict)),
            "modernization_levy": (Optional[Dict[str, Any]], None),
            "assumptions": (Optional[Dict[str, Any]], None),
        },
    )


def _subject_metadata_from_json(raw: Mapping[str, Any]) -> Dict[str, SubjectMetadata]:
    """Extract per-subject `asset_class` and `kpi_tag` metadata from stored `component_breakdowns`."""
    breakdowns = raw.get("component_breakdowns") or {}
    return {
        subject: SubjectMetadata(
            asset_class=ComponentType(item["asset_class"]) if item.get("asset_class") else None,
            kpi_tag=KpiTagEnumClass(item["kpi_tag"]) if item.get("kpi_tag") else None,
        )
        for subject, item in breakdowns.items()
    }


class StoredFigures:
    """Compares the figures written in ``lifecycle_costs.json`` with the ones calculated from the stored timeline."""

    #: The largest relative difference that counts as rounding. The same Python calculates the same figure bit for bit,
    #: but the power function behind the discount factor may differ in the last digit on another operating system.
    RELATIVE_TOLERANCE: ClassVar[float] = 1e-9
    #: The same for figures near zero, such as costs and credits that cancel, in the figure's own unit (EUR, kg).
    ABSOLUTE_TOLERANCE: ClassVar[float] = 1e-6

    @classmethod
    def first_difference(cls, stored: Any, calculated: Any, path: str) -> Optional[str]:
        """Return where and how a stored JSON value first differs from the calculated one, or None if they agree.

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
        elif isinstance(stored, float) and isinstance(calculated, float):
            if math.isclose(stored, calculated, rel_tol=cls.RELATIVE_TOLERANCE, abs_tol=cls.ABSOLUTE_TOLERANCE):
                return None
            return f"{path}: stored {stored!r}, calculated {calculated!r}"
        else:
            return None if stored == calculated else f"{path}: stored {stored!r}, calculated {calculated!r}"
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


def _decision_from_json(raw: Mapping[str, Any]) -> SubsidyDecision:
    """Rebuild one measure's `SubsidyDecision` from its stored JSON entry."""
    return SubsidyDecision.from_json(raw)


def read_cash_flow_timelines(result_directory: str) -> Dict[str, CashFlowTimeline]:
    """Read ``cash_flow_timeline.csv`` back into one timeline per perspective.

    Raises:
        CostDataError: If ``cash_flow_timeline.csv`` is missing from `result_directory`.
    """
    path = os.path.join(result_directory, ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME)
    if not os.path.isfile(path):
        raise CostDataError(
            f"No {ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} in {result_directory!r}. The figures of a stored evaluation "
            "are calculated from it. Run the economic evaluation again."
        )
    timelines: Dict[str, CashFlowTimeline] = {}
    with open(path, newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file, delimiter=";"):
            entries = timelines.setdefault(row["perspective"], CashFlowTimeline()).entries
            provenance = tuple(int(part) for part in (row.get("provenance_ids") or "").split() if part)
            entries.append(
                CashFlowEntry(
                    year=int(row["year"]),
                    amount_in_euro=UncertainValue(
                        best_estimate=float(row["nominal_best_estimate"]),
                        minimum=float(row["nominal_min"]),
                        maximum=float(row["nominal_max"]),
                    ),
                    category=CostCategory(row["category"]),
                    subject=row["subject"],
                    subject_kind=SubjectKind(row.get("subject_kind") or SubjectKind.COMPONENT.value),
                    payer=Actor(row["payer"]),
                    subsidy_scheme_id=row.get("subsidy_scheme_id") or None,
                    provenance_ids=provenance,
                )
            )
    return timelines


def anyway_credits_to_json_fields(anyway_credits: Dict[str, AnywayCredit]) -> Dict[str, dict]:
    """Serialize anyway-credit records as the three stored JSON keys."""
    return AnywayCredit.to_json_fields(anyway_credits)


def anyway_credits_from_json(raw: Mapping[str, Any], perspective_id: str = "") -> Dict[str, AnywayCredit]:
    """Rebuild the per-subject anyway-credit records from the three stored JSON keys.

    Raises:
        ValueError: If the stored maps disagree about which subjects carry a credit, or if a basis kind is non-string
            or unknown.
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
    raw: Mapping[str, Any],
    timeline: CashFlowTimeline,
    ledger: Optional[ProvenanceLedger] = None,
) -> LifecycleCostResult:
    """Rebuild one perspective's `LifecycleCostResult` from its ``lifecycle_costs.json`` entry and timeline.

    The KPIs are calculated from the timeline, as on the result the evaluator returned. The ones written in `raw` are
    only compared with them.

    Args:
        raw: One perspective's entry of ``lifecycle_costs.json``.
        timeline: That perspective's cash flows from ``cash_flow_timeline.csv``.
        ledger: That perspective's provenance ledger, if ``cost_provenance.json`` was present.

    Returns:
        The reconstructed result, equivalent to what the evaluator produced.

    Raises:
        CostDataError: If a KPI written in `raw` is not the one the timeline gives.
    """
    parsed: Any = _StoredResultCodecs.STORED_RESULT.model_validate(dict(raw))
    result = LifecycleCostResult(
        perspective_id=parsed.perspective,
        parameters=EconomicParameters.from_dict(parsed.parameters),
        timeline=timeline,
        lifecycle_co2_result=parsed.lifecycle_co2,
        subsidy_decisions=list(parsed.subsidy_decisions),
        sunk_cost_written_off_in_euro=parsed.sunk_cost_written_off_in_euro,
        sunk_cost_provenance_ids_by_subject=dict(parsed.sunk_cost_provenance_ids_by_subject),
        delivered_heat_provenance_ids=list(parsed.delivered_heat_provenance_ids),
        ledger=ledger,
        scope_payer=parsed.scope_payer,
        subject_metadata=_subject_metadata_from_json(raw),
        heat_cost_basis=HeatCostBasis.from_json(parsed.heat_cost_basis),
        annual_energy_quantities_by_carrier=dict(parsed.annual_energy_quantities_by_carrier),
        reference_areas=ReferenceAreas.from_json(parsed.reference_areas),
        simulated_period_fraction=parsed.simulated_period_fraction,
        simulation_year=parsed.simulation_year,
        annual_port_energies=parsed.annual_port_energies,
        raw_flexibility_value_by_carrier=dict(parsed.raw_flexibility_value_by_carrier),
        anyway_credits=anyway_credits_from_json(raw, perspective_id=parsed.perspective),
        modernization_levy=ModernizationLevySummary.from_json(parsed.modernization_levy),
        assumptions=EconomicAssumptions.from_json(parsed.assumptions),
    )
    StoredFigures.require_agreement(raw, result)
    return result


def matrix_from_json(
    raw: Mapping[str, Any],
    timelines: Dict[str, CashFlowTimeline],
    ledgers: Optional[Dict[str, ProvenanceLedger]] = None,
) -> EvaluationMatrix:
    """Rebuild a full `EvaluationMatrix` (one result per perspective id) from ``lifecycle_costs.json``.

    Args:
        raw: The parsed ``lifecycle_costs.json``: the schema version, and perspective id to result payload.
        timelines: Reloaded timelines by perspective id (from `read_cash_flow_timelines`). A perspective without cash
            flows has no row in the CSV and so no entry here.
        ledgers: Reloaded provenance ledgers by perspective id.

    Raises:
        CostDataError: If the schema version is not the one this HiSim reads, or a perspective's written KPIs are not
            the ones its timeline gives.
    """
    require_schema_version(raw, expected=EvaluationMatrix.SCHEMA_VERSION, source=ExportFileNames.LIFECYCLE_COSTS_FILE_NAME)
    ledgers = ledgers or {}
    matrix = EvaluationMatrix()
    for perspective, item in raw.items():
        if perspective == EvaluationMatrix.SCHEMA_VERSION_KEY:
            continue
        matrix.results[perspective] = result_from_json(
            item, timelines.get(perspective, CashFlowTimeline()), ledgers.get(perspective)
        )
    return matrix


def read_stored_parameters(result_directory: str) -> Optional[EconomicParameters]:
    """Return the economic parameters a stored run was priced under, or None if the directory has none.

    Raises:
        CostDataError: If ``lifecycle_costs.json`` carries a missing or unsupported `schema_version`.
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
        if isinstance(item, Mapping) and "parameters" in item:
            return EconomicParameters.from_dict(item["parameters"])
    return None


def read_results(result_directory: str) -> Optional[EvaluationMatrix]:
    """Read a stored evaluation back, or return None when the directory holds none.

    ``python -m hisim.economics report`` calls it to decide between rendering and re-pricing. Reads
    ``lifecycle_costs.json``, ``cash_flow_timeline.csv``, which must stand beside it, and ``cost_provenance.json``, if
    there is one.

    Raises:
        CostDataError: If the stored evaluation is of another schema version, has no ``cash_flow_timeline.csv``, or its
            two files do not belong together.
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
        with open(ledger_path, encoding="utf-8") as file:
            ledgers = {
                perspective: ProvenanceLedger.from_json(item)
                for perspective, item in json.load(file).items()
            }
    return matrix_from_json(raw, timelines, ledgers)
