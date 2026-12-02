//! `PVSystem.__init__`'s declaration (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead 4fhq.72): what
//! the constructor adds to the component from its realized configuration and the run's simulation parameters alone.
//!
//! Python's `__init__` (`hisim/components/generic_pv_system/pv_system.py`) declares eight mandatory weather inputs
//! and seven outputs. Five outputs carry an `EnergyPort`: the AC electricity produced, the sun consumed on the
//! modules, the sunlight the modules do not convert, and the inverter's loss into the heated zone or out of the
//! house. Only `ElectricityOutput` carries a `ComponentType` among its postprocessing flags. The last call of
//! `__init__` is `add_default_connections(get_default_connections_from_weather())`, one connection per input from
//! `Weather`'s output of the same field name. `PVSystem` inherits `PhysicsComponent`, not `DynamicComponent`: it
//! registers no dynamic feeds, no channels and no published signals, and reads participants by class.
//!
//! Nothing in this declaration depends on a configuration value or on the run: the installation location decides
//! *which of two fixed outputs carries the inverter's loss in a step*, not which ports exist; the peak power, the
//! predictive-control flag, the caches and the step length decide no port either. A declaration is given only after
//! the constructor's checks: the config's share of the rooftop potential, the decoding of its enums, the resolution
//! of its three sized fields, the component name's syntax and the types of every field `__init__` reads. Their
//! refusals keep Python's exception classes, so a configuration Python refuses cannot declare a system.

use std::collections::BTreeMap;

use hisim_component::component::AUTO_WIRE_SPELLING;
use hisim_component::loadtypes::{
    ComponentType, EnergyBalanceCarrier, EnergyRole, InandOutputType, InstallationLocation, LoadTypes, Units,
};
use hisim_component::{
    default_connections, refuse_unresolved_sized_fields, Declaration, DeclaredInput, DeclaredOutput,
    DefaultConnectionGroup, EnergyPortDeclaration, FeedRule, Fields, PostprocessingFlag, Refusal, SimulationParameters,
};
use serde_json::Value;

use crate::calculation::PVLibModuleAndInverterEnum;
use crate::ports::{
    APPARENT_ZENITH, AZIMUTH, DC_POWER_IN_WATT, DIFFUSE_HORIZONTAL_IRRADIANCE, DIRECT_NORMAL_IRRADIANCE,
    DIRECT_NORMAL_IRRADIANCE_EXTRA, ELECTRICITY_ENERGY_OUTPUT, ELECTRICITY_OUTPUT, GLOBAL_HORIZONTAL_IRRADIANCE,
    HEAT_LOSS_IN_WATT, HEAT_TO_HEATED_ZONE_IN_WATT, MODULE_LOSS_IN_WATT, SOLAR_POWER_ON_MODULES_IN_WATT,
    TEMPERATURE_OUTSIDE, WIND_SPEED,
};
use crate::pv_system::PvSystemConfig;

/// `PVSystem.get_classname`: the class's `__name__`.
const CLASS_NAME: &str = "PVSystem";

/// `PVSystem.get_full_classname`: `__module__ + "." + __name__`. The package's `__init__` re-exports the class, so
/// the module is `hisim.components.generic_pv_system`, not `...pv_system`.
const FULL_CLASS_NAME: &str = "hisim.components.generic_pv_system.PVSystem";

/// `ComponentKinds.of(PVSystem).__name__`: the class inherits `PhysicsComponent` and no other kind base.
const KIND: &str = "PhysicsComponent";

/// `Weather.get_classname()`, the source class of `get_default_connections_from_weather`.
const WEATHER_CLASS_NAME: &str = "Weather";

/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "PVSystemConfig";

/// `component_id`, the configuration's structured identity.
const COMPONENT_ID_FIELD: &str = "component_id";
/// `PVSystemConfig.share_of_maximum_pv_potential`, checked in the config's `__post_init__`.
const SHARE_FIELD: &str = "share_of_maximum_pv_potential";

/// `PVSystemConfig.power_in_watt`, sized from the roof.
const POWER_FIELD: &str = "power_in_watt";
/// `PVSystemConfig.installation_location`, sized from the building's technical room.
const LOCATION_FIELD: &str = "installation_location";
/// `PVSystemConfig.weather_identity`, sized from the weather.
const WEATHER_IDENTITY_FIELD: &str = "weather_identity";
/// The three fields `PVSystemConfig` declares through `sized_field`, in its order. `Component.__init__`'s
/// `cfg.auto_fields` refuses one that is still `AUTO`, `None` or blank; `PVSystem.__init__` calls
/// `concrete(config.installation_location)` before that.
const SIZED_FIELDS: [&str; 3] = [POWER_FIELD, LOCATION_FIELD, WEATHER_IDENTITY_FIELD];

