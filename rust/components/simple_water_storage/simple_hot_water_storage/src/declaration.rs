//! `SimpleHotWaterStorage.__init__` and the part of `SimpleWaterStorage` it calls: what the component declares from
//! its realized configuration and the run's simulation parameters alone (`hisim_component::Declaration`).
//!
//! `Component.__init__` and the kind base `PhysicsComponent` add no port. The constructor declares two distribution
//! inputs, then the four generator inputs only when the vessel stands `PARALLEL_TO_HEAT_SOURCE`, then the controller
//! state and the three surrounding-temperature inputs that `SimpleWaterStorage.add_surrounding_temperature_inputs`
//! adds whatever the location. It declares twenty-three outputs: six water temperatures and three flows, the three
//! end-of-step-without-a-circuit temperatures and five energies from `__init__`, the three surroundings outputs of
//! `SimpleWaterStorage.add_surroundings_outputs`, and three thermal powers. Three outputs carry an `EnergyPort`; no
//! output carries a `ComponentType` among its postprocessing flags (they are `OutputAggregation` and
//! `OutputPostprocessingRules` flags) and none stands for another component.
//!
//! The five `add_default_connections` calls register two groups from `add_surrounding_temperature_inputs` (Building
//! and Weather) and three from `__init__` (HeatDistribution, MoreAdvancedHeatPumpHPLib and GenericBoiler). They are
//! registered whatever the position, so a series buffer still names generator outputs its inputs will never have.
//! The vessel is no `DynamicComponent` and declares no `CHANNELS` or resolution hook, so it has no default feeds,
//! channels, published signals or carrier check and reads participants by class.
//!
//! A declaration is given only after the constructor's checks: `Component.__init__`'s unresolved-sized-field check,
//! the configuration reader, `build()` and, with a heat exchanger, the mixed-node step's safety check and hydronics'
//! check of its constants. They keep Python's exception classes, so a configuration `__init__` refuses cannot declare
//! a system. The location, the volume, the loss coefficient, the model switch and the step length decide no port;
//! only the position decides whether the four generator inputs exist.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{EnergyBalanceCarrier, EnergyRole, LoadTypes, Units};
use hisim_component::{
    default_connections, refuse_unresolved_sized_fields, Declaration, DeclaredInput, DeclaredOutput,
    DefaultConnectionGroup, EnergyPortDeclaration, FeedRule, Fields, Refusal, SimulationParameters,
};

use crate::ports;
use crate::simple_water_storage::{constructor_checks, SimpleHotWaterStorageConfig, LOCATION_FIELD, VOLUME_FIELD};

/// `SimpleHotWaterStorage.get_classname()`: the class's `__name__`.
const CLASS_NAME: &str = "SimpleHotWaterStorage";
/// `SimpleHotWaterStorage.get_full_classname()` and `SimpleHotWaterStorageConfig.MAIN_CLASS`.
const FULL_CLASS_NAME: &str = "hisim.components.simple_water_storage.SimpleHotWaterStorage";
/// `ComponentKinds.of(SimpleHotWaterStorage).__name__`, from `SimpleWaterStorage(cp.PhysicsComponent)`.
const KIND: &str = "PhysicsComponent";
/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "SimpleHotWaterStorageConfig";
/// The two fields `SimpleHotWaterStorageConfig` declares with `sized_field`, in its field order.
const FIELDS: [&str; 2] = [VOLUME_FIELD, LOCATION_FIELD];

/// The source classes and output field names of the five `add_default_connections` calls, each spelled once.
mod source {
    /// `Building.get_classname()`.
    pub const BUILDING: &str = "Building";
    /// `Building.TemperatureIndoorAirAtStartOfStepInCelsius`.
    pub const BUILDING_INDOOR_AIR_AT_START_OF_STEP: &str = "TemperatureIndoorAirAtStartOfStepInCelsius";
    /// `Building.TemperatureUnheatedCellarInCelsius`.
    pub const BUILDING_UNHEATED_CELLAR: &str = "TemperatureUnheatedCellarInCelsius";

    /// `Weather.get_classname()`.
    pub const WEATHER: &str = "Weather";
    /// `Weather.TemperatureOutside`.
    pub const WEATHER_TEMPERATURE_OUTSIDE: &str = "TemperatureOutside";

