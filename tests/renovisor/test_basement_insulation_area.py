"""The area the two basement insulation measures cover (``hisim/renovisor/layers.py``)."""

from typing import Optional

import pytest

from hisim.economics.provenance import ParameterOrigin
from hisim.renovisor.apply import AddedLayer, MeasureRegistry, apply
from hisim.renovisor.layers import BasementInsulationArea, ElementAreas, EnvelopeLayers, SimulatedEnvelope
from hisim.renovisor.request import House, Material, Request
from hisim.renovisor.vocabulary import ThermalElement
from hisim.renovisor.whitelist import Whitelist
from tests.renovisor.test_economics_context import _building, _built, _mockup

pytestmark = pytest.mark.base


class TestTheAssumedArea:
    """`BasementInsulationArea.of` and what it says about itself."""

    @pytest.mark.parametrize("measure_id, area_in_m2", [("basement_internal_insulation", 188.0), ("basement_external_insulation", 88.0)])
    def test_the_walls_stand_below_the_outer_walls(self, measure_id: str, area_in_m2: float) -> None:
        """40 m of outer walls are 88 m2 of basement wall, 2.2 m high; only the inside measure covers the 100 m2 of floor too."""
        assumed = BasementInsulationArea.of(measure_id, 100.0, 40.0)

        assert assumed.area_in_m2 == pytest.approx(area_in_m2)
        assert "40.0 m of outer walls have 88.0 m2" in assumed.note and f"{area_in_m2:.1f} m2" in assumed.note
        assert assumed.statement().origin is ParameterOrigin.CONFIG_OVERRIDE

    def test_the_measures_are_the_ones_whose_layer_stands_in_for_basement_walls(self) -> None:
        """A third basement wall measure in the catalogue would need its row here."""
        stand_ins = {measure_id for measure_id, spec in MeasureRegistry.INSULATION.items() if spec.stand_in_note == MeasureRegistry.BASEMENT_WALL_NOTE}
        assert set(BasementInsulationArea.COVERS_THE_FLOOR) == stand_ins

    def test_the_report_path_names_the_measure(self) -> None:
        """Both measures can stand in one plan, so each has a line of its own."""
        assert BasementInsulationArea.report_path("basement_external_insulation") == "house.building.basement.basement_external_insulation_area_in_m2"


@pytest.mark.parametrize("measure_id, floor_in_m2", [("basement_internal_insulation", 100.0), ("basement_external_insulation", 0.0)])
@pytest.mark.parametrize("priced", [True, False])
def test_the_cost_counts_the_assumed_area_and_says_so(measure_id: str, floor_in_m2: float, priced: bool) -> None:
    """The request's band counts for the walls below the house's own outer walls; the mapping report and the subject's note say they are assumed."""
    document = _mockup()
    band = {"min_in_euro_per_m2": 50, "max_in_euro_per_m2": 70, "source": "materials.yaml measure_costs IE, a test / a band"}
    document["package"]["measures"] = [{"id": measure_id, "options": {"material": "xps_rigid_board"}, **({"cost": band} if priced else {})}]
    building = _building(floor_area_in_m2=100.0)
    storeys = document["home_inventory"]["building_config"]["general"].get("number_of_storeys")
    outer_walls_in_m = SimulatedEnvelope(building, -3.0).exposed_edge_length_in_m(storeys)
    area_in_m2 = outer_walls_in_m * 2.2 + floor_in_m2

    built = _built(document, building)
    (facts,) = [entry.facts for entry in built.context.extra_cost_facts if entry.subject == measure_id]

    assert facts.size == pytest.approx(area_in_m2)
    assert "the area is assumed" in built.subject_notes[measure_id]
    assert [(path, value) for path, value, _note in built.approximations if path.startswith("house.building.basement.")] == [
        (f"house.building.basement.{measure_id}_area_in_m2", pytest.approx(area_in_m2))
    ]
    if priced:
        assert facts.investment_cost_override_in_euro.minimum == pytest.approx(50.0 * area_in_m2)
        assert "the area is assumed" in facts.override_source


@pytest.mark.parametrize("outer_walls_in_m, area_in_m2", [(40.0, 188.0), (None, None)])
def test_the_embodied_carbon_covers_the_same_area(outer_walls_in_m: Optional[float], area_in_m2: Optional[float]) -> None:
    """result.json counts the material over the area the cost counts it over, and over none, not the floor's, without outer walls."""
    material = Material.of("xps_rigid_board")
    additions = [
        AddedLayer(element=ThermalElement.FLOOR, material=material, thickness_in_mm=80, measure_id=measure_id, placement=MeasureRegistry.INSULATION[measure_id].placement)
        for measure_id in ("basement_internal_insulation", "basement_ceiling_insulation")
    ]

    areas = ElementAreas({ThermalElement.FLOOR: 100.0}, {}, None if outer_walls_in_m is None else lambda: 40.0)
    basement, ceiling = EnvelopeLayers.of(additions, areas, {addition.measure_id: "package.measures[0]" for addition in additions}).all()

    assert basement.area_in_m2 == (None if area_in_m2 is None else pytest.approx(area_in_m2))
    assert ("the area is assumed" in basement.area_source, basement.area_statement is not None) == (area_in_m2 is not None,) * 2
    assert ceiling.area_in_m2 == 100.0


def test_the_outer_walls_are_the_ones_of_the_simulated_building() -> None:
    """The embodied carbon reads the length from the run's Building, as the cost does."""
    building = _building(floor_area_in_m2=100.0, heating_reference_temperature_in_celsius=-3.0)
    request = Request.parse(_mockup())
    house = House.from_dict(apply(request, request.measures, Whitelist.load()).house)

    areas = ElementAreas.resolve(building, house)

    assert areas.outer_walls_in_m is not None and areas.outer_walls_in_m() == SimulatedEnvelope(building).exposed_edge_length_in_m(house.building.number_of_storeys)
