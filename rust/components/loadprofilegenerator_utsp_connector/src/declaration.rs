//! `UtspLpgConnector.__init__`'s declaration (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead
//! 4fhq.72): what the constructor adds to the component from its realized configuration and the run's simulation
//! parameters alone.
//!
//! `UtspLpgConnector` inherits `cp.DataSourceComponent`, whose `__init__` is `Component.__init__` and adds no port,
//! static default connection or dynamic feed. Python's `__init__` calls `build` before it declares any port: `build`
//! reads the shipped profile, a cache entry or the LoadProfileGenerator's result files and derives the five series,
//! but adds no port either. It then creates two optional warm-water inputs and eight outputs, in the order below.
//! Five of those outputs carry an `EnergyPort`: the residents' and the devices' heat gains are
//! `EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE`, the appliances' electricity is a consumption of electricity,
//! the residents' body heat is a consumption of room heat from the `RESIDENTS` environment node, and the appliance
//! electricity that leaves the house is an electricity loss. The two postprocessing flags of the electricity
//! outputs are `InandOutputType` and `OutputPostprocessingRules` members, so `declaration_of` writes no
//! `ComponentType` for any output.
//!
//! No field of the configuration and no simulation parameter decides a port: the acquisition mode, the household,
//! the appliance flag, the cars and `predictive_control` change what `build` reads or what `i_simulate` writes into
//! Python's simulation repository, never which ports exist. The class has no `default_connections_for` hook, so
//! its feed rule is `by_class` with an empty registry, and it is not an aggregator (it declares no `CHANNELS` and
//! no resolution hook): a wired system reads its ports by name.
//!
//! A declaration is given only after the constructor's configuration checks: the shared `Fields` readers, the
//! acquisition-mode enum reader and the decode of the whole realized configuration. `build`'s lookup of a shipped
//! predefined profile name (`HISIMPATH["occupancy"]`, a `KeyError` for an unknown name) follows from the
//! configuration alone and is reproduced here. Whether the profile files or cache entries exist, whether an
//! external profile directory is usable, and the 24 h forecast a predictive-control run publishes into the
//! simulation repository belong to the run, not to what a component declares: the running component still refuses
//! an unreadable profile source at construction, and its Rust twin refuses predictive control with Python's
//! `NotImplementedError`, while Python's `__init__` declares no port for the forecast.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{
    EnergyBalanceCarrier, EnergyRole, EnvironmentNode, InandOutputType, LoadTypes, Units,
};
use hisim_component::{
    Declaration, DeclaredInput, DeclaredOutput, EnergyPortDeclaration, FeedRule, Fields, PostprocessingFlag, Refusal,
    SimulationParameters,
};

use crate::loadprofilegenerator_utsp_connector::{
    LpgDataAcquisitionMode, UtspLpgConnectorConfig, DEFAULT_PREDEFINED_PROFILE,
};
use crate::ports::{
    APPLIANCE_ELECTRICITY_NOT_RELEASED_INDOORS_IN_WATT, BODY_HEAT_TO_BUILDING_IN_WATT, ELECTRICAL_ENERGY_CONSUMPTION,
    ELECTRICAL_POWER_CONSUMPTION, HEATING_BY_DEVICES, HEATING_BY_RESIDENTS, NUMBER_OF_RESIDENTS, WATER_CONSUMPTION,
    WW_MASS_INPUT, WW_TEMPERATURE_INPUT,
};
use crate::utils;

/// `UtspLpgConnector.get_classname`: the class's `__name__`.
const CLASS_NAME: &str = "UtspLpgConnector";
/// `UtspLpgConnector.get_full_classname`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str = "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector";
/// `ComponentKinds.of(UtspLpgConnector).__name__`: the one kind base class it inherits.
const KIND: &str = "DataSourceComponent";

/// `UtspLpgConnectorConfig.component_id`, the nested object `Component.get_component_name` reads.
const COMPONENT_ID: &str = "component_id";
/// `ComponentID.name`, the name of the component and of its cache entries.
const NAME: &str = "name";
/// `UtspLpgConnectorConfig.data_acquisition_mode`, the one enum field a realized configuration carries.
const DATA_ACQUISITION_MODE: &str = "data_acquisition_mode";

