"""Sizable config fields: the AUTO sentinel, ``sized_field`` and the resolver (design B).

This module holds the *field* half of the declarative sizing design: everything a
config class needs so that a preset, a scenario file or a hand-written
setup only ever says *concrete value* or *AUTO* for a field, while the field's sizing
law lives once at its declaration:

- :data:`AUTO` — the sentinel a field carries when its value should be computed.
- :func:`sized_field` — a ``dataclasses.field`` wrapper that attaches the field's sizing
  law and the AUTO wire codec in a single declaration.
- :func:`resolve_config` — the one shared resolver turning AUTO fields into numbers,
  used through ``ConfigBase.resolve``; it orders a config's sizable fields so that a law
  reading a sibling field always sees that sibling's final value.
- :class:`OwnFields` — the read-only view of the config under resolution through which a
  ``Self("field")`` term reads its sibling.
- :func:`auto_fields` / :func:`describe_auto_fields` — the queries behind the central
  ``Component.__init__`` check that no unresolved config ever reaches a component.

The laws themselves (the ``SizingLaw`` algebra and the sizing errors) live in
:mod:`hisim.config.laws`; the facts laws read (``SizingContext`` and the ``Size`` term
vocabulary) in :mod:`hisim.config.context`; the named-preset half of design B in
:mod:`hisim.config.presets`; and the cross-component fact resolution in
:mod:`hisim.config.engine`.

Per the ``hisim.config`` layering rule the module imports nothing from the rest of HiSim
— except ``hisim.log``, the package's sanctioned logging exception (see the layering
rule in ``hisim/config/__init__.py``): ``component.py`` imports this module (for the
central AUTO check and ``ConfigBase.resolve``), so any other hisim import here would
close a cycle.
"""

from __future__ import annotations

import dataclasses
import enum
import math
import numbers
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Dict, Iterable, List, Mapping, Optional, Set, Tuple, Type, TypeVar, Union

from dataclasses_json import config as dataclasses_json_config

from hisim import log
from hisim.config.law_formatter import SizingLawFormatter
from hisim.config.laws import ConfigSizingError, NothingToSizeError, OwnFieldsView, SizingLaw, normalize_law
from hisim.config.presets import replace_config

if TYPE_CHECKING:
    from hisim.config.context import SizingContext

ConfigT = TypeVar("ConfigT")


