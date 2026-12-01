//! `hisim/dynamic_component.py`: a dynamic component's grown ports, and the lookups the energy manager's first step
//! makes on them, in the order Python returns them.
//!
//! A whole component's hand-over carries its ports as wired (`hisim.rust_engine.twins.ports_as_wired`): the grown
//! inputs and outputs in the order they were created, each with its tags and weight, and for every input, declared or
//! grown, the source it reads. [`WiredPorts`] binds those names to their positions in the step's value lists once,
//! at construction. From there this module mirrors the three lookups the Python `DynamicComponent` gives the energy
//! manager: [`get_dynamic_inputs`] (membership, then the shared summation order), [`get_channel_inputs`] (one of the
//! class's declared channels) and [`get_all_dynamic_outputs`] (a tag-and-weight search in creation order).
//!
//! [`CHANNELS`] is the mirror of `L2GenericEnergyManagementSystem.CHANNELS`, the single place the ten channels are
//! stated: their stable keys, tag sets, load types, units and dispatch rules, each through a member of the shared
//! crate's enums. A step's lookup reads only the tags, while [`crate::declaration`] states all of a channel's fields,
//! so the wiring layer and the runtime lookup cannot drift from one another.

use hisim_component::channels::DispatchRule;
use hisim_component::loadtypes::{ComponentType, InandOutputType, LoadTypes, Units};
use hisim_component::{DynamicInput, DynamicOutput, Handover, InputPort, InputSource, OutputPort, Refusal};

pub use hisim_component::declaration::MONITORED_ONLY_WEIGHT;

use crate::ports;

/// `L2GenericEnergyManagementSystem.PRODUCTION_CHANNEL`.
pub const PRODUCTION_CHANNEL: &str = "production";
/// `L2GenericEnergyManagementSystem.CONSUMPTION_UNCONTROLLED_CHANNEL`.
pub const CONSUMPTION_UNCONTROLLED_CHANNEL: &str = "consumption_uncontrolled";
/// `L2GenericEnergyManagementSystem.CONSUMPTION_CONTROLLED_CHANNEL`.
pub const CONSUMPTION_CONTROLLED_CHANNEL: &str = "consumption_controlled";
/// `L2GenericEnergyManagementSystem.STORAGE_CHANNEL`.
pub const STORAGE_CHANNEL: &str = "storage";
/// `L2GenericEnergyManagementSystem.STORAGE_MAXIMUM_CHARGING_POWER_CHANNEL`.
pub const STORAGE_MAXIMUM_CHARGING_POWER_CHANNEL: &str = "storage_maximum_charging_power";
/// `L2GenericEnergyManagementSystem.STORAGE_MINIMUM_CHARGING_POWER_CHANNEL`.
pub const STORAGE_MINIMUM_CHARGING_POWER_CHANNEL: &str = "storage_minimum_charging_power";
/// `L2GenericEnergyManagementSystem.HEAT_PUMP_FULL_LOAD_CHANNEL`.
pub const HEAT_PUMP_FULL_LOAD_CHANNEL: &str = "heat_pump_full_load_electricity";
/// `L2GenericEnergyManagementSystem.HEAT_PUMP_MINIMUM_LOAD_CHANNEL`.
pub const HEAT_PUMP_MINIMUM_LOAD_CHANNEL: &str = "heat_pump_minimum_load_electricity";
/// `L2GenericEnergyManagementSystem.HEAT_PUMP_OWN_NEED_CHANNEL`.
pub const HEAT_PUMP_OWN_NEED_CHANNEL: &str = "heat_pump_own_need_electricity";
/// `L2GenericEnergyManagementSystem.HOT_WATER_OWN_CHARGE_CHANNEL`.
pub const HOT_WATER_OWN_CHARGE_CHANNEL: &str = "hot_water_own_need_charge";

/// `lt.InandOutputType.ELECTRICITY_TARGET`, the tag of a dispatch output.
pub const ELECTRICITY_TARGET_TAG: &str = InandOutputType::ElectricityTarget.qualified_name();

const BATTERY_TAG: &str = ComponentType::Battery.qualified_name();
const HEAT_PUMP_BUILDING_TAG: &str = ComponentType::HeatPumpBuilding.qualified_name();
const HEAT_PUMP_DHW_TAG: &str = ComponentType::HeatPumpDhw.qualified_name();
const ELECTRICITY_PRODUCTION_TAG: &str = InandOutputType::ElectricityProduction.qualified_name();
const ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG: &str =
    InandOutputType::ElectricityConsumptionUncontrolled.qualified_name();