    /// `HeatDistribution.get_classname()`.
    pub const HEAT_DISTRIBUTION: &str = "HeatDistribution";
    /// `HeatDistribution.WaterTemperatureOutput`.
    pub const HEAT_DISTRIBUTION_TEMPERATURE: &str = "WaterTemperatureOutput";
    /// `HeatDistribution.WaterMassFlowHDS`.
    pub const HEAT_DISTRIBUTION_MASS_FLOW: &str = "WaterMassFlowHDS";

    /// `MoreAdvancedHeatPumpHPLib.get_classname()`.
    pub const MORE_ADVANCED_HEAT_PUMP: &str = "MoreAdvancedHeatPumpHPLib";
    /// `MoreAdvancedHeatPumpHPLib.TemperatureOutputSH`.
    pub const HEAT_PUMP_TEMPERATURE_SH: &str = "TemperatureOutputSH";
    /// `MoreAdvancedHeatPumpHPLib.MassFlowOutputSH`.
    pub const HEAT_PUMP_MASS_FLOW_SH: &str = "MassFlowOutputSH";

    /// `GenericBoiler.get_classname()`.
    pub const GENERIC_BOILER: &str = "GenericBoiler";
    /// `GenericBoiler.WaterOutputTemperatureSh`.
    pub const BOILER_TEMPERATURE_SH: &str = "WaterOutputTemperatureSh";
    /// `GenericBoiler.WaterOutputMassFlowSh`.
    pub const BOILER_MASS_FLOW_SH: &str = "WaterOutputMassFlowSh";
}

/// `SimpleWaterStorage.add_surrounding_temperature_inputs`' first `add_default_connections` call.
const BUILDING_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::BUILDING,
    connections: &[
        (source::BUILDING_INDOOR_AIR_AT_START_OF_STEP, ports::INDOOR_AIR_TEMPERATURE_IN_CELSIUS),
        (source::BUILDING_UNHEATED_CELLAR, ports::UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS),
    ],
};
/// `SimpleWaterStorage.add_surrounding_temperature_inputs`' second `add_default_connections` call.
const WEATHER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::WEATHER,
    connections: &[(source::WEATHER_TEMPERATURE_OUTSIDE, ports::OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS)],
};
/// `get_default_connections_from_heat_distribution_system`.
const HEAT_DISTRIBUTION_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::HEAT_DISTRIBUTION,
    connections: &[
        (source::HEAT_DISTRIBUTION_TEMPERATURE, ports::WATER_TEMPERATURE_FROM_HEAT_DISTRIBUTION),
        (source::HEAT_DISTRIBUTION_MASS_FLOW, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_DISTRIBUTION_SYSTEM),
    ],
};
/// `get_default_connections_from_more_advanced_heat_pump`.
const MORE_ADVANCED_HEAT_PUMP_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::MORE_ADVANCED_HEAT_PUMP,
    connections: &[
        (source::HEAT_PUMP_TEMPERATURE_SH, ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR),
        (source::HEAT_PUMP_MASS_FLOW_SH, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR),
    ],
};
/// `get_default_connections_from_generic_boiler`.
const GENERIC_BOILER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::GENERIC_BOILER,
    connections: &[
        (source::BOILER_TEMPERATURE_SH, ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR),
        (source::BOILER_MASS_FLOW_SH, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR),
    ],
};

/// The five groups in the order the constructor registers them; every call assigns its own source class.
const DEFAULT_CONNECTION_GROUPS: [DefaultConnectionGroup; 5] =
    [BUILDING_GROUP, WEATHER_GROUP, HEAT_DISTRIBUTION_GROUP, MORE_ADVANCED_HEAT_PUMP_GROUP, GENERIC_BOILER_GROUP];

