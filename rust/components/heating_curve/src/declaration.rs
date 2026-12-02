//! `HeatingCurveController.__init__`'s declaration: what the constructor adds to an L2 controller from its realized
//! configuration and the run's simulation parameters alone (`hisim_component::Declaration`, bead 4fhq.72).
//!
//! `Component.__init__` starts with empty input, output and default-connection registries. `StatelessComponent` and
//! `L2ControllerComponent` add no port, no feed and no channel. `__init__` itself adds two inputs and two outputs,
//! then two `add_default_connections` calls: the day's mean outside temperature from `Weather` and the energy
//! manager's raise of the room set temperature. Neither output declares an `EnergyPort`, a postprocessing
//! `ComponentType` or another class's identity; `OutputAggregation.MEAN` on the heating season is postprocessing
//! metadata and no part of a declaration. The class is no `DynamicComponent` and no aggregator, so it declares no
//! default feed, no channel, no published signal and no carrier check, and `feed_rule_of` gives `by_class`.
//!
//! The four sizable configuration fields decide no port once they are resolved: they set the curve's design point and
//! temperatures, which the step reads. `Component.__init__` still refuses an unresolved field, and `__init__` refuses
//! a non-finite temperature or a design day that is not colder than the room, before it declares any port. The run's
//! step length decides no declared field. A configuration the constructor refuses cannot declare a system.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::{
    default_connections, refuse_unresolved_sized_fields, Declaration, DeclaredInput, DeclaredOutput,
    DefaultConnectionGroup, FeedRule, Fields, Refusal, SimulationParameters,
};

use crate::config::{
    HeatingCurveControllerConfig, COMPONENT_ID_FIELD, DESIGN_DAY_FIELD, EMITTER_FIELD, ROOM_FIELD, THRESHOLD_FIELD,
};
use crate::heating_curve::{check_design_day_is_colder, check_temperatures_are_finite};
use crate::ports;

/// `HeatingCurveController.get_classname()`: the class's `__name__`.
const CLASS_NAME: &str = "HeatingCurveController";
/// `HeatingCurveController.get_full_classname()`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str = "hisim.components.heating_curve.HeatingCurveController";
/// `ComponentKinds.of(HeatingCurveController).__name__`: the class inherits `L2ControllerComponent`.
const KIND: &str = "L2ControllerComponent";
/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "HeatingCurveControllerConfig";
/// The four fields `HeatingCurveControllerConfig` declares through `sized_field`, in its field order.
const FIELDS: [&str; 4] = [THRESHOLD_FIELD, EMITTER_FIELD, DESIGN_DAY_FIELD, ROOM_FIELD];

/// The source classes and output field names of `__init__`'s two `add_default_connections` calls, each spelled once.
mod source {
    /// `Weather.get_classname()`.
    pub const WEATHER: &str = "Weather";
    /// `Weather.DailyAverageOutsideTemperatures`: the weather's day mean, in °C.
    pub const WEATHER_DAILY_AVERAGE: &str = "DailyAverageOutsideTemperatures";

    /// `L2GenericEnergyManagementSystem.get_classname()`.
    pub const ENERGY_MANAGEMENT_SYSTEM: &str = "L2GenericEnergyManagementSystem";
    /// `L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin`: the same field name as the input.
    pub const EMS_BUILDING_TEMPERATURE_MODIFIER: &str = crate::ports::BUILDING_TEMPERATURE_MODIFIER;
}

/// `get_default_connections_from_weather`: the day's mean outside temperature, in °C.
const WEATHER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::WEATHER,
    connections: &[(source::WEATHER_DAILY_AVERAGE, ports::DAILY_AVERAGE_OUTSIDE_TEMPERATURE)],
};

/// `get_default_connections_from_energy_management_system`: the raise of the room set temperature, in K.
const ENERGY_MANAGEMENT_SYSTEM_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::ENERGY_MANAGEMENT_SYSTEM,
    connections: &[(source::EMS_BUILDING_TEMPERATURE_MODIFIER, ports::BUILDING_TEMPERATURE_MODIFIER)],
};

/// `__init__`'s two `add_default_connections` calls, in Python's order.
const DEFAULT_CONNECTION_GROUPS: [DefaultConnectionGroup; 2] = [WEATHER_GROUP, ENERGY_MANAGEMENT_SYSTEM_GROUP];

