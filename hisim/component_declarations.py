"""Single-source introspection of a HiSim component class: ports, default sources, channels and state.

Every tool that needs the public contract of a component class — the component-record generator
(:mod:`hisim.component_record`) and future reimplementation harnesses — asks :func:`declaration_of`
rather than walking ``Component.__init__`` or ``ComponentInput`` internals on its own.

The declaration is built from resolved probe instances of the component's presets (so runtime
``add_input``, ``add_output``, ``add_default_connections`` and helper calls such as
``PartLoadCommand`` are observed faithfully), enriched with AST-guided boolean-flag toggles and a
static fallback for non-boolean guards inside ``__init__`` so configuration-dependent ports (such as
a heat pump's domestic-hot-water ports) appear with their condition. All outputs are frozen and
deterministically ordered.
"""

from __future__ import annotations

import ast
import dataclasses
import enum
import inspect
import textwrap
import typing
from types import MappingProxyType
from typing import Any, ClassVar, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Type

from hisim.component import Component, ComponentInput, ComponentKinds, ComponentOutput, StatelessComponent
from hisim.config import (
    Cardinality,
    ComponentID,
    ConfigBase,
    SizingContext,
    SizingLaw,
    canonical_preset,
    presets_of,
    replace_config,
    resolve_config,
    sizable_fields,
)
from hisim.config.sizing import SizedFieldMetadata, auto_fields
from hisim.contracts.energy_ports import ComponentKind, EnergyPort, FluidLoopChannel
from hisim.dynamic_component import DynamicComponent
from hisim.energy_system.schema_classes import ComponentClassScan, recorded_class_path
from hisim.explicit_state_controller import ExplicitStateController
from hisim.loadtypes import DesignSupplyClass, HeatDistributionSystemType, InstallationLocation, LoadTypes, Units
from hisim.simulationparameters import SimulationParameters


class ComponentDeclarationError(ValueError):
    """Raised when a component class cannot be probed to extract its port and state declarations."""


@enum.unique
class StateKind(str, enum.Enum):
    """How a component class declares its per-timestep state."""

    STATELESS = "stateless"
    DECLARED = "declared"
    UNDECLARED = "undeclared"


@dataclasses.dataclass(frozen=True)
class InputDeclaration:
    """One input port of a component class, aggregated across its probed configurations."""

    field_name: str
    load_types: Tuple[LoadTypes, ...]
    units: Tuple[Units, ...]
    mandatory_values: Tuple[bool, ...]
    default_sources: Tuple[str, ...] = ()
    energy_ports: Tuple[str, ...] = ()
    fluid_loops: Tuple[str, ...] = ()
    condition: Optional[str] = None


@dataclasses.dataclass(frozen=True)
class OutputDeclaration:
    """One output port of a component class, aggregated across its probed configurations."""

    field_name: str
    load_types: Tuple[LoadTypes, ...]
    units: Tuple[Units, ...]
    energy_ports: Tuple[str, ...] = ()
    fluid_loops: Tuple[str, ...] = ()
    condition: Optional[str] = None


@dataclasses.dataclass(frozen=True)
class DynamicChannelDeclaration:
    """One declarative dynamic channel exposed by a :class:`~hisim.dynamic_component.DynamicComponent`."""

    key: str
    load_type: LoadTypes
    unit: Units
    tags: Tuple[str, ...]
    dispatch: str


@dataclasses.dataclass(frozen=True)
class StateFieldDeclaration:
    """One field of a component's declared state record (``NamedTuple`` or ``dataclass``)."""

    name: str
    type_name: str
    unit: str


@dataclasses.dataclass(frozen=True)
class StateDeclaration:
    """Summary of a component class's state declaration."""

    kind: StateKind
    record_name: Optional[str] = None
    fields: Tuple[StateFieldDeclaration, ...] = ()


@dataclasses.dataclass(frozen=True)
class ComponentDeclaration:
    """Complete deterministic declaration of one component class's interface and state."""

    class_path: str
    class_name: str
    kind: Optional[ComponentKind]
    config_class: Optional[type]
    inputs: Tuple[InputDeclaration, ...]
    outputs: Tuple[OutputDeclaration, ...]
    is_dynamic: bool
    dynamic_channels: Tuple[DynamicChannelDeclaration, ...]
    state: StateDeclaration


