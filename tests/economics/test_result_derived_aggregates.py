"""Tests for the KPIs `LifecycleCostResult` derives from its timeline, and for storing and reloading a result.

An evaluation, a one-stage plan and a reload give the same KPIs bit for bit. A stored evaluation of another schema
version, without its ``cash_flow_timeline.csv``, or with KPIs its cash flows do not give is refused.
"""

from __future__ import annotations

import copy
import csv
import dataclasses
import json
import math
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Optional, Tuple

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.port_energies import MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import Slot, UncertainValue
from hisim.economics.__main__ import main
from hisim.economics.calculators import aggregation
from hisim.economics.calculators.heat_cost import HeatCostBasis, StageHeatAttribution
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.codec import require_schema_version
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import ExportFileNames, write_cash_flow_timeline, write_lifecycle_costs_json, write_provenance_ledger
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.result_records import LifecycleCo2Result, ResultRecordCodecs, SubjectMetadata
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult
from hisim.economics.serialization import StoredFigures, matrix_from_json, read_results, read_stored_parameters, result_from_json, write_inputs
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.stored_validation import (
    entry_from_csv_row,
    parse_lifecycle_co2,
    read_json_checked,
    refusing_damage,
    require_int_list,
    require_mapping,
    require_number,
    require_number_map,
    verify_discounted_rows,
)
from hisim.economics.subsidies import SubsidyCatalog
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units
from tests.economics.synthetic_stages import StageReports

pytestmark = pytest.mark.base


def _sample_inputs() -> EvaluationInputs:
    """Build deterministic inputs with heat ports so LCOH, breakdowns and energy bills are all populated."""
    ports = PortEnergies(
        ports=(
            PortEnergy(
                "HeatPump", "ThermalOutput", EnergyRole.PRODUCTION, EnergyBalanceCarrier.SPACE_HEATING_HEAT,
                None, "Building", PeerKind.COMPONENT, 12000.0,
            ),
            PortEnergy(
                "HeatPump", "ElectricalInput", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY,
                None, "ElectricityMeter", PeerKind.METER, 3500.0,
            ),
            PortEnergy(
                "Occupancy", "Appliances", EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY,
                None, "ElectricityMeter", PeerKind.METER, 2500.0,
            ),
        ),
        meters=(
            MeterEnergy(
                "ElectricityMeter", EnergyBalanceCarrier.ELECTRICITY, "FromGrid", "ToGrid", 6000.0, 0.0, agrees=True
            ),
        ),
    )
    return EvaluationInputs(
        simulation_year=2026,
        simulated_period_fraction=1.0,
        cost_facts=[
            SubjectCostFacts(
                "HeatPump",
                ComponentCostFacts(
                    asset_class=ComponentType.HEAT_PUMP,
                    size=9.0,
                    size_unit=Units.KILOWATT,
                    kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
                ),
            )
        ],
        billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=6000.0)],
        annual_heat_demand_in_kwh=12000.0,
        port_energies=ports,
    )


def _cost(amount_in_euro: float, heat_cost_share: Optional[float] = None) -> CashFlowEntry:
    """Return an investment of year 0 into a heat pump."""
    return CashFlowEntry(
        year=0, amount_in_euro=UncertainValue.exact(amount_in_euro), category=CostCategory.INVESTMENT, subject="HeatPump", heat_cost_share=heat_cost_share
    )


def _plain_result(timeline: CashFlowTimeline, **context: Any) -> LifecycleCostResult:
    """Return a result of hand-written cash flows over five years, with the given context fields."""
    return LifecycleCostResult(
        perspective_id="plain",
        parameters=EconomicParameters(observation_period_in_years=5, interest_rate=0.03),
        timeline=timeline,
        lifecycle_co2_result=LifecycleCo2Result(),
        **context,
    )


def _sample_result() -> LifecycleCostResult:
    """Evaluate one perspective with known heat attribution, CO2 and energy flows."""
    parameters = EconomicParameters(country="DE", price_basis_year=2026, interest_rate=0.03, observation_period_in_years=20)
    perspective = Perspective(
        id="greenfield_gross",
        installation_context=InstallationContext.GREENFIELD,
        subsidy_mode=SubsidyMode.none(),
    )
    return EconomicEvaluator(CostDatabase(), parameters).evaluate(_sample_inputs(), perspective)


class StoredKpis:
    """The KPIs a stored perspective has beside its context, written out: a key lost in `DERIVED_AGGREGATE_KEYS` is not checked."""

    KEYS: ClassVar[Tuple[str, ...]] = (
        "total_npv_in_euro",
        "equivalent_annual_cost_in_euro",
        "monthly_equivalent_cost_in_euro",
        "npv_by_category",
        "npv_by_component",
        "npv_by_payer",
        "annual_cost_series_nominal_in_euro",
        "monthly_cost_year1_in_euro",
        "levelized_cost_of_heat_in_euro_per_kwh",
        "heat_cost_npv_in_euro",
        "heat_cost_subjects",
        "component_breakdowns",
    )


def _write(result: LifecycleCostResult, directory: Path) -> None:
    """Write the two files a stored evaluation consists of."""
    matrix = EvaluationMatrix(results={result.perspective_id: result})
    write_lifecycle_costs_json(matrix, str(directory))
    write_cash_flow_timeline(matrix, str(directory))


def _edit_json(directory: Path, edit: Callable[[Dict[str, Any]], object]) -> None:
    """Change the stored ``lifecycle_costs.json`` in place."""
    path = directory / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME
    raw = json.loads(path.read_text(encoding="utf-8"))
    edit(raw)
    path.write_text(json.dumps(raw), encoding="utf-8")


def _edit_rows(directory: Path, edit: Callable[[List[List[str]]], object]) -> None:
    """Change the cells of the stored ``cash_flow_timeline.csv`` in place, the header first."""
    path = directory / ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME
    rows = [line.split(";") for line in path.read_text(encoding="utf-8").splitlines()]
    edit(rows)
    path.write_text("".join(";".join(row) + "\n" for row in rows), encoding="utf-8")


def _assert_aggregates_equal_bit_for_bit(left: LifecycleCostResult, right: LifecycleCostResult) -> None:
    """Assert every derived aggregate on `left` equals `right` with exact `==`, never approximate tolerance."""
    for attr in StoredKpis.KEYS:
        assert getattr(left, attr) == getattr(right, attr), f"Aggregate {attr!r} differed"


