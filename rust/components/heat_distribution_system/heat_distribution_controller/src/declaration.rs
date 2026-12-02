//! `HeatDistributionController.__init__`: what it declares from its realized configuration and the run's simulation
//! parameters alone (`hisim_component::Declaration`).
//!
//! `Component.__init__` starts with empty port and default-connection lists; `ExplicitStateController.__init__` and
//! `cp.L1ControllerComponent` add no port. The controller declares its three inputs, then
//! `StartOfStepPartLoadControl.__init__` adds the store's two end temperatures, the actual ratio and the requested
//! ratio *output*, and finally `__init__` adds the `State` output. Four `add_default_connections` calls follow, from
//! the building, the heating curve, the simple hot-water storage and the heat distribution system. No output carries
//! an `EnergyPort`, a `ComponentType` flag or another class's identity. The controller inherits no
//! `DynamicComponent`, so it registers no feed, channel, published signal or carrier check and reads nothing by
//! participant class.
//!
//! The configuration's emitter, heating load and cooling flag and the run's part-load threshold decide how the valve
//! and the circuit behave, not which ports exist: every realized configuration declares the same class-level
//! interface. They are read here because Python's constructor reads them, and `Component.__init__` refuses a sizable
//! field that is still unresolved.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::{
    default_connections, refuse_unresolved_sized_fields, Declaration, DeclaredInput, DeclaredOutput,
    DefaultConnectionGroup, FeedRule, Fields, Refusal, SimulationParameters,
};

use crate::heat_distribution_system::{HeatDistributionControllerConfig, COMPONENT_ID_FIELD, HEATING_LOAD_FIELD};
use crate::ports;

/// `HeatDistributionController.get_classname()`: the class's `__name__`.
const CLASS_NAME: &str = "HeatDistributionController";
/// `HeatDistributionController.get_full_classname()`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str = "hisim.components.heat_distribution_system.HeatDistributionController";
/// `ComponentKinds.of(HeatDistributionController).__name__`: `cp.L1ControllerComponent`.
const KIND: &str = "L1ControllerComponent";
/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "HeatDistributionControllerConfig";
/// `HeatDistributionControllerConfig`'s fields declared with `sized_field`, in its field order.
const FIELDS: [&str; 1] = [HEATING_LOAD_FIELD];

/// The source classes and output field names of `__init__`'s four `add_default_connections` calls, each spelled once.
mod source {
    use crate::ports;

    /// `Building.get_classname()`.
    pub const BUILDING: &str = "Building";
    /// `Building.TheoreticalThermalBuildingDemand`: the source output has the controller input's name.
    pub const BUILDING_DEMAND: &str = ports::THEORETICAL_THERMAL_BUILDING_DEMAND;
    /// `Building.TemperatureIndoorAirAtStartOfStepInCelsius`.
    pub const BUILDING_INDOOR_AIR: &str = ports::TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS;

    /// `HeatingCurveController.get_classname()`.
    pub const HEATING_CURVE_CONTROLLER: &str = "HeatingCurveController";
    /// `HeatingCurveController.HeatingSeason`.
    pub const HEATING_CURVE_SEASON: &str = ports::HEATING_SEASON;

    /// `SimpleHotWaterStorage.get_classname()`.
    pub const SIMPLE_HOT_WATER_STORAGE: &str = "SimpleHotWaterStorage";
    /// `SimpleHotWaterStorage.WaterTemperatureAtEndOfStepInCelsius`.
    pub const STORAGE_END_TEMPERATURE: &str = "WaterTemperatureAtEndOfStepInCelsius";
    /// `SimpleHotWaterStorage.WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius`.
    pub const STORAGE_END_TEMPERATURE_WITHOUT_CIRCUIT: &str =
        "WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius";

    /// `HeatDistribution.get_classname()`.
    pub const HEAT_DISTRIBUTION: &str = "HeatDistribution";
    /// `HeatDistribution.ActualPartLoadRatio`: the source output has the controller input's name.
    pub const HEAT_DISTRIBUTION_ACTUAL_RATIO: &str = ports::ACTUAL_PART_LOAD_RATIO;
}

/// `get_default_connections_from_building`: the building's demand and the room's start-of-step temperature.
const BUILDING_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::BUILDING,
    connections: &[
        (source::BUILDING_DEMAND, ports::THEORETICAL_THERMAL_BUILDING_DEMAND),
        (source::BUILDING_INDOOR_AIR, ports::TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS),
    ],
};

/// `get_default_connections_from_heating_curve`: the heating season.
const HEATING_CURVE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::HEATING_CURVE_CONTROLLER,
    connections: &[(source::HEATING_CURVE_SEASON, ports::HEATING_SEASON)],
};

