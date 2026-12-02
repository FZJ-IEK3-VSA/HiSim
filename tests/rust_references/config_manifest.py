"""The config manifest a run without Python reads a realized record's configurations with (spec §4.10, bead 4fhq.71).

A realized record writes each component's complete ``config`` block in the file format: an enum by its member's name
(``energy_carrier: GAS``), a path in its portable ``${var}`` spelling. A whole component's hand-over carries the same
configuration as the configuration class serializes itself (``config.to_json()``): an enum by its member's value
(``"Gas"``), a path expanded. Python's reader bridges the two with the class's field types
(:meth:`hisim.energy_system.codec.ConfigValueCodec.to_deserializer_payload` for the enums,
:meth:`hisim.energy_system.configure.EntryConfigurator.is_path_field` for the paths); a reader without Python reads
the same knowledge from this manifest, which states, for every component class a file may name
(:func:`component_classes`: every component in :mod:`hisim.components` that takes a configuration class, with or
without a preset, since a realized record writes every field and so names classes without presets too, like
``RandomNumbers``), its configuration class and every field in
the class's order, each with the enum its value is a member of (member name to value) and whether it is a path, and
the spellings a file may write under ``class`` for it (:func:`spellings_of`).

Each field also carries the kinds its annotation admits (``admits``, and ``items`` for a list's items: ``bool``,
``int``, ``float``, ``str`` or ``other``), from which the codec widens a written integer to a float, and its default
as a complete block writes it (``has_default``, ``default``), and each class its presets in declaration order
(``presets``), each as the block a record writes for it, an inline law as its tree (:func:`law_tree`): a run without
Python configures an authored file from them (bead 4fhq.36.2). For sizing (beads 4fhq.36.3, .36.4) each class carries
its sized fields' laws, its optional sized fields, the groups it sizes together and its fact contributions
(:func:`sizing_entries`); a function law and a contribution are code and appear by name.

It depends on the source alone, so it is committed (``rust/energy_system/config_manifest.json``) and a test keeps it
current; regenerate it with ``python -m tests.rust_references.config_manifest > rust/energy_system/config_manifest.json``.
For example ``{"hisim.components.generic_boiler.GenericBoiler": {"spellings":
["hisim.components.generic_boiler.GenericBoiler"], "config_class":
"hisim.components.generic_boiler.GenericBoilerConfig", "fields": [{"name": "component_id", "enum": null, "path":
false}, {"name": "energy_carrier", "enum": {"GAS": "Gas", ...}, "path": false}, ...]}}``.
"""

import dataclasses
import importlib
import inspect
import json
import pkgutil
from typing import Any, Callable, Dict, List, Optional, Tuple

from hisim.component import Component
from hisim.config import laws
from hisim.config.contributions import FactContribution
from hisim.config.presets import presets_of
from hisim.config.sizing import AUTO, SizedTogether, optional_sized_fields, sizable_fields
from hisim.energy_system.codec import ConfigValueCodec
from hisim.energy_system.configure import EntryConfigurator
from hisim.energy_system.path_resolver import PathFieldCodec, PathResolver
from hisim.energy_system.record import ConfigBlockWriter
from hisim.energy_system.schema_classes import ComponentClassScan

#: The two instance names a preset is built with to show its block does not depend on the name.
PROBE_NAMES = ("ManifestProbeA", "ManifestProbeB")


def written_default(config_class: type, field: Any) -> Dict[str, Any]:
    """A field's default as a complete ``config`` block writes it, or ``has_default: false`` for a required field.

    The value is the one ``from_dict`` gives a field a block leaves out: ``field.default``, or a fresh
    ``field.default_factory()``, rendered as :class:`ConfigBlockWriter` renders a field (an enum by its member's name, a
    path in its ``${var}`` spelling, ``AUTO`` for a field left to size).
    """
    if field.default is not dataclasses.MISSING:
        value = field.default
    elif field.default_factory is not dataclasses.MISSING:
        value = field.default_factory()
    else:
        return {"has_default": False, "default": None}
    if value is AUTO:
        return {"has_default": True, "default": "AUTO"}
    codec = ConfigValueCodec(config_class)
    block = {field.name: codec.wire_value(field.name, ConfigBlockWriter.plain(value, config_class.__name__, field.name))}
    if EntryConfigurator.is_path_field(field.name):
        block = PathFieldCodec.symbolize(block, [field.name], PathResolver.default())
    return {"has_default": True, "default": block[field.name]}


#: The kinds a field's annotation admits that the codec tells apart; anything else (an enum, a dataclass, a list, a
#: mapping) is ``other``.
SCALAR_KINDS = {bool: "bool", int: "int", float: "float", str: "str"}


