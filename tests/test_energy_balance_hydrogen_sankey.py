"""Unit and simulation tests for the ``hydrogen_subsystem`` Sankey view (bead hisim-svh4)."""

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.energy_port import EnergyPort
from hisim.postprocessing.energy_balance.sankey import EdgeKind, NodeKind, SankeyDiagram, SankeyLink
from tests.test_energy_balance import (
    CONSUMPTION,
    ELECTRICITY,
    GAS,
    HYDROGEN,
    LOSS,
    PRODUCTION,
    SH,
    SOLAR,
    STORED,
    Column,
    GasMeter,
    Meter,
    flows,
    report,
    wired_input,
)
from tests.test_energy_balance_generators import balance_entry, run_household


def summed_flows(diagram: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """Return a diagram's link values by ``(source, target)``, summing parallel links."""
    names = [node["name"] for node in diagram["nodes"]]
    totals: Dict[Tuple[str, str], float] = {}
    for link in diagram["links"]:
        pair = (names[link["source"]], names[link["target"]])
        totals[pair] = totals.get(pair, 0.0) + link["value_kwh"]
    return totals


def assert_node_closes(diagram_flows: Dict[Tuple[str, str], float], node: str, tolerance: float = 1e-9) -> None:
    """Assert that a node's total inflow equals its total outflow in a diagram."""
    inflow = sum(value for (_, target), value in diagram_flows.items() if target == node)
    outflow = sum(value for (source, _), value in diagram_flows.items() if source == node)
    assert inflow == pytest.approx(outflow, abs=tolerance), f"{node}: inflow={inflow}, outflow={outflow}"


def full_hydrogen_chain() -> Any:
    """Build a synthetic house with a full electricity -> electrolyzer -> storage -> CHP chain plus unrelated loads.

    Electrolyzer: 10 kWh electricity -> 6.5 kWh hydrogen + 3.5 kWh conversion loss.
    HydrogenStorage: 6.5 kWh hydrogen + 0.5 kWh compression electricity -> 5.0 kWh hydrogen released + 1.2 kWh stored
    + 0.3 kWh hydrogen loss + 0.5 kWh compression loss.
    CHP: 5.0 kWh hydrogen -> 2.0 kWh electricity + 2.2 kWh space heat + 0.8 kWh conversion loss.
    Unrelated components sharing the electricity meter or buffer: PVSystem, Household, HeatPump, Building.
    """
    columns: List[Column] = [
        # Electrolyzer (10 in -> 6.5 H2 + 3.5 loss)
        ("Electrolyzer", "CurrentLoad", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [10.0]),
        ("Electrolyzer", "HydrogenOut", lt.Units.KWH, EnergyPort(PRODUCTION, HYDROGEN), [6.5]),
        ("Electrolyzer", "ConversionLoss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [3.5]),
        # HydrogenStorage (6.5 H2 + 0.5 el -> 5.0 H2 + 1.2 stored + 0.3 H2 loss + 0.5 el loss)
        ("HydrogenStorage", "HydrogenReleased", lt.Units.KWH, EnergyPort(PRODUCTION, HYDROGEN), [5.0]),
        ("HydrogenStorage", "StoredChange", lt.Units.KWH, EnergyPort(STORED, HYDROGEN), [1.2]),
        ("HydrogenStorage", "HydrogenLoss", lt.Units.KWH, EnergyPort(LOSS, HYDROGEN), [0.3]),
        ("HydrogenStorage", "CompressionPower", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.5]),
        ("HydrogenStorage", "CompressionLoss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.5]),
        # Hydrogen CHP (5.0 H2 -> 2.0 el + 2.2 SH + 0.8 loss)
        ("CHP", "ElectricityOut", lt.Units.KWH, EnergyPort(PRODUCTION, ELECTRICITY), [2.0]),
        ("CHP", "ThermalOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [2.2]),
        ("CHP", "ConversionLoss", lt.Units.KWH, EnergyPort(LOSS, HYDROGEN), [0.8]),
        # Buffer and unrelated house components
        ("Buffer", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [6.2]),
        ("HeatPump", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [1.0]),
        ("HeatPump", "Ambient", lt.Units.KWH, EnergyPort(CONSUMPTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT), [3.0]),
        ("HeatPump", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [4.0]),
        ("PVSystem", "Solar", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [8.0]),
        ("PVSystem", "ElectricityOut", lt.Units.KWH, EnergyPort(PRODUCTION, ELECTRICITY), [8.0]),
        ("Household", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [3.0]),
        ("Household", "Loss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [3.0]),
        # ElectricityMeter: consumes 10 + 0.5 + 1 + 3 = 14.5 kWh; produces 2 + 8 = 10.0 kWh -> imports 4.5 kWh (18,000 W over 900 s)
        ("ElectricityMeter", "FromGridInWatt", lt.Units.WATT, None, [18_000.0]),
        ("ElectricityMeter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "HydrogenStorage": [
            wired_input("ChargingHydrogen", "Electrolyzer", "HydrogenOut", EnergyPort(CONSUMPTION, HYDROGEN))
        ],
        "CHP": [
            wired_input("HydrogenIn", "HydrogenStorage", "HydrogenReleased", EnergyPort(CONSUMPTION, HYDROGEN))
        ],
        "Buffer": [
            wired_input("FromCHP", "CHP", "ThermalOut", EnergyPort(CONSUMPTION, SH)),
            wired_input("FromHeatPump", "HeatPump", "HeatOut", EnergyPort(CONSUMPTION, SH)),
        ],
        "Building": [wired_input("FromBuffer", "Buffer", "HeatOut")],
        "ElectricityMeter": [
            wired_input("ElLoad", "Electrolyzer", "CurrentLoad"),
            wired_input("CompLoad", "HydrogenStorage", "CompressionPower"),
            wired_input("CHPEl", "CHP", "ElectricityOut"),
            wired_input("HPLoad", "HeatPump", "Power"),
            wired_input("PVEl", "PVSystem", "ElectricityOut"),
            wired_input("HouseLoad", "Household", "Power"),
        ],
    }
    return report(columns, inputs=inputs, extra_components=["Building"], classes={"ElectricityMeter": Meter})


@pytest.mark.base
def test_full_hydrogen_round_trip_chain_shows_every_stage_and_excludes_unrelated_devices() -> None:
    """``hydrogen`` stays the pure HYDROGEN filter; ``hydrogen_subsystem`` shows the complete multi-carrier chain.

    Verifies electricity -> electrolyzer -> hydrogen storage (with compression, storage change and losses) -> CHP ->
    electricity & heat, with both hops of every conversion/storage loss node, while excluding PV, Household, HeatPump,
    Building and ElectricityMeter's grid-boundary flows. Every included stage closes its energy balance.
    """
    balance_report = full_hydrogen_chain()
    assert not balance_report.fails
    diagrams = balance_report.sankeys()

    assert "hydrogen" in diagrams and "hydrogen_subsystem" in diagrams

    pure_hydrogen = summed_flows(diagrams["hydrogen"])
    assert pure_hydrogen == {
        ("Electrolyzer", "HydrogenStorage"): pytest.approx(6.5),
        ("HydrogenStorage", "HydrogenStorage · stored"): pytest.approx(1.2),
        ("HydrogenStorage", "HydrogenStorage · HydrogenLoss"): pytest.approx(0.3),
        ("HydrogenStorage · HydrogenLoss", "heat loss to outdoors"): pytest.approx(0.3),
        ("HydrogenStorage", "CHP"): pytest.approx(5.0),
        ("CHP", "CHP · ConversionLoss"): pytest.approx(0.8),
        ("CHP · ConversionLoss", "heat loss to outdoors"): pytest.approx(0.8),
    }

    subsystem = summed_flows(diagrams["hydrogen_subsystem"])
    assert subsystem == {
        ("ElectricityMeter", "Electrolyzer"): pytest.approx(10.0),
        ("Electrolyzer", "Electrolyzer · ConversionLoss"): pytest.approx(3.5),
        ("Electrolyzer · ConversionLoss", "heat loss to outdoors"): pytest.approx(3.5),
        ("Electrolyzer", "HydrogenStorage"): pytest.approx(6.5),
        ("ElectricityMeter", "HydrogenStorage"): pytest.approx(0.5),
        ("HydrogenStorage", "HydrogenStorage · CompressionLoss"): pytest.approx(0.5),
        ("HydrogenStorage · CompressionLoss", "heat loss to outdoors"): pytest.approx(0.5),
        ("HydrogenStorage", "HydrogenStorage · HydrogenLoss"): pytest.approx(0.3),
        ("HydrogenStorage · HydrogenLoss", "heat loss to outdoors"): pytest.approx(0.3),
        ("HydrogenStorage", "HydrogenStorage · stored"): pytest.approx(1.2),
        ("HydrogenStorage", "CHP"): pytest.approx(5.0),
        ("CHP", "ElectricityMeter"): pytest.approx(2.0),
        ("CHP", "Buffer"): pytest.approx(2.2),
        ("CHP", "CHP · ConversionLoss"): pytest.approx(0.8),
        ("CHP · ConversionLoss", "heat loss to outdoors"): pytest.approx(0.8),
    }

    for node in (
        "Electrolyzer",
        "Electrolyzer · ConversionLoss",
        "HydrogenStorage",
        "HydrogenStorage · CompressionLoss",
        "HydrogenStorage · HydrogenLoss",
        "CHP",
        "CHP · ConversionLoss",
    ):
        assert_node_closes(subsystem, node)


@pytest.mark.base
def test_hydrogen_subsystem_writes_json_and_html_beside_pure_hydrogen_view(tmp_path: Path) -> None:
    """``write()`` persists ``hydrogen_subsystem`` in ``energy_sankey.json`` and writes ``hydrogen_subsystem.html``."""
    full_hydrogen_chain().write(str(tmp_path))

    sankey_dir = tmp_path / "energy_sankeys"
    written = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "hydrogen" in written and "hydrogen_subsystem" in written
    assert (sankey_dir / "hydrogen.html").stat().st_size > 0
    html_text = (sankey_dir / "hydrogen_subsystem.html").read_text(encoding="utf-8")
    assert "Energy flows over the run: hydrogen subsystem (kWh)" in html_text


@pytest.mark.base
def test_gas_boiler_alone_emits_no_hydrogen_subsystem_while_natural_gas_chp_does() -> None:
    """A natural-gas boiler does not trigger ``hydrogen_subsystem``; a natural-gas CHP does without pulling the boiler in."""
    boiler_only_columns: List[Column] = [
        ("GasBoiler", "GasIn", lt.Units.KWH, EnergyPort(CONSUMPTION, GAS), [10.0]),
        ("GasBoiler", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [9.0]),
        ("GasBoiler", "FlueLoss", lt.Units.KWH, EnergyPort(LOSS, GAS), [1.0]),
        ("GasMeter", "GasFromGrid", lt.Units.KWH, None, [10.0]),
    ]
    boiler_report = report(
        boiler_only_columns,
        inputs={"GasMeter": [wired_input("BoilerGas", "GasBoiler", "GasIn")]},
        classes={"GasMeter": GasMeter},
    )
    boiler_views = boiler_report.sankeys()
    assert "hydrogen" not in boiler_views
    assert "hydrogen_subsystem" not in boiler_views

    dhw = lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT
    chp_and_boiler_columns: List[Column] = [
        ("GasCHP", "GasIn", lt.Units.KWH, EnergyPort(CONSUMPTION, GAS), [10.0]),
        ("GasCHP", "ElectricityOut", lt.Units.KWH, EnergyPort(PRODUCTION, ELECTRICITY), [3.3]),
        ("GasCHP", "SpaceHeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [3.5]),
        ("GasCHP", "DhwHeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, dhw), [1.5]),
        ("GasCHP", "ConversionLoss", lt.Units.KWH, EnergyPort(LOSS, GAS), [1.7]),
        ("GasBoiler", "GasIn", lt.Units.KWH, EnergyPort(CONSUMPTION, GAS), [6.0]),
        ("GasBoiler", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [5.4]),
        ("GasBoiler", "FlueLoss", lt.Units.KWH, EnergyPort(LOSS, GAS), [0.6]),
        ("GasMeter", "GasFromGrid", lt.Units.KWH, None, [16.0]),
        ("ElectricityMeter", "FromGridInWatt", lt.Units.WATT, None, [0.0]),
        ("ElectricityMeter", "ToGridInWatt", lt.Units.WATT, None, [13_200.0]),
    ]
    chp_report = report(
        chp_and_boiler_columns,
        inputs={
            "GasMeter": [
                wired_input("ChpGas", "GasCHP", "GasIn"),
                wired_input("BoilerGas", "GasBoiler", "GasIn"),
            ],
            "ElectricityMeter": [wired_input("ChpEl", "GasCHP", "ElectricityOut")],
            "Buffer": [
                wired_input("ChpSH", "GasCHP", "SpaceHeatOut"),
                wired_input("BoilerSH", "GasBoiler", "HeatOut"),
            ],
            "DHWTank": [wired_input("ChpDHW", "GasCHP", "DhwHeatOut")],
        },
        extra_components=["Buffer", "DHWTank"],
        classes={"GasMeter": GasMeter, "ElectricityMeter": Meter},
    )
    assert not chp_report.fails
    chp_views = chp_report.sankeys()
    assert "hydrogen" not in chp_views
    assert "hydrogen_subsystem" in chp_views
    subsystem = summed_flows(chp_views["hydrogen_subsystem"])
    assert subsystem == {
        ("GasMeter", "GasCHP"): pytest.approx(10.0),
        ("GasCHP", "ElectricityMeter"): pytest.approx(3.3),
        ("GasCHP", "undeclared: Buffer"): pytest.approx(3.5),
        ("GasCHP", "undeclared: DHWTank"): pytest.approx(1.5),
        ("GasCHP", "GasCHP · ConversionLoss"): pytest.approx(1.7),
        ("GasCHP · ConversionLoss", "heat loss to outdoors"): pytest.approx(1.7),
    }
    assert_node_closes(subsystem, "GasCHP")
    assert_node_closes(subsystem, "GasCHP · ConversionLoss")


@pytest.mark.base
def test_hydrogen_subsystem_includes_unclosed_converter_residual_and_discharging_storage() -> None:
    """An unclosed electrolyzer shows its ``unaccounted`` edge, and a discharging tank keeps its reversed storage edge."""
    columns: List[Column] = [
        ("Electrolyzer", "PowerIn", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [10.0]),
        ("Electrolyzer", "H2Out", lt.Units.KWH, EnergyPort(PRODUCTION, HYDROGEN), [6.0]),
        ("Electrolyzer", "Loss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [3.0]),
        # Discharging tank: 6.0 H2 in + 2.0 from store (-2.0 STORED_CHANGE) -> 8.0 H2 released
        ("Tank", "Stored", lt.Units.KWH, EnergyPort(STORED, HYDROGEN), [-2.0]),
        ("Tank", "Released", lt.Units.KWH, EnergyPort(PRODUCTION, HYDROGEN), [8.0]),
    ]
    inputs = {"Tank": [wired_input("Charge", "Electrolyzer", "H2Out", EnergyPort(CONSUMPTION, HYDROGEN))]}
    balance_report = report(columns, inputs=inputs)
    diagrams = balance_report.sankeys()

    assert ("Electrolyzer", "unaccounted") not in flows(diagrams["hydrogen"])
    subsystem = summed_flows(diagrams["hydrogen_subsystem"])
    assert subsystem[("Electrolyzer", "unaccounted")] == pytest.approx(1.0)
    assert subsystem[("Tank · stored", "Tank")] == pytest.approx(2.0)
    assert_node_closes(subsystem, "Electrolyzer")
    assert_node_closes(subsystem, "Tank")


@pytest.mark.base
def test_hydrogen_subsystem_tiny_flow_stays_in_json_and_omits_html(tmp_path: Path) -> None:
    """A 0.5 Wh hydrogen flow stays in ``energy_sankey.json`` under both views and writes no hydrogen HTML."""
    columns: List[Column] = [
        ("Heater", "In", lt.Units.WATT_HOUR, EnergyPort(CONSUMPTION, ELECTRICITY), [1000.0]),
        ("Heater", "Loss", lt.Units.WATT_HOUR, EnergyPort(LOSS, ELECTRICITY), [1000.0]),
        ("TinyCell", "H2In", lt.Units.WATT_HOUR, EnergyPort(CONSUMPTION, HYDROGEN), [0.5]),
        ("TinyCell", "Loss", lt.Units.WATT_HOUR, EnergyPort(LOSS, HYDROGEN), [0.5]),
    ]
    report(columns).write(str(tmp_path))

    sankey_dir = tmp_path / "energy_sankeys"
    written = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert set(written) == {"overall", "electricity", "hydrogen", "hydrogen_subsystem"}
    assert {path.name for path in sankey_dir.glob("*.html")} == {"electricity.html"}


@pytest.mark.base
def test_hydrogen_links_direct_calls_with_and_without_kinds() -> None:
    """``SankeyDiagram.hydrogen_links`` returns empty without H2/CHP and infers non-devices when ``kinds`` is omitted."""
    non_hydrogen = [
        SankeyLink("grid import", "ElectricityMeter", 5.0, ELECTRICITY.value, "Import", EdgeKind.METER_BOUNDARY),
        SankeyLink("ElectricityMeter", "Household", 5.0, ELECTRICITY.value, "Load", EdgeKind.METERED),
    ]
    assert SankeyDiagram.hydrogen_links(non_hydrogen) == []

    plant_links = [
        SankeyLink("grid import", "ElectricityMeter", 15.0, ELECTRICITY.value, "Import", EdgeKind.METER_BOUNDARY),
        SankeyLink("ElectricityMeter", "Household", 5.0, ELECTRICITY.value, "Load", EdgeKind.METERED),
        SankeyLink("ElectricityMeter", "Electrolyzer", 10.0, ELECTRICITY.value, "CurrentLoad", EdgeKind.METERED),
        SankeyLink("Electrolyzer", "Electrolyzer · Loss", 3.5, ELECTRICITY.value, "Loss", EdgeKind.LOSS),
        SankeyLink("Electrolyzer · Loss", "heat loss to outdoors", 3.5, ELECTRICITY.value, "Loss", EdgeKind.LOSS),
        SankeyLink("Electrolyzer", "HydrogenMeter", 6.5, HYDROGEN.value, "H2", EdgeKind.METERED),
        SankeyLink("HydrogenMeter", "hydrogen export", 6.5, HYDROGEN.value, "Export", EdgeKind.METER_BOUNDARY),
    ]
    kinds = {
        "grid import": NodeKind.BOUNDARY,
        "ElectricityMeter": NodeKind.METER,
        "Household": NodeKind.COMPONENT,
        "Electrolyzer": NodeKind.COMPONENT,
        "Electrolyzer · Loss": NodeKind.LOSS,
        "heat loss to outdoors": NodeKind.BOUNDARY,
        "HydrogenMeter": NodeKind.METER,
        "hydrogen export": NodeKind.BOUNDARY,
    }
    expected_pairs = [
        ("ElectricityMeter", "Electrolyzer"),
        ("Electrolyzer", "Electrolyzer · Loss"),
        ("Electrolyzer · Loss", "heat loss to outdoors"),
        ("Electrolyzer", "HydrogenMeter"),
        ("HydrogenMeter", "hydrogen export"),
    ]
    assert [(link.source, link.target) for link in SankeyDiagram.hydrogen_links(plant_links, kinds)] == expected_pairs
    assert [(link.source, link.target) for link in SankeyDiagram.hydrogen_links(plant_links)] == expected_pairs


@pytest.mark.extendedbase2
def test_electrolyzer_with_renewables_writes_closing_hydrogen_subsystem_sankey(tmp_path: Path) -> None:
    """Real simulation of ``electrolyzer_with_renewables`` closes to 0 residual and writes ``hydrogen_subsystem``."""
    results = run_household(tmp_path, "electrolyzer_with_renewables")
    balance_report = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert balance_report["verdict"] == "closes"
    assert not balance_report["undeclared"]
    assert not balance_report["unlinked"]
    for component in ("StandardTransformerAndRectifier", "Electrolyzer"):
        entry = balance_entry(results, component)
        assert entry["verdict"] == "closes" and abs(entry["residual_kwh"]) <= 1e-9

    sankey_dir = results / "energy_sankeys"
    diagrams = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "hydrogen" in diagrams and "hydrogen_subsystem" in diagrams
    assert (sankey_dir / "hydrogen.html").stat().st_size > 0
    assert (sankey_dir / "hydrogen_subsystem.html").stat().st_size > 0

    pure_hydrogen = summed_flows(diagrams["hydrogen"])
    assert set(pure_hydrogen) == {
        ("Electrolyzer", "HydrogenMeter"),
        ("HydrogenMeter", "hydrogen export"),
    }

    subsystem = summed_flows(diagrams["hydrogen_subsystem"])
    assert set(subsystem) == {
        ("ElectricityMeter", "Electrolyzer"),
        ("Electrolyzer", "Electrolyzer · ConversionLossInWatt"),
        ("Electrolyzer · ConversionLossInWatt", "heat loss to outdoors"),
        ("Electrolyzer", "HydrogenMeter"),
        ("HydrogenMeter", "hydrogen export"),
    }
    assert_node_closes(subsystem, "Electrolyzer")
    assert_node_closes(subsystem, "Electrolyzer · ConversionLossInWatt")
    assert_node_closes(subsystem, "HydrogenMeter")
    efficiency = subsystem[("Electrolyzer", "HydrogenMeter")] / subsystem[("ElectricityMeter", "Electrolyzer")]
    assert 0.5 < efficiency < 0.8


@pytest.mark.extendedbase2
def test_dynamic_components_writes_closing_hydrogen_subsystem_sankey(tmp_path: Path) -> None:
    """Real simulation of ``dynamic_components`` closes to 0 residual and isolates both hydrogen CHPs."""
    results = run_household(tmp_path, "dynamic_components")
    balance_report = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert balance_report["verdict"] == "closes"
    assert not balance_report["undeclared"]
    for component in ("CHP1", "CHP2"):
        entry = balance_entry(results, component)
        assert entry["verdict"] == "closes" and abs(entry["residual_kwh"]) <= 1e-9

    sankey_dir = results / "energy_sankeys"
    diagrams = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "hydrogen" in diagrams and "hydrogen_subsystem" in diagrams
    assert (sankey_dir / "hydrogen.html").stat().st_size > 0
    assert (sankey_dir / "hydrogen_subsystem.html").stat().st_size > 0

    subsystem = summed_flows(diagrams["hydrogen_subsystem"])
    assert set(subsystem) == {
        ("hydrogen supply", "HydrogenMeter"),
        ("HydrogenMeter", "CHP1"),
        ("CHP1", "ElectricityMeter"),
        ("CHP1", "unlinked"),
        ("CHP1", "CHP1 · ConversionLossInWatt"),
        ("CHP1 · ConversionLossInWatt", "heat loss to outdoors"),
        ("HydrogenMeter", "CHP2"),
        ("CHP2", "ElectricityMeter"),
        ("CHP2", "unlinked"),
        ("CHP2", "CHP2 · ConversionLossInWatt"),
        ("CHP2 · ConversionLossInWatt", "heat loss to outdoors"),
    }
    for node in (
        "HydrogenMeter",
        "CHP1",
        "CHP1 · ConversionLossInWatt",
        "CHP2",
        "CHP2 · ConversionLossInWatt",
    ):
        assert_node_closes(subsystem, node)