/// `get_default_connections_from_simple_hot_water_storage`: the store's two end temperatures.
const STORAGE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::SIMPLE_HOT_WATER_STORAGE,
    connections: &[
        (source::STORAGE_END_TEMPERATURE, ports::WATER_TEMPERATURE_AT_END_OF_STEP_FROM_WATER_STORAGE_IN_CELSIUS),
        (
            source::STORAGE_END_TEMPERATURE_WITHOUT_CIRCUIT,
            ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_FROM_WATER_STORAGE_IN_CELSIUS,
        ),
    ],
};

/// `get_default_connections_from_heat_distribution`: the fraction the circuit reports it ran.
const HEAT_DISTRIBUTION_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::HEAT_DISTRIBUTION,
    connections: &[(source::HEAT_DISTRIBUTION_ACTUAL_RATIO, ports::ACTUAL_PART_LOAD_RATIO)],
};

/// `__init__`'s four `add_default_connections` calls, in Python's order.
const DEFAULT_CONNECTION_GROUPS: [DefaultConnectionGroup; 4] =
    [BUILDING_GROUP, HEATING_CURVE_GROUP, STORAGE_GROUP, HEAT_DISTRIBUTION_GROUP];

/// `__init__`'s three `add_input` calls and `StartOfStepPartLoadControl.__init__`'s three, in Python's order.
fn declared_inputs() -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(ports::THEORETICAL_THERMAL_BUILDING_DEMAND, LoadTypes::Heating, Units::Watt, true),
        DeclaredInput::new(ports::HEATING_SEASON, LoadTypes::Any, Units::Binary, true),
        DeclaredInput::new(
            ports::TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS,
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
            ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_FROM_WATER_STORAGE_IN_CELSIUS,
            LoadTypes::Temperature,
            Units::Celsius,
            false,
        ),
        DeclaredInput::new(ports::ACTUAL_PART_LOAD_RATIO, LoadTypes::Any, Units::Fraction, false),
    ]
}