class ProbeDefaults:
    """Neutral sizing facts and simulation parameters used to instantiate a component for introspection."""

    PROBE_NAME: ClassVar[str] = "probe"
    PROBE_YEAR: ClassVar[int] = 2021
    PROBE_STEP_SECONDS: ClassVar[int] = 60

    #: Neutral concrete values for every fact on :class:`~hisim.config.SizingContext`.
    SCALAR_FACTS: ClassVar[Mapping[str, Any]] = MappingProxyType(
        {
            "heating_load_in_watt": 10000.0,
            "heating_reference_temperature_in_celsius": -12.0,
            "number_of_apartments": 1.0,
            "conditioned_floor_area_in_m2": 150.0,
            "water_mass_flow_rate_in_kg_per_second": 0.25,
            "emitter_design_load_in_watt": 10000.0,
            "heat_distribution_system_type": HeatDistributionSystemType.RADIATOR,
            "emitter_design_supply_temperature_in_celsius": 55.0,
            "emitter_design_return_temperature_in_celsius": 45.0,
            "heat_distribution_cooling_enabled": False,
            "number_of_residents": 3.0,
            "household_electricity_consumption_in_kwh_per_year": 3500.0,
            "maximal_thermal_power_in_watt": 10000.0,
            "minimal_thermal_power_in_watt": 2000.0,
            "set_heating_temperature_in_celsius": 20.0,
            "roof_area_in_m2": 60.0,
            "pv_peak_power_in_watt": 10000.0,
            "storage_heat_capacity_in_joule_per_kelvin": 836800.0,
            "minimum_running_time_in_seconds": 600.0,
            "minimum_idle_time_in_seconds": 600.0,
            "generator_design_supply_class": DesignSupplyClass.LOW_TEMPERATURE,
            "technical_room_location": InstallationLocation.UNHEATED_SPACE,
            "energy_carrier": LoadTypes.GAS,
            "heating_value_of_fuel_in_kwh_per_liter": 10.0,
            "fuel_density_in_kg_per_m3": 0.72,
            "simulation_year": PROBE_YEAR,
        }
    )

    #: Unit suffix lookup for state field names spelled ``<quantity>_in_<unit>``.
    UNIT_SUFFIXES: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "watt": "W",
            "kilowatt": "kW",
            "kw": "kW",
            "watt_hour": "Wh",
            "wh": "Wh",
            "kilowatt_hour": "kWh",
            "kwh": "kWh",
            "joule": "J",
            "kilojoule": "kJ",
            "joule_per_kelvin": "J/K",
            "celsius": "°C",
            "kelvin": "K",
            "second": "s",
            "seconds": "s",
            "s": "s",
            "minute": "min",
            "minutes": "min",
            "hour": "h",
            "hours": "h",
            "year": "yr",
            "years": "yr",
            "kg": "kg",
            "kilogram": "kg",
            "kg_per_second": "kg/s",
            "kg_per_sec": "kg/s",
            "kg_per_s": "kg/s",
            "liter": "L",
            "l": "L",
            "m2": "m²",
            "m3": "m³",
            "percent": "%",
            "pascal": "Pa",
            "watt_per_kelvin": "W/K",
            "watt_per_m2": "W/m²",
            "degree": "°",
            "degrees": "°",
        }
    )

    @classmethod
    def simulation_parameters(cls) -> SimulationParameters:
        """Return the smallest reference-step simulation parameters for probing a component."""
        return SimulationParameters.one_day_only(year=cls.PROBE_YEAR, seconds_per_timestep=cls.PROBE_STEP_SECONDS)

    @classmethod
    def sizing_context_for(cls, config: ConfigBase) -> SizingContext:
        """Build a neutral :class:`SizingContext` matching every law's cardinality on ``config``."""
        many_facts: Set[str] = set()
        for field_name, declared_law in sizable_fields(type(config)).items():
            current = getattr(config, field_name)
            effective_law = current if isinstance(current, SizingLaw) else declared_law
            for fact, cardinality in effective_law.facts_read():
                if cardinality is Cardinality.MANY:
                    many_facts.add(fact)
        facts: Dict[str, Any] = dict(cls.SCALAR_FACTS)
        for fact in many_facts:
            if fact in facts and facts[fact] is not None:
                facts[fact] = (facts[fact],)
        return SizingContext(**facts)


