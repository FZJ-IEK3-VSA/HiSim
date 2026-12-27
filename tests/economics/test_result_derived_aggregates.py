"""Tests for derived `LifecycleCostResult` aggregates, schema versioning and reload integrity.

Covers the invariants introduced by ``hisim-economics-engine-cyc.24.5``:
- `LifecycleCostResult` holds timeline + context and derives every aggregate as a cached property.
- `TimelineAggregation` is gone and one construction path backs evaluation, staging and reload.
- Stored results carry `schema_version`, require ``cash_flow_timeline.csv`` on reload, verify stored aggregates
  against values recomputed from the timeline, and round-trip every aggregate bit for bit.
"""

from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path
from typing import Any

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.contracts.port_energies import MeterEnergy, PeerKind, PortEnergies, PortEnergy
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators import aggregation
from hisim.economics.calculators.heat_cost import HeatCostBasis
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.exports import ExportFileNames, write_cash_flow_timeline, write_lifecycle_costs_json, write_provenance_ledger
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.results import EvaluationMatrix, LifecycleCo2Result, LifecycleCostResult, SubjectMetadata
from hisim.economics.serialization import matrix_from_json, read_results, read_stored_parameters, result_from_json
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.subsidies import SubsidyCatalog
from hisim.economics.timeline import Actor, CashFlowEntry, CashFlowTimeline, CostCategory, SubjectKind
from hisim.loadtypes import ComponentType, EnergyBalanceCarrier, EnergyRole, Units

pytestmark = pytest.mark.base

_AGGREGATE_ATTRS = (
    "total_npv_in_euro",
    "equivalent_annual_cost_in_euro",
    "monthly_equivalent_cost_in_euro",
    "npv_by_category",
    "npv_by_component",
    "npv_by_payer",
    "component_breakdowns",
    "annual_cost_series_nominal_in_euro",
    "monthly_cost_year1_in_euro",
    "heat_cost_npv_in_euro",
    "levelized_cost_of_heat_in_euro_per_kwh",
    "heat_cost_subjects",
    "heat_subjects",
)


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


def _sample_result() -> LifecycleCostResult:
    """Evaluate one perspective with known heat attribution, CO2 and energy flows."""
    parameters = EconomicParameters(country="DE", price_basis_year=2026, interest_rate=0.03, observation_period_in_years=20)
    perspective = Perspective(
        id="greenfield_gross",
        installation_context=InstallationContext.GREENFIELD,
        subsidy_mode=SubsidyMode.none(),
    )
    return EconomicEvaluator(CostDatabase(), parameters).evaluate(_sample_inputs(), perspective)


def _assert_aggregates_equal_bit_for_bit(left: LifecycleCostResult, right: LifecycleCostResult) -> None:
    """Assert every derived aggregate on `left` equals `right` with exact `==`, never approximate tolerance."""
    for attr in _AGGREGATE_ATTRS:
        assert getattr(left, attr) == getattr(right, attr), f"Aggregate {attr!r} differed"


class TestDerivedAggregatesAndOneConstructionPath:
    """Aggregates are cached properties derived via one construction path; `TimelineAggregation` is gone."""

    def test_timeline_aggregation_is_removed(self) -> None:
        """Catch any accidental re-introduction of `TimelineAggregation` or `aggregate_timeline`."""
        assert not hasattr(aggregation, "TimelineAggregation")
        assert not hasattr(aggregation, "aggregate_timeline")

    def test_result_is_frozen_and_replace_recomputes_aggregates(self) -> None:
        """A `LifecycleCostResult` refuses mutation, and `dataclasses.replace` drops any cached aggregate."""
        result = _sample_result()
        original_npv = result.total_npv_in_euro
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.perspective_id = "other"  # type: ignore[misc]  # intentional immutability check

        empty = dataclasses.replace(result, timeline=CashFlowTimeline())
        assert result.total_npv_in_euro == original_npv
        assert empty.total_npv_in_euro == UncertainValue.exact(0.0)
        assert not empty.npv_by_category
        assert not empty.component_breakdowns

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
        heat_basis = HeatCostBasis(
            annual_heat_demand_in_kwh=12345.6789,
            subject_weights_by_year=({"HeatPump": 1.0},) * 4,
            carrier_shares_by_year=({"ELECTRICITY": 2.0 / 3.0},) * 4,
            fallback_subject_weights={"HeatPump": 1.0},
        )
        original = LifecycleCostResult(
            perspective_id="precise",
            parameters=parameters,
            timeline=timeline,
            lifecycle_co2_result=LifecycleCo2Result(),
            scope_payer=Actor.SYSTEM,
            subject_metadata={"HeatPump": SubjectMetadata(asset_class=ComponentType.HEAT_PUMP, kpi_tag=KpiTagEnumClass.HEATPUMP_SPACE_HEATING)},
            heat_cost_basis=heat_basis,
        )
        matrix = EvaluationMatrix(results={"precise": original})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))

        reloaded = read_results(str(tmp_path))
        assert reloaded is not None
        _assert_aggregates_equal_bit_for_bit(original, reloaded.results["precise"])

    def test_empty_timeline_round_trips_cleanly(self, tmp_path: Path) -> None:
        """A perspective with zero cash flows writes a header-only CSV and reloads with zero aggregates."""
        original = LifecycleCostResult(
            perspective_id="empty",
            parameters=EconomicParameters(observation_period_in_years=5, interest_rate=0.03),
            timeline=CashFlowTimeline(),
            lifecycle_co2_result=LifecycleCo2Result(),
        )
        matrix = EvaluationMatrix(results={"empty": original})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))

        reloaded = read_results(str(tmp_path))
        assert reloaded is not None
        _assert_aggregates_equal_bit_for_bit(original, reloaded.results["empty"])


