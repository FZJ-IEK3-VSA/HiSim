"""Reads and writes the JSON files of the economics: one Pydantic model per record, built from the record's dataclass.

:class:`DataclassCodec` turns the fields and type hints of a dataclass into a Pydantic model, so no record lists its
fields a second time. The types below it say how the economics' own types stand in a file: a bare number or a
``{min, best_estimate, max}`` band for an `UncertainValue`, an enum by value or member name, a `PerSlot` as an object
of its slots. :func:`validated` words every fault with its path, and :func:`require_schema_version` refuses a file
of another version.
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
    found = raw.get(SchemaVersions.KEY) if isinstance(raw, Mapping) else None
    if not isinstance(found, int) or isinstance(found, bool) or found != expected:
        raise CostDataError(
            f"{source}: {SchemaVersions.KEY} is {found!r}, this HiSim reads {expected}. An older HiSim writes none. Run the simulation "
            f"again; `python -m hisim.economics evaluate <directory> --parameters <file>` is enough if the economic_inputs.json there states {expected}."
        )


class EconomicsCodecModel(BaseModel):
    """Base of the models: frozen, and a field with another name in the file is accepted under both names."""

    # Every simulation imports these models and only the ones that price or read a file use them, so each is built at its first use.
    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True, populate_by_name=True, defer_build=True)


def file_model(model_name: str, /, *, refuses_unknown_keys: bool = False, **fields: Any) -> Type[BaseModel]:
    """Return a model of the economics' files from its fields, each given as its type and its default or ``Field``.

    The types are values computed at run time, such as ``Dict[enum_field(Actor), UncertainField]``, which a type checker
    cannot read, so the fields pass here as ``Any``. Example: ``file_model("Place", country=(str, "DE"))``.

    Args:
        model_name: The model's name, which pydantic shows in a fault.
        refuses_unknown_keys: Whether a key that is no field is a fault rather than ignored.
        fields: The fields by name.
    """
    settings: Any = {"extra": "forbid"} if refuses_unknown_keys else None
    return create_model(model_name, __base__=EconomicsCodecModel, __cls_kwargs__=settings, **fields)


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


def _read_uncertain_value(value: Any) -> UncertainValue:
    """Return a value as it is, or read a bare number or a band."""
    if isinstance(value, UncertainValue):
        return value
    try:
        return UncertainValue.from_json(value)
    except OverflowError as error:
        raise ValueError(f"{value!r} is too large a number.") from error


StrictInt = Annotated[int, Strict()]
FiniteFloat = Annotated[float, Strict(), AllowInfNan(False)]
UncertainField = Annotated[
    UncertainValue,
    PlainValidator(_read_uncertain_value),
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
        for member in enum_cls:
            if member.value == value:
                return member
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


def contract_field(record_type: Any) -> Any:
    """Return the Pydantic type of a record of `hisim.contracts` that brings its own `to_json` and `from_json`.

    The contracts are used below the economics too and cannot import this module. A missing key or a value of the wrong
    type, which their `from_json` reports as `KeyError` or `TypeError`, becomes a fault with a path here.
    """

    def read(value: Any) -> Any:
        if isinstance(value, record_type):
            return value
        if not isinstance(value, Mapping):
            raise ValueError(f"{value!r} is not an object.")
        try:
            return record_type.from_json(value)
        except KeyError as error:
            raise ValueError(f"{error.args[0]!r} is missing in the {record_type.__name__}.") from error
        except (TypeError, OverflowError) as error:
            raise ValueError(f"A value of the {record_type.__name__} has the wrong type: {error}.") from error

    return Annotated[record_type, PlainValidator(read), PlainSerializer(record_type.to_json, when_used="json")]


@dataclass(frozen=True)
class PerSlotSpec:
    """How a `PerSlot` field stands in a file where that is not simply an object of all three slots.

    Attributes:
        omit_none: Leave a slot without a value out when writing.
        exclude: Slots the file never holds.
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

    def as_stored(value: Any) -> Any:
        return value.to_stored() if isinstance(value, PerSlot) else value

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
        """Return the type for the hint of field `name`; the hints inside a list, object or `Optional` are turned as well."""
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
        return self.nested.get(hint, self.SCALARS.get(hint, hint))


