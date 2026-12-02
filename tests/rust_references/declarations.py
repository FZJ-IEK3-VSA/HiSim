"""A component's declaration: what its ``__init__`` declares that a run without Python needs, from its configuration alone.

A run of a realized record in Rust (``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` §4.10, bead 4fhq.72) has
every whole component state, from its realized configuration and the simulation parameters, what Python's constructor
declares: its ports, its static default connections, the default feeds it reads from the run's other components and,
for an aggregator, its channels and the control signals it publishes. :func:`declaration_of` writes that record of a
constructed Python component as JSON; it is the oracle every Rust ``Component::declare`` is compared with
(``tests/rust_twins/test_declarations.py``).

The declaration is the constructed system's entry of the component (:func:`tests.rust_references.constructed_system.
component_entry`) without what belongs to the file (its name, its items) and with what a run needs beyond planning:

- every output's energy port (``role``, ``carrier``, ``environment``, ``negated``, as a whole hand-over's
  ``input_sources`` writes it) and its ``postprocessing_flag`` list (``postprocessing_flags``, every member written
  ``<Enumeration>.<NAME>``), because a reader's hand-over carries its sources' ports, the electricity meter's feeds
  carry the ``ComponentType`` members and the post-processing counts an output by its flags;
- the default feeds by participant *class* (``default_feeds``), each with its load type, unit and energy port, instead
  of per participant of one system, plus ``feed_rule``: how the component reads a participant beyond its class, one of
  - ``by_class``: ``DynamicComponent.default_connections_for``, the feeds registered for the participant's class;
  - ``electricity_ports``: ``ElectricityMeter.default_connections_for``, the feeds by class and then every
    participant output whose energy port has the electricity carrier and a role of ``flow_tag_of_role``, tagged with
    the output's component types and the role's flow tag, at the monitored-only weight; never from itself;
  - ``heat_released_into_the_heated_zone``: ``Building.default_connections_for``, instead of the feeds by class,
    every participant output whose energy port equals ``energy_port`` and that no static default connection of the
    building from that class reads, tagged with ``tags``, at the monitored-only weight, carrying
    ``channel_energy_port``; never from itself.

:func:`feeds_from` applies a declaration's rule to a participant's declaration; the harness shows it equals
``DynamicConnectionResolver.default_feeds_of`` for every target and participant of every golden setup, so the rules
are complete. A class whose ``default_connections_for`` or resolution hook this module does not describe is refused
(:func:`feed_rule_of`, ``constructed_system.carrier_check_of``), never guessed.
"""

from typing import Any, Dict, List, Mapping, Optional

from hisim import loadtypes as lt
from hisim.component import ComponentKinds
from hisim.components.building.building import Building
from hisim.components.electricity_meter import ElectricityMeter
from hisim.config.channels import DynamicConnectionChannel
from hisim.dynamic_component import DynamicComponent
from hisim.energy_port import EnergyPort
from hisim.energy_system.feed_resolution import DynamicConnectionResolver
from tests.rust_references.constructed_system import carrier_check_of, channel_entry, tag_name

#: ``DynamicConnectionChannel.MONITORED_ONLY_WEIGHT``: a feed read but never dispatched to.
MONITORED_ONLY_WEIGHT = DynamicConnectionChannel.MONITORED_ONLY_WEIGHT


def energy_port_entry(port: Optional[EnergyPort]) -> Optional[Dict[str, Any]]:
    """An energy port as a whole hand-over's ``input_sources`` writes it, or None."""
    if port is None:
        return None
    return {
        "role": port.role.name,
        "carrier": port.carrier.name,
        "environment": None if port.environment is None else port.environment.name,
        "negated": bool(port.negated),
    }


def feed_entry(connection: Any) -> Dict[str, Any]:
    """One ``DynamicComponentConnection`` a component declares, by its participant's class."""
    return {
        "source_class_name": str(connection.source_class_name),
        "source_output": str(connection.source_component_field_name),
        "tags": [tag_name(tag) for tag in connection.source_tags],
        "weight": int(connection.source_weight),
        "load_type": connection.source_load_type.name,
        "unit": connection.source_unit.name,
        "energy_port": energy_port_entry(getattr(connection, "energy_port", None)),
    }


def feed_rule_of(component: Any) -> Dict[str, Any]:
    """How the component reads a participant beyond its class (module docstring).

    Raises:
        ValueError: For a class that overrides ``default_connections_for`` in a way this module does not describe.
    """
    hook = getattr(type(component), DynamicConnectionResolver.DEFAULT_FEEDS_HOOK, None)
    if hook is None or hook is DynamicComponent.default_connections_for:
        return {"rule": "by_class"}
    if hook is ElectricityMeter.default_connections_for:
        return {
            "rule": "electricity_ports",
            "flow_tag_of_role": {role.name: tag_name(tag) for role, tag in ElectricityMeter.FLOW_TAG_OF_ROLE.items()},
        }
    if hook is Building.default_connections_for:
        channel = component.get_channel(Building.DEVICE_HEAT_CHANNEL)
        return {
            "rule": "heat_released_into_the_heated_zone",
            "energy_port": energy_port_entry(EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE),
            "tags": [tag_name(tag) for tag in sorted(channel.tags, key=lambda tag: tag.name)],
            "channel_energy_port": energy_port_entry(channel.energy_port),
        }
    raise ValueError(f"{type(component).__qualname__}.{DynamicConnectionResolver.DEFAULT_FEEDS_HOOK} is not described by "
                     "tests/rust_references/declarations.py: describe its rule before a Rust run relies on it.")


