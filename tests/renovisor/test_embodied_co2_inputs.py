"""The embodied-carbon KPI records its inputs: each layer's footprint, thicknesses and element area (cost provenance D21).

`result.json`'s embodied carbon is the request material's CO2 footprint, scaled from the thickness it holds for to the
installed one, times the element's area, summed over the package's insulation layers. None of these numbers is a
cost database value, so the records live in the RenoVisor layer: the
KPI block records them into a ledger of its own and carries each figure's input records (`KpiBlock.inputs`) into the
payload's input list.
"""

import types
from dataclasses import replace
from typing import Dict, Optional, cast

import pytest

from hisim.contracts.provenance import ParameterOrigin
from hisim.economics.provenance import ProvenanceLedger
from hisim.renovisor.apply import AddedLayer
from hisim.renovisor.kpis import KpiField
from hisim.renovisor.layers import ElementAreas, EnvelopeLayers, SimulatedEnvelope
from hisim.renovisor.request import House, Layer, Material
from hisim.renovisor.vocabulary import ThermalElement
from tests.renovisor.test_kpis import a_material, build, document_of, layers_of, measure_paths_of, one_day

pytestmark = pytest.mark.base

FACADE_AREA_PATH = "home_inventory.building_config.envelope_details.facade.area_in_m2"


def _layer(element: ThermalElement = ThermalElement.FACADE, material: Optional[Material] = None, measure_id: str = "external_insulation") -> AddedLayer:
    """One 100 mm insulation layer of the mockup's material on the given element."""
    return AddedLayer(
        element=element, placement="external_wall_external", thickness_in_mm=100, material=material or a_material(), measure_id=measure_id
    )


def _house(areas: Dict[str, float]) -> House:
    """A stand-in for `House` that states the given areas and nothing else; `ElementAreas.resolve` reads no more."""
    return cast(House, _House(areas))


class _House:
    """The stand-in `_house` returns."""

    def __init__(self, areas: Dict[str, float]) -> None:
        """Store the stated areas by request element name."""
        self._areas = areas
        self.building = types.SimpleNamespace(number_of_storeys=None)

    def element(self, name: str) -> types.SimpleNamespace:
        """The element block, carrying only its area."""
        return types.SimpleNamespace(area_in_m2=self._areas.get(name))


