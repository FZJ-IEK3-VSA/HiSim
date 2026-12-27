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
import inspect
import re
import sys
import typing
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Type, Union

import yaml

from hisim import loadtypes as lt
from hisim.cli_render import DescriptionRenderer
from hisim.component import Component, ComponentInput, ComponentOutput, StatelessComponent
from hisim.config import ComponentID, ConfigBase, SizingContext, presets_of, replace_config, resolve_config
from hisim.config.introspection import PresetInfo, describe_config
from hisim.config.laws import Cardinality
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
    """One built instance of a component class and the settings it was built with.

    Attributes:
        component: The instance.
        label: The settings in words, for example ``preset = buffer with cooling_enabled = True``.
        settings: The preset, and the value of every setting that some probe of the class changes, as text by name.
    """

    component: Component
    label: str
    settings: Mapping[str, str]


class ComponentProbes:
    """Builds a component class from every preset, and from every preset with one setting changed.

    A changed setting is a yes/no field turned over, an enumeration field set to another member, a whole number set to
    each of :attr:`WHOLE_NUMBERS`, or the component placed in a district. For example, the ports of the heat pump's
    hot-water side show in the probe with ``with_domestic_hot_water_preparation = True``, which no preset sets. A
    value the class refuses is noted in :attr:`refused`. A configuration that needs several settings at once, such as
    a brine heat pump, is given as a further one, and is then changed setting by setting like a preset.

    Attributes:
        probes: The built instances, preset by preset; the unchanged preset comes first.
        refused: The values the class refused as a single change, and which no probe has, as text by setting.
    """

    WHOLE_NUMBERS: ClassVar[Sequence[int]] = range(1, 10)
    INSTANCE_NAME: ClassVar[str] = "Probe"
    #: The name under which the settings of a probe hold its preset.
    PRESET: ClassVar[str] = "preset"
    #: The value every numeric sizing fact gets. The sizes only have to let a component be built: no size is written
    #: into a record.
    NEUTRAL_NUMBER: ClassVar[float] = 25.0
    #: The facts for which :attr:`NEUTRAL_NUMBER` would contradict another fact: the emitters' supply is warmer than
    #: their return, the return warmer than the room, and the room warmer than the design day.
    NEUTRAL_EXCEPTIONS: ClassVar[Mapping[str, float]] = {
        "emitter_design_supply_temperature_in_celsius": 40.0,
        "set_heating_temperature_in_celsius": 20.0,
        "heating_reference_temperature_in_celsius": -10.0,
    }

    def __init__(self, component_class: Type[Component], further_configurations: Sequence[str] = ()) -> None:
        """Build every probe of a component class.

        Args:
            component_class: The component class.
            further_configurations: Fields to set on the first preset, each a YAML mapping such as
                ``{group_id: 2, fluid_primary_side: brine}``.

        Raises:
            ComponentRecordError: If the class has no configuration class, or a preset or a further configuration
                cannot be built.
        """
        config_class = ComponentClassScan.config_class_of(component_class)
        if config_class is None:
            raise ComponentRecordError(f"{component_class.__name__} names no configuration class in its constructor.")
        built: List[Tuple[str, Optional[str], Component]] = []
        tried: Dict[str, Dict[str, None]] = {}
        for preset_name, unsized in self.starting_configurations(config_class, further_configurations).items():
            context, component = self._first_that_builds(component_class, preset_name, unsized)
            built.append((preset_name, None, component))
            for field_name, value in self.changes(component.config):
                tried.setdefault(field_name, {})[self._text(value)] = None
                try:
                    changed = self._build(component_class, replace_config(unsized, **{field_name: value}), context)
                except Exception:  # pylint: disable=broad-except  # the class refuses the value, in whatever way
                    continue
                built.append((preset_name, field_name, changed))
        fields = [*tried, *(name for written in further_configurations for name in yaml.safe_load(written))]
        self.probes = [self._probe(*entry, fields) for entry in built]
        self.refused = {
            name: [text for text in texts if all(probe.settings[name] != text for probe in self.probes)] for name, texts in tried.items()
        }

    @classmethod
    def starting_configurations(cls, config_class: type, further_configurations: Sequence[str]) -> Dict[str, ConfigBase]:
        """Return the configurations the single changes start from, unsized, by preset name or as written.

        A class without a preset starts from the further configurations; without those too, from its default values,
        with a neutral value for every field that has none.

        Raises:
            ComponentRecordError: If a further configuration names an unknown field or a value that does not fit it.
        """
        presets: Dict[str, ConfigBase] = {name: preset.build(cls.INSTANCE_NAME) for name, preset in presets_of(config_class).items()}
        fields = {field.name: field for field in describe_config(config_class).fields}
        if not presets:
            hints = typing.get_type_hints(config_class)
            required = {name: cls._neutral_value(hints[name]) for name, field in fields.items() if field.default is dataclasses.MISSING}
            presets["none"] = config_class(**{**required, PresetInfo.IDENTITY_FIELD: ComponentID(cls.INSTANCE_NAME)})
        first = next(iter(presets.values()))
        codec = ConfigValueCodec(config_class)
        further: Dict[str, ConfigBase] = {}
        for written in further_configurations:
            values = yaml.safe_load(written)
            if not isinstance(values, dict) or not fields.keys() >= values.keys():
                raise ComponentRecordError(f"'{written}' is no mapping of fields of {config_class.__name__}.")
            try:
                decoded = {name: codec.decode(name, value, written, config_class.__name__) for name, value in values.items()}
            except EnergySystemError as error:
                raise ComponentRecordError(str(error)) from error
            further[written] = replace_config(first, **decoded)
        return further if further and "none" in presets else {**presets, **further}

    @classmethod
    def changes(cls, config: ConfigBase) -> Iterator[Tuple[str, Any]]:
        """Yield every single change of a configuration the probes try, as field name and value.

        For example, a configuration with ``cooling_enabled: bool = False`` yields ``("cooling_enabled", True)``. An
        ``Optional`` or sizable field is changed by the type it wraps.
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
    def sizing_context(cls, config_class: type, energy_carrier: lt.LoadTypes) -> SizingContext:
        """Return a value for every sizing fact, chosen by the fact's type, so that a new fact needs no entry here.

        Args:
            config_class: The configuration to size; a fact it reads from many providers is given as a tuple.
            energy_carrier: The carrier of the heat generator, which some meters refuse.
        """
        names = {**vars(lt), **vars(sys.modules[SizingContext.__module__])}
        hints = typing.get_type_hints(SizingContext, names)
        facts = {field.name: cls._neutral_value(hints[field.name]) for field in dataclasses.fields(SizingContext)}
        facts.update(cls.NEUTRAL_EXCEPTIONS, energy_carrier=energy_carrier)
        for sizable in describe_config(config_class).sizable_fields:
            facts.update({fact: (facts[fact],) for fact, count in sizable.facts_read if count == Cardinality.MANY.name})
        return SizingContext(**facts)

    @classmethod
    def _neutral_value(cls, hint: Any) -> Any:
        """Return False for a yes/no type, the first member of an enumeration, a name for text, else :attr:`NEUTRAL_NUMBER`."""
        option = (typing.get_args(hint) or (hint,))[0]
        if option is bool:
            return False
        if option is str:
            return cls.INSTANCE_NAME
        if isinstance(option, type) and issubclass(option, enum.Enum):
            return next(iter(option))
        return cls.NEUTRAL_NUMBER

    @classmethod
    def _first_that_builds(
        cls, component_class: Type[Component], preset_name: str, config: ConfigBase
    ) -> Tuple[SizingContext, Component]:
        """Build a preset with the first energy carrier the class accepts, and return the sizing facts used and the component."""
        refusals: List[str] = []
        for carrier in lt.LoadTypes:
            context = cls.sizing_context(type(config), carrier)
            try:
                return context, cls._build(component_class, config, context)
            except Exception as error:  # pylint: disable=broad-except  # reported below when no carrier is accepted
                refusals.append(str(error))
        raise ComponentRecordError(
            f"{component_class.__name__} cannot be built from preset '{preset_name}': {refusals[0]} If the class has no preset, "
            f"name values that build it in a line of the record, '{ComponentRecord.FURTHER_CONFIGURATION} `{{<field>: <value>}}`'."
        )

    @staticmethod
    def _build(component_class: Type[Component], config: ConfigBase, context: SizingContext) -> Component:
        """Size a configuration and build the component from it, for one day of one-minute steps."""
        constructor: Callable[..., Component] = component_class
        return constructor(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60),
            config=resolve_config(config, context) if auto_fields(config) else config,
        )

    @classmethod
    def _probe(cls, preset_name: str, changed_field: Optional[str], component: Component, fields: Sequence[str]) -> Probe:
        """Describe a built component by the value it has in each of ``fields`` and by its preset."""
        settings = {name: cls._text(getattr(component.config, name)) for name in fields}
        change = "" if changed_field is None else f" with {changed_field} = {settings[changed_field]}"
        return Probe(component=component, label=f"{cls.PRESET} = {preset_name}{change}", settings={**settings, cls.PRESET: preset_name})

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
    """Writes the ``interface`` block: the ports, fluid loops and dynamic channels the probes of a class declare.

    A cell that is the same in every probe holds the value alone. A cell that differs names the setting that decides:
    ``yes (`cooling_enabled` = True); no (`cooling_enabled` = False)``.
    """

    #: What the block says about its origin, so that a reader knows which ports it cannot show.
    EXPLANATION: ClassVar[str] = (
        "Read from the component as built from each preset, from each configuration this record names under 'Also built with', "
        "and from each of them with one setting changed: a yes/no field turned over, an enumeration field set to another "
        f"member, a whole number set to {ComponentProbes.WHOLE_NUMBERS[0]} to {ComponentProbes.WHOLE_NUMBERS[-1]}, the component placed in a "
        "district. A port that needs anything else is not listed."
    )

    def __init__(self, component_probes: ComponentProbes) -> None:
        """Describe the ports of the probes of one class."""
        self.probes = component_probes.probes
        self.refused = component_probes.refused

    def block(self) -> str:
        """Return the block."""
        refused = "; ".join(f"`{name}` = {', '.join(values)}" for name, values in self.refused.items() if values)
        components = [probe.component for probe in self.probes]
        inputs = [{channel.field_name: channel for channel in component.inputs} for component in components]
        outputs = [{channel.field_name: channel for channel in component.outputs} for component in components]
        loops = [{port_set.loop.name: port_set.loop for port_set in component.port_sets()} for component in components]
        exchanges = [{exchange.carrier.name: exchange for exchange in component.metered_exchanges()} for component in components]
        sources = [self._default_sources(component) for component in components]
        parts = [
            self.EXPLANATION,
            *([f"The class refuses these values as a single change, so what they add is not shown: {refused}."] if refused else []),
            "### Inputs",
            self.table(
                "Input",
                inputs,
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
                outputs,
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
        parts += self._dynamic_channels(components[0])
        return "\n\n".join(parts)

    def table(
        self,
        name_header: str,
        items_by_probe: Sequence[Mapping[str, Any]],
        columns: Mapping[str, Callable[[Any, int], Tuple[Any, ...]]],
    ) -> str:
        """Return a table with one row per name, and a last column with the condition if one is missing from a probe.

        Args:
            name_header: The header of the first column, for example ``"Input"``.
            items_by_probe: What each probe declares, by name, in the order of the probes.
            columns: The other columns: the header, and what reads the values of a cell from an item and the index of
                its probe. A cell with several values shows them separated by commas.
        """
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
        """Return the setting that tells the probes ``holding`` from the others ``among`` which they are.

        For example, ```group_id` = 2, 3, 5, 6`` if every probe with one of these numbers is in ``holding`` and none
        of the others is. If no single setting decides, the probes are listed; if there are no others, the text is
        empty.
        """
        others = [index for index in among if index not in holding]
        if not others:
            return ""
        for setting in self.probes[0].settings:
            values = dict.fromkeys(self.probes[index].settings[setting] for index in holding)
            if values.keys().isdisjoint(self.probes[index].settings[setting] for index in others):
                return f"`{setting}` = {', '.join(sorted(values, key=int) if all(map(str.isdigit, values)) else values)}"
        return " or ".join(self.probes[index].label for index in holding)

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
        """Return one column per field of a declaration after its first, which names the row, leaving out mere metadata."""

        def _reader(name: str) -> Callable[[Any, int], Tuple[Any, ...]]:
            return lambda item, _: (getattr(item, name),)

        names = [field.name for field in dataclasses.fields(declaration)[1:] if field.compare]
        return {name.replace("_", " ").capitalize(): _reader(name) for name in names}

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
    def _default_sources(component: Component) -> Dict[str, str]:
        """Return the default sources of every input that has any, as ``Class.Output`` in alphabetical order."""
        sources: Dict[str, List[str]] = {}
        for connections in component.default_connections.values():
            for connection in connections:
                source = f"`{connection.source_class_name}.{connection.source_output_name}`"
                sources.setdefault(connection.target_input_name, []).append(source)
        return {name: ", ".join(sorted(set(found))) for name, found in sources.items()}

    @staticmethod
    def _dynamic_channels(component: Component) -> List[str]:
        """Return the section on the channels whose ports are created when a system is wired, if the class can have any."""
        if not isinstance(component, DynamicComponent):
            return []
        rows = [
            [
                f"`{channel.key}`",
                f"LoadTypes.{channel.load_type.name}, Units.{channel.unit.name}",
                ", ".join(sorted(f"`{tag.name}`" for tag in channel.tags)),
                channel.dispatch.value,
            ]
            for channel in component.CHANNELS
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
            rows.append(
                [
                    f"`{field.name}`",
                    f"`{DescriptionRenderer.type_of(field)}`" + (f", {InterfaceTables.text(unit)}" if unit is not None else ""),
                    f"`{DescriptionRenderer.value_of(field.default)}`",
                    laws.get(field.name, "no"),
                ]
            )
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

    @classmethod
    def block(cls, component: Component) -> str:
        """Return ``Stateless.``, the table of the state record, or :attr:`NOT_DECLARED`.

        The record is the state of an :class:`~hisim.explicit_state_controller.ExplicitStateController`, or the
        attribute ``state`` of any other component if it is a dataclass or a named tuple.
        """
        if isinstance(component, StatelessComponent):
            return "Stateless."
        if isinstance(component, ExplicitStateController):
            state = component.state_at_step_start
            note = ""
        else:
            state = getattr(component, "state", None)
            note = "\n\nWhat the component keeps beside this record is not listed."
        if not cls._field_names(type(state)):
            return cls.NOT_DECLARED
        rows = [[f"`{name}`", f"`{type_name}`"] for name, type_name in cls.fields(type(state))]
        return f"State record: `{type(state).__name__}`\n\n{Markdown.table(['Field', 'Type'], rows)}{note}"

    @classmethod
    def fields(cls, record_type: type, prefix: str = "") -> Iterator[Tuple[str, str]]:
        """Yield every field with its type; the fields of a nested record follow it as ``outer.inner``."""
        hints = typing.get_type_hints(record_type)
        for name in cls._field_names(record_type):
            yield prefix + name, re.sub(r"\b(?:\w+\.)+", "", inspect.formatannotation(hints[name]))
            if isinstance(hints[name], type):
                yield from cls.fields(hints[name], f"{prefix}{name}.")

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
    #: What every opening marker starts with, and the closing marker.
    OPENING: ClassVar[str] = "<!-- generated: "
    CLOSING: ClassVar[str] = "<!-- end generated -->"
    #: What a line starts with that names a configuration to build beside the presets, as a YAML mapping in backticks.
    FURTHER_CONFIGURATION: ClassVar[str] = "Also built with:"

    @classmethod
    def blocks(cls, component_class: Type[Component], further_configurations: Sequence[str] = ()) -> Dict[str, str]:
        """Generate the three blocks of a component class, by name; the arguments are those of :class:`ComponentProbes`."""
        component_probes = ComponentProbes(component_class, further_configurations)
        component = component_probes.probes[0].component
        return {
            "interface": InterfaceTables(component_probes).block(),
            # A default may be a file of the package; its path must not depend on where the repository lies.
            "configuration": ConfigurationTable.block(type(component.config)).replace(f"{cls.REPOSITORY}/", ""),
            "state": StateTable.block(component),
        }

    @classmethod
    def updated(cls, text: str, component_class: Type[Component]) -> str:
        """Return a record's text with its three blocks generated anew and every other character unchanged.

        Raises:
            ComponentRecordError: If a block's markers are missing, doubled or not closed.
        """
        further_configurations = re.findall(rf"^{cls.FURTHER_CONFIGURATION} `(.*)`$", text, re.MULTILINE)
        for name, block in cls.blocks(component_class, further_configurations).items():
            opening = f"{cls.OPENING}{name} (hisim component-record write) -->"
            before, _, rest = text.partition(opening)
            old_block, closing, after = rest.partition(cls.CLOSING)
            if text.count(opening) != 1 or not closing or cls.OPENING in old_block:
                raise ComponentRecordError(f"the block '{name}' needs exactly one '{opening}', closed by '{cls.CLOSING}'.")
            text = f"{before}{opening}\n\n{block}\n\n{closing}{after}"
        return text

    @classmethod
    def skeleton(cls, component_class: Type[Component]) -> str:
        """Return the skeleton of the template with the class's name, path and component key filled in."""
        name = component_class.__name__
        key = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "-", name).lower()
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
        return Path(inspect.getfile(component_class)).resolve().parent / f"RECORD_{component_class.__name__}.md"

    @classmethod
    def write(cls, component_class: Type[Component], path: Path) -> None:
        """Generate the blocks of the record at ``path``, which is created from the template if it does not exist."""
        text = path.read_text(encoding="utf-8") if path.exists() else cls.skeleton(component_class)
        path.write_text(cls.updated(text, component_class), encoding="utf-8", newline="\n")

    @staticmethod
    def class_path_in(text: str) -> str:
        """Return the class path a record names in its header, ``Class: `<path>```."""
        match = re.search(r"^Class: `([^`]+)`", text, re.MULTILINE)
        if match is None:
            raise ComponentRecordError("its header has no line 'Class: `<dotted class path>`'.")
        return match.group(1)

    @classmethod
    def difference(cls, text: str, component_class: Type[Component]) -> str:
        """Return how a record's text differs from what the class gives, as a unified diff; empty if it is current."""
        new_lines = cls.updated(text, component_class).splitlines()
        return "\n".join(difflib.unified_diff(text.splitlines(), new_lines, "committed", "generated", lineterm=""))
