"""`input_values`, `input_sources` and `value_inputs` of `result.json`.

`result.json` lists the inputs of its operational and embodied CO2 in the shape `economics_result.json` uses. Its
records come from two ledgers whose ids overlap, so the document numbers them itself, in order of first citation.
"""

from dataclasses import replace

import jsonschema
import pytest

from hisim.economics.database import CostDatabase
from hisim.economics.evidence_vocabulary import EvidenceAuthor, EvidenceClass
from hisim.economics.input_labels import InputLabels, InputNames, SubjectNaming
from hisim.economics.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.sources import SourceRegistry
from hisim.economics.staged_inputs import StagedInputs
from hisim.renovisor.request import MaterialTable
from hisim.renovisor.result_inputs import ResultInputs
from hisim.renovisor.vocabulary import ThermalElement
from typing import ClassVar

pytestmark = pytest.mark.base


class Records:
    """The inputs of a package: electricity's emission factor and energy bought, an EPS layer's footprint and area."""

    FACTOR = ParameterProvenance(
        parameter="energy_prices_IE.ELECTRICITY@2026.emission_factor_in_kg_per_kwh", value=0.28, origin=ParameterOrigin.DATABASE_ENTRY,
        unit="kg/kWh", source_ids=("src_ai_estimates",), evidence_class=EvidenceClass.JUDGEMENT, author=EvidenceAuthor.AI,
    )
    BOUGHT = ParameterProvenance(parameter="simulation.ELECTRICITY.energy_bought", value=6850.0, origin=ParameterOrigin.SIMULATION_OUTPUT, unit="kWh/a", detail="a test")
    FOOTPRINT = ParameterProvenance(
        parameter="materials.eps_rigid_board.co2_footprint_a1_a3_c3_c4_kg_m2", value=21.2, origin=ParameterOrigin.REQUEST, unit="kg/m2",
        source_text="the request", request_pointer="/package/measures/2/options/material",
    )
    AREA = ParameterProvenance(parameter="envelope.facade.area_in_m2", value=140.0, origin=ParameterOrigin.REQUEST, unit="m2", source_text="the request")
    INPUTS: ClassVar = {"emissions_in_kg_co2_per_year": (BOUGHT, FACTOR), "embodied_co2_in_kg": (FOOTPRINT, AREA)}


class TestTheSections:
    """The three keys of one result.json."""

    def test_ids_are_the_documents_own_in_order_of_first_citation(self):
        """Operational CO2 first, embodied carbon after it; a record cited twice is listed once."""
        sections = ResultInputs({**Records.INPUTS, "another": (Records.AREA,)}).sections()
        assert sections["value_inputs"] == {
            "/kpis/emissions_in_kg_co2_per_year": [0, 1],
            "/kpis/embodied_co2_in_kg": [2, 3],
            "/kpis/another": [3],
        }
        assert [entry["label"] for entry in sections["input_values"]] == [
            "Electricity bought per year", "Electricity, CO2 emission factor", "EPS Rigid board, CO2 footprint per m2", "Facade, area"
        ]
        assert [source["id"] for source in sections["input_sources"]] == ["src_ai_estimates"]

    def test_no_input_names_a_stage(self):
        """result.json answers one request; a record naming a stage is refused."""
        staged = replace(Records.FOOTPRINT, request_stage=1)
        with pytest.raises(ValueError, match="name a stage"):
            ResultInputs({"embodied_co2_in_kg": (staged,)}).sections()

    def test_the_schema_refuses_a_stage(self):
        """The shared definition admits a stage; result.json's own rule does not."""
        sections = ResultInputs(Records.INPUTS).sections()
        sections["input_values"][2]["request_stage"] = 0
        with pytest.raises(jsonschema.ValidationError):
            ResultInputs.validate(sections)

    def test_a_cited_source_is_written_as_the_cost_database_registers_it(self):
        """A source of another registry, or one without its citation and author, would misstate what an input rests on."""
        entry = SourceRegistry.load(f"{CostDatabase.DEFAULT_PATH}/sources.json").entries["src_ai_estimates"]
        (source,) = ResultInputs(Records.INPUTS).sections()["input_sources"]
        assert source == StagedInputs.source_entry(entry.to_resolved())
        assert (source["citation"], source["author"]) == (entry.citation, "ai")

    def test_a_source_in_no_registry_is_refused(self):
        """A source the cost database does not register fails the document instead of leaving an id nobody can look up."""
        unknown = replace(Records.FACTOR, source_ids=("src_no_such_source",))
        with pytest.raises(ValueError, match="not in the cost database's source registry"):
            ResultInputs({"emissions_in_kg_co2_per_year": (unknown,)}).sections()

    def test_no_inputs_no_entries(self):
        """A run without the two figures lists nothing."""
        assert ResultInputs({}).sections() == {"input_values": [], "input_sources": [], "value_inputs": {}}


class TestTheHelpers:
    """The static helpers, called directly."""

    def test_numbered(self):
        """``{"a": (x, y), "b": (y, z)}`` numbers x, y, z as 0, 1, 2."""
        numbered = ResultInputs.numbered({"a": (Records.BOUGHT, Records.FACTOR), "b": (Records.FACTOR, Records.AREA)})
        assert numbered == {Records.BOUGHT: 0, Records.FACTOR: 1, Records.AREA: 2}

    def test_every_material_and_element_is_named(self):
        """No input of the embodied carbon is published with an identifier as its label."""
        names = ResultInputs.material_names()
        labels = InputLabels(InputNames.load(), SubjectNaming({}, {}), {}, names)
        for row in MaterialTable.rows():
            parameter = f"materials.{row[MaterialTable.ID]}.co2_footprint_a1_a3_c3_c4_kg_m2"
            assert labels.label(replace(Records.FOOTPRINT, parameter=parameter))
        for element in ThermalElement:
            assert labels.label(replace(Records.AREA, parameter=f"envelope.{element.value}.area_in_m2"))
