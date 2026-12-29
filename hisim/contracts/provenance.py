"""Immutable provenance record contracts shared between cost facts and the lifecycle cost engine.

`ParameterOrigin`, `Derivation`, `ParameterProvenance`, `StatedDataEntry` and `StatedProvenance` are plain data records
describing where a resolved cost input came from. The interning ledger (`ProvenanceLedger`) and report tree
(`ProvenanceReport`) remain in :mod:`hisim.economics.provenance`.
"""

from __future__ import annotations

import enum
import json
import re
from dataclasses import dataclass, replace
from typing import Any, ClassVar, Dict, Mapping, Optional, Tuple, Union

from hisim.contracts.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass, HumanCheck, PriceScope
from hisim.contracts.uncertainty import UncertainValue


class ParameterOrigin(str, enum.Enum):
    """Everything that can feed a number into the evaluation.

    A data-file entry, a per-field config override, a RenoVisor request field, a scenario overlay, an engine default, a
    simulation output, in-memory data and the legacy shim. The origin lets an explained value distinguish a published
    database price from an installer quote or a counterfactual sweep cell, and `requires_sources` derives from it
    whether a record must cite the source registry.
    """

    DATABASE_ENTRY = "DATABASE_ENTRY"
    CONFIG_OVERRIDE = "CONFIG_OVERRIDE"
    REQUEST = "REQUEST"
    SCENARIO_OVERLAY = "SCENARIO_OVERLAY"
    ENGINE_DEFAULT = "ENGINE_DEFAULT"
    SIMULATION_OUTPUT = "SIMULATION_OUTPUT"
    #: Data defined in Python instead of a catalog file: tests, worked examples and synthetic
    #: fixtures. No source registry stands behind it, so the record cites none and `detail` names
    #: the definition. Never used for shipped catalog data.
    IN_MEMORY_DEFINITION = "IN_MEMORY_DEFINITION"
    #: A value from the pre-catalog implementation kept by a migration shim: the retired §10.1 flat
    #: subsidy share, whose file's sources document the device price rather than the subsidy.
    #: Nothing records it any more; the origin stays so archived ledgers still load.
    LEGACY_MIGRATION_SHIM = "LEGACY_MIGRATION_SHIM"

    # Origins that legitimately carry no source ids:
    @property
    def requires_sources(self) -> bool:
        """Return whether a record of this origin must cite sources; all do except three exempt origins.

        Simulation outputs, in-memory data and legacy-shim values are exempt; each explains itself in `detail`
        instead. An engine default cites the registry entry that stands behind the engine's default table, like a
        data-file value. `ProvenanceLedger.record` enforces this.
        """
        return self not in (
            ParameterOrigin.SIMULATION_OUTPUT,
            ParameterOrigin.IN_MEMORY_DEFINITION,
            ParameterOrigin.LEGACY_MIGRATION_SHIM,
        )

    @property
    def requires_evidence(self) -> bool:
        """Return whether a record of this origin must state the evidence class and the author of its value.

        A data-file value (DATABASE_ENTRY) states them in the provenance block of its field, an engine default
        (ENGINE_DEFAULT) in the engine's default table (`hisim.economics.engine_defaults.EngineDefaults`); the other origins carry no
        rating. `ProvenanceLedger.record` enforces this.
        """
        return self in (ParameterOrigin.DATABASE_ENTRY, ParameterOrigin.ENGINE_DEFAULT)

    @property
    def takes_source_text(self) -> bool:
        """Return whether a record of this origin may cite its source in words (`ParameterProvenance.source_text`).

        Example: a heat pump's lifetime stated in a setup is a CONFIG_OVERRIDE whose source is "installer offer"; a
        price band the RenoVisor request carries is a REQUEST whose source is the request's own `source` text. These
        three origins are values HiSim did not source, so no registry entry stands behind them (D13). A data-file
        value and an engine default cite the registry, and the exempt origins explain themselves in `detail`.
        """
        return self in (ParameterOrigin.CONFIG_OVERRIDE, ParameterOrigin.REQUEST, ParameterOrigin.SCENARIO_OVERLAY)


