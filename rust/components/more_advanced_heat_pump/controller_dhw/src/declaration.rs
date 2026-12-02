//! `MoreAdvancedHeatPumpHPLibControllerDHW.__init__`'s declaration: what the constructor adds to an L1 controller
//! from its realized configuration and the run's simulation parameters alone (`hisim_component::Declaration`).
//!
//! `Component.__init__` starts with empty input, output and default-connection registries. `ExplicitStateController`
//! adds no port either: its `__init__` only calls `initial_state`, which reads `t_max` from the configuration;
//! `L1ControllerComponent` is a kind marker that adds no attribute. `__init__` itself declares three inputs (the
//! tank's start-of-step temperature mandatory, the energy manager's raise and the space-heating controller's state
//! optional), three outputs (plain control signals: no `EnergyPort`, no `ComponentType` postprocessing flag and no
//! dynamic participant's identity) and then three `add_default_connections` calls, in Python's order: the tank's
//! start-of-step temperature from `SimpleDHWStorage`, the raise from `L2GenericEnergyManagementSystem` and
//! `State_SH` from `MoreAdvancedHeatPumpHPLibControllerSpaceHeating`. `OutputAggregation.NONE` on `StateDHW` and the
//! outputs' descriptions are postprocessing metadata, no part of a declaration.
//!
//! The class is no `DynamicComponent` and no aggregator: it declares no default feed, no channel, no published
//! signal and no carrier check, and `feed_rule_of` gives `by_class`. `Component.__init__`'s central sizing check
//! finds nothing to refuse because `MoreAdvancedHeatPumpHPLibControllerDHWConfig` declares no `sized_field`; the
//! configuration's `__post_init__` refuses a charge end outside the band or priority times that cannot bound a
//! charge, with Python's `ValueError`, before any port is declared. Its five fields and the run's step length shape
//! the step's decision and its initial state, not one port, connection or feed, so every realized configuration
//! declares the same interface. A configuration the constructor refuses cannot declare a system.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::{
    default_connections, Declaration, DeclaredInput, DeclaredOutput, DefaultConnectionGroup, FeedRule, Fields, Refusal,
    SimulationParameters,
};

use crate::controller_dhw::{DhwControllerConfig, COMPONENT_ID_FIELD, NAME_FIELD};
use crate::ports;

/// `MoreAdvancedHeatPumpHPLibControllerDHW.get_classname()`: the class's `__name__`.
const CLASS_NAME: &str = "MoreAdvancedHeatPumpHPLibControllerDHW";
/// `MoreAdvancedHeatPumpHPLibControllerDHW.get_full_classname()`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str =
    "hisim.components.more_advanced_heat_pump.controller_dhw.MoreAdvancedHeatPumpHPLibControllerDHW";
/// `ComponentKinds.of(MoreAdvancedHeatPumpHPLibControllerDHW).__name__`: the class inherits
/// `L1ControllerComponent` beside `ExplicitStateController`, and no other kind base.
const KIND: &str = "L1ControllerComponent";

/// The source classes and output field names of `__init__`'s three `add_default_connections` calls, each spelled
/// once. A class name is the source's `get_classname()`, an output name a class attribute of that source.
mod source {
    /// `simple_water_storage.SimpleDHWStorage.get_classname()`.
    pub const SIMPLE_DHW_STORAGE: &str = "SimpleDHWStorage";
    /// `SimpleDHWStorage.WaterTemperatureAtStartOfStepInCelsius`: the tank's start-of-step temperature.
    pub const WATER_TEMPERATURE_AT_START_OF_STEP: &str = "WaterTemperatureAtStartOfStepInCelsius";

    /// `controller_l2_energy_management_system.L2GenericEnergyManagementSystem.get_classname()`.
    pub const ENERGY_MANAGEMENT_SYSTEM: &str = "L2GenericEnergyManagementSystem";
    /// `L2GenericEnergyManagementSystem.DomesticHotWaterStorageTemperatureModifier`.
    pub const DOMESTIC_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER: &str = "DomesticHotWaterStorageTemperatureModifier";

    /// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname()` of
    /// `hisim/components/more_advanced_heat_pump/controller_space_heating.py`.
    pub const SPACE_HEATING_CONTROLLER: &str = "MoreAdvancedHeatPumpHPLibControllerSpaceHeating";
    /// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH`.
    pub const STATE_SH: &str = "State_SH";
}

/// `get_default_connections_from_simple_dhw_storage`: the tank's start-of-step temperature, in °C.
const DHW_STORAGE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::SIMPLE_DHW_STORAGE,
    connections: &[(source::WATER_TEMPERATURE_AT_START_OF_STEP, ports::WATER_TEMPERATURE_INPUT)],
};

