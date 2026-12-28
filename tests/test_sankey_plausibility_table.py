"""Tests of the plausibility ranges, of the metrics that have one and of their comparison (roadmap/sankey_matplotlib_layout_spec.md, §7)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Tuple

import pytest

from hisim.components.building.building import Building
from hisim.contracts.kpi_names import ComfortKpiNames
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.postprocessing.energy_balance.figure.graph import FlowKind, GraphBuilder, Role
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputError, SankeyInputs
from hisim.postprocessing.energy_balance.figure.metrics import Metrics, PlausibilityRange, PlausibilityTable
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from tests.sankey_test_systems import SankeySystems
from tests.test_sankey_figure_graph import make_node


class RangeFile:
    """A plausibility table of one valid entry, and that table with one thing changed."""

    ENTRY: ClassVar[Mapping[str, Any]] = {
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
    SOURCE: ClassVar[Mapping[str, Any]] = {"organisation": "Fraunhofer ISE", "title": "WP-QS", "year": 2025, "where": "Table 1"}
    CHECKED: ClassVar[Mapping[str, Any]] = {"by": "Owner", "on": "2026-12-25", "against": "Table 1"}

    @classmethod
    def of(cls, *entries: Mapping[str, Any], **document: Any) -> Dict[str, Any]:
        """Return the table of the valid entry with each given change as one entry, and with the document's own keys changed."""
        ranges = [{**cls.ENTRY, **entry} for entry in entries or ({},)]
        return {"schema": PlausibilityTable.SCHEMA, "version": "2026-12-25", "ranges": ranges, **document}

    @classmethod
    def range(cls, **entry: Any) -> PlausibilityRange:
        """Return the parsed entry with the given changes."""
        return PlausibilityTable.from_mapping(cls.of(entry)).ranges[0]


@pytest.mark.base
def test_the_shipped_table_loads_and_marks_what_nobody_has_checked() -> None:
    """The committed plausibility_ranges.yaml passes every rule, and each entry without a person's check says so in its source line."""
    table = PlausibilityTable.load()
    assert len(table.ranges) >= 10
    for entry in table.ranges:
        assert ("estimate, unsourced" in entry.formatted_source()) == (entry.checked is None)


@pytest.mark.base
@pytest.mark.parametrize(
    ("document", "message"),
    [
        (RangeFile.of(schema="wrong/1"), "schema"),
        (RangeFile.of(version=None), "version"),
        (RangeFile.of(version="soon"), "a date YYYY-MM-DD as 'version'"),
        (RangeFile.of(ranges=[]), "non-empty 'ranges'"),
        (RangeFile.of({"id": None}), "non-empty text 'id'"),
        (RangeFile.of({}, {"metric": "ambient_share_percent", "unit": "%"}), "duplicate id"),
        (RangeFile.of({"metric": "nonexistent"}), "unknown metric"),
        (RangeFile.of({"applies_to": {"consumes": ["electricity"]}}), "applies_to with a role"),
        (RangeFile.of({"applies_to": {"role": "generator", "class": "HeatPump"}}), "applies_to has unknown keys"),
        (RangeFile.of({"applies_to": {"role": "furnace"}}), "'hp_spf' names unknown role 'furnace'"),
        (RangeFile.of({"applies_to": {"role": "generator", "consumes": "electricity"}}), "a list of carriers"),
        (RangeFile.of({"applies_to": {"role": "generator", "consumes": ""}}), "a list of carriers"),
        (RangeFile.of({"applies_to": {"role": "generator", "consumes": ["steam"]}}), "unknown carrier"),
        (RangeFile.of({"refference": 3.4}), "unknown keys \\['refference'\\]"),
        (RangeFile.of({"low": None}), "finite number 'low'"),
        (RangeFile.of({"low": True}), "finite number 'low'"),
        (RangeFile.of({"high": float("inf")}), "finite number 'high'"),
        (RangeFile.of({"low": 5.0, "high": 4.0}), "low < high"),
        (RangeFile.of({"low": 4.9, "reference": None}), "low < high"),
        (RangeFile.of({"reference": 5.5}), "reference"),
        (RangeFile.of({"reference": 2.5}), "reference"),
        (RangeFile.of({"unit": "%"}), "unit"),
        (RangeFile.of({"basis": None}), "non-empty text 'basis'"),
        (RangeFile.of({"estimate": "yes"}), "estimate as a boolean"),
        (RangeFile.of({"estimate": False}), "either checked"),
        (RangeFile.of({"checked": RangeFile.CHECKED}), "either checked"),
        (RangeFile.of({"estimate": False, "checked": RangeFile.CHECKED}), "requires a complete source"),
        (RangeFile.of({"estimate": False, "checked": {**RangeFile.CHECKED, "on": "whenever"}}), "a date YYYY-MM-DD as 'on'"),
        (RangeFile.of({"estimate": False, "checked": {**RangeFile.CHECKED, "by": None}}), "non-empty text 'by'"),
        (RangeFile.of({"source": {**RangeFile.SOURCE, "year": None}}), "finite number 'year'"),
        (RangeFile.of({"source": {**RangeFile.SOURCE, "year": 2025.7}}), "whole number 'year'"),
        (RangeFile.of({"source": {**RangeFile.SOURCE, "where": " "}}), "non-empty text 'where'"),
        (RangeFile.of({"source": {**RangeFile.SOURCE, "url": "x"}}), "source has unknown keys"),
        (RangeFile.of({"estimate": False, "checked": {**RangeFile.CHECKED, "note": "x"}}), "checked block has unknown keys"),
        (RangeFile.of({}, {"id": "hp_spf_2"}), "both apply"),
    ],
)
def test_the_table_refuses_every_rule_violation(document: Dict[str, Any], message: str) -> None:
    """Each broken rule is a ValueError that names it; the unchanged table is accepted."""
    assert len(PlausibilityTable.from_mapping(RangeFile.of()).ranges) == 1
    with pytest.raises(ValueError, match=message):
        PlausibilityTable.from_mapping(document)


