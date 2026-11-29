"""The constructed system: what planning an energy-system file's wires starts from, as JSON, and a stand-in plan from it.

A run without Python plans the wires of an energy-system file itself (``roadmap/rust_ideas/renovisor_rust_engine_spec.md``
§4.8, bead 4fhq.49): every input item of the file becomes field-level wires, a bare item through the target's declared
default connections or default feeds, an explicit wire as written, a feed through the aggregator's channels, which
creates the aggregator's ports (``hisim/energy_system/wiring.py``, ``WiringPlanner``, and
``hisim/energy_system/feed_resolution.py``). The planner reads the constructed components by duck typing; until the
components' port declarations are Rust's (bead 4fhq.33), what it reads is handed over as JSON, the *constructed
system* (:func:`constructed_system_of`): the file's ``name`` and ``setup_kind`` (the kind's value), the step length,
and every component in file order with

- ``name`` (the file's), ``runtime_name`` (``component_name``), ``class_name``, ``full_class_name`` and ``kind`` (the
  kind base class's name);
- ``inputs`` and ``outputs`` as constructed, before any feed grows a port: ``field_name``, ``load_type`` and ``unit``
  (the enum members' names) and ``unit_value`` (the unit's symbol, as a message writes it), for an input ``mandatory``
  and ``allow_unconnected_mandatory``, and for an output ``source_component_class`` (the class a dynamic output stands
  for, or null);
- ``default_connections``: the static default connections by source class, each ``source_output`` and
  ``target_input``, in declaration order;
- ``default_feeds``: per participant of the system (by its file name), the default feeds the component declares from
  it (``DynamicConnectionResolver.default_feeds_of``), each ``source_class_name``, ``source_output``, ``tags`` and
  ``weight``; only participants with at least one;
- ``aggregator``: whether it accepts feeds (``DynamicConnectionResolver.is_aggregator``), and then its ``channels``
  (``key``, ``tags``, ``load_type``, ``unit``, ``unit_value``, ``dispatch``, ``dispatch_tags``), the control signals it
  already publishes (``published_signals``: ``name``, ``tags``, ``weight``, from ``my_component_outputs``), and the
  ``carrier_check`` its resolution hook adds (:func:`carrier_check_of`), or null;
- ``items``: the file's input items of the entry, each its ``item_kind`` and fields as the model holds them.

A tag is written ``"ComponentType.<NAME>"`` or ``"InandOutputType.<NAME>"``; an item's tags stay as the file writes
them. The *plan* (:func:`plan_from_constructed_system`) is the planned wires (``source_name``,
``source_runtime_name``, ``source_output``, ``target_name``, ``target_runtime_name``, ``target_input``, ``origin``) in
the order ``WiringPlanner.plan`` gives them, ``written_wire_count``, ``created_ports`` per aggregator, and the
``wired_system`` they make (``tests/rust_references/wired_system.py``), which the loop plan is computed from.

:func:`plan_from_constructed_system` is the stand-in: it runs the real ``WiringPlanner`` over proxy components rebuilt
from the JSON alone, so the harness (``tests/test_rust_wiring_plan.py``) shows the JSON holds everything the planner
reads: the stand-in's plan equals the real planner's on every golden setup. The proxies grow ports as
``DynamicComponent.resolve_dynamic_connections`` does, after the carrier check the gas and fuel meters add to it.

The *findings* (:func:`findings_from_constructed_system`, bead 4fhq.50) are what the wiring rules of the setup rules
(``hisim/setup_rules/wiring.py``, every ``WiringRule``) find in the planned system: the registry's findings of the
``BUILD`` stage restricted to those rules (:func:`wiring_findings_of`), as ``StageFindings.to_dict`` gives them
without the file of a fault, and ``violation``, the message of the error they raise, or null. The stand-in runs those
rules over the proxies and the real planner's wired system; ``tests/test_rust_wiring_rules.py`` shows it equals the
findings of the real build on every golden setup and on a corpus of broken golden files.
"""

import dataclasses
import types
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from pydantic import TypeAdapter

from hisim import loadtypes as lt
from hisim.component import ComponentConnection, ComponentKinds
from hisim.components.fuel_meter import FuelMeter
from hisim.components.gas_meter import GasMeter
from hisim.config.channels import DispatchRule, DynamicConnectionChannel, PortTypeCompatibility, ResolvedDynamicConnection
from hisim.dynamic_component import DynamicComponent
from hisim.energy_system.feed_resolution import DynamicConnectionResolver
from hisim.energy_system.model import AnyInputItem
from hisim.energy_system.wiring import WiredSystem, WiringPlanner
from hisim.setup_rules.registry import SetupRuleRegistry, StageFindings
from hisim.setup_rules.rule import RuleStage, SetupKind
from hisim.setup_rules.subjects import BuiltDocument
from hisim.setup_rules.wiring import WiringRule

