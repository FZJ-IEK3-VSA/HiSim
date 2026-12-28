"""A component's mutable state as flat dotted keys, and the way back.

A replay, and later a Rust twin, must reproduce everything a component's ``i_simulate`` depends on, which is more than its declared state:
the heat pump also carries the rated lift ``heatpump.delta_t_in_kelvin`` on its compressor object. The
snapshot therefore walks the component's attributes, the plain objects and dataclasses below them up to
:attr:`StateSnapshot.MAXIMUM_DEPTH` levels, and keeps every scalar as ``dotted.path: value``. For example, a heat pump's
snapshot holds ``state.control.elapsed_time_in_seconds: 600``, the same under ``previous_state`` and
``heatpump.delta_t_in_kelvin: 5.0``.

What it keeps, each restored to its type:

- a scalar (``bool``, ``int``, ``float``, ``str``, ``None``, a numpy scalar; an enum as its value);
- a ``NamedTuple`` or frozen dataclass: its class name at its own path and its fields below it. A state may therefore
  hold an enum member at one time and a record at another, or records of different classes: ``state.phase: "off"`` in one
  step, ``state.phase: {"__record__": "Starting"}`` with ``state.phase.remaining_time_in_seconds: 60.0`` in the next;
- a list or tuple of scalars, a numpy array of a numeric dtype (bool, integer, float) and a dict of scalars whose keys
  are all ``str``, each with at most :attr:`StateSnapshot.MAXIMUM_CONTAINER_LENGTH` (4096) items.

What it leaves out:

- every attribute whose name starts with ``_``: state a component keeps in a ``_private`` attribute is not recorded,
  so a replay of that component disagrees and blames the component;
- the wiring (inputs, outputs, the simulation parameters, the configuration, which no step changes), the attributes of
  :attr:`StateSnapshot.SKIPPED_NAMES`, caches named ``*_cache`` or ``*_memo``, and other components;
- pandas tables, arrays of other dtypes, sets, dicts with a key that is not ``str``, containers of objects and
  containers longer than 4096 items. A step that mutates one is not replayed faithfully, and replaying its trace in
  shuffled order shows it (:func:`hisim.component_trace.trace.replay`).

A snapshot is JSON-ready in the dialect of Python's ``json`` module: a float stays a float, so it round-trips bit for
bit, and a NaN or an infinity is written as a bare ``NaN`` or ``Infinity`` token, which strict JSON does not have
(the module docstring of :mod:`hisim.component_trace.trace` says how to read it).
"""

import dataclasses
import enum
import typing
from typing import Any, ClassVar, Dict, FrozenSet, Iterable, Optional

Scalar = Any  # bool, int, float, str or None


def _is_named_tuple(value: Any) -> bool:
    """Whether ``value`` is an instance of a ``NamedTuple`` (immutable, walked by field like a frozen dataclass)."""
    return isinstance(value, tuple) and hasattr(type(value), "_fields")


def _is_immutable_record(value: Any) -> bool:
    """Whether ``value`` is a frozen dataclass or a ``NamedTuple``: replaced in its parent, never changed in place."""
    if _is_named_tuple(value):
        return True
    return dataclasses.is_dataclass(value) and not isinstance(value, type) and bool(getattr(getattr(value, "__dataclass_params__", None), "frozen", False))


