"""Serialization of evaluator inputs and stored results, for re-pricing without re-simulating.

Everything the evaluator needs about one simulated variant is written to ``economic_inputs.json`` (``schema_version: 1``)
and read back through the codecs of `codec.py`, so an archived run can be re-priced under new rates or catalogs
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
from contextlib import contextmanager
from typing import Annotated, Any, ClassVar, Dict, Iterator, List, Mapping, Optional

from pydantic import AfterValidator, BeforeValidator, PlainSerializer, PlainValidator

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.kpi_structure import KpiSource
from hisim.contracts.port_energies import PortEnergies
from hisim.contracts.provenance import StatedProvenance
from hisim.contracts.tariffs import TariffContract
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.codec import DataclassCodec, EnumSpelling, FiniteFloat, contract_field, parse_enum, require_schema_version, validated
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts, UnresolvedSubject
from hisim.economics.exports import CashFlowTimelineColumns, ExportFileNames
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister
from hisim.economics.heat_flows import HeatFlowRules
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import AnywayBasisKinds, AnywayCredit, EvaluationMatrix, LifecycleCostResult, ResultCodecs
from hisim.economics.subsidies import ApplicantProfile, SubsidyBuildingContext, SubsidyContext
from hisim.economics.tariffs import contract_from_json, contract_to_json
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind


class SerializationFileNames:
    """Names and top-level keys of the files the input and provenance serialization writes.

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


# ---------------------------------------------------------------------- field adapters for economic_inputs.json


def _require_heat_carriers(by_carrier: Dict[str, float]) -> Dict[str, float]:
    """Refuse a delivered-heat split that names anything but the two heat carriers; an ignored key would lower the heat."""
    allowed = {HeatFlowRules.ROOM_HEAT_CARRIER.name, HeatFlowRules.HOT_WATER_CARRIER.name}
    unknown = sorted(set(by_carrier) - allowed)
    if unknown:
        raise ValueError(f"unknown heat carrier key {unknown}; expected one of {sorted(allowed)}.")
    return by_carrier


def _read_component_sources(raw: Any) -> Dict[str, KpiSource]:
    """Read the KPI source of every simulated component, each filed under its own runtime name.

    Raises:
        ValueError: If `raw` is not an object, a source is invalid, or a source's ``name`` differs from its key.
    """
    if not isinstance(raw, Mapping):
        raise ValueError(f"{raw!r} is not an object.")
    sources: Dict[str, KpiSource] = {}
    for subject, item in raw.items():
        source = item if isinstance(item, KpiSource) else KpiSource.from_json_object(item, repr(subject))
        if source.name != subject:
            raise ValueError(f"the source named {source.name!r} is filed under the subject {subject!r}; a component's subject is its runtime name.")
        sources[subject] = source
    return sources


def _read_contracts(raw: Any) -> Dict[EnergyCarrier, TariffContract]:
    """Read the embedded tariff contracts, without the default ones.

    A default contract is built from the price entries. The evaluator builds it again at the price basis year, so a
    scenario that changes the prices stays effective.
    """
    if not isinstance(raw, Mapping):
        raise ValueError(f"{raw!r} is not an object.")
    contracts: Dict[EnergyCarrier, TariffContract] = {}
    for key, item in raw.items():
        contract = item if isinstance(item, TariffContract) else contract_from_json(item)
        if isinstance(item, TariffContract) or not contract.is_default_contract:
            contracts[parse_enum(EnergyCarrier, EnumSpelling.VALUE, key)] = contract
    return contracts