class TestDerivedAggregatesAndOneConstructionPath:
    """Aggregates are cached properties derived via one construction path."""

    def test_result_is_frozen_and_replace_recomputes_aggregates(self) -> None:
        """Top-level fields, fixed timelines and cached KPI views refuse mutation; `dataclasses.replace` drops caches."""
        result = _sample_result()
        original_npv = result.total_npv_in_euro
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.perspective_id = "other"  # type: ignore[misc]  # intentional immutability check

        with pytest.raises(TypeError, match="do not change"):
            result.timeline.add(result.timeline.entries[0])
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.timeline.entries = []  # type: ignore[misc]  # intentional immutability check

        # Cached KPI containers cannot be mutated to corrupt subsequent reads or to_json().
        with pytest.raises(TypeError):
            result.npv_by_component["HeatPump"] = UncertainValue.exact(0.0)  # type: ignore[index]  # intentional MappingProxyType check
        with pytest.raises(TypeError):
            result.npv_by_category[CostCategory.INVESTMENT] = UncertainValue.exact(0.0)  # type: ignore[index]  # intentional MappingProxyType check
        with pytest.raises(TypeError):
            result.component_breakdowns["HeatPump"] = result.component_breakdowns["HeatPump"]  # type: ignore[index]  # intentional MappingProxyType check
        assert result.npv_by_payer and isinstance(result.annual_cost_series_nominal_in_euro, tuple)
        assert len(result.annual_cost_series_nominal_in_euro) == result.parameters.observation_period_in_years + 1

        # Deep-copying works even after MappingProxyType caches are populated, and copies context independently.
        cloned = copy.deepcopy(result)
        assert cloned.total_npv_in_euro == original_npv and cloned.npv_by_component == result.npv_by_component
        cloned.subject_metadata.clear()
        assert result.subject_metadata

        # Non-SYSTEM scoped timelines stay fixed after filtering.
        tenant_result = dataclasses.replace(result, scope_payer=Actor.TENANT)
        with pytest.raises(TypeError, match="do not change"):
            tenant_result.scoped_timeline().add(_cost(900.0))

        empty = dataclasses.replace(result, timeline=CashFlowTimeline())
        assert result.total_npv_in_euro == original_npv
        assert empty.total_npv_in_euro == UncertainValue.exact(0.0)
        assert not empty.npv_by_category
        assert not empty.component_breakdowns

    def test_a_fixed_timeline_has_the_same_entries_and_takes_no_further_one(self) -> None:
        """The flag of the sign check and fixedness stay across `filtered()`; the first timeline can still grow."""
        timeline = CashFlowTimeline(entries=[_cost(1000.0)], validate=False)
        fixed = timeline.fixed()
        assert fixed.fixed() is fixed
        assert (list(fixed.entries), fixed.validate) == (timeline.entries, False)
        with pytest.raises(TypeError, match="do not change"):
            fixed.extend([_cost(5000.0)])
        with pytest.raises(TypeError, match="do not change"):
            fixed.filtered(lambda _: True).add(_cost(5000.0))
        timeline.add(_cost(5000.0))
        assert (len(timeline.entries), len(fixed.entries)) == (2, 1)

    @pytest.mark.parametrize("metadata", [SubjectMetadata(asset_class=ComponentType.HEAT_PUMP, kpi_tag=KpiTagEnumClass.GENERAL), SubjectMetadata()])
    def test_the_metadata_of_a_subject_come_back_from_json(self, metadata: SubjectMetadata) -> None:
        """Without asset class and tag it is two nulls, not an error."""
        assert ResultRecordCodecs.SUBJECT_METADATA.from_json(json.loads(json.dumps(ResultRecordCodecs.SUBJECT_METADATA.as_json(metadata)))) == metadata

    def test_a_result_does_not_follow_the_timeline_it_was_made_from(self) -> None:
        """An entry added to the list later is in neither the result's KPIs nor its cash flows."""
        timeline = CashFlowTimeline()
        timeline.add(_cost(1000.0))
        result = _plain_result(timeline)
        timeline.add(_cost(5000.0))
        assert result.total_npv_in_euro.best_estimate == 1000.0
        assert len(result.timeline.entries) == 1

    def test_every_kpi_is_stored_and_compared(self) -> None:
        """Every derived KPI key is present in `to_json()` and matches the canonical `StoredKpis.KEYS` list."""
        raw = _sample_result().to_json()
        assert sorted(LifecycleCostResult.DERIVED_AGGREGATE_KEYS) == sorted(StoredKpis.KEYS)
        assert set(StoredKpis.KEYS).issubset(raw)

    def test_evaluate_staged_and_reload_produce_equal_results_for_same_timeline_and_context(self, tmp_path: Path) -> None:
        """One construction path: plain evaluation, one-stage plan and JSON+CSV reload derive identical aggregates."""
        database = CostDatabase()
        parameters = EconomicParameters(country="DE", price_basis_year=2026, interest_rate=0.03, observation_period_in_years=20)
        perspective = Perspective(
            id="greenfield_gross",
            installation_context=InstallationContext.GREENFIELD,
            subsidy_mode=SubsidyMode.none(),
        )
        inputs = _sample_inputs()
        evaluated = EconomicEvaluator(database, parameters).evaluate(inputs, perspective)
        staged = StagedEvaluator(database).evaluate([Stage(inputs=inputs, from_year=0, label="base")], parameters, perspective).plan

        matrix = EvaluationMatrix(results={perspective.id: evaluated})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))
        reloaded_matrix = read_results(str(tmp_path))
        assert reloaded_matrix is not None
        reloaded = reloaded_matrix.results[perspective.id]

        _assert_aggregates_equal_bit_for_bit(evaluated, staged)
        _assert_aggregates_equal_bit_for_bit(evaluated, reloaded)