const ELECTRICITY_CONSUMPTION_EMS_CONTROLLED_TAG: &str =
    InandOutputType::ElectricityConsumptionEmsControlled.qualified_name();
const MAXIMUM_CHARGING_POWER_TAG: &str = InandOutputType::MaximumChargingPower.qualified_name();
const MINIMUM_CHARGING_POWER_TAG: &str = InandOutputType::MinimumChargingPower.qualified_name();
const FULL_LOAD_ELECTRICITY_TAG: &str = InandOutputType::FullLoadElectricity.qualified_name();
const MINIMUM_LOAD_ELECTRICITY_TAG: &str = InandOutputType::MinimumLoadElectricity.qualified_name();
const OWN_NEED_ELECTRICITY_TAG: &str = InandOutputType::OwnNeedElectricity.qualified_name();
const OWN_NEED_CHARGE_TAG: &str = InandOutputType::OwnNeedCharge.qualified_name();

/// `DynamicConnectionChannel`: one entry of an aggregator's declared vocabulary of flows.
///
/// `get_channel_inputs` looks a channel up by key and searches its tags; the declaration's load type, unit and
/// dispatch rule were consumed by the wiring layer, which grew the ports the hand-over carries.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Channel {
    /// The stable key, as the component's class attribute spells it.
    pub key: &'static str,
    /// `tags`: a feed must carry every one of them to belong to this channel.
    pub tags: &'static [&'static str],
    /// The channel's `LoadTypes` member.
    pub load_type: LoadTypes,
    /// The channel's `Units` member.
    pub unit: Units,
    /// Whether the channel's participants receive a dispatch signal.
    pub dispatch: DispatchRule,
    /// The tags a dispatch signal of the channel carries.
    pub dispatch_tags: &'static [&'static str],
}

