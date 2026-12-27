"""Direct tests for Sankey warnings box, markers, loop labels, unmet DHW stub and data panel (c6f3)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml
from matplotlib.text import Annotation, Text

from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing.energy_balance.figure import FigureFiles, SankeyInputs, draw_overall
from hisim.postprocessing.energy_balance.figure.graph import GraphBuilder, Role
from hisim.postprocessing.energy_balance.figure.metrics import Metrics, PlausibilityTable
from hisim.postprocessing.energy_balance.figure.parameters import LayoutConstants
from hisim.postprocessing.energy_balance.figure.search import PlacementSearch
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from hisim.postprocessing.energy_balance.figure.texts import FigureTexts
from hisim.postprocessing.energy_balance.figure.warnings import DataPanelBuilder, LoopLabels, SankeyWarning, WarningsCollector, WarningSeverity, annotate_metric_lines
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from tests.sankey_test_systems import SankeySystems


def _warning(number: int, node: str, metric: str) -> SankeyWarning:
    """Return a plausibility warning on one metric of a node."""
    return SankeyWarning(number, WarningSeverity.PLAUSIBILITY, node, node, metric, f"value of {metric}", "", "", "", f"metric:{node}:{metric}")


def _rich_inputs() -> SankeyInputs:
    """Return a heat-pump house with state and loop statistics, realized metadata and a buffer whose balance does not close."""
    base = SankeySystems.heat_pump_house()
    kpis = KpiFinder(
        SankeySystems.kpi_document(
            [
                ("BUI1", KpiTagEnumClass.BUILDING, "Conditioned floor area", "Building", 150.0, "m2"),
                ("BUI1", KpiTagEnumClass.BUILDING, "Tabula reference energy need for heating", "Building", 120.0, "kWh/m2"),
                ("BUI1", KpiTagEnumClass.BUILDING, "Minimum building indoor air temperature reached", "Building", 18.2, "°C"),
                ("BUI1", KpiTagEnumClass.BUILDING, "Degree-hours of building indoor air temperature above 26.0 Celsius", "Building", 14.5, "°C*h"),
                (
                    "BUI1",
                    KpiTagEnumClass.BUILDING,
                    "Degree-hours of building indoor air temperature more than 1.0 K below its heating set temperature",
                    "Building",
                    2.5,
                    "K*h",
                ),
                ("BUI1", KpiTagEnumClass.ELECTRICITY_METER, "Max power from grid", None, 4.8, "kW"),
                ("BUI1", KpiTagEnumClass.ELECTRICITY_METER, "Max power to grid", None, 7.2, "kW"),
            ]
        )
    )
    statistics: Dict[str, Any] = {
        "loops": {
            "HeatPump->Buffer": {
                "supplier": "HeatPump",
                "receiver": "Buffer",
                "carrier": "space_heating_heat",
                "supply_mean_flow_weighted_in_celsius": 48.2,
                "return_mean_flow_weighted_in_celsius": 41.5,
                "supply_p99_flow_weighted_in_celsius": 58.1,
                "design_supply_limit_in_celsius": 55.0,
                "hours_above_design_supply": 42.0,
                "design_limit_source": "heat distribution system design supply",
            }
        },
        "states": {
            "HeatPump": {
                "ThermalOutputPower": {
                    "role": "thermal_output_power",
                    "runtime_hours": 1820.0,
                    "full_load_hours": 1410.0,
                    "peak_in_watt": 6800.0,
                    "rated_in_watt": 8000.0,
                    "coldest_day": "2021-02-10",
                    "coldest_day_mean_outdoor_in_celsius": -8.4,
                    "peak_on_coldest_day_in_watt": 6400.0,
                },
                "NumberOfCycles": {"role": "start_counter", "starts": 612.0},
            },
            "Battery": {
                "StateOfCharge": {
                    "role": "state_of_charge",
                    "capacity_in_kilowatt_hour": 10.0,
                    "equivalent_full_cycles": 220.5,
                    "mean_state_of_charge": 0.54,
                }
            },
            "Buffer": {
                "WaterTemperature": {
                    "role": "storage_temperature",
                    "min_in_celsius": 28.4,
                    "max_in_celsius": 56.2,
                    "mean_in_celsius": 42.0,
                }
            },
            "Building": {
                "TemperatureMean": {
                    "role": "indoor_air_temperature",
                    "min_in_celsius": 18.2,
                    "max_in_celsius": 26.8,
                    "mean_in_celsius": 21.1,
                }
            },
        },
    }
    return replace(
        base,
        kpis=kpis,
        statistics=statistics,
        realized_meta={"building_code": "DE.N.SFH.05.Gen.ReEx.001.001", "profile_name": "CHR01"},
        verdict_of={**base.verdict_of, "Buffer": "does_not_close"},
    )


@pytest.mark.base
def test_warnings_ordering_errors_before_plausibility() -> None:
    """Within each component, red errors precede orange plausibility warnings in §8.1 order and are numbered 1..n."""
    inputs = _rich_inputs()
    graph = GraphBuilder.build(inputs)
    style = SankeyStyle.load()
    order = ["HeatPump", "Buffer", "Building", "Household", "Battery"]
    warnings = WarningsCollector.collect(graph, inputs, style, component_order=order)
    assert [w.component for w in warnings] == sorted((w.component for w in warnings), key=order.index)
    assert [w.number for w in warnings] == list(range(1, len(warnings) + 1))

    # Buffer has both a balance error and a loop_above_design_supply error; balance comes first (§8.1).
    buffer_warnings = [w for w in warnings if w.component == "Buffer"]
    assert [w.kind for w in buffer_warnings[:2]] == ["balance_does_not_close", "loop_above_design_supply"]
    assert all(w.severity is WarningSeverity.ERROR for w in buffer_warnings[:2])

    # Plausibility warnings carry the source of their range.
    plausibility = [w for w in warnings if w.severity is WarningSeverity.PLAUSIBILITY]
    assert plausibility
    assert {w.source for w in plausibility} <= {entry.formatted_source() for entry in PlausibilityTable.load().ranges}


@pytest.mark.base
def test_a_component_s_errors_stand_before_its_plausibility_warnings() -> None:
    """The household's gains are out of range and its balance does not close: the error gets the lower number."""
    inputs = _rich_inputs()
    inputs = replace(inputs, verdict_of={**inputs.verdict_of, "Household": "does_not_close"})
    warnings = WarningsCollector.collect(GraphBuilder.build(inputs), inputs, SankeyStyle.load(), component_order=["Household"])
    assert [w.kind for w in warnings if w.component == "Household"] == ["balance_does_not_close", "internal_gains_wh_per_m2_d"]


