"""The source registry `sources.json`, the evidence statements of the data files, and their validation.

Every datapoint in a data directory (`cost_database/`, `subsidy_catalog/`) must cite at least one registry entry, and
an unknown id fails at load time, so every value can be traced to a citation ("no unsourced numbers"). An
honestly labelled guess (`kind: EXPERT_ESTIMATE`) is admissible. The registry also records which ids were resolved, for
the orphan and staleness checks and the "sources used" tables.

Beside its `source_ids`, every row states what kind of evidence stands behind its values (`EvidenceClass`), who set
them (`EvidenceAuthor`) and, where a value is a band, what the band rests on (`BandBasis`); a device row also states
what its price covers (`PriceScope`). `RowEvidence` reads these statements from a row and refuses a missing or
unknown one.
"""

from __future__ import annotations

import enum
import json
import os
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Self, Tuple

from hisim.economics.catalog_entries import CostDataError
from hisim.economics.provenance import ResolvedSource
from hisim.economics.uncertainty import UncertainValue


class DataFileVocabulary(str, enum.Enum):
    """Base of the closed vocabularies a data file spells as lowercase strings, with the parser that reads them.

    A subclass lists its members; `from_field` reads one from a row and refuses a missing or unknown value with a
    `CostDataError`, so a misspelt rating fails the load like an unknown source id does.
    """

    @classmethod
    def from_field(cls, row: Mapping[str, Any], key: str, context: str) -> Self:
        """Return the member a data-file row states under `key`.

        Example: ``EvidenceClass.from_field({"evidence_class": "judgement"}, "evidence_class", "devices_DE.json:PV")``
        returns `EvidenceClass.JUDGEMENT`.

        Args:
            row: The raw JSON object of the row.
            key: The field to read.
            context: The location of the row, quoted in the error.

        Returns:
            The member whose value equals the field.

        Raises:
            CostDataError: If the field is missing or null, or its value is not the value of a member.
        """
        admissible = ", ".join(member.value for member in cls)
        if row.get(key) is None:
            raise CostDataError(f"{context} misses mandatory field {key!r} (one of: {admissible}).")
        for member in cls:
            if row[key] == member.value:
                return member
        raise CostDataError(f"{context}: {key} {row[key]!r} is not one of: {admissible}.")


class EvidenceClass(DataFileVocabulary):
    """What stands behind the best estimate of a value; the four classes have no order between them.

    - FIELD_DATA: an aggregate over the costs of completed projects, delivered under a data agreement and not
      published, such as the median installed price of 240 external wall insulations in one region.
    - PUBLISHED: a study, statistic, statute or price list that states the value for this item, country and unit.
    - DERIVED: stated arithmetic on field data or published values, such as a 2015 price times a price index.
    - JUDGEMENT: an estimate by an expert or an AI without a source that states the value.
    """

    FIELD_DATA = "field_data"
    PUBLISHED = "published"
    DERIVED = "derived"
    JUDGEMENT = "judgement"


class EvidenceAuthor(DataFileVocabulary):
    """Who set a value and its citation, or who entered a registry entry.

    AI_CHECKED_BY_HUMAN is admissible only with a `checked` block that names the person, the date and what was
    checked (`HumanCheck`); the approval of a pull request is no such check.
    """

    HUMAN = "human"
    AI = "ai"
    AI_CHECKED_BY_HUMAN = "ai_checked_by_human"


class BandBasis(DataFileVocabulary):
    """What the band of a value (its minimum and maximum) rests on.

    - SOURCE_STATISTIC: a statistic of the source or the field data, such as the 10th and 90th percentile.
    - SOURCE_RANGE: a range the source gives.
    - JUDGEMENT: an assumption.

    The band states the spread between buildings, not the quality of the data, so it is never widened because a value
    is an estimate.
    """

    SOURCE_STATISTIC = "source_statistic"
    SOURCE_RANGE = "source_range"
    JUDGEMENT = "judgement"


class PriceScope(DataFileVocabulary):
    """What the price of a device row covers.

    - INSTALLED: what the household pays for the finished job: the device or material, small parts, labour and
      commissioning, without planning and without removing the old device.
    - DEVICE_ONLY: the device or material alone.
    """

    INSTALLED = "installed"
    DEVICE_ONLY = "device_only"


