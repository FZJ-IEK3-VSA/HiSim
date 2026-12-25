"""Which houses the assembly test contracts expect to be warm."""

from pathlib import Path
from typing import ClassVar, List

import pytest

from hisim.energy_system.assemblies.testing.checks import HeatDelivery
from hisim.energy_system.assemblies.testing.isolation import SIMULATION_PARAMETERS
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system

pytestmark = pytest.mark.assemblies


class ComposedHouse:
    """A composed household, built without a simulation."""

    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"

    @classmethod
    def heated_buildings(cls, stem: str, results: Path) -> List[str]:
        """The names of the buildings the contracts count as heated in the household ``stem``."""
        parameters = SimulationParametersReader.build(dict(SIMULATION_PARAMETERS), str(results))
        built = build_energy_system(cls.DIRECTORY / f"{stem}.composed.energy_system.yaml", parameters)
        components = [wrapper.my_component for wrapper in built.simulator.wrapped_components]
        return HeatDelivery.heated_buildings({component.component_name: component for component in components})


@pytest.mark.parametrize(
    "stem, heated",
    [
        ("household_gas_building_sizer", ["Building"]),
        ("household_electric_heating_building_sizer", ["Building"]),
        ("simple_air_conditioner_household_building_sizer", []),
    ],
)
def test_a_house_is_heated_by_a_device_that_heats(stem: str, heated: List[str], tmp_path: Path) -> None:
    """Emitters and an electric heater make a house one that must reach its set temperature; an air conditioner does not.

    Catches a house with only an air conditioner that must be 20 °C warm in January, and a heated house nobody checks.
    """
    assert ComposedHouse.heated_buildings(stem, tmp_path) == heated