def format_energy_port(port: EnergyPort) -> str:
    """Format an :class:`EnergyPort` deterministically as ``ROLE, CARRIER[, modifiers...]``."""
    parts = [port.role.name, port.carrier.name]
    if port.environment is not None:
        parts.append(f"environment={port.environment.name}")
    if port.negated:
        parts.append("negated")
    if port.cooling_only:
        parts.append("cooling_only")
    if port.cooling_share_output is not None:
        parts.append(f"cooling_share_output={port.cooling_share_output}")
    return ", ".join(parts)


def format_fluid_loop(channel: FluidLoopChannel) -> str:
    """Format a :class:`FluidLoopChannel` deterministically as ``fluid loop <name> (<quantity>, <carrier>)``."""
    return f"fluid loop {channel.loop.name} ({channel.quantity.name}, {channel.loop.carrier.name})"


def _annotation_name(annotation: Any) -> str:
    """Render a type annotation cleanly without ``typing.`` prefixes."""
    if isinstance(annotation, str):
        return annotation
    if getattr(annotation, "__args__", None) is not None:
        return str(annotation).replace("typing.", "")
    return getattr(annotation, "__name__", None) or str(annotation)


def _unit_from_field_name(name: str, declared_unit: Any = None) -> str:
    """Infer a readable unit string from explicit unit metadata or a ``_in_<unit>`` suffix."""
    if isinstance(declared_unit, Units):
        return f"Units.{declared_unit.name}"
    if declared_unit is not None:
        return str(declared_unit)
    if "_in_" not in name:
        return "-"
    suffix = name.rsplit("_in_", 1)[1]
    return ProbeDefaults.UNIT_SUFFIXES.get(suffix, suffix.replace("_", " "))


def _unique_ordered(values: Iterable[Any]) -> Tuple[Any, ...]:
    """Return unique items preserving their first-seen order."""
    seen: List[Any] = []
    for item in values:
        if item not in seen:
            seen.append(item)
    return tuple(seen)


def _default_sources_by_input(instance: Component) -> Dict[str, List[str]]:
    """Map each input field name on ``instance`` to its declared default ``Class.Output`` sources."""
    sources: Dict[str, Set[str]] = {}
    for connections in instance.default_connections.values():
        for connection in connections:
            sources.setdefault(connection.target_input_name, set()).add(
                f"{connection.source_class_name}.{connection.source_output_name}"
            )
    return {field_name: sorted(items) for field_name, items in sources.items()}


def _instantiate_component(
    component_class: Type[Component],
    config: ConfigBase,
    simulation_parameters: SimulationParameters,
) -> Component:
    """Instantiate ``component_class`` with ``simulation_parameters`` and ``config``."""
    resolved = resolve_config(config, ProbeDefaults.sizing_context_for(config)) if auto_fields(config) else config
    parameters = inspect.signature(component_class.__init__).parameters
    kwargs: Dict[str, Any] = {}
    if "my_simulation_parameters" in parameters:
        kwargs["my_simulation_parameters"] = simulation_parameters
    if "config" in parameters:
        kwargs["config"] = resolved
    elif "my_config" in parameters:
        kwargs["my_config"] = resolved
    if "name" in parameters and "name" not in kwargs:
        kwargs["name"] = resolved.component_id.key
    return component_class(**kwargs)


def _preset_configs(config_class: type) -> List[Tuple[str, ConfigBase]]:
    """Build every preset of ``config_class`` (canonical first), or its default constructor if it has none."""
    presets = presets_of(config_class)
    if presets:
        canonical = canonical_preset(config_class)
        ordered_names = list(presets.keys())
        if canonical is not None and canonical.name in ordered_names:
            ordered_names.remove(canonical.name)
            ordered_names.insert(0, canonical.name)
        return [(name, presets[name].build(ProbeDefaults.PROBE_NAME)) for name in ordered_names]
    try:
        return [("default", config_class(component_id=ComponentID(name=ProbeDefaults.PROBE_NAME)))]
    except Exception as error:
        raise ComponentDeclarationError(
            f"{config_class.__name__} declares no presets and cannot be constructed with defaults alone: {error}"
        ) from error