@dataclass(frozen=True)
class Derivation:
    """The `derivation` object of a data file's provenance block, carried unread from the file into the ledger.

    A derivation states the arithmetic that reproduces a value from cited operands, for example a 2015 price times a
    construction price index. Its grammar and its recomputation are not checked yet; until they are, the object is
    kept as canonical JSON text (sorted keys), which keeps a ledger record hashable for interning and writes the
    object back unchanged.
    """

    canonical_json_text: str

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "Derivation":
        """Return the derivation of a parsed JSON object, e.g. ``{"expression": "a * b", "operands": {...}}``."""
        return cls(canonical_json_text=json.dumps(raw, sort_keys=True, ensure_ascii=False))

    def to_json(self) -> Dict[str, Any]:
        """Return the derivation as the JSON object it was read from (keys sorted)."""
        parsed: Dict[str, Any] = json.loads(self.canonical_json_text)
        return parsed


@dataclass(frozen=True)
class ParameterProvenance:
    """One interned, immutable record of a resolved input: parameter, value, origin and sources.

    `parameter` is a dotted path mirroring the data-file structure. `value` is an `UncertainValue` for money, a float
    for rates and lifetimes, or a string for categorical choices. `data_file` locates a DATABASE_ENTRY (file, entry
    key, valid-from year); `detail` carries the free-form explanation other origins need (an `override_source`, a
    request field name, a scenario id). Frozen and hashable, because interning keys a dict on the record.

    `source_ids` are ids of the source registries. `source_text` is the source of a value HiSim did not source, as its
    caller states it: an override's `override_source`, the `source` of a RenoVisor request's cost band, "existing-asset
    register". Only the origins of `ParameterOrigin.takes_source_text` carry one, and such a record carries no evidence
    class or author (D13). A ledger archived before step 3e of the cost provenance spec spells it as the source id
    ``inline:<text>`` instead; `from_json` reads that as written.

    `unit` is the unit of `value`, e.g. "EUR/kW" for a heat pump's specific investment, "a" for a service life, "1"
    for a dimensionless share or a count, `CALENDAR_YEAR_UNIT` for a calendar year, and None for a categorical value
    (a text such as a loan type or a yes/no answer); every numeric value has one (`ProvenanceLedger.record`).
    `evidence_class`, `author`, `band_basis` and
    `derivation` copy the provenance block of a database value's field, or the engine's statement for an engine
    default; a DATABASE_ENTRY and an ENGINE_DEFAULT record always state the class and the author, other origins leave
    all four None, as does a ledger archived before they were recorded.

    `request_pointer` is the RFC 6901 JSON Pointer of the calculation-request field a REQUEST value was read from, e.g.
    ``/home_inventory/building_config/general/construction_year``, so a reader can show the value where the user
    entered it. It is None for every other origin, and for a REQUEST value no single field states: a value the
    translator derives from several fields, or one a setup states without a calculation request. The record's
    `source_text` and `detail` then say where it came from.

    `request_stage` is, in a staged plan, the index of the stage whose calculation request `request_pointer` points
    into, e.g. 1 for a price band of the package stage 1 carries out; each stage of a plan is translated from a request
    of its own (`ProvenanceLedger.recording_stage`). It is None for a value without a pointer and for a pointer of a
    calculation priced alone, which has one request.

    `price_scope` says what a price HiSim sourced covers, e.g. INSTALLED for a heat pump's specific investment that
    includes labour, or for an envelope measure priced from the envelope cost overlay; it is None on every other
    record. `checked` is the person's signed check of a value an AI set, present exactly when `author` is
    AI_CHECKED_BY_HUMAN (`ProvenanceLedger.record`).
    """

    parameter: str  # dotted path, e.g. "devices_DE.HEAT_PUMP@2024.specific_investment"
    value: Union[UncertainValue, float, str]
    origin: ParameterOrigin
    data_file: Optional[str] = None  # file / entry key / valid_from_year for DATABASE_ENTRY
    source_ids: Tuple[str, ...] = ()
    detail: Optional[str] = None  # override_source text, request field name, scenario id, ...
    unit: Optional[str] = None
    evidence_class: Optional[EvidenceClass] = None
    author: Optional[EvidenceAuthor] = None
    band_basis: Optional[BandBasis] = None
    derivation: Optional[Derivation] = None
    source_text: Optional[str] = None
    request_pointer: Optional[str] = None
    request_stage: Optional[int] = None
    price_scope: Optional[PriceScope] = None
    checked: Optional[HumanCheck] = None

    #: The prefix by which a ledger archived before step 3e spelled a stated source as a source id, "inline:<text>".
    #: `ProvenanceLedger.record` refuses it in a new record; `from_json` keeps it in an archived one.
    ARCHIVED_INLINE_PREFIX: ClassVar[str] = "inline:"
    #: The unit of a calendar year, e.g. an installation year 2008 or a construction year 1985: a date on the calendar,
    #: not a duration ("a").
    CALENDAR_YEAR_UNIT: ClassVar[str] = "calendar year"
    #: An RFC 6901 JSON Pointer to a value below the document's root: reference tokens, each a "/" followed by
    #: characters in which "~" appears only in the escapes "~0" (a "~") and "~1" (a "/").
    JSON_POINTER: ClassVar["re.Pattern[str]"] = re.compile(r"(?:/(?:[^~/]|~[01])*)+")

    @classmethod
    def request_pointer_problem(cls, pointer: Optional[str], origin: ParameterOrigin) -> Optional[str]:
        """Return why a request pointer cannot stand beside a value of this origin, or None when it can.

        Example: ``/applicant/main_residence`` beside a REQUEST value is fine; the same pointer beside a CONFIG_OVERRIDE
        names a request field for a value the request did not state, and ``applicant.main_residence``, a dotted path,
        is no JSON Pointer. A missing pointer is always fine.

        Args:
            pointer: The pointer, or None.
            origin: The origin of the value it would stand beside.

        Returns:
            The problem in words, or None.
        """
        if pointer is None:
            return None
        if origin is not ParameterOrigin.REQUEST:
            return f"a request pointer ({pointer!r}) stands only beside a REQUEST value, not a {origin.value}"
        if cls.JSON_POINTER.fullmatch(pointer) is None:
            return f"the request pointer {pointer!r} is no RFC 6901 JSON Pointer below the request's root"
        return None

    @staticmethod
    def request_stage_problem(stage: Optional[int], pointer: Optional[str]) -> Optional[str]:
        """Return why a stage index cannot stand beside this request pointer, or None when it can.

        Example: stage 1 beside ``/package/measures/0/cost`` is fine; a stage beside no pointer names the request of a
        value that points into none, and -1 or 1.0 is no stage index. A missing stage is always fine.

        Args:
            stage: The index of the stage whose request the pointer points into, or None.
            pointer: The record's request pointer, or None.

        Returns:
            The problem in words, or None.
        """
        if stage is None:
            return None
        if pointer is None:
            return f"a request stage ({stage!r}) stands only beside a request pointer"
        if not isinstance(stage, int) or isinstance(stage, bool) or stage < 0:
            return f"the request stage {stage!r} is no stage index (an integer from 0)"
        return None

    @property
    def is_numeric(self) -> bool:
        """Whether the value is a number or a band, which needs a unit, rather than a categorical text, which has none.

        Example: a specific investment band or a service life of 18.0 is numeric; "ANNUITY" or "true" is not.
        """
        return isinstance(self.value, (UncertainValue, int, float)) and not isinstance(self.value, bool)

    def to_json(self) -> dict:
        """Serialize all sixteen fields for `cost_provenance.json`; bands go through `UncertainValue.to_json`, enums as their values."""
        value: Any = self.value
        if isinstance(value, UncertainValue):
            value = value.to_json()
        return {
            "parameter": self.parameter,
            "value": value,
            "origin": self.origin.value,
            "data_file": self.data_file,
            "source_ids": list(self.source_ids),
            "detail": self.detail,
            "unit": self.unit,
            "evidence_class": self.evidence_class.value if self.evidence_class is not None else None,
            "author": self.author.value if self.author is not None else None,
            "band_basis": self.band_basis.value if self.band_basis is not None else None,
            "derivation": self.derivation.to_json() if self.derivation is not None else None,
            "source_text": self.source_text,
            "request_pointer": self.request_pointer,
            "request_stage": self.request_stage,
            "price_scope": self.price_scope.value if self.price_scope is not None else None,
            "checked": self.checked.to_json() if self.checked is not None else None,
        }

    #: The source text of an override whose cost facts name no `override_source` (migration mode).
    OVERRIDE_WITHOUT_SOURCE: ClassVar[str] = "override without source (migration mode)"

    @classmethod
    def of_override(
        cls,
        subject: str,
        field_name: str,
        value: Union[UncertainValue, float],
        override_source: Optional[str],
        unit: str,
        stated: Optional["StatedProvenance"] = None,
    ) -> "ParameterProvenance":
        """Return the record of a value a subject's cost facts state in place of its device row.

        Example: a heat pump whose facts state ``lifetime_override_in_years=18`` with the source "installer offer" is
        recorded as ``HeatPump.lifetime_override_in_years`` = 18 a, CONFIG_OVERRIDE, with the source text "installer
        offer". Where the builder of the facts states where the value comes from (`ComponentCostFacts.stated_provenance`),
        that origin and source text are recorded instead: an envelope measure priced from a RenoVisor request's cost
        band is a REQUEST citing the band's `source`. The context resolution and the staged plan's service-life lookup
        build the same record, so both intern to one id.

        Args:
            subject: The cost subject the facts belong to.
            field_name: The override field of `ComponentCostFacts`, e.g. "lifetime_override_in_years".
            value: The value as the subject is priced with it: a euro band, a rate band, years or kilograms.
            override_source: The facts' `override_source`, or None; it is the record's detail unless `stated` has one.
            unit: The unit of the value, e.g. "EUR" or "a" (`ComponentCostFacts.OVERRIDE_UNITS`).
            stated: The origin the facts state for this field, or None for a value the setup states itself.

        Returns:
            The record, not yet interned.
        """
        if stated is not None:
            return stated.record(f"{subject}.{field_name}", value, unit, default_detail=override_source)
        return cls(
            parameter=f"{subject}.{field_name}",
            value=value,
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            detail=override_source,
            unit=unit,
            source_text=override_source if override_source and override_source.strip() else cls.OVERRIDE_WITHOUT_SOURCE,
        )

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "ParameterProvenance":
        """Rebuild one record written by :meth:`to_json`, also one written before the unit and the evidence were recorded.

        Example: an archived record ``{"parameter": "devices_DE.HEAT_PUMP@2024.specific_investment", "value": 1600,
        "origin": "DATABASE_ENTRY", "data_file": "...", "source_ids": ["src_capex_22"], "detail": null}`` comes back
        with `unit`, `evidence_class`, `author`, `band_basis`, `derivation`, `source_text`, `request_pointer`,
        `request_stage`, `price_scope` and `checked` None; a stated source an archived record spells as the source id
        ``inline:<text>`` stays that id. A value stored as a
        ``{"min", "best_estimate", "max"}`` object becomes an `UncertainValue`; a bare number comes back as a float,
        even if written from a degenerate band. No check of `ProvenanceLedger.record` is applied, so an archived
        record loads as it was written.

        Args:
            raw: One element of the `records` list of a stored ledger.

        Returns:
            The record.

        Raises:
            KeyError: If `parameter`, `value` or `origin` is missing.
            ValueError: If the origin, the class, the author or the band basis is not a member of its vocabulary.
        """
        stored_value = raw["value"]
        value: Union[UncertainValue, float, str] = (
            UncertainValue.from_json(stored_value)
            if isinstance(stored_value, dict) and {"min", "best_estimate", "max"} <= set(stored_value.keys())
            else stored_value
        )
        derivation = raw.get("derivation")
        return cls(
            parameter=raw["parameter"],
            value=value,
            origin=ParameterOrigin(raw["origin"]),
            data_file=raw.get("data_file"),
            source_ids=tuple(raw.get("source_ids", [])),
            detail=raw.get("detail"),
            unit=raw.get("unit"),
            evidence_class=EvidenceClass(raw["evidence_class"]) if raw.get("evidence_class") is not None else None,
            author=EvidenceAuthor(raw["author"]) if raw.get("author") is not None else None,
            band_basis=BandBasis(raw["band_basis"]) if raw.get("band_basis") is not None else None,
            derivation=Derivation.from_mapping(derivation) if derivation is not None else None,
            source_text=raw.get("source_text"),
            request_pointer=raw.get("request_pointer"),
            request_stage=raw.get("request_stage"),
            price_scope=PriceScope(raw["price_scope"]) if raw.get("price_scope") is not None else None,
            checked=HumanCheck.from_json(raw["checked"], raw["parameter"]) if raw.get("checked") is not None else None,
        )


