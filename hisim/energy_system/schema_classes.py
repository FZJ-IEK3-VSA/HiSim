"""What a schema may say about a component class: which classes exist, and what a field holds.

Two questions stand between HiSim's declarations and a JSON Schema of the energy-system format,
and neither belongs to the assembly of the schema document itself. The first is *which* component
classes a file may name at all: not a maintained list, but every component whose configuration
class declares a preset or a named constructor, because that declaration is exactly what makes a
class configurable from a file. The second is what a single configuration field accepts, which
means translating a Python annotation into the JSON Schema that admits the same values.

Both answers are useful beyond the schema — a command line listing what can be configured asks
the first, and any renderer of a configuration asks the second — so they live here rather than
inside the exporter, and the exporter next door
(:mod:`hisim.energy_system.schema_export`) is left with the assembly alone.

This module imports HiSim's component tree, which the rest of the reading and validating path
deliberately does not. That is inherent to what it does: the set of configurable classes cannot
be known without importing them. It is therefore never imported by the loader, the model or the
structural validator, and never re-exported from the package.
"""

from __future__ import annotations

import collections.abc
import dataclasses
import enum
import importlib
import inspect
import pkgutil
import sys
import types
import typing
from types import NoneType
from typing import Any, Dict, List, Optional, Tuple

from hisim.config.introspection import describe_config
from hisim.config.presets import is_decodable_annotation
from hisim.config.sizing import _AutoSize


class ComponentClassScan:
    """Finds the component classes an energy-system file may name, and their config classes.

    The set is not a list somebody maintains: it is every component in :mod:`hisim.components`
    whose configuration class declares at least one preset or named constructor, because that
    declaration is exactly what makes a class configurable from a file. Discovering it by import
    means the schema follows the conversion automatically — a class that gains its first preset
    appears in the next export, and no second registry can fall out of step with the first.

    A module that cannot be imported at all (an optional third-party dependency missing on this
    machine, typically) is skipped rather than fatal, because an export must still produce a
    usable schema on a partial installation; the classes such a module holds are simply absent
    from it, exactly as they are absent from that installation.
    """

    #: The package every component of HiSim lives in, walked recursively.
    COMPONENTS_PACKAGE: str = "hisim.components"

    #: The constructor parameter whose annotation names a component's configuration class. It is
    #: the one place in HiSim where the pairing between a component and its configuration is
    #: written down, so it is the one place read here.
    CONFIG_PARAMETER: str = "config"

    @classmethod
    def collect(cls) -> Tuple[type, ...]:
        """Imports every component module and returns the classes a file may name.

        Returns:
            The component classes whose configuration declares a preset or a named constructor,
            ordered by their dotted path so that two exports of the same repository state
            produce byte-identical files.
        """
        from hisim.component import Component  # noqa: PLC0415  (component tree, imported on demand)

        package = importlib.import_module(cls.COMPONENTS_PACKAGE)
        found: Dict[str, type] = {}
        for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
            try:
                module = importlib.import_module(info.name)
            except Exception:  # pylint: disable=broad-except  # a partial installation still exports
                continue
            for _name, candidate in inspect.getmembers(module, inspect.isclass):
                if not issubclass(candidate, Component) or candidate.__module__ != module.__name__:
                    continue
                config_class = cls.config_class_of(candidate)
                if config_class is None:
                    continue
                description = describe_config(config_class)
                if description.presets or description.constructors:
                    found[cls.path_of(candidate)] = candidate
        return tuple(found[key] for key in sorted(found))

    @classmethod
    def config_class_of(cls, component_class: type) -> Optional[type]:
        """Returns the configuration dataclass a component takes, or ``None`` when it takes none.

        Read from the annotation of the constructor's ``config`` parameter, which is how every
        HiSim component declares the pairing and how the class-bound validator finds it. A class
        whose annotations do not resolve — a forward reference to something the module does not
        import at runtime — answers ``None``: it cannot be configured from a file either, so it
        has no place in the schema.

        Args:
            component_class: The component class to inspect.

        Returns:
            The configuration dataclass, or ``None``.
        """
        try:
            hints = typing.get_type_hints(component_class.__init__)
        except Exception:  # pylint: disable=broad-except  # an unresolvable annotation is a "no"
            return None
        config_class = hints.get(cls.CONFIG_PARAMETER)
        if isinstance(config_class, type) and dataclasses.is_dataclass(config_class):
            return config_class
        return None

    @classmethod
    def paths_of(cls, component_class: type) -> Tuple[str, ...]:
        """Returns every dotted path under which a file may name this component class.

        A component defined inside a sub-package is normally also re-exported by that package,
        and both spellings import the same class, so both are legal in a file — the mockups use
        the shorter one (``hisim.components.building.Building``) while the class itself lives in
        ``hisim.components.building.building``. A schema that offered only one of them would
        underline a perfectly valid file, so every reachable spelling is collected and the
        shortest comes first, which is the one a completion list should offer.

        Args:
            component_class: The component class.

        Returns:
            The paths, shortest first, always at least the defining module's own.
        """
        name = component_class.__qualname__
        parts = component_class.__module__.split(".")
        paths = [f"{component_class.__module__}.{name}"]
        for depth in range(len(parts) - 1, 0, -1):
            package_name = ".".join(parts[:depth])
            package = sys.modules.get(package_name)
            if package is not None and getattr(package, name, None) is component_class:
                paths.append(f"{package_name}.{name}")
        return tuple(sorted(set(paths), key=lambda path: (len(path), path)))

    @classmethod
    def path_of(cls, component_class: type) -> str:
        """Returns the one dotted path that names this component class in a message or a key.

        Args:
            component_class: The component class.

        Returns:
            The shortest reachable spelling, which is the one an author writes.
        """
        return cls.paths_of(component_class)[0]