def _is_port_call(node: ast.AST) -> bool:
    """Return True when ``node`` calls ``add_input``, ``add_output``, ``PartLoadCommand`` or a port helper."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr in ("add_input", "add_output")
    if isinstance(func, ast.Name):
        return func.id == "PartLoadCommand"
    return False


def _subtree_creates_ports(statements: Sequence[ast.stmt]) -> bool:
    """Return True when any statement inside ``statements`` creates a component port."""
    for statement in statements:
        for child in ast.walk(statement):
            if _is_port_call(child):
                return True
    return False


def _config_flags_in_test(test: ast.AST, bool_fields: Set[str]) -> List[str]:
    """Return boolean config field names referenced in an ``if`` test expression."""
    found: List[str] = []
    for node in ast.walk(test):
        if isinstance(node, ast.Attribute) and node.attr in bool_fields:
            owner = node.value
            is_self_or_config = isinstance(owner, ast.Name) and owner.id in ("self", "config", "my_config")
            is_config_attr = isinstance(owner, ast.Attribute) and owner.attr in ("config", "my_config")
            if (is_self_or_config or is_config_attr) and node.attr not in found:
                found.append(node.attr)
    return found


def _boolean_config_fields(config_class: type, sample_config: ConfigBase) -> Tuple[str, ...]:
    """Return boolean config field names of ``config_class`` in declaration order."""
    names: List[str] = []
    for field in dataclasses.fields(config_class):
        annotation = _annotation_name(field.type)
        value = getattr(sample_config, field.name, None)
        if annotation == "bool" or isinstance(value, bool):
            names.append(field.name)
    return tuple(names)


def _init_ast(component_class: Type[Component]) -> Optional[ast.FunctionDef]:
    """Parse ``component_class.__init__`` into an AST node, or return ``None`` if source is unavailable."""
    try:
        source = textwrap.dedent(inspect.getsource(component_class.__init__))
        tree = ast.parse(source)
    except (OSError, TypeError, SyntaxError):
        return None
    for statement in tree.body:
        if isinstance(statement, ast.FunctionDef) and statement.name == "__init__":
            return statement
    return None


def _guarded_boolean_flags(component_class: Type[Component], config_class: type, sample_config: ConfigBase) -> Tuple[str, ...]:
    """Return boolean config fields that guard port creation inside ``__init__``, in field order."""
    init_node = _init_ast(component_class)
    if init_node is None:
        return ()
    bool_fields = _boolean_config_fields(config_class, sample_config)
    bool_set = set(bool_fields)
    referenced: Set[str] = set()
    for node in ast.walk(init_node):
        if isinstance(node, ast.If) and (_subtree_creates_ports(node.body) or _subtree_creates_ports(node.orelse)):
            referenced.update(_config_flags_in_test(node.test, bool_set))
    return tuple(name for name in bool_fields if name in referenced)


def _resolve_ast_string(expr: Optional[ast.AST], component_class: Type[Component]) -> Optional[str]:
    """Resolve a literal string or ``self.<ATTR>`` class constant to its string value."""
    if expr is None:
        return None
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id == "self":
        value = getattr(component_class, expr.attr, None)
        if isinstance(value, str):
            return value
    return None


def _resolve_ast_enum(expr: Optional[ast.AST], enum_cls: Type[enum.Enum]) -> Optional[Any]:
    """Resolve ``LoadTypes.X`` / ``lt.LoadTypes.X`` (or ``Units.X``) to the enum member."""
    if isinstance(expr, ast.Attribute):
        return getattr(enum_cls, expr.attr, None)
    return None


def _call_arg(call: ast.Call, position: int, keyword_name: str) -> Optional[ast.AST]:
    """Return the AST argument matching ``keyword_name`` or positional ``position``."""
    for keyword in call.keywords:
        if keyword.arg == keyword_name:
            return keyword.value
    if position < len(call.args):
        return call.args[position]
    return None


def _ast_guarded_ports(
    component_class: Type[Component],
    seen_inputs: Set[str],
    seen_outputs: Set[str],
) -> Tuple[List[InputDeclaration], List[OutputDeclaration]]:
    """Fallback static scan for ``add_input`` / ``add_output`` calls guarded by non-boolean ``if`` tests."""
    init_node = _init_ast(component_class)
    if init_node is None:
        return [], []
    extra_inputs: List[InputDeclaration] = []
    extra_outputs: List[OutputDeclaration] = []
    found_inputs: Set[str] = set(seen_inputs)
    found_outputs: Set[str] = set(seen_outputs)

    def walk_statements(statements: Sequence[ast.stmt], conditions: Tuple[str, ...]) -> None:
        for statement in statements:
            if isinstance(statement, ast.If):
                condition_text = ast.unparse(statement.test)
                walk_statements(statement.body, (*conditions, condition_text))
                if statement.orelse:
                    walk_statements(statement.orelse, (*conditions, f"not ({condition_text})"))
                continue
            if not conditions:
                continue
            for node in ast.walk(statement):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr == "add_input":
                    field_name = _resolve_ast_string(_call_arg(node, 1, "field_name"), component_class)
                    load_type = _resolve_ast_enum(_call_arg(node, 2, "load_type"), LoadTypes)
                    unit = _resolve_ast_enum(_call_arg(node, 3, "unit"), Units)
                    mandatory_expr = _call_arg(node, 4, "mandatory")
                    mandatory = (
                        bool(mandatory_expr.value)
                        if isinstance(mandatory_expr, ast.Constant) and isinstance(mandatory_expr.value, bool)
                        else False
                    )
                    if field_name and load_type is not None and unit is not None and field_name not in found_inputs:
                        found_inputs.add(field_name)
                        extra_inputs.append(
                            InputDeclaration(
                                field_name=field_name,
                                load_types=(load_type,),
                                units=(unit,),
                                mandatory_values=(mandatory,),
                                condition=" and ".join(conditions),
                            )
                        )
                elif node.func.attr == "add_output":
                    field_name = _resolve_ast_string(_call_arg(node, 1, "field_name"), component_class)
                    load_type = _resolve_ast_enum(_call_arg(node, 2, "load_type"), LoadTypes)
                    unit = _resolve_ast_enum(_call_arg(node, 3, "unit"), Units)
                    if field_name and load_type is not None and unit is not None and field_name not in found_outputs:
                        found_outputs.add(field_name)
                        extra_outputs.append(
                            OutputDeclaration(
                                field_name=field_name,
                                load_types=(load_type,),
                                units=(unit,),
                                condition=" and ".join(conditions),
                            )
                        )

    walk_statements(init_node.body, ())
    return extra_inputs, extra_outputs


def _is_namedtuple_type(candidate: Any) -> bool:
    """Return True when ``candidate`` is a ``NamedTuple`` class."""
    return isinstance(candidate, type) and issubclass(candidate, tuple) and hasattr(candidate, "_fields")


def _state_fields_of_record(record_type: type) -> Tuple[StateFieldDeclaration, ...]:
    """Extract declared fields, type names and units from a ``dataclass`` or ``NamedTuple`` state type."""
    if dataclasses.is_dataclass(record_type):
        return tuple(
            StateFieldDeclaration(
                name=field.name,
                type_name=_annotation_name(field.type),
                unit=_unit_from_field_name(field.name, field.metadata.get(SizedFieldMetadata.UNIT)),
            )
            for field in dataclasses.fields(record_type)
        )
    if _is_namedtuple_type(record_type):
        try:
            hints = typing.get_type_hints(record_type)
        except Exception:
            hints = getattr(record_type, "__annotations__", {})
        fields_tuple: Tuple[str, ...] = getattr(record_type, "_fields")
        return tuple(
            StateFieldDeclaration(
                name=name,
                type_name=_annotation_name(hints.get(name, "Any")),
                unit=_unit_from_field_name(name),
            )
            for name in fields_tuple
        )
    return ()


def _explicit_state_type(component_class: Type[Component]) -> Optional[type]:
    """Find a class-level declared state record (``ExplicitStateController[S]`` or ``STATE_RECORD``)."""
    declared = getattr(component_class, "STATE_RECORD", None)
    if isinstance(declared, type) and (dataclasses.is_dataclass(declared) or _is_namedtuple_type(declared)):
        return declared
    if issubclass(component_class, ExplicitStateController):
        for cls in component_class.__mro__:
            for orig_base in getattr(cls, "__orig_bases__", ()):
                if typing.get_origin(orig_base) is ExplicitStateController:
                    args = typing.get_args(orig_base)
                    if args and isinstance(args[0], type):
                        return args[0]
        try:
            return_hint = typing.get_type_hints(component_class.initial_state).get("return")
        except Exception:
            return_hint = None
        if isinstance(return_hint, type) and (dataclasses.is_dataclass(return_hint) or _is_namedtuple_type(return_hint)):
            return return_hint
    return None


def _extract_state(component_class: Type[Component], probe_instance: Component) -> StateDeclaration:
    """Determine the component class's state declaration: stateless, declared record, or undeclared."""
    if issubclass(component_class, StatelessComponent):
        return StateDeclaration(kind=StateKind.STATELESS)
    record_type = _explicit_state_type(component_class)
    if record_type is None:
        runtime_state = getattr(probe_instance, "state", None)
        if runtime_state is not None and not isinstance(runtime_state, type):
            candidate_type = type(runtime_state)
            if dataclasses.is_dataclass(candidate_type) or _is_namedtuple_type(candidate_type):
                record_type = candidate_type
    if record_type is not None:
        return StateDeclaration(
            kind=StateKind.DECLARED,
            record_name=record_type.__name__,
            fields=_state_fields_of_record(record_type),
        )
    return StateDeclaration(kind=StateKind.UNDECLARED)


