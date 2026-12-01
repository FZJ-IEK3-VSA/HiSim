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
from typing import Any, Dict, List

from hisim.component import Component
from hisim.energy_system.codec import ConfigValueCodec
from hisim.energy_system.configure import EntryConfigurator
from hisim.energy_system.schema_classes import ComponentClassScan


def field_entries(config_class: type) -> List[Dict[str, Any]]:
    """Every field of a configuration class in its order: its name, its enum's members by name and whether it is a path."""
    codec = ConfigValueCodec(config_class)
    entries = []
    for field in dataclasses.fields(config_class):
        enum_class = codec._enum_type_of(field.name)  # pylint: disable=protected-access  # the reader's own rule, stated once
        entries.append(
            {
                "name": field.name,
                "enum": None if enum_class is None else {member.name: member.value for member in enum_class},
                "path": EntryConfigurator.is_path_field(field.name),
            }
        )
    return entries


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
