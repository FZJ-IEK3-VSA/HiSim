"""Hard errors raised while reading and checking an energy-system file.

An energy-system file describes a whole simulated household declaratively, and the
rule this package follows everywhere is that an inconsistency aborts the load instead
of being repaired, defaulted or skipped: a file that is wrong in any way must fail
loudly and early, before a single component object exists. Every such failure is
raised as an exception derived from :class:`EnergySystemError`, so an application that
wants to present file problems to a user can catch one class, while individual call
sites can still tell the failure modes apart by the error identifier each exception
carries.

Each failure mode has a stable identifier of the form ``EF-nn`` (collected in
:class:`EnergySystemErrorId`) so that documentation, tests and user reports can refer
to a condition by name rather than by a fragile message substring. Two rules apply to
every message built here: it names the offending element — the component name, the
group name or the dotted key path inside the document — and, whenever the set of
acceptable values is closed and known, it lists that set. The second rule is what
turns a rejection into a repair instruction, and it is the reason
:class:`EnergySystemCatalogueError` takes the alternatives as structured data rather than
leaving each call site to format them.

Four concrete classes derive from it, one per lifecycle stage that can reject a file:
:class:`EnergySystemFormatError` for everything decidable from the document alone,
:class:`EnergySystemBindingError` for what only the component classes can decide,
:class:`EnergySystemSizingError` for what only the sizing kernel can, and
:class:`EnergySystemWiringError` for what only the built components can. The split lets a
caller tell "this file is wrong" from "these classes are not ready yet" without reading the
message. The last is raised by the wiring rules of the setup rules from the :class:`WiringRefusal`
records the wiring writes, every fault of a build at once.
The structural rules of a file (``hisim/setup_rules/document.py``) report every fault of a
document at once as :class:`EnergySystemStructureError`, a format error that is also a setup-rule
violation. The binding rules and the sizing rules of the setup rules (``hisim/setup_rules/bindings.py``,
``sizing.py``) likewise raise every fault of a file at once, as :class:`EnergySystemClassBindingError`, a
binding error, and as :class:`EnergySystemSizingError`. All three derive from :class:`CatalogueViolation`,
which reads the identifier and the location of the first fault, as does :class:`EnergySystemImportsError`,
an assembly error that the assembly rules (``hisim/setup_rules/assemblies.py``) raise with every fault of a
file's imports. The rules refuse what the stages recorded as :class:`CatalogueRefusal` records:
:class:`WiringRefusal` from the wiring, :class:`ImportRefusal` from the expansion of imports.
"""

from __future__ import annotations

import difflib
import enum
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, Iterable, Optional, Pattern, Sequence, Tuple, Type, TypeVar, Union

from hisim.setup_rules.rule import SetupRuleViolation

if TYPE_CHECKING:
    from hisim.setup_rules.kinds import SetupKind
    from hisim.setup_rules.rule import Fault, RuleStage, Skip

#: The catalogue error a refusal is raised as (:meth:`CatalogueRefusal.error`).
CatalogueErrorT = TypeVar("CatalogueErrorT", bound="EnergySystemCatalogueError")


