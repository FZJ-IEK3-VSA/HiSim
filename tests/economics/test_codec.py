"""The codec of the economics' JSON files: single field types, one dataclass, and the versioned files built from them."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pytest
from pydantic import StrictInt

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.port_energies import LoopTag, PeerKind, PortEnergies, PortEnergy
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.tariffs import SYNTHETIC_TEST_CONTRACT_ID, synthetic_test_tariff_contract
from hisim.contracts.uncertainty import PerSlot, Slot, UncertainValue
from hisim.economics.__main__ import main
from hisim.economics.codec import (
    DataclassCodec,
    EnumSpelling,
    FiniteFloat,
    PerSlotSpec,
    SchemaVersions,
    UncertainField,
    contract_field,
    file_model,
    parse_enum,
    require_schema_version,
    validated,
)
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import ExportFileNames, write_cash_flow_timeline, write_lifecycle_costs_json
from hisim.economics.facts import BillingDeterminants, ExistingAsset
from hisim.economics.input_audit import InputAuditReport, OriginKind, ResolvedInputRow, read_input_audit, write_input_audit
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.provenance import ProvenanceLedger, ProvenanceReport, ProvenanceReportEntry, ResolvedSource
from hisim.economics.result_records import LifecycleCo2Result
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.serialization import (
    InputCodecs,
    SerializationFileNames,
    inputs_from_json,
    inputs_to_json,
    read_inputs,
    read_results,
    read_stored_country,
    read_stored_price_basis_year,
    result_from_json,
    write_inputs,
)
from hisim.economics.staged_cli import StagedCli
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units

# `fixture_workspace` is the `workspace` fixture of the command's cases, reused as it is.
from tests.economics.test_staged_cli import _arguments, fixture_workspace  # noqa: F401 # pylint: disable=unused-import

pytestmark = pytest.mark.base


@dataclass(frozen=True)
class _Item:
    """A nested record with a check of its own."""

    size: float

    def __post_init__(self) -> None:
        """Refuse a negative size."""
        if self.size < 0:
            raise ValueError("size must not be negative.")


@dataclass(frozen=True)
class _SampleRecord:
    """One field per kind of type hint the codec turns into JSON."""

    name: str
    count: int
    amount: UncertainValue
    optional_amount: Optional[UncertainValue] = None
    asset_class: ComponentType = ComponentType.HEAT_PUMP
    rates_by_carrier: Dict[EnergyCarrier, float] = field(default_factory=dict)
    verdicts: PerSlot[Optional[str]] = field(default_factory=lambda: PerSlot(None, None, None))
    neutral: Optional[PerSlot[bool]] = None
    weights: Tuple[Mapping[str, float], ...] = ()
    items: List[_Item] = field(default_factory=list)
    flag: bool = False
    note: Optional[str] = None
    ignored_in_memory: List[int] = field(default_factory=list)


@dataclass
class _Changeable:
    """A record whose fields can be assigned after its check has run."""

    share: float
    inner: Optional["_Changeable"] = None

    def __post_init__(self) -> None:
        """Refuse a share above the whole."""
        if self.share > 1.0:
            raise ValueError("share is above 1.")


@dataclass(frozen=True)
class _Notes:
    """Only fields with an empty default."""

    text: str = ""
    lines: List[str] = field(default_factory=list)
    by_name: Dict[str, float] = field(default_factory=dict)


CODEC = DataclassCodec(
    _SampleRecord,
    exclude_fields=("ignored_in_memory",),
    omit_empty_fields=("note",),
    enum_spellings={"asset_class": EnumSpelling.NAME, "rates_by_carrier": EnumSpelling.VALUE_OR_NAME},
    per_slot_fields={"verdicts": PerSlotSpec(omit_none=True, exclude=(Slot.LOW,), missing_as_none=True), "neutral": PerSlotSpec(none_as_empty=True)},
    nested={_Item: DataclassCodec(_Item).as_field()},
    json_names={"name": "label"},
)


class TestSchemaVersion:
    """The version check in front of every versioned file."""

    def test_the_expected_version_passes(self) -> None:
        """The integer 1 is version 1."""
        require_schema_version({"schema_version": 1}, expected=1, source="test.json")
        assert SchemaVersions.is_stated({"schema_version": 1}, 1)

    @pytest.mark.parametrize("raw", [[], {}, *({"schema_version": version} for version in (0, 2, "1", True, 1.0, None))], ids=repr)
    def test_everything_else_is_refused_with_the_file_and_both_versions(self, raw: Any) -> None:
        """A file that is no object, states no version, another one, or no integer."""
        with pytest.raises(CostDataError, match="test.json: schema_version is .*, this HiSim reads 1"):
            require_schema_version(raw, expected=1, source="test.json")
        assert not SchemaVersions.is_stated(raw, 1)


class TestFieldTypes:
    """The types a single field is read and written with."""

    MODEL = file_model("Sample", number=(FiniteFloat, 0.0), whole=(StrictInt, 0), amount=(UncertainField, UncertainValue.exact(0.0)))

    @pytest.mark.parametrize(
        "raw, message",
        [
            ({"number": True}, "sample: number: True is not a number."),
            ({"number": "3.0"}, "sample: number: '3.0' is not a number."),
            ({"number": math.nan}, "sample: number: nan is not a finite number."),
            ({"number": 10**400}, "sample: number: 10.* is too large a number."),
            ({"whole": 1.5}, "sample: whole: 1.5 is not a whole number."),
            ({"whole": True}, "sample: whole: True is not a whole number."),
            ({"amount": "10"}, "sample: amount: Cannot parse uncertainty value '10'"),
            ({"amount": True}, "sample: amount: Cannot parse uncertainty value True"),
            ({"amount": 10**400}, "sample: amount: 10.* is too large a number."),
            ({"amount": {"min": 1.0}}, "sample: amount: Uncertainty band .* must have"),
            ({"amount": {"min": 1.0, "best_estimate": 2.0, "max": 3.0, "typo": 4.0}}, "sample: amount: Uncertainty band .* and no other."),
            ({"amount": {"min": "1", "best_estimate": 2.0, "max": 3.0}}, "sample: amount: Cannot parse uncertainty value .*'min': '1'"),
            ({"amount": {"min": True, "best_estimate": 2.0, "max": 3.0}}, "sample: amount: Cannot parse uncertainty value .*'min': True"),
            ({"amount": {"min": None, "best_estimate": 2.0, "max": 3.0}}, "sample: amount: Cannot parse uncertainty value .*'min': None"),
            ({"amount": {"min": 1.0, "best_estimate": 2.0, "max": 10**400}}, "sample: amount: .* is too large a number."),
            ({"amount": {"min": 10.0, "best_estimate": 5.0, "max": 15.0}}, "sample: amount: "),
            ([], "sample: \\[\\] is not an object."),
        ],
    )
    def test_a_wrong_value_is_refused_with_its_path(self, raw: Any, message: str) -> None:
        """Nothing is converted, nothing ends in another exception, and no text of Pydantic reaches the reader."""
        with pytest.raises(CostDataError, match=message) as caught:
            validated(self.MODEL, raw, "sample")
        assert "pydantic" not in str(caught.value).lower()

    def test_all_faults_are_named_at_once(self) -> None:
        """A reader corrects a file in one go."""
        with pytest.raises(CostDataError, match="sample: number: 'a' is not a number.; whole: 'b' is not a whole number."):
            validated(self.MODEL, {"number": "a", "whole": "b"}, "sample")

    def test_an_enum_is_read_by_the_spelling_of_its_file(self) -> None:
        """By value, by name or by either; a member stays what it is."""
        pump = ComponentType.HEAT_PUMP
        assert parse_enum(ComponentType, EnumSpelling.VALUE, pump.value) is pump
        assert parse_enum(ComponentType, EnumSpelling.NAME, "HEAT_PUMP") is pump
        assert [parse_enum(ComponentType, EnumSpelling.VALUE_OR_NAME, text) for text in (pump.value, "HEAT_PUMP", pump)] == [pump] * 3
        for spelling, text in ((EnumSpelling.VALUE, "HEAT_PUMP"), (EnumSpelling.NAME, pump.value), (EnumSpelling.VALUE_OR_NAME, "Oven")):
            with pytest.raises(ValueError, match=f"'{text}' is no ComponentType {spelling.value.replace('_', ' ')}; expected one of"):
                parse_enum(ComponentType, spelling, text)

    @pytest.mark.parametrize(
        "raw, message",
        [
            ({"subject": "Boiler", "loop": "sh", "supplies": True}, "tag: 'carrier' is missing in the LoopTag."),
            ("Boiler", "tag: 'Boiler' is not an object."),
            ({"subject": "Boiler", "loop": "sh", "carrier": "SPACE_HEATING_HEAT", "supplies": 1}, "tag: The loop tag Boiler.sh states supplies=1"),
        ],
    )
    def test_a_contract_record_names_its_fault_with_a_path(self, raw: Any, message: str) -> None:
        """Its own reader raises a bare KeyError for a missing key."""
        model = file_model("Holder", tag=(contract_field(LoopTag), ...))
        tag = LoopTag("Boiler", "sh", EnergyBalanceCarrier.SPACE_HEATING_HEAT, supplies=True)
        assert validated(model, {"tag": tag.to_json()}, "holder").model_dump(mode="json") == {"tag": tag.to_json()}
        with pytest.raises(CostDataError, match=f"holder: {message}"):
            validated(model, {"tag": raw}, "holder")

    @pytest.mark.parametrize(
        "change, message",
        [
            ({"energy_of_simulated_period_in_kwh": "2400"}, "ports.0.energy_of_simulated_period_in_kwh: '2400' is not accepted here."),
            ({"energy_of_simulated_period_in_kwh": True}, "ports.0.energy_of_simulated_period_in_kwh: True is not accepted here."),
            ({"energy_of_simulated_period_in_kwh": math.nan}, "ports.0.energy_of_simulated_period_in_kwh: nan is not accepted here."),
            ({"typo": 1}, "ports.0: 'typo' is not an accepted key here."),
        ],
    )
    def test_a_value_a_contract_record_would_convert_or_drop_is_refused(self, change: Dict[str, Any], message: str) -> None:
        """Its own reader makes 2400 of ``"2400"``, 1 of ``true``, and nothing of an unknown key."""
        model = file_model("Holder", energies=(contract_field(PortEnergies), ...))
        port = PortEnergy("Battery", "Charge", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, None, "Meter", PeerKind.METER, 2400.0)
        raw = json.loads(json.dumps(PortEnergies(ports=(port,)).to_json()))
        raw["ports"][0]["energy_of_simulated_period_in_kwh"] = 2400
        assert dict(validated(model, {"energies": raw}, "holder"))["energies"] == PortEnergies(ports=(port,))
        raw["ports"][0].update(change)
        with pytest.raises(CostDataError, match=f"holder: energies: {message}"):
            validated(model, {"energies": raw}, "holder")

    def test_a_contract_record_with_a_wrong_type_or_a_nan_of_its_own_is_refused(self) -> None:
        """Its own reader raises a bare TypeError for a null list, and a record built in memory may hold a NaN."""
        model = file_model("Holder", energies=(contract_field(PortEnergies), ...))
        with pytest.raises(CostDataError, match="holder: energies: A value of the PortEnergies has the wrong type: "):
            validated(model, {"energies": {**PortEnergies().to_json(), "ports": None}}, "holder")
        port = PortEnergy("Battery", "Charge", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY, None, "Meter", PeerKind.METER, math.nan)
        with pytest.raises(CostDataError, match="holder: energies: ports.0.energy_of_simulated_period_in_kwh: nan is not accepted here."):
            validated(model, {"energies": PortEnergies(ports=(port,))}, "holder")


class TestDataclassCodec:
    """One dataclass as a JSON object."""

    RECORD = _SampleRecord(
        name="hp",
        count=2,
        amount=UncertainValue(best_estimate=100.0, minimum=80.0, maximum=120.0),
        optional_amount=UncertainValue.exact(50.0),
        rates_by_carrier={EnergyCarrier.ELECTRICITY: 0.03},
        verdicts=PerSlot(low=None, best_estimate="capped", high=None),
        neutral=PerSlot(True, True, False),
        weights=({"HeatPump": 1.0},),
        items=[_Item(3.0)],
        flag=True,
    )
    WRITTEN: ClassVar[Dict[str, Any]] = {
        "label": "hp",
        "count": 2,
        "amount": {"min": 80.0, "best_estimate": 100.0, "max": 120.0},
        "optional_amount": 50.0,
        "asset_class": "HEAT_PUMP",
        "rates_by_carrier": {"ELECTRICITY": 0.03},
        "verdicts": {"best_estimate": "capped"},
        "neutral": {"low": True, "best_estimate": True, "high": False},
        "weights": [{"HeatPump": 1.0}],
        "items": [{"size": 3.0}],
        "flag": True,
    }

    def test_every_kind_of_field_is_written_and_read_back(self) -> None:
        """In the order of the fields, without the ones left out."""
        written = CODEC.as_json(replace(self.RECORD, ignored_in_memory=[1, 2, 3]))
        assert json.dumps(written) == json.dumps(self.WRITTEN)
        assert CODEC.from_json(json.loads(json.dumps(written))) == self.RECORD

    def test_a_field_without_a_value_is_an_empty_object_or_left_out_as_stated(self) -> None:
        """`none_as_empty` and `omit_empty_fields`; a value brings the key back."""
        written = CODEC.as_json(replace(self.RECORD, neutral=None))
        assert written["neutral"] == {} and "note" not in written
        assert CODEC.from_json(written).neutral is None
        assert CODEC.as_json(replace(self.RECORD, note="n"))["note"] == "n"

    def test_a_slot_the_file_never_holds_is_not_written(self) -> None:
        """`exclude` drops the slot even where it has a value; `omit_none` one without."""
        assert CODEC.as_json(replace(self.RECORD, verdicts=PerSlot("a", "b", None)))["verdicts"] == {"best_estimate": "b"}

    @pytest.mark.parametrize(
        "change, message",
        [
            ({"extra_key": 1}, "sample.json: 'extra_key' is not an accepted key here."),
            ({"items": [{"size": 3.0}, {}]}, "sample.json: items.1: 'size' is missing."),
            ({"items": [{"size": 3.0, "colour": "red"}]}, "sample.json: items.0: 'colour' is not an accepted key here."),
            ({"items": [{"size": -1.0}]}, "sample.json: items.0: size must not be negative."),
            ({"weights": [{"HeatPump": "1"}]}, "sample.json: weights.0.HeatPump: '1' is not a number."),
            ({"flag": 1}, "sample.json: flag: 1 is not true or false."),
            ({"verdicts": {"low": "capped"}}, "sample.json: verdicts: _SampleRecord.verdicts never states the slot.s. low in a file."),
            ({"neutral": {"low": True, "high": True}}, "sample.json: neutral: _SampleRecord.neutral .* best_estimate is missing"),
            ({"asset_class": "HeatPump"}, "sample.json: asset_class: 'HeatPump' is no ComponentType name"),
        ],
    )
    def test_a_fault_is_named_with_its_whole_path(self, change: Dict[str, Any], message: str) -> None:
        """Also inside nested records, whose own checks run too."""
        with pytest.raises(CostDataError, match=message):
            CODEC.from_json({**self.WRITTEN, **change}, "sample.json")

    def test_a_value_the_file_could_not_be_read_with_is_not_written(self) -> None:
        """NaN is no number of JSON."""
        with pytest.raises(CostDataError, match="_SampleRecord: rates_by_carrier.ELECTRICITY: nan is not a finite number."):
            CODEC.as_json(replace(self.RECORD, rates_by_carrier={EnergyCarrier.ELECTRICITY: math.nan}))

    def test_a_record_changed_to_something_its_checks_refuse_is_not_written(self) -> None:
        """The checks of a dataclass run when it is made, so a later assignment passes them by."""
        record = _Changeable(share=0.5, inner=_Changeable(share=0.5))
        codec = DataclassCodec(_Changeable, nested={_Changeable: DataclassCodec(_Changeable, exclude_fields=("inner",)).as_field()})
        assert codec.as_json(record) == {"share": 0.5, "inner": {"share": 0.5}}
        record.share = 1.5
        with pytest.raises(CostDataError, match="_Changeable: share is above 1."):
            codec.as_json(record)
        record.share, record.inner = 0.5, _Changeable(share=0.5)
        for share, message in ((1.5, "share is above 1."), (math.nan, "nan is not a finite number."), ("0.5", "'0.5' is not a number.")):
            record.inner.share = share  # type: ignore[assignment]
            with pytest.raises(CostDataError, match=f"_Changeable: inner.*: {message}"):
                codec.as_json(record)

    def test_a_field_left_out_when_empty_may_be_renamed_a_list_or_a_text(self) -> None:
        """The key in the file decides, and each kind of empty value counts."""
        codec = DataclassCodec(_Notes, omit_empty_fields=("text", "lines", "by_name"), json_names={"text": "comment"})
        assert codec.as_json(_Notes()) == {} and codec.from_json({}) == _Notes()
        full = _Notes("a", ["b"], {"c": 0.0})
        assert codec.as_json(full) == {"comment": "a", "lines": ["b"], "by_name": {"c": 0.0}}
        assert codec.from_json(codec.as_json(full)) == full

    def test_a_file_hisim_writes_itself_needs_every_key(self) -> None:
        """Without the option a missing key takes the field's default."""
        assert DataclassCodec(_Notes).from_json({"lines": []}) == _Notes()
        with pytest.raises(CostDataError, match="notes.json: 'text' is missing.; 'by_name' is missing."):
            DataclassCodec(_Notes, requires_every_key=True).from_json({"lines": []}, "notes.json")

    def test_grouped_fields_stand_in_an_object_and_ignored_keys_may_stand_anywhere(self) -> None:
        """A group with a default may be missing as a whole; another unknown key is refused in the group too."""
        codec = DataclassCodec(_Notes, grouped_fields={"body": ("lines", "by_name")}, ignored_keys=("comment",))
        record = _Notes("a", ["b"], {"c": 1.0})
        written = codec.as_json(record)
        assert json.dumps(written) == json.dumps({"text": "a", "body": {"lines": ["b"], "by_name": {"c": 1.0}}})
        assert codec.from_json({**written, "comment": 5, "body": {**written["body"], "comment": "why"}}) == record
        assert codec.from_json({"text": "a"}) == _Notes("a")
        with pytest.raises(CostDataError, match="_Notes: body: 'typo' is not an accepted key here."):
            codec.from_json({**written, "body": {"typo": 1}})
        with pytest.raises(CostDataError, match="_Notes: 'body' is missing."):
            DataclassCodec(_Notes, grouped_fields={"body": ("lines", "by_name")}, requires_every_key=True).from_json({"text": "a"})

    @pytest.mark.parametrize(
        "options",
        [
            {"exclude_fields": ("typo",)}, {"omit_empty_fields": ("typo",)}, {"enum_spellings": {"typo": EnumSpelling.NAME}},
            {"per_slot_fields": {"typo": PerSlotSpec()}}, {"custom_fields": {"typo": str}}, {"json_names": {"typo": "t"}}, {"grouped_fields": {"body": ("typo",)}},
        ],
        ids=lambda options: next(iter(options)),
    )
    def test_an_option_for_a_field_that_does_not_exist_is_refused(self, options: Dict[str, Any]) -> None:
        """A renamed field would otherwise lose its rule without a word."""
        with pytest.raises(ValueError, match="The codec of _Notes has options for .'typo'., which are no fields of it."):
            DataclassCodec(_Notes, **options)

    def test_a_nested_record_without_a_codec_is_refused(self) -> None:
        """Pydantic would read it by its own rules, ``"3"`` as 3.0 for example."""
        with pytest.raises(TypeError, match="_SampleRecord.items holds a .*_Item.*, for which `nested` has no type."):
            DataclassCodec(_SampleRecord)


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

    @pytest.mark.parametrize("file_name", ["economic_inputs.json", "lifecycle_costs.json"])
    def test_a_stage_of_an_older_hisim_is_refused_with_the_remedy(self, workspace: Path, file_name: str) -> None:
        """Its files state no schema version: exit 2 and a problems file with the path and what to do, no traceback."""
        path = workspace / "envelope" / file_name
        raw = json.loads(path.read_text(encoding="utf-8"))
        del raw[SchemaVersions.KEY]
        path.write_text(json.dumps(raw), encoding="utf-8")
        out = workspace / "economics_result.json"
        assert main(_arguments(workspace, out)) == StagedCli.PLAN_REFUSED
        message = json.loads((workspace / StagedCli.PROBLEMS_FILE_NAME).read_text(encoding="utf-8"))["problems"][0]["message"]
        assert f"{path}: schema_version is None, this HiSim reads 1" in message and "Run the simulation again" in message

    def test_a_fault_in_an_embedded_contract_names_the_contract_and_the_path(self) -> None:
        """A run may hold one contract per carrier, so the path alone would not say which."""
        inputs = EvaluationInputs(2026, 1.0, tariff_contracts={EnergyCarrier.ELECTRICITY: synthetic_test_tariff_contract()})
        raw = inputs_to_json(inputs)
        assert inputs_from_json(raw).tariff_contracts == inputs.tariff_contracts
        raw["tariff_contracts"]["ELECTRICITY"]["supply"]["vat_rate"] = "19 %"
        with pytest.raises(CostDataError, match=f"tariff_contracts.ELECTRICITY: tariff {SYNTHETIC_TEST_CONTRACT_ID}: supply.vat_rate: '19 %' is not a number."):
            inputs_from_json(raw)

    def test_asset_classes_and_units_are_stored_by_member_name(self) -> None:
        """The carrier stands by its value, as in every economics file."""
        asset = ExistingAsset(
            ComponentType.GAS_HEATER, 10.0, Units.KILOWATT, 2005,
            energy_carrier=EnergyCarrier.NATURAL_GAS, replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
        )
        written = InputCodecs.EXISTING_ASSET.as_json(asset)
        assert (written["asset_class"], written["size_unit"], written["replaced_by_asset_classes"]) == ("GAS_HEATER", "KILOWATT", ["HEAT_PUMP"])
        assert written["energy_carrier"] == EnergyCarrier.NATURAL_GAS.value
        facts = ComponentCostFacts(ComponentType.HEAT_PUMP, 8.0, Units.KILOWATT, lifetime_of_asset_class=ComponentType.BATTERY)
        assert InputCodecs.COST_FACTS.as_json(facts)["lifetime_of_asset_class"] == "BATTERY"

    def test_an_unknown_key_of_a_stored_perspective_is_refused(self) -> None:
        """A key this HiSim does not read would otherwise be lost without a word."""
        result = LifecycleCostResult("gross", EconomicParameters(), CashFlowTimeline(), LifecycleCo2Result())
        assert result_from_json(result.to_json(), CashFlowTimeline()).to_json() == result.to_json()
        with pytest.raises(CostDataError, match="lifecycle_costs.json, perspective 'gross': 'other' is not an accepted key here."):
            result_from_json({**result.to_json(), "other": 1}, CashFlowTimeline())