/// `get_default_connections_from_energy_management_system`: the raise of the hot-water set temperature, in K.
const ENERGY_MANAGEMENT_SYSTEM_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::ENERGY_MANAGEMENT_SYSTEM,
    connections: &[(source::DOMESTIC_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER, ports::DHW_STORAGE_TEMPERATURE_MODIFIER)],
};

/// `get_default_connections_from_space_heating_controller`: whether space heating asks for the machine.
const SPACE_HEATING_CONTROLLER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::SPACE_HEATING_CONTROLLER,
    connections: &[(source::STATE_SH, ports::SPACE_HEATING_STATE)],
};

/// `__init__`'s three `add_default_connections` calls, in Python's order.
const DEFAULT_CONNECTION_GROUPS: [DefaultConnectionGroup; 3] =
    [DHW_STORAGE_GROUP, ENERGY_MANAGEMENT_SYSTEM_GROUP, SPACE_HEATING_CONTROLLER_GROUP];

/// `__init__`'s three `add_input` calls, in Python's order.
///
/// Only the tank's temperature is mandatory: a setup without an energy manager or a space-heating controller leaves
/// the other two unconnected, so the step reads 0 there. No input asks for `allow_unconnected_mandatory`.
fn declared_inputs() -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(ports::WATER_TEMPERATURE_INPUT, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(ports::DHW_STORAGE_TEMPERATURE_MODIFIER, LoadTypes::Temperature, Units::Celsius, false),
        DeclaredInput::new(ports::SPACE_HEATING_STATE, LoadTypes::Any, Units::Any, false),
    ]
}

/// `__init__`'s three `add_output` calls, in Python's order.
///
/// All three are control signals the controller decides, not quantities of the energy balance: none carries an
/// energy port, a postprocessing `ComponentType` or the identity of a dynamic participant.
fn declared_outputs() -> Vec<DeclaredOutput> {
    vec![
        DeclaredOutput::new(ports::STATE_DHW, LoadTypes::Any, Units::Any),
        DeclaredOutput::new(ports::SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::CHARGES_WITHOUT_RAISE, LoadTypes::Any, Units::Binary),
    ]
}

/// The declaration every realized configuration of this class gives.
fn declared() -> Declaration {
    Declaration {
        class_name: CLASS_NAME.to_owned(),
        full_class_name: FULL_CLASS_NAME.to_owned(),
        kind: KIND.to_owned(),
        inputs: declared_inputs(),
        outputs: declared_outputs(),
        default_connections: default_connections(DEFAULT_CONNECTION_GROUPS),
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::ByClass,
        aggregator: false,
        channels: Vec::new(),
        published_signals: Vec::new(),
        carrier_check: None,
    }
}

/// `Component::declare` for `HeatPumpControllerDhwTwin`: state exactly what Python's `__init__` declares.
///
/// Python's `__init__` reads the configuration's identity through `get_component_name` before it calls
/// `super().__init__`; the configuration's `__post_init__` has already checked its five fields. [`Fields`] is the one
/// reader here (the configuration has no enum field: five floats and a `ComponentID`), so a missing or mistyped
/// field is refused rather than defaulted, and an invalid charge end or pair of priority times keeps Python's
/// `ValueError`. `Component.__init__`'s unresolved-sized-field check has no field to check: the configuration
/// declares none. The run's simulation parameters decide no port, feed or connection, but a whole component
/// declares from them just as it builds from them.
///
/// # Errors
/// A `ValueError` refusal for a missing or mistyped configuration field, or a charge end or pair of priority times
/// the configuration's `__post_init__` refuses.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let identity = config.fields(COMPONENT_ID_FIELD)?;
    let _component_name = identity.str(NAME_FIELD)?;
    let _config = DhwControllerConfig::from_fields(config)?;
    Ok(declared())
}

