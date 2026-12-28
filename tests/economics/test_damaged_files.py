"""What the readers of the stored economics files refuse: a missing key, a wrong type, a file that is no JSON."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any, Callable, Dict, Sequence

import pytest

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.tariffs import SYNTHETIC_TEST_CONTRACT_ID, synthetic_test_tariff_contract
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import ExportFileNames
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.result_records import AnnualEnergyQuantities, EmbodiedCo2Basis, LifecycleCo2Result, SubjectMetadata
from hisim.economics.results import (
    AnywayBasisKinds,
    AnywayCredit,
    EconomicAssumptions,
    LifecycleCostResult,
    ModernizationLevySummary,
    RateOrigin,
    ResolvedRate,
    ResultCodecs,
    TariffAssumption,
)
from hisim.economics.serialization import (
    SerializationFileNames,
    inputs_from_json,
    inputs_to_json,
    matrix_from_json,
    read_inputs,
    read_results,
    read_stored_country,
    read_stored_parameters,
    read_stored_price_basis_year,
    result_from_json,
    write_inputs,
)
from hisim.economics.subsidies import SubsidyAward, SubsidyContext, SubsidyDecision
from hisim.economics.subsidies.catalog import PayoutKind
from hisim.economics.timeline import CashFlowTimeline
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


class Written:
    """The two stored files as HiSim writes them, with one entry in every list the tests damage."""

    @staticmethod
    def inputs() -> Dict[str, Any]:
        """Return the content of an ``economic_inputs.json``."""
        inputs = EvaluationInputs(
            2026, 1.0,
            cost_facts=[SubjectCostFacts("HeatPump", ComponentCostFacts(ComponentType.HEAT_PUMP, 8.0, Units.KILOWATT))],
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=3200.0)],
            existing_assets=ExistingAssetRegister([ExistingAsset(ComponentType.GAS_HEATER, 10.0, Units.KILOWATT, 2005)]),
            subsidy_context=SubsidyContext(),
            tariff_contracts={EnergyCarrier.ELECTRICITY: synthetic_test_tariff_contract()},
        )
        raw: Dict[str, Any] = json.loads(json.dumps(inputs_to_json(inputs)))
        return raw

    @staticmethod
    def perspective() -> Dict[str, Any]:
        """Return one perspective of a ``lifecycle_costs.json``."""
        award = SubsidyAward("GRANT", PayoutKind.UPFRONT_GRANT, upfront_amount=UncertainValue.exact(3000.0))
        amount = UncertainValue.exact(100.0)
        result = LifecycleCostResult(
            "gross", EconomicParameters(), CashFlowTimeline(), LifecycleCo2Result(embodied_basis_by_subject={"HeatPump": EmbodiedCo2Basis(120.0, 10.0, "kW", 1200.0)}),
            subject_metadata={"HeatPump": SubjectMetadata(ComponentType.HEAT_PUMP)},
            annual_energy_quantities_by_carrier={"ELECTRICITY": AnnualEnergyQuantities(3200.0)},
            modernization_levy=ModernizationLevySummary(amount, amount, amount),
            assumptions=EconomicAssumptions(
                {"general": ResolvedRate(0.02, RateOrigin.CONFIGURATION)}, {"ELECTRICITY": TariffAssumption.from_contract(synthetic_test_tariff_contract())},
            ),
            subsidy_decisions=[SubsidyDecision(measure_subject="HeatPump", applied=[award])],
            anyway_credits={"HeatPump": AnywayCredit(0.3, 9000.0, AnywayBasisKinds.LIKE_FOR_LIKE)},
        )
        raw: Dict[str, Any] = json.loads(json.dumps(result.to_json()))
        return raw

    @staticmethod
    def at(raw: Any, path: str) -> Any:
        """Return what stands at a path such as ``"cost_facts.0.facts"``; an empty path is the whole."""
        for part in path.split(".") if path else ():
            raw = raw[int(part)] if isinstance(raw, list) else raw[part]
        return raw


class TestAMissingKey:
    """HiSim writes every key, so a file without one is damaged, and a default would be an invented value."""

    @pytest.mark.parametrize(
        "path",
        [
            "", "cost_facts.0", "cost_facts.0.facts", "billing.0", "existing_assets.0", "subsidy_context", "subsidy_context.applicant",
            "subsidy_context.building",
        ],
    )
    def test_every_key_of_the_inputs_is_required(self, path: str) -> None:
        """An applicant without ``main_residence`` would be one who lives there, on which grants depend."""
        self.assert_each_key_is_required(Written.inputs, path, inputs_from_json, but=("schema_version",))

    @pytest.mark.parametrize(
        "path",
        [
            "", "parameters", "lifecycle_co2", "lifecycle_co2.embodied_basis_by_subject.HeatPump", "reference_areas", "subject_metadata.HeatPump",
            "annual_energy_quantities_by_carrier.ELECTRICITY", "modernization_levy", "assumptions", "assumptions.escalation_rates.general",
            "assumptions.tariffs.ELECTRICITY", "subsidy_decisions.0", "subsidy_decisions.0.applied.0",
        ],
    )
    def test_every_key_of_a_stored_perspective_is_required(self, path: str) -> None:
        """An award without its amount would be a grant of 0 EUR, parameters without an interest rate would be priced at 3 %."""
        self.assert_each_key_is_required(Written.perspective, path, lambda raw: result_from_json(raw, CashFlowTimeline()))

    @staticmethod
    def assert_each_key_is_required(written: Callable[[], Dict[str, Any]], path: str, read: Callable[[Any], Any], but: Sequence[str] = ()) -> None:
        """Read the content once as written, and once without each key of the object at `path`."""
        read(written())
        keys = [key for key in Written.at(written(), path) if key not in but]
        assert keys
        for key in keys:
            raw = written()
            del Written.at(raw, path)[key]
            with pytest.raises(CostDataError, match=f"json.*: {path + ': ' if path else ''}'{key}' is missing"):
                read(raw)

    def test_every_field_of_a_result_is_stored_or_known_not_to_be(self) -> None:
        """A field added to the result and forgotten in the file's model would be empty on every result read back."""
        elsewhere = {"timeline", "ledger", "anyway_credits"}
        only_in_memory = {"allocation_context", "replacement_flows", "replacement_flow_provenance_ids", "source_resolver"}
        names = {info.name for info in dataclasses.fields(LifecycleCostResult)}
        assert names - set(ResultCodecs.PERSPECTIVE.model_fields) == elsewhere | only_in_memory

    def test_the_retired_contract_ids_are_refused(self) -> None:
        """A run was once stored with the ids of its contracts; the contracts themselves are stored now."""
        with pytest.raises(CostDataError, match="economic_inputs.json: 'tariff_contract_ids' is not an accepted key here."):
            inputs_from_json({**Written.inputs(), "tariff_contract_ids": {"ELECTRICITY": SYNTHETIC_TEST_CONTRACT_ID}})