/// The configuration's two database fields, decoded with `calculation.py`'s own enum.
const DATABASE_FIELDS: [&str; 2] = ["module_database", "inverter_database"];

/// One `add_input` of `PVSystem.__init__`: its field name, `LoadTypes`, `Units` and `mandatory`, in Python's order.
/// Every input is mandatory and none may stay unwired; the eight names come from `input_ports!` once.
const INPUTS: [(&str, LoadTypes, Units, bool); 8] = [
    (TEMPERATURE_OUTSIDE, LoadTypes::Temperature, Units::Celsius, true),
    (DIRECT_NORMAL_IRRADIANCE, LoadTypes::Irradiance, Units::WattPerSquareMeter, true),
    (DIRECT_NORMAL_IRRADIANCE_EXTRA, LoadTypes::Irradiance, Units::WattPerSquareMeter, true),
    (DIFFUSE_HORIZONTAL_IRRADIANCE, LoadTypes::Irradiance, Units::WattPerSquareMeter, true),
    (GLOBAL_HORIZONTAL_IRRADIANCE, LoadTypes::Irradiance, Units::WattPerSquareMeter, true),
    (AZIMUTH, LoadTypes::Any, Units::Degrees, true),
    (APPARENT_ZENITH, LoadTypes::Any, Units::Degrees, true),
    (WIND_SPEED, LoadTypes::Speed, Units::MeterPerSecond, true),
];

/// `PVSystem.get_default_connections_from_weather`: one connection per input, each from `Weather`'s output of the
/// same field name, in Python's order.
const WEATHER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: WEATHER_CLASS_NAME,
    connections: &[
        (TEMPERATURE_OUTSIDE, TEMPERATURE_OUTSIDE),
        (DIRECT_NORMAL_IRRADIANCE, DIRECT_NORMAL_IRRADIANCE),
        (DIRECT_NORMAL_IRRADIANCE_EXTRA, DIRECT_NORMAL_IRRADIANCE_EXTRA),
        (DIFFUSE_HORIZONTAL_IRRADIANCE, DIFFUSE_HORIZONTAL_IRRADIANCE),
        (GLOBAL_HORIZONTAL_IRRADIANCE, GLOBAL_HORIZONTAL_IRRADIANCE),
        (AZIMUTH, AZIMUTH),
        (APPARENT_ZENITH, APPARENT_ZENITH),
        (WIND_SPEED, WIND_SPEED),
    ],
};

/// `PVSystem.__init__`'s eight `add_input` calls.
fn declared_inputs() -> Vec<DeclaredInput> {
    INPUTS
        .iter()
        .map(|&(field_name, load_type, unit, mandatory)| DeclaredInput::new(field_name, load_type, unit, mandatory))
        .collect()
}

/// `PVSystem.__init__`'s seven `add_output` calls, in Python's order.
///
/// `EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE` is `EnergyPort(PRODUCTION, ROOM_HEAT)`, assigned below the
/// `EnergyPort` class in `hisim/energy_port.py`; the other four ports are constructed in `__init__` itself. The
/// `DISPLAY_IN_WEBTOOL` flag of `ElectricityEnergyOutput` is no `ComponentType`, and no output stands for a
/// dynamic participant.
fn declared_outputs() -> Vec<DeclaredOutput> {
    let electricity = EnergyBalanceCarrier::Electricity;
    let solar = EnergyBalanceCarrier::Solar;
    let power = |name: &str, load_type| DeclaredOutput::new(name, load_type, Units::Watt);
    vec![
        power(ELECTRICITY_OUTPUT, LoadTypes::Electricity)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Production, electricity))
            .with_postprocessing_flags(&[
                PostprocessingFlag::InandOutputType(InandOutputType::ElectricityProduction),
                PostprocessingFlag::ComponentType(ComponentType::Pv),
            ]),
        DeclaredOutput::new(ELECTRICITY_ENERGY_OUTPUT, LoadTypes::Electricity, Units::WattHour).displayed_in_webtool(),
        power(SOLAR_POWER_ON_MODULES_IN_WATT, LoadTypes::Irradiance)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Consumption, solar)),
        power(DC_POWER_IN_WATT, LoadTypes::Electricity),
        power(MODULE_LOSS_IN_WATT, LoadTypes::Heating)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Loss, solar)),
        power(HEAT_TO_HEATED_ZONE_IN_WATT, LoadTypes::Heating)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat)),
        power(HEAT_LOSS_IN_WATT, LoadTypes::Heating)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Loss, electricity)),
    ]
}

