"""Tests for diesel car energy ports, unmetered ``VEHICLE_DIESEL`` carrier, and mobility Sankey rendering.

Covers Owner Decision Q1: Option A (2026-12-26, bead ``hisim-diesel-car-ports-q3v8``):
- A diesel ``Car`` declares ``DieselPowerInWatt`` (``CONSUMPTION`` of ``EnergyBalanceCarrier.VEHICLE_DIESEL``,
  unmetered, boundary peer ``'diesel supply'``) and ``DrivingPowerInWatt`` (``PRODUCTION`` of
  ``EnergyBalanceCarrier.DRIVING`` to ``'driving'``), while an electric ``Car`` keeps its ``VEHICLE_ELECTRICITY``
  and ``DRIVING`` ports unchanged.
- ``Car.DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER`` (9.8 kWh/l, DIN EN 590 NCV) is the single source for both
  ``DieselPowerInWatt`` and diesel KPIs.
- A full ``Simulator`` run with a diesel ``Car`` closes its energy balance (``verdict: closes``, 0 undeclared,
  0 unmetered, 0 unlinked, 0 loop faults) without a ``FuelMeter`` and renders cleanly in ``mobility`` (JSON + HTML)
  with ``<= 1e-9 kWh`` residual.
- ``VEHICLE_DIESEL`` is handled cleanly across ``EnergyPort``, ``MeteredExchange``, ``SankeyDiagram``,
  ``figure.graph.Roles`` and ``sankey_style.yaml``.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Set, Tuple

import pandas as pd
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
from hisim.contracts.energy_ports import EnergyPort, MeteredExchange
from hisim.contracts.setup_kind import SetupKind
from hisim.postprocessing.energy_balance.figure.graph import DrawnNode, Flow, FlowKind, Role, Roles
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from hisim.postprocessing.energy_balance.sankey import NodeKind, SankeyDiagram
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator


@dataclass_json
@dataclass
class _DieselDrivingStubConfig(ConfigBase):
    """Minimal configuration for a deterministic driving schedule without LPG."""

    MAIN_CLASS = "tests.test_diesel_car_ports._DieselDrivingStub"

    component_id: ComponentID


class _DieselDrivingStub(cp.DataSourceComponent):
    """Publishes a deterministic 1-day driving trip (steps 24..31, 5 km per 15-min step)."""

    ENERGY_PORTS_EXEMPT_BECAUSE = "publishes deterministic test driving distance and location, moves no energy"

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _DieselDrivingStubConfig) -> None:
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


@dataclass_json
@dataclass
class _HeatedRoomStubConfig(ConfigBase):
    """Minimal configuration for the room a car battery may heat."""

    MAIN_CLASS = "tests.test_diesel_car_ports._HeatedRoomStub"

    component_id: ComponentID


class _HeatedRoomStub(cp.PhysicsComponent):
    """Stands for the building: it takes the car battery's heat to the heated zone and loses it at once."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _HeatedRoomStubConfig) -> None:
        """Create the input for the car battery's heat and the output for its loss."""
        super().__init__(
            name=config.component_id.name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.heat_input = self.add_input(self.component_name, "HeatInWatt", lt.LoadTypes.HEATING, lt.Units.WATT, True)
        self.heat_loss_channel = self.add_output(
            self.component_name,
            "HeatLossInWatt",
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="The heat it took and loses, in W",
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT),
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
        """Lose the heat it takes."""
        stsv.set_output_value(self.heat_loss_channel, stsv.get_input_value(self.heat_input))


def _link_flows(diagram: Dict[str, Any]) -> Dict[Tuple[str, str], float]:
    """Return a diagram's link totals by ``(source, target)``, summing parallel links."""
    names = [node["name"] for node in diagram["nodes"]]
    totals: Dict[Tuple[str, str], float] = {}
    for link in diagram["links"]:
        pair = (names[link["source"]], names[link["target"]])
        totals[pair] = totals.get(pair, 0.0) + link["value_kwh"]
    return totals


def _node_residuals(diagram: Dict[str, Any]) -> Dict[str, float]:
    """Return ``inflow - outflow`` in kWh for every component and loss node of ``diagram``."""
    names = [node["name"] for node in diagram["nodes"]]
    kinds = {node["name"]: node["kind"] for node in diagram["nodes"]}
    inflow: Dict[str, float] = dict.fromkeys(names, 0.0)
    outflow: Dict[str, float] = dict.fromkeys(names, 0.0)
    for link in diagram["links"]:
        outflow[names[link["source"]]] += link["value_kwh"]
        inflow[names[link["target"]]] += link["value_kwh"]
    return {
        name: inflow[name] - outflow[name]
        for name in names
        if kinds[name] in (NodeKind.COMPONENT.value, NodeKind.LOSS.value)
    }


@pytest.mark.base
def test_vehicle_diesel_carrier_contract_across_ports_sankey_and_figure() -> None:
    """``VEHICLE_DIESEL`` is unmetered, resolves to ``diesel supply``, has a Sankey colour, and classifies as VEHICLE."""
    carrier = lt.EnergyBalanceCarrier.VEHICLE_DIESEL
    consumption = EnergyPort(lt.EnergyRole.CONSUMPTION, carrier)
    production = EnergyPort(lt.EnergyRole.PRODUCTION, carrier)
    loss = EnergyPort(lt.EnergyRole.LOSS, carrier)

    assert not consumption.is_metered
    assert not production.is_metered
    assert consumption.default_boundary() == "diesel supply"
    assert production.default_boundary() is None
    assert loss.default_boundary() == lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS.value

    with pytest.raises(ValueError, match="not vehicle_diesel"):
        MeteredExchange(carrier, "DieselFromSupply")

    assert carrier in SankeyDiagram.CARRIER_COLOURS
    assert carrier.value in SankeyDiagram.MOBILITY_CARRIERS
    assert SankeyDiagram.link_colour(carrier.value).startswith("rgba(")

    diesel_node = DrawnNode(
        "DieselCar",
        NodeKind.COMPONENT.value,
        "Car",
        (
            Flow("DieselCar|DieselCar.DieselPowerInWatt", "DieselCar", "DieselCar.DieselPowerInWatt", 23.52, carrier.value, FlowKind.BOUNDARY, "diesel supply"),
            Flow(
                "DieselCar|DieselCar.DrivingPowerInWatt",
                "DieselCar",
                "DieselCar.DrivingPowerInWatt",
                -23.52,
                lt.EnergyBalanceCarrier.DRIVING.value,
                FlowKind.BOUNDARY,
                "driving",
            ),
        ),
    )
    assert Roles.of(diesel_node) is Role.VEHICLE

    style = SankeyStyle.load()
    assert style.flow_name(diesel_node.flows[0], "Car") == "Diesel supply"
    assert style.flow_name(diesel_node.flows[1], "Car") == "Driving"


@pytest.mark.base
def test_diesel_and_ev_car_ports_and_kpi_heating_value() -> None:
    """Diesel car declares ``DieselPowerInWatt`` + ``DrivingPowerInWatt``; EV car keeps ``VEHICLE_ELECTRICITY`` unchanged."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)

    diesel_car = Car(params, CarConfig.preset_diesel("DieselCar"))
    assert Car.DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER == 9.8
    assert [inp.field_name for inp in diesel_car.inputs] == [Car.DrivenDistanceInMeter]
    assert [out.field_name for out in diesel_car.outputs] == [
        Car.FuelConsumption,
        Car.DieselPowerInWatt,
        Car.DrivingPowerInWatt,
    ]
    assert diesel_car.fuel_consumption.energy_port is None
    assert diesel_car.diesel_power_channel.load_type == lt.LoadTypes.DIESEL
    assert diesel_car.diesel_power_channel.unit == lt.Units.WATT
    assert diesel_car.diesel_power_channel.aggregation == lt.OutputAggregation.MEAN
    assert diesel_car.diesel_power_channel.energy_port == EnergyPort(
        lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.VEHICLE_DIESEL
    )
    assert diesel_car.driving_power_channel.energy_port == EnergyPort(
        lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.DRIVING, environment=lt.EnvironmentNode.DRIVING
    )

    # KPI uses the promoted class constant (10.0 l * 9.8 kWh/l = 98.0 kWh).
    results = pd.DataFrame({0: [10.0], 1: [0.0], 2: [0.0]})
    kpis = {entry.name: entry.value for entry in diesel_car.get_component_kpi_entries(diesel_car.outputs, results)}
    assert kpis["Diesel demand for driving"] == 10.0
    assert kpis["Diesel energy demand for driving"] == pytest.approx(98.0)

    # EV car keeps its existing ports untouched.
    ev_car = Car(params, CarConfig.preset_electric("ElectricCar"))
    assert [inp.field_name for inp in ev_car.inputs] == [
        Car.DrivenDistanceInMeter,
        Car.ElectricityFromCarBatteryInWatt,
    ]
    assert [out.field_name for out in ev_car.outputs] == [Car.ElectricityOutput]
    assert ev_car.electricity_from_car_battery_channel.energy_port == EnergyPort(
        lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY
    )
    assert ev_car.electricity_output.energy_port == EnergyPort(
        lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.DRIVING, environment=lt.EnvironmentNode.DRIVING
    )


@pytest.mark.base
def test_simulator_run_with_diesel_car_closes_balance_and_writes_mobility_sankey(tmp_path: Path) -> None:
    """Full ``Simulator`` run with a diesel ``Car`` closes without a ``FuelMeter`` and writes ``mobility`` with 0 residual."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.post_processing_options = [PostProcessingOptions.EXPORT_ENERGY_BALANCE]
    params.result_directory = str(tmp_path / "results")
    params.logging_level = 3

    with CalculationScope.open(label="diesel_car_ports_test", run_directory=params.result_directory):
        sim = Simulator(
            module_directory=str(tmp_path),
            module_filename="test_diesel_car_ports",
            my_simulation_parameters=params,
        )
        sim.declare_setup_kind(SetupKind.RESIDENTIAL)
        driving = _DieselDrivingStub(params, _DieselDrivingStubConfig(component_id=ComponentID("CarDriving")))
        diesel_car = Car(params, CarConfig.preset_diesel("DieselCar"))
        diesel_car.connect_input(Car.DrivenDistanceInMeter, driving.component_name, "DrivenDistanceInMeter")
        sim.add_component(driving)
        sim.add_component(diesel_car)
        sim.run_all_timesteps()

    results = Path(params.result_directory)
    balance_report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert balance_report["verdict"] == "closes"
    assert not balance_report["undeclared"]
    assert not balance_report["unmetered"]["ports"]
    assert not balance_report["unlinked"]
    assert not balance_report["loop_faults"]
    assert not balance_report["meters"]

    (car_entry,) = balance_report["components"]
    assert car_entry["component"] == "DieselCar"
    assert car_entry["verdict"] == "closes"
    assert car_entry["failing_steps"] == 0
    assert abs(car_entry["residual_kwh"]) <= 1e-9

    # 8 steps * 5 km * 0.06 l/km * 9.8 kWh/l = 23.52 kWh
    expected_kwh = 8 * 5.0 * 0.06 * Car.DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER
    ports = {port["output"]: port for port in car_entry["ports"]}
    assert set(ports) == {Car.DieselPowerInWatt, Car.DrivingPowerInWatt}
    assert ports[Car.DieselPowerInWatt]["role"] == "consumption"
    assert ports[Car.DieselPowerInWatt]["carrier"] == "vehicle_diesel"
    assert ports[Car.DieselPowerInWatt]["peer"] == "diesel supply"
    assert ports[Car.DieselPowerInWatt]["peer_kind"] == "boundary"
    assert ports[Car.DieselPowerInWatt]["total_kwh"] == pytest.approx(expected_kwh, rel=1e-9)
    assert ports[Car.DrivingPowerInWatt]["role"] == "production"
    assert ports[Car.DrivingPowerInWatt]["carrier"] == "driving"
    assert ports[Car.DrivingPowerInWatt]["peer"] == "driving"
    assert ports[Car.DrivingPowerInWatt]["peer_kind"] == "boundary"
    assert ports[Car.DrivingPowerInWatt]["total_kwh"] == pytest.approx(expected_kwh, rel=1e-9)

    sankey_dir = results / "energy_sankeys"
    diagrams: Dict[str, Any] = json.loads((sankey_dir / "energy_sankey.json").read_text(encoding="utf-8"))
    assert {"overall", "vehicle_diesel", "driving", "mobility"} <= set(diagrams)
    assert (sankey_dir / "mobility.html").is_file() and (sankey_dir / "mobility.html").stat().st_size > 0
    assert (sankey_dir / "vehicle_diesel.html").is_file() and (sankey_dir / "vehicle_diesel.html").stat().st_size > 0

    mobility = diagrams["mobility"]
    assert _link_flows(mobility) == {
        ("diesel supply", "DieselCar"): pytest.approx(expected_kwh, rel=1e-9),
        ("DieselCar", "driving"): pytest.approx(expected_kwh, rel=1e-9),
    }
    for name, residual in _node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual} kWh"


