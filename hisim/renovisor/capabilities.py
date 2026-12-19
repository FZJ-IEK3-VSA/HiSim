"""The capability document: what this build of the translator does with the whole catalogue.

The mapping report says what one run did with one request. This document says what *any* run
would do with *any* request, and it is produced the same way: by running the translator, over a
probe set instead of over one request, and aggregating the report lines per measure, per option
and per inventory field. Because it is produced by running the translator, it cannot announce
something the translator does not do::

    python -m hisim.renovisor capabilities --out capabilities.json

The probe set is data, not a loop (:class:`ProbeSet`), so the verification harness can reuse it.
It is the anchor -- the vendored mockup with an empty package -- plus the bare baseline with
every optional block and every element U-value absent, plus one probe per optional block present alone, one per measure,
one per enum value of every option, one per boundary of every free numeric option, and one per
value of every settable leaf of the request schema -- the inventory, the location, the applicant
and a measure's cost band, each enum value, both booleans and both ends of a range -- plus the
two-change probes, the pairs: the hand-written ones the conditional entries of
``not_implemented_yet.yaml`` need (a solar thermal collector on an oil boiler cannot be reached by
changing one thing), each field that needs a prelude beside every other value of the prelude's leaf
(:meth:`ProbeSet.prelude_pairs`: a rated SCOP or output beside each other generator), and each rating
option of ``heating_system`` beside every generator whose line differs from the probed one's
(:meth:`ProbeSet.rating_pairs`). What such a pair reports differently from a leaf's unconditional
status is published as that leaf's ``conditions`` (:class:`Conditions`, measure-capabilities 0.5.0).

Every probe runs ``validate`` + ``apply`` + ``translate`` and no simulation, so the whole set
takes a second. A probe that raises a translator error fails the build: the backend marks an
image ``broken`` on that, and the point of the document is that it cannot.

The document's shape is ``measure-capabilities.openapi.yaml``'s
``components.schemas.ImplementedMeasures``, and :meth:`CapabilityDocument.validate` checks it
before writing against that vendored schema with the changes :class:`CapabilitySchema` makes. The
schema is strict since 0.3.0 (2026-09-23): no key it does not declare is admitted, so a key this
module starts to emit fails the build until the shared spec declares it or :class:`CapabilitySchema`
patches it in. Today the document validates only with one of those patches: a condition term spells
a v2 request path; the second admits a ``problem_code`` with digits, which no entry carries at present,
and the third only extends two descriptions (a term may name a sibling option). 0.4.0 (2026-09-24) added a numeric field's
``exclusiveMinimum``/``exclusiveMaximum``, 0.5.0 (2026-09-26) the optional ``conditions``, 0.6.0
(2026-11-25) the status ``unsupported`` for what the request validation refuses -- a value, a field,
a combination, each with its ``problem_code`` (:class:`Refusals`) -- and every option's
``access_level`` and ``required``, and 0.7.0 (2026-12-14) contract ``a2dc2f4``'s access levels ``basic``,
``advanced`` and ``expert``, of which only ``basic`` options decide a measure's status.

One section is not aggregated from probes at all. ``results`` (:class:`ResultsSection`) says what
the *answer* will look like -- every field ``result.json`` can carry, its source and its
provenance -- generated from the same two tables the payload is built from. Its schema,
``ResultFields``, was HiSim's own proposal until 2026-09-23 and is part of the shared schema now.
"""

import copy
import dataclasses
import json
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, cast

import yaml
from jsonschema import Draft202012Validator

from hisim.renovisor import TRANSLATOR_VERSION
from hisim.renovisor.apply import GeneratorRatings, MeasureRegistry, apply
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.costs import CostSchema
from hisim.renovisor.kpis import KpiSchema
from hisim.hisim_commit import HiSimCommit
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import (
    Bound,
    Bounds,
    CatalogueTable,
    FaceRecords,
    InventoryRules,
    InventorySchema,
    Material,
    MaterialTable,
    OptionSpec,
    Problem,
    Request,
    RequestError,
    SemanticChecks,
    ValueType,
)
from hisim.renovisor.translate import TranslatedSystem, Translator
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus
from hisim.renovisor.whitelist import Whitelist


class MeasureStatus(str, Enum):
    """The measure-level vocabulary of the capability document.

    It is the mapping report's, with ``used`` spelled ``supported``: that is the word
    ``measure-capabilities.openapi.yaml`` fixes for ``ImplementedMeasure.status``, and the
    document has to validate against it. Option and value statuses keep the report's own
    spelling, which the same schema also fixes.
    """

    SUPPORTED = "supported"
    APPROXIMATED = "approximated"
    NOT_IMPLEMENTED_YET = "not_implemented_yet"

    @classmethod
    def of(cls, status: ReportStatus) -> "MeasureStatus":
        """Return the document's word for one mapping-report status."""
        if status is ReportStatus.NOT_IMPLEMENTED_YET:
            return cls.NOT_IMPLEMENTED_YET
        if status is ReportStatus.USED:
            return cls.SUPPORTED
        return cls.APPROXIMATED


class ProbeKind(str, Enum):
    """What one probe is for, which decides what its result is aggregated into.

    ``ANCHOR`` and ``BARE`` prove the two ends of the sparseness rule: a request with a package
    and a request with nothing optional in it at all -- no optional block, no roof shape and no
    element U-value. ``BLOCK`` turns one optional block on;
    ``MEASURE`` applies one measure; ``OPTION`` varies one option of one measure; ``FIELD``
    varies one leaf of the request -- an inventory field, the country, an applicant answer or a
    bound of a measure's cost band; ``PAIR`` changes two things at once, which the conditional
    entries of the list need, and what it reports differently is a ``conditions`` entry
    (:class:`Conditions`).
    """

    ANCHOR = "anchor"
    BARE = "bare"
    BLOCK = "block"
    MEASURE = "measure"
    OPTION = "option"
    FIELD = "field"
    PAIR = "pair"


class FrozenDict(dict):  # type: ignore[type-arg]
    """A dictionary nobody can change, for the probe set every caller of :meth:`ProbeSet.build` shares.

    It stays a ``dict`` -- ``isinstance``, equality, ``json.dumps`` and the order of the keys are
    those of the dictionary it was made from -- and refuses every way of changing it in place. A
    copy is what a caller that wants to change something takes: :func:`copy.copy`, :func:`copy.deepcopy`
    and ``dict(...)`` all return a plain, mutable dictionary (the deep copy a plain one all the way
    down), which is what :meth:`Probe.document` builds its request from.
    """

    def _refuse(self, *arguments: Any, **keywords: Any) -> Any:
        """Refuse a change: the probe set is shared by every caller in the process."""
        raise TypeError("a probe of the shared probe set cannot be changed; copy it first")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _refuse

    def __copy__(self) -> Dict[Any, Any]:
        """Return a plain, mutable shallow copy."""
        return dict(self)

    def __deepcopy__(self, memo: Dict[int, Any]) -> Dict[Any, Any]:
        """Return a plain, mutable deep copy."""
        return {copy.deepcopy(key, memo): copy.deepcopy(value, memo) for key, value in self.items()}

    def __reduce__(self) -> Any:
        """Pickle as a plain dictionary."""
        return (dict, (dict(self),))


class FrozenList(list):  # type: ignore[type-arg]
    """A list nobody can change, the sequence counterpart of :class:`FrozenDict`."""

    def _refuse(self, *arguments: Any, **keywords: Any) -> Any:
        """Refuse a change: the probe set is shared by every caller in the process."""
        raise TypeError("a probe of the shared probe set cannot be changed; copy it first")

    __setitem__ = __delitem__ = append = extend = insert = remove = pop = clear = sort = reverse = _refuse
    __iadd__ = __imul__ = _refuse

    def __copy__(self) -> List[Any]:
        """Return a plain, mutable shallow copy."""
        return list(self)

    def __deepcopy__(self, memo: Dict[int, Any]) -> List[Any]:
        """Return a plain, mutable deep copy."""
        return [copy.deepcopy(item, memo) for item in self]

    def __reduce__(self) -> Any:
        """Pickle as a plain list."""
        return (list, (list(self),))


def read_only(value: Any) -> Any:
    """Return *value* with every dictionary and list in it replaced by its read-only counterpart."""
    if isinstance(value, Mapping):
        return FrozenDict((key, read_only(item)) for key, item in value.items())
    if isinstance(value, list):
        return FrozenList(read_only(item) for item in value)
    return value