@enum.unique
class EnergySystemErrorId(enum.Enum):
    """The stable identifiers of every way an energy-system file can be rejected.

    The identifiers are grouped by the lifecycle stage that can first decide the
    condition: ``EF-0x`` for reading the document, ``EF-1x`` and ``EF-2x`` for the
    shape and the cross-references of component entries, ``EF-4x`` for sizing sources
    and ``EF-5x`` for the two constructs that switch components on and off, groups and
    variants. A stage never re-checks what an earlier stage already
    decided, and each identifier is raised from exactly one place in the code so that
    a message cannot drift between two implementations of the same rule.

    Three bands run past ten members and continue with letters rather than renumbering the
    ones already in use: ``EF-1A``/``EF-1B`` close the entry band with the two conditions
    a value in a ``config`` block can hit, ``EF-2A``/``EF-2B`` close the connection band with a
    tag name no enum knows and two participants claiming one control signal, ``EF-2C``/``EF-2D``
    refuse a feed or a wire written twice in one consumer's input list, which the structural rules
    find in the document without needing any class (``EF-25``/``EF-26`` refuse what the wiring
    plans twice, the expansion of bare items included), and ``EF-4A`` …
    ``EF-4H`` wrap the eight failure modes of the sizing
    kernel one-to-one, ``EF-4J`` its refusal of a group of fields its class sizes together stated
    only in part (a battery's capacity without its inverter power), with ``EF-4X`` for a kernel
    failure that matches none of them; ``EF-4K`` refuses a preparation phase that failed, which runs
    just before the sizing (``roadmap/preparation_phase_spec.md`` §4.3). The
    ``EF-6x`` band closes the list with the two ways writing a run record can fail, neither
    of which an author can cause: a record that is not fully concrete, and a re-execution
    that did not reproduce the record it was handed.

    The ``EF-7x`` band is the assemblies' (``assemblies_spec.md``, lean v1 of §13.1): ``EF-70`` …
    ``EF-72`` for reading and resolving an assembly file, ``EF-73`` for a construct v1 does not
    have (cut by D26, refused by name), ``EF-75`` for the library check (which lists every problem
    of a file at once, the unit problems among them under ``EF-78``/``EF-79``), ``EF-76``/``EF-77``
    for an import's parameters and constraints, ``EF-7A`` … ``EF-7H`` for the binding of ports
    (§3.3), ``EF-7J`` for a port that does not fit its assembly's members, ``EF-7K`` for circuit
    ends of different circuits, ``EF-7L`` for a carrier without exactly one provider or a provider
    without a consumer, ``EF-7P`` for an evaluation order that names one number twice or a record
    whose components do not stand in the sequence its import record states. Those are found by the
    expansion of imports, from the files alone. The wiring finds the rest, on the constructed
    components: ``EF-7M`` for a consuming output whose energy port carries another carrier, ``EF-7N``
    for a consuming output named that its meter's class declares no feed or more than one feed for
    (D30), ``EF-7S`` for an observer's selection, ``EF-7T`` for a flow counted twice, ``EF-7U`` for an
    actuation and ``EF-7V`` for a derived weight that reaches another kind's base weight. Each is a setup
    rule now (``hisim/setup_rules/assemblies.py``, ``wiring.py``), except ``EF-70`` and ``EF-73``, which the
    readers raise. The letters ``I`` and ``O`` are skipped, as they read like a one and a zero.

    The ``EF-Rx`` band is the odd one out and is described on
    :class:`EnergySystemRecordingError`: its subject is a Python setup and the two authored
    files that describe how that setup is probed, not an energy-system file. ``EF-R8`` is
    deliberately absent — the implementation specification reserves it for two simulation
    parameter files that normalise equal, which the fleet driver checks without raising.

    Not every member is reachable from the loader and the structural validator alone:
    the identifiers covering presets, config fields, ports and channels can only be
    decided once the component classes are imported, which happens in a later stage
    of the lifecycle. They are listed here nonetheless so that the catalogue lives in
    one place and no later stage has to invent an identifier that collides.
    """

    UNSUPPORTED_FORMAT = "EF-00"
    SCHEMA_VERSION = "EF-01"
    DUPLICATE_KEY = "EF-02"
    TOP_LEVEL_SHAPE = "EF-03"
    UNRESOLVABLE_PATH_VARIABLE = "EF-04"
    ABSOLUTE_PATH = "EF-05"
    WILDCARD_OR_RELATIVE_REFERENCE = "EF-06"
    MALFORMED_BLOCK = "EF-07"
    INVALID_NAME = "EF-08"
    METADATA_ON_A_PLAIN_RUN = "EF-09"
    CLASS_NOT_IMPORTABLE = "EF-10"
    PRESET_AND_CONSTRUCTOR = "EF-11"
    NO_CONFIGURATION_SOURCE = "EF-12"
    UNKNOWN_PRESET = "EF-13"
    MALFORMED_CONSTRUCTOR = "EF-14"
    UNKNOWN_CONSTRUCTOR = "EF-15"
    CONSTRUCTOR_ARGUMENT = "EF-16"
    UNKNOWN_CONFIG_FIELD = "EF-17"
    UNKNOWN_ENTRY_KEY = "EF-18"
    UNDECODABLE_VALUE = "EF-1A"
    AUTO_ON_CONCRETE_FIELD = "EF-1B"
    UNCLASSIFIABLE_INPUT_ITEM = "EF-19"
    UNKNOWN_SOURCE = "EF-20"
    UNKNOWN_OUTPUT_PORT = "EF-21"
    UNKNOWN_INPUT_PORT = "EF-22"
    NO_DECLARED_DEFAULTS = "EF-23"
    MIXED_INPUT_SPELLING = "EF-24"
    DUPLICATE_FEED = "EF-25"
    DUPLICATE_WIRE = "EF-26"
    NOT_AN_AGGREGATOR = "EF-27"
    NO_CHANNEL_MATCH = "EF-28"
    DISPATCH_RULE_VIOLATED = "EF-29"
    UNKNOWN_TAG = "EF-2A"
    AMBIGUOUS_DISPATCH_SIGNAL = "EF-2B"
    WRITTEN_DUPLICATE_FEED = "EF-2C"
    WRITTEN_DUPLICATE_WIRE = "EF-2D"
    PORT_TYPE_MISMATCH = "EF-30"
    UNCONNECTED_MANDATORY_INPUT = "EF-31"
    PORT_NAME_COLLISION = "EF-32"
    COMPONENT_CONSTRUCTION_FAILED = "EF-33"
    UNCONSUMED_SOURCE = "EF-34"
    UNMETERED_OUTPUT = "EF-35"
    UNKNOWN_SIZING_SOURCE = "EF-40"
    SIZING_FACT_MISMATCH = "EF-41"
    DISABLED_SIZING_SOURCE = "EF-42"
    FACT_NOT_READ = "EF-43"
    SIZING_UNPROVIDED = "EF-4A"
    SIZING_AMBIGUOUS = "EF-4B"
    SIZING_NOT_A_PROVIDER = "EF-4C"
    SIZING_NULL_VALUE = "EF-4D"
    SIZING_SHAPE_MISMATCH = "EF-4E"
    SIZING_FIELD_CYCLE = "EF-4F"
    SIZING_MANY_READ = "EF-4G"
    SIZING_DUPLICATE_NAME = "EF-4H"
    SIZING_STATED_IN_PART = "EF-4J"
    PREPARATION_FAILED = "EF-4K"
    SIZING_FAILED = "EF-4X"
    NESTED_GROUP = "EF-50"
    COMPONENT_IN_TWO_GROUPS = "EF-51"
    DUPLICATE_NAME = "EF-52"
    GROUP_ENABLED_FLAG = "EF-53"
    EMPTY_GROUP = "EF-54"
    UNKNOWN_VARIANT_OPTION = "EF-55"
    EMPTY_VARIANT = "EF-56"
    COMPONENT_IN_TWO_VARIANTS = "EF-57"
    ASSEMBLY_SHAPE = "EF-70"
    ASSEMBLY_NOT_FOUND = "EF-71"
    ASSEMBLY_FOUND_TWICE = "EF-72"
    NOT_IN_V1 = "EF-73"
    ASSEMBLY_LIBRARY_CHECK = "EF-75"
    PARAMETER_INVALID = "EF-76"
    CONSTRAINT_VIOLATED = "EF-77"
    PARAMETER_UNIT_MISMATCH = "EF-78"
    FED_FIELD_WITHOUT_UNIT = "EF-79"
    PORT_WITHOUT_PARTNER = "EF-7A"
    PORT_AMBIGUOUS = "EF-7B"
    REQUIRED_PORT_DECLINED = "EF-7C"
    BOUND_PARTNER_ABSENT = "EF-7D"
    OPTIONAL_PORT_UNDECIDED = "EF-7E"
    VERB_ON_INACTIVE_PORT = "EF-7F"
    UNKNOWN_PORT = "EF-7G"
    BOUND_OUTPUT_NOT_READ = "EF-7H"
    PORT_CONTRACT = "EF-7J"
    CIRCUIT_MISMATCH = "EF-7K"
    CARRIER_PROVIDER = "EF-7L"
    CARRIER_MISMATCH = "EF-7M"
    METER_FEEDS = "EF-7N"
    ORDER_INVALID = "EF-7P"
    OBSERVER_SELECTION = "EF-7S"
    DOUBLE_COUNT = "EF-7T"
    ACTUATION = "EF-7U"
    WEIGHT_COLLISION = "EF-7V"
    RECORD_NOT_CONCRETE = "EF-60"
    RERUN_NOT_REPRODUCED = "EF-61"
    RECORDED_NAME_INVALID = "EF-R1"
    RECORDED_QUALIFIED_IDENTITY = "EF-R2"
    RECORDED_ABSOLUTE_PATH = "EF-R3"
    RECORDED_PRESET_GONE = "EF-R4"
    RECORDED_FILE_REJECTED = "EF-R5"
    GROUPING_UNASSIGNED_DIFFERENCE = "EF-R6"
    GROUPING_UNKNOWN_OPTION = "EF-R7"
    PROBE_LIST_MALFORMED = "EF-R9"
    GROUPING_NOT_REPRODUCED = "EF-R10"
    RECORDED_DISPATCH_AMBIGUOUS = "EF-R11"
    RECORDED_WOULD_OVERWRITE = "EF-R12"
    RECORDED_AUTO_DIFFERS = "EF-R13"
    RECORDED_FIELD_MISSING = "EF-R14"


