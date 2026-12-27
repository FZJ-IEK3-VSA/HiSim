"""Unit tests for the shared Pydantic v2 economics codec and versioned JSON round-trips.

Covers :mod:`hisim.economics.codec` primitives (``require_schema_version``, ``UncertainField`` and
``staged_parameters.Band`` interoperability, enum and enum-keyed dict codecs, ``PerSlot`` codecs, strict scalar
validators, ``DataclassCodec`` and ``ContractCodecs``), plus ``schema_version: 1`` round-trips and refusals on
``economic_inputs.json``, ``lifecycle_costs.json``, ``cost_provenance.json``, ``cost_audit.json``,
``EconomicParameters`` and ``TariffContract``.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass, HumanCheck, PriceScope
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.contracts.provenance import Derivation, ParameterOrigin, ParameterProvenance, StatedDataEntry, StatedProvenance
from hisim.contracts.uncertainty import PerSlot, UncertainValue
from hisim.economics.codec import (
    ContractCodecs,
    DataclassCodec,
    PerSlotSpec,
    SchemaVersions,
    require_schema_version,
    validate_finite_float,
    validate_strict_bool,
    validate_strict_int,
    validate_uncertain_value,
)
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import ExportFileNames, write_cash_flow_timeline, write_lifecycle_costs_json
from hisim.economics.facts import BillingDeterminants
from hisim.economics.input_audit import InputAuditReport, OriginKind, ResolvedInputRow, read_input_audit, write_input_audit
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.provenance import ProvenanceLedger, ProvenanceReport, ProvenanceReportEntry, ResolvedSource
from hisim.economics.result_records import LifecycleCo2Result
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.serialization import (
    SerializationFileNames,
    inputs_from_json,
    inputs_to_json,
    read_inputs,
    read_results,
    read_stored_country,
    read_stored_price_basis_year,
    write_inputs,
)
from hisim.economics.staged_parameters import Band
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units

pytestmark = pytest.mark.base


@dataclass(frozen=True)
class _SampleRecord:
    """Small test dataclass exercising UncertainValue, enum-keyed dict, PerSlot, Optional and strict scalars."""

    name: str
    count: int
    amount: UncertainValue
    optional_amount: Optional[UncertainValue] = None
    asset_class: ComponentType = ComponentType.HEAT_PUMP
    rates_by_carrier: Dict[EnergyCarrier, float] = field(default_factory=dict)
    verdicts: PerSlot[Optional[str]] = field(default_factory=lambda: PerSlot(None, None, None))
    flag: bool = False
    ignored_in_memory: List[int] = field(default_factory=list)


class TestCodecPrimitives:
    """Low-level codec validators: schema_version guard, strict scalars, UncertainValue and Band interop."""

    def test_require_schema_version_accepts_expected_int(self) -> None:
        """Catches the version guard rejecting a valid ``schema_version: 1`` object."""
        require_schema_version({"schema_version": 1}, expected=1, source="test.json")

    @pytest.mark.parametrize("bad_payload", [[], "text", 123, None])
    def test_require_schema_version_refuses_non_mapping(self, bad_payload: Any) -> None:
        """Catches non-object JSON payloads bypassing the schema_version check."""
        with pytest.raises(CostDataError, match="schema_version is None, this HiSim reads 1"):
            require_schema_version(bad_payload, expected=1, source="test.json")

    def test_require_schema_version_refuses_missing_key(self) -> None:
        """Catches pre-versioned payloads without ``schema_version`` being silently accepted."""
        with pytest.raises(CostDataError, match="schema_version is None, this HiSim reads 1"):
            require_schema_version({}, expected=1, source="test.json")

    @pytest.mark.parametrize("bad_version", [0, 2, "1", True, False, 1.0, None])
    def test_require_schema_version_refuses_unsupported_versions(self, bad_version: Any) -> None:
        """Catches wrong integer, boolean, string or null versions passing the version guard."""
        with pytest.raises(CostDataError, match="schema_version is .*this HiSim reads 1"):
            require_schema_version({"schema_version": bad_version}, expected=1, source="test.json")

    def test_uncertain_value_accepts_exact_band_and_staged_parameters_band(self) -> None:
        """Catches broken exact/band parsing or broken interoperability with ``staged_parameters.Band``."""
        assert validate_uncertain_value(12.5) == UncertainValue.exact(12.5)
        band_json = {"min": 10.0, "best_estimate": 12.0, "max": 15.0}
        assert validate_uncertain_value(band_json) == UncertainValue(best_estimate=12.0, minimum=10.0, maximum=15.0)
        staged_band = Band.model_validate({"min": 0.25, "best": 0.30, "max": 0.36})
        assert validate_uncertain_value(staged_band) == UncertainValue(best_estimate=0.30, minimum=0.25, maximum=0.36)

    @pytest.mark.parametrize("bad_value", [True, "10", {"min": 10.0, "best_estimate": 5.0, "max": 15.0}, {"min": 1.0}])
    def test_uncertain_value_refuses_invalid_inputs(self, bad_value: Any) -> None:
        """Catches booleans, malformed band dicts or inverted bands slipping through validation."""
        with pytest.raises(ValueError):
            validate_uncertain_value(bad_value)

    def test_strict_scalar_validators_reject_wrong_types_and_non_finite_floats(self) -> None:
        """Catches Python's bool-is-int / non-finite-float coercions sneaking into stored records."""
        assert validate_strict_int(7) == 7
        assert validate_strict_bool(True) is True
        assert validate_finite_float(3) == 3.0
        for bad_int in (True, False, 1.5, "7"):
            with pytest.raises(ValueError):
                validate_strict_int(bad_int)
        for bad_bool in (0, 1, "true"):
            with pytest.raises(ValueError):
                validate_strict_bool(bad_bool)
        for bad_float in (True, math.nan, math.inf, -math.inf, "3.0"):
            with pytest.raises(ValueError):
                validate_finite_float(bad_float)


