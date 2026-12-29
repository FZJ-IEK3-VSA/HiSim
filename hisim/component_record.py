"""The generated tables of a component record: a component's ports, configuration and state, read from its class.

A component record is the document ``RECORD_<ClassName>.md`` beside a component's module
(``roadmap/templates/component_record_template.md``). ``hisim component-record write`` creates it and fills its three
generated blocks, ``interface``, ``configuration`` and ``state``; ``hisim component-record check`` fails when a
committed block differs from what the class gives now. Everything outside the blocks is written by hand and left alone.

Which ports a component declares can depend on its configuration, so :class:`ComponentProbes` builds the component
many times and :class:`InterfaceTables` writes down which ports it saw and which setting decides about each. Nothing
is guessed from the source code. :class:`ComponentRecord` puts the blocks into the document.
"""

from __future__ import annotations

import dataclasses
import difflib
import enum
import functools
import inspect
import re
import sys
import types
import typing
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, FrozenSet, Iterator, List, Mapping, Optional, Sequence, Tuple, Type, Union

import yaml

from hisim import loadtypes as lt
from hisim.cli_render import DescriptionRenderer
from hisim.component import Component, ComponentInput, ComponentOutput, StatelessComponent
from hisim.config import ComponentID, ConfigBase, SizingContext, presets_of, replace_config, resolve_config
from hisim.config.introspection import PresetInfo, describe_config
from hisim.config.laws import Cardinality, ConfigSizingError
from hisim.config.sizing import auto_fields, declared_field_unit
from hisim.contracts.energy_ports import FluidLoop, MeteredExchange
from hisim.dynamic_component import DynamicComponent
from hisim.energy_system.codec import ConfigValueCodec
from hisim.energy_system.errors import EnergySystemError
from hisim.energy_system.schema_classes import ComponentClassScan, recorded_class_path
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


class ComponentRecordError(ValueError):
    """A component record that cannot be written or checked, with the reason."""


@dataclasses.dataclass(frozen=True)
class Probe:
    """The interface declared by one built instance of a component class and the settings it was built with.

    Holding extracted declarations rather than the live :class:`Component` instance lets heavy data tables loaded by
    the component (such as PVLib CSV databases) be released immediately after probing.
    """

    settings: Mapping[str, str]
    inputs: Mapping[str, ComponentInput]
    outputs: Mapping[str, ComponentOutput]
    loops: Mapping[str, FluidLoop]
    exchanges: Mapping[str, MeteredExchange]
    default_sources: Mapping[str, str]

    def __post_init__(self) -> None:
        """Freeze every mapping held on the probe and require the preset entry."""
        if ComponentProbes.PRESET not in self.settings:
            raise ValueError(f"Probe.settings must contain '{ComponentProbes.PRESET}'.")
        for field in dataclasses.fields(self):
            object.__setattr__(self, field.name, types.MappingProxyType(dict(getattr(self, field.name))))


@dataclasses.dataclass(frozen=True)
class _ExtractedInterface:
    """Lightweight snapshot extracted from one built component before the component instance is discarded."""

    config: ConfigBase
    inputs: Mapping[str, ComponentInput]
    outputs: Mapping[str, ComponentOutput]
    loops: Mapping[str, FluidLoop]
    exchanges: Mapping[str, MeteredExchange]
    default_sources: Mapping[str, str]
    dynamic_channels: Optional[Tuple[Any, ...]]
    state_block: str

    def signature(self) -> Tuple[Any, ...]:
        """Return a hashable signature of everything rendered in the interface block."""
        inputs = tuple(
            (name, ch.loadtype, ch.unit, ch.is_mandatory, InterfaceTables.energy(ch), self.default_sources.get(name))
            for name, ch in self.inputs.items()
        )
        outputs = tuple((name, ch.load_type, ch.unit, InterfaceTables.energy(ch)) for name, ch in self.outputs.items())
        return (inputs, outputs, tuple(self.loops.items()), tuple(self.exchanges.items()))


