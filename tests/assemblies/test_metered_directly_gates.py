"""Build-only gates for the metered_directly shape of every composed family that has an energy manager.

Each row of :data:`~hisim.energy_system.assemblies.twins.COMPOSED_TWINS` with a battery is derived from its composed
file by :func:`~hisim.energy_system.assemblies.twins.metered_directly_shape` — the battery and control imports and the
optional bindings naming them dropped — and built without a simulation. The electricity meter of the derived house
counts every electricity output of the house itself, and every other component is the one of the whole house.

One such house is committed for the golden check. It is held equal to the derived shape, and its wiring to that of the
house RenoVisor builds without a battery.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar, Dict, List, Set, Tuple

import pytest
import yaml

from hisim import loadtypes as lt
from hisim.components.advanced_battery_bslib import Battery
from hisim.components.controller_l1_battery import BatteryController
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.energy_system.assemblies.testing.isolation import SIMULATION_PARAMETERS
from hisim.energy_system.assemblies.twins import COMPOSED_TWINS, metered_directly_shape
from hisim.energy_system.executor import BuiltEnergySystem, SimulationParametersReader, build_energy_system
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.energy_system.schema_classes import recorded_class_path
from hisim.renovisor.vocabulary import HeatGenerator
from tests.renovisor.test_energy_management import Houses
from tests.renovisor.test_translate import translate


class HouseWithoutManager:
    """One composed house, built once as it is and once without its battery and energy manager."""

    #: The directory of the composed files.
    ENERGY_SYSTEMS: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"
    #: The classes that go with the energy manager, as an energy-system file names them.
    DROPPED: ClassVar[Set[str]] = {
        recorded_class_path(dropped) for dropped in (Battery, BatteryController, L2GenericEnergyManagementSystem)
    }
    #: The electricity meter of every composed house.
    METER: ClassVar[str] = "grid-ElectricityMeter"
    #: The roles of the electricity a meter counts: what a component draws and what it feeds in, not what it loses or stores.
    METERED_ROLES: ClassVar[Tuple[lt.EnergyRole, ...]] = (lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION)

    def __init__(self, stem: str, directory: Path) -> None:
        """Build both shapes of the house ``stem``; ``directory`` takes the derived file and the unused result folders."""
        self.composed = COMPOSED_TWINS[stem].composed
        whole = load_energy_system(self.ENERGY_SYSTEMS / self.composed)
        self.whole = self.components(self.build(whole, directory / "whole"))
        self.built = self.build(metered_directly_shape(whole), directory / "metered_directly")

    @classmethod
    def stems(cls) -> List[str]:
        """The houses with a home battery, and with it an energy manager."""
        return [stem for stem, entry in sorted(COMPOSED_TWINS.items()) if "Battery" in entry.rename.values()]

    def build(self, model: EnergySystemFile, directory: Path) -> BuiltEnergySystem:
        """Write ``model`` into ``directory`` and build it without a simulation."""
        directory.mkdir(parents=True)
        path = directory / self.composed
        path.write_text(dump_energy_system(model), encoding="utf-8")
        return build_energy_system(path, SimulationParametersReader.build(dict(SIMULATION_PARAMETERS), str(directory / "results")))

    @staticmethod
    def components(built: BuiltEnergySystem) -> Dict[str, Any]:
        """The components of a built house as its file would write them, in the order they are evaluated."""
        components: Dict[str, Any] = yaml.safe_load(dump_energy_system(built.model))["components"]
        return components

    def electricity_outputs(self) -> Set[str]:
        """Every output of the house without manager that carries electricity a meter counts.

        Example: ``heating-HeatPump.ElectricalInputPowerDHW``. The outputs are found by the energy port they declare,
        so a new consumer in an assembly is asked for here without being named.
        """
        return {
            f"{output.component_name}.{output.field_name}"
            for wrapped in self.built.simulator.wrapped_components
            for output in wrapped.my_component.outputs
            if output.energy_port is not None
            and output.energy_port.carrier is lt.EnergyBalanceCarrier.ELECTRICITY
            and output.energy_port.role in self.METERED_ROLES
        }

    def without_the_dropped(self) -> Dict[str, Any]:
        """The whole house's components without battery, battery controller and manager and without the inputs that read them."""
        dropped = {name for name, entry in self.whole.items() if entry["class"] in self.DROPPED}
        kept: Dict[str, Any] = {}
        for name, entry in self.whole.items():
            if name in dropped:
                continue
            inputs = [item for item in entry.get("inputs", []) if self.source_of(item) not in dropped]
            kept[name] = {**{key: value for key, value in entry.items() if key != "inputs"}, **({"inputs": inputs} if inputs else {})}
        return kept

    @staticmethod
    def source_of(item: Any) -> str:
        """The component an input item reads: ``"Weather"`` or ``{"from": "Weather.Azimuth", ...}`` gives ``Weather``."""
        source: str = item if isinstance(item, str) else item["from"]
        return source.split(".", maxsplit=1)[0]


