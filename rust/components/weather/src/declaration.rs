//! `Weather.__init__`'s declaration: what the constructor adds to a data source from its realized configuration and
//! the run's simulation parameters alone (`hisim_component::Declaration`, bead 4fhq.72).
//!
//! Python's `__init__` creates twelve outputs in a fixed order and no inputs. Every `add_output` leaves the
//! `postprocessing_flag`, `energy_port` and `source_component_class` of `hisim/component.py`'s `ComponentOutput` at
//! their defaults: weather publishes conditions, not energy, and `Weather.ENERGY_PORTS_EXEMPT_BECAUSE` says why. The
//! three `OutputAggregation.NONE` flags are postprocessing metadata, not part of a declaration. The class inherits
//! `DataSourceComponent(Component)`: `Component.__init__` starts the input, output and default-connection registries
//! empty, and neither class registers a static connection or a dynamic feed. Weather has no `CHANNELS` and no
//! resolution hook, so `DynamicConnectionResolver.is_aggregator` is false and `default_connections_for` is not
//! overridden: the feed rule is `by_class` over an empty registry.
//!
//! `Weather.__module__` is pinned to the package facade, so `get_full_classname()` is
//! `hisim.components.weather.Weather` rather than the submodule path. The configuration's station, path, data source,
//! design temperature and predictive-control flag decide no port; a forecasting weather writes a repository entry in
//! `i_simulate`, which neither adds a port nor is a refusal of Python's `__init__`. A set `weather_year` is the one
//! check of Python's constructor that refuses before the outputs are created.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::{Declaration, DeclaredOutput, FeedRule, Fields, Refusal, SimulationParameters};

use crate::ports::{
    ALTITUDE, APPARENT_ZENITH, AZIMUTH, DAILY_AVERAGE_OUTSIDE_TEMPERATURES, DIFFUSE_HORIZONTAL_IRRADIANCE,
    DIRECT_NORMAL_IRRADIANCE, DIRECT_NORMAL_IRRADIANCE_EXTRA, GLOBAL_HORIZONTAL_IRRADIANCE, PRESSURE,
    RELATIVE_HUMIDITY, TEMPERATURE_OUTSIDE, WIND_SPEED,
};
use crate::weather::{refuse_a_set_weather_year, WeatherConfig};

/// `Weather.get_classname`: the class's `__name__`.
const CLASS_NAME: &str = "Weather";
/// `Weather.get_full_classname`: the pinned `__module__` plus `__name__`.
const FULL_CLASS_NAME: &str = "hisim.components.weather.Weather";
/// `ComponentKinds.of(Weather).__name__`: `Weather` inherits `DataSourceComponent`.
const KIND: &str = "DataSourceComponent";

/// `Weather.__init__`'s twelve `add_output` calls, in Python's order, with the load type and unit of each quantity.
fn declared_outputs() -> Vec<DeclaredOutput> {
    let temperature = |name: &str| DeclaredOutput::new(name, LoadTypes::Temperature, Units::Celsius);
    let irradiance = |name: &str| DeclaredOutput::new(name, LoadTypes::Irradiance, Units::WattPerSquareMeter);
    let angle = |name: &str| DeclaredOutput::new(name, LoadTypes::Any, Units::Degrees);
    vec![
        temperature(TEMPERATURE_OUTSIDE),
        irradiance(DIRECT_NORMAL_IRRADIANCE),
        irradiance(DIRECT_NORMAL_IRRADIANCE_EXTRA),
        irradiance(DIFFUSE_HORIZONTAL_IRRADIANCE),
        irradiance(GLOBAL_HORIZONTAL_IRRADIANCE),
        angle(ALTITUDE),
        angle(AZIMUTH),
        angle(APPARENT_ZENITH),
        DeclaredOutput::new(WIND_SPEED, LoadTypes::Speed, Units::MeterPerSecond),
        DeclaredOutput::new(PRESSURE, LoadTypes::Pressure, Units::Pascal),
        DeclaredOutput::new(RELATIVE_HUMIDITY, LoadTypes::Humidity, Units::Percent),
        temperature(DAILY_AVERAGE_OUTSIDE_TEMPERATURES),
    ]
}