def _extract_dynamic_channels(component_class: Type[Component]) -> Tuple[DynamicChannelDeclaration, ...]:
    """Return the declarative channels of a :class:`DynamicComponent`, or empty for static components."""
    if not issubclass(component_class, DynamicComponent):
        return ()
    return tuple(
        DynamicChannelDeclaration(
            key=channel.key,
            load_type=channel.load_type,
            unit=channel.unit,
            tags=tuple(sorted(tag.name for tag in channel.tags)),
            dispatch=channel.dispatch.value,
        )
        for channel in component_class.CHANNELS
    )


def _merge_inputs(
    probes: Sequence[Tuple[str, Component]],
    condition_by_field: Mapping[str, str],
) -> Tuple[InputDeclaration, ...]:
    """Merge ``ComponentInput`` observations across probed instances in deterministic order."""
    order: List[str] = []
    seen_in: Dict[str, List[str]] = {}
    by_name: Dict[str, List[ComponentInput]] = {}
    sources_by_name: Dict[str, Set[str]] = {}
    for label, instance in probes:
        default_sources = _default_sources_by_input(instance)
        for channel in instance.inputs:
            if channel.field_name not in by_name:
                order.append(channel.field_name)
                by_name[channel.field_name] = []
                seen_in[channel.field_name] = []
                sources_by_name[channel.field_name] = set()
            by_name[channel.field_name].append(channel)
            seen_in[channel.field_name].append(label)
            sources_by_name[channel.field_name].update(default_sources.get(channel.field_name, ()))

    all_labels = [label for label, _ in probes]
    declarations: List[InputDeclaration] = []
    for name in order:
        channels = by_name[name]
        condition = condition_by_field.get(name)
        if condition is None and len(seen_in[name]) < len(all_labels):
            condition = "preset: " + ", ".join(seen_in[name])
        declarations.append(
            InputDeclaration(
                field_name=name,
                load_types=_unique_ordered(channel.loadtype for channel in channels),
                units=_unique_ordered(channel.unit for channel in channels),
                mandatory_values=_unique_ordered(channel.is_mandatory for channel in channels),
                default_sources=tuple(sorted(sources_by_name[name])),
                energy_ports=_unique_ordered(
                    format_energy_port(channel.energy_port) for channel in channels if channel.energy_port is not None
                ),
                fluid_loops=_unique_ordered(
                    format_fluid_loop(channel.fluid_loop) for channel in channels if channel.fluid_loop is not None
                ),
                condition=condition,
            )
        )
    return tuple(declarations)


