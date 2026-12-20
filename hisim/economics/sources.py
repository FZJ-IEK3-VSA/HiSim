"""The source registry `sources.json`, the evidence statements of the data files, and their validation.

Every datapoint in a data directory (`cost_database/`, `subsidy_catalog/`) must cite at least one registry entry, and
an unknown id fails at load time, so every value can be traced to a citation ("no unsourced numbers"). An
honestly labelled guess (`kind: EXPERT_ESTIMATE`) is admissible. The registry also records which ids were resolved, for
the orphan and staleness checks and the "sources used" tables.

Every value also states what kind of evidence stands behind it (`EvidenceClass`), who set it (`EvidenceAuthor`) and,
where it is a band, what the band rests on (`BandBasis`); the vocabularies are in `evidence_vocabulary.py`. A row of
the device, energy price, escalation and allocation files states this per field, in one provenance block per field
under `provenance` (`FieldEvidence`); a CO2 path, a tariff contract and a subsidy scheme state it once for the row
(`RowEvidence`). Both refuse a missing, unknown or misplaced statement.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple, Union

from hisim.economics.catalog_entries import CostDataError
from hisim.economics.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass
from hisim.economics.provenance import Derivation, ResolvedSource
from hisim.economics.uncertainty import UncertainValue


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

    def to_json(self) -> Dict[str, str]:
        """Return the block as a file states it, the inverse of :meth:`from_json`: ``{"by", "on", "what"}``."""
        return {"by": self.checked_by, "on": self.checked_on.isoformat(), "what": self.what_was_checked}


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

    def to_json(self) -> Dict[str, Any]:
        """Return `author` and, for `ai_checked_by_human`, `checked`, as a row states them; the inverse of :meth:`from_json`."""
        raw: Dict[str, Any] = {"author": self.author.value}
        if self.checked is not None:
            raw["checked"] = self.checked.to_json()
        return raw


@dataclass
class SourceEntry:
    """One publication, standard, statute or estimate that a datapoint may cite.

    `kind` classifies the evidence (see `SourceRegistry.SOURCE_KINDS`), and `retrieved` is the date the staleness check
    compares against. `url` may be absent only when `notes` explains why (a printed standard, internal project data).
    `authorship` says who entered the entry and its citation. `estimate_batch` names the batch file of an AI estimate
    entry, ``estimates/<estimate_batch>.json`` beside the registry (`estimate_batches.EstimateBatch`); it is None on
    every other entry.
    """

    source_id: str
    citation: str
    url: Optional[str]
    publication_year: int
    retrieved: str
    kind: str
    authorship: Authorship
    notes: Optional[str] = None
    estimate_batch: Optional[str] = None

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

    A provenance block states one for one field: ``"provenance": {"service_life_in_years": {"evidence_class":
    "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]}}``. A CO2 path, a tariff contract and a subsidy
    scheme state one for the whole row, beside their other keys. `band_basis` is None where the statement covers no
    band. `derivation`, optional, is the arithmetic that reproduces the value; it is carried into the ledger unread.
    """

    source_ids: Tuple[str, ...]
    evidence_class: EvidenceClass
    authorship: Authorship
    band_basis: Optional[BandBasis]
    derivation: Optional[Derivation] = None

    @classmethod
    def from_json(cls, raw: Mapping[str, Any], context: str) -> "EvidenceStatement":
        """Read a statement from a provenance block or from a row that states one for all its values.

        `source_ids`, `evidence_class` and `author` are mandatory; `band_basis` and `derivation` are read when present,
        and the caller decides whether the values the statement covers need a band basis (`FieldEvidence.from_row`,
        `RowEvidence.from_row`).

        Args:
            raw: The raw JSON object holding the statement.
            context: Its location, quoted in the error.

        Returns:
            The parsed statement.

        Raises:
            CostDataError: If `source_ids` is missing or empty, the class, author or band basis is missing or unknown,
                the author `ai_checked_by_human` has no complete `checked` block, or `derivation` is not an object.
        """
        raw_ids = raw.get("source_ids")
        if raw_ids is None:
            raise CostDataError(f"{context} has no source_ids — unsourced datapoints are not admissible (§3.10).")
        if not isinstance(raw_ids, list) or not all(isinstance(item, str) and item.strip() for item in raw_ids):
            raise CostDataError(f"{context}: source_ids must be a list of non-empty strings, got {raw_ids!r}.")
        source_ids = tuple(raw_ids)
        if not source_ids:
            raise CostDataError(f"{context} has no source_ids — unsourced datapoints are not admissible (§3.10).")
        derivation_raw = raw.get("derivation")
        if derivation_raw is not None and not isinstance(derivation_raw, dict):
            raise CostDataError(f"{context}: derivation must be an object, got {derivation_raw!r}.")
        return cls(
            source_ids=source_ids,
            evidence_class=EvidenceClass.from_field(raw, "evidence_class", context),
            authorship=Authorship.from_json(raw, context),
            band_basis=BandBasis.from_field(raw, "band_basis", context) if raw.get("band_basis") is not None else None,
            derivation=Derivation.from_mapping(derivation_raw) if derivation_raw is not None else None,
        )

    def to_json(self) -> Dict[str, Any]:
        """Return the statement as a row states it beside its values, the inverse of :meth:`from_json`.

        Example: ``{"source_ids": ["src_x"], "evidence_class": "judgement", "author": "human"}``; `band_basis` and
        `derivation` appear only when stated, as in the data files.

        Returns:
            The statement's keys.
        """
        raw: Dict[str, Any] = {"source_ids": list(self.source_ids), "evidence_class": self.evidence_class.value, **self.authorship.to_json()}
        if self.band_basis is not None:
            raw["band_basis"] = self.band_basis.value
        if self.derivation is not None:
            raw["derivation"] = self.derivation.to_json()
        return raw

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
    """The one evidence statement of a row whose values share it: a CO2 path, a tariff contract, a subsidy scheme.

    Each of these rows is one priced object that one source sets as a whole: one carbon price series, one supplier's
    offer, one legal act. The statement stands beside the row's other keys; a row that holds a band (a minimum unequal
    to its maximum) anywhere must state its `band_basis`.
    """

    statement: EvidenceStatement

    #: Keys of a row that state evidence, not a value; they are not searched for bands.
    STATEMENT_KEYS: ClassVar[FrozenSet[str]] = frozenset({"source_ids", "evidence_class", "author", "band_basis", "checked", "derivation"})

    #: Keys that hold per-field statements, which a row of this kind must not carry.
    PER_FIELD_KEYS: ClassVar[FrozenSet[str]] = frozenset({"provenance", "field_sources"})

    @classmethod
    def from_row(cls, raw: Mapping[str, Any], context: str) -> "RowEvidence":
        """Read and check the evidence statement of a row that states one for all its values.

        Example: a CO2 path ``{"points": {...}, "source_ids": ["src_nehs_ets2"], "evidence_class": "judgement",
        "author": "human"}``.

        Args:
            raw: The raw JSON object of the row.
            context: Its location, quoted in the errors.

        Returns:
            The row's statement.

        Raises:
            CostDataError: If the statement is incomplete or invalid (`EvidenceStatement.from_json`), the row carries
                `provenance` or `field_sources`, or it holds a band and states no `band_basis`.
        """
        per_field = sorted(cls.PER_FIELD_KEYS & set(raw.keys()))
        if per_field:
            raise CostDataError(f"{context}: {per_field} states evidence per field, but this row states one statement for all its values beside source_ids.")
        evidence = cls(statement=EvidenceStatement.from_json(raw, context))
        banded = cls.banded_fields(raw)
        if banded and evidence.statement.band_basis is None:
            raise CostDataError(f"{context}: {banded[0]} is a band (min != max), so the row must state band_basis.")
        if not banded and evidence.statement.band_basis is not None:
            raise CostDataError(f"{context}: band_basis is stated, but the row holds no band (min != max).")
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

    def located_statements(self, context: str) -> List[Tuple[str, EvidenceStatement]]:
        """Return the row's statement with its location, the form `SourceRegistry.resolve_evidence` resolves."""
        return [(context, self.statement)]