class EnergySystemError(Exception):
    """Base class for every hard error raised by the energy-system machinery.

    Catching this one class catches every problem an energy-system file can cause,
    regardless of the stage that found it — reading the YAML document, checking its
    structure, importing the component classes, resolving sizing or wiring the
    simulator. It derives from plain :class:`Exception` rather than from
    :class:`ValueError` so that a broad ``except ValueError`` elsewhere in the
    application cannot swallow it and continue with a half-built energy system,
    which is exactly the silent-failure mode this format sets out to remove.
    """


class EnergySystemCatalogueError(EnergySystemError):
    """Shared behaviour of every rejection that carries a catalogue identifier.

    The four concrete error classes below differ only in which lifecycle stage decided
    the condition, and that difference matters to a caller: a tool checking files without
    HiSim's component tree can only ever see the document-level failures, whereas a run
    can see all three. What they share is the message discipline, which lives here: the
    identifier, the location of the offending element and the problem text are kept as
    separate attributes and assembled into one line of the form
    ``EF-nn at <location>: <problem>``.

    When a closed set of acceptable values exists it is appended as ``Valid <what>: a, b,
    c.``, optionally preceded by a "did you mean" hint computed from the offending value,
    so that the message tells the author both what is wrong and what may be written
    instead. Taking the alternatives as structured data rather than as prose is what makes
    that rule enforceable instead of a convention every call site re-implements.
    """

    #: How many close matches a "did you mean" hint offers at most. One suggestion is
    #: the useful case (a typo); a long list of near-misses is noise next to the full
    #: list of valid values that the message already carries.
    MAXIMUM_SUGGESTIONS: ClassVar[int] = 3

    #: Similarity below which a candidate is not offered as a suggestion at all. The
    #: value is difflib's own default and errs towards silence: a wrong suggestion is
    #: worse than none, because the full set of valid values follows anyway.
    SUGGESTION_CUTOFF: ClassVar[float] = 0.6

    def __init__(
        self,
        error_id: EnergySystemErrorId,
        location: str,
        problem: str,
        *,
        alternatives: Optional[Sequence[str]] = None,
        alternatives_label: str = "values",
        offending_value: Optional[str] = None,
        remedy: Optional[str] = None,
    ) -> None:
        """Builds the exception and formats its single-line message.

        Args:
            error_id: The catalogue identifier of the condition; it opens the message
                so that a report can be looked up without parsing prose.
            location: Where the problem sits, spelled as a dotted key path into the
                document (``components.battery.sizing_sources``) or as a file name for
                whole-document problems.
            problem: One sentence naming what is wrong with that element.
            alternatives: The closed set of acceptable values, when one exists. It is
                sorted and listed in the message, and it is also the pool the "did you
                mean" hint is drawn from.
            alternatives_label: The noun describing the alternatives, used to write
                ``Valid components: …`` rather than a generic ``Valid values: …``.
            offending_value: The value that was written, used only to compute the
                suggestion; omit it when the problem is a missing rather than a wrong
                value.
            remedy: An optional closing sentence telling the author what to do.
        """
        self.error_id = error_id
        self.location = location
        self.problem = problem
        self.alternatives = tuple(alternatives) if alternatives is not None else ()
        super().__init__(
            self.build_message(
                error_id,
                location,
                problem,
                alternatives=alternatives,
                alternatives_label=alternatives_label,
                offending_value=offending_value,
                remedy=remedy,
            )
        )

    @classmethod
    def build_message(
        cls,
        error_id: EnergySystemErrorId,
        location: str,
        problem: str,
        *,
        alternatives: Optional[Sequence[str]] = None,
        alternatives_label: str = "values",
        offending_value: Optional[str] = None,
        remedy: Optional[str] = None,
    ) -> str:
        """Assembles the message text from its parts, without raising anything.

        Keeping the formatting in a classmethod means the exact wording can be reused
        by a caller that wants to report a problem without raising — a batch validator
        collecting several findings, for instance — and it keeps the constructor free
        of formatting logic. The parts are always emitted in the same order so that
        messages of different conditions read alike.

        Args:
            error_id: The catalogue identifier opening the message.
            location: The dotted key path or file name of the offending element.
            problem: One sentence naming what is wrong.
            alternatives: The closed set of acceptable values, if any.
            alternatives_label: The noun used to introduce that set.
            offending_value: The written value, used for the "did you mean" hint.
            remedy: An optional closing instruction.

        Returns:
            The complete single-line message.
        """
        parts = [f"{error_id.value} at {location}: {problem}"]
        if alternatives:
            ordered = sorted(set(alternatives))
            hint = cls.suggest(offending_value, ordered)
            if hint:
                parts.append(f"Did you mean: {hint}?")
            parts.append(f"Valid {alternatives_label}: {', '.join(ordered)}.")
        if remedy:
            parts.append(remedy)
        return " ".join(parts)

    @classmethod
    def suggest(cls, offending_value: Optional[str], candidates: Iterable[str]) -> str:
        """Returns a comma-separated "did you mean" hint, or an empty string.

        The hint exists for the common failure — a misspelled component, preset or
        field name — where showing the one near match next to the full list saves the
        author from scanning it. Candidates that are not similar enough to the written
        value are dropped entirely rather than filled up to a fixed count, so a
        genuinely unrelated name produces no hint at all.

        Args:
            offending_value: The value the author wrote, or ``None`` when the problem
                is a missing value and no comparison is possible.
            candidates: The acceptable values to compare against.

        Returns:
            The matching candidates joined by ``", "``, or ``""`` when there is no
            value to compare or nothing is close enough.
        """
        if not offending_value:
            return ""
        matches = difflib.get_close_matches(
            offending_value,
            list(candidates),
            n=cls.MAXIMUM_SUGGESTIONS,
            cutoff=cls.SUGGESTION_CUTOFF,
        )
        return ", ".join(matches)


