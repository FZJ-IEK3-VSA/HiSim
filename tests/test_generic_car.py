"""Tests of the car's construction from configuration alone and of the driving-profile hand-off.

``Car`` used to demand a third constructor argument carrying two full-year time series, which made
it the only component a declarative energy-system file could not build. These tests pin the design
that removed it: the configuration carries the *identity* of the driving profile
(``household_name`` and ``car_name``), the occupancy publishes every profile it produced into the
per-simulation repository, and the car looks its own up in ``i_prepare_simulation``.

The failure modes get as much attention as the happy path on purpose. A car that finds no profile
and quietly simulated a vehicle that never moves would silently corrupt every electricity KPI of
the run, so the tests below check not only that the lookup raises but that the message names the
household, the car, and whichever of the two causes applied — nothing published at all (the
ordering assumption broke) or nothing under this identity (the names are wrong).
"""

import inspect
from typing import ClassVar

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.generic_car import Car, CarConfig
from hisim.components.shared import (
    CarProfileHandover,
    CarProfileKey,
    CarProfileNotPublishedError,
    GenericCarInformation,
)
from hisim.config import ComponentID, constructors_of
from hisim.lpg.household_result import LpgCarRecord, LpgHouseholdResult
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


class Households:
    """Builders of the household results the tests take cars from, as the LoadProfileGenerator's result files would give them."""

    #: Minutes of location and distance data a one-day, minute-resolution run consumes.
    MINUTES_PER_DAY: ClassVar[int] = 1440

    @classmethod
    def of(cls, household_name: str, *car_names: str) -> LpgHouseholdResult:
        """Builds one household's result of one day with the given cars and nothing else.

        Every car is at home but in the day's last minute, in which it reaches the workplace: the first car after 1000 m, the
        second after 2000 m, and so on.

        Args:
            household_name: The household's display name.
            *car_names: The cars' display names; none for a household without a car.

        Returns:
            The household's result.
        """
        nothing = [0.0] * cls.MINUTES_PER_DAY
        return LpgHouseholdResult(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=nothing,
            persons_at_low_activity=nothing,
            electricity_per_minute_in_kwh=nothing,
            electricity_without_flexible_appliances_per_minute_in_kwh=nothing,
            warm_water_per_minute_in_liter=nothing,
            inner_device_heat_gains_per_minute_in_kwh=nothing,
            cars=[
                LpgCarRecord(
                    car_name=car_name,
                    household_name=household_name,
                    location_code_per_minute=[1] * (cls.MINUTES_PER_DAY - 1) + [2],
                    driven_distance_per_minute_in_meter=[0.0] * (cls.MINUTES_PER_DAY - 1) + [1000.0 * number],
                )
                for number, car_name in enumerate(car_names, start=1)
            ],
            flexibility_events=[],
        )


def _car_config(name: str, household_name: str, car_name: str) -> CarConfig:
    """A car configuration for a test that publishes its driving profile by hand.

    The occupancy identity is what the car's cache key is completed with in a real setup, where the
    occupancy config contributes it; here there is no occupancy component, only a profile placed in the
    repository directly, so the identity is a description of that.

    Args:
        name: The car's component name.
        household_name: The household the profile is filed under.
        car_name: The car within that household.

    Returns:
        CarConfig: buildable, with the identity set.
    """
    config = CarConfig.for_household(name=name, household_name=household_name, car_name=car_name)
    config.occupancy_identity = f"profile published by the test for {household_name}"
    return config


@pytest.mark.base
def test_the_car_constructor_takes_nothing_but_parameters_config_and_display():
    """The car is buildable the way the executor builds every component, and only that way.

    This is the whole point of the change: ``wiring.py`` calls
    ``component_class(my_simulation_parameters=…, config=…)`` and nothing else, so a third
    mandatory parameter is exactly what made this component unrecordable.
    """
    parameters = list(inspect.signature(Car.__init__).parameters)
    assert parameters == ["self", "my_simulation_parameters", "config", "my_display_config"]
    mandatory = [
        name
        for name, parameter in inspect.signature(Car.__init__).parameters.items()
        if name != "self" and parameter.default is inspect.Parameter.empty
    ]
    assert mandatory == ["my_simulation_parameters", "config"]