class _InputCodecs:
    """How the records of ``economic_inputs.json`` stand in that file."""

    STATED_PROVENANCE: ClassVar[Any] = contract_field(StatedProvenance)
    COST_FACTS: ClassVar[DataclassCodec[ComponentCostFacts]] = DataclassCodec(
        ComponentCostFacts,
        enum_spellings={
            "asset_class": EnumSpelling.NAME,
            "size_unit": EnumSpelling.NAME,
            "lifetime_of_asset_class": EnumSpelling.NAME,
        },
        nested={StatedProvenance: STATED_PROVENANCE},
    )
    EXISTING_ASSET: ClassVar[DataclassCodec[ExistingAsset]] = DataclassCodec(
        ExistingAsset,
        exclude_fields=("stated_age_in_years", "stated_service_life_in_years", "count"),
        enum_spellings={
            "asset_class": EnumSpelling.NAME,
            "size_unit": EnumSpelling.NAME,
            "replaced_by_asset_classes": EnumSpelling.NAME,
        },
    )
    SUBSIDY_CONTEXT: ClassVar[DataclassCodec[SubsidyContext]] = DataclassCodec(
        SubsidyContext,
        exclude_fields=("package",),
        nested={
            # An unanswered question stays unanswered; the profile's own default would answer it with yes.
            ApplicantProfile: DataclassCodec(ApplicantProfile, json_defaults={"main_residence": None}).as_field(),
            SubsidyBuildingContext: DataclassCodec(SubsidyBuildingContext, nested={ExistingAsset: EXISTING_ASSET.as_field()}).as_field(),
            StatedProvenance: STATED_PROVENANCE,
        },
    )
    EVALUATION_INPUTS: ClassVar[DataclassCodec[EvaluationInputs]] = DataclassCodec(
        EvaluationInputs,
        nested={
            SubjectCostFacts: DataclassCodec(SubjectCostFacts, nested={ComponentCostFacts: COST_FACTS.as_field()}).as_field(),
            BillingDeterminants: DataclassCodec(BillingDeterminants).as_field(),
            UnresolvedSubject: DataclassCodec(UnresolvedSubject).as_field(),
            SubsidyContext: SUBSIDY_CONTEXT.as_field(),
            StatedProvenance: STATED_PROVENANCE,
            PortEnergies: contract_field(PortEnergies),
        },
        custom_fields={
            # None is a greenfield building, an empty list a brownfield one with nothing registered.
            "existing_assets": Optional[
                Annotated[
                    List[EXISTING_ASSET.as_field()],
                    BeforeValidator(lambda raw: raw.assets if isinstance(raw, ExistingAssetRegister) else raw),
                    AfterValidator(lambda assets: ExistingAssetRegister(assets=assets)),
                    PlainSerializer(lambda register: [asset_to_json(asset) for asset in register.assets], when_used="json"),
                ]
            ],
            # The whole contracts, the default ones too, so that the file says what the run was billed with.
            "tariff_contracts": Annotated[
                Dict[EnergyCarrier, TariffContract],
                PlainValidator(_read_contracts),
                PlainSerializer(lambda contracts: {carrier.value: contract_to_json(item) for carrier, item in contracts.items()}, when_used="json"),
            ],
            "useful_heat_of_simulated_period_by_kind_in_kwh": Annotated[Dict[str, FiniteFloat], AfterValidator(_require_heat_carriers)],
            "component_sources": Optional[
                Annotated[
                    Dict[str, KpiSource],
                    PlainValidator(_read_component_sources),
                    PlainSerializer(lambda sources: {subject: source.to_dict() for subject, source in sources.items()}, when_used="json"),
                ]
            ],
        },
        # Without the key nobody knows which subjects are components; an empty object says that none is.
        json_defaults={"component_sources": None},
    )


def facts_to_json(facts: ComponentCostFacts) -> dict:
    """Serialize `ComponentCostFacts`, including per-field overrides, `override_source` and the stated origins."""
    return _InputCodecs.COST_FACTS.as_json(facts)


def facts_from_json(raw: dict) -> ComponentCostFacts:
    """Deserialize `ComponentCostFacts`, the inverse of `facts_to_json`."""
    return _InputCodecs.COST_FACTS.from_json(raw)


