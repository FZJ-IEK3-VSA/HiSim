"""Reads and writes the JSON files of the economics: one Pydantic model per record, built from the record's dataclass.

:class:`DataclassCodec` turns the fields and type hints of a dataclass into a Pydantic model, so no record lists its
fields a second time. The types below it say how the economics' own types stand in a file: a bare number or a
``{min, best_estimate, max}`` band for an `UncertainValue`, an enum by value or member name, a `PerSlot` as an object
of its slots. A field in a form of its own is stated as a Pydantic type, so a module that has one imports Pydantic too.
:func:`validated` words every fault with its path, and :func:`require_schema_version` refuses a file of another version.

A key a record does not know is refused, since it is most likely a typo whose value would be lost without a word. The one
exception are the keys a record lists as ignored: the notes in the tariff catalogue (`tariffs.TariffCodecs`).
"""

from __future__ import annotations

import dataclasses
import enum
import typing
from collections import abc
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Dict, Generic, Mapping, Optional, Sequence, Tuple, Type, TypeVar, Union, get_args, get_origin

from pydantic import (
    AfterValidator,
    AllowInfNan,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    PlainValidator,
    Strict,
    StrictBool,
    StrictInt,
    ValidationError,
    create_model,
)

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.uncertainty import PerSlot, Slot, UncertainValue
from hisim.economics.plain_messages import PlainMessages

EnumT = TypeVar("EnumT", bound=enum.Enum)
DomainT = TypeVar("DomainT")
ModelT = TypeVar("ModelT", bound=BaseModel)


class SchemaVersions:
    """The version key and number of the versioned economics files."""

    #: Top-level key carrying the integer schema version in ``economic_inputs.json`` and ``lifecycle_costs.json``.
    KEY: ClassVar[str] = "schema_version"
    #: Current schema version of both files.
    CURRENT: ClassVar[int] = 1

    @classmethod
    def is_stated(cls, raw: Any, expected: int) -> bool:
        """Return whether a parsed file or record states the integer version `expected`; ``true``, ``1.0`` and ``"1"`` are none.

        Args:
            raw: The parsed value; one that is no object states no version.
            expected: The version looked for.
        """
        found = raw.get(cls.KEY) if isinstance(raw, Mapping) else None
        return isinstance(found, int) and not isinstance(found, bool) and found == expected


def require_schema_version(raw: Any, *, expected: int, source: str) -> None:
    """Refuse a versioned economics file whose ``schema_version`` is absent or another than the expected one.

    Args:
        raw: The parsed file.
        expected: The version this HiSim reads.
        source: The file, for the error message.

    Raises:
        CostDataError: If `raw` is not an object, or its version is absent or not the integer `expected` (``true``,
            ``1.0`` and ``"1"`` are refused).
    """
    if not SchemaVersions.is_stated(raw, expected):
        found = raw.get(SchemaVersions.KEY) if isinstance(raw, Mapping) else None
        raise CostDataError(
            f"{source}: {SchemaVersions.KEY} is {found!r}, this HiSim reads {expected}. An older HiSim writes none. Run the simulation "
            f"again; `python -m hisim.economics evaluate <directory> --parameters <file>` is enough if the economic_inputs.json there states {expected}."
        )


class EconomicsCodecModel(BaseModel):
    """Base of the models: frozen, without unknown keys, and a field with another name in the file is accepted under both names."""

    # Every simulation imports these models and only the ones that price or read a file use them, so each is built at its first use.
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True, populate_by_name=True, defer_build=True, extra="forbid")


def file_model(model_name: str, /, **fields: Any) -> Type[BaseModel]:
    """Return a model of the economics' files from its fields, each given as its type and its default or ``Field``; it refuses any other key.

    The types are values computed at run time, such as ``Dict[enum_field(Actor), UncertainField]``, which a type checker
    cannot read, so the fields pass here as ``Any``. Example: ``file_model("Place", country=(str, "DE"))``.

    Args:
        model_name: The model's name, which pydantic shows in a fault.
        fields: The fields by name.
    """
    return create_model(model_name, __base__=EconomicsCodecModel, **fields)


