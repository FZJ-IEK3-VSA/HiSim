"""Unit tests for the ``cooling_subsystem`` Sankey view, cooling-share attribution, and validation faults."""

from typing import Any, Dict, List, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.energy_port import EnergyPort
from hisim.postprocessing.energy_balance.sankey import EdgeKind, SankeyDiagram, SankeyLink
from tests.test_energy_balance import (
    CONSUMPTION,
    ELECTRICITY,
    LOSS,
    PRODUCTION,
    SH,
    SOLAR,
    STORED,
    Column,
    Meter,
    flows,
    report,
    wired_input,
)

pytestmark = pytest.mark.base


def summed_flows(diagram: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """Return a diagram's link values by ``(source, target)``, summing parallel links."""
    names = [node["name"] for node in diagram["nodes"]]
    totals: Dict[Tuple[str, str], float] = {}
    for link in diagram["links"]:
        pair = (names[link["source"]], names[link["target"]])
        totals[pair] = totals.get(pair, 0.0) + link["value_kwh"]
    return totals


def test_the_cooling_carrier_filter_and_the_cooling_subsystem_view_are_separate() -> None:
    """``cooling`` stays the pure COOLING filter; ``cooling_subsystem`` adds marked cooling electricity and rejection.

    The chiller, whose component name itself contains "Cooling", takes 3 kWh of cooling from the building, draws
    1 kWh on a cooling-only electricity port and 0.5 kWh on a hot-water electricity port, and rejects 4 kWh to the
    ambient sink; the heater's 2 kWh of electricity is no part of the cooling subsystem. Catches a repurposed
    ``cooling`` key, a cooling subsystem that drops electricity or ambient heat, a label-based match that takes the
    hot-water port too, and a fallback that takes every electricity port of the device.
    """
    cooling = lt.EnergyBalanceCarrier.COOLING
    columns: List[Column] = [
        ("Building", "CoolingOut", lt.Units.KWH, EnergyPort(PRODUCTION, cooling), [3.0]),
        ("Building", "SolarGain", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [3.0]),
        (
            "CoolingChiller",
            "PowerForCooling",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_only=True),
            [1.0],
        ),
        ("CoolingChiller", "PowerDHW", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.5]),
        (
            "CoolingChiller",
            "HeatToAmbient",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            [4.0],
        ),
        ("Heater", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [14000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "CoolingChiller": [wired_input("CoolingIn", "Building", "CoolingOut", EnergyPort(CONSUMPTION, cooling))],
        "Meter": [
            wired_input("CoolingPower", "CoolingChiller", "PowerForCooling"),
            wired_input("DhwPower", "CoolingChiller", "PowerDHW"),
            wired_input("HeaterPower", "Heater", "Power"),
        ],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    diagrams = balance_report.sankeys()
    assert flows(diagrams["cooling"]) == {("Building", "CoolingChiller"): pytest.approx(3.0)}
    assert summed_flows(diagrams["cooling_subsystem"]) == {
        ("Building", "CoolingChiller"): pytest.approx(3.0),
        ("Meter", "CoolingChiller"): pytest.approx(1.0),
        ("CoolingChiller", "ambient heat sink"): pytest.approx(4.0),
    }


def test_a_shared_electricity_port_enters_the_cooling_subsystem_at_its_cooling_share() -> None:
    """A reversible device draws 2.5 kWh shared electricity, 1 kWh of it for cooling: the subsystem shows 1 kWh.

    Catches a cooling subsystem using the shared port's whole heating-and-cooling electricity (which would show an
    unexplained inflow and a wrong EER), and the balance or electricity filter losing the shared flow.
    """
    cooling = lt.EnergyBalanceCarrier.COOLING
    columns: List[Column] = [
        ("Building", "CoolingOut", lt.Units.KWH, EnergyPort(PRODUCTION, cooling), [3.0]),
        ("Building", "SolarGain", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [3.0]),
        (
            "SharedCoolingDevice",
            "Power",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="PowerForCooling"),
            [2.5],
        ),
        ("SharedCoolingDevice", "PowerForCooling", lt.Units.KWH, None, [1.0]),
        ("SharedCoolingDevice", "HeatDelivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [1.5]),
        (
            "SharedCoolingDevice",
            "HeatToAmbient",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            [4.0],
        ),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [10000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "SharedCoolingDevice": [wired_input("CoolingIn", "Building", "CoolingOut", EnergyPort(CONSUMPTION, cooling))],
        "Meter": [wired_input("Power", "SharedCoolingDevice", "Power")],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    diagrams = balance_report.sankeys()
    assert summed_flows(diagrams["electricity"])[("Meter", "SharedCoolingDevice")] == pytest.approx(2.5)
    assert summed_flows(diagrams["cooling_subsystem"]) == {
        ("Building", "SharedCoolingDevice"): pytest.approx(3.0),
        ("Meter", "SharedCoolingDevice"): pytest.approx(1.0),
        ("SharedCoolingDevice", "ambient heat sink"): pytest.approx(4.0),
    }


def test_passive_brine_cooling_shows_only_its_cooling_brine_pump_share_not_all_device_electricity() -> None:
    """A passive brine heat pump has 0 kWh active-cooling electricity; the view must not fall back to all electricity.

    The device draws 0 kWh on its active-cooling port, 0.5 kWh on the shared brine pump of which 0.1 kWh is while
    cooling, and 3.2 kWh for space heating, hot water and the heating rod. Catches a label or all-electricity fallback
    that would put 3.7 kWh of inflow into the cooling subsystem beside 3 kWh of cooling and show a wrong EER.
    """
    cooling = lt.EnergyBalanceCarrier.COOLING
    columns: List[Column] = [
        ("Building", "CoolingOut", lt.Units.KWH, EnergyPort(PRODUCTION, cooling), [3.0]),
        ("Building", "SolarGain", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [3.0]),
        (
            "PassiveCoolingHeatPump",
            "PowerForCooling",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_only=True),
            [0.0],
        ),
        (
            "PassiveCoolingHeatPump",
            "PowerBrinePump",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="PowerBrinePumpForCooling"),
            [0.5],
        ),
        ("PassiveCoolingHeatPump", "PowerBrinePumpForCooling", lt.Units.KWH, None, [0.1]),
        ("PassiveCoolingHeatPump", "PowerSH", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("PassiveCoolingHeatPump", "PowerDHW", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [1.0]),
        ("PassiveCoolingHeatPump", "PowerRod", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.2]),
        (
            "PassiveCoolingHeatPump",
            "HeatToAmbient",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            [3.1],
        ),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [14800.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "PassiveCoolingHeatPump": [
            wired_input("CoolingIn", "Building", "CoolingOut", EnergyPort(CONSUMPTION, cooling))
        ],
        "Meter": [
            wired_input("CoolingPower", "PassiveCoolingHeatPump", "PowerForCooling"),
            wired_input("BrinePump", "PassiveCoolingHeatPump", "PowerBrinePump"),
            wired_input("HeatingPower", "PassiveCoolingHeatPump", "PowerSH"),
            wired_input("DhwPower", "PassiveCoolingHeatPump", "PowerDHW"),
            wired_input("RodPower", "PassiveCoolingHeatPump", "PowerRod"),
        ],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    assert summed_flows(balance_report.sankeys()["cooling_subsystem"]) == {
        ("Building", "PassiveCoolingHeatPump"): pytest.approx(3.0),
        ("Meter", "PassiveCoolingHeatPump"): pytest.approx(0.1),
        ("PassiveCoolingHeatPump", "ambient heat sink"): pytest.approx(3.1),
    }


def test_loss_port_with_cooling_share_output_closes_both_hops_in_cooling_subsystem() -> None:
    """An electricity ``LOSS`` port with ``cooling_share_output`` puts both loss hops at the cooling share.

    Models a heat pump whose start-up loss totals 0.6 kWh across heating and cooling (0.2 kWh in cooling steps):
    ``cooling_subsystem`` draws both ``HeatPump -> HeatPump · StartUpLoss`` and
    ``HeatPump · StartUpLoss -> heat loss to outdoors`` at 0.2 kWh so both the heat pump and its loss node close.
    """
    cooling = lt.EnergyBalanceCarrier.COOLING
    columns: List[Column] = [
        ("Building", "CoolingOut", lt.Units.KWH, EnergyPort(PRODUCTION, cooling), [3.0]),
        ("Building", "SolarGain", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [3.0]),
        (
            "HeatPump",
            "PowerForCooling",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_only=True),
            [1.2],
        ),
        ("HeatPump", "PowerSH", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("HeatPump", "HeatDelivered", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [1.6]),
        (
            "HeatPump",
            "StartUpLoss",
            lt.Units.KWH,
            EnergyPort(LOSS, ELECTRICITY, cooling_share_output="StartUpLossForCooling"),
            [0.6],
        ),
        ("HeatPump", "StartUpLossForCooling", lt.Units.KWH, None, [0.2]),
        (
            "HeatPump",
            "HeatToAmbient",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, lt.EnergyBalanceCarrier.AMBIENT_HEAT),
            [4.0],
        ),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [12800.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "HeatPump": [wired_input("CoolingIn", "Building", "CoolingOut", EnergyPort(CONSUMPTION, cooling))],
        "Meter": [
            wired_input("CoolingPower", "HeatPump", "PowerForCooling"),
            wired_input("HeatingPower", "HeatPump", "PowerSH"),
        ],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    subsystem = summed_flows(balance_report.sankeys()["cooling_subsystem"])
    assert subsystem == {
        ("Building", "HeatPump"): pytest.approx(3.0),
        ("Meter", "HeatPump"): pytest.approx(1.2),
        ("HeatPump", "HeatPump · StartUpLoss"): pytest.approx(0.2),
        ("HeatPump · StartUpLoss", "heat loss to outdoors"): pytest.approx(0.2),
        ("HeatPump", "ambient heat sink"): pytest.approx(4.0),
    }


@pytest.mark.parametrize(
    ("role", "carrier", "cooling_only", "cooling_share_output", "pattern"),
    [
        (CONSUMPTION, SH, True, None, "electricity consumption or loss port"),
        (CONSUMPTION, lt.EnergyBalanceCarrier.COOLING, False, "CoolingShare", "electricity consumption or loss port"),
        (PRODUCTION, ELECTRICITY, True, None, "electricity consumption or loss port"),
        (STORED, ELECTRICITY, False, "CoolingShare", "electricity consumption or loss port"),
        (CONSUMPTION, ELECTRICITY, True, "CoolingShare", "cannot be cooling_only and name a cooling_share_output"),
        (CONSUMPTION, ELECTRICITY, False, "   ", "cooling_share_output must name an output"),
    ],
)
def test_energy_port_rejects_invalid_cooling_share_declarations(
    role: lt.EnergyRole,
    carrier: lt.EnergyBalanceCarrier,
    cooling_only: bool,
    cooling_share_output: str | None,
    pattern: str,
) -> None:
    """``EnergyPort.__post_init__`` refuses invalid carriers, roles, conflicting flags, and blank share names."""
    with pytest.raises(ValueError, match=pattern):
        EnergyPort(role, carrier, cooling_only=cooling_only, cooling_share_output=cooling_share_output)


@pytest.mark.parametrize(
    "port",
    [
        EnergyPort(CONSUMPTION, ELECTRICITY, cooling_only=True),
        EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="PowerForCooling"),
    ],
)
def test_energy_port_refuses_cooling_flags_on_an_input_port(port: EnergyPort) -> None:
    """``EnergyPort.check_fits_an_input`` refuses cooling electricity flags on an input channel."""
    with pytest.raises(ValueError, match="belongs on an output, not on an input"):
        port.check_fits_an_input("HeatPump", "PowerIn", lt.Units.WATT)


def test_missing_cooling_share_companion_records_reading_fault() -> None:
    """A port naming a ``cooling_share_output`` absent from the run records a reading fault."""
    columns: List[Column] = [
        (
            "AC",
            "Power",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="MissingCoolingPower"),
            [1.0],
        ),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [4000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {"Meter": [wired_input("Power", "AC", "Power")]}
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    assert len(balance_report.declared.column_faults) == 1
    fault = balance_report.declared.column_faults[0]
    assert fault.component == "AC"
    assert fault.port == "Power"
    assert "MissingCoolingPower" in fault.message


def test_mismatched_unit_cooling_share_companion_records_reading_fault() -> None:
    """A companion cooling-share output in a different unit from its parent port records a reading fault."""
    columns: List[Column] = [
        (
            "AC",
            "Power",
            lt.Units.WATT,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="PowerForCooling"),
            [1000.0],
        ),
        ("AC", "PowerForCooling", lt.Units.KWH, None, [0.25]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [1000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {"Meter": [wired_input("Power", "AC", "Power")]}
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    assert len(balance_report.declared.column_faults) == 1
    fault = balance_report.declared.column_faults[0]
    assert fault.component == "AC"
    assert fault.port == "Power"
    assert "not W" in fault.message


def test_ported_cooling_share_companion_records_reading_fault() -> None:
    """A companion cooling-share output that declares its own ``energy_port`` records a reading fault."""
    columns: List[Column] = [
        (
            "AC",
            "Power",
            lt.Units.KWH,
            EnergyPort(CONSUMPTION, ELECTRICITY, cooling_share_output="PowerForCooling"),
            [1.0],
        ),
        ("AC", "PowerForCooling", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [0.4]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [5600.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "Meter": [
            wired_input("Power", "AC", "Power"),
            wired_input("CoolingPower", "AC", "PowerForCooling"),
        ]
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    assert len(balance_report.declared.column_faults) == 1
    fault = balance_report.declared.column_faults[0]
    assert fault.component == "AC"
    assert fault.port == "PowerForCooling"
    assert "cannot declare an energy port of its own" in fault.message


def test_cooling_links_rejects_negative_cooling_share() -> None:
    """``SankeyDiagram.cooling_links`` raises ``ValueError`` when a cooling share is negative."""
    links = [
        SankeyLink("Building", "AC", 3.0, lt.EnergyBalanceCarrier.COOLING.value, "Cooling", EdgeKind.TRANSFER),
        SankeyLink(
            "Meter",
            "AC",
            1.0,
            ELECTRICITY.value,
            "Power",
            EdgeKind.METERED,
            cooling_kilowatt_hours=-0.5,
        ),
    ]
    with pytest.raises(ValueError, match="is negative"):
        SankeyDiagram.cooling_links(links)