/// The declaration every realized configuration of `PVSystem` gives: a class constant, as Python's `__init__` has
/// no branch on the configuration or the simulation parameters before it adds a port.
fn declared() -> Declaration {
    Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: declared_inputs(),
        outputs: declared_outputs(),
        default_connections: default_connections([WEATHER_GROUP]),
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::ByClass,
        aggregator: false,
        channels: Vec::new(),
        published_signals: Vec::new(),
        carrier_check: None,
    }
}

/// Whether a sized field's wire value decodes to `AutoSize.AUTO` (`"AUTO"` or an absent field) or `None`, so
/// Python's enum decoder never sees it. A blank string is a spelling the decoder refuses, not a sentinel.
fn value_is_auto(config: &Fields, field: &str) -> bool {
    match config.value(field) {
        Ok(Value::String(text)) => text == AUTO_WIRE_SPELLING,
        Ok(Value::Null) | Err(_) => true,
        Ok(_) => false,
    }
}

/// `PVSystemConfig.__post_init__`: the rooftop share is a fraction in `[0, 1]`. A missing field holds the
/// dataclass's default of 1.0; a null is Python's `None`, whose comparison raises a `TypeError`.
///
/// # Errors
/// A `TypeError` for a null share, a `ValueError` for one outside the interval or of another type.
fn refuse_a_share_that_is_not_a_share(config: &Fields) -> Result<(), Refusal> {
    let value = match config.value(SHARE_FIELD) {
        Ok(value) => value,
        Err(_) => return Ok(()),
    };
    if value.is_null() {
        return Err(Refusal::new(
            "TypeError",
            "'<=' not supported between instances of 'float' and 'NoneType': the share of the maximum PV potential \
             must be a number.",
        ));
    }
    let share = config.f64(SHARE_FIELD)?;
    if !(0.0..=1.0).contains(&share) {
        return Err(Refusal::value_error(format!(
            "The share of the maximum PV potential is a fraction between 0 and 1, not {share:?}. It is multiplied \
             onto the array's maximum power, so a percentage or a negative value would size a different array in \
             silence."
        )));
    }
    Ok(())
}

/// `dataclasses_json`'s decoding of `PVSystemConfig`'s three enum fields, before `PVSystem.__init__` runs. The
/// location is skipped when it is unresolved: Python decodes those values to the sizing sentinel or `None`, not to
/// an `InstallationLocation` member.
///
/// # Errors
/// A `ValueError` refusal for an unknown member spelling or a field that is not a string, as
/// [`Fields::wire_enum`] raises.
fn read_configuration_enums(config: &Fields) -> Result<(), Refusal> {
    for field in DATABASE_FIELDS {
        let _database: PVLibModuleAndInverterEnum = config.wire_enum(field)?;
    }
    if !value_is_auto(config, LOCATION_FIELD) {
        let _location: InstallationLocation = config.wire_enum(LOCATION_FIELD)?;
    }
    Ok(())
}

/// `PVSystem.__init__`'s first check, `concrete(config.installation_location)`: an unresolved location is refused
/// before any port is added. A null location passes `concrete` and is refused by [`refuse_auto_fields`] with the
/// same Python exception class.
///
/// # Errors
/// A `ConfigSizingError` refusal for a location that is still `AUTO` or absent.
fn refuse_an_unresolved_location(config: &Fields) -> Result<(), Refusal> {
    let unresolved = match config.value(LOCATION_FIELD) {
        Ok(Value::String(text)) => text == AUTO_WIRE_SPELLING,
        Ok(_) => false,
        Err(_) => true,
    };
    if unresolved {
        return Err(Refusal::new("ConfigSizingError", "expected a concrete value, got the unresolved AUTO"));
    }
    Ok(())
}