/// `L2GenericEnergyManagementSystem.CHANNELS`: the ten flows the class declares, in its order.
///
/// The four consumption channels are nested on purpose: an input of a battery also carries the controlled-consumption
/// tag, so both channels' lookups return it. The runtime queries are subset queries, not the most-specific matching
/// the wiring layer does, and the tags' order matters nowhere but in a declaration, which sorts them by name.
pub const CHANNELS: &[Channel] = &[
    Channel {
        key: PRODUCTION_CHANNEL,
        tags: &[ELECTRICITY_PRODUCTION_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    Channel {
        key: CONSUMPTION_UNCONTROLLED_CHANNEL,
        tags: &[ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    Channel {
        key: CONSUMPTION_CONTROLLED_CHANNEL,
        tags: &[ELECTRICITY_CONSUMPTION_EMS_CONTROLLED_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Required,
        dispatch_tags: &[ELECTRICITY_TARGET_TAG],
    },
    Channel {
        key: STORAGE_CHANNEL,
        tags: &[BATTERY_TAG, ELECTRICITY_CONSUMPTION_EMS_CONTROLLED_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Required,
        dispatch_tags: &[ELECTRICITY_TARGET_TAG],
    },
    Channel {
        key: STORAGE_MAXIMUM_CHARGING_POWER_CHANNEL,
        tags: &[BATTERY_TAG, MAXIMUM_CHARGING_POWER_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    Channel {
        key: STORAGE_MINIMUM_CHARGING_POWER_CHANNEL,
        tags: &[BATTERY_TAG, MINIMUM_CHARGING_POWER_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    Channel {
        key: HEAT_PUMP_FULL_LOAD_CHANNEL,
        tags: &[HEAT_PUMP_BUILDING_TAG, FULL_LOAD_ELECTRICITY_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    Channel {
        key: HEAT_PUMP_MINIMUM_LOAD_CHANNEL,
        tags: &[HEAT_PUMP_BUILDING_TAG, MINIMUM_LOAD_ELECTRICITY_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    Channel {
        key: HEAT_PUMP_OWN_NEED_CHANNEL,
        tags: &[HEAT_PUMP_BUILDING_TAG, OWN_NEED_ELECTRICITY_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    Channel {
        key: HOT_WATER_OWN_CHARGE_CHANNEL,
        tags: &[HEAT_PUMP_DHW_TAG, OWN_NEED_CHARGE_TAG],
        load_type: LoadTypes::Any,
        unit: Units::Binary,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
];

/// `sorted(tag_name(tag) for tag in channel.tags)`, as `channel_entry` writes a channel's tags.
pub fn channel_tag_names(channel: &Channel) -> Vec<String> {
    sorted_qualified_names(channel.tags)
}

/// `sorted(tag_name(tag) for tag in channel.dispatch_tags)`, as `channel_entry` writes them.
pub fn dispatch_tag_names(channel: &Channel) -> Vec<String> {
    sorted_qualified_names(channel.dispatch_tags)
}

/// A declaration sorts a channel's tag names by their full qualified spelling.
fn sorted_qualified_names(tags: &[&'static str]) -> Vec<String> {
    let mut names: Vec<String> = tags.iter().map(|tag| (*tag).to_string()).collect();
    names.sort();
    names
}

/// `sorted(channel.tags, key=lambda tag: tag.name)`: the tags a runtime channel lookup passes, by member name.
fn runtime_tags(channel: &Channel) -> Vec<&'static str> {
    let mut tags = channel.tags.to_vec();
    tags.sort_by_key(|tag| tag.rsplit_once('.').map_or(*tag, |(_, member)| member));
    tags
}

/// `DynamicConnectionInput` together with the `ComponentInput` it created, bound to its position.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DynamicInputPort<'a> {
    /// The grown input's bookkeeping: its tags, weight and the source output's name.
    pub entry: &'a DynamicInput,
    /// The created input, whose `name` and position the step reads.
    pub port: InputPort,
    /// Its position in `input_names`, where `input_sources` says what it reads.
    pub index: usize,
    /// `DynamicConnectionInput.source_component_field_name`, the third part of the summation order key.
    pub source_field: &'a str,
}

/// `DynamicConnectionOutput` together with the `ComponentOutput` it created, bound to its position.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DynamicOutputPort<'a> {
    /// The grown output's bookkeeping: its tags and weight.
    pub entry: &'a DynamicOutput,
    /// The created output, whose `name` and position the step writes.
    pub port: OutputPort,
}

/// A whole dynamic component's ports as wired, bound once at construction.
#[derive(Debug, Clone)]
pub struct WiredPorts<'a> {
    /// `Component.component_name`: the name a wiring refusal prefixes its message with.
    pub component_name: &'a str,
    /// `my_component_inputs`, in the order the wiring created them.
    pub inputs: Vec<DynamicInputPort<'a>>,
    /// `my_component_outputs`, in the order the wiring created them.
    pub outputs: Vec<DynamicOutputPort<'a>>,
    /// What every input reads, in the order of `input_names` (declared and grown inputs alike).
    pub sources: &'a [InputSource],
}

impl<'a> WiredPorts<'a> {
    /// Bind every grown port of a whole hand-over to its position in the step's value lists.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over carries no ports as wired, or a grown port's name is not one of the
    /// hand-over's inputs or outputs.
    pub fn from_handover(handover: &'a Handover) -> Result<Self, Refusal> {
        let wired = handover.dynamic_ports()?;
        let mut inputs = Vec::with_capacity(wired.inputs.len());
        for entry in wired.inputs {
            let index = handover.input_names.iter().position(|name| name == &entry.field_name).ok_or_else(|| {
                Refusal::value_error(format!(
                    "The hand-over of {} declares no input {} for its ports as wired.",
                    handover.component_name, entry.field_name
                ))
            })?;
            let source_field = entry.source_field_name.as_deref().ok_or_else(|| {
                Refusal::value_error(format!(
                    "The grown input {} of {} names no source output in the ports as wired.",
                    entry.field_name, handover.component_name
                ))
            })?;
            inputs.push(DynamicInputPort {
                entry,
                port: ports::input_by_name(handover, &entry.field_name)?,
                index,
                source_field,
            });
        }
        let mut outputs = Vec::with_capacity(wired.outputs.len());
        for entry in wired.outputs {
            outputs.push(DynamicOutputPort { entry, port: ports::output_by_name(handover, &entry.field_name)? });
        }
        Ok(Self { component_name: handover.component_name.as_str(), inputs, outputs, sources: wired.sources })
    }

    /// `ComponentInput.src_object_name` of one input: the component whose output it reads, or None for none.
    pub fn source_name(&self, element: &DynamicInputPort<'a>) -> Option<&'a str> {
        self.sources.get(element.index).and_then(|source| source.source_object_name.as_deref())
    }
}

/// `DynamicComponent.get_channel`: one of the class's declared channels, by key.
///
/// # Errors
/// A `ChannelDeclarationError` refusal for a key the class declares none of, as `hisim/config/channels.py` raises.
/// Only the component's own code asks, always with a key from its declaration.
pub fn get_channel(key: &str) -> Result<&'static Channel, Refusal> {
    CHANNELS.iter().find(|channel| channel.key == key).ok_or_else(|| {
        let keys: Vec<&str> = CHANNELS.iter().map(|channel| channel.key).collect();
        Refusal::new(
            "ChannelDeclarationError",
            format!(
                "hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem declares \
                 no dynamic-connection channel '{key}'; its channels are {}.",
                crate::component::python_names(keys)
            ),
        )
    })
}

/// `tags_search_and_compare`: whether every searched tag belongs to a port's tags.
pub fn tags_search_and_compare(tags_to_search: &[&str], tags_of_component: &[String]) -> bool {
    tags_to_search.iter().all(|tag| tags_of_component.iter().any(|own| own.as_str() == *tag))
}

/// `search_and_compare`: whether a port's weight equals the searched one and carries every searched tag.
pub fn search_and_compare(weight_to_search: i64, weight_of_component: i64, tags: &[&str], own_tags: &[String]) -> bool {
    weight_to_search == weight_of_component && tags_search_and_compare(tags, own_tags)
}

/// `DynamicComponent.get_dynamic_inputs`: the grown inputs carrying all of the tags, in summation order.
///
/// The order is `ResolvedDynamicConnection.order_key`: weight, then the source component's runtime name (an
/// unconnected input sorts as the empty string), then the source output's name. Python's sort is stable, and so is
/// Rust's `sort_by`, so two inputs with one key keep the order the wiring created them in.
pub fn get_dynamic_inputs<'a>(wired: &WiredPorts<'a>, tags: &[&str]) -> Vec<DynamicInputPort<'a>> {
    let mut matches: Vec<DynamicInputPort<'a>> =
        wired.inputs.iter().copied().filter(|element| tags_search_and_compare(tags, &element.entry.tags)).collect();
    matches.sort_by(|left, right| summation_sort_key(wired, left).cmp(&summation_sort_key(wired, right)));
    matches
}

/// `DynamicComponent._summation_sort_key`: weight, source component name, source output name.
///
/// The empty string for a source component name is Python's `created_input.src_object_name or ""` for an input that
/// was allowed to stay unconnected; such a port reads zero, so where those ports land cannot change a sum.
fn summation_sort_key<'a>(wired: &WiredPorts<'a>, element: &DynamicInputPort<'a>) -> (i64, &'a str, &'a str) {
    (element.entry.weight, wired.source_name(element).unwrap_or(""), element.source_field)
}

/// `DynamicComponent.get_channel_inputs`: the inputs of one declared channel, in summation order.
///
/// Python passes the channel's tags sorted by member name; membership is all this predicate reads, so the order of
/// the searched tags cannot change the answer.
///
/// # Errors
/// A `ChannelDeclarationError` refusal if the class declares no channel of that key.
pub fn get_channel_inputs<'a>(wired: &WiredPorts<'a>, key: &str) -> Result<Vec<DynamicInputPort<'a>>, Refusal> {
    Ok(get_dynamic_inputs(wired, &runtime_tags(get_channel(key)?)))
}

/// `DynamicComponent.get_all_dynamic_outputs`: every grown output of one weight carrying all of the tags, in
/// creation order.
pub fn get_all_dynamic_outputs<'a>(
    wired: &WiredPorts<'a>,
    tags: &[&str],
    weight_counter: i64,
) -> Vec<DynamicOutputPort<'a>> {
    wired
        .outputs
        .iter()
        .copied()
        .filter(|element| search_and_compare(weight_counter, element.entry.weight, tags, &element.entry.tags))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::Handover;
    use serde_json::{json, Value};

    /// Build a hand-over of two controlled inputs and two production feeds, all wired by hand.
    fn wired_value() -> Value {
        let input = |name: &str, source: &str, field: &str, weight: i64, tags: &[&str]| {
            json!({"field_name": name, "load_type": LoadTypes::Electricity.name(), "unit": Units::Watt.name(),
                   "source_object_name": source, "source_field_name": field,
                   "weight": weight, "tags": tags})
        };
        let port = |name: &str| {
            json!({"load_type": LoadTypes::Electricity.name(), "unit": Units::Watt.name(), "source_object_name": name,
                   "source_field_name": "Power", "energy_port": null})
        };
        json!({
            "twin": "ems", "class": "C", "component_name": "EMS", "config_class": "CC",
            "config": {}, "seconds_per_timestep": 900,
            "input_names": ["A", "B", "PV2", "PV1"], "connected_inputs": [true, true, true, true],
            "output_names": ["T1", "T2"],
            "dynamic_inputs": [
                input("A", "ZComponent", "Power", 2, &[BATTERY_TAG, ELECTRICITY_CONSUMPTION_EMS_CONTROLLED_TAG]),
                input("B", "AComponent", "Power", 1, &[ELECTRICITY_CONSUMPTION_EMS_CONTROLLED_TAG]),
                input("PV2", "ZPV", "ElectricityOutput", 999, &[ELECTRICITY_PRODUCTION_TAG]),
                input("PV1", "APV", "ElectricityOutput", 999, &[ELECTRICITY_PRODUCTION_TAG])
            ],
            "dynamic_outputs": [
                {"field_name": "T1", "load_type": LoadTypes::Electricity.name(), "unit": Units::Watt.name(),
                 "weight": 1, "tags": [ELECTRICITY_TARGET_TAG], "source_component_class": null,
                 "name_prefix": null, "grown_by_a_default_connection": false},
                {"field_name": "T2", "load_type": LoadTypes::Electricity.name(), "unit": Units::Watt.name(),
                 "weight": 2, "tags": [BATTERY_TAG, ELECTRICITY_TARGET_TAG], "source_component_class": null,
                 "name_prefix": null, "grown_by_a_default_connection": false}
            ],
            "input_sources": [port("ZComponent"), port("AComponent"),
                {"source_object_name": "ZPV", "source_field_name": "ElectricityOutput",
                 "load_type": LoadTypes::Electricity.name(), "unit": Units::Watt.name(), "energy_port": null},
                {"source_object_name": "APV", "source_field_name": "ElectricityOutput",
                 "load_type": LoadTypes::Electricity.name(), "unit": Units::Watt.name(), "energy_port": null}],
            "simulation_parameters": {
                "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
                "seconds_per_timestep": 900, "year": 2021, "timesteps": 96, "country": "DE",
                "weather_year": null, "part_load_above_seconds": 600.0, "surplus_control": true,
                "multiple_buildings": false
            },
            "attributes": {}, "state_paths": [], "state_types": {}
        })
    }

    /// The summation order is by weight, then source name, then source output; a channel is a subset query.
    #[test]
    fn channel_inputs_are_sorted_by_the_shared_order_key() {
        let value = wired_value();
        let handover = Handover::parse(&value.to_string()).expect("a hand-over");
        let wired = WiredPorts::from_handover(&handover).expect("bound ports");
        let production: Vec<&str> = get_channel_inputs(&wired, PRODUCTION_CHANNEL)
            .expect("production")
            .iter()
            .map(|element| element.port.name)
            .collect();
        assert_eq!(production, ["PV1", "PV2"]);
        let controlled: Vec<&str> = get_channel_inputs(&wired, CONSUMPTION_CONTROLLED_CHANNEL)
            .expect("controlled")
            .iter()
            .map(|element| element.port.name)
            .collect();
        assert_eq!(controlled, ["B", "A"], "weight ranks before the source name");
        let battery: Vec<&str> = get_channel_inputs(&wired, STORAGE_CHANNEL)
            .expect("storage")
            .iter()
            .map(|element| element.port.name)
            .collect();
        assert_eq!(battery, ["A"], "a channel's tags are a subset of a feed's");
        assert_eq!(wired.source_name(&wired.inputs[0]), Some("ZComponent"));
    }

    /// An output lookup matches its weight and every searched tag, in creation order.
    #[test]
    fn all_dynamic_outputs_match_weight_and_tags() {
        let value = wired_value();
        let handover = Handover::parse(&value.to_string()).expect("a hand-over");
        let wired = WiredPorts::from_handover(&handover).expect("bound ports");
        let one: Vec<&str> = get_all_dynamic_outputs(&wired, &[ELECTRICITY_TARGET_TAG], 1)
            .iter()
            .map(|element| element.port.name)
            .collect();
        assert_eq!(one, ["T1"]);
        let both = get_all_dynamic_outputs(&wired, &[BATTERY_TAG, ELECTRICITY_TARGET_TAG], 2);
        assert_eq!(both.len(), 1);
        assert_eq!(both[0].port.name, "T2");
        assert!(get_all_dynamic_outputs(&wired, &[ELECTRICITY_TARGET_TAG], 3).is_empty());
        assert_eq!(get_channel("no_such_channel").expect_err("unknown key").class_name, "ChannelDeclarationError");
    }
}