class ComponentProbes:
    """Builds a component class from every preset, and from every preset with one discrete setting changed.

    A changed setting is a yes/no field turned over, an enumeration field set to another member, a whole number set to
    each of :attr:`WHOLE_NUMBERS`, or the component placed in a district. Continuous floats and free-form strings are
    not varied. A value the class refuses is noted in :attr:`refused`. A configuration that needs several settings at
    once, such as a brine heat pump, is given as a further one, and is then changed setting by setting like a preset.
    Step-length-dependent flags are checked at :attr:`REFERENCE_SECONDS_PER_TIMESTEP` and
    :attr:`PART_LOAD_SECONDS_PER_TIMESTEP`.
    """

    WHOLE_NUMBERS: ClassVar[Sequence[int]] = range(1, 10)
    INSTANCE_NAME: ClassVar[str] = "Probe"
    #: The name under which the settings of a probe hold its preset.
    PRESET: ClassVar[str] = "preset"
    #: The setting name added when 60 s and 900 s probes differ.
    STEP_LENGTH: ClassVar[str] = "step_length"
    #: The fine-step and part-load step lengths probed, in seconds.
    REFERENCE_SECONDS_PER_TIMESTEP: ClassVar[int] = 60
    PART_LOAD_SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    #: Neutral float and integer values for sizing facts and required fields; no size is written into a record.
    NEUTRAL_NUMBER: ClassVar[float] = 25.0
    NEUTRAL_INTEGER: ClassVar[int] = 25
    #: Facts for which :attr:`NEUTRAL_NUMBER` would contradict another fact (supply > return > room > design day).
    NEUTRAL_EXCEPTIONS: ClassVar[Mapping[str, Any]] = {
        "emitter_design_supply_temperature_in_celsius": 40.0,
        "set_heating_temperature_in_celsius": 20.0,
        "heating_reference_temperature_in_celsius": -10.0,
        "simulation_year": 2021,
    }
    #: Exceptions by which a component or its configuration refuses an unsupported setting combination.
    REFUSAL_ERRORS: ClassVar[Tuple[Type[Exception], ...]] = (ValueError, KeyError, ConfigSizingError, RuntimeError)

    def __init__(self, component_class: Type[Component], further_configurations: Sequence[Union[str, Mapping[str, Any]]] = ()) -> None:
        """Build every probe of a component class.

        Args:
            component_class: The component class.
            further_configurations: Fields to set on the first preset (or on a no-preset class), each a YAML mapping
                such as ``{group_id: 2, fluid_primary_side: brine, specific_heat_capacity_of_primary_fluid: 3800.0,
                electrical_input_power_brine_pump_in_watt: 100.0}`` or an already-parsed mapping.

        Raises:
            ComponentRecordError: If the class has no configuration class, a preset or a further configuration cannot
                be built, or two probes of the class declare different state records.
        """
        config_class = ComponentClassScan.config_class_of(component_class)
        if config_class is None:
            raise ComponentRecordError(f"{component_class.__name__} names no configuration class in its constructor.")
        self.config_class: type = config_class
        parsed_further = self._parse_further_configurations(config_class, further_configurations)
        starts = self._starting_configurations_from_parsed(config_class, parsed_further)

        built: List[Tuple[str, ConfigBase, SizingContext, _ExtractedInterface]] = []
        cache: Dict[Tuple[Any, ...], Optional[_ExtractedInterface]] = {}
        tried: Dict[str, Dict[str, None]] = {}
        state_block: Optional[str] = None

        def _record_state(extracted: _ExtractedInterface) -> None:
            nonlocal state_block
            if state_block is None:
                state_block = extracted.state_block
            elif extracted.state_block != state_block:
                raise ComponentRecordError(f"{component_class.__name__} declares different state records across configurations.")

        for preset_name, unsized in starts.items():
            context, extracted = self._first_that_builds(component_class, preset_name, unsized)
            _record_state(extracted)
            cache[(self._config_key(unsized), context.energy_carrier, self.REFERENCE_SECONDS_PER_TIMESTEP)] = extracted
            built.append((preset_name, unsized, context, extracted))
            for field_name, value in self.changes(extracted.config):
                tried.setdefault(field_name, {})[self._text(value)] = None
                try:
                    candidate = replace_config(unsized, **{field_name: value})
                except self.REFUSAL_ERRORS:
                    continue
                cached = self._build_cached(component_class, candidate, context, self.REFERENCE_SECONDS_PER_TIMESTEP, cache, _record_state)
                if cached is not None:
                    built.append((preset_name, candidate, context, cached))

        part_load = self._part_load_probes(component_class, built, cache, _record_state)
        fields = list(dict.fromkeys([*tried, *(name for _, decoded in parsed_further for name in decoded)]))
        if part_load is None:
            self.probes = [self._probe(preset_name, extracted, fields) for preset_name, _, _, extracted in built]
        else:
            step_60, step_900 = f"{self.REFERENCE_SECONDS_PER_TIMESTEP} s", f"{self.PART_LOAD_SECONDS_PER_TIMESTEP} s"
            self.probes = [
                *(self._probe(preset_name, extracted, fields, step_60) for preset_name, _, _, extracted in built),
                *(self._probe(preset_name, extracted, fields, step_900) for preset_name, extracted in part_load),
            ]
        self.dynamic_channels: Optional[Tuple[Any, ...]] = built[0][3].dynamic_channels
        self.state_block: str = state_block or StateTable.NOT_DECLARED
        self.refused = {
            name: [text for text in texts if all(probe.settings[name] != text for probe in self.probes)] for name, texts in tried.items()
        }

    @classmethod
    def _build_cached(
        cls,
        component_class: Type[Component],
        config: ConfigBase,
        context: SizingContext,
        seconds_per_timestep: int,
        cache: Dict[Tuple[Any, ...], Optional[_ExtractedInterface]],
        record_state: Callable[[_ExtractedInterface], None],
    ) -> Optional[_ExtractedInterface]:
        """Return a cached or newly built interface snapshot, caching ``None`` on a refused configuration."""
        key = (cls._config_key(config), context.energy_carrier, seconds_per_timestep)
        if key in cache:
            return cache[key]
        try:
            extracted = cls._extract(cls._build(component_class, config, context, seconds_per_timestep))
        except cls.REFUSAL_ERRORS:
            cache[key] = None
            return None
        record_state(extracted)
        cache[key] = extracted
        return extracted

    @classmethod
    def _part_load_probes(
        cls,
        component_class: Type[Component],
        built: Sequence[Tuple[str, ConfigBase, SizingContext, _ExtractedInterface]],
        cache: Dict[Tuple[Any, ...], Optional[_ExtractedInterface]],
        record_state: Callable[[_ExtractedInterface], None],
    ) -> Optional[List[Tuple[str, _ExtractedInterface]]]:
        """Re-check one representative per distinct 60 s interface at 900 s; build all 900 s probes only if one differs."""
        representatives: Dict[Tuple[Any, ...], Tuple[ConfigBase, SizingContext]] = {}
        for _, unsized, context, extracted in built:
            representatives.setdefault(extracted.signature(), (unsized, context))
        differs = False
        for signature, (unsized, context) in representatives.items():
            extracted_900 = cls._build_cached(component_class, unsized, context, cls.PART_LOAD_SECONDS_PER_TIMESTEP, cache, record_state)
            if extracted_900 is not None and extracted_900.signature() != signature:
                differs = True
        if not differs:
            return None
        probes_900: List[Tuple[str, _ExtractedInterface]] = []
        for preset_name, unsized, context, _ in built:
            extracted_900 = cls._build_cached(component_class, unsized, context, cls.PART_LOAD_SECONDS_PER_TIMESTEP, cache, record_state)
            if extracted_900 is not None:
                probes_900.append((preset_name, extracted_900))
        return probes_900

    @classmethod
    def _parse_further_configurations(
        cls, config_class: type, further_configurations: Sequence[Union[str, Mapping[str, Any]]]
    ) -> List[Tuple[str, Dict[str, Any]]]:
        """Parse and decode every further configuration once, raising :class:`ComponentRecordError` on any fault."""
        field_names = {field.name for field in describe_config(config_class).fields}
        codec = ConfigValueCodec(config_class)
        parsed: List[Tuple[str, Dict[str, Any]]] = []
        for entry in further_configurations:
            if isinstance(entry, str):
                written = entry
                try:
                    values = yaml.safe_load(written)
                except yaml.YAMLError as error:
                    raise ComponentRecordError(f"'{written}' is not valid YAML: {error}") from error
            else:
                written = yaml.safe_dump(dict(entry), default_flow_style=True, sort_keys=False).strip()
                values = dict(entry)
            if not isinstance(values, dict) or not field_names >= values.keys():
                raise ComponentRecordError(f"'{written}' is no mapping of fields of {config_class.__name__}.")
            try:
                decoded = {name: codec.decode(name, value, written, config_class.__name__) for name, value in values.items()}
            except EnergySystemError as error:
                raise ComponentRecordError(str(error)) from error
            parsed.append((written, decoded))
        return parsed

    @classmethod
    def starting_configurations(cls, config_class: type, further_configurations: Sequence[Union[str, Mapping[str, Any]]] = ()) -> Dict[str, ConfigBase]:
        """Return the configurations the single changes start from, unsized, by preset name or as written.

        Raises:
            ComponentRecordError: If a further configuration is invalid YAML, names an unknown field, has a value that
                does not fit its field, or is refused by the configuration class.
        """
        return cls._starting_configurations_from_parsed(config_class, cls._parse_further_configurations(config_class, further_configurations))

    @classmethod
    def _starting_configurations_from_parsed(cls, config_class: type, parsed_further: Sequence[Tuple[str, Dict[str, Any]]]) -> Dict[str, ConfigBase]:
        """Build unsized starting configurations from presets and already-decoded further configurations."""
        presets: Dict[str, ConfigBase] = {name: preset.build(cls.INSTANCE_NAME) for name, preset in presets_of(config_class).items()}
        if not presets:
            fields = {field.name: field for field in describe_config(config_class).fields}
            hints = typing.get_type_hints(config_class)
            entries = list(parsed_further) if parsed_further else [("none", {})]
            built: Dict[str, ConfigBase] = {}
            for label, decoded in entries:
                required = {
                    name: cls._neutral_value(hints[name], name)
                    for name, field in fields.items()
                    if field.default is dataclasses.MISSING and name not in decoded and name != PresetInfo.IDENTITY_FIELD
                }
                try:
                    built[label] = config_class(**{**required, PresetInfo.IDENTITY_FIELD: ComponentID(cls.INSTANCE_NAME), **decoded})
                except ValueError as error:
                    raise ComponentRecordError(str(error)) from error
            return built

        first = next(iter(presets.values()))
        further: Dict[str, ConfigBase] = {}
        for written, decoded in parsed_further:
            try:
                further[written] = replace_config(first, **decoded)
            except ValueError as error:
                raise ComponentRecordError(str(error)) from error
        return {**presets, **further}

    @classmethod
    def changes(cls, config: ConfigBase) -> Iterator[Tuple[str, Any]]:
        """Yield every single discrete change of a configuration the probes try, as field name and value.

        Only ``bool``, ``enum.Enum``, ``int`` (values in :attr:`WHOLE_NUMBERS`), and :class:`ComponentID` fields are
        varied (including when wrapped in ``Optional`` or ``Sizable``); ``float`` and ``str`` fields are left alone.
        """
        hints = typing.get_type_hints(type(config))
        for field in dataclasses.fields(config):
            current = getattr(config, field.name)
            for option in typing.get_args(hints[field.name]) or (hints[field.name],):
                values: Sequence[Any] = ()
                if option is bool:
                    values = (False, True)
                elif option is int:
                    values = cls.WHOLE_NUMBERS
                elif option is ComponentID:
                    values = (dataclasses.replace(current, building=lt.DistrictNames.DISTRICT.value),)
                elif isinstance(option, type) and issubclass(option, enum.Enum):
                    values = tuple(option)
                yield from ((field.name, value) for value in values if value != current)

    @classmethod
    @functools.lru_cache(maxsize=1)
    def _base_sizing_facts(cls) -> Mapping[str, Any]:
        """Compute the carrier-independent neutral sizing facts once."""
        names = {**vars(lt), **vars(sys.modules[SizingContext.__module__])}
        hints = typing.get_type_hints(SizingContext, names)
        facts: Dict[str, Any] = {
            field.name: cls._neutral_value(hints[field.name], field.name)
            for field in dataclasses.fields(SizingContext)
            if field.name not in cls.NEUTRAL_EXCEPTIONS and field.name != "energy_carrier"
        }
        facts.update(cls.NEUTRAL_EXCEPTIONS)
        return types.MappingProxyType(facts)

    @staticmethod
    @functools.cache
    def _many_facts_of(config_class: type) -> FrozenSet[str]:
        """Return the set of sizing facts that ``config_class`` reads from many providers."""
        return frozenset(
            fact
            for sizable in describe_config(config_class).sizable_fields
            for fact, count in sizable.facts_read
            if count == Cardinality.MANY.name
        )

    @classmethod
    def sizing_context(cls, config_class: type, energy_carrier: lt.LoadTypes) -> SizingContext:
        """Return a value for every sizing fact, chosen by the fact's type, so that a new fact needs no entry here."""
        facts: Dict[str, Any] = dict(cls._base_sizing_facts())
        facts["energy_carrier"] = energy_carrier
        for fact in cls._many_facts_of(config_class):
            facts[fact] = (facts[fact],)
        return SizingContext(**facts)

    @classmethod
    def _neutral_value(cls, hint: Any, field_name: str = "") -> Any:
        """Return a neutral value matching ``hint``, or raise :class:`ComponentRecordError` for unsupported types."""
        options = [arg for arg in typing.get_args(hint) if arg is not type(None)] or [hint]
        for option in options:
            if option is bool:
                return False
            if option is int:
                return cls.NEUTRAL_INTEGER
            if option is float:
                return cls.NEUTRAL_NUMBER
            if option is str:
                return cls.INSTANCE_NAME
            if option is ComponentID:
                return ComponentID(cls.INSTANCE_NAME)
            if isinstance(option, type) and issubclass(option, enum.Enum):
                return next(iter(option))
        label = f"field '{field_name}'" if field_name else "field"
        raise ComponentRecordError(f"{label} needs a value of type {inspect.formatannotation(hint)}, which has no neutral value.")

    @classmethod
    def _first_that_builds(cls, component_class: Type[Component], preset_name: str, config: ConfigBase) -> Tuple[SizingContext, _ExtractedInterface]:
        """Build a preset with the first energy carrier the class accepts, and return the sizing facts and snapshot."""
        first_error: Optional[Exception] = None
        reasons: Dict[str, None] = {}
        for carrier in lt.LoadTypes:
            context = cls.sizing_context(type(config), carrier)
            try:
                return context, cls._extract(cls._build(component_class, config, context, cls.REFERENCE_SECONDS_PER_TIMESTEP))
            except (*cls.REFUSAL_ERRORS, FileNotFoundError) as error:
                if first_error is None:
                    first_error = error
                reasons[f"{type(error).__name__}: {error}"] = None
        hint = (
            f" Pass --also-built-with '{{<field>: <value>}}' or add a line "
            f"'{ComponentRecord.FURTHER_CONFIGURATION} `{{<field>: <value>}}`' in section 2 of the record."
            if preset_name == "none"
            else ""
        )
        raise ComponentRecordError(f"{component_class.__name__} cannot be built from preset '{preset_name}': {'; '.join(reasons)}.{hint}") from first_error

    @staticmethod
    def _build(component_class: Type[Component], config: ConfigBase, context: SizingContext, seconds_per_timestep: int = 60) -> Component:
        """Size a configuration and build the component from it for one day at ``seconds_per_timestep``."""
        constructor: Callable[..., Component] = component_class
        return constructor(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep),
            config=resolve_config(config, context) if auto_fields(config) else config,
        )

    @staticmethod
    def _extract(component: Component) -> _ExtractedInterface:
        """Extract all interface declarations and the state block from a built component."""
        sources: Dict[str, List[str]] = {}
        for connections in component.default_connections.values():
            for connection in connections:
                sources.setdefault(connection.target_input_name, []).append(f"`{connection.source_class_name}.{connection.source_output_name}`")
        return _ExtractedInterface(
            config=component.config,
            inputs={channel.field_name: channel for channel in component.inputs},
            outputs={channel.field_name: channel for channel in component.outputs},
            loops={port_set.loop.name: port_set.loop for port_set in component.port_sets()},
            exchanges={exchange.carrier.name: exchange for exchange in component.metered_exchanges()},
            default_sources={name: ", ".join(sorted(set(found))) for name, found in sources.items()},
            dynamic_channels=tuple(component.CHANNELS) if isinstance(component, DynamicComponent) else None,
            state_block=StateTable.block(component),
        )

    @staticmethod
    def _config_key(config: ConfigBase) -> Tuple[Tuple[str, Any], ...]:
        """Return a hashable key of a configuration's fields, preserving district placement on ``component_id``."""
        items: List[Tuple[str, Any]] = []
        for field in dataclasses.fields(config):
            value = getattr(config, field.name)
            if isinstance(value, ComponentID):
                items.append((field.name, value.building))
                continue
            try:
                hash(value)
            except TypeError:
                value = repr(value)
            items.append((field.name, value))
        return tuple(items)

    @classmethod
    def _probe(cls, preset_name: str, extracted: _ExtractedInterface, fields: Sequence[str], step_length: Optional[str] = None) -> Probe:
        """Build a frozen :class:`Probe` from an extracted interface and the settings it carries."""
        settings = {name: cls._text(getattr(extracted.config, name)) for name in fields}
        settings[cls.PRESET] = preset_name
        if step_length is not None:
            settings[cls.STEP_LENGTH] = step_length
        return Probe(settings, extracted.inputs, extracted.outputs, extracted.loops, extracted.exchanges, extracted.default_sources)

    @staticmethod
    def _text(value: Any) -> str:
        """Return a configuration value as ``describe`` prints it; of the component's identity only the building."""
        return f"building {value.building}" if isinstance(value, ComponentID) else DescriptionRenderer.value_of(value)


