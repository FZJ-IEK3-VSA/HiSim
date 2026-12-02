//! `HeatDistribution.__init__`'s declaration (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead
//! 4fhq.72): what the constructor adds to a physics component from its realized configuration and the run's
//! simulation parameters alone.
//!
//! `Component.__init__` starts with empty port and default-connection lists and `PhysicsComponent` adds nothing.
//! `__init__` adds five inputs and seven outputs, then `PartLoadCommand` adds the requested-ratio input and the
//! actual-ratio output; no output carries a `ComponentType` or stands for a dynamic participant. The position of the
//! buffer is the only configuration value that changes a port or a connection: `PARALLEL` alone declares the two
//! `EnergyPort`s of the heat the circuit delivers and draws, and adds the `SimpleHotWaterStorage` default connections;
//! every position in `POSITIONS_PUMPING_THE_DESIGN_FLOW` makes the generator's flow input optional. The other three
//! `add_default_connections` calls happen in every configuration. The emitter, the sizes, cooling, the identity, the
//! display configuration and the step length decide no declared field. `HeatDistribution` is no `DynamicComponent` or
//! aggregator, so it declares no feeds, channels, published signals or carrier check.
//!
//! A declaration is given only after the constructor's refusals: `Component.__init__`'s unresolved-sized-field check,
//! the configuration reader (including its two enum decoders), the position's two flow checks and
//! `ConstantFlowPump.__post_init__`. Their refusals keep Python's exception classes, so a configuration
//! `__init__` refuses cannot declare a system.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{EnergyBalanceCarrier, EnergyRole, LoadTypes, Units};
use hisim_component::numbers::py_float_repr;
use hisim_component::{
    default_connections, refuse_unresolved_sized_fields, Declaration, DeclaredInput, DeclaredOutput,
    DefaultConnectionGroup, EnergyPortDeclaration, FeedRule, Fields, Refusal, SimulationParameters,
};

use crate::heat_distribution_system::{HeatDistributionConfig, HeatDistributionConstruction};
use crate::ports;

/// `HeatDistribution.get_classname`: the class's `__name__`.
const CLASS_NAME: &str = "HeatDistribution";
/// `HeatDistribution.get_full_classname`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str = "hisim.components.heat_distribution_system.HeatDistribution";
/// `ComponentKinds.of(HeatDistribution).__name__`: the class inherits `PhysicsComponent` and no other kind base.
const KIND: &str = "PhysicsComponent";
/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "HeatDistributionConfig";

/// `HeatDistributionConfig.heating_system`, a sizable enum field.
const HEATING_SYSTEM_FIELD: &str = "heating_system";
/// `HeatDistributionConfig.water_mass_flow_rate_in_kg_per_second`, a sizable float field.
const WATER_MASS_FLOW_FIELD: &str = "water_mass_flow_rate_in_kg_per_second";
/// `HeatDistributionConfig.absolute_conditioned_floor_area_in_m2`, a sizable float field.
const FLOOR_AREA_FIELD: &str = "absolute_conditioned_floor_area_in_m2";
/// `HeatDistributionConfig.cooling_enabled`, a sizable bool field.
const COOLING_ENABLED_FIELD: &str = "cooling_enabled";
/// `HeatDistributionConfig.position_hot_water_storage_in_system`, the position's enum field, named by the tests.
#[cfg(test)]
const POSITION_FIELD: &str = "position_hot_water_storage_in_system";
/// `HeatDistributionConfig.pumps_the_distribution_loop`, the wiring's statement of who pumps, named by the tests.
#[cfg(test)]
const PUMPS_FIELD: &str = "pumps_the_distribution_loop";
/// The four fields `HeatDistributionConfig` declares through `sized_field`, in its order. `Component.__init__`'s
/// `cfg.auto_fields` refuses one that is still `AUTO`, `None`, blank or absent; `__init__` calls `concrete` on each.
const FIELDS: [&str; 4] = [HEATING_SYSTEM_FIELD, WATER_MASS_FLOW_FIELD, FLOOR_AREA_FIELD, COOLING_ENABLED_FIELD];