@pytest.mark.base
def test_a_checked_entry_names_its_source_and_an_unquoted_date_is_read() -> None:
    """A checked entry gives its bibliographic source; YAML reads an unquoted date as a date, which counts as its ISO text."""
    entry = RangeFile.range(estimate=False, source=RangeFile.SOURCE, checked={**RangeFile.CHECKED, "on": date(2026, 12, 25)})
    assert entry.formatted_source() == "Fraunhofer ISE, WP-QS, 2025, Table 1"
    assert entry.checked is not None and entry.checked.on == "2026-12-25"


@pytest.mark.base
@pytest.mark.parametrize(("value", "status"), [(2.59, "below"), (2.6, "ok"), (4.9, "ok"), (4.91, "above"), (float("nan"), "above")])
def test_a_value_on_the_limit_is_ok_and_nan_never_is(value: float, status: str) -> None:
    """Catches an excluded limit, and a NaN that passes because no comparison with it holds."""
    assert RangeFile.range().judge(value) == status


@pytest.mark.base
def test_a_range_applies_to_its_role_and_carriers() -> None:
    """The range of the heat pumps does not judge a boiler, nor another role; its text carries the unit only when there is one."""
    table = PlausibilityTable.from_mapping(RangeFile.of())
    entry = table.ranges[0]
    assert table.range_for(entry.metric, Role.GENERATOR, frozenset({"electricity", "ambient_heat"})) is entry
    assert table.range_for(entry.metric, Role.GENERATOR, frozenset({"natural_gas"})) is None
    assert table.range_for(entry.metric, Role.COOLER, frozenset({"electricity", "ambient_heat"})) is None
    assert entry.formatted_range() == "2.6–4.9"
    assert RangeFile.range(metric="ambient_share_percent", unit="%").formatted_range() == "2.6–4.9 %"


class MetricRun:
    """The heat pump house with a hot-water tank, over a full year at 900 s, with statistics that lie outside some ranges.

    The PV has a performance ratio of 0.60 (below 0.75), the battery 400 cycles (above 320), the building 75 K·h of
    underheating (above 50 K·h).
    """

    STATISTICS: ClassVar[Mapping[str, Any]] = {
        "states": {
            "PV": {"ElectricityOutput": {"role": "electric_output_power", "performance_ratio": 0.60}},
            "Battery": {"StateOfCharge": {"role": "state_of_charge", "equivalent_full_cycles": 400.0}},
            "Household": {"NumberOfResidents": {"role": "occupants", "mean_occupants": 2.1, "maximum_occupants": 3.0}},
            "DHWStorage": {
                "Heat": {"role": "thermal_output_power", "hours_below_40_celsius": 1.0},
                "Temperature": {"role": "storage_temperature", "hours_below_40_celsius": 12.0, "hours_at_or_above_60_celsius": 8760.0},
            },
        }
    }

    @classmethod
    def inputs(cls, run_hours: float = 8760.0) -> SankeyInputs:
        """Return the inputs of the run."""
        kpis = [
            ("BUI1", KpiTagEnumClass.BUILDING, Metrics.FLOOR_AREA_KPI, "Building", 150.0, "m2"),
            ("BUI1", KpiTagEnumClass.BUILDING, Building.UNDERHEATING_DEGREE_HOURS_KPI, "Building", 75.0, "K*h"),
        ]
        house = SankeySystems.heat_pump_with_defrost_and_solar_thermal()
        return replace(house, run_hours=run_hours, kpis=KpiFinder(SankeySystems.kpi_document(kpis)), statistics=cls.STATISTICS)

    @staticmethod
    def findings(inputs: SankeyInputs) -> Dict[Tuple[str, str], Tuple[float, str]]:
        """Return value and status of every finding of the shipped table, by node and metric."""
        found = Metrics.evaluate_graph(GraphBuilder.build(inputs), inputs, PlausibilityTable.load())
        return {(finding.node_name, finding.metric): (finding.value, finding.status) for finding in found}