def _merge_outputs(
    probes: Sequence[Tuple[str, Component]],
    condition_by_field: Mapping[str, str],
) -> Tuple[OutputDeclaration, ...]:
    """Merge ``ComponentOutput`` observations across probed instances in deterministic order."""
    order: List[str] = []
    seen_in: Dict[str, List[str]] = {}
    by_name: Dict[str, List[ComponentOutput]] = {}
    for label, instance in probes:
        for channel in instance.outputs:
            if channel.field_name not in by_name:
                order.append(channel.field_name)
                by_name[channel.field_name] = []
                seen_in[channel.field_name] = []
            by_name[channel.field_name].append(channel)
            seen_in[channel.field_name].append(label)

    all_labels = [label for label, _ in probes]
    declarations: List[OutputDeclaration] = []
    for name in order:
        channels = by_name[name]
        condition = condition_by_field.get(name)
        if condition is None and len(seen_in[name]) < len(all_labels):
            condition = "preset: " + ", ".join(seen_in[name])
        declarations.append(
            OutputDeclaration(
                field_name=name,
                load_types=_unique_ordered(channel.load_type for channel in channels),
                units=_unique_ordered(channel.unit for channel in channels),
                energy_ports=_unique_ordered(
                    format_energy_port(channel.energy_port) for channel in channels if channel.energy_port is not None
                ),
                fluid_loops=_unique_ordered(
                    format_fluid_loop(channel.fluid_loop) for channel in channels if channel.fluid_loop is not None
                ),
                condition=condition,
            )
        )
    return tuple(declarations)