def validated(model: Type[ModelT], raw: Any, where: str) -> ModelT:
    """Validate a JSON value and name every fault with its path.

    Example: ``"economic_inputs.json: cost_facts.0.facts.size: '8' is not a number."``

    Args:
        model: The model of the record.
        raw: The parsed JSON value.
        where: The file or record, for the error message.

    Raises:
        CostDataError: If the value does not fit the model.
    """
    try:
        return model.model_validate(raw)
    except ValidationError as error:
        faults = []
        for err in error.errors():
            # The message for a missing or unknown key names the key, so the path ends at the object it belongs to.
            path = err["loc"][:-1] if err["type"] in PlainMessages.AFTER_THE_KEY else err["loc"]
            faults.append(": ".join([*([".".join(map(str, path))] if path else []), PlainMessages.of(err)]))
        raise CostDataError(f"{where}: {'; '.join(faults)}") from error


# ---------------------------------------------------------------------- types of single fields


FiniteFloat = Annotated[float, Strict(), AllowInfNan(False)]
UncertainField = Annotated[
    UncertainValue,
    PlainValidator(lambda value: value if isinstance(value, UncertainValue) else UncertainValue.from_json(value)),
    PlainSerializer(UncertainValue.to_json, when_used="json"),
]


class EnumSpelling(enum.Enum):
    """How an enum member stands in a file."""

    #: By its value, e.g. ``"HeatPump"``.
    VALUE = "value"
    #: By its member name, e.g. ``"HEAT_PUMP"``.
    NAME = "name"
    #: Written by value, read by either, for files people write by hand.
    VALUE_OR_NAME = "value_or_name"


def parse_enum(enum_cls: Type[EnumT], spelling: EnumSpelling, value: Any) -> EnumT:
    """Return the member a file spells, e.g. ``ComponentType.HEAT_PUMP`` for ``"HEAT_PUMP"`` by name.

    Args:
        enum_cls: The enum.
        spelling: Whether the file spells members by value, by name or by either (the value first).
        value: The value in the file; a member is returned as it is.

    Raises:
        ValueError: If `value` spells no member.
    """
    if isinstance(value, enum_cls):
        return value
    if spelling is not EnumSpelling.NAME:
        try:
            return enum_cls(value)
        except ValueError:
            pass
    if spelling is not EnumSpelling.VALUE and isinstance(value, str) and value in enum_cls.__members__:
        return enum_cls.__members__[value]
    accepted = ", ".join(enum_cls.__members__ if spelling is EnumSpelling.NAME else (repr(member.value) for member in enum_cls))
    raise ValueError(f"{value!r} is no {enum_cls.__name__} {spelling.value.replace('_', ' ')}; expected one of {accepted}.")


def enum_field(enum_cls: Type[EnumT], spelling: EnumSpelling = EnumSpelling.VALUE) -> Any:
    """Return the Pydantic type of an enum field, list item or object key."""
    return Annotated[
        enum_cls,
        PlainValidator(lambda value: parse_enum(enum_cls, spelling, value)),
        PlainSerializer(lambda member: member.name if spelling is EnumSpelling.NAME else member.value, return_type=str, when_used="json"),
    ]


def _first_difference(raw: Any, read: Any, path: str) -> Optional[str]:
    """Return where a file's value first differs from what its record makes of it, or None if the record keeps all of it.

    A contract's own reader turns ``"2400"`` and ``true`` into numbers and drops a key it does not know; the record written
    again shows it. ``2400`` and ``2400.0`` are the same number, and a null key the record leaves out says nothing. NaN
    differs from itself, so it is refused as well.

    Args:
        raw: The value in the file.
        read: The value the record read from it writes.
        path: The path of the value inside the record, with a full stop behind it; empty for the record itself.
    """
    where = f"{path[:-1]}: " if path else ""
    if isinstance(raw, Mapping) and isinstance(read, Mapping):
        unknown = [key for key, value in raw.items() if key not in read and value is not None]
        if unknown:
            return f"{where}{unknown[0]!r} is not an accepted key here."
        pairs = [(raw[key], read[key], f"{path}{key}.") for key in raw if key in read]
    elif isinstance(raw, (list, tuple)) and isinstance(read, (list, tuple)) and len(raw) == len(read):
        pairs = [(old, new, f"{path}{index}.") for index, (old, new) in enumerate(zip(raw, read, strict=True))]
    else:
        same_kind = type(raw) is type(read) or {type(raw), type(read)} == {int, float}
        return None if same_kind and raw == read else f"{where}{raw!r} is not accepted here."
    differences = (_first_difference(old, new, inner) for old, new, inner in pairs)
    return next((difference for difference in differences if difference is not None), None)


