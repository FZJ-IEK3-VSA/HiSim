"""The electricity devices state their energy flows and close, and the electricity meter publishes what it reads.

Beads hisim-energy-sankeys-9uoo.5 and .8.

Complete Sankey spec, §5.3 and §4.4 (``roadmap/complete_energy_sankeys_spec.md``, owner decision Q-J). The PV system
takes the sun on its modules and gives its AC power to the electricity meter, losing the rest (Q-D): the modules' loss
as unconverted sunlight, the inverter's loss, standing in the twins' unheated cellar, as electricity out of the house
(bead hisim-device-location-820d.5); the battery charges from the meter and discharges to it, loses in its inverter and
in its cells, and stores the change (its two losses leave it together on the released-heat output of where it stands,
device-location spec D-h: in these twins its unheated cellar, so out of the house);
the occupancy takes the appliances' electricity from the meter and the residents' body heat from the residents,
releases the device heat gains and the body heat into the building, and loses the electricity the device heat gains
do not account for. In both households the meter reads every device's electricity port directly, by its role
(bead hisim-component-physics-4g9.39); the energy manager keeps its own balance for its decisions and the meter never
reads it. Per step, the import minus the export the meter publishes must equal what the devices linked to it take
minus what they give, and no electricity port is left unmetered, the heat pump's cooling and brine pump included.

The second January week at 900 s of the heat-pump and the gas household (each run once per module): the run
finishing proves every declared balance closes; the tests read its report. The occupancy's room heat goes to the
building, which declares its ports since PR 4 of the spec. The weather is exempt since PR 5d, so no component is
undeclared and the meter check is enforced (owner decision Q-H: it fails the run once no component is undeclared).
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, Set, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.config.channels import PortTypeCompatibility
from hisim.postprocessing.energy_balance.ports import Wiring
from hisim.postprocessing.energy_balance.sankey import NodeKind, SankeyDrawing
from tests.test_energy_balance_generators import balance_entry, port_roles, run_household


class Expected:
    """What the two households must show: their names, the devices' ports and the links of the connected diagram."""

    #: The two households of the spec's §9, row PR 2.
    TWINS: ClassVar[Tuple[str, ...]] = ("household_gas_building_sizer", "household_heatpump_building_sizer")

    #: The ports of the three electricity devices as ``component -> output -> (role, carrier)``.
    PORTS: ClassVar[Dict[str, Dict[str, Tuple[str, str]]]] = {
        "pv-pv_system-PVSystem": {
            "ElectricityOutput": ("production", "electricity"),
            "SolarPowerOnModulesInWatt": ("consumption", "solar"),
            "ModuleLossInWatt": ("loss", "solar"),
            "HeatToHeatedZoneInWatt": ("production", "room_heat"),
            "HeatLossInWatt": ("loss", "electricity"),
        },
        "battery-battery-Battery": {
            "ChargingPower": ("consumption", "electricity"),
            "DischargingPower": ("production", "electricity"),
            "StoredEnergyIncreaseInWattHour": ("stored_change", "electricity"),
            "HeatToHeatedZoneInWatt": ("production", "room_heat"),
            "HeatLossInWatt": ("loss", "electricity"),
        },
        "Household": {
            "ElectricalPowerConsumption": ("consumption", "electricity"),
            "HeatingByResidents": ("production", "room_heat"),
            "HeatingByDevices": ("production", "room_heat"),
            "BodyHeatToBuildingInWatt": ("consumption", "room_heat"),
            "ApplianceElectricityNotReleasedIndoorsInWatt": ("loss", "electricity"),
        },
    }

    #: The heat pump's electricity ports the meter reads, its cooling and its brine pump included, which no energy
    #: manager reads and which were unmetered until hisim-component-physics-4g9.39.
    HEAT_PUMP_READS: ClassVar[Set[Tuple[str, str]]] = {
        ("heating-HeatPump", "ElectricalInputPowerSH"),
        ("heating-HeatPump", "ElectricalInputPowerDHW"),
        ("heating-HeatPump", "ElectricalInputPowerForCooling"),
        ("heating-HeatPump", "ElectricalInputPowerBrinePump"),
        ("heating-HeatPump", "ElectricalInputPowerHeatingRod"),
    }

    #: Links of the connected diagram as (carrier, source, target), in both households.
    LINKS: ClassVar[Set[Tuple[str, str, str]]] = {
        ("solar", "sun", "pv-pv_system-PVSystem"),
        ("electricity", "pv-pv_system-PVSystem", "grid-ElectricityMeter"),
        ("solar", "pv-pv_system-PVSystem", "pv-pv_system-PVSystem · ModuleLossInWatt"),
        ("solar", "pv-pv_system-PVSystem · ModuleLossInWatt", "unconverted sunlight"),
        ("electricity", "pv-pv_system-PVSystem", "pv-pv_system-PVSystem · HeatLossInWatt"),
        ("electricity", "pv-pv_system-PVSystem · HeatLossInWatt", "heat loss to outdoors"),
        ("electricity", "grid-ElectricityMeter", "battery-battery-Battery"),
        ("electricity", "battery-battery-Battery", "grid-ElectricityMeter"),
        ("electricity", "battery-battery-Battery", "battery-battery-Battery · HeatLossInWatt"),
        ("electricity", "battery-battery-Battery · HeatLossInWatt", "heat loss to outdoors"),
        ("electricity", "grid-ElectricityMeter", "Household"),
        ("room_heat", "residents' body heat", "Household"),
        ("room_heat", "Household", "Building"),
        ("electricity", "Household", "Household · ApplianceElectricityNotReleasedIndoorsInWatt"),
        ("electricity", "grid import", "grid-ElectricityMeter"),
        ("electricity", "grid-ElectricityMeter", "grid export"),
    }