def asset_to_json(asset: ExistingAsset) -> dict:
    """Serialize one existing asset, i.e. a piece of the building as it was before the measure."""
    return _InputCodecs.EXISTING_ASSET.as_json(asset)


def asset_from_json(item: dict) -> ExistingAsset:
    """Deserialize one existing asset, the inverse of `asset_to_json`."""
    return _InputCodecs.EXISTING_ASSET.from_json(item)


def subsidy_context_to_json(context: SubsidyContext) -> dict:
    """Serialize the subsidy context: the applicant and building answers the eligibility conditions read.

    Every field is written even when None, because an unanswered field is undetermined in the condition language, not
    false.
    """
    return _InputCodecs.SUBSIDY_CONTEXT.as_json(context)


def subsidy_context_from_json(raw: dict) -> SubsidyContext:
    """Deserialize the subsidy context; an empty dict yields an owner-occupier context with nothing answered."""
    return _InputCodecs.SUBSIDY_CONTEXT.from_json(raw)


def inputs_to_json(inputs: EvaluationInputs) -> dict:
    """Serialize `EvaluationInputs` to the structure of ``economic_inputs.json``, the schema version first.

    Every field of `EvaluationInputs` appears and no economic assumption does (no prices, rates or perspectives). The
    subjects the extraction could not describe travel with it, so re-pricing an archived run fails the same way as the
    original instead of pricing a smaller system. `write_inputs` adds the country and the resolved price basis year.
    """
    return {EvaluationInputs.SCHEMA_VERSION_KEY: EvaluationInputs.SCHEMA_VERSION, **_InputCodecs.EVALUATION_INPUTS.as_json(inputs)}


def inputs_from_json(raw: Mapping[str, Any], source: str = SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME) -> EvaluationInputs:
    """Deserialize `EvaluationInputs` from the payload of an ``economic_inputs.json``.

    ``simulated_period_fraction`` is the only trace of the run's length. A run of more than a year has to be refused when
    its file is written: here, energy of two years stored with a fraction of 1.0 reads as that of one.

    Args:
        raw: The parsed payload, with or without the country and the price basis year `write_inputs` adds.
        source: The file, for the error messages.

    Returns:
        The reconstructed record; evaluating it must reproduce the original result.

    Raises:
        CostDataError: If the schema version is not the one this HiSim reads, or a key is missing, unknown or holds a value
            of the wrong type; the message names the path of each.
    """
    require_schema_version(raw, expected=EvaluationInputs.SCHEMA_VERSION, source=source)
    beside = {EvaluationInputs.SCHEMA_VERSION_KEY, SerializationFileNames.COUNTRY_KEY, SerializationFileNames.PRICE_BASIS_YEAR_KEY}
    return _InputCodecs.EVALUATION_INPUTS.from_json({key: value for key, value in raw.items() if key not in beside}, source)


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
        CostDataError: As :func:`inputs_from_json`.
    """
    path = os.path.join(result_directory, SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME)
    with open(path, encoding="utf-8") as file:
        return inputs_from_json(json.load(file), path)


# ---------------------------------------------------------------------- stored results
#
# The inverse of the export set, so `python -m hisim.economics report` can render a stored evaluation without
# rebuilding database, catalog and evaluator. Three files carry a full `EvaluationMatrix`: `lifecycle_costs.json`
# (the context, and the KPIs for other readers), `cash_flow_timeline.csv` (the entries the KPIs are calculated from) and,
# when present, `cost_provenance.json` (the ledger). The result also carries the physical quantities, reference areas, scope and simulation year the
# reports need. A reload cannot reproduce `source_resolver`; the report reads its source list from the stored
# input audit instead (`input_audit.read_input_audit`).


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
            CostDataError: If a KPI differs by more than rounding.
        """
        calculated = result.to_json()
        for key in LifecycleCostResult.DERIVED_AGGREGATE_KEYS:
            difference = cls.first_difference(raw[key], calculated[key], key)
            if difference is not None:
                raise CostDataError(
                    f"{ExportFileNames.LIFECYCLE_COSTS_FILE_NAME} and {ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} do not "
                    f"belong together, perspective {result.perspective_id!r}: {difference}. Run the economic evaluation again."
                )