class TestDataclassCodecAndContracts:
    """Generic ``DataclassCodec`` and ``ContractCodecs`` round-trips and validation errors."""

    def test_dataclass_codec_round_trips_all_shared_types(self) -> None:
        """Catches ``DataclassCodec`` dropping or mis-spelling UncertainValue, enums, PerSlot or aliases."""
        codec = DataclassCodec.for_dataclass(
            _SampleRecord,
            exclude_fields=("ignored_in_memory",),
            enum_by_name_fields=("asset_class",),
            enum_by_value_or_name_fields=("rates_by_carrier",),
            per_slot_fields={"verdicts": PerSlotSpec(context="_SampleRecord.verdicts", omit_none=True, default=None)},
            strict_bool_fields=("flag",),
            json_aliases={"name": "label"},
            forbid_extra=True,
        )
        record = _SampleRecord(
            name="hp",
            count=2,
            amount=UncertainValue(best_estimate=100.0, minimum=80.0, maximum=120.0),
            optional_amount=UncertainValue.exact(50.0),
            asset_class=ComponentType.HEAT_PUMP,
            rates_by_carrier={EnergyCarrier.ELECTRICITY: 0.03},
            verdicts=PerSlot(low=None, best_estimate="capped", high=None),
            flag=True,
            ignored_in_memory=[1, 2, 3],
        )
        dumped = codec.to_json(record)
        assert dumped == {
            "label": "hp",
            "count": 2,
            "amount": {"min": 80.0, "best_estimate": 100.0, "max": 120.0},
            "optional_amount": 50.0,
            "asset_class": "HEAT_PUMP",
            "rates_by_carrier": {"ELECTRICITY": 0.03},
            "verdicts": {"best_estimate": "capped"},
            "flag": True,
        }
        restored = codec.from_json(dumped)
        assert restored == _SampleRecord(
            name="hp",
            count=2,
            amount=record.amount,
            optional_amount=record.optional_amount,
            asset_class=ComponentType.HEAT_PUMP,
            rates_by_carrier={EnergyCarrier.ELECTRICITY: 0.03},
            verdicts=record.verdicts,
            flag=True,
        )
        with pytest.raises(ValueError, match="extra_key"):
            codec.from_json({**dumped, "extra_key": 1})

    def test_contract_codecs_round_trip_facts_ports_and_provenance(self) -> None:
        """Catches loss of fields across ``ComponentCostFacts``, ``PortEnergies`` and ``ParameterProvenance``."""
        check = HumanCheck(checked_by="reviewer", checked_on=date(2026, 12, 26), what_was_checked="excerpt vs PDF")
        data_entry = StatedDataEntry(
            data_file="overlay.yaml#IE.wall",
            source_ids=("src_1",),
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.AI_CHECKED_BY_HUMAN,
            band_basis=BandBasis.JUDGEMENT,
            checked=check,
            price_scope=PriceScope.INSTALLED,
        )
        stated = StatedProvenance(origin=ParameterOrigin.DATABASE_ENTRY, detail="overlay", data_entry=data_entry)
        facts = ComponentCostFacts(
            asset_class=ComponentType.HEAT_PUMP,
            size=10.0,
            size_unit=Units.KILOWATT,
            kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            investment_cost_override_in_euro=UncertainValue(15000.0, 12000.0, 18000.0),
            override_source="quote",
            stated_provenance={"investment_cost_override_in_euro": stated},
        )
        assert ContractCodecs.COMPONENT_COST_FACTS.from_json(ContractCodecs.COMPONENT_COST_FACTS.to_json(facts)) == facts

        ports = PortEnergies(
            ports=(
                PortEnergy(
                    "HeatPump",
                    "Elec",
                    EnergyRole.CONSUMPTION,
                    EnergyBalanceCarrier.ELECTRICITY,
                    None,
                    "ElectricityMeter",
                    PeerKind.METER,
                    3000.0,
                    heat_energy_of_simulated_period_in_kwh=2800.0,
                ),
            ),
            loop_tags=(LoopTag("HeatPump", "sh", EnergyBalanceCarrier.SPACE_HEATING_HEAT, supplies=True),),
            meters=(MeterEnergy("ElectricityMeter", EnergyBalanceCarrier.ELECTRICITY, "In", "Out", 3000.0, 0.0, True),),
        )
        dumped_ports = ContractCodecs.PORT_ENERGIES.to_json(ports)
        assert dumped_ports["ports"][0]["heat_energy_of_simulated_period_in_kwh"] == 2800.0
        assert ContractCodecs.PORT_ENERGIES.from_json(dumped_ports) == ports

        record = ParameterProvenance(
            parameter="devices_DE.HEAT_PUMP@2024.specific_investment",
            value=UncertainValue(1600.0, 1300.0, 1900.0),
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file="devices_DE.json",
            source_ids=("src_1",),
            unit="EUR/kW",
            evidence_class=EvidenceClass.PUBLISHED,
            author=EvidenceAuthor.AI_CHECKED_BY_HUMAN,
            band_basis=BandBasis.SOURCE_RANGE,
            derivation=Derivation.from_mapping({"expression": "a * b", "operands": {"a": 1.0, "b": 1600.0}}),
            price_scope=PriceScope.INSTALLED,
            checked=check,
        )
        dumped_record = ContractCodecs.PARAMETER_PROVENANCE.to_json(record)
        assert dumped_record["checked"] == {"by": "reviewer", "on": "2026-12-26", "what": "excerpt vs PDF"}
        assert ContractCodecs.PARAMETER_PROVENANCE.from_json(dumped_record) == record


