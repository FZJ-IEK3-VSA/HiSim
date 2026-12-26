"""The inputs of the figures of ``result.json``: `input_values`, `input_sources` and `value_inputs`.

``economics_result.json`` lists the inputs of every cost figure since its schema 14; ``result.json`` lists them for its
two KPIs that are computed from recorded inputs: the operational CO2 (per billed carrier the emission factor of the
cost database and the energy bought) and the embodied carbon (per insulation layer the material's footprint, the
thickness it holds for, the installed thickness and the area it covers: request values, except an area or a thickness
the request leaves open). The shape is the economics document's, defined once in the interface bundle's
``cost-inputs.schema.json``, so one reader handles both::

    "input_values": [{"id": 0, "parameter": "simulation.ELECTRICITY.energy_bought", "label": "Electricity bought per
                      year", ...}, ...],
    "input_sources": [{"id": "src_ai_estimates", ...}],
    "value_inputs": {"/kpis/emissions_in_kg_co2_per_year": [0, 1], "/kpis/embodied_co2_in_kg": [2, 3, 4, 5]}

The records come from two ledgers, the cost engine's and the KPI block's own, whose ids overlap, so the ids here are the
document's own: 0, 1, 2, ... in the order of first citation, the fields in the order of the ``kpis`` block. They cannot be
looked up in ``cost_provenance.json``.
"""

from typing import Any, ClassVar, Dict, List, Mapping, Sequence

import jsonschema

from hisim.economics.database import CostDatabase
from hisim.economics.input_labels import InputLabels, InputNames, SubjectNaming
from hisim.economics.provenance import ParameterProvenance
from hisim.economics.sources import SourceRegistry
from hisim.economics.staged_inputs import StagedInputs
from hisim.renovisor.interface import InterfaceFiles
from hisim.renovisor.layers import BasementInsulationArea
from hisim.renovisor.request import MaterialTable


class ResultInputs:
    """Builds and checks the three input sections of one ``result.json``.

    Args:
        inputs: KPI field -> the records of its inputs (`KpiBlock.inputs`), in the order of the ``kpis`` block.
    """

    #: The version of ``result.json`` with these sections, `partial_reasons` on every KPI leaf and the PARTIAL rule
    #: for unreviewed inputs; the document stated none before.
    SCHEMA_VERSION: ClassVar[int] = 1
    #: The pointer of a KPI's list.
    KPI_POINTER: ClassVar[str] = "/kpis/{field}"
    #: The key of a material's display name in its ``materials.yaml`` row.
    MATERIAL_NAME_KEY: ClassVar[str] = "name"
    #: The definition of the interface bundle's schema an input of ``result.json`` follows: it names no stage.
    INPUT_DEFINITION: ClassVar[str] = "#/$defs/resultJsonInputValue"

    def __init__(self, inputs: Mapping[str, Sequence[ParameterProvenance]]) -> None:
        """Keep the inputs per field."""
        self._inputs = {field: tuple(records) for field, records in inputs.items()}

    def sections(self) -> Dict[str, Any]:
        """Return `input_values`, `input_sources` and `value_inputs`, checked against the interface bundle's schema.

        Raises:
            ValueError: If a cited source is not in the cost database's source registry, or a record names a stage.
            InputLabelError: If an input cannot be named from the name tables.
            jsonschema.ValidationError: If a section departs from the shape `schema` defines.
        """
        numbered = self.numbered(self._inputs)
        staged = [record.parameter for record in numbered if record.request_stage is not None]
        if staged:
            raise ValueError(f"The inputs {staged} of result.json name a stage, but the document answers one calculation request.")
        value_inputs = {
            self.KPI_POINTER.format(field=StagedInputs.escaped(field)): sorted(numbered[record] for record in records)
            for field, records in self._inputs.items()
        }
        # The only inputs named after a measure are the assumed areas of the basement measures.
        subjects = SubjectNaming({}, {measure_id: measure_id for measure_id in BasementInsulationArea.COVERS_THE_FLOOR})
        labels = InputLabels(InputNames.load(), subjects, {}, self.material_names())
        input_values = [StagedInputs.input_entry(record_id, record, labels.label(record)) for record, record_id in numbered.items()]
        sections = {"input_values": input_values, "input_sources": self._sources(input_values), "value_inputs": value_inputs}
        self.validate(sections)
        return sections

    @staticmethod
    def numbered(inputs: Mapping[str, Sequence[ParameterProvenance]]) -> Dict[ParameterProvenance, int]:
        """Return every record cited, numbered 0, 1, 2, ... in the order of first citation; a record cited twice once.

        Example: ``{"a": (x, y), "b": (y, z)}`` gives ``{x: 0, y: 1, z: 2}``.
        """
        numbered: Dict[ParameterProvenance, int] = {}
        for records in inputs.values():
            for record in records:
                numbered.setdefault(record, len(numbered))
        return numbered

    @classmethod
    def material_names(cls) -> Dict[str, str]:
        """Return the contract's own name of every insulation material, by `asp_id`, from ``materials.yaml``."""
        return {str(row[MaterialTable.ID]): str(row[cls.MATERIAL_NAME_KEY]) for row in MaterialTable.rows() if row.get(cls.MATERIAL_NAME_KEY)}

    def _sources(self, input_values: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """Return the `input_sources` entry of every source the inputs cite, ascending by id.

        Only the emission factors cite sources, and they are values of the cost database, so its registry is the only one read.

        Raises:
            ValueError: If a cited source is not in it.
        """
        source_ids = sorted({source_id for entry in input_values for source_id in entry["source_ids"]})
        if not source_ids:
            return []
        registered = SourceRegistry.load(f"{CostDatabase.DEFAULT_PATH}/sources.json").entries
        unresolved = [source_id for source_id in source_ids if source_id not in registered]
        if unresolved:
            raise ValueError(f"The inputs of result.json cite sources that are not in the cost database's source registry: {unresolved}.")
        return [StagedInputs.source_entry(registered[source_id].to_resolved()) for source_id in source_ids]

    @classmethod
    def schema(cls) -> Dict[str, Any]:
        """Return the JSON Schema of the three sections of ``result.json``: the interface bundle's ``cost-inputs.schema.json``.

        Its inputs follow `INPUT_DEFINITION`, which names no stage, since the document answers one calculation request.
        """
        bundle = InterfaceFiles.cost_inputs_schema()
        input_values = {**bundle["properties"]["input_values"], "items": {"$ref": cls.INPUT_DEFINITION}}
        return {**bundle, "properties": {**bundle["properties"], "input_values": input_values}}

    @classmethod
    def validate(cls, sections: Mapping[str, Any]) -> None:
        """Raise unless the sections match `schema`.

        Raises:
            jsonschema.ValidationError: Naming the first place they depart from it.
        """
        jsonschema.validate(instance=dict(sections), schema=cls.schema())
