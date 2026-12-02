//! `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.__init__`'s declaration
//! (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead 4fhq.72): what the constructor adds to an L1
//! controller from its realized configuration and the run's simulation parameters alone.
//!
//! `Component.__init__` starts with empty input, output and default-connection lists; `ExplicitStateController` and
//! `L1ControllerComponent` add no port. `__init__` then declares four mandatory inputs, one optional input and the
//! mode output, and `StartOfStepPartLoadControl.__init__` adds three optional inputs and the requested-ratio and
//! target outputs. The two optional PV-mode inputs and the own-need output follow, and five `add_default_connections`
//! calls finish the constructor. All ten inputs and four outputs are signals: none carries an `EnergyPort`, a
//! `ComponentType` flag or another class's `source_component_class`. The controller is not a `DynamicComponent` or an
//! aggregator, so it registers no feeds, channels, published signals or carrier check and reads a participant by
//! class only.
//!
//! Python's `StartOfStepPartLoadControl` reads the run's `SimulationParameters.runs_part_load()`; that decides whether
//! a *step* uses fractions, not whether its ports exist. Neither the control law, the emitter, the band, the cooling
//! threshold, the component identity nor the step length changes a port. `build()` refuses a control law other than 1
//! or 2 and mode 2 with an emitter other than floor heating, and `Component.__init__` refuses an unresolved sizable
//! field. Their refusals keep Python's exception classes, so a configuration the constructor refuses cannot declare a
//! system.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::{
    default_connections, refuse_unresolved_sized_fields, Declaration, DeclaredInput, DeclaredOutput,
    DefaultConnectionGroup, FeedRule, Fields, Refusal, SimulationParameters,
};

use crate::controller_space_heating::SpaceHeatingControllerConfig;
use crate::ports;

/// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname()`: the class's `__name__`.
const CLASS_NAME: &str = "MoreAdvancedHeatPumpHPLibControllerSpaceHeating";
/// `get_full_classname()`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str =
    "hisim.components.more_advanced_heat_pump.controller_space_heating.MoreAdvancedHeatPumpHPLibControllerSpaceHeating";
/// `ComponentKinds.of(...).__name__`: the one kind base class in the controller's MRO.
const KIND: &str = "L1ControllerComponent";
/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig";
/// The two fields `MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig` declares with `sized_field`.
const SIZED_FIELDS: [&str; 2] = ["heat_distribution_system_type", "set_heating_temperature_for_building_in_celsius"];

/// The source classes and outputs of the five `get_default_connections_from_*` calls that are not ports of this
/// controller under the same field name, each spelled once.
mod source {
    /// `heating_curve.HeatingCurveController.get_classname()`.
    pub const HEATING_CURVE_CONTROLLER: &str = "HeatingCurveController";
    /// `weather.Weather.get_classname()`.
    pub const WEATHER: &str = "Weather";
    /// `simple_water_storage.SimpleHotWaterStorage.get_classname()`.
    pub const SIMPLE_HOT_WATER_STORAGE: &str = "SimpleHotWaterStorage";
    /// `L2GenericEnergyManagementSystem.get_classname()`, looked up by `importlib` to avoid a circular import.
    pub const ENERGY_MANAGEMENT_SYSTEM: &str = "L2GenericEnergyManagementSystem";
    /// `MoreAdvancedHeatPumpHPLib.get_classname()`, imported inside the call for the same reason.
    pub const HEAT_PUMP: &str = "MoreAdvancedHeatPumpHPLib";