def admitted_kinds(annotation: Any) -> Optional[List[str]]:
    """The kinds :meth:`ConfigValueCodec._candidate_types` flattens an annotation into, by name, or ``None`` for a field
    whose annotation the codec could not resolve (it then converts nothing)."""
    if annotation is None:
        return None
    # pylint: disable-next=protected-access  # the codec's own flattening, stated once
    return [SCALAR_KINDS.get(candidate, "other") for candidate in ConfigValueCodec._candidate_types(annotation)]


def annotation_entries(codec: ConfigValueCodec, field_name: str) -> Dict[str, Any]:
    """What the codec reads off a field's annotation to widen an integer: the kinds the field admits (``admits``: an
    integer becomes a float where ``float`` is admitted and ``int`` is not) and, for a field that admits a list, the
    kinds its items admit (``items``, likewise for each item; ``None`` where no list is admitted)."""
    annotation = codec.hints.get(field_name)
    # pylint: disable-next=protected-access  # the codec's own reading of a list's item type, stated once
    item = None if annotation is None else ConfigValueCodec._list_item_annotation(annotation)
    return {"admits": admitted_kinds(annotation), "items": admitted_kinds(item)}


def field_entries(config_class: type) -> List[Dict[str, Any]]:
    """Every field of a configuration class in its order: its name, its enum's members by name, whether it is a path,
    the kinds its annotation admits, and its default as a block writes it."""
    codec = ConfigValueCodec(config_class)
    entries = []
    for field in dataclasses.fields(config_class):
        enum_class = codec._enum_type_of(field.name)  # pylint: disable=protected-access  # the reader's own rule, stated once
        entries.append(
            {
                "name": field.name,
                "enum": None if enum_class is None else {member.name: member.value for member in enum_class},
                "path": EntryConfigurator.is_path_field(field.name),
                **annotation_entries(codec, field.name),
                **written_default(config_class, field),
            }
        )
    return entries


def law_tree(law: laws.SizingLaw) -> Dict[str, Any]:
    """An expression law as data: ``{"fact": name}``, ``{"many": name}``, ``{"self": field}``, ``{"constant": value}``,
    or an operator with its ``inner`` law: ``{"sum": ...}``, ``{"scaled": factor, ...}``, ``{"clamped": [minimum,
    maximum], ...}``, ``{"rounded": digits, ...}``. A function law is code and has no data form, so it is refused."""
    for law_class, shape in LAW_SHAPES:
        if isinstance(law, law_class):
            return shape(law)
    raise TypeError(f"the law {law.describe()} is not an expression law and has no data form")


#: Each expression law's data form, the many term before the fact term it specializes.
# pylint: disable=protected-access  # the law classes are private to the algebra; this states their shape once
LAW_SHAPES: List[Tuple[type, Callable[[Any], Dict[str, Any]]]] = [
    (laws._ManyTerm, lambda law: {"many": law.field_name}),
    (laws._FactTerm, lambda law: {"fact": law.field_name}),
    (laws._SelfTerm, lambda law: {"self": law.field_name}),
    (laws._ConstantLaw, lambda law: {"constant": law.value}),
    (laws._SumLaw, lambda law: {"sum": law_tree(law.inner)}),
    (laws._ScaledLaw, lambda law: {"scaled": law.factor, "inner": law_tree(law.inner)}),
    (laws._ClampedLaw, lambda law: {"clamped": [law.minimum, law.maximum], "inner": law_tree(law.inner)}),
    (laws._RoundedLaw, lambda law: {"rounded": law.digits, "inner": law_tree(law.inner)}),
]
# pylint: enable=protected-access


def callable_name(function: Any) -> str:
    """A callable's dotted name, for a reader to find the Python it stands for."""
    return f"{function.__module__}.{function.__qualname__}"


def declared_law(law: laws.SizingLaw) -> Dict[str, Any]:
    """A field's declared law: its tree, or, for a function law, ``{"function": <dotted name>, "reads": [[fact,
    cardinality], ...], "fields": [...], "description": ...}``. A function law is code: a reader implements it under
    its class and field."""
    if isinstance(law, laws._FunctionLaw):  # pylint: disable=protected-access  # the one law that is code
        return {
            "function": callable_name(law.function),
            "reads": [[fact, cardinality.value] for fact, cardinality in law.reads],
            "fields": list(law.fields),
            "description": law.describe(),
        }
    return law_tree(law)


