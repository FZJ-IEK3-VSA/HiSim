"""Provenance ledger and report tree: from any result value back to its data sources.

During parameter resolution each resolved input is recorded once as an immutable
:class:`~hisim.contracts.provenance.ParameterProvenance` and gets a small integer id; every `CashFlowEntry` carries the
ids of the records behind its amount. Since every published figure is a filter, pivot or discounting of entries,
explaining a value is a union over the contributing entries' ids. Records are interned (identical records share one id),
which keeps `cost_provenance.json` compact and lets archived CSVs be explained offline. This module holds the ledger
and the `ProvenanceReport` shape; the plain record types live in :mod:`hisim.contracts.provenance`, and the loaders
decide what to record.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

from hisim.contracts.evidence_vocabulary import EvidenceAuthor
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue


class ProvenanceLedger:
    """Interns `ParameterProvenance` records and assigns stable integer ids.

    Built once per variant; `CashFlowEntry.provenance_ids` point into it. An id is the record's index, so ids survive
    serialization. `record` refuses a record that needs sources and has none, so an unsourced datapoint cannot enter a
    calculation. While a staged plan prices one of its stages (`recording_stage`), every record with a request pointer
    is recorded with that stage's index (`ParameterProvenance.request_stage`).
    """

    def __init__(self) -> None:
        """Create an empty ledger."""
        self._records: List[ParameterProvenance] = []
        self._index: Dict[ParameterProvenance, int] = {}
        self._request_stage: Optional[int] = None

    @contextlib.contextmanager
    def recording_stage(self, stage: int) -> Iterator[None]:
        """Record every value with a request pointer as one read from the request of this stage, until the block ends.

        Example: ``with ledger.recording_stage(1): ledger.record(band)`` records a price band pointing at
        ``/package/measures/0/cost`` with `request_stage` 1, so a reader resolves the pointer against stage 1's request
        and not stage 0's. A record that states its stage keeps it. Stages do not nest.

        Args:
            stage: The index of the stage being priced, from 0.

        Yields:
            Nothing; the scope ends with the block, also when it raises.

        Raises:
            ValueError: If a stage is already being recorded, or `stage` is no stage index.
        """
        if self._request_stage is not None:
            raise ValueError(f"The ledger records stage {self._request_stage} already; stage {stage} cannot start inside it.")
        problem = ParameterProvenance.request_stage_problem(stage, "/")
        if problem is not None:
            raise ValueError(f"A ledger cannot record a stage: {problem}.")
        self._request_stage = stage
        try:
            yield
        finally:
            self._request_stage = None

    def record(self, record: ParameterProvenance) -> int:
        """Intern a record and return its id; identical records share one id.

        Deduplication is by value equality, so a device price read for the investment and again for a replacement gets
        the same id.

        Args:
            record: The resolved input to intern.

        Returns:
            The record's stable id, for `CashFlowEntry.provenance_ids`.

        Raises:
            ValueError: If the record's origin requires sources and it carries neither source ids nor, for an origin
                that may state one, a source text; if it carries a source text its origin may not state; if it cites a
                source id spelled ``inline:<text>``, the archived form of a source text; if its origin requires the
                evidence class and the author and it lacks either; if a numeric value has no unit or a categorical
                value has one; if its request pointer is no JSON Pointer or stands beside another origin than
                REQUEST; if its request stage is no stage index or stands beside no pointer; if it carries a check
                exactly when its author is not AI_CHECKED_BY_HUMAN; or if a value other than a database value states a
                price scope.
        """
        if self._request_stage is not None and record.request_pointer is not None and record.request_stage is None:
            record = replace(record, request_stage=self._request_stage)
        stated = record.origin.takes_source_text and bool(record.source_text and record.source_text.strip())
        if record.origin.requires_sources and not record.source_ids and not stated:
            raise ValueError(
                f"Provenance record for {record.parameter!r} with origin {record.origin.value} "
                "has no source ids and no stated source — a datapoint without a source cannot enter a calculation (§3.10)."
            )
        if record.source_text is not None and not record.origin.takes_source_text:
            raise ValueError(
                f"Provenance record for {record.parameter!r} with origin {record.origin.value} states its source in words; "
                "only a value HiSim did not source (CONFIG_OVERRIDE, REQUEST, SCENARIO_OVERLAY) may (D13)."
            )
        inline = [source_id for source_id in record.source_ids if source_id.startswith(ParameterProvenance.ARCHIVED_INLINE_PREFIX)]
        if inline:
            raise ValueError(
                f"Provenance record for {record.parameter!r} cites {inline}: a stated source is the record's source_text, "
                "not a source id; the inline: spelling is read only from archived ledgers."
            )
        if record.origin.requires_evidence and (record.evidence_class is None or record.author is None):
            raise ValueError(
                f"Provenance record for {record.parameter!r} with origin {record.origin.value} states no evidence class "
                "or no author; a data-file value or an engine default enters a calculation only with its rating."
            )
        if record.is_numeric != bool(record.unit and record.unit.strip()):
            raise ValueError(
                f"Provenance record for {record.parameter!r} = {record.value!r} has the unit {record.unit!r}: every number "
                "states its unit (a share or a count is '1'), and a categorical value states none."
            )
        pointer_problem = ParameterProvenance.request_pointer_problem(record.request_pointer, record.origin)
        if pointer_problem is not None:
            raise ValueError(f"Provenance record for {record.parameter!r}: {pointer_problem}.")
        stage_problem = ParameterProvenance.request_stage_problem(record.request_stage, record.request_pointer)
        if stage_problem is not None:
            raise ValueError(f"Provenance record for {record.parameter!r}: {stage_problem}.")
        if (record.checked is not None) != (record.author is EvidenceAuthor.AI_CHECKED_BY_HUMAN):
            raise ValueError(
                f"Provenance record for {record.parameter!r} with author {record.author}: a value carries the person's "
                "check exactly when its author is ai_checked_by_human."
            )
        if record.price_scope is not None and record.origin is not ParameterOrigin.DATABASE_ENTRY:
            raise ValueError(f"Provenance record for {record.parameter!r}: only a device price of the database states a price scope.")
        existing = self._index.get(record)
        if existing is not None:
            return existing
        record_id = len(self._records)
        self._records.append(record)
        self._index[record] = record_id
        return record_id

    def get(self, record_id: int) -> ParameterProvenance:
        """Return the record with the given id."""
        return self._records[record_id]

    @staticmethod
    def union_of_ids(id_groups: Iterable[Iterable[int]]) -> Tuple[int, ...]:
        """Return the ledger ids of several groups as one tuple, each id once, in ascending order.

        Example: ``ProvenanceLedger.union_of_ids([(4, 2), (2, 7), ()])`` is ``(2, 4, 7)``. An entry computed from other
        entries and records, such as a loan payment from the investment it finances and the loan terms, cites the
        records of all of them; sorting makes the result independent of the order the groups were gathered in.

        Args:
            id_groups: Groups of ledger ids, e.g. the `provenance_ids` of several cash-flow entries.

        Returns:
            Every id of every group once, ascending; empty when every group is empty.
        """
        return tuple(sorted({record_id for group in id_groups for record_id in group}))

    def __len__(self) -> int:
        """Return the number of interned records, i.e. of distinct datapoints used."""
        return len(self._records)

    @property
    def records(self) -> List[ParameterProvenance]:
        """All records in id order; a copy, so callers cannot append to the ledger."""
        return list(self._records)

    def to_json(self) -> dict:
        """Serialize the ledger for `cost_provenance.json`, records in id order so the id is the array index."""
        return {"records": [record.to_json() for record in self._records]}

    @classmethod
    def from_json(cls, data: dict) -> "ProvenanceLedger":
        """Rebuild a stored ledger, e.g. for an offline `explain` on archived results.

        Records are read in file order (`ParameterProvenance.from_json`) so stored ids keep pointing at the same
        records; a ledger archived before records carried their unit and evidence loads with those fields None.
        Records are appended directly, without `record`'s checks, so ids cannot be renumbered. The interning index is
        rebuilt (first occurrence wins), so a later `record` of an existing datapoint still reuses its id.
        """
        ledger = cls()
        for raw in data.get("records", []):
            record = ParameterProvenance.from_json(raw)
            ledger._index.setdefault(record, len(ledger._records))  # controlled rehydration
            ledger._records.append(record)  # controlled rehydration
        return ledger


@dataclass
class ResolvedSource:
    """A fully resolved source registry entry, as shown at a report leaf.

    The presentation-side twin of `sources.SourceEntry`, so report and audit code need not import the data layer. All
    fields but id and citation are optional, because some sources are synthesized (an archived `inline:` source id is
    rendered with `kind="INLINE"` and no url).
    """

    source_id: str
    citation: str
    url: Optional[str]
    publication_year: Optional[int]
    retrieved: Optional[str]
    kind: Optional[str]
    notes: Optional[str] = None
    #: Who entered the source into its registry, not who wrote the document; None for a synthesized source.
    author: Optional[EvidenceAuthor] = None


@dataclass
class ProvenanceReportEntry:
    """One contributing timeline entry in a `ProvenanceReport`: its year, category, subject and amount plus its records.

    `counted_share` is the share of the amount that enters the explained value. It is 1 except for the levelized cost of
    heat, which counts e.g. two thirds of an electricity bill when the heat pump takes two thirds of the electricity.
    A copy rather than a reference, so a report can be serialized without the timeline.
    """

    year: int
    category: str
    subject: str
    amount: UncertainValue
    parameters: List[ParameterProvenance] = field(default_factory=list)
    counted_share: float = 1.0


@dataclass
class ProvenanceReport:
    """A tree answering "where does this value come from".

    Levels: the addressed value (`perspective/field`, the names the exports use), the timeline entries that make it up,
    each entry's parameter records, and the full citations at the leaves. `discounting_parameters` holds the rates and
    horizon that turn the nominal entries into the present value; `divisor_parameters` holds what a per-unit figure
    divides that value by, e.g. the delivered heat of the levelized cost of heat, and is empty for every other value.
    Built by `LifecycleCostResult.explain` and `python -m hisim.economics explain`; `render_text` and `to_json` render
    the same content.
    """

    value_path: str
    value: Optional[UncertainValue]
    entries: List[ProvenanceReportEntry] = field(default_factory=list)
    discounting_parameters: List[ParameterProvenance] = field(default_factory=list)
    sources: List[ResolvedSource] = field(default_factory=list)
    divisor_parameters: List[ParameterProvenance] = field(default_factory=list)

    def render_text(self) -> str:
        """Render the report as indented text for the `explain` CLI.

        Value, then one line per contributing entry with its parameters and their source ids (or the origin name and
        the stated source text for a value HiSim did not source, the origin name alone for exempt origins), then the
        discounting parameters and the citations.
        """
        lines = [f"{self.value_path} = {self.value.to_json() if self.value else 'n/a'}"]
        for entry in self.entries:
            lines.append(
                f"  year {entry.year:>3}  {entry.category:<22} {entry.subject:<30} "
                f"{json.dumps(entry.amount.to_json())}" + ("" if entry.counted_share == 1.0 else f" x {entry.counted_share:.4f}")
            )
            for parameter in entry.parameters:
                source_list = ", ".join(parameter.source_ids) or (
                    f"{parameter.origin.value}: {parameter.source_text}" if parameter.source_text else parameter.origin.value
                )
                lines.append(f"      <- {parameter.parameter} = {parameter.to_json()['value']} [{source_list}]")
        if self.discounting_parameters:
            lines.append("  discounting/aggregation parameters:")
            for parameter in self.discounting_parameters:
                lines.append(f"      {parameter.parameter} = {parameter.to_json()['value']}")
        if self.divisor_parameters:
            lines.append("  divided by:")
            for parameter in self.divisor_parameters:
                lines.append(f"      {parameter.parameter} = {parameter.to_json()['value']} {parameter.unit or ''}".rstrip())
        if self.sources:
            lines.append("  sources:")
            for source in self.sources:
                retrieved = f", retrieved {source.retrieved}" if source.retrieved else ""
                lines.append(f"      [{source.source_id}] {source.citation} ({source.url or 'no url'}{retrieved})")
        return "\n".join(lines)

    def to_json(self) -> dict:
        """Render the report as JSON with all four levels expanded.

        Source objects use the key `"id"` here, while `input_audit` writes `"source_id"` for the same field.
        """
        return {
            "value_path": self.value_path,
            "value": self.value.to_json() if self.value else None,
            "entries": [
                {
                    "year": entry.year,
                    "category": entry.category,
                    "subject": entry.subject,
                    "amount": entry.amount.to_json(),
                    "counted_share": entry.counted_share,
                    "parameters": [parameter.to_json() for parameter in entry.parameters],
                }
                for entry in self.entries
            ],
            "discounting_parameters": [parameter.to_json() for parameter in self.discounting_parameters],
            "divisor_parameters": [parameter.to_json() for parameter in self.divisor_parameters],
            "sources": [
                {
                    "id": source.source_id,
                    "citation": source.citation,
                    "url": source.url,
                    "publication_year": source.publication_year,
                    "retrieved": source.retrieved,
                    "kind": source.kind,
                    "notes": source.notes,
                }
                for source in self.sources
            ],
        }