class TestBitForBitRoundTrip:
    """Evaluate, store and reload yields exact bit-for-bit equality for every aggregate."""

    def test_every_aggregate_round_trips_bit_for_bit_across_all_golden_perspectives(self, tmp_path: Path) -> None:
        """Covers landlord, tenant, financed, subsidies, anyway credits and LCOH across the full report fixture."""
        from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES, make_inputs

        database = CostDatabase()
        catalog = SubsidyCatalog.load("DE")
        evaluator = EconomicEvaluator(database, PARAMETERS, catalog)
        inputs = make_inputs()
        matrix = EvaluationMatrix(results={p.id: evaluator.evaluate(inputs, p) for p in PERSPECTIVES})

        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))
        write_provenance_ledger(matrix, str(tmp_path))

        reloaded = read_results(str(tmp_path))
        assert reloaded is not None
        assert list(reloaded.results) == list(matrix.results)
        for perspective_id, original in matrix.results.items():
            _assert_aggregates_equal_bit_for_bit(original, reloaded.results[perspective_id])

    def test_non_terminating_float64_values_round_trip_bit_for_bit_through_csv(self, tmp_path: Path) -> None:
        """Catches float formatting truncation in ``cash_flow_timeline.csv`` that breaks exact recomputation."""
        parameters = EconomicParameters(observation_period_in_years=3, interest_rate=0.037123456789)
        timeline = CashFlowTimeline()
        timeline.extend(
            [
                CashFlowEntry(
                    year=0,
                    amount_in_euro=UncertainValue(best_estimate=12345.678901234567, minimum=10000.0 + 1.0 / 3.0, maximum=15000.0 + math.pi),
                    category=CostCategory.INVESTMENT,
                    subject="HeatPump",
                    subject_kind=SubjectKind.COMPONENT,
                    payer=Actor.SYSTEM,
                ),
                CashFlowEntry(
                    year=1,
                    amount_in_euro=UncertainValue(best_estimate=1000.0 / 7.0, minimum=100.0 + 1e-11, maximum=200.0 + 0.1 + 0.2),
                    category=CostCategory.ENERGY_WORKING,
                    subject="ELECTRICITY",
                    subject_kind=SubjectKind.CARRIER,
                    payer=Actor.SYSTEM,
                ),
            ]
        )
        heat = HeatCostBasis(stages=(StageHeatAttribution(subject_weights={"HeatPump": 1.0}, carrier_shares={"ELECTRICITY": 2.0 / 3.0}),))
        original = LifecycleCostResult(
            perspective_id="precise",
            parameters=parameters,
            timeline=heat.marked(timeline),
            lifecycle_co2_result=LifecycleCo2Result(),
            scope_payer=Actor.SYSTEM,
            subject_metadata={"HeatPump": SubjectMetadata(asset_class=ComponentType.HEAT_PUMP, kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING)},
            annual_heat_demand_in_kwh=12345.6789,
            heat_subjects=heat.heat_subjects,
        )
        matrix = EvaluationMatrix(results={"precise": original})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))

        reloaded = read_results(str(tmp_path))
        assert reloaded is not None
        _assert_aggregates_equal_bit_for_bit(original, reloaded.results["precise"])

    def test_empty_timeline_round_trips_cleanly(self, tmp_path: Path) -> None:
        """A perspective with zero cash flows writes a header-only CSV and reloads with zero aggregates."""
        original = _plain_result(CashFlowTimeline())
        _write(original, tmp_path)
        reloaded = read_results(str(tmp_path))
        assert reloaded is not None
        _assert_aggregates_equal_bit_for_bit(original, reloaded.results["plain"])

    def test_the_context_a_kpi_needs_comes_back_as_it_was(self, tmp_path: Path) -> None:
        """The metadata names the heat pump only, although the electricity has a breakdown too."""
        result = _sample_result()
        _write(result, tmp_path)
        reloaded = read_results(str(tmp_path))
        assert reloaded is not None
        restored = reloaded.results[result.perspective_id]
        assert "ELECTRICITY" in restored.component_breakdowns
        assert restored.subject_metadata == result.subject_metadata == {
            "HeatPump": SubjectMetadata(asset_class=ComponentType.HEAT_PUMP, kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING)
        }
        assert restored.annual_heat_demand_in_kwh == result.annual_heat_demand_in_kwh
        assert restored.heat_subjects == result.heat_subjects


class TestTheHeatCostsAreNeverMissingWithoutAWord:
    """A levelized cost of heat is None only when the heat costs or the heat are unknown."""

    def test_a_house_that_makes_heat_without_any_cash_flow_has_heat_costs_of_zero(self) -> None:
        """Zero euros for 12,000 kWh is a figure; without heat subjects nobody knows the heat costs."""
        free = _plain_result(CashFlowTimeline(), annual_heat_demand_in_kwh=12000.0, heat_subjects=frozenset({"HeatPump"}))
        assert free.heat_cost_npv_in_euro == free.levelized_cost_of_heat_in_euro_per_kwh == UncertainValue.exact(0.0)
        unknown = _plain_result(CashFlowTimeline(), annual_heat_demand_in_kwh=12000.0)
        assert unknown.heat_cost_npv_in_euro is None and unknown.levelized_cost_of_heat_in_euro_per_kwh is None

    def test_a_timeline_nobody_has_marked_is_refused(self) -> None:
        """Otherwise the result would have no levelized cost of heat, although the heat pump makes heat."""
        with pytest.raises(CostDataError, match="No cash flow of the perspective 'plain' .*HeatPump makes heat"):
            _plain_result(CashFlowTimeline(entries=[_cost(1000.0)]), heat_subjects=frozenset({"HeatPump"}))

    def test_shares_on_some_cash_flows_only_are_refused(self) -> None:
        """The one without a share would count as no heat cost."""
        with pytest.raises(CostDataError, match="Only some cash flows"):
            _plain_result(CashFlowTimeline(entries=[_cost(1000.0, heat_cost_share=1.0), _cost(500.0)]))

    @pytest.mark.parametrize("share", [-0.1, 1.1, math.nan])
    def test_a_share_outside_zero_to_one_is_refused(self, share: float) -> None:
        """A share of 2 would count an amount twice."""
        with pytest.raises(ValueError, match="a share lies between 0 and 1"):
            _cost(1000.0, heat_cost_share=share)

    @pytest.mark.parametrize("heat_in_kwh", [-1.0, math.nan, math.inf, True, False, "12000.0"])
    def test_an_impossible_annual_heat_is_refused(self, heat_in_kwh: Any) -> None:
        """A negative, infinite, boolean or non-numeric annual heat is refused on construction."""
        with pytest.raises(CostDataError, match="annual heat demand of the perspective 'plain'"):
            _plain_result(CashFlowTimeline(), annual_heat_demand_in_kwh=heat_in_kwh)

    def test_empty_heat_cost_basis_stage_tuple_is_refused(self) -> None:
        """`HeatCostBasis` represents unknown shares as None, never as an empty stage tuple."""
        with pytest.raises(ValueError, match="cannot be empty"):
            HeatCostBasis(stages=())
        assert HeatCostBasis.for_staged_plan([], [], {}).stages is None