@dataclass(frozen=True)
class Probe:
    """One request the document is aggregated from, as a patch on the anchor.

    Args:
        name: A stable identity, e.g. ``option:heating_system.type_of_system=hybrid_heat_pump``.
        kind: What the probe is for.
        inventory: What to write into the anchor's ``home_inventory``, by dotted path; ``None`` as a
            value removes the key, :attr:`NULL` writes an explicit null (rule 3: "nobody has said").
        measures: The package this probe sends, or ``None`` to keep the anchor's empty one.
        subject: The measure id or request path the probe is about, for the aggregation.
        value: The value it set, for a per-value status.
        applicant: What to write into the anchor's ``applicant``, by key.
        setup: The keys of *inventory* a pair sets only so that another of its changes is legal at all,
            which no condition names as a term (:meth:`Conditions.changes`). Example: the pair of a rated
            SCOP beside ``electric_storage_heater`` states that generator's hot water first
            (:attr:`ProbeSet.VALUE_PRELUDE`), and the validation refuses the SCOP whatever the hot water is.
    """

    name: str
    kind: ProbeKind
    inventory: Mapping[str, Any] = field(default_factory=dict)
    measures: Optional[Sequence[Mapping[str, Any]]] = None
    subject: Optional[str] = None
    value: Any = None
    applicant: Mapping[str, Any] = field(default_factory=dict)
    setup: Tuple[str, ...] = ()

    #: The patch value that writes an explicit null rather than removing the key.
    NULL: ClassVar[str] = "<null>"

    def read_only(self) -> "Probe":
        """Return this probe with its patches read-only, as the shared probe set carries it."""
        return dataclasses.replace(
            self,
            inventory=read_only(self.inventory),
            measures=None if self.measures is None else FrozenList(read_only(entry) for entry in self.measures),
            value=read_only(self.value),
            applicant=read_only(self.applicant),
        )

    def document(self, anchor: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the request this probe sends.

        Args:
            anchor: The anchor request, which is never mutated.

        Returns:
            A deep copy of the anchor with this probe's changes applied. Every value is copied
            in as well: a field probe's prelude block is one dictionary shared by every value
            probe of that field, and writing the field into the block itself would otherwise
            change the prelude of every sibling (found by the path-verification harness, whose
            bases are the preludes).
        """
        request = copy.deepcopy(dict(anchor))
        for path, value in self.inventory.items():
            _write(request[InventoryPaths.ROOT], path, copy.deepcopy(value))
        for key, value in self.applicant.items():
            _write(request[InventoryPaths.APPLICANT], key, copy.deepcopy(value))
        if self.measures is not None:
            request[InventoryPaths.PACKAGE] = {"measures": [copy.deepcopy(dict(entry)) for entry in self.measures]}
        return request


def _write(block: Dict[str, Any], path: str, value: Any) -> None:
    """Write one dotted path into a block, creating objects on the way, removing on ``None``, nulling on :attr:`Probe.NULL`."""
    parts = path.split(".")
    current = block
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    if value is None:
        current.pop(parts[-1], None)
    else:
        current[parts[-1]] = None if value == Probe.NULL else value


class SchemaLeaves:
    """The one walker over the two request schemas: the inventory's resolved document and the wrapper.

    It enumerates every leaf a request can set (:meth:`settable`), which two readers need: the
    probe set, which generates a probe for every one (:meth:`ProbeSet.field_plan`), and the
    path-verification harness, which checks that some probe changes each of them
    (:class:`hisim.renovisor.verify.probes.Completeness`). ``already_performed_measures`` is not
    walked as a schema: its keys and their options are the catalogue's (:class:`CatalogueTable`),
    so the leaves are a key's statement (``none`` or null) and each option of its occurrence.
    """

    #: The keywords whose alternatives are merged into one node.
    ALTERNATIVES: ClassVar[Tuple[str, ...]] = ("oneOf", "anyOf", "allOf")

    #: How the cost block of any measure is spelled, since it is the same leaf on every measure.
    COST_PATH: ClassVar[str] = "package.measures[id=*].cost"

    @staticmethod
    def resolve(reference: str, root: Mapping[str, Any]) -> Mapping[str, Any]:
        """Return the subschema a local ``$ref`` (``#/$defs/...``, ``#/components/schemas/...``) points at.

        Raises:
            ValueError: For a reference outside the document, which neither schema has.
        """
        if not reference.startswith("#"):
            raise ValueError(f"only local references are resolved, not {reference!r}")
        target: Any = root
        for token in reference.lstrip("#").strip("/").split("/"):
            if token:
                target = target[token.replace("~1", "/").replace("~0", "~")]
        return cast(Mapping[str, Any], target)

    @classmethod
    def candidates(cls, root: Mapping[str, Any], node: Mapping[str, Any]) -> List[Mapping[str, Any]]:
        """Return *node* and every subschema it stands for: ``$ref`` targets and alternatives, each once."""
        found: List[Mapping[str, Any]] = []
        pending: List[Mapping[str, Any]] = [node]
        while pending:
            current = pending.pop(0)
            if any(current is seen for seen in found):
                continue
            found.append(current)
            if "$ref" in current:
                pending.append(cls.resolve(str(current["$ref"]), root))
            for keyword in cls.ALTERNATIVES:
                pending.extend(current.get(keyword, []))
        return found

    @classmethod
    def properties(cls, root: Mapping[str, Any], node: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
        """Return the union of the properties every alternative of *node* declares."""
        merged: Dict[str, Mapping[str, Any]] = {}
        for candidate in cls.candidates(root, node):
            merged.update(candidate.get("properties", {}))
        return merged

    @classmethod
    def merged(cls, root: Mapping[str, Any], node: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the keywords of every alternative of a leaf, merged into one mapping."""
        merged: Dict[str, Any] = {}
        for candidate in cls.candidates(root, node):
            merged.update({key: value for key, value in candidate.items() if key not in cls.ALTERNATIVES and key != "$ref"})
        return merged

    @classmethod
    def walk(cls, root: Mapping[str, Any], node: Mapping[str, Any], prefix: str) -> List[Tuple[str, Dict[str, Any]]]:
        """Return ``(path, leaf keywords)`` for every leaf under *node*; an object recurses, anything else is a leaf."""
        properties = cls.properties(root, node)
        if not properties:
            return [(prefix, cls.merged(root, node))]
        leaves: List[Tuple[str, Dict[str, Any]]] = []
        for name, child in properties.items():
            leaves.extend(cls.walk(root, child, f"{prefix}.{name}"))
        return leaves

    @classmethod
    def settable(cls) -> List[Tuple[str, Dict[str, Any]]]:
        """Return every leaf a request can set, as ``(full request path, leaf keywords)``.

        The inventory's leaves outside ``already_performed_measures`` (the resolved document, in its
        order), each occurrence key and each option of it (:meth:`occurrence_leaves`), the
        applicant's (the wrapper schema) and the cost block's, spelled :attr:`COST_PATH` ``.<name>``.
        """
        inventory = ContractFiles.resolved_inventory()
        fields = inventory["components"]["schemas"]["HomeInventoryFields"]
        leaves: List[Tuple[str, Dict[str, Any]]] = []
        for name, child in cls.properties(inventory, fields).items():
            if name == "already_performed_measures":
                continue
            leaves.extend(cls.walk(inventory, child, f"{InventoryPaths.ROOT}.{name}"))
        leaves.extend(cls.occurrence_leaves())
        wrapper = ContractFiles.request_schema()
        leaves.extend(cls.walk(wrapper, wrapper["properties"][InventoryPaths.APPLICANT], InventoryPaths.APPLICANT))
        for name, node in cls.properties(wrapper, wrapper["$defs"]["cost_band"]).items():
            leaves.append((f"{cls.COST_PATH}.{name}", cls.merged(wrapper, node)))
        return leaves

    @classmethod
    def occurrence_keys(cls) -> Dict[str, Mapping[str, Any]]:
        """Return the resolved document's ``already_performed_measures`` keys, each with its ``oneOf``."""
        fields = ContractFiles.resolved_inventory()["components"]["schemas"]["HomeInventoryFields"]
        return dict(fields["properties"]["already_performed_measures"]["properties"])

    @classmethod
    def required_occurrence_keys(cls) -> Tuple[str, ...]:
        """Return the ``already_performed_measures`` keys every inventory states as an object: since contract ``7df3b02`` five.

        Example: ``("windows", "external_doors", "facade_surface", "roof_covering", "temperature_setpoints")``.
        """
        fields = ContractFiles.resolved_inventory()["components"]["schemas"]["HomeInventoryFields"]
        return tuple(fields["properties"]["already_performed_measures"].get("required", ()))

    @classmethod
    def takes_none(cls, key: str) -> bool:
        """Return whether one occurrence key takes ``none``: since contract ``7df3b02`` all but the five required keys do.

        A key the inventory requires is always an occurrence, so its schema has no ``none`` branch;
        any other key's choice has one, the ``NotPerformed`` reference.
        """
        return any("$ref" in branch for branch in cls.occurrence_keys()[key].get("oneOf", ()))

    @classmethod
    def occurrence_leaves(cls) -> List[Tuple[str, Dict[str, Any]]]:
        """Return one leaf per occurrence key (its statement) and one per option its occurrence takes.

        The option leaves carry the catalogue's facts (:class:`OptionSpec`) under the key
        ``x-option``.
        """
        leaves: List[Tuple[str, Dict[str, Any]]] = []
        for key in cls.occurrence_keys():
            leaves.append((InventoryPaths.occurrence(key), {"x-occurrence": key}))
            for option in CatalogueTable.options_of(key):
                leaves.append((InventoryPaths.occurrence_option(key, option.name), {"x-option": option}))
        return leaves

    #: The four bound keywords of JSON Schema, which are also the capability document's keys.
    BOUND_KEYWORDS: ClassVar[Tuple[str, ...]] = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")

    #: A cost leaf of one package entry, ``package.measures[id=<id>].cost.<name>``, or the generic
    #: :attr:`COST_PATH` spelling; group 1 is the leaf's name in the wrapper's ``cost_band``.
    COST_LEAF: ClassVar["re.Pattern[str]"] = re.compile(r"^package\.measures\[id=[^\]]+\]\.cost\.([a-z0-9_]+)$")

    @classmethod
    def declared_bounds(cls, path: str) -> Dict[str, Any]:
        """Return the bound keywords the request schemas declare for one numeric leaf.

        An inventory leaf is looked up in the resolved inventory document, an ``applicant`` leaf and
        a cost leaf in the wrapper schema; a path step ending in ``[]`` steps into every record of
        a list. Example: ``declared_bounds("applicant.household_size")`` is ``{"minimum": 1}``,
        ``declared_bounds("home_inventory.building_config.envelope_details.roof.faces[].azimuth_in_degree")``
        is ``{"minimum": 0, "exclusiveMaximum": 360}``.

        Args:
            path: The request path, ``home_inventory.``, ``applicant.`` or ``package.measures[id=…].cost.``
                included.

        Returns:
            Each of :attr:`BOUND_KEYWORDS` the leaf declares, with its value; ``{}`` for a leaf that
            declares none.

        Raises:
            KeyError: When neither schema has the path, which means a caller names a leaf no
                request can carry.
        """
        cost = cls.COST_LEAF.match(path)
        if path.startswith(f"{InventoryPaths.ROOT}."):
            root = ContractFiles.resolved_inventory()
            node: Mapping[str, Any] = root["components"]["schemas"]["HomeInventoryFields"]
            parts = path[len(InventoryPaths.ROOT) + 1:].split(".")
        elif path.startswith(f"{InventoryPaths.APPLICANT}."):
            root = ContractFiles.request_schema()
            node, parts = root, path.split(".")
        elif cost is not None:
            root = ContractFiles.request_schema()
            node, parts = root["$defs"]["cost_band"], [cost.group(1)]
        else:
            raise KeyError(f"no request schema describes {path!r}")
        for part in parts:
            records = part.endswith("[]")
            child = cls.properties(root, node).get(part[:-2] if records else part)
            if child is not None and records:
                child = next((candidate["items"] for candidate in cls.candidates(root, child) if "items" in candidate), None)
            if child is None:
                raise KeyError(f"the request schemas have no leaf {path!r} (stuck at {part!r})")
            node = child
        leaf = cls.merged(root, node)
        return {keyword: leaf[keyword] for keyword in cls.BOUND_KEYWORDS if keyword in leaf}

    @staticmethod
    def types(leaf: Mapping[str, Any]) -> Set[str]:
        """Return the JSON types a leaf declares, as a set whether the schema lists one or several."""
        declared = leaf.get("type")
        if isinstance(declared, list):
            return {str(item) for item in declared}
        return {str(declared)} if declared is not None else set()


class FieldShape(str, Enum):
    """What a varied request leaf is, which decides what the capability document publishes for it.

    ``ENUMERATED`` (an enum or a boolean) publishes one ``values`` entry per value; ``NUMERIC``
    publishes HiSim's own bounds (:class:`hisim.renovisor.request.Bounds`), else the schema's
    (:meth:`Aggregation.field_bound`), and never its probe points; ``FREE`` (a string, a list, a material, an occurrence key's statement) publishes
    neither, and its probes count towards the field's own status.
    """

    ENUMERATED = "enumerated"
    NUMERIC = "numeric"
    FREE = "free"


class MaterialRows:
    """The materials a probe sends: rows of the vendored ``materials.yaml``, named by ``asp_id``.

    For the probe set only. Every probe that needs a material sends the mockup's own
    (:meth:`ProbeSet.material`); the probe of a ``material`` option sends a second real row naming
    the measure, with another conductivity, so the probe changes the element's U-value.
    """

    @classmethod
    def alternative(cls, measure_id: str, base: str) -> Optional[str]:
        """Return a second real material for one measure, or ``None`` when the file has none.

        It is the first row in file order whose ``measures`` name the measure and whose
        conductivity differs from *base*'s row. File order rather than, say, the most different
        conductivity, because it depends on nothing but the rows' order and picks an ordinary
        material rather than the file's outlier.

        Args:
            measure_id: A catalogue id whose ``material`` option is probed.
            base: The ``asp_id`` the probe's base sends.
        """
        reference = Material.of(base).thermal_conductivity_w_mk if MaterialTable.row(base) else None
        for asp_id in MaterialTable.ids_for(measure_id):
            try:
                conductivity = Material.of(asp_id).thermal_conductivity_w_mk
            except KeyError:
                continue
            if conductivity != reference:
                return asp_id
        return None

    @classmethod
    def first(cls, measure_id: str) -> Optional[str]:
        """Return the first row naming one measure that states a conductivity, or ``None``."""
        for asp_id in MaterialTable.ids_for(measure_id):
            try:
                Material.of(asp_id)
            except KeyError:
                continue
            return asp_id
        return None


class ProbeSet:
    """The probes the capability document is aggregated from, as data.

    Everything here is generated from the frozen catalogue, the two request schemas and HiSim's
    bounds table (:class:`hisim.renovisor.request.Bounds`), so a catalogue value added tomorrow is
    probed tomorrow without anybody writing a probe, and so is an inventory field. Every leaf is
    probed at the values its schema or the catalogue decides -- each enum value, both booleans,
    both ends of HiSim's bound (a point just inside an exclusive one) -- or, where nothing decides,
    at the points of :attr:`OPEN_END_POINTS`, :attr:`FREE_VALUES` and :attr:`LIST_VALUES`. A leaf no
    table and no bound decides stops the build by name. The bounds a numeric field publishes are
    the bounds table's, never a probe point.
    """

    #: The mockup measure whose ``material`` option is the row every probe carries as its material.
    MATERIAL_MEASURE: ClassVar[str] = "external_insulation"

    #: The prefix of an inventory path.
    INVENTORY_PREFIX: ClassVar[str] = f"{InventoryPaths.ROOT}."

    #: What a field probe has to change first so that the field is legal at all, or describes the
    #: generator it is for, by path relative to ``home_inventory``: a rated SCOP is only accepted on a
    #: heat pump (``heating.scop.not_a_heat_pump``), and a heat pump's two rated outputs are read on a
    #: heat pump only (the mockup heats with gas). Each field is also probed beside every other value
    #: of each enumerated leaf its prelude sets (:meth:`prelude_pairs`), so the document announces where
    #: the field is refused.
    FIELD_PRELUDE: ClassVar[Dict[str, Dict[str, Any]]] = {
        f"already_performed_measures.heating_system.{option}": {
            "already_performed_measures.heating_system.type_of_system": "air_source_heat_pump",
        }
        for option in ("scop_en14825_w35", "scop_en14825_w55", "power_w35_in_watt", "power_w55_in_watt")
    }

    #: The options an option probe states beside the one it varies, by ``measure.option``, where the
    #: measure's smallest package (:meth:`package`) is a generator the option is not for: a planned
    #: heat generator is first the catalogue's first value, an air-source heat pump, and
    #: ``power_in_watt`` is the rated output of every generator but a heat pump.
    OPTION_PRELUDE: ClassVar[Dict[str, Dict[str, Any]]] = {
        "heating_system.power_in_watt": {"type_of_system": "condensing_gas_heating"},
    }

    #: What a field probe of one value has to change first, by ``(path relative to home_inventory,
    #: value)``, where the value alone makes another statement contradict it (``inventory.contradiction``):
    #: a storage heater has no water circuit to heat the mockup's cylinder, so the house's hot water is
    #: an electric storage heater's; an exhaust-air heat-pump water heater needs extract ventilation;
    #: an insulation year of 1900 needs a house built by then. Also where the validation refuses the
    #: value beside the anchor only, so that the value is probed where it is accepted
    #: (:meth:`Refusals.assert_unconditional`): TABULA has no Irish ``MFH`` rows, and a house without
    #: emitters is accepted where direct electric heating needs none, its hot water then not drawn from
    #: a space-heating cylinder.
    VALUE_PRELUDE: ClassVar[Dict[Tuple[str, Any], Dict[str, Any]]] = {
        ("building_config.general.tabula_building_type", "MFH"): {"location.country_code": "NL"},
        ("already_performed_measures.heat_distribution_system", InventorySchema.NOT_PERFORMED): {
            "already_performed_measures.heating_system.type_of_system": "electric_heating",
            "already_performed_measures.hot_water_system": {"type_of_system": "electric_storage_water_heater"},
        },
        ("already_performed_measures.heating_system.type_of_system", "electric_storage_heater"): {
            "already_performed_measures.hot_water_system": {"type_of_system": "electric_storage_water_heater"},
        },
        ("already_performed_measures.hot_water_system.type_of_system", "exhaust_air_heat_pump_water_heater"): {
            "already_performed_measures.ventilation_system": {"type_of_system": "mechanical_extract"},
        },
        # An insulation, shading or window-cover year may not precede the construction year
        # (InventoryRules._years); the bound's low end, 1900, is probed on a house built in 1900.
        **{
            (f"already_performed_measures.{measure_id}.installation_year", 1900): {"building_config.general.construction_year": 1900}
            for measure_id in InventoryRules.DATED_AFTER_CONSTRUCTION
        },
    }

    #: What an occurrence needs beside it before it can be stated at all, by key, for the probe that
    #: adds it (``block:<key>``) and every probe of its options: a cavity fill needs a cavity wall.
    OCCURRENCE_PRELUDE: ClassVar[Dict[str, Dict[str, Any]]] = {
        "cavity_wall_insulation": {"building_config.envelope_details.facade.cavity_wall_exists": True},
    }

    #: The measures whose cost block the probes of a cost leaf vary, by the leaf's pair: an envelope
    #: measure, the only kind whose band HiSim reads, on the mockup's facade, which states its area;
    #: the array, whose band is in euro per kWp.
    COST_MEASURES: ClassVar[Dict[str, str]] = {
        "min_in_euro_per_m2": "external_insulation",
        "max_in_euro_per_m2": "external_insulation",
        "source": "external_insulation",
        "min_in_euro_per_kwp": "photovoltaic_system",
        "max_in_euro_per_kwp": "photovoltaic_system",
    }

    #: The band a probe of a cost leaf starts from, per leaf, so that every probe keeps the cheap end
    #: at or below the expensive one (``measure.cost.band_invalid``) while it moves one of them to
    #: either end of :attr:`OPEN_END_POINTS`; any other leaf of the block starts from ``""``'s.
    COST_BANDS: ClassVar[Dict[str, Dict[str, Any]]] = {
        "": {"min_in_euro_per_m2": 50, "max_in_euro_per_m2": 70, "source": "materials.yaml measure_costs IE, the capability probe set / its band"},
        "min_in_euro_per_m2": {
            "min_in_euro_per_m2": 50, "max_in_euro_per_m2": 1000, "source": "materials.yaml measure_costs IE, the capability probe set / its band",
        },
        "max_in_euro_per_m2": {
            "min_in_euro_per_m2": 0, "max_in_euro_per_m2": 70, "source": "materials.yaml measure_costs IE, the capability probe set / its band",
        },
        "min_in_euro_per_kwp": {
            "min_in_euro_per_kwp": 900, "max_in_euro_per_kwp": 3000, "source": "materials.yaml measure_costs IE, the capability probe set / its band",
        },
        "max_in_euro_per_kwp": {
            "min_in_euro_per_kwp": 0, "max_in_euro_per_kwp": 1500, "source": "materials.yaml measure_costs IE, the capability probe set / its band",
        },
    }

    #: The values of the enumerated inventory leaves whose schema lists none: the countries the
    #: request may name (a free string in the contract), the three HiSim has weather for.
    FIELD_VALUES: ClassVar[Dict[str, Tuple[Any, ...]]] = {
        InventoryPaths.COUNTRY: ("IE", "NL", "ES"),
    }

    #: The points of the numeric leaves HiSim's bounds table leaves open at an end, by full request
    #: path or measure item. HiSim's own choice and never published.
    OPEN_END_POINTS: ClassVar[Dict[str, Tuple[Any, Any]]] = {
        **{f"{InventoryPaths.ENVELOPE}.{block}.area_in_m2": (0, 500) for block in ("roof", "facade", "floor", "window", "door")},
        f"{InventoryPaths.GENERAL}.number_of_apartments": (1, 4),
        f"{InventoryPaths.GENERAL}.max_thermal_building_demand_in_watt": (3000, 20000),
        **{
            f"{InventoryPaths.ENVELOPE}.{block}.worst_u_value_in_watt_per_m2_per_kelvin": (0.2, 3)
            for block in ("roof", "facade", "floor")
        },
        f"{InventoryPaths.ENVELOPE}.facade.cavity_width_in_mm": (30, 150),
        "applicant.taxable_household_income_in_euro": (0, 250000),
        "applicant.household_size": (1, 12),
        "package.measures[id=*].cost.min_in_euro_per_m2": (0, 1000),
        "package.measures[id=*].cost.max_in_euro_per_m2": (0, 1000),
        "package.measures[id=*].cost.min_in_euro_per_kwp": (0, 3000),
        "package.measures[id=*].cost.max_in_euro_per_kwp": (0, 3000),
        # Measure items with no bound of HiSim's table at an end.
        **{
            f"{measure_id}.declared_thermal_conductivity_in_w_per_m_k": (0.02, 0.2)
            for measure_id in CatalogueTable.ids()
            if CatalogueTable.option(measure_id, "declared_thermal_conductivity_in_w_per_m_k") is not None
        },
        "vehicles.cars.consumption_in_kwh_per_km": (0.1, 0.3),
        "vehicles.cars.consumption_in_liter_per_km": (0.04, 0.1),
        "vehicles.cars.battery_capacity_in_kwh": (20, 100),
        "window_shading.solar_transmittance": (0.1, 0.9),
        "window_shading.area_in_m2": (1, 50),
        # A collector field of about 40 m2 gross at the median flat plate's 0.73 kW/m2 (the catalogue's note).
        "solar_thermal_system.faces.power_in_watt": (1, 30000),
        "temperature_setpoints.cooling_setpoint_in_celsius": (22, 28),
        "other_electricity_generation.rated_power_wind_in_watt": (500, 10000),
        "other_electricity_generation.rated_power_hydro_in_watt": (500, 10000),
        "air_conditioners.cooling_rating_points.outdoor_temperature_in_celsius": (27, 46),
        "air_conditioners.cooling_rating_points.efficiency": (2, 6),
        "air_conditioners.heating_rating_points.outdoor_temperature_in_celsius": (-15, 12),
        "air_conditioners.heating_rating_points.efficiency": (2, 5),
        **{f"{measure_id}.thickness_in_mm.stage_zero": (1, 300) for measure_id in Bounds.LAYER_THICKNESS_MEASURES},
    }

    #: The values the free-text leaves are probed with, by full request path; each is a value no base
    #: already carries, so the probe changes the leaf.
    FREE_VALUES: ClassVar[Dict[str, Tuple[str, ...]]] = {
        InventoryPaths.POSTCODE: ("D02 XY45",),
        f"{InventoryPaths.LOCATION}.region": ("Leinster",),
        "package.measures[id=*].cost.source": ("materials.yaml measure_costs IE, External Wall Insulation / Mineral wool",),
    }

    #: The values the list leaves are probed with, by full request path: one list each, the smallest
    #: the contract accepts, or one list per enum value of a list of enums.
    LIST_VALUES: ClassVar[Dict[str, Tuple[Any, ...]]] = {
        # A face the anchor's roof does not list, so the probe changes the leaf (the mockup lists its south face).
        InventoryPaths.ROOF_FACES: (
            [{"azimuth_in_degree": 90, "tilt_in_degree": 45, "area_in_m2": 20.0, "shading_losses_in_percent": 5}],
        ),
        "home_inventory.occupancy_config.residents_type": (["adult"], ["kid"]),
        "home_inventory.occupancy_config.residents_employment_status": (
            ["full_time"], ["half_time"], ["unemployed"], ["education"], ["retired"],
        ),
        "home_inventory.selected_grant_schemes": (
            ["enhanced_rate_first_time_buyer"], ["enhanced_rate_social_welfare"], ["warmer_homes_scheme"],
        ),
    }

    #: How far inside an exclusive bound a derived point lies, as the bound's range divided by this.
    INSIDE_DIVISOR: ClassVar[int] = 1000

    #: The value a package or an occurrence carries for an option, by ``measure_id.option``, where
    #: the catalogue's first value is one HiSim does not act on or stands in for: the catalogue lists
    #: single glazing and the combi boiler first (contract ``12da9bb``), and every probe of the
    #: measure's other options would otherwise measure a window whose U-value is a stand-in (single
    #: glazing with the coating a probe sends, which the translator's table has no row for) or a
    #: combi modelled as a cylinder.
    BASE_VALUES: ClassVar[Dict[str, Any]] = {
        "windows.glazing_panes": 2,
        "hot_water_system.type_of_system": "from_space_heating_cylinder",
    }

    #: The two-change probes the conditional entries of the list and the combinations the translator
    #: treats differently need, as ``name -> (inventory changes, package)``. A package entry without
    #: ``options`` stands for the measure's smallest package (:meth:`package`). A leaf a pair states
    #: and reports differently from its unconditional status gets a ``conditions`` entry whose terms
    #: are the pair's other leaves (:class:`Conditions`).
    PAIRS: ClassVar[Dict[str, Tuple[Dict[str, Any], Optional[List[Dict[str, Any]]]]]] = {
        "pair:solar_thermal_on_oil": (
            {"already_performed_measures.heating_system.type_of_system": "conventional_oil_heating",
             "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"}},
            None,
        ),
        "pair:solar_thermal_measure_on_oil": (
            {"already_performed_measures.heating_system.type_of_system": "conventional_oil_heating"},
            [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}],
        ),
        # A building's collector that states its supplies beside a planned collector (hisim-planned-collector-beside-stated-supplies-c566).
        "pair:solar_thermal_measure_beside_a_building_collector": (
            {"already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"}},
            [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}],
        ),
        "pair:solar_thermal_measure_dhw_and_space_heating_beside_a_building_collector": (
            {"already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"}},
            [{"id": "solar_thermal_system", "options": {"supplies": "dhw_and_space_heating"}}],
        ),
        "pair:solar_thermal_measure_beside_a_dhw_and_space_heating_building_collector": (
            {"already_performed_measures.solar_thermal_system": {"supplies": "dhw_and_space_heating"}},
            [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}],
        ),
        "pair:solar_thermal_measure_dhw_and_space_heating_beside_a_dhw_and_space_heating_building_collector": (
            {"already_performed_measures.solar_thermal_system": {"supplies": "dhw_and_space_heating"}},
            [{"id": "solar_thermal_system", "options": {"supplies": "dhw_and_space_heating"}}],
        ),
        "pair:flow_temperature_on_heat_pump": (
            {"already_performed_measures.heating_system.type_of_system": "air_source_heat_pump",
             "already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius": 40},
            None,
        ),
        # Every heat pump is rated at its emitters' design-day supply rather than at a stated flow
        # temperature, and each announces that sentence as a condition of its own.
        "pair:flow_temperature_on_ground_source_heat_pump": (
            {"already_performed_measures.heating_system.type_of_system": "ground_source_heat_pump",
             "already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius": 40},
            None,
        ),
        "pair:flow_temperature_on_hybrid_heat_pump": (
            {"already_performed_measures.heating_system.type_of_system": "hybrid_heat_pump",
             "already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius": 40},
            None,
        ),
        # District heating follows the heating curve and direct electric heating has no water
        # circuit; each does not read a stated flow temperature for its own reason, announced as a
        # condition of its own.
        "pair:flow_temperature_on_district_heating": (
            {"already_performed_measures.heating_system.type_of_system": "district_heating",
             "already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius": 40},
            None,
        ),
        "pair:flow_temperature_on_electric_heating": (
            {"already_performed_measures.heating_system.type_of_system": "electric_heating",
             "already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius": 40},
            None,
        ),
        "pair:dhw_heat_pump_on_heat_pump": (
            {"already_performed_measures.heating_system.type_of_system": "air_source_heat_pump",
             "already_performed_measures.hot_water_system.type_of_system": "outdoor_air_heat_pump_water_heater"},
            None,
        ),
        "pair:dhw_heat_pump_measure_on_heat_pump": (
            {"already_performed_measures.heating_system.type_of_system": "air_source_heat_pump"},
            [{"id": "hot_water_system", "options": {"type_of_system": "outdoor_air_heat_pump_water_heater"}}],
        ),
        # Direct electric heating has no water circuit, so a stated emitter is not used; the two
        # emitters that are otherwise used announce it (low_temperature_radiator is listed anyway).
        "pair:surface_heating_on_electric_heating": (
            {"already_performed_measures.heating_system.type_of_system": "electric_heating",
             "already_performed_measures.heat_distribution_system.type_of_system": "surface_heating"},
            None,
        ),
        "pair:conventional_radiator_on_electric_heating": (
            {"already_performed_measures.heating_system.type_of_system": "electric_heating",
             "already_performed_measures.heat_distribution_system.type_of_system": "conventional_radiator"},
            None,
        ),
        # The building's emitters stated as {} beside direct electric heating or a storage heater are
        # not used either; the list's measure-level entry says so, which only these pairs reach.
        **{
            f"pair:empty_emitters_on_{generator}": (
                {"already_performed_measures.heating_system.type_of_system": generator,
                 "already_performed_measures.heat_distribution_system": {}},
                None,
            )
            for generator in SemanticChecks.WITHOUT_WATER_CIRCUIT
        },
        # A plan cannot install emitters that no water circuit feeds (heat_distribution.no_water_circuit,
        # owner decision D15 of 2026-12-14): one refused pair per planned generator without a water circuit
        # and emitter value, so every value is announced unsupported beside each such generator. Route 3
        # (the emitter measure alone in a house that already heats so) is refused too and not announced
        # (see Conditions).
        **{
            f"pair:{emitter}_measure_on_planned_{generator}": (
                {},
                [{"id": "heating_system", "options": {"type_of_system": generator}},
                 {"id": "heat_distribution_system", "options": {"type_of_system": emitter}}],
            )
            for generator in SemanticChecks.WITHOUT_WATER_CIRCUIT
            for emitter in SemanticChecks.catalogue_emitters()
        },
        # Single glazing has a row in the translator's U-value table without a coating only
        # (constants.OpeningUValues); the probe of glazing_panes 1 sends the coating every windows
        # probe carries and so writes the row as a stand-in, and this pair is the one that reaches
        # the row itself. Its coating line keeps the entry's status, approximated, with the row's own
        # note, so it gives the coating one condition: when glazing_panes is 1 and the coating false.
        "pair:single_glazing_without_a_coating": (
            {},
            [{"id": "windows", "options": {"glazing_panes": 1, "frame_material": "wood", "low_emissivity_coating": False}}],
        ),
        # retrofit_status in a band without the variant it selects: Irish detached houses of 2011-
        # (IE.N.SFH.10) have no 002, so usual_refurb falls back to 001, approximated (§7.3 step 3).
        "pair:usual_refurb_in_a_band_without_its_variant": (
            {"building_config.general.construction_year": 2015, "building_config.general.retrofit_status": "usual_refurb"},
            None,
        ),
        # An insulation layer on an element the inventory gives no U-value: U_existing is the TABULA
        # row's (§7.6), which no single-change probe reaches, since the anchor states every U-value.
        "pair:external_insulation_on_a_facade_without_u_value": (
            {"building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin": None},
            [{"id": "external_insulation"}],
        ),
        # The emitter spec's pair (roadmap/emitters_and_room_temperature_spec.md D2, D3): a heat pump
        # and an envelope package keep the emitters of the house before the package, rated at its
        # heating load; with the emitter measure the new emitters are sized to the package's own load.
        "pair:heat_pump_and_external_insulation_keeping_the_emitters": (
            {},
            [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}},
             {"id": "external_insulation"}],
        ),
        "pair:heat_pump_and_external_insulation_with_new_emitters": (
            {},
            [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}},
             {"id": "external_insulation"},
             {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator"}}],
        ),
        # A cost block on a measure HiSim prices from its own cost database, which is read on an
        # envelope measure only.
        "pair:cost_on_heating_system": (
            {},
            [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"},
              "cost": {"min_in_euro_per_m2": 50, "max_in_euro_per_m2": 70,
                       "source": "materials.yaml measure_costs IE, the capability probe set / its band"}}],
        ),
    }

    #: The pairs that reach the worst case of one enumerated field's value, as ``name -> (path, value)``.
    #: Unlike every other pair, whose combination becomes a ``conditions`` entry (:class:`Conditions`),
    #: such a pair counts towards the value it names and gives no condition. ``usual_refurb`` is
    #: ``approximated`` wherever it is sent, by owner decision (2026-09-26), because a request cannot
    #: know whether its construction year lands in a band without variant 002.
    WORST_CASE_PAIRS: ClassVar[Dict[str, Tuple[str, Any]]] = {
        "pair:usual_refurb_in_a_band_without_its_variant": (InventoryPaths.RETROFIT_STATUS, "usual_refurb"),
    }

    @classmethod
    def anchor(cls) -> Dict[str, Any]:
        """Return the anchor request: the vendored mockup with an empty package."""
        anchor = copy.deepcopy(ContractFiles.request_mockup())
        anchor[InventoryPaths.PACKAGE] = {"measures": []}
        return anchor

    @classmethod
    def material(cls, mockup: Optional[Mapping[str, Any]] = None) -> str:
        """Return the ``asp_id`` every probe carries where it does not probe the material itself.

        It is the vendored mockup's own row -- the ``material`` option of its
        :attr:`MATERIAL_MEASURE` measure -- so no material is invented here.

        Raises:
            ValueError: If the mockup carries no :attr:`MATERIAL_MEASURE` measure with a material.
        """
        request = ContractFiles.request_mockup() if mockup is None else mockup
        for measure in (request.get(InventoryPaths.PACKAGE) or {}).get("measures") or []:
            if isinstance(measure, dict) and measure.get("id") == cls.MATERIAL_MEASURE:
                material = (measure.get("options") or {}).get(CatalogueTable.MATERIAL)
                if isinstance(material, str):
                    return material
        raise ValueError(
            f"{ContractFiles.REQUEST_MOCKUP_FILENAME} carries no {cls.MATERIAL_MEASURE!r} measure with a "
            f"{CatalogueTable.MATERIAL!r}, and the capability probes read the material they send from exactly that measure"
        )

    @classmethod
    def material_for(cls, measure_id: str) -> str:
        """Return the material a probe sends for one measure: the mockup's, where it names the measure."""
        base = cls.material()
        if base in MaterialTable.ids_for(measure_id):
            return base
        first = MaterialRows.first(measure_id)
        if first is None:
            raise ValueError(f"materials.yaml names no row with a conductivity for {measure_id}")
        return first

    #: The probe set of this process under :attr:`_BUILT_KEY`, built on the first :meth:`build`, and
    #: its field plan under :attr:`_PLAN_KEY`, read on the first :meth:`field_plan`.
    _BUILT: ClassVar[Dict[str, Any]] = {}

    #: The key of the probe set in :attr:`_BUILT`.
    _BUILT_KEY: ClassVar[str] = "probes"

    #: The key of the field plan in :attr:`_BUILT`.
    _PLAN_KEY: ClassVar[str] = "plan"

    @classmethod
    def build(cls) -> Tuple[Probe, ...]:
        """Return the whole probe set, in a stable order, built once per process.

        The set is a function of this module's tables, the vendored catalogue and the vendored
        schemas, none of which changes while a process runs, so it is built on the first call and
        the same tuple is returned from then on. Because every caller shares it, it is immutable
        all the way down; :meth:`forget` clears the memo.

        Returns:
            The anchor, the bare baseline, the occurrence probes, the measure probes, the option
            probes, the inventory probes and the pair probes, in that order.
        """
        if cls._BUILT_KEY not in cls._BUILT:
            cls._BUILT[cls._BUILT_KEY] = tuple(probe.read_only() for probe in cls._build())
        return cast(Tuple[Probe, ...], cls._BUILT[cls._BUILT_KEY])

    @classmethod
    def forget(cls) -> None:
        """Clear the remembered probe set and field plan, so the next :meth:`build` and :meth:`field_plan` build them again."""
        cls._BUILT.clear()

    @classmethod
    def _build(cls) -> Tuple[Probe, ...]:
        """Build the probe set from the tables; :meth:`build` remembers what this returns."""
        anchor = cls.anchor()[InventoryPaths.ROOT]
        stated = anchor.get("already_performed_measures") or {}
        required = SchemaLeaves.required_occurrence_keys()
        bare: Dict[str, Any] = {
            "building_config.envelope_details.roof.shape": None,
            **{
                f"building_config.envelope_details.{block}.u_value_in_watt_per_m2_per_kelvin": None
                for block in ("roof", "facade", "floor")
            },
            **{
                f"already_performed_measures.{key}": Probe.NULL
                for key in stated
                if key != "heating_system" and key not in required
            },
            # The keys every inventory states (contract 7df3b02) say no more than that the building has them.
            **{f"already_performed_measures.{key}": {} for key in required},
        }
        probes: List[Probe] = [
            Probe(name="anchor", kind=ProbeKind.ANCHOR),
            Probe(name="bare", kind=ProbeKind.BARE, inventory=bare),
        ]
        for key in SchemaLeaves.occurrence_keys():
            if isinstance(stated.get(key), Mapping):
                continue
            probes.append(
                Probe(
                    name=f"block:{key}",
                    kind=ProbeKind.BLOCK,
                    inventory={**cls.OCCURRENCE_PRELUDE.get(key, {}), f"already_performed_measures.{key}": cls.occurrence(key)},
                    subject=InventoryPaths.occurrence(key),
                )
            )
        probes.extend(cls._measure_probes())
        probes.extend(cls._field_probes())
        for name, (inventory, measures) in cls.PAIRS.items():
            setup: Dict[str, Any] = {}
            for key, value in inventory.items():
                if isinstance(value, (str, int, float, bool)):
                    setup.update(cls.VALUE_PRELUDE.get((key, value), {}))
            extra = tuple(key for key in setup if key not in inventory)
            probes.append(
                Probe(
                    name=name,
                    kind=ProbeKind.PAIR,
                    inventory={**setup, **inventory},
                    measures=None if measures is None else [
                        entry if "options" in entry else cls.package(str(entry["id"])) for entry in measures
                    ],
                    setup=extra,
                )
            )
        probes.extend(cls.prelude_pairs())
        probes.extend(cls.rating_pairs())
        return tuple(probes)

    @classmethod
    def prelude_pairs(cls) -> List[Probe]:
        """Return the pairs that state a field of :attr:`FIELD_PRELUDE` beside each other value of its prelude's leaves.

        A field that needs a prelude is refused, or reported differently, without it, so it is
        probed at its first point beside every value of each enumerated leaf the prelude sets
        other than the prelude's own, that value's own prelude first. Example: a rated
        ``scop_en14825_w35`` beside each of the fifteen generators that are no heat pump is refused
        with ``heating.scop.not_a_heat_pump``, which the field announces as one ``unsupported``
        condition per generator (:meth:`Conditions._refused_pair`); beside the other two heat pumps
        it is translated, and announced only where its line differs. The value's own prelude is the
        pair's :attr:`Probe.setup`, so a condition names the generator alone: the SCOP beside
        ``electric_storage_heater`` is refused with whatever hot water, not only with the electric
        storage water heater that generator's probe states. A heat pump's two rated outputs are
        announced the same way: beside each generator that is no heat pump they are listed
        ``not_implemented_yet``, and beside the ground-source and the hybrid heat pump they carry the
        air machine's sentence.

        Returns:
            One ``PAIR`` probe per field, leaf and value, named ``pair:<field>=<point>,<leaf's last key>=<value>``.
        """
        plan = cls.field_plan()
        pairs: List[Probe] = []
        for own, prelude in cls.FIELD_PRELUDE.items():
            point = plan[f"{cls.INVENTORY_PREFIX}{own}"][0][0]
            for leaf, chosen in prelude.items():
                values, shape = plan[f"{cls.INVENTORY_PREFIX}{leaf}"]
                if shape is not FieldShape.ENUMERATED:
                    continue
                stated = {key: item for key, item in prelude.items() if key != leaf}
                for value in values:
                    if value == chosen:
                        continue
                    setup = cls.prelude(f"{cls.INVENTORY_PREFIX}{leaf}", value).inventory
                    pairs.append(
                        Probe(
                            name=f"pair:{own}={cls.label(point)},{leaf.rsplit('.', 1)[-1]}={cls.label(value)}",
                            kind=ProbeKind.PAIR,
                            inventory={**stated, **setup, leaf: value, own: point},
                            setup=tuple(key for key in setup if key not in stated and key not in (leaf, own)),
                        )
                    )
        return pairs

    @classmethod
    def generator_values(cls) -> Dict[str, HeatGenerator]:
        """Return every catalogue value of ``heating_system.type_of_system`` the request accepts, with the generator it runs.

        A stand-in is resolved as the measure function resolves it (``electric_storage_heater`` runs
        ``electric_heating``); a value the request validation refuses (``micro_chp``) is left out.
        """
        return {
            value: HeatGenerator(MeasureRegistry.GENERATOR_STAND_INS.get(value, value))
            for value in SemanticChecks.catalogue_generators()
            if value not in SemanticChecks.UNSUPPORTED_GENERATORS
        }

    @classmethod
    def rating_pairs(cls) -> List[Probe]:
        """Return the pairs that announce, per generator, what each rating option of ``heating_system`` comes to.

        A rating option is taken by some generators and not by others, and taken differently by some
        (:meth:`GeneratorRatings.line`: a boiler's ``power_in_watt`` is approximated, the substation's
        used, a heat pump's listed). The field and the option are probed on one generator each -- the
        field on the anchor's boiler, the planned option on its :meth:`option_base` -- which sets their
        unconditional status and note. Every catalogue generator whose line differs from the probed
        one's, in status or in note (:meth:`rating_generators`), gets a pair stating that generator
        beside the option at its first probe point (each value of a boolean), the value the entry's
        first probe states as well, and the condition names that generator alone, the shape
        :meth:`prelude_pairs` gives the fields of :attr:`FIELD_PRELUDE`: in a plan for every rating
        option, on the building for the options :meth:`prelude_pairs` does not cover. A generator the
        request validation refuses the option beside (a SCOP beside a boiler) gives an ``unsupported``
        condition with that generator's own sentence. A generator's own prelude is the pair's
        :attr:`Probe.setup` (``electric_storage_heater`` states its hot water first), no term. No combination is written down by hand, so a generator added to
        the table is announced without a new pair.

        Returns:
            The pairs, the building's then the plan's per option and value, generators in the catalogue's order.

        Raises:
            KeyError: When the catalogue lacks a rating option of :attr:`GeneratorRatings.HOUSE_FIELDS`.
        """
        generators = cls.generator_values()
        type_field = "already_performed_measures.heating_system.type_of_system"
        anchor_generator = cls.anchor()[InventoryPaths.ROOT]["already_performed_measures"]["heating_system"]["type_of_system"]
        plan = cls.field_plan()
        probes: List[Probe] = []
        for option in GeneratorRatings.HOUSE_FIELDS:
            field_path = f"already_performed_measures.heating_system.{option}"
            field_values, shape = plan[f"{cls.INVENTORY_PREFIX}{field_path}"]
            if field_path not in cls.FIELD_PRELUDE:
                for value in field_values if shape is FieldShape.ENUMERATED else field_values[:1]:
                    for name in cls.rating_generators(generators, option, value, generators[anchor_generator]):
                        setup = cls.prelude(f"{cls.INVENTORY_PREFIX}{type_field}", name).inventory
                        probes.append(
                            Probe(
                                name=f"pair:{option}={cls.label(value)},type_of_system={name}",
                                kind=ProbeKind.PAIR,
                                inventory={**setup, type_field: name, field_path: value},
                                setup=tuple(key for key in setup if key not in (type_field, field_path)),
                            )
                        )
            option_base = cls.option_base("heating_system", option)
            spec = CatalogueTable.option("heating_system", option)
            if spec is None:
                raise KeyError(f"the catalogue has no heating_system option {option!r}")
            option_values = cls.option_values("heating_system", spec, stage_zero=False)
            for value in option_values if spec.value_type is ValueType.BOOLEAN else option_values[:1]:
                for name in cls.rating_generators(generators, option, value, generators[option_base["options"]["type_of_system"]]):
                    entry = copy.deepcopy(option_base)
                    entry["options"].update({"type_of_system": name, option: value})
                    probes.append(
                        Probe(name=f"pair:heating_system.{option}={cls.label(value)},type_of_system={name}", kind=ProbeKind.PAIR, measures=[entry])
                    )
        return probes

    @staticmethod
    def rating_generators(generators: Mapping[str, HeatGenerator], option: str, value: Any, probed: HeatGenerator) -> List[str]:
        """Return the catalogue values whose line for one rating differs from the probed generator's, in status or in note.

        The line is :meth:`GeneratorRatings.line`'s, the one the translator reports; a generator that
        does not take the option has none, and is asked of the list. A generator with the probed one's
        status but a sentence of its own is returned too: the document announces such a note as a
        condition (:meth:`Conditions.add`), and a probe of it lets a report that disagrees with the
        table show up. Example: ``electric_backup_heater: false`` probed on an air-source heat pump
        (``used``, the heat pump loses its rod) gives every generator that is no heat pump (``used``,
        the twin has no backup heater); ``power_in_watt`` probed on a gas boiler gives the three heat
        pumps, ``electric_heating``, ``electric_storage_heater`` and ``district_heating``.

        Args:
            generators: The catalogue values with the generator each runs (:meth:`generator_values`).
            option: A rating option (:attr:`GeneratorRatings.HOUSE_FIELDS`).
            value: The value stated, which only ``electric_backup_heater``'s line depends on.
            probed: The generator the option's unconditional status was probed on.

        Returns:
            The catalogue values, in the order of *generators*.
        """

        def key(generator: HeatGenerator) -> Tuple[Optional[ReportStatus], Optional[str]]:
            line = GeneratorRatings.line(option, generator, value)
            return (None, None) if line is None else (line.status, line.note)

        return [name for name, generator in generators.items() if key(generator) != key(probed)]

    @classmethod
    def _measure_probes(cls) -> List[Probe]:
        """Return one probe per measure, plus one per option value and per numeric boundary."""
        probes: List[Probe] = []
        for measure_id in CatalogueTable.ids():
            base = cls.package(measure_id)
            probes.append(Probe(name=f"measure:{measure_id}", kind=ProbeKind.MEASURE, measures=[base], subject=measure_id))
            for option in CatalogueTable.options_of(measure_id):
                for value in cls.option_values(measure_id, option, stage_zero=False):
                    entry = cls.option_base(measure_id, option.name)
                    entry["options"][option.name] = value
                    probes.append(
                        Probe(
                            name=f"option:{measure_id}.{option.name}={cls.label(value)}",
                            kind=ProbeKind.OPTION,
                            measures=[entry],
                            subject=f"{measure_id}.{option.name}",
                            value=value,
                        )
                    )
        return probes

    @classmethod
    def option_base(cls, measure_id: str, option: str) -> Dict[str, Any]:
        """Return the package entry an option probe sets its option on: the smallest package and :attr:`OPTION_PRELUDE`.

        Example: ``option_base("heating_system", "power_in_watt")`` is
        ``{"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating"}}``; any other
        option of the measure starts from ``air_source_heat_pump``, the catalogue's first value.

        Args:
            measure_id: A catalogue id.
            option: One of its options.

        Returns:
            A fresh package entry, which the caller may change.
        """
        entry = cls.package(measure_id)
        entry["options"].update(cls.OPTION_PRELUDE.get(f"{measure_id}.{option}", {}))
        return entry

    @staticmethod
    def label(value: Any) -> str:
        """Return how a probe's name spells a value: a scalar as itself, a list of records as compact JSON."""
        return json.dumps(value, sort_keys=True, separators=(",", ":")) if isinstance(value, (list, dict)) else str(value)

    @classmethod
    def varied_fields(cls) -> Dict[str, Tuple[Any, ...]]:
        """Return every request leaf the probe set varies, by full request path, with its values.

        A cost leaf is spelled for its measure (:attr:`COST_MEASURES`),
        ``package.measures[id=external_insulation].cost.<name>``.
        """
        return {path: values for path, (values, _) in cls.field_plan().items()}

    @classmethod
    def field_shapes(cls) -> Dict[str, FieldShape]:
        """Return what each varied leaf is, by full request path, for what the document publishes."""
        return {path: shape for path, (_, shape) in cls.field_plan().items()}

    @classmethod
    def field_plan(cls) -> Dict[str, Tuple[Tuple[Any, ...], FieldShape]]:
        """Return every varied request leaf with its values and its shape, in the order :meth:`SchemaLeaves.settable` walks.

        The plan is read from the same tables as the probe set and takes about three seconds, so it
        is read once per process, like :meth:`build`, and shared read-only; :meth:`forget` clears it.

        Raises:
            KeyError: From :meth:`points`, naming a leaf whose values nobody chose.
        """
        if cls._PLAN_KEY not in cls._BUILT:
            plan: Dict[str, Tuple[Tuple[Any, ...], FieldShape]] = {}
            for generic, leaf in SchemaLeaves.settable():
                plan[cls.concrete(generic)] = cls.points(generic, leaf)
            cls._BUILT[cls._PLAN_KEY] = read_only(plan)
        return cast(Dict[str, Tuple[Tuple[Any, ...], FieldShape]], cls._BUILT[cls._PLAN_KEY])

    @classmethod
    def concrete(cls, path: str) -> str:
        """Return a settable path with a cost leaf spelled for its measure of :attr:`COST_MEASURES`."""
        generic = f"{SchemaLeaves.COST_PATH}."
        if path.startswith(generic):
            name = path[len(generic):]
            return f"package.measures[id={cls.COST_MEASURES[name]}].cost.{name}"
        return path

    @classmethod
    def points(cls, path: str, leaf: Mapping[str, Any]) -> Tuple[Tuple[Any, ...], FieldShape]:
        """Return the values one settable leaf is probed with, and its shape.

        Args:
            path: The settable path, a cost leaf spelled ``package.measures[id=*].cost.<name>``.
            leaf: The leaf's schema keywords, alternatives merged; an occurrence key carries
                ``x-occurrence``, an occurrence option ``x-option`` (:meth:`SchemaLeaves.occurrence_leaves`).

        Returns:
            Every enum value; both booleans; for a number, both ends of HiSim's bound or the points
            of :attr:`OPEN_END_POINTS`; for a string or a list, :attr:`FREE_VALUES` or
            :attr:`LIST_VALUES`; for an occurrence key, ``none`` and null, or ``{}`` alone for one of the
            five keys every inventory states as an object (contract ``7df3b02``), which takes neither.

        Raises:
            KeyError: When a leaf is of a kind no rule and no table decides.
        """
        if "x-occurrence" in leaf:
            key = str(leaf["x-occurrence"])
            if key in SchemaLeaves.required_occurrence_keys():
                return (), FieldShape.ENUMERATED
            return ((InventorySchema.NOT_PERFORMED,) if SchemaLeaves.takes_none(key) else ()) + (Probe.NULL,), FieldShape.ENUMERATED
        if "x-option" in leaf:
            option: OptionSpec = leaf["x-option"]
            key = path.split(".")[2]
            values = cls.option_values(key, option, stage_zero=True)
            shape = (
                FieldShape.ENUMERATED if option.values is not None or option.value_type is ValueType.BOOLEAN
                else FieldShape.NUMERIC if option.value_type in (ValueType.INTEGER, ValueType.NUMBER)
                else FieldShape.FREE
            )
            return values, shape
        return cls.schema_points(path, leaf)

    @classmethod
    def schema_points(cls, path: str, leaf: Mapping[str, Any]) -> Tuple[Tuple[Any, ...], FieldShape]:
        """Return the values one schema leaf outside ``already_performed_measures`` is probed with, and its shape.

        Args:
            path: The settable path.
            leaf: The leaf's schema keywords, alternatives merged.

        Returns:
            As :meth:`points` for a leaf the schemas, not the catalogue, describe. A ``null`` in a
            schema enum is probed as :attr:`Probe.NULL`, an explicit null, so the field lists it
            with its own status, as every declared value is listed (measure-capabilities 0.6.0).
            Example: ``climate_type`` is probed at ``heating_dominated``, ``cooling_dominated``,
            ``mixed`` and null.

        Raises:
            KeyError: When a leaf is of a kind no rule and no table decides.
        """
        if path in cls.FIELD_VALUES:
            return tuple(cls.FIELD_VALUES[path]), FieldShape.ENUMERATED
        if "enum" in leaf:
            return tuple(Probe.NULL if value is None else value for value in leaf["enum"]), FieldShape.ENUMERATED
        types = SchemaLeaves.types(leaf)
        if "boolean" in types:
            return (True, False), FieldShape.ENUMERATED
        if "array" in types and path in cls.LIST_VALUES:
            return tuple(cls.LIST_VALUES[path]), FieldShape.FREE
        if types & {"number", "integer"}:
            return cls.bound_points(path, Bounds.of_path(path), "integer" in types and "number" not in types), FieldShape.NUMERIC
        if "string" in types and path in cls.FREE_VALUES:
            return tuple(cls.FREE_VALUES[path]), FieldShape.FREE
        raise KeyError(
            f"the request leaf {path} ({sorted(types) or 'untyped'}) has no probe values; add them to "
            "ProbeSet.FREE_VALUES (a string), ProbeSet.LIST_VALUES (a list) or ProbeSet.OPEN_END_POINTS (a number)"
        )

    @classmethod
    def bound_points(cls, key: str, bound: Optional[Bound], integer: bool) -> Tuple[Any, Any]:
        """Return the low and high point of a numeric leaf: the bound's ends, a step inside an exclusive one.

        Args:
            key: The leaf's request path or measure item, which :attr:`OPEN_END_POINTS` is read by
                where the bound leaves an end open.
            bound: HiSim's bound of the leaf, or ``None``.
            integer: Whether the leaf takes whole numbers, which step one inside an exclusive end.

        Raises:
            KeyError: When an end is open and :attr:`OPEN_END_POINTS` does not name the leaf.
        """
        if bound is None or bound.low is None or bound.high is None:
            if key not in cls.OPEN_END_POINTS:
                raise KeyError(f"HiSim's bounds leave an end of {key} open; choose its points in ProbeSet.OPEN_END_POINTS")
            return cls.OPEN_END_POINTS[key]
        step: Any = 1 if integer else (bound.high - bound.low) / cls.INSIDE_DIVISOR
        low = bound.low + step if bound.low_exclusive else bound.low
        high = bound.high - step if bound.high_exclusive else bound.high
        if integer:
            low, high = int(low), int(high)
        return low, high

    @classmethod
    def prelude(cls, path: str, value: Any = None) -> Probe:
        """Return what a probe of one request leaf changes first, so that the leaf is legal and describes what it is for.

        Most of it is what makes the leaf legal at all (a SCOP only on a heat pump); some of it makes
        the leaf read (a heat pump's two rated outputs, which a boiler lists, are probed on a heat pump).

        It is read from the tables, never from a probe, so the path-verification harness measures
        every field probe from exactly this request (:meth:`hisim.renovisor.verify.probes.ProbeBases.natural_base`):
        the occurrence an option lives in where the anchor states none (:meth:`occurrence`) and what
        that occurrence needs beside it (:attr:`OCCURRENCE_PRELUDE`), what :attr:`FIELD_PRELUDE` names
        for the path and :attr:`VALUE_PRELUDE` for the value, and the package entry of the cost leaf's
        measure with its band (:attr:`COST_BANDS`).

        Args:
            path: A full request path, as :meth:`varied_fields` spells it.
            value: The value the probe sends, for :attr:`VALUE_PRELUDE`; ``None`` for none.

        Returns:
            A patch on the anchor; empty for a leaf the anchor can carry as it is.
        """
        inventory: Dict[str, Any] = {}
        measures: Optional[List[Dict[str, Any]]] = None
        if path.startswith(cls.INVENTORY_PREFIX):
            own = path[len(cls.INVENTORY_PREFIX):]
            parts = own.split(".")
            if parts[0] == "already_performed_measures" and len(parts) > 2:
                key = parts[1]
                stated = (cls.anchor()[InventoryPaths.ROOT].get("already_performed_measures") or {}).get(key)
                if not isinstance(stated, Mapping):
                    inventory[f"already_performed_measures.{key}"] = cls.occurrence(key)
                inventory.update(cls.OCCURRENCE_PRELUDE.get(key, {}))
            inventory.update(cls.FIELD_PRELUDE.get(own, {}))
            if not isinstance(value, (Mapping, list)):
                inventory.update(cls.VALUE_PRELUDE.get((own, value), {}))
        if path.startswith("package.measures[id="):
            measure_id = path[len("package.measures[id="):].split("]")[0]
            name = path.rsplit(".", 1)[1]
            band = cls.COST_BANDS.get(name, cls.COST_BANDS[""])
            measures = [{**cls.package(measure_id), "cost": dict(band)}]
        return Probe(name=f"prelude:{path}", kind=ProbeKind.FIELD, inventory=inventory, measures=measures)

    #: The keys whose occurrence a probe states with its type where the anchor states none: the
    #: four installations whose ``type_of_system`` the catalogue required until contract ``7df3b02``,
    #: so that a probe of one of their options describes a definite device. Any other key's
    #: occurrence is ``{}``.
    TYPED_OCCURRENCES: ClassVar[Tuple[str, ...]] = (
        "heating_system", "heat_distribution_system", "hot_water_system", "ventilation_system",
    )

    @classmethod
    def occurrence(cls, key: str) -> Dict[str, Any]:
        """Return the stage-0 occurrence a probe states for one key: its type's first value, or ``{}``.

        Example: ``occurrence("ventilation_system")`` is ``{"type_of_system": "mechanical_extract"}``,
        ``occurrence("battery_system")`` is ``{}`` (:attr:`TYPED_OCCURRENCES`).
        """
        if key not in cls.TYPED_OCCURRENCES:
            return {}
        spec = CatalogueTable.option(key, "type_of_system")
        assert spec is not None, f"{key} has no type_of_system"
        return {spec.name: cls.first_value(key, spec)}

    @classmethod
    def _field_probes(cls) -> List[Probe]:
        """Return one probe per request value worth varying, with its prelude set first."""
        probes: List[Probe] = []
        for path, values in cls.varied_fields().items():
            for value in values:
                probes.append(cls._field_probe(cls.prelude(path, value), path, value))
        return probes

    @classmethod
    def _field_probe(cls, prelude: Probe, path: str, value: Any) -> Probe:
        """Return the probe that sets one request leaf to one value on top of its prelude.

        Raises:
            ValueError: When the path lies in no block a field probe can write.
        """
        inventory = dict(prelude.inventory)
        applicant: Dict[str, Any] = {}
        measures = copy.deepcopy([dict(entry) for entry in prelude.measures]) if prelude.measures else None
        block, _, rest = path.partition(".")
        if block == InventoryPaths.ROOT:
            inventory[rest] = value
        elif block == InventoryPaths.APPLICANT:
            applicant[rest] = value
        elif path.startswith("package.measures[id=") and measures is not None:
            measure_id = path[len("package.measures[id="):].split("]")[0]
            _write(next(entry for entry in measures if entry["id"] == measure_id), path.split("].", 1)[1], value)
        else:
            raise ValueError(f"a field probe cannot write {path}")
        return Probe(
            name=f"field:{rest if block == InventoryPaths.ROOT else path}={cls.label(value)}",
            kind=ProbeKind.FIELD,
            inventory=inventory,
            measures=measures,
            subject=path,
            value=value,
            applicant=applicant,
        )

    @classmethod
    def package(cls, measure_id: str) -> Dict[str, Any]:
        """Return the smallest package entry that carries one measure.

        Args:
            measure_id: A catalogue id.

        Returns:
            ``{"id": ..., "options": {...}}`` with every required option (:meth:`CatalogueTable.required`)
            filled with its first accepted value, or its :attr:`BASE_VALUES` entry.
        """
        required = set(CatalogueTable.required(measure_id))
        options: Dict[str, Any] = {}
        for option in CatalogueTable.options_of(measure_id):
            if option.name in required:
                options[option.name] = cls.first_value(measure_id, option)
        return {"id": measure_id, "options": options}

    @classmethod
    def first_value(cls, measure_id: str, option: OptionSpec) -> Any:
        """Return the value a probe sends for one required option when it varies nothing."""
        if option.value_type is ValueType.MATERIAL:
            return cls.material_for(measure_id)
        if f"{measure_id}.{option.name}" in cls.BASE_VALUES:
            return cls.BASE_VALUES[f"{measure_id}.{option.name}"]
        if option.values:
            return option.values[0]
        if option.value_type is ValueType.BOOLEAN:
            return True
        if option.value_type is ValueType.ARRAY:
            return [cls.record(measure_id, option)]
        return cls.option_points(measure_id, option.name, stage_zero=False)[0]

    @classmethod
    def record(cls, measure_id: str, option: OptionSpec) -> Dict[str, Any]:
        """Return one record of an array option: every field it declares at its first value or low point.

        A face record names a face the anchor's roof lists (:meth:`anchor_face`), since a record naming
        a face the roof does not list is refused (:class:`FaceRecords`): its azimuth and tilt are that
        face's. Example: ``record("photovoltaic_system", faces)`` names the mockup's south face, azimuth
        180 and tilt 30, and states every other field at its low point.
        """
        named = cls.anchor_face() if measure_id in Bounds.FACE_MEASURES and option.name == "faces" else {}
        return {
            field_spec.name: (
                named[field_spec.name] if field_spec.name in named else
                field_spec.values[0] if field_spec.values else
                True if field_spec.value_type is ValueType.BOOLEAN else
                cls.option_points(measure_id, f"{option.name}.{field_spec.name}", stage_zero=False)[0]
            )
            for field_spec in option.fields or ()
        }

    @classmethod
    def anchor_face(cls) -> Dict[str, Any]:
        """Return the azimuth and tilt of the first face the anchor's roof lists, which every face-record probe names.

        Raises:
            ValueError: If the vendored mockup lists no roof face, so that no face record could be probed.
        """
        faces = FaceRecords.roof_faces(cls.anchor()[InventoryPaths.ROOT])
        if not faces or FaceRecords.face_of(faces[0]) is None:
            raise ValueError(
                f"{ContractFiles.REQUEST_MOCKUP_FILENAME} lists no roof face with an azimuth and a tilt, and a face record "
                "the capability probes send has to name a face the roof lists"
            )
        return {name: faces[0][name] for name in FaceRecords.ORIENTATION}

    @classmethod
    def option_points(cls, measure_id: str, name: str, stage_zero: bool) -> Tuple[Any, Any]:
        """Return the low and high value one numeric option (or record field, ``option.field``) is probed at.

        Both ends of HiSim's bound (:meth:`Bounds.of_item`), a step inside an exclusive one, or the
        points of :attr:`OPEN_END_POINTS` where the bound leaves an end open.
        """
        item = f"{measure_id}.{name}"
        option = CatalogueTable.option(measure_id, name.split(".")[0])
        spec = option
        if option is not None and "." in name:
            spec = next((field_spec for field_spec in option.fields or () if field_spec.name == name.split(".")[1]), None)
        integer = spec is not None and spec.value_type is ValueType.INTEGER
        key = f"{item}.stage_zero" if stage_zero and f"{item}.stage_zero" in cls.OPEN_END_POINTS else item
        return cls.bound_points(key, Bounds.of_item(item, stage_zero), integer)

    @classmethod
    def option_values(cls, measure_id: str, option: OptionSpec, stage_zero: bool) -> Tuple[Any, ...]:
        """Return the values one option is probed with: its list, its two points, both booleans, a material, a record.

        A ``material`` option is probed with one material: the second real row
        :meth:`MaterialRows.alternative` finds for the measure, so the probe changes the material its
        base carries. Where the file offers no second row (``internal_thermal_plaster_insulation`` has
        one, the lime-cork plaster) it is probed with none: a measure requiring its material already
        sends that one row in ``measure:<id>``, whose change adds the material, and a probe sending the
        same row again would be that request a second time. A measure not requiring it, and the
        building's occurrence (*stage_zero*), which requires nothing, are probed with the row, which
        their base leaves out. An ``ARRAY`` option is probed with one record of every field
        (:meth:`record`), except in a plan where the measure requires it (``photovoltaic_system.faces``
        since contract ``a2dc2f4``): ``measure:<id>`` already sends that record, and the probe would be
        the same request again.
        """
        if option.value_type is ValueType.MATERIAL:
            base = cls.material_for(measure_id)
            alternative = MaterialRows.alternative(measure_id, base)
            if alternative is None and not stage_zero and option.name in CatalogueTable.required(measure_id):
                return ()
            return (alternative or base,)
        if option.value_type is ValueType.ARRAY:
            sent_by_the_measure_probe = not stage_zero and option.name in CatalogueTable.required(measure_id)
            return () if sent_by_the_measure_probe else ([cls.record(measure_id, option)],)
        if option.values:
            return tuple(option.values)
        if option.value_type is ValueType.BOOLEAN:
            return (True, False)
        return cls.option_points(measure_id, option.name, stage_zero)