class CatalogueViolation(SetupRuleViolation):
    """A setup-rule violation whose faults carry catalogue messages, read as one catalogue error by its first fault.

    The rules of the energy-system format keep the catalogue message of each fault, ``EF-nn at <location>:
    <problem>``, followed by the pointer to the rule. An error class of the catalogue that the setup rules raise
    derives from this class and from its catalogue base, so that ``except`` of the catalogue class keeps working
    and a caller reading ``error_id``, ``location`` and ``problem`` gets those of the first fault, the faults being
    ordered by code. Example: a violation whose only fault is ``EF-13 at components.boiler.preset: 'boiler' names
    the preset 'condensing_gaz' ...; see: hisim setup-rules show EF-13`` gives ``error_id``
    ``EnergySystemErrorId.UNKNOWN_PRESET`` and ``location`` ``components.boiler.preset``. ``alternatives`` is empty:
    the list of valid values is part of each message.
    """

    #: The catalogue message a fault opens with: its identifier, its location and its problem, then the pointer.
    CATALOGUE_MESSAGE: ClassVar[Pattern[str]] = re.compile(
        r"^(EF-[0-9A-Z]{2}) at (.*?): (.*?)(?:; see: hisim setup-rules show \S+)?$", re.DOTALL
    )

    def __init__(self, stage: RuleStage, kind: SetupKind, faults: Sequence[Fault], skipped: Sequence[Skip]) -> None:
        """Hold the faults and skips of the stage, and take the identifier, location and problem of the first fault.

        Args:
            stage: The stage whose rules found the faults.
            kind: The kind the file declares.
            faults: Every fault of the rules, ordered by code; at least one.
            skipped: Every rule the registry skipped.
        """
        super().__init__(stage, kind, faults, skipped)
        self.error_id, self.location, self.problem = self.catalogue_parts(faults[0].message)
        self.alternatives: Tuple[str, ...] = ()

    @classmethod
    def catalogue_parts(cls, message: str) -> Tuple[EnergySystemErrorId, str, str]:
        """Return the identifier, the location and the problem of a catalogue message, without the pointer to the rule.

        Example: ``"EF-13 at components.boiler.preset: 'boiler' names the preset 'condensing_gaz' ...; see: hisim
        setup-rules show EF-13"`` gives ``(EnergySystemErrorId.UNKNOWN_PRESET, "components.boiler.preset", "'boiler'
        names the preset 'condensing_gaz' ...")``.

        Args:
            message: The message of a fault of a rule of the energy-system format.

        Returns:
            The identifier, the location and the problem.

        Raises:
            ValueError: If the message is not a catalogue message.
        """
        match = cls.CATALOGUE_MESSAGE.match(message)
        if match is None:
            raise ValueError(f"not a message of the energy-system catalogue: {message!r}")
        return EnergySystemErrorId(match.group(1)), match.group(2), match.group(3)