@pytest.mark.base
def test_an_undeclared_component_is_an_error_whose_number_stands_at_its_residual() -> None:
    """The box lists the component without energy ports, and the red text at its residual carries the same number."""
    layout = PlacementSearch.run(SankeySystems.undeclared_with_gap())
    (warning,) = [w for w in layout.warnings if w.kind == "undeclared"]
    assert warning.severity is WarningSeverity.ERROR and warning.target_key == f"node:{warning.component}"
    assert layout.drawing is not None
    assert f"undeclared: no energy ports {warning.marker}" in [line for label in layout.drawing.labels for line in label.block.lines]


@pytest.mark.base
def test_every_metric_the_code_computes_has_a_label_and_every_label_a_metric() -> None:
    """A warning names its metric by the label of the metric's id."""
    assert set(WarningsCollector.METRIC_LABELS) == set(Metrics.METRIC_UNITS)


@pytest.mark.base
def test_a_metric_line_gets_the_number_of_the_warning_on_its_metric() -> None:
    """The lines are those the metrics write, so a reworded line that loses its marker fails; the PV's ratio adds a line."""
    inputs = _rich_inputs()
    graph = GraphBuilder.build(inputs)
    lines_of = {name: Metrics.node_lines(graph, graph.node(name), inputs) for name in ("HeatPump", "Battery", "Building", "PV")}
    for number, (name, metric) in enumerate(
        (("HeatPump", "seasonal_performance_factor"), ("Battery", "battery_round_trip_percent"), ("Building", "specific_heat_to_rooms_kwh_per_m2_a")), start=1
    ):
        (line,) = lines_of[name]
        assert annotate_metric_lines(graph.node(name), [line], [_warning(number, name, metric)]) == [f"{line} ⚠{number}"]
        assert annotate_metric_lines(graph.node(name), [line], []) == [line]
    ratio = _warning(4, "PV", "pv_performance_ratio")
    assert annotate_metric_lines(graph.node("PV"), lines_of["PV"], [ratio]) == [*lines_of["PV"], "value of pv_performance_ratio ⚠4"]