@pytest.fixture(scope="module", name="house", params=HouseWithoutManager.stems())
def fixture_house(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> HouseWithoutManager:
    """One house in both shapes, built once for the tests of it."""
    return HouseWithoutManager(request.param, tmp_path_factory.mktemp(f"{request.param}_metered_directly"))


@pytest.mark.assemblies
def test_without_its_manager_the_meter_counts_every_electricity_output_itself(house: HouseWithoutManager) -> None:
    """Catches a consumer whose electricity no longer reaches the meter when the house has no energy manager.

    Example: a heat pump assembly that offers its electricity to the energy manager only. Its house without a battery
    would be billed for the residents alone.
    """
    feeds = HouseWithoutManager.components(house.built)[house.METER]["inputs"]
    assert sorted(feed["from"] for feed in feeds) == sorted(house.electricity_outputs())
    producers = {feed["from"] for feed in feeds if feed["tags"] == ["ELECTRICITY_PRODUCTION"]}
    assert producers == {"pv-pv_system-PVSystem.ElectricityOutput"}
    assert all(feed["tags"] == ["ELECTRICITY_CONSUMPTION_UNCONTROLLED"] for feed in feeds if feed["from"] not in producers)
    assert all(feed["weight"] == 999 and "dispatch" not in feed for feed in feeds)


@pytest.mark.assemblies
def test_without_its_manager_every_other_component_and_the_order_stay_as_they_are(house: HouseWithoutManager) -> None:
    """Catches an optional binding that changes more than the wires to the battery and the energy manager."""
    without_manager = HouseWithoutManager.components(house.built)
    expected = house.without_the_dropped()
    assert list(without_manager) == list(expected)
    for name, entry in expected.items():
        if name != house.METER:
            assert without_manager[name] == entry, name


class CommittedHouse:
    """The heat pump house without battery and energy manager that the golden check runs, and the houses it stands for."""

    ENERGY_SYSTEMS: ClassVar[Path] = HouseWithoutManager.ENERGY_SYSTEMS
    #: The committed file, and the house it is without its battery and energy manager.
    STEM: ClassVar[str] = "household_heatpump_without_energy_manager"
    WHOLE: ClassVar[str] = "household_heatpump_building_sizer"
    #: The array in the committed file.
    ARRAY: ClassVar[str] = "pv-pv_system-PVSystem"
    #: What a component's entry says of its wires.
    WIRING: ClassVar[Tuple[str, ...]] = ("class", "inputs", "observes")

    @classmethod
    def model(cls, stem: str) -> EnergySystemFile:
        """Load one composed house."""
        return load_energy_system(cls.ENERGY_SYSTEMS / COMPOSED_TWINS[stem].composed)

    @classmethod
    def wiring(cls, model: EnergySystemFile, directory: Path) -> Dict[str, Any]:
        """Build a house and return each component's class and inputs, in the order they are evaluated.

        A house's one array gets the name of the committed file's, since RenoVisor names an array after its roof face.
        """
        directory.mkdir()
        path = directory / f"{model.name}.energy_system.yaml"
        path.write_text(dump_energy_system(model), encoding="utf-8")
        built = build_energy_system(path, SimulationParametersReader.build(dict(SIMULATION_PARAMETERS), str(directory / "results")))
        [array] = [name for name in built.model.components if name.endswith("-PVSystem")]
        components = yaml.safe_load(dump_energy_system(built.model).replace(array, cls.ARRAY))["components"]
        return {name: {key: entry.get(key) for key in cls.WIRING} for name, entry in components.items()}


@pytest.mark.assemblies
def test_the_committed_house_is_the_heat_pump_house_without_battery_and_energy_manager() -> None:
    """Catches the two files drifting apart, for example a storage resized in the heat pump house alone."""
    committed = CommittedHouse.model(CommittedHouse.STEM)
    derived = metered_directly_shape(CommittedHouse.model(CommittedHouse.WHOLE))
    assert dump_energy_system(committed) == dump_energy_system(
        derived.model_copy(update={"name": committed.name, "description": committed.description})
    )


@pytest.mark.assemblies
def test_the_committed_house_is_wired_as_renovisor_wires_a_house_without_a_battery(tmp_path: Path) -> None:
    """Catches a golden week of a house RenoVisor no longer builds.

    The two houses differ in weather, building and sizes. Their components, their order and every input must be equal, the
    meter's feeds among them.
    """
    house = Houses.house(HeatGenerator.AIR_SOURCE_HEAT_PUMP, faces=Houses.EIGHT_KILOWATT)
    translated = CommittedHouse.wiring(translate(house).model, tmp_path / "translated")
    committed = CommittedHouse.wiring(CommittedHouse.model(CommittedHouse.STEM), tmp_path / "committed")

    assert list(committed) == list(translated)
    assert committed == translated
    assert committed[HouseWithoutManager.METER]["inputs"]
