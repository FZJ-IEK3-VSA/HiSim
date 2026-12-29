"""``mapping_report.json``: what the translator did with every leaf of the request.

A calculation is only as trustworthy as its account of itself, so the report accounts for the
whole request: every leaf of ``schema_version``, ``contract``, ``home_inventory`` and ``applicant``
appears exactly once under ``fields``, in the request's spelling; every measure of the package
appears exactly once under ``measures`` with every option it carried; every default the translator
applied is a line with the value it used; every input the contract does not carry is a
``defaulted`` line with ``missing_from_contract: true``; and every ``not_implemented_yet`` line
carries the note of its ``not_implemented_yet.yaml`` entry verbatim.

Its shape is §8 of the calculation-request specification (schema version 2)::

    {
      "translator": {"version", "commit", "request_schema_version",
                     "contract": {"commit", "home_inventory_version", "measures_version", "materials_version"},
                     "hisim_commit"},
      "base_file": "hydronic_buffer.site.yaml",
      "energy_system_file": "renovisor_<hash>.energy_system.yaml",
      "fields": [{"path", "status", "target?", "value?", "note?", "missing_from_contract?"}],
      "writes": [{"field", "value", "origin", "sources": {"<request path>": "<value as sent>"}, "rule"}],
      "measures": [{"id", "status", "options": [{"name", "status", "note?"}], "targets"}],
      "subjects": {"<cost subject>": "<measure id or null>"},
      "unpriced_subjects": ["<cost subject>"],
      "costless_subjects": ["<cost subject>"],
      "subject_notes": {"<cost subject>": "<sentence>"},
      "replaces_subjects": {"<cost subject>": ["<reference cost subject>"]},
      "energy_effect_not_simulated": ["<measure id>"],
      "devices": {"<cost subject>": {"kind": "heat_generator", "type_of_system"}
                                    | {"kind": "battery", "capacity_in_kwh", "power_in_watt"}
                                    | {"kind": "pv_array", "face": {"<field of the face record>": "<value as sent>"}}}
    }

``mapping_report.json`` carries one more key, ``economics_stage``, which
:meth:`~hisim.renovisor.economics.EconomicsStageRecords.completed` adds when the report is written.

:meth:`MappingReport.assert_complete` is the invariant as a check rather than as a promise: it
walks the request and raises when a leaf has no line. That is what makes "nothing is
approximated or defaulted silently" (rule 6) a property of the build rather than of anyone's
discipline.
"""

from dataclasses import dataclass, replace
from typing import Any, ClassVar, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from hisim.hisim_commit import HiSimCommit
from hisim.renovisor import TRANSLATOR_VERSION
from hisim.renovisor.apply_types import MeasureLine
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.inventory import InventoryPaths, MissingFromContract
from hisim.renovisor.roles import WriteProvenance
from hisim.renovisor.vocabulary import ReportStatus


class ReportError(Exception):
    """The report does not account for the request, which is a bug in the translator.

    Raised by :meth:`MappingReport.assert_complete`, named after the leaf it is about, and
    turned into exit 3 like every other translator error: a report with a hole in it must not
    reach a user.
    """


@dataclass(frozen=True)
class FieldLine:
    """One line of ``fields``: what became of one request leaf.

    Args:
        path: The leaf's dotted path in the request, e.g.
            ``home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin``;
            a derived line or an input missing from the contract keeps v1's spelling, the only name it has.
        status: What the translator did with it.
        target: The HiSim component and field it landed on, when it landed on one.
        value: The value as sent in the request. Where nothing was sent, the value simulated instead, which a
            ``defaulted`` line always carries and an ``approximated`` one can. Example: a battery of unstated
            capacity is ``approximated`` with the 8.1 kWh the translator sized.
        note: The sentence a person reads; for a ``not_implemented_yet`` line it is the
            whitelist entry's note, verbatim and nothing else.
        missing_from_contract: Whether the line is an input the contract does not carry (§5), whose
            default is always the value simulated.
    """

    path: str
    status: ReportStatus
    target: Optional[str] = None
    value: Any = None
    note: Optional[str] = None
    missing_from_contract: bool = False

    def to_json(self) -> Dict[str, Any]:
        """Return the line as the report writes it, omitting the keys it does not carry."""
        row: Dict[str, Any] = {"path": self.path, "status": self.status.value}
        if self.target is not None:
            row["target"] = self.target
        if self.value is not None or self.missing_from_contract:
            row["value"] = self.value
        if self.note is not None:
            row["note"] = self.note
        if self.missing_from_contract:
            row[MissingFromContract.FLAG] = True
        return row


