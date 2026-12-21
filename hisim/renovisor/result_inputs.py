"""The inputs of the figures of ``result.json``: `input_values`, `input_sources` and `value_inputs` (renovisorissues #145).

``economics_result.json`` lists the inputs of every cost figure since its schema 14; ``result.json`` lists them for its
two KPIs that are computed from recorded inputs: the operational CO2 (per billed carrier the emission factor of the
cost database and the energy bought) and the embodied carbon (per insulation layer the material's footprint and the
element's area, both request values). The shape is the economics document's, so one reader handles both::

    "input_values": [{"id": 0, "parameter": "simulation.ELECTRICITY.energy_bought", "label": "Electricity bought per
                      year", ...}, ...],
    "input_sources": [{"id": "src_ai_estimates", ...}],
    "value_inputs": {"/kpis/emissions_in_kg_co2_per_year": [0, 1], "/kpis/embodied_co2_in_kg": [2, 3]}

The records come from two ledgers, the cost engine's and the KPI block's own, whose ids overlap, so the ids here are the
document's own: 0, 1, 2, ... in the order of first citation, the fields in the order of the ``kpis`` block. They cannot be
looked up in ``cost_provenance.json``.
"""

from typing import Any, ClassVar, Dict, List, Mapping, Sequence

import jsonschema

from hisim.economics.database import CostDatabase
from hisim.economics.input_labels import InputLabels, InputNames, SubjectNaming
from hisim.economics.provenance import ParameterProvenance, ResolvedSource
from hisim.economics.sources import SourceRegistry
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_inputs import StagedInputs
from hisim.economics.subsidies import SubsidyCatalog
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
    #: The rule an input of ``result.json`` adds to the shared definition: it names no stage.
    NO_STAGE: ClassVar[Mapping[str, Any]] = {"properties": {"request_stage": {"type": "null"}}}

    def __init__(self, inputs: Mapping[str, Sequence[ParameterProvenance]]) -> None:
        """Keep the inputs per field."""
        self._inputs = {field: tuple(records) for field, records in inputs.items()}

    def sections(self) -> Dict[str, Any]:
        """Return `input_values`, `input_sources` and `value_inputs`, checked against the economics schema's shapes.

        Raises:
            ValueError: If a cited source is in no source registry, or a record names a stage.
            InputLabelError: If an input cannot be named from the name tables.
            jsonschema.ValidationError: If a section departs from the shape `economics_result.schema.json` defines.
        """
        numbered = self.numbered(self._inputs)
        value_inputs = {
            self.KPI_POINTER.format(field=StagedInputs.escaped(field)): sorted(numbered[record] for record in records)
            for field, records in self._inputs.items()
        }
        labels = InputLabels(InputNames.load(), SubjectNaming({}, {}), {}, self.material_names())
        input_values = [StagedInputs.input_entry(record_id, record, labels.label(record), staged=False) for record, record_id in numbered.items()]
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

    @staticmethod
    def resolver() -> Dict[str, ResolvedSource]:
        """Return every source a ledger record can cite: the shipped cost database's and subsidy catalogue's registries."""
        cost = SourceRegistry.load(f"{CostDatabase.DEFAULT_PATH}/sources.json").entries
        subsidy = SourceRegistry.load(f"{SubsidyCatalog.DEFAULT_PATH}/sources.json").entries
        return {source_id: entry.to_resolved() for source_id, entry in SourceRegistry.resolve_together(cost, subsidy).items()}

    def _sources(self, input_values: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """Return the `input_sources` entry of every source the inputs cite, ascending by id.

        Raises:
            ValueError: If a cited source is in neither registry.
        """
        source_ids = sorted({source_id for entry in input_values for source_id in entry["source_ids"]})
        if not source_ids:
            return []
        resolver = self.resolver()
        unresolved = [source_id for source_id in source_ids if source_id not in resolver]
        if unresolved:
            raise ValueError(f"The inputs of result.json cite sources that are in no source registry: {unresolved}.")
        return [StagedInputs.source_entry(resolver[source_id]) for source_id in source_ids]

    @classmethod
    def schema(cls) -> Dict[str, Any]:
        """Return the JSON Schema of the three sections of ``result.json``: the economics document's definitions.

        An input of ``result.json`` names no stage, since the document answers one calculation request.
        """
        economics = StagedDocument.schema()
        properties: Dict[str, Any] = {key: economics["properties"][key] for key in StagedInputs.KEYS}
        properties["input_values"] = {**properties["input_values"], "items": {"allOf": [{"$ref": "#/$defs/inputValue"}, dict(cls.NO_STAGE)]}}
        return {"type": "object", "required": list(StagedInputs.KEYS), "properties": properties, "$defs": economics["$defs"]}

    @classmethod
    def validate(cls, sections: Mapping[str, Any]) -> None:
        """Raise unless the sections match `schema`.

        Raises:
            jsonschema.ValidationError: Naming the first place they depart from it.
        """
        jsonschema.validate(instance=dict(sections), schema=cls.schema())