#: Reads one input item back from its JSON form.
ITEM_ADAPTER: TypeAdapter = TypeAdapter(AnyInputItem)

#: The wiring rules: every rule of the setup rules that is a ``WiringRule``, the selection's among them.
WIRING_RULES: Tuple[Any, ...] = tuple(rule for rule in SetupRuleRegistry.discover() if issubclass(rule, WiringRule))

#: The two tag enumerations a tag can come from, by the name a tag is written with.
TAG_ENUMS: Dict[str, Any] = {"ComponentType": lt.ComponentType, "InandOutputType": lt.InandOutputType}


def tag_name(tag: Any) -> str:
    """Write a component type or flow tag with its enumeration: ``ComponentType.BATTERY``."""
    return f"{type(tag).__name__}.{tag.name}"


def tag_of(name: str) -> Any:
    """Read a tag written by :func:`tag_name`."""
    enumeration, member = name.split(".", 1)
    return TAG_ENUMS[enumeration][member]


# --- the export ------------------------------------------------------------------------------------------------------


def constructed_system_of(model: Any, components: Sequence[Tuple[str, Any]], seconds_per_timestep: int) -> Dict[str, Any]:
    """Return the constructed system (module docstring) of a file's model and its components, before planning, JSON-ready.

    Args:
        model: The energy system after group expansion and validation (``EnergySystemFile``), as the planner gets it.
        components: The constructed ``(name, component)`` pairs in file order, before any feed grew a port.
        seconds_per_timestep: The run's step length.

    Returns:
        The constructed system.

    Raises:
        ValueError: If the model's entries are not the components, in the same order.
    """
    entries = model.all_components()
    names = [name for name, _ in components]
    if list(entries) != names:
        raise ValueError(f"The file's entries {list(entries)} are not its constructed components {names}.")
    return {
        "name": model.name,
        "setup_kind": model.setup_kind.value,
        "seconds_per_timestep": seconds_per_timestep,
        "components": [component_entry(name, component, components, entries[name].inputs) for name, component in components],
    }


def component_entry(name: str, component: Any, components: Sequence[Tuple[str, Any]], items: Sequence[Any]) -> Dict[str, Any]:
    """Return one component of the constructed system."""
    aggregator = DynamicConnectionResolver.is_aggregator(component)
    default_feeds = {
        participant_name: [
            {
                "source_class_name": str(declaration.source_class_name),
                "source_output": str(declaration.source_component_field_name),
                "tags": [tag_name(tag) for tag in declaration.source_tags],
                "weight": int(declaration.source_weight),
            }
            for declaration in declarations
        ]
        for participant_name, declarations in (
            (participant_name, DynamicConnectionResolver.default_feeds_of(component, participant)) for participant_name, participant in components
        )
        if declarations
    }
    return {
        "name": name,
        "runtime_name": component.component_name,
        "class_name": component.get_classname(),
        "full_class_name": component.get_full_classname(),
        "kind": ComponentKinds.of(type(component)).__name__,
        "inputs": [
            {
                "field_name": port.field_name,
                "load_type": port.loadtype.name,
                "unit": port.unit.name,
                "unit_value": port.unit.value,
                "mandatory": bool(port.is_mandatory),
                "allow_unconnected_mandatory": bool(port.allow_unconnected_mandatory),
            }
            for port in component.inputs
        ],
        "outputs": [
            {
                "field_name": port.field_name,
                "load_type": port.load_type.name,
                "unit": port.unit.name,
                "unit_value": port.unit.value,
                "source_component_class": port.source_component_class,
            }
            for port in component.outputs
        ],
        "default_connections": {
            source_class: [{"source_output": connection.source_output_name, "target_input": connection.target_input_name} for connection in connections]
            for source_class, connections in component.default_connections.items()
        },
        "default_feeds": default_feeds,
        "aggregator": aggregator,
        "channels": [channel_entry(channel) for channel in DynamicConnectionResolver.channels_of(component)] if aggregator else [],
        "published_signals": [
            {"name": str(entry.source_output_field_name), "tags": [tag_name(tag) for tag in entry.source_tags], "weight": int(entry.source_weight)}
            for entry in getattr(component, "my_component_outputs", [])
        ]
        if aggregator
        else [],
        "carrier_check": carrier_check_of(component) if aggregator else None,
        "items": [item.model_dump(mode="json") for item in items],
    }