/// `EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE`: `EnergyPort(PRODUCTION, ROOM_HEAT)`.
fn heat_released_into_the_heated_zone() -> EnergyPortDeclaration {
    EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat)
}

/// `UtspLpgConnector.__init__`'s two `add_input` calls, in Python's order: both are optional, and neither allows an
/// unconnected mandatory input because Python leaves `mandatory=False` and the flag's default.
fn declared_inputs() -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(WW_MASS_INPUT, LoadTypes::WarmWater, Units::KgPerSec, false),
        DeclaredInput::new(WW_TEMPERATURE_INPUT, LoadTypes::Temperature, Units::Celsius, false),
    ]
}

/// `UtspLpgConnector.__init__`'s eight `add_output` calls, in Python's order.
///
/// The electricity power output's `postprocessing_flag` holds `InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED`
/// and the electricity energy output's holds `OutputPostprocessingRules.DISPLAY_IN_WEBTOOL`; neither is a
/// `ComponentType`, so the oracle's filter leaves `component_types` empty. No output stands for a dynamic
/// participant's class.
fn declared_outputs() -> Vec<DeclaredOutput> {
    vec![
        DeclaredOutput::new(NUMBER_OF_RESIDENTS, LoadTypes::Any, Units::Any),
        DeclaredOutput::new(HEATING_BY_RESIDENTS, LoadTypes::Heating, Units::Watt)
            .with_energy_port(heat_released_into_the_heated_zone()),
        DeclaredOutput::new(HEATING_BY_DEVICES, LoadTypes::Heating, Units::Watt)
            .with_energy_port(heat_released_into_the_heated_zone()),
        DeclaredOutput::new(ELECTRICAL_POWER_CONSUMPTION, LoadTypes::Electricity, Units::Watt)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::Electricity))
            .with_postprocessing_flags(&[PostprocessingFlag::InandOutputType(
                InandOutputType::ElectricityConsumptionUncontrolled,
            )]),
        DeclaredOutput::new(ELECTRICAL_ENERGY_CONSUMPTION, LoadTypes::Electricity, Units::WattHour)
            .displayed_in_webtool(),
        DeclaredOutput::new(WATER_CONSUMPTION, LoadTypes::WarmWater, Units::Liter),
        DeclaredOutput::new(BODY_HEAT_TO_BUILDING_IN_WATT, LoadTypes::Heating, Units::Watt).with_energy_port(
            EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::RoomHeat)
                .with_environment(EnvironmentNode::Residents),
        ),
        DeclaredOutput::new(APPLIANCE_ELECTRICITY_NOT_RELEASED_INDOORS_IN_WATT, LoadTypes::Electricity, Units::Watt)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Loss, EnergyBalanceCarrier::Electricity)),
    ]
}

/// The realized configuration and its acquisition mode, read with [`Fields`] and the enum reader.
///
/// Python's `Component.__init__` reads `config.component_id.key` for the component name, and the realized
/// configuration has been decoded before a whole component sees it. The shared [`Fields`] readers and the crate's
/// typed decode ([`UtspLpgConnectorConfig::from_fields`]) read it again here, so a missing or mistyped field is
/// refused rather than defaulted.
///
/// # Errors
/// A `ValueError` refusal for a missing or mistyped configuration field, or an acquisition mode that names no
/// member of `LpgDataAcquisitionMode`.
fn read_configuration(config: &Fields) -> Result<(UtspLpgConnectorConfig, LpgDataAcquisitionMode), Refusal> {
    let identity = config.fields(COMPONENT_ID)?;
    let _component_name = identity.str(NAME)?;
    let mode = config.wire_enum::<LpgDataAcquisitionMode>(DATA_ACQUISITION_MODE)?;
    let realized = UtspLpgConnectorConfig::from_fields(config)?;
    Ok((realized, mode))
}