@pytest.mark.base
def test_the_warning_on_a_performance_ratio_names_irradiation_and_yield() -> None:
    """The reader sees the two numbers the ratio is made of, per year in a run of a year."""
    state = {
        "role": "electric_output_power",
        "performance_ratio": 0.5,
        "irradiation_on_modules_in_kilowatt_hour_per_square_metre": 1100.0,
        "specific_yield_in_kilowatt_hour_per_kilowatt": 550.0,
    }
    inputs = replace(_rich_inputs(), statistics={"states": {"PV": {"ElectricityOutput": state}}})
    graph = GraphBuilder.build(inputs)
    sentence = " Its modules received 1,100 kWh/(m²·a) and it yielded 550 kWh/kWp·a."
    assert WarningsCollector.irradiation_and_yield(graph.node("PV"), inputs) == sentence
    (warning,) = [w for w in WarningsCollector.collect(graph, inputs, SankeyStyle.load()) if w.component == "PV"]
    assert warning.value_text == "PV performance ratio 0.50" and warning.context.endswith(sentence)


@pytest.mark.base
def test_loop_labels_format_temperatures_and_red_limit_line() -> None:
    """The temperatures come first, the 99th percentile when there is one; hours above a design supply add a red line."""
    entry = {
        "supply_mean_flow_weighted_in_celsius": 48.2,
        "return_mean_flow_weighted_in_celsius": 41.5,
        "supply_p99_flow_weighted_in_celsius": 58.1,
        "design_supply_limit_in_celsius": 55.0,
        "hours_above_design_supply": 42.0,
    }
    lines = LoopLabels.lines_for_entry(entry, marker="⚠2")
    assert lines == [("48.2/41.5 °C · max 58.1 °C", False), ("42 h > 55 °C ⚠2", True)]

    calm = {**entry, "hours_above_design_supply": 0.0}
    assert LoopLabels.lines_for_entry(calm) == [("48.2/41.5 °C · max 58.1 °C", False)]
    assert LoopLabels.lines_for_entry({**calm, "supply_p99_flow_weighted_in_celsius": None}) == [("48.2/41.5 °C", False)]
    assert not LoopLabels.lines_for_entry({**calm, "supply_mean_flow_weighted_in_celsius": None})


@pytest.mark.base
@pytest.mark.parametrize(("hours", "text"), [(1257.0, "1,257 h"), (10.0, "10 h"), (4.5, "4.5 h"), (0.25, "0.25 h")])
def test_a_single_step_above_the_design_supply_does_not_read_as_no_hour(hours: float, text: str) -> None:
    """One step of 900 s is 0.25 h, on the band and in the box; no hour, or a loop without a limit, has no text."""
    assert LoopLabels.hours_text(hours) == text
    entry = {"hours_above_design_supply": hours, "design_supply_limit_in_celsius": 35.0}
    assert LoopLabels.excess_text(entry) == f"{text} > 35 °C"
    assert LoopLabels.excess_text({**entry, "hours_above_design_supply": 0.0}) is None
    assert LoopLabels.excess_text({}) is None


@pytest.mark.base
def test_the_loop_temperatures_stand_on_the_link_with_the_loop_s_own_carrier() -> None:
    """The heating loop labels its heating link and not the heat a defrosting heat pump takes back, booked as cooling."""
    inputs = _rich_inputs()
    assert LoopLabels.match(inputs, "HeatPump", "Buffer", "space_heating_heat") is not None
    assert LoopLabels.match(inputs, "HeatPump", "Buffer", None) is not None
    assert LoopLabels.match(inputs, "Buffer", "HeatPump", "cooling") is None
    assert LoopLabels.match(inputs, "Buffer", "HeatPump", "space_heating_heat") is None

    loop = {"supplier": "Chiller", "receiver": "Ceiling", "carrier": "cooling"}
    cold = replace(inputs, statistics={"loops": {"cold": loop}})
    assert LoopLabels.match(cold, "Ceiling", "Chiller", "cooling") == ("cold", loop)
    assert LoopLabels.match(cold, "Chiller", "Ceiling", "cooling") is None


@pytest.mark.base
def test_the_label_of_a_loop_s_link_carries_its_temperatures_and_the_number_of_its_warning() -> None:
    """The heat pump's band into the buffer has the two loop lines and is red; the buffer's band to the building has none."""
    layout = PlacementSearch.run(_rich_inputs())
    assert layout.drawing is not None
    (warning,) = [w for w in layout.warnings if w.kind == "loop_above_design_supply"]
    (label,) = [label for label in layout.drawing.labels if any("41.5 °C" in line for line in label.block.lines)]
    assert label.block.lines[-2:] == ("48.2/41.5 °C · max 58.1 °C", f"42 h > 55 °C {warning.marker}")
    assert label.block.color == FigureTexts.ERROR_RED
    assert "Loop temperatures" in layout.caption[0]
    assert "Loop temperatures" not in PlacementSearch.run(SankeySystems.heat_pump_house()).caption[0]