@dataclass(frozen=True)
class HumanCheck:
    """The signed `checked` block of a value an AI set and a person checked: who, on which date, and what.

    Example: ``{"by": "A. Person", "on": "2027-01-15", "what": "the excerpt against the archived PDF"}``. Only a person
    writes it; the loader checks that it is there and complete, not that the check was done.
    """

    checked_by: str
    checked_on: date
    what_was_checked: str

    @classmethod
    def from_json(cls, raw: Any, context: str) -> "HumanCheck":
        """Parse a `checked` block: an object with the non-empty strings `by`, `on` (an ISO date) and `what`.

        Args:
            raw: The block as it stands in the file.
            context: The location of the statement, quoted in the error.

        Returns:
            The parsed block.

        Raises:
            CostDataError: If the block is not an object, a key is missing or empty, or `on` is not a `YYYY-MM-DD` date.
        """
        if not isinstance(raw, dict):
            raise CostDataError(f"{context}: checked must be an object {{by, on, what}}, got {raw!r}.")
        unknown = sorted(set(raw) - {"by", "on", "what"})
        if unknown:
            raise CostDataError(f"{context}: unknown key(s) in checked block: {unknown} (allowed: by, on, what).")
        for key in ("by", "on", "what"):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                raise CostDataError(f"{context}: the checked block misses {key!r} (it needs by, on and what), got {raw!r}.")
        try:
            checked_on = datetime.strptime(raw["on"], "%Y-%m-%d").date()
        except ValueError as err:
            raise CostDataError(f"{context}: checked.on {raw['on']!r} is not a YYYY-MM-DD date.") from err
        return cls(checked_by=raw["by"], checked_on=checked_on, what_was_checked=raw["what"])


@dataclass(frozen=True)
class Authorship:
    """Who set a value or entered a source (`author`), with the person's check when the author is an AI checked by them.

    A value rated `ai_checked_by_human` names who checked it, so the claim can be attributed; the other authors carry
    no check.
    """

    author: EvidenceAuthor
    checked: Optional[HumanCheck]

    @classmethod
    def from_json(cls, raw: Mapping[str, Any], context: str) -> "Authorship":
        """Read `author` and `checked` from a data-file row or a registry entry.

        Example: ``{"author": "ai_checked_by_human", "checked": {"by": "...", "on": "2027-01-15", "what": "..."}}`` is
        admissible; the same author without the block is refused, as is a block beside the author `ai`.

        Args:
            raw: The raw JSON object of the row or entry.
            context: Its location, quoted in the error.

        Returns:
            The author, with the parsed check for `ai_checked_by_human` and None otherwise.

        Raises:
            CostDataError: If `author` is missing or unknown, `ai_checked_by_human` has no complete `checked` block, or
                another author carries one.
        """
        author = EvidenceAuthor.from_field(raw, "author", context)
        checked_raw = raw.get("checked")
        if author == EvidenceAuthor.AI_CHECKED_BY_HUMAN:
            if checked_raw is None:
                raise CostDataError(f"{context}: author ai_checked_by_human needs a checked block {{by, on, what}} written by the person who checked the value.")
            return cls(author=author, checked=HumanCheck.from_json(checked_raw, context))
        if checked_raw is not None:
            raise CostDataError(f"{context}: a checked block belongs to author ai_checked_by_human only, not {author.value!r}.")
        return cls(author=author, checked=None)


@dataclass
class SourceEntry:
    """One publication, standard, statute or estimate that a datapoint may cite.

    `kind` classifies the evidence (see `SourceRegistry.SOURCE_KINDS`), and `retrieved` is the date the staleness check
    compares against. `url` may be absent only when `notes` explains why (a printed standard, internal project data).
    `authorship` says who entered the entry and its citation.
    """

    source_id: str
    citation: str
    url: Optional[str]
    publication_year: int
    retrieved: str
    kind: str
    authorship: Authorship
    notes: Optional[str] = None

    def to_resolved(self) -> ResolvedSource:
        """Return this entry as the `ResolvedSource` shape that provenance reports and the audit use.

        `ResolvedSource` lives in `provenance.py` so those consumers need not import the data layer.
        """
        return ResolvedSource(
            source_id=self.source_id,
            citation=self.citation,
            url=self.url,
            publication_year=self.publication_year,
            retrieved=self.retrieved,
            kind=self.kind,
            notes=self.notes,
        )