@pytest.mark.base
def test_a_full_year_is_judged_on_every_metric_with_a_range() -> None:
    """Every value is worked out by hand from the flows, the KPIs and the statistics of the house."""
    found = MetricRun.findings(MetricRun.inputs())
    expected = {
        ("PV", "pv_performance_ratio"): (0.60, "below"),
        # 25 kWh out of 30 kWh charged less 1 kWh stored
        ("Battery", "battery_round_trip_percent"): (25.0 / 29.0 * 100.0, "ok"),
        ("Battery", "equivalent_full_cycles_per_a"): (400.0, "above"),
        # 150 kWh into 150 m²
        ("Building", "specific_heat_to_rooms_kwh_per_m2_a"): (1.0, "below"),
        ("Building", "underheating_degree_hours"): (75.0, "above"),
        # 45 kWh to the rooms in 365 days
        ("Household", "internal_gains_wh_per_m2_d"): (45.0 / 150.0 / 365.0 * 1000.0, "below"),
        ("DHWStorage", "tank_hours_below_40_celsius"): (12.0, "ok"),
        ("DHWStorage", "tank_hours_at_or_above_60_celsius"): (8760.0, "ok"),
    }
    for place, (value, status) in expected.items():
        assert found[place] == (pytest.approx(value), status), place
    assert found[("HeatPump", "seasonal_performance_factor")][1] == "ok"


@pytest.mark.base
def test_a_week_is_not_judged_on_what_grows_with_the_run() -> None:
    """Ratios and the gains per day are judged in every run; the values per year, the hours and the degree-hours only over a year."""
    metrics = {metric for _, metric in MetricRun.findings(MetricRun.inputs(run_hours=168.0))}
    assert metrics == {"seasonal_performance_factor", "pv_performance_ratio", "battery_round_trip_percent", "internal_gains_wh_per_m2_d"}


@pytest.mark.base
def test_a_longer_run_is_judged_by_its_value_in_one_year() -> None:
    """Two years with 400 cycles are 200 cycles per year, inside the range of one year; a ratio stays as it is."""
    found = MetricRun.findings(MetricRun.inputs(run_hours=2 * 8760.0))
    assert found[("Battery", "equivalent_full_cycles_per_a")] == (200.0, "ok")
    assert found[("DHWStorage", "tank_hours_at_or_above_60_celsius")] == (4380.0, "ok")
    assert found[("PV", "pv_performance_ratio")] == (0.60, "below")


@pytest.mark.base
def test_metric_ids_have_a_unit_and_the_annual_ones_are_among_them() -> None:
    """Catches a metric computed under an id the table cannot name, and an annual id with a typing error."""
    inputs = MetricRun.inputs()
    graph = GraphBuilder.build(inputs)
    computed = {metric for node in graph.nodes for metric in Metrics.node_metric_values(graph, node, inputs)}
    assert computed <= set(Metrics.METRIC_UNITS) and Metrics.ANNUAL_METRICS <= set(Metrics.METRIC_UNITS)