/// `SimpleHotWaterStorage.__init__`'s `add_input` calls, in Python's order: the four generator inputs exist only in
/// the parallel position, between the distribution pair and the controller state.
fn declared_inputs(parallel: bool) -> Vec<DeclaredInput> {
    let temperature =
        |name: &str, mandatory: bool| DeclaredInput::new(name, LoadTypes::Temperature, Units::Celsius, mandatory);
    let flow = |name: &str, mandatory: bool| DeclaredInput::new(name, LoadTypes::WarmWater, Units::KgPerSec, mandatory);
    let mut inputs = vec![
        temperature(ports::WATER_TEMPERATURE_FROM_HEAT_DISTRIBUTION, true),
        flow(ports::WATER_MASS_FLOW_RATE_FROM_HEAT_DISTRIBUTION_SYSTEM, true),
    ];
    if parallel {
        inputs.extend([
            temperature(ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR, true),
            flow(ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR, true),
            temperature(ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR, false),
            flow(ports::WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR, false),
        ]);
    }
    inputs.extend([
        DeclaredInput::new(ports::STATE, LoadTypes::Any, Units::Any, false),
        temperature(ports::INDOOR_AIR_TEMPERATURE_IN_CELSIUS, true),
        temperature(ports::UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS, true),
        temperature(ports::OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS, true),
    ]);
    inputs
}

/// `SimpleHotWaterStorage.__init__`'s twenty-three `add_output` calls, in Python's order.
///
/// The three end temperatures of `water_temperature_at_end_of_step_without_circuit_channels` are a tuple declared
/// between the start/end temperatures and the energies; `SimpleWaterStorage.add_surroundings_outputs` adds its three
/// outputs after the five energies. A `DISPLAY_IN_WEBTOOL` flag and `OutputAggregation.MEAN` are no `ComponentType`,
/// so no output carries one.
fn declared_outputs() -> Vec<DeclaredOutput> {
    let temperature = |name: &str| DeclaredOutput::new(name, LoadTypes::Temperature, Units::Celsius);
    let flow = |name: &str| DeclaredOutput::new(name, LoadTypes::WarmWater, Units::KgPerSec);
    let energy = |name: &str| DeclaredOutput::new(name, LoadTypes::Heating, Units::WattHour);
    let power = |name: &str| DeclaredOutput::new(name, LoadTypes::Heating, Units::Watt);
    let space_heat = EnergyBalanceCarrier::SpaceHeatingHeat;
    vec![
        temperature(ports::WATER_TEMPERATURE_TO_HEAT_DISTRIBUTION),
        temperature(ports::WATER_TEMPERATURE_TO_HEAT_GENERATOR),
        temperature(ports::WATER_TEMPERATURE_TO_SECONDARY_HEAT_GENERATOR),
        flow(ports::WATER_MASS_FLOW_RATE_TO_HEAT_GENERATOR),
        flow(ports::WATER_MASS_FLOW_RATE_TO_SECONDARY_HEAT_GENERATOR),
        flow(ports::WATER_MASS_FLOW_RATE_TO_HEAT_DISTRIBUTION_SYSTEM),
        temperature(ports::WATER_MEAN_TEMPERATURE_IN_STORAGE),
        temperature(ports::WATER_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS),
        temperature(ports::WATER_TEMPERATURE_AT_END_OF_STEP_IN_CELSIUS),
        temperature(ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_GENERATOR_IN_CELSIUS),
        temperature(ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_SECONDARY_HEAT_GENERATOR_IN_CELSIUS),
        temperature(ports::WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_IN_CELSIUS),
        energy(ports::THERMAL_ENERGY_IN_STORAGE),
        energy(ports::THERMAL_ENERGY_FROM_HEAT_GENERATOR).displayed_in_webtool(),
        energy(ports::THERMAL_ENERGY_FROM_SECONDARY_HEAT_GENERATOR).displayed_in_webtool(),
        energy(ports::THERMAL_ENERGY_FROM_HEAT_DISTRIBUTION).displayed_in_webtool(),
        energy(ports::THERMAL_ENERGY_INCREASE_IN_STORAGE)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::StoredChange, space_heat)),
        temperature(ports::SURROUNDING_TEMPERATURE_IN_CELSIUS),
        power(ports::HEAT_TO_HEATED_ZONE_IN_WATT)
            .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat)),
        power(ports::HEAT_LOSS_IN_WATT).with_energy_port(EnergyPortDeclaration::new(EnergyRole::Loss, space_heat)),
        power(ports::THERMAL_POWER_CONSUMPTION_HEAT_DISTRIBUTION),
        power(ports::THERMAL_POWER_FROM_HEAT_GENERATOR),
        power(ports::THERMAL_POWER_FROM_SECONDARY_HEAT_GENERATOR),
    ]
}

