"""Tests for plausibility_ranges.yaml rules, §7.1 metrics and range evaluation (hisim-sankey-mpl-plausibility-table-b4d9)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.postprocessing.energy_balance.figure.graph import GraphBuilder
from hisim.postprocessing.energy_balance.figure.metrics import Metrics, PlausibilityTable
from tests.sankey_test_systems import SankeySystems


@pytest.mark.base
def test_shipped_plausibility_table_satisfies_every_spec_rule() -> None:
    """The committed plausibility_ranges.yaml passes every §7.3 rule and ships with no agent-written checked block."""
    table = PlausibilityTable.load()
    assert table.version
    assert len(table.ranges) >= 10
    for entry in table.ranges:
        assert entry.metric in Metrics.METRIC_UNITS
        assert entry.unit == Metrics.METRIC_UNITS[entry.metric]
        assert entry.low < entry.high
        if entry.reference is not None:
            assert entry.low <= entry.reference <= entry.high
        # D9 / D21: shipped initial table marks all entries as estimates until a human checks sources.
        assert entry.estimate is True
        assert entry.checked is None
        assert "estimate, unsourced" in entry.formatted_source()


@pytest.mark.base
def test_plausibility_table_refuses_every_rule_violation() -> None:
    """Every validation rule of §7.3 refuses malformed entries with a ValueError."""
    valid_entry = {
        "id": "hp_spf",
        "metric": "seasonal_performance_factor",
        "applies_to": {"role": "generator", "consumes": ["electricity", "ambient_heat"]},
        "low": 2.6,
        "high": 4.9,
        "reference": 3.4,
        "unit": "-",
        "basis": "draft range",
        "estimate": True,
    }
    base_doc = {"schema": PlausibilityTable.SCHEMA, "version": "2026-12-25", "ranges": [valid_entry]}
    assert len(PlausibilityTable.from_mapping(base_doc).ranges) == 1

    # Wrong schema
    with pytest.raises(ValueError, match="schema"):
        PlausibilityTable.from_mapping({**base_doc, "schema": "wrong/1"})
    # Unknown metric
    with pytest.raises(ValueError, match="unknown metric"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [{**valid_entry, "metric": "nonexistent"}]})
    # Forbidden class key in applies_to
    with pytest.raises(ValueError, match="forbidden keys"):
        PlausibilityTable.from_mapping(
            {**base_doc, "ranges": [{**valid_entry, "applies_to": {"role": "generator", "class": "HeatPump"}}]}
        )
    # low >= high
    with pytest.raises(ValueError, match="low < high"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [{**valid_entry, "low": 5.0, "high": 4.0}]})
    # reference outside [low, high]
    with pytest.raises(ValueError, match="reference"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [{**valid_entry, "reference": 5.5}]})
    # Unit mismatch
    with pytest.raises(ValueError, match="unit"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [{**valid_entry, "unit": "%"}]})
    # Neither checked nor estimate
    with pytest.raises(ValueError, match="either checked"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [{**valid_entry, "estimate": False}]})
    # Both checked and estimate
    checked_block = {"by": "Noah", "on": "2026-12-25", "against": "original table"}
    with pytest.raises(ValueError, match="either checked"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [{**valid_entry, "estimate": True, "checked": checked_block}]})
    # Checked without source
    with pytest.raises(ValueError, match="requires a complete source"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [{**valid_entry, "estimate": False, "checked": checked_block}]})
    # Overlapping entries for the same metric and role
    with pytest.raises(ValueError, match="both apply"):
        PlausibilityTable.from_mapping({**base_doc, "ranges": [valid_entry, {**valid_entry, "id": "hp_spf_2"}]})


@pytest.mark.base
def test_checked_entry_formats_bibliographic_source() -> None:
    """A properly checked entry with source formats its bibliographic citation instead of 'estimate, unsourced'."""
    doc = {
        "schema": PlausibilityTable.SCHEMA,
        "version": "2026-12-25",
        "ranges": [
            {
                "id": "hp_spf",
                "metric": "seasonal_performance_factor",
                "applies_to": {"role": "generator", "consumes": ["electricity", "ambient_heat"]},
                "low": 2.6,
                "high": 4.9,
                "unit": "-",
                "basis": "measured field range",
                "source": {"organisation": "Fraunhofer ISE", "title": "WP-QS", "year": 2025, "where": "Table 1"},
                "checked": {"by": "Owner", "on": "2026-12-25", "against": "Table 1"},
                "estimate": False,
            }
        ],
    }
    table = PlausibilityTable.from_mapping(doc)
    assert table.ranges[0].formatted_source() == "Fraunhofer ISE, WP-QS, 2025, Table 1"


@pytest.mark.base
def test_metrics_and_evaluation_on_synthetic_heat_pump_house() -> None:
    """Synthetic heat-pump house: full-year evaluates annual + ratio metrics; sub-year skips annual metrics."""
    table = PlausibilityTable.load()
    base = SankeySystems.heat_pump_house()
    # Build a full-year version with schema-7 state statistics that deliberately trigger warnings:
    # PV PR = 0.60 (below 0.75), Battery cycles = 400 (above 320), Building underheating = 75 K·h (above 50).
    kpis = [
        ("BUI1", KpiTagEnumClass.BUILDING, Metrics.FLOOR_AREA_KPI, "Building", 150.0, "m2"),
        ("BUI1", KpiTagEnumClass.BUILDING, Metrics.UNDERHEATING_DEGREE_HOURS_KPI, "Building", 75.0, "K*h"),
    ]
    from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder

    stats = {
        "states": {
            "PV": {"ElectricityOutput": {"role": "electric_output_power", "performance_ratio": 0.60}},
            "Battery": {"StateOfCharge": {"role": "state_of_charge", "equivalent_full_cycles": 400.0}},
            "Household": {"NumberOfResidents": {"role": "occupants", "mean_occupants": 2.1, "maximum_occupants": 3.0}},
        }
    }
    full_year_inputs = replace(base, run_hours=8760.0, seconds_per_timestep=900, kpis=KpiFinder(SankeySystems.kpi_document(kpis)), statistics=stats)
    graph = GraphBuilder.build(full_year_inputs)

    findings = Metrics.evaluate_graph(graph, full_year_inputs, table)
    by_metric = {(f.node_name, f.metric): f for f in findings}
    assert by_metric[("HeatPump", "seasonal_performance_factor")].status == "ok"
    assert by_metric[("PV", "pv_performance_ratio")].status == "below"
    assert by_metric[("Battery", "battery_round_trip_percent")].status == "ok"
    assert by_metric[("Battery", "equivalent_full_cycles_per_a")].status == "above"
    assert by_metric[("Building", "underheating_degree_hours")].status == "above"
    solar = SankeySystems.heat_pump_with_defrost_and_solar_thermal()
    tank = GraphBuilder.build(solar).node("DHWStorage")
    taps_kwh = -sum(f.value_kwh for f in tank.flows if f.label == "DHWStorage.Taps")
    assert taps_kwh > 0 and Metrics.hot_water_per_person(tank, replace(solar, statistics=stats)) == pytest.approx(taps_kwh / 3.0)
    assert Metrics.hot_water_per_person(tank, solar) is None

    # Sub-year (1 week = 168 h): ratios (SPF, PV PR, round trip) are still judged; annual metrics are skipped.
    week_inputs = replace(full_year_inputs, run_hours=168.0)
    week_findings = Metrics.evaluate_graph(graph, week_inputs, table)
    week_metrics = {f.metric for f in week_findings}
    assert "seasonal_performance_factor" in week_metrics
    assert "pv_performance_ratio" in week_metrics
    assert "battery_round_trip_percent" in week_metrics
    assert not week_metrics & Metrics.ANNUAL_METRICS