def declaration_of(
    component_class: Type[Component],
    config: Optional[ConfigBase] = None,
    simulation_parameters: Optional[SimulationParameters] = None,
) -> ComponentDeclaration:
    """Extract the deterministic port, channel and state declaration of ``component_class``.

    When ``config`` is provided, only that concrete instance is inspected (useful for callers
    checking a single realized configuration). When ``config`` is omitted, every preset of the
    component's configuration class is probed against neutral sizing facts, boolean flags guarding
    port creation inside ``__init__`` are toggled to capture conditional ports with full runtime
    metadata, and any remaining non-boolean guarded ``add_input`` / ``add_output`` calls are
    discovered statically from the AST.

    Args:
        component_class: A concrete :class:`~hisim.component.Component` subclass.
        config: Optional concrete configuration to inspect alone.
        simulation_parameters: Optional simulation parameters; defaults to one 60 s day in 2021.

    Returns:
        The frozen :class:`ComponentDeclaration`.

    Raises:
        TypeError: If ``component_class`` is not a :class:`~hisim.component.Component` subclass.
        ComponentDeclarationError: If the component has no config dataclass or cannot be instantiated.
    """
    if not (isinstance(component_class, type) and issubclass(component_class, Component)):
        raise TypeError(f"Expected a Component subclass, got {component_class!r}.")
    params = simulation_parameters or ProbeDefaults.simulation_parameters()
    config_class = ComponentClassScan.config_class_of(component_class)

    if config is not None:
        instance = _instantiate_component(component_class, config, params)
        inputs = _merge_inputs([("instance", instance)], {})
        outputs = _merge_outputs([("instance", instance)], {})
        return ComponentDeclaration(
            class_path=recorded_class_path(component_class),
            class_name=component_class.__name__,
            kind=ComponentKinds.optional_kind_of(component_class),
            config_class=config_class or type(config),
            inputs=inputs,
            outputs=outputs,
            is_dynamic=issubclass(component_class, DynamicComponent),
            dynamic_channels=_extract_dynamic_channels(component_class),
            state=_extract_state(component_class, instance),
        )

    if config_class is None:
        raise ComponentDeclarationError(
            f"{component_class.__module__}.{component_class.__name__} does not annotate its constructor's "
            "'config' parameter with a configuration dataclass."
        )

    preset_entries = _preset_configs(config_class)
    base_probes: List[Tuple[str, Component]] = []
    for preset_name, preset_config in preset_entries:
        try:
            base_probes.append((preset_name, _instantiate_component(component_class, preset_config, params)))
        except Exception as error:
            raise ComponentDeclarationError(
                f"Cannot instantiate {component_class.__name__} with preset '{preset_name}': {error}"
            ) from error

    primary_config = preset_entries[0][1]
    primary_instance = base_probes[0][1]
    input_conditions: Dict[str, str] = {}
    output_conditions: Dict[str, str] = {}

    primary_input_names = {channel.field_name for channel in primary_instance.inputs}
    primary_output_names = {channel.field_name for channel in primary_instance.outputs}
    base_input_names = {channel.field_name for _, inst in base_probes for channel in inst.inputs}
    base_output_names = {channel.field_name for _, inst in base_probes for channel in inst.outputs}
    toggle_inputs: List[InputDeclaration] = []
    toggle_outputs: List[OutputDeclaration] = []
    seen_toggle_inputs: Set[str] = set()
    seen_toggle_outputs: Set[str] = set()

    for flag in _guarded_boolean_flags(component_class, config_class, primary_config):
        preset_values = {getattr(cfg, flag, None) for _, cfg in preset_entries}
        if len(preset_values) > 1:
            continue
        base_value = getattr(primary_config, flag)
        if not isinstance(base_value, bool):
            continue
        toggled_value = not base_value
        try:
            toggled_config = replace_config(primary_config, **{flag: toggled_value})
            toggled_instance = _instantiate_component(component_class, toggled_config, params)
        except Exception:
            continue
        toggled_input_names = {channel.field_name for channel in toggled_instance.inputs}
        toggled_output_names = {channel.field_name for channel in toggled_instance.outputs}
        for removed_in in primary_input_names - toggled_input_names:
            input_conditions.setdefault(removed_in, f"{flag}={base_value}")
        for removed_out in primary_output_names - toggled_output_names:
            output_conditions.setdefault(removed_out, f"{flag}={base_value}")
        toggled_sources = _default_sources_by_input(toggled_instance)
        for channel in toggled_instance.inputs:
            if channel.field_name not in base_input_names and channel.field_name not in seen_toggle_inputs:
                seen_toggle_inputs.add(channel.field_name)
                toggle_inputs.append(
                    InputDeclaration(
                        field_name=channel.field_name,
                        load_types=(channel.loadtype,),
                        units=(channel.unit,),
                        mandatory_values=(channel.is_mandatory,),
                        default_sources=tuple(toggled_sources.get(channel.field_name, ())),
                        energy_ports=(format_energy_port(channel.energy_port),) if channel.energy_port is not None else (),
                        fluid_loops=(format_fluid_loop(channel.fluid_loop),) if channel.fluid_loop is not None else (),
                        condition=f"{flag}={toggled_value}",
                    )
                )
        for out_channel in toggled_instance.outputs:
            if out_channel.field_name not in base_output_names and out_channel.field_name not in seen_toggle_outputs:
                seen_toggle_outputs.add(out_channel.field_name)
                toggle_outputs.append(
                    OutputDeclaration(
                        field_name=out_channel.field_name,
                        load_types=(out_channel.load_type,),
                        units=(out_channel.unit,),
                        energy_ports=(format_energy_port(out_channel.energy_port),) if out_channel.energy_port is not None else (),
                        fluid_loops=(format_fluid_loop(out_channel.fluid_loop),) if out_channel.fluid_loop is not None else (),
                        condition=f"{flag}={toggled_value}",
                    )
                )

    merged_inputs = list(_merge_inputs(base_probes, input_conditions)) + toggle_inputs
    merged_outputs = list(_merge_outputs(base_probes, output_conditions)) + toggle_outputs
    ast_inputs, ast_outputs = _ast_guarded_ports(
        component_class,
        seen_inputs={item.field_name for item in merged_inputs},
        seen_outputs={item.field_name for item in merged_outputs},
    )
    merged_inputs.extend(ast_inputs)
    merged_outputs.extend(ast_outputs)

    return ComponentDeclaration(
        class_path=recorded_class_path(component_class),
        class_name=component_class.__name__,
        kind=ComponentKinds.optional_kind_of(component_class),
        config_class=config_class,
        inputs=tuple(merged_inputs),
        outputs=tuple(merged_outputs),
        is_dynamic=issubclass(component_class, DynamicComponent),
        dynamic_channels=_extract_dynamic_channels(component_class),
        state=_extract_state(component_class, primary_instance),
    )
