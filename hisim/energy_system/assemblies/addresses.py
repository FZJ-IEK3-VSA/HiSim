"""Every member's structured address and its entry, substituted, rewritten and lowered (§2.4, §9.2).

One import instance's members become **units**: entries with the parameters and derived values
substituted (``{$param: …}`` and ``{$derived: …}`` in config values and constructor arguments, the
preset a ``{$param}`` names; a config field fed by a parameter is written only as an override,
:func:`config_overrides`), the structured
address ``ComponentID(name, path=(AddressStep(import, instance),), assembly, display_name)`` whose
serialization ``pv-east-PVSystem`` is the component's name in the flat file, and their place in the
file's sequence (:func:`sequence`): members in their assembly's written order, an import one block
that a flat ``order:`` positions. A site entry is a unit too, without an address. Once the ports are
bound (:mod:`.binding`), :func:`final_entry` writes each unit's entry as
the flat file holds it — references between members rewritten to the serialized names, placeholders
replaced by what their ports lowered to — and its source-map entries.

Resolving a preset's origin (:func:`origin_of`) reads the configuration class through
:meth:`~hisim.energy_system.classes.ClassBinder.config_class_of`, which imports the member's component
class during the expansion of imports; the expansion therefore need not be class-free.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.config import AddressStep, ComponentID
from hisim.config.presets import presets_of
from hisim.energy_system.assemblies.parameters import ParameterChecks, Selection
from hisim.energy_system.assemblies.record import SourceMap, SourceMapEntry
from hisim.energy_system.assemblies.resolver import ResolvedAssembly
from hisim.energy_system.classes import ClassBinder
from hisim.energy_system.codec import ConfigValueCodec
from hisim.energy_system.errors import EnergySystemAssemblyError, EnergySystemErrorId, ImportRefusal
from hisim.energy_system.imports_model import BindingVerbs, DerivedPlaceholder, DerivedReference, ParameterReference, PortPlaceholder
from hisim.energy_system.model import AggregatorFeed, AnyInputItem, ComponentEntry, SourceReference
from hisim.energy_system.source_lines import LineIndex, SourceLocation


@dataclass
class Unit:
    """One component of the expanded system while it is being built: an assembly member or a site entry.

    Attributes:
        name: Its expanded name (a site entry's own name).
        entry: Its entry, parameters substituted, local names not yet rewritten.
        identity: Its structured address, ``None`` for a site entry.
        chain: The import's location (empty for a site entry), then the entry's own.
        local_names: Local member name to expanded name, for rewriting its references.
        dropped: Local names of members its assembly's selected variants leave out.
        lines: The line index of the file it was written in.
        block_path: The key path of its block in that file.
        lowered: Placeholder position to the items its port lowered to, and what produced them.
        sizing: Fact to the ``sizing_sources`` value a fact port lowered to, and what produced it.
    """

    name: str
    entry: ComponentEntry
    identity: Optional[ComponentID]
    chain: Tuple[SourceLocation, ...]
    local_names: Dict[str, str]
    dropped: Tuple[str, ...]
    lines: LineIndex
    block_path: Tuple[Any, ...]
    lowered: Dict[int, Tuple[List[AnyInputItem], str]] = field(default_factory=dict)
    sizing: Dict[str, Tuple[Any, str]] = field(default_factory=dict)

    @property
    def class_name(self) -> str:
        """The class's short name, which a port's partner names."""
        return self.entry.class_path.rsplit(".", 1)[-1]

    def placeholder_positions(self, port: str) -> List[int]:
        """The positions of the ``{$port: <port>}`` placeholders in the written input list."""
        return [
            placed.position
            for placed in self.entry.placeholders
            if isinstance(placed.placeholder, PortPlaceholder) and placed.placeholder.port == port
        ]

    def source(self, item: Tuple[Any, ...], note: str = "") -> SourceMapEntry:
        """The source-map entry of one of its items, at a key path below its block."""
        step = self.identity.path[0] if self.identity is not None else None
        return SourceMapEntry(
            import_key=step.import_key if step is not None else "",
            instance=step.instance if step is not None else None,
            member=self.identity.name if self.identity is not None else self.name,
            chain=self.chain[:-1] + (self.lines.location(*self.block_path, *item),),
            note=note,
        )


def site_unit(name: str, entry: ComponentEntry, lines: LineIndex, block_path: Tuple[Any, ...] = ()) -> Unit:
    """A component of the energy-system file as a unit; ``block_path`` locates one inside a group or variant."""
    block_path = block_path or ("components", name)
    return Unit(name, entry, None, (lines.location(*block_path),), {}, (), lines, block_path)


@dataclass
class Block:
    """What a flat ``order:`` positions (§2.3): a site entry, or an import's units, instances in written order."""

    label: str
    location: str
    order: Optional[int]
    units: List[Unit]
    #: The key path of the block in the energy-system file: ``("components", "Building")``, ``("imports", "heating")``.
    key_path: Tuple[Any, ...] = ()


def sequence(blocks: Sequence[Block]) -> Tuple[List[Unit], Tuple[ImportRefusal, ...]]:
    """The units of ``blocks`` (in file order, sites first): those carrying ``order:`` ascending, then the rest.

    Two blocks carrying the same number are recorded for the assembly rules (``EF-7P``), every such pair, and the
    first of them keeps the number. Example: a site entry and an import both carrying ``order: 2`` give one refusal
    naming both.

    Returns:
        The units in their sequence, and what was refused; the sequence is meaningless when a refusal was recorded.
    """
    numbered: Dict[int, Block] = {}
    refusals: List[ImportRefusal] = []
    for block in blocks:
        if block.order is None:
            continue
        if block.order in numbered:
            refusals.append(
                ImportRefusal(
                    EnergySystemErrorId.ORDER_INVALID,
                    block.location,
                    f"{block.label} and {numbered[block.order].label} both carry order: {block.order}.",
                    key_path=block.key_path,
                    owner=block.key_path[-1] if block.key_path else None,
                )
            )
            continue
        numbered[block.order] = block
    chosen = [numbered[number] for number in sorted(numbered)] + [block for block in blocks if block.order is None]
    return [unit for block in chosen for unit in block.units], tuple(refusals)


def member_units(
    assembly: ResolvedAssembly,
    selection: Selection,
    step: AddressStep,
    origin: SourceLocation,
    installation_year: Optional[int] = None,
    instance_index: int = 1,
) -> Tuple[List[Unit], Tuple[ImportRefusal, ...]]:
    """The members of one import instance, in their assembly's written order.

    A member whose preset parameter does not resolve to a name, or whose display template does not render with the
    resolved values, is recorded for the assembly rules (``EF-76``) and left out; the other members are still built.

    Args:
        assembly: The resolved assembly.
        selection: The instance's resolved parameters and selected members.
        step: The instance's address step.
        origin: Where the import (or instance) is written in the energy-system file.
        installation_year: The import's or instance's reserved installation year, passed to a member whose config
            declares a field of that name (D18).
        instance_index: The 1-based declaration index of the instance within its import, feeding ``{$derived: instance_index}``.

    Returns:
        One unit per selected member, and what was refused.
    """
    local_names = {name: ComponentID(name=name, path=(step,)).address for name in selection.members}
    derived = DerivedReference.values_for(step.import_key, step.instance, instance_index)
    units: List[Unit] = []
    refusals: List[ImportRefusal] = []
    reference = step.import_key if step.instance is None else f"{step.import_key}.{step.instance}"
    for name, template in selection.members.items():
        location = f"{assembly.label}: {'.'.join(template.source_path)}"
        entry = template.entry
        preset = entry.preset
        if template.preset_parameter is not None:
            preset = selection.resolved[template.preset_parameter]
            if not isinstance(preset, str):
                refusals.append(
                    ImportRefusal(
                        EnergySystemErrorId.PARAMETER_INVALID,
                        location,
                        f"'{name}' takes its preset from '{template.preset_parameter}', which resolves to {preset!r}.",
                        owner=reference,
                    )
                )
                continue
        display = None
        if template.display is not None:
            try:
                display = template.display.format(**selection.resolved)
            except (TypeError, ValueError) as error:
                refusals.append(
                    ImportRefusal(
                        EnergySystemErrorId.PARAMETER_INVALID,
                        f"{location}.display",
                        f"the display template '{template.display}' does not render with these parameters: {error}.",
                        owner=reference,
                    )
                )
                continue
        constructor = entry.constructor
        if constructor is not None:
            arguments = ParameterReference.substitute(
                DerivedReference.substitute(dict(constructor.arguments), derived),
                selection.resolved,
            )
            constructor = constructor.model_copy(update={"arguments": arguments})
        identity = ComponentID(name=name, path=(step,), assembly=assembly.path, display_name=display)
        substituted = entry.model_copy(
            update={
                "config": config_overrides(
                    name,
                    entry.model_copy(update={"preset": preset}),
                    selection.resolved,
                    location,
                    installation_year=installation_year,
                    derived=derived,
                ),
                "constructor": constructor,
                "preset": preset,
            }
        )
        units.append(
            Unit(
                name=identity.address,
                entry=substituted,
                identity=identity,
                chain=(origin, assembly.lines.location(*template.source_path)),
                local_names=local_names,
                dropped=selection.dropped,
                lines=assembly.lines,
                block_path=template.source_path,
            )
        )
    return sorted(units, key=lambda unit: unit.lines.location(*unit.block_path).line), tuple(refusals)


def config_overrides(
    name: str,
    entry: ComponentEntry,
    resolved: Mapping[str, Any],
    location: str,
    installation_year: Optional[int] = None,
    derived: Optional[Mapping[DerivedPlaceholder, Any]] = None,
) -> Dict[str, Any]:
    """A member's config block with its parameters and derived placeholders substituted, every param-fed field written only as an override.

    G9 (owner, 2026-10-07, D28): a top-level field written ``{$param: …}`` gets no line when the
    parameter resolves to ``AUTO`` or ``none`` — the field stays with the preset or its law — or to
    the value the member's preset already gives the field (a member without a preset or constructor:
    the field's default). The expansion writes only overrides. A
    member configured by a named constructor has no origin before its arguments are decoded, so its
    fed fields are written whenever they carry a value. Every other value — including ``{$derived: …}``
    and nested structures carrying ``{$param: …}`` or ``{$derived: …}`` — is substituted as written.
    When the import states an ``installation_year`` (D18), it is the one source of the year: it is
    written under the same G9 rule to a member whose config class declares an ``installation_year``
    field, and it is authoritative over an ``installation_year`` the member states itself in its
    config or constructor. For a preset or default member no line is written when the member already
    resolves to that year; a constructor member receives the override, since its result is known only
    once it is called.

    Args:
        name: The member's local name.
        entry: The member's entry, its preset resolved.
        resolved: The instance's resolved parameters.
        location: The member in its assembly file, for messages.
        installation_year: The import's or instance's reserved installation year, if stated.
        derived: The instance's resolved :class:`DerivedPlaceholder` values, if any.

    Returns:
        The config block the flat file writes.
    """
    derived_values: Mapping[DerivedPlaceholder, Any] = derived if derived is not None else {}
    origin: Optional[Tuple[Any, ConfigValueCodec]] = None
    config: Dict[str, Any] = {}
    for key, written in entry.config.items():
        parameter = ParameterReference.name_of(written)
        if parameter is None:
            config[key] = ParameterReference.substitute(
                DerivedReference.substitute(written, derived_values),
                resolved,
            )
            continue
        value = resolved[parameter]
        if not ParameterChecks.carries_value(value):
            continue
        if entry.constructor is None:
            if origin is None:
                origin = origin_of(name, entry)
            base, codec = origin
            decoded = codec.decode(key, value, f"{location}.config.{key}", name) if key in codec.fields else value
            if key in base and decoded == base[key]:
                continue
        config[key] = value
    if installation_year is not None:
        if origin is None:
            origin = origin_of(name, entry)
        base, codec = origin
        if "installation_year" in codec.fields:
            decoded = codec.decode(
                "installation_year", installation_year, f"{location}.config.installation_year", name
            )
            if entry.constructor is not None:
                # The constructor's result is only known once it is called, so the config override is always
                # written and supersedes any installation_year the constructor would put there (D18).
                config["installation_year"] = installation_year
            elif "installation_year" in base and base["installation_year"] == decoded:
                config.pop("installation_year", None)
            else:
                config["installation_year"] = installation_year
    return config


def origin_of(name: str, entry: ComponentEntry) -> Tuple[Dict[str, Any], ConfigValueCodec]:
    """The field values a member's preset gives (or its class's field defaults), and the codec decoding its values."""
    config_class = ClassBinder.config_class_of(name, entry)
    codec = ConfigValueCodec(config_class)
    presets = presets_of(config_class)
    if entry.preset is not None:
        if entry.preset not in presets:
            return {}, codec  # the class binding refuses the unknown preset by name, with the class's presets
        built = presets[entry.preset].build(name)
        return {key: getattr(built, key) for key in codec.fields}, codec
    defaults: Dict[str, Any] = {}
    for key, declared in codec.fields.items():
        if declared.default is not dataclasses.MISSING:
            defaults[key] = declared.default
        elif declared.default_factory is not dataclasses.MISSING:
            defaults[key] = declared.default_factory()
    return defaults, codec


def final_entry(unit: Unit, source_map: SourceMap) -> ComponentEntry:
    """The unit's entry as the flat file writes it, with its source-map entries.

    A member's references to other members, a feed's ``dispatch.target_component`` among them, are rewritten to
    their serialized names; a reference to a member its selected variants leave out is dropped with it, as a
    disabled group's are. Every placeholder is replaced by the items its port lowered to, at its written position.

    Raises:
        EnergySystemAssemblyError: ``EF-42`` for a sizing source naming a member the variants left out.
    """
    entry = unit.entry
    placed = {placed.position for placed in entry.placeholders}
    ordinary = iter(entry.inputs)
    inputs: List[AnyInputItem] = []
    for position in range(len(entry.inputs) + len(entry.placeholders)):
        if position in placed:
            items, note = unit.lowered.get(position, ([], ""))
            for item in items:
                source_map.add(unit.name, f"inputs[{len(inputs)}]", unit.source(("inputs", position), note))
                inputs.append(item)
            continue
        item = next(ordinary)
        if unit.identity is not None:
            if item.source in unit.dropped:
                continue
            source_map.add(unit.name, f"inputs[{len(inputs)}]", unit.source(("inputs", position)))
            item = item.model_copy(update={"source": unit.local_names[item.source]})
            if isinstance(item, AggregatorFeed) and item.dispatch is not None and item.dispatch.target_component is not None:
                # A name the assembly does not hold stays as written, so the wiring refuses it as an unknown target.
                target = unit.local_names.get(item.dispatch.target_component, item.dispatch.target_component)
                item = item.model_copy(update={"dispatch": item.dispatch.model_copy(update={"target_component": target})})
        inputs.append(item)
    sizing: Dict[str, Any] = dict(entry.sizing_sources)
    if unit.identity is not None:
        source_map.add(unit.name, "component", unit.source(()))
        for fact, value in entry.sizing_sources.items():
            sizing[fact] = _rewrite_sizing(unit, fact, value)
            source_map.add(unit.name, f"sizing_sources.{fact}", unit.source(("sizing_sources", fact)))
        for key in entry.config:
            source_map.add(unit.name, f"config.{key}", unit.source(("config", key)))
    for fact, (value, note) in unit.sizing.items():
        sizing[fact] = value
        source_map.add(unit.name, f"sizing_sources.{fact}", unit.source((), note))
    return entry.model_copy(
        update={
            "name": unit.name,
            "inputs": tuple(inputs),
            "sizing_sources": sizing,
            "ports": {},
            "verbs": BindingVerbs(),
            "placeholders": (),
            "observes": None,
            "order": None,
        }
    )


def _rewrite_sizing(unit: Unit, fact: str, value: Any) -> Any:
    """Rewrites one ``sizing_sources`` line of a member to the serialized names."""
    references = value if isinstance(value, tuple) else (value,)
    rewritten: List[SourceReference] = []
    for reference in references:
        if reference.component in unit.dropped:
            raise EnergySystemAssemblyError(
                EnergySystemErrorId.DISABLED_SIZING_SOURCE,
                f"{unit.lines.origin}: {'.'.join(map(str, unit.block_path))}.sizing_sources.{fact}",
                f"'{unit.entry.name}' takes '{fact}' from '{reference.component}', which the selected internal "
                "variants leave out.",
            )
        rewritten.append(reference.model_copy(update={"component": unit.local_names[reference.component]}))
    return tuple(rewritten) if isinstance(value, tuple) else rewritten[0]
