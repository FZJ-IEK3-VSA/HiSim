"""The three setups with a heat pump or an air conditioner that heats the building directly close their balance.

Complete Sankey spec, PR 5a. ``basic_household`` runs the generic heat pump, ``air_conditioned_house`` the air
conditioner, ``air_conditioner_household_building_sizer`` the same air conditioner without heating points, each feeding the building's
signed ``ThermalPowerDelivered`` without a water loop. Each device now declares its ports: the electricity it draws, the
heat it delivers while heating and the heat it draws from the building while cooling (two non-negative outputs,
decision D20 of ``roadmap/fluid_loops_spec.md``), and the outside air as its source while heating and its sink while
cooling, linked to the "ambient heat source" and the "ambient heat sink" boundary nodes (owner decision Q-M of
``roadmap/complete_energy_sankeys_spec.md``).

The building reads both heat outputs through its input ports ``HeatReceivedInWatt`` and
``HeatRemovedByCoolingInWatt`` (decision D9), wired by each setup, so the device's heat links to the building. The
electricity meter of each setup reads the device's electricity port (bead hisim-meter-bought-carriers-lyfl gave the
third setup its meter), so no port is unmetered. Since the weather is exempt (PR 5d) no component of the run is
undeclared, so the metering rule is enforced (owner decision Q-H).

The second January week of 2021 (heating) and the first full July week (cooling: the unit that only cools runs in
80 of its steps) at 900 s, each run once per module: the run finishing proves every declared balance closes; the tests
read its report.
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, Set, Tuple

import pytest

from tests.test_energy_balance_generators import balance_entry, port_roles, run_household


class Expected:
    """What the three setups must show: the device of each, its ports and the ports the building does not read yet."""

    #: The setups of the spec's §9, row PR 5a, each with its device's component name.
    DEVICES: ClassVar[Dict[str, str]] = {
        "basic_household": "HeatPump",
        "air_conditioned_house": "AirConditioner",
        "air_conditioner_household_building_sizer": "cooling-AirConditioner",
    }

    #: The electricity meter's component name in each setup.
    METERS: ClassVar[Dict[str, str]] = {
        "basic_household": "ElectricityMeter",
        "air_conditioned_house": "ElectricityMeter",
        "air_conditioner_household_building_sizer": "grid-ElectricityMeter",
    }

    #: The two weeks as ``name -> (first day, day after the last)``.
    WEEKS: ClassVar[Dict[str, Tuple[str, str]]] = {
        "january": ("2021-01-10", "2021-01-17"),
        "july": ("2021-07-05", "2021-07-12"),
    }

    #: The device ports of each setup as ``output -> (role, carrier)``.
    PORTS: ClassVar[Dict[str, Dict[str, Tuple[str, str]]]] = {
        "basic_household": {
            "ElectricityOutput": ("consumption", "electricity"),
            "Heating": ("production", "space_heating_heat"),
            "HeatDrawnForCoolingInWatt": ("consumption", "cooling"),
            "HeatFromAmbientInWatt": ("consumption", "ambient_heat"),
            "HeatToAmbientInWatt": ("production", "ambient_heat"),
        },
        "air_conditioned_house": {
            "ElectricalPowerConsumption": ("consumption", "electricity"),
            "HeatDeliveredInWatt": ("production", "space_heating_heat"),
            "HeatDrawnForCoolingInWatt": ("consumption", "cooling"),
            "HeatFromAmbientInWatt": ("consumption", "ambient_heat"),
            "HeatToAmbientInWatt": ("production", "ambient_heat"),
        },
        "air_conditioner_household_building_sizer": {
            "ElectricalPowerConsumption": ("consumption", "electricity"),
            "HeatDeliveredInWatt": ("production", "space_heating_heat"),
            "HeatDrawnForCoolingInWatt": ("consumption", "cooling"),
            "HeatFromAmbientInWatt": ("consumption", "ambient_heat"),
            "HeatToAmbientInWatt": ("production", "ambient_heat"),
        },
    }

    #: The output of each device's electricity and of its heat to the building.
    ELECTRICITY: ClassVar[Dict[str, str]] = {
        "basic_household": "ElectricityOutput",
        "air_conditioned_house": "ElectricalPowerConsumption",
        "air_conditioner_household_building_sizer": "ElectricalPowerConsumption",
    }
    HEATING: ClassVar[Dict[str, str]] = {"basic_household": "Heating", "air_conditioned_house": "HeatDeliveredInWatt"}


@pytest.fixture(
    name="week_results",
    scope="module",
    params=[(setup, week) for setup in Expected.DEVICES for week in Expected.WEEKS],
    ids=lambda param: f"{param[0]}-{param[1]}",
)
def fixture_week_results(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Tuple[str, str, Path]:
    """One setup's week at 900 s, run once for every test of this module.

    Returns:
        The setup's name, the week's name and the result directory.
    """
    setup, week = request.param
    start, end = Expected.WEEKS[week]
    return setup, week, run_household(tmp_path_factory.mktemp(f"{setup}_{week}"), setup, start=start, end=end)


@pytest.fixture(name="mixed_week_results", scope="module")
def fixture_mixed_week_results(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The air-conditioned household over 28 Apr-15 May 2021 at 3600 s, straddling heating and cooling seasons."""
    return run_household(
        tmp_path_factory.mktemp("air_conditioned_house_mixed"),
        "air_conditioned_house",
        start="2021-04-28",
        end="2021-05-15",
        seconds_per_timestep=3600,
    )


