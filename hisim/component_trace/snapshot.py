"""A component's mutable state as flat dotted keys, and the way back.

A replay, and later a Rust twin, must reproduce everything a component's ``i_simulate`` depends on, which is more than its declared state:
the heat pump also carries the rated lift ``heatpump.delta_t_in_kelvin`` on its compressor object. The
snapshot therefore walks the component's attributes, the plain objects and dataclasses below them up to
:attr:`StateSnapshot.MAXIMUM_DEPTH` levels, and keeps every scalar as ``dotted.path: value``. For example, a heat pump's
snapshot holds ``state.control.elapsed_time_in_seconds: 600``, the same under ``previous_state`` and
``heatpump.delta_t_in_kelvin: 5.0``.

What it keeps, each restored to its type:

- a scalar (``bool``, ``int``, ``float``, ``str``, ``None``, a numpy scalar; an enum as its value);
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

        Fields of a frozen dataclass or ``NamedTuple`` are applied together in one replacement so cross-field
        invariants on immutable records see the complete restored state rather than half-updated intermediates.

        Args:
            component: The component the snapshot was taken of, or one built the same way.
            snapshot: The snapshot.
            keys: Restore only these paths; all of the snapshot's by default.

        Raises:
            KeyError: If a path does not lead to an attribute of the component.
        """
        tree: Dict[str, Any] = {}
        for key in snapshot if keys is None else keys:
            parts = key.split(".")
            node = tree
            for part in parts[:-1]:
                branch = node.setdefault(part, {})
                if not isinstance(branch, dict):
                    raise KeyError(f"The snapshot path {key!r} conflicts with a scalar attribute of {type(component).__name__}.")
                node = branch
            node[parts[-1]] = (cls._NOT_SCALAR, key, snapshot[key])
        cls._apply(component, tree, depth=0, root_name=type(component).__name__)

    @classmethod
    def _apply(cls, target: Any, tree: Dict[str, Any], *, depth: int, root_name: str) -> Any:
        """Apply a nested update tree bottom-up, replacing immutable records atomically."""
        updates: Dict[str, Any] = {}
        for name, entry in tree.items():
            if isinstance(entry, tuple) and len(entry) == 3 and entry[0] is cls._NOT_SCALAR:
                _, full_key, raw_value = entry
                if not hasattr(target, name):
                    raise KeyError(f"The snapshot path {full_key!r} leads to no attribute of {root_name}.")
                updates[name] = cls._typed_like(getattr(target, name), raw_value)
            else:
                if not hasattr(target, name):
                    first_key = cls._first_key(entry)
                    raise KeyError(f"The snapshot path {first_key!r} leads to no attribute of {root_name}.")
                updates[name] = cls._apply(getattr(target, name), entry, depth=depth + 1, root_name=root_name)
        if depth > 0 and _is_immutable_record(target):
            return target._replace(**updates) if _is_named_tuple(target) else dataclasses.replace(target, **updates)
        for name, value in updates.items():
            setattr(target, name, value)
        return target

    @classmethod
    def _first_key(cls, tree: Dict[str, Any]) -> str:
        """Return the first leaf dotted path stored under a nested update subtree."""
        for entry in tree.values():
            if isinstance(entry, tuple) and len(entry) == 3 and entry[0] is cls._NOT_SCALAR:
                return str(entry[1])
            return cls._first_key(entry)
        return ""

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