class TestVersionedFilesAndModuleCodecs:
    """Versioned ``economic_inputs.json`` / ``lifecycle_costs.json`` guards and module codec round-trips."""

    def test_economic_inputs_writes_schema_version_and_refuses_missing_or_unsupported(self, tmp_path: Path) -> None:
        """Catches missing ``schema_version: 1`` on ``economic_inputs.json`` or accepted pre-versioned files."""
        inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[
                SubjectCostFacts(
                    "HeatPump",
                    ComponentCostFacts(asset_class=ComponentType.HEAT_PUMP, size=8.0, size_unit=Units.KILOWATT),
                )
            ],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=3200.0)],
        )
        payload = inputs_to_json(inputs)
        assert payload[SchemaVersions.KEY] == EvaluationInputs.SCHEMA_VERSION
        assert inputs_from_json(payload).simulation_year == 2026

        write_inputs(inputs, str(tmp_path), country="IE", price_basis_year=2026)
        assert read_inputs(str(tmp_path)).simulation_year == 2026
        assert read_stored_country(str(tmp_path)) == "IE"
        assert read_stored_price_basis_year(str(tmp_path)) == 2026

        path = tmp_path / SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME
        raw = json.loads(path.read_text(encoding="utf-8"))
        del raw[SchemaVersions.KEY]
        path.write_text(json.dumps(raw), encoding="utf-8")

        for reader in (read_inputs, read_stored_country, read_stored_price_basis_year):
            with pytest.raises(CostDataError, match="schema_version is None, this HiSim reads 1"):
                reader(str(tmp_path))

        for bad_version in (0, 2, "1", True, None):
            raw[SchemaVersions.KEY] = bad_version
            path.write_text(json.dumps(raw), encoding="utf-8")
            with pytest.raises(CostDataError, match="schema_version is .*this HiSim reads 1"):
                read_inputs(str(tmp_path))

    def test_lifecycle_costs_and_audit_and_provenance_round_trip(self, tmp_path: Path) -> None:
        """Catches broken round-trips across ``lifecycle_costs.json``, ``cost_audit.json`` and ``cost_provenance.json``."""
        parameters = EconomicParameters(
            country="DE",
            price_basis_year=2024,
            energy_price_escalation_rates={EnergyCarrier.ELECTRICITY: 0.025},
            investment_price_escalation_rates={ComponentType.HEAT_PUMP: 0.015},
            energy_prices={
                EnergyCarrier.ELECTRICITY: StatedEnergyPrice(
                    working_price_in_euro_per_kwh=UncertainValue(0.32, 0.28, 0.36),
                    standing_charge_in_euro_per_year=UncertainValue.exact(120.0),
                )
            },
        )
        # Accept both value and member-name keys in EconomicParameters.from_dict.
        dumped_params = parameters.to_dict()
        dumped_params["investment_price_escalation_rates"] = {"HEAT_PUMP": 0.015}
        assert EconomicParameters.from_dict(dumped_params) == parameters

        timeline = CashFlowTimeline(
            entries=[
                CashFlowEntry(
                    year=0,
                    amount_in_euro=UncertainValue(15000.0, 12000.0, 18000.0),
                    category=CostCategory.INVESTMENT,
                    subject="HeatPump",
                    subject_kind=SubjectKind.COMPONENT,
                    payer=Actor.SYSTEM,
                )
            ]
        )
        result = LifecycleCostResult(
            perspective_id="greenfield_gross",
            parameters=parameters,
            timeline=timeline,
            lifecycle_co2_result=LifecycleCo2Result(embodied_co2_in_kg=1200.0, total_co2_in_kg=1200.0),
        )
        matrix = EvaluationMatrix(results={"greenfield_gross": result})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))
        reloaded_matrix = read_results(str(tmp_path))
        assert reloaded_matrix is not None
        assert reloaded_matrix.results["greenfield_gross"].total_npv_in_euro == result.total_npv_in_euro

        lc_path = tmp_path / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME
        lc_raw = json.loads(lc_path.read_text(encoding="utf-8"))
        lc_raw[SchemaVersions.KEY] = 99
        lc_path.write_text(json.dumps(lc_raw), encoding="utf-8")
        with pytest.raises(CostDataError, match="schema_version is 99, this HiSim reads 1"):
            read_results(str(tmp_path))

        source = ResolvedSource(
            source_id="src_1",
            citation="Test citation",
            url="https://example.invalid",
            publication_year=2025,
            retrieved="2026-01-01",
            kind="REPORT",
            notes="note",
        )
        audit = InputAuditReport(
            price_basis_year=2024,
            rows=[
                ResolvedInputRow(
                    subject="HeatPump",
                    asset_class=ComponentType.HEAT_PUMP.value,
                    size=10.0,
                    size_unit=Units.KILOWATT.value,
                    origin_kind=OriginKind.ORIGIN_DATABASE,
                    entry_key="HEAT_PUMP@2024",
                    source_ids=["src_1"],
                    unit_price_in_euro=UncertainValue(1500.0, 1200.0, 1800.0),
                    lifetime_in_years=18.0,
                )
            ],
            sources=[source],
        )
        write_input_audit(audit, str(tmp_path))
        assert read_input_audit(str(tmp_path)) == audit

        ledger = ProvenanceLedger()
        record = ParameterProvenance(
            parameter="HeatPump.lifetime",
            value=18.0,
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            unit="a",
            source_text="installer",
        )
        record_id = ledger.record(record)
        assert record_id == 0
        assert ProvenanceLedger.from_json(ledger.to_json()).records == [record]

        report = ProvenanceReport(
            value_path="greenfield_gross/total_npv_in_euro",
            value=UncertainValue.exact(15000.0),
            entries=[
                ProvenanceReportEntry(
                    year=0,
                    category="INVESTMENT",
                    subject="HeatPump",
                    amount=UncertainValue.exact(15000.0),
                    parameters=[record],
                )
            ],
            sources=[source],
        )
        report_json = report.to_json()
        assert report_json["sources"][0]["id"] == "src_1"
        assert "source_id" not in report_json["sources"][0]