/// `__init__`'s two `add_input` calls, in Python's order.
///
/// The day mean is mandatory; the energy manager's raise is optional, so a setup without an energy manager leaves it
/// unconnected and a step reads 0 K there. Neither asks for `allow_unconnected_mandatory`.
fn declared_inputs() -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(ports::DAILY_AVERAGE_OUTSIDE_TEMPERATURE, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(ports::BUILDING_TEMPERATURE_MODIFIER, LoadTypes::Temperature, Units::Kelvin, false),
    ]
}

/// `__init__`'s two `add_output` calls, in Python's order.
///
/// Both are plain control signals: neither carries an energy port, a postprocessing component type or the identity of
/// a dynamic participant.
fn declared_outputs() -> Vec<DeclaredOutput> {
    vec![
        DeclaredOutput::new(ports::SPACE_HEATING_SUPPLY_TEMPERATURE_SET, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::HEATING_SEASON, LoadTypes::Any, Units::Binary),
    ]
}

/// The declaration every realized configuration of this class gives.
fn declaration() -> Declaration {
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

/// `ComponentID.name`: the identity's name, which Python joins into the key of its sizing refusal.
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

/// `Component::declare` for `HeatingCurveTwin`: state exactly what Python's `__init__` declares.
///
/// The configuration is read with [`Fields`] and its enum reader; `Component.__init__`'s unresolved-sized-field check
/// runs before the reader, as in Python, and the constructor's own temperature checks follow. The run's simulation
/// parameters decide no port, feed or connection, but a whole component declares from them just as it builds from
/// them.
///
/// # Errors
/// A `ConfigSizingError` for an unresolved sizable field, and a `ValueError` for a configuration field the reader
/// cannot read, a non-finite temperature or a design day that is not colder than the room.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let name = component_name(config)?;
    refuse_unresolved_sized_fields(config, &name, CONFIG_CLASS_NAME, &FIELDS)?;
    let HeatingCurveControllerConfig {
        set_heating_threshold_outside_temperature_in_celsius: threshold,
        heating_reference_temperature_in_celsius: design_day,
        set_heating_temperature_for_building_in_celsius: room,
        ..
    } = HeatingCurveControllerConfig::from_fields(config)?;
    check_temperatures_are_finite(threshold, design_day, room)?;
    check_design_day_is_colder(design_day, room)?;
    Ok(declaration())
}

#[cfg(test)]
mod tests {
    use hisim_component::{Component, Handover, WireEnum};
    use serde_json::{json, Map, Value};

    use super::*;
    use crate::config::HeatDistributionSystemType;
    use crate::ports::{HeatingCurveInputs, HeatingCurveOutputs};
    use crate::HeatingCurveTwin;

    /// A realized configuration of round fields, with one edit for a test case.
    fn config_with(edits: impl FnOnce(&mut Value)) -> Fields {
        let mut config = Map::new();
        config.insert(COMPONENT_ID_FIELD.to_owned(), json!({"name": CLASS_NAME, "building": null, "unit": null}));
        config.insert(THRESHOLD_FIELD.to_owned(), json!(18.0));
        config.insert(EMITTER_FIELD.to_owned(), json!(HeatDistributionSystemType::FloorHeating.value()));
        config.insert(DESIGN_DAY_FIELD.to_owned(), json!(-7.0));
        config.insert(ROOM_FIELD.to_owned(), json!(20.0));
        let mut config = Value::Object(config);
        edits(&mut config);
        serde_json::from_value(config).expect("a configuration object")
    }

    /// A run of one year at the asked resolution, with round dates and a part-load threshold.
    fn parameters(seconds_per_timestep: i64) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00",
            "end_date": "2022-01-01T00:00:00",
            "seconds_per_timestep": seconds_per_timestep,
            "year": 2021,
            "timesteps": 365_i64 * 24 * 3600 / seconds_per_timestep,
            "country": "DE",
            "weather_year": null,
            "part_load_above_seconds": 600.0,
            "surplus_control": true,
            "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// The declaration of a readable configuration, or the panic of a test that expects one.
    fn declared(config: &Fields, parameters: &SimulationParameters) -> Declaration {
        <HeatingCurveTwin as Component>::declare(config, parameters).expect("a declaration")
    }