def carrier_check_of(component: Any) -> Any:
    """Return the carrier check an aggregator's resolution hook adds before it grows ports, or ``None``.

    The fuel and gas meters refuse a feed whose source port carries a concrete load type other than the one they are
    configured to price (``FuelMeter._check_feeds_carry_the_configured_fuel``,
    ``GasMeter._check_feeds_carry_the_configured_gas``): ``parameter`` names the configuration field, ``configured`` the
    load type's name, ``also_accepted`` the names the fuel meter accepts besides it.

    Raises:
        ValueError: If the class overrides the resolution hook in a way this function does not describe.
    """
    if type(component).resolve_dynamic_connections is DynamicComponent.resolve_dynamic_connections:
        return None
    if isinstance(component, FuelMeter):
        configured = component.fuel_loadtype
        also_accepted = FuelMeter.ADDITIONALLY_ACCEPTED_CARRIERS.get(configured, ())
        return {"parameter": "fuel_loadtype", "configured": configured.name, "also_accepted": [carrier.name for carrier in also_accepted]}
    if isinstance(component, GasMeter):
        return {"parameter": "gas_loadtype", "configured": component.gas_loadtype.name, "also_accepted": []}
    raise ValueError(f"{component.get_full_classname()} overrides resolve_dynamic_connections, which the constructed system does not describe.")


def channel_entry(channel: DynamicConnectionChannel) -> Dict[str, Any]:
    """Return one declared channel, its tag sets sorted by name."""
    return {
        "key": channel.key,
        "tags": sorted(tag_name(tag) for tag in channel.tags),
        "load_type": channel.load_type.name,
        "unit": channel.unit.name,
        "unit_value": channel.unit.value,
        "dispatch": channel.dispatch.name,
        "dispatch_tags": sorted(tag_name(tag) for tag in channel.dispatch_tags),
    }


# --- the stand-in ----------------------------------------------------------------------------------------------------