class TestAWrongType:
    """The fault is named with its path, whatever stands there."""

    @pytest.mark.parametrize("value, message", [(5, "5 is not a list."), ({"a": 1}, "{'a': 1} is not a list."), ("ab", "'ab' is not a list.")])
    def test_the_heat_subjects_are_a_list(self, value: Any, message: str) -> None:
        """An object or a text would be read as the list of its keys or letters."""
        with pytest.raises(CostDataError, match=f"perspective 'gross': heat_subjects: {message}"):
            result_from_json({**Written.perspective(), "heat_subjects": value}, CashFlowTimeline())

    @pytest.mark.parametrize("value", ["oops", 5, [], None], ids=repr)
    def test_an_embedded_contract_is_an_object(self, value: Any) -> None:
        """The carrier says which contract it is."""
        raw = Written.inputs()
        raw["tariff_contracts"]["ELECTRICITY"] = value
        with pytest.raises(CostDataError, match="economic_inputs.json: tariff_contracts.ELECTRICITY: .* is not an object."):
            inputs_from_json(raw)

    @pytest.mark.parametrize("value", [None, 5], ids=repr)
    def test_the_kind_of_an_anyway_basis_is_a_text(self, value: Any) -> None:
        """A null kind is none."""
        raw = Written.perspective()
        raw["anyway_basis_kind_by_subject"]["HeatPump"] = value
        with pytest.raises(CostDataError, match=f"perspective 'gross': anyway_basis_kind_by_subject.HeatPump: {value} is not a string."):
            result_from_json(raw, CashFlowTimeline())

    @pytest.mark.parametrize("value", [[], "x", None], ids=repr)
    def test_a_perspective_is_an_object(self, value: Any) -> None:
        """The message names the perspective by its key in the file."""
        with pytest.raises(CostDataError, match="lifecycle_costs.json, perspective 'gross': .* is not an object."):
            matrix_from_json({"schema_version": 1, "gross": value}, {})

    def test_the_country_and_the_price_basis_year_are_refused_rather_than_unknown(self, tmp_path: Path) -> None:
        """Read as unknown, a plan would be priced for the country and year of its parameters file."""
        write_inputs(inputs_from_json(Written.inputs()), str(tmp_path), country="IE", price_basis_year=2026)
        path = tmp_path / SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME
        raw = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**raw, "country": 5, "price_basis_year": "2026"}), encoding="utf-8")
        with pytest.raises(CostDataError, match="economic_inputs.json: country: 5 is not a string"):
            read_stored_country(str(tmp_path))
        with pytest.raises(CostDataError, match="economic_inputs.json: .*price_basis_year: '2026' is not a whole number"):
            read_stored_price_basis_year(str(tmp_path))
        path.write_text(json.dumps({**raw, "country": None, "price_basis_year": None}), encoding="utf-8")
        assert (read_stored_country(str(tmp_path)), read_stored_price_basis_year(str(tmp_path))) == (None, None)