/// `build`'s lookup of a shipped predefined profile in `utils.HISIMPATH["occupancy"]`.
///
/// Only the predefined mode without an external directory reads that dictionary. Its `KeyError` for a name no
/// profile ships, and for the AVG profile's missing device-heat file, follows from the configuration alone;
/// `utils::occupancy_files` states the dictionary once for the step and for this check. The directory only shapes
/// the file paths the lookup returns, which a declaration discards. The external directory's existence is a
/// question about the machine, not about the configuration, and is left to construction.
///
/// # Errors
/// A `KeyError` refusal for a predefined profile name or one of its file keys that the shipped inputs lack.
fn refuse_an_unshipped_profile(
    config: &UtspLpgConnectorConfig,
    mode: LpgDataAcquisitionMode,
    parameters: &SimulationParameters,
) -> Result<(), Refusal> {
    if mode != LpgDataAcquisitionMode::UsePredefinedProfile || config.predefined_loadprofile_filepaths.is_some() {
        return Ok(());
    }
    let name = config.name_of_predefined_loadprofile.as_deref().unwrap_or(DEFAULT_PREDEFINED_PROFILE);
    let inputs_directory = parameters.inputs_directory.as_deref().unwrap_or_default();
    let _files = utils::occupancy_files(inputs_directory, name, config.profile_with_washing_machine_and_dishwasher)?;
    Ok(())
}