def contract_field(record_type: Any) -> Any:
    """Return the Pydantic type of a record of `hisim.contracts` that brings its own `to_json` and `from_json`.

    The contracts are used below the economics too and cannot import this module. A missing key or a value of the wrong
    type, which their `from_json` reports as `KeyError` or `TypeError`, becomes a fault with a path here, and so does
    a value it converts or a key it ignores.
    """

    def read(value: Any) -> Any:
        if isinstance(value, record_type):
            record, raw = value, value.to_json()
        elif isinstance(value, Mapping):
            try:
                record, raw = record_type.from_json(value), value
            except KeyError as error:
                raise ValueError(f"{error.args[0]!r} is missing in the {record_type.__name__}.") from error
            except (AttributeError, TypeError, OverflowError) as error:
                raise ValueError(f"A value of the {record_type.__name__} has the wrong type: {error}.") from error
        else:
            raise ValueError(f"{value!r} is not an object.")
        difference = _first_difference(raw, record.to_json(), "")
        if difference is not None:
            raise ValueError(difference)
        return record

    return Annotated[record_type, PlainValidator(read), PlainSerializer(record_type.to_json, when_used="json")]


@dataclass(frozen=True)
class PerSlotSpec:
    """How a `PerSlot` field stands in a file where that is not simply an object of all three slots.

    Attributes:
        omit_none: Leave a slot without a value out when writing.
        exclude: Slots the file never holds: writing leaves them out, reading refuses them.
        missing_as_none: Read an absent slot as None; otherwise it is refused.
        none_as_empty: Write a field without a value as ``{}``, and read ``{}`` as None.
    """

    omit_none: bool = False
    exclude: Tuple[Slot, ...] = ()
    missing_as_none: bool = False
    none_as_empty: bool = False


def per_slot_field(item_type: Any, spec: PerSlotSpec, context: str) -> Any:
    """Return the Pydantic type of a `PerSlot` field; the slots' names stay the business of `PerSlot`.

    Args:
        item_type: The Pydantic type of one slot's value.
        spec: How the field deviates from an object of all three slots.
        context: Record and field name, for the errors of `PerSlot.from_stored`.
    """

    excluded = {slot.value for slot in spec.exclude}

    def as_stored(value: Any) -> Any:
        if isinstance(value, PerSlot):
            return value.to_stored(exclude=spec.exclude)
        if isinstance(value, Mapping) and excluded & value.keys():
            raise ValueError(f"{context} never states the slot(s) {', '.join(sorted(excluded & value.keys()))} in a file.")
        return value

    def build(stored: Dict[str, Any]) -> PerSlot[Any]:
        return PerSlot.from_stored(stored, context=context, default=None) if spec.missing_as_none else PerSlot.from_stored(stored, context=context)

    def write(value: Optional[PerSlot[Any]]) -> Dict[str, Any]:
        return {} if value is None else value.to_stored(omit_none=spec.omit_none, exclude=spec.exclude)

    slots = Annotated[Dict[str, item_type], BeforeValidator(as_stored), AfterValidator(build)]
    if spec.none_as_empty:
        return Annotated[Optional[slots], BeforeValidator(lambda value: None if value == {} else value), PlainSerializer(write, when_used="json")]
    return Annotated[slots, PlainSerializer(write, when_used="json")]


# ---------------------------------------------------------------------- records