def sizing_entries(config_class: type) -> Dict[str, Any]:
    """What sizing knows of a configuration class: every sized field's law, the optional ones, the groups it sizes
    together (``SIZED_TOGETHER`` as written, which the kernel checks itself), and the facts it contributes, each
    contribution with its facts, the fields it reads and its function's dotted name (code, which a reader implements
    under the class and the contribution's position)."""
    contributions = getattr(config_class, FactContribution.CLASS_ATTRIBUTE, ())
    return {
        "sized_together": [list(group) for group in getattr(config_class, SizedTogether.CLASS_ATTRIBUTE, ())],
        "sized_fields": [{"name": name, "law": declared_law(law)} for name, law in sizable_fields(config_class).items()],
        "optional_sized_fields": sorted(optional_sized_fields(config_class)),
        "contributions": [
            {"facts": list(contribution.facts), "reads": list(contribution.reads), "function": callable_name(contribution.compute)}
            for contribution in contributions
        ],
    }


def written_preset(config_class: type, config: Any, name: str) -> Dict[str, Any]:
    """A preset's configuration as the ``config`` block a record writes, an inline law as ``{"law": law_tree}``."""
    inline = {field.name: getattr(config, field.name) for field in dataclasses.fields(config_class)}
    inline = {key: value for key, value in inline.items() if isinstance(value, laws.SizingLaw)}
    concrete = dataclasses.replace(config, **{key: AUTO for key in inline}) if inline else config
    block = ConfigBlockWriter(PathResolver.default()).block(name, concrete)
    return {key: ({"law": law_tree(inline[key])} if key in inline else value) for key, value in block.items()}


def preset_blocks(config_class: type) -> Dict[str, Dict[str, Any]]:
    """Every preset of a configuration class, in declaration order, as the ``config`` block a record writes for it.

    A preset takes the instance name alone and the block leaves the identity out, so the block is the same for every
    name; building it under two names shows that it is. A field the preset sets to a law (``0.08 * Self("...")``) is
    written as that law's tree (:func:`law_tree`).
    """
    blocks = {}
    for wire_name, builder in presets_of(config_class).items():
        first, second = (written_preset(config_class, builder.build(name), name) for name in PROBE_NAMES)
        assert first == second, f"{config_class.__name__}.{builder.method_name} writes a block that depends on the name"
        blocks[wire_name] = first
    return blocks


def spellings_of(component_class: type) -> List[str]:
    """Return every ``class`` spelling a file may write for a component class.

    That is ``<module>.<Name>`` for its own module and for every package above it that re-exports it under the same
    name, as Python's reader resolves a path: it imports the module part and takes the attribute
    (:class:`hisim.energy_system.classes.ClassBinder`). For example ``["hisim.components.weather.Weather"]`` for a
    class its package defines.
    """
    parts = component_class.__module__.split(".")
    spellings = []
    for end in range(2, len(parts) + 1):
        module = importlib.import_module(".".join(parts[:end]))
        if getattr(module, component_class.__name__, None) is component_class:
            spellings.append(f"{module.__name__}.{component_class.__name__}")
    return spellings


def component_classes() -> List[type]:
    """Return every component class of :mod:`hisim.components` that takes a configuration class, presets or not.

    :meth:`ComponentClassScan.collect` keeps only the classes with a preset or a named constructor, which is what an
    authored file may name; a realized record states every field, so it may also name a class without one.
    """
    package = importlib.import_module(ComponentClassScan.COMPONENTS_PACKAGE)
    found: Dict[str, type] = {}
    for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        module = importlib.import_module(info.name)
        for _name, candidate in inspect.getmembers(module, inspect.isclass):
            if issubclass(candidate, Component) and candidate.__module__ == module.__name__:
                if ComponentClassScan.config_class_of(candidate) is not None:
                    found[f"{candidate.__module__}.{candidate.__qualname__}"] = candidate
    return [found[path] for path in sorted(found)]


def manifest() -> Dict[str, Dict[str, Any]]:
    """Return every component class a record may name, by its dotted path, with its spellings and its fields."""
    entries = {}
    for component_class in component_classes():
        config_class = ComponentClassScan.config_class_of(component_class)
        assert config_class is not None  # component_classes() returns only classes that have one
        entries[f"{component_class.__module__}.{component_class.__qualname__}"] = {
            "spellings": spellings_of(component_class),
            "config_class": f"{config_class.__module__}.{config_class.__qualname__}",
            "fields": field_entries(config_class),
            "presets": preset_blocks(config_class),
            **sizing_entries(config_class),
        }
    return dict(sorted(entries.items()))


def render() -> str:
    """Return the committed text of the manifest: indented, keys in order, newline-terminated."""
    return json.dumps(manifest(), indent=1) + "\n"


def main() -> None:
    """Print the committed text of the manifest, for ``rust/energy_system/config_manifest.json``."""
    print(render(), end="")


if __name__ == "__main__":
    main()