@pytest.mark.base
def test_data_panel_builder_includes_all_five_sections() -> None:
    """DataPanelBuilder produces generator, grid/battery, storages/loops, building/comfort and run sections."""
    inputs = _rich_inputs()
    graph = GraphBuilder.build(inputs)
    sections = DataPanelBuilder.build(graph, inputs, SankeyStyle.load(), kwh_per_unit=40.0)
    titles = [s.title for s in sections]
    assert "Grid and battery" in titles
    assert "Storages and loops" in titles
    assert "Building and comfort" in titles
    assert titles[-1] == "Run"
    # Generator section comes first.
    gen_rows = dict(sections[0].rows)
    assert gen_rows["Runtime"] == "1,820 h"
    assert gen_rows["Starts"] == "612"
    assert gen_rows["Peak / rated"] == "6.80 / 8.00 kW (85 %)"
    assert gen_rows["Peak on coldest day"] == "6.40 kW (2021-02-10, -8.4 °C)"
    # Building section includes TABULA, floor area, indoor air min/max and metadata.
    grid_rows = dict(next(s for s in sections if s.title == "Grid and battery").rows)
    assert grid_rows == {
        "Peak grid import": "4.80 kW",
        "Peak grid export": "7.20 kW",
        "Battery capacity": "10.0 kWh",
        "Equivalent full cycles": "220.5",
        "Mean state of charge": "54.0 %",
    }
    storage_rows = next(s for s in sections if s.title == "Storages and loops").rows
    assert [value for _, value in storage_rows] == ["28.4–56.2 °C", "55 °C"]

    bui_rows = dict(next(s for s in sections if s.title == "Building and comfort").rows)
    assert bui_rows["Conditioned floor area"] == "150.0 m²"
    assert bui_rows["TABULA reference need"] == "120.0 kWh/(m²·a)"
    assert bui_rows["Building code"] == "DE.N.SFH.05.Gen.ReEx.001.001"
    assert bui_rows["Household profile"] == "CHR01"
    assert bui_rows["Indoor air min / max"] == "18.2 / 26.8 °C"
    assert (bui_rows["Above 26 °C"], bui_rows["Below set point (>1 K)"]) == ("14.5 K·h", "2.5 K·h")


@pytest.mark.base
def test_the_rows_of_two_batteries_name_their_battery_and_a_short_run_states_its_part_of_a_day() -> None:
    """Two rows of the same name would not say whose capacity they state; a run of 12 h is 0.5 days, not none."""
    base = SankeySystems.two_chps_and_two_batteries()
    graph = GraphBuilder.build(base)
    names = [node.name for node, _ in DataPanelBuilder.nodes_with_prefix(graph, Role.ELECTRIC_STORAGE)]
    states = {name: {"StateOfCharge": {"role": "state_of_charge", "capacity_in_kilowatt_hour": 10.0}} for name in names}
    inputs = replace(base, statistics={"states": states}, run_hours=12.0)
    sections = {s.title: s.rows for s in DataPanelBuilder.build(graph, inputs, SankeyStyle.load(), kwh_per_unit=40.0)}
    assert len(names) == 2 and sections["Grid and battery"] == tuple((f"{name}: Battery capacity", "10.0 kWh") for name in names)
    assert dict(sections["Run"])["Period"] == f"0.5 days @ {inputs.seconds_per_timestep} s"
    house = GraphBuilder.build(SankeySystems.heat_pump_house())
    assert [(node.name, prefix) for node, prefix in DataPanelBuilder.nodes_with_prefix(house, Role.BUILDING)] == [("Building", "")]