/// `Component::declare` for `UtspConnectorTwin`: state the ports Python's `__init__` declares.
///
/// The configuration's fields are read with [`Fields`] and the acquisition mode with its enum reader; the
/// constructor's one configuration-only refusal, an unshipped predefined profile, runs before the declaration.
/// Neither the configuration nor the run's step length decides a port, but a whole component declares from both
/// just as it builds from both.
///
/// # Errors
/// A `ValueError` refusal for a missing or mistyped configuration field or an unknown acquisition mode, and a
/// `KeyError` refusal for a predefined profile the shipped inputs do not carry.
pub fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let (realized, mode) = read_configuration(config)?;
    refuse_an_unshipped_profile(&realized, mode, parameters)?;
    Ok(Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: declared_inputs(),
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
    use hisim_component::{Handover, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::ports::{UtspConnectorInputs, UtspConnectorOutputs};

    /// A recorded whole hand-over of the cached CHR01 profile, a 900 s January week.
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
        declare(config, parameters).expect("a declaration")
    }

    /// One declared output, by its Python field name.
    fn output<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredOutput {
        declaration.outputs.iter().find(|output| output.field_name == name).expect("a declared output")
    }

    /// The input constants, in the order `UtspConnectorInputs` binds them.
    const INPUT_NAMES: [&str; 2] = [WW_MASS_INPUT, WW_TEMPERATURE_INPUT];
    /// The output constants, in the order `UtspConnectorOutputs` binds them.
    const OUTPUT_NAMES: [&str; 8] = [
        NUMBER_OF_RESIDENTS,
        HEATING_BY_RESIDENTS,
        HEATING_BY_DEVICES,
        ELECTRICAL_POWER_CONSUMPTION,
        ELECTRICAL_ENERGY_CONSUMPTION,
        WATER_CONSUMPTION,
        BODY_HEAT_TO_BUILDING_IN_WATT,
        APPLIANCE_ELECTRICITY_NOT_RELEASED_INDOORS_IN_WATT,
    ];
    /// The five outputs that carry an `EnergyPort`.
    const PORTED_OUTPUTS: [&str; 5] = [
        HEATING_BY_RESIDENTS,
        HEATING_BY_DEVICES,
        ELECTRICAL_POWER_CONSUMPTION,
        BODY_HEAT_TO_BUILDING_IN_WATT,
        APPLIANCE_ELECTRICITY_NOT_RELEASED_INDOORS_IN_WATT,
    ];

    /// Every declared port is one the step binds, under one spelling and in Python's order; each carries the symbol
    /// of the unit it names and stands for no dynamic participant. A port renamed on one side alone would leave the
    /// step with a wire it cannot place.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_unit_symbols() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = UtspConnectorInputs::bind(&handover).expect("binds");
        let outputs = UtspConnectorOutputs::bind(&handover).expect("binds");
        let bound_inputs = [inputs.ww_mass_input.name, inputs.ww_temperature_input.name];
        let bound_outputs = [
            outputs.number_of_residents.name,
            outputs.heating_by_residents.name,
            outputs.heating_by_devices.name,
            outputs.electricity_output.name,
            outputs.electricity_energy_output.name,
            outputs.water_consumption.name,
            outputs.body_heat_to_building.name,
            outputs.appliance_electricity_not_released_indoors.name,
        ];
        let declared_inputs: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        let declared_outputs: Vec<&str> = declaration.outputs.iter().map(|port| port.field_name.as_str()).collect();
        assert_eq!(declared_inputs, INPUT_NAMES);
        assert_eq!(bound_inputs, INPUT_NAMES, "the step binds the declared inputs");
        assert_eq!(declared_outputs, OUTPUT_NAMES);
        assert_eq!(bound_outputs, OUTPUT_NAMES, "the step binds the declared outputs");

        for input in &declaration.inputs {
            assert!(!input.mandatory, "{} is an optional input", input.field_name);
            assert!(!input.allow_unconnected_mandatory, "{} allows nothing it does not need", input.field_name);
            assert_eq!(
                input.unit_value,
                Units::from_wire(&input.unit).map(Units::value).expect("a declared unit"),
                "{} names its unit's symbol",
                input.field_name
            );
        }
        assert_eq!(declaration.inputs[0].load_type, LoadTypes::WarmWater.name());
        assert_eq!(declaration.inputs[0].unit, Units::KgPerSec.name());
        assert_eq!(declaration.inputs[1].load_type, LoadTypes::Temperature.name());
        assert_eq!(declaration.inputs[1].unit, Units::Celsius.name());
        for port in &declaration.outputs {
            assert_eq!(
                port.unit_value,
                Units::from_wire(&port.unit).map(Units::value).expect("a declared unit"),
                "{} names its unit's symbol",
                port.field_name
            );
            assert!(port.source_component_class.is_none(), "{} stands for no participant", port.field_name);
            assert!(port.component_types().is_empty(), "{} is flagged with no ComponentType", port.field_name);
        }
    }

    /// Only the five energy flows declare a port, each with the role, carrier and environment of its quantity; the
    /// two outputs flagged for postprocessing carry no `ComponentType` because their flags are of other enums.
    #[test]
    fn the_energy_flows_declare_the_port_of_their_quantity() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let assert_port = |name: &str, expected: EnergyPortDeclaration| {
            assert_eq!(output(&declaration, name).energy_port, Some(expected), "{name} declares its quantity's port");
        };
        assert_port(HEATING_BY_RESIDENTS, heat_released_into_the_heated_zone());
        assert_port(HEATING_BY_DEVICES, heat_released_into_the_heated_zone());
        assert_port(
            ELECTRICAL_POWER_CONSUMPTION,
            EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::Electricity),
        );
        assert_port(
            BODY_HEAT_TO_BUILDING_IN_WATT,
            EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::RoomHeat)
                .with_environment(EnvironmentNode::Residents),
        );
        assert_port(
            APPLIANCE_ELECTRICITY_NOT_RELEASED_INDOORS_IN_WATT,
            EnergyPortDeclaration::new(EnergyRole::Loss, EnergyBalanceCarrier::Electricity),
        );
        for name in OUTPUT_NAMES.into_iter().filter(|name| !PORTED_OUTPUTS.contains(name)) {
            assert!(output(&declaration, name).energy_port.is_none(), "{name} declares no port");
        }
    }

    /// A data source registers no default connection, feed, channel or published signal, and the by-class rule
    /// reads nothing from any participant, itself included.
    #[test]
    fn a_data_source_registers_no_default_wiring_or_channels() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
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
        assert!(declaration.feeds_from(&declaration, true).is_empty());
        let participant = Declaration { class_name: "ElectricityMeter".into(), ..declaration.clone() };
        assert!(declaration.feeds_from(&participant, false).is_empty(), "the empty registry is read by class");
    }

    /// The acquisition mode, the appliance flag, the number of households, predictive control, the profile name and
    /// the step length change what `build` reads or what the step writes into the simulation repository, not which
    /// ports exist. All three modes, written by member name or by value, declare the same ports.
    #[test]
    fn no_configuration_or_resolution_changes_the_ports() {
        let (config, parameters) = example();
        let baseline = declared(&config, &parameters);
        for mode in ["use_predefined_profile", "USE_UTSP", "USE_LOCAL_LPG", "use_utsp", "use_local_lpg"] {
            let changed = config_with(|value| value[DATA_ACQUISITION_MODE] = json!(mode));
            assert_eq!(declared(&changed, &parameters), baseline, "{mode} declares the same ports");
        }
        let other = config_with(|value| {
            value["predictive_control"] = json!(true);
            value["profile_with_washing_machine_and_dishwasher"] = json!(false);
            value["cars"] = json!(["Car1"]);
            let household = value["household"].clone();
            value["household"] = json!([household.clone(), household]);
            value["component_id"]["name"] = json!("AnotherOccupancy");
        });
        assert_eq!(declared(&other, &parameters), baseline, "another realized household declares the same ports");
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&config, &shorter), baseline, "a 60 s run declares the same ports");
    }

    /// The 24 h forecast of a predictive-control configuration goes into Python's simulation repository, not onto
    /// a port, so Python's `__init__` declares it just like any other occupancy.
    #[test]
    fn a_predictive_control_configuration_declares_the_same_ports() {
        let (config, parameters) = example();
        let predictive = config_with(|value| value["predictive_control"] = json!(true));
        assert_eq!(
            declared(&predictive, &parameters).outputs.len(),
            declared(&config, &parameters).outputs.len(),
            "the forecast is no ninth output"
        );
    }

    /// Every refusal that follows from the configuration alone keeps Python's exception class: an unknown or
    /// mistyped acquisition mode, a missing identity or field, a mistyped flag and an unshipped predefined profile.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters) = example();
        let mut refused: Vec<(Fields, &str)> = Vec::new();
        refused.push((config_with(|value| value[DATA_ACQUISITION_MODE] = json!("NO_SUCH_MODE")), "ValueError"));
        refused.push((config_with(|value| value[DATA_ACQUISITION_MODE] = json!(7)), "ValueError"));
        refused.push((
            config_with(|value| {
                value.as_object_mut().expect("an object").remove(DATA_ACQUISITION_MODE);
            }),
            "ValueError",
        ));
        refused.push((
            config_with(|value| {
                value.as_object_mut().expect("an object").remove(COMPONENT_ID);
            }),
            "ValueError",
        ));
        refused.push((config_with(|value| value[COMPONENT_ID] = json!("UTSPConnector")), "ValueError"));
        refused.push((config_with(|value| value[COMPONENT_ID][NAME] = json!(4)), "ValueError"));
        refused.push((
            config_with(|value| {
                value.as_object_mut().expect("an object").remove("household");
            }),
            "ValueError",
        ));
        refused.push((
            config_with(|value| value["profile_with_washing_machine_and_dishwasher"] = json!("yes")),
            "ValueError",
        ));
        for (config, class_name) in refused {
            let error = declare(&config, &parameters).expect_err("a refused configuration");
            assert_eq!(error.class_name, class_name, "{error}");
        }

        let unknown = config_with(|value| {
            value[DATA_ACQUISITION_MODE] = json!("use_predefined_profile");
            value["name_of_predefined_loadprofile"] = json!("No Such Household");
        });
        assert_eq!(declare(&unknown, &parameters).expect_err("an unshipped profile").class_name, "KeyError");
        let avg = config_with(|value| {
            value[DATA_ACQUISITION_MODE] = json!("use_predefined_profile");
            value["name_of_predefined_loadprofile"] = json!(utils::AVG_PROFILE);
        });
        assert_eq!(
            declare(&avg, &parameters).expect_err("a shipped profile without device heat gains").class_name,
            "KeyError"
        );
        let generator = config_with(|value| {
            value[DATA_ACQUISITION_MODE] = json!("use_local_lpg");
            value["name_of_predefined_loadprofile"] = json!("No Such Household");
        });
        assert!(declare(&generator, &parameters).is_ok(), "a generator mode reads no shipped profile by name");
    }

    /// An unknown acquisition mode names the spellings Python's decoder accepts, rather than a refusal of the
    /// declaration's own invention.
    #[test]
    fn an_unknown_mode_refusal_names_the_accepted_spellings() {
        let (_, parameters) = example();
        let config = config_with(|value| value[DATA_ACQUISITION_MODE] = json!("NO_SUCH_MODE"));
        let error = declare(&config, &parameters).expect_err("an unknown mode");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains(DATA_ACQUISITION_MODE), "{error}");
        assert!(error.message.contains(LpgDataAcquisitionMode::UsePredefinedProfile.value()), "{error}");
        assert!(error.message.contains(LpgDataAcquisitionMode::UseUtsp.name()), "{error}");
    }
}
