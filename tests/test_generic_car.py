"""Tests of the car: its two presets, what it reads and what it uses for the distance it drives.

Where the car is and how far it drives comes from its :class:`hisim.components.car_driving.CarDriving`
(``test_car_driving.py``).
"""

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.car_driving import CarDriving
from hisim.components.generic_car import Car, CarConfig
from hisim.config import ComponentID, presets_of
from hisim.postprocessing.energy_balance.sankey import SankeyDiagram
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


@pytest.mark.base
def test_the_two_presets_configure_electric_and_diesel_cars() -> None:
    """Catches a changed fuel or consumption per km, which would silently change every car's KPIs."""
    assert list(presets_of(CarConfig)) == ["electric", "diesel"]

    electric = CarConfig.preset_electric("ElectricCar")
    assert (electric.component_id, electric.fuel, electric.source_weight, electric.consumption_per_km) == (
        ComponentID(name="ElectricCar"),
        lt.LoadTypes.ELECTRICITY,
        1,
        0.15,
    )

    diesel = CarConfig.preset_diesel("DieselCar")
    assert (diesel.fuel, diesel.consumption_per_km) == (lt.LoadTypes.DIESEL, 0.06)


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
@pytest.mark.parametrize(("seconds_per_timestep", "expected_watt"), [(900, 11760.0), (3600, 2940.0)])
def test_a_diesel_car_reads_no_battery_and_declares_vehicle_diesel_and_driving_ports(
    seconds_per_timestep: int, expected_watt: float
) -> None:
    """A diesel car has no battery to read, declares unmetered vehicle diesel in and driving out, and computes power.

    One step with 5000 m driven at 0.06 l/km burns 0.3 l of diesel; at 9.8 kWh/l that is 2.94 kWh, or 11760 W over
    900 s and 2940 W over an hour. Catches a mandatory battery input on a diesel car, a metered carrier that would
    fail runs without a FuelMeter, or a wrong power conversion.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    car = Car(my_simulation_parameters=parameters, config=CarConfig.preset_diesel("DieselCar"))
    assert [channel.field_name for channel in car.inputs] == [Car.DrivenDistanceInMeter]
    assert list(car.default_connections) == ["CarDriving"]

    ports = {output.field_name: output.energy_port for output in car.outputs if output.energy_port is not None}
    assert list(ports) == [Car.DieselPowerInWatt, Car.DrivingPowerInWatt]
    diesel_in = ports[Car.DieselPowerInWatt]
    assert diesel_in is not None
    assert (diesel_in.role, diesel_in.carrier, diesel_in.is_metered, diesel_in.default_boundary()) == (
        lt.EnergyRole.CONSUMPTION,
        lt.EnergyBalanceCarrier.VEHICLE_DIESEL,
        False,
        "diesel supply",
    )
    driving_out = ports[Car.DrivingPowerInWatt]
    assert driving_out is not None
    assert (driving_out.role, driving_out.carrier, driving_out.default_boundary()) == (
        lt.EnergyRole.PRODUCTION,
        lt.EnergyBalanceCarrier.DRIVING,
        "driving",
    )
    assert car.fuel_consumption.energy_port is None

    distance = cp.ComponentOutput("CarDriving", CarDriving.DrivenDistanceInMeter, lt.LoadTypes.ANY, lt.Units.METER, component_id=ComponentID("CarDriving"))
    car.driven_distance_channel.source_output = distance
    fft.add_global_index_of_components([car, distance])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([car, distance]))
    stsv.values[distance.global_index] = 5000.0
    car.i_simulate(0, stsv, False)
    values = {output.field_name: stsv.values[output.global_index] for output in car.outputs}
    assert values[Car.FuelConsumption] == pytest.approx(0.3, rel=1e-12)
    assert values[Car.DieselPowerInWatt] == pytest.approx(expected_watt, rel=1e-12)
    assert values[Car.DrivingPowerInWatt] == pytest.approx(expected_watt, rel=1e-12)


@pytest.mark.base
@pytest.mark.parametrize(
    ("fuel", "consumption_per_km", "refusal"),
    [
        (lt.LoadTypes.GAS, 0.06, "runs on ELECTRICITY or DIESEL"),
        (lt.LoadTypes.DIESEL, 0.0, "must be above 0"),
        (lt.LoadTypes.ELECTRICITY, -0.15, "must be above 0"),
        (lt.LoadTypes.DIESEL, float("nan"), "must be above 0"),
        (lt.LoadTypes.DIESEL, float("inf"), "above 0 and finite"),
    ],
)
def test_a_car_of_another_fuel_or_without_consumption_is_refused(fuel: lt.LoadTypes, consumption_per_km: float, refusal: str) -> None:
    """Catches a gas car that would run without a single output, and a car that drives on nothing or gives fuel back."""
    with pytest.raises(ValueError, match=refusal):
        CarConfig.of_vehicle("Car", fuel, consumption_per_km)


@pytest.mark.base
@pytest.mark.parametrize("fuel", CarConfig.FUELS)
def test_a_car_runs_on_every_fuel_its_configuration_accepts(fuel: lt.LoadTypes) -> None:
    """Catches a fuel that the configuration accepts and the car has no ports for, and a fuel kept as a bare string."""
    config = CarConfig.of_vehicle("Car", fuel.value, 0.1)  # type: ignore[arg-type]
    assert config.fuel is fuel
    car = Car(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config)
    declared = [channel.energy_port for channel in car.inputs] + [channel.energy_port for channel in car.outputs]
    ports = [port for port in declared if port is not None]
    assert [port.role for port in ports] == [lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION]
    assert ports[0].carrier.value in SankeyDiagram.VEHICLE_CARRIERS and ports[1].carrier == lt.EnergyBalanceCarrier.DRIVING