def read_cash_flow_timelines(result_directory: str) -> Dict[str, CashFlowTimeline]:
    """Read ``cash_flow_timeline.csv`` back into one timeline per perspective.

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


def anyway_credits_from_json(raw: Mapping[str, Any], perspective_id: str = "") -> Dict[str, AnywayCredit]:
    """Rebuild the per-subject anyway-credit records from the three stored JSON keys.

    Raises:
        ValueError: If the stored maps disagree about which subjects carry a credit, or a basis kind is unknown.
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
        records[subject] = AnywayCredit(
            share=share, basis_in_euro=bases.get(subject), basis_kind=kinds.get(subject, AnywayBasisKinds.UNRECORDED)
        )
    return records


def result_from_json(
    raw: Mapping[str, Any],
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
        CostDataError: If there is no timeline, if a key is missing, unknown or holds a value of the wrong type, or if a KPI
            written in `raw` is not the one the timeline gives.
    """
    perspective_id = raw.get("perspective") if isinstance(raw, Mapping) else None
    if timeline is None:
        raise _no_cash_flows(f"{ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME} has no cash flows of the perspective {perspective_id!r}")
    where = f"{ExportFileNames.LIFECYCLE_COSTS_FILE_NAME}, perspective {perspective_id!r}"
    with _refusing_damage(where):
        result = _result_of(validated(ResultCodecs.PERSPECTIVE, raw, where), anyway_credits_from_json(raw), timeline, ledger)
        StoredFigures.require_agreement(raw, result)
    return result


def _result_of(
    parsed: Any, anyway_credits: Dict[str, AnywayCredit], timeline: CashFlowTimeline, ledger: Optional[ProvenanceLedger]
) -> LifecycleCostResult:
    """Return the result of the stored context and the timeline, without a look at the KPIs written in the file.

    Args:
        parsed: The perspective as `ResultCodecs.PERSPECTIVE` read it; the model is built when the program runs, so a type
            checker does not know its fields.
        anyway_credits: The anyway credits by subject, which stand in the file as three objects.
        timeline: The perspective's cash flows.
        ledger: The perspective's provenance ledger, if there is one.
    """
    return LifecycleCostResult(
        perspective_id=parsed.perspective_id,
        parameters=parsed.parameters,
        timeline=timeline,
        lifecycle_co2_result=parsed.lifecycle_co2_result,
        subsidy_decisions=parsed.subsidy_decisions,
        sunk_cost_written_off_in_euro=parsed.sunk_cost_written_off_in_euro,
        sunk_cost_provenance_ids_by_subject=parsed.sunk_cost_provenance_ids_by_subject,
        delivered_heat_provenance_ids=parsed.delivered_heat_provenance_ids,
        ledger=ledger,
        scope_payer=parsed.scope_payer,
        subject_metadata=parsed.subject_metadata,
        annual_heat_demand_in_kwh=parsed.annual_heat_demand_in_kwh,
        heat_subjects=frozenset(parsed.heat_subjects),
        annual_energy_quantities_by_carrier=parsed.annual_energy_quantities_by_carrier,
        reference_areas=parsed.reference_areas,
        simulated_period_fraction=parsed.simulated_period_fraction,
        simulation_year=parsed.simulation_year,
        annual_port_energies=parsed.annual_port_energies,
        raw_flexibility_value_by_carrier=parsed.raw_flexibility_value_by_carrier,
        anyway_credits=anyway_credits,
        modernization_levy=parsed.modernization_levy,
        assumptions=parsed.assumptions,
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
