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

import dataclasses
import enum
import importlib
import inspect
import pathlib
import pkgutil
import sys
import types
import typing
from types import NoneType
from typing import Any, Dict, List, Optional, Tuple

from hisim.config.introspection import describe_config
from hisim.config.laws import SizingLaw
from hisim.config.sizing import AutoSize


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
        return component_class_paths(component_class)

    @classmethod
    def path_of(cls, component_class: type) -> str:
        """Returns the one dotted path that names this component class in a message or a key.

        Args:
            component_class: The component class.

        Returns:
            The shortest reachable spelling, which is the one an author writes.
        """
        return recorded_class_path(component_class)


def component_class_paths(component_class: type) -> Tuple[str, ...]:
    """Returns every reachable dotted spelling of a component class, shortest first.

    Candidate packages are the defining module and its parents up to and including
    :data:`ComponentClassScan.COMPONENTS_PACKAGE`; a package exports the class when the
    class object is reachable as its own attribute.  A class defined in a plain module directly
    under ``hisim.components`` therefore has only its module spelling, while a class defined in a
    submodule of a component folder also has the folder's package spelling.  Nothing above
    ``hisim.components`` is considered, so ``hisim.Weather`` is never a component spelling.

    Args:
        component_class: The component class.

    Returns:
        The reachable paths, ordered by length and then alphabetically.
    """
    name = component_class.__qualname__
    module_parts = component_class.__module__.split(".")
    paths = {f"{component_class.__module__}.{name}"}
    boundary = ComponentClassScan.COMPONENTS_PACKAGE.split(".")
    lowest_depth = len(boundary) if module_parts[: len(boundary)] == boundary else 1
    for depth in range(len(module_parts) - 1, lowest_depth - 1, -1):
        package_name = ".".join(module_parts[:depth])
        package = sys.modules.get(package_name)
        if package is not None and getattr(package, name, None) is component_class:
            paths.add(f"{package_name}.{name}")
    return tuple(sorted(paths, key=lambda path: (len(path), path)))


def recorded_class_path(component_class: type) -> str:
    """Returns the dotted path the energy-system recorder writes for a component class.

    It is the shortest package path whose module exports the class, falling back to the defining
    module's path for a class defined directly in a module under ``hisim.components`` or in a
    package whose ``__init__`` does not export it.  Using the package path means a class defined
    in a submodule of a component folder is recorded by the folder's public name, so moving the
    submodule inside the folder does not re-record every twin.

    Args:
        component_class: The component class.

    Returns:
        The shortest exporting package path, or the defining module's path.
    """
    return component_class_paths(component_class)[0]