#[cfg(test)]
mod tests {
    use hisim_component::{Component, Handover, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::controller_dhw::{
        CHARGE_END_FIELD, MAXIMUM_PRIORITY_TIME_FIELD, SPACE_HEATING_INTERVAL_FIELD, T_MAX_FIELD, T_MIN_FIELD,
    };
    use crate::ports::{ControllerDhwInputs, ControllerDhwOutputs};
    use crate::HeatPumpControllerDhwTwin;

    /// A real whole hand-over of a 900 s hot-water controller with the 40/60 °C band, as Python writes it.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The example's realized configuration and simulation parameters, the two things `declare` reads.
    fn example() -> (Fields, SimulationParameters) {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let parameters = handover.parameters().expect("a whole hand-over").clone();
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
        <HeatPumpControllerDhwTwin as Component>::declare(config, parameters).expect("a declaration")
    }

    /// One declared input, by its Python field name.
    fn input<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredInput {
        declaration.inputs.iter().find(|port| port.field_name == name).expect("a declared input")
    }

    /// Catches a port out of Python's creation order, a spelling that drifts from the one the step binds, a unit
    /// symbol that no longer belongs to its member, or a mandatory flag that stops following `add_input`.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_quantities() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = ControllerDhwInputs::bind(&handover).expect("the step's inputs bind");
        let outputs = ControllerDhwOutputs::bind(&handover).expect("the step's outputs bind");
        let input_names: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
        assert_eq!(
            input_names,
            [
                inputs.water_temperature_input.name,
                inputs.storage_temperature_modifier.name,
                inputs.space_heating_state.name
            ]
        );
        let output_names: Vec<&str> = declaration.outputs.iter().map(|port| port.field_name.as_str()).collect();
        assert_eq!(
            output_names,
            [
                outputs.state_dhw.name,
                outputs.supply_temperature_set_for_dhw_in_celsius.name,
                outputs.charges_without_raise.name
            ]
        );

        assert!(input(&declaration, ports::WATER_TEMPERATURE_INPUT).mandatory);
        assert!(!input(&declaration, ports::DHW_STORAGE_TEMPERATURE_MODIFIER).mandatory);
        assert!(!input(&declaration, ports::SPACE_HEATING_STATE).mandatory);
        for port in &declaration.inputs {
            assert!(!port.allow_unconnected_mandatory, "{} may not stay unwired", port.field_name);
            assert_eq!(Some(port.unit_value.as_str()), Units::from_wire(&port.unit).map(Units::value));
            assert!(LoadTypes::from_wire(&port.load_type).is_some(), "{} names no load type", port.field_name);
        }
        assert_eq!(input(&declaration, ports::WATER_TEMPERATURE_INPUT).load_type, LoadTypes::Temperature.name());
        assert_eq!(input(&declaration, ports::WATER_TEMPERATURE_INPUT).unit, Units::Celsius.name());
        assert_eq!(input(&declaration, ports::DHW_STORAGE_TEMPERATURE_MODIFIER).unit, Units::Celsius.name());
        assert_eq!(input(&declaration, ports::SPACE_HEATING_STATE).load_type, LoadTypes::Any.name());
        assert_eq!(input(&declaration, ports::SPACE_HEATING_STATE).unit, Units::Any.name());

        assert_eq!(declaration.outputs[0].load_type, LoadTypes::Any.name());
        assert_eq!(declaration.outputs[0].unit, Units::Any.name());
        assert_eq!(declaration.outputs[1].load_type, LoadTypes::Temperature.name());
        assert_eq!(declaration.outputs[1].unit, Units::Celsius.name());
        assert_eq!(declaration.outputs[2].load_type, LoadTypes::Any.name());
        assert_eq!(declaration.outputs[2].unit, Units::Binary.name());
        for port in &declaration.outputs {
            assert_eq!(Some(port.unit_value.as_str()), Units::from_wire(&port.unit).map(Units::value));
            assert!(LoadTypes::from_wire(&port.load_type).is_some(), "{} names no load type", port.field_name);
        }
    }