class EnergySystemFormatError(EnergySystemCatalogueError):
    """A file was rejected because its text, shape or internal references are wrong.

    This covers everything decidable from the document alone: an unsupported file suffix,
    a wrong schema version, a duplicate key, an unknown top-level or entry key, an input
    item matching none of the accepted shapes, a reference naming a component that the
    file does not declare, a group rule violation, an absolute filesystem path and a
    sizing reference left dangling by a switched-off group. None of these needs a
    component class to be imported, so they are all reported before the first import
    happens.

    Because the rules behind them are pure document rules, an editor plug-in, a schema
    exporter or a batch-authoring tool can provoke and present exactly this class without
    ever pulling in HiSim's component tree.
    """


class EnergySystemStructureError(CatalogueViolation, EnergySystemFormatError):  # pylint: disable=too-many-ancestors  # a catalogue error and a rule violation
    """Every fault the structural rules of an energy-system file found, raised together.

    The structural rules (``hisim/setup_rules/document.py``) check what is decidable from the document without its
    classes: unique names, group and variant membership, a closed reference graph, a stated configuration origin,
    consistent input lists, no absolute path. Each fault's message is the catalogue message ``EF-nn at <location>:
    <problem>`` the structural validator raised before the rules moved, followed by the pointer to the rule; the
    registry of the setup rules raises them together as this error. It is a format error, so an ``except
    EnergySystemFormatError`` keeps catching it, and a setup-rule violation, and with it a ``ValueError``.

    ``error_id``, ``location`` and ``problem`` are those of the first fault, the faults being ordered by code
    (:class:`CatalogueViolation`), so a caller that reads them as from a single format error keeps working. Example:
    a file whose only fault is an input from an undeclared component gives ``error_id``
    ``EnergySystemErrorId.UNKNOWN_SOURCE`` and ``location`` ``components.boiler.inputs[0]``.
    """