class AutoSize:
    """Singleton sentinel for "compute this field from the SizingContext".

    The sentinel is a distinct object rather than a string, so that ``Sizable[str]``
    fields (device names picked from real catalogs) can never collide with it in Python;
    detection is always the identity check ``value is AUTO``. It is copy-stable —
    ``deepcopy``/``copy`` return the same instance — because configs holding AUTO travel
    through ``dataclasses.replace`` and ``copy.deepcopy`` and the identity check must
    survive that.
    """

    #: What the sentinel is spelled as in a JSON file. In-band by design: a scenario
    #: file cannot express a *device* literally named "AUTO" — a deliberate trade-off.
    WIRE_SPELLING: ClassVar[str] = "AUTO"

    _instance: ClassVar[Optional["AutoSize"]] = None

    def __new__(cls) -> "AutoSize":
        """Returns the one shared instance, creating it on first use."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        """Represents the sentinel by its wire spelling, which reads well in errors."""
        return "AUTO"

    def __deepcopy__(self, memo: Any) -> "AutoSize":
        """Preserves the singleton through deep copies, keeping 'is AUTO' checks valid."""
        del memo
        return self

    def __copy__(self) -> "AutoSize":
        """Preserves the singleton through shallow copies, same reason as deepcopy."""
        return self


AUTO = AutoSize()


#: Type alias for a sizable field's value: the concrete value, the AUTO sentinel, or —
#: the per-preset escape hatch — a SizingLaw overriding the field's declared law.
Sizable = Union[ConfigT, AutoSize, SizingLaw]


@dataclass(frozen=True)
class SizingRecordEntry:
    """The provenance of one resolved field: which law computed which value from what.

    A tuple of these is attached to a resolved config as its ``sizing_record`` (a plain
    attribute, deliberately not a dataclass field, so serialization and equality ignore
    it); the audit-artifact writer reads it to show per field how a value came to be.
    ``inputs`` carries the *values* the law actually read, as ``(source, value)`` pairs,
    so a wrong result is diagnosable from the record alone — ``facts_read`` alone would
    name the ingredients but not what they were. A source is the qualified
    ``"<provider>.<fact>"`` when the fact engine bound the fact to a named provider, the
    bare fact name when the config was resolved against a hand-built context, and
    ``"self.<field>"`` for a sibling field of the same config. ``law`` is the law's
    spelling in the code (``"1.1 * Size.HEATING_LOAD_IN_WATT"``) and ``sentence`` the same law for
    a reader who does not know the code (``"1.1 * building heating load (W)"``). A law written as a
    function has its description for both, and a field of the same configuration stands in the
    sentence under its field name.
    """

    field: str
    law: str
    sentence: str
    facts_read: Tuple[str, ...]
    value: Any
    inputs: Tuple[Tuple[str, Any], ...] = ()


def is_auto(value: Any) -> bool:
    """Returns whether a sizable value is the AUTO sentinel."""
    return value is AUTO


def rebuild_dataclass(record_type: type, mapping: Mapping[str, Any]) -> Any:
    """Rebuilds one dataclass record from a mapping through its own ``from_dict`` when it defines one, else its constructor.

    Shared by the sizable list-of-records decoder and the energy-system codec so both paths construct
    nested dataclass records by the exact same rule.

    Args:
        record_type: The dataclass type to construct.
        mapping: The wire mapping for one record.

    Returns:
        The constructed instance of ``record_type``.
    """
    from_dict = getattr(record_type, "from_dict", None)
    if callable(from_dict):
        return from_dict(dict(mapping))
    return record_type(**dict(mapping))


def _encode_record(item: Any) -> Any:
    """Turns a dataclass record into a plain mapping, calling its own ``to_dict`` when defined."""
    if not (dataclasses.is_dataclass(item) and not isinstance(item, type)):
        return item
    to_dict = getattr(item, "to_dict", None)
    return to_dict() if callable(to_dict) else dataclasses.asdict(item)


def encode_sizable(value: Any) -> Any:
    """Turns the AUTO sentinel into its wire spelling and each record of a list into a mapping; other values pass through."""
    if isinstance(value, list):
        return [_encode_record(item) for item in value]
    return AutoSize.WIRE_SPELLING if value is AUTO else value


def _accepted_enum_spellings(enum_type: Type[enum.Enum]) -> str:
    """Renders the words a sizable enum field accepts, for its refusal of a misspelled member.

    The decoder accepts a member's name and its value, so the list names both: each member by
    its name, followed by its value in parentheses where the value is a different word.
    Example: ``LoadTypes`` renders ``"..., GAS ('Gas'), ..."``, while
    ``HeatDistributionSystemType``, whose names and values are the same words, renders
    ``"RADIATOR, FLOORHEATING, LOW_TEMPERATURE_RADIATOR"``.

    Args:
        enum_type: The enum the field is typed by.

    Returns:
        The comma-separated list of the accepted words, without ``AUTO``.
    """
    return ", ".join(
        name if member.value == name else f"{name} ({member.value!r})"
        for name, member in enum_type.__members__.items()
    )


def _refuse_ambiguous_enum_spellings(enum_type: Type[enum.Enum]) -> None:
    """Refuses an enum whose written words would decode to a member other than the one meant.

    The sizable decoder reads ``AUTO`` as the sentinel before it looks at the enum, and it looks
    a word up by member name before it tries member values. So a member named or valued
    ``AUTO`` could never be read back, and a member whose value is another member's name would
    decode to that other member. Neither occurs in HiSim's configuration enums; this check keeps
    a new enum from introducing it silently. Example: ``class Carrier(Enum): UNKNOWN = "AUTO"``
    is refused, because its member would be written ``"AUTO"`` and read back as the sentinel.

    Args:
        enum_type: The enum a sizable field is typed by.

    Raises:
        TypeError: A member is named or valued ``AUTO``, or a member's value is another
            member's name.
    """
    for name, member in enum_type.__members__.items():
        if AutoSize.WIRE_SPELLING in (name, member.value):
            raise TypeError(
                f"{enum_type.__name__}.{name} is spelled {AutoSize.WIRE_SPELLING!r}, which a sizable "
                f"field reads as the AUTO sentinel; rename the member or its value."
            )
        other = enum_type.__members__.get(member.value) if isinstance(member.value, str) else None
        if other is not None and other is not member:
            raise TypeError(
                f"{enum_type.__name__}.{name} holds the value {member.value!r}, which is the name of "
                f"{enum_type.__name__}.{other.name}; a sizable field looks names up first, so the value "
                f"would read back as the other member. Rename the member or its value."
            )


def _sizable_decoder(value_type: Optional[type], field_label: Optional[str] = None) -> Callable[[Any], Any]:
    """Builds the wire decoder of one sizable field.

    The field-level decoder *replaces* dataclasses_json's default handling, so for
    enum-typed sizable fields it must also perform the enum coercion the library would
    otherwise do. It accepts both spellings of a member, the **name** first and the
    **value** second, because the two are not the same word for every configuration enum:
    ``HeatDistributionSystemType.RADIATOR`` is ``"RADIATOR"`` either way, but
    ``LoadTypes.GAS`` is written ``GAS`` and holds ``"Gas"``, and ``LoadTypes.WOOD_CHIPS``
    holds ``"WoodChips"``. Scenario and energy-system files write the name, while a config
    the class serialized itself writes the value, and both of them reach this one decoder —
    on the sparse-override path directly with the word the file wrote, and on the complete-
    ``config``-block path after the energy-system codec has rewritten names into values for
    the class deserializer. Accepting both here is what makes the field's wire form mean one
    thing on every path; it is also the rule the repository-wide contract test
    ``test_every_enum_typed_sizable_field_in_the_repository_decodes_to_its_member`` asserts.

    A word that is neither a member name nor a member value is refused with a ``ValueError``
    that names the field and lists every word it accepts, so a misspelling read through the
    class's own ``from_dict`` or ``from_json`` says what to write instead. Example: ``"FLOOR"``
    on ``HeatDistributionConfig.heating_system`` is refused with ``RADIATOR, FLOORHEATING,
    LOW_TEMPERATURE_RADIATOR`` and ``AUTO`` listed; a member whose value differs from its name
    is listed with its value, ``GAS ('Gas')``.

    An enum whose words would mean two things is refused when the decoder is built: a member
    named or valued ``AUTO`` (the decoder reads that word as the sentinel, so the member could
    never be read back), or a member whose value is another member's name (the name lookup
    comes first, so the value would decode to the other member).

    A field that holds a list of records declares the dataclass of one record as its ``value_type``: each mapping of a written list
    becomes a record, so ``[{"outdoor_temperature_in_celsius": 7.0, "capacity_in_watt": 4000.0, "efficiency": 4.1}]`` arrives as a list
    with one ``AirConditionerRatingPoint``.

    Args:
        value_type: The concrete type the wire value, or each item of a written list of records, is coerced into, or ``None`` for a
            field whose wire value already is the Python value (plain numbers pass through untouched).
        field_label: How a refusal names the field, ``"<ConfigClass>.<field>"``. ``sized_field``
            cannot know the name of the field it declares, so the class-creation step that
            completes the enum codecs passes it; without it a refusal says "this field".

    Returns:
        The decoder: a callable from the wire value to the field value.

    Raises:
        TypeError: ``value_type`` is an enum whose words would mean two things (see above).
    """
    enum_type: Optional[Type[enum.Enum]] = (
        value_type if isinstance(value_type, type) and issubclass(value_type, enum.Enum) else None
    )
    if enum_type is not None:
        _refuse_ambiguous_enum_spellings(enum_type)

    def decode(raw: Any) -> Any:
        # dataclasses_json also runs this decoder on the *default* of a missing key, so ``raw`` can be
        # the AUTO sentinel itself. It must pass through unchanged: coercing it with ``value_type``
        # would turn it into the string "AUTO" for str-typed fields (silently -- ``str(AUTO)`` is the
        # wire spelling), and the engine would then treat the field as already set.
        if raw is AUTO or (isinstance(raw, str) and raw == AutoSize.WIRE_SPELLING):
            return AUTO
        if value_type is None or raw is None or isinstance(raw, value_type):
            return raw
        if isinstance(raw, list) and dataclasses.is_dataclass(value_type):
            records = []
            allowed_keys = ", ".join(field.name for field in dataclasses.fields(value_type))
            for index, item in enumerate(raw):
                if isinstance(item, value_type):
                    records.append(item)
                    continue
                if not isinstance(item, Mapping):
                    raise ValueError(
                        f"{field_label or 'this field'}[{index}] must be a mapping for {value_type.__name__} "
                        f"(fields: {allowed_keys}), got {item!r}."
                    )
                try:
                    records.append(rebuild_dataclass(value_type, item))
                except (TypeError, ValueError) as error:
                    raise ValueError(
                        f"{field_label or 'this field'}[{index}] does not fit {value_type.__name__} "
                        f"(fields: {allowed_keys}): {error}"
                    ) from error
            return records
        if enum_type is None:
            return value_type(raw)
        member = enum_type.__members__.get(raw) if isinstance(raw, str) else None
        if member is not None:
            return member
        try:
            return enum_type(raw)
        except ValueError as error:
            raise ValueError(
                f"{field_label or 'this field'} is set to {raw!r}, which names no member of "
                f"{enum_type.__name__}; write one of {_accepted_enum_spellings(enum_type)}, "
                f"or {AutoSize.WIRE_SPELLING}."
            ) from error

    return decode


class SizedFieldMetadata:
    """The keys :func:`sized_field` writes into a dataclass field's metadata mapping.

    Field metadata is a shared, untyped mapping, so the two entries the sizing machinery
    owns are named here once instead of being spelled as literals at every read site. The
    law key is the one the law algebra itself defines; the note key holds the optional
    author-supplied source of a value ("VDI 4645", a datasheet), which the audit trail
    renders next to the computed number.
    """

    LAW: ClassVar[str] = SizingLaw.METADATA_KEY
    NOTE: ClassVar[str] = "hisim_sizing_note"
    #: The concrete type the field's wire decoder coerces into, recorded so that the
    #: class-creation check can tell a declared ``value_type`` from a forgotten one.
    VALUE_TYPE: ClassVar[str] = "hisim_sizing_value_type"
    #: Whether the field's law may legitimately resolve to ``None``. Without this flag a
    #: vacuous value (``None``, a blank string) on a sized field counts as unresolved,
    #: because a JSON ``null`` must not slip past the AUTO guard into a cache key. The flag
    #: also makes a null fact an answer for this field rather than a refusal (F-12).
    OPTIONAL: ClassVar[str] = "hisim_sizing_optional"
    #: The field's declared unit, an ``lt.Units`` member (``assemblies_spec.md`` §2.6, D16 b). It is
    #: the plain key ``"unit"``, so a field that is not sizable declares it the same way,
    #: ``field(metadata={"unit": lt.Units.LITER})``; an assembly parameter feeding the field is
    #: checked against it, and a fed field without one is refused.
    UNIT: ClassVar[str] = "unit"


def sized_field(
    *, rule: Any, default: Any = AUTO, value_type: Optional[type] = None,
    reads: Optional[Tuple[Any, ...]] = None, fields: Optional[Tuple[str, ...]] = None,
    note: Optional[str] = None, optional: bool = False, unit: Any = None, **field_kwargs: Any,
) -> Any:
    """Declares a sizable dataclass field: its law and its AUTO wire codec in one place.

    The law lands in the field metadata under :attr:`SizedFieldMetadata.LAW`; the
    dataclasses_json encoder/decoder pair (``AUTO`` ↔ ``"AUTO"``) is merged into the same
    metadata dict, so the config author writes exactly one declaration and never sees
    codec machinery (same pattern as ``KpiEntry.tag``). The default is :data:`AUTO`,
    which shrinks presets: a preset that wants the field sized simply omits it.

    Args:
        rule: The sizing law — an expression over ``Size.*`` and ``Self(...)`` terms, a
            plain function of the context, or a constant.
        default: The field default; :data:`AUTO` unless a concrete nominal is wanted. A list is
            given as ``default_factory`` instead, which then replaces this default.
        value_type: The concrete type of the field where the wire form needs coercion —
            required for enum-typed sizable fields, since the injected decoder replaces
            the library's own enum handling, and for a field that holds a list of records,
            whose dataclass it then names. Plain numeric fields omit it.
        reads: The context facts a function law reads, mandatory for callables.
        fields: The sibling fields of the same config a function law reads; declaring
            them switches the callable to the two-argument ``fn(ctx, own)`` protocol.
        note: Where the value comes from, when the author knows it (a standard, a
            datasheet). Optional and never a placeholder; it is recorded as-is and
            rendered by the audit trail so a hard-coded constant can cite its source.
        optional: Declare that the law may legitimately resolve to ``None`` (the field is
            ``Sizable[Optional[...]]``). Without it, ``None`` -- which a JSON ``null``
            decodes to -- and a blank string count as unresolved, so they cannot slip past
            the construction guard into a cache key. It also decides what a null *fact*
            means for the field: an optional field whose fact the system provides as
            ``None`` resolves to ``None``, where a required field refuses, naming the fact.
        unit: The field's unit, an ``lt.Units`` member, recorded under
            :attr:`SizedFieldMetadata.UNIT`; an assembly parameter feeding the field states the same
            unit (``assemblies_spec.md`` §2.6).
        **field_kwargs: Passed through to ``dataclasses.field`` (respecting an existing
            ``metadata`` mapping by merging into it).

    Returns:
        The ``dataclasses.field`` descriptor for the class body.
    """
    metadata: Dict[str, Any] = dict(field_kwargs.pop("metadata", {}) or {})
    metadata[SizedFieldMetadata.LAW] = normalize_law(rule, reads, fields)
    if note is not None:
        metadata[SizedFieldMetadata.NOTE] = note
    if value_type is not None:
        metadata[SizedFieldMetadata.VALUE_TYPE] = value_type
    if optional:
        metadata[SizedFieldMetadata.OPTIONAL] = True
    if unit is not None:
        metadata[SizedFieldMetadata.UNIT] = unit
    metadata.update(dataclasses_json_config(encoder=encode_sizable, decoder=_sizable_decoder(value_type)))
    # invalid-field-call is a false positive here: this helper returns the field()
    # descriptor for use inside a dataclass body, exactly like dataclasses_json.config.
    if "default_factory" not in field_kwargs:
        field_kwargs["default"] = default
    return dataclasses.field(metadata=metadata, **field_kwargs)  # pylint: disable=invalid-field-call


def declared_field_unit(config_class: type, field_name: str) -> Any:
    """Returns the unit a configuration field declares, or ``None`` when it declares none or does not exist.

    The unit is read from the field's metadata under :attr:`SizedFieldMetadata.UNIT`, which both
    ``sized_field(unit=...)`` and a plain ``field(metadata={"unit": ...})`` write.

    Args:
        config_class: The configuration dataclass.
        field_name: The field.

    Returns:
        The declared ``lt.Units`` member, or ``None``.
    """
    for candidate in dataclasses.fields(config_class):
        if candidate.name == field_name:
            return candidate.metadata.get(SizedFieldMetadata.UNIT)
    return None


def field_notes(config_class: type) -> Mapping[str, str]:
    """Returns the author notes declared on a config class's sizable fields, by field name.

    Only fields whose ``sized_field(note=...)`` was actually given appear, so an empty
    mapping means the class documents none of its sized values. The audit trail and the
    later introspection surface read the notes through this one accessor rather than
    poking at the metadata mapping themselves.
    """
    if not dataclasses.is_dataclass(config_class):
        return {}
    return {
        field.name: field.metadata[SizedFieldMetadata.NOTE]
        for field in dataclasses.fields(config_class)
        if SizedFieldMetadata.NOTE in field.metadata
    }


def concrete(value: Any) -> Any:
    """Asserts that a sizable field's value is concrete and returns it.

    Component runtime code reads sized fields as ``Sizable[T]`` even though the central
    ``Component.__init__`` check guarantees concreteness by then — this helper is the
    read-side idiom that tells the type checker (and the reader) exactly that, with a
    runtime assertion instead of a bare cast.
    """
    if _needs_sizing(value):
        raise ConfigSizingError(f"expected a concrete value, got the unresolved {value!r}")
    return value


def require_positive_power_or_unsized(power_in_watt: Any, field_name: str) -> None:
    """Refuse a configured power that is not a finite number above 0 W; a power still to be sized passes.

    Intended for required ``sized_field`` declarations (not plain float fields): a configuration calls it in its
    ``__post_init__``, which runs for a value from a file, from Python code and from the sizing alike. For example,
    8000.0, ``AUTO`` and ``None`` pass (vacuous values are resolved by sizing or refused by :func:`auto_fields` at
    component build), and 0.0, -5.0, NaN, infinity, ``10**400``, ``True`` and ``"8 kW"`` are refused.

    Args:
        power_in_watt: The power, in W, or a value that says it is still to be sized: ``AUTO``, a sizing law, or ``None``
            or a blank string, which the component refuses as unsized when it is built (:func:`auto_fields`).
        field_name: The configuration class and field, for the message, for example ``ElectricHeatingConfig.maximum_electric_power_w``.

    Raises:
        ValueError: If the power is stated and is not a finite number above 0 W.
    """
    if _needs_sizing(power_in_watt) or _is_vacuous(power_in_watt):
        return
    if isinstance(power_in_watt, bool) or not isinstance(power_in_watt, numbers.Real):
        raise ValueError(f"{field_name} must be a finite power above 0 W, got {power_in_watt!r}.")
    try:
        numeric_power = float(power_in_watt)
    except OverflowError as error:
        raise ValueError(f"{field_name} must be a finite power above 0 W, got {power_in_watt!r}.") from error
    if not 0.0 < numeric_power < math.inf:
        raise ValueError(f"{field_name} must be a finite power above 0 W, got {power_in_watt!r}.")


def sizable_fields(config_class: type) -> Mapping[str, SizingLaw]:
    """Returns the sizable fields of a config class, mapped to their declared laws.

    A field is sizable exactly when it was declared through :func:`sized_field`; the
    mapping is empty for classes that declare none, which is what
    :func:`resolve_config` uses to tell the no-op case from the error case.
    """
    if not dataclasses.is_dataclass(config_class):
        return {}
    return {
        field.name: field.metadata[SizedFieldMetadata.LAW]
        for field in dataclasses.fields(config_class)
        if SizedFieldMetadata.LAW in field.metadata
    }


def auto_fields(config: Any) -> Tuple[str, ...]:
    """Names the fields of a config instance that still require resolution.

    Used by the central ``Component.__init__`` check: a component must never be
    constructed from a config that still requires sizing, no matter whether the config
    came from a preset, a scenario file or manual construction. For a *sized* field a
    vacuous value counts as unresolved too: ``None`` (which a JSON ``null`` decodes to)
    and, for strings, the empty string are never a resolved size -- letting them pass
    would put a meaningless value into a cache key without any error.
    """
    if not dataclasses.is_dataclass(config):
        return ()
    return tuple(
        field.name
        for field in dataclasses.fields(config)
        if _needs_sizing(getattr(config, field.name, None))
        or (
            SizedFieldMetadata.LAW in field.metadata
            and not field.metadata.get(SizedFieldMetadata.OPTIONAL, False)
            and _is_vacuous(getattr(config, field.name, None))
        )
    )


def _needs_sizing(value: Any) -> bool:
    """True when a field value still requires resolution: AUTO, or a per-preset law."""
    return value is AUTO or isinstance(value, SizingLaw)


def _is_vacuous(value: Any) -> bool:
    """True for values that can never be a resolved size: ``None``, or a blank string.

    Only meaningful for sized fields -- an ordinary optional field holds ``None``
    legitimately, so callers must pair this check with the field's sizing metadata.
    """
    return value is None or (isinstance(value, str) and not value.strip())


def optional_sized_fields(config_class: type) -> Set[str]:
    """Names the sized fields of a class whose law may legitimately resolve to ``None``.

    These are the fields declared with ``sized_field(..., optional=True)``; a vacuous value
    on them is a resolved value, not a request for sizing, and a fact they read that the
    system provides as ``None`` resolves them to ``None`` rather than failing.

    Args:
        config_class: The configuration class to inspect.

    Returns:
        The names of its optional sized fields, empty for a class that declares none.
    """
    return {
        field.name
        for field in dataclasses.fields(config_class)
        if field.metadata.get(SizedFieldMetadata.OPTIONAL, False)
    }


class SizedTogether:
    """The groups of sized fields of a config class that are stated all together or not at all.

    Some devices have two sizes that only make sense as a pair. A battery's capacity and its
    inverter power are an example: each has its own law from the photovoltaic peak power, so a
    capacity stated alone would be built with the power the array gives, and on a small array that
    is a C-rate nobody chose. A class lists such a group in its ``SIZED_TOGETHER`` class attribute,
    for example::

        SIZED_TOGETHER: ClassVar[Tuple[Tuple[str, ...], ...]] = (
            ("custom_battery_capacity_generic_in_kilowatt_hour", "custom_pv_inverter_power_generic_in_watt"),
        )

    Sizing then refuses a configuration that states some members of a group and leaves others to
    their laws: either every member is stated, or every member is ``AUTO``. The check runs in
    :func:`resolve_config` and when the fact engine registers the configuration, so an energy-system
    file and a Python setup that sizes through the kernel are refused alike, before any law is
    evaluated. An assembly import of the battery is refused earlier, by the assembly's own
    ``all_or_none_of`` (``EF-77``).
    """

    #: The class attribute a configuration class lists its groups in.
    CLASS_ATTRIBUTE: ClassVar[str] = "SIZED_TOGETHER"

    #: The fragment every refusal carries, by which the energy-system layer recognizes it.
    MARKER: ClassVar[str] = "are sized together"

    @classmethod
    def groups_of(cls, config_class: type) -> Tuple[Tuple[str, ...], ...]:
        """Returns the groups a configuration class declares, each checked against its sized fields.

        Example: ``SizedTogether.groups_of(BatteryConfig)`` gives the one pair of the capacity and
        the inverter power field.

        Args:
            config_class: The configuration class to inspect.

        Returns:
            The groups, each a tuple of field names; empty for a class that declares none.

        Raises:
            TypeError: If a group has fewer than two members or names a field the class does not
                declare with :func:`sized_field`; a mistake in the class, not in a configuration.
        """
        groups = tuple(tuple(group) for group in getattr(config_class, cls.CLASS_ATTRIBUTE, ()))
        sized = sizable_fields(config_class)
        for group in groups:
            unknown = [name for name in group if name not in sized]
            if len(group) < 2 or unknown:
                raise TypeError(
                    f"{config_class.__name__}.{cls.CLASS_ATTRIBUTE} lists the group {group!r}; a group names two "
                    f"or more sized fields of the class, and {', '.join(unknown) or 'a single field'} is not."
                )
        return groups

    @classmethod
    def check(cls, config: Any) -> None:
        """Refuses a configuration that states only some members of a group it declares.

        A member counts as left to its law when it is ``AUTO``, a per-preset law or, for a field
        that is not optional, empty; every other value is stated. For example a battery with a
        capacity of 15 kWh and an ``AUTO`` inverter power is refused with a message ending
        ``custom_battery_capacity_generic_in_kilowatt_hour = 15.0 is stated and
        custom_pv_inverter_power_generic_in_watt is left AUTO; state both or neither.``

        Args:
            config: The configuration about to be sized.

        Raises:
            ConfigSizingError: If a group is stated in part, naming every member, the values stated
                and the remedy.
        """
        groups = cls.groups_of(type(config))
        if not groups:
            return
        optional = optional_sized_fields(type(config))
        for group in groups:
            left = [
                name
                for name in group
                if _needs_sizing(getattr(config, name)) or (name not in optional and _is_vacuous(getattr(config, name)))
            ]
            if not left or len(left) == len(group):
                continue
            stated = [name for name in group if name not in left]
            remedy = "state both or neither" if len(group) == 2 else "state all of them or none"
            identity = getattr(config, "component_id", None)
            instance = getattr(identity, "address", None) or getattr(identity, "name", None) or "<unnamed>"
            raise ConfigSizingError(
                f"{type(config).__name__} '{instance}': {', '.join(group[:-1])} and {group[-1]} {cls.MARKER}, but "
                + ", ".join(f"{field_name} = {getattr(config, field_name)!r}" for field_name in stated)
                + f" {'is' if len(stated) == 1 else 'are'} stated and {', '.join(left)} "
                + f"{'is' if len(left) == 1 else 'are'} left AUTO; {remedy}."
            )


def reads_a_null_fact(law: SizingLaw, ctx: "SizingContext") -> bool:
    """Whether any context fact this law reads is carried as ``None``.

    Only asked about an optional field: for it a ``None`` fact is an answer -- district heat
    burns nothing, so the fuel's heating value is nothing -- while for every other field it
    is the absence of an answer, which the fact term refuses on its own.

    Args:
        law: The law about to be evaluated.
        ctx: The facts visible to the config being resolved.

    Returns:
        True if the law reads at least one fact the context carries as ``None``.
    """
    return any(getattr(ctx, fact, None) is None for fact, _cardinality in law.facts_read())


def describe_auto_fields(config: Any) -> str:
    """Renders the unresolved fields of a config with their laws, for error messages.

    The output is what makes the central check self-describing: each line names the
    field and the law that would compute it, so the fix (call ``resolve`` or assign a
    value) is obvious from the error alone.
    """
    laws = sizable_fields(type(config))
    lines = []
    for name in auto_fields(config):
        value = getattr(config, name)
        effective = value if isinstance(value, SizingLaw) else laws.get(name)
        lines.append(f"  {name}  <-  {effective.describe() if effective is not None else '<no law declared>'}")
    return "\n".join(lines)


class OwnFields(OwnFieldsView):
    """The read-only view of the config under resolution that ``Self(...)`` terms read.

    It starts out holding every field's current value and remembers which sizable fields
    are still waiting for their law; reading one of those raises instead of handing out a
    sentinel, so a resolver ordering bug can never silently feed ``AUTO`` into a formula.
    As :func:`resolve_config` computes a field, it records the result here, which is what
    makes a sibling read see the field's *final* value — pinned by the author or freshly
    sized, the reader cannot tell the difference and does not need to.
    """

    def __init__(self, config: Any, pending: Iterable[str]) -> None:
        """Snapshots the config's current field values and the fields still to be sized."""
        self._class_name = type(config).__name__
        self._values: Dict[str, Any] = {
            field.name: getattr(config, field.name) for field in dataclasses.fields(config)
        }
        self._pending: Set[str] = set(pending)

    def value_of(self, field_name: str) -> Any:
        """Returns the named field's final value, refusing unknown and unresolved fields."""
        if field_name not in self._values:
            raise ConfigSizingError(
                f"{self._class_name} has no field '{field_name}', which a law reads via "
                f"Self(...); known fields: {sorted(self._values)}"
            )
        if field_name in self._pending:
            raise ConfigSizingError(
                f"{self._class_name}.{field_name} is read via Self(...) before its own law "
                "ran; the resolver orders sibling reads, so this indicates a resolver bug."
            )
        return self._values[field_name]

    def record(self, field_name: str, value: Any) -> None:
        """Publishes a freshly computed field value to later sibling reads."""
        self._values[field_name] = value
        self._pending.discard(field_name)

    def known_fields(self) -> Set[str]:
        """Names every field of the config, for validating ``Self(...)`` references."""
        return set(self._values)