class DataclassCodec(Generic[DomainT]):
    """Reads and writes one dataclass as a JSON object with one key per field, in the order of the fields.

    A key the dataclass does not know is refused, and so is a missing one whose field has no default. Numbers, flags
    and texts are not converted into each other. Example::

        DataclassCodec(BillingDeterminants).from_json({"carrier": "ELECTRICITY", "energy_bought_in_kwh": 3200.0})
    """

    def __init__(
        self,
        target: Type[DomainT],
        *,
        exclude_fields: Sequence[str] = (),
        omit_empty_fields: Sequence[str] = (),
        enum_spellings: Mapping[str, EnumSpelling] = {},
        per_slot_fields: Mapping[str, PerSlotSpec] = {},
        nested: Mapping[Any, Any] = {},
        custom_fields: Mapping[str, Any] = {},
        json_defaults: Mapping[str, Any] = {},
        json_names: Mapping[str, str] = {},
    ) -> None:
        """Build the model from the type hints of the dataclass.

        Args:
            target: The dataclass.
            exclude_fields: Fields the file does not hold; reading gives them their default.
            omit_empty_fields: Fields left out when writing while they are None or empty.
            enum_spellings: Field name -> how its enum stands in the file; by value without an entry.
            per_slot_fields: Field name -> how its `PerSlot` stands in the file.
            nested: Record type -> its Pydantic type, from :meth:`as_field` or :func:`contract_field`.
            custom_fields: Field name -> its Pydantic type, where the type hint does not give it.
            json_defaults: Field name -> what a missing key means, where that is not the field's own default.
            json_names: Field name -> its key in the file, where the two differ.
        """
        self.target = target
        self._omit_empty_fields = tuple(omit_empty_fields)
        types = _FieldTypes(target, enum_spellings, per_slot_fields, nested)
        hints = typing.get_type_hints(target)
        definitions: Dict[str, Any] = {}
        for info in dataclasses.fields(target):  # type: ignore[arg-type]
            if info.name in exclude_fields:
                continue
            settings: Dict[str, Any] = {"alias": json_names[info.name]} if info.name in json_names else {}
            if info.name in json_defaults:
                settings["default"] = json_defaults[info.name]
            elif info.default is not dataclasses.MISSING:
                settings["default"] = info.default
            elif info.default_factory is not dataclasses.MISSING:
                settings["default_factory"] = info.default_factory
            definitions[info.name] = (custom_fields.get(info.name) or types.of(hints[info.name], info.name), Field(**settings))
        self._field_names = tuple(definitions)
        self.model = file_model(f"{target.__name__}Codec", refuses_unknown_keys=True, **definitions)

    def to_json(self, instance: DomainT) -> Dict[str, Any]:
        """Return the record as its file holds it.

        Raises:
            CostDataError: If a field holds a value its file could not be read back with, such as NaN.
        """
        values = {name: getattr(instance, name) for name in self._field_names}
        raw = validated(self.model, values, self.target.__name__).model_dump(mode="json", by_alias=True)
        return {key: value for key, value in raw.items() if key not in self._omit_empty_fields or value not in (None, {})}

    def from_json(self, raw: Any, where: Optional[str] = None) -> DomainT:
        """Read a record :meth:`to_json` wrote or a person wrote by hand.

        Args:
            raw: The parsed JSON object.
            where: The file or place it stands in, for the error message; the record's name without it.

        Raises:
            CostDataError: If the object does not fit the record.
            ValueError: If the record's own checks refuse the values.
        """
        return self._build(validated(self.model, raw, where or self.target.__name__))

    def as_field(self) -> Any:
        """Return the Pydantic type of this record inside another one."""

        def read(value: Any) -> DomainT:
            return value if isinstance(value, self.target) else self._build(self.model.model_validate(value))

        return Annotated[self.target, PlainValidator(read), PlainSerializer(self.to_json, when_used="json")]

    def _build(self, parsed: BaseModel) -> DomainT:
        """Return the dataclass with the values of its validated model."""
        return self.target(**{name: getattr(parsed, name) for name in self._field_names})