@pytest.mark.base
def test_for_household_is_the_configs_named_constructor_and_costs_both_fuels():
    """``for_household`` is discoverable as a constructor and reproduces the former defaults.

    The two ``get_default_*`` factories it replaced carried these exact numbers, so a difference
    here would silently change every car cost KPI in the fleet.
    """
    assert list(constructors_of(CarConfig)) == ["for_household"]

    electric = CarConfig.for_household(name="ElectricCar", household_name="CHR01", car_name="SmallCar")
    assert electric.component_id == ComponentID(name="ElectricCar")
    assert electric.household_name == "CHR01"
    assert electric.car_name == "SmallCar"
    assert electric.fuel == lt.LoadTypes.ELECTRICITY
    assert (electric.consumption_per_km, electric.device_co2_footprint_in_kg) == (0.15, 8899.4)
    assert (electric.investment_costs_in_euro, electric.maintenance_costs_in_euro_per_year) == (44498.0, 889.96)
    assert electric.lifetime_in_years == 18.0

    diesel = CarConfig.for_household(
        name="DieselCar", household_name="CHR01", car_name="SmallCar", fuel=lt.LoadTypes.DIESEL
    )
    assert (diesel.consumption_per_km, diesel.device_co2_footprint_in_kg) == (0.06, 9139.3)
    assert (diesel.investment_costs_in_euro, diesel.maintenance_costs_in_euro_per_year) == (32035.0, 640.7)


@pytest.mark.base
def test_a_car_running_on_anything_else_is_refused():
    """Only the two vehicles the cost database knows can be configured, and loudly so."""
    with pytest.raises(ValueError, match="no other vehicle is costed"):
        CarConfig.for_household(name="GasCar", household_name="CHR01", car_name="SmallCar", fuel=lt.LoadTypes.GAS)


@pytest.mark.base
def test_two_cars_of_one_household_keep_separate_profiles():
    """The profile key is the household *and* the car, so a two-car household does not collapse.

    Keying by household alone — which the old payload dictionary did — silently dropped every car
    but the last of a household, which is precisely the kind of quiet wrong answer the hand-off is
    written to make impossible.
    """
    profiles = GenericCarInformation([Households.of("CHR01 Couple", "Small Car", "Van")]).driving_profiles
    assert set(profiles) == {
        CarProfileKey(household_name="CHR01_Couple", car_name="Small_Car"),
        CarProfileKey(household_name="CHR01_Couple", car_name="Van"),
    }
    assert [sum(profile.car.driven_distance_per_minute_in_meter) for profile in profiles.values()] == [1000.0, 2000.0]


@pytest.mark.base
def test_a_household_without_a_car_beside_one_with_cars_adds_none():
    """Catches a building refused because one of its households has no car, as it was while the raw files were read."""
    households = [Households.of("CHR07 Single"), Households.of("CHR05 Family", "Car 1", "Car 2"), Households.of("CHR01 Couple", "Car 1")]

    assert [key.describe() for key in GenericCarInformation(households).driving_profiles] == [
        "household 'CHR05_Family', car 'Car_1'",
        "household 'CHR05_Family', car 'Car_2'",
        "household 'CHR01_Couple', car 'Car_1'",
    ]


@pytest.mark.base
def test_publishing_twice_under_one_key_is_refused():
    """Two occupancies claiming one car is a modelling error, not a last-writer-wins race."""
    repository = SimRepository()
    profiles = GenericCarInformation([Households.of("CHR01", "Small Car")]).driving_profiles
    CarProfileHandover.publish(repository=repository, profiles=profiles)
    with pytest.raises(ValueError, match="Two occupancy components published"):
        CarProfileHandover.publish(repository=repository, profiles=profiles)


@pytest.mark.base
def test_a_car_prepared_before_its_occupancy_says_so():
    """With nothing published, the failure names the car and points at the component order.

    This is the ordering hazard the design introduces: preparation runs in registration order, so a
    car registered before its occupancy would look up a profile that does not exist yet.
    """
    car = Car(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60),
        config=_car_config(name="Car", household_name="CHR01", car_name="Small_Car"),
    )
    car.set_sim_repo(SimRepository())
    with pytest.raises(CarProfileNotPublishedError) as raised:
        car.i_prepare_simulation()
    message = str(raised.value)
    assert "household 'CHR01', car 'Small_Car'" in message
    assert "before its occupancy" in message


@pytest.mark.base
def test_a_car_naming_a_profile_nobody_published_lists_the_ones_that_exist():
    """A misspelled household or car name is reported together with what was actually published."""
    repository = SimRepository()
    CarProfileHandover.publish(
        repository=repository,
        profiles=GenericCarInformation([Households.of("CHR01", "Small Car")]).driving_profiles,
    )
    car = Car(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60),
        config=_car_config(name="Car", household_name="CHR99", car_name="Truck"),
    )
    car.set_sim_repo(repository)
    with pytest.raises(CarProfileNotPublishedError) as raised:
        car.i_prepare_simulation()
    message = str(raised.value)
    assert "household 'CHR99', car 'Truck'" in message
    assert "household 'CHR01', car 'Small_Car'" in message