class TestSchemaVersionAndIntegrityRefusals:
    """Another schema version, a missing timeline and KPIs the cash flows do not give are refused by name."""

    def test_missing_schema_version_is_refused_by_name(self, tmp_path: Path) -> None:
        """A file of an older HiSim is refused with the version this one reads and what to do."""
        result = _sample_result()
        _write(result, tmp_path)
        _edit_json(tmp_path, lambda raw: raw.pop(EvaluationMatrix.SCHEMA_VERSION_KEY))
        raw = json.loads((tmp_path / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).read_text(encoding="utf-8"))

        for read in (read_results, read_stored_parameters):
            with pytest.raises(CostDataError, match="schema_version is None, this HiSim reads 1.*evaluate <directory> --parameters"):
                read(str(tmp_path))
        with pytest.raises(CostDataError, match="schema_version is None"):
            matrix_from_json(raw, {result.perspective_id: result.timeline})

    def test_the_version_stands_once_at_the_top_of_the_file(self) -> None:
        """Every other key is a perspective id, and a perspective's own entry has no version."""
        result = _sample_result()
        raw = EvaluationMatrix(results={result.perspective_id: result}).to_json()
        assert list(raw) == [EvaluationMatrix.SCHEMA_VERSION_KEY, result.perspective_id]
        assert EvaluationMatrix.SCHEMA_VERSION_KEY not in raw[result.perspective_id]

    def test_an_old_directory_is_priced_again_as_the_refusal_says(self, tmp_path: Path) -> None:
        """`evaluate` without a parameters file is refused, with one it rewrites the directory in the present version."""
        write_inputs(_sample_inputs(), str(tmp_path))
        (tmp_path / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).write_text(json.dumps({"greenfield_gross": {}}), encoding="utf-8")
        parameters_path = tmp_path / "parameters.json"
        parameters_path.write_text(json.dumps(EconomicParameters(country="DE", price_basis_year=2026).to_dict()), encoding="utf-8")
        assert main(["evaluate", str(tmp_path)]) == 2
        assert main(["evaluate", str(tmp_path), "--parameters", str(parameters_path)]) == 0
        assert read_results(str(tmp_path)) is not None

    def test_a_plan_over_an_old_stage_is_refused_with_a_problems_file(self, tmp_path: Path) -> None:
        """The staged command promises a `problems.json` for a plan it refuses, also when a stage is of an older version."""
        stage = tmp_path / "stage"
        stage.mkdir()
        write_inputs(_sample_inputs(), str(stage))
        StageReports.write(stage)
        (stage / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).write_text(json.dumps({"greenfield_gross": {}}), encoding="utf-8")
        assert main(["staged", "--stage", f"{stage}:0:today", "--out", str(tmp_path / "plan" / "economics_result.json")]) == 2
        problems = json.loads((tmp_path / "plan" / "problems.json").read_text(encoding="utf-8"))["problems"]
        assert len(problems) == 1 and "schema_version is None" in problems[0]["message"]

    @pytest.mark.parametrize("bad_version", [2, "1", True, 1.0])
    def test_unsupported_schema_version_is_refused_by_name(self, tmp_path: Path, bad_version: Any) -> None:
        """Any `schema_version` other than the supported integer is refused naming both versions."""
        result = _sample_result()
        _write(result, tmp_path)
        _edit_json(tmp_path, lambda raw: raw.update({EvaluationMatrix.SCHEMA_VERSION_KEY: bad_version}))

        with pytest.raises(CostDataError) as exc_info:
            read_results(str(tmp_path))
        assert f"schema_version is {bad_version!r}, this HiSim reads {EvaluationMatrix.SCHEMA_VERSION}" in str(exc_info.value)

    def test_missing_cash_flow_timeline_csv_is_refused_by_name(self, tmp_path: Path) -> None:
        """A directory with ``lifecycle_costs.json`` but no ``cash_flow_timeline.csv`` is refused by file name."""
        result = _sample_result()
        matrix = EvaluationMatrix(results={result.perspective_id: result})
        write_lifecycle_costs_json(matrix, str(tmp_path))

        with pytest.raises(CostDataError, match=r"No cash_flow_timeline\.csv"):
            read_results(str(tmp_path))

    @pytest.mark.parametrize(
        "tampered_key, mutator",
        [
            ("total_npv_in_euro", lambda _: 999999.0),
            ("npv_by_category", lambda value: {**value, "INVESTMENT": 1.0}),
            ("annual_cost_series_nominal_in_euro", lambda value: [999.0, *value[1:]]),
            ("heat_cost_subjects", lambda _: ["TamperedSubject"]),
            ("component_breakdowns", lambda value: {**value, "HeatPump": {**value["HeatPump"], "total_npv_in_euro": 1.0}}),
            ("component_breakdowns", lambda value: {**value, "HeatPump": {**value["HeatPump"], "asset_class": ComponentType.GAS_HEATER.value}}),
            ("component_breakdowns", lambda value: {**value, "HeatPump": {**value["HeatPump"], "kpi_tag": KpiTagEnumClass.GENERAL.value}}),
        ],
        ids=["figure", "by key", "by year", "names", "nested figure", "asset class", "kpi tag"],
    )
    def test_inconsistent_stored_aggregate_is_refused_by_name(
        self, tmp_path: Path, tampered_key: str, mutator: Any
    ) -> None:
        """Hand-editing a stored aggregate in ``lifecycle_costs.json`` is caught against the timeline and the context."""
        result = _sample_result()
        _write(result, tmp_path)
        _edit_json(tmp_path, lambda raw: raw[result.perspective_id].update({tampered_key: mutator(raw[result.perspective_id][tampered_key])}))

        with pytest.raises(CostDataError) as exc_info:
            read_results(str(tmp_path))
        message = str(exc_info.value)
        assert result.perspective_id in message
        assert tampered_key in message
        assert "do not belong together" in message

    def test_a_missing_figure_is_refused_by_name(self) -> None:
        """Every version 1 file has all of them, so a file without one is damaged. The last one shows that none is left out."""
        result = _sample_result()
        raw = result.to_json()
        key = LifecycleCostResult.DERIVED_AGGREGATE_KEYS[-1]
        del raw[key]
        with pytest.raises(CostDataError, match=f"'{key}' is missing"):
            result_from_json(raw, result.timeline)

    def test_the_monthly_equivalent_is_stored_as_a_twelfth_of_the_annual_cost(self) -> None:
        """Also read back. Twelve is a literal on purpose: comparing with the constant the result divides by would pass whatever it said."""
        result = _sample_result()
        raw = result.to_json()
        monthly, annual = (UncertainValue.from_json(raw[key]) for key in ("monthly_equivalent_cost_in_euro", "equivalent_annual_cost_in_euro"))
        for slot in (Slot.LOW, Slot.BEST_ESTIMATE, Slot.HIGH):
            assert monthly.slot(slot) == pytest.approx(annual.slot(slot) / 12.0)
        assert result_from_json(raw, result.timeline).monthly_equivalent_cost_in_euro == monthly
        with pytest.raises(CostDataError, match="monthly_equivalent_cost_in_euro"):
            result_from_json({**raw, "monthly_equivalent_cost_in_euro": raw["equivalent_annual_cost_in_euro"]}, result.timeline)

    @pytest.mark.parametrize("key", ["annual_heat_demand_in_kwh", "heat_subjects", "subject_metadata", "parameters", "sunk_cost_written_off_in_euro"])
    def test_a_file_without_a_part_of_the_context_is_refused(self, tmp_path: Path, key: str, capsys: pytest.CaptureFixture[str]) -> None:
        """The reader names the key, and the command line ends with its message instead of a traceback."""
        result = _sample_result()
        _write(result, tmp_path)
        _edit_json(tmp_path, lambda raw: raw[result.perspective_id].pop(key))
        with pytest.raises(CostDataError, match=f"perspective 'greenfield_gross': '{key}' is missing"):
            read_results(str(tmp_path))
        assert main(["report", str(tmp_path)]) == 2
        assert key in capsys.readouterr().err

    @pytest.mark.parametrize("entry", [None, [], {}])
    def test_a_perspective_that_is_no_stored_result_is_refused(self, tmp_path: Path, entry: Any) -> None:
        """Both readers refuse it, the one of the parameters too."""
        result = _sample_result()
        _write(result, tmp_path)
        _edit_json(tmp_path, lambda raw: raw.update({result.perspective_id: entry}))
        for read in (read_results, read_stored_parameters):
            with pytest.raises(CostDataError):
                read(str(tmp_path))

    @pytest.mark.parametrize("document", [None, []])
    def test_a_document_that_is_no_object_has_no_version(self, document: Any) -> None:
        """It is refused like a file of an older HiSim."""
        with pytest.raises(CostDataError, match="costs.json: schema_version is None, this HiSim reads 1"):
            require_schema_version(document, expected=1, source="costs.json")

    def test_a_direct_call_without_cash_flows_is_refused(self) -> None:
        """A perspective whose KPIs name a payer has cash flows, so one without any is not taken for an empty one."""
        result = _sample_result()
        raw = EvaluationMatrix(results={result.perspective_id: result}).to_json()
        refusal = r"cash_flow_timeline\.csv has no cash flows of the perspective 'greenfield_gross'"
        with pytest.raises(CostDataError, match=refusal):
            result_from_json(raw[result.perspective_id], None)
        no_timelines: Tuple[Optional[Dict[str, CashFlowTimeline]], ...] = (None, {})
        for timelines in no_timelines:
            with pytest.raises(CostDataError, match=refusal):
                matrix_from_json(raw, timelines)

    def test_cash_flows_of_a_perspective_the_json_lacks_are_refused(self) -> None:
        """The two files are then of different evaluations, including rows named `schema_version`."""
        result = _sample_result()
        raw = EvaluationMatrix(results={result.perspective_id: result}).to_json()
        for bogus in ("other", EvaluationMatrix.SCHEMA_VERSION_KEY):
            with pytest.raises(CostDataError, match=f"'{bogus}', a perspective that lifecycle_costs.json does not have"):
                matrix_from_json(raw, {result.perspective_id: result.timeline, bogus: result.timeline})

    def test_outer_perspective_key_must_match_inner_perspective_field(self) -> None:
        """A stored perspective whose outer key disagrees with its `perspective` field is refused."""
        result = _sample_result()
        raw = EvaluationMatrix(results={result.perspective_id: result}).to_json()
        raw[result.perspective_id]["perspective"] = "other"
        with pytest.raises(CostDataError, match="perspective field is 'other', expected 'greenfield_gross'"):
            matrix_from_json(raw, {result.perspective_id: result.timeline})

    def test_no_perspective_takes_the_key_of_the_version(self) -> None:
        """Its result would stand in the file in place of the version, and nobody could read the file."""
        valid = Perspective(id="greenfield_gross", installation_context=InstallationContext.GREENFIELD)
        with pytest.raises(dataclasses.FrozenInstanceError):
            valid.id = EvaluationMatrix.SCHEMA_VERSION_KEY  # type: ignore[misc]  # intentional frozen dataclass check
        with pytest.raises(ValueError, match="'schema_version'"):
            Perspective(id=EvaluationMatrix.SCHEMA_VERSION_KEY, installation_context=InstallationContext.GREENFIELD)
        with pytest.raises(ValueError, match="'schema_version'"):
            Perspective.from_json({"id": "schema_version", "context": "GREENFIELD"})
        with pytest.raises(ValueError, match="'schema_version'"):
            LifecycleCostResult(
                perspective_id=EvaluationMatrix.SCHEMA_VERSION_KEY,
                parameters=EconomicParameters(),
                timeline=CashFlowTimeline(),
                lifecycle_co2_result=LifecycleCo2Result(),
            )
        with pytest.raises(ValueError, match="'schema_version'"):
            EvaluationMatrix(results={EvaluationMatrix.SCHEMA_VERSION_KEY: _plain_result(CashFlowTimeline())})
        matrix = EvaluationMatrix()
        matrix.results[EvaluationMatrix.SCHEMA_VERSION_KEY] = _plain_result(CashFlowTimeline())
        with pytest.raises(ValueError, match="'schema_version'"):
            matrix.to_json()

    def test_malformed_json_and_csv_damage_end_as_cost_data_error(self, tmp_path: Path) -> None:
        """Truncated JSON, non-UTF-8 CSV, oversized CSV field, and huge ints become CostDataError."""
        _write(_sample_result(), tmp_path)
        (tmp_path / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).write_text('{"schema_version": 1, ', encoding="utf-8")
        for read in (read_results, read_stored_parameters):
            with pytest.raises(CostDataError, match="lifecycle_costs.json is damaged"):
                read(str(tmp_path))

        # Staged CLI records malformed stage lifecycle_costs.json in problems.json instead of escaping.
        stage = tmp_path / "stage"
        stage.mkdir()
        write_inputs(_sample_inputs(), str(stage))
        StageReports.write(stage)
        (stage / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME).write_text('{"schema_version": 1, ', encoding="utf-8")
        assert main(["staged", "--stage", f"{stage}:0:today", "--out", str(tmp_path / "plan" / "economics_result.json")]) == 2
        problems = json.loads((tmp_path / "plan" / "problems.json").read_text(encoding="utf-8"))["problems"]
        assert len(problems) == 1 and "is damaged" in problems[0]["message"]

        # Non-UTF-8 CSV bytes and oversized CSV fields become CostDataError naming the CSV.
        _write(_sample_result(), tmp_path)
        (tmp_path / ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME).write_bytes(b"\xff\xfe\x00")
        with pytest.raises(CostDataError, match="cash_flow_timeline.csv.*is damaged"):
            read_results(str(tmp_path))

        _write(_sample_result(), tmp_path)
        _edit_rows(tmp_path, lambda rows: rows[2].__setitem__(rows[0].index("subject"), "x" * (csv.field_size_limit() + 10)))
        with pytest.raises(CostDataError, match="cash_flow_timeline.csv.*is damaged"):
            read_results(str(tmp_path))

        # Huge integer in a stored KPI does not raise raw OverflowError.
        _write(_sample_result(), tmp_path)
        _edit_json(tmp_path, lambda raw: raw["greenfield_gross"]["total_npv_in_euro"].update({"best_estimate": 10**400}))
        with pytest.raises(CostDataError, match="total_npv_in_euro"):
            read_results(str(tmp_path))

    @pytest.mark.parametrize(
        "mutator, expected_key",
        [
            (lambda entry: entry.update({"parameters": []}), "parameters"),
            (lambda entry: entry.update({"annual_heat_demand_in_kwh": True}), "annual_heat_demand_in_kwh"),
            (lambda entry: entry.update({"annual_heat_demand_in_kwh": "12000.0"}), "annual_heat_demand_in_kwh"),
            (lambda entry: entry.update({"assumptions": 5}), "assumptions"),
            (lambda entry: entry.update({"lifecycle_co2": 7}), "lifecycle_co2"),
            (lambda entry: entry["lifecycle_co2"].update({"embodied_co2_in_kg": "bad"}), "embodied_co2_in_kg"),
            (lambda entry: entry["lifecycle_co2"].update({"operational_co2_by_year_in_kg": "abc"}), "operational_co2_by_year_in_kg"),
            (lambda entry: entry["reference_areas"].update({"living_area_in_m2": "big"}), "living_area_in_m2"),
            (lambda entry: entry["annual_energy_quantities_by_carrier"]["ELECTRICITY"].update({"bought_in_kwh": "many"}), "bought_in_kwh"),
            (lambda entry: entry.update({"simulated_period_fraction": "1.0"}), "simulated_period_fraction"),
            (lambda entry: entry.pop("scope_payer"), "scope_payer"),
            (lambda entry: entry.pop("simulated_period_fraction"), "simulated_period_fraction"),
        ],
    )
    def test_wrong_typed_or_missing_context_field_names_its_key(
        self, tmp_path: Path, mutator: Callable[[Dict[str, Any]], Any], expected_key: str
    ) -> None:
        """Wrong JSON types and missing required context keys end as CostDataError naming the key."""
        result = _sample_result()
        _write(result, tmp_path)
        _edit_json(tmp_path, lambda raw: mutator(raw[result.perspective_id]))
        with pytest.raises(CostDataError, match=expected_key):
            read_results(str(tmp_path))

    def test_parameters_array_is_refused_by_read_stored_parameters(self, tmp_path: Path) -> None:
        """`parameters: []` is refused instead of silently turning into defaults."""
        result = _sample_result()
        _write(result, tmp_path)
        _edit_json(tmp_path, lambda raw: raw[result.perspective_id].update({"parameters": []}))
        with pytest.raises(CostDataError, match="parameters"):
            read_stored_parameters(str(tmp_path))

    def test_a_difference_in_the_last_digit_is_accepted(self) -> None:
        """Another machine's power function may round differently; that is no other result."""
        result = _sample_result()
        raw = result.to_json()
        raw["total_npv_in_euro"] = {slot: math.nextafter(value, math.inf) for slot, value in raw["total_npv_in_euro"].items()}
        assert raw["total_npv_in_euro"] != result.to_json()["total_npv_in_euro"]
        assert result_from_json(raw, result.timeline).total_npv_in_euro == result.total_npv_in_euro

    def test_tampered_timeline_csv_is_refused_as_inconsistent(self, tmp_path: Path) -> None:
        """Dropping a row or tampering a row's discounted amount in ``cash_flow_timeline.csv`` is refused."""
        result = _sample_result()
        _write(result, tmp_path)

        csv_path = tmp_path / ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME
        lines = csv_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) > 2
        csv_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")

        with pytest.raises(CostDataError, match="do not belong together"):
            read_results(str(tmp_path))

        _write(result, tmp_path)
        _edit_rows(
            tmp_path,
            lambda rows: [
                rows[1].__setitem__(rows[0].index(col), "999999.0")
                for col in ("discounted_min", "discounted_best_estimate", "discounted_max")
            ],
        )
        with pytest.raises(CostDataError, match="line 2 does not match"):
            read_results(str(tmp_path))

    @pytest.mark.parametrize("column", ["heat_cost_share", "subject_kind"])
    def test_a_timeline_csv_without_a_column_is_refused(self, tmp_path: Path, column: str) -> None:
        """Also for a run without heat costs, whose stored figures would agree with a table that states no shares."""
        inputs = dataclasses.replace(_sample_inputs(), port_energies=None)
        perspective = Perspective(id="heatless", installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.none())
        result = EconomicEvaluator(CostDatabase(), EconomicParameters(country="DE", price_basis_year=2026)).evaluate(inputs, perspective)
        assert result.heat_cost_npv_in_euro is None
        _write(result, tmp_path)

        def drop(rows: List[List[str]]) -> None:
            index = rows[0].index(column)
            for row in rows:
                del row[index]

        _edit_rows(tmp_path, drop)
        with pytest.raises(CostDataError, match=f"cash_flow_timeline.csv has no column {column}"):
            read_results(str(tmp_path))

    @pytest.mark.parametrize(
        "cells, reason",
        [
            ({"heat_cost_share": "2.0"}, "a share lies between 0 and 1"),
            ({"nominal_max": "much"}, "could not convert"),
            ({"discounted_best_estimate": "garbage"}, "could not convert"),
            ({"entry_id": "-1"}, "entry_id"),
            ({"category": "GIFTS"}, "GIFTS"),
            ({}, "another number of cells"),
        ],
        ids=["share of 2", "no number", "bad discounted", "negative entry_id", "no category", "missing cell"],
    )
    def test_a_damaged_row_is_refused_with_its_line(self, tmp_path: Path, cells: Dict[str, str], reason: str) -> None:
        """The refusal names the line of the table, which a reader can look up."""
        _write(_sample_result(), tmp_path)

        def damage(rows: List[List[str]]) -> None:
            for column, text in cells.items():
                rows[2][rows[0].index(column)] = text
            if not cells:
                rows[2].pop()

        _edit_rows(tmp_path, damage)
        with pytest.raises(CostDataError, match=f"cash_flow_timeline.csv, line 3 is damaged .*{reason}"):
            read_results(str(tmp_path))

    def test_a_share_on_some_rows_only_is_refused(self, tmp_path: Path) -> None:
        """An empty cell in one row would otherwise count that cash flow as no heat cost."""
        _write(_sample_result(), tmp_path)
        _edit_rows(tmp_path, lambda rows: rows[2].__setitem__(rows[0].index("heat_cost_share"), ""))
        with pytest.raises(CostDataError, match="Only some cash flows"):
            read_results(str(tmp_path))

    def test_a_damaged_ledger_is_refused(self, tmp_path: Path) -> None:
        """The provenance is optional, but one that is there has to be readable."""
        _write(_sample_result(), tmp_path)
        (tmp_path / "cost_provenance.json").write_text(json.dumps({"greenfield_gross": 7}), encoding="utf-8")
        with pytest.raises(CostDataError, match="cost_provenance.json is damaged"):
            read_results(str(tmp_path))

    def test_the_heat_costs_and_the_annual_heat_are_stored_where_they_belong(self) -> None:
        """The share of each cash flow stands in the CSV; the JSON has the annual heat, once, and the heat subjects."""
        raw = _sample_result().to_json()
        assert raw["annual_heat_demand_in_kwh"] == 12000.0
        assert "annual_heat_demand_in_kwh" not in raw["assumptions"]
        assert raw["heat_subjects"] == ["HeatPump"]
        assert "heat_cost_basis" not in raw


