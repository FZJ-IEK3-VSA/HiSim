"""Tests for the multi-carrier ``mobility`` Sankey view (bead hisim-cw22).

Unit tests (``base``) cover electric cars (net battery charge and net battery discharge), dedicated wallbox chargers
with losses, direct PV-to-battery transfers, diesel cars (direct supply and metered), mixed electric-and-diesel
fleets, runs without mobility links, HTML emission/thresholding, ``kinds=None`` inference, and unbalanced residuals.
Integration tests (``extendedbase2``) run one week of ``household_heatpump_car_building_sizer`` and verify that
``energy_sankey.json`` contains ``mobility`` with zero residual within tolerance on every mobility node and that
``mobility.html`` is written.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import pytest
from dataclasses_json import dataclass_json
from pylpg.lpgdata import ChargingStationSets

from hisim import component as cp, loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.components.advanced_ev_battery_bslib import CarBattery, CarBatteryConfig
from hisim.components.controller_l1_generic_ev_charge import ChargingStationConfig, L1Controller
from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
from hisim.components.generic_car import Car, CarConfig
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.setup_kind import SetupKind
from hisim.energy_port import EnergyPort
from hisim.postprocessing.energy_balance.sankey import EdgeKind, NodeKind, SankeyDiagram, SankeyLink
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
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
    report,
    wired_input,
)
from tests.test_energy_balance_generators import balance_entry, run_household


def link_flows(diagram: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """Return a diagram's link totals by ``(source, target)``, summing parallel links."""
    names = [node["name"] for node in diagram["nodes"]]
    totals: Dict[Tuple[str, str], float] = {}
    for link in diagram["links"]:
        pair = (names[link["source"]], names[link["target"]])
        totals[pair] = totals.get(pair, 0.0) + link["value_kwh"]
    return totals


def node_residuals(diagram: Dict[str, Any]) -> Dict[str, float]:
    """Return ``inflow - outflow`` in kWh for every component and loss node of ``diagram``."""
    names = [node["name"] for node in diagram["nodes"]]
    kinds = {node["name"]: node["kind"] for node in diagram["nodes"]}
    inflow: Dict[str, float] = {name: 0.0 for name in names}
    outflow: Dict[str, float] = {name: 0.0 for name in names}
    for link in diagram["links"]:
        outflow[names[link["source"]]] += link["value_kwh"]
        inflow[names[link["target"]]] += link["value_kwh"]
    return {
        name: inflow[name] - outflow[name]
        for name in names
        if kinds[name] in (NodeKind.COMPONENT.value, NodeKind.LOSS.value)
    }