class Markdown:
    """Markdown tables, one line per row."""

    @staticmethod
    def table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
        """Return a table; a pipe in a cell is escaped, and a line break in it becomes a space."""
        lines = [headers, ["---"] * len(headers), *rows]
        return "\n".join("| " + " | ".join(" ".join(cell.split()).replace("|", r"\|") for cell in line) + " |" for line in lines)


class InterfaceTables:
    """Writes the ``interface`` block: the ports, fluid loops, metered exchanges and dynamic channels of a class.

    A cell that is the same in every probe holds the value alone. A cell that differs names the setting that decides:
    ``yes (`cooling_enabled` = True); no (`cooling_enabled` = False)``.
    """

    #: What the block says about its origin, so that a reader knows which ports it cannot show.
    EXPLANATION: ClassVar[str] = (
        "Read from the component as built from each preset, from each configuration this record names under 'Also built with', "
        "and from each of them with one setting changed: a yes/no field turned over, an enumeration field set to another "
        f"member, a whole number set to {ComponentProbes.WHOLE_NUMBERS[0]} to {ComponentProbes.WHOLE_NUMBERS[-1]}, the component placed in a "
        "district. Step-length-dependent flags are checked at "
        f"{ComponentProbes.REFERENCE_SECONDS_PER_TIMESTEP} s and {ComponentProbes.PART_LOAD_SECONDS_PER_TIMESTEP} s. "
        "A port that needs anything else is not listed."
    )

    def __init__(self, component_probes: ComponentProbes) -> None:
        """Describe the ports of the probes of one class."""
        self.probes = component_probes.probes
        self.refused = component_probes.refused
        self.dynamic_channels = component_probes.dynamic_channels

    def block(self) -> str:
        """Return the block."""
        refused = "; ".join(f"`{name}` = {', '.join(values)}" for name, values in self.refused.items() if values)
        sources = [probe.default_sources for probe in self.probes]
        loops = [probe.loops for probe in self.probes]
        exchanges = [probe.exchanges for probe in self.probes]
        parts = [
            self.EXPLANATION,
            *([f"The class refuses these values as a single change, so what they add is not shown: {refused}."] if refused else []),
            "### Inputs",
            self.table(
                "Input",
                [probe.inputs for probe in self.probes],
                {
                    "Load type, unit": lambda channel, _: (channel.loadtype, channel.unit),
                    "Mandatory": lambda channel, _: (channel.is_mandatory,),
                    "Default source": lambda channel, probe: (sources[probe].get(channel.field_name),),
                    "Energy port or fluid loop": lambda channel, _: (self.energy(channel),),
                },
            ),
            "### Outputs",
            self.table(
                "Output",
                [probe.outputs for probe in self.probes],
                {
                    "Load type, unit": lambda channel, _: (channel.load_type, channel.unit),
                    "Energy port or fluid loop": lambda channel, _: (self.energy(channel),),
                },
            ),
        ]
        if any(loops):
            parts += ["### Fluid loops", self.table("Loop", loops, self._attributes(FluidLoop))]
        if any(exchanges):
            parts += ["### Metered exchange", self.table("Carrier", exchanges, self._attributes(MeteredExchange))]
        parts += self._dynamic_channels(self.dynamic_channels)
        return "\n\n".join(parts)

    def table(
        self, name_header: str, items_by_probe: Sequence[Mapping[str, Any]], columns: Mapping[str, Callable[[Any, int], Tuple[Any, ...]]]
    ) -> str:
        """Return a table with one row per name, and a last column with the condition if one is missing from a probe."""
        names = list(dict.fromkeys(name for items in items_by_probe for name in items))
        if not names:
            return "None."
        rows: List[List[str]] = []
        for name in names:
            holding = [index for index, items in enumerate(items_by_probe) if name in items]
            row = [f"`{name}`"]
            for values_of in columns.values():
                values = [values_of(items_by_probe[index][name], index) for index in holding]
                row.append(", ".join(self._cell(dict(zip(holding, part, strict=True))) for part in zip(*values, strict=True)))
            rows.append([*row, self.condition(holding, range(len(self.probes)))])
        headers = [name_header, *columns, "Only with"]
        if not any(row[-1] for row in rows):
            return Markdown.table(headers[:-1], [row[:-1] for row in rows])
        return Markdown.table(headers, rows)

    def condition(self, holding: Sequence[int], among: Sequence[int]) -> str:
        """Return the setting that tells ``holding`` from the others in ``among``, or each probe's varying settings."""
        holding_set = set(holding)
        others = [index for index in among if index not in holding_set]
        if not others:
            return ""
        for setting in self.probes[0].settings:
            values = dict.fromkeys(self.probes[index].settings[setting] for index in holding)
            if values.keys().isdisjoint(self.probes[index].settings[setting] for index in others):
                return f"`{setting}` = {', '.join(sorted(values, key=int) if all(map(str.isdigit, values)) else values)}"
        varying = [setting for setting in self.probes[0].settings if len({self.probes[index].settings[setting] for index in among}) > 1]
        labels = dict.fromkeys(", ".join(f"`{setting}` = {self.probes[index].settings[setting]}" for setting in varying) for index in holding)
        return " or ".join(labels)

    def _cell(self, values: Mapping[int, Any]) -> str:
        """Return one value, or every value with its condition, or the setting an enumeration value is copied from."""
        holding: Dict[str, List[int]] = {}
        for index, value in values.items():
            holding.setdefault(self.text(value), []).append(index)
        if len(holding) == 1:
            return next(iter(holding))
        for setting in self.probes[0].settings:
            if all(isinstance(value, enum.Enum) and value.name == self.probes[index].settings[setting] for index, value in values.items()):
                accepts_every_member = len(holding) == len(type(next(iter(values.values()))).__members__)
                return f"as `{setting}`" if accepts_every_member else f"as `{setting}`: {' / '.join(holding)}"
        return "; ".join(f"{text} ({self.condition(indices, list(values))})" for text, indices in holding.items())

    @staticmethod
    def text(value: Any) -> str:
        """Return a value as it stands in a cell: ``yes`` or ``no``, ``LoadTypes.GAS``, ``none`` or the text itself."""
        if value is None or isinstance(value, bool):
            return {None: "none", True: "yes", False: "no"}[value]
        return f"{type(value).__name__}.{value.name}" if isinstance(value, (lt.LoadTypes, lt.Units)) else getattr(value, "name", str(value))

    @staticmethod
    def _attributes(declaration: type) -> Mapping[str, Callable[[Any, int], Tuple[Any, ...]]]:
        """Return one column per identity field of a declaration after its first, omitting sized metadata."""

        def _reader(name: str) -> Callable[[Any, int], Tuple[Any, ...]]:
            return lambda item, _: (getattr(item, name),)

        return {field.name.replace("_", " ").capitalize(): _reader(field.name) for field in dataclasses.fields(declaration)[1:] if field.compare}

    @staticmethod
    def energy(channel: Union[ComponentInput, ComponentOutput]) -> Optional[str]:
        """Return the energy port or the fluid loop of a channel, for example ``PRODUCTION, ELECTRICITY, negated``."""
        if channel.fluid_loop is not None:
            return f"loop `{channel.fluid_loop.loop.name}`, {channel.fluid_loop.quantity.name}"
        if channel.energy_port is None:
            return None
        parts = []
        for field in dataclasses.fields(channel.energy_port):
            value = getattr(channel.energy_port, field.name)
            if value is True:
                parts.append(field.name)
            elif value:
                parts.append(value.name if field.name in ("role", "carrier") else f"{field.name}={getattr(value, 'name', value)}")
        return ", ".join(parts)

    @staticmethod
    def _dynamic_channels(channels: Optional[Tuple[Any, ...]]) -> List[str]:
        """Return the section on the channels whose ports are created when a system is wired, if the class can have any."""
        if channels is None:
            return []
        rows = [
            [f"`{ch.key}`", f"LoadTypes.{ch.load_type.name}, Units.{ch.unit.name}", ", ".join(sorted(f"`{tag.name}`" for tag in ch.tags)), ch.dispatch.value]
            for ch in channels
        ]
        table = Markdown.table(["Channel", "Load type, unit", "Tags", "Dispatch"], rows) if rows else "None declared."
        return ["### Dynamic channels", "A wired system adds one input per feed of these channels.", table]