class CapabilitySchema:
    """The vendored ``measure-capabilities.openapi.yaml``, with the changes HiSim's document needs before the shared schema has them.

    The document is checked against the vendored schema (0.7.0, renovisorissues ``558e1bb``) with
    these keys changed, every other key standing as vendored and the vendored file itself not edited.
    Until HiSim's own interface specs move into its interface bundle (bead
    hisim-renovisor-translator-epc.31, owner decision 2026-12-05), whose schema carries all of them:

    * ``ConditionTerm.path``: a condition's term is a request path, and the shared pattern still
      spells the v1 request's (``house.…``, ``location.…``, ``measures[id=…]``). A v2 request's paths
      are ``home_inventory.…`` and ``package.measures[id=…]`` (calculation-request.md §9, change 2),
      so the pattern is :attr:`TERM_PATTERN` (bead hisim-capability-term-paths-5d1a).
    * ``ProblemCode``: the shared pattern admits letters and underscores only, and one of HiSim's
      codes carries digits, ``heating.scop.w55_above_w35``; :attr:`PROBLEM_CODE_PATTERN` admits them.
    * ``ImplementedOption.conditions`` and ``ConditionTerm`` (:attr:`SIBLING_OPTION_TERM`, appended to
      their descriptions): a condition on a measure option may name a sibling option of the same
      package entry, which is how a planned generator's rating options are announced per generator
      (:meth:`ProbeSet.rating_pairs`). The pattern already admits such a path; the vendored
      text does not spell it out.
    """

    #: The pattern of a v2 term's path: an inventory leaf, or an option of a package entry.
    TERM_PATTERN: ClassVar[str] = (
        r"^(home_inventory(\.[a-z0-9_]+)+|package\.measures\[id=[a-z0-9_]+\]\.options\.[a-z0-9_]+)$"
    )

    #: The pattern of a ``problem_code``: dotted words of lower-case letters, digits and underscores.
    PROBLEM_CODE_PATTERN: ClassVar[str] = r"^[a-z0-9_]+(\.[a-z0-9_]+)+$"

    #: The sentence appended to the descriptions of an option's ``conditions`` and of a term.
    SIBLING_OPTION_TERM: ClassVar[str] = (
        "A condition on a measure option may name another option of the same package entry, a sibling: "
        "`package.measures[id=heating_system].options.type_of_system` on `power_in_watt`. It holds when that "
        "entry states the sibling with one of the values in `in`, and names only a sibling the probes varied "
        "from the value the option's unconditional status was probed with (HiSim's copy of this schema)."
    )

    @classmethod
    def loaded(cls) -> Dict[str, Any]:
        """Return the vendored schema with HiSim's changes.

        They are :attr:`TERM_PATTERN`, :attr:`PROBLEM_CODE_PATTERN`, and :attr:`SIBLING_OPTION_TERM`
        appended to the descriptions of an option's ``conditions`` and of ``ConditionTerm``.
        """
        schema = copy.deepcopy(ContractFiles.capabilities_schema())
        schemas = schema["components"]["schemas"]
        schemas["ConditionTerm"]["properties"]["path"]["pattern"] = cls.TERM_PATTERN
        schemas["ProblemCode"]["pattern"] = cls.PROBLEM_CODE_PATTERN
        for described in (schemas["ImplementedOption"]["properties"]["conditions"], schemas["ConditionTerm"]):
            described["description"] = f"{str(described.get('description', '')).rstrip()}\n\n{cls.SIBLING_OPTION_TERM}"
        return schema