def report_of(results: Path) -> Dict[str, Any]:
    """The run's balance report."""
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    return report


def totals_of(entry: Dict[str, Any]) -> Dict[str, float]:
    """A component's ports as ``output -> total over the run in kWh``."""
    return {port["output"]: port["total_kwh"] for port in entry["ports"]}


def diagrams_of(results: Path) -> Dict[str, Any]:
    """The run's Sankey views."""
    diagrams: Dict[str, Any] = json.loads(
        (results / "energy_sankeys" / "energy_sankey.json").read_text(encoding="utf-8")
    )
    return diagrams


def summed_flows(diagram: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """A view's links by ``(source, target)``, summing parallel links such as several electricity ports."""
    names = [node["name"] for node in diagram["nodes"]]
    totals: Dict[Tuple[str, str], float] = {}
    for link in diagram["links"]:
        pair = (names[link["source"]], names[link["target"]])
        totals[pair] = totals.get(pair, 0.0) + link["value_kwh"]
    return totals


def cooling_device_residual(cooling: float, electricity: float, rejected: float) -> float:
    """The cooling device's node residual in the cooling-subsystem view, in kWh: cooling plus electricity minus rejection."""
    return cooling + electricity - rejected


@pytest.mark.extendedbase2
def test_the_device_declares_its_ports_and_closes_in_every_step(week_results: Tuple[str, str, Path]) -> None:
    """Each device declares the ports of PR 5a and closes to 1e-9 kWh in every step, and no port's total is negative.

    Catches a port of the wrong role or carrier, an ambient-heat output that misses the electricity (a cooling device
    rejects what it draws plus what drives it), and an output published with the wrong sign.
    """
    setup, _, results = week_results
    device = Expected.DEVICES[setup]
    entry = balance_entry(results, device)
    assert entry["verdict"] == "closes" and entry["worst_step"] is None, device
    assert abs(entry["residual_kwh"]) <= 1e-9, device
    assert port_roles(entry) == Expected.PORTS[setup]
    assert all(total >= 0.0 for total in totals_of(entry).values())


@pytest.mark.extendedbase2
def test_the_device_heats_in_january_and_cools_in_july_at_a_physical_efficiency(week_results: Tuple[str, str, Path]) -> None:
    """In January the heat pump and the air conditioner heat; in July every device cools, at a ratio above 1.

    Catches a week that exercises only one direction (so that the other's ports would pass at zero), heat delivered
    from no electricity, and cooling rejected to the air without the electricity that drives it.
    """
    setup, week, results = week_results
    totals = totals_of(balance_entry(results, Expected.DEVICES[setup]))
    electricity = totals[Expected.ELECTRICITY[setup]]
    if week == "january" and setup in Expected.HEATING:
        heating = totals[Expected.HEATING[setup]]
        assert heating > 100.0 and totals["HeatDrawnForCoolingInWatt"] == 0.0
        assert 1.0 < heating / electricity < 10.0
    if week == "july":
        cooling = totals["HeatDrawnForCoolingInWatt"]
        assert cooling > 10.0
        assert totals["HeatToAmbientInWatt"] > cooling


@pytest.mark.extendedbase2
def test_the_electricity_meter_reads_the_device_and_the_building_reads_its_heat(week_results: Tuple[str, str, Path]) -> None:
    """The meter reads the device's electricity, and the building's input ports read its heat to and from the building.

    The meter is the electricity port's peer also in a week in which the device never runs (the unit that only cools,
    in January). Catches an electricity port linked to a controller or left unmetered, a heat port linked to anything
    but the building, a setup that leaves one of the building's two inputs unwired, and a meter that publishes other
    than it reads once the device's port is declared.
    """
    setup, _, results = week_results
    device = Expected.DEVICES[setup]
    report = report_of(results)
    entry = balance_entry(results, device)
    peers = {port["output"]: port["peer"] for port in entry["ports"]}
    assert peers["HeatToAmbientInWatt"] == "ambient heat sink"
    building_heat: Set[str] = {"HeatDrawnForCoolingInWatt", *([Expected.HEATING[setup]] if setup in Expected.HEATING else [])}
    unlinked = {port["output"] for port in report["unlinked"] if port["component"] == device}
    unmetered = report["unmetered"]
    assert unmetered["enforced"] is True and not report["undeclared"]
    assert {output: peers[output] for output in building_heat} == {output: "Building" for output in building_heat}
    assert "Building" not in {item["component"] for item in report["undeclared"]}
    assert not unlinked
    assert peers[Expected.ELECTRICITY[setup]] == Expected.METERS[setup]
    if "HeatFromAmbientInWatt" in peers:
        assert peers["HeatFromAmbientInWatt"] == "ambient heat source"
    assert not unmetered["ports"]
    (meter,) = report["meters"]
    assert meter["verdict"] == "agrees" and meter["failing_steps"] == 0


@pytest.mark.extendedbase2
def test_the_cooling_subsystem_view_closes_and_shows_cooling_electricity_and_eer(
    week_results: Tuple[str, str, Path],
) -> None:
    """In July the cooling-subsystem view shows the device's cooling, cooling electricity and rejection, and closes.

    Checks the named air_conditioned_house twin beside the other two cooling setups: the device node residual
    (cooling plus cooling electricity minus ambient rejection) is within the balance tolerance, the electricity is
    the cooling share from the meter, and the seasonal EER (cooling over electricity) is above 1 and equals the width
    ratio. In January no cooling runs, so the additive cooling_subsystem view is absent while the pure ``cooling``
    key would still be the carrier filter. Catches a cooling view that repurposes ``cooling``, drops electricity or
    rejection, or fails to close on the recorded twin.
    """
    setup, week, results = week_results
    diagrams = diagrams_of(results)
    if week != "july":
        assert "cooling_subsystem" not in diagrams
        return
    device = Expected.DEVICES[setup]
    totals = totals_of(balance_entry(results, device))
    view_flows = summed_flows(diagrams["cooling_subsystem"])
    cooling = view_flows[("Building", device)]
    electricity = view_flows[(Expected.METERS[setup], device)]
    rejected = view_flows[(device, "ambient heat sink")]
    assert cooling > 10.0
    assert rejected > cooling
    assert electricity > 0.0
    assert cooling == pytest.approx(totals["HeatDrawnForCoolingInWatt"], rel=1e-9)
    assert rejected == pytest.approx(totals["HeatToAmbientInWatt"], rel=1e-9)
    throughput = cooling + electricity + rejected
    assert abs(cooling_device_residual(cooling, electricity, rejected)) <= max(1e-6, 1e-3 * throughput)
    assert electricity / cooling > 0.0
    eer = cooling / electricity
    assert 1.0 < eer < 10.0
    assert all(link["carrier"] == "cooling" for link in diagrams["cooling"]["links"])


@pytest.mark.extendedbase2
def test_the_air_conditioner_s_cooling_view_uses_only_cooling_electricity_in_a_mixed_heating_and_cooling_week(
    mixed_week_results: Path,
) -> None:
    """A period that both heats and cools shows only the cooling share of the air conditioner's shared electricity.

    Over 28 Apr-15 May 2021 in Seville the heating season ends midway (cool late-April days below the heating limit
    followed by warm May days above it), so the air conditioner heats in some steps and cools in others. Its cooling
    electricity in the cooling-subsystem view equals the rejection minus the cooling it drew (the air conditioner
    rejects its drawn heat plus the electricity of the cooling step), is strictly below its whole-run
    ElectricityConsumption, and the device node closes within tolerance; the pure electricity view keeps the whole
    electricity. Catches a cooling view that uses the shared electricity port's whole heating-and-cooling total and so
    shows an unexplained inflow and a wrong seasonal EER.
    """
    results = mixed_week_results
    device = Expected.DEVICES["air_conditioned_house"]
    totals = totals_of(balance_entry(results, device))
    diagrams = diagrams_of(results)
    view_flows = summed_flows(diagrams["cooling_subsystem"])
    cooling = view_flows[("Building", device)]
    electricity = view_flows[(Expected.METERS["air_conditioned_house"], device)]
    rejected = view_flows[(device, "ambient heat sink")]
    assert totals["HeatDeliveredInWatt"] > 0.0 and cooling > 0.0
    assert rejected - cooling == pytest.approx(electricity, rel=1e-9)
    assert electricity < totals[Expected.ELECTRICITY["air_conditioned_house"]] * 0.99
    throughput = cooling + electricity + rejected
    assert abs(cooling_device_residual(cooling, electricity, rejected)) <= max(1e-6, 1e-3 * throughput)
    assert 1.0 < cooling / electricity < 10.0
    all_electricity = summed_flows(diagrams["electricity"])
    assert all_electricity[("ElectricityMeter", device)] == pytest.approx(
        totals[Expected.ELECTRICITY["air_conditioned_house"]], rel=1e-9
    )
    assert summed_flows(diagrams["cooling"]) == {("Building", device): pytest.approx(cooling)}