@pytest.mark.base
def test_simulator_run_with_mixed_ev_and_diesel_fleet_closes_with_enforced_electricity_meter(tmp_path: Path) -> None:
    """A run with an electric car (metered) and a diesel car (unmetered) closes with enforced meters and 0 residual."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.post_processing_options = [PostProcessingOptions.EXPORT_ENERGY_BALANCE]
    params.result_directory = str(tmp_path / "results")
    params.logging_level = 3

    with CalculationScope.open(label="mixed_fleet_ports_test", run_directory=params.result_directory):
        sim = Simulator(
            module_directory=str(tmp_path),
            module_filename="test_mixed_fleet_ports",
            my_simulation_parameters=params,
        )
        sim.declare_setup_kind(SetupKind.RESIDENTIAL)
        driving = _DieselDrivingStub(params, _DieselDrivingStubConfig(component_id=ComponentID("CarDriving")))
        ev_car = Car(params, CarConfig.preset_electric("ElectricCar"))
        car_battery = CarBattery(params, CarBatteryConfig.preset_standard("CarBattery"))
        controller = L1Controller(
            params,
            ChargingStationConfig.for_charging_station_set(
                "L1EVChargeControl", ChargingStationSets.Charging_At_Home_with_11_kW
            ),
        )
        meter = ElectricityMeter(params, ElectricityMeterConfig.preset_standard("ElectricityMeter"))
        diesel_car = Car(params, CarConfig.preset_diesel("DieselCar"))

        ev_car.connect_input(Car.DrivenDistanceInMeter, driving.component_name, "DrivenDistanceInMeter")
        ev_car.connect_input(
            Car.ElectricityFromCarBatteryInWatt, car_battery.component_name, CarBattery.AcBatteryDischargingPower
        )
        controller.connect_input(L1Controller.ElectricityNeededByCar, ev_car.component_name, Car.ElectricityOutput)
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
        diesel_car.connect_input(Car.DrivenDistanceInMeter, driving.component_name, "DrivenDistanceInMeter")
        room = _HeatedRoomStub(params, _HeatedRoomStubConfig(component_id=ComponentID("Building")))
        room.connect_input("HeatInWatt", car_battery.component_name, CarBattery.HeatToHeatedZoneInWatt)

        for component in (driving, ev_car, controller, car_battery, meter, diesel_car, room):
            sim.add_component(component)
        sim.run_all_timesteps()

    results = Path(params.result_directory)
    balance_report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert balance_report["verdict"] == "closes"
    assert not balance_report["undeclared"]
    assert not balance_report["unmetered"]["ports"]
    assert balance_report["unmetered"]["enforced"] is True
    (meter_entry,) = balance_report["meters"]
    assert meter_entry["verdict"] == "agrees" and meter_entry["enforced"] is True

    diagrams: Dict[str, Any] = json.loads((results / "energy_sankeys" / "energy_sankey.json").read_text(encoding="utf-8"))
    mobility = diagrams["mobility"]
    names = [node["name"] for node in mobility["nodes"]]
    edges: Set[Tuple[str, str, str]] = {
        (link["carrier"], names[link["source"]], names[link["target"]]) for link in mobility["links"]
    }
    assert {
        ("electricity", "ElectricityMeter", "CarBattery"),
        ("vehicle_electricity", "CarBattery", "ElectricCar"),
        ("driving", "ElectricCar", "driving"),
        ("vehicle_diesel", "diesel supply", "DieselCar"),
        ("driving", "DieselCar", "driving"),
    } <= edges
    for name, residual in _node_residuals(mobility).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual} kWh"