@dataclass
class ProbeResult:
    """What one probe produced, reduced to what the document and T-NIY need.

    Args:
        probe: The probe itself.
        refused: The problem codes the request validation produced, if any. A refused probe is
            not a failure: ``ES`` has no TABULA typology and a house's ``micro_chp`` cannot be
            simulated, and the document lists such a value ``unsupported`` (measure-capabilities 0.6.0).
        refusals: Every problem of a refused probe as ``(path, code, message)``, which gives an
            ``unsupported`` entry its ``problem_code`` and its note.
        fields: Per request path, what the mapping report said about it.
        measures: Per measure id, its status and the status of each of its options.
        hits: The keys of the whitelist entries this probe matched.
    """

    probe: Probe
    refused: Tuple[str, ...] = ()
    refusals: Tuple[Tuple[str, str, str], ...] = ()
    fields: Dict[str, Tuple[ReportStatus, Optional[str]]] = field(default_factory=dict)
    measures: Dict[str, Tuple[ReportStatus, Optional[str], Dict[str, Tuple[ReportStatus, Optional[str]]]]] = (
        field(default_factory=dict)
    )
    hits: Tuple[str, ...] = ()
    targets: Dict[str, Tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def of_problems(cls, probe: Probe, problems: Sequence[Problem]) -> "ProbeResult":
        """Return the result of a probe the request validation refused, with every problem it named.

        The one place a refusal is reduced, so the capability run and the path-verification harness
        (:mod:`hisim.renovisor.verify`) list the same values ``unsupported``.

        Args:
            probe: The refused probe.
            problems: The problems of its :class:`~hisim.renovisor.request.RequestError`.

        Returns:
            The result, ``refused`` the problems' codes and ``refusals`` each as ``(path, code, message)``.
        """
        return cls(
            probe=probe,
            refused=tuple(problem.code.value for problem in problems),
            refusals=tuple((problem.path, problem.code.value, problem.message) for problem in problems),
        )

    @classmethod
    def of_report(cls, probe: Probe, report: Mapping[str, Any], hits: Tuple[str, ...]) -> "ProbeResult":
        """Reduce one translated probe's mapping report to what the document aggregates.

        The one place the reduction is written, so the capability run and the path-verification
        harness (:mod:`hisim.renovisor.verify`), which translates the same probes and keeps the
        whole report, aggregate the same statuses.

        Args:
            probe: The probe that was translated.
            report: Its ``mapping_report.json``, as :meth:`MappingReport.to_json` returns it.
            hits: The whitelist entries the translation matched.

        Returns:
            The probe's result, with its field, measure and target statuses.
        """
        fields = {
            row["path"]: (ReportStatus(row["status"]), row.get("note"))
            for row in report["fields"]
        }
        measures: Dict[str, Any] = {}
        targets: Dict[str, Tuple[str, ...]] = {}
        for row in report["measures"]:
            options = {
                option["name"]: (ReportStatus(option["status"]), option.get("note"))
                for option in row["options"]
            }
            measures[row["id"]] = (ReportStatus(row["status"]), row.get("note"), options)
            targets[row["id"]] = tuple(row["targets"])
        return cls(probe=probe, fields=fields, measures=measures, hits=hits, targets=targets)


class ProbeRunner:
    """Runs the probe set through ``validate`` + ``apply`` + ``translate`` and collects the answers.

    No simulation, no output directory, nothing written: the whole point of ``translate`` being
    pure is that this takes a second rather than a week.

    Args:
        base_files_directory: Where the recorded twins live.
        whitelist: The list every probe is run against; one instance, with its hit record
            cleared between probes.
    """

    #: Where the recorded base files live, relative to the repository root.
    DEFAULT_BASE_FILES: ClassVar[Path] = Path(__file__).resolve().parents[2] / "energy_systems"

    def __init__(
        self, base_files_directory: Optional[Path] = None, whitelist: Optional[Whitelist] = None
    ) -> None:
        """Store the directory and the list; nothing runs until :meth:`run`."""
        self._directory = base_files_directory or self.DEFAULT_BASE_FILES
        self._whitelist = whitelist if whitelist is not None else Whitelist.load()
        self._translator = Translator(self._directory, self._whitelist)

    @property
    def whitelist(self) -> Whitelist:
        """Return the list the probes were run against, for the T-NIY assertions."""
        return self._whitelist

    def run(self, probes: Optional[Sequence[Probe]] = None) -> Tuple[ProbeResult, ...]:
        """Run every probe and return what each of them produced.

        Args:
            probes: The probe set; the committed one when omitted.

        Returns:
            One :class:`ProbeResult` per probe, in probe order.

        Raises:
            TranslatorError: When a probe hits an item that is neither mapped nor listed. That
                is the whole point of the exercise: the build fails before an image ships.
        """
        anchor = ProbeSet.anchor()
        return tuple(self._one(probe, anchor) for probe in (probes if probes is not None else ProbeSet.build()))

    def translate(self, document: Mapping[str, Any]) -> TranslatedSystem:
        """Run ``validate`` + ``apply`` + ``translate`` on one request, with a fresh hit record.

        The one pipeline both the capability run and the path-verification harness
        (:class:`hisim.renovisor.verify.runner.ArtefactCache`) translate a probe with;
        :attr:`whitelist` ``.hits()`` afterwards is what this translation matched.

        Args:
            document: The request body.

        Returns:
            The translated system: file, mapping report, edits and economic context.

        Raises:
            RequestError: When the validation refuses the request.
            TranslatorError: When the translation hits an item that is neither mapped nor listed.
        """
        self._whitelist.forget_hits()
        request = Request.parse(document)
        applied = apply(request, request.measures, self._whitelist)
        return self._translator.translate(request, applied)

    def _one(self, probe: Probe, anchor: Mapping[str, Any]) -> ProbeResult:
        """Run one probe, turning a refusal into a result rather than into an exception."""
        try:
            translated = self.translate(probe.document(anchor))
        except RequestError as error:
            return ProbeResult.of_problems(probe, error.problems)
        return ProbeResult.of_report(probe, translated.report.to_json(), self._whitelist.hits())


class Refusals:
    """What the document says about what the request validation refuses (measure-capabilities 0.6.0).

    A value the schema or the catalogue admits and the validation refuses in every request is listed
    with the status ``unsupported``, the ``problem_code`` its refusal carries in ``problems.json`` and
    the refusal's own sentence as ``note``, ``substitution`` false. A value refused only beside some
    other leaf's value is an accepted value, whose dependency ``problems.json`` states (owner
    decision 2026-12-05): :meth:`assert_unconditional` stops the build on one, so that it is probed
    where it is accepted (:attr:`ProbeSet.VALUE_PRELUDE`). A field no accepted probe reached at all
    is an occurrence key whose ``none`` and null are both refused, the heat generator: :meth:`field`
    lists it ``used`` with the two values ``unsupported``, and :meth:`assert_announced` stops the build
    on any other refused value the document does not list. Today: ``ES`` under the country
    (``location.country.unsupported``), a house's ``micro_chp`` and ``warm_air_heating``, the two
    ``none`` states HiSim has no model for (``inventory.state.unsupported``), a heat generator nobody
    stated (``required.missing``) and a planned ``micro_chp``.
    """

    #: The status word of a refused entry.
    UNSUPPORTED: ClassVar[str] = "unsupported"

    @classmethod
    def at(cls, result: "ProbeResult", path: str, exact: bool = False) -> Optional[Tuple[str, str]]:
        """Return the ``(code, message)`` of a refused probe's problem at one path, or ``None``.

        Args:
            result: The probe's result.
            path: The path the problem must sit at: the whole path, or with *exact* false its end
                (``.options.type_of_system`` for an option, whatever the package position).
            exact: Whether the problem's path must equal *path* rather than end with it.

        Returns:
            The code and the message of the first such problem.
        """
        for problem_path, code, message in result.refusals:
            if problem_path == path or (not exact and problem_path.endswith(path)):
                return code, message
        return None

    @classmethod
    def own(cls, result: "ProbeResult") -> Optional[Tuple[str, str]]:
        """Return the ``(code, message)`` of a field or option probe refused at the leaf it varies, or ``None``.

        Example: ``field:location.country_code=ES`` is refused at ``home_inventory.location.country_code``
        with ``location.country.unsupported``; an option probe is refused at
        ``package.measures[0].options.<name>``, matched by its end. A probe of another kind, of a
        package cost leaf, or refused only elsewhere returns ``None``.
        """
        probe = result.probe
        if not result.refused or not probe.subject:
            return None
        if probe.kind is ProbeKind.FIELD and not probe.subject.startswith(Aggregation.PACKAGE_PREFIX):
            return cls.at(result, probe.subject, exact=True)
        if probe.kind is ProbeKind.OPTION:
            return cls.at(result, f".options.{probe.subject.partition('.')[2]}")
        return None

    @classmethod
    def assert_unconditional(cls, results: Sequence["ProbeResult"]) -> None:
        """Stop the build when a value the document would list ``unsupported`` is accepted beside another leaf's value.

        ``unsupported`` says the validation refuses a value in every request (owner decision
        2026-12-05), and the probes see a value beside the anchor only. So every value probe refused
        at its own leaf (:meth:`own`) is validated again beside each accepted field probe of another
        enumerated leaf -- the anchor with one other value changed, every value of every enumerated
        leaf in turn -- through the request validation alone, no translation. Where one combination
        is not refused at the value's leaf, the refusal depends on that other leaf, and the build
        fails naming both. Example: ``MFH`` is refused on the Irish anchor (``tabula.unresolvable``)
        and accepted on a Dutch house, so its probe states ``NL`` first (:attr:`ProbeSet.VALUE_PRELUDE`).
        A dependency on two other leaves at once is beyond this check.

        Args:
            results: Every probe's result.

        Raises:
            ValueError: Naming the value and the change beside which it is accepted.
        """
        shapes = ProbeSet.field_shapes()
        contexts = [
            result.probe
            for result in results
            if result.probe.kind is ProbeKind.FIELD and not result.refused and shapes.get(str(result.probe.subject)) is FieldShape.ENUMERATED
        ]
        anchor = ProbeSet.anchor()
        for result in results:
            if cls.own(result) is None:
                continue
            refused = result.probe
            subject = str(refused.subject)
            for context in contexts:
                other = str(context.subject)
                if other == subject or other.startswith(f"{subject}.") or subject.startswith(f"{other}."):
                    continue
                combined = dataclasses.replace(
                    refused,
                    inventory={**context.inventory, **refused.inventory},
                    applicant={**context.applicant, **refused.applicant},
                )
                try:
                    Request.parse(combined.document(anchor))
                except RequestError as error:
                    if cls.own(ProbeResult.of_problems(combined, error.problems)) is not None:
                        continue
                raise ValueError(
                    f"{refused.name} is refused beside the anchor but accepted beside {context.name}, so it is no "
                    "unsupported value; state that change for it in ProbeSet.VALUE_PRELUDE"
                )

    @classmethod
    def assert_announced(cls, results: Sequence["ProbeResult"], body: Mapping[str, Any]) -> None:
        """Stop the build when a value the validation refuses at its own leaf is not listed ``unsupported`` in the document.

        Every value probe refused at its own leaf (:meth:`own`) has to reach its field's or option's
        ``values`` as ``unsupported``. One that does not is a refused probe point of a numeric or
        free-text field, which lists no values, or a field none of whose probes is accepted (see
        :meth:`field`); either way the document would be silent about a refusal. The aggregation
        itself stays lenient, because the path verifier aggregates subsets of the probes.

        Args:
            results: Every probe's result.
            body: The assembled document.

        Raises:
            ValueError: Naming the first such probe.
        """
        listed: Set[Tuple[str, Any]] = set()
        for entry in body["fields"]:
            listed.update((str(entry["path"]), value_key(item["value"])) for item in entry.get("values", []) if item["status"] == cls.UNSUPPORTED)
        for measure in body["measures"]:
            for option in measure["options"]:
                listed.update(
                    (f"{measure['measure_id']}.{option['name']}", value_key(item["value"]))
                    for item in option.get("values", [])
                    if item["status"] == cls.UNSUPPORTED
                )
        for result in results:
            refusal = cls.own(result)
            if refusal is not None and (str(result.probe.subject), value_key(result.probe.value)) not in listed:
                raise ValueError(
                    f"{result.probe.name} is refused ({refusal[0]}) and the document does not list its value unsupported: "
                    "a numeric or free-text probe point has to lie inside what the validation accepts, and a field needs "
                    "one accepted probe"
                )

    @classmethod
    def value(cls, value: Any, code: str, message: str) -> Dict[str, Any]:
        """Return the ``values`` entry of one refused value."""
        return {"value": value, "status": cls.UNSUPPORTED, "problem_code": code, "substitution": False, "note": message}

    @classmethod
    def field(cls, path: str, refusals: Mapping[Any, Tuple[str, str]]) -> Optional[Dict[str, Any]]:
        """Return the entry of a field no accepted probe reached, when it is an occurrence key that takes an occurrence object only.

        Example: the heat generator, ``home_inventory.already_performed_measures.heating_system``, is
        refused as ``none`` (``inventory.state.unsupported``) and as null (``required.missing``); it is
        read as its occurrence object, whose options have entries of their own, so the key is listed
        ``used`` with :attr:`OCCURRENCE_ONLY_NOTE` and its two refused values ``unsupported``.

        Args:
            path: The field's path.
            refusals: Per value key, the ``(code, message)`` of its probe's refusal.

        Returns:
            The ``ImplementedField`` entry; ``None`` for any other field, which no probe says anything
            about. The aggregation leaves such a field out, as the path verifier's subsets do on
            purpose, and a document build stops on it (:meth:`assert_announced`).
        """
        item = InventoryPaths.measure_item(path)
        if item is None or "." in item:
            return None
        return {
            "path": path,
            "status": ReportStatus.USED.value,
            "substitution": False,
            "values": [cls.value(value, *refusal) for value, refusal in refusals.items()],
            "note": cls.OCCURRENCE_ONLY_NOTE,
        }

    #: The note of an occurrence key that takes an occurrence object only.
    OCCURRENCE_ONLY_NOTE: ClassVar[str] = "the building states this as an occurrence object; none and null are refused"


@dataclass(frozen=True)
class Observation:
    """What one probe said about one item: the status it reported and the note beside it.

    The document aggregates many probes into one entry, and the two halves of an entry -- its
    status and its note -- have to come from the same probe, or the entry announces one thing
    and explains another. Keeping the pair together in one object, rather than in two parallel
    lists indexed by nothing, is what makes that impossible to get wrong.

    Args:
        status: The status the probe's mapping report carried for the item.
        note: The sentence it carried beside the status, or ``None`` when it carried none.
    """

    status: ReportStatus
    note: Optional[str] = None


class NoteAggregation:
    """How several probes' observations of one item become one status and one note.

    The status is the worst status any probe observed, which is what makes the document a
    promise rather than an average: a run can never report an item worse than the document
    announces. The note then has to be the note of the probe that produced *that* status. Taking
    the first note anybody wrote down instead is how ``house.solar_thermal_system.supplies`` came
    to be published as ``not_implemented_yet`` while explaining itself with the sentence of the
    value that works (step 8 addendum A)::

        status = NoteAggregation.status_of(observations)
        note = NoteAggregation.note_of(observations, status)

    Where several probes tie at the worst status with different sentences, all of them are
    carried, joined by :attr:`SEPARATOR` in probe order: each is true of a different request, and
    picking one of them would hide the other. Two probes that tie with the same sentence carry it
    once.
    """

    #: What joins two sentences that tie at the worst status.
    SEPARATOR: ClassVar[str] = " | "

    @classmethod
    def status_of(cls, observations: Sequence[Observation]) -> ReportStatus:
        """Return the worst status any of *observations* carried.

        Args:
            observations: What the probes said; at least one.

        Returns:
            The worst of the observed statuses, per
            :meth:`hisim.renovisor.vocabulary.ReportStatus.worst_of`.

        Raises:
            ValueError: When *observations* is empty, because there is no neutral status.
        """
        return ReportStatus.worst_of(*(observation.status for observation in observations))

    @classmethod
    def note_of(cls, observations: Sequence[Observation], status: ReportStatus) -> Optional[str]:
        """Return the sentence an entry of *status* carries, out of the same observations.

        Args:
            observations: What the probes said, in probe order.
            status: The status the entry is published with, normally :meth:`status_of` of the
                same observations.

        Returns:
            The note of the observations that carry *status*, de-duplicated and joined by
            :attr:`SEPARATOR` in probe order, or ``None`` when none of them carried one.
        """
        notes: List[str] = []
        for observation in observations:
            if observation.status is not status or not observation.note:
                continue
            if observation.note not in notes:
                notes.append(observation.note)
        return cls.SEPARATOR.join(notes) if notes else None


class ConditionLevel(str, Enum):
    """Which vocabulary a condition's status is spelled in: the level of the entry it sits on.

    ``measure-capabilities.openapi.yaml`` 0.5.0 declares three condition shapes that differ only in
    their status enum: ``MeasureCondition`` (``supported | approximated | not_implemented_yet``),
    ``OptionCondition`` on an option or an inventory field (the report's four words) and
    ``ValueCondition`` on an enumerated value (``used | approximated | not_implemented_yet``). The
    unconditional status of each level is spelled the same way, so a condition is compared with
    it in the published word.
    """

    MEASURE = "measure"
    OPTION = "option"
    VALUE = "value"

    def word(self, status: ReportStatus) -> str:
        """Return the published word for a mapping-report status at this level."""
        if self is ConditionLevel.MEASURE:
            return MeasureStatus.of(status).value
        if self is ConditionLevel.VALUE and status is ReportStatus.DEFAULTED:
            return ReportStatus.APPROXIMATED.value
        return status.value


class Conditions:
    """The ``conditions`` of the capability document: what a combination probe reports differently.

    measure-capabilities 0.5.0 (renovisorissues !22, owner decision of 2026-09-26) lets a measure,
    an option, an inventory field or an enumerated value carry ``conditions``: ``{when, status,
    note}`` entries, each saying that a request which *also* states every term of ``when`` gets
    ``status`` instead of the unconditional one. The entries come from the probe set's ``PAIR``
    probes (:attr:`ProbeSet.PAIRS`), which change two things at once:

    * A leaf the pair states -- an inventory leaf it sets, a measure of its package or an option of
      one -- whose line in the pair's mapping report carries a status other than the leaf's
      unconditional one, or the same status with a note of its own, gets one entry. A leaf the pair removes is left alone, since absence
      cannot be a term, and so is a leaf the document has no entry for.
    * ``when`` is every *other* leaf the pair states (:meth:`changes`), each as ``{path, in:
      [value]}`` in the mapping report's spelling; a key the pair only sets so that another change
      is legal (:attr:`Probe.setup`) is none. For a measure the other leaves are those outside its own
      package entry: its dependence on its own options is announced on them. For one of its options
      they are also the sibling options the pair states with another value than the option was
      probed with (:meth:`option_changes`): a planned ``power_in_watt`` beside a ``type_of_system``
      other than the boiler it was probed on. A term the shared schema cannot
      spell -- a removal, an ``applicant`` answer, a cost block -- stops the build by name
      (:meth:`terms`), because a condition that announced less than the probe changed would be a
      promise about a combination no probe tried.
    * ``note`` is the pair's own sentence for the line, or, where the line carries none (a leaf
      that is simply ``used`` in the combination), a sentence naming the terms.

    A pair of :attr:`ProbeSet.WORST_CASE_PAIRS` is not a condition: it counts towards the value it
    names, by owner decision (a construction-year range is not a term the schema can state).
    :meth:`holds` evaluates a ``when`` against a request, as the frontend and the path verifier do.

    Three refusals depend on two values together and are not announced: a term states one value, and
    neither a field's bound nor a refused pair can say "below the other leaf's value". A W55 SCOP
    above the W35 SCOP beside it (``heating.scop.w55_above_w35``) and a W55 rated output above the
    W35 output (``heating.power.w55_above_w35``), each on the building's generator and on a planned
    one, are refused whatever the two numbers are, and a room set point not below the design return of the emitters
    (``heating.set_point.not_below_emitter_return``) is refused at 28 °C beside floor heating and
    low-temperature radiators, while 27 °C passes. Such a request comes back with the problem in
    ``problems.json``; announcing them is bead hisim-capability-relational-rules-9ba5. A fourth
    unannounced case depends on a value and an absence: the emitter measure in a house that already
    heats directly with electricity is refused (``heat_distribution.no_water_circuit``) both when
    the package installs another generator without a water circuit and when the package holds no
    ``heating_system`` measure. Only the planned generators are announced (:attr:`ProbeSet.PAIRS`);
    a term cannot state the absence of a ``heating_system`` measure, and a condition on the
    building's generator alone would announce the heat pump that brings the house its first water
    circuit as refused.
    """

    #: The prefix of a term that names an option of a package entry.
    MEASURE_PREFIX: ClassVar[str] = "package.measures[id="

    @classmethod
    def term_pattern(cls) -> "re.Pattern[str]":
        """Return the pattern a term's ``path`` is held to by :meth:`terms`: HiSim's :attr:`CapabilitySchema.TERM_PATTERN`.

        It is read from :meth:`CapabilitySchema.loaded`, the vendored schema with HiSim's changes,
        not the shared schema's own pattern, which still spells v1 paths.
        """
        schema = CapabilitySchema.loaded()
        return re.compile(str(schema["components"]["schemas"]["ConditionTerm"]["properties"]["path"]["pattern"]))

    @classmethod
    def changes(cls, probe: Probe) -> Dict[str, Any]:
        """Return every request leaf a probe states on top of the anchor, by the path a term spells.

        A block is flattened into its leaves (``house.solar_thermal_system.supplies``); an option's
        value is one leaf even when it is an object (a material); a removal is ``None``; a package
        entry's cost block is one leaf, ``measures[id=<id>].cost``. A key of the probe's
        :attr:`Probe.setup` is no change a condition names, and is left out.
        """
        leaves: Dict[str, Any] = {}
        for prefix, patch in ((InventoryPaths.ROOT, probe.inventory), (InventoryPaths.APPLICANT, probe.applicant)):
            for path, value in patch.items():
                if prefix == InventoryPaths.ROOT and path in probe.setup:
                    continue
                cls._flatten(f"{prefix}.{path}", None if value == Probe.NULL else value, leaves)
        for entry in probe.measures or []:
            for name, value in (entry.get("options") or {}).items():
                leaves[f"{cls.MEASURE_PREFIX}{entry['id']}].options.{name}"] = value
            if "cost" in entry:
                leaves[f"{cls.MEASURE_PREFIX}{entry['id']}].cost"] = entry["cost"]
        return leaves

    @classmethod
    def _flatten(cls, path: str, value: Any, leaves: Dict[str, Any]) -> None:
        """Write *value* into *leaves* under *path*, one entry per leaf of a block."""
        if isinstance(value, Mapping) and value:
            for key, child in value.items():
                cls._flatten(f"{path}.{key}", child, leaves)
        else:
            leaves[path] = value

    @classmethod
    def terms(cls, changes: Mapping[str, Any], own: str, probe: str) -> List[Dict[str, Any]]:
        """Return the ``when`` of a condition: every leaf of *changes* outside *own*.

        Args:
            changes: What the pair states (:meth:`changes`), for an option as :meth:`option_changes` gives them.
            own: The leaf the condition sits on, or ``package.measures[id=<id>`` for a measure, whose
                whole package entry is then excluded.
            probe: The pair's name, for the error.

        Raises:
            ValueError: When a term is a removal or a path the shared schema's pattern refuses, or
                when nothing is left, since ``when`` has at least one term.
        """
        pattern = cls.term_pattern()
        terms: List[Dict[str, Any]] = []
        for path, value in changes.items():
            if path == own or path.startswith(f"{own}.") or path.startswith(f"{own}]"):
                continue
            if value is None or not pattern.match(path):
                raise ValueError(
                    f"{probe}: a condition on {own} would need the term {path}={value!r}, which "
                    "measure-capabilities cannot state (no absence, no applicant or cost term)"
                )
            terms.append({"path": path, "in": [value]})
        if not terms:
            raise ValueError(f"{probe}: a condition on {own} has no other change to be conditional on")
        return terms

    @classmethod
    def option_changes(cls, changes: Mapping[str, Any], measure_id: str, name: str) -> Dict[str, Any]:
        """Return a pair's changes as a condition on one option of a package entry sees them.

        The option's unconditional status comes from its probes on :meth:`ProbeSet.option_base`, so
        a sibling option the pair states with that base's value changes nothing and is no term, while
        one it states with another value is: a planned ``power_in_watt`` probed beside a condensing gas
        boiler is conditional on another ``type_of_system``. The option itself and the
        entry's other leaves (its cost block) are left out; every leaf outside the entry stays.

        Example: ``{...options.type_of_system: "district_heating", ...options.power_in_watt: 8000}`` on
        ``power_in_watt`` keeps only the ``type_of_system`` leaf.
        """
        entry = f"{cls.MEASURE_PREFIX}{measure_id}]"
        prefix = f"{entry}.options."
        base = ProbeSet.option_base(measure_id, name)["options"]
        kept: Dict[str, Any] = {}
        for path, value in changes.items():
            if path.startswith(f"{entry}."):
                sibling = path[len(prefix):] if path.startswith(prefix) else None
                if sibling is None or sibling == name or (sibling in base and base[sibling] == value):
                    continue
            kept[path] = value
        return kept

    @staticmethod
    def describe(terms: Sequence[Mapping[str, Any]]) -> str:
        """Return the terms as one phrase, ``path = value and ...``."""
        return " and ".join(
            f"{term['path']} = {' or '.join(json.dumps(value) for value in term['in'])}" for term in terms
        )

    @classmethod
    def add(
        cls,
        target: Dict[str, Any],
        level: ConditionLevel,
        observed: Tuple[ReportStatus, Optional[str]],
        when: Any,
    ) -> None:
        """Give *target* a condition when a pair's observation differs from its unconditional status or note.

        A pair whose line carries the entry's status but a note of its own gets a condition too: the
        note is what the document publishes, and the unconditional one is not true of the
        combination. For example, a stated flow temperature is ``not_implemented_yet`` on every
        generator, but on a heat pump for another reason than on a boiler. A note that is one of the
        sentences the entry already carries, joined by :attr:`NoteAggregation.SEPARATOR` because
        several probes tie at its status, is the entry's own: a material's declared conductivity and
        its row's are both published on the ``material`` option, so a pair observing either adds nothing.

        Args:
            target: The document entry: a measure, an option, a field or a value.
            level: Which vocabulary the entry speaks.
            observed: The status and note the pair's mapping report carries for the leaf.
            when: A callable returning the terms, called only when a condition is written, so a
                pair whose leaves all agree with the document needs no expressible terms.
        """
        status, note = observed
        word = level.word(status)
        published = str(target.get("note") or "").split(NoteAggregation.SEPARATOR)
        if word == target["status"] and (note is None or note in published):
            return
        terms = when()
        condition = {
            "when": terms,
            "status": word,
            "note": note or f"{word} when the request also states {cls.describe(terms)}",
        }
        existing = target.setdefault("conditions", [])
        if condition not in existing:
            existing.append(condition)

    @classmethod
    def attach(
        cls, measures: Sequence[Dict[str, Any]], fields: Sequence[Dict[str, Any]], results: Sequence["ProbeResult"]
    ) -> None:
        """Write the ``conditions`` every pair probe gives into the aggregated entries.

        Args:
            measures: The ``measures`` array, changed in place.
            fields: The ``fields`` array, changed in place.
            results: Every probe's result; the pairs among them are read.
        """
        by_measure = {str(entry["measure_id"]): entry for entry in measures}
        by_path = {str(entry["path"]): entry for entry in fields}
        for result in results:
            probe = result.probe
            if probe.kind is not ProbeKind.PAIR or probe.name in ProbeSet.WORST_CASE_PAIRS:
                continue
            if result.refused:
                cls._refused_pair(result, by_measure, by_path)
                continue
            changes = cls.changes(probe)
            for path, value in changes.items():
                if value is None or path not in result.fields or path not in by_path:
                    continue
                target, level = cls._target(by_path[path], value, ConditionLevel.OPTION)
                cls.add(target, level, result.fields[path], cls._when(changes, path, probe))
            for package in probe.measures or []:
                measure_id = str(package["id"])
                row = result.measures.get(measure_id)
                if row is None or measure_id not in by_measure:
                    continue
                entry = by_measure[measure_id]
                own = f"{cls.MEASURE_PREFIX}{measure_id}"
                # A pair that changes nothing but the entry itself says what the measure does with its own
                # options, which its options and their values announce; the measure's status is the worst of them.
                if any(not path.startswith(f"{own}]") for path in changes):
                    cls.add(entry, ConditionLevel.MEASURE, (row[0], row[1]), cls._when(changes, own, probe))
                options = {str(option["name"]): option for option in entry["options"]}
                for name, value in (package.get("options") or {}).items():
                    if name in row[2] and name in options:
                        target, level = cls._target(options[name], value, ConditionLevel.OPTION)
                        cls.add(target, level, row[2][name], cls._option_when(changes, measure_id, name, value, target is options[name], probe))

    @classmethod
    def _refused_pair(
        cls, result: "ProbeResult", by_measure: Mapping[str, Dict[str, Any]], by_path: Mapping[str, Dict[str, Any]]
    ) -> None:
        """Give every leaf a refused pair's problems name an ``unsupported`` condition (measure-capabilities 0.6.0).

        Each problem names the leaf it refuses. Where that leaf is one of the pair's own changes and has
        an entry in the document (:meth:`landings`) -- the value's entry where its field or option
        lists values (:meth:`_target`) -- the entry carries a condition whose terms are the pair's other
        changes (for an option, those :meth:`option_changes` keeps: the leaves outside its package entry
        and the sibling options stated with another value than the option was probed with), with the
        refusal's ``problem_code`` and sentence. An entry that is already ``unsupported`` takes no
        condition, as :meth:`add` writes none equal to the unconditional status. Example: a rated SCOP
        on a house heated by a gas boiler is ``heating.scop.not_a_heat_pump`` on the SCOP field, and a
        planned SCOP beside a planned gas boiler the same on the plan's option, conditional on that
        ``type_of_system``. A refusal that depends on two values
        together is not written at all (see the class docstring). A problem that lands nowhere is left
        out here, since the path verifier aggregates subsets of the probes, in which the leaf may have
        no entry; :meth:`assert_landed` stops a document build on one.
        """
        probe = result.probe
        changes = cls.changes(probe)
        for leaf, code, message, entry in cls.landings(result, by_measure, by_path):
            target, _ = cls._target(entry, changes[leaf], ConditionLevel.OPTION)
            if target["status"] == Refusals.UNSUPPORTED:
                continue
            own_changes = changes
            if leaf.startswith(cls.MEASURE_PREFIX):
                measure_id, _, rest = leaf[len(cls.MEASURE_PREFIX):].partition("]")
                own_changes = cls.option_changes(changes, measure_id, rest[len(".options."):])
            condition = {
                "when": cls.terms(own_changes, leaf, probe.name),
                "status": Refusals.UNSUPPORTED,
                "problem_code": code,
                "note": message,
            }
            existing = target.setdefault("conditions", [])
            if condition not in existing:
                existing.append(condition)

    @classmethod
    def landings(
        cls, result: "ProbeResult", by_measure: Mapping[str, Dict[str, Any]], by_path: Mapping[str, Dict[str, Any]]
    ) -> List[Tuple[str, str, str, Dict[str, Any]]]:
        """Return each problem of a refused pair that names one of the pair's changes with a document entry.

        A problem spells a package entry by position, ``package.measures[0].options.<name>``, which
        is read as the entry's id (:meth:`by_id`). Example: the pair of a W35 rating beside a gas
        boiler lands its ``heating.scop.not_a_heat_pump`` on the field
        ``home_inventory.already_performed_measures.heating_system.scop_en14825_w35``.

        Args:
            result: The refused pair's result.
            by_measure: The document's measure entries by id.
            by_path: The document's field entries by path.

        Returns:
            ``(leaf, code, message, entry)`` per landing problem, in the order ``problems.json`` lists them.
        """
        changes = cls.changes(result.probe)
        landed: List[Tuple[str, str, str, Dict[str, Any]]] = []
        for path, code, message in result.refusals:
            leaf = cls.by_id(path, result.probe)
            entry = cls._entry(leaf, by_measure, by_path) if leaf in changes else None
            if entry is not None:
                landed.append((leaf, code, message, entry))
        return landed

    @classmethod
    def assert_landed(cls, results: Sequence["ProbeResult"], body: Mapping[str, Any]) -> None:
        """Stop the build when a refused pair's problems land on none of its changes the document lists.

        Such a refused combination would be announced nowhere. It is a build check over the whole
        probe set, beside :meth:`Refusals.assert_announced`, and not part of the aggregation, which a
        subset of the probes passes through too (:class:`hisim.renovisor.verify.runner.Announcements`).

        Args:
            results: Every probe's result.
            body: The assembled document.

        Raises:
            ValueError: Naming the first such pair and where its problems sit.
        """
        by_measure = {str(entry["measure_id"]): entry for entry in body["measures"]}
        by_path = {str(entry["path"]): entry for entry in body["fields"]}
        for result in results:
            probe = result.probe
            if probe.kind is not ProbeKind.PAIR or probe.name in ProbeSet.WORST_CASE_PAIRS or not result.refused:
                continue
            if not cls.landings(result, by_measure, by_path):
                raise ValueError(
                    f"{probe.name} is refused ({', '.join(result.refused)}) at "
                    f"{', '.join(path for path, _, _ in result.refusals)}, none of them a leaf the pair changes and the "
                    "document lists, so the refused combination would be announced nowhere"
                )

    #: A package entry's position at the start of a problem's path.
    PACKAGE_POSITION: ClassVar["re.Pattern[str]"] = re.compile(r"^package\.measures\[(\d+)\]")

    @classmethod
    def by_id(cls, path: str, probe: Probe) -> str:
        """Return a problem's path with a package position spelled as the entry's id, as a term spells it.

        Example: ``package.measures[0].options.type_of_system`` of a probe whose package holds
        ``heating_system`` is ``package.measures[id=heating_system].options.type_of_system``; any other
        path is returned as it is.
        """
        match = cls.PACKAGE_POSITION.match(path)
        if match is None or not probe.measures or int(match.group(1)) >= len(probe.measures):
            return path
        return f"{cls.MEASURE_PREFIX}{probe.measures[int(match.group(1))]['id']}]{path[match.end():]}"

    @classmethod
    def _entry(
        cls, leaf: str, by_measure: Mapping[str, Dict[str, Any]], by_path: Mapping[str, Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Return the document entry of one leaf: a field by its path, a package option by its measure and name."""
        if not leaf.startswith(cls.MEASURE_PREFIX):
            return by_path.get(leaf)
        measure_id, _, rest = leaf[len(cls.MEASURE_PREFIX):].partition("]")
        name = rest[len(".options."):] if rest.startswith(".options.") else None
        measure = by_measure.get(measure_id)
        if name is None or measure is None:
            return None
        return next((option for option in measure["options"] if option["name"] == name), None)

    @staticmethod
    def _when(changes: Mapping[str, Any], own: str, probe: Probe) -> Any:
        """Return the deferred :meth:`terms` of one leaf."""
        return lambda: Conditions.terms(changes, own, probe.name)

    @classmethod
    def _option_when(cls, changes: Mapping[str, Any], measure_id: str, name: str, value: Any, on_option: bool, probe: Probe) -> Any:
        """Return the deferred terms of a condition on one option of a package entry (:meth:`option_changes`).

        A boolean option's two values carry no entries of their own, so a condition that depends on
        the value sits on the option; its terms then name the value as well, so that the other value
        is not announced with it (``electric_backup_heater: true`` beside a boiler is listed, ``false``
        is used).
        """
        path = f"{cls.MEASURE_PREFIX}{measure_id}].options.{name}"
        own_value = [{"path": path, "in": [value]}] if on_option and isinstance(value, bool) else []
        return lambda: own_value + cls.terms(cls.option_changes(changes, measure_id, name), path, probe.name)

    @staticmethod
    def _target(entry: Dict[str, Any], value: Any, level: ConditionLevel) -> Tuple[Dict[str, Any], ConditionLevel]:
        """Return the entry a leaf's condition sits on: its value's entry when it has one, else itself."""
        for item in entry.get("values", []):
            if value_key(item["value"]) == value_key(value):
                return item, ConditionLevel.VALUE
        return entry, level

    @classmethod
    def read(cls, document: Mapping[str, Any], path: str) -> Tuple[bool, Any]:
        """Return whether a request states one term's leaf, and its value.

        ``package.measures[id=<id>].options.<name>`` is read from the package entry with that id; any other
        path is walked through the request's objects. The leaf is read as the request states it.
        """
        if path.startswith(cls.MEASURE_PREFIX):
            measure_id, _, rest = path[len(cls.MEASURE_PREFIX):].partition("]")
            name = rest[len(".options."):]
            for entry in (document.get(InventoryPaths.PACKAGE) or {}).get("measures") or []:
                if isinstance(entry, Mapping) and entry.get("id") == measure_id:
                    options = entry.get("options") or {}
                    return (name in options, options.get(name))
            return False, None
        node: Any = document
        for part in path.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return False, None
            node = node[part]
        return True, node

    @classmethod
    def holds(cls, when: Sequence[Mapping[str, Any]], document: Mapping[str, Any]) -> bool:
        """Return whether a request states every term of one condition, compared as JSON values."""
        for term in when:
            stated, value = cls.read(document, str(term["path"]))
            encoded = json.dumps(value, sort_keys=True)
            if not stated or encoded not in {json.dumps(item, sort_keys=True) for item in term["in"]}:
                return False
        return True


class Aggregation:
    """Reduces the probe results to one status per measure, option, value and inventory field.

    The rule is the frontend side's specification §8 step 4: a status is the worst one any probe
    observed, and an option value a probe refused as unknown is left out of ``accepted_values``.
    "Worst" is :meth:`hisim.renovisor.vocabulary.ReportStatus.worst_of`, which is what makes the
    document a promise rather than an average: a run can never report an item worse than it
    announces. The note beside a status comes from :class:`NoteAggregation`, so that an entry is
    always explained by the probe that produced the status it publishes.
    """

    #: The prefix of a mapping-report line about a package entry rather than a request field.
    PACKAGE_PREFIX: ClassVar[str] = "package.measures["

    #: The phrase a note has to contain for the entry to count as a substitution rather than as
    #: a missing model. The review's D-E asked for the distinction so that the frontend can hide
    #: one class and offer the other; this is the whole of it.
    SUBSTITUTION_MARKS: ClassVar[Tuple[str, ...]] = ("modelled as", "stands in for")

    @classmethod
    def is_substitution(cls, note: Optional[str]) -> bool:
        """Return whether a note describes a substitution rather than an absent model.

        Args:
            note: The whitelist entry's sentence, or ``None``.

        Returns:
            ``True`` when the note says the item is modelled as something else, which the
            frontend may offer with the note; ``False`` for a plain "no model", which it may
            hide.
        """
        lowered = (note or "").lower()
        return any(mark in lowered for mark in cls.SUBSTITUTION_MARKS)

    @classmethod
    def entries(cls, results: Sequence[ProbeResult]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Return the ``measures`` and ``fields`` arrays with the pairs' ``conditions`` in them.

        The one place the document's two aggregated arrays are made, so the capability run and the
        path verifier (:class:`hisim.renovisor.verify.runner.Announcements`) announce the same
        statuses and the same conditions (:class:`Conditions`).
        """
        measures, fields = cls.measures(results), cls.fields(results)
        Conditions.attach(measures, fields, results)
        return measures, fields

    @classmethod
    def measures(cls, results: Sequence[ProbeResult]) -> List[Dict[str, Any]]:
        """Return the ``measures`` array of the document, one entry per catalogue measure, unconditioned.

        Two probe kinds are deliberately left out of the statuses. A ``PAIR`` probe constructs a
        combination on purpose -- a solar thermal collector on an oil boiler -- and a measure's
        unconditional status is about the measure, not about a combination, so letting a pair probe
        set it would announce that the collector is never modelled; what a pair reports differently
        becomes a ``conditions`` entry instead (:meth:`entries`). And an ``OPTION`` probe of a valued
        option carries one value's own status, which belongs in ``values`` and, by the openapi
        schema's own wording, never changes the option's. Neither kind contributes a note
        either: a note an entry's own status cannot account for is what addendum A removed.
        """
        entries: List[Dict[str, Any]] = []
        for measure_id in CatalogueTable.ids():
            observed: List[Observation] = []
            targets: List[str] = []
            option_observed: Dict[str, List[Observation]] = {}
            value_statuses: Dict[str, Dict[Any, Tuple[ReportStatus, Optional[str]]]] = {}
            refused: Dict[str, Dict[Any, Tuple[str, str]]] = {}
            valued = {spec.name for spec in CatalogueTable.options_of(measure_id) if spec.values}
            for result in results:
                probe = result.probe
                refusal = Refusals.own(result) if probe.kind is ProbeKind.OPTION else None
                if refusal is not None:
                    subject_measure, _, subject_option = str(probe.subject).partition(".")
                    if subject_measure == measure_id and subject_option in valued:
                        refused.setdefault(subject_option, {})[value_key(probe.value)] = refusal
                row = result.measures.get(measure_id)
                if row is None:
                    continue
                measure_status, measure_note, options = row
                if result.probe.kind is not ProbeKind.PAIR:
                    observed.append(Observation(measure_status, measure_note))
                targets.extend(result.targets.get(measure_id, ()))
                own = (
                    result.probe.subject
                    if result.probe.kind is ProbeKind.OPTION and result.probe.subject
                    else ""
                )
                for name, (option_status, option_note) in options.items():
                    if own == f"{measure_id}.{name}" and name in valued:
                        value_statuses.setdefault(name, {})[value_key(result.probe.value)] = (
                            option_status,
                            option_note,
                        )
                    elif result.probe.kind is not ProbeKind.PAIR:
                        option_observed.setdefault(name, []).append(
                            Observation(option_status, option_note)
                        )
            status = (
                NoteAggregation.status_of(observed) if observed else ReportStatus.NOT_IMPLEMENTED_YET
            )
            note = NoteAggregation.note_of(observed, status)
            entry: Dict[str, Any] = {
                "measure_id": measure_id,
                "status": MeasureStatus.of(status).value,
                "options": cls._options(measure_id, option_observed, value_statuses, refused),
                "hisim_targets": sorted(set(targets)),
                "substitution": cls.is_substitution(note),
            }
            if note is not None:
                entry["note"] = note
            entries.append(entry)
        return entries

    @classmethod
    def _options(
        cls,
        measure_id: str,
        observed: Mapping[str, List[Observation]],
        values: Mapping[str, Mapping[Any, Tuple[ReportStatus, Optional[str]]]],
        refused: Mapping[str, Mapping[Any, Tuple[str, str]]],
    ) -> List[Dict[str, Any]]:
        """Return one entry per option the catalogue declares for one measure.

        Only the catalogue's options: a report line for an option the catalogue does not declare
        stays in the mapping report and never reaches the document, whose options are the
        contract's. It cannot change the measure's status either, because
        :class:`hisim.renovisor.apply.MeasureStatusRules` passes over it.

        An option's note is the note of its own worst *option-level* observation, never of one
        of its values: a value's sentence belongs to the ``values`` entry that carries the
        value's own status, and repeating it at option level announced ``used`` options that
        explained themselves with a sentence about something nobody asked for (addendum A).

        A value whose own probe the request validation refused is left out of ``accepted_values``
        and listed in ``values`` as ``unsupported``, with the refusal's ``problem_code`` and its
        sentence as note (measure-capabilities 0.6.0): ``heating_system.type_of_system=micro_chp``
        is refused with ``heating.type_of_system.unsupported``. Every option says its
        ``access_level`` and whether a request holding the measure must state it (``required``,
        :meth:`required`); a ``required`` option HiSim does not act on says in its note that it has
        to be stated all the same (:attr:`REQUIRED_ANYWAY`), as 0.6.0 asks.

        Args:
            measure_id: The catalogue id.
            observed: Per option, the option-level observations of the probes that carried it.
            values: Per valued option, each probed value's own status and note.
            refused: Per valued option, the value keys (:func:`value_key`) whose probe was refused,
                each with the refusal's code and message.

        Returns:
            One ``ImplementedOption`` entry per catalogue option, in the catalogue's order.
        """
        entries: List[Dict[str, Any]] = []
        for spec in CatalogueTable.options_of(measure_id):
            observations = observed.get(spec.name) or [
                Observation(status, note) for status, note in values.get(spec.name, {}).values()
            ]
            status = (
                NoteAggregation.status_of(observations)
                if observations
                else ReportStatus.NOT_IMPLEMENTED_YET
            )
            entry: Dict[str, Any] = {
                "name": spec.name,
                "status": status.value,
                "access_level": spec.access_level.value,
                "required": cls.required(measure_id, spec.name),
            }
            if spec.values is not None:
                refusals = refused.get(spec.name, {})
                entry["accepted_values"] = [value for value in spec.values if value_key(value) not in refusals]
                entry["values"] = [
                    Refusals.value(value, *refusals[value_key(value)])
                    if value_key(value) in refusals
                    else cls._value(value, values.get(spec.name, {}).get(value_key(value)))
                    for value in spec.values
                ]
            bound = Bounds.of_item(f"{measure_id}.{spec.name}", stage_zero=False)
            if spec.values is None and spec.value_type in (ValueType.INTEGER, ValueType.NUMBER) and bound is not None:
                # ImplementedOption (0.6.0) states inclusive ends only; an exclusive end is not published.
                entry.update({key: value for key, value in bound.published().items() if key in ("minimum", "maximum")})
            note = NoteAggregation.note_of(observations, status)
            if entry["required"] and status is ReportStatus.NOT_IMPLEMENTED_YET:
                note = f"{note} {cls.REQUIRED_ANYWAY}" if note else cls.REQUIRED_ANYWAY
            if note is not None:
                entry["note"] = note
            entries.append(entry)
        return entries

    #: The sentence a ``required`` option's note ends with when HiSim does not act on it: 0.6.0 says
    #: such an option's note says so (bead hisim-capability-option-scope-27c4).
    REQUIRED_ANYWAY: ClassVar[str] = "A request holding the measure has to state it all the same."

    @classmethod
    def required(cls, measure_id: str, name: str) -> bool:
        """Return whether a request holding one measure has to state one option, as the validation enforces it.

        It is :meth:`CatalogueTable.required`: the options the translator reads to act (the catalogue
        marks none since contract ``7df3b02``). Since route E (contract ``12da9bb``) that is no longer
        every ``everyone`` option, which measure-capabilities 0.6.0's description assumed (bead
        hisim-request-v2-spec-gaps-9c42; 0.7.0 derives it from what the translator needs); the document
        publishes what a request is refused without. A planned PV system states its ``faces``.
        """
        return name in CatalogueTable.required(measure_id)

    @classmethod
    def _value(cls, value: Any, observed: Optional[Tuple[ReportStatus, Optional[str]]]) -> Dict[str, Any]:
        """Return one ``values`` entry: the catalogue value with the status its probe observed.

        The ``substitution`` flag is the value's own, from its own note, so the frontend can
        offer ``hybrid_heat_pump`` with its "modelled as ..." sentence while hiding a value
        whose absence no stand-in covers.
        """
        status, note = observed if observed is not None else (ReportStatus.USED, None)
        entry: Dict[str, Any] = {
            "value": value,
            "status": (
                ReportStatus.APPROXIMATED.value
                if status is ReportStatus.DEFAULTED
                else status.value
            ),
            "substitution": cls.is_substitution(note),
        }
        if note is not None:
            entry["note"] = note
        return entry

    @classmethod
    def fields(cls, results: Sequence[ProbeResult]) -> List[Dict[str, Any]]:
        """Return the ``fields`` array: the same aggregation over the inventory.

        As for a measure's options, a probe that varies an enumerated field's value contributes that
        value's own status to ``values`` and not to the field's, and a ``PAIR`` probe contributes
        to neither -- it gives a ``conditions`` entry instead (:meth:`entries`) -- except a pair of
        :attr:`ProbeSet.WORST_CASE_PAIRS`, which counts towards the one value it names, so that the
        value announces the worst case the pair reaches. A numeric
        field (:attr:`FieldShape.NUMERIC`) carries no ``values``: it
        publishes ``minimum``/``maximum`` and ``exclusiveMinimum``/``exclusiveMaximum`` from HiSim's
        bounds table, or from the schema's own keywords where the table has no entry
        (:meth:`field_bound`) -- never its probe points -- and the probes at both ends count towards its own status, as the
        probes of a free-text field (:attr:`FieldShape.FREE`) count towards its. The report's line
        for a package entry's cost block, ``measures[<position>].cost``, is left out: it is spelled
        by position in one probe's package, which says nothing about the request's fields. What is
        left for the field's own status is every probe that carried the field
        without being about it -- the anchor, the block probes and the measure probes -- and,
        when nothing did, the worst of its values. The note follows the status out of the same
        observations, which is what makes ``house.hot_water.supply`` explain itself with the two
        supplies that are not implemented rather than with the one that is.
        """
        observed: Dict[str, List[Observation]] = {}
        per_value: Dict[str, Dict[Any, Tuple[ReportStatus, Optional[str]]]] = {}
        shapes = ProbeSet.field_shapes()
        plan = ProbeSet.varied_fields()
        bounds = {
            path: cls.field_bound(path)
            for path, shape in shapes.items()
            if shape is FieldShape.NUMERIC and not path.startswith(cls.PACKAGE_PREFIX)
        }
        for result in results:
            probe = result.probe
            own = probe.subject if probe.kind is ProbeKind.FIELD and probe.subject else ""
            for path, (status, note) in result.fields.items():
                if path.startswith(cls.PACKAGE_PREFIX):
                    continue
                if path == own and shapes.get(path) is FieldShape.ENUMERATED:
                    per_value.setdefault(path, {})[value_key(probe.value)] = (status, note)
                elif probe.kind is not ProbeKind.PAIR:
                    observed.setdefault(path, []).append(Observation(status, note))
        refused: Dict[str, Dict[Any, Tuple[str, str]]] = {}
        for result in results:
            refusal = Refusals.own(result) if result.probe.kind is ProbeKind.FIELD else None
            if refusal is not None and shapes.get(str(result.probe.subject)) is FieldShape.ENUMERATED:
                refused.setdefault(str(result.probe.subject), {})[value_key(result.probe.value)] = refusal
        for result in results:
            worst_case = ProbeSet.WORST_CASE_PAIRS.get(result.probe.name)
            if worst_case is None or worst_case[0] not in result.fields:
                continue
            path, value = worst_case
            cls._worsen(per_value.setdefault(path, {}), value_key(value), *result.fields[path])
        entries: List[Dict[str, Any]] = []
        for path in sorted(set(observed) | set(per_value) | set(refused)):
            if path not in observed and path not in per_value:
                occurrence = Refusals.field(path, refused[path])
                if occurrence is not None:
                    entries.append(occurrence)
                continue
            observations = observed.get(path) or [
                Observation(status, note) for status, note in per_value.get(path, {}).values()
            ]
            status = NoteAggregation.status_of(observations)
            note = NoteAggregation.note_of(observations, status)
            entry: Dict[str, Any] = {"path": path, "status": status.value}
            entry.update(bounds.get(path, {}))
            if per_value.get(path) or refused.get(path):
                entry["values"] = [
                    {
                        "value": value,
                        "status": (
                            ReportStatus.APPROXIMATED.value
                            if value_status is ReportStatus.DEFAULTED
                            else value_status.value
                        ),
                        "substitution": cls.is_substitution(value_note),
                        **({"note": value_note} if value_note else {}),
                    }
                    for value, (value_status, value_note) in per_value.get(path, {}).items()
                ] + [Refusals.value(value, *refusal) for value, refusal in refused.get(path, {}).items()]
            if note is not None:
                entry["note"] = note
            entry["substitution"] = cls.is_substitution(note)
            if "values" in entry:
                entry["values"] = cls.in_plan_order(entry["values"], plan.get(path, ()))
            entries.append(entry)
        return entries

    @staticmethod
    def in_plan_order(values: List[Dict[str, Any]], planned: Sequence[Any]) -> List[Dict[str, Any]]:
        """Return a field's ``values`` entries in the order its probes vary the values, an unplanned value last.

        Example: refused ``MFH`` beside accepted ``SFH``, ``TH`` and ``AB`` is listed where the schema
        declares it, ``SFH, TH, MFH, AB``, rather than after the accepted values.
        """
        order = [value_key(value) for value in planned]
        rank = {key: index for index, key in enumerate(order)}
        return sorted(values, key=lambda item: rank.get(value_key(item["value"]), len(order)))

    @classmethod
    def field_bound(cls, path: str) -> Dict[str, Any]:
        """Return the bounds one numeric request field publishes: HiSim's own table, else the schemas' (§6 step 4, §9).

        A field publishes the bound the request validation enforces, each end under JSON Schema's
        keyword (an exclusive end as ``exclusiveMinimum``/``exclusiveMaximum``). Where HiSim's table
        (:class:`hisim.renovisor.request.Bounds`) has an entry -- an inventory leaf by its path, an
        occurrence option by its measure item -- that entry is the bound; where it has none, the
        schema's own keywords are (:meth:`SchemaLeaves.declared_bounds`): the applicant's household
        size and income, the cost-band ends, the facade's cavity width and the PV potential's record
        fields, which steps 1 and 2 enforce. A field neither bounds publishes nothing, never a probe
        point. Example: ``field_bound("applicant.household_size")`` is ``{"minimum": 1}``.
        """
        item = InventoryPaths.measure_item(path)
        bound = Bounds.of_item(item, stage_zero=True) if item is not None else Bounds.of_path(path)
        return bound.published() if bound is not None else SchemaLeaves.declared_bounds(path)

    @staticmethod
    def _worsen(
        values: Dict[Any, Tuple[ReportStatus, Optional[str]]],
        key: Any,
        status: ReportStatus,
        note: Optional[str],
    ) -> None:
        """Let one worst-case pair's observation replace a value's own when it is worse.

        A status the pair shares with the value's own probe keeps both notes, as
        :class:`NoteAggregation` joins a tie; a better one changes nothing. The value's place in
        ``values`` stays its field probe's, so the order remains the request schema's.
        """
        own = values.get(key)
        if own is None:
            values[key] = (status, note)
            return
        observations = [Observation(*own), Observation(status, note)]
        worst = NoteAggregation.status_of(observations)
        values[key] = (worst, NoteAggregation.note_of(observations, worst))

    @classmethod
    def tally(cls, measures: Sequence[Mapping[str, Any]]) -> Dict[str, int]:
        """Return how many measures carry each status, which acceptance compares against §4.2."""
        counts: Dict[str, int] = {status.value: 0 for status in MeasureStatus}
        for entry in measures:
            counts[str(entry["status"])] += 1
        return counts


def value_key(value: Any) -> Any:
    """Return a hashable key for one probed value, so a material object can index a dictionary.

    The capability document and the path-verification harness's announcements
    (:class:`hisim.renovisor.verify.runner.Announcements`) key values by it, so both read a value
    the same way. A probe's explicit null (:attr:`Probe.NULL`) is the value ``None``, which is what
    the request carries.
    """
    if isinstance(value, (Mapping, list)):
        return json.dumps(value, sort_keys=True)
    if value == Probe.NULL:
        return None
    return value


class ResultsSection:
    """The ``results`` section of the document: what ``result.json`` will carry.

    The rest of the document says what the translator does with a *request*. This says what the
    caller gets *back*, which a frontend building a result page needs before the first
    calculation has run: every field the payload can carry, where its number is read from, and
    whether that number will be a simulation result, a constant standing in for a missing model,
    a partly-estimated figure, or nothing at all.

    It is generated from the two tables ``result.json`` is itself built out of --
    :class:`hisim.renovisor.kpis.KpiSchema`, written in terms of ``KpiSources``, and
    :class:`hisim.renovisor.costs.CostSchema`, whose rows read nothing from the simulation since
    step 10 because the money left the payload: each of them names instead the key of
    ``economics_result.json`` that answers the field (:class:`hisim.renovisor.costs.EconomicsDocument`),
    or says why no key does. Neither is a second list beside the builders, so the section cannot
    announce a field the payload does not carry or a source the builder does not read. Its shape is
    the shared schema's ``ResultFields``, which :meth:`CapabilityDocument.validate` checks with
    the rest of the document.
    """

    #: The key of the KPI half of the section, which is the payload block's own name.
    KPIS_KEY: ClassVar[str] = "kpis"

    #: The key of the cost half.
    COSTS_KEY: ClassVar[str] = "costs"

    @classmethod
    def build(cls) -> Dict[str, Any]:
        """Return the section, one entry per field ``result.json`` can emit.

        Returns:
            ``{"kpis": [...], "costs": [...]}``, each list in payload order.
        """
        return {
            cls.KPIS_KEY: [row.to_json() for row in KpiSchema.rows()],
            cls.COSTS_KEY: [row.to_json() for row in CostSchema.rows()],
        }


@dataclass(frozen=True)
class CapabilityDocument:
    """The document ``GET /measures`` serves for one engine version.

    Args:
        body: The document itself, ready to be written.
        results: What every probe produced, which T-NIY and T-CAP read.
        whitelist: The list the probes were run against, for the two-way check.
    """

    body: Dict[str, Any]
    results: Tuple[ProbeResult, ...]
    whitelist: Whitelist

    #: The engine name every document carries.
    ENGINE: ClassVar[str] = "hisim"

    @classmethod
    def build(
        cls,
        measures_path: Optional[Path] = None,
        base_files_directory: Optional[Path] = None,
        probes: Optional[Sequence[Probe]] = None,
    ) -> "CapabilityDocument":
        """Read the catalogue, check the frozen table against it, run the probes and aggregate.

        The document is a function of the code and the vendored catalogue alone: two builds of
        one commit are byte-identical. It therefore carries no timestamp. The backend serves the
        file under a strong ETag that is its hash and marks it immutable per version, so a clock
        reading inside the document would make equivalent content look changed on every rebuild
        (shared todo H18). The commit fields identify the build; a reader who wants to know when
        a file was written asks the file system.

        Args:
            measures_path: A ``measures.yaml`` to check the frozen table against; the vendored
                copy when omitted.
            base_files_directory: Where the recorded twins live.
            probes: The probes to run; the whole committed probe set when omitted. A subset is
                for tests of the assembly path, not a published document.

        Returns:
            The document, with the probe results beside it.

        Raises:
            AssertionError: When the frozen catalogue table does not equal the file (T-CAT).
            TranslatorError: When a probe hits an item that is neither mapped nor listed.
            ValueError: When a value the document would list ``unsupported`` is accepted beside
                another leaf's value (:meth:`Refusals.assert_unconditional`), a value refused at
                its own leaf is not listed ``unsupported`` (:meth:`Refusals.assert_announced`), or a
                refused pair's problems land on no leaf the document lists (:meth:`Conditions.assert_landed`).
        """
        runner = ProbeRunner(base_files_directory)
        results = runner.run(probes)
        return cls.from_results(results, runner.whitelist, measures_path)

    @classmethod
    def from_results(
        cls,
        results: Tuple[ProbeResult, ...],
        whitelist: Whitelist,
        measures_path: Optional[Path] = None,
    ) -> "CapabilityDocument":
        """Check a finished probe run and aggregate it into the document.

        :meth:`build` is the probe run plus this; the path-verification harness feeds the results
        of its single shared translation pass here instead of running the probes again.

        Args:
            results: What every probe produced, in probe order.
            whitelist: The list the probes were run against.
            measures_path: A ``measures.yaml`` to check the frozen table against; the vendored
                copy when omitted.

        Returns:
            The document, with the probe results beside it.

        Raises:
            AssertionError: When the frozen catalogue table does not equal the file (T-CAT).
            ValueError: As in :meth:`build`.
        """
        assert_catalogue_matches(measures_path)
        Refusals.assert_unconditional(results)
        document = cls.assemble(results, whitelist)
        Refusals.assert_announced(results, document.body)
        Conditions.assert_landed(results, document.body)
        return document

    @classmethod
    def assemble(cls, results: Tuple[ProbeResult, ...], whitelist: Whitelist) -> "CapabilityDocument":
        """Aggregate a finished probe run into the document; :meth:`build` is the probe run plus this.

        The commit fields are read here, when the document is assembled, and nowhere in the probe
        results, which carry statuses only.

        Args:
            results: What every probe produced, in probe order.
            whitelist: The list the probes were run against.

        Returns:
            The document, with the probe results beside it.
        """
        measures, fields = Aggregation.entries(results)
        body = {
            "engine": cls.ENGINE,
            # `or_unknown` rather than `of`: the vendored contract schema types both commit
            # fields as strings, so an image with no commit marker at all would otherwise produce
            # a document that does not validate against the contract it is meant to satisfy.
            "engine_version": f"{cls.ENGINE}-{HiSimCommit.or_unknown()}",
            "translator": {
                "version": TRANSLATOR_VERSION,
                "commit": HiSimCommit.or_unknown(),
                "hisim_commit": HiSimCommit.or_unknown(),
                "request_schema_version": Request.SCHEMA_VERSION,
                "catalogue_revision": cls.catalogue_revision(),
                "probes": len(results),
            },
            "measures": measures,
            "fields": fields,
            "results": ResultsSection.build(),
        }
        return cls(body=body, results=results, whitelist=whitelist)

    @classmethod
    def catalogue_revision(cls) -> str:
        """Return the contract revision the frozen table was taken from, for identification."""
        pin = ContractFiles.pinned()
        entry = pin.get("files", {}).get(ContractFiles.MEASURES_FILENAME, {})
        return f"renovisor-api-contract@{entry.get('commit', 'unknown')}"

    def tally(self) -> Dict[str, int]:
        """Return how many measures carry each status."""
        return Aggregation.tally(self.body["measures"])

    def unhit_entries(self) -> Tuple[str, ...]:
        """Return the whitelist entries no probe reached, which T-NIY refuses.

        An entry nothing reaches is either an omission that has since been implemented -- in
        which case it has to be deleted -- or a sentence about a request nobody can send, which
        is worse: it is a promise the document makes and no run can keep.
        """
        hit = {key for result in self.results for key in result.hits}
        return tuple(entry.key() for entry in self.whitelist.entries() if entry.key() not in hit)

    #: The document path of the whole document's schema inside the vendored capabilities file.
    SCHEMA_REF: ClassVar[str] = "#/components/schemas/ImplementedMeasures"

    def validate(self) -> None:
        """Check the document against the vendored ``measure-capabilities.openapi.yaml``.

        That is what ``GET /measures`` returns, and it is strict: every key the document always
        carries is required and no undeclared key is admitted, the ``results`` section included.

        Raises:
            jsonschema.ValidationError: On the first way the document is not what the shared
                schema says ``GET /measures`` returns.
        """
        schema = CapabilitySchema.loaded()
        schema["$ref"] = self.SCHEMA_REF
        Draft202012Validator(schema).validate(self.body)

    def write(self, path: Path) -> int:
        """Validate the document and write it as JSON.

        Args:
            path: Where to write it.

        Returns:
            ``0``; the command line returns it as the exit code, and every way of failing is an
            exception rather than a code, because a broken capability document must not be
            published quietly.
        """
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return 0


def assert_catalogue_matches(
    measures_path: Optional[Path] = None,
    frozen_table: Optional[Mapping[str, Sequence[OptionSpec]]] = None,
) -> None:
    """Raise when the frozen catalogue table does not equal ``measures.yaml`` (T-CAT).

    Args:
        measures_path: The file to compare against; the vendored copy when omitted.
        frozen_table: The table to check, as :attr:`CatalogueTable.BY_ID` shapes it;
            :attr:`CatalogueTable.BY_ID` itself when omitted. A test passes a drifted copy.

    Raises:
        AssertionError: Naming the first difference. A catalogue edit has to be a deliberate
            change to :class:`hisim.renovisor.request.CatalogueTable`, not a surprise in a
            user's refused request. Also when an option the frozen table types
            :attr:`ValueType.MATERIAL` is not named :attr:`CatalogueTable.MATERIAL`: the code
            tells a material option by its type and the catalogue by its name, so the two have
            to agree.
    """
    table = CatalogueTable.BY_ID if frozen_table is None else frozen_table
    misnamed = sorted(
        f"{measure_id}.{option.name}"
        for measure_id, options in table.items()
        for option in options
        if option.value_type is ValueType.MATERIAL and option.name != CatalogueTable.MATERIAL
    )
    if misnamed:
        raise AssertionError(
            f"the frozen catalogue table types {misnamed} as a material, but only an option named "
            f"'{CatalogueTable.MATERIAL}' may be one"
        )
    if measures_path is None:
        catalogue = ContractFiles.measures()
    else:
        with measures_path.open(encoding="utf-8") as handle:
            catalogue = yaml.safe_load(handle)
    from_file: Dict[str, List[Tuple[Any, ...]]] = {
        str(measure["id"]): [_declared_shape(option) for option in (measure.get("options") or [])]
        for measure in catalogue["measures"]
    }
    frozen = {measure_id: [_frozen_shape(option) for option in options] for measure_id, options in table.items()}
    if frozen != from_file:
        missing = sorted(set(from_file) - set(frozen))
        extra = sorted(set(frozen) - set(from_file))
        changed = sorted(
            measure_id
            for measure_id in set(frozen) & set(from_file)
            if frozen[measure_id] != from_file[measure_id]
        )
        raise AssertionError(
            "the frozen catalogue table and measures.yaml disagree: "
            f"missing {missing}, extra {extra}, changed {changed}"
        )


def _declared_shape(option: Mapping[str, Any]) -> Tuple[Any, ...]:
    """Return what T-CAT compares of one catalogue option, as ``measures.yaml`` declares it.

    The shape is ``(name, access level, value type, values, fields)``, where ``fields`` is the same
    shape for every field of an array option's records and ``None`` for any other option. Example:
    ``windows.glazing_panes`` is ``("glazing_panes", "basic", "integer", (1, 2, 3), None)``. A
    key the comparison does not read, such as a ``required_when_stated`` or a ``plan_only`` the
    catalogue dropped with contract ``7df3b02``, fails it (:attr:`CatalogueTable.DECLARED_OPTION_KEYS`).

    Args:
        option: One entry of a measure's ``options`` (or of an array option's ``items``).

    Returns:
        The tuple :func:`_frozen_shape` returns for the frozen table's equal option.
    """
    unread = sorted(set(option) - CatalogueTable.DECLARED_OPTION_KEYS)
    if unread:
        raise AssertionError(f"the catalogue option {option.get('name')!r} declares {unread}, which the frozen table does not carry")
    items = option.get("items")
    return (
        str(option["name"]),
        str(option["access_level"]),
        _declared_value_type(option),
        tuple(option["values"]) if option.get("values") is not None else None,
        tuple(_declared_shape(field) for field in items) if items is not None else None,
    )


def _frozen_shape(option: OptionSpec) -> Tuple[Any, ...]:
    """Return what T-CAT compares of one option of the frozen table; :func:`_declared_shape` is the file's side.

    Args:
        option: One option of :attr:`CatalogueTable.BY_ID`.

    Returns:
        ``(name, access level, value type, values, fields)``.
    """
    return (
        option.name,
        option.access_level.value,
        option.value_type.value,
        option.values,
        tuple(_frozen_shape(field) for field in option.fields) if option.fields is not None else None,
    )


def _declared_value_type(option: Mapping[str, Any]) -> str:
    """Return an option's value type as the catalogue declares it, for :func:`assert_catalogue_matches`.

    The catalogue declares a ``material`` option by name and access level only, since contract
    PR #10: its values are generated from ``materials.yaml``, and the request carries the material
    object. Such an option compares as :attr:`ValueType.MATERIAL`. Any other option without a
    ``value_type`` compares as ``"<missing>"``, so a catalogue that drops the key anywhere else
    fails T-CAT by name instead of being read as a material. This is the one place that reads the
    name as a type: the catalogue carries nothing else, and :func:`assert_catalogue_matches`
    asserts that the frozen table's material options carry this name.
    """
    declared = option.get("value_type")
    if declared is None and option.get("name") == CatalogueTable.MATERIAL:
        return ValueType.MATERIAL.value
    return str(declared) if declared is not None else "<missing>"


def unlisted_lines(results: Iterable[ProbeResult]) -> Tuple[str, ...]:
    """Return every ``not_implemented_yet`` line a probe produced without a whitelist note.

    By construction there can be none -- every such line is written by
    :meth:`hisim.renovisor.whitelist.Whitelist.require`, which raises when nothing matches --
    so this is the belt to that braces: it checks the invariant from the outside, over the
    document rather than over the code path, which is what T-NIY asks for.
    """
    unlisted: List[str] = []
    for result in results:
        for path, (status, note) in result.fields.items():
            if status is ReportStatus.NOT_IMPLEMENTED_YET and not note:
                unlisted.append(f"{result.probe.name}: {path}")
        for measure_id, (status, note, options) in result.measures.items():
            if status is ReportStatus.NOT_IMPLEMENTED_YET and not note:
                unlisted.append(f"{result.probe.name}: measure {measure_id}")
            for name, (option_status, option_note) in options.items():
                if option_status is ReportStatus.NOT_IMPLEMENTED_YET and not option_note:
                    unlisted.append(f"{result.probe.name}: {measure_id}.{name}")
    return tuple(sorted(set(unlisted)))
