"""Tests of the car: its two presets, what it reads and what it uses for the distance it drives.

Where the car is and how far it drives comes from its :class:`hisim.components.car_driving.CarDriving`
(``test_car_driving.py``).
"""

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.car_driving import CarDriving
from hisim.components.generic_car import Car, CarConfig
from hisim.config import ComponentID, presets_of
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


@pytest.mark.base
def test_the_two_presets_are_the_two_vehicles_of_the_cost_database() -> None:
    """Catches a changed cost, footprint or consumption, which would silently change every car's KPIs."""
    assert list(presets_of(CarConfig)) == ["electric", "diesel"]

    electric = CarConfig.preset_electric("ElectricCar")
    assert (electric.component_id, electric.fuel, electric.source_weight) == (ComponentID(name="ElectricCar"), lt.LoadTypes.ELECTRICITY, 1)
    assert (electric.consumption_per_km, electric.device_co2_footprint_in_kg) == (0.15, 8899.4)
    assert (electric.investment_costs_in_euro, electric.maintenance_costs_in_euro_per_year) == (44498.0, 889.96)
    assert electric.lifetime_in_years == 18.0

    diesel = CarConfig.preset_diesel("DieselCar")
    assert (diesel.fuel, diesel.consumption_per_km, diesel.device_co2_footprint_in_kg) == (lt.LoadTypes.DIESEL, 0.06, 9139.3)
    assert (diesel.investment_costs_in_euro, diesel.maintenance_costs_in_euro_per_year) == (32035.0, 640.7)


@pytest.mark.base
def test_an_electric_car_takes_its_electricity_from_its_battery_and_turns_it_into_driving():
    """The electric car reads its battery's discharge as vehicle electricity in and turns it into driving energy.

    One 900 s step with 1500 m driven at 0.15 kWh/km uses 900 W. Catches the battery input without its port or with
    a carrier the electricity meter would read, and driving energy sent anywhere but the driving node.
    """
    car = Car(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=CarConfig.preset_electric("ElectricCar"),
    )
    assert len(car.inputs) == 2
    distance_input, battery_input = car.inputs[0], car.inputs[1]
    assert distance_input.field_name == Car.DrivenDistanceInMeter and distance_input.is_mandatory
    assert [(connection.source_class_name, connection.source_output_name) for connection in car.default_connections["CarDriving"]] == [
        ("CarDriving", CarDriving.DrivenDistanceInMeter)
    ]
    assert battery_input.field_name == Car.ElectricityFromCarBatteryInWatt and battery_input.is_mandatory
    assert [(connection.source_class_name, connection.source_output_name) for connection in car.default_connections["CarBattery"]] == [
        ("CarBattery", "AcBatteryDischargingPower")
    ]
    received = battery_input.energy_port
    assert received is not None
    assert (received.role, received.carrier, received.is_metered) == (
        lt.EnergyRole.CONSUMPTION,
        lt.EnergyBalanceCarrier.VEHICLE_ELECTRICITY,
        False,
    )
    ports = {output.field_name: output.energy_port for output in car.outputs if output.energy_port is not None}
    assert list(ports) == [Car.ElectricityOutput]
    driving = ports[Car.ElectricityOutput]
    assert (driving.role, driving.carrier, driving.default_boundary()) == (
        lt.EnergyRole.PRODUCTION,
        lt.EnergyBalanceCarrier.DRIVING,
        "driving",
    )

    discharge = cp.ComponentOutput(
        "CarBattery", "AcBatteryDischargingPower", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, component_id=ComponentID("CarBattery")
    )
    distance = cp.ComponentOutput("CarDriving", CarDriving.DrivenDistanceInMeter, lt.LoadTypes.ANY, lt.Units.METER, component_id=ComponentID("CarDriving"))
    battery_input.source_output = discharge
    distance_input.source_output = distance
    fft.add_global_index_of_components([car, discharge, distance])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([car, discharge, distance]))
    stsv.values[discharge.global_index] = 900.0
    stsv.values[distance.global_index] = 1500.0
    car.i_simulate(0, stsv, False)
    values = {output.field_name: stsv.values[output.global_index] for output in car.outputs}
    assert values[Car.ElectricityOutput] == pytest.approx(900.0, rel=1e-12)


@pytest.mark.base
def test_a_diesel_car_reads_no_battery_and_declares_no_port_yet():
    """A diesel car has no battery to read; its fuel in litres cannot carry an energy port, so it declares none yet.

    Catches the battery input made mandatory for a car that has no battery, which would fail every diesel run.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    car = Car(my_simulation_parameters=parameters, config=CarConfig.preset_diesel("DieselCar"))
    assert [channel.field_name for channel in car.inputs] == [Car.DrivenDistanceInMeter]
    assert list(car.default_connections) == ["CarDriving"]
    assert all(output.energy_port is None for output in car.outputs)