class EnergySystemBindingError(EnergySystemCatalogueError):
    """A file was rejected against the component classes it names.

    Everything here needs the class in memory: whether the dotted class path imports at
    all and names a component, whether the preset or the named constructor exists, whether
    the constructor's arguments match its parameters, whether a ``config`` key is a field
    of the config class, whether a value decodes into that field's type, and whether a
    ``sizing_sources`` key is a fact the class's laws actually read.

    The split from :class:`EnergySystemFormatError` is not cosmetic: as long as a class has
    not been converted to presets and laws, a perfectly well-formed file will raise this
    class and only this class, so a caller can distinguish "the file is wrong" from "the
    classes are not ready yet".

    The checks of a whole file are the binding rules of the setup rules (``hisim/setup_rules/bindings.py``),
    which raise every fault at once as :class:`EnergySystemClassBindingError`, a subclass. This class itself is
    raised where one value or one class is resolved alone: by the value codec for a value that does not fit its
    field, and by ``ClassBinder.config_class_of`` for a class path that names no configurable component.
    """


class EnergySystemClassBindingError(CatalogueViolation, EnergySystemBindingError):  # pylint: disable=too-many-ancestors  # a catalogue error and a rule violation
    """Every fault the binding rules found in a file, raised together: the classes, presets, constructors and values it names.

    The binding rules (``hisim/setup_rules/bindings.py``) check a file's entries against the classes they name: a
    class path that imports a configurable component, a declared preset or constructor, the constructor's
    arguments, the ``config`` keys, ``AUTO`` only on a sized field, the ``sizing_sources`` facts, and, once the
    configurations are built, the values that decode and the path variables that resolve. Each fault keeps the
    catalogue message the binding error carried before the checks moved, followed by the pointer to the rule. It is a
    binding error, so an ``except EnergySystemBindingError`` keeps catching it, and a setup-rule violation, and with
    it a ``ValueError``.
    """


class EnergySystemWiringError(EnergySystemError, SetupRuleViolation):
    """A file's connections could not be made between the components it describes.

    Everything here needs the built components rather than only their classes, because HiSim
    creates a component's ports in its constructor: whether a wire's two port names exist,
    whether their load types and units agree, whether a bare item finds declared default
    connections for the source's class, whether an aggregator feed matches one of the target's
    declared channels, whether a dispatch block is allowed on that channel, whether an input is
    fed twice and whether a mandatory input is left open.

    A file raising this class is well formed, names classes that exist and configures them
    correctly — the system it describes simply cannot be wired as written, so each message names
    both ends of the offending connection and, where the set is closed, the ports or channels
    that were available instead.

    The checks are the wiring rules of the setup rules (``hisim/setup_rules/wiring.py``): the
    wiring records what it cannot do as :class:`WiringRefusal` records and the registry of the
    setup rules raises this error with every fault of the stage at once, each one the catalogue
    message ``EF-nn at <location>: <problem>`` it always was, followed by the pointer to the rule.
    Unlike the other classes of this module it is therefore also a :class:`SetupRuleViolation`,
    and with it a ``ValueError``.
    """

    @property
    def error_id(self) -> EnergySystemErrorId:
        """The catalogue identifier of the first fault, the faults being ordered by code.

        Example: a build whose only fault is an input fed twice gives ``EnergySystemErrorId.DUPLICATE_WIRE``
        (``EF-26``); one with an open mandatory input and a wire of the wrong unit gives ``EF-30``.

        Raises:
            ValueError: If no fault carries a catalogue identifier.
        """
        codes = {member.value: member for member in EnergySystemErrorId}
        for fault in self.faults:
            if fault.code in codes:
                return codes[fault.code]
        raise ValueError("this wiring error lists no fault of the energy-system catalogue")