class ConfigurationTable:
    """Writes the ``configuration`` block from the description ``hisim energy-system describe`` prints."""

    @classmethod
    def block(cls, config_class: type) -> str:
        """Return the fields with type, unit, default and sizing law, then the presets and the named constructors."""
        description = describe_config(config_class)
        laws = {field.name: f"`{field.law}`" for field in description.sizable_fields}
        rows = []
        for field in description.fields:
            unit = declared_field_unit(config_class, field.name)
            type_cell = f"`{DescriptionRenderer.type_of(field)}`" + (f", {InterfaceTables.text(unit)}" if unit is not None else "")
            rows.append([f"`{field.name}`", type_cell, f"`{DescriptionRenderer.value_of(field.default)}`", laws.get(field.name, "no")])
        lines = [Markdown.table(["Field", "Type, unit", "Default", "Sized by"], rows), ""]
        lines += [f"- Preset {cls.preset(preset)}" for preset in description.presets]
        lines += [f"- Constructor `{DescriptionRenderer.signature(constructor)}`" for constructor in description.constructors]
        return "\n".join(lines)

    @staticmethod
    def preset(preset: PresetInfo) -> str:
        """Return one preset and what it does to the fields, for example ```oil`: sets `energy_carrier` = `OIL`.``."""
        parts = [f"sets `{name}` = `{DescriptionRenderer.value_of(value)}`" for name, value in preset.sets]
        parts += [f"fixes `{name}`" for name in preset.pinned]
        parts += [f"sizes `{name}` by `{law}`" for name, law in preset.laws]
        return f"`{preset.name}`{' (canonical)' if preset.canonical else ''}: {'; '.join(parts) or 'the defaults of the table'}."