/// `Component::declare` for `WeatherTwin`: state the ports Python's `__init__` declares.
///
/// The realized configuration is read with [`Fields`] and the data source with its enum reader, so a configuration
/// the reader cannot decode cannot declare a system. The run's weather year is Python's own constructor check; no
/// other configuration field or simulation parameter changes a port.
///
/// # Errors
/// A `WeatherYearNotImplementedError` refusal for a set weather year; a `ValueError` refusal for a missing or
/// mistyped configuration field or an unknown data source.
pub fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let _weather_config = WeatherConfig::from_fields(config)?;
    refuse_a_set_weather_year(parameters)?;
    Ok(Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: Vec::new(),
        outputs: declared_outputs(),
        default_connections: BTreeMap::new(),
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
    use hisim_component::{Component, Handover, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::calculation::WeatherDataSourceEnum;
    use crate::ports::{WeatherOutputs, OUTPUT_NAMES};
    use crate::weather::{
        DATA_SOURCE_FIELD, HEATING_REFERENCE_TEMPERATURE_FIELD, LOCATION_FIELD, PREDICTIVE_CONTROL_FIELD,
        SOURCE_PATH_FIELD,
    };

    /// A realized `WeatherConfig` of round fields, with an edit for one test case.
    fn config_with(edits: impl FnOnce(&mut Value)) -> Fields {
        let mut config = json!({});
        let object = config.as_object_mut().expect("an object");
        object.insert(LOCATION_FIELD.to_string(), json!("Aachen"));
        object.insert(SOURCE_PATH_FIELD.to_string(), json!("/weather/aachen"));
        object.insert(DATA_SOURCE_FIELD.to_string(), json!(WeatherDataSourceEnum::DwdTry.value()));
        object.insert(HEATING_REFERENCE_TEMPERATURE_FIELD.to_string(), json!(-7.0));
        object.insert(PREDICTIVE_CONTROL_FIELD.to_string(), json!(false));
        edits(&mut config);
        serde_json::from_value(config).expect("a configuration object")
    }

    /// A run of one year at the asked resolution, with or without a selected weather year.
    fn parameters(weather_year: Option<i64>, seconds_per_timestep: i64) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00",
            "end_date": "2022-01-01T00:00:00",
            "seconds_per_timestep": seconds_per_timestep,
            "year": 2021,
            "timesteps": 365_i64 * 24 * 3600 / seconds_per_timestep,
            "country": "DE",
            "weather_year": weather_year,
            "part_load_above_seconds": 600.0,
            "surplus_control": true,
            "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// The declaration of a readable configuration, or the panic of a test that expects one.
    fn declared(config: &Fields, parameters: &SimulationParameters) -> Declaration {
        <crate::WeatherTwin as Component>::declare(config, parameters).expect("a declaration")
    }

    /// One refusal of `Component::declare`, or the panic of a test that expects one.
    fn refused(config: &Fields, parameters: &SimulationParameters) -> Refusal {
        <crate::WeatherTwin as Component>::declare(config, parameters).expect_err("a refusal")
    }

    /// A hand-over whose output names are the ports `WeatherOutputs::bind` expects.
    fn handover() -> Handover {
        let value = json!({
            "twin": "weather",
            "class": FULL_CLASS_NAME,
            "component_name": CLASS_NAME,
            "config_class": "hisim.components.weather.config.WeatherConfig",
            "config": {},
            "seconds_per_timestep": 900,
            "input_names": [],
            "connected_inputs": [],
            "output_names": OUTPUT_NAMES,
            "attributes": {},
            "state_paths": [],
            "state_types": {}
        });
        Handover::parse(&value.to_string()).expect("a hand-over")
    }

    /// The declared outputs are exactly the twelve ports the step binds, in `add_output` order, each with the load
    /// type and unit of its quantity and the unit's symbol; weather declares no input, energy port or postprocessing
    /// type on any of them.
    #[test]
    fn the_declared_outputs_are_the_step_s_ports_with_their_quantities() {
        let declaration = declared(&config_with(|_| {}), &parameters(None, 900));
        assert!(declaration.inputs.is_empty(), "a data source has no input");
        let names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
        let ports = WeatherOutputs::bind(&handover()).expect("the step's outputs bind");
        let step_names = [
            ports.air_temperature.name,
            ports.dni.name,
            ports.dni_extra.name,
            ports.dhi.name,
            ports.ghi.name,
            ports.altitude.name,
            ports.azimuth.name,
            ports.apparent_zenith.name,
            ports.wind_speed.name,
            ports.pressure.name,
            ports.relative_humidity.name,
            ports.daily_average_outside_temperature.name,
        ];
        assert_eq!(names.as_slice(), OUTPUT_NAMES.as_slice(), "the declaration keeps Python's order");
        assert_eq!(names.as_slice(), step_names, "every declared output is a port the step sets");

        for output in &declaration.outputs {
            let unit = Units::from_wire(&output.unit).expect("a declared unit");
            assert_eq!(output.unit_value, unit.value(), "{} names its unit's symbol", output.field_name);
            assert!(output.source_component_class.is_none(), "no output stands for a dynamic participant");
            assert!(output.energy_port.is_none(), "weather publishes conditions, no energy");
            assert!(output.component_types().is_empty(), "no output carries a postprocessing component type");
        }
        let quantity = |name: &str, load_type: LoadTypes, unit: Units| {
            let output =
                declaration.outputs.iter().find(|output| output.field_name == name).expect("a declared output");
            assert_eq!(output.load_type, load_type.name(), "{name} declares its load type");
            assert_eq!(output.unit, unit.name(), "{name} declares its unit");
            assert_eq!(output.unit_value, unit.value(), "{name} names its unit's symbol");
        };
        quantity(TEMPERATURE_OUTSIDE, LoadTypes::Temperature, Units::Celsius);
        for name in [
            DIRECT_NORMAL_IRRADIANCE,
            DIRECT_NORMAL_IRRADIANCE_EXTRA,
            DIFFUSE_HORIZONTAL_IRRADIANCE,
            GLOBAL_HORIZONTAL_IRRADIANCE,
        ] {
            quantity(name, LoadTypes::Irradiance, Units::WattPerSquareMeter);
        }
        for name in [ALTITUDE, AZIMUTH, APPARENT_ZENITH] {
            quantity(name, LoadTypes::Any, Units::Degrees);
        }
        quantity(WIND_SPEED, LoadTypes::Speed, Units::MeterPerSecond);
        quantity(PRESSURE, LoadTypes::Pressure, Units::Pascal);
        quantity(RELATIVE_HUMIDITY, LoadTypes::Humidity, Units::Percent);
        quantity(DAILY_AVERAGE_OUTSIDE_TEMPERATURES, LoadTypes::Temperature, Units::Celsius);
    }

    /// A data source has no static default connection, no dynamic feed, no channel and no published signal: the
    /// by-class rule reads an empty registry even from the weather itself.
    #[test]
    fn a_data_source_declares_no_default_wiring_or_channels() {
        let declaration = declared(&config_with(|_| {}), &parameters(None, 900));
        assert_eq!(declaration.class_name, CLASS_NAME);
        assert_eq!(declaration.full_class_name, FULL_CLASS_NAME);
        assert_eq!(declaration.kind, KIND);
        assert!(declaration.default_connections.is_empty());
        assert!(declaration.default_feeds.is_empty());
        assert_eq!(declaration.feed_rule, FeedRule::ByClass);
        assert!(!declaration.aggregator);
        assert!(declaration.channels.is_empty());
        assert!(declaration.published_signals.is_empty());
        assert!(declaration.carrier_check.is_none());
        assert!(declaration.feeds_from(&declaration, true).is_empty(), "the empty registry is read even from itself");
    }

    /// The station, reader, design temperature, forecasting flag and step length change the series or the step's
    /// repository writes, not the ports. Python's `__init__` declares the same outputs with `predictive_control` set,
    /// though the Rust twin refuses to step such a configuration.
    #[test]
    fn neither_the_configuration_nor_the_resolution_changes_the_declaration() {
        let run = parameters(None, 900);
        let baseline = declared(&config_with(|_| {}), &run);
        for source in WeatherDataSourceEnum::MEMBERS {
            let config = config_with(|config| config[DATA_SOURCE_FIELD] = json!(source.value()));
            assert_eq!(declared(&config, &run), baseline, "{} declares the same ports", source.name());
        }
        let another_station = config_with(|config| {
            config[LOCATION_FIELD] = json!("Madrid");
            config[SOURCE_PATH_FIELD] = json!("/weather/madrid");
            config[HEATING_REFERENCE_TEMPERATURE_FIELD] = json!(0.0);
        });
        assert_eq!(declared(&another_station, &run), baseline, "another station declares the same ports");
        let forecasting = config_with(|config| config[PREDICTIVE_CONTROL_FIELD] = json!(true));
        assert_eq!(declared(&forecasting, &run), baseline, "the forecast is a repository entry, not a port");
        for seconds_per_timestep in [60, 3600] {
            let resolution = parameters(None, seconds_per_timestep);
            assert_eq!(
                declared(&config_with(|_| {}), &resolution),
                baseline,
                "{seconds_per_timestep} s declares alike"
            );
        }
    }

    /// Python's `WeatherYearNotImplementedError` is the constructor's own refusal; an unknown enum member, a missing
    /// field and a field of the wrong kind are the `ValueError` refusals of the shared configuration reader.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let run = parameters(None, 900);
        let refused_configurations = [
            config_with(|config| config[DATA_SOURCE_FIELD] = json!("NO_SUCH_SOURCE")),
            config_with(|config| {
                config.as_object_mut().expect("an object").remove(SOURCE_PATH_FIELD);
            }),
            config_with(|config| config[PREDICTIVE_CONTROL_FIELD] = json!("yes")),
        ];
        for config in &refused_configurations {
            let error = refused(config, &run);
            assert_eq!(error.class_name, "ValueError", "{error}");
        }
        let error = refused(&config_with(|_| {}), &parameters(Some(2012), 900));
        assert_eq!(error.class_name, "WeatherYearNotImplementedError", "{error}");
        assert!(error.message.contains("weather_year=2012"), "{error}");
    }

    /// The component's own Python enum decodes from every member's name and value, and an unknown spelling names
    /// the Python class and its accepted spellings in the reader's refusal.
    #[test]
    fn every_data_source_wire_spelling_names_one_python_member() {
        for &source in WeatherDataSourceEnum::MEMBERS {
            assert_eq!(WeatherDataSourceEnum::from_wire(source.value()), Some(source), "{}", source.name());
            assert_eq!(source.name(), source.value(), "every member carries its name as its value");
            assert_eq!(source.qualified_name(), format!("WeatherDataSourceEnum.{}", source.name()));
        }
        let config = config_with(|config| config[DATA_SOURCE_FIELD] = json!("NO_SUCH_SOURCE"));
        let error = refused(&config, &parameters(None, 900));
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("WeatherDataSourceEnum"), "{error}");
        assert!(error.message.contains(WeatherDataSourceEnum::Epw.value()), "{error}");
    }
}