@pytest.mark.base
def test_hot_water_is_counted_per_member_of_the_household() -> None:
    """Three people live there and 2.1 of them are at home on average: the taps' heat is divided by three."""
    inputs = MetricRun.inputs()
    tank = GraphBuilder.build(inputs).node("DHWStorage")
    assert Metrics.hot_water_per_person(tank, inputs) == pytest.approx(55.0 / 3.0)  # the run's taps take 55 kWh
    assert Metrics.hot_water_per_person(tank, replace(inputs, statistics={})) is None
    entry = {"role": "occupants", "mean_occupants": 2.1}
    for without_the_number in (entry, {**entry, "maximum_occupants": None}):  # not silently left out, and not divided by another number
        with pytest.raises(SankeyInputError, match="no maximum_occupants for Household.NumberOfResidents"):
            Metrics.hot_water_per_person(tank, replace(inputs, statistics={"states": {"Household": {"NumberOfResidents": without_the_number}}}))


@pytest.mark.base
def test_efficiencies_of_the_heat_generators_and_the_cooler() -> None:
    """A boiler 95 %, a resistance heater none, a collector 25 %, a cooler 3.0; none has another's metric."""
    space, link = "space_heating_heat", FlowKind.LINK
    boiler = make_node("B", [("g", 100.0, "natural_gas", link, "G"), ("h", -95.0, space, link, "S")])
    heater = make_node("E", [("e", 10.0, "electricity", link, "M"), ("h", -10.0, space, link, "S")])
    collector = make_node("C", [("s", 40.0, "solar", FlowKind.BOUNDARY, "sun"), ("h", -10.0, space, link, "T")])
    cooler = make_node("A", [("c", 30.0, "cooling", link, "B"), ("e", 10.0, "electricity", link, "M")])
    assert Metrics.generator_efficiency_percent(boiler) == pytest.approx(95.0)
    assert Metrics.seasonal_performance_factor(boiler) is None and Metrics.ambient_share_percent(boiler) is None
    assert Metrics.generator_efficiency_percent(heater) is None
    assert Metrics.collector_efficiency_percent(collector) == pytest.approx(25.0)
    assert Metrics.cooler_eer(cooler) == pytest.approx(3.0)


@pytest.mark.base
def test_the_internal_gains_are_those_of_all_flats_over_their_own_building() -> None:
    """Two flats of 500 kWh each in a building of 200 m² give 13.7 Wh/(m²·d); another building's area does not count."""
    kinds = {"grid": "boundary", "out": "boundary", "M": "meter", "Flat1": "component", "Flat2": "component", "Building": "component"}
    edges = [("grid", "M", 1000.0, "electricity", "meter_boundary", "M.in"), ("Building", "out", 1000.0, "room_heat", "boundary", "Building.out")]
    for flat in ("Flat1", "Flat2"):
        edges += [("M", flat, 500.0, "electricity", "metered", f"{flat}.in"), (flat, "Building", 500.0, "room_heat", "transfer", f"Building.{flat}")]
    areas = [("BUI1", KpiTagEnumClass.BUILDING, Metrics.FLOOR_AREA_KPI, name, area, "m2") for name, area in (("Building", 200.0), ("Garage", 800.0))]
    inputs = SankeySystems.inputs(kinds, edges, kpis=areas)
    graph = GraphBuilder.build(inputs)
    for flat in ("Flat1", "Flat2"):
        assert Metrics.internal_gains_wh_per_m2_d(graph, graph.node(flat), inputs) == pytest.approx(1000.0 / 200.0 / 365.0 * 1000.0)
    assert Metrics.internal_gains_wh_per_m2_d(graph, graph.node("Flat1"), replace(inputs, kpis=None)) is None


@pytest.mark.base
def test_a_run_without_statistics_leaves_their_metrics_out() -> None:
    """Without the report's states and the KPIs, a full year is judged only on what the flows alone give."""
    bare = replace(MetricRun.inputs(), statistics={}, kpis=None)
    assert set(MetricRun.findings(bare)) == {("HeatPump", "seasonal_performance_factor"), ("Battery", "battery_round_trip_percent")}
    assert Metrics.building_comfort(make_node("Building", []), bare) == (None, None)


@pytest.mark.base
def test_the_coldest_room_temperature_comes_from_the_kpi_and_else_from_the_statistics() -> None:
    """The KPI of the building goes before the statistic of its tagged output."""
    states = {"states": {"Building": {"T": {"role": "indoor_air_temperature", "min_in_celsius": 17.5}}}}
    building = make_node("Building", [])
    assert Metrics.building_comfort(building, replace(MetricRun.inputs(), statistics=states)) == (17.5, 75.0)
    kpi = [("BUI1", KpiTagEnumClass.BUILDING, ComfortKpiNames.MINIMUM_INDOOR_AIR_TEMPERATURE, "Building", 18.0, "°C")]
    assert Metrics.building_comfort(building, replace(SankeySystems.inputs({}, [], kpis=kpi), statistics=states)) == (18.0, None)


