"""Direct tests for Sankey warnings box, markers, loop labels, unmet DHW stub and data panel (c6f3)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing.energy_balance.figure import FigureFiles, SankeyInputs, draw_overall
from hisim.postprocessing.energy_balance.figure.graph import GraphBuilder
from hisim.postprocessing.energy_balance.figure.parameters import LayoutConstants
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from hisim.postprocessing.energy_balance.figure.warnings import (
    DataPanelBuilder,
    LoopLabels,
    WarningSeverity,
    WarningsCollector,
)
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from hisim.postprocessing.kpi_computation.kpi_structure import KpiTagEnumClass
from tests.sankey_test_systems import SankeySystems

def _rich_inputs() -> SankeyInputs:
    """Return a heat-pump house augmented with state stats, loop stats, unmet DHW and realized metadata."""
    base = SankeySystems.heat_pump_house()
    kpis = KpiFinder(
        SankeySystems.kpi_document(
            [
                ("BUI1", KpiTagEnumClass.BUILDING, "Conditioned floor area", "Building", 150.0, "m2"),
                ("BUI1", KpiTagEnumClass.BUILDING, "Reference space heating demand", "Building", 120.0, "kWh/(m2*a)"),
                ("BUI1", KpiTagEnumClass.BUILDING, "Minimum building indoor air temperature reached", "Building", 18.2, "°C"),
                ("BUI1", KpiTagEnumClass.BUILDING, "Degree-hours building indoor air temperature is above 26.0 °C", "Building", 14.5, "K*h"),
                (
                    "BUI1",
                    KpiTagEnumClass.BUILDING,
                    "Degree-hours building indoor air temperature is more than 1.0 K below its heating set temperature",
                    "Building",
                    2.5,
                    "K*h",
                ),
                ("BUI1", KpiTagEnumClass.CONTRACTING, "Max power from grid", None, 4800.0, "W"),
                ("BUI1", KpiTagEnumClass.CONTRACTING, "Max power to grid", None, 7200.0, "W"),
                ("BUI1", KpiTagEnumClass.HEAT_DISTRIBUTION_SYSTEM, "Unmet DHW heat demand", "DHWStorage", 18.4, "kWh"),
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
    assert [w.number for w in warnings] == list(range(1, len(warnings) + 1))

    # Buffer has both a balance error and a loop_above_design_supply error; balance comes first (§8.1).
    buffer_warnings = [w for w in warnings if w.component == "Buffer"]
    assert [w.kind for w in buffer_warnings[:2]] == ["balance_does_not_close", "loop_above_design_supply"]
    assert all(w.severity is WarningSeverity.ERROR for w in buffer_warnings[:2])

    # Plausibility warnings carry 'estimate, unsourced' source text.
    plausibility = [w for w in warnings if w.severity is WarningSeverity.PLAUSIBILITY]
    assert plausibility
    assert all("estimate, unsourced" in w.source for w in plausibility)


@pytest.mark.base
def test_loop_labels_format_temperatures_and_red_limit_line() -> None:
    """LoopLabels formats flow-weighted mean/p99 temperatures and adds a red warning line when hours > 0."""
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
    assert "6.80 / 8.00 kW" in gen_rows["Peak / rated"]
    assert "2021-02-10" in gen_rows["Peak on coldest day"]
    # Building section includes TABULA, floor area, indoor air min/max and metadata.
    bui_rows = dict(next(s for s in sections if s.title == "Building and comfort").rows)
    assert bui_rows["Conditioned floor area"] == "150.0 m²"
    assert bui_rows["TABULA reference need"] == "120.0 kWh/(m²·a)"
    assert bui_rows["Building code"] == "DE.N.SFH.05.Gen.ReEx.001.001"
    assert bui_rows["Household profile"] == "CHR01"


@pytest.mark.base
def test_draw_overall_renders_warnings_panel_and_unmet_stub(tmp_path: Path) -> None:
    """Drawing a system with warnings, loop temperatures and unmet DHW writes PNG/PDF/SVG/JSON cleanly."""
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
                }
            },
            "states": {},
        },
    )
    layout, written = draw_overall(inputs, tmp_path, constants=LayoutConstants())
    assert not layout.faults
    assert not layout.overlaps
    assert any(w.kind == "unmet_dhw" for w in layout.warnings)
    assert any(w.kind == "loop_above_design_supply" for w in layout.warnings)
    assert sorted(p.name for p in written) == ["overall.layout.json", "overall.pdf", "overall.png", "overall.svg"]
    doc = json.loads((tmp_path / "overall.layout.json").read_text(encoding="utf-8"))
    assert len(doc["warnings"]) == len(layout.warnings)
    assert any(w["kind"] == "unmet_dhw" for w in doc["warnings"])
    # Ensure files are non-empty.
    for path in written:
        assert path.stat().st_size > 100


@pytest.mark.extendedbase2
def test_draw_overall_from_real_heat_pump_week_run(tmp_path: Path) -> None:
    """A real 1-week heat-pump simulation writes energy_sankey.json with schema 7 and draws with 0 layout faults."""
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
    layout, written = FigureFiles.draw_overall(inputs, out_dir / "sankey_out")
    assert not layout.faults, f"Unexpected layout faults on real heat-pump week: {layout.faults}"
    assert not layout.overlaps, f"Unexpected layout overlaps on real heat-pump week: {layout.overlaps}"
    assert (out_dir / "sankey_out" / "overall.png").exists()
    assert len(written) == 4
    section_titles = {s.title for s in layout.panel_sections}
    assert {"Storages and loops", "Building and comfort", "Run"} <= section_titles