class TestFirstDifference:
    """`StoredFigures.first_difference` compares two JSON values and names the place where they differ."""

    @pytest.mark.parametrize(
        "stored, calculated",
        [(1.0, 1.0), (1, 1.0), (True, True), (1.0e6, 1.0e6 + 1e-6), (0.0, 1e-9), ([1.0, {"b": 2.0}], [1.0, {"b": 2.0}])],
    )
    def test_equal_values_and_rounding_are_no_difference(self, stored: Any, calculated: Any) -> None:
        """Numbers agree within rounding, everything else has to be equal."""
        assert StoredFigures.first_difference(stored, calculated, "npv") is None

    @pytest.mark.parametrize(
        "stored, calculated, place",
        [
            (1000.0, 1000.01, "npv: stored 1000.0, calculated 1000.01"),
            (10**400, 1.0, "npv: stored "),
            (None, 1.0, "npv: stored None, calculated 1.0"),
            (True, 1.0, "npv: stored True, calculated 1.0"),
            (math.nan, 1.0, "npv: stored nan, calculated 1.0"),
            ({"a": {"b": 1.0}}, {"a": {"b": 2.0}}, "npv.a.b: "),
            ({"a": 1.0}, {"b": 1.0}, "npv: "),
            ([1.0, 2.0], [1.0, 3.0], "npv[1]: "),
            ([1.0], [1.0, 0.0], "npv: "),
            (1.0, {"min": 0.0, "best_estimate": 1.0, "max": 2.0}, "npv: "),
        ],
    )
    def test_the_first_difference_is_named_with_its_place(self, stored: Any, calculated: Any, place: str) -> None:
        """A changed number, a missing key, a shorter list and an exact figure in place of a band are all found."""
        assert (StoredFigures.first_difference(stored, calculated, "npv") or "").startswith(place)


