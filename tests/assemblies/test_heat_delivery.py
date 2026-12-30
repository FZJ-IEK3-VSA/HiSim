"""Which houses the assembly test contracts expect to be warm."""

from pathlib import Path
from typing import ClassVar, List

import pytest
import yaml

from hisim.components.building import Building, BuildingConfig
from hisim.config import SizingContext
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.simulationparameters import SimulationParameters
from tests.assemblies.checks import HeatDelivery
from tests.assemblies.isolation import SIMULATION_PARAMETERS
from tests.room_air_device import RoomAirDevice

pytestmark = pytest.mark.assemblies


class ComposedHouse:
    """A composed household, built without a simulation."""

    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"

    @classmethod
    def heated_buildings(cls, file: Path, results: Path) -> List[str]:
        """The names of the buildings the contracts count as heated in the composed household of a file."""
        parameters = SimulationParametersReader.build(dict(SIMULATION_PARAMETERS), str(results))
        built = build_energy_system(file, parameters)
        components = [wrapper.my_component for wrapper in built.simulator.wrapped_components]
        return HeatDelivery.heated_buildings({component.component_name: component for component in components})


@pytest.mark.parametrize(
    "stem, heated",
    [
        ("household_gas_building_sizer", ["Building"]),
        ("household_electric_heating_building_sizer", ["Building"]),
        ("air_conditioner_household_building_sizer", ["Building"]),
    ],
)
def test_a_house_is_heated_by_a_device_that_heats(stem: str, heated: List[str], tmp_path: Path) -> None:
    """Emitters, an electric heater and an air conditioner with heating points make a house one that must reach its set temperature.

    Catches a heated house nobody checks.
    """
    assert ComposedHouse.heated_buildings(ComposedHouse.DIRECTORY / f"{stem}.composed.energy_system.yaml", tmp_path) == heated


def test_a_house_whose_only_device_cools_is_not_heated(tmp_path: Path) -> None:
    """Catches a house with a unit that only cools which must be 20 °C warm in January."""
    document = yaml.safe_load(
        (ComposedHouse.DIRECTORY / "air_conditioner_household_building_sizer.composed.energy_system.yaml").read_text(encoding="utf-8")
    )
    document["imports"]["air_conditioning"]["assembly"] = "cooling/air_conditioner"
    house = tmp_path / "cooled.composed.energy_system.yaml"
    house.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    assert not ComposedHouse.heated_buildings(house, tmp_path / "results")


def test_any_device_tagged_for_room_air_heating_marks_the_building_as_heated() -> None:
    """HeatDelivery recognizes room-air heating through the building's channel without knowing the device's class."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    building_config = BuildingConfig.preset_german_single_family_home("Building").resolve(
        SizingContext(heating_reference_temperature_in_celsius=-7.0)
    )
    building = Building(my_simulation_parameters=parameters, config=building_config)
    device = RoomAirDevice("FanCoil")
    RoomAirDevice.wire(building, device)
    assert HeatDelivery.heated_buildings({"Building": building}) == ["Building"]