    /// `weather.Weather.DailyAverageOutsideTemperatures`.
    pub const DAILY_AVERAGE_OUTSIDE_TEMPERATURES: &str = "DailyAverageOutsideTemperatures";
    /// `SimpleHotWaterStorage.WaterTemperatureAtStartOfStepInCelsius`.
    pub const WATER_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS: &str = "WaterTemperatureAtStartOfStepInCelsius";
    /// `SimpleHotWaterStorage.WaterTemperatureAtEndOfStepInCelsius`.
    pub const WATER_TEMPERATURE_AT_END_OF_STEP_IN_CELSIUS: &str = "WaterTemperatureAtEndOfStepInCelsius";
    /// `SimpleHotWaterStorage.WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius`.
    pub const WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_GENERATOR_IN_CELSIUS: &str =
        "WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius";
    /// `L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier`.
    pub const SPACE_HEATING_WATER_STORAGE_TEMPERATURE_MODIFIER: &str = "SpaceHeatingWaterStorageTemperatureModifier";
    /// `L2GenericEnergyManagementSystem.HeatPumpElectricalPowerTargetInWatt`.
    pub const HEAT_PUMP_ELECTRICAL_POWER_TARGET_IN_WATT: &str = "HeatPumpElectricalPowerTargetInWatt";
}

/// `get_default_connections_from_heating_curve`: the curve's two outputs carry the same field names as this
/// controller's inputs.
const HEATING_CURVE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::HEATING_CURVE_CONTROLLER,
    connections: &[
        (
            ports::SPACE_HEATING_SUPPLY_TEMPERATURE_SET_IN_CELSIUS,
            ports::SPACE_HEATING_SUPPLY_TEMPERATURE_SET_IN_CELSIUS,
        ),
        (ports::HEATING_SEASON, ports::HEATING_SEASON),
    ],
};
/// `get_default_connections_from_weather`.
const WEATHER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::WEATHER,
    connections: &[(source::DAILY_AVERAGE_OUTSIDE_TEMPERATURES, ports::DAILY_AVERAGE_OUTSIDE_TEMPERATURE)],
};
/// `get_default_connections_from_simple_hot_water_storage`: the sensor and the two end temperatures.
const HOT_WATER_STORAGE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::SIMPLE_HOT_WATER_STORAGE,
    connections: &[
        (source::WATER_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS, ports::WATER_TEMPERATURE_INPUT),
        (
            source::WATER_TEMPERATURE_AT_END_OF_STEP_IN_CELSIUS,
            ports::WATER_TEMPERATURE_AT_END_OF_STEP_FROM_WATER_STORAGE_IN_CELSIUS,
        ),
        (
            source::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_GENERATOR_IN_CELSIUS,
            ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_PUMP_FROM_WATER_STORAGE_IN_CELSIUS,
        ),
    ],
};
/// `get_default_connections_from_energy_management_system`: the storage raise and the PV-mode power target.
const ENERGY_MANAGEMENT_SYSTEM_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::ENERGY_MANAGEMENT_SYSTEM,
    connections: &[
        (
            source::SPACE_HEATING_WATER_STORAGE_TEMPERATURE_MODIFIER,
            ports::SIMPLE_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER,
        ),
        (source::HEAT_PUMP_ELECTRICAL_POWER_TARGET_IN_WATT, ports::ELECTRICAL_POWER_TARGET_FROM_ENERGY_MANAGER_IN_WATT),
    ],
};
/// `get_default_connections_from_more_advanced_heat_pump`: the heat pump's two outputs carry the same field names as
/// this controller's inputs.
const HEAT_PUMP_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::HEAT_PUMP,
    connections: &[
        (ports::ACTUAL_PART_LOAD_RATIO_SH, ports::ACTUAL_PART_LOAD_RATIO_SH),
        (
            ports::ELECTRICAL_POWER_AT_FULL_LOAD_SPACE_HEATING_IN_WATT,
            ports::ELECTRICAL_POWER_AT_FULL_LOAD_SPACE_HEATING_IN_WATT,
        ),
    ],
};

/// One group per `add_default_connections` call, in Python's order.
const DEFAULT_CONNECTION_GROUPS: [DefaultConnectionGroup; 5] =
    [HEATING_CURVE_GROUP, WEATHER_GROUP, HOT_WATER_STORAGE_GROUP, ENERGY_MANAGEMENT_SYSTEM_GROUP, HEAT_PUMP_GROUP];

