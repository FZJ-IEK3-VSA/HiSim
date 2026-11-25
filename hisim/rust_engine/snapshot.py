"""A component's mutable state as flat dotted keys, and the way back.

A Rust twin must reproduce everything a component's ``i_simulate`` depends on, which is more than its declared state:
the heat pump also carries the lift ``heatpump.hplib_heat_pump.delta_t`` from call to call on its hplib object. The
snapshot therefore walks the component's attributes, the plain objects and dataclasses below them up to
:attr:`StateSnapshot.MAXIMUM_DEPTH` levels, and keeps every scalar as ``dotted.path: value``. For example, a heat pump's
snapshot holds ``state.time_on_heating: 600``, ``previous_state.time_on_heating: 600`` and
``heatpump.hplib_heat_pump.delta_t: 5.0``.

What it leaves out: the wiring (inputs, outputs, the simulation parameters, the configuration, which no step changes),
caches of pure computations, tables (pandas, numpy) and other components. A snapshot is JSON-ready: an enum is its
value, a float stays a float, so it round-trips bit for bit.
"""

import dataclasses
import enum
from typing import Any, ClassVar, Dict, FrozenSet, Iterable, Optional

Scalar = Any  # bool, int, float, str or None


class StateSnapshot:
    """Take and restore the flat scalar state of a component (module docstring)."""

    #: How many levels below the component the walk descends: component → heatpump → hplib_heat_pump → delta_t.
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
            "simulation_repository",
            "my_simulation_repository",
            "calculation_cache",
            "rust_twin",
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

        Args:
            component: The component the snapshot was taken of, or one built the same way.
            snapshot: The snapshot.
            keys: Restore only these paths; all of the snapshot's by default.

        Raises:
            KeyError: If a path does not lead to an attribute of the component.
        """
        for key in snapshot if keys is None else keys:
            *parents, name = key.split(".")
            target = component
            for parent in parents:
                target = getattr(target, parent)
            if not hasattr(target, name):
                raise KeyError(f"The snapshot path {key!r} leads to no attribute of {type(component).__name__}.")
            current = getattr(target, name)
            value = snapshot[key]
            if isinstance(current, enum.Enum):
                value = type(current)(value)
            setattr(target, name, value)

    @classmethod
    def _walk(cls, obj: Any, prefix: str, depth: int, found: Dict[str, Scalar], seen: set) -> None:
        """Collect the scalars below ``obj`` into ``found``."""
        for name, value in cls._attributes(obj):
            if name.startswith("_") or name in cls.SKIPPED_NAMES or name.endswith(cls.SKIPPED_SUFFIXES):
                continue
            path = f"{prefix}{name}"
            scalar = cls._scalar(value)
            if scalar is not cls._NOT_SCALAR:
                found[path] = scalar
            elif depth < cls.MAXIMUM_DEPTH and cls._is_plain_object(value) and id(value) not in seen:
                seen.add(id(value))
                cls._walk(value, path + ".", depth + 1, found, seen)

    _NOT_SCALAR: ClassVar[object] = object()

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
        if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            return [(field.name, getattr(obj, field.name)) for field in dataclasses.fields(obj)]
        return list(vars(obj).items()) if hasattr(obj, "__dict__") else []

    @staticmethod
    def _is_plain_object(value: Any) -> bool:
        """Whether the walk descends into ``value``: a dataclass or plain object, not a table, a container or a component."""
        from hisim.component import Component, ComponentInput, ComponentOutput  # pylint: disable=import-outside-toplevel

        if isinstance(value, (Component, ComponentInput, ComponentOutput, type)) or callable(value):
            return False
        module = type(value).__module__.split(".")[0]
        if module in ("pandas", "numpy", "builtins", "typing", "logging"):
            return False
        return dataclasses.is_dataclass(value) or hasattr(value, "__dict__")
