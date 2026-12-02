//! `ElectricityMeter.__init__`'s declaration (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead
//! 4fhq.72): what the constructor adds to the component from its realized configuration and the run's simulation
//! parameters alone.
//!
//! Python's `__init__` (`hisim/components/electricity_meter.py`) adds no input and no static default connection. It
//! adds twelve `ComponentOutput`s, all electricity in W or Wh; when `lt.DistrictNames.is_district` of the
//! configuration's `component_id.building` holds, it inserts two more after the third output, both flagged with
//! `lt.ComponentType.BUILDINGS` among their postprocessing flags. Every output leaves `energy_port` and
//! `source_component_class` at `hisim/component.py`'s defaults, and no output's flags contribute another
//! `ComponentType`: the flow tags and `DISPLAY_IN_WEBTOOL` entries are not component types. The lifecycle costs and
//! the run's step length decide no port.
//!
//! `ElectricityMeter` inherits `DynamicComponent` and `cp.MeterComponent`: `Component.__init__` starts the input,
//! output and `default_connections` registries empty; `DynamicComponent.__init__` starts `dynamic_default_connections`
//! empty and `my_component_outputs` empty, so the meter publishes no dispatch signal. Its `CHANNELS` and the
//! inherited `resolve_dynamic_connections` make it an aggregator, whose `feed_rule` is the class's own
//! `default_connections_for`: the registry for a participant's class, then every electricity port of a role in
//! `FLOW_TAG_OF_ROLE`, at the monitored-only weight, never from the meter itself. The class inherits
//! `DynamicComponent.resolve_dynamic_connections` unchanged, so it adds no `carrier_check`.
//!
//! A declaration is given only after the configuration is read with [`Fields`]: a configuration `ElectricityMeter`
//! `__init__` refuses is refused with Python's exception class.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{ComponentType, LoadTypes, Units};
use hisim_component::{Declaration, DeclaredChannel, DeclaredOutput, FeedRule, Fields, Refusal, SimulationParameters};

use crate::dynamic_component::{DynamicConnectionChannel, CHANNELS, FLOW_TAG_OF_ROLE};
use crate::electricity_meter::ElectricityMeterConfig;
use crate::ports;

/// `ElectricityMeter.get_classname`: the class's `__name__`.
const CLASS_NAME: &str = "ElectricityMeter";
/// `ElectricityMeter.get_full_classname`: `__module__ + "." + __name__`.
pub const FULL_CLASS_NAME: &str = "hisim.components.electricity_meter.ElectricityMeter";
/// `ComponentKinds.of(ElectricityMeter).__name__`: the class inherits `MeterComponent` and no other kind base.
const KIND: &str = "MeterComponent";

/// The twelve `add_output` calls of `ElectricityMeter.__init__`, in Python's order, with the two district outputs
/// inserted after the third where `lt.DistrictNames.is_district(config.component_id.building)` creates them.
fn declared_outputs(is_district: bool) -> Vec<DeclaredOutput> {
    let watt = |name: &str| DeclaredOutput::new(name, LoadTypes::Electricity, Units::Watt);
    let watt_hour = |name: &str| DeclaredOutput::new(name, LoadTypes::Electricity, Units::WattHour);
    let mut outputs = vec![
        watt(ports::ELECTRICITY_TO_GRID_IN_WATT),
        watt(ports::ELECTRICITY_FROM_GRID_IN_WATT),
        watt(ports::ELECTRICITY_PRODUCTION_IN_WATT),
    ];
    if is_district {
        let buildings = [ComponentType::Buildings];
        outputs.push(watt(ports::SURPLUS_UNUSED_FROM_BUILDING_EMS_OUTPUT).with_component_types(&buildings));
        outputs.push(watt(ports::ELECTRICITY_CONSUMPTION_OF_BUILDINGS_IN_WATT).with_component_types(&buildings));
    }
    outputs.extend([
        watt(ports::ELECTRICITY_CONSUMPTION_IN_WATT),
        watt(ports::ELECTRICITY_AVAILABLE),
        watt_hour(ports::ELECTRICITY_TO_AND_FROM_GRID),
        watt_hour(ports::ELECTRICITY_TO_GRID).displayed_in_webtool(),
        watt_hour(ports::ELECTRICITY_FROM_GRID).displayed_in_webtool(),
        watt_hour(ports::ELECTRICITY_CONSUMPTION),
        watt_hour(ports::ELECTRICITY_PRODUCTION),
        watt_hour(ports::CUMULATIVE_ELECTRICITY_CONSUMPTION),
        watt_hour(ports::CUMULATIVE_ELECTRICITY_PRODUCTION),
    ]);
    outputs
}

