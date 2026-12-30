"""The area the two basement insulation measures cover (``hisim/renovisor/layers.py``)."""

from pathlib import Path
from typing import Any, Dict, Optional, Type

import pytest

from hisim.contracts.provenance import ParameterOrigin, StatedProvenance
from hisim.energy_system.executor import build_energy_system, write_records
from hisim.loadtypes import InstallationLocation
from hisim.renovisor.apply import AddedLayer, MeasureRegistry, apply
from hisim.renovisor.layers import BasementInsulationArea, ElementAreas, EnvelopeLayers, SimulatedEnvelope
from hisim.renovisor.request import House, Material, Request
from hisim.renovisor.result import ResultBuilder
from hisim.renovisor.result_inputs import ResultInputs
from hisim.renovisor.translate import Translator
from hisim.renovisor.vocabulary import ThermalElement
from hisim.renovisor.whitelist import Whitelist
from hisim.simulationparameters import SimulationParameters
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
        assert assumed.origin_text() == f"{area_in_m2:.1f} m2: {assumed.note}"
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
        assert f", over {area_in_m2:.1f} m2: the area is assumed" in facts.override_source


@pytest.mark.parametrize("storeys", [1, 2])
def test_the_stated_storeys_shorten_the_walls_for_the_cost_and_the_carbon(storeys: int) -> None:
    """The same facade on two storeys has half the length of walls, so the outside measure covers half the area in both figures."""
    document = _mockup()
    document["home_inventory"]["building_config"]["general"]["number_of_storeys"] = storeys
    document["package"]["measures"] = [{"id": "basement_external_insulation", "options": {"material": "xps_rigid_board"}}]
    building = _building(floor_area_in_m2=100.0, facade_area_in_m2=140.0, heating_reference_temperature_in_celsius=-3.0)
    one_storey_in_m2 = SimulatedEnvelope(building, -3.0).exposed_edge_length_in_m(1) * 2.2

    (facts,) = [entry.facts for entry in _built(document, building).context.extra_cost_facts if entry.subject == "basement_external_insulation"]
    request = Request.parse(document)
    applied = apply(request, request.measures, Whitelist.load())
    areas = ElementAreas.resolve(building, House.from_dict(applied.house))
    (layer,) = EnvelopeLayers.of(applied.layers, areas, {"basement_external_insulation": "package.measures[0]"}).all()

    assert facts.size == pytest.approx(one_storey_in_m2 / storeys)
    assert layer.area_in_m2 == pytest.approx(one_storey_in_m2 / storeys)


@pytest.mark.parametrize("measure_id, parameter, label", [
    ("basement_internal_insulation", "basement_internal_insulation.size", "Basement insulation from inside, size"),
    ("basement_external_insulation", "basement_external_insulation.size", "Basement insulation from outside, size"),
    ("basement_ceiling_insulation", "envelope.floor.area_in_m2", "Floor, area"),
])
def test_the_published_area_is_named_for_what_it_covers(measure_id: str, parameter: str, label: str) -> None:
    """result.json lists an assumed area as the size of its measure and the ceiling's as the floor's, which it is."""
    addition = AddedLayer(
        element=ThermalElement.FLOOR, material=Material.of("xps_rigid_board"), thickness_in_mm=80, measure_id=measure_id,
        placement=MeasureRegistry.INSULATION[measure_id].placement,
    )
    areas = ElementAreas({ThermalElement.FLOOR: 100.0}, {ThermalElement.FLOOR: StatedProvenance(ParameterOrigin.REQUEST, source_text="the request")}, lambda: 40.0)
    (layer,) = EnvelopeLayers.of([addition], areas, {measure_id: "package.measures[0]"}).all()

    record = layer.area_record()
    assert record is not None
    (entry,) = ResultInputs({"embodied_co2_in_kg": (record,)}).sections()["input_values"]
    assert (entry["parameter"], entry["label"], entry["value"]) == (parameter, label, pytest.approx(layer.area_in_m2))


@pytest.mark.parametrize("measure_id, outer_walls_in_m, area_in_m2", [
    ("basement_internal_insulation", 40.0, 188.0), ("basement_external_insulation", 40.0, 88.0), ("basement_internal_insulation", None, None),
])
def test_the_embodied_carbon_covers_the_same_area(measure_id: str, outer_walls_in_m: Optional[float], area_in_m2: Optional[float]) -> None:
    """result.json counts the material over the area the cost counts it over, and over none, not the floor's, without outer walls."""
    material = Material.of("xps_rigid_board")
    additions = [
        AddedLayer(element=ThermalElement.FLOOR, material=material, thickness_in_mm=80, measure_id=added, placement=MeasureRegistry.INSULATION[added].placement)
        for added in (measure_id, "basement_ceiling_insulation")
    ]

    areas = ElementAreas({ThermalElement.FLOOR: 100.0}, {}, None if outer_walls_in_m is None else lambda: outer_walls_in_m)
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