class StateSnapshot:
    """Take and restore the flat scalar state of a component (module docstring)."""

    #: How many levels below the component the walk descends: a component's state, its nested records and the
    #: scalars in them (for example a heat pump's ``heatpump.delta_t_in_kelvin``).
    MAXIMUM_DEPTH: ClassVar[int] = 3

    #: Attributes of every component that hold wiring, configuration or bookkeeping, never state.
    SKIPPED_NAMES: ClassVar[FrozenSet[str]] = frozenset(
        {
            "my_simulation_parameters",
            "config",
            "my_config",
            "my_display_config",
            "inputs",
            "outputs",
            "component_name",
            "component_id",
            "default_connections",
            "prepared_series",
        }
    )

    #: Attribute name endings that mark a cache of a pure computation, whose content no result depends on.
    SKIPPED_SUFFIXES: ClassVar[tuple] = ("_cache", "_memo")

    #: The key under which a nested immutable record names its class.
    RECORD_KEY: ClassVar[str] = "__record__"

    @classmethod
    def take(cls, component: Any) -> Dict[str, Scalar]:
        """Return the component's scalar state as ``{dotted.path: value}``, sorted by path.

        Args:
            component: The component, or any object.

        Returns:
            The snapshot.
        """
        found: Dict[str, Scalar] = {}
        cls._walk(component, "", 0, found, {id(component)})
        return dict(sorted(found.items()))

    @classmethod
    def restore(cls, component: Any, snapshot: Dict[str, Scalar], keys: Optional[Iterable[str]] = None) -> None:
        """Set the component's attributes back to a snapshot's values.

        Args:
            component: The component the snapshot was taken of, or one built the same way.
            snapshot: The snapshot.
            keys: Restore only these paths; all of the snapshot's by default.

        Raises:
            KeyError: If a path does not lead to an attribute of the component, or the attribute is not declared to hold
                the recorded class.
        """
        for key in snapshot if keys is None else keys:
            *parents, name = key.split(".")
            chain = [component]
            for parent in parents:
                chain.append(getattr(chain[-1], parent))
            target = chain[-1]
            if not hasattr(target, name):
                raise KeyError(f"The snapshot path {key!r} leads to no attribute of {type(component).__name__}.")
            current = getattr(target, name)
            if cls._names_a_record(snapshot[key]) and snapshot[key] == cls._record_mark(current):
                continue  # the fields follow, each under its own path
            if _is_immutable_record(current) or cls._names_a_record(snapshot[key]):
                value = cls._declared_value(type(target), name, key, snapshot)
            else:
                value = cls._typed_like(current, snapshot[key])
            # A frozen dataclass is a value, possibly shared: it is replaced in its parent, never changed in place.
            for depth in range(len(chain) - 1, -1, -1):
                holder = chain[depth]
                if depth > 0 and _is_immutable_record(holder):
                    value = holder._replace(**{name: value}) if _is_named_tuple(holder) else dataclasses.replace(holder, **{name: value})
                    name = parents[depth - 1]
                    continue
                setattr(holder, name, value)
                break

    @classmethod
    def _record_mark(cls, value: Any) -> Optional[Dict[str, str]]:
        """What stands at the path of an immutable record, for example ``{"__record__": "Starting"}``; None for anything else."""
        return {cls.RECORD_KEY: type(value).__name__} if _is_immutable_record(value) else None

    @classmethod
    def _names_a_record(cls, value: Any) -> bool:
        """Whether a snapshot value is the mark of an immutable record."""
        return isinstance(value, dict) and cls.RECORD_KEY in value

    @classmethod
    def _declared_value(cls, owner: type, name: str, key: str, snapshot: Dict[str, Scalar]) -> Any:
        """A snapshot value as one of the types a class declares for an attribute that now holds another one.

        For example, an attribute declared ``Union[Phase, Starting]`` that holds a ``Starting`` becomes the member of
        ``Phase`` the snapshot names, and the other way round a new ``Starting`` with the fields of the snapshot.

        Args:
            owner: The class that declares the attribute.
            name: The attribute.
            key: The attribute's path in the snapshot.
            snapshot: The snapshot, which also holds the fields of a record.

        Returns:
            The value.

        Raises:
            KeyError: If the class does not declare the record the snapshot names.
        """
        value = snapshot[key]
        declaration = typing.get_type_hints(owner).get(name)
        for declared in typing.get_args(declaration) or (declaration,):
            if cls._names_a_record(value) and getattr(declared, "__name__", None) == value[cls.RECORD_KEY]:
                fields = getattr(declared, "_fields", None) or [field.name for field in dataclasses.fields(declared)]
                return declared(**{field: cls._declared_value(declared, field, f"{key}.{field}", snapshot) for field in fields})
            if isinstance(declared, type) and issubclass(declared, enum.Enum) and value in [member.value for member in declared]:
                return declared(value)
        if cls._names_a_record(value):
            raise KeyError(f"{owner.__name__}.{name} is not declared to hold the {value[cls.RECORD_KEY]} the snapshot names at {key!r}.")
        return value

    @classmethod
    def _walk(cls, obj: Any, prefix: str, depth: int, found: Dict[str, Scalar], seen: set) -> None:
        """Collect the scalars below ``obj`` into ``found``."""
        for name, value in cls._attributes(obj):
            if name.startswith("_") or name in cls.SKIPPED_NAMES or name.endswith(cls.SKIPPED_SUFFIXES):
                continue
            path = f"{prefix}{name}"
            scalar = cls._value(value)
            if scalar is not cls._NOT_SCALAR:
                found[path] = scalar
            elif depth < cls.MAXIMUM_DEPTH and cls._is_plain_object(value) and id(value) not in seen:
                mark = cls._record_mark(value)
                if mark is not None:
                    found[path] = mark
                cls._walk(value, path + ".", depth + 1, found, seen | {id(value)})

    _NOT_SCALAR: ClassVar[object] = object()

    #: Kept for traces written while containers of objects were fingerprinted: such a value is never restored.
    OPAQUE_KEY: ClassVar[str] = "__opaque__"

    #: Containers longer than this are left out: they are tables a component prepares (a year of weather is 35,040
    #: quarter-hours), not state a step carries, and converting them at every call would cost more than the step. A
    #: step that writes into one shows in a shuffled replay of its trace.
    MAXIMUM_CONTAINER_LENGTH: ClassVar[int] = 4096

    @classmethod
    def _value(cls, value: Any) -> Any:  # pylint: disable=too-many-return-statements
        """The JSON-ready form of a scalar, of a list, tuple or array of numbers or of a dict of scalars.

        ``_NOT_SCALAR`` for anything else, a ``NamedTuple`` included, which the walk descends into by field.
        """
        if _is_named_tuple(value):
            return cls._NOT_SCALAR
        scalar = cls._scalar(value)
        if scalar is not cls._NOT_SCALAR:
            return scalar
        import numpy  # pylint: disable=import-outside-toplevel

        if isinstance(value, numpy.ndarray):
            if value.size > cls.MAXIMUM_CONTAINER_LENGTH or value.dtype.kind not in "biuf":
                return cls._NOT_SCALAR
            return value.tolist()
        if isinstance(value, (list, tuple, dict, set)):
            if len(value) > cls.MAXIMUM_CONTAINER_LENGTH:
                return cls._NOT_SCALAR
            items = list(value.values()) if isinstance(value, dict) else list(value)
            converted = [cls._scalar(item) for item in items]
            if not isinstance(value, set) and all(item is not cls._NOT_SCALAR for item in converted):
                if isinstance(value, dict):
                    return {str(key): item for key, item in zip(value.keys(), converted, strict=True)} if all(isinstance(k, str) for k in value) else cls._NOT_SCALAR
                return converted
            # A container of objects is prepared data far more often than state, and digesting it at every call costs
            # more than the step; a step that mutates one shows in a shuffled replay of its trace.
            return cls._NOT_SCALAR
        return cls._NOT_SCALAR

    @staticmethod
    def _typed_like(current: Any, value: Any) -> Any:  # pylint: disable=too-many-return-statements
        """A snapshot value turned back into the type of the attribute it replaces."""
        import numpy  # pylint: disable=import-outside-toplevel

        if isinstance(current, enum.Enum):
            return type(current)(value)
        if isinstance(current, numpy.ndarray):
            return numpy.asarray(value, dtype=current.dtype).reshape(current.shape)
        if isinstance(current, tuple) and isinstance(value, list):
            return tuple(value)
        if isinstance(current, list) and isinstance(value, list):
            return list(value)
        if isinstance(current, dict) and isinstance(value, dict):
            return {**current, **value}
        return value

    @classmethod
    def _scalar(cls, value: Any) -> Any:
        """The JSON-ready form of a scalar, or ``_NOT_SCALAR``."""
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, enum.Enum):
            return value.value
        try:  # numpy scalars
            import numpy  # pylint: disable=import-outside-toplevel

            if isinstance(value, numpy.generic) and numpy.ndim(value) == 0:
                return value.item()
        except ImportError:  # pragma: no cover
            pass
        return cls._NOT_SCALAR

    @staticmethod
    def _attributes(obj: Any) -> Iterable:
        """The attributes of a dataclass or a plain object, in definition order."""
        if _is_named_tuple(obj):
            return list(obj._asdict().items())
        if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            return [(field.name, getattr(obj, field.name)) for field in dataclasses.fields(obj)]
        return list(vars(obj).items()) if hasattr(obj, "__dict__") else []

    @staticmethod
    def _is_plain_object(value: Any) -> bool:
        """Whether the walk descends into ``value``: a dataclass or plain object, not a table, a container or a component."""
        from hisim.component import Component, ComponentInput, ComponentOutput  # pylint: disable=import-outside-toplevel

        if isinstance(value, (Component, ComponentInput, ComponentOutput, type)) or callable(value):
            return False
        if _is_named_tuple(value):
            return True
        module = type(value).__module__.split(".")[0]
        if module in ("pandas", "numpy", "builtins", "typing", "logging"):
            return False
        return dataclasses.is_dataclass(value) or hasattr(value, "__dict__")