class TestSchemaVersionAndIntegrityRefusals:
    """Old/unknown schema versions, missing timelines and tampered aggregates are refused by name."""

    def test_missing_schema_version_is_refused_by_name(self, tmp_path: Path) -> None:
        """A pre-versioned ``lifecycle_costs.json`` is refused with the supported version and re-run remedy."""
        result = _sample_result()
        matrix = EvaluationMatrix(results={result.perspective_id: result})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))

        path = tmp_path / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME
        raw = json.loads(path.read_text(encoding="utf-8"))
        del raw[EvaluationMatrix.SCHEMA_VERSION_KEY]
        path.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(CostDataError, match="missing 'schema_version'.*schema_version 1.*Re-run"):
            read_results(str(tmp_path))
        with pytest.raises(CostDataError, match="missing 'schema_version'.*schema_version 1.*Re-run"):
            read_stored_parameters(str(tmp_path))
        with pytest.raises(CostDataError, match="missing 'schema_version'.*schema_version 1.*Re-run"):
            matrix_from_json(raw, {result.perspective_id: result.timeline})

        entry = result.to_json()
        del entry[LifecycleCostResult.SCHEMA_VERSION_KEY]
        with pytest.raises(CostDataError, match="missing 'schema_version'.*schema_version 1.*Re-run"):
            result_from_json(entry, result.timeline)

    @pytest.mark.parametrize("bad_version", [0, 2, 99, "1", True, None])
    def test_unsupported_schema_version_is_refused_by_name(self, tmp_path: Path, bad_version: Any) -> None:
        """Any `schema_version` other than the supported integer is refused naming both versions and re-run."""
        result = _sample_result()
        matrix = EvaluationMatrix(results={result.perspective_id: result})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))

        path = tmp_path / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw[EvaluationMatrix.SCHEMA_VERSION_KEY] = bad_version
        path.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(CostDataError) as exc_info:
            read_results(str(tmp_path))
        message = str(exc_info.value)
        assert repr(bad_version) in message
        assert f"schema_version {LifecycleCostResult.SCHEMA_VERSION}" in message
        assert "Re-run" in message

    def test_missing_cash_flow_timeline_csv_is_refused_by_name(self, tmp_path: Path) -> None:
        """A directory with ``lifecycle_costs.json`` but no ``cash_flow_timeline.csv`` is refused by file name."""
        result = _sample_result()
        matrix = EvaluationMatrix(results={result.perspective_id: result})
        write_lifecycle_costs_json(matrix, str(tmp_path))

        with pytest.raises(CostDataError, match=r"cash_flow_timeline\.csv.*Re-run"):
            read_results(str(tmp_path))
        with pytest.raises(CostDataError, match=r"cash_flow_timeline\.csv"):
            result_from_json(result.to_json(), timeline=None)
        with pytest.raises(CostDataError, match=r"cash_flow_timeline\.csv"):
            matrix_from_json(matrix.to_json(), timelines=None)

    @pytest.mark.parametrize(
        "tampered_key, mutator",
        [
            ("total_npv_in_euro", lambda _: 999999.0),
            ("equivalent_annual_cost_in_euro", lambda _: 12345.0),
            ("monthly_equivalent_cost_in_euro", lambda _: 999.0),
            ("npv_by_category", lambda value: {**value, "INVESTMENT": 1.0}),
            ("npv_by_component", lambda value: {**value, "HeatPump": 1.0}),
            ("npv_by_payer", lambda value: {**value, "SYSTEM": 1.0}),
            ("annual_cost_series_nominal_in_euro", lambda value: [999.0, *value[1:]]),
            ("monthly_cost_year1_in_euro", lambda _: 1.0),
            ("heat_cost_npv_in_euro", lambda _: 1.0),
            ("levelized_cost_of_heat_in_euro_per_kwh", lambda _: 9.99),
            ("heat_cost_subjects", lambda _: ["TamperedSubject"]),
            ("heat_subjects", lambda _: ["TamperedSubject"]),
            (
                "component_breakdowns",
                lambda value: {**value, "HeatPump": {**value["HeatPump"], "total_npv_in_euro": 1.0}},
            ),
        ],
    )
    def test_inconsistent_stored_aggregate_is_refused_by_name(
        self, tmp_path: Path, tampered_key: str, mutator: Any
    ) -> None:
        """Hand-editing any stored aggregate in ``lifecycle_costs.json`` is caught against the timeline."""
        result = _sample_result()
        matrix = EvaluationMatrix(results={result.perspective_id: result})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))

        path = tmp_path / ExportFileNames.LIFECYCLE_COSTS_FILE_NAME
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw[result.perspective_id][tampered_key] = mutator(raw[result.perspective_id][tampered_key])
        path.write_text(json.dumps(raw), encoding="utf-8")

        with pytest.raises(CostDataError) as exc_info:
            read_results(str(tmp_path))
        message = str(exc_info.value)
        assert result.perspective_id in message
        assert tampered_key in message
        assert "inconsistent" in message

    def test_tampered_timeline_csv_is_refused_as_inconsistent(self, tmp_path: Path) -> None:
        """Dropping a row from ``cash_flow_timeline.csv`` causes recomputed aggregates to disagree and fail."""
        result = _sample_result()
        matrix = EvaluationMatrix(results={result.perspective_id: result})
        write_lifecycle_costs_json(matrix, str(tmp_path))
        write_cash_flow_timeline(matrix, str(tmp_path))

        csv_path = tmp_path / ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME
        lines = csv_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) > 2
        csv_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")

        with pytest.raises(CostDataError, match="inconsistent"):
            read_results(str(tmp_path))