class TestPureAggregationHelpers:
    """Direct unit tests for the new pure helpers supporting derived aggregates."""

    def test_subject_metadata_from_facts_map_extracts_asset_class_and_kpi_tag(self) -> None:
        """Maps each subject to its `ComponentType` and `KpiTagEnumClass` without retaining sizing data."""
        facts = {
            "HeatPump": ComponentCostFacts(
                asset_class=ComponentType.HEAT_PUMP,
                size=10.0,
                size_unit=Units.KILOWATT,
                kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING,
            ),
            "Boiler": ComponentCostFacts(
                asset_class=ComponentType.GAS_HEATER,
                size=15.0,
                size_unit=Units.KILOWATT,
                kpi_tag=None,
            ),
        }
        assert SubjectMetadata.from_facts_map(facts) == {
            "HeatPump": SubjectMetadata(asset_class=ComponentType.HEAT_PUMP, kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING),
            "Boiler": SubjectMetadata(asset_class=ComponentType.GAS_HEATER, kpi_tag=None),
        }

    def test_the_levelized_cost_of_heat_is_the_annualized_heat_costs_per_kwh(self) -> None:
        """10,000 EUR x 0.1 per year / 10,000 kWh per year = 0.1 EUR/kWh; without heat costs or heat there is no figure."""
        params = EconomicParameters(observation_period_in_years=10, interest_rate=0.0)
        timeline = CashFlowTimeline(entries=[_cost(10000.0, heat_cost_share=1.0)])
        result = LifecycleCostResult(
            perspective_id="plain",
            parameters=params,
            timeline=timeline,
            lifecycle_co2_result=LifecycleCo2Result(),
            annual_heat_demand_in_kwh=10000.0,
            heat_subjects=frozenset({"HeatPump"}),
        )
        figure = result.levelized_cost_of_heat_in_euro_per_kwh
        assert figure is not None and (figure.minimum, figure.best_estimate, figure.maximum) == pytest.approx((0.1, 0.1, 0.1))
        assert dataclasses.replace(result, annual_heat_demand_in_kwh=0.0).levelized_cost_of_heat_in_euro_per_kwh is None
        assert dataclasses.replace(result, annual_heat_demand_in_kwh=None).levelized_cost_of_heat_in_euro_per_kwh is None
        assert _plain_result(CashFlowTimeline(), annual_heat_demand_in_kwh=10000.0).levelized_cost_of_heat_in_euro_per_kwh is None

    def test_build_breakdowns_preserves_subject_order_metadata_and_co2(self) -> None:
        """Pivots timeline entries per subject with kind, monetary pivots, metadata and CO2 in first-appearance order."""
        timeline = CashFlowTimeline()
        timeline.extend(
            [
                CashFlowEntry(
                    year=0, amount_in_euro=UncertainValue.exact(10000.0),
                    category=CostCategory.INVESTMENT, subject="HeatPump", subject_kind=SubjectKind.COMPONENT,
                ),
                CashFlowEntry(
                    year=1, amount_in_euro=UncertainValue.exact(1200.0),
                    category=CostCategory.ENERGY_WORKING, subject="ELECTRICITY", subject_kind=SubjectKind.CARRIER,
                ),
            ]
        )
        metadata = {"HeatPump": SubjectMetadata(asset_class=ComponentType.HEAT_PUMP, kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING)}
        co2 = LifecycleCo2Result(
            embodied_by_subject_in_kg={"HeatPump": 500.0},
            operational_co2_by_carrier_in_kg={"ELECTRICITY": 800.0},
        )
        breakdowns = aggregation.build_breakdowns(timeline, metadata, co2, interest=0.0, annuity=0.1, horizon=2)
        assert list(breakdowns) == ["HeatPump", "ELECTRICITY"]
        hp = breakdowns["HeatPump"]
        assert hp.subject_kind is SubjectKind.COMPONENT
        assert hp.asset_class is ComponentType.HEAT_PUMP
        assert hp.kpi_tag is KpiTagEnumClass.HEATPUMP_SPACE_HEATING
        assert hp.total_npv_in_euro == UncertainValue.exact(10000.0)
        assert hp.equivalent_annual_cost_in_euro == UncertainValue.exact(1000.0)
        assert hp.investment_gross_in_euro == UncertainValue.exact(10000.0)
        assert hp.subsidies_nominal_in_euro == UncertainValue.exact(0.0)
        assert hp.subsidies_npv_in_euro == UncertainValue.exact(0.0)
        assert hp.npv_by_category == {CostCategory.INVESTMENT: UncertainValue.exact(10000.0)}
        assert hp.annual_cost_series_nominal_in_euro == [UncertainValue.exact(10000.0), UncertainValue.exact(0.0), UncertainValue.exact(0.0)]
        assert hp.lifecycle_co2_in_kg == 500.0

        el = breakdowns["ELECTRICITY"]
        assert el.subject_kind is SubjectKind.CARRIER
        assert el.asset_class is None
        assert el.total_npv_in_euro == UncertainValue.exact(1200.0)
        assert el.equivalent_annual_cost_in_euro == UncertainValue.exact(120.0)
        assert el.npv_by_category == {CostCategory.ENERGY_WORKING: UncertainValue.exact(1200.0)}
        assert el.annual_cost_series_nominal_in_euro == [UncertainValue.exact(0.0), UncertainValue.exact(1200.0), UncertainValue.exact(0.0)]
        assert el.lifecycle_co2_in_kg == 800.0

    def test_stored_validation_helpers(self, tmp_path: Path) -> None:
        """Direct unit tests for the stored JSON/CSV validation helpers."""
        assert require_mapping({"a": 1}, "k") == {"a": 1}
        with pytest.raises(ValueError, match="k must be an object"):
            require_mapping([], "k")
        assert require_number(3, "n") == 3.0
        for bad in (True, 10**400):
            with pytest.raises(ValueError, match="n must be a finite number"):
                require_number(bad, "n")
        with pytest.raises(CostDataError, match="annual heat demand"):
            dataclasses.replace(_sample_result(), annual_heat_demand_in_kwh=10**400)
        raw_bad_sunk = _sample_result().to_json()
        raw_bad_sunk["sunk_cost_written_off_in_euro"] = "bad"
        with pytest.raises(CostDataError, match="sunk_cost_written_off_in_euro"):
            result_from_json(raw_bad_sunk, _sample_result().timeline)
        assert require_number_map({"a": 2}, "m") == {"a": 2.0}
        assert require_int_list([1, 2], "ids") == [1, 2]
        with pytest.raises(ValueError, match="ids must be a list of integers"):
            require_int_list([True], "ids")
        bad_json = tmp_path / "bad.json"
        bad_json.write_text("{", encoding="utf-8")
        with pytest.raises(CostDataError, match="bad.json is damaged"):
            read_json_checked(str(bad_json))
        unreadable_dir = tmp_path / "as_dir.json"
        unreadable_dir.mkdir()
        with pytest.raises(CostDataError, match="as_dir.json is damaged"):
            read_json_checked(str(unreadable_dir))
        with pytest.raises(CostDataError, match="src is damaged"):
            with refusing_damage("src"):
                raise OverflowError("too big")
        co2 = parse_lifecycle_co2(
            ResultRecordCodecs.LIFECYCLE_CO2.as_json(
                LifecycleCo2Result(embodied_co2_in_kg=10.0, operational_co2_by_year_in_kg=[0.0, 5.0], total_co2_in_kg=15.0)
            )
        )
        assert co2.total_co2_in_kg == 15.0
        row = {
            "perspective": "p", "entry_id": "0", "year": "1", "category": CostCategory.ENERGY_WORKING.value,
            "subject": "ELECTRICITY", "payer": Actor.SYSTEM.value, "subsidy_scheme_id": "",
            "nominal_min": "100.0", "nominal_best_estimate": "100.0", "nominal_max": "100.0",
            "discounted_min": "100.0", "discounted_best_estimate": "100.0", "discounted_max": "100.0",
            "provenance_ids": "1", "subject_kind": SubjectKind.CARRIER.value, "heat_cost_share": "0.5",
        }
        entry, disc = entry_from_csv_row(row)
        assert entry.year == 1 and disc == UncertainValue.exact(100.0)
        verify_discounted_rows([entry], [(2, disc)], 0.0, "t.csv", "j.json", StoredFigures.first_difference)
        # 1e-13 slot rounding around an exact band must not fail as a dict-vs-float mismatch.
        near_exact = UncertainValue(best_estimate=100.0, minimum=100.0 - 1e-13, maximum=100.0 + 1e-13)
        verify_discounted_rows([entry], [(2, near_exact)], 0.0, "t.csv", "j.json", StoredFigures.first_difference)
        with pytest.raises(CostDataError, match="line 2 does not match.*discounted_min"):
            verify_discounted_rows([entry], [(2, UncertainValue.exact(99.0))], 0.0, "t.csv", "j.json", StoredFigures.first_difference)