@dataclass(frozen=True)
class StatedDataEntry:
    """A rated row of a HiSim data file the engine does not load itself, from which a caller priced a value.

    Example: the RenoVisor translator prices an external wall insulation without a cost block in the request from a row
    of `hisim/renovisor/envelope_cost_overlay.yaml` and states it as ``StatedDataEntry(data_file=
    "envelope_cost_overlay.yaml#IE.external_insulation[eps_rigid_board]", source_ids=("src_ai_estimates",),
    evidence_class=EvidenceClass.JUDGEMENT, author=EvidenceAuthor.AI, band_basis=BandBasis.JUDGEMENT,
    price_scope=PriceScope.INSTALLED)``. The value is recorded as a DATABASE_ENTRY with the row's location and rating,
    as a row of the cost database is, because HiSim sourced it; the caller resolved the source ids against the registry
    when it loaded the row.

    `data_file` locates the row, as `ParameterProvenance.data_file` does for a database row. `checked` is present
    exactly when the author is AI_CHECKED_BY_HUMAN; `band_basis` is stated exactly when the row's value is a band;
    `price_scope` says what a price covers and is None for any other value.
    """

    data_file: str
    source_ids: Tuple[str, ...]
    evidence_class: EvidenceClass
    author: EvidenceAuthor
    band_basis: Optional[BandBasis] = None
    checked: Optional[HumanCheck] = None
    price_scope: Optional[PriceScope] = None

    def __post_init__(self) -> None:
        """Refuse a row without its location or sources, and a check that does not match the author.

        Raises:
            ValueError: If `data_file` is empty, `source_ids` is empty or holds an empty id, or `checked` is given
                exactly when the author is not AI_CHECKED_BY_HUMAN.
        """
        object.__setattr__(self, "source_ids", tuple(self.source_ids))
        object.__setattr__(self, "evidence_class", EvidenceClass(self.evidence_class))
        object.__setattr__(self, "author", EvidenceAuthor(self.author))
        if not self.data_file.strip():
            raise ValueError("A stated data entry names the row it comes from (data_file).")
        if not self.source_ids or not all(source_id.strip() for source_id in self.source_ids):
            raise ValueError(f"The stated data entry {self.data_file!r} cites no source; a row HiSim sourced cites the registry.")
        if (self.checked is not None) != (self.author is EvidenceAuthor.AI_CHECKED_BY_HUMAN):
            raise ValueError(f"The stated data entry {self.data_file!r} carries the person's check exactly when its author is ai_checked_by_human.")

    def to_json(self) -> Dict[str, Any]:
        """Return the entry as `economic_inputs.json` stores it: its location, sources, class, author, band basis, check and price scope."""
        return {
            "data_file": self.data_file,
            "source_ids": list(self.source_ids),
            "evidence_class": self.evidence_class.value,
            "author": self.author.value,
            "band_basis": self.band_basis.value if self.band_basis is not None else None,
            "checked": self.checked.to_json() if self.checked is not None else None,
            "price_scope": self.price_scope.value if self.price_scope is not None else None,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "StatedDataEntry":
        """Rebuild an entry written by :meth:`to_json`.

        Raises:
            KeyError: If `data_file`, `source_ids`, `evidence_class` or `author` is missing.
            ValueError: As :meth:`__post_init__`, or for a value outside its vocabulary.
        """
        return cls(
            data_file=raw["data_file"],
            source_ids=tuple(raw["source_ids"]),
            evidence_class=EvidenceClass(raw["evidence_class"]),
            author=EvidenceAuthor(raw["author"]),
            band_basis=BandBasis(raw["band_basis"]) if raw.get("band_basis") is not None else None,
            checked=HumanCheck.from_json(raw["checked"], raw["data_file"]) if raw.get("checked") is not None else None,
            price_scope=PriceScope(raw["price_scope"]) if raw.get("price_scope") is not None else None,
        )


@dataclass(frozen=True)
class StatedProvenance:
    """Where a value its caller hands to the engine comes from: the origin and, for a stated value, its source in words.

    The builder of the evaluation inputs knows what the engine cannot: whether a subject's size is the size the
    simulation ran, a value a RenoVisor request carries or one a setup writes, and which source a request's price band
    names. It states that here, and the engine records the value with it (cost provenance spec §4.5, D13). Example: an
    external wall insulation priced from the request's band carries ``StatedProvenance(ParameterOrigin.REQUEST,
    source_text="materials.yaml measure_costs, IE")`` for its investment.

    `origin` is one of the origins that state a source in words (`ParameterOrigin.takes_source_text`), which need
    `source_text`; SIMULATION_OUTPUT, which states none and says in `detail` which output it is; or DATABASE_ENTRY for
    a value priced from a rated row of a HiSim data file the engine does not load itself, which `data_entry` describes
    and which states no source in words. `detail` is what a record says beside the value, e.g. which request field a
    value was read from. `request_pointer` is the JSON Pointer of that field in the calculation request, for a REQUEST
    value one field states (`ParameterProvenance`).

    A statement may cover more values than the one its pointer names: the count of a subject shares its size's
    statement, and a subsidy answer the statement of the field above it. Such a value is recorded without the pointer
    (`for_another_value`), since the pointer names the one field the statement was made for.
    """

    origin: ParameterOrigin
    source_text: Optional[str] = None
    detail: Optional[str] = None
    request_pointer: Optional[str] = None
    data_entry: Optional[StatedDataEntry] = None

    def __post_init__(self) -> None:
        """Refuse an origin the caller cannot state, a stated origin without its source, and a simulation output with one.

        Raises:
            ValueError: If the origin is an engine default, an in-memory definition or the legacy shim; if a
                DATABASE_ENTRY has no data entry or states a source in words, or another origin has a data entry; if
                an origin of `takes_source_text` has no source text; if a SIMULATION_OUTPUT has a source text or no
                detail; or if the request pointer is no JSON Pointer or stands beside another origin than REQUEST.
        """
        origin = ParameterOrigin(self.origin)
        object.__setattr__(self, "origin", origin)
        pointer_problem = ParameterProvenance.request_pointer_problem(self.request_pointer, origin)
        if pointer_problem is not None:
            raise ValueError(f"A stated value: {pointer_problem}.")
        if (self.data_entry is not None) != (origin is ParameterOrigin.DATABASE_ENTRY):
            raise ValueError("A stated value names the data row it was priced from (data_entry) exactly when its origin is DATABASE_ENTRY.")
        if origin is ParameterOrigin.DATABASE_ENTRY:
            if self.source_text is not None:
                raise ValueError("A stated DATABASE_ENTRY cites the registry through its data entry, not a source in words.")
        elif origin.takes_source_text:
            if not (self.source_text and self.source_text.strip()):
                raise ValueError(f"A stated {origin.value} value needs the source its caller states in words (source_text).")
        elif origin is ParameterOrigin.SIMULATION_OUTPUT:
            if self.source_text is not None or not (self.detail and self.detail.strip()):
                raise ValueError("A SIMULATION_OUTPUT states no source text; its detail says which output it is.")
        else:
            raise ValueError(
                f"A caller cannot state the origin {origin.value}: only {[o.value for o in ParameterOrigin if o.takes_source_text]}, "
                "SIMULATION_OUTPUT and DATABASE_ENTRY with its data entry describe a value the caller hands to the engine."
            )

    def record(
        self, parameter: str, value: Union[UncertainValue, float, str], unit: Optional[str], default_detail: Optional[str] = None
    ) -> ParameterProvenance:
        """Return the record of one value with this origin, e.g. ``external_insulation.size`` = 120 m2, REQUEST.

        Args:
            parameter: The dotted path the value is recorded under.
            value: The value as the engine uses it.
            unit: Its unit, or None.
            default_detail: The record's detail where this statement has none, e.g. the facts' `override_source`.

        Returns:
            The record, not yet interned: for a DATABASE_ENTRY with the data entry's location, sources, class, author,
            band basis, check and price scope; for every other origin with no evidence class or author, since HiSim did not source
            the value.
        """
        entry = self.data_entry
        if entry is not None:
            return ParameterProvenance(
                parameter=parameter,
                value=value,
                origin=self.origin,
                data_file=entry.data_file,
                source_ids=entry.source_ids,
                detail=self.detail if self.detail is not None else default_detail,
                unit=unit,
                evidence_class=entry.evidence_class,
                author=entry.author,
                band_basis=entry.band_basis,
                checked=entry.checked,
                price_scope=entry.price_scope,
            )
        return ParameterProvenance(
            parameter=parameter,
            value=value,
            origin=self.origin,
            detail=self.detail if self.detail is not None else default_detail,
            unit=unit,
            source_text=self.source_text,
            request_pointer=self.request_pointer,
        )

    def for_another_value(self) -> "StatedProvenance":
        """Return this statement for a value other than the one field it names: the same, without the request pointer.

        Example: the size of an envelope subject is the area the request states at
        ``/home_inventory/building_config/envelope_details/facade/area_in_m2``; its count of 1 shares the statement but
        is not that field, so it is recorded with this copy and no pointer. A statement without a pointer is returned
        as it is.
        """
        return self if self.request_pointer is None else replace(self, request_pointer=None)

    def to_json(self) -> Dict[str, Any]:
        """Return the statement as stored in `economic_inputs.json`: ``{"origin", "source_text", "detail", "request_pointer"}``.

        A DATABASE_ENTRY adds its `data_entry` (:meth:`StatedDataEntry.to_json`); the other origins write the four keys
        only, so every file written before data entries could be stated reads and writes back unchanged.
        """
        raw: Dict[str, Any] = {"origin": self.origin.value, "source_text": self.source_text, "detail": self.detail, "request_pointer": self.request_pointer}
        if self.data_entry is not None:
            raw["data_entry"] = self.data_entry.to_json()
        return raw

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "StatedProvenance":
        """Rebuild a statement written by :meth:`to_json`.

        Raises:
            KeyError: If `origin` is missing.
            ValueError: As :meth:`__post_init__`, or for an unknown origin.
        """
        return cls(
            origin=ParameterOrigin(raw["origin"]),
            source_text=raw.get("source_text"),
            detail=raw.get("detail"),
            request_pointer=raw.get("request_pointer"),
            data_entry=StatedDataEntry.from_json(raw["data_entry"]) if raw.get("data_entry") is not None else None,
        )