/// `Component.get_component_name()`: the identity's name, which only Python's refusal messages need.
///
/// A declared port's field name carries no instance name, so the identity's optional building and unit parts do not
/// contribute anything to the declaration itself.
///
/// # Errors
/// A `ValueError` refusal if the configuration has no `component_id` object or no name under it.
fn component_name(config: &Fields) -> Result<String, Refusal> {
    let identity = config.fields("component_id")?;
    Ok(identity.str("name")?.to_owned())
}

/// `Component::declare`: reproduce the refusals of Python's `__init__`, then state what it declares.
///
/// The position of the vessel in the system decides the four generator inputs; no other configuration field, and no
/// simulation parameter, decides a port. The run's parameters are still read, as the constructor reads them, for the
/// checks that come before the ports.
///
/// # Errors
/// A `ConfigSizingError` for an unresolved sized field, a `ValueError` for a missing or mistyped field, an unknown
/// enum spelling, or a step the mixing factors cannot take, a `MixedNodeStepTooLongError` for coarse steps with a
/// heat exchanger, and hydronics' refusals of the node's constants.
pub(crate) fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let name = component_name(config)?;
    refuse_unresolved_sized_fields(config, &name, CONFIG_CLASS_NAME, &FIELDS)?;
    let storage = SimpleHotWaterStorageConfig::from_fields(config)?;
    constructor_checks(&storage, parameters, &name)?;
    let parallel = storage.position_hot_water_storage_in_system.is_parallel();
    Ok(Declaration {
        class_name: CLASS_NAME.to_owned(),
        full_class_name: FULL_CLASS_NAME.to_owned(),
        kind: KIND.to_owned(),
        inputs: declared_inputs(parallel),
        outputs: declared_outputs(),
        default_connections: default_connections(DEFAULT_CONNECTION_GROUPS.iter().copied()),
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
    use hisim_component::loadtypes::InstallationLocation;
    use hisim_component::{Component, Handover, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::simple_water_storage::PositionHotWaterStorageInSystemSetup;
    use crate::HotWaterStorageTwin;

    /// A recorded whole hand-over of a parallel buffer at 900 s: its configuration, parameters and port lists.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The example's JSON, whose config and simulation parameters a test may change.
    fn example_json() -> Value {
        serde_json::from_str(EXAMPLE).expect("a hand-over")
    }

    /// Call `HotWaterStorageTwin::declare` with two JSON objects of the example's shape.
    fn declare_with(config: &Value, parameters: &Value) -> Result<Declaration, Refusal> {
        let config: Fields = serde_json::from_value(config.clone()).expect("a configuration");
        let parameters: SimulationParameters = serde_json::from_value(parameters.clone()).expect("parameters");
        HotWaterStorageTwin::declare(&config, &parameters)
    }

    /// The declaration of the example's untouched configuration and parameters.
    fn example_declaration() -> Declaration {
        let example = example_json();
        declare_with(&example["config"], &example["simulation_parameters"]).expect("declares")
    }

    /// The example's configuration with some of its realized values changed.
    fn config_with(edits: impl FnOnce(&mut Value)) -> Value {
        let mut config = example_json()["config"].clone();
        edits(&mut config);
        config
    }

    /// One declared input, by its Python field name.
    fn input<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredInput {
        declaration.inputs.iter().find(|input| input.field_name == name).expect("a declared input")
    }

    /// One declared output, by its Python field name.
    fn output<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredOutput {
        declaration.outputs.iter().find(|output| output.field_name == name).expect("a declared output")
    }

    /// The symbol the shared `Units` enum gives a declared unit's member name.
    fn symbol_of(member_name: &str) -> Option<&'static str> {
        Units::from_wire(member_name).map(Units::value)
    }

    /// Catches a port whose name or order drifts from the Python-written hand-over, a unit symbol that no longer
    /// belongs to its member, or a quantity declared with the wrong load type. A missing or renamed port would leave
    /// the Rust loop with a wire it cannot place.
    #[test]
    fn the_declared_ports_are_the_handover_s_ports_with_their_quantities() {
        let example = example_json();
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let declaration = declare_with(&example["config"], &example["simulation_parameters"]).expect("declares");
        let input_names: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
        let output_names: Vec<&str> = declaration.outputs.iter().map(|port| port.field_name.as_str()).collect();
        let handover_inputs: Vec<&str> = handover.input_names.iter().map(String::as_str).collect();
        let handover_outputs: Vec<&str> = handover.output_names.iter().map(String::as_str).collect();
        assert_eq!(input_names, handover_inputs);
        assert_eq!(output_names, handover_outputs);
        for port in &declaration.inputs {
            assert_eq!(Some(port.unit_value.as_str()), symbol_of(&port.unit), "{}", port.field_name);
            assert!(!port.allow_unconnected_mandatory, "{}", port.field_name);
        }
        for port in &declaration.outputs {
            assert_eq!(Some(port.unit_value.as_str()), symbol_of(&port.unit), "{}", port.field_name);
            let quantity = (port.load_type.as_str(), port.unit.as_str());
            assert!(
                [
                    (LoadTypes::Temperature.name(), Units::Celsius.name()),
                    (LoadTypes::WarmWater.name(), Units::KgPerSec.name()),
                    (LoadTypes::Heating.name(), Units::WattHour.name()),
                    (LoadTypes::Heating.name(), Units::Watt.name()),
                    (LoadTypes::Any.name(), Units::Any.name()),
                ]
                .contains(&quantity),
                "{} declares {} in {}",
                port.field_name,
                port.load_type,
                port.unit
            );
        }
        assert_eq!(input(&declaration, ports::STATE).load_type, LoadTypes::Any.name());
        assert_eq!(input(&declaration, ports::STATE).unit, Units::Any.name());
        assert_eq!(output(&declaration, ports::THERMAL_POWER_FROM_HEAT_GENERATOR).unit, Units::Watt.name());
    }

    /// Catches generator inputs declared for a series buffer, or missing from a parallel one: Python creates the four
    /// only under `PARALLEL_TO_HEAT_SOURCE`. The primary coil's two are mandatory, the secondary coil's two are not,
    /// and no other part of the declaration follows the position.
    #[test]
    fn only_a_parallel_buffer_declares_the_four_generator_inputs() {
        let example = example_json();
        let parameters = example["simulation_parameters"].clone();
        let generator_inputs = [
            ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR,
            ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR,
            ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR,
            ports::WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR,
        ];
        let mut declarations = Vec::new();
        for position in PositionHotWaterStorageInSystemSetup::MEMBERS {
            let config = config_with(|config| {
                config["position_hot_water_storage_in_system"] = json!(position.name());
            });
            let declaration = declare_with(&config, &parameters).expect("declares");
            let names: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
            let parallel = position.is_parallel();
            for name in generator_inputs {
                assert_eq!(names.contains(&name), parallel, "{name} with {}", position.name());
            }
            assert_eq!(declaration.inputs.len(), if parallel { 10 } else { 6 });
            if parallel {
                assert!(input(&declaration, ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR).mandatory);
                assert!(input(&declaration, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR).mandatory);
                assert!(!input(&declaration, ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR).mandatory);
                assert!(!input(&declaration, ports::WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR).mandatory);
            }
            assert!(input(&declaration, ports::WATER_TEMPERATURE_FROM_HEAT_DISTRIBUTION).mandatory);
            assert!(input(&declaration, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_DISTRIBUTION_SYSTEM).mandatory);
            assert!(!input(&declaration, ports::STATE).mandatory);
            for name in [
                ports::INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
                ports::UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS,
                ports::OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS,
            ] {
                assert!(input(&declaration, name).mandatory, "{name}");
            }
            declarations.push(declaration);
        }
        let [parallel, series] = declarations.try_into().expect("two positions");
        assert_eq!(parallel.outputs, series.outputs);
        assert_eq!(parallel.default_connections, series.default_connections);
        assert_eq!(parallel.default_feeds, series.default_feeds);
        assert_eq!(parallel.feed_rule, series.feed_rule);
    }

    /// Catches an output that loses the energy port of the quantity it publishes, or one that gains a port, a
    /// component type or another class's identity that Python never declares.
    #[test]
    fn only_the_three_energy_quantities_declare_a_port() {
        let expected = [
            (
                ports::THERMAL_ENERGY_INCREASE_IN_STORAGE,
                EnergyPortDeclaration::new(EnergyRole::StoredChange, EnergyBalanceCarrier::SpaceHeatingHeat),
            ),
            (
                ports::HEAT_TO_HEATED_ZONE_IN_WATT,
                EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat),
            ),
            (
                ports::HEAT_LOSS_IN_WATT,
                EnergyPortDeclaration::new(EnergyRole::Loss, EnergyBalanceCarrier::SpaceHeatingHeat),
            ),
        ];
        let declaration = example_declaration();
        for port in &declaration.outputs {
            let name = port.field_name.as_str();
            let want = expected.iter().find(|(port_name, _)| *port_name == name).map(|(_, port)| port);
            assert_eq!(port.energy_port.as_ref(), want, "{name}");
            assert!(port.component_types().is_empty(), "{name}");
            assert!(port.source_component_class.is_none(), "{name}");
        }
        assert_eq!(declaration.outputs.iter().filter(|port| port.energy_port.is_some()).count(), expected.len());
    }

    /// Catches a default connection whose target is no declared input, a group that stops supplying a whole circuit
    /// in Python's order, or a generator group lost for a series buffer: every `add_default_connections` call is
    /// unconditional in the Python constructor.
    #[test]
    fn every_default_connection_fills_a_declared_input_in_its_group_s_order() {
        let example = example_json();
        let parameters = example["simulation_parameters"].clone();
        for position in PositionHotWaterStorageInSystemSetup::MEMBERS {
            let config = config_with(|config| {
                config["position_hot_water_storage_in_system"] = json!(position.name());
            });
            let declaration = declare_with(&config, &parameters).expect("declares");
            let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
            let output_names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
            assert_eq!(declaration.default_connections.len(), DEFAULT_CONNECTION_GROUPS.len());
            let coil = [ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR];
            for group in DEFAULT_CONNECTION_GROUPS {
                let connections = declaration.default_connections.get(group.source_class).expect("a connection group");
                assert_eq!(connections.len(), group.connections.len(), "{}", group.source_class);
                let mut read_outputs = Vec::new();
                for connection in connections {
                    let source = connection.source_output.as_str();
                    let target = connection.target_input.as_str();
                    assert!(!output_names.contains(&source), "{} reads one of its own outputs", group.source_class);
                    assert!(!read_outputs.contains(&source), "{} reads {source} twice", group.source_class);
                    read_outputs.push(source);
                    assert!(
                        input_names.contains(&target) || (!position.is_parallel() && coil.contains(&target)),
                        "{} fills a declared input",
                        group.source_class
                    );
                }
            }
            for class_name in [source::MORE_ADVANCED_HEAT_PUMP, source::GENERIC_BOILER] {
                let targets: Vec<&str> = declaration.default_connections[class_name]
                    .iter()
                    .map(|connection| connection.target_input.as_str())
                    .collect();
                assert_eq!(targets.as_slice(), coil, "{class_name}");
            }
            let distribution: Vec<&str> = declaration.default_connections[source::HEAT_DISTRIBUTION]
                .iter()
                .map(|connection| connection.target_input.as_str())
                .collect();
            assert_eq!(
                distribution,
                [
                    ports::WATER_TEMPERATURE_FROM_HEAT_DISTRIBUTION,
                    ports::WATER_MASS_FLOW_RATE_FROM_HEAT_DISTRIBUTION_SYSTEM
                ]
            );
        }
    }

    /// Catches the vessel being described as a dynamic component or an aggregator: it declares neither feeds nor
    /// channels nor signals, and reads participants by class with no carrier check.
    #[test]
    fn a_physics_component_declares_no_dynamic_parts() {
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
        assert!(declaration.feeds_from(&declaration, true).is_empty());
    }

    /// Catches a declaration that wrongly follows the location, the volume, the loss coefficient, the model switch
    /// or the run's resolution: Python's constructor declares the same ports from any of them, with either wire
    /// spelling of every location.
    #[test]
    fn only_the_position_changes_a_declaration() {
        let example = example_json();
        let parameters = example["simulation_parameters"].clone();
        let baseline = declare_with(&example["config"], &parameters).expect("declares");
        for location in InstallationLocation::MEMBERS {
            for spelling in [location.name(), location.value()] {
                let config = config_with(|config| config[LOCATION_FIELD] = json!(spelling));
                assert_eq!(declare_with(&config, &parameters).expect("declares"), baseline, "{spelling}");
            }
        }
        let other = config_with(|config| {
            config[VOLUME_FIELD] = json!(1500.0);
            config["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"] = json!(1.5);
            config["heat_exchanger_is_present"] = json!(false);
        });
        assert_eq!(declare_with(&other, &parameters).expect("declares"), baseline, "another vessel");
        for seconds in [900, 60] {
            let mut shorter = parameters.clone();
            shorter["seconds_per_timestep"] = json!(seconds);
            assert_eq!(declare_with(&example["config"], &shorter).expect("declares"), baseline, "{seconds} s");
        }
    }

    /// Catches a configuration whose refusal loses Python's exception class. An unresolved sizable field is refused
    /// by `Component.__init__`, the unknown enum spelling and a mistyped field by the reader, and the rest by the
    /// constructor's own build and node checks.
    #[test]
    fn a_configuration_python_refuses_keeps_its_exception_class() {
        let example = example_json();
        let parameters = example["simulation_parameters"].clone();
        let mut cases: Vec<(&str, Value, Value, &str)> = Vec::new();
        let case = |label: &'static str, config: Value, parameters: Value, class_name: &'static str| {
            (label, config, parameters, class_name)
        };
        for field in FIELDS {
            for value in [json!("AUTO"), Value::Null, json!("  ")] {
                let config = config_with(|config| config[field] = value);
                cases.push(case("an unresolved sized field", config, parameters.clone(), "ConfigSizingError"));
            }
            let missing = config_with(|config| {
                config.as_object_mut().expect("a config object").remove(field);
            });
            cases.push(case("a missing sized field", missing, parameters.clone(), "ConfigSizingError"));
        }
        cases.push(case(
            "an unknown location",
            config_with(|config| config[LOCATION_FIELD] = json!("cellar")),
            parameters.clone(),
            "ValueError",
        ));
        cases.push(case(
            "an unknown position",
            config_with(|config| config["position_hot_water_storage_in_system"] = json!("SIDEWAYS")),
            parameters.clone(),
            "ValueError",
        ));
        cases.push(case(
            "a mistyped coefficient",
            config_with(|config| config["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"] = json!("two")),
            parameters.clone(),
            "ValueError",
        ));
        cases.push(case(
            "a negative loss coefficient",
            config_with(|config| config["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"] = json!(-2.0)),
            parameters.clone(),
            "NegativeHeatLossCoefficientError",
        ));
        cases.push(case(
            "a vessel without water",
            config_with(|config| config[VOLUME_FIELD] = json!(0.0)),
            parameters.clone(),
            "NonPositiveHeatCapacityError",
        ));
        cases.push(case(
            "a missing field",
            config_with(|config| {
                config.as_object_mut().expect("a config object").remove("heat_exchanger_is_present");
            }),
            parameters.clone(),
            "ValueError",
        ));

        let mut long_mixed_node = parameters.clone();
        long_mixed_node["part_load_above_seconds"] = json!(900.0);
        cases.push(case(
            "a coarse mixed node",
            example["config"].clone(),
            long_mixed_node,
            "MixedNodeStepTooLongError",
        ));
        let mut negative_step = parameters.clone();
        negative_step["seconds_per_timestep"] = json!(-60);
        cases.push(case(
            "a negative step",
            config_with(|config| config["heat_exchanger_is_present"] = json!(false)),
            negative_step,
            "ValueError",
        ));

        for (label, config, parameters, class_name) in cases {
            let error = declare_with(&config, &parameters).expect_err(label);
            assert_eq!(error.class_name, class_name, "{label}: {error}");
        }
    }
}