@dataclass(frozen=True)
class EvidenceStatement:
    """What one list of sources says about the values it covers: the evidence class, the author and the band basis.

    A row states one for all its values beside `source_ids`; a row whose fields differ states one per field under
    `field_sources`. Example: ``{"source_ids": ["src_ai_estimates"], "evidence_class": "judgement", "author": "ai",
    "band_basis": "judgement"}``. `band_basis` is None where the statement covers no band.
    """

    source_ids: Tuple[str, ...]
    evidence_class: EvidenceClass
    authorship: Authorship
    band_basis: Optional[BandBasis]

    @classmethod
    def from_json(cls, raw: Mapping[str, Any], context: str) -> "EvidenceStatement":
        """Read a statement from a row or from one entry of its `field_sources`.

        `source_ids`, `evidence_class` and `author` are mandatory; `band_basis` is read when present, and the caller
        decides whether the values it covers need one (`RowEvidence.from_row`).

        Args:
            raw: The raw JSON object holding the statement.
            context: Its location, quoted in the error.

        Returns:
            The parsed statement.

        Raises:
            CostDataError: If `source_ids` is missing or empty, the class, author or band basis is missing or unknown,
                or the author `ai_checked_by_human` has no complete `checked` block.
        """
        raw_ids = raw.get("source_ids")
        if raw_ids is None:
            raise CostDataError(f"{context} has no source_ids — unsourced datapoints are not admissible (§3.10).")
        if not isinstance(raw_ids, list) or not all(isinstance(item, str) and item.strip() for item in raw_ids):
            raise CostDataError(f"{context}: source_ids must be a list of non-empty strings, got {raw_ids!r}.")
        source_ids = tuple(raw_ids)
        if not source_ids:
            raise CostDataError(f"{context} has no source_ids — unsourced datapoints are not admissible (§3.10).")
        return cls(
            source_ids=source_ids,
            evidence_class=EvidenceClass.from_field(raw, "evidence_class", context),
            authorship=Authorship.from_json(raw, context),
            band_basis=BandBasis.from_field(raw, "band_basis", context) if raw.get("band_basis") is not None else None,
        )

    def check_sources(self, sources: List[SourceEntry], context: str) -> None:
        """Refuse a statement whose class its resolved sources cannot back.

        A `field_data` value must cite at least one source of kind FIELD_DATA, the registry entry that holds the
        aggregate; every other class only needs the registered sources `SourceRegistry.resolve` already demands.

        Args:
            sources: The registry entries of `source_ids`, resolved.
            context: The location of the statement, quoted in the error.

        Raises:
            CostDataError: If the class is `field_data` and no source is of kind FIELD_DATA.
        """
        if self.evidence_class == EvidenceClass.FIELD_DATA and not any(source.kind == "FIELD_DATA" for source in sources):
            raise CostDataError(f"{context}: evidence_class field_data needs a source of kind FIELD_DATA, but it cites {[source.source_id for source in sources]}.")


