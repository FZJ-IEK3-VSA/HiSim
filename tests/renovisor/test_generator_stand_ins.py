"""A heat generator priced as another kind says so on its row of the result (owner decision of 2026-12-22)."""

import copy
from typing import Any, Dict

import pytest

from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics_assets import GeneratorAssets
from hisim.renovisor.vocabulary import HeatGenerator

from tests.renovisor.test_emitters import translate

pytestmark = pytest.mark.base


class Plans:
    """The contract's mockup with one generator, planned or in place."""

    @staticmethod
    def planned(generator: str) -> Dict[str, Any]:
        """Return the mockup whose package installs the generator and nothing else."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": generator}}]
        return document

    @staticmethod
    def in_place(generator: str) -> Dict[str, Any]:
        """Return the mockup without a package whose house has the generator."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = []
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": generator}
        return document


@pytest.mark.parametrize("generator", [HeatGenerator.HYBRID_HEAT_PUMP, HeatGenerator.GROUND_SOURCE_HEAT_PUMP, HeatGenerator.HVO_HEATING])
def test_a_stand_in_is_flagged_on_its_cost_row(generator: HeatGenerator) -> None:
    """The report's subject notes, which the result prints beside the price, name it for a new and for a kept generator."""
    for document in (Plans.planned(generator.value), Plans.in_place(generator.value)):
        notes = translate(document).report.to_json()["subject_notes"]
        assert GeneratorAssets.STAND_IN_NOTES[generator] in notes.values(), document["package"]["measures"]


def test_a_generator_of_its_own_kind_has_no_note() -> None:
    """An air-source heat pump is what HiSim prices and simulates."""
    notes = translate(Plans.planned("air_source_heat_pump")).report.to_json()["subject_notes"]
    assert not set(GeneratorAssets.STAND_IN_NOTES.values()) & set(notes.values())
    assert not GeneratorAssets.stand_in_note("HeatPump", HeatGenerator.AIR_SOURCE_HEAT_PUMP)


def test_the_note_is_keyed_by_the_cost_subject() -> None:
    """The result finds the note by the generator's component name."""
    generator = HeatGenerator.HYBRID_HEAT_PUMP
    assert GeneratorAssets.stand_in_note("HeatPump", generator) == {"HeatPump": GeneratorAssets.STAND_IN_NOTES[generator]}