class MappingReport:
    """The account of one translation, built as it runs and written beside the file it produced.

    Lines are appended in the order the translator visits the request, and a second line for a
    path replaces the first, because the last word on a field is what happened to it: a measure
    that overwrites a request value writes the line that describes the value simulated.

    Args:
        request_schema_version: The schema version the request declared.
    """

    #: The file this report is written to.
    FILE_NAME: ClassVar[str] = "mapping_report.json"

    #: The two economics keys of the document: which measure created which cost subject, and
    #: which subjects have no price. ``EconomicsStageRecords`` (``hisim.renovisor.economics``)
    #: copies them and the three keys below into the economics stage record the staged command
    #: reads, so ``economics_result.json`` stamps ``measure_id`` and ``unpriced`` from them.
    SUBJECTS_FIELD: ClassVar[str] = "subjects"
    UNPRICED_SUBJECTS_FIELD: ClassVar[str] = "unpriced_subjects"

    #: The two keys that give a measure without a priced cost subject its row (renovisorissues
    #: #58): the subjects that cost nothing to carry out, and the sentence each subject's row
    #: carries as its ``note`` -- why it is unpriced, why it costs nothing.
    COSTLESS_SUBJECTS_FIELD: ClassVar[str] = "costless_subjects"
    SUBJECT_NOTES_FIELD: ClassVar[str] = "subject_notes"

    #: The key naming, per subject a measure created, the do-nothing reference's subjects it
    #: replaces (hisim-ryw1): the external insulation replaces ``envelope_facade``.
    REPLACES_SUBJECTS_FIELD: ClassVar[str] = "replaces_subjects"

    #: The key listing the measures the translation acts on whose energy effect HiSim does not simulate
    #: (:attr:`MeasureLine.energy_effect_not_simulated`), in package order: their cost is counted and their
    #: effect on energy use is left out, which ``result.json`` and ``economics_result.json`` flag.
    ENERGY_EFFECT_NOT_SIMULATED_FIELD: ClassVar[str] = "energy_effect_not_simulated"

    #: The key recording per-subject device identities (heat generator type, battery capacity and power,
    #: solar array face record), copied into the economics stage record for stage-to-stage comparison.
    DEVICES_FIELD: ClassVar[str] = "devices"

    #: The key of the measure half, one entry per measure of the package in package order.
    MEASURES_FIELD: ClassVar[str] = "measures"

    #: The key of the write-provenance table, one entry per written config field, constructor
    #: argument or import, sorted by target field name.
    WRITES_FIELD: ClassVar[str] = "writes"

    #: The statuses of a measure line the translation acts on. A measure whose line reads
    #: ``not_implemented_yet`` is accepted and acted on by nothing; ``defaulted`` is not a measure
    #: status at all. The one definition: the translator's check that every such measure has a
    #: cost subject (``hisim.renovisor.economics.MeasureSubjects``) and the measures the economics
    #: stage record lists (``hisim.renovisor.economics.EconomicsStageRecords``) both use it.
    ACTED_ON_STATUSES: ClassVar[Tuple[ReportStatus, ...]] = (ReportStatus.USED, ReportStatus.APPROXIMATED)

    def __init__(self, request_schema_version: int = 2) -> None:
        """Create an empty report for one request."""
        self._schema_version = request_schema_version
        self._fields: Dict[str, FieldLine] = {}
        self._measures: List[Dict[str, Any]] = []
        self._subjects: Dict[str, Optional[str]] = {}
        self._unpriced_subjects: List[str] = []
        self._costless_subjects: List[str] = []
        self._subject_notes: Dict[str, str] = {}
        self._replaces_subjects: Dict[str, List[str]] = {}
        self._energy_effect_not_simulated: List[str] = []
        self._devices: Dict[str, Dict[str, Any]] = {}
        self._writes: Tuple[WriteProvenance, ...] = ()
        self.base_file: Optional[str] = None
        self.energy_system_file: Optional[str] = None

    def field(
        self,
        path: str,
        status: ReportStatus,
        target: Optional[str] = None,
        value: Any = None,
        note: Optional[str] = None,
    ) -> None:
        """Record (or replace) the line for one request leaf.

        Args:
            path: The leaf's dotted path.
            status: What the translator did with it.
            target: The HiSim component and field it reached, when it reached one.
            value: The value as sent in the request, or the default simulated, which a ``defaulted`` line always names.
            note: The sentence a person reads.

        Raises:
            ReportError: When a ``defaulted`` line names no value. Every default is reported with
                the value HiSim used (spec §4), and a line without one would be dropped from the
                JSON silently (:meth:`FieldLine.to_json`); a key nobody stated is defaulted to
                ``none``, which is a value.
        """
        if status is ReportStatus.DEFAULTED and value is None:
            raise ReportError(f"the defaulted line of {path} names no value; every default states the value HiSim used (note: {note})")
        self._fields[path] = FieldLine(path=path, status=status, target=target, value=value, note=note)

    def used(self, path: str, target: Optional[str], value: Any = None, note: Optional[str] = None) -> None:
        """Record a leaf the translation acted on exactly as the request stated it.

        The target is ``None`` where the leaf decides something but is written nowhere, for example the shape of a roof
        that carries nothing.
        """
        self.field(path, ReportStatus.USED, target=target, value=value, note=note)

    def approximated(self, path: str, note: str, target: Optional[str] = None, value: Any = None) -> None:
        """Record a leaf that was represented by something close but not equal."""
        self.field(path, ReportStatus.APPROXIMATED, target=target, value=value, note=note)

    def defaulted(self, path: str, value: Any, note: str, target: Optional[str] = None) -> None:
        """Record a leaf the request did not carry, with the value the translator used for it."""
        self.field(path, ReportStatus.DEFAULTED, target=target, value=value, note=note)

    def not_implemented_yet(self, path: str, note: str, value: Any = None) -> None:
        """Record a leaf that was accepted and acted on by nothing, with its whitelist note."""
        self.field(path, ReportStatus.NOT_IMPLEMENTED_YET, value=value, note=note)

    def missing(self, path: str, value: Any, note: str) -> None:
        """Record an input the contract does not carry: ``defaulted``, flagged ``missing_from_contract`` (§8).

        Args:
            path: The input's v1 path, e.g. ``house.heating.seasonal_efficiency_in_percent``.
            value: The default simulated.
            note: The sentence naming the contract file and version the input is missing from.
        """
        self._fields[path] = FieldLine(
            path=path, status=ReportStatus.DEFAULTED, value=value, note=note, missing_from_contract=True
        )

    def append_note(self, path: str, addition: str) -> None:
        """Add a clause to the note of a recorded line, which keeps its status, target and value.

        Example: the installation year of a boiler has its line from the costs, and the translator adds what the year does
        to the boiler. A path without a line is left without one.

        Args:
            path: The leaf's dotted path.
            addition: The clause, joined to the note with a semicolon.
        """
        line = self._fields.get(path)
        if line is not None:
            self._fields[path] = replace(line, note=f"{line.note}; {addition}" if line.note else addition)

    def has(self, path: str) -> bool:
        """Return whether a line has already been recorded for one path."""
        return path in self._fields

    def line(self, path: str) -> Optional[FieldLine]:
        """Return the line recorded for one path, or ``None``."""
        return self._fields.get(path)

    def lines(self) -> Tuple[FieldLine, ...]:
        """Return every field line, sorted by path."""
        return tuple(sorted(self._fields.values(), key=lambda entry: entry.path))

    def set_measures(self, measures: Sequence[MeasureLine]) -> None:
        """Store the measure half of the report, as :mod:`hisim.renovisor.apply` produced it.

        The measures of the lines the translation acts on (:attr:`ACTED_ON_STATUSES`) that state
        ``energy_effect_not_simulated`` become the report's list of that name. A listed measure
        (``not_implemented_yet``) is acted on by nothing and is not in it, whatever its line states.

        Args:
            measures: One line per measure of the package, in package order.
        """
        self._measures = [line.to_json() for line in measures]
        self._energy_effect_not_simulated = [
            line.id for line in measures if line.energy_effect_not_simulated and line.status in self.ACTED_ON_STATUSES
        ]

    def measures(self) -> Tuple[Dict[str, Any], ...]:
        """Return the measure entries, in package order."""
        return tuple(self._measures)

    def set_subjects(self, subjects: Mapping[str, Optional[str]]) -> None:
        """Store which catalogue measure created which cost subject.

        The economics half of the report, and the reason it exists: the lifecycle cost engine
        names a cost subject after the HiSim component or the envelope measure it prices, and
        knows nothing about the catalogue. ``economics_result.json`` has to stamp a ``measure_id``
        on every row of its investment build-up, so the correspondence is recorded here, where
        the translator that decided it can still see both halves.

        Args:
            subjects: Cost subject -> the measure that created it, or ``None`` for a subject that
                was already in the building.
        """
        self._subjects = dict(subjects)

    def subjects(self) -> Dict[str, Optional[str]]:
        """Return the cost subject to measure map, sorted by subject."""
        return {subject: self._subjects[subject] for subject in sorted(self._subjects)}

    def set_unpriced_subjects(self, subjects: Sequence[str]) -> None:
        """Store the cost subjects the request carried no price for.

        A measure with no price behind it is not left out of the economics -- it is in the plan
        and its cost is unknown, which is a different statement and the honest one. The list
        travels to the staged evaluator, which flags those rows in the result document instead of
        showing them at zero.

        Args:
            subjects: The subject names, in the order the package added them.
        """
        self._unpriced_subjects = list(subjects)

    def energy_effect_not_simulated(self) -> Tuple[str, ...]:
        """Return the acted-on measures whose energy effect HiSim does not simulate, in package order."""
        return tuple(self._energy_effect_not_simulated)

    def unpriced_subjects(self) -> Tuple[str, ...]:
        """Return the cost subjects with no price behind them, in package order."""
        return tuple(self._unpriced_subjects)

    def set_costless_subjects(self, subjects: Sequence[str]) -> None:
        """Store the subjects that cost nothing: of a setting, or part of another's purchase.

        A measure that changes a setting buys nothing; its row in ``economics_result.json`` is a
        real zero, where an unpriced row is an unknown one, and the two are told apart by these
        lists rather than by the amount (renovisorissues #58). The energy-management controller
        of a battery is listed too: it is part of the battery system and costs nothing of its own
        (renovisorissues #77).

        Args:
            subjects: The costless subjects, in package order.
        """
        self._costless_subjects = list(subjects)

    def set_subject_notes(self, notes: Mapping[str, str]) -> None:
        """Store the note every subject's row carries -- why it is unpriced, why it costs nothing.

        Args:
            notes: Subject -> the sentence its ``by_subject`` row carries as ``note``.
        """
        self._subject_notes = dict(notes)

    def subject_notes(self) -> Dict[str, str]:
        """Return the note of every subject that has one, sorted by subject."""
        return {subject: self._subject_notes[subject] for subject in sorted(self._subject_notes)}

    def set_replaces_subjects(self, replaces: Mapping[str, Sequence[str]]) -> None:
        """Store, per subject a measure created, the reference subjects it replaces.

        Args:
            replaces: Subject -> the do-nothing reference's subjects it replaces, which its
                ``by_subject`` row carries as ``replaces_subjects``.
        """
        self._replaces_subjects = {subject: list(names) for subject, names in replaces.items()}

    def replaces_subjects(self) -> Dict[str, List[str]]:
        """Return the replaced reference subjects of every measure subject, sorted by subject."""
        return {subject: list(self._replaces_subjects[subject]) for subject in sorted(self._replaces_subjects)}

    def set_devices(self, devices: Mapping[str, Mapping[str, Any]]) -> None:
        """Store which device each heat generator, battery and solar array of the calculation is, by subject, as plain JSON."""
        self._devices = {subject: dict(device) for subject, device in devices.items()}

    def devices(self) -> Dict[str, Dict[str, Any]]:
        """Return which device each of these subjects is, sorted by subject."""
        return {subject: dict(self._devices[subject]) for subject in sorted(self._devices)}

    def set_writes(self, writes: Sequence[WriteProvenance]) -> None:
        """Store the write provenance entries recorded by the role writer, sorted by target field."""
        self._writes = tuple(sorted(writes, key=lambda entry: entry.field))

    def write_entry(self, field: str) -> Optional[WriteProvenance]:
        """Return the write provenance entry for one target field, or ``None``."""
        for entry in self._writes:
            if entry.field == field:
                return entry
        return None

    def to_json(self) -> Dict[str, Any]:
        """Return the whole document, ready to be written."""
        return {
            "translator": {
                "version": TRANSLATOR_VERSION,
                "commit": HiSimCommit.of(),
                "request_schema_version": self._schema_version,
                "contract": self.contract_block(),
                "hisim_commit": HiSimCommit.of(),
            },
            "base_file": self.base_file,
            "energy_system_file": self.energy_system_file,
            "fields": [line.to_json() for line in self.lines()],
            self.WRITES_FIELD: [entry.to_json() for entry in self._writes],
            self.MEASURES_FIELD: list(self._measures),
            self.SUBJECTS_FIELD: self.subjects(),
            self.UNPRICED_SUBJECTS_FIELD: list(self._unpriced_subjects),
            self.COSTLESS_SUBJECTS_FIELD: list(self._costless_subjects),
            self.SUBJECT_NOTES_FIELD: self.subject_notes(),
            self.REPLACES_SUBJECTS_FIELD: self.replaces_subjects(),
            self.ENERGY_EFFECT_NOT_SIMULATED_FIELD: list(self._energy_effect_not_simulated),
            self.DEVICES_FIELD: self.devices(),
        }

    @classmethod
    def contract_block(cls) -> Dict[str, str]:
        """Return the contract this release implements: the commit, for identification, and the triple a request states."""
        return {"commit": ContractFiles.contract_commit(), **ContractFiles.contract_versions()}

    def assert_complete(self, document: Mapping[str, Any]) -> None:
        """Raise when the report does not account for exactly the leaves the request carries.

        Args:
            document: The validated request, as it arrived.

        Raises:
            ReportError: Naming the leaves with no line. A line for a path the request does not
                carry is allowed and expected -- that is what a ``defaulted`` line is -- so only
                the missing direction is a fault.
        """
        missing = [path for path in self.request_leaves(document) if not self.covers(path)]
        if missing:
            raise ReportError(
                "the mapping report does not account for " + ", ".join(sorted(missing))
            )

    #: The top-level request keys whose leaves the report accounts for one line each.
    LEAF_BLOCKS: ClassVar[Tuple[str, ...]] = (
        InventoryPaths.SCHEMA_VERSION, InventoryPaths.CONTRACT, InventoryPaths.ROOT, InventoryPaths.APPLICANT,
    )

    @classmethod
    def request_leaves(cls, document: Mapping[str, Any]) -> Tuple[str, ...]:
        """Return the dotted path of every leaf of ``schema_version``, ``contract``, ``home_inventory`` and ``applicant``.

        The package is not leaves here: its measures are accounted for one entry each under
        ``measures``, which is a different invariant and a different test; a measure's ``cost`` block
        has its own line (``package.measures[i].cost``).
        """
        leaves: List[str] = []
        for key in cls.LEAF_BLOCKS:
            if key in document:
                leaves.extend(cls._leaves(document[key], key))
        return tuple(leaves)

    @classmethod
    def _leaves(cls, value: Any, prefix: str) -> Iterator[str]:
        """Yield the dotted path of every leaf of a nested JSON-like structure."""
        if isinstance(value, Mapping):
            for key, child in value.items():
                yield from cls._leaves(child, f"{prefix}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from cls._leaves(item, f"{prefix}[{index}]")
        else:
            yield prefix

    def covers(self, leaf: str) -> bool:
        """Return whether a leaf has a line of its own or lies under a line for its block."""
        if leaf in self._fields:
            return True
        return any(
            leaf.startswith(recorded) and leaf[len(recorded)] in ".["
            for recorded in self._fields
        )
