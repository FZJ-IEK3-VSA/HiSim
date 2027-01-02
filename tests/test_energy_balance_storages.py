"""The water storages and the heat distribution system declare their loops and close (hydronic stage E).

Beads hisim-hydronics-fxix.6 and hisim-energy-sankeys-9uoo.3.

Complete Sankey spec, §5.1 (``roadmap/complete_energy_sankeys_spec.md``). Every water circuit is a fluid loop that
both of its members tag on their channels, and the balance derives its heat once from the mass flow and the two
temperatures both members read, ``m c (T_sup - T_ret) dt``: the generator's loop into the buffer and into the hot-water tank, the
buffer's loop to the heat distribution system. The buffer (``SimpleHotWaterStorage``) takes its generators'
loops in, gives the distribution loop out, loses its standby heat outdoors (owner decision Q-F) and stores the
change of its heat; the tank (``SimpleDHWStorage``, or ``StratifiedDHWStorage`` in the two solar houses) takes its
charging loops in, gives the hot water drawn at the taps to that boundary node, loses its standby heat outdoors and stores the change; the distribution system
(``HeatDistribution``) takes the buffer's loop in and gives its heat to the building, space-heating heat up to the
building's input, which the building books as received (PR 4 of the spec).

The second January week at 900 s of the gas, heat-pump, gas-and-solar and heat-pump-and-solar households, each run
once per module: the run finishing proves every declared balance closes in every step (the check fails the run
otherwise); the tests read its report and its Sankey graph. The chains without a buffer are run too: district
heating and ``gas_boiler_household``, to check that generator-fed distribution circuits close as well.
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Set, Tuple

import pytest

from tests.test_energy_balance_electricity import overall_links
from tests.test_energy_balance_generators import balance_entry, port_roles, run_household


class Expected:
    """What the households must show: their generators and the ports and links of the storages and the distribution."""

    #: The households with a buffer, and the generator that charges their buffer and, with the collector, their tank.
    TWINS: ClassVar[Dict[str, Tuple[str, Tuple[str, ...]]]] = {
        "household_gas_building_sizer": ("heating-Boiler", ("heating-Boiler",)),
        "household_heatpump_building_sizer": ("heating-HeatPump", ("heating-HeatPump",)),
        "household_gas_solar_thermal_building_sizer": (
            "heating-Boiler",
            ("solar-Collector", "heating-Boiler"),
        ),
        "household_heatpump_solar_thermal_building_sizer": (
            "heating-HeatPump",
            ("solar-Collector", "heating-HeatPump"),
        ),
    }

    #: The space-heating circuit of each generator, named by its mass flow.
    SPACE_HEATING_LOOP: ClassVar[Dict[str, str]] = {
        "heating-Boiler": "loop heating-Boiler.WaterOutputMassFlowSh",
        "heating-HeatPump": "loop heating-HeatPump.MassFlowOutputSH",
    }

    #: The hot-water circuit of each generator, named by its mass flow.
    HOT_WATER_LOOP: ClassVar[Dict[str, str]] = {
        "heating-Boiler": "loop heating-Boiler.WaterOutputMassFlowDhw",
        "heating-HeatPump": "loop heating-HeatPump.MassFlowOutputDHW",
        "solar-Collector": "loop solar-Collector.WaterMassFlowOutput",
        "heating-Generator": "loop heating-Generator.WaterOutputDhwMassFlowRate",
    }

    #: The distribution loop, named by its mass flow, which the distribution system pumps.
    DISTRIBUTION_LOOP: ClassVar[str] = "loop HeatDistributionSystem.WaterMassFlowHDS"

    #: The households without a buffer, run too to check generator-fed distribution circuits close.
    WITHOUT_BUFFER: ClassVar[Tuple[str, ...]] = ("household_district_heating_building_sizer", "gas_boiler_household")


@pytest.fixture(name="twin", scope="module", params=sorted(Expected.TWINS))
def fixture_twin(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Tuple[str, Path]:
    """One household's second January week at 900 s, run once for every test of this module.

    Returns:
        The setup's name and its result directory.
    """
    setup: str = request.param
    return setup, run_household(tmp_path_factory.mktemp(setup), setup)


def report_of(results: Path) -> Dict[str, Any]:
    """The run's balance report."""
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    return report


def closes_in_every_step(entry: Dict[str, Any]) -> None:
    """Assert that a component's balance closes over the run and in every step."""
    assert entry["verdict"] == "closes" and entry["failing_steps"] == 0 and entry["worst_step"] is None, entry
    assert abs(entry["residual_kwh"]) <= 1e-6 * max(1.0, entry["throughput_kwh"])