class StateTable:
    """Writes the ``state`` block: the fields of the record in which a component keeps its state between steps."""

    NOT_DECLARED: ClassVar[str] = "The state is not declared as a record: see the text below."
    #: Known field-name unit suffixes, longest first, mapped to their :class:`~hisim.loadtypes.Units` member.
    UNITS_BY_SUFFIX: ClassVar[Tuple[Tuple[str, lt.Units], ...]] = (
        ("_in_watt_per_square_meter_per_kelvin", lt.Units.WATT_PER_SQUARE_METER_PER_KELVIN),
        ("_in_watt_per_m2_per_kelvin", lt.Units.WATT_PER_SQUARE_METER_PER_KELVIN),
        ("_in_kilowatt_hour", lt.Units.KWH), ("_in_kg_per_second", lt.Units.KG_PER_SEC), ("_in_square_meter", lt.Units.SQUARE_METER),
        ("_in_watt_hour", lt.Units.WATT_HOUR), ("_in_kilogram", lt.Units.KG), ("_in_kilojoule", lt.Units.KILOJOULE),
        ("_in_kilowatt", lt.Units.KILOWATT), ("_in_seconds", lt.Units.SECONDS), ("_in_celsius", lt.Units.CELSIUS),
        ("_in_percent", lt.Units.PERCENT), ("_in_second", lt.Units.SECONDS), ("_in_kelvin", lt.Units.KELVIN),
        ("_in_pascal", lt.Units.PASCAL), ("_in_joule", lt.Units.JOULE), ("_in_hours", lt.Units.HOURS),
        ("_in_meter", lt.Units.METER), ("_in_liter", lt.Units.LITER), ("_in_watt", lt.Units.WATT),
        ("_in_hour", lt.Units.HOURS), ("_in_kwh", lt.Units.KWH), ("_in_bar", lt.Units.BAR),
        ("_in_wh", lt.Units.WATT_HOUR), ("_in_kg", lt.Units.KG), ("_in_m2", lt.Units.SQUARE_METER),
    )

    @classmethod
    def unit_of(cls, field_name: str) -> str:
        """Return the unit derived from a state field's suffix, or ``"none"`` when the name carries no unit."""
        leaf = field_name.rsplit(".", 1)[-1]
        for suffix, unit in cls.UNITS_BY_SUFFIX:
            if leaf.endswith(suffix):
                return InterfaceTables.text(unit)
        return "none"

    @classmethod
    def block(cls, component: Component) -> str:
        """Return ``Stateless.``, the table of the state record, or :attr:`NOT_DECLARED`."""
        if isinstance(component, StatelessComponent):
            return "Stateless."
        if isinstance(component, ExplicitStateController):
            state, note = component.state_at_step_start, ""
        else:
            state, note = getattr(component, "state", None), "\n\nWhat the component keeps beside this record is not listed."
        if not cls._field_names(type(state)):
            return cls.NOT_DECLARED
        rows = [[f"`{name}`", f"`{type_name}`", cls.unit_of(name)] for name, type_name in cls.fields(type(state))]
        return f"State record: `{type(state).__name__}`\n\n{Markdown.table(['Field', 'Type', 'Unit'], rows)}{note}"

    @classmethod
    def fields(cls, record_type: type, prefix: str = "", visited: FrozenSet[type] = frozenset()) -> Iterator[Tuple[str, str]]:
        """Yield every field with its type; nested records (including inside ``Optional``/``Union``) follow as ``outer.inner``."""
        if record_type in visited or not (names := cls._field_names(record_type)):
            return
        seen = visited | {record_type}
        hints = typing.get_type_hints(record_type)
        for name in names:
            hint = hints[name]
            yield prefix + name, re.sub(r"\b(?:\w+\.)+", "", inspect.formatannotation(hint))
            for nested in cls._nested_record_types(hint):
                yield from cls.fields(nested, f"{prefix}{name}.", seen)

    @classmethod
    def _nested_record_types(cls, hint: Any) -> Iterator[type]:
        """Yield every distinct record type referenced directly or inside generic/union type arguments."""
        yielded: List[type] = []

        def _walk(candidate: Any) -> None:
            if isinstance(candidate, type):
                if cls._field_names(candidate) and candidate not in yielded:
                    yielded.append(candidate)
                return
            for arg in typing.get_args(candidate):
                _walk(arg)

        _walk(hint)
        yield from yielded

    @staticmethod
    def _field_names(record_type: type) -> Tuple[str, ...]:
        """Return the fields of a dataclass or a named tuple; none for any other type."""
        if dataclasses.is_dataclass(record_type):
            return tuple(field.name for field in dataclasses.fields(record_type))
        return tuple(getattr(record_type, "_fields", ()))


