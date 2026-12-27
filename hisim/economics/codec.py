"""Shared Pydantic v2 JSON codec primitives, generic dataclass codec, and contract adapters for economics.

Provides one declarative serialization layer shared by ``economic_inputs.json``, ``lifecycle_costs.json``,
``cost_provenance.json``, ``cost_audit.json``, tariff contracts and economic parameters:

- :class:`SchemaVersions` and :func:`require_schema_version`: uniform ``schema_version`` guard raising
  :class:`CostDataError`.
- :class:`DataclassCodec`: builds a frozen Pydantic v2 model directly from any domain ``@dataclass``'s type
  annotations without duplicating field lists, recursively rewriting ``UncertainValue``, ``PerSlot``, ``Enum``
  (by value, name, or value-or-name), enum-keyed ``Dict``, ``Optional``, collections and nested dataclasses.
- :class:`EconomicsCodecModel` and :class:`StrictEconomicsCodecModel`: frozen Pydantic v2 base models for composite
  JSON envelopes whose shape differs from a single dataclass (such as ``economic_inputs.json`` and tariff catalog
  files).
- :data:`UncertainField` and :data:`OptionalUncertainField`: ``UncertainValue`` codec (bare number = exact,
  ``{min, best_estimate, max}`` = band; interoperable with :class:`SupportsUncertainValue` such as
  ``staged_parameters.Band``).
- :class:`ContractCodecs`: shared declarative codecs for contract records crossing into economics JSON
  (``ComponentCostFacts``, ``PortEnergies``, ``StatedProvenance``, ``ParameterProvenance``, ``HumanCheck``).
"""

from __future__ import annotations

import dataclasses
import enum
import math
import sys
import typing
from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    Callable,
    ClassVar,
    Dict,
    FrozenSet,
    Generic,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    Type,
    TypeVar,
    Union,
    cast,
    get_args,
    get_origin,
    runtime_checkable,
)

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, PlainValidator, TypeAdapter, create_model

from hisim import loadtypes as lt
from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.evidence_vocabulary import HumanCheck
from hisim.contracts.kpi_structure import KpiSource
from hisim.contracts.port_energies import LoopTag, MeterEnergy, PortEnergies, PortEnergy
from hisim.contracts.provenance import Derivation, ParameterProvenance, StatedDataEntry, StatedProvenance
from hisim.contracts.uncertainty import PerSlot, Slot, UncertainValue

EnumT = TypeVar("EnumT", bound=enum.Enum)
DomainT = TypeVar("DomainT")
_MISSING: Any = object()


class SchemaVersions:
    """Shared schema-version constants for versioned economics JSON files."""

    #: Top-level key carrying the integer schema version in ``economic_inputs.json`` and ``lifecycle_costs.json``.
    KEY: ClassVar[str] = "schema_version"
    #: Current schema version of ``economic_inputs.json`` and ``lifecycle_costs.json``.
    CURRENT: ClassVar[int] = 1


def require_schema_version(raw: Any, *, expected: int, source: str) -> None:
    """Refuse a versioned economics JSON payload whose ``schema_version`` is absent or unsupported.

    Args:
        raw: Parsed JSON payload to check.
        expected: Supported integer schema version.
        source: File name or section label cited in the error message.

    Raises:
        CostDataError: If `raw` is not a mapping, lacks ``schema_version``, or carries any value other than `expected`
            (booleans and strings are refused).
    """
    if not isinstance(raw, Mapping):
        raise CostDataError(
            f"{source}: expected a JSON object with {SchemaVersions.KEY} {expected}, got {type(raw).__name__}. "
            "Re-run the economic evaluation to regenerate the stored results."
        )
    key = SchemaVersions.KEY
    if key not in raw:
        raise CostDataError(
            f"{source}: missing {key!r} (pre-versioned file); this engine reads {key} {expected}. "
            "Re-run the economic evaluation to regenerate the stored results."
        )
    version = raw[key]
    if not isinstance(version, int) or isinstance(version, bool) or version != expected:
        raise CostDataError(
            f"{source}: unsupported {key} {version!r} (this engine reads {key} {expected}). "
            "Re-run the economic evaluation to regenerate the stored results."
        )