@pytest.mark.extendedbase2
def test_the_buffer_declares_its_loops_loss_and_stored_heat_and_closes(twin: Tuple[str, Path]) -> None:
    """The generator's loop in, the distribution loop out, the standby loss and the stored change (§5.1)."""
    setup, results = twin
    generator, _ = Expected.TWINS[setup]
    entry = balance_entry(results, "heating-Buffer")
    closes_in_every_step(entry)
    # A loop can declare two faces at once. An air-source heat pump that defrosts draws heat back out of the buffer,
    # so the generator loop declares its cooling face beside its space-heating face; port_roles collapses the two
    # entries of one output into one, so compare the full set of (output, role, carrier) faces.
    expected_faces = {
        (Expected.SPACE_HEATING_LOOP[generator], "consumption", "space_heating_heat"),
        (Expected.DISTRIBUTION_LOOP, "production", "space_heating_heat"),
        ("HeatToHeatedZoneInWatt", "production", "room_heat"),
        ("HeatLossInWatt", "loss", "space_heating_heat"),
        ("ThermalEnergyIncreaseInStorage", "stored_change", "space_heating_heat"),
    }
    if generator == "heating-HeatPump":
        expected_faces.add((Expected.SPACE_HEATING_LOOP[generator], "production", "cooling"))
    assert {(port["output"], port["role"], port["carrier"]) for port in entry["ports"]} == expected_faces
    peers = {port["output"]: (port["peer_kind"], port["peer"]) for port in entry["ports"]}
    assert peers[Expected.SPACE_HEATING_LOOP[generator]] == ("component", generator)
    assert peers[Expected.DISTRIBUTION_LOOP] == ("component", "HeatDistributionSystem")
    # the twins stand on a row with an unheated cellar: the loss leaves the house, and the building reads the idle
    # output of the heat into its heated zone
    assert peers["HeatLossInWatt"] == ("boundary", "heat loss to outdoors")
    assert peers["HeatToHeatedZoneInWatt"] == ("component", "Building")
    # a week in January: the generator charges, the distribution draws, the buffer loses
    assert entry["consumption_kwh"] > 10.0 and entry["production_kwh"] > 10.0 and entry["loss_kwh"] > 0.0


@pytest.mark.extendedbase2
def test_the_hot_water_tank_declares_its_loops_taps_loss_and_stored_heat_and_closes(twin: Tuple[str, Path]) -> None:
    """Every charging loop in, the hot water drawn at the taps out to its boundary node, loss and stored change."""
    setup, results = twin
    _, charging = Expected.TWINS[setup]
    entry = balance_entry(results, "dhw-DHWStorage")
    closes_in_every_step(entry)
    expected = {Expected.HOT_WATER_LOOP[generator]: ("consumption", "domestic_hot_water_heat") for generator in charging}
    expected.update(
        {
            "ThermalPowerConsumptionDHW": ("production", "domestic_hot_water_heat"),
            "HeatToHeatedZoneInWatt": ("production", "room_heat"),
            "HeatLossInWatt": ("loss", "domestic_hot_water_heat"),
            "ThermalEnergyIncreaseInStorage": ("stored_change", "domestic_hot_water_heat"),
        }
    )
    assert port_roles(entry) == expected
    peers = {port["output"]: (port["peer_kind"], port["peer"]) for port in entry["ports"]}
    assert peers["ThermalPowerConsumptionDHW"] == ("boundary", "hot water drawn at the taps")
    for generator in charging:
        assert peers[Expected.HOT_WATER_LOOP[generator]] == ("component", generator)
    assert entry["production_kwh"] > 1.0


@pytest.mark.extendedbase2
def test_the_distribution_system_takes_the_buffer_s_loop_and_heats_the_building(twin: Tuple[str, Path]) -> None:
    """Behind a buffer the distribution system books this step's loop and gives it to the building and its pipe water.

    Its signed heat is booked in its two directions: heating out to the building, and the heat its cooling mode takes
    from the building in.
    """
    _, results = twin
    entry = balance_entry(results, "HeatDistributionSystem")
    closes_in_every_step(entry)
    assert port_roles(entry) == {
        Expected.DISTRIBUTION_LOOP: ("consumption", "space_heating_heat"),
        "HeatDeliveredInWatt": ("production", "space_heating_heat"),
        "HeatDrawnForCoolingInWatt": ("consumption", "cooling"),
        "ThermalEnergyIncreaseInPipeWater": ("stored_change", "space_heating_heat"),
    }
    peers = {port["output"]: (port["peer_kind"], port["peer"]) for port in entry["ports"]}
    # the building reads both directions through its input ports HeatReceivedInWatt and HeatRemovedByCoolingInWatt
    assert peers == {
        Expected.DISTRIBUTION_LOOP: ("component", "heating-Buffer"),
        "HeatDeliveredInWatt": ("component", "Building"),
        "HeatDrawnForCoolingInWatt": ("component", "Building"),
        "ThermalEnergyIncreaseInPipeWater": ("store", "HeatDistributionSystem · stored"),
    }
    assert entry["production_kwh"] > 10.0