    /// One refusal of `Component::declare`, or the panic of a test that expects one.
    fn refused(config: &Fields) -> Refusal {
        <HeatingCurveTwin as Component>::declare(config, &parameters(900)).expect_err("a refusal")
    }

    /// A hand-over whose port names are the ones the step binds; no step needs its configuration here.
    fn port_handover() -> Handover {
        let value = json!({
            "twin": "heating_curve",
            "class": FULL_CLASS_NAME,
            "component_name": CLASS_NAME,
            "config_class": "hisim.components.heating_curve.HeatingCurveControllerConfig",
            "config": {},
            "seconds_per_timestep": 900,
            "input_names": [ports::DAILY_AVERAGE_OUTSIDE_TEMPERATURE, ports::BUILDING_TEMPERATURE_MODIFIER],
            "connected_inputs": [true, true],
            "output_names": [ports::SPACE_HEATING_SUPPLY_TEMPERATURE_SET, ports::HEATING_SEASON],
            "attributes": {},
            "state_paths": [],
            "state_types": {}
        });
        Handover::parse(&value.to_string()).expect("a hand-over")
    }

    /// Catches a port out of Python's creation order, a quantity declared with another load type or unit, a unit
    /// symbol that no longer belongs to its member, or an input whose mandatory flag stopped following the wiring.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_quantities() {
        let declaration = declared(&config_with(|_| {}), &parameters(900));
        let interface = port_handover();
        let inputs = HeatingCurveInputs::bind(&interface).expect("the step's inputs bind");
        let outputs = HeatingCurveOutputs::bind(&interface).expect("the step's outputs bind");
        let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        assert_eq!(
            input_names,
            [inputs.daily_average_outside_temperature.name, inputs.building_temperature_modifier.name]
        );
        let output_names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
        assert_eq!(output_names, [outputs.supply_temperature_set.name, outputs.heating_season.name]);

        let day_mean = &declaration.inputs[0];
        assert_eq!(day_mean.load_type, LoadTypes::Temperature.name());
        assert_eq!(day_mean.unit, Units::Celsius.name());
        assert!(day_mean.mandatory, "the weather's day mean must be wired");
        assert!(!day_mean.allow_unconnected_mandatory);
        let raise = &declaration.inputs[1];
        assert_eq!(raise.load_type, LoadTypes::Temperature.name());
        assert_eq!(raise.unit, Units::Kelvin.name());
        assert!(!raise.mandatory, "a setup without an energy manager leaves the raise unwired");
        assert!(!raise.allow_unconnected_mandatory);
        assert_eq!(declaration.outputs[0].load_type, LoadTypes::Temperature.name());
        assert_eq!(declaration.outputs[0].unit, Units::Celsius.name());
        assert_eq!(declaration.outputs[1].load_type, LoadTypes::Any.name());
        assert_eq!(declaration.outputs[1].unit, Units::Binary.name());