class ComponentRecord:
    """The document ``RECORD_<ClassName>.md``: its three generated blocks, its creation and its check."""

    REPOSITORY: ClassVar[Path] = Path(__file__).resolve().parents[1]
    TEMPLATE: ClassVar[Path] = REPOSITORY / "roadmap" / "templates" / "component_record_template.md"
    RECORD_GLOB: ClassVar[str] = "RECORD_*.md"
    #: Word boundaries of a CamelCase class name, used to derive its hyphenated component key.
    CAMEL_CASE_BOUNDARY: ClassVar[str] = r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
    #: What every opening marker starts with, and the closing marker.
    OPENING: ClassVar[str] = "<!-- generated: "
    CLOSING: ClassVar[str] = "<!-- end generated -->"
    #: What a line starts with that names a configuration to build beside the presets, as a YAML mapping in backticks.
    FURTHER_CONFIGURATION: ClassVar[str] = "Also built with:"

    @classmethod
    def record_paths(cls, root: Optional[Path] = None) -> List[Path]:
        """Return every ``RECORD_*.md`` file under ``<root>/hisim``, sorted by path."""
        hisim_dir = (root or cls.REPOSITORY) / "hisim"
        return sorted(path for path in hisim_dir.rglob(cls.RECORD_GLOB) if path.is_file()) if hisim_dir.is_dir() else []

    @classmethod
    def blocks(cls, component_class: Type[Component], further_configurations: Sequence[Union[str, Mapping[str, Any]]] = ()) -> Dict[str, str]:
        """Generate the three blocks of a component class, by name; the arguments are those of :class:`ComponentProbes`."""
        component_probes = ComponentProbes(component_class, further_configurations)
        return {
            "interface": InterfaceTables(component_probes).block(),
            # A default may be a file of the package; its path must not depend on where the repository lies.
            "configuration": ConfigurationTable.block(component_probes.config_class).replace(f"{cls.REPOSITORY}/", ""),
            "state": component_probes.state_block,
        }

    @classmethod
    def _further_configurations_in(cls, text: str) -> List[str]:
        """Extract every ``Also built with: `{...}``` line from the hand-written part of section 2."""
        normalized = text.replace("\r\n", "\n")
        section_match = re.search(r"^## 2\b.*$", normalized, re.MULTILINE)
        if section_match is None:
            return []
        rest = normalized[section_match.end() :]
        next_section = re.search(r"^## ", rest, re.MULTILINE)
        section_two = rest[: next_section.start()] if next_section is not None else rest
        outside_blocks = re.sub(rf"{re.escape(cls.OPENING)}.*?{re.escape(cls.CLOSING)}", "", section_two, flags=re.DOTALL)
        pattern = re.compile(rf"^{re.escape(cls.FURTHER_CONFIGURATION)}\s+`([^`]+)`\s*$")
        found: List[str] = []
        for raw_line in outside_blocks.splitlines():
            stripped = raw_line.strip()
            if not stripped.startswith(cls.FURTHER_CONFIGURATION):
                continue
            match = pattern.match(stripped)
            if match is None:
                raise ComponentRecordError(
                    f"malformed '{cls.FURTHER_CONFIGURATION}' line in section 2: {stripped!r}; "
                    f"expected '{cls.FURTHER_CONFIGURATION} `{{<field>: <value>}}`'."
                )
            found.append(match.group(1))
        return found

    @classmethod
    def _locate_block(cls, text: str, name: str) -> Tuple[str, str, str, str]:
        """Locate one generated block and return ``(before, opening, old_block, after)``."""
        opening = f"{cls.OPENING}{name} (hisim component-record write) -->"
        before, _, rest = text.partition(opening)
        old_block, closing, after = rest.partition(cls.CLOSING)
        if text.count(opening) != 1 or not closing or cls.OPENING in old_block:
            raise ComponentRecordError(f"the block '{name}' needs exactly one '{opening}', closed by '{cls.CLOSING}'.")
        return before, opening, old_block, after

    @classmethod
    def updated(cls, text: str, component_class: Type[Component]) -> str:
        """Return a record's text with its three blocks generated anew and every other character unchanged."""
        eol = "\r\n" if "\r\n" in text else "\n"
        generated = cls.blocks(component_class, cls._further_configurations_in(text))
        if text.count(cls.CLOSING) != len(generated):
            raise ComponentRecordError(f"expected exactly {len(generated)} '{cls.CLOSING}' closing markers, found {text.count(cls.CLOSING)}.")
        for name, block in generated.items():
            before, opening, _, after = cls._locate_block(text, name)
            block_text = block.replace("\n", eol) if eol != "\n" else block
            text = f"{before}{opening}{eol}{eol}{block_text}{eol}{eol}{cls.CLOSING}{after}"
        return text

    @classmethod
    def skeleton(cls, component_class: Type[Component]) -> str:
        """Return the skeleton of the template with the class's name, path and component key filled in."""
        if not cls.TEMPLATE.is_file():
            raise ComponentRecordError(f"the template {cls.TEMPLATE} was not found; run 'hisim component-record write' from a repository checkout.")
        name = component_class.__name__
        key = re.sub(cls.CAMEL_CASE_BOUNDARY, "-", name).lower()
        skeleton = cls.TEMPLATE.read_text(encoding="utf-8").partition("```markdown\n")[2].partition("```")[0]
        for placeholder, value in {
            "hisim.components.<module>.<ClassName>": recorded_class_path(component_class),
            "<ClassName>": name,
            "Component key: `<key>`": f"Component key: `{key}`",
            '"<key>/<slug>"': f'"{key}/<slug>"',
            "--list <key>": f"--list {key}",
            "Status: <draft | reviewed (owner, YYYY-MM-DD) | aligned>": "Status: draft",
        }.items():
            if placeholder not in skeleton:
                raise ComponentRecordError(f"the skeleton of {cls.TEMPLATE} has no '{placeholder}'.")
            skeleton = skeleton.replace(placeholder, value)
        return skeleton

    @staticmethod
    def path_of(component_class: Type[Component]) -> Path:
        """Return the path of a class's record, beside the module that defines the class."""
        try:
            source = inspect.getfile(component_class)
        except (TypeError, OSError) as error:
            raise ComponentRecordError(f"{component_class.__name__} has no source file: {error}.") from error
        return Path(source).resolve().parent / f"RECORD_{component_class.__name__}.md"

    @classmethod
    def _insert_further_configurations(cls, text: str, also_built_with: Sequence[str]) -> str:
        """Insert any missing ``Also built with:`` lines right after the interface block's closing marker."""
        existing = set(cls._further_configurations_in(text))
        to_add = [entry for entry in also_built_with if entry not in existing]
        if not to_add:
            return text
        eol = "\r\n" if "\r\n" in text else "\n"
        before, opening, old_block, after = cls._locate_block(text, "interface")
        added_lines = eol.join(f"{cls.FURTHER_CONFIGURATION} `{entry}`" for entry in to_add)
        return f"{before}{opening}{old_block}{cls.CLOSING}{eol}{eol}{added_lines}{after}"

    @classmethod
    def write(cls, component_class: Type[Component], path: Path, also_built_with: Sequence[str] = ()) -> None:
        """Generate the blocks of the record at ``path``, creating it from the template if it does not exist."""
        if path.exists():
            try:
                text = path.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as error:
                raise ComponentRecordError(f"cannot read {path}: {error}") from error
        else:
            text = cls.skeleton(component_class)
        if also_built_with:
            text = cls._insert_further_configurations(text, also_built_with)
        path.write_text(cls.updated(text, component_class), encoding="utf-8", newline="")

    @staticmethod
    def class_path_in(text: str) -> str:
        """Return the class path a record names in its header, ``Class: `<path>```."""
        match = re.search(r"^Class: `([^`]+)`", text, re.MULTILINE)
        if match is None:
            raise ComponentRecordError("its header has no line 'Class: `<dotted class path>`'.")
        return match.group(1)

    @classmethod
    def difference(cls, text: str, component_class: Type[Component]) -> str:
        """Return how a record's generated blocks differ from what the class gives, naming each differing block."""
        generated = cls.blocks(component_class, cls._further_configurations_in(text))
        if text.count(cls.CLOSING) != len(generated):
            raise ComponentRecordError(f"expected exactly {len(generated)} '{cls.CLOSING}' closing markers, found {text.count(cls.CLOSING)}.")
        diffs: List[str] = []
        for name, block in generated.items():
            _, _, old_block, _ = cls._locate_block(text, name)
            committed_lines = old_block.replace("\r\n", "\n").strip("\n").splitlines()
            generated_lines = block.splitlines()
            if committed_lines != generated_lines:
                unified = "\n".join(difflib.unified_diff(committed_lines, generated_lines, f"committed ({name})", f"generated ({name})", lineterm=""))
                diffs.append(f"block '{name}' differs:\n{unified}")
        return "\n".join(diffs)