@dataclass(frozen=True)
class FieldEvidence:
    """The provenance blocks of one data-file row: one evidence statement per field a calculation reads.

    The blocks stand under the row's `provenance` key, keyed by the field's name in the file. The caller names the
    fields that need a block (for a device row `catalog_entries.DeviceEntry.provenance_keys`), and every one of them
    must have one, whether the row states the field's value or leaves it to the loader's default, because the default
    enters the calculation as a stated value does. A block for any other field, a row-level statement and the
    retired `field_sources` are refused, so a row states each field's evidence once and in one place. A block states
    `band_basis` exactly when its field holds a band.
    """

    fields: Mapping[str, EvidenceStatement]

    #: Keys of a provenance block; any other key is refused, so a misspelt `band_basis` cannot pass unread.
    BLOCK_KEYS: ClassVar[FrozenSet[str]] = frozenset({"source_ids", "evidence_class", "author", "checked", "band_basis", "derivation"})

    #: Row-level keys that a row with provenance blocks must not carry: the statement belongs to each field.
    ROW_LEVEL_KEYS: ClassVar[FrozenSet[str]] = frozenset({"source_ids", "evidence_class", "author", "checked", "band_basis", "derivation", "field_sources"})

    @classmethod
    def from_row(cls, raw: Mapping[str, Any], field_names: Sequence[str], context: str) -> "FieldEvidence":
        """Read and check the provenance block of every named field of one row.

        Example: an energy price row needs ``"provenance": {"working_price_in_euro_per_kwh": {"evidence_class":
        "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"]}, ...}`` with one
        block for each of its fields.

        Args:
            raw: The raw JSON object of the row.
            field_names: The fields that need a block, by their name in the file.
            context: The location of the row, quoted in the errors.

        Returns:
            The statement of each named field, in the order of `field_names`.

        Raises:
            CostDataError: If the row carries a row-level statement or `field_sources`, has no `provenance` object, a
                named field has no block, a block names a field that is not named, a block is not an object or has an
                unknown key, a statement is incomplete or invalid (`EvidenceStatement.from_json`), or a block's
                `band_basis` is missing on a field that holds a band or stated on one that holds none.
        """
        row_level = sorted(cls.ROW_LEVEL_KEYS & set(raw.keys()))
        if row_level:
            raise CostDataError(f"{context}: {row_level} stand at row level; each field states its evidence in its own block under provenance.")
        blocks = raw.get("provenance")
        if not isinstance(blocks, dict):
            raise CostDataError(f"{context} has no provenance object with one block per field, got {blocks!r}.")
        missing = [field_name for field_name in field_names if field_name not in blocks]
        if missing:
            raise CostDataError(f"{context}: provenance has no block for {missing}; every field a calculation reads needs one.")
        unknown = sorted(set(blocks.keys()) - set(field_names))
        if unknown:
            raise CostDataError(f"{context}: provenance names {unknown}, which are not fields of this row (fields: {list(field_names)}).")
        statements: Dict[str, EvidenceStatement] = {}
        for field_name in field_names:
            statements[field_name] = cls.block_statement(blocks[field_name], raw.get(field_name), f"{context}.provenance.{field_name}")
        return cls(fields=statements)

    @staticmethod
    def block_statement(block: Any, field_value: Any, context: str) -> EvidenceStatement:
        """Read one provenance block and check its band basis against the value of its field.

        Example: the block ``{"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids":
        ["src_ai_estimates"]}`` is admissible for ``{"min": 0.3, "best_estimate": 0.35, "max": 0.42}`` and refused for
        the exact value ``0.35``, which has no band to rest on anything.

        Args:
            block: The block as it stands in the file.
            field_value: The value of the block's field in the row, None if the row leaves it to the default.
            context: The location of the block, quoted in the errors.

        Returns:
            The block's statement.

        Raises:
            CostDataError: If the block is not an object, has a key outside `BLOCK_KEYS`, is incomplete or invalid, or
                its `band_basis` is missing for a banded value or stated for a value without a band.
        """
        if not isinstance(block, dict):
            raise CostDataError(f"{context} must be an object {{evidence_class, author, source_ids[, band_basis, derivation]}}, got {block!r}.")
        unknown = sorted(set(block.keys()) - FieldEvidence.BLOCK_KEYS)
        if unknown:
            raise CostDataError(f"{context}: unknown keys {unknown} (a block holds {sorted(FieldEvidence.BLOCK_KEYS)}).")
        statement = EvidenceStatement.from_json(block, context)
        is_banded = RowEvidence.holds_band(field_value)
        if is_banded and statement.band_basis is None:
            raise CostDataError(f"{context}: the field is a band (min != max), so its block must state band_basis.")
        if not is_banded and statement.band_basis is not None:
            raise CostDataError(f"{context}: band_basis is stated, but the field holds no band (min != max).")
        return statement

    def statement_for(self, field_name: str) -> EvidenceStatement:
        """Return the statement of one field, by its name in the file.

        Raises:
            CostDataError: If the field has no block.
        """
        if field_name not in self.fields:
            raise CostDataError(f"No provenance block for {field_name!r} (blocks: {list(self.fields)}).")
        return self.fields[field_name]

    def located_statements(self, context: str) -> List[Tuple[str, EvidenceStatement]]:
        """Return every block's statement with its location, the form `SourceRegistry.resolve_evidence` resolves."""
        return [(f"{context}.provenance.{field_name}", statement) for field_name, statement in self.fields.items()]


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

    #: Pattern of a valid `estimate_batch` stem (`YYYY-MM-DD_<slug>`), shared with `EstimateBatch.NAME_PATTERN`.
    ESTIMATE_BATCH_NAME_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"(\d{4}-\d{2}-\d{2})_[a-z0-9]+(_[a-z0-9]+)*")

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
        block, as a value does. `estimate_batch`, the name of an AI estimate's batch file, is admissible only on an
        entry of kind EXPERT_ESTIMATE and author `ai`; whether the file exists is the repository check's concern.

        Args:
            path: Path to a `sources.json` file.

        Returns:
            A fresh registry with an empty reference set.

        Raises:
            CostDataError: If an entry lacks a mandatory field, declares an unknown kind or author, has neither a url
                nor notes, states `ai_checked_by_human` without a complete `checked` block, or names an
                `estimate_batch` without being an AI estimate entry.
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
            authorship = Authorship.from_json(item, f"Source {item['id']!r} in {path}")
            estimate_batch = item.get("estimate_batch")
            if estimate_batch is not None:
                if item["kind"] != "EXPERT_ESTIMATE" or authorship.author != EvidenceAuthor.AI:
                    raise CostDataError(
                        f"Source {item['id']!r} names estimate_batch {estimate_batch!r}, which only an EXPERT_ESTIMATE entry of author ai may name."
                    )
                if not isinstance(estimate_batch, str) or not cls.ESTIMATE_BATCH_NAME_PATTERN.fullmatch(estimate_batch):
                    raise CostDataError(
                        f"Source {item['id']!r} has invalid estimate_batch {estimate_batch!r}; expected a batch name matching YYYY-MM-DD_<slug>."
                    )
            entries[item["id"]] = SourceEntry(
                source_id=item["id"],
                citation=item["citation"],
                url=item.get("url"),
                publication_year=int(item["publication_year"]),
                retrieved=item["retrieved"],
                kind=item["kind"],
                authorship=authorship,
                notes=item.get("notes"),
                estimate_batch=estimate_batch,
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

    def resolve_evidence(self, evidence: Union[RowEvidence, FieldEvidence], context: str) -> List[SourceEntry]:
        """Resolve the sources of every statement of a row, record them as referenced and check each class against them.

        Called once per data-file row, with its one statement or its provenance blocks. A statement's class must be
        one its sources can back (`EvidenceStatement.check_sources`).

        Args:
            evidence: The row's statements, from `RowEvidence.from_row` or `FieldEvidence.from_row`.
            context: The location of the row, quoted in the errors.

        Returns:
            The resolved entries of all statements, each once, in the order first cited.

        Raises:
            CostDataError: If an id is not in this registry, or a class is not backed by its sources.
        """
        resolved: Dict[str, SourceEntry] = {}
        for statement_context, statement in evidence.located_statements(context):
            sources = self.resolve(statement.source_ids, statement_context)
            statement.check_sources(sources, statement_context)
            resolved.update((source.source_id, source) for source in sources)
        return list(resolved.values())

    @staticmethod
    def resolve_together(
        cost_entries: Mapping[str, SourceEntry], subsidy_entries: Mapping[str, SourceEntry]
    ) -> Dict[str, SourceEntry]:
        """Return the entries of the cost database's and the subsidy catalogue's registries as one lookup by id.

        An evaluation's ledger cites ids of both registries: a device price cites `hisim/cost_database/sources.json`, a
        subsidy award `hisim/subsidy_catalog/sources.json`. Looking an id up in one mapping finds it in either. An id
        both registries hold is admitted when the two entries are equal and refused when they differ, because the
        citation shown for it would then depend on which registry was asked first.

        Example: ``resolve_together({"src_bgb_559": a}, {"src_kfw_358": b})`` is ``{"src_kfw_358": b, "src_bgb_559":
        a}``; with the same id and two different citations it raises.

        Args:
            cost_entries: The cost database's entries by id.
            subsidy_entries: The subsidy catalogue's entries by id, all of its registry or the ones its schemes cite.

        Returns:
            Every entry by id, the subsidy catalogue's first, then the cost database's in their order.

        Raises:
            CostDataError: If an id is in both with different content; the message names the id.
        """
        merged: Dict[str, SourceEntry] = dict(subsidy_entries)
        for source_id, entry in cost_entries.items():
            other = merged.get(source_id)
            if other is not None and other != entry:
                raise CostDataError(
                    f"Source id {source_id!r} is in the cost database's and the subsidy catalogue's sources.json with "
                    "different content; one id must name one source. Rename one of them or make the two entries equal."
                )
            merged[source_id] = entry
        return merged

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