/// `sorted(tag_name(tag) for tag in channel.tags)`, as `constructed_system.channel_entry` writes a channel's tags.
fn sorted_tag_names(tags: &[&str]) -> Vec<String> {
    let mut names: Vec<String> = tags.iter().map(|tag| (*tag).to_string()).collect();
    names.sort();
    names
}

/// One `DynamicConnectionChannel`, as `tests/rust_references/constructed_system.py`'s `channel_entry` writes it.
fn declared_channel(channel: &DynamicConnectionChannel) -> DeclaredChannel {
    DeclaredChannel {
        key: channel.key.to_string(),
        tags: sorted_tag_names(channel.tags),
        load_type: channel.load_type.name().to_string(),
        unit: channel.unit.name().to_string(),
        unit_value: channel.unit.value().to_string(),
        dispatch: channel.dispatch.name().to_string(),
        dispatch_tags: sorted_tag_names(channel.dispatch_tags),
    }
}

/// `ElectricityMeter.FLOW_TAG_OF_ROLE`, as `declarations.feed_rule_of` writes it: a flow tag by its role's name.
fn declared_flow_tags() -> BTreeMap<String, String> {
    FLOW_TAG_OF_ROLE.iter().map(|(role, tag)| (role.name().to_string(), tag.qualified_name().to_string())).collect()
}

/// `Component::declare` for `ElectricityMeterTwin`: state the ports Python's `__init__` declares.
///
/// The realized configuration is read with [`Fields`] by [`ElectricityMeterConfig::from_fields`]; only the
/// configuration's district building changes what the constructor declares. The run's simulation parameters decide
/// no port, but a whole component declares from them just as it builds from them. Python's constructor makes no
/// other check before it adds its outputs, so an unreadable configuration is the one refusal.
///
/// # Errors
/// A `ValueError` refusal for a missing or mistyped configuration field, as Python's constructor refuses it.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let meter = ElectricityMeterConfig::from_fields(config)?;
    Ok(Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: Vec::new(),
        outputs: declared_outputs(meter.is_district()),
        default_connections: BTreeMap::new(),
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::ElectricityPorts { flow_tag_of_role: declared_flow_tags() },
        aggregator: true,
        channels: CHANNELS.iter().map(declared_channel).collect(),
        published_signals: Vec::new(),
        carrier_check: None,
    })
}

#[cfg(test)]
mod tests {
    use hisim_component::channels::DispatchRule;
    use hisim_component::declaration::MONITORED_ONLY_WEIGHT;
    use hisim_component::loadtypes::{DistrictNames, EnergyBalanceCarrier, EnergyRole, InandOutputType};
    use hisim_component::{Component, EnergyPortDeclaration, Handover, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::dynamic_component::PRODUCTION_CHANNEL;
    use crate::ports::{
        ELECTRICITY_CONSUMPTION_IN_WATT, ELECTRICITY_CONSUMPTION_OF_BUILDINGS_IN_WATT,
        SURPLUS_UNUSED_FROM_BUILDING_EMS_OUTPUT,
    };

    /// A real whole hand-over of a 900 s household meter, as Python writes it.
    const EXAMPLE: &str = include_str!("handover_example.json");

    /// The example's realized configuration and simulation parameters, the two things `declare` reads.
    fn example() -> (Fields, SimulationParameters) {
        let handover = Handover::parse(EXAMPLE).expect("a whole hand-over");
        let parameters = handover.parameters().expect("parameters").clone();
        (handover.config, parameters)
    }

    /// The example's configuration with some of its realized values changed.
    fn config_with(edits: impl FnOnce(&mut Value)) -> Fields {
        let handover: Value = serde_json::from_str(EXAMPLE).expect("the example is JSON");
        let mut config = handover["config"].clone();
        edits(&mut config);
        serde_json::from_value(config).expect("a configuration object")
    }

    /// The declaration of a readable configuration, or the panic of a test that expects one.
    fn declared(config: &Fields, parameters: &SimulationParameters) -> Declaration {
        <crate::ElectricityMeterTwin as Component>::declare(config, parameters).expect("a declaration")
    }

    /// One declared output, by its Python field name.
    fn output<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredOutput {
        declaration.outputs.iter().find(|output| output.field_name == name).expect("a declared output")
    }

    /// The declaration names exactly the ports the step binds, each with its unit's symbol and no port that an
    /// electricity meter does not declare: no energy port, no dynamic participant and no component type.
    #[test]
    fn the_declared_outputs_are_the_step_s_outputs_with_their_unit_symbols() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let handover = Handover::parse(EXAMPLE).expect("a whole hand-over");
        let names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
        let step_names: Vec<&str> = handover.output_names.iter().map(String::as_str).collect();
        assert_eq!(names, step_names, "the declaration keeps Python's order");
        assert!(declaration.inputs.is_empty(), "a meter's inputs grow with the wiring");
        for port in &declaration.outputs {
            let symbol = Units::from_wire(&port.unit).map(Units::value);
            assert_eq!(Some(port.unit_value.as_str()), symbol, "{} names its unit's symbol", port.field_name);
            assert_eq!(port.load_type, LoadTypes::Electricity.name());
            assert!(port.energy_port.is_none(), "{} publishes a reading, not an energy port", port.field_name);
            assert!(port.source_component_class.is_none(), "{} stands for no participant", port.field_name);
            assert!(port.component_types().is_empty(), "{} is not flagged with a component type", port.field_name);
        }
        assert_eq!(
            output(&declaration, ports::ELECTRICITY_TO_AND_FROM_GRID).unit,
            Units::WattHour.name(),
            "the W/Wh split is the constructor's, not the step's"
        );
    }