/// The source classes and output field names of `__init__`'s `add_default_connections` calls, each spelled once.
mod source {
    /// `HeatDistributionController.get_classname()`.
    pub const HEAT_DISTRIBUTION_CONTROLLER: &str = "HeatDistributionController";
    /// `HeatDistributionController.State`, the same field name as the circuit's state input.
    pub const CONTROLLER_STATE: &str = crate::ports::STATE;
    /// `HeatDistributionController.RequestedPartLoadRatio`, the same field name as the circuit's ratio input.
    pub const CONTROLLER_REQUESTED_PART_LOAD_RATIO: &str = crate::ports::REQUESTED_PART_LOAD_RATIO;

    /// `Building.get_classname()`.
    pub const BUILDING: &str = "Building";
    /// `Building.TheoreticalThermalBuildingDemand`, the same field name as the circuit's demand input.
    pub const BUILDING_THEORETICAL_THERMAL_BUILDING_DEMAND: &str = crate::ports::THEORETICAL_THERMAL_BUILDING_DEMAND;
    /// `Building.TemperatureIndoorAirAtStartOfStepInCelsius`.
    pub const BUILDING_INDOOR_AIR_AT_START_OF_STEP: &str = "TemperatureIndoorAirAtStartOfStepInCelsius";

    /// `DistrictHeating.get_classname()`.
    pub const DISTRICT_HEATING: &str = "DistrictHeating";
    /// `DistrictHeating.WaterOutputShTemperature`.
    pub const DISTRICT_HEATING_TEMPERATURE_SH: &str = "WaterOutputShTemperature";
    /// `DistrictHeating.WaterOutputShMassFlowRate`.
    pub const DISTRICT_HEATING_MASS_FLOW_SH: &str = "WaterOutputShMassFlowRate";

    /// `SimpleHotWaterStorage.get_classname()`.
    pub const SIMPLE_HOT_WATER_STORAGE: &str = "SimpleHotWaterStorage";
    /// `SimpleHotWaterStorage.WaterTemperatureToHeatDistribution`.
    pub const STORAGE_TEMPERATURE_TO_DISTRIBUTION: &str = "WaterTemperatureToHeatDistribution";
    /// `SimpleHotWaterStorage.WaterMassFlowRateToHeatDistributionSystem`.
    pub const STORAGE_MASS_FLOW_TO_DISTRIBUTION: &str = "WaterMassFlowRateToHeatDistributionSystem";
}

/// `get_default_connections_from_heat_distribution_controller`: the valve state and the requested part-load ratio.
const CONTROLLER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::HEAT_DISTRIBUTION_CONTROLLER,
    connections: &[
        (source::CONTROLLER_STATE, ports::STATE),
        (source::CONTROLLER_REQUESTED_PART_LOAD_RATIO, ports::REQUESTED_PART_LOAD_RATIO),
    ],
};

/// `get_default_connections_from_building`: the building's demand and its room temperature at the start of the step.
const BUILDING_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::BUILDING,
    connections: &[
        (source::BUILDING_THEORETICAL_THERMAL_BUILDING_DEMAND, ports::THEORETICAL_THERMAL_BUILDING_DEMAND),
        (source::BUILDING_INDOOR_AIR_AT_START_OF_STEP, ports::RESIDENCE_TEMPERATURE_INDOOR_AIR),
    ],
};

/// `get_default_connections_from_district_heating`: the substation's supply temperature and its flow.
const DISTRICT_HEATING_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::DISTRICT_HEATING,
    connections: &[
        (source::DISTRICT_HEATING_TEMPERATURE_SH, ports::WATER_TEMPERATURE_INPUT),
        (source::DISTRICT_HEATING_MASS_FLOW_SH, ports::WATER_MASS_FLOW_INPUT),
    ],
};

/// `get_default_connections_from_simple_hot_water_storage`, only with the buffer parallel to the circuit.
const STORAGE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::SIMPLE_HOT_WATER_STORAGE,
    connections: &[
        (source::STORAGE_TEMPERATURE_TO_DISTRIBUTION, ports::WATER_TEMPERATURE_INPUT),
        (source::STORAGE_MASS_FLOW_TO_DISTRIBUTION, ports::WATER_MASS_FLOW_INPUT),
    ],
};