@pytest.mark.base
def test_specific_values_are_not_scaled_up_to_a_year() -> None:
    """A week states its own value and its days; a year and a leap year state the value per year."""
    week, year, leap_year = (MetricRun.inputs(run_hours=hours) for hours in (168.0, 8760.0, 8784.0))
    assert Metrics.specific_value(8.2, "kWh/kWp", "kWh/kWp·a", week) == "8.2 kWh/kWp in 7 d"
    assert Metrics.specific_value(1005.0, "kWh/kWp", "kWh/kWp·a", week) == "1,005 kWh/kWp in 7 d"
    assert Metrics.specific_value(1005.0, "kWh/kWp", "kWh/kWp·a", year) == "1,005 kWh/kWp·a"
    assert Metrics.specific_value(1098.0, "kWh/kWp", "kWh/kWp·a", leap_year) == "1,095 kWh/kWp·a"
    assert Metrics.building_lines(GraphBuilder.build(week).node("Building"), week) == ["heat to the rooms 1.0 kWh/m² in 7 d"]


@pytest.mark.base
def test_a_run_one_step_short_of_a_year_counts_as_a_year() -> None:
    """At 900 s a run may lack a quarter of an hour, not more."""
    assert Metrics.is_full_year(8759.75, 900.0) and not Metrics.is_full_year(8759.5, 900.0)


@pytest.mark.base
def test_the_statistics_and_the_realized_facts_come_from_the_result_directory(tmp_path: Path) -> None:
    """Catches a report whose statistics are not handed on: the metrics that need them would vanish without a word."""
    view = {"overall": {"nodes": [{"name": "PV", "kind": "component"}], "links": []}}
    report = {"timesteps": 96, "seconds_per_timestep": 900, "statistics": {**MetricRun.STATISTICS, "loops": {"a->b": {"supplier": "a"}}}}
    realized = {"components": {"Building": {"config": {"building_code": "DE.N.SFH.05.Gen.ReEx.001.002"}}}}
    (tmp_path / "energy_sankey.json").write_text(json.dumps(view), encoding="utf-8")
    (tmp_path / "balance_report.json").write_text(json.dumps(report), encoding="utf-8")
    (tmp_path / "realized.energy_system.yaml").write_text(json.dumps(realized), encoding="utf-8")

    inputs = SankeyInputs.from_result_directory(tmp_path)

    assert Metrics.pv_performance_ratio(make_node("PV", []), inputs) == 0.60
    assert inputs.states_of_role("occupants") == [("Household", "NumberOfResidents", {"role": "occupants", "mean_occupants": 2.1, "maximum_occupants": 3.0})]
    assert inputs.loop_stats() == {"a->b": {"supplier": "a"}}
    assert inputs.realized_meta == {"building_code": "DE.N.SFH.05.Gen.ReEx.001.002"}


@pytest.mark.base
def test_the_realized_facts_name_every_building_and_household() -> None:
    """The shapes a realized record has: a code, a described building, a shipped profile, one and several computed households."""
    configs: List[Dict[str, Any]] = [
        {"building_code": "DE.N.SFH.05.Gen.ReEx.001.002", "description": None},
        {"building_code": None, "description": {"source": "TABULA DE.N.MFH.05.Gen.ReEx.001.002, heat capacity class medium"}},
        {"building_code": None, "description": {"source": "the architect's plans, 2024"}},
        {"data_acquisition_mode": "USE_PREDEFINED_PROFILE", "name_of_predefined_loadprofile": "CHR01 Couple both at Work", "household": {"Name": "CHR02"}},
        {"data_acquisition_mode": "USE_COMPUTED_PROFILE", "household": {"Name": "CHR03"}},
        {"data_acquisition_mode": "USE_COMPUTED_PROFILE", "household": [{"Name": "CHR03"}, {"Name": "CHR04"}]},
    ]
    realized = {"components": {f"Component{index}": {"config": config} for index, config in enumerate(configs)}}
    assert SankeyInputs.extract_realized_meta(realized) == {
        "building_code": "DE.N.SFH.05.Gen.ReEx.001.002, DE.N.MFH.05.Gen.ReEx.001.002",
        "profile_name": "CHR01 Couple both at Work, CHR03, CHR04",
    }
    assert not SankeyInputs.extract_realized_meta({"components": {"Weather": None}})
