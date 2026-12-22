"""The embodied-carbon KPI records its inputs: each layer's footprint per m2 and its element's area (cost provenance D21).

`result.json`'s embodied carbon is the request material's CO2 footprint times the element's area, summed over the
package's insulation layers. Neither number is a cost database value, so the records live in the RenoVisor layer: the
KPI block keeps a ledger of its own (`KpiBlock.input_ledger`) and the ids of each figure's inputs
(`KpiBlock.input_ids`), which the payload's input list reads. `result.json` itself is unchanged.
"""

import types
from typing import Dict, Optional, cast

import pytest

from hisim.economics.provenance import ParameterOrigin, ProvenanceLedger
from hisim.renovisor.apply import AddedLayer
from hisim.renovisor.kpis import KpiField
from hisim.renovisor.layers import ElementAreas, EnvelopeLayers, SimulatedEnvelope
from hisim.renovisor.request import House, Material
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

    def test_one_layer_gives_its_footprint_and_its_area(self):
        """Two records, in the order recorded."""
        ledger = ProvenanceLedger()
        ids = layers_of(_layer()).record_embodied_co2_inputs(ledger)
        assert ids == (0, 1)
        assert [ledger.get(record_id).unit for record_id in ids] == ["kg/m2", "m2"]

    def test_two_layers_on_one_element_share_the_area_record(self):
        """The ledger interns equal records, so the facade area is one id."""
        ledger = ProvenanceLedger()
        ids = layers_of(_layer(), _layer(measure_id="internal_insulation")).record_embodied_co2_inputs(ledger)
        assert len(ids) == 3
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

    def test_without_a_building_the_request_area_is_read(self):
        """A record without an archetype falls back to the request; an element without an area has no statement."""
        areas = ElementAreas.resolve({}, _house({"facade": 75.0}))
        statement = areas.statement_of(ThermalElement.FACADE)
        assert statement is not None
        assert (statement.origin, statement.source_text) == (ParameterOrigin.REQUEST, FACADE_AREA_PATH)
        assert areas.source_of(ThermalElement.FACADE) == "the request: house.building.facade.area_in_m2"
        assert areas.statement_of(ThermalElement.ROOF) is None


class TestTheKpiBlock:
    """`KpiBlock.input_ledger` and `KpiBlock.input_ids`."""

    def test_the_published_figure_names_its_inputs(self):
        """The ids index the block's own ledger and reproduce the figure."""
        block = build(document_of({}), one_day(), layers_of(_layer()))
        ids = block.input_ids[KpiField.EMBODIED_CO2.value]
        footprint, area = (block.input_ledger.get(record_id) for record_id in ids)
        assert block.values[KpiField.EMBODIED_CO2.value]["value"] == pytest.approx(footprint.value * area.value)

    def test_a_missing_figure_names_none(self):
        """No envelope measure, no figure, no inputs."""
        block = build(document_of({}), one_day(), layers_of())
        assert KpiField.EMBODIED_CO2.value not in block.input_ids
        assert len(block.input_ledger) == 0