    /// Only one of Python's five district values creates the two building outputs, and it puts them where
    /// `__init__` creates them; a plain building, an enum member's name and another case create neither.
    #[test]
    fn a_district_building_alone_declares_the_two_building_outputs() {
        let (config, parameters) = example();
        let household = declared(&config, &parameters);
        for &district in DistrictNames::MEMBERS {
            let config = config_with(|value| value["component_id"]["building"] = json!(district.value()));
            let declaration = declared(&config, &parameters);
            let names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
            assert_eq!(names.len(), household.outputs.len() + 2, "{} adds two outputs", district.value());
            assert_eq!(names[3], SURPLUS_UNUSED_FROM_BUILDING_EMS_OUTPUT);
            assert_eq!(names[4], ELECTRICITY_CONSUMPTION_OF_BUILDINGS_IN_WATT);
            for name in [SURPLUS_UNUSED_FROM_BUILDING_EMS_OUTPUT, ELECTRICITY_CONSUMPTION_OF_BUILDINGS_IN_WATT] {
                assert_eq!(
                    output(&declaration, name).component_types(),
                    [ComponentType::Buildings.qualified_name()],
                    "{name} carries the buildings' type"
                );
            }
            assert!(output(&declaration, ELECTRICITY_CONSUMPTION_IN_WATT).component_types().is_empty());
        }
        for building in ["BUI1", "DISTRICT", "district"] {
            let config = config_with(|value| value["component_id"]["building"] = json!(building));
            assert_eq!(declared(&config, &parameters).outputs, household.outputs, "{building} declares the same ports");
        }
    }