class TestTheRecords:
    """`EnvelopeLayer.footprint_record` and `EnvelopeLayer.area_record`."""

    def test_the_footprint_is_the_requests_material_row(self):
        """REQUEST in kg/m2, naming the measure, the material and the column it is read from."""
        material = a_material()
        record = layers_of(_layer()).all()[0].footprint_record()
        assert record is not None
        assert (record.parameter, record.value, record.unit, record.origin) == (
            f"materials.{material.asp_id}.co2_footprint_a1_a3_c3_c4_kg_m2", material.co2_footprint_a1_a3_c3_c4_kg_m2, "kg/m2", ParameterOrigin.REQUEST,
        )
        assert f"package.measures[id=external_insulation].options.material = {material.asp_id}" in (record.source_text or "")

    def test_a_material_without_a_footprint_has_no_record(self):
        """The figure is then missing, so there is nothing to record."""
        layer = layers_of(_layer(material=Material(asp_id="pir", thermal_conductivity_w_mk=0.022))).all()[0]
        assert layer.footprint_record() is None

    def test_the_footprint_follows_the_installed_thickness(self):
        """30 mm of thermal plaster hold 65.2 kg/m2 x 3 cm / 22.5 cm = 8.7 kg/m2, not the footprint of a layer 7.5 times as thick."""
        plaster = Material.of("lime_cork_clay_based_insulating_plaster")
        addition = AddedLayer(ThermalElement.FACADE, "external_wall_internal", 30, plaster, "internal_thermal_plaster_insulation")
        layer = layers_of(addition).all()[0]
        assert layer.footprint_in_kg_per_m2() == pytest.approx(8.694)
        assert layer.embodied_co2_in_kg() == pytest.approx(869.4)
        reference, installed = layer.thickness_records()
        assert (reference.parameter, reference.value, reference.unit) == (f"materials.{plaster.asp_id}.thickness_for_u_0_3_cm", 22.5, "cm")
        assert (installed.parameter, installed.value, installed.unit) == (f"materials.{plaster.asp_id}.installed_thickness_in_cm", 3.0, "cm")

    def test_a_stated_thickness_points_at_its_own_field(self):
        """Not at the material's, whose row states only the thickness its footprint holds for."""
        _, installed = layers_of(_layer()).all()[0].thickness_records()
        assert installed.origin is ParameterOrigin.REQUEST
        assert (installed.source_text, installed.request_pointer) == (
            "package.measures[id=external_insulation].options.thickness_in_mm", "/package/measures/0/options/thickness_in_mm"
        )

    def test_a_thickness_the_translator_chose_is_no_field_of_the_request(self):
        """The request leaves it open, so there is nothing to point at."""
        _, installed = layers_of(replace(_layer(), thickness_defaulted=True)).all()[0].thickness_records()
        assert (installed.origin, installed.request_pointer) == (ParameterOrigin.CONFIG_OVERRIDE, None)
        assert "which states none: the default the mapping report names" in (installed.source_text or "")

    def test_a_footprint_without_its_thickness_gives_no_figure(self):
        """The footprint alone does not say for which layer it holds, so the figure is absent and no thickness is recorded."""
        layer = layers_of(_layer(material=Material(asp_id="x", thermal_conductivity_w_mk=0.04, co2_footprint_a1_a3_c3_c4_kg_m2=5.0))).all()[0]
        assert layer.embodied_co2_in_kg() is None and layer.thickness_records() == ()

    def test_a_thickness_without_its_footprint_gives_no_figure(self):
        """The row of flax states the thickness for U = 0.3 and no footprint."""
        layer = layers_of(_layer(material=Material.of("flax_flexible_insulation_blankets"))).all()[0]
        assert layer.material.thickness_for_u_0_3_cm is not None and layer.material.co2_footprint_a1_a3_c3_c4_kg_m2 is None
        assert layer.footprint_in_kg_per_m2() is None and layer.embodied_co2_in_kg() is None and layer.thickness_records() == ()

    def test_the_house_document_keeps_the_material(self):
        """The renovated house stores each layer as an object; read back, its material has every property, the thickness included."""
        addition = _layer(material=Material.of("eps_rigid_board"))
        assert addition.material.thickness_for_u_0_3_cm is not None
        assert Layer.from_dict(addition.to_house()).material == addition.material

    def test_the_area_carries_the_statement_it_was_resolved_with(self):
        """The test areas are 100 m2, stated by "a test"."""
        record = layers_of(_layer()).all()[0].area_record()
        assert record is not None
        assert (record.parameter, record.value, record.unit, record.origin, record.source_text) == (
            "envelope.facade.area_in_m2", 100.0, "m2", ParameterOrigin.REQUEST, "a test",
        )

    def test_no_area_no_record(self):
        """An element of no area has no statement either."""
        layer = EnvelopeLayers.of((_layer(),), ElementAreas(areas={}, statements={}), measure_paths_of(_layer())).all()[0]
        assert layer.area_record() is None


class TestRecordingTheInputs:
    """`EnvelopeLayers.record_embodied_co2_inputs`."""

    def test_one_layer_gives_its_footprint_its_thicknesses_and_its_area(self):
        """Four records, in the order recorded."""
        ledger = ProvenanceLedger()
        ids = layers_of(_layer()).record_embodied_co2_inputs(ledger)
        assert ids == (0, 1, 2, 3)
        assert [ledger.get(record_id).unit for record_id in ids] == ["kg/m2", "cm", "cm", "m2"]

    def test_two_layers_on_one_element_share_the_area_record(self):
        """The ledger interns equal records, so the facade area is one id."""
        ledger = ProvenanceLedger()
        ids = layers_of(_layer(), _layer(measure_id="internal_insulation")).record_embodied_co2_inputs(ledger)
        assert len(ids) == 7
        assert sorted(ledger.get(record_id).parameter for record_id in ids).count("envelope.facade.area_in_m2") == 1

    def test_a_layer_whose_figure_could_not_be_computed_is_refused(self):
        """The caller asks only for a figure it publishes; a layer without an area means it should not have."""
        layers = EnvelopeLayers.of((_layer(),), ElementAreas(areas={}, statements={}), measure_paths_of(_layer()))
        with pytest.raises(ValueError, match="no recorded footprint or area"):
            layers.record_embodied_co2_inputs(ProvenanceLedger())