        for input in &declaration.inputs {
            let unit = Units::from_wire(&input.unit).expect("a declared unit member");
            assert_eq!(input.unit_value, unit.value(), "{} names its unit's symbol", input.field_name);
        }
        for output in &declaration.outputs {
            let unit = Units::from_wire(&output.unit).expect("a declared unit member");
            assert_eq!(output.unit_value, unit.value(), "{} names its unit's symbol", output.field_name);
            assert!(output.energy_port.is_none(), "{} declares no energy port", output.field_name);
            assert!(output.component_types().is_empty(), "{} carries no component type", output.field_name);
            assert!(output.source_component_class.is_none(), "{} stands for no other class", output.field_name);
        }
    }

    /// Catches a default connection whose target is not a declared input or whose source output is no longer the one
    /// the source class names in Python. The weather supplies the mandatory day mean; the energy manager's raise is
    /// optional but has a default source too.
    #[test]
    fn both_default_connections_read_their_source_output_and_fill_a_declared_input() {
        let declaration = declared(&config_with(|_| {}), &parameters(900));
        let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        assert_eq!(declaration.default_connections.len(), DEFAULT_CONNECTION_GROUPS.len());

        let weather = declaration.default_connections.get(source::WEATHER).expect("the weather's default");
        assert_eq!(weather.len(), 1);
        assert_eq!(weather[0].source_output, source::WEATHER_DAILY_AVERAGE);
        assert_eq!(weather[0].target_input, ports::DAILY_AVERAGE_OUTSIDE_TEMPERATURE);
        assert!(input_names.contains(&weather[0].target_input.as_str()));

        let manager = declaration
            .default_connections
            .get(source::ENERGY_MANAGEMENT_SYSTEM)
            .expect("the energy manager's default");
        assert_eq!(manager.len(), 1);
        assert_eq!(manager[0].source_output, source::EMS_BUILDING_TEMPERATURE_MODIFIER);
        assert_eq!(manager[0].target_input, ports::BUILDING_TEMPERATURE_MODIFIER);
        assert!(input_names.contains(&manager[0].target_input.as_str()));
    }

    /// Catches a controller described as a dynamic component or aggregator: it declares no feed, channel, signal or
    /// carrier check, and the by-class rule reads an empty registry even from the controller itself.
    #[test]
    fn an_l2_controller_declares_no_dynamic_parts() {
        let declaration = declared(&config_with(|_| {}), &parameters(900));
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

    /// Catches a declaration that wrongly changes with the emitter, the resolved temperatures, the instance name or
    /// the run's resolution: those decide the curve the step draws, not a single port or connection.
    #[test]
    fn neither_the_configuration_nor_the_resolution_changes_the_declaration() {
        let baseline = declared(&config_with(|_| {}), &parameters(900));
        for emitter in HeatDistributionSystemType::MEMBERS {
            for (threshold, design_day, room) in [(16.0, -10.0, 22.0), (18.0, -7.0, 20.0), (20.0, -14.0, 20.0)] {
                let config = config_with(|config| {
                    config[EMITTER_FIELD] = json!(emitter.value());
                    config[THRESHOLD_FIELD] = json!(threshold);
                    config[DESIGN_DAY_FIELD] = json!(design_day);
                    config[ROOM_FIELD] = json!(room);
                    config[COMPONENT_ID_FIELD]["name"] = json!("AnotherCurve");
                });
                for seconds_per_timestep in [900, 60] {
                    assert_eq!(
                        declared(&config, &parameters(seconds_per_timestep)),
                        baseline,
                        "{} at {seconds_per_timestep} s declares the same ports",
                        emitter.value()
                    );
                }
            }
        }
    }

    /// Catches a configuration Python's constructor refuses that declares a system anyway: the central sizing check
    /// runs before the reader, so an unresolved field keeps its `ConfigSizingError`; a mistyped field, an unknown
    /// emitter, a missing identity or a design day no colder than the room keeps its `ValueError`.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let mut cases: Vec<(Fields, &str)> = Vec::new();
        for field in FIELDS {
            for value in [json!("AUTO"), Value::Null, json!(" ")] {
                cases.push((config_with(|config| config[field] = value), "ConfigSizingError"));
            }
            cases.push((
                config_with(|config| {
                    config.as_object_mut().expect("a configuration object").remove(field);
                }),
                "ConfigSizingError",
            ));
        }
        cases.push((config_with(|config| config[EMITTER_FIELD] = json!("NO_SUCH_EMITTER")), "ValueError"));
        cases.push((config_with(|config| config[THRESHOLD_FIELD] = json!("not a temperature")), "ValueError"));
        cases.push((config_with(|config| config[DESIGN_DAY_FIELD] = json!(20.0)), "ValueError"));
        cases.push((
            config_with(|config| {
                config.as_object_mut().expect("a configuration object").remove(COMPONENT_ID_FIELD);
            }),
            "ValueError",
        ));
        for (config, class_name) in &cases {
            let error = refused(config);
            assert_eq!(error.class_name, *class_name, "{error}");
        }
        let too_warm = refused(&config_with(|config| config[DESIGN_DAY_FIELD] = json!(20.0)));
        assert!(too_warm.message.contains("design day must be colder"), "{too_warm}");
    }

    /// Catches a twin that still uses `Component`'s refusing default instead of forwarding its class's declaration.
    #[test]
    fn the_twin_forwards_the_declaration() {
        let config = config_with(|_| {});
        let parameters = parameters(900);
        assert_eq!(
            <HeatingCurveTwin as Component>::declare(&config, &parameters).expect("declares"),
            declare(&config, &parameters).expect("declares")
        );
    }
}