/// The ten inputs of `__init__` and `StartOfStepPartLoadControl.__init__`, in Python's creation order.
fn declared_inputs() -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(ports::WATER_TEMPERATURE_INPUT, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(
            ports::SPACE_HEATING_SUPPLY_TEMPERATURE_SET_IN_CELSIUS,
            LoadTypes::Temperature,
            Units::Celsius,
            true,
        ),
        DeclaredInput::new(ports::HEATING_SEASON, LoadTypes::Any, Units::Binary, true),
        DeclaredInput::new(ports::DAILY_AVERAGE_OUTSIDE_TEMPERATURE, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(
            ports::SIMPLE_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER,
            LoadTypes::Temperature,
            Units::Celsius,
            false,
        ),
        DeclaredInput::new(
            ports::WATER_TEMPERATURE_AT_END_OF_STEP_FROM_WATER_STORAGE_IN_CELSIUS,
            LoadTypes::Temperature,
            Units::Celsius,
            false,
        ),
        DeclaredInput::new(
            ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_PUMP_FROM_WATER_STORAGE_IN_CELSIUS,
            LoadTypes::Temperature,
            Units::Celsius,
            false,
        ),
        DeclaredInput::new(ports::ACTUAL_PART_LOAD_RATIO_SH, LoadTypes::Any, Units::Fraction, false),
        DeclaredInput::new(
            ports::ELECTRICAL_POWER_TARGET_FROM_ENERGY_MANAGER_IN_WATT,
            LoadTypes::Electricity,
            Units::Watt,
            false,
        ),
        DeclaredInput::new(
            ports::ELECTRICAL_POWER_AT_FULL_LOAD_SPACE_HEATING_IN_WATT,
            LoadTypes::Electricity,
            Units::Watt,
            false,
        ),
    ]
}

/// The four outputs of `__init__` and `StartOfStepPartLoadControl.__init__`, in Python's creation order.
fn declared_outputs() -> Vec<DeclaredOutput> {
    vec![
        DeclaredOutput::new(ports::STATE_SH, LoadTypes::Any, Units::Any),
        DeclaredOutput::new(ports::REQUESTED_PART_LOAD_RATIO_SH, LoadTypes::Any, Units::Fraction),
        DeclaredOutput::new(ports::TARGET_TEMPERATURE_SH_IN_CELSIUS, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::OWN_NEED_ELECTRICAL_POWER_IN_WATT, LoadTypes::Electricity, Units::Watt),
    ]
}