class TestResolvedStatements:
    """`ElementAreas.resolve`: which origin each area is stated with."""

    def test_a_config_area_is_the_requests(self):
        """The translator writes a stated area into the Building config, so it is a REQUEST naming the request field."""
        areas = ElementAreas.resolve({"facade_area_in_m2": 120.0}, _house({}))
        statement = areas.statement_of(ThermalElement.FACADE)
        assert statement is not None
        assert (statement.origin, statement.source_text) == (ParameterOrigin.REQUEST, FACADE_AREA_PATH)
        assert areas.source_of(ThermalElement.FACADE) == "realized.energy_system.yaml: Building.config.facade_area_in_m2"

    def test_a_tabula_area_is_the_buildings_output(self, monkeypatch):
        """The request states none; the Building scaled the archetype's, so it is a SIMULATION_OUTPUT."""
        building = types.SimpleNamespace(**{SimulatedEnvelope.config_field(element): 90.0 for element in ThermalElement})
        monkeypatch.setattr(SimulatedEnvelope, "information", lambda self: building)
        areas = ElementAreas.resolve({"building_code": "IE.N.SFH.05.Gen.ReEx.001.001"}, _house({}))
        statement = areas.statement_of(ThermalElement.FACADE)
        assert statement is not None
        assert (statement.origin, statement.source_text) == (ParameterOrigin.SIMULATION_OUTPUT, None)
        assert "TABULA row IE.N.SFH.05.Gen.ReEx.001.001" in areas.source_of(ThermalElement.FACADE)

    @pytest.mark.parametrize(
        "requested_in_m2, origin, said",
        [(120.0, ParameterOrigin.REQUEST, ""), (None, ParameterOrigin.SIMULATION_OUTPUT, "states none"), (140.0, ParameterOrigin.SIMULATION_OUTPUT, "states 140 m2")],
    )
    def test_an_area_of_a_description_says_what_the_request_states(self, requested_in_m2, origin, said):
        """The run's facade has 120 m2: the request's number, or the Building's own beside a silent or a different request."""
        elements = {name: {"area_in_m2": 120.0} for name in ElementAreas.DESCRIPTION_ELEMENTS.values()}
        requested = {} if requested_in_m2 is None else {"facade": requested_in_m2}
        areas = ElementAreas.resolve({"description": {"source": "the house", **elements}}, _house(requested))
        statement = areas.statement_of(ThermalElement.FACADE)
        assert statement is not None
        assert (areas.area_of(ThermalElement.FACADE), statement.origin) == (120.0, origin)
        assert "description.wall.area_in_m2" in areas.source_of(ThermalElement.FACADE) and said in areas.source_of(ThermalElement.FACADE)

    def test_without_a_building_the_request_area_is_read(self):
        """A record without an archetype falls back to the request; an element without an area has no statement."""
        areas = ElementAreas.resolve({}, _house({"facade": 75.0}))
        statement = areas.statement_of(ThermalElement.FACADE)
        assert statement is not None
        assert (statement.origin, statement.source_text) == (ParameterOrigin.REQUEST, FACADE_AREA_PATH)
        assert areas.source_of(ThermalElement.FACADE) == "the request: house.building.facade.area_in_m2"
        assert areas.statement_of(ThermalElement.ROOF) is None


class TestTheKpiBlock:
    """`KpiBlock.inputs`."""

    def test_the_published_figure_names_its_inputs(self):
        """The records reproduce the figure, which is no extrapolation and rests on no cost database value."""
        block = build(document_of({}), one_day(), layers_of(_layer()))
        footprint, holds_for, installed, area = block.inputs[KpiField.EMBODIED_CO2.value]
        leaf = block.values[KpiField.EMBODIED_CO2.value]
        assert leaf["value"] == pytest.approx(footprint.value * installed.value / holds_for.value * area.value)
        assert (leaf["provenance"], leaf["partial_reasons"]) == ("SIMULATED", [])

    def test_a_missing_figure_names_none(self):
        """No envelope measure, no figure, no inputs."""
        block = build(document_of({}), one_day(), layers_of())
        assert block.inputs == {}