def _resolution_order(
    config_class: type, pending: Mapping[str, SizingLaw], known_fields: Set[str]
) -> List[str]:
    """Orders the fields still to be sized so that every sibling read sees a final value.

    A field that reads a sibling which is itself being sized must be evaluated after it;
    a field reading only pinned siblings or plain context facts depends on nothing. The
    order is a depth-first topological sort over the declaration order, so it is fully
    deterministic and independent of how the author happened to arrange the fields.

    Raises:
        ConfigSizingError: If a law names a field the class does not have, or if the
            sibling reads form a cycle — both name the class and the fields involved.
    """
    for field_name, declared_law in pending.items():
        for read in declared_law.fields_read():
            if read not in known_fields:
                raise ConfigSizingError(
                    f"{config_class.__name__}.{field_name} reads the sibling field "
                    f"'{read}' via Self(...), which the class does not declare; known "
                    f"fields: {sorted(known_fields)}"
                )
    order: List[str] = []
    finished: Set[str] = set()
    visiting: List[str] = []

    def visit(field_name: str) -> None:
        """Emits one field after everything it reads, detecting cycles on the way."""
        if field_name in finished:
            return
        if field_name in visiting:
            cycle = visiting[visiting.index(field_name):]
            if len(cycle) == 1:
                detail = f"field {cycle[0]} reads itself"
            elif len(cycle) == 2:
                detail = f"fields {cycle[0]} and {cycle[1]} read each other"
            else:
                detail = "fields " + ", ".join(cycle) + " form a cycle"
            raise ConfigSizingError(f"{config_class.__name__}: {detail} via Self")
        visiting.append(field_name)
        for dependency in pending[field_name].fields_read():
            if dependency in pending:
                visit(dependency)
        visiting.pop()
        finished.add(field_name)
        order.append(field_name)

    for name in pending:
        visit(name)
    return order