/// `Component.get_component_name()` returns `config.component_id.key`: the present identity parts joined by
/// underscores, with the name last. Only Python's refusals read it; a declaration's port names carry no instance
/// name.
///
/// # Errors
/// A `KeyError` refusal for a configuration without a `component_id` object, and the `ValueError` refusals of
/// [`Fields`] for one that holds no name or holds it in another type.
fn component_key(config: &Fields) -> Result<String, Refusal> {
    if config.value(COMPONENT_ID_FIELD).is_err() {
        return Err(Refusal::new("KeyError", "'component_id'"));
    }
    let identity = config.fields(COMPONENT_ID_FIELD)?;
    let name = identity.str("name")?;
    let mut key = String::new();
    for part in ["building", "unit"] {
        if let Some(text) = identity.value(part).ok().and_then(Value::as_str) {
            key.push_str(text);
            key.push('_');
        }
    }
    key.push_str(name);
    Ok(key)
}

/// `Component::declare` for `PvSystemTwin`: state the ports Python's `__init__` declares.
///
/// The configuration's fields are read with [`Fields`] and its enums with [`Fields::wire_enum`]; the constructor's
/// own checks then run in `PVSystemConfig`'s and `PVSystem.__init__`'s order, so a configuration Python refuses is
/// refused here too. The run's simulation parameters decide no port of a PV system, but a whole component declares
/// from them just as it builds from them.
///
/// # Errors
/// A `ConfigSizingError` refusal for an unresolved sized field; a `ValueError` for a share outside `[0, 1]`, an
/// unknown enum member or a missing/mistyped configuration field; a `TypeError` for a
/// null share; a `KeyError` for a missing `component_id`.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    // Config construction: `PVSystemConfig.__post_init__` and `dataclasses_json`'s enum decoders.
    refuse_a_share_that_is_not_a_share(config)?;
    read_configuration_enums(config)?;
    // `PVSystem.__init__` before `Component.__init__`: `concrete(config.installation_location)`.
    refuse_an_unresolved_location(config)?;
    // `Component.__init__`: `cfg.auto_fields`, then the types of every field the component reads. The name's syntax
    // is the configuration reader's, checked before the hand-over was written (`hisim_component::component`).
    let key = component_key(config)?;
    refuse_unresolved_sized_fields(config, &key, CONFIG_CLASS_NAME, &SIZED_FIELDS)?;
    let _read: PvSystemConfig = PvSystemConfig::from_fields(config)?;
    Ok(declared())
}

#[cfg(test)]
mod tests {
    use hisim_component::{Component, Handover, WireEnum};
    use serde_json::json;

    use super::*;
    use crate::PvSystemTwin;

    /// A real whole hand-over of a 900 s PV system in an unheated space, as Python writes it.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The example's realized configuration and simulation parameters, the two things `declare` reads.
    fn example() -> (Fields, SimulationParameters, Handover) {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let parameters = handover.parameters().expect("a whole hand-over").clone();
        (handover.config.clone(), parameters, handover)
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
        PvSystemTwin::declare(config, parameters).expect("a declaration")
    }

    /// One declared output, by its Python field name.
    fn output<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredOutput {
        declaration.outputs.iter().find(|output| output.field_name == name).expect("a declared output")
    }