/// The four `add_default_connections` calls, in Python's order; the fourth happens only behind a parallel buffer.
fn default_connection_groups(parallel_storage: bool) -> Vec<DefaultConnectionGroup> {
    let mut groups = vec![CONTROLLER_GROUP, BUILDING_GROUP, DISTRICT_HEATING_GROUP];
    if parallel_storage {
        groups.push(STORAGE_GROUP);
    }
    groups
}

/// `__init__`'s five `add_input` calls and `PartLoadCommand`'s requested-ratio input, in creation order.
///
/// The circuit reads `WaterMassFlowInput` for its flow only where its heat generator pumps it; there the input is
/// mandatory. `PartLoadCommand` is constructed after the seven ordinary outputs, but adds the last input.
fn declared_inputs(pumps_its_design_flow: bool) -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(ports::STATE, LoadTypes::Any, Units::Any, true),
        DeclaredInput::new(ports::THEORETICAL_THERMAL_BUILDING_DEMAND, LoadTypes::Heating, Units::Watt, true),
        DeclaredInput::new(ports::WATER_TEMPERATURE_INPUT, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(ports::RESIDENCE_TEMPERATURE_INDOOR_AIR, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(ports::WATER_MASS_FLOW_INPUT, LoadTypes::WarmWater, Units::KgPerSec, !pumps_its_design_flow),
        DeclaredInput::new(ports::REQUESTED_PART_LOAD_RATIO, LoadTypes::Any, Units::Fraction, true),
    ]
}

/// `__init__`'s seven `add_output` calls and `PartLoadCommand`'s actual-ratio output, in creation order.
///
/// Only behind a buffer does the component declare the two directions of its signed delivered heat as energy ports:
/// the heat it produces for the building while heating and the cooling it consumes while its controller cools. The
/// signed `ThermalPowerDelivered` is the physics channel and carries no port. No output has a postprocessing flag or
/// stands for another class.
fn declared_outputs(declares_energy_ports: bool) -> Vec<DeclaredOutput> {
    let heat_delivered = DeclaredOutput::new(ports::HEAT_DELIVERED_IN_WATT, LoadTypes::Heating, Units::Watt);
    let heat_drawn_for_cooling =
        DeclaredOutput::new(ports::HEAT_DRAWN_FOR_COOLING_IN_WATT, LoadTypes::Cooling, Units::Watt);
    let (heat_delivered, heat_drawn_for_cooling) = if declares_energy_ports {
        (
            heat_delivered.with_energy_port(EnergyPortDeclaration::new(
                EnergyRole::Production,
                EnergyBalanceCarrier::SpaceHeatingHeat,
            )),
            heat_drawn_for_cooling
                .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::Cooling)),
        )
    } else {
        (heat_delivered, heat_drawn_for_cooling)
    };
    vec![
        DeclaredOutput::new(ports::WATER_TEMPERATURE_INLET, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::WATER_TEMPERATURE_OUTPUT, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::WATER_TEMPERATURE_DIFFERENCE, LoadTypes::Temperature, Units::Kelvin),
        DeclaredOutput::new(ports::THERMAL_POWER_DELIVERED, LoadTypes::Heating, Units::Watt),
        heat_delivered,
        heat_drawn_for_cooling,
        DeclaredOutput::new(ports::WATER_MASS_FLOW_HDS, LoadTypes::WarmWater, Units::KgPerSec),
        DeclaredOutput::new(ports::ACTUAL_PART_LOAD_RATIO, LoadTypes::Any, Units::Fraction),
    ]
}

/// `Component.get_component_name()` for the constructor's refusal messages.
///
/// A declared port's field name carries no instance name; the identity's optional building and unit parts only shape
/// Python's runtime key, so no declaration depends on them.
///
/// # Errors
/// A `ValueError` refusal if the configuration has no `component_id` object or no name under it.
fn component_name(config: &Fields) -> Result<String, Refusal> {
    let identity = config.fields("component_id")?;
    Ok(identity.str("name")?.to_owned())
}