def declaration_of(component: Any) -> Dict[str, Any]:
    """What the constructed component declares, from its configuration alone (module docstring), JSON-ready."""
    aggregator = DynamicConnectionResolver.is_aggregator(component)
    by_class = getattr(component, DynamicConnectionResolver.DEFAULT_FEEDS_ATTRIBUTE, None) or {}
    return {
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
                "energy_port": energy_port_entry(port.energy_port),
                "postprocessing_flags": [tag_name(tag) for tag in port.postprocessing_flag or []],
            }
            for port in component.outputs
        ],
        "default_connections": {
            source_class: [{"source_output": connection.source_output_name, "target_input": connection.target_input_name} for connection in connections]
            for source_class, connections in component.default_connections.items()
        },
        "default_feeds": {source_class: [feed_entry(connection) for connection in connections] for source_class, connections in by_class.items()},
        "feed_rule": feed_rule_of(component),
        "aggregator": aggregator,
        "channels": [channel_entry(channel) for channel in DynamicConnectionResolver.channels_of(component)] if aggregator else [],
        "published_signals": [
            {"name": str(entry.source_output_field_name), "tags": [tag_name(tag) for tag in entry.source_tags], "weight": int(entry.source_weight)}
            for entry in getattr(component, "my_component_outputs", [])
        ]
        if aggregator
        else [],
        "carrier_check": carrier_check_of(component) if aggregator else None,
    }


def component_types_of(output: Mapping[str, Any]) -> List[str]:
    """The ``ComponentType`` members among an output's ``postprocessing_flags``, in their order."""
    return [flag for flag in output["postprocessing_flags"] if flag.startswith(f"{lt.ComponentType.__name__}.")]


def feeds_from(target: Mapping[str, Any], source: Mapping[str, Any], source_is_target: bool) -> List[Dict[str, Any]]:
    """The default feeds a target declares from one participant, from the two declarations alone (module docstring).

    Args:
        target: The declaration of the component that reads.
        source: The declaration of the participant it reads from.
        source_is_target: Whether the participant is the target itself.

    Returns:
        The feeds in Python's order, each as :func:`feed_entry` writes it.
    """
    rule = target["feed_rule"]
    by_class = [dict(feed) for feed in target["default_feeds"].get(source["class_name"], [])]
    if rule["rule"] == "by_class":
        return by_class
    if source_is_target:
        return []
    if rule["rule"] == "electricity_ports":
        feeds = by_class
        for output in source["outputs"]:
            port = output["energy_port"]
            if port is None or port["carrier"] != lt.EnergyBalanceCarrier.ELECTRICITY.name or port["role"] not in rule["flow_tag_of_role"]:
                continue
            feeds.append({
                "source_class_name": source["class_name"], "source_output": output["field_name"],
                "tags": [*component_types_of(output), rule["flow_tag_of_role"][port["role"]]], "weight": MONITORED_ONLY_WEIGHT,
                "load_type": output["load_type"], "unit": output["unit"], "energy_port": None,
            })
        return feeds
    if rule["rule"] == "heat_released_into_the_heated_zone":
        read_by_name = {connection["source_output"] for connection in target["default_connections"].get(source["class_name"], [])}
        return [
            {
                "source_class_name": source["class_name"], "source_output": output["field_name"], "tags": list(rule["tags"]),
                "weight": MONITORED_ONLY_WEIGHT, "load_type": output["load_type"], "unit": output["unit"],
                "energy_port": rule["channel_energy_port"],
            }
            for output in source["outputs"]
            if output["energy_port"] == rule["energy_port"] and output["field_name"] not in read_by_name
        ]
    raise ValueError(f"Unknown feed rule {rule['rule']!r}.")


def constructed_entry_part(declaration: Mapping[str, Any]) -> Dict[str, Any]:
    """The part of a constructed system's entry a declaration gives, in the constructed system's spelling.

    The entry's file name, runtime name, items and per-participant feeds belong to the file and the run; the
    declaration's energy ports, component types and feed details are not in the entry.
    """
    return {
        "class_name": declaration["class_name"],
        "full_class_name": declaration["full_class_name"],
        "kind": declaration["kind"],
        "inputs": [dict(port) for port in declaration["inputs"]],
        "outputs": [{key: port[key] for key in ("field_name", "load_type", "unit", "unit_value", "source_component_class")} for port in declaration["outputs"]],
        "default_connections": declaration["default_connections"],
        "aggregator": declaration["aggregator"],
        "channels": declaration["channels"],
        "published_signals": declaration["published_signals"],
        "carrier_check": declaration["carrier_check"],
    }


def constructed_feed(feed: Mapping[str, Any]) -> Dict[str, Any]:
    """A declared feed in the constructed system's spelling (without load type, unit and energy port)."""
    return {key: feed[key] for key in ("source_class_name", "source_output", "tags", "weight")}