@dataclass(frozen=True)
class CatalogueRefusal:
    """One fault of a file recorded where it was found instead of raised, as the parts of its catalogue message.

    A stage of the build that goes on past what it cannot do records it here, and a rule of the setup rules refuses
    it, together with every other fault of the file. The fields are the parts of a catalogue message, as
    :class:`EnergySystemCatalogueError` takes them, and :attr:`message` assembles the message the error raised before
    the checks moved. Example: ``CatalogueRefusal(EnergySystemErrorId.CLASS_NOT_IMPORTABLE, "components.ghost.class",
    "the module 'hisim.components.no_such_module' of 'ghost' cannot be imported: ...")``. ``cause`` holds the
    exception that led to the refusal, for example the ``ImportError`` of a class path or the exception a
    component's constructor raised.
    """

    error_id: EnergySystemErrorId
    location: str
    problem: str
    alternatives: Tuple[str, ...] = ()
    alternatives_label: str = "values"
    offending_value: Optional[str] = None
    remedy: Optional[str] = None
    cause: Optional[BaseException] = field(default=None, compare=False)

    @property
    def message(self) -> str:
        """The catalogue message of the refusal, ``EF-nn at <location>: <problem>`` and the valid alternatives."""
        return EnergySystemCatalogueError.build_message(
            self.error_id,
            self.location,
            self.problem,
            alternatives=self.alternatives,
            alternatives_label=self.alternatives_label,
            offending_value=self.offending_value,
            remedy=self.remedy,
        )

    @property
    def component(self) -> Optional[str]:
        """The component the location names, ``boiler`` for ``components.boiler.preset``; ``None`` for another location."""
        steps = self.location.split(".")
        return steps[1] if len(steps) > 1 and steps[0] == "components" else None

    def error(self, error_class: Type[CatalogueErrorT]) -> CatalogueErrorT:
        """Return the refusal as one catalogue error of the given class, for a caller that resolves one entry alone.

        Example: ``refusal.error(EnergySystemBindingError)`` of an unimportable class path gives the
        ``EnergySystemBindingError`` that ``ClassBinder.config_class_of`` raises, with the same message.

        Args:
            error_class: The catalogue error class to build.

        Returns:
            The error, its message the refusal's.
        """
        return error_class(
            self.error_id,
            self.location,
            self.problem,
            alternatives=self.alternatives,
            alternatives_label=self.alternatives_label,
            offending_value=self.offending_value,
            remedy=self.remedy,
        )


class WiringRefusal(CatalogueRefusal):
    """One connection the wiring of a file could not make, recorded where it was found instead of raised.

    The wiring of a file — building the components, expanding bare items, decoding and resolving
    feeds — goes on past a connection it cannot make, so that a build reports every fault at once;
    what it could not do it records here, and the wiring rules of the setup rules
    (``hisim/setup_rules/wiring.py``) refuse it. Example: ``WiringRefusal(EnergySystemErrorId.NOT_AN_AGGREGATOR,
    "components.building.inputs", "'building' (...) is not an aggregator ...")``. ``cause`` holds the
    exception a component's constructor raised, for ``EF-33``. The selection of an observer's feeds
    records its refusals (``EF-7S``, ``EF-7U``, ``EF-7V``) here too, as it runs inside the wiring; the
    assembly rules refuse them.
    """


class EnergySystemSizingError(CatalogueViolation, EnergySystemCatalogueError):
    """Cross-component sizing could not be resolved for this file.

    Raised for the conditions the sizing kernel decides — a fact nobody provides, a fact
    several components provide with no source line to settle it, a source line naming a
    component that does not declare the fact, a null-valued provider, a mapping whose shape
    contradicts the law's cardinality, a cycle between sibling fields, a many-cardinality
    read and a duplicate instance name — each wrapped with the file location that caused it.

    The kernel's own message is kept verbatim inside this one, because it already names the
    candidates and prints the paste-ready ``sizing_sources`` block; the wrapper adds what
    the kernel cannot know, namely which entry of which file the failing config came from.

    The sizing bridge records the kernel's refusal and the sizing rules of the setup rules
    (``hisim/setup_rules/sizing.py``) classify it, so this error is raised by the registry of the
    setup rules: a :class:`CatalogueViolation`, and with it a ``ValueError``, whose ``error_id`` and
    ``location`` are those of its fault.
    """


class EnergySystemPreparationError(EnergySystemCatalogueError):
    """The preparation phase could not prepare the fixed input series of this file's configurations (``EF-4K``).

    Raised before the sizing, from the phase's own error, whose message is kept: it lists every request of the
    failing kind with its configuration and the producer's message, so two households the LoadProfileGenerator could
    not compute are named in one refusal (``roadmap/preparation_phase_spec.md`` §4.3).
    """


class EnergySystemAssemblyError(EnergySystemCatalogueError):
    """A file's imports could not be expanded into the components they stand for.

    Raised by the expansion of imports (``assemblies_spec.md`` §2.3), which runs before anything
    else sees the file: an assembly that cannot be found or is found twice, a construct v1 does
    not have or lowers only in part 2, an assembly the library check refuses, a parameter of the
    wrong type, value, range or unit, a violated constraint, and a port that cannot be bound
    (§3.3). Every message names the import (and instance) and the port, and the binding refusals
    that decide among candidates list them and end in a paste-ready verb line.

    The conditions the assembly rules judge (``hisim/setup_rules/assemblies.py``) are raised together as the
    subclass :class:`EnergySystemImportsError`; this class itself is still raised by the checks that stay where they
    fire: a library directory that does not exist, a lookup of one assembly by a tool, an import named like a
    component, a sizing source naming a member the variants left out.
    """