@pytest.mark.extendedbase2
def test_the_distribution_loop_statistics_show_the_floor_heating_design_supply(twin: Tuple[str, Path]) -> None:
    """The week's distribution loop carries the floor heating's 35 °C limit and no other loop declares one."""
    setup, results = twin
    loops = report_of(results)["statistics"]["loops"]
    entry = loops[Expected.DISTRIBUTION_LOOP]
    assert (entry["supplier"], entry["receiver"], entry["carrier"]) == (
        "heating-Buffer",
        "HeatDistributionSystem",
        "space_heating_heat",
    )
    assert set(entry["columns"]) == {"mass_flow", "supply_temperature", "return_temperature"}
    assert entry["columns"]["mass_flow"] == "HeatDistributionSystem.WaterMassFlowHDS"
    assert entry["design_supply_limit_in_celsius"] == 35.0
    assert entry["design_limit_source"] == "FLOORHEATING design point 35.0/28.0 °C"
    assert entry["steps_with_flow"] > 0
    assert entry["hours_with_flow"] == pytest.approx(entry["steps_with_flow"] * 0.25)
    assert 0.0 < entry["hours_with_flow"] <= 168.0
    assert 0.0 <= entry["hours_above_design_supply"] <= entry["hours_with_flow"]
    assert entry["supply_mean_flow_weighted_in_celsius"] <= entry["supply_p99_flow_weighted_in_celsius"]
    # only the heat pump, which takes heat out of the buffer to defrost, has cooling steps
    cooling_loops = {label for label, other in loops.items() if "cooling" in other}
    assert cooling_loops == ({Expected.SPACE_HEATING_LOOP["heating-HeatPump"]} if "heatpump" in setup else set())
    limit_keys = {"design_supply_limit_in_celsius", "design_limit_source", "hours_above_design_supply"}
    assert all(not limit_keys & set(other) for label, other in loops.items() if label != Expected.DISTRIBUTION_LOOP)


@pytest.mark.extendedbase2
def test_every_loop_is_one_link_whose_ends_book_the_same_heat(twin: Tuple[str, Path]) -> None:
    """Both ends of a loop derive its heat from the same three outputs: sent equals received to the last bit."""
    setup, results = twin
    generator, charging = Expected.TWINS[setup]
    links = {(link["sender"], link["receiver"], link["carrier"]): link for link in report_of(results)["links"]}
    loops: List[Tuple[str, str, str]] = [
        (generator, "heating-Buffer", "space_heating_heat"),
        ("heating-Buffer", "HeatDistributionSystem", "space_heating_heat"),
    ] + [(name, "dhw-DHWStorage", "domestic_hot_water_heat") for name in charging]
    for key in loops:
        link = links[key]
        assert link["verdict"] == "closes" and link["sent_kwh"] == link["received_kwh"], link
    assert not report_of(results)["loop_faults"]


@pytest.mark.extendedbase2
def test_the_connected_diagram_runs_from_the_generators_through_the_storages(twin: Tuple[str, Path]) -> None:
    """Generator to buffer to distribution to the building, generator to tank to the taps, losses outdoors."""
    setup, results = twin
    generator, charging = Expected.TWINS[setup]
    links = overall_links(results)
    expected: Set[Tuple[str, str, str]] = {
        ("space_heating_heat", generator, "heating-Buffer"),
        ("space_heating_heat", "heating-Buffer", "HeatDistributionSystem"),
        ("space_heating_heat", "HeatDistributionSystem", "Building"),
        ("space_heating_heat", "heating-Buffer", "heating-Buffer · HeatLossInWatt"),
        ("space_heating_heat", "heating-Buffer · HeatLossInWatt", "heat loss to outdoors"),
        ("domestic_hot_water_heat", "dhw-DHWStorage", "hot water drawn at the taps"),
        ("domestic_hot_water_heat", "dhw-DHWStorage", "dhw-DHWStorage · HeatLossInWatt"),
        ("domestic_hot_water_heat", "dhw-DHWStorage · HeatLossInWatt", "heat loss to outdoors"),
    }
    expected |= {("domestic_hot_water_heat", name, "dhw-DHWStorage") for name in charging if name != "solar-Collector"}
    assert expected <= links, sorted(expected - links)
    nodes = {node for _, source, target in links for node in (source, target)}
    assert not {
        "undeclared: heating-Buffer",
        "undeclared: dhw-DHWStorage",
        "undeclared: HeatDistributionSystem",
    } & nodes
    assert "unaccounted" not in nodes