/// `Component::declare` for `HeatPumpControllerShTwin`: state the ports Python's `__init__` declares.
///
/// The configuration is read with [`Fields`] and its enum reader; `Component.__init__`'s sizing check and `build()`
/// then run in Python's order, so a configuration Python refuses is refused here too. The run's simulation
/// parameters decide no port: `StartOfStepPartLoadControl` reads `runs_part_load` but always adds its three inputs and
/// two outputs. A whole component declares from the parameters just as it builds from them.
///
/// # Errors
/// A `ConfigSizingError` for an unresolved sizable field, a `ValueError` for a control law, emitter or configuration
/// field `build()` or the reader refuses, and a `ValueError` for a missing or mistyped configuration field.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let identity = config.fields("component_id")?;
    let component_name = identity.str("name")?;
    refuse_unresolved_sized_fields(config, component_name, CONFIG_CLASS_NAME, &SIZED_FIELDS)?;
    SpaceHeatingControllerConfig::from_fields(config, component_name)?;
    Ok(Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: declared_inputs(),
        outputs: declared_outputs(),
        default_connections: default_connections(DEFAULT_CONNECTION_GROUPS),
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::ByClass,
        aggregator: false,
        channels: Vec::new(),
        published_signals: Vec::new(),
        carrier_check: None,
    })
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;

    use hisim_component::{Component, Handover, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::HeatPumpControllerShTwin;

    /// A real whole hand-over of a 900 s floor-heating controller, as Python writes it.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The example's realized interface and simulation parameters, the two things `declare` reads.
    fn example() -> (Handover, SimulationParameters) {
        let handover = Handover::parse(EXAMPLE).expect("the example hand-over parses");
        let parameters = handover.parameters().expect("a whole hand-over").clone();
        (handover, parameters)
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
        HeatPumpControllerShTwin::declare(config, parameters).expect("a declaration")
    }

    /// The declaration has the step's ten inputs and four outputs, in the hand-over's order, under their Python
    /// names; the first four inputs are the mandatory signals, and every port's unit symbol is the unit's own.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_unit_symbols() {
        let (handover, parameters) = example();
        let declaration = declared(&handover.config, &parameters);
        let inputs: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
        let outputs: Vec<&str> = declaration.outputs.iter().map(|port| port.field_name.as_str()).collect();
        let handover_inputs: Vec<&str> = handover.input_names.iter().map(String::as_str).collect();
        let handover_outputs: Vec<&str> = handover.output_names.iter().map(String::as_str).collect();
        assert_eq!(inputs, handover_inputs, "the inputs keep Python's creation order");
        assert_eq!(outputs, handover_outputs, "the outputs keep Python's creation order");
        for (index, input) in declaration.inputs.iter().enumerate() {
            assert_eq!(input.mandatory, index < 4, "{} is mandatory only among the first four", input.field_name);
            assert!(!input.allow_unconnected_mandatory, "{} may stay unwired but is not exceptional", input.field_name);
            assert_eq!(
                Some(input.load_type.as_str()),
                LoadTypes::from_wire(&input.load_type).map(LoadTypes::name),
                "{} names its load type",
                input.field_name
            );
            assert_eq!(
                Some(input.unit_value.as_str()),
                Units::from_wire(&input.unit).map(Units::value),
                "{} names its unit's symbol",
                input.field_name
            );
        }
        for output in &declaration.outputs {
            assert_eq!(
                Some(output.load_type.as_str()),
                LoadTypes::from_wire(&output.load_type).map(LoadTypes::name),
                "{} names its load type",
                output.field_name
            );
            assert_eq!(
                Some(output.unit_value.as_str()),
                Units::from_wire(&output.unit).map(Units::value),
                "{} names its unit's symbol",
                output.field_name
            );
        }
    }

    /// An L1 controller's outputs are signals: no energy quantity, postprocessing component type or dynamic source
    /// class; it registers no feed, channel or published signal and reads another component only by class.
    #[test]
    fn an_l1_controller_declares_only_signals_and_no_dynamic_wiring() {
        let (handover, parameters) = example();
        let declaration = declared(&handover.config, &parameters);
        for output in &declaration.outputs {
            assert!(output.energy_port.is_none(), "{} declares no energy port", output.field_name);
            assert!(output.component_types().is_empty(), "{} carries no component type", output.field_name);
            assert!(output.source_component_class.is_none(), "{} stands for no participant", output.field_name);
        }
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

    /// Every static default connection targets one declared input once, and no source class reads one of its outputs
    /// twice. A wiring planner cannot place a connection under a port this constructor did not add.
    #[test]
    fn every_default_connection_targets_a_declared_input_once() {
        let (handover, parameters) = example();
        let declaration = declared(&handover.config, &parameters);
        let input_names: BTreeSet<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
        assert_eq!(declaration.default_connections.len(), 5, "one group per add_default_connections call");
        let mut targets = BTreeSet::new();
        for (source_class, connections) in &declaration.default_connections {
            assert!(!source_class.is_empty());
            assert!(!connections.is_empty(), "{source_class} declares at least one connection");
            let mut source_outputs = BTreeSet::new();
            for connection in connections {
                assert!(!connection.source_output.is_empty());
                assert!(
                    input_names.contains(connection.target_input.as_str()),
                    "{} is a declared input",
                    connection.target_input
                );
                assert!(
                    targets.insert(connection.target_input.as_str()),
                    "{} is connected only once",
                    connection.target_input
                );
                assert!(
                    source_outputs.insert(connection.source_output.as_str()),
                    "{source_class} reads an output once"
                );
            }
        }
    }

    /// The control law, emitter, band, cooling threshold and identity change no port, and neither does a 60 s run or
    /// a part-load threshold that puts even a 900 s run below it.
    #[test]
    fn no_configuration_or_resolution_changes_the_ports() {
        let (handover, parameters) = example();
        let baseline = declared(&handover.config, &parameters);
        let cooling = config_with(|config| {
            config["mode"] = json!(2);
            config["heat_distribution_system_type"] = json!("FLOORHEATING");
            config["set_cooling_threshold_outside_temperature_in_celsius"] = Value::Null;
        });
        let radiator = config_with(|config| {
            config["heat_distribution_system_type"] = json!("RADIATOR");
            config["upper_temperature_offset_for_state_conditions_in_celsius"] = json!(3.0);
            config["lower_temperature_offset_for_state_conditions_in_celsius"] = json!(8.0);
        });
        let renamed = config_with(|config| {
            config["component_id"]["name"] = json!("WholeControllerSH");
            config["set_heating_temperature_for_building_in_celsius"] = json!(22.0);
        });
        for config in [&cooling, &radiator, &renamed] {
            assert_eq!(
                declared(config, &parameters),
                baseline,
                "another admissible configuration declares the same ports"
            );
        }
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&handover.config, &shorter), baseline, "a 60 s run declares the same ports");
        let mut whole_steps = parameters.clone();
        whole_steps.part_load_above_seconds = 1200.0;
        assert_eq!(
            declared(&handover.config, &whole_steps),
            baseline,
            "below the part-load threshold declares the same"
        );
    }

    /// Every check `build()` and the configuration reader make before a port is added refuses with Python's
    /// `ValueError`: an unknown control law, mode 2 with an emitter that cannot cool, an unknown emitter and a
    /// missing or mistyped configuration field.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters) = example();
        let mut refused = Vec::new();
        for mode in [0, 3, -1] {
            refused.push(config_with(|config| config["mode"] = json!(mode)));
        }
        for emitter in ["RADIATOR", "LOW_TEMPERATURE_RADIATOR"] {
            refused.push(config_with(|config| {
                config["mode"] = json!(2);
                config["heat_distribution_system_type"] = json!(emitter);
            }));
        }
        refused.push(config_with(|config| config["heat_distribution_system_type"] = json!("UNKNOWN")));
        refused.push(config_with(|config| config["mode"] = Value::Null));
        refused.push(config_with(|config| {
            config["upper_temperature_offset_for_state_conditions_in_celsius"] = json!("5")
        }));
        refused.push(config_with(|config| {
            config.as_object_mut().expect("an object").remove("component_id");
        }));
        for config in &refused {
            let error = HeatPumpControllerShTwin::declare(config, &parameters).expect_err("a refused configuration");
            assert_eq!(error.class_name, "ValueError", "{error}");
        }
    }

    /// An unresolved sizable field fails `Component.__init__`'s central check before `build()`, with Python's
    /// `ConfigSizingError` naming the configuration class and the field.
    #[test]
    fn an_unresolved_sized_field_is_refused_before_build() {
        let (_, parameters) = example();
        for field in SIZED_FIELDS {
            for value in [json!("AUTO"), Value::Null, json!(" ")] {
                let config = config_with(|config| config[field] = value);
                let error = HeatPumpControllerShTwin::declare(&config, &parameters).expect_err("an unresolved size");
                assert_eq!(error.class_name, "ConfigSizingError", "{error}");
                assert!(error.message.contains(CONFIG_CLASS_NAME), "{error}");
                assert!(error.message.contains(field), "{error}");
            }
            let missing = config_with(|config| {
                config.as_object_mut().expect("an object").remove(field);
            });
            let error = HeatPumpControllerShTwin::declare(&missing, &parameters).expect_err("a missing size");
            assert_eq!(error.class_name, "ConfigSizingError", "{error}");
        }
    }

    /// `Component::declare` is the entry point the run without Python calls, not only a function of this module.
    #[test]
    fn the_component_trait_declares_from_the_configuration() {
        let (handover, parameters) = example();
        assert_eq!(
            HeatPumpControllerShTwin::declare(&handover.config, &parameters).expect("a declaration"),
            declare(&handover.config, &parameters).expect("the same declaration")
        );
    }
}