class ComponentProxy:
    """A constructed component as the planner reads it, rebuilt from its entry of the constructed system."""

    def __init__(self, entry: Mapping[str, Any]) -> None:
        """Rebuild the ports, the declarations and the channels the planner duck-types over."""
        self.file_name: str = entry["name"]
        self.component_name: str = entry["runtime_name"]
        self.class_name: str = entry["class_name"]
        self.full_class_name: str = entry["full_class_name"]
        self.kind: str = entry["kind"]
        self.inputs: List[Any] = [
            types.SimpleNamespace(
                field_name=port["field_name"],
                loadtype=lt.LoadTypes[port["load_type"]],
                unit=lt.Units[port["unit"]],
                is_mandatory=port["mandatory"],
                allow_unconnected_mandatory=port["allow_unconnected_mandatory"],
            )
            for port in entry["inputs"]
        ]
        self.outputs: List[Any] = [
            types.SimpleNamespace(
                field_name=port["field_name"],
                load_type=lt.LoadTypes[port["load_type"]],
                unit=lt.Units[port["unit"]],
                source_component_class=port["source_component_class"],
                energy_port=None,
            )
            for port in entry["outputs"]
        ]
        self.carrier_check: Any = entry["carrier_check"]
        self.default_connections: Dict[str, List[ComponentConnection]] = {
            source_class: [ComponentConnection(connection["target_input"], source_class, connection["source_output"]) for connection in connections]
            for source_class, connections in entry["default_connections"].items()
        }
        self.declared_feeds: Dict[str, List[Any]] = {
            participant: [
                types.SimpleNamespace(
                    source_class_name=declaration["source_class_name"],
                    source_component_field_name=declaration["source_output"],
                    source_tags=[tag_of(tag) for tag in declaration["tags"]],
                    source_weight=declaration["weight"],
                )
                for declaration in declarations
            ]
            for participant, declarations in entry["default_feeds"].items()
        }
        self.my_component_outputs: List[Any] = [
            types.SimpleNamespace(source_output_field_name=signal["name"], source_tags=[tag_of(tag) for tag in signal["tags"]], source_weight=signal["weight"])
            for signal in entry["published_signals"]
        ]
        self.CHANNELS: Tuple[DynamicConnectionChannel, ...] = tuple(  # pylint: disable=invalid-name
            DynamicConnectionChannel(
                key=channel["key"],
                tags=frozenset(tag_of(tag) for tag in channel["tags"]),
                load_type=lt.LoadTypes[channel["load_type"]],
                unit=lt.Units[channel["unit"]],
                dispatch=DispatchRule[channel["dispatch"]],
                dispatch_tags=frozenset(tag_of(tag) for tag in channel["dispatch_tags"]),
            )
            for channel in entry["channels"]
        )
        self.sources: Dict[str, Tuple[str, str]] = {}

    def get_classname(self) -> str:
        """The class name, as ``Component.get_classname``."""
        return self.class_name

    def get_full_classname(self) -> str:
        """The dotted class path, as ``Component.get_full_classname``."""
        return self.full_class_name

    def get_default_connections(self, source_component: "ComponentProxy") -> List[ComponentConnection]:
        """The static default connections from a source, bound to it, as ``Component.get_default_connections``."""
        connections = self.default_connections[source_component.class_name]
        return [dataclasses.replace(connection, source_instance_name=source_component.component_name) for connection in connections]

    def default_connections_for(self, source_component: "ComponentProxy") -> List[Any]:
        """The default feeds declared from one participant, as recorded for it."""
        return list(self.declared_feeds.get(source_component.file_name, []))

    def resolve_dynamic_connections(self, connections: List[ResolvedDynamicConnection]) -> None:
        """Check the carriers, then grow one input per feed and one output per dispatch block, as ``DynamicComponent`` does.

        Raises:
            ValueError: As the fuel and gas meters raise it, on the first feed whose carrier the check refuses.
        """
        self.check_carriers(connections)
        for connection in connections:
            self.inputs.append(
                types.SimpleNamespace(
                    field_name=connection.aggregator_input_name,
                    loadtype=connection.channel.load_type,
                    unit=connection.channel.unit,
                    is_mandatory=True,
                    allow_unconnected_mandatory=False,
                )
            )
            label = connection.dispatch_output_name
            if label is None or connection.dispatch is None:
                continue
            self.outputs.append(
                types.SimpleNamespace(
                    field_name=label, load_type=connection.channel.load_type, unit=connection.channel.unit, source_component_class=None, energy_port=None
                )
            )
            self.my_component_outputs.append(
                types.SimpleNamespace(source_output_field_name=label, source_tags=list(connection.dispatch.tags), source_weight=connection.weight)
            )

    def check_carriers(self, connections: List[ResolvedDynamicConnection]) -> None:
        """The fuel and gas meters' carrier check (:func:`carrier_check_of`), with their message.

        Raises:
            ValueError: On the first feed whose source port carries a load type the meter neither is configured for nor
                accepts besides.
        """
        if self.carrier_check is None:
            return
        configured = lt.LoadTypes[self.carrier_check["configured"]]
        also_accepted = [lt.LoadTypes[name] for name in self.carrier_check["also_accepted"]]
        for connection in connections:
            carrier = connection.source_port.load_type
            if PortTypeCompatibility.load_types_agree(carrier, configured) or carrier in also_accepted:
                continue
            raise ValueError(
                f"the feed '{connection.source_name}.{connection.source_output}' carries "
                f"'{carrier.name}', but this meter is configured to measure and price "
                f"'{configured.name}' ({self.carrier_check['parameter']}); configure the meter for the carrier it "
                "meters, or feed it the matching source."
            )


def plan_from_constructed_system(constructed: Mapping[str, Any]) -> Dict[str, Any]:
    """Plan the wires of a constructed system from its JSON alone, by the real planner over proxy components.

    Args:
        constructed: The constructed system (module docstring).

    Returns:
        The plan: ``wires``, ``written_wire_count``, ``created_ports``, ``wired_system``, and ``refusals`` (the error
        ids and locations of what the planner refused; a plan of a file the wiring rules accept has none).
    """
    proxies, planner, wires = planned_proxies(constructed)
    return {
        "wires": [dataclasses.asdict(wire) for wire in wires],
        "written_wire_count": planner.written_wire_count,
        "created_ports": {name: list(ports) for name, ports in sorted(planner.resolver.created_ports.items())},
        "wired_system": wired_system_from(constructed["seconds_per_timestep"], proxies, [dataclasses.asdict(wire) for wire in wires]),
        "refusals": [[refusal.error_id.name, refusal.location] for refusal in planner.refusals],
    }


def planned_proxies(constructed: Mapping[str, Any]) -> Tuple[List[ComponentProxy], WiringPlanner, List[Any]]:
    """Rebuild the proxies of a constructed system and run the real planner over them; return the proxies, the planner and its wires."""
    proxies = [ComponentProxy(entry) for entry in constructed["components"]]
    entries = {
        entry["name"]: types.SimpleNamespace(inputs=[ITEM_ADAPTER.validate_python(item) for item in entry["items"]]) for entry in constructed["components"]
    }
    model = types.SimpleNamespace(all_components=lambda: entries)
    planner = WiringPlanner(model, [(proxy.file_name, proxy) for proxy in proxies])  # type: ignore[arg-type]
    wires = planner.plan()
    return proxies, planner, wires