class EconomicsCodecModel(BaseModel):
    """Frozen Pydantic v2 base model for declarative economics JSON envelopes."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True, populate_by_name=True, from_attributes=True)

    def dump_json(self, *, exclude_none: bool = False, by_alias: bool = False) -> Dict[str, Any]:
        """Return this model serialized into plain JSON-compatible Python structures."""
        return self.model_dump(mode="json", exclude_none=exclude_none, by_alias=by_alias)


class StrictEconomicsCodecModel(EconomicsCodecModel):
    """Frozen Pydantic v2 base model that additionally refuses unknown JSON keys."""

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        frozen=True,
        populate_by_name=True,
        from_attributes=True,
        extra="forbid",
    )


def create_codec_model(
    name: str,
    field_definitions: Mapping[str, Tuple[Any, Any]],
    *,
    forbid_extra: bool = False,
) -> Type[BaseModel]:
    """Build a frozen Pydantic v2 model class from declarative ``{name: (annotation, default)}`` entries.

    Args:
        name: Class name for the generated Pydantic model.
        field_definitions: Mapping of field name to ``(type_annotation, default_or_field)``.
        forbid_extra: When True, unknown keys raise a ``ValidationError``.

    Returns:
        The generated :class:`BaseModel` subclass.
    """
    base_cls: Type[BaseModel] = StrictEconomicsCodecModel if forbid_extra else EconomicsCodecModel
    fields_map: Dict[str, Any] = dict(field_definitions)
    created: Type[BaseModel] = create_model(name, __base__=base_cls, **fields_map)
    return created


# ---------------------------------------------------------------------- scalar & UncertainValue codecs


def validate_strict_int(value: Any) -> int:
    """Return an integer, refusing booleans, floats and strings.

    Raises:
        ValueError: If `value` is a bool or not an ``int``.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Expected an integer, got {value!r}.")
    return value


def validate_strict_bool(value: Any) -> bool:
    """Return a boolean, refusing integers, strings and other truthy/falsy values.

    Raises:
        ValueError: If `value` is not a ``bool``.
    """
    if not isinstance(value, bool):
        raise ValueError(f"Expected a boolean (true/false), got {value!r}.")
    return value