class EnergySystemImportsError(CatalogueViolation, EnergySystemAssemblyError):  # pylint: disable=too-many-ancestors  # a catalogue error and a rule violation
    """Every fault the assembly rules found in a file's imports, raised together.

    The assembly rules (``hisim/setup_rules/assemblies.py``) refuse what the expansion of imports recorded instead of
    raising -- an assembly found nowhere or twice, a library check that fails, a parameter or constraint an import
    breaks, a port that cannot be bound, two blocks of one evaluation order -- and what the selection of the
    observers' feeds recorded during the wiring. Each fault's message is the catalogue message ``EF-7x at <location>:
    <problem>`` the expansion raised before the checks moved, followed by the pointer to the rule. It is an assembly
    error, so an ``except EnergySystemAssemblyError`` keeps catching it, and a :class:`CatalogueViolation`, and with
    it a ``ValueError``.

    ``error_id``, ``location`` and ``problem`` are those of the first fault (:class:`CatalogueViolation`), the faults
    being ordered by code, so a caller that reads them as from a single assembly error keeps working. Example: a file whose only fault is an
    ambiguous port gives ``error_id`` ``EnergySystemErrorId.PORT_AMBIGUOUS``. ``alternatives`` is empty: the list
    of valid values is part of the message.
    """


@dataclass(frozen=True)
class ImportRefusal(CatalogueRefusal):
    """One condition the expansion of a file's imports met, recorded where it was found instead of raised.

    The expansion goes on past a fault where the rest of its stage does not depend on it -- the next import, the
    next parameter, the next port -- so that a file shows every fault of its imports at once, and stops before a
    stage that would read what a fault left undecided; the assembly rules refuse what it recorded. ``key_path``
    locates the fault in the energy-system file, from its top level (``("imports", "heating")``), and is empty where
    the fault lies in an assembly file; ``owner`` is the import or component the fault belongs to, as the file
    names it (``heating``, ``pv.east``, ``Building``), or ``None``, and :attr:`component` reads it, since the
    location of an import's refusal is a label, not a key path. Example: ``ImportRefusal(EnergySystemErrorId.
    ASSEMBLY_NOT_FOUND, "imports.tank", "the assembly 'test/bse' is in none of the library directories (...).",
    key_path=("imports", "tank"), owner="tank")``.
    """

    key_path: Tuple[Union[str, int], ...] = ()
    owner: Optional[str] = None

    @property
    def component(self) -> Optional[str]:
        """The import or component the refusal belongs to, as the file names it: ``tank`` for a refusal of the import ``tank``."""
        return self.owner


class EnergySystemRecordError(EnergySystemCatalogueError):
    """A run record could not be written, or a re-execution did not reproduce one.

    The two conditions in this class are the only ones in the whole catalogue that no author
    can provoke: a record that still carries the ``AUTO`` sentinel or a value that cannot be
    written as plain data, and a re-run whose own record differs from the record it was handed.
    Both mean the machinery broke its own promise — a record is a complete, concrete statement
    of what ran, and re-running one reproduces it — so they are raised loudly rather than
    logged, even though nothing about the input file is wrong.

    The message names the component and the field involved, because that is where a breach of
    either promise is diagnosed: a configuration whose dump is not plain data, or a value that
    the record and its re-execution disagree about.
    """


class EnergySystemRecordingError(EnergySystemCatalogueError):
    """A Python setup could not be recorded as an energy-system file.

    The ``EF-Rx`` band is the only one whose subject is a Python setup rather than a file. A
    component whose runtime name is not an identifier, a component carrying a building or a unit
    in its identity, an absolute path that survived re-symbolisation, a preset provenance naming a
    builder the class no longer has, and a recorded file that does not load and build again: each
    of them means the observed system cannot be written down faithfully, and each is a defect in
    the setup or in a component class rather than something an author typed.

    Two further refusals guard the recording itself rather than the setup. An aggregator whose
    control outputs for one participant cannot be told apart is refused (``EF-R11``) instead of
    paired arbitrarily, because the arbitrary pairing would wire a control signal to the wrong
    participant and the twin would still load. And a recording that would overwrite a file the
    recorder did not produce is refused (``EF-R12``) instead of writing, because a hand-authored
    energy-system file is nobody's regenerable artifact and destroying one is not a recording.
    Two more guard the twin's own claim: a field the twin leaves to its preset promises that the
    file computes the number the run produced, and a rebuilt file that computes another one is
    refused (``EF-R13``) rather than pinned, because the difference is the finding — while a
    rebuilt file that holds no such component, or no such field on it, is refused as ``EF-R14``,
    since comparing against a missing value would let exactly the fields with no value pass.

    The distinction from :class:`EnergySystemRecordError` matters to a caller. That class means the
    machinery broke its promise about a record it wrote; this one means the input it was asked to
    record cannot be expressed in the format, which is a finding about the setup and is reported
    naming the setup module, the component and the rule.

    The grouping pass adds four more of them, and they are the same kind of finding one step
    further out: a probe list that cannot be read, a component that differs between two probes
    without anybody having said what that difference means, a configuration selecting an option no
    assignment ever created, and a grouped file that does not reproduce one of the flat recordings
    it was built from. All four are about the authored description of a setup's configurations
    rather than about a file somebody will run.
    """