/// `StartOfStepPartLoadControl.__init__`'s output, then `__init__`'s own, in Python's order.
///
/// Both are plain control signals: neither declares an energy port, a postprocessing `ComponentType` or a class it
/// stands for.
fn declared_outputs() -> Vec<DeclaredOutput> {
    vec![
        DeclaredOutput::new(ports::REQUESTED_PART_LOAD_RATIO, LoadTypes::Any, Units::Fraction),
        DeclaredOutput::new(ports::STATE, LoadTypes::Any, Units::Any),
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

/// `Component.get_component_name()`: the identity's name, which only Python's refusal messages need.
///
/// A declared port's field name carries no instance name, so the identity's optional building and unit parts, which
/// Python joins into the key, do not contribute anything to the declaration itself.
///
/// # Errors
/// A `ValueError` refusal if the configuration has no `component_id` object or no name under it.
fn component_name(config: &Fields) -> Result<String, Refusal> {
    let identity = config.fields(COMPONENT_ID_FIELD)?;
    Ok(identity.str("name")?.to_owned())
}

/// `Component::declare` for `HeatDistributionControllerTwin`: state exactly what Python's `__init__` declares.
///
/// The configuration is read with [`Fields`] and its enum reader; `Component.__init__`'s unresolved-sized-field check
/// runs before the reader, as in Python. The run's simulation parameters decide whether the part-load control may set
/// fractions in a step, not any port, feed or connection it declares.
///
/// # Errors
/// A `ConfigSizingError` for an unresolved sizable field and a `ValueError` for a configuration field the reader
/// cannot read, with Python's exception classes.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let name = component_name(config)?;
    refuse_unresolved_sized_fields(config, &name, CONFIG_CLASS_NAME, &FIELDS)?;
    let _config = HeatDistributionControllerConfig::from_fields(config)?;
    Ok(declared())
}

#[cfg(test)]
mod tests {
    use hisim_component::{Component, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::heat_distribution_system::{COOLING_ENABLED_FIELD, HEATING_SYSTEM_FIELD};
    use crate::heating_curve::HeatDistributionSystemType;
    use crate::HeatDistributionControllerTwin;

    /// A real whole hand-over of a 900 s controller behind a buffer, as Python writes it.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The hand-over's JSON, whose config and simulation parameters a test may change.
    fn example_json() -> Value {
        serde_json::from_str(EXAMPLE).expect("a hand-over")
    }

    /// Call `declare` with two JSON objects of the example's shape.
    fn declare_with(config: &Value, parameters: &Value) -> Result<Declaration, Refusal> {
        let config: Fields = serde_json::from_value(config.clone()).expect("a configuration object");
        let parameters: SimulationParameters = serde_json::from_value(parameters.clone()).expect("parameters");
        declare(&config, &parameters)
    }

    /// The declaration of the example's untouched configuration and parameters.
    fn example_declaration() -> Declaration {
        let example = example_json();
        declare_with(&example["config"], &example["simulation_parameters"]).expect("declares")
    }

    /// One declared input, by its Python field name.
    fn input<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredInput {
        declaration.inputs.iter().find(|input| input.field_name == name).expect("a declared input")
    }

    /// Whether a source class declares an output of this name, as Python's four `get_default_connections_from_*`
    /// methods read them.
    fn source_declares(class_name: &str, source_output: &str) -> bool {
        match class_name {
            source::BUILDING => [source::BUILDING_DEMAND, source::BUILDING_INDOOR_AIR].contains(&source_output),
            source::HEATING_CURVE_CONTROLLER => source_output == source::HEATING_CURVE_SEASON,
            source::SIMPLE_HOT_WATER_STORAGE => {
                [source::STORAGE_END_TEMPERATURE, source::STORAGE_END_TEMPERATURE_WITHOUT_CIRCUIT]
                    .contains(&source_output)
            }
            source::HEAT_DISTRIBUTION => source_output == source::HEAT_DISTRIBUTION_ACTUAL_RATIO,
            _ => false,
        }
    }

    /// Catches a port out of Python's creation order, a quantity declared with another load type or unit, a unit
    /// symbol that no longer belongs to its member, or a mandatory flag that stops following the two always-wired
    /// inputs. The part-load control declares its output before the controller declares `State`.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_quantities() {
        let declaration = example_declaration();
        let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        assert_eq!(
            input_names,
            [
                ports::THEORETICAL_THERMAL_BUILDING_DEMAND,
                ports::HEATING_SEASON,
                ports::TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS,
                ports::WATER_TEMPERATURE_AT_END_OF_STEP_FROM_WATER_STORAGE_IN_CELSIUS,
                ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_FROM_WATER_STORAGE_IN_CELSIUS,
                ports::ACTUAL_PART_LOAD_RATIO,
            ]
        );
        let output_names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
        assert_eq!(output_names, [ports::REQUESTED_PART_LOAD_RATIO, ports::STATE]);

        for (name, load_type, unit, mandatory) in [
            (ports::THEORETICAL_THERMAL_BUILDING_DEMAND, LoadTypes::Heating, Units::Watt, true),
            (ports::HEATING_SEASON, LoadTypes::Any, Units::Binary, true),
            (ports::TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS, LoadTypes::Temperature, Units::Celsius, false),
            (
                ports::WATER_TEMPERATURE_AT_END_OF_STEP_FROM_WATER_STORAGE_IN_CELSIUS,
                LoadTypes::Temperature,
                Units::Celsius,
                false,
            ),
            (
                ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_FROM_WATER_STORAGE_IN_CELSIUS,
                LoadTypes::Temperature,
                Units::Celsius,
                false,
            ),
            (ports::ACTUAL_PART_LOAD_RATIO, LoadTypes::Any, Units::Fraction, false),
        ] {
            let port = input(&declaration, name);
            assert_eq!(port.load_type, load_type.name(), "{name}");
            assert_eq!(port.unit, unit.name(), "{name}");
            assert_eq!(port.unit_value, unit.value(), "{name}");
            assert_eq!(port.mandatory, mandatory, "{name}");
            assert!(!port.allow_unconnected_mandatory, "{name}");
        }
        assert_eq!(declaration.outputs[0].load_type, LoadTypes::Any.name());
        assert_eq!(declaration.outputs[0].unit, Units::Fraction.name());
        assert_eq!(declaration.outputs[1].load_type, LoadTypes::Any.name());
        assert_eq!(declaration.outputs[1].unit, Units::Any.name());
        for output in &declaration.outputs {
            assert_eq!(Some(output.unit_value.as_str()), Units::from_wire(&output.unit).map(Units::value));
            assert!(output.energy_port.is_none(), "{} declares no energy port", output.field_name);
            assert!(output.component_types().is_empty(), "{} carries no component type", output.field_name);
            assert!(output.source_component_class.is_none(), "{} stands for no other class", output.field_name);
        }
    }

    /// Catches a default connection whose target is not a declared input or whose source output the source class does
    /// not declare. Every input of this controller has exactly one default source, so the six connections form a
    /// one-to-one map onto the inputs.
    #[test]
    fn every_default_connection_reads_a_source_output_and_fills_a_declared_input() {
        let declaration = example_declaration();
        let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        assert_eq!(declaration.default_connections.len(), DEFAULT_CONNECTION_GROUPS.len());
        let mut targets = Vec::new();
        for (class_name, connections) in &declaration.default_connections {
            for connection in connections {
                assert!(
                    source_declares(class_name, &connection.source_output),
                    "{class_name} declares {}",
                    connection.source_output
                );
                assert!(
                    input_names.contains(&connection.target_input.as_str()),
                    "{} is declared",
                    connection.target_input
                );
                targets.push(connection.target_input.as_str());
            }
        }
        assert_eq!(targets.len(), input_names.len(), "one default source per input");
        assert!(input_names.iter().all(|name| targets.contains(name)), "every input has a default source");
        assert_eq!(
            declaration.default_connections[source::SIMPLE_HOT_WATER_STORAGE].len(),
            2,
            "the store supplies both end temperatures"
        );
    }

    /// Catches a controller described as a dynamic component, an aggregator, or a reader of another participant's
    /// ports: it declares neither feeds nor channels nor signals and reads a participant by class alone.
    #[test]
    fn an_l1_controller_declares_no_dynamic_parts() {
        let declaration = example_declaration();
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

    /// Catches a declaration that wrongly changes with the emitter, cooling, the sized heating load, the component's
    /// runtime name or the run's resolution: the configuration decides the valve's behaviour and the part-load
    /// threshold the ratio the control publishes, not a single port or connection.
    #[test]
    fn no_configuration_or_resolution_changes_the_declaration() {
        let example = example_json();
        let baseline = declare_with(&example["config"], &example["simulation_parameters"]).expect("declares");
        for emitter in [
            HeatDistributionSystemType::Radiator,
            HeatDistributionSystemType::Floorheating,
            HeatDistributionSystemType::LowTemperatureRadiator,
        ] {
            for cooling_enabled in [false, true] {
                for seconds_per_timestep in [900, 60] {
                    let mut changed = example.clone();
                    changed["config"][HEATING_SYSTEM_FIELD] = json!(emitter.value());
                    changed["config"][COOLING_ENABLED_FIELD] = json!(cooling_enabled);
                    changed["config"][HEATING_LOAD_FIELD] = json!(0.0);
                    changed["config"][COMPONENT_ID_FIELD]["name"] = json!("AnotherController");
                    changed["simulation_parameters"]["seconds_per_timestep"] = json!(seconds_per_timestep);
                    changed["simulation_parameters"]["part_load_above_seconds"] = json!(100.0);
                    assert_eq!(
                        declare_with(&changed["config"], &changed["simulation_parameters"]).expect("declares"),
                        baseline,
                        "{} at {seconds_per_timestep} s with cooling {cooling_enabled}",
                        emitter.value()
                    );
                }
            }
        }
    }

    /// Catches a configuration Python's constructor refuses that declares a system anyway: the central sizing check
    /// comes before the reader, so an unresolved, unknown or mistyped field keeps its Python exception class.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let example = example_json();
        let parameters = &example["simulation_parameters"];
        let mut refused: Vec<(Value, &str)> = Vec::new();
        for value in [json!("AUTO"), Value::Null, json!(" ")] {
            let mut config = example["config"].clone();
            config[HEATING_LOAD_FIELD] = value;
            refused.push((config, "ConfigSizingError"));
        }
        let mut missing_load = example["config"].clone();
        missing_load.as_object_mut().expect("a config object").remove(HEATING_LOAD_FIELD);
        refused.push((missing_load, "ConfigSizingError"));
        for (field, value) in [
            (HEATING_SYSTEM_FIELD, json!("NO_SUCH_EMITTER")),
            (COOLING_ENABLED_FIELD, json!("no")),
            (HEATING_LOAD_FIELD, json!("not a number")),
        ] {
            let mut config = example["config"].clone();
            config[field] = value;
            refused.push((config, "ValueError"));
        }
        let mut missing_identity = example["config"].clone();
        missing_identity.as_object_mut().expect("a config object").remove(COMPONENT_ID_FIELD);
        refused.push((missing_identity, "ValueError"));
        for (config, class_name) in &refused {
            let error = declare_with(config, parameters).expect_err("a refused configuration");
            assert_eq!(error.class_name, *class_name, "{error}");
        }
    }

    /// Catches a twin that still uses `Component`'s refusing default instead of forwarding its class's declaration.
    #[test]
    fn the_twin_forwards_the_declaration() {
        let example = example_json();
        let config: Fields = serde_json::from_value(example["config"].clone()).expect("a configuration object");
        let parameters: SimulationParameters =
            serde_json::from_value(example["simulation_parameters"].clone()).expect("parameters");
        assert_eq!(
            HeatDistributionControllerTwin::declare(&config, &parameters).expect("declares"),
            example_declaration()
        );
    }
}