def validate_finite_float(value: Any) -> float:
    """Return a finite float from an int or float, refusing booleans, NaN and infinity.

    Raises:
        ValueError: If `value` is a bool, non-numeric, or non-finite.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Expected a finite number, got {value!r}.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Expected a finite number, got {value!r}.")
    return number


StrictInt = Annotated[int, BeforeValidator(validate_strict_int)]
StrictBool = Annotated[bool, BeforeValidator(validate_strict_bool)]
FiniteFloat = Annotated[float, BeforeValidator(validate_finite_float)]


@runtime_checkable
class SupportsUncertainValue(Protocol):
    """Protocol for band value objects (such as ``staged_parameters.Band``) convertible to :class:`UncertainValue`."""

    def to_uncertain_value(self) -> UncertainValue:
        """Return this band as an :class:`UncertainValue`."""


def validate_uncertain_value(value: Any) -> UncertainValue:
    """Validate an ``UncertainValue``, a :class:`SupportsUncertainValue` band, a bare number, or a JSON band mapping.

    Raises:
        ValueError: If `value` is neither a valid number nor a valid band.
    """
    if isinstance(value, UncertainValue):
        return value
    if isinstance(value, SupportsUncertainValue):
        return value.to_uncertain_value()
    if isinstance(value, Mapping):
        return UncertainValue.from_json(dict(value))
    return UncertainValue.from_json(value)


def serialize_uncertain_value(value: UncertainValue) -> Union[float, Dict[str, Any]]:
    """Serialize an :class:`UncertainValue` as a bare number when exact or a band dict otherwise."""
    return value.to_json()


UncertainField = Annotated[
    UncertainValue,
    BeforeValidator(validate_uncertain_value),
    PlainSerializer(serialize_uncertain_value, return_type=Union[float, Dict[str, Any]], when_used="json"),
]
OptionalUncertainField = Optional[UncertainField]


# ---------------------------------------------------------------------- enum & PerSlot codecs


def parse_enum_by_name(enum_cls: Type[EnumT], value: Any) -> EnumT:
    """Resolve an enum member strictly by its member name (or accept an existing member instance).

    Raises:
        ValueError: If `value` is neither a member of `enum_cls` nor a valid member name string.
    """
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, str) and value in enum_cls.__members__:
        return enum_cls.__members__[value]
    raise ValueError(
        f"{value!r} is not a member name of {enum_cls.__name__}; expected one of {', '.join(enum_cls.__members__)}."
    )


def parse_enum_by_value(enum_cls: Type[EnumT], value: Any, *, error_message: Optional[str] = None) -> EnumT:
    """Resolve an enum member by its serialized value (or accept an existing member instance).

    Raises:
        ValueError: If `value` matches no member value of `enum_cls`.
    """
    if isinstance(value, enum_cls):
        return value
    try:
        return enum_cls(value)
    except ValueError:
        if error_message is not None:
            raise ValueError(error_message.format(value=value)) from None
        accepted = ", ".join(repr(member.value) for member in enum_cls)
        raise ValueError(f"{value!r} is not a valid {enum_cls.__name__} value; expected one of {accepted}.") from None


def parse_enum_by_value_or_name(enum_cls: Type[EnumT], value: Any, *, context: str = "") -> EnumT:
    """Resolve an enum member by value first, then by member name.

    Raises:
        ValueError: If `value` matches neither a member value nor a member name.
    """
    if isinstance(value, enum_cls):
        return value
    try:
        return enum_cls(value)
    except ValueError:
        pass
    if isinstance(value, str) and value in enum_cls.__members__:
        return enum_cls.__members__[value]
    accepted = ", ".join(f"{member.name}/{member.value!r}" for member in enum_cls)
    prefix = f"{value!r} in {context}" if context else repr(value)
    raise ValueError(
        f"{prefix} is no {enum_cls.__name__}; accepted spellings are the member name or its value: {accepted}."
    )


def enum_annotated(
    enum_cls: Type[EnumT],
    *,
    mode: str = "value",
    error_message: Optional[str] = None,
    context: str = "",
) -> Any:
    """Return a Pydantic ``Annotated`` type for `enum_cls` serialized by value or member name.

    Args:
        enum_cls: Target ``Enum`` subclass.
        mode: ``"value"``, ``"name"``, or ``"value_or_name"`` (serializes by value).
        error_message: Optional format string ``"... {value!r} ..."`` for ``"value"`` mode errors.
        context: Optional field path for ``"value_or_name"`` mode errors.

    Returns:
        An ``Annotated`` type usable as a model field, list element or dict key.
    """
    if mode == "name":
        return Annotated[
            enum_cls,
            BeforeValidator(lambda v: parse_enum_by_name(enum_cls, v)),
            PlainSerializer(lambda m: m.name, return_type=str, when_used="json"),
        ]
    if mode == "value_or_name":
        return Annotated[
            enum_cls,
            BeforeValidator(lambda v: parse_enum_by_value_or_name(enum_cls, v, context=context)),
            PlainSerializer(lambda m: m.value, return_type=str, when_used="json"),
        ]
    return Annotated[
        enum_cls,
        BeforeValidator(lambda v: parse_enum_by_value(enum_cls, v, error_message=error_message)),
        PlainSerializer(lambda m: m.value, return_type=str, when_used="json"),
    ]


@dataclass(frozen=True)
class PerSlotSpec:
    """Serialization and validation options for one :class:`PerSlot` field on a :class:`DataclassCodec`."""

    context: str
    omit_none: bool = False
    exclude: Tuple[Slot, ...] = ()
    default: Any = _MISSING
    empty_as_none: bool = False
    none_as_empty_dict: bool = False


def per_slot_annotated(item_type: Any, spec: PerSlotSpec, *, optional: bool = False) -> Any:
    """Return a Pydantic ``Annotated`` type for ``PerSlot[item_type]`` (or ``Optional[PerSlot[item_type]]``).

    Slot spellings stay exclusively inside :meth:`PerSlot.from_stored` and :meth:`PerSlot.to_stored`.
    """
    adapter: TypeAdapter[Any] = TypeAdapter(item_type)

    def _validate(value: Any) -> Optional[PerSlot[Any]]:
        if value is None:
            if optional or spec.empty_as_none:
                return None
            if spec.default is not _MISSING:
                return PerSlot(spec.default, spec.default, spec.default)
            raise ValueError(f"{spec.context} must be a mapping keyed by evaluation slot, got None.")
        if isinstance(value, PerSlot):
            return value.map(adapter.validate_python)
        if not isinstance(value, Mapping):
            raise ValueError(f"{spec.context} must be a mapping keyed by evaluation slot, got {value!r}.")
        if spec.empty_as_none and not value:
            return None
        parsed = (
            PerSlot.from_stored(value, context=spec.context)
            if spec.default is _MISSING
            else PerSlot.from_stored(value, context=spec.context, default=spec.default)
        )
        return parsed.map(adapter.validate_python)

    def _serialize(value: Optional[PerSlot[Any]]) -> Optional[Dict[str, Any]]:
        if value is None:
            return {} if spec.none_as_empty_dict else None
        return value.to_stored(omit_none=spec.omit_none, exclude=spec.exclude)

    base: Any = Optional[PerSlot[Any]] if optional else PerSlot[Any]
    return Annotated[
        base,
        PlainValidator(_validate),
        PlainSerializer(_serialize, return_type=Optional[Dict[str, Any]], when_used="json"),
    ]


# ---------------------------------------------------------------------- generic DataclassCodec


def _resolve_field_hints(target: Type[Any], excluded: FrozenSet[str], custom_keys: FrozenSet[str]) -> Dict[str, Any]:
    """Resolve type annotations for non-excluded dataclass fields via ``typing.get_type_hints``."""
    namespace = dict(vars(sys.modules[target.__module__]))
    annotations: Dict[str, Any] = {}
    for base in reversed(target.__mro__):
        annotations.update(getattr(base, "__annotations__", {}))
    selected = {
        field_info.name: annotations.get(field_info.name, Any)
        for field_info in dataclasses.fields(target)
        if field_info.name not in excluded and field_info.name not in custom_keys
    }
    holder = type(f"_{target.__name__}Hints", (), {"__annotations__": selected})
    return typing.get_type_hints(holder, globalns=namespace)


def _is_optional_type(annotation: Any) -> Tuple[bool, Any]:
    """Return ``(True, inner)`` when `annotation` is ``Optional[inner]``, else ``(False, annotation)``."""
    if get_origin(annotation) is Union:
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(args) == 1 and len(get_args(annotation)) == 2:
            return True, args[0]
    return False, annotation


def _wrap_null_and_empty(
    annotation: Any,
    *,
    null_as_default: bool,
    default_value: Any,
    empty_string_as_none: bool,
) -> Any:
    """Wrap a Pydantic field annotation to coerce empty string or explicit null when configured."""
    if not null_as_default and not empty_string_as_none:
        return annotation

    def _preprocess(value: Any) -> Any:
        if empty_string_as_none and value == "":
            return None
        if null_as_default and value is None:
            return default_value() if callable(default_value) else default_value
        return value

    return Annotated[annotation, BeforeValidator(_preprocess)]


class DataclassCodec(Generic[DomainT]):
    """Declarative Pydantic v2 JSON codec derived directly from a domain ``@dataclass``.

    Inspects the dataclass's fields and type annotations once at creation time, builds a frozen Pydantic v2 model
    covering all serialized fields, and exposes :meth:`to_json`, :meth:`from_json` and :meth:`as_field`.
    """

    def __init__(
        self,
        target: Type[DomainT],
        model: Type[BaseModel],
        *,
        field_names: Tuple[str, ...],
        omit_none_fields: FrozenSet[str] = frozenset(),
        omit_empty_fields: FrozenSet[str] = frozenset(),
        json_aliases: Mapping[str, str] = {},
        extra_read_fields: FrozenSet[str] = frozenset(),
        post_build: Optional[Callable[[Dict[str, Any]], DomainT]] = None,
    ) -> None:
        """Store the immutable target dataclass, generated Pydantic model, and dump policy."""
        self.target = target
        self.model = model
        self._field_names = field_names
        self._omit_none_fields = omit_none_fields
        self._omit_empty_fields = omit_empty_fields
        self._json_aliases = dict(json_aliases)
        self._extra_read_fields = extra_read_fields
        self._post_build = post_build

    @classmethod
    def for_dataclass(
        cls,
        target: Type[DomainT],
        *,
        exclude_fields: Sequence[str] = (),
        enum_by_name_fields: Sequence[str] = (),
        enum_by_name_types: Sequence[Type[enum.Enum]] = (),
        enum_by_value_or_name_fields: Sequence[str] = (),
        enum_error_messages: Mapping[Type[enum.Enum], str] = {},
        per_slot_fields: Mapping[str, PerSlotSpec] = {},
        nested_codecs: Mapping[Type[Any], "DataclassCodec[Any]"] = {},
        custom_fields: Mapping[str, Any] = {},
        omit_none_fields: Sequence[str] = (),
        omit_empty_fields: Sequence[str] = (),
        null_as_default_fields: Sequence[str] = (),
        empty_string_as_none_fields: Sequence[str] = (),
        json_defaults: Mapping[str, Any] = {},
        json_aliases: Mapping[str, str] = {},
        strict_bool_fields: Sequence[str] = (),
        forbid_extra: bool = False,
        extra_fields: Mapping[str, Tuple[Any, Any]] = {},
        post_build: Optional[Callable[[Dict[str, Any]], DomainT]] = None,
    ) -> "DataclassCodec[DomainT]":
        """Build a :class:`DataclassCodec` directly from `target`'s fields and type hints.

        Args:
            target: Domain ``@dataclass`` class to serialize and deserialize.
            exclude_fields: Dataclass field names omitted from JSON (in-memory-only fields).
            enum_by_name_fields: Field names whose enum values/keys serialize by member name.
            enum_by_name_types: Enum classes that serialize by member name everywhere in `target`.
            enum_by_value_or_name_fields: Field names accepting enum values or names on load, writing values.
            enum_error_messages: Optional custom error format strings keyed by enum class.
            per_slot_fields: Field name -> :class:`PerSlotSpec` for ``PerSlot`` fields.
            nested_codecs: Domain dataclass type -> pre-built :class:`DataclassCodec` for nested records.
            custom_fields: Field name -> explicit Pydantic type annotation overriding automatic rewriting.
            omit_none_fields: Field names dropped from JSON output when their value is ``None``.
            omit_empty_fields: Field names dropped from JSON output when their value is falsy/empty.
            null_as_default_fields: Field names where an explicit JSON ``null`` resolves to the field's default.
            empty_string_as_none_fields: Field names where ``""`` in JSON resolves to ``None``.
            json_defaults: Field name -> default value used when omitted in JSON (overrides dataclass default).
            json_aliases: Field name -> JSON key name used when reading and writing.
            strict_bool_fields: Boolean field names that refuse non-boolean JSON values (e.g. ``1``/``"true"``).
            forbid_extra: When True, unknown JSON keys raise a Pydantic ``ValidationError`` (a ``ValueError``).
            extra_fields: Additional JSON-only fields ``{name: (type_annotation, default)}`` validated on read.
            post_build: Optional constructor override receiving the validated dataclass field dict.

        Returns:
            An immutable :class:`DataclassCodec` bound to `target`.
        """
        excluded = frozenset(exclude_fields)
        by_name_fields = frozenset(enum_by_name_fields)
        by_name_types = frozenset(enum_by_name_types)
        by_val_or_name_fields = frozenset(enum_by_value_or_name_fields)
        null_defaults = frozenset(null_as_default_fields)
        empty_as_none = frozenset(empty_string_as_none_fields)
        strict_bools = frozenset(strict_bool_fields)
        hints = _resolve_field_hints(target, excluded, frozenset(custom_fields))

        scalar_rewrites: Dict[Any, Any] = {
            UncertainValue: UncertainField,
            int: StrictInt,
            float: FiniteFloat,
        }

        def _rewrite_atomic(annotation: Any, field_name: str) -> Any:
            """Rewrite scalar, UncertainValue, Enum, and nested dataclass annotations."""
            rewritten: Any = annotation
            if annotation in scalar_rewrites:
                rewritten = scalar_rewrites[annotation]
            elif annotation is bool:
                rewritten = StrictBool if field_name in strict_bools else bool
            elif isinstance(annotation, type) and issubclass(annotation, enum.Enum):
                if field_name in by_name_fields or annotation in by_name_types:
                    rewritten = enum_annotated(annotation, mode="name")
                elif field_name in by_val_or_name_fields:
                    rewritten = enum_annotated(annotation, mode="value_or_name", context=f"economic parameter {field_name!r}")
                else:
                    rewritten = enum_annotated(annotation, mode="value", error_message=enum_error_messages.get(annotation))
            elif isinstance(annotation, type) and annotation in nested_codecs:
                rewritten = nested_codecs[annotation].as_field()
            return rewritten

        def _rewrite(annotation: Any, field_name: str) -> Any:
            """Recursively rewrite optional, PerSlot, container, and atomic annotations."""
            is_opt, inner = _is_optional_type(annotation)
            if is_opt:
                if field_name in per_slot_fields and get_origin(inner) is PerSlot:
                    slot_args = get_args(inner)
                    item_type = _rewrite(slot_args[0], field_name) if slot_args else Any
                    return per_slot_annotated(item_type, per_slot_fields[field_name], optional=True)
                return Optional[_rewrite(inner, field_name)]
            origin = get_origin(annotation)
            args = get_args(annotation)
            result: Any
            if origin is PerSlot:
                spec = per_slot_fields.get(field_name, PerSlotSpec(context=f"{target.__name__}.{field_name}"))
                result = per_slot_annotated(_rewrite(args[0], field_name) if args else Any, spec, optional=False)
            elif origin in (dict, Mapping, typing.Dict) and len(args) == 2:
                result = Dict[_rewrite(args[0], field_name), _rewrite(args[1], field_name)]  # type: ignore[misc]
            elif origin in (list, Sequence, typing.List, frozenset, set) and len(args) == 1:
                result = List[_rewrite(args[0], field_name)]  # type: ignore[misc]
            elif origin in (tuple, typing.Tuple) and len(args) == 2 and args[1] is Ellipsis:
                result = Tuple[_rewrite(args[0], field_name), ...]  # type: ignore[misc]
            else:
                result = _rewrite_atomic(annotation, field_name)
            return result

        model_fields: Dict[str, Tuple[Any, Any]] = {}
        serialized_names: List[str] = []
        for field_info in dataclasses.fields(cast(Any, target)):
            name = field_info.name
            if name in excluded:
                continue
            serialized_names.append(name)
            annotation = custom_fields[name] if name in custom_fields else _rewrite(hints[name], name)
            default_factory: Any = field_info.default_factory
            has_factory = default_factory is not dataclasses.MISSING
            if name in json_defaults:
                default_val: Any = json_defaults[name]
                default_spec: Any = default_val
            elif field_info.default is not dataclasses.MISSING:
                default_val = field_info.default
                default_spec = field_info.default
            elif has_factory:
                default_val = default_factory
                default_spec = Field(default_factory=default_factory)
            else:
                default_val = None
                default_spec = ...
            annotation = _wrap_null_and_empty(
                annotation,
                null_as_default=name in null_defaults,
                default_value=default_val,
                empty_string_as_none=name in empty_as_none,
            )
            if name in json_aliases:
                alias = json_aliases[name]
                if has_factory and name not in json_defaults:
                    model_fields[name] = (annotation, Field(default_factory=default_factory, alias=alias))
                elif default_spec is ...:
                    model_fields[name] = (annotation, Field(alias=alias))
                else:
                    model_fields[name] = (annotation, Field(default=default_spec, alias=alias))
            else:
                model_fields[name] = (annotation, default_spec)

        for extra_name, (extra_type, extra_default) in extra_fields.items():
            model_fields[extra_name] = (extra_type, extra_default)

        model = create_codec_model(f"{target.__name__}Codec", model_fields, forbid_extra=forbid_extra)
        return cls(
            target=target,
            model=model,
            field_names=tuple(serialized_names),
            omit_none_fields=frozenset(omit_none_fields),
            omit_empty_fields=frozenset(omit_empty_fields),
            json_aliases=json_aliases,
            extra_read_fields=frozenset(extra_fields),
            post_build=post_build,
        )

    def to_json(self, instance: DomainT, *, by_alias: Optional[bool] = None, extra_values: Mapping[str, Any] = {}) -> Dict[str, Any]:
        """Serialize a domain dataclass instance into a JSON-compatible dictionary."""
        values: Dict[str, Any] = {name: getattr(instance, name) for name in self._field_names}
        values.update(extra_values)
        model_instance = self.model.model_validate(values)
        use_alias = bool(self._json_aliases) if by_alias is None else by_alias
        raw = model_instance.model_dump(mode="json", by_alias=use_alias)
        for name in self._omit_none_fields:
            key = self._json_aliases.get(name, name) if use_alias else name
            if raw.get(key) is None:
                raw.pop(key, None)
        for name in self._omit_empty_fields:
            key = self._json_aliases.get(name, name) if use_alias else name
            if not raw.get(key):
                raw.pop(key, None)
        for name in self._extra_read_fields:
            if name not in extra_values:
                raw.pop(name, None)
        return raw

    def from_json(self, raw: Mapping[str, Any]) -> DomainT:
        """Validate a JSON mapping through the Pydantic model and build the domain dataclass."""
        if not isinstance(raw, Mapping):
            raise ValueError(f"{self.target.__name__} must be a mapping, got {raw!r}.")
        parsed = self.model.model_validate(dict(raw))
        values: Dict[str, Any] = {name: getattr(parsed, name) for name in self._field_names}
        if self._post_build is not None:
            return self._post_build(values)
        return self.target(**values)

    def as_field(self, *, by_alias: Optional[bool] = None) -> Any:
        """Return a Pydantic ``Annotated`` type embedding this codec inside an outer model or codec."""
        codec = self

        def _validate(value: Any) -> DomainT:
            if isinstance(value, codec.target):
                return value
            return codec.from_json(value)

        def _serialize(value: DomainT) -> Dict[str, Any]:
            return codec.to_json(value, by_alias=by_alias)

        return Annotated[
            codec.target,
            PlainValidator(_validate),
            PlainSerializer(_serialize, return_type=Dict[str, Any], when_used="json"),
        ]


# ---------------------------------------------------------------------- shared contract codecs


def _validate_provenance_value(value: Any) -> Union[UncertainValue, float, str]:
    """Validate the polymorphic ``value`` field of :class:`ParameterProvenance`."""
    if isinstance(value, UncertainValue):
        return value
    if isinstance(value, SupportsUncertainValue):
        return value.to_uncertain_value()
    if isinstance(value, Mapping):
        return UncertainValue.from_json(dict(value))
    if isinstance(value, bool):
        raise ValueError(f"ParameterProvenance.value cannot be a boolean, got {value!r}.")
    if isinstance(value, (int, float, str)):
        return value
    raise ValueError(f"ParameterProvenance.value must be a number, string or band, got {value!r}.")


def _validate_derivation(value: Any) -> Optional[Derivation]:
    """Validate a :class:`Derivation` from an instance, mapping, or ``None``."""
    if value is None or isinstance(value, Derivation):
        return value
    if isinstance(value, Mapping):
        return Derivation.from_mapping(value)
    raise ValueError(f"Derivation must be a JSON object, got {value!r}.")


def validate_component_sources(value: Any, *, source_label: str = "economic_inputs.json") -> Optional[Dict[str, KpiSource]]:
    """Validate a subject-to-:class:`KpiSource` map, keeping ``None`` distinct from an empty map.

    Raises:
        ValueError: If `value` is neither ``None`` nor a mapping, a source object is invalid, or a source's ``name``
            differs from its subject key.
    """
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{source_label}: component_sources is not an object: {value!r}")
    sources: Dict[str, KpiSource] = {}
    for subject, raw_source in value.items():
        source = (
            raw_source
            if isinstance(raw_source, KpiSource)
            else KpiSource.from_json_object(raw_source, f"{source_label}: component_sources['{subject}']")
        )
        if source.name != subject:
            raise ValueError(
                f"{source_label}: component_sources files the source named '{source.name}' under "
                f"the subject '{subject}'; a component's subject is its runtime name."
            )
        sources[str(subject)] = source
    return sources


OptionalComponentSourcesField = Annotated[
    Optional[Dict[str, KpiSource]],
    PlainValidator(validate_component_sources),
    PlainSerializer(
        lambda value: None if value is None else {subject: src.to_dict() for subject, src in value.items()},
        return_type=Optional[Dict[str, Dict[str, Any]]],
        when_used="json",
    ),
]


def _validate_human_check(value: Any) -> Optional[HumanCheck]:
    """Validate an optional :class:`HumanCheck` from an instance or ``{by, on, what}`` mapping."""
    if value is None or isinstance(value, HumanCheck):
        return value
    return HumanCheck.from_json(dict(value) if isinstance(value, Mapping) else value, "checked")


OptionalHumanCheckField = Annotated[
    Optional[HumanCheck],
    PlainValidator(_validate_human_check),
    PlainSerializer(
        lambda check: check.to_json() if check is not None else None,
        return_type=Optional[Dict[str, str]],
        when_used="json",
    ),
]


class ContractCodecs:
    """Immutable declarative codecs for contract dataclasses crossing into economics JSON."""

    STATED_DATA_ENTRY: ClassVar[DataclassCodec[StatedDataEntry]] = DataclassCodec.for_dataclass(
        StatedDataEntry,
        custom_fields={"checked": OptionalHumanCheckField},
    )
    STATED_PROVENANCE: ClassVar[DataclassCodec[StatedProvenance]] = DataclassCodec.for_dataclass(
        StatedProvenance,
        nested_codecs={StatedDataEntry: STATED_DATA_ENTRY},
        omit_none_fields=("data_entry",),
    )
    PARAMETER_PROVENANCE: ClassVar[DataclassCodec[ParameterProvenance]] = DataclassCodec.for_dataclass(
        ParameterProvenance,
        custom_fields={
            "checked": OptionalHumanCheckField,
            "value": Annotated[
                Union[UncertainValue, float, str],
                BeforeValidator(_validate_provenance_value),
                PlainSerializer(
                    lambda v: v.to_json() if isinstance(v, UncertainValue) else v,
                    return_type=Any,
                    when_used="json",
                ),
            ],
            "derivation": Annotated[
                Optional[Derivation],
                BeforeValidator(_validate_derivation),
                PlainSerializer(
                    lambda v: v.to_json() if v is not None else None,
                    return_type=Optional[Dict[str, Any]],
                    when_used="json",
                ),
            ],
        },
    )
    PORT_ENERGY: ClassVar[DataclassCodec[PortEnergy]] = DataclassCodec.for_dataclass(
        PortEnergy,
        exclude_fields=("energy_per_step_in_kwh",),
        enum_by_name_fields=("role", "carrier", "environment", "peer_kind"),
        omit_none_fields=("heat_energy_of_simulated_period_in_kwh",),
    )
    LOOP_TAG: ClassVar[DataclassCodec[LoopTag]] = DataclassCodec.for_dataclass(
        LoopTag,
        enum_by_name_fields=("carrier",),
        strict_bool_fields=("supplies",),
    )
    METER_ENERGY: ClassVar[DataclassCodec[MeterEnergy]] = DataclassCodec.for_dataclass(
        MeterEnergy,
        enum_by_name_fields=("carrier",),
        strict_bool_fields=("agrees",),
    )
    PORT_ENERGIES: ClassVar[DataclassCodec[PortEnergies]] = DataclassCodec.for_dataclass(
        PortEnergies,
        nested_codecs={PortEnergy: PORT_ENERGY, LoopTag: LOOP_TAG, MeterEnergy: METER_ENERGY},
    )
    COMPONENT_COST_FACTS: ClassVar[DataclassCodec[ComponentCostFacts]] = DataclassCodec.for_dataclass(
        ComponentCostFacts,
        enum_by_name_fields=("asset_class", "size_unit", "lifetime_of_asset_class"),
        empty_string_as_none_fields=("kpi_tag", "lifetime_of_asset_class"),
        nested_codecs={StatedProvenance: STATED_PROVENANCE},
    )


#: Reusable Pydantic field type for :class:`EnergyCarrier` serialized by value.
EnergyCarrierByValue = enum_annotated(EnergyCarrier, mode="value")
#: Reusable Pydantic field type for :class:`ComponentType` serialized by member name.
ComponentTypeByName = enum_annotated(lt.ComponentType, mode="name")
