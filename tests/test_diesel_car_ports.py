"""Tests of the diesel car in the energy balance: its carrier, its KPIs and two runs with one.

A diesel car takes vehicle diesel from "diesel supply" and gives driving energy to "driving". No meter reads its fuel,
so a run with it closes without a fuel meter, alone and beside an electric car whose electricity a meter does read.
"""

import json
from pathlib import Path
from typing import Any, Dict, Set, Tuple

import pandas as pd
import pytest
from pylpg.lpgdata import ChargingStationSets

from hisim import loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.components.advanced_ev_battery_bslib import CarBattery, CarBatteryConfig
from hisim.components.controller_l1_generic_ev_charge import ChargingStationConfig, L1Controller
from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
from hisim.components.generic_car import Car, CarConfig
from hisim.config import ComponentID
from hisim.contracts.energy_ports import EnergyPort, MeteredExchange
from hisim.contracts.setup_kind import SetupKind
from hisim.postprocessing.energy_balance.figure.graph import Flow, FlowKind
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests.test_energy_balance_cooling_subsystem import summed_flows
from tests.test_energy_balance_mobility_sankey import DrivingStub, DrivingStubConfig, HeatedRoomStub, HeatedRoomStubConfig, node_residuals


@pytest.mark.base
def test_vehicle_diesel_passes_no_meter_and_comes_from_the_diesel_supply() -> None:
    """Catches vehicle diesel that a meter has to count, a supply node of its own, and a figure that names its ports otherwise."""
    carrier = lt.EnergyBalanceCarrier.VEHICLE_DIESEL
    consumption = EnergyPort(lt.EnergyRole.CONSUMPTION, carrier)
    production = EnergyPort(lt.EnergyRole.PRODUCTION, carrier)
    assert not consumption.is_metered and not production.is_metered
    assert consumption.default_boundary() == EnergyPort.supply_node_name(carrier) == "diesel supply"
    assert production.default_boundary() is None
    with pytest.raises(ValueError, match="names no environment"):
        EnergyPort(lt.EnergyRole.CONSUMPTION, carrier, environment=lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS)
    with pytest.raises(ValueError, match=carrier.value):
        MeteredExchange(carrier, "DieselFromSupply")

    style = SankeyStyle.load()
    diesel_in = Flow("Car|in", "Car", "Car.DieselPowerInWatt", 23.52, carrier.value, FlowKind.BOUNDARY, "diesel supply")
    driving_out = Flow("Car|out", "Car", "Car.DrivingPowerInWatt", -23.52, lt.EnergyBalanceCarrier.DRIVING.value, FlowKind.BOUNDARY, "driving")
    assert (style.flow_name(diesel_in, "Car"), style.flow_name(driving_out, "Car")) == ("Diesel supply", "Driving")


@pytest.mark.base
def test_the_diesel_kpis_give_the_fuel_in_litres_and_in_kwh() -> None:
    """10 l of diesel at 9.8 kWh/l are 98 kWh. Catches a wrong heating value and a KPI read from another column.

    As in a run, outputs of another component stand before the car's.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    driving = DrivingStub(parameters, DrivingStubConfig(component_id=ComponentID("CarDriving")))
    car = Car(parameters, CarConfig.preset_diesel("DieselCar"))
    assert [output.field_name for output in car.outputs] == [Car.FuelConsumption, Car.DieselPowerInWatt, Car.DrivingPowerInWatt]
    results = pd.DataFrame([[3.0, 5000.0, 10.0, 1.0, 1.0]])
    kpis = {entry.name: entry.value for entry in car.get_component_kpi_entries([*driving.outputs, *car.outputs], results)}
    assert kpis["Diesel demand for driving"] == 10.0
    assert kpis["Diesel energy demand for driving"] == pytest.approx(98.0)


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
        driving = DrivingStub(params, DrivingStubConfig(component_id=ComponentID("CarDriving")))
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
    expected_kwh = 23.52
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
    for view in ("mobility", "vehicle_diesel"):
        page = (sankey_dir / f"{view}.html").read_text(encoding="utf-8")
        assert "diesel supply" in page and "DieselCar" in page

    diesel_in = {("diesel supply", "DieselCar"): pytest.approx(expected_kwh, rel=1e-9)}
    driving_out = {("DieselCar", "driving"): pytest.approx(expected_kwh, rel=1e-9)}
    assert summed_flows(diagrams["vehicle_diesel"]).items() >= diesel_in.items()
    assert summed_flows(diagrams["mobility"]) == {**diesel_in, **driving_out}
    for name, residual in node_residuals(diagrams["mobility"]).items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual} kWh"


@pytest.mark.base
def test_simulator_run_with_mixed_ev_and_diesel_fleet_closes_with_enforced_electricity_meter(tmp_path: Path) -> None:
    """A run with an electric car, whose charge a meter reads, and a diesel car, whose fuel none has to, closes.

    The electric car stands in the heated zone, so the room takes its battery's charging losses; the view shows the
    room with that one link.
    """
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
        driving = DrivingStub(params, DrivingStubConfig(component_id=ComponentID("CarDriving")))
        ev_car = Car(params, CarConfig.preset_electric("ElectricCar"))
        car_battery_config = CarBatteryConfig.preset_standard("CarBattery")
        car_battery_config.installation_location = lt.InstallationLocation.HEATED_ZONE
        car_battery = CarBattery(params, car_battery_config)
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
        room = HeatedRoomStub(params, HeatedRoomStubConfig(component_id=ComponentID("Building")))
        room.connect_input(HeatedRoomStub.HeatInWatt, car_battery.component_name, CarBattery.HeatToHeatedZoneInWatt)

        for component in (driving, ev_car, controller, car_battery, meter, diesel_car, room):
            sim.add_component(component)
        sim.run_all_timesteps()

    results = Path(params.result_directory)
    balance_report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    assert balance_report["verdict"] == "closes"
    assert not balance_report["undeclared"]
    assert not balance_report["unmetered"]["ports"]
    assert not balance_report["unlinked"]
    assert balance_report["unmetered"]["enforced"] is True
    totals = {
        component["component"]: {port["output"]: port["total_kwh"] for port in component["ports"]}
        for component in balance_report["components"]
    }
    released_in_kwh = totals["CarBattery"][CarBattery.HeatToHeatedZoneInWatt]
    assert released_in_kwh > 0.0 and totals["CarBattery"][CarBattery.HeatLossInWatt] == 0.0
    assert totals["Building"][HeatedRoomStub.HeatInWatt] == released_in_kwh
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
    assert [edge for edge in edges if "Building" in edge] == [("room_heat", "CarBattery", "Building")]
    residuals = node_residuals(mobility)
    assert residuals.pop("Building") == pytest.approx(released_in_kwh, rel=1e-9)
    for name, residual in residuals.items():
        assert abs(residual) <= 1e-9, f"{name} residual {residual} kWh"
