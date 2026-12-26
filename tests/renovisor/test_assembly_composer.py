"""Tests of the composer, which puts the starting energy system of a renovated house together from assemblies.

The files ``energy_systems/household_*_building_sizer.composed.energy_system.yaml`` state the same houses written out,
and the golden references are computed from them. So the composer is right when it gives the same house as the file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar, Dict, List, Tuple

import pytest

from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.emitter import EnergySystemEmitter
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.renovisor.composer import AssemblyComposer, GeneratorBlueprints, SiteShape
from hisim.renovisor.translate import BaseFiles
from hisim.renovisor.vocabulary import HeatGenerator
from hisim.renovisor.whitelist import TranslatorError


class ComposedHouses:
    """The houses the composer can put together, beside the committed file of each."""

    #: Where the committed files live.
    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"

    #: Every generator without a solar collector, and those that can have one with it.
    CASES: ClassVar[List[Tuple[HeatGenerator, bool]]] = [
        (generator, with_solar_thermal)
        for generator, blueprint in GeneratorBlueprints.BY_GENERATOR.items()
        for with_solar_thermal in ([False, True] if blueprint.supports_solar_thermal else [False])
    ]

    @staticmethod
    def expanded(model: EnergySystemFile) -> Dict[str, Any]:
        """Return the file with every import replaced by its components, without its name and description."""
        flat, _ = expand_imports(model, AssemblyResolver.default())
        document = dict(EnergySystemEmitter.to_document(flat))
        return {key: value for key, value in document.items() if key not in ("name", "description")}


@pytest.mark.base
@pytest.mark.parametrize(("generator", "with_solar_thermal"), ComposedHouses.CASES)
def test_the_composed_house_is_the_committed_one(generator: HeatGenerator, with_solar_thermal: bool) -> None:
    """Catches a blueprint or a site template that differs from the file the golden references are computed from."""
    committed = load_energy_system(ComposedHouses.DIRECTORY / BaseFiles.select(generator, with_solar_thermal))
    composed = AssemblyComposer.compose(generator, with_solar_thermal)
    expected, actual = ComposedHouses.expanded(committed), ComposedHouses.expanded(composed)
    assert actual == expected
    assert list(actual["components"]) == list(expected["components"]), "the components are evaluated in another order"


@pytest.mark.base
def test_every_generator_with_a_committed_file_has_a_blueprint_that_names_its_component() -> None:
    """Catches a generator the composer does not know, and a wrong address of the generator in the expanded file."""
    assert set(GeneratorBlueprints.BY_GENERATOR) == set(BaseFiles.BY_GENERATOR)
    for generator, blueprint in GeneratorBlueprints.BY_GENERATOR.items():
        assert blueprint.generator_component == BaseFiles.generator_component(BaseFiles.select(generator, False))
        assert blueprint.supports_solar_thermal == BaseFiles.has_solar_thermal_wiring(generator)


@pytest.mark.base
def test_every_site_template_is_used() -> None:
    """Catches a site template no generator starts from, and a shape without a file."""
    shapes = {blueprint.site_shape for blueprint in GeneratorBlueprints.BY_GENERATOR.values()}
    assert {shape.file_name for shape in shapes} == {path.name for path in AssemblyComposer.SITES_DIRECTORY.iterdir()}
    assert shapes == set(SiteShape)


@pytest.mark.base
def test_two_houses_share_no_configuration() -> None:
    """Catches a value written into one house that shows up in the next one of the same process."""
    first = AssemblyComposer.compose(HeatGenerator.CONDENSING_GAS_HEATING, with_solar_thermal=False)
    first.components["Building"].config["number_of_apartments"] = 7.0  # type: ignore[index]
    second = AssemblyComposer.compose(HeatGenerator.CONDENSING_GAS_HEATING, with_solar_thermal=False)
    assert second.components["Building"].config["number_of_apartments"] == 1.0


@pytest.mark.base
def test_a_generator_without_a_blueprint_is_refused_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a new generator of the vocabulary that gets the energy system of another one."""
    monkeypatch.setattr(GeneratorBlueprints, "BY_GENERATOR", {})
    with pytest.raises(TranslatorError, match="oil_heating.* no assembly blueprint"):
        AssemblyComposer.compose(HeatGenerator.CONVENTIONAL_OIL_HEATING, with_solar_thermal=False)


@pytest.mark.base
def test_a_solar_collector_beside_a_generator_without_its_connection_is_refused_by_name() -> None:
    """Catches a collector that is left out in silence."""
    with pytest.raises(TranslatorError, match="district_heating.* no solar thermal wiring"):
        AssemblyComposer.compose(HeatGenerator.DISTRICT_HEATING, with_solar_thermal=True)