def wired_system_from(seconds_per_timestep: int, proxies: Sequence[ComponentProxy], wires: Sequence[Mapping[str, str]]) -> Dict[str, Any]:
    """Return the wired system the planned wires make of the grown components (``wired_system.wired_system_of``)."""
    source_by_input = {(wire["target_name"], wire["target_input"]): {"component": wire["source_runtime_name"], "output": wire["source_output"]} for wire in wires}
    return {
        "seconds_per_timestep": seconds_per_timestep,
        "components": [
            {
                "name": proxy.component_name,
                "class_name": proxy.class_name,
                "kind": proxy.kind,
                "outputs": [{"field_name": port.field_name, "source_component_class": port.source_component_class} for port in proxy.outputs],
                "inputs": [{"field_name": port.field_name, "source": source_by_input.get((proxy.file_name, port.field_name))} for port in proxy.inputs],
            }
            for proxy in proxies
        ],
    }


def planned_wires_of(planner: WiringPlanner, wires: Sequence[Any]) -> Dict[str, Any]:
    """Return the real planner's plan in the stand-in's form, without the wired system (the simulator gives that).

    Args:
        planner: The planner after ``plan``.
        wires: What ``plan`` returned.

    Returns:
        ``wires``, ``written_wire_count``, ``created_ports`` and ``refusals``.
    """
    return {
        "wires": [dataclasses.asdict(wire) for wire in wires],
        "written_wire_count": planner.written_wire_count,
        "created_ports": {name: list(ports) for name, ports in sorted(planner.resolver.created_ports.items())},
        "refusals": [[refusal.error_id.name, refusal.location] for refusal in planner.refusals],
    }


# --- the findings of the wiring rules --------------------------------------------------------------------------------


def wiring_findings_of(subject: BuiltDocument, kind: SetupKind) -> Dict[str, Any]:
    """Return what the wiring rules find in a built file, as the registry runs them in the ``BUILD`` stage.

    Only the wiring rules run (:data:`WIRING_RULES`); a rule they require that is not one of them counts as passed, as
    the registry treats a rule that does not run in the call. In a file without imports none of the other rules of the
    stage holds a wiring rule back.

    Args:
        subject: The built file.
        kind: The setup kind the file declares.

    Returns:
        ``StageFindings.to_dict`` without the file of a fault, and ``violation``: the message of the error the
        findings raise, or ``None`` when no enforced rule found a fault.
    """
    findings = SetupRuleRegistry(WIRING_RULES).findings(RuleStage.BUILD, subject, kind)
    return findings_dict(findings)


def findings_dict(findings: StageFindings) -> Dict[str, Any]:
    """Return findings as plain data, without the file of a fault, with the message of the violation they raise."""
    data = findings.to_dict()
    for fault in [*data["faults"], *data["logged"]]:  # type: ignore[misc]
        del fault["file"]
    data["violation"] = str(findings.violation()) if findings.faults else None
    return data


def findings_from_constructed_system(constructed: Mapping[str, Any]) -> Dict[str, Any]:
    """The findings of the wiring rules in a constructed system, from its JSON alone: the real rules over the proxies.

    The wired system is the one ``wire_energy_system`` makes of the real planner's work, over the proxies; the file
    is the constructed system's ``name`` and ``setup_kind``, without imports, so it has no carrier need, no selected
    feed and no source map.

    Args:
        constructed: The constructed system (module docstring).

    Returns:
        The findings, as :func:`wiring_findings_of` gives them.
    """
    proxies, planner, wires = planned_proxies(constructed)
    wired = WiredSystem(
        components=tuple((proxy.file_name, proxy) for proxy in proxies),  # type: ignore[misc]
        wires=tuple(wires),
        resolved_feeds=planner.resolved_feeds(),
        selected_feeds=tuple(planner.selected.items()),
        written_wire_count=planner.written_wire_count,
        created_ports={name: tuple(ports) for name, ports in planner.resolver.created_ports.items()},
        feeds_by_target={name: tuple(feeds) for name, feeds in planner.feeds_by_target.items()},
        consuming=(),
        refusals=tuple(planner.refusals),
    )
    model = types.SimpleNamespace(name=constructed["name"], setup_kind=SetupKind(constructed["setup_kind"]))
    subject = BuiltDocument(model=model, wired=wired)  # type: ignore[arg-type]
    return wiring_findings_of(subject, model.setup_kind)
