"""Tests of the composer, which puts the starting energy system of a renovated house together from assemblies.

The files ``energy_systems/household_*_building_sizer.composed.energy_system.yaml`` state the same houses written out,
and the golden references are computed from them. So the composer is right when it gives the same house as the file.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

import pytest

from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.emitter import EnergySystemEmitter
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile
from hisim.renovisor.composer import AssemblyComposer, GeneratorBlueprints, SiteShape
from hisim.renovisor.vocabulary import HeatGenerator
from hisim.renovisor.whitelist import TranslatorError
from tests.renovisor.composed_houses import ComposedHouses
from tests.renovisor.test_translate import baseline, translate


def expanded(model: EnergySystemFile) -> Dict[str, Any]:
    """Return the file with every import replaced by its components, without its name and description."""
    flat, _ = expand_imports(model, AssemblyResolver.default())
    document = dict(EnergySystemEmitter.to_document(flat))
    return {key: value for key, value in document.items() if key not in ("name", "description")}


@pytest.mark.base
@pytest.mark.parametrize(("house", "file_name"), ComposedHouses.COMMITTED.items(), ids=ComposedHouses.COMMITTED.values())
def test_the_composed_house_is_the_committed_one(house: Tuple[HeatGenerator, bool], file_name: str) -> None:
    """Catches a blueprint or a site template that differs from the file the golden references are computed from."""
    expected = expanded(load_energy_system(ComposedHouses.DIRECTORY / file_name))
    actual = expanded(AssemblyComposer.compose(*house))
    assert actual == expected
    assert list(actual["components"]) == list(expected["components"]), "the components are evaluated in another order"


@pytest.mark.base
@pytest.mark.parametrize(("generator", "with_solar_thermal"), ComposedHouses.every_house())
def test_every_house_expands_and_has_its_generator(generator: HeatGenerator, with_solar_thermal: bool) -> None:
    """Catches an assembly that does not fit the site template, and a wrong address of the generator."""
    components = expanded(AssemblyComposer.compose(generator, with_solar_thermal))["components"]
    assert GeneratorBlueprints.of(generator).generator_component in components
    assert ("solar-Collector" in components) is with_solar_thermal


@pytest.mark.base
def test_every_generator_of_the_vocabulary_has_a_blueprint() -> None:
    """Catches a generator a request can name and the composer does not know."""
    assert set(GeneratorBlueprints.BY_GENERATOR) == set(HeatGenerator)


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
@pytest.mark.parametrize("generator", HeatGenerator.heat_pumps(), ids=lambda generator: generator.value)
@pytest.mark.parametrize("with_solar_thermal", [False, True])
def test_the_energy_manager_shifts_every_heat_pump(generator: HeatGenerator, with_solar_thermal: bool) -> None:
    """Catches a heat pump that stops using the photovoltaic surplus because the house has a solar collector."""
    components = expanded(AssemblyComposer.compose(generator, with_solar_thermal))["components"]
    for controller in ("heating-ControllerSH", "heating-ControllerDHW"):
        assert "control-EMS" in components[controller]["inputs"], controller


@pytest.mark.base
@pytest.mark.parametrize("generator", HeatGenerator, ids=lambda generator: generator.value)
def test_a_collector_is_simulated_beside_every_generator(generator: HeatGenerator) -> None:
    """Catches a house whose solar collector is left out because of its heating, as an oil house's was."""
    document = baseline({"already_performed_measures.heating_system": {"type_of_system": generator.value}})
    if generator is HeatGenerator.ELECTRIC_HEATING:
        document["home_inventory"]["already_performed_measures"]["heat_distribution_system"] = {}
    document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}]
    translated = translate(document)
    assert "solar" in translated.model.imports
    measures = translated.report.to_json()["measures"]
    assert len(measures) == 1
    line = measures[0]
    assert line["status"] != "not_implemented_yet" and line["targets"]