class JsonTypes:
    """Translating a Python annotation into the JSON Schema that accepts the same values.

    Only the annotations a file can actually spell are translated. A scalar becomes its JSON
    type, an enumeration becomes the closed list of its member names — the wire spelling this
    format uses everywhere — and an optional adds ``null``. A dataclass becomes an object with
    its fields, whose keys are the wire names its deserializer reads, required where the field
    has no default and closed with ``additionalProperties: false``; a list becomes an array of
    its item schema. A dataclass an installed third-party package defines stays open, as it is
    a catalogue reference whose wire form belongs to that package rather than to HiSim's
    format. Everything else, such as a mapping or a tuple, becomes the empty schema, which
    accepts anything: the executor decodes those values with the class's own deserializer, and a
    schema guessing at their shape would reject valid files for the sake of a diagnostic the
    author does not need.

    The asymmetry is deliberate. A schema that is too strict makes an editor lie about a correct
    file; one that is too loose merely leaves a mistake to the executor, which catches it with a
    better message anyway.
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

    #: The schema that accepts any value, used for everything the format hands to the
    #: configuration class's own deserializer.
    ANY: Dict[str, Any] = {}

    @classmethod
    def of(cls, annotation: Any, *, sizable: bool) -> Dict[str, Any]:
        """Builds the schema for one configuration field.

        Args:
            annotation: The field's resolved annotation.
            sizable: Whether a law can size the field, which is what makes the bare word
                ``AUTO`` a legal value for it and for no other field.

        Returns:
            The schema accepting exactly the values that field admits, or the empty schema when
            the annotation is one this translation does not model.
        """
        return cls._schema(annotation, sizable=sizable, nesting=())

    @classmethod
    def wire_key(cls, field: dataclasses.Field, owner: type) -> str:
        """Returns the key a dataclass field is written and read under.

        ``dataclasses_json`` resolves the json spelling from the class's ``dataclass_json_config``
        and then the field's own ``dataclasses_json`` metadata, the latter winning. Reading the
        same two places here is what keeps a nested object's properties the keys the codec's
        ``from_dict`` actually accepts, including a field renamed with ``field_name``.

        Args:
            field: One field of the dataclass.
            owner: The dataclass the field belongs to.

        Returns:
            The property name for the schema.
        """
        owner_config = getattr(owner, "dataclass_json_config", None) or {}
        field_config = field.metadata.get("dataclasses_json") or {}
        letter_case = field_config.get("letter_case", owner_config.get("letter_case"))
        if callable(letter_case):
            return str(letter_case(field.name))
        return field.name

    @classmethod
    def _schema(cls, annotation: Any, *, sizable: bool, nesting: Tuple[type, ...]) -> Dict[str, Any]:
        """Builds the schema for one annotation, carrying the dataclasses already being expanded.

        Args:
            annotation: The resolved annotation.
            sizable: Whether a law can size the field.
            nesting: The dataclasses whose fields are being expanded above this one, so that a
                self-referential annotation stays open rather than recursing forever.

        Returns:
            The schema accepting the annotation's values.
        """
        branches = cls._branches(annotation, nesting=nesting)
        if sizable:
            branches = list(branches) + [{"const": AutoSize.WIRE_SPELLING}]
        if not branches or any(branch == cls.ANY for branch in branches):
            return dict(cls.ANY)
        if len(branches) == 1:
            return branches[0]
        return {"anyOf": branches}

    @classmethod
    def _branches(cls, annotation: Any, *, nesting: Tuple[type, ...]) -> List[Dict[str, Any]]:
        """Builds one schema per alternative an annotation admits, in declaration order.

        A union contributes one branch per member; a plain annotation contributes one. The
        sizing sentinel and the law type are dropped, because neither is ever written into a
        file: their wire form is the word ``AUTO``, which the caller adds separately.

        Args:
            annotation: The resolved annotation.
            nesting: The dataclasses already being expanded above this one.

        Returns:
            The branches, possibly empty when nothing about the annotation is expressible.
        """
        branches: List[Dict[str, Any]] = []
        for candidate in cls._alternatives(annotation):
            branch = cls._single(candidate, nesting=nesting)
            if branch is not None and branch not in branches:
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
        origin = typing.get_origin(annotation)
        if origin is typing.Union or origin is types.UnionType:
            return typing.get_args(annotation)
        return (annotation,)

    @classmethod
    def _single(cls, candidate: Any, *, nesting: Tuple[type, ...]) -> Optional[Dict[str, Any]]:
        """Builds the schema for one non-union alternative.

        Args:
            candidate: One member of a union, or a whole annotation.
            nesting: The dataclasses already being expanded above this one.

        Returns:
            The schema, or ``None`` for the sizing sentinel and the law type, which are never
            written into a file.
        """
        schema: Optional[Dict[str, Any]] = None
        if candidate is NoneType:
            schema = {"type": "null"}
        elif typing.get_origin(candidate) is list:
            schema = cls._list(candidate, nesting=nesting)
        elif not isinstance(candidate, type):
            schema = dict(cls.ANY)
        elif candidate is AutoSize or candidate is SizingLaw:
            schema = None
        elif dataclasses.is_dataclass(candidate):
            schema = (
                dict(cls.ANY)
                if cls._is_opaque_dataclass(candidate)
                else cls._dataclass(candidate, nesting=nesting)
            )
        elif issubclass(candidate, enum.Enum):
            schema = {"enum": [member.name for member in candidate]}
        else:
            schema = cls._scalar(candidate)
        return schema

    @classmethod
    def _scalar(cls, candidate: type) -> Dict[str, Any]:
        """Returns the JSON Schema of a plain scalar type, or the empty schema for any other.

        Args:
            candidate: A type neither list, dataclass nor enumeration.

        Returns:
            The matching scalar schema, or the empty schema.
        """
        for scalar, name in cls.SCALARS:
            if candidate is scalar:
                return {"type": name}
        return dict(cls.ANY)

    @classmethod
    def _is_opaque_dataclass(cls, dataclass_class: type) -> bool:
        """Whether a nested dataclass belongs to a third-party package and stays open.

        HiSim's own dataclasses and declarations made in this repository are rendered; a type
        an installed library defines is left to that library's own wire format, as a catalogue
        reference such as ``JsonReference`` also accepts a shorthand no schema can infer from
        its fields.

        Args:
            dataclass_class: The nested dataclass candidate.

        Returns:
            ``True`` when its schema stays the empty schema.
        """
        if dataclass_class.__module__.split(".")[0] == "hisim":
            return False
        module = sys.modules.get(dataclass_class.__module__)
        file_name = getattr(module, "__file__", None)
        if not file_name:
            return True
        parts = pathlib.Path(file_name).parts
        return "site-packages" in parts or "dist-packages" in parts

    @classmethod
    def _list(cls, annotation: Any, *, nesting: Tuple[type, ...]) -> Dict[str, Any]:
        """Builds an array schema whose items are the list's item type.

        Args:
            annotation: A parameterised list annotation.
            nesting: The dataclasses already being expanded above this one.

        Returns:
            The array schema, or the empty schema when the item type is not modelled.
        """
        arguments = typing.get_args(annotation)
        if len(arguments) != 1:
            return dict(cls.ANY)
        items = cls._schema(arguments[0], sizable=False, nesting=nesting)
        if items == cls.ANY:
            return dict(cls.ANY)
        return {"type": "array", "items": items}

    @classmethod
    def _dataclass(cls, dataclass_class: type, *, nesting: Tuple[type, ...]) -> Dict[str, Any]:
        """Builds the closed object schema of a nested dataclass.

        Required fields are the ones with no default, matching what the class's ``from_dict``
        refuses when they are missing. Property names go through :meth:`wire_key`, and a field
        metadata ``minimum`` is carried over as the schema's ``minimum``, the same bound the
        top-level configuration uses.

        Args:
            dataclass_class: The nested dataclass.
            nesting: The dataclasses already being expanded above this one.

        Returns:
            The object schema, or the empty schema when the class refers back to itself.
        """
        if dataclass_class in nesting:
            return dict(cls.ANY)
        try:
            hints = typing.get_type_hints(dataclass_class)
        except Exception:  # pylint: disable=broad-except  # an unresolvable field stays permissive
            hints = {}
        properties: Dict[str, Any] = {}
        required: List[str] = []
        for field in dataclasses.fields(dataclass_class):
            key = cls.wire_key(field, dataclass_class)
            schema = cls._schema(
                hints.get(field.name, field.type), sizable=False, nesting=nesting + (dataclass_class,)
            )
            if "minimum" in field.metadata:
                schema = {**schema, "minimum": field.metadata["minimum"]}
            properties[key] = schema
            if (
                field.init
                and field.default is dataclasses.MISSING
                and field.default_factory is dataclasses.MISSING
            ):
                required.append(key)
        result: Dict[str, Any] = {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
        }
        if required:
            result["required"] = required
        return result