    /// The eight declared input names, in Python's order, from the `add_input` table.
    fn input_names() -> Vec<&'static str> {
        INPUTS.iter().map(|&(name, ..)| name).collect()
    }

    /// The seven declared output names, in Python's order.
    const OUTPUT_NAMES: [&str; 7] = [
        ELECTRICITY_OUTPUT,
        ELECTRICITY_ENERGY_OUTPUT,
        SOLAR_POWER_ON_MODULES_IN_WATT,
        DC_POWER_IN_WATT,
        MODULE_LOSS_IN_WATT,
        HEAT_TO_HEATED_ZONE_IN_WATT,
        HEAT_LOSS_IN_WATT,
    ];

    /// The declared ports are exactly the ports the step binds, under the names `input_ports!` and
    /// `output_ports!` write once, each with its unit's symbol; a missing or renamed port would leave the Rust
    /// loop with a wire it cannot place.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_unit_symbols() {
        let (config, parameters, handover) = example();
        let declaration = declared(&config, &parameters);
        let declared_inputs: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        let declared_outputs: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
        assert_eq!(declared_inputs, input_names());
        assert_eq!(declared_outputs, OUTPUT_NAMES);
        assert_eq!(handover.input_names, input_names());
        assert_eq!(handover.output_names, OUTPUT_NAMES);
        for input in &declaration.inputs {
            assert!(input.mandatory, "{} must be wired", input.field_name);
            assert!(!input.allow_unconnected_mandatory, "{} may not stay unwired", input.field_name);
            let symbol = Units::from_wire(&input.unit).map(Units::value);
            assert_eq!(Some(input.unit_value.as_str()), symbol, "{} names its unit's symbol", input.field_name);
        }
        for port in &declaration.outputs {
            let symbol = Units::from_wire(&port.unit).map(Units::value);
            assert_eq!(Some(port.unit_value.as_str()), symbol, "{} names its unit's symbol", port.field_name);
            assert!(port.source_component_class.is_none(), "no output stands for a dynamic participant");
        }
    }

    /// Each weather input declares the quantity it carries: four irradiances in W/m², a temperature in °C, two
    /// angles in degrees and a wind speed in m/s. A port with the wrong load type would be wired to the wrong
    /// series.
    #[test]
    fn every_input_declares_the_quantity_of_its_weather_series() {
        let (config, parameters, _) = example();
        let declaration = declared(&config, &parameters);
        let irradiances = [
            DIRECT_NORMAL_IRRADIANCE,
            DIRECT_NORMAL_IRRADIANCE_EXTRA,
            DIFFUSE_HORIZONTAL_IRRADIANCE,
            GLOBAL_HORIZONTAL_IRRADIANCE,
        ];
        for input in &declaration.inputs {
            let name = input.field_name.as_str();
            let (load_type, unit) = if irradiances.contains(&name) {
                (LoadTypes::Irradiance, Units::WattPerSquareMeter)
            } else if [AZIMUTH, APPARENT_ZENITH].contains(&name) {
                (LoadTypes::Any, Units::Degrees)
            } else if name == TEMPERATURE_OUTSIDE {
                (LoadTypes::Temperature, Units::Celsius)
            } else {
                assert_eq!(name, WIND_SPEED);
                (LoadTypes::Speed, Units::MeterPerSecond)
            };
            assert_eq!(input.load_type, load_type.name(), "{name}");
            assert_eq!(input.unit, unit.name(), "{name}");
        }
    }

    /// Only the five energy flows declare an `EnergyPort`, each with the role and carrier of its quantity; only
    /// `ElectricityOutput` carries a `ComponentType` among its postprocessing flags. The energy output, the DC
    /// split and the postprocessing flag of the energy output declare neither.
    #[test]
    fn only_the_energy_flows_declare_a_port_and_only_the_ac_output_a_component_type() {
        let (config, parameters, _) = example();
        let declaration = declared(&config, &parameters);
        let port = |name: &str, role: EnergyRole, carrier: EnergyBalanceCarrier| {
            assert_eq!(
                output(&declaration, name).energy_port,
                Some(EnergyPortDeclaration::new(role, carrier)),
                "{name}"
            );
        };
        port(ELECTRICITY_OUTPUT, EnergyRole::Production, EnergyBalanceCarrier::Electricity);
        port(SOLAR_POWER_ON_MODULES_IN_WATT, EnergyRole::Consumption, EnergyBalanceCarrier::Solar);
        port(MODULE_LOSS_IN_WATT, EnergyRole::Loss, EnergyBalanceCarrier::Solar);
        port(HEAT_TO_HEATED_ZONE_IN_WATT, EnergyRole::Production, EnergyBalanceCarrier::RoomHeat);
        port(HEAT_LOSS_IN_WATT, EnergyRole::Loss, EnergyBalanceCarrier::Electricity);
        for name in OUTPUT_NAMES {
            let declared = output(&declaration, name);
            let has_port = declared.energy_port.is_some();
            assert_eq!(has_port, name != ELECTRICITY_ENERGY_OUTPUT && name != DC_POWER_IN_WATT, "{name}");
            let expected = if name == ELECTRICITY_OUTPUT {
                vec![ComponentType::Pv.qualified_name().to_string()]
            } else {
                Vec::new()
            };
            assert_eq!(declared.component_types(), expected, "{name} keeps its postprocessing flags");
            assert!(
                declared.energy_port.as_ref().is_none_or(|port| { port.environment.is_none() && !port.negated }),
                "{name} publishes with its role's sign and names no environment"
            );
        }
    }

    /// `get_default_connections_from_weather` reads one output of `Weather` per declared input, in Python's order;
    /// the PV system is a physics component, not an aggregator, so no feed, channel or signal can grow on it.
    #[test]
    fn the_weather_connections_read_declared_ports_and_nothing_can_grow() {
        let (config, parameters, _) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.class_name, CLASS_NAME);
        assert_eq!(declaration.full_class_name, FULL_CLASS_NAME);
        assert_eq!(declaration.kind, KIND);
        assert_eq!(declaration.default_connections.len(), 1, "only Weather is a default source");
        let connections = &declaration.default_connections[WEATHER_CLASS_NAME];
        let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        assert_eq!(connections.len(), input_names.len());
        for (index, connection) in connections.iter().enumerate() {
            assert_eq!(connection.source_output, connection.target_input, "Weather's output of the same name");
            assert_eq!(connection.target_input, input_names[index]);
            assert!(input_names.contains(&connection.target_input.as_str()), "PVSystem declares it");
        }
        assert!(declaration.default_feeds.is_empty());
        assert_eq!(declaration.feed_rule, FeedRule::ByClass);
        assert!(!declaration.aggregator);
        assert!(declaration.channels.is_empty());
        assert!(declaration.published_signals.is_empty());
        assert!(declaration.carrier_check.is_none());
        assert!(declaration.feeds_from(&declaration, true).is_empty(), "the empty registry is read even from itself");
    }

    /// The location decides which heat output carries the losses, not which ports exist; neither the array's size,
    /// the predictive-control flag, the run's step length nor the run's window changes a declaration. A forecasting
    /// PV system is refused by the *step* with `NotImplementedError`, but its Python constructor declares normally.
    #[test]
    fn no_configuration_or_resolution_changes_the_ports() {
        let (config, parameters, _) = example();
        let baseline = declared(&config, &parameters);
        for location in ["heated_zone", "HEATED_ZONE", "unheated_space", "UNHEATED_SPACE", "outdoors", "OUTDOORS"] {
            let config = config_with(|value| value[LOCATION_FIELD] = json!(location));
            assert_eq!(declared(&config, &parameters), baseline, "{location} declares the same ports");
        }
        let bigger = config_with(|value| {
            value[POWER_FIELD] = json!(20_000.0);
            value["predictive_control"] = json!(true);
            value["prediction_horizon"] = json!(86_400);
            value["load_module_data"] = json!(true);
        });
        assert_eq!(declared(&bigger, &parameters), baseline, "another array declares the same ports");
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        shorter.start_date = "2021-01-01T00:00:00".to_string();
        assert_eq!(declared(&config, &shorter), baseline, "a 60 s run declares the same ports");
    }

    /// Every check `PVSystemConfig` and `PVSystem.__init__` make before they add a port refuses with Python's
    /// exception class: an unresolved sized field, an unknown enum spelling, a share outside `[0, 1]`, an unusable
    /// component name, a missing field and a mistyped field.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters, _) = example();
        let mut cases: Vec<(&str, Fields, &str)> = Vec::new();
        let mut push = |label, edits: &mut dyn FnMut(&mut Value), class_name| {
            cases.push((label, config_with(edits), class_name));
        };
        for field in SIZED_FIELDS {
            push("an AUTO sized field", &mut |value| value[field] = json!(AUTO_WIRE_SPELLING), "ConfigSizingError");
            push("a null sized field", &mut |value| value[field] = Value::Null, "ConfigSizingError");
        }
        push(
            "a blank weather identity",
            &mut |value| value[WEATHER_IDENTITY_FIELD] = json!("   "),
            "ConfigSizingError",
        );
        push(
            "a missing location",
            &mut |value| {
                value.as_object_mut().expect("an object").remove(LOCATION_FIELD);
            },
            "ConfigSizingError",
        );
        push("an unknown location", &mut |value| value[LOCATION_FIELD] = json!("cellar"), "ValueError");
        push("an unknown database", &mut |value| value[DATABASE_FIELDS[0]] = json!("NO_SUCH_DATABASE"), "ValueError");
        push("a share above one", &mut |value| value[SHARE_FIELD] = json!(5.0), "ValueError");
        push("a negative share", &mut |value| value[SHARE_FIELD] = json!(-1.0), "ValueError");
        push("a null share", &mut |value| value[SHARE_FIELD] = Value::Null, "TypeError");
        push(
            "a missing component identity",
            &mut |value| {
                value.as_object_mut().expect("an object").remove(COMPONENT_ID_FIELD);
            },
            "KeyError",
        );
        push(
            "a missing configuration field",
            &mut |value| {
                value.as_object_mut().expect("an object").remove("module_name");
            },
            "ValueError",
        );
        push("a mistyped configuration field", &mut |value| value["azimuth"] = json!("south"), "ValueError");
        for (label, config, class_name) in &cases {
            let error = PvSystemTwin::declare(config, &parameters).expect_err("a refused configuration");
            assert_eq!(&error.class_name, class_name, "{label}: {error}");
        }
    }
}