@pytest.mark.extendedbase2
@pytest.mark.parametrize("setup", Expected.WITHOUT_BUFFER)
def test_without_a_buffer_the_distribution_system_takes_the_generator_s_loop_and_closes(
    setup: str, tmp_path: Path
) -> None:
    """The district-heating and the boiler house close every component and link without any undeclared node.

    ``HeatDistribution`` models its pipe water with :class:`hisim.components.heat_distribution_system.pipe_water_node.PipeWaterNode`
    and declares its fluid loop, emitter delivery and pipe-water ``stored_change`` port (hisim-pnw7,
    hisim-boiler-circuit-flow-gap-g2mx). Every component and link closes per step, no component is undeclared, and the
    distribution loop still declares the floor heating's design supply.
    """
    results = run_household(tmp_path, setup)
    report = report_of(results)
    distribution = "hds" if setup == "gas_boiler_household" else "HeatDistributionSystem"
    assert not report["undeclared"]
    assert not report["loop_faults"]
    assert report["verdict"] == "closes"
    hds_entry = balance_entry(results, distribution)
    closes_in_every_step(hds_entry)
    assert port_roles(hds_entry) == {
        f"loop {distribution}.WaterMassFlowHDS": ("consumption", "space_heating_heat"),
        "HeatDeliveredInWatt": ("production", "space_heating_heat"),
        "HeatDrawnForCoolingInWatt": ("consumption", "cooling"),
        "ThermalEnergyIncreaseInPipeWater": ("stored_change", "space_heating_heat"),
    }
    generator = "boiler" if setup == "gas_boiler_household" else "heating-Generator"
    links = overall_links(results)
    assert ("space_heating_heat", generator, distribution) in links
    assert ("space_heating_heat", distribution, "building" if setup == "gas_boiler_household" else "Building") in links
    entry = report["statistics"]["loops"][f"loop {distribution}.WaterMassFlowHDS"]
    assert (entry["supplier"], entry["receiver"]) == (generator, distribution)
    assert entry["design_supply_limit_in_celsius"] == 35.0
    assert entry["design_limit_source"] == "FLOORHEATING design point 35.0/28.0 °C"
    assert 0.0 <= entry["hours_above_design_supply"] <= entry["hours_with_flow"]
    if setup == "household_district_heating_building_sizer":
        closes_in_every_step(balance_entry(results, "dhw-DHWStorage"))
        assert ("domestic_hot_water_heat", "heating-Generator", "dhw-DHWStorage") in links


@pytest.mark.extendedbase2
def test_a_buffered_heating_only_house_closes_when_warm_pipe_water_starts_on_a_colder_buffer(tmp_path: Path) -> None:
    """Catches AR-11 failing or room cooling appearing when standing pipe water gives heat back to a cooled buffer.

    In early June at 900 s, after days without heating, the gas house's badly insulated buffer cools slightly below its
    standing pipe water; when the pump restarts, the pipe water returns a small amount of heat to the buffer with zero room cooling,
    zero loop faults and a closing balance.
    """
    results = run_household(
        tmp_path,
        "household_gas_building_sizer",
        start="2021-06-04",
        end="2021-06-13",
        seconds_per_timestep=900,
        config_overrides={"heating-Buffer": {"heat_transfer_coefficient_in_watt_per_m2_per_kelvin": 2.0}},
    )
    report = report_of(results)
    assert report["verdict"] == "closes" and not report["loop_faults"]
    hds_entry = balance_entry(results, "HeatDistributionSystem")
    closes_in_every_step(hds_entry)
    room_cooling_ports = [port for port in hds_entry["ports"] if port["output"] == "HeatDrawnForCoolingInWatt"]
    assert len(room_cooling_ports) == 1 and room_cooling_ports[0]["total_kwh"] == 0.0
    distribution = report["statistics"]["loops"][Expected.DISTRIBUTION_LOOP]
    assert "cooling" in distribution and distribution["cooling"]["steps_with_flow"] == 1
    cooling_links = [
        link
        for link in report["links"]
        if (link["sender"], link["receiver"], link["carrier"]) == ("HeatDistributionSystem", "heating-Buffer", "cooling")
    ]
    assert len(cooling_links) == 1
    assert cooling_links[0]["verdict"] == "closes" and cooling_links[0]["sent_kwh"] == cooling_links[0]["received_kwh"]
    # Pipe water at ~18.9 °C returning to a slightly cooler buffer returns only a few Wh, far below a kWh.
    assert 0.0 < cooling_links[0]["sent_kwh"] < 0.01