class JsonTypes:
    """Translating a Python annotation into the JSON Schema that accepts the same values.

    Two readers decode what a file writes, and the schema follows each of them where it reads. A
    configuration field or a constructor parameter is decoded by :mod:`hisim.energy_system.codec`,
    which decodes exactly what :func:`~hisim.config.presets.is_decodable_annotation` admits: a
    scalar becomes its JSON type, an enumeration the closed list of its member names (the wire
    spelling this format uses everywhere), a list an array of its item, an optional adds ``null``,
    and a dataclass an object of its fields. The fields of such a dataclass are read by the class's
    own ``from_dict`` (dataclasses_json), so inside it the rules are that library's: an enumeration
    is written by its member values, a tuple or a sequence is an array as well, a mapping with
    string keys is an object, and each key is spelled as dataclasses_json reads it. A nested object
    requires the fields that have no default and admits no other key.

    What neither reader decodes stays the empty schema, which accepts anything: the codec hands
    such a value on untouched, and a schema guessing at its shape would make an editor lie about a
    correct file. The same holds for a union the codec cannot tell apart, for a field with a decoder
    of its own, and for a dataclass met again inside itself, where the empty schema ends the
    recursion.
    """

    #: Python scalar type to the JSON Schema type name that accepts its values. ``bool`` is
    #: listed before ``int`` wherever this mapping is searched, because a bool is an int in
    #: Python and would otherwise be described as an integer.
    SCALARS: Tuple[Tuple[type, str], ...] = (
        (bool, "boolean"),
        (int, "integer"),
        (float, "number"),
        (str, "string"),
    )

    #: The schema that accepts any value, used for everything neither reader decodes.
    ANY: Dict[str, Any] = {}

    #: Names of the sizing sentinel and the law type, which a sizable field's annotation may name
    #: but which are never written into a file: their wire form is the word ``AUTO``.
    SIZING_TYPE_NAMES: Tuple[str, ...] = ("_AutoSize", "SizingLaw")

    @classmethod
    def of(cls, annotation: Any, *, sizable: bool) -> Dict[str, Any]:
        """Builds the schema for one configuration field or constructor parameter.

        Args:
            annotation: The field's resolved annotation.
            sizable: Whether a law can size the field, which is what makes the bare word
                ``AUTO`` a legal value for it and for no other field.

        Returns:
            The schema accepting exactly the values the codec decodes for that field, or the empty
            schema when the codec does not decode the annotation.
        """
        branches = cls._branches(annotation)
        if sizable:
            branches = list(branches) + [{"const": _AutoSize.WIRE_SPELLING}]
        if not branches or any(branch == cls.ANY for branch in branches):
            return dict(cls.ANY)
        if len(branches) == 1:
            return branches[0]
        return {"anyOf": branches}

    @classmethod
    def _branches(cls, annotation: Any) -> List[Dict[str, Any]]:
        """Builds one schema per alternative an annotation admits, in declaration order.

        A union contributes one branch per member; a plain annotation contributes one. The sizing
        sentinel and the law type are dropped, because neither is ever written into a file: their
        wire form is the word ``AUTO``, which the caller adds separately. What is left must be an
        annotation the codec decodes, else the one branch is the empty schema.

        Args:
            annotation: The resolved annotation.

        Returns:
            The branches, possibly empty when nothing about the annotation is expressible.
        """
        written = tuple(
            candidate
            for candidate in cls._alternatives(annotation)
            if not (isinstance(candidate, type) and candidate.__name__ in cls.SIZING_TYPE_NAMES)
        )
        if written and not is_decodable_annotation(typing.Union[written]):
            return [dict(cls.ANY)]
        branches: List[Dict[str, Any]] = []
        for candidate in written:
            branch = cls._single(candidate)
            if branch not in branches:
                branches.append(branch)
        return branches

    @classmethod
    def _alternatives(cls, annotation: Any) -> Tuple[Any, ...]:
        """Flattens a union annotation into its members, leaving anything else alone.

        Args:
            annotation: The resolved annotation.

        Returns:
            The union's members, or the annotation itself as a one-element tuple.
        """
        if typing.get_origin(annotation) in (typing.Union, types.UnionType):
            return typing.get_args(annotation)
        return (annotation,)

    @classmethod
    def _single(cls, candidate: Any) -> Dict[str, Any]:
        """Builds the schema for one non-union alternative the codec decodes.

        Args:
            candidate: One member of a union, or a whole annotation.

        Returns:
            The schema of that alternative.
        """
        if candidate is NoneType:
            return {"type": "null"}
        if typing.get_origin(candidate) is list:
            return {"type": "array", "items": cls.of(typing.get_args(candidate)[0], sizable=False)}
        if isinstance(candidate, type) and issubclass(candidate, enum.Enum):
            return {"enum": [member.name for member in candidate]}
        if isinstance(candidate, type) and dataclasses.is_dataclass(candidate):
            return cls._object(candidate, ())
        return cls._scalar(candidate)

    @classmethod
    def _scalar(cls, candidate: Any) -> Dict[str, Any]:
        """Builds the schema of a scalar type, or the empty schema for anything else.

        Args:
            candidate: A plain annotation.

        Returns:
            ``{"type": ...}`` for a scalar, else the empty schema.
        """
        for scalar, name in cls.SCALARS:
            if candidate is scalar:
                return {"type": name}
        return dict(cls.ANY)

    @classmethod
    def _object(cls, owner: type, enclosing: Tuple[type, ...]) -> Dict[str, Any]:
        """Builds the schema of a dataclass written as a mapping of its fields.

        Each field the constructor takes is a property, named as dataclasses_json reads it;
        a field without a default or a default factory is required, and no other key is admitted.

        Args:
            owner: The dataclass.
            enclosing: The dataclasses being built around this one, to end a recursion.

        Returns:
            The object schema, or the empty schema for a dataclass met again inside itself.
        """
        if owner in enclosing:
            return dict(cls.ANY)
        hints = typing.get_type_hints(owner)
        properties: Dict[str, Any] = {}
        required: List[str] = []
        for field in dataclasses.fields(owner):
            if not field.init:
                continue
            key = cls._key(owner, field)
            own_decoder = any(name in field.metadata.get("dataclasses_json", {}) for name in ("decoder", "mm_field"))
            properties[key] = dict(cls.ANY) if own_decoder else cls._nested(hints[field.name], enclosing + (owner,))
            if field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING:
                required.append(key)
        schema: Dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": properties}
        if required:
            schema["required"] = required
        return schema

    @classmethod
    def _key(cls, owner: type, field: dataclasses.Field) -> str:
        """Spells a field's key the way dataclasses_json reads it.

        A field's own ``letter_case`` (which ``config(field_name=...)`` also sets) wins over the
        class's, as in dataclasses_json; without either the key is the field's name.

        Args:
            owner: The dataclass the field belongs to.
            field: The field.

        Returns:
            The key a mapping writes for the field.
        """
        class_config = getattr(owner, "dataclass_json_config", None) or {}
        letter_case = field.metadata.get("dataclasses_json", {}).get("letter_case") or class_config.get("letter_case")
        return letter_case(field.name) if letter_case else field.name

    @classmethod
    def _nested(cls, annotation: Any, enclosing: Tuple[type, ...]) -> Dict[str, Any]:
        """Builds the schema of a field inside a dataclass, as dataclasses_json reads it.

        Args:
            annotation: The field's resolved annotation.
            enclosing: The dataclasses being built around the field, to end a recursion.

        Returns:
            The schema, or the empty schema for an annotation this translation does not model.
        """
        origin = typing.get_origin(annotation)
        arguments = typing.get_args(annotation)
        if origin in (typing.Union, types.UnionType):
            return cls._nested_optional(arguments, enclosing)
        if (origin in (list, collections.abc.Sequence) and len(arguments) == 1) or (
            origin is tuple and len(arguments) == 2 and arguments[1] is Ellipsis
        ):
            return {"type": "array", "items": cls._nested(arguments[0], enclosing)}
        if origin is dict and len(arguments) == 2 and arguments[0] is str:
            return {"type": "object", "additionalProperties": cls._nested(arguments[1], enclosing)}
        return cls._nested_plain(annotation, enclosing)

    @classmethod
    def _nested_plain(cls, annotation: Any, enclosing: Tuple[type, ...]) -> Dict[str, Any]:
        """Builds the schema of a non-generic field type inside a dataclass: null, an enum, a dataclass or a scalar.

        Args:
            annotation: The field's resolved annotation, neither a union nor a container.
            enclosing: The dataclasses being built around the field, to end a recursion.

        Returns:
            The schema, or the empty schema for an annotation this translation does not model.
        """
        if annotation is NoneType:
            return {"type": "null"}
        if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
            values = [member.value for member in annotation]
            return {"enum": values} if all(isinstance(value, (str, int, float, bool)) for value in values) else dict(cls.ANY)
        if isinstance(annotation, type) and dataclasses.is_dataclass(annotation):
            return cls._object(annotation, enclosing)
        return cls._scalar(annotation)

    @classmethod
    def _nested_optional(cls, arguments: Tuple[Any, ...], enclosing: Tuple[type, ...]) -> Dict[str, Any]:
        """Builds the schema of a union inside a dataclass: only ``Optional[X]`` is modelled.

        Args:
            arguments: The union's members.
            enclosing: The dataclasses being built around the field, to end a recursion.

        Returns:
            ``X`` or ``null`` for an optional, else the empty schema.
        """
        written = [argument for argument in arguments if argument is not NoneType]
        if len(written) != 1:
            return dict(cls.ANY)
        inner = cls._nested(written[0], enclosing)
        if inner == cls.ANY:
            return dict(cls.ANY)
        return {"anyOf": [inner, {"type": "null"}]}