@pytest.mark.base
def test_a_car_registered_with_a_simulator_finds_the_published_profile():
    """The whole hand-off end to end: publish, prepare, and the car holds its own series."""
    repository = SimRepository()
    CarProfileHandover.publish(
        repository=repository,
        profiles=GenericCarInformation([Households.of("CHR01", "Small Car"), Households.of("CHR02", "Small Car", "Van")]).driving_profiles,
    )
    car = Car(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60),
        config=_car_config(name="VanOfCHR02", household_name="CHR02", car_name="Van"),
    )
    car.set_sim_repo(repository)
    car.i_prepare_simulation()
    assert car.driving_profile is not None and car.driving_profile.car.car_name == "Van"
    assert len(car.meters_driven) == Households.MINUTES_PER_DAY
    assert sum(car.meters_driven) == 2000.0


@pytest.mark.base
def test_a_second_car_of_the_same_run_reads_the_first_ones_profile_from_the_cache_unchanged(tmp_path):
    """A cold and a warm preparation of the same car give the same series, and the warm one is a hit.

    The run is at 900 s, so the producer sums the distances and votes the locations per timestep
    before the profile is filed. Catches: a key that is not stable between two identical runs (the
    second car would recompute, and a second entry would appear) and a cache read that loses
    precision or rows (the warm series would differ from the cold one).
    """
    repository = SimRepository()
    CarProfileHandover.publish(
        repository=repository,
        profiles=GenericCarInformation([Households.of("CHR01", "Small Car"), Households.of("CHR02", "Small Car", "Van")]).driving_profiles,
    )
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    simulation_parameters.cache_dir_path = str(tmp_path)
    config = _car_config(name="VanOfCHR02", household_name="CHR02", car_name="Van")

    cold = Car(my_simulation_parameters=simulation_parameters, config=config)
    cold.set_sim_repo(repository)
    cold.i_prepare_simulation()
    assert len(list(tmp_path.glob("*.cache"))) == 1

    warm = Car(my_simulation_parameters=simulation_parameters, config=config)
    warm.set_sim_repo(repository)
    assert cold.driving_profile is not None
    assert warm.cache_entry(warm.build_calculation_inputs(cold.driving_profile)).exists
    warm.i_prepare_simulation()

    assert len(list(tmp_path.glob("*.cache"))) == 1
    assert len(warm.meters_driven) == simulation_parameters.timesteps
    assert list(warm.meters_driven) == list(cold.meters_driven)
    assert list(warm.car_location) == list(cold.car_location)
    assert sum(warm.meters_driven) > 0


@pytest.mark.base
def test_households_without_a_car_give_a_setup_no_car_information():
    """Catches a setup that counts its cars building none and running on: it is told that no household has a car and why.

    An occupancy whose households have no car does not ask, as it is entirely legal
    (``test_household_electricity_sizing_fact.py`` prepares one).
    """
    with pytest.raises(ValueError, match="None of the occupancy's 1 computed households has a car"):
        GenericCarInformation([Households.of("CHR07 Single")])
    with pytest.raises(ValueError, match="None of the occupancy's 0 computed households has a car"):
        GenericCarInformation([])


@pytest.mark.base
def test_an_electric_car_takes_its_electricity_from_its_battery_and_turns_it_into_driving():
    """The electric car reads its battery's discharge as vehicle electricity in and turns it into driving energy.

    One 900 s step with 1500 m driven at 0.15 kWh/km uses 900 W. Catches the battery input without its port or with
    a carrier the electricity meter would read, and driving energy sent anywhere but the driving node.
    """
    car = Car(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=_car_config(name="ElectricCar", household_name="CHR01", car_name="SmallCar"),
    )
    assert len(car.inputs) == 1
    battery_input = car.inputs[0]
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
    battery_input.source_output = discharge
    fft.add_global_index_of_components([car, discharge])
    car.meters_driven = [1500.0]
    car.car_location = [0]
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([car, discharge]))
    stsv.values[discharge.global_index] = 900.0
    car.i_simulate(0, stsv, False)
    values = {output.field_name: stsv.values[output.global_index] for output in car.outputs}
    assert values[Car.ElectricityOutput] == pytest.approx(900.0, rel=1e-12)


@pytest.mark.base
def test_a_diesel_car_reads_no_battery_and_declares_no_port_yet():
    """A diesel car has no battery to read; its fuel in litres cannot carry an energy port, so it declares none yet.

    Catches the battery input made mandatory for a car that has no battery, which would fail every diesel run.
    """
    config = CarConfig.for_household(name="DieselCar", household_name="CHR01", car_name="SmallCar", fuel=lt.LoadTypes.DIESEL)
    config.occupancy_identity = "profile published by the test for CHR01"
    car = Car(my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config=config)
    assert not car.inputs and not car.default_connections
    assert all(output.energy_port is None for output in car.outputs)
