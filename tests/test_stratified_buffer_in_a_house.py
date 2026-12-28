"""The layered space-heating buffer takes the place of the mixed one in every house by its class path alone."""

import shutil
from pathlib import Path
from typing import ClassVar, Iterator, List, Set, Tuple

import pytest
import yaml

from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.energy_system.schema_classes import ComponentClassScan
from hisim.renovisor.composer import AssemblyComposer
from tests.renovisor.composed_houses import ComposedHouses

pytestmark = pytest.mark.base


class HousesWithABuffer:
    """The energy systems whose heating assembly holds a space-heating buffer."""

    MIXED: ClassVar[str] = "hisim.components.simple_water_storage.SimpleHotWaterStorage"
    LAYERED: ClassVar[str] = "hisim.components.stratified_hot_water_storage.StratifiedHotWaterStorage"
    ENERGY_SYSTEMS: ClassVar[Path] = Path(__file__).resolve().parents[1] / "energy_systems"

    @classmethod
    def every_system(cls) -> Iterator[Tuple[str, EnergySystemFile]]:
        """Yield the committed composed files and the houses RenoVisor composes, each with a name for the message."""
        for path in sorted(cls.ENERGY_SYSTEMS.glob("*.composed.energy_system.yaml")):
            yield path.name, load_energy_system(path)
        for generator, with_solar_thermal in ComposedHouses.every_house():
            yield f"RenoVisor: {generator.value}, solar {with_solar_thermal}", AssemblyComposer.compose(generator, with_solar_thermal)


def test_every_house_with_a_buffer_takes_the_layered_one_by_its_class_path_alone(tmp_path: Path) -> None:
    """Catches a house whose heating circuit accepts only the mixed buffer: with the other class it would not be built."""
    library = tmp_path / "assemblies"
    shutil.copytree(HousesWithABuffer.ENERGY_SYSTEMS / "assemblies", library)
    for path in library.rglob("*.assembly.yaml"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(HousesWithABuffer.MIXED, HousesWithABuffer.LAYERED), encoding="utf-8")
    resolver = AssemblyResolver((library,))
    with_a_buffer: List[str] = []
    for name, system in HousesWithABuffer.every_system():
        class_paths = [entry.class_path for entry in expand_imports(system, resolver)[0].declared_entries()]
        assert HousesWithABuffer.MIXED not in class_paths, name
        if HousesWithABuffer.LAYERED in class_paths:
            with_a_buffer.append(name)
    assert len(with_a_buffer) >= 20


def test_the_test_partners_name_component_classes() -> None:
    """Catches a misspelt or renamed class in ``test_partners.yaml`` that no assembly of the library uses yet."""
    document = yaml.safe_load((HousesWithABuffer.ENERGY_SYSTEMS / "assemblies" / "test_partners.yaml").read_text(encoding="utf-8"))
    named: Set[str] = set()
    for entry in document["partners"].values():
        for port in entry["component"].get("ports", {}).values():
            partner = port.get("partner", [])
            named.update([partner] if isinstance(partner, str) else partner)
        serves = entry.get("serves", [])
        for served in [serves] if isinstance(serves, dict) else serves:
            named.update(served.get("other_end", []))
    assert {"SimpleHotWaterStorage", "StratifiedHotWaterStorage"} <= named
    assert named <= {component_class.__name__ for component_class in ComponentClassScan.collect()}