@dataclass(frozen=True)
class _FieldTypes:
    """Turns the type hints of one dataclass into the Pydantic types of its JSON fields."""

    SCALARS: ClassVar[Mapping[Any, Any]] = {UncertainValue: UncertainField, int: StrictInt, float: FiniteFloat, bool: StrictBool}

    target: Type[Any]
    enum_spellings: Mapping[str, EnumSpelling]
    per_slot_fields: Mapping[str, PerSlotSpec]
    nested: Mapping[Any, Any]

    def spec(self, name: str) -> PerSlotSpec:
        """Return how the `PerSlot` of field `name` stands in the file."""
        return self.per_slot_fields.get(name, PerSlotSpec())

    def of(self, hint: Any, name: str) -> Any:
        """Return the type for the hint of field `name`; the hints inside a list, object or `Optional` are turned as well.

        Raises:
            TypeError: If a nested record has no adapter in `nested`: Pydantic would read it without the rules of this module,
                ``"1"`` as 1 for example.
        """
        origin, args = get_origin(hint), get_args(hint)
        if origin is Union:
            (present,) = (arg for arg in args if arg is not type(None))
            kind = self.of(present, name)
            # An `Optional` around a type that writes None as {} itself would write null.
            return kind if get_origin(present) is PerSlot and self.spec(name).none_as_empty else Optional[kind]
        if origin is PerSlot:
            return per_slot_field(self.of(args[0], name), self.spec(name), f"{self.target.__name__}.{name}")
        if origin in (dict, abc.Mapping):
            return Dict[self.of(args[0], name), self.of(args[1], name)]  # type: ignore[misc]
        if origin in (list, tuple):
            return origin[(self.of(args[0], name), *args[1:])]
        if isinstance(hint, type) and issubclass(hint, enum.Enum):
            return enum_field(hint, self.enum_spellings.get(name, EnumSpelling.VALUE))
        kind = self.nested.get(hint, self.SCALARS.get(hint, hint))
        if kind is hint and dataclasses.is_dataclass(hint):
            raise TypeError(f"{self.target.__name__}.{name} holds a {hint}, for which `nested` has no type.")
        return kind


