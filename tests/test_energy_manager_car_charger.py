"""The energy manager's feed from the charge controller of an electric car: one by default, none where a setup connected it."""

from typing import ClassVar, List, Tuple

import pytest
from pylpg.lpgdata import ChargingStationSets

from hisim import loadtypes as lt
from hisim.components.controller_l1_generic_ev_charge import ChargingStationConfig, L1Controller
from hisim.components.controller_l2_energy_management_system import EMSConfig, L2GenericEnergyManagementSystem
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


class CarHouse:
    """An energy manager and the charge controllers of a house with one or two cars, connected to nothing yet."""

    PARAMETERS: ClassVar[SimulationParameters] = SimulationParameters.one_day_only(2021, 900)

    #: The tags every feed from a car's charge controller carries.
    TAGS: ClassVar[Tuple[lt.ComponentType, lt.InandOutputType]] = (
        lt.ComponentType.CAR_BATTERY, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED,
    )

    @classmethod
    def manager(cls) -> L2GenericEnergyManagementSystem:
        """The energy manager of the house."""
        manager: L2GenericEnergyManagementSystem = L2GenericEnergyManagementSystem(
            cls.PARAMETERS, EMSConfig.preset_optimize_own_consumption("EnergyManager")
        )
        return manager

    @classmethod
    def charger(cls, name: str) -> L1Controller:
        """The charge controller of one car with a wallbox of 11 kW."""
        config = ChargingStationConfig.for_charging_station_set(name, ChargingStationSets.Charging_At_Home_with_11_kW)
        return L1Controller(my_simulation_parameters=cls.PARAMETERS, config=config)

    @classmethod
    def connect(cls, manager: L2GenericEnergyManagementSystem, charger: L1Controller, rank: int) -> None:
        """Connect one charger at a rank of the setup's own, as a Python setup does."""
        manager.add_component_input_and_connect(
            source_object_name=charger.component_name, source_component_output=L1Controller.BatteryChargingPowerToEMS,
            source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT, source_tags=list(cls.TAGS), source_weight=rank,
        )

    @classmethod
    def connect_automatically(cls, manager: L2GenericEnergyManagementSystem, charger: L1Controller) -> None:
        """Connect one charger by the default connection, as the simulator does."""
        manager.connect_with_dynamic_connections_list(manager.get_dynamic_default_connections(charger))

    @staticmethod
    def feeds(manager: L2GenericEnergyManagementSystem) -> List[Tuple[str, str, int]]:
        """The charger, the output and the rank of every feed the manager has."""
        ports = {port.field_name: port for port in manager.inputs}
        found = [(ports[feed.source_component_class], feed.source_weight) for feed in manager.my_component_inputs]
        return [(str(port.src_object_name), str(port.src_field_name), rank) for port, rank in found]


def test_a_car_is_ranked_between_the_heat_generators_and_the_home_battery() -> None:
    """A charger nobody connected is fed at rank 5: the car charges on the surplus before the home battery does, at 6.

    Catches a car the energy manager does not see, and one that takes another device's rank.
    """
    manager = CarHouse.manager()
    CarHouse.connect_automatically(manager, CarHouse.charger("Charger_1"))

    assert CarHouse.feeds(manager) == [("Charger_1", L1Controller.BatteryChargingPowerToEMS, 5)]
    ranks = manager.DEFAULT_WEIGHTS
    assert ranks[lt.ComponentType.SOLAR_THERMAL_SYSTEM] < ranks[lt.ComponentType.CAR_BATTERY] < ranks[lt.ComponentType.BATTERY]


def test_a_charger_the_setup_connected_is_not_fed_a_second_time() -> None:
    """In a house with two cars that the setup connected at the ranks 5 and 7, the automatic connection adds nothing.

    Catches a house with two cars that is refused because both chargers would be connected twice.
    """
    manager, chargers = CarHouse.manager(), [CarHouse.charger("Charger_1"), CarHouse.charger("Charger_2")]
    for charger, rank in zip(chargers, (5, 7), strict=True):
        CarHouse.connect(manager, charger, rank)
    for charger in chargers:
        CarHouse.connect_automatically(manager, charger)

    assert CarHouse.feeds(manager) == [
        ("Charger_1", L1Controller.BatteryChargingPowerToEMS, 5), ("Charger_2", L1Controller.BatteryChargingPowerToEMS, 7),
    ]