    /// `ElectricityMeter` is a meter and an aggregator: it registers no default wiring or dispatch signal, publishes
    /// no named input, and reads a participant by its electricity ports rather than by class alone.
    #[test]
    fn an_aggregating_meter_declares_no_named_wiring_but_a_port_reading_rule() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.class_name, CLASS_NAME);
        assert_eq!(declaration.full_class_name, FULL_CLASS_NAME);
        assert_eq!(declaration.kind, KIND);
        assert!(declaration.default_connections.is_empty());
        assert!(declaration.default_feeds.is_empty());
        assert!(declaration.published_signals.is_empty());
        assert!(declaration.carrier_check.is_none());
        assert!(declaration.aggregator);
        assert_eq!(
            declaration.feed_rule,
            FeedRule::ElectricityPorts {
                flow_tag_of_role: BTreeMap::from([
                    (
                        EnergyRole::Consumption.name().to_string(),
                        InandOutputType::ElectricityConsumptionUncontrolled.qualified_name().to_string()
                    ),
                    (
                        EnergyRole::Production.name().to_string(),
                        InandOutputType::ElectricityProduction.qualified_name().to_string()
                    )
                ])
            }
        );
    }

    /// Every declared channel is one the step can look up, and carries the load type, unit, dispatch rule and tags
    /// `ElectricityMeter.CHANNELS` gives it; a channel that forbids dispatch names no dispatch tag.
    #[test]
    fn the_declared_channels_are_the_channels_the_step_reads() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.channels.len(), CHANNELS.len());
        for (entry, channel) in declaration.channels.iter().zip(CHANNELS.iter()) {
            assert_eq!(entry.key, channel.key);
            assert!(crate::dynamic_component::get_channel(&entry.key).is_ok(), "{} is a declared key", entry.key);
            assert_eq!(entry.tags, sorted_tag_names(channel.tags));
            assert_eq!(entry.load_type, channel.load_type.name());
            assert_eq!(entry.unit, channel.unit.name());
            assert_eq!(entry.unit_value, channel.unit.value());
            assert_eq!(entry.dispatch, DispatchRule::Forbidden.name());
            assert!(entry.dispatch_tags.is_empty(), "a meter sends no signal back");
        }
        let production = &declaration.channels[0];
        assert_eq!(production.key, PRODUCTION_CHANNEL);
        assert_eq!(production.tags, [InandOutputType::ElectricityProduction.qualified_name()]);
    }

    /// The rule reads every electricity port of a role `FLOW_TAG_OF_ROLE` knows, with the output's component types
    /// before the role's flow tag, at the monitored-only weight; another carrier, an unread role and the meter
    /// itself give nothing.
    #[test]
    fn the_feed_rule_reads_electricity_ports_and_never_the_meter_itself() {
        let (config, parameters) = example();
        let target = declared(&config, &parameters);
        let electricity = EnergyBalanceCarrier::Electricity;
        let mut source = target.clone();
        source.class_name = "PVSystem".to_string();
        source.outputs = vec![
            DeclaredOutput::new("ElectricityOutput", LoadTypes::Electricity, Units::Watt)
                .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Production, electricity))
                .with_component_types(&[ComponentType::Pv]),
            DeclaredOutput::new("Heat", LoadTypes::Electricity, Units::Watt)
                .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat)),
            DeclaredOutput::new("Loss", LoadTypes::Electricity, Units::Watt)
                .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Loss, electricity)),
            DeclaredOutput::new("State", LoadTypes::Electricity, Units::Watt),
        ];
        let feeds = target.feeds_from(&source, false);
        assert_eq!(feeds.len(), 1, "only the electricity production port is read");
        assert_eq!(feeds[0].source_output, "ElectricityOutput");
        assert_eq!(feeds[0].source_class_name, "PVSystem");
        assert_eq!(
            feeds[0].tags,
            [ComponentType::Pv.qualified_name(), InandOutputType::ElectricityProduction.qualified_name()]
        );
        assert_eq!(feeds[0].weight, MONITORED_ONLY_WEIGHT);
        assert_eq!(feeds[0].load_type, LoadTypes::Electricity.name());
        assert_eq!(feeds[0].unit, Units::Watt.name());
        assert!(feeds[0].energy_port.is_none());
        assert!(target.feeds_from(&target, true).is_empty(), "the meter never reads itself");
    }

    /// The lifecycle costs and the run's resolution change no port; only the district building does.
    #[test]
    fn no_cost_or_run_parameter_changes_a_port() {
        let (config, parameters) = example();
        let baseline = declared(&config, &parameters);
        let priced = config_with(|value| {
            value["investment_costs_in_euro"] = json!(123.0);
            value["device_co2_footprint_in_kg"] = json!(4.0);
            value["component_id"]["unit"] = json!("APT2");
        });
        assert_eq!(declared(&priced, &parameters), baseline, "costs and a sub-unit decide no port");
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&config, &shorter), baseline, "a 60 s run declares the same ports");
    }

    /// Every configuration the constructor cannot read is refused with Python's `ValueError`: a missing identity,
    /// a missing or mistyped identity field and a mistyped lifecycle cost.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters) = example();
        let mut refused = vec![config_with(|value| {
            value.as_object_mut().expect("an object").remove("component_id");
        })];
        for (key, value) in [("name", json!(17)), ("building", json!(17)), ("unit", json!(17))] {
            refused.push(config_with(|config| config["component_id"][key] = value));
        }
        refused.push(config_with(|config| {
            config["component_id"].as_object_mut().expect("an object").remove("name");
        }));
        refused.push(config_with(|config| config["lifetime_in_years"] = json!("ten")));
        refused.push(config_with(|config| {
            config.as_object_mut().expect("an object").remove("investment_costs_in_euro");
        }));
        for config in &refused {
            let error =
                <crate::ElectricityMeterTwin as Component>::declare(config, &parameters).expect_err("a refusal");
            assert_eq!(error.class_name, "ValueError", "{error}");
        }
    }
}