class DataclassCodec(Generic[DomainT]):
    """Reads and writes one dataclass as a JSON object with one key per field, in the order of the fields.

    A key the dataclass does not know is refused, and so is a missing one whose field has no default. Numbers, flags
    and texts are not converted into each other. Example::

        DataclassCodec(BillingDeterminants).from_json({"carrier": "ELECTRICITY", "energy_bought_in_kwh": 3200.0})
    """

    #: The values an `omit_empty_fields` field is left out with.
    EMPTY: ClassVar[Tuple[Any, ...]] = (None, {}, [], "")

    def __init__(
        self,
        target: Type[DomainT],
        *,
        requires_every_key: bool = False,
        exclude_fields: Sequence[str] = (),
        omit_empty_fields: Sequence[str] = (),
        enum_spellings: Mapping[str, EnumSpelling] = {},
        per_slot_fields: Mapping[str, PerSlotSpec] = {},
        nested: Mapping[Any, Any] = {},
        custom_fields: Mapping[str, Any] = {},
        json_names: Mapping[str, str] = {},
        grouped_fields: Mapping[str, Sequence[str]] = {},
        ignored_keys: Sequence[str] = (),
    ) -> None:
        """Build the model from the type hints of the dataclass.

        Args:
            target: The dataclass.
            requires_every_key: Refuse a missing key also where the field has a default. For the files HiSim writes itself:
                they hold every key, so one that lacks a key is damaged, and the default would be an invented value.
            exclude_fields: Fields the file does not hold; reading gives them their default.
            omit_empty_fields: Fields left out when writing while they are None or empty; reading gives them their default.
            enum_spellings: Field name -> how its enum stands in the file; by value without an entry.
            per_slot_fields: Field name -> how its `PerSlot` stands in the file.
            nested: Record type -> its Pydantic type, from :meth:`as_field` or :func:`contract_field`.
            custom_fields: Field name -> its Pydantic type, where the type hint does not give it.
            json_names: Field name -> its key in the file, where the two differ.
            grouped_fields: Key in the file -> the fields that stand together in an object under it, at the place of the first.
            ignored_keys: Keys the file may hold beside the fields; they are read over and never written.

        Raises:
            ValueError: If an option names a field the dataclass does not have; the rule would silently apply to nothing.
            TypeError: If a nested record has no adapter in `nested`.
        """
        self.target = target
        self._groups = {key: tuple(names) for key, names in grouped_fields.items()}
        infos = dataclasses.fields(target)  # type: ignore[arg-type]
        options = (exclude_fields, omit_empty_fields, enum_spellings, per_slot_fields, custom_fields, json_names, *self._groups.values())
        unknown = {name for option in options for name in option} - {info.name for info in infos}
        if unknown:
            raise ValueError(f"The codec of {target.__name__} has options for {sorted(unknown)}, which are no fields of it.")
        self._keys_left_out_when_empty = {json_names.get(name, name) for name in omit_empty_fields}
        types = _FieldTypes(target, enum_spellings, per_slot_fields, nested)
        hints = typing.get_type_hints(target)
        definitions: Dict[str, Any] = {}
        for info in infos:
            if info.name in exclude_fields:
                continue
            settings: Dict[str, Any] = {"alias": json_names[info.name]} if info.name in json_names else {}
            if not requires_every_key or info.name in omit_empty_fields:
                if info.default is not dataclasses.MISSING:
                    settings["default"] = info.default
                elif info.default_factory is not dataclasses.MISSING:
                    settings["default_factory"] = info.default_factory
            definitions[info.name] = (custom_fields.get(info.name) or types.of(hints[info.name], info.name), Field(**settings))
        self._field_names = tuple(definitions)
        # Whatever the value of an ignored key is, it is neither checked nor written.
        ignored: Dict[str, Any] = {key: (Any, Field(default=None, exclude=True)) for key in ignored_keys}
        self._group_models = {
            key: file_model(f"{target.__name__}Codec {key}", **{name: definitions[name] for name in names}, **ignored) for key, names in self._groups.items()
        }
        group_of = {name: key for key, names in self._groups.items() for name in names}
        placed: Dict[str, Any] = {}
        for name, definition in definitions.items():
            if name not in group_of:
                placed[name] = definition
            elif group_of[name] not in placed:
                model = self._group_models[group_of[name]]
                required = any(member.is_required() for member in model.model_fields.values())
                placed[group_of[name]] = (model, ... if required else Field(default_factory=model))
        self.model = file_model(f"{target.__name__}Codec", **placed, **ignored)

    def as_json(self, instance: DomainT) -> Dict[str, Any]:
        """Return the record as its file holds it.

        Raises:
            CostDataError: If the file could not be read back: a field holds a value such as NaN, or the record's own checks
                refuse what it was changed to after it was made.
        """
        where = self.target.__name__
        parsed = validated(self.model, self._values(instance), where)
        try:
            return self._dumped(self._build(parsed))
        except CostDataError:
            raise
        except ValueError as error:
            raise CostDataError(f"{where}: {error}") from error

    def from_json(self, raw: Any, where: Optional[str] = None) -> DomainT:
        """Read a record :meth:`as_json` wrote or a person wrote by hand.

        Args:
            raw: The parsed JSON object.
            where: The file or place it stands in, for the error message; the record's name without it.

        Raises:
            CostDataError: If the object does not fit the record.
            ValueError: If the record's own checks refuse the values.
        """
        return self._build(validated(self.model, raw, where or self.target.__name__))

    def as_field(self) -> Any:
        """Return the Pydantic type of this record inside another one.

        A record that is written is checked like one that is read, so a fault in it is named with its path too. The checked
        record is then written as it is; otherwise it would be checked once for every level it is nested in.
        """

        def read(value: Any) -> DomainT:
            return self._build(self.model.model_validate(self._values(value) if isinstance(value, self.target) else value))

        return Annotated[self.target, PlainValidator(read), PlainSerializer(self._dumped, when_used="json")]

    def _values(self, instance: DomainT) -> Dict[str, Any]:
        """Return the fields of a record as its model takes them, the grouped ones in an object under their key."""
        values = {name: getattr(instance, name) for name in self._field_names}
        groups = {key: {name: values.pop(name) for name in names} for key, names in self._groups.items()}
        return {**values, **groups}

    def _dumped(self, instance: DomainT) -> Dict[str, Any]:
        """Return a checked record as its file holds it."""
        values = self._values(instance)
        values.update({key: model.model_construct(**values[key]) for key, model in self._group_models.items()})
        raw = self.model.model_construct(**values).model_dump(mode="json", by_alias=True)
        return {key: value for key, value in raw.items() if key not in self._keys_left_out_when_empty or value not in self.EMPTY}

    def _build(self, parsed: BaseModel) -> DomainT:
        """Return the dataclass with the values of its validated model."""
        place = {name: getattr(parsed, key) for key, names in self._groups.items() for name in names}
        return self.target(**{name: getattr(place.get(name, parsed), name) for name in self._field_names})