class TestPureAggregationHelpers:
    """Direct unit tests for the new pure helpers supporting derived aggregates."""

    def test_heat_cost_basis_round_trips_through_json(self) -> None:
        """Known multi-year, unknown and None heat-cost bases serialize and parse back identically."""
        known = HeatCostBasis(
            annual_heat_demand_in_kwh=14500.5,
            subject_weights_by_year=({"HeatPump": 1.0}, {"HeatPump": 0.75}),
            carrier_shares_by_year=({"ELECTRICITY": 0.6}, {"ELECTRICITY": 0.55}),
            fallback_subject_weights={"HeatPump": 0.75},
        )
        assert HeatCostBasis.from_json(json.loads(json.dumps(known.to_json()))) == known

        unknown = HeatCostBasis.unknown(annual_heat_demand_in_kwh=10000.0)
        assert not unknown.is_known
        assert HeatCostBasis.from_json(json.loads(json.dumps(unknown.to_json()))) == unknown
        assert HeatCostBasis.from_json(None) == HeatCostBasis.unknown()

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

    def test_derive_heat_cost_and_levelized_cost_of_heat_handle_known_and_unknown_cases(self) -> None:
        """Unknown attribution or zero/missing heat demand yields None; known inputs scale by annuity / demand."""
        timeline = CashFlowTimeline()
        timeline.extend(
            [
                CashFlowEntry(
                    year=0, amount_in_euro=UncertainValue.exact(10000.0),
                    category=CostCategory.INVESTMENT, subject="HeatPump", subject_kind=SubjectKind.COMPONENT,
                )
            ]
        )
        assert aggregation.derive_heat_cost(timeline, HeatCostBasis.unknown(10000.0), interest=0.0) is None
        known = HeatCostBasis(
            annual_heat_demand_in_kwh=10000.0,
            subject_weights_by_year=({"HeatPump": 1.0},),
            carrier_shares_by_year=({},),
            fallback_subject_weights={"HeatPump": 1.0},
        )
        derived = aggregation.derive_heat_cost(timeline, known, interest=0.0)
        assert derived is not None
        assert derived.heat_cost_npv_in_euro == UncertainValue.exact(10000.0)
        assert derived.counted_subjects == ("HeatPump",)
        assert aggregation.levelized_cost_of_heat(derived.heat_cost_npv_in_euro, 10000.0, annuity=0.1) == UncertainValue.exact(0.1)
        assert aggregation.levelized_cost_of_heat(derived.heat_cost_npv_in_euro, 0.0, annuity=0.1) is None
        assert aggregation.levelized_cost_of_heat(None, 10000.0, annuity=0.1) is None

    def test_build_breakdowns_preserves_subject_order_metadata_and_co2(self) -> None:
        """Pivots timeline entries per subject with metadata and CO2 masses in first-appearance order."""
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
        assert breakdowns["HeatPump"].asset_class is ComponentType.HEAT_PUMP
        assert breakdowns["HeatPump"].kpi_tag is KpiTagEnumClass.HEATPUMP_SPACE_HEATING
        assert breakdowns["HeatPump"].lifecycle_co2_in_kg == 500.0
        assert breakdowns["ELECTRICITY"].asset_class is None
        assert breakdowns["ELECTRICITY"].lifecycle_co2_in_kg == 800.0