#: What the fact engine names as the source of one fact: a provider, or the providers of a many read.
FactSource = Union[str, Tuple[str, ...]]


def _fact_inputs(fact: str, ctx: "SizingContext", fact_sources: Optional[Mapping[str, FactSource]]) -> Tuple[Any, ...]:
    """The ``(source, value)`` inputs one fact read gives a record entry: one per provider of a many read.

    A many read the engine resolved to ``None`` (a null provider, read by optional fields only)
    records ``None`` for each provider.

    Raises:
        ConfigSizingError: If a many read's providers and values are not one value per provider.
    """
    value = getattr(ctx, fact, None)
    provider = fact_sources.get(fact) if fact_sources is not None else None
    if isinstance(provider, tuple):
        values = (None,) * len(provider) if value is None else value
        if not isinstance(values, tuple) or len(values) != len(provider):
            raise ConfigSizingError(
                f"the many read of '{fact}' names the providers {', '.join(provider)} but carries {value!r}; a many "
                "read carries one value per provider"
            )
        return tuple((f"{name}.{fact}", item) for name, item in zip(provider, values, strict=True))
    return ((f"{provider}.{fact}" if provider else fact, value),)


def _resolution_entry(
    field_name: str, law: SizingLaw, value: Any, ctx: "SizingContext",
    own: "OwnFields", fact_sources: Optional[Mapping[str, FactSource]],
) -> SizingRecordEntry:
    """Builds one field's audit entry: the law and its sentence, the facts it read, their values and the result.

    Args:
        field_name: The field that was resolved.
        law: The law that produced the value -- the class's, or the one a preset assigned.
        value: What the field ended up holding, ``None`` included.
        ctx: The facts visible to this config, read for the entry's input values.
        own: The view of the config's own fields, read for sibling inputs.
        fact_sources: Fact-to-provider names, so an input reads ``provider.fact``; may be None.

    Returns:
        The record entry, ready to append to the config's sizing record.
    """
    facts = tuple(fact for fact, _cardinality in law.facts_read())
    return SizingRecordEntry(
        field=field_name, law=law.describe(), sentence=SizingLawFormatter.format(law), facts_read=facts, value=value,
        inputs=tuple(
            pair for fact in facts for pair in _fact_inputs(fact, ctx, fact_sources)
        ) + tuple(
            (f"self.{name}", own.value_of(name)) for name in law.fields_read()
        ),
    )