@pytest.fixture(name="twin", scope="module", params=Expected.TWINS)
def fixture_twin(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Tuple[str, Path]:
    """One household's second January week at 900 s, run once for every test of this module.

    Returns:
        The setup's name and its result directory.
    """
    setup: str = request.param
    return setup, run_household(tmp_path_factory.mktemp(setup), setup)


def overall_links(results: Path) -> Set[Tuple[str, str, str]]:
    """Every link of the connected diagram as (carrier, source, target)."""
    diagrams: Dict[str, Any] = json.loads((results / "energy_sankeys" / "energy_sankey.json").read_text("utf-8"))
    overall = diagrams["overall"]
    names = [node["name"] for node in overall["nodes"]]
    return {(link["carrier"], names[link["source"]], names[link["target"]]) for link in overall["links"]}


@pytest.mark.extendedbase2
@pytest.mark.parametrize("component", sorted(Expected.PORTS))
def test_the_electricity_device_declares_its_ports_and_closes(twin: Tuple[str, Path], component: str) -> None:
    """PV, battery and occupancy declare the ports of §5.3 and close to 1e-9 kWh in every step."""
    _, results = twin
    entry = balance_entry(results, component)
    assert entry["verdict"] == "closes" and entry["worst_step"] is None
    assert abs(entry["residual_kwh"]) <= 1e-9
    assert port_roles(entry) == Expected.PORTS[component]
    assert entry["consumption_kwh"] > 1.0


@pytest.mark.extendedbase2
def test_the_flows_of_the_electricity_devices_are_physical(twin: Tuple[str, Path]) -> None:
    """The sun brings four to eight times the PV's electricity, the battery loses, the occupancy releases its gains.

    Catches: a module area off by a factor, a battery loss with the wrong sign, and body heat that does not pass
    through the occupancy unchanged.
    """
    _, results = twin
    pv = balance_entry(results, "pv-pv_system-PVSystem")["carriers"]
    assert 4.0 < pv["solar"]["consumption_kwh"] / pv["electricity"]["production_kwh"] < 8.0
    battery = {port["output"]: port["total_kwh"] for port in balance_entry(results, "battery-battery-Battery")["ports"]}
    # in the unheated cellar of the twins' TABULA row the losses leave the house, and the heated zone gets none
    assert battery["HeatLossInWatt"] > 0.0 and battery["HeatToHeatedZoneInWatt"] == 0.0
    assert battery["ChargingPower"] > battery["DischargingPower"] > 0.0
    occupancy = {port["output"]: port["total_kwh"] for port in balance_entry(results, "Household")["ports"]}
    assert occupancy["BodyHeatToBuildingInWatt"] == pytest.approx(occupancy["HeatingByResidents"], rel=1e-12)
    assert 0.0 < occupancy["HeatingByDevices"] < occupancy["ElectricalPowerConsumption"]


@pytest.mark.extendedbase2
def test_the_electricity_meter_publishes_what_it_reads_in_every_step(twin: Tuple[str, Path]) -> None:
    """Import minus export of the electricity meter equals what the devices it reads take minus what they give.

    The meter reads every device's electricity port directly, the heat pump's cooling and brine pump too, and no
    electricity port is unmetered. The check is enforced, because no component is undeclared (Q-H), and it agrees
    in every step.
    """
    setup, results = twin
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    meters = {meter["meter"]: meter for meter in report["meters"]}
    meter = meters["grid-ElectricityMeter"]
    reads = {(read["component"], read["output"]) for read in meter["reads"]}
    assert {
        ("pv-pv_system-PVSystem", "ElectricityOutput"),
        ("battery-battery-Battery", "ChargingPower"),
        ("battery-battery-Battery", "DischargingPower"),
        ("Household", "ElectricalPowerConsumption"),
    } <= reads
    heat_pump_reads = {(component, output) for component, output in reads if component == "heating-HeatPump"}
    assert heat_pump_reads == (Expected.HEAT_PUMP_READS if setup == "household_heatpump_building_sizer" else set())
    assert meter["verdict"] == "agrees" and meter["failing_steps"] == 0 and meter["worst_step"] is None
    assert meter["enforced"] is True and meter["not_enforced_because"] is None
    assert abs(meter["residual_kwh"]) <= 1e-6
    assert meter["published_import_kwh"] - meter["published_export_kwh"] == pytest.approx(
        meter["consumed_kwh"] - meter["produced_kwh"], rel=1e-6, abs=1e-6
    )
    assert meter["published_export_kwh"] > 1.0
    assert not report["unmetered"]["ports"]


@pytest.mark.extendedbase2
def test_the_connected_diagram_draws_the_electricity_devices(twin: Tuple[str, Path]) -> None:
    """Sun to PV, PV and battery to and from the meter, their losses, and the occupancy's room heat to the building."""
    _, results = twin
    links = overall_links(results)
    assert Expected.LINKS <= links
    nodes = {node for _, source, target in links for node in (source, target)}
    assert not {"undeclared: pv-pv_system-PVSystem", "undeclared: battery-battery-Battery", "undeclared: Household"} & nodes
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert not report["unlinked"], "every port finds its peer"


@pytest.mark.extendedbase2
def test_the_drawn_overall_view_starts_the_pv_at_its_electricity_and_merges_its_small_nodes(
    twin: Tuple[str, Path]
) -> None:
    """The HTML of ``overall`` draws no PV module loss and no node below half a percent of its largest flow (spec §4.8).

    The JSON keeps the sunlight's split (:func:`test_the_connected_diagram_draws_the_electricity_devices`); the
    drawing nets the modules' loss, so sun -> PVSystem carries the modules' DC power: the PV's electricity plus its
    inverter loss, which stays drawn. Every node left below the threshold is a boundary, a meter or a node that shows
    a fault, which are never merged, or an "other" node.
    """
    _, results = twin
    diagrams: Dict[str, Any] = json.loads((results / "energy_sankeys" / "energy_sankey.json").read_text("utf-8"))
    drawing = SankeyDrawing.of(diagrams["overall"], "overall")
    drawn = {(link.source, link.target): link for link in drawing.links}
    assert "pv-pv_system-PVSystem · ModuleLossInWatt" not in {node.name for node in drawing.nodes}
    pv_ports = {port["output"]: port["total_kwh"] for port in balance_entry(results, "pv-pv_system-PVSystem")["ports"]}
    pv_dc = pv_ports["ElectricityOutput"] + pv_ports["HeatLossInWatt"] + pv_ports["HeatToHeatedZoneInWatt"]
    assert drawn[("sun", "pv-pv_system-PVSystem")].kilowatt_hours == pytest.approx(pv_dc, rel=1e-9)
    # Plotly overall.html is retired (spec D13); per-carrier electricity.html remains alongside energy_sankey.json.
    assert not (results / "energy_sankeys" / "overall.html").exists()
    assert (results / "energy_sankeys" / "electricity.html").exists()

    kinds = {node["name"]: NodeKind(node["kind"]) for node in diagrams["overall"]["nodes"]}
    threshold = SankeyDrawing.SMALL_FLOW_SHARE * max(link.kilowatt_hours for link in drawing.links)
    for name, kilowatt_hours in SankeyDrawing.throughputs(drawing.links).items():
        if kilowatt_hours < threshold:
            assert name.startswith("other") or kinds[name] in SankeyDrawing.ALWAYS_DRAWN, name
    assert all(link.kilowatt_hours >= SankeyDrawing.EMPTY_FLOW_IN_KILOWATT_HOUR for link in drawing.links)


@pytest.mark.extendedbase2
def test_every_loss_goes_to_unconverted_sunlight_or_heat_loss_to_outdoors_and_no_node_is_outdoors(twin: Tuple[str, Path]) -> None:
    """The PV system's solar loss goes to "unconverted sunlight", every other loss to "heat loss to outdoors" (D-e).

    Owner decision D-e of ``roadmap/device_location_spec.md``: the single boundary sink "outdoors" is split by the
    loss's carrier, so neither the balance report nor the Sankey names a node "outdoors" any more. In both households
    the PV system, the battery, the occupancy and the building lose energy, so both sinks are drawn.

    Catches: a loss that still goes to the retired node, a solar loss in the house's heat loss, and a heat loss
    counted as unconverted sunlight.
    """
    _, results = twin
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    loss_sinks = {
        (port["carrier"], port["peer_kind"], port["peer"])
        for entry in report["components"]
        for port in entry["ports"]
        if port["role"] == "loss"
    }
    for carrier, peer_kind, peer in loss_sinks:
        expected = "unconverted sunlight" if carrier == "solar" else "heat loss to outdoors"
        assert (peer_kind, peer) == ("boundary", expected), carrier
    assert {"solar", "electricity", "room_heat", "space_heating_heat"} <= {carrier for carrier, _, _ in loss_sinks}
    nodes = {node for _, source, target in overall_links(results) for node in (source, target)}
    assert {"unconverted sunlight", "heat loss to outdoors"} <= nodes
    assert "outdoors" not in nodes
    assert '"outdoors"' not in json.dumps(report)


@pytest.mark.base
def test_the_balance_compares_load_types_as_the_wiring_does() -> None:
    """Catches the two spellings of the rule drifting apart; an unknown type fits everything only in the balance."""
    for first in lt.LoadTypes:
        assert Wiring.load_types_agree(first, None) and Wiring.load_types_agree(None, first)
        for second in lt.LoadTypes:
            assert Wiring.load_types_agree(first, second) == PortTypeCompatibility.load_types_agree(first, second), (first, second)