@pytest.mark.base
def test_draw_overall_renders_warnings_panel_and_unmet_stub(tmp_path: Path) -> None:
    """The figure of a system with warnings and undelivered hot water shows the note, the box and the panel and is written to four files."""
    base = SankeySystems.heat_pump_with_defrost_and_solar_thermal()
    kpis = KpiFinder(
        SankeySystems.kpi_document(
            [
                ("BUI1", KpiTagEnumClass.BUILDING, "Conditioned floor area", "Building", 150.0, "m2"),
                ("BUI1", KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM, "Unmet DHW heat demand", "DHWStorage", 12.5, "kWh"),
            ]
        )
    )
    inputs = replace(
        base,
        kpis=kpis,
        statistics={
            "loops": {
                "HeatPump->Buffer": {
                    "supplier": "HeatPump",
                    "receiver": "Buffer",
                    "carrier": "space_heating_heat",
                    "supply_mean_flow_weighted_in_celsius": 47.0,
                    "return_mean_flow_weighted_in_celsius": 41.0,
                    "supply_p99_flow_weighted_in_celsius": 56.5,
                    "design_supply_limit_in_celsius": 55.0,
                    "hours_above_design_supply": 12.0,
                    "design_limit_source": "heat distribution system design supply",
                }
            },
            "states": {},
        },
    )
    layout, written = draw_overall(inputs, tmp_path, constants=LayoutConstants())
    assert not layout.faults
    assert not layout.overlaps
    (unmet,) = [w for w in layout.warnings if w.kind == "unmet_dhw"]
    assert layout.drawing is not None
    drawn_texts = [" ".join(text.get_text().split()) for text in layout.drawing.figure.findobj(Text)]
    entries = tuple(" ".join(w.heading().split()) for w in layout.warnings)
    for expected in (*entries, f"not delivered {unmet.marker}", f"Warnings ({len(layout.warnings)})", "Conditioned floor area", "Unmet hot water"):
        assert any(text.startswith(expected) for text in drawn_texts), f"the figure does not show {expected!r}"
    (arrow,) = [text for text in layout.drawing.axes.texts if isinstance(text, Annotation) and text.arrow_patch is not None]
    note = next(label for label in layout.drawing.labels if label.key == unmet.target_key)
    assert arrow.xyann == pytest.approx((note.box.centre[0], note.box.y0))
    assert unmet.unmet_kwh == 12.5 and any(text.endswith("12 kWh") for text in drawn_texts)
    assert any(w.kind == "loop_above_design_supply" for w in layout.warnings)
    assert sorted(p.name for p in written) == ["overall.layout.json", "overall.pdf", "overall.png", "overall.svg"]
    doc = json.loads((tmp_path / "overall.layout.json").read_text(encoding="utf-8"))
    assert [w["number"] for w in doc["warnings"]] == [w.number for w in layout.warnings]
    assert next(w for w in doc["warnings"] if w["kind"] == "unmet_dhw") == {
        "number": unmet.number,
        "severity": "error",
        "component": "DHWStorage",
        "kind": "unmet_dhw",
        "value": unmet.value_text,
        "range": unmet.range_text,
    }
    # Ensure files are non-empty.
    for path in written:
        assert path.stat().st_size > 100


@pytest.mark.extendedbase2
def test_draw_overall_from_real_heat_pump_week_run(tmp_path: Path) -> None:
    """A simulated week of a heat pump house reports every KPI the figure reads and is drawn without a fault or an overlap."""
    root = Path(__file__).resolve().parents[1]
    text = (root / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml").read_text(encoding="utf-8")
    es = tmp_path / "hp.energy_system.yaml"
    es.write_text(text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    sp = tmp_path / "window.simulation.yaml"
    sp.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-01-01T00:00:00",
                "end_date": "2021-01-08T00:00:00",
                "seconds_per_timestep": 900,
                "country": "DE",
                "logging_level": 3,
                "post_processing_options": ["EXPORT_ENERGY_BALANCE", "COMPUTE_KPIS", "PLOT_SANKEY"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "hp_week"
    run_energy_system(es, sp, result_directory=str(out_dir))
    inputs = SankeyInputs.from_result_directory(out_dir)
    assert inputs.kpis is not None
    for name in (
        DataPanelBuilder.MAX_GRID_IMPORT_KPI,
        DataPanelBuilder.MAX_GRID_EXPORT_KPI,
        DataPanelBuilder.OVERHEATING_KPI,
        DataPanelBuilder.TABULA_KPI,
        WarningsCollector.UNMET_DHW_KPI,
        Metrics.FLOOR_AREA_KPI,
        Metrics.MIN_INDOOR_TEMP_KPI,
        Metrics.UNDERHEATING_DEGREE_HOURS_KPI,
        *(name for name, _ in (*Metrics.GRID_KPIS, *Metrics.RATE_KPIS)),
    ):
        assert inputs.kpis.addresses(name=name), f"no component reports a KPI named {name!r}"
    layout, written = FigureFiles.draw_overall(inputs, out_dir / "sankey_out")
    assert not layout.faults, f"Unexpected layout faults on real heat-pump week: {layout.faults}"
    assert not layout.overlaps, f"Unexpected layout overlaps on real heat-pump week: {layout.overlaps}"
    assert (out_dir / "sankey_out" / "overall.png").exists()
    assert len(written) == 4
    section_titles = {s.title for s in layout.panel_sections}
    assert {"Storages and loops", "Building and comfort", "Run"} <= section_titles