def resolve_config(
    config: ConfigT, ctx: "SizingContext", fact_sources: Optional[Mapping[str, FactSource]] = None
) -> ConfigT:
    """Returns a copy of ``config`` in which every AUTO field is computed by its law.

    Raises :class:`NothingToSizeError` when the class declares
    no sizable field at all (sizing a component that can never use it is a setup bug);
    is an idempotent no-op — still returning a fresh copy — when sizable fields exist
    but none currently says AUTO, so "size everything" loops are safe. Fields are
    evaluated in dependency order rather than declaration order: a law reading a sibling
    through ``Self("other_field")`` always sees that sibling's final value, whether the
    author pinned it or its own law produced it. The returned copy
    carries its provenance as the ``sizing_record`` attribute (a tuple of
    :class:`SizingRecordEntry`), deliberately not a dataclass field so that
    serialization, equality and ``dataclasses.replace`` all ignore it. A preset
    provenance stamp (see the ``preset`` decorator of :mod:`hisim.config.presets`) is
    carried onto the copy the same way.

    Args:
        config: The config to resolve; it is never mutated.
        ctx: The facts to size against.
        fact_sources: Fact name → the name of the config instance that provided it, as
            the fact engine bound them. Given, the record's inputs name their provider
            (``"boiler.maximal_thermal_power_in_watt"``); omitted — a config resolved
            against a hand-built context — the inputs carry the bare fact name.

    Returns:
        A resolved copy of the config.

    Raises:
        NothingToSizeError: If the config class declares no sizable field.
        ConfigSizingError: If a law reads a fact the context does not carry, names a
            sibling field that does not exist, sits in a cycle of sibling reads, or a
            function law raises; or if the config states only some fields of a group its
            class sizes together (:class:`SizedTogether`); or if the config refuses the
            sized values with a ``ValueError``.
    """
    laws = sizable_fields(type(config))
    if not laws:
        raise NothingToSizeError(
            f"{type(config).__name__} declares no sizable field; passing a SizingContext "
            "to it cannot have any effect. Remove the resolve call."
        )
    SizedTogether.check(config)
    # A preset may override the class law for one field by assigning a SizingLaw as the
    # field value (the per-preset escape hatch) — e.g. the pellet boiler's minimal power
    # is a twelfth of its own maximal power, while the gas boiler's is a constant zero.
    optional_fields = optional_sized_fields(type(config))
    pending: Dict[str, SizingLaw] = {}
    for field_name, declared_law in laws.items():
        current = getattr(config, field_name)
        if not (_needs_sizing(current) or (_is_vacuous(current) and field_name not in optional_fields)):
            continue
        pending[field_name] = current if isinstance(current, SizingLaw) else declared_law
    own = OwnFields(config, pending)
    resolved: Dict[str, Any] = {}
    record = []
    for field_name in _resolution_order(type(config), pending, own.known_fields()):
        effective_law = pending[field_name]
        if field_name in optional_fields and reads_a_null_fact(effective_law, ctx):
            # The system answered the question with "nothing", which for an optional field is
            # an answer: a district heating connection contributes no heating value because it
            # burns nothing. Evaluating would raise instead, since a fact term cannot tell a
            # null answer from an absent one (F-12). The record still names the law, so the
            # audit shows why the field ended up empty.
            resolved[field_name] = None
            own.record(field_name, None)
            record.append(_resolution_entry(field_name, effective_law, None, ctx, own, fact_sources))
            continue
        try:
            value = effective_law.evaluate(ctx, own)
        except ConfigSizingError as error:
            raise ConfigSizingError(
                f"{type(config).__name__}.{field_name} <- {effective_law.describe()}: {error}"
            ) from error
        except Exception as error:  # pylint: disable=broad-except
            raise ConfigSizingError(
                f"{type(config).__name__}.{field_name} <- {effective_law.describe()} raised {error!r}"
            ) from error
        resolved[field_name] = value
        own.record(field_name, value)
        record.append(_resolution_entry(field_name, effective_law, value, ctx, own, fact_sources))
    # replace_config rather than dataclasses.replace: the resolved copy must keep the preset
    # stamp, which is an attribute and not a field.
    try:
        result = replace_config(config, **resolved)
    except ValueError as error:
        raise ConfigSizingError(f"{type(config).__name__} refuses the sized values: {error}") from error
    setattr(result, "sizing_record", tuple(record))  # noqa: B010  # runtime-attached attribute on generic ConfigT
    if record:
        key = getattr(getattr(config, "component_id", None), "key", type(config).__name__)
        log.debug(
            f"Sizing: resolved {type(config).__name__} '{key}': "
            + "; ".join(f"{entry.field}={entry.value!r} <- {entry.law}" for entry in record)
        )
    return result