@pytest.mark.parametrize(
    ("wrong", "error", "message"),
    [
        ({"technical_room_location": InstallationLocation.OUTDOORS}, ValueError, "technical_room_location 'outdoors'"),
        ({"description": "a house"}, ValueError, "exactly one of building_code .* not both"),
        ({"facade_aera_in_m2": 140.0}, TypeError, "facade_aera_in_m2"),
    ],
    ids=["refused_value", "code_and_description", "misspelt_key"],
)
def test_the_envelope_takes_no_value_the_building_refuses(wrong: Dict[str, Any], error: Type[Exception], message: str) -> None:
    """Fails if a value the Building would refuse, or a key it does not have, sizes the walls and the cooling all the same."""
    with pytest.raises(error, match=message):
        SimulatedEnvelope(_building(**wrong), -3.0).building_config()


def _record_of(building: Dict[str, Any]) -> Dict[str, Any]:
    """The ``Building`` config a realized record holds for a translated one: its description, and no TABULA code."""
    config = SimulatedEnvelope(building, -3.0).building_config()
    record: Dict[str, Any] = config.record_view().to_dict()
    assert record["building_code"] is None and record["description"] is not None
    return record


@pytest.mark.parametrize("storeys", [None, 2])
@pytest.mark.parametrize("stated", [{}, {"facade_area_in_m2": 140.0}], ids=["no_area_stated", "facade_stated"])
def test_a_record_gives_the_areas_and_outer_walls_of_the_tabula_building(storeys: Optional[int], stated: Dict[str, float]) -> None:
    """Fails if a record's description loses the outer walls, an area, or whether the request stated it."""
    document = _mockup()
    document["home_inventory"]["building_config"]["general"]["number_of_storeys"] = storeys
    details = document["home_inventory"]["building_config"]["envelope_details"]
    details["facade"].pop("area_in_m2", None)
    if stated:
        details["facade"]["area_in_m2"] = stated["facade_area_in_m2"]
    request = Request.parse(document)
    house = House.from_dict(apply(request, [], Whitelist.load()).house)
    building = _building(heating_reference_temperature_in_celsius=-3.0, **stated)

    from_the_row = ElementAreas.resolve(building, house)
    from_the_record = ElementAreas.resolve(_record_of(building), house, _building(**stated))

    assert from_the_row.outer_walls_in_m is not None and from_the_record.outer_walls_in_m is not None
    assert from_the_record.outer_walls_in_m() == from_the_row.outer_walls_in_m()
    for element in ThermalElement:
        row, record = from_the_row.statement_of(element), from_the_record.statement_of(element)
        assert row is not None and record is not None
        assert from_the_record.area_of(element) == from_the_row.area_of(element)
        assert (record.origin, record.source_text, record.request_pointer) == (row.origin, row.source_text, row.request_pointer)
    facade = from_the_record.statement_of(ThermalElement.FACADE)
    assert facade is not None and facade.origin is (ParameterOrigin.REQUEST if stated else ParameterOrigin.SIMULATION_OUTPUT)


@pytest.mark.parametrize("storeys, outer_walls_in_m", [(2, 30.0), (None, None)])
def test_a_stated_building_gives_its_outer_walls_when_the_storeys_are_known(storeys: Optional[int], outer_walls_in_m: Optional[float]) -> None:
    """150 m2 of wall, window and door on two storeys of 2.5 m are 30 m of outer walls; without a storey count there is no length."""
    record = _record_of(_building())
    description = record["description"]
    description["wall"]["area_in_m2"], description["window"]["area_in_m2"], description["door"]["area_in_m2"] = 128.0, 20.0, 2.0
    description["conditioned_floor_area_in_m2"], description["conditioned_air_volume_in_m3"] = 120.0, 300.0
    document = _mockup()
    document["home_inventory"]["building_config"]["general"]["number_of_storeys"] = storeys
    request = Request.parse(document)

    areas = ElementAreas.resolve(record, House.from_dict(apply(request, [], Whitelist.load()).house))

    assert (None if areas.outer_walls_in_m is None else areas.outer_walls_in_m()) == (None if outer_walls_in_m is None else pytest.approx(outer_walls_in_m))


def test_the_result_counts_the_area_the_cost_counts(tmp_path: Path) -> None:
    """The records a build writes give ``result.json`` the basement area of the cost, though they name no TABULA code."""
    document = _mockup()
    document["package"]["measures"] = [{"id": "basement_external_insulation", "options": {"material": "xps_rigid_board"}}]
    whitelist, request = Whitelist.load(), Request.parse(document)
    applied = apply(request, request.measures, whitelist)
    system = Translator(whitelist).translate(request, applied)
    energy_system = tmp_path / system.file_name
    energy_system.write_text(system.yaml_text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    parameters.result_directory = str(tmp_path / "results")
    write_records(build_energy_system(energy_system, parameters), str(tmp_path))

    result = ResultBuilder(request, applied, system, tmp_path, parameters).build({})

    assert system.economic_context is not None
    (cost,) = [entry.facts for entry in system.economic_context.extra_cost_facts if entry.subject == "basement_external_insulation"]
    (area,) = [entry["value"] for entry in result["input_values"] if entry["parameter"] == "basement_external_insulation.size"]
    assert area == pytest.approx(cost.size)
    assert result["kpis"]["embodied_co2_in_kg"]["value"] > 0.0