@pytest.mark.base
def test_electric_car_mobility_view_isolates_car_chain_and_closes_every_node() -> None:
    """``mobility`` isolates the EV charging-to-driving chain from the house's other electricity devices.

    The house has a PV system, a stationary battery, a heater, and an electric car with its traction battery.
    ``mobility`` keeps ``Meter -> CarBattery``, both battery losses to ``heat loss to outdoors``, the battery's
    stored energy change, ``CarBattery -> Car``, and ``Car -> driving``, while leaving out PV, heater, house battery,
    and grid import/export. Pure carrier views (``vehicle_electricity``, ``driving``, ``electricity``) remain intact.
    """
    veh_el = lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY
    driving = lt.EnergyBalanceCarrier.DRIVING
    columns: List[Column] = [
        ("PV", "SunIn", lt.Units.KWH, EnergyPort(CONSUMPTION, SOLAR), [20.0]),
        ("PV", "Loss", lt.Units.KWH, EnergyPort(LOSS, SOLAR), [15.0]),
        ("PV", "AcOut", lt.Units.KWH, EnergyPort(PRODUCTION, ELECTRICITY), [5.0]),
        ("HouseBattery", "Charge", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("HouseBattery", "Stored", lt.Units.KWH, EnergyPort(STORED, ELECTRICITY), [2.0]),
        ("Heater", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [4.0]),
        ("Heater", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [4.0]),
        ("CarBattery", "Charge", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [10.0]),
        ("CarBattery", "InverterLoss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.7]),
        ("CarBattery", "CellLoss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.3]),
        ("CarBattery", "Stored", lt.Units.KWH, EnergyPort(STORED, ELECTRICITY), [1.0]),
        ("CarBattery", "Discharge", lt.Units.KWH, EnergyPort(PRODUCTION, veh_el), [8.0]),
        ("Car", "Driving", lt.Units.KWH, EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING), [8.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [44000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "Car": [wired_input("FromBattery", "CarBattery", "Discharge", EnergyPort(CONSUMPTION, veh_el))],
        "Meter": [
            wired_input("PV", "PV", "AcOut"),
            wired_input("HouseBat", "HouseBattery", "Charge"),
            wired_input("Heater", "Heater", "Power"),
            wired_input("CarBat", "CarBattery", "Charge"),
        ],
    }
    balance_report = report(columns, inputs=inputs, classes={"Meter": Meter})
    diagrams = balance_report.sankeys()

    assert "mobility" in diagrams
    assert "vehicle_electricity" in diagrams and "driving" in diagrams and "electricity" in diagrams
    assert link_flows(diagrams["vehicle_electricity"]) == {("CarBattery", "Car"): pytest.approx(8.0)}
    assert link_flows(diagrams["driving"]) == {("Car", "driving"): pytest.approx(8.0)}

    mobility = diagrams["mobility"]
    assert link_flows(mobility) == {
        ("Meter", "CarBattery"): pytest.approx(10.0),
        ("CarBattery", "CarBattery · InverterLoss"): pytest.approx(0.7),
        ("CarBattery · InverterLoss", "heat loss to outdoors"): pytest.approx(0.7),
        ("CarBattery", "CarBattery · CellLoss"): pytest.approx(0.3),
        ("CarBattery · CellLoss", "heat loss to outdoors"): pytest.approx(0.3),
        ("CarBattery", "CarBattery · stored"): pytest.approx(1.0),
        ("CarBattery", "Car"): pytest.approx(8.0),
        ("Car", "driving"): pytest.approx(8.0),
    }
    nodes = {node["name"] for node in mobility["nodes"]}
    assert not {"PV", "HouseBattery", "Heater", "grid import", "sun"} & nodes
    for name, residual in node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual}"


@pytest.mark.base
def test_electric_car_with_net_battery_discharge_includes_storage_inflow_and_closes() -> None:
    """When the car battery ends at a lower SOC than it started, ``CarBattery · stored -> CarBattery`` is included."""
    veh_el = lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY
    driving = lt.EnergyBalanceCarrier.DRIVING
    columns: List[Column] = [
        ("CarBattery", "Charge", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [6.0]),
        ("CarBattery", "InverterLoss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.5]),
        ("CarBattery", "Stored", lt.Units.KWH, EnergyPort(STORED, ELECTRICITY), [-2.0]),
        ("CarBattery", "Discharge", lt.Units.KWH, EnergyPort(PRODUCTION, veh_el), [7.5]),
        ("Car", "Driving", lt.Units.KWH, EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING), [7.5]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [24000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "Car": [wired_input("FromBattery", "CarBattery", "Discharge", EnergyPort(CONSUMPTION, veh_el))],
        "Meter": [wired_input("CarBat", "CarBattery", "Charge")],
    }
    mobility = report(columns, inputs=inputs, classes={"Meter": Meter}).sankeys()["mobility"]
    assert link_flows(mobility) == {
        ("Meter", "CarBattery"): pytest.approx(6.0),
        ("CarBattery · stored", "CarBattery"): pytest.approx(2.0),
        ("CarBattery", "CarBattery · InverterLoss"): pytest.approx(0.5),
        ("CarBattery · InverterLoss", "heat loss to outdoors"): pytest.approx(0.5),
        ("CarBattery", "Car"): pytest.approx(7.5),
        ("Car", "driving"): pytest.approx(7.5),
    }
    for name, residual in node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual}"


@pytest.mark.base
def test_electric_car_with_dedicated_wallbox_charger_includes_charger_and_excludes_pv_source() -> None:
    """A dedicated upstream wallbox (electricity in, electricity out to car battery only) is included with its losses.

    By contrast, a PV array wired directly to a car battery (solar in) is not pulled in as a mobility device: only
    its electricity transfer into the car battery appears, without sunlight or solar losses.
    """
    veh_el = lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY
    driving = lt.EnergyBalanceCarrier.DRIVING
    columns: List[Column] = [
        ("Wallbox", "GridIn", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [10.0]),
        ("Wallbox", "ChargerLoss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.5]),
        ("Wallbox", "ToCarBattery", lt.Units.KWH, EnergyPort(PRODUCTION, ELECTRICITY), [9.5]),
        ("CarBattery", "CellLoss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.5]),
        ("CarBattery", "Discharge", lt.Units.KWH, EnergyPort(PRODUCTION, veh_el), [9.0]),
        ("Car", "Driving", lt.Units.KWH, EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING), [9.0]),
        ("Heater", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [3.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [52000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "CarBattery": [wired_input("FromWallbox", "Wallbox", "ToCarBattery", EnergyPort(CONSUMPTION, ELECTRICITY))],
        "Car": [wired_input("FromBattery", "CarBattery", "Discharge", EnergyPort(CONSUMPTION, veh_el))],
        "Meter": [
            wired_input("Wallbox", "Wallbox", "GridIn"),
            wired_input("Heater", "Heater", "Power"),
        ],
    }
    mobility = report(columns, inputs=inputs, classes={"Meter": Meter}).sankeys()["mobility"]
    assert link_flows(mobility) == {
        ("Meter", "Wallbox"): pytest.approx(10.0),
        ("Wallbox", "Wallbox · ChargerLoss"): pytest.approx(0.5),
        ("Wallbox · ChargerLoss", "heat loss to outdoors"): pytest.approx(0.5),
        ("Wallbox", "CarBattery"): pytest.approx(9.5),
        ("CarBattery", "CarBattery · CellLoss"): pytest.approx(0.5),
        ("CarBattery · CellLoss", "heat loss to outdoors"): pytest.approx(0.5),
        ("CarBattery", "Car"): pytest.approx(9.0),
        ("Car", "driving"): pytest.approx(9.0),
    }
    for name, residual in node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual}"

    # Direct PV -> CarBattery transfer (without a meter): solar input and solar loss of PV stay outside mobility.
    pv_links = [
        SankeyLink("sun", "PV", 20.0, SOLAR.value, "PV.SunIn", EdgeKind.BOUNDARY),
        SankeyLink("PV", "PV · ModuleLoss", 15.0, SOLAR.value, "PV.Loss", EdgeKind.LOSS),
        SankeyLink("PV · ModuleLoss", "unconverted sunlight", 15.0, SOLAR.value, "PV.Loss", EdgeKind.LOSS),
        SankeyLink("PV", "CarBattery", 5.0, ELECTRICITY.value, "CarBattery.In", EdgeKind.TRANSFER),
        SankeyLink("CarBattery", "Car", 5.0, veh_el.value, "Car.In", EdgeKind.TRANSFER),
        SankeyLink("Car", "driving", 5.0, driving.value, "Car.Out", EdgeKind.BOUNDARY),
    ]
    pv_kinds = {
        "sun": NodeKind.BOUNDARY,
        "PV": NodeKind.COMPONENT,
        "PV · ModuleLoss": NodeKind.LOSS,
        "unconverted sunlight": NodeKind.BOUNDARY,
        "CarBattery": NodeKind.COMPONENT,
        "Car": NodeKind.COMPONENT,
        "driving": NodeKind.BOUNDARY,
    }
    selected = SankeyDiagram.mobility_links(pv_links, pv_kinds)
    assert [(link.source, link.target) for link in selected] == [
        ("PV", "CarBattery"),
        ("CarBattery", "Car"),
        ("Car", "driving"),
    ]


@pytest.mark.base
def test_diesel_car_mobility_view_shows_diesel_supply_losses_and_driving() -> None:
    """A diesel car writes ``mobility`` with diesel in, engine losses out, and driving out, closing every node."""
    diesel = lt.EnergyBalanceCarrier.DIESEL
    driving = lt.EnergyBalanceCarrier.DRIVING
    columns: List[Column] = [
        ("DieselCar", "DieselIn", lt.Units.KWH, EnergyPort(CONSUMPTION, diesel), [10.0]),
        ("DieselCar", "EngineLoss", lt.Units.KWH, EnergyPort(LOSS, diesel), [6.5]),
        (
            "DieselCar",
            "Driving",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING),
            [3.5],
        ),
        ("Heater", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [4.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [16000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {"Meter": [wired_input("Heater", "Heater", "Power")]}
    diagrams = report(columns, inputs=inputs, classes={"Meter": Meter}).sankeys()
    assert "diesel" in diagrams and "driving" in diagrams and "mobility" in diagrams
    mobility = diagrams["mobility"]
    assert link_flows(mobility) == {
        ("diesel supply", "DieselCar"): pytest.approx(10.0),
        ("DieselCar", "DieselCar · EngineLoss"): pytest.approx(6.5),
        ("DieselCar · EngineLoss", "heat loss to outdoors"): pytest.approx(6.5),
        ("DieselCar", "driving"): pytest.approx(3.5),
    }
    for name, residual in node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual}"

    # Also verify a metered diesel car (diesel supply -> DieselMeter -> DieselCar -> driving).
    metered_links = [
        SankeyLink("diesel supply", "DieselMeter", 12.0, diesel.value, "DieselMeter.In", EdgeKind.METER_BOUNDARY),
        SankeyLink("DieselMeter", "DieselCar", 12.0, diesel.value, "DieselCar.In", EdgeKind.METERED),
        SankeyLink("DieselCar", "driving", 12.0, driving.value, "DieselCar.Out", EdgeKind.BOUNDARY),
        SankeyLink("grid import", "ElectricityMeter", 5.0, ELECTRICITY.value, "Meter.In", EdgeKind.METER_BOUNDARY),
        SankeyLink("ElectricityMeter", "Heater", 5.0, ELECTRICITY.value, "Heater.In", EdgeKind.METERED),
    ]
    metered_kinds = {
        "diesel supply": NodeKind.BOUNDARY,
        "DieselMeter": NodeKind.METER,
        "DieselCar": NodeKind.COMPONENT,
        "driving": NodeKind.BOUNDARY,
        "grid import": NodeKind.BOUNDARY,
        "ElectricityMeter": NodeKind.METER,
        "Heater": NodeKind.COMPONENT,
    }
    metered_mobility = SankeyDiagram.views(metered_links, metered_kinds)["mobility"]
    assert link_flows(metered_mobility) == {
        ("diesel supply", "DieselMeter"): pytest.approx(12.0),
        ("DieselMeter", "DieselCar"): pytest.approx(12.0),
        ("DieselCar", "driving"): pytest.approx(12.0),
    }


@pytest.mark.base
def test_mixed_electric_and_diesel_fleet_appears_together_in_mobility_view() -> None:
    """A household with both an electric car and a diesel car shows both chains in ``mobility``."""
    veh_el = lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY
    diesel = lt.EnergyBalanceCarrier.DIESEL
    driving = lt.EnergyBalanceCarrier.DRIVING
    columns: List[Column] = [
        ("CarBattery", "Charge", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [5.0]),
        ("CarBattery", "Loss", lt.Units.KWH, EnergyPort(LOSS, ELECTRICITY), [0.5]),
        ("CarBattery", "Discharge", lt.Units.KWH, EnergyPort(PRODUCTION, veh_el), [4.5]),
        ("EV", "Driving", lt.Units.KWH, EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING), [4.5]),
        ("DieselCar", "DieselIn", lt.Units.KWH, EnergyPort(CONSUMPTION, diesel), [8.0]),
        (
            "DieselCar",
            "Driving",
            lt.Units.KWH,
            EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING),
            [8.0],
        ),
        ("Heater", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [3.0]),
        ("Meter", "FromGridInWatt", lt.Units.WATT, None, [32000.0]),
        ("Meter", "ToGridInWatt", lt.Units.WATT, None, [0.0]),
    ]
    inputs = {
        "EV": [wired_input("FromBattery", "CarBattery", "Discharge", EnergyPort(CONSUMPTION, veh_el))],
        "Meter": [
            wired_input("CarBat", "CarBattery", "Charge"),
            wired_input("Heater", "Heater", "Power"),
        ],
    }
    mobility = report(columns, inputs=inputs, classes={"Meter": Meter}).sankeys()["mobility"]
    assert link_flows(mobility) == {
        ("Meter", "CarBattery"): pytest.approx(5.0),
        ("CarBattery", "CarBattery · Loss"): pytest.approx(0.5),
        ("CarBattery · Loss", "heat loss to outdoors"): pytest.approx(0.5),
        ("CarBattery", "EV"): pytest.approx(4.5),
        ("EV", "driving"): pytest.approx(4.5),
        ("diesel supply", "DieselCar"): pytest.approx(8.0),
        ("DieselCar", "driving"): pytest.approx(8.0),
    }
    for name, residual in node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual}"


@pytest.mark.base
def test_run_without_mobility_links_omits_mobility_view_and_html(tmp_path: Path) -> None:
    """A run with no ``VEHICLE_ELECTRICITY``, ``DRIVING`` or ``DIESEL`` links emits no ``mobility`` view."""
    columns: List[Column] = [
        ("Heater", "Power", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [2.0]),
        ("Heater", "HeatOut", lt.Units.KWH, EnergyPort(PRODUCTION, SH), [2.0]),
    ]
    report(columns).write(str(tmp_path))
    written = json.loads((tmp_path / "energy_sankeys" / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "mobility" not in written
    assert not (tmp_path / "energy_sankeys" / "mobility.html").exists()


@pytest.mark.base
def test_mobility_view_writes_json_and_html_and_skips_html_below_1_wh(tmp_path: Path) -> None:
    """``write()`` writes ``mobility`` into ``energy_sankey.json`` and ``mobility.html`` above 1 Wh, skips HTML below."""
    veh_el = lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY
    driving = lt.EnergyBalanceCarrier.DRIVING

    normal_dir = tmp_path / "normal"
    normal_dir.mkdir()
    columns: List[Column] = [
        ("CarBattery", "Charge", lt.Units.KWH, EnergyPort(CONSUMPTION, ELECTRICITY), [5.0]),
        ("CarBattery", "Discharge", lt.Units.KWH, EnergyPort(PRODUCTION, veh_el), [5.0]),
        ("Car", "Driving", lt.Units.KWH, EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING), [5.0]),
    ]
    inputs = {"Car": [wired_input("FromBattery", "CarBattery", "Discharge", EnergyPort(CONSUMPTION, veh_el))]}
    report(columns, inputs=inputs).write(str(normal_dir))

    written = json.loads((normal_dir / "energy_sankeys" / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "mobility" in written
    html_path = normal_dir / "energy_sankeys" / "mobility.html"
    assert html_path.is_file() and html_path.stat().st_size > 0
    assert "Energy flows over the run: mobility (kWh)" in html_path.read_text(encoding="utf-8")

    tiny_dir = tmp_path / "tiny"
    tiny_dir.mkdir()
    tiny_columns: List[Column] = [
        ("CarBattery", "Charge", lt.Units.WATT_HOUR, EnergyPort(CONSUMPTION, ELECTRICITY), [0.5]),
        ("CarBattery", "Discharge", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, veh_el), [0.5]),
        ("Car", "Driving", lt.Units.WATT_HOUR, EnergyPort(PRODUCTION, driving, environment=lt.EnvironmentNode.DRIVING), [0.5]),
    ]
    report(tiny_columns, inputs=inputs).write(str(tiny_dir))
    tiny_written = json.loads((tiny_dir / "energy_sankeys" / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "mobility" in tiny_written and len(tiny_written["mobility"]["links"]) == 3
    assert not (tiny_dir / "energy_sankeys" / "mobility.html").exists()


@pytest.mark.base
def test_mobility_links_without_kinds_and_with_unbalanced_residual() -> None:
    """``mobility_links`` works when ``kinds=None`` and keeps a mobility converter's ``RESIDUAL`` link."""
    veh_el = lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY.value
    driving = lt.EnergyBalanceCarrier.DRIVING.value
    links = [
        SankeyLink("Meter", "CarBattery", 6.0, ELECTRICITY.value, "CarBattery.In", EdgeKind.METERED),
        SankeyLink("CarBattery", "Car", 5.0, veh_el, "Car.In", EdgeKind.TRANSFER),
        SankeyLink("CarBattery", "unaccounted", 1.0, None, "CarBattery: residual", EdgeKind.RESIDUAL),
        SankeyLink("Car", "driving", 5.0, driving, "Car.Out", EdgeKind.BOUNDARY),
        SankeyLink("Meter", "Heater", 9.0, ELECTRICITY.value, "Heater.In", EdgeKind.METERED),
    ]
    selected = SankeyDiagram.mobility_links(links)
    assert [(link.source, link.target, link.kilowatt_hours) for link in selected] == [
        ("Meter", "CarBattery", 6.0),
        ("CarBattery", "Car", 5.0),
        ("CarBattery", "unaccounted", 1.0),
        ("Car", "driving", 5.0),
    ]


@dataclass_json
@dataclass
class _DrivingStubConfig(ConfigBase):
    """Minimal configuration for a synthetic driving schedule used in the real-EV simulation test."""

    MAIN_CLASS = "tests.test_energy_balance_mobility_sankey._DrivingStub"

    component_id: ComponentID


class _DrivingStub(cp.DataSourceComponent):
    """Publishes a deterministic 1-day driving trip (steps 24..31, 5 km per 15-min step) without LPG."""

    ENERGY_PORTS_EXEMPT_BECAUSE = "publishes deterministic test driving distance and location, moves no energy"

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _DrivingStubConfig) -> None:
        """Create the location and distance output channels."""
        super().__init__(
            name=config.component_id.name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.location_channel = self.add_output(
            self.component_name, "CarLocation", lt.LoadTypes.ANY, lt.Units.ANY, output_description="Car location"
        )
        self.distance_channel = self.add_output(
            self.component_name,
            "DrivenDistanceInMeter",
            lt.LoadTypes.ANY,
            lt.Units.METER,
            output_description="Driven distance in m",
        )

    def i_save_state(self) -> None:
        """Stateless stub."""

    def i_restore_state(self) -> None:
        """Stateless stub."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """No doublecheck needed."""

    def i_prepare_simulation(self) -> None:
        """No preparation needed."""

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Drive 5 km per step during steps 24..31; park at home (location 1) otherwise."""
        driving = 24 <= timestep < 32
        stsv.set_output_value(self.location_channel, 0 if driving else 1)
        stsv.set_output_value(self.distance_channel, 5000.0 if driving else 0.0)


@pytest.mark.base
def test_real_ev_components_write_mobility_view_and_html_with_zero_residual(tmp_path: Path) -> None:
    """Real ``Car``, ``CarBattery``, ``L1Controller`` and ``ElectricityMeter`` write ``mobility`` JSON & HTML closing to 0."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.post_processing_options = [PostProcessingOptions.EXPORT_ENERGY_BALANCE]
    params.result_directory = str(tmp_path / "results")
    params.logging_level = 3

    with CalculationScope.open(label="mobility_sankey_test", run_directory=params.result_directory):
        sim = Simulator(
            module_directory=str(tmp_path),
            module_filename="test_mobility_sankey",
            my_simulation_parameters=params,
        )
        sim.declare_setup_kind(SetupKind.RESIDENTIAL)
        driving = _DrivingStub(params, _DrivingStubConfig(component_id=ComponentID("CarDriving")))
        car = Car(params, CarConfig.preset_electric("Car"))
        car_battery = CarBattery(params, CarBatteryConfig.preset_standard("CarBattery"))
        controller = L1Controller(
            params,
            ChargingStationConfig.for_charging_station_set(
                "L1EVChargeControl", ChargingStationSets.Charging_At_Home_with_11_kW
            ),
        )
        meter = ElectricityMeter(params, ElectricityMeterConfig.preset_standard("ElectricityMeter"))

        car.connect_input(Car.DrivenDistanceInMeter, driving.component_name, "DrivenDistanceInMeter")
        car.connect_input(Car.ElectricityFromCarBatteryInWatt, car_battery.component_name, CarBattery.AcBatteryDischargingPower)
        controller.connect_input(L1Controller.ElectricityNeededByCar, car.component_name, Car.ElectricityOutput)
        controller.connect_input(L1Controller.CarLocation, driving.component_name, "CarLocation")
        controller.connect_input(
            L1Controller.StateOfChargeAtStartOfStep, car_battery.component_name, CarBattery.StateOfChargeAtStartOfStep
        )
        controller.connect_input(
            L1Controller.AcBatteryChargingPower, car_battery.component_name, CarBattery.AcBatteryChargingPower
        )
        car_battery.connect_input(
            CarBattery.TargetPowerToOrFromBattery,
            controller.component_name,
            L1Controller.ElectricityTargetToOrFromCarBattery,
        )
        meter.connect_with_dynamic_connections_list(meter.get_dynamic_default_connections(car_battery))

        for component in (driving, car, controller, car_battery, meter):
            sim.add_component(component)
        sim.run_all_timesteps()

    results = Path(params.result_directory)
    sankey_dir = results / "energy_sankeys"
    diagrams: Dict[str, Any] = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "mobility" in diagrams
    html_path = sankey_dir / "mobility.html"
    assert html_path.is_file() and html_path.stat().st_size > 0
    assert "Energy flows over the run: mobility (kWh)" in html_path.read_text(encoding="utf-8")

    mobility = diagrams["mobility"]
    names = [node["name"] for node in mobility["nodes"]]
    edges: Set[Tuple[str, str, str]] = {
        (link["carrier"], names[link["source"]], names[link["target"]]) for link in mobility["links"]
    }
    assert {
        ("electricity", "ElectricityMeter", "CarBattery"),
        ("vehicle_electricity", "CarBattery", "Car"),
        ("driving", "Car", "driving"),
        ("electricity", "CarBattery", "CarBattery · InverterLossInWatt"),
        ("electricity", "CarBattery · InverterLossInWatt", "heat loss to outdoors"),
        ("electricity", "CarBattery", "CarBattery · CellLossInWatt"),
        ("electricity", "CarBattery · CellLossInWatt", "heat loss to outdoors"),
        ("electricity", "CarBattery", "CarBattery · stored"),
    } <= edges
    assert not {"grid import", "grid export", "unaccounted", "L1EVChargeControl"} & set(names)
    for name, residual in node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual} kWh"
    # 8 steps * 5 km * 0.15 kWh/km = 6.0 kWh driving energy
    assert link_flows(mobility)[("Car", "driving")] == pytest.approx(6.0, rel=1e-9)


@pytest.fixture(name="car_results", scope="module")
def fixture_car_results(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run one week (2nd January week at 900 s) of ``household_heatpump_car_building_sizer`` once for the module."""
    return run_household(
        tmp_path_factory.mktemp("household_heatpump_car_mobility_sankey"),
        "household_heatpump_car_building_sizer",
        predefined_profile=False,
    )


@pytest.mark.extendedbase2
def test_household_heatpump_car_writes_mobility_view_and_html_with_zero_residual(car_results: Path) -> None:
    """Real 1-week run of ``household_heatpump_car_building_sizer`` writes ``mobility`` in JSON and HTML with 0 residual."""
    sankey_dir = car_results / "energy_sankeys"
    diagrams: Dict[str, Any] = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert "mobility" in diagrams
    assert "vehicle_electricity" in diagrams and "driving" in diagrams

    html_path = sankey_dir / "mobility.html"
    assert html_path.is_file() and html_path.stat().st_size > 0
    assert "Energy flows over the run: mobility (kWh)" in html_path.read_text(encoding="utf-8")

    mobility = diagrams["mobility"]
    names = [node["name"] for node in mobility["nodes"]]
    edges: Set[Tuple[str, str, str]] = {
        (link["carrier"], names[link["source"]], names[link["target"]]) for link in mobility["links"]
    }
    expected_edges: Set[Tuple[str, str, str]] = {
        ("electricity", "grid-ElectricityMeter", "car-CarBattery"),
        ("vehicle_electricity", "car-CarBattery", "car-Car"),
        ("driving", "car-Car", "driving"),
        ("electricity", "car-CarBattery", "car-CarBattery · InverterLossInWatt"),
        ("electricity", "car-CarBattery · InverterLossInWatt", "heat loss to outdoors"),
        ("electricity", "car-CarBattery", "car-CarBattery · CellLossInWatt"),
        ("electricity", "car-CarBattery · CellLossInWatt", "heat loss to outdoors"),
    }
    assert expected_edges <= edges

    node_set = set(names)
    assert not {
        "heating-HeatPump",
        "Building",
        "Household",
        "pv-PVSystem",
        "battery-Battery",
        "grid import",
        "grid export",
        "unaccounted",
    } & node_set

    # Every component and loss node in the mobility view must close to 0 within tolerance.
    residuals = node_residuals(mobility)
    assert {"car-CarBattery", "car-Car"} <= set(residuals)
    for name, residual in residuals.items():
        assert abs(residual) <= 1e-6, f"Mobility view node {name} has residual {residual} kWh"

    # Cross-check key flows against balance_report.json.
    car_battery_ports = {
        port["output"]: port["total_kwh"] for port in balance_entry(car_results, "car-CarBattery")["ports"]
    }
    car_ports = {port["output"]: port["total_kwh"] for port in balance_entry(car_results, "car-Car")["ports"]}
    flows_map = link_flows(mobility)
    assert flows_map[("grid-ElectricityMeter", "car-CarBattery")] == pytest.approx(
        car_battery_ports["AcBatteryChargingPower"], rel=1e-9, abs=1e-9
    )
    assert flows_map[("car-CarBattery", "car-Car")] == pytest.approx(
        car_battery_ports["AcBatteryDischargingPower"], rel=1e-9, abs=1e-9
    )
    assert flows_map[("car-Car", "driving")] == pytest.approx(
        car_ports["ElectricityOutput"], rel=1e-9, abs=1e-9
    )