@dataclass(frozen=True)
class RowEvidence:
    """The evidence statements of one data-file row: the row's own, and one per field its `field_sources` names.

    A field without an entry in `field_sources` is covered by the row's statement. Every field that holds a band
    (a minimum unequal to its maximum) must have a `band_basis` in the statement that covers it.
    """

    row: EvidenceStatement
    fields: Mapping[str, EvidenceStatement]

    #: Keys of a row that state evidence, not a value; they are not searched for bands.
    STATEMENT_KEYS: ClassVar[FrozenSet[str]] = frozenset({"source_ids", "field_sources", "evidence_class", "author", "band_basis", "checked", "price_scope"})

    @classmethod
    def from_row(cls, raw: Mapping[str, Any], context: str) -> "RowEvidence":
        """Read and check the evidence statements of one data-file row.

        Example: a device row with ``"field_sources": {"specific_investment": {"source_ids": [...], "evidence_class":
        "judgement", "author": "human", "band_basis": "judgement"}}`` gets that statement for its price and the row's
        own for every other field.

        Args:
            raw: The raw JSON object of the row.
            context: Its location, quoted in the errors.

        Returns:
            The row's statement and the per-field statements.

        Raises:
            CostDataError: If a statement is incomplete or invalid (`EvidenceStatement.from_json`), an entry of
                `field_sources` is not an object, or a field holding a band is covered by a statement without
                `band_basis`.
        """
        field_statements: Dict[str, EvidenceStatement] = {}
        for field_name, field_raw in (raw.get("field_sources") or {}).items():
            field_context = f"{context}.field_sources.{field_name}"
            if not isinstance(field_raw, dict):
                raise CostDataError(f"{field_context} must be an object {{source_ids, evidence_class, author[, band_basis]}}, got {field_raw!r}.")
            field_statements[field_name] = EvidenceStatement.from_json(field_raw, field_context)
        evidence = cls(row=EvidenceStatement.from_json(raw, context), fields=field_statements)
        for field_name in cls.banded_fields(raw):
            if evidence.statement_for(field_name).band_basis is None:
                where = f"field_sources.{field_name}" if field_name in field_statements else "the row"
                raise CostDataError(f"{context}: {field_name} is a band (min != max), so {where} must state band_basis.")
        return evidence

    @staticmethod
    def banded_fields(raw: Mapping[str, Any]) -> List[str]:
        """Return the top-level fields of a row that hold a band whose minimum differs from its maximum, in row order.

        A band is an object with the keys `min`, `best_estimate` and `max`, at any depth of the field: the device price
        ``"specific_investment": {"value": {"min": 1100, "best_estimate": 1500, "max": 2100}}`` makes
        `specific_investment` banded, an exact ``"maintenance_rate_per_year": 0.015`` does not. The statement keys
        are skipped.

        Args:
            raw: The raw JSON object of the row.

        Returns:
            The names of the banded fields.
        """
        return [key for key, value in raw.items() if key not in RowEvidence.STATEMENT_KEYS and RowEvidence.holds_band(value)]

    @staticmethod
    def holds_band(value: Any) -> bool:
        """Return whether a JSON value is, or contains at any depth, a band whose minimum differs from its maximum.

        A band is an object `UncertainValue.from_json` parses as one. Example: ``{"min": 1, "best_estimate": 2, "max":
        3}`` and ``[{"value": {"min": 1, "best_estimate": 2, "max": 3}}]`` hold a band; ``{"min": 2, "best_estimate": 2,
        "max": 2}`` and ``2`` do not.

        Args:
            value: Any parsed JSON value.

        Returns:
            True if a band with min != max is found.
        """
        if isinstance(value, dict):
            try:
                band = UncertainValue.from_json(value)
            except ValueError:
                # Not a band itself (a device price's {"value", "per_unit"}, a scheme's condition tree): search inside.
                return any(RowEvidence.holds_band(child) for child in value.values())
            return band.minimum != band.maximum
        if isinstance(value, list):
            return any(RowEvidence.holds_band(child) for child in value)
        return False

    def statement_for(self, field_name: str) -> EvidenceStatement:
        """Return the statement that covers one field: its own under `field_sources`, else the row's."""
        return self.fields.get(field_name, self.row)

    def field_source_ids(self) -> Dict[str, Tuple[str, ...]]:
        """Return the source ids of each field that has a statement of its own, keyed by field name."""
        return {field_name: statement.source_ids for field_name, statement in self.fields.items()}