    /// Catches an output given an energy port, a component type or another class's identity although Python's
    /// `add_output` calls declare plain control signals.
    #[test]
    fn every_output_is_a_plain_control_signal() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        for output in &declaration.outputs {
            assert!(output.energy_port.is_none(), "{} declares no energy port", output.field_name);
            assert!(output.component_types().is_empty(), "{} carries no component type", output.field_name);
            assert!(output.source_component_class.is_none(), "{} stands for no other class", output.field_name);
        }
    }

    /// Catches a default connection whose target is no declared input, a source class or output that stops naming
    /// the Python source, or a group out of `__init__`'s order; each of the three calls registers one connection.
    #[test]
    fn every_default_connection_fills_a_declared_input_from_its_source_s_output() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let input_names: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
        assert_eq!(declaration.default_connections.len(), DEFAULT_CONNECTION_GROUPS.len());
        let expected: [(&str, (&str, &str)); 3] = [
            (source::SIMPLE_DHW_STORAGE, (source::WATER_TEMPERATURE_AT_START_OF_STEP, ports::WATER_TEMPERATURE_INPUT)),
            (
                source::ENERGY_MANAGEMENT_SYSTEM,
                (source::DOMESTIC_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER, ports::DHW_STORAGE_TEMPERATURE_MODIFIER),
            ),
            (source::SPACE_HEATING_CONTROLLER, (source::STATE_SH, ports::SPACE_HEATING_STATE)),
        ];
        for (group, (class_name, pair)) in DEFAULT_CONNECTION_GROUPS.into_iter().zip(expected) {
            assert_eq!(group.source_class, class_name);
            assert_eq!(group.connections.len(), 1, "{class_name} registers one connection");
            assert_eq!(group.connections[0], pair);
            let connections = declaration.default_connections.get(class_name).expect("a connection group");
            assert_eq!(connections.len(), 1, "{class_name} registers one connection");
            assert_eq!(connections[0].source_output, pair.0);
            assert_eq!(connections[0].target_input, pair.1);
            assert!(input_names.contains(&connections[0].target_input.as_str()));
        }
        let mut keys: Vec<&str> = declaration.default_connections.keys().map(String::as_str).collect();
        keys.sort_unstable();
        let mut source_classes =
            [source::SIMPLE_DHW_STORAGE, source::ENERGY_MANAGEMENT_SYSTEM, source::SPACE_HEATING_CONTROLLER];
        source_classes.sort_unstable();
        assert_eq!(keys, source_classes, "every source class registers its own group");
    }

    /// Catches an L1 controller described as dynamic or aggregating: it declares no feed, channel, signal or
    /// carrier check, and the by-class rule reads an empty registry even from the controller itself.
    #[test]
    fn an_l1_controller_declares_no_dynamic_parts() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.class_name, CLASS_NAME);
        assert_eq!(declaration.full_class_name, FULL_CLASS_NAME);
        assert_eq!(declaration.kind, KIND);
        assert!(declaration.default_feeds.is_empty());
        assert_eq!(declaration.feed_rule, FeedRule::ByClass);
        assert!(!declaration.aggregator);
        assert!(declaration.channels.is_empty());
        assert!(declaration.published_signals.is_empty());
        assert!(declaration.carrier_check.is_none());
        assert!(declaration.feeds_from(&declaration, true).is_empty(), "the empty registry is read even from itself");
    }

    /// Catches a declaration that wrongly changes with the hysteresis band, the priority times, the identity or
    /// the run's resolution: those decide the step, not a single port or connection.
    #[test]
    fn neither_the_configuration_nor_the_resolution_changes_the_declaration() {
        let (config, parameters) = example();
        let baseline = declared(&config, &parameters);
        let narrow = config_with(|config| {
            config[T_MIN_FIELD] = json!(45.0);
            config[T_MAX_FIELD] = json!(55.0);
            config[CHARGE_END_FIELD] = json!(9.9);
            config[MAXIMUM_PRIORITY_TIME_FIELD] = json!(0.0);
            config[SPACE_HEATING_INTERVAL_FIELD] = json!(0.0);
            config[COMPONENT_ID_FIELD][NAME_FIELD] = json!("AnotherDHWController");
        });
        assert_eq!(declared(&narrow, &parameters), baseline, "another band and no priority limit declare the same");
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&config, &shorter), baseline, "a 60 s run declares the same ports");
    }

    /// Catches a configuration Python's constructor refuses that declares a system anyway: the identity, each of
    /// the five fields, a charge end outside the band and every invalid pair of priority times keep `ValueError`.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters) = example();
        let mut cases: Vec<Fields> = Vec::new();
        for field in
            [T_MIN_FIELD, T_MAX_FIELD, CHARGE_END_FIELD, MAXIMUM_PRIORITY_TIME_FIELD, SPACE_HEATING_INTERVAL_FIELD]
        {
            cases.push(config_with(|config| config[field] = Value::Null));
            cases.push(config_with(|config| config[field] = json!("not a number")));
            cases.push(config_with(|config| {
                config.as_object_mut().expect("a configuration object").remove(field);
            }));
        }
        for (field, value) in [
            (CHARGE_END_FIELD, json!(0.0)),
            (CHARGE_END_FIELD, json!(20.0)),
            (MAXIMUM_PRIORITY_TIME_FIELD, json!(-1.0)),
            (SPACE_HEATING_INTERVAL_FIELD, json!(0.0)),
        ] {
            cases.push(config_with(|config| config[field] = value));
        }
        cases.push(config_with(|config| {
            config.as_object_mut().expect("a configuration object").remove(COMPONENT_ID_FIELD);
        }));
        for config in &cases {
            let error = <HeatPumpControllerDhwTwin as Component>::declare(config, &parameters)
                .expect_err("a refused configuration");
            assert_eq!(error.class_name, "ValueError", "{error}");
        }
    }

    /// Catches a twin that still uses `Component`'s refusing default instead of forwarding its class's declaration.
    #[test]
    fn the_twin_forwards_the_declaration() {
        let (config, parameters) = example();
        assert_eq!(
            <HeatPumpControllerDhwTwin as Component>::declare(&config, &parameters).expect("declares"),
            declare(&config, &parameters).expect("declares")
        );
    }
}