/// `ConstantFlowPump.__post_init__`: the constant pump `__init__` builds where it pumps its own design flow needs a
/// finite flow above 0 kg/s. Python checks this after `refuse_a_design_flow_that_moves_no_water`; a non-finite flow
/// passes that check's `<= 0` but cannot be integrated by a pump.
///
/// # Errors
/// A `ValueError` refusal naming a non-finite design flow of a circuit that pumps its own water.
fn refuse_a_pump_that_cannot_run(construction: &HeatDistributionConstruction) -> Result<(), Refusal> {
    let Some(design_flow) = construction.pump_design_mass_flow_in_kg_per_second else {
        return Ok(());
    };
    if !design_flow.is_finite() || design_flow <= 0.0 {
        return Err(Refusal::value_error(format!(
            "A ConstantFlowPump needs a finite design flow above 0 kg/s, got {}: it runs that flow whatever the heat.",
            py_float_repr(design_flow)
        )));
    }
    Ok(())
}

/// `Component::declare` for `HeatDistributionTwin`: state exactly what Python's `__init__` declares.
///
/// The configuration is read with [`Fields`] and its enum readers; the constructor's own checks then run in
/// `__init__`'s order, so a configuration Python refuses is refused here too. The run's simulation parameters decide
/// no port, but a whole component declares from them just as it builds from them.
///
/// # Errors
/// A `ConfigSizingError` for an unresolved sizable field, and the `ValueError` of the configuration reader, the
/// constructor's own checks or `ConstantFlowPump` for a configuration Python refuses.
pub fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let name = component_name(config)?;
    refuse_unresolved_sized_fields(config, &name, CONFIG_CLASS_NAME, &FIELDS)?;
    let heat_distribution = HeatDistributionConfig::from_fields(config)?;
    let construction = HeatDistributionConstruction::from_config(&heat_distribution, parameters, &name)?;
    refuse_a_pump_that_cannot_run(&construction)?;
    Ok(Declaration {
        class_name: CLASS_NAME.to_owned(),
        full_class_name: FULL_CLASS_NAME.to_owned(),
        kind: KIND.to_owned(),
        inputs: declared_inputs(construction.pumps_its_design_flow),
        outputs: declared_outputs(construction.declares_energy_ports),
        default_connections: default_connections(default_connection_groups(construction.position.is_parallel())),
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
    use crate::heat_distribution_system::PositionHotWaterStorageInSystemSetup;
    use crate::HeatDistributionTwin;

    /// A real whole hand-over of a 900 s circuit behind a buffer.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The four positions of the buffer and whether the circuit pumps its own design flow at each.
    const POSITIONS: [(PositionHotWaterStorageInSystemSetup, bool); 4] = [
        (PositionHotWaterStorageInSystemSetup::Parallel, true),
        (PositionHotWaterStorageInSystemSetup::Series, false),
        (PositionHotWaterStorageInSystemSetup::NoStorageMassFlowFromHeatGenerator, false),
        (PositionHotWaterStorageInSystemSetup::NoStorageMassFlowFix, true),
    ];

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

    /// One configuration at a position, with the pumping flag Python's first flow check requires.
    fn configured(position: PositionHotWaterStorageInSystemSetup, pumps: bool) -> Fields {
        config_with(|config| {
            config[POSITION_FIELD] = json!(position.name());
            config[PUMPS_FIELD] = json!(pumps);
        })
    }

    /// The declaration of a readable configuration, or the panic of a test that expects one.
    fn declared(config: &Fields, parameters: &SimulationParameters) -> Declaration {
        HeatDistributionTwin::declare(config, parameters).expect("a declaration")
    }

    /// One declared input, by its Python field name.
    fn input<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredInput {
        declaration.inputs.iter().find(|port| port.field_name == name).expect("a declared input")
    }

    /// One declared output, by its Python field name.
    fn output<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredOutput {
        declaration.outputs.iter().find(|port| port.field_name == name).expect("a declared output")
    }

    /// Catches a port bound to the wrong position, a name the step does not set, a unit whose symbol belongs to
    /// another member, a load type no Python enum defines, or a declaration that invents a dynamic output.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_unit_symbols() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let parameters = handover.parameters().expect("a whole hand-over").clone();
        let declaration = declared(&handover.config, &parameters);
        let input_names: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
        let output_names: Vec<&str> = declaration.outputs.iter().map(|port| port.field_name.as_str()).collect();
        assert_eq!(input_names, handover.input_names.iter().map(String::as_str).collect::<Vec<_>>());
        assert_eq!(output_names, handover.output_names.iter().map(String::as_str).collect::<Vec<_>>());
        for port in &declaration.inputs {
            assert_eq!(Some(port.unit_value.as_str()), Units::from_wire(&port.unit).map(Units::value));
            assert!(LoadTypes::from_wire(&port.load_type).is_some(), "{} names no load type", port.field_name);
            assert!(!port.allow_unconnected_mandatory, "{} may stay unwired anyway", port.field_name);
        }
        for port in &declaration.outputs {
            assert_eq!(Some(port.unit_value.as_str()), Units::from_wire(&port.unit).map(Units::value));
            assert!(LoadTypes::from_wire(&port.load_type).is_some(), "{} names no load type", port.field_name);
            assert!(port.source_component_class.is_none(), "{} stands for no participant", port.field_name);
            assert!(port.component_types().is_empty(), "{} carries no postprocessing tag", port.field_name);
        }
    }

    /// Only the flow arriving from a heat generator is mandatory where the circuit does not pump; every other input
    /// is mandatory at every position. A missing branch on `pumps_its_design_flow` would leave that wire unwired.
    #[test]
    fn the_generator_flow_is_mandatory_only_where_the_circuit_does_not_pump() {
        let (_, parameters) = example();
        for (position, pumps) in POSITIONS {
            let declaration = declared(&configured(position, pumps), &parameters);
            assert_eq!(input(&declaration, ports::WATER_MASS_FLOW_INPUT).mandatory, !pumps, "{}", position.name());
            for port in &declaration.inputs {
                if port.field_name != ports::WATER_MASS_FLOW_INPUT {
                    assert!(port.mandatory, "{} at {}", port.field_name, position.name());
                }
            }
        }
    }

    /// Only a parallel circuit books its two directions of heat in the energy balance and reads the buffer's supply
    /// and returning flow by default; the signed physics channel never carries a port.
    #[test]
    fn only_a_parallel_circuit_declares_energy_ports_and_the_buffer_s_connections() {
        let (_, parameters) = example();
        for (position, pumps) in POSITIONS {
            let declaration = declared(&configured(position, pumps), &parameters);
            let heating = if position.is_parallel() {
                Some(EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::SpaceHeatingHeat))
            } else {
                None
            };
            let cooling = if position.is_parallel() {
                Some(EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::Cooling))
            } else {
                None
            };
            assert_eq!(output(&declaration, ports::HEAT_DELIVERED_IN_WATT).energy_port, heating, "{}", position.name());
            assert_eq!(
                output(&declaration, ports::HEAT_DRAWN_FOR_COOLING_IN_WATT).energy_port,
                cooling,
                "{}",
                position.name()
            );
            for port in &declaration.outputs {
                if port.field_name != ports::HEAT_DELIVERED_IN_WATT
                    && port.field_name != ports::HEAT_DRAWN_FOR_COOLING_IN_WATT
                {
                    assert!(port.energy_port.is_none(), "{} declares no port", port.field_name);
                }
            }
            assert_eq!(
                declaration.default_connections.contains_key(source::SIMPLE_HOT_WATER_STORAGE),
                position.is_parallel(),
                "{}",
                position.name()
            );
            assert_eq!(declaration.default_connections.len(), if position.is_parallel() { 4 } else { 3 });
        }
    }

    /// Every default connection fills one of the component's own inputs, and the controller's first two connections
    /// fill the valve state and the requested ratio, as `__init__` writes them in that order.
    #[test]
    fn every_default_connection_fills_a_declared_input() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        for (source_class, connections) in &declaration.default_connections {
            assert!(!connections.is_empty(), "{source_class} has connections");
            for connection in connections {
                assert!(
                    declaration.inputs.iter().any(|port| port.field_name == connection.target_input),
                    "{source_class} fills {}, which the component does not declare",
                    connection.target_input
                );
                assert!(!connection.source_output.is_empty(), "{source_class} names a source output");
            }
        }
        let controller = &declaration.default_connections[source::HEAT_DISTRIBUTION_CONTROLLER];
        assert_eq!(controller.len(), 2);
        assert_eq!(controller[0].target_input, ports::STATE);
        assert_eq!(controller[1].target_input, ports::REQUESTED_PART_LOAD_RATIO);
    }

    /// `HeatDistribution` is a physics component, not an aggregator: it registers no feed or channel, so a wiring
    /// planner has nothing to grow on it and the by-class rule reads nothing from any participant.
    #[test]
    fn a_physics_component_registers_no_feeds_or_channels() {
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

    /// The emitter, the sizes, cooling, the identity and the run's step length decide no declared field; only the
    /// position does. A declaration that read one of them into a port would drift between two runs of one device.
    #[test]
    fn no_configuration_value_but_the_position_changes_the_declaration() {
        let (config, parameters) = example();
        let baseline = declared(&config, &parameters);
        for emitter in ["RADIATOR", "FLOORHEATING", "LOW_TEMPERATURE_RADIATOR"] {
            let changed = config_with(|config| config[HEATING_SYSTEM_FIELD] = json!(emitter));
            assert_eq!(declared(&changed, &parameters), baseline, "{emitter}");
        }
        let changed = config_with(|config| {
            config[WATER_MASS_FLOW_FIELD] = json!(0.35);
            config[FLOOR_AREA_FIELD] = json!(240.0);
            config[COOLING_ENABLED_FIELD] = json!(true);
            config["component_id"]["name"] = json!("AnotherDistributionSystem");
            config["device_co2_footprint_in_kg"] = json!(120.0);
        });
        assert_eq!(declared(&changed, &parameters), baseline, "another size, cooling decision and identity");
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&config, &shorter), baseline, "a 60 s run declares the same ports");
    }

    /// Every check `HeatDistribution.__init__` makes before it adds a port refuses with Python's exception class: an
    /// unresolved sizable field, a bad enum member, a pumping flag the position contradicts, a pumping design flow
    /// that moves no water, a mistyped field and a missing identity. A generator's zero flow is allowed.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters) = example();
        let mut refused: Vec<(Fields, &str)> = Vec::new();
        for field in FIELDS {
            for value in [json!("AUTO"), Value::Null, json!("  ")] {
                refused.push((config_with(|config| config[field] = value), "ConfigSizingError"));
            }
            refused.push((
                config_with(|config| {
                    config.as_object_mut().expect("an object").remove(field);
                }),
                "ConfigSizingError",
            ));
        }
        refused.push((config_with(|config| config[POSITION_FIELD] = json!("CELLAR")), "ValueError"));
        refused.push((config_with(|config| config[HEATING_SYSTEM_FIELD] = json!("UNDERFLOOR")), "ValueError"));
        refused.push((config_with(|config| config[HEATING_SYSTEM_FIELD] = json!(5)), "ValueError"));
        refused.push((config_with(|config| config[PUMPS_FIELD] = json!(false)), "ValueError"));
        refused.push((config_with(|config| config[PUMPS_FIELD] = json!("yes")), "ValueError"));
        refused.push((config_with(|config| config[WATER_MASS_FLOW_FIELD] = json!(0.0)), "ValueError"));
        refused.push((
            config_with(|config| {
                config.as_object_mut().expect("an object").remove("component_id");
            }),
            "ValueError",
        ));
        for (config, class_name) in &refused {
            let error = HeatDistributionTwin::declare(config, &parameters).expect_err("a refused configuration");
            assert_eq!(error.class_name, *class_name, "{error}");
        }
        let generator_flow = config_with(|config| {
            config[POSITION_FIELD] = json!(PositionHotWaterStorageInSystemSetup::Series.name());
            config[PUMPS_FIELD] = json!(false);
            config[WATER_MASS_FLOW_FIELD] = json!(0.0);
        });
        assert!(
            HeatDistributionTwin::declare(&generator_flow, &parameters).is_ok(),
            "a generator pumps no design flow"
        );
    }
}