class SourceRegistry:
    """One loaded `sources.json` file: the id-to-entry index, its validation, and the set of ids resolved so far.

    After a load it names the sources a result rests on (`referenced_ids`), the entries nothing cites (`orphaned_ids`)
    and those whose retrieval date is too old (`stale_ids`). It is mutable and per load, so it must not be shared
    between independently loaded databases.
    """

    #: Admissible source kinds. FIELD_DATA is an aggregate over the costs of completed projects, delivered under a data
    #: agreement and shown without the name of the party that delivered it.
    SOURCE_KINDS = (
        "MARKET_SURVEY",
        "STANDARD",
        "STATUTE",
        "MANUFACTURER",
        "LITERATURE",
        "PROJECT_DATA",
        "EXPERT_ESTIMATE",
        "FIELD_DATA",
    )

    def __init__(self, entries: Dict[str, SourceEntry], file_name: str) -> None:
        """Create a registry; use :meth:`load` instead of calling this directly.

        `file_name` is used in error messages. The reference set starts empty.
        """
        self.entries = entries
        self.file_name = file_name
        self._referenced: set = set()

    @classmethod
    def load(cls, path: str) -> "SourceRegistry":
        """Load and validate a `sources.json` file.

        Id, citation, publication year, retrieval date, a known `kind` and an `author` are mandatory, and an entry
        without a url must explain the absence in `notes`. An entry of author `ai_checked_by_human` needs a `checked`
        block, as a value does.

        Args:
            path: Path to a `sources.json` file.

        Returns:
            A fresh registry with an empty reference set.

        Raises:
            CostDataError: If an entry lacks a mandatory field, declares an unknown kind or author, has neither a url
                nor notes, or states `ai_checked_by_human` without a complete `checked` block.
        """
        with open(path, encoding="utf-8") as file:
            raw = json.load(file)
        entries: Dict[str, SourceEntry] = {}
        for item in raw.get("sources", []):
            for mandatory in ("id", "citation", "publication_year", "retrieved", "kind"):
                if mandatory not in item or item[mandatory] in (None, ""):
                    if mandatory == "id" or item.get("id") is None:
                        raise CostDataError(f"Source entry without id in {path}: {item!r}")
                    raise CostDataError(f"Source {item['id']!r} in {path} misses mandatory field {mandatory!r}.")
            if item["kind"] not in cls.SOURCE_KINDS:
                raise CostDataError(f"Source {item['id']!r} has unknown kind {item['kind']!r}.")
            if item.get("url") in (None, "") and not item.get("notes"):
                raise CostDataError(f"Source {item['id']!r} has neither url nor notes explaining its absence.")
            entries[item["id"]] = SourceEntry(
                source_id=item["id"],
                citation=item["citation"],
                url=item.get("url"),
                publication_year=int(item["publication_year"]),
                retrieved=item["retrieved"],
                kind=item["kind"],
                authorship=Authorship.from_json(item, f"Source {item['id']!r} in {path}"),
                notes=item.get("notes"),
            )
        return cls(entries, os.path.basename(path))

    def resolve(self, source_ids: Tuple[str, ...], context: str) -> List[SourceEntry]:
        """Resolve source ids to entries and record them as referenced.

        Called once per data entry while the cost database is parsed.

        Args:
            source_ids: The ids a data entry declares; an empty tuple resolves to an empty list.
            context: Human-readable location of the citing entry, for the error message.

        Returns:
            The resolved entries, in the order given.

        Raises:
            CostDataError: If any id is not in this registry.
        """
        resolved = []
        for source_id in source_ids:
            if source_id not in self.entries:
                raise CostDataError(f"{context}: unknown source id {source_id!r} (not in {self.file_name}).")
            self._referenced.add(source_id)
            resolved.append(self.entries[source_id])
        return resolved

    def resolve_evidence(self, evidence: RowEvidence, context: str) -> List[SourceEntry]:
        """Resolve the sources of every statement of a row, record them as referenced and check each class against them.

        Called once per data-file row. A statement's class must be one its sources can back
        (`EvidenceStatement.check_sources`).

        Args:
            evidence: The row's statements, from `RowEvidence.from_row`.
            context: The location of the row, quoted in the errors.

        Returns:
            The resolved entries of all statements, each once, in the order first cited.

        Raises:
            CostDataError: If an id is not in this registry, or a class is not backed by its sources.
        """
        resolved: Dict[str, SourceEntry] = {}
        statements = [(context, evidence.row)] + [(f"{context}.field_sources.{field_name}", statement) for field_name, statement in evidence.fields.items()]
        for statement_context, statement in statements:
            sources = self.resolve(statement.source_ids, statement_context)
            statement.check_sources(sources, statement_context)
            resolved.update((source.source_id, source) for source in sources)
        return list(resolved.values())

    def referenced_ids(self) -> List[str]:
        """Return the ids this instance resolved, sorted; the audit's "sources used" table lists them."""
        return sorted(self._referenced)

    def orphaned_ids(self) -> List[str]:
        """Return the registry ids no data entry referenced, sorted.

        An orphan usually means a datapoint was deleted or re-sourced and its citation left behind. Meaningful only
        after a full database load.
        """
        return sorted(set(self.entries.keys()) - self._referenced)

    def stale_ids(self, reference_date: Optional[date] = None, max_age_days: int = 365) -> List[str]:
        """Return the ids whose `retrieved` date is older than the staleness threshold, sorted.

        Covers all entries, referenced or not; staleness is a warning, not a failure.

        Args:
            reference_date: "Today" for the comparison; defaults to the current date.
            max_age_days: Age in days above which an entry counts as stale.

        Returns:
            The stale ids, sorted.

        Raises:
            CostDataError: If an entry's `retrieved` field is not an ISO `YYYY-MM-DD` date.
        """
        reference = reference_date or date.today()
        stale = []
        for source_id, entry in self.entries.items():
            try:
                retrieved = datetime.strptime(entry.retrieved, "%Y-%m-%d").date()
            except ValueError as err:
                raise CostDataError(f"Source {source_id!r} has invalid retrieved date {entry.retrieved!r}.") from err
            if (reference - retrieved).days > max_age_days:
                stale.append(source_id)
        return sorted(stale)