@pytest.mark.parametrize(
    "file_name, read",
    [
        (SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME, read_inputs), (SerializationFileNames.ECONOMIC_INPUTS_FILE_NAME, read_stored_country),
        (ExportFileNames.LIFECYCLE_COSTS_FILE_NAME, read_results), (ExportFileNames.LIFECYCLE_COSTS_FILE_NAME, read_stored_parameters),
    ],
)
def test_a_file_that_is_no_json_is_named(tmp_path: Path, file_name: str, read: Callable[[str], Any]) -> None:
    """The error of `json` states a line and a column, not the file."""
    (tmp_path / file_name).write_text('{"schema_version": 1,', encoding="utf-8")
    (tmp_path / ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME).write_text("", encoding="utf-8")
    with pytest.raises(CostDataError, match=f"{file_name} is damaged .JSONDecodeError"):
        read(str(tmp_path))


class TestRates:
    """A rate is a fraction."""

    @pytest.mark.parametrize(
        "stated, name",
        [
            ({"interest_rate": 3}, "interest_rate"), ({"general_price_escalation_rate": 2.0}, "general_price_escalation_rate"),
            ({"energy_price_escalation_rates": {"ELECTRICITY": 1.0}}, "energy_price_escalation_rates.ELECTRICITY"),
            ({"investment_price_escalation_rates": {"HEAT_PUMP": 5}}, "investment_price_escalation_rates.HeatPump"),
        ],
    )
    def test_a_percentage_written_as_a_number_is_refused(self, stated: Dict[str, Any], name: str) -> None:
        """An interest rate of 3 would discount at 300 % a year."""
        with pytest.raises(ValueError, match=f"{name} is .* % a year; a rate is a fraction, 0.03 for 3 %."):
            EconomicParameters.from_dict(stated)

    def test_a_high_rate_below_the_bound_is_accepted(self) -> None:
        """An unset rate states nothing to check."""
        assert EconomicParameters.from_dict({"interest_rate": 0.99, "grid_fee_escalation_rate": None}).interest_rate == 0.99
