//! `MoreAdvancedHeatPumpHPLib.__init__`'s declaration: what the constructor adds to a physics component from its
//! realized configuration and the run's simulation parameters alone (`hisim_component::Declaration`).
//!
//! `Component.__init__` starts with empty port and default-connection lists and `PhysicsComponent` adds nothing.
//! `PartLoadCommand` adds the requested-ratio input and actual-ratio output after the space-heating switch; the rest of
//! `__init__` adds the other inputs, the outputs and five groups of `add_default_connections`, in Python's order. The
//! hot-water flag decides four inputs, eleven outputs and two connection groups; the storage position decides the
//! buffer's connections and, with passive cooling, the set-temperature input; hplib's parameter row decides the four
//! source-circuit outputs. The step length decides no port. Eight outputs carry an `EnergyPort`; no output stands for
//! another class and only `InandOutputType`/`OutputPostprocessingRules` flags occur, so no output carries a
//! `ComponentType`. The heat pump is no `DynamicComponent` or aggregator, so it declares no feeds, channels, signals
//! or carrier check.
//!
//! A declaration is given only after the constructor's refusals: `Component.__init__`'s unresolved-sized-field check,
//! the configuration reader and the machine's own checks of its power, flow, timers, hplib row, SCOP calibration, rod
//! and primary fluid. Their refusals keep Python's exception classes, so a configuration `__init__` refuses cannot
//! declare a system.

use std::collections::BTreeMap;

use hisim_component::loadtypes::{EnergyBalanceCarrier, EnergyRole, InandOutputType, LoadTypes, Units};
use hisim_component::{
    default_connections, refuse_unresolved_sized_fields, Declaration, DeclaredInput, DeclaredOutput,
    DefaultConnectionGroup, EnergyPortDeclaration, FeedRule, Fields, PostprocessingFlag, Refusal, SimulationParameters,
};

use crate::heat_pump::{construct, Config, GROUPS_WITH_PRIMARY_CIRCUIT};
use crate::ports;

/// `MoreAdvancedHeatPumpHPLib.get_classname()`: the class's `__name__`.
const CLASS_NAME: &str = "MoreAdvancedHeatPumpHPLib";
/// `MoreAdvancedHeatPumpHPLib.get_full_classname()`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str = "hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib";
/// `ComponentKinds.of(MoreAdvancedHeatPumpHPLib).__name__`.
const KIND: &str = "PhysicsComponent";
/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "MoreAdvancedHeatPumpHPLibConfig";
/// The three fields `MoreAdvancedHeatPumpHPLibConfig` declares with `sized_field`.
const SIZED_FIELDS: [&str; 3] = [
    "heating_reference_temperature_in_celsius",
    "set_thermal_output_power_in_watt",
    "heating_rod_rated_electrical_power_in_watt",
];

/// The source classes and output names of `__init__`'s `add_default_connections` calls, each spelled once.
mod source {
    /// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname()`.
    pub const SPACE_HEATING_CONTROLLER: &str = "MoreAdvancedHeatPumpHPLibControllerSpaceHeating";
    /// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH`.
    pub const STATE_SH: &str = "State_SH";
    /// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh`.
    pub const REQUESTED_PART_LOAD_RATIO_SH: &str = crate::ports::REQUESTED_PART_LOAD_RATIO_SH;

    /// `weather.Weather.get_classname()`.
    pub const WEATHER: &str = "Weather";
    /// `weather.Weather.DailyAverageOutsideTemperatures`.
    pub const DAILY_AVERAGE_OUTSIDE_TEMPERATURES: &str = "DailyAverageOutsideTemperatures";

    /// `simple_water_storage.SimpleHotWaterStorage.get_classname()`.
    pub const SPACE_HEATING_STORAGE: &str = "SimpleHotWaterStorage";
    /// `SimpleHotWaterStorage.WaterTemperatureToHeatGenerator`.
    pub const WATER_TEMPERATURE_TO_HEAT_GENERATOR: &str = "WaterTemperatureToHeatGenerator";
    /// `SimpleHotWaterStorage.WaterMassFlowRateToHeatGenerator` (also `SimpleDHWStorage`'s output).
    pub const WATER_MASS_FLOW_RATE_TO_HEAT_GENERATOR: &str = "WaterMassFlowRateToHeatGenerator";
    /// `SimpleHotWaterStorage.WaterTemperatureAtStartOfStepInCelsius`.
    pub const WATER_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS: &str = "WaterTemperatureAtStartOfStepInCelsius";

    /// `MoreAdvancedHeatPumpHPLibControllerDHW.get_classname()`.
    pub const DHW_CONTROLLER: &str = "MoreAdvancedHeatPumpHPLibControllerDHW";
    /// `MoreAdvancedHeatPumpHPLibControllerDHW.State_dhw`.
    pub const STATE_DHW: &str = "StateDHW";
    /// `MoreAdvancedHeatPumpHPLibControllerDHW.SupplyTemperatureSetForDHWInCelsius`.
    pub const SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS: &str = crate::ports::SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS;

    /// `simple_water_storage.SimpleDHWStorage.get_classname()`.
    pub const DHW_STORAGE: &str = "SimpleDHWStorage";
    /// `SimpleDHWStorage.StepMeanWaterTemperatureToHeatGeneratorInCelsius`.
    pub const STEP_MEAN_WATER_TEMPERATURE_TO_HEAT_GENERATOR_IN_CELSIUS: &str =
        "StepMeanWaterTemperatureToHeatGeneratorInCelsius";
}

/// `get_default_connections_from_heat_pump_controller_space_heating`.
const SPACE_HEATING_CONTROLLER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::SPACE_HEATING_CONTROLLER,
    connections: &[
        (source::STATE_SH, ports::ON_OFF_SWITCH_SH),
        (source::REQUESTED_PART_LOAD_RATIO_SH, ports::REQUESTED_PART_LOAD_RATIO_SH),
    ],
};
/// `get_default_connections_from_weather`.
const WEATHER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::WEATHER,
    connections: &[(source::DAILY_AVERAGE_OUTSIDE_TEMPERATURES, ports::TEMPERATURE_AMBIENT)],
};
/// `get_default_connections_from_simple_hot_water_storage`, only with the buffer parallel to the machine.
const SPACE_HEATING_STORAGE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::SPACE_HEATING_STORAGE,
    connections: &[
        (source::WATER_TEMPERATURE_TO_HEAT_GENERATOR, ports::TEMPERATURE_INPUT_SECONDARY_SH),
        (source::WATER_MASS_FLOW_RATE_TO_HEAT_GENERATOR, ports::RETURNING_MASS_FLOW_SH),
        (
            source::WATER_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS,
            ports::SPACE_HEATING_STORAGE_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS,
        ),
    ],
};
/// `get_default_connections_from_heat_pump_controller_dhw`, only with hot-water preparation.
const DHW_CONTROLLER_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::DHW_CONTROLLER,
    connections: &[
        (source::STATE_DHW, ports::ON_OFF_SWITCH_DHW),
        (source::SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS, ports::SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS),
    ],
};
/// `get_default_connections_from_simple_dhw_storage`, only with hot-water preparation.
const DHW_STORAGE_GROUP: DefaultConnectionGroup = DefaultConnectionGroup {
    source_class: source::DHW_STORAGE,
    connections: &[
        (source::STEP_MEAN_WATER_TEMPERATURE_TO_HEAT_GENERATOR_IN_CELSIUS, ports::TEMPERATURE_INPUT_SECONDARY_DHW),
        (source::WATER_MASS_FLOW_RATE_TO_HEAT_GENERATOR, ports::RETURNING_MASS_FLOW_DHW),
    ],
};

/// The default-connection groups the configuration makes `add_default_connections` register.
fn default_connection_groups(config: &Config) -> Vec<DefaultConnectionGroup> {
    let mut groups = vec![SPACE_HEATING_CONTROLLER_GROUP, WEATHER_GROUP];
    if config.position_hot_water_storage_in_system.is_parallel() {
        groups.push(SPACE_HEATING_STORAGE_GROUP);
    }
    if config.with_domestic_hot_water_preparation {
        groups.extend([DHW_CONTROLLER_GROUP, DHW_STORAGE_GROUP]);
    }
    groups
}

/// `Component.__init__`, `PhysicsComponent`, `PartLoadCommand` and `__init__`'s inputs, in creation order.
fn declared_inputs(config: &Config) -> Vec<DeclaredInput> {
    let mut inputs = vec![
        DeclaredInput::new(ports::ON_OFF_SWITCH_SH, LoadTypes::Any, Units::Any, false),
        DeclaredInput::new(ports::REQUESTED_PART_LOAD_RATIO_SH, LoadTypes::Any, Units::Fraction, false),
        DeclaredInput::new(
            ports::SPACE_HEATING_STORAGE_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS,
            LoadTypes::Temperature,
            Units::Celsius,
            false,
        ),
        DeclaredInput::new(ports::TEMPERATURE_INPUT_PRIMARY, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(ports::TEMPERATURE_INPUT_SECONDARY_SH, LoadTypes::Temperature, Units::Celsius, false),
        DeclaredInput::new(ports::RETURNING_MASS_FLOW_SH, LoadTypes::WarmWater, Units::KgPerSec, false),
        DeclaredInput::new(ports::TEMPERATURE_AMBIENT, LoadTypes::Temperature, Units::Celsius, true),
    ];
    if config.with_domestic_hot_water_preparation {
        inputs.extend([
            DeclaredInput::new(ports::ON_OFF_SWITCH_DHW, LoadTypes::Any, Units::Any, true),
            DeclaredInput::new(ports::TEMPERATURE_INPUT_SECONDARY_DHW, LoadTypes::Temperature, Units::Celsius, true),
            DeclaredInput::new(ports::RETURNING_MASS_FLOW_DHW, LoadTypes::WarmWater, Units::KgPerSec, false),
            DeclaredInput::new(
                ports::SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS,
                LoadTypes::Temperature,
                Units::Celsius,
                true,
            ),
        ]);
    }
    if config.position_hot_water_storage_in_system.requires_fixed_flow() || config.passive_cooling_with_brine {
        inputs.push(DeclaredInput::new(
            ports::SET_HEATING_TEMPERATURE_SH,
            LoadTypes::Temperature,
            Units::Celsius,
            true,
        ));
    }
    inputs
}

/// `EnergyPort(CONSUMPTION, ELECTRICITY)` on a compressor, pump, cooling or rod electricity output, in W.
fn electricity_consumption(name: &str) -> DeclaredOutput {
    DeclaredOutput::new(name, LoadTypes::Electricity, Units::Watt)
        .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::Electricity))
}

/// `EnergyPort(CONSUMPTION, AMBIENT_HEAT)` on the heat the machine takes from its source, in W.
fn ambient_heat_consumption(name: &str) -> DeclaredOutput {
    DeclaredOutput::new(name, LoadTypes::Heating, Units::Watt)
        .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::AmbientHeat))
}

/// `EnergyPort(PRODUCTION, AMBIENT_HEAT)` on the heat the machine rejects to its source while cooling, in W.
fn ambient_heat_production(name: &str) -> DeclaredOutput {
    DeclaredOutput::new(name, LoadTypes::Heating, Units::Watt)
        .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::AmbientHeat))
}

/// `EnergyPort(LOSS, ELECTRICITY)` on the electricity beyond the delivered heat, in W.
fn electricity_loss(name: &str) -> DeclaredOutput {
    DeclaredOutput::new(name, LoadTypes::Electricity, Units::Watt)
        .with_energy_port(EnergyPortDeclaration::new(EnergyRole::Loss, EnergyBalanceCarrier::Electricity))
}

/// `PartLoadCommand` and `__init__`'s outputs before the hot-water group, in Python's order.
fn common_outputs() -> Vec<DeclaredOutput> {
    let unitless = |name: &str| DeclaredOutput::new(name, LoadTypes::Any, Units::Any);
    let power = |name: &str, load_type: LoadTypes| DeclaredOutput::new(name, load_type, Units::Watt);
    let energy = |name: &str, load_type: LoadTypes| DeclaredOutput::new(name, load_type, Units::WattHour);
    let temperature = |name: &str| DeclaredOutput::new(name, LoadTypes::Temperature, Units::Celsius);
    let flow = |name: &str, load_type: LoadTypes| DeclaredOutput::new(name, load_type, Units::KgPerSec);
    let timer = |name: &str| DeclaredOutput::new(name, LoadTypes::Time, Units::Seconds);
    vec![
        DeclaredOutput::new(ports::ACTUAL_PART_LOAD_RATIO_SH, LoadTypes::Any, Units::Fraction),
        power(ports::ELECTRICAL_POWER_AT_FULL_LOAD_SPACE_HEATING_IN_WATT, LoadTypes::Electricity),
        power(ports::ELECTRICAL_POWER_AT_MINIMUM_LOAD_SPACE_HEATING_IN_WATT, LoadTypes::Electricity),
        power(ports::THERMAL_OUTPUT_POWER_SH, LoadTypes::Heating).displayed_in_webtool(),
        electricity_consumption(ports::ELECTRICAL_INPUT_POWER_SH),
        electricity_consumption(ports::ELECTRICAL_INPUT_POWER_FOR_COOLING).displayed_in_webtool(),
        electricity_consumption(ports::ELECTRICAL_INPUT_POWER_BRINE_PUMP),
        electricity_consumption(ports::ELECTRICAL_INPUT_POWER_HEATING_ROD),
        unitless(ports::COP),
        unitless(ports::EER),
        unitless(ports::HEAT_PUMP_ON_OFF_STATE),
        temperature(ports::TEMPERATURE_INPUT_SH),
        temperature(ports::TEMPERATURE_OUTPUT_SH),
        flow(ports::MASS_FLOW_OUTPUT_SH, LoadTypes::WarmWater),
        timer(ports::TIME_ON_HEATING),
        timer(ports::TIME_ON_COOLING),
        timer(ports::TIME_OFF),
        power(ports::THERMAL_POWER_INPUT_FROM_ENVIRONMENT, LoadTypes::Heating),
        ambient_heat_consumption(ports::HEAT_FROM_AMBIENT_IN_WATT),
        ambient_heat_production(ports::HEAT_TO_AMBIENT_IN_WATT),
        electricity_loss(ports::ELECTRICITY_LOST_IN_WATT),
        power(ports::THERMAL_POWER_DELIVERED_FOR_SPACE_HEATING, LoadTypes::Heating),
        power(ports::THERMAL_POWER_DRAWN_FOR_COOLING, LoadTypes::Cooling),
        energy(ports::THERMAL_ENERGY_SH, LoadTypes::Heating),
        energy(ports::ELECTRICAL_ENERGY_SH, LoadTypes::Electricity),
        energy(ports::CUMULATIVE_THERMAL_ENERGY_SH, LoadTypes::Heating),
        energy(ports::CUMULATIVE_ELECTRICAL_ENERGY_SH, LoadTypes::Electricity),
        unitless(ports::COUNTER_ON_OFF),
        power(ports::ELECTRICAL_INPUT_POWER_TOTAL_HEAT_PUMP, LoadTypes::Electricity)
            .with_postprocessing_flags(&[PostprocessingFlag::InandOutputType(
                InandOutputType::ElectricityConsumptionUncontrolled,
            )])
            .displayed_in_webtool(),
        power(ports::THERMAL_OUTPUT_POWER_TOTAL_HEAT_PUMP, LoadTypes::Heating).displayed_in_webtool(),
        energy(ports::THERMAL_ENERGY_TOTAL, LoadTypes::Heating),
        energy(ports::ELECTRICAL_ENERGY_TOTAL, LoadTypes::Electricity),
        energy(ports::CUMULATIVE_THERMAL_ENERGY_TOTAL, LoadTypes::Heating),
        energy(ports::CUMULATIVE_ELECTRICAL_ENERGY_TOTAL, LoadTypes::Electricity),
        DeclaredOutput::new(ports::DELTA_T_HEAT_PUMP_SECONDARY_SIDE, LoadTypes::Temperature, Units::Kelvin),
    ]
}

/// The eleven outputs `with_domestic_hot_water_preparation` adds, in Python's order.
fn dhw_outputs() -> Vec<DeclaredOutput> {
    let unitless = |name: &str| DeclaredOutput::new(name, LoadTypes::Any, Units::Any);
    let energy = |name: &str, load_type: LoadTypes| DeclaredOutput::new(name, load_type, Units::WattHour);
    vec![
        DeclaredOutput::new(ports::THERMAL_OUTPUT_POWER_DHW, LoadTypes::Heating, Units::Watt).displayed_in_webtool(),
        electricity_consumption(ports::ELECTRICAL_INPUT_POWER_DHW),
        DeclaredOutput::new(ports::TEMPERATURE_INPUT_DHW, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::TEMPERATURE_OUTPUT_DHW, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::MASS_FLOW_OUTPUT_DHW, LoadTypes::WarmWater, Units::KgPerSec),
        energy(ports::THERMAL_ENERGY_DHW, LoadTypes::Heating),
        energy(ports::ELECTRICAL_ENERGY_DHW, LoadTypes::Electricity),
        energy(ports::CUMULATIVE_THERMAL_ENERGY_DHW, LoadTypes::Heating),
        energy(ports::CUMULATIVE_ELECTRICAL_ENERGY_DHW, LoadTypes::Electricity),
        unitless(ports::COUNTER_SWITCH_TO_SH),
        unitless(ports::COUNTER_SWITCH_TO_DHW),
    ]
}

/// The four outputs a machine of hplib group 2, 3, 5 or 6 adds, in Python's order.
fn primary_outputs() -> Vec<DeclaredOutput> {
    vec![
        DeclaredOutput::new(ports::MASSFLOW_PRIMARY_SIDE, LoadTypes::Water, Units::KgPerSec),
        DeclaredOutput::new(ports::BRINE_TEMPERATURE_PRIMARY_IN, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::BRINE_TEMPERATURE_PRIMARY_OUT, LoadTypes::Temperature, Units::Celsius),
        DeclaredOutput::new(ports::DELTA_T_HEAT_PUMP_PRIMARY_SIDE, LoadTypes::Temperature, Units::Celsius),
    ]
}

/// All of `__init__`'s outputs, including the groups only some configurations declare.
fn declared_outputs(config: &Config, has_primary_circuit: bool) -> Vec<DeclaredOutput> {
    let mut outputs = common_outputs();
    if config.with_domestic_hot_water_preparation {
        outputs.extend(dhw_outputs());
    }
    if has_primary_circuit {
        outputs.extend(primary_outputs());
    }
    outputs
}

/// `Component.get_component_name()` for the constructor's refusal messages.
///
/// A declared port's field name carries no instance name; the identity's optional building, unit and path parts only
/// shape Python's runtime key, so no declaration depends on them.
///
/// # Errors
/// A `ValueError` refusal if the configuration has no `component_id` object or no name under it.
fn component_name(config: &Fields) -> Result<String, Refusal> {
    let identity = config.fields("component_id")?;
    Ok(identity.str("name")?.to_owned())
}

/// `Component::declare` for `HeatPumpTwin`: state exactly what Python's `__init__` declares.
///
/// The configuration is read with [`Fields`] and its enum reader; the constructor's own checks then run in
/// `__init__`'s order, so a configuration Python refuses is refused here too. The hplib group of the parameter row
/// decides the four source-circuit outputs; the run's simulation parameters decide no port, but a whole component
/// declares from them just as it builds from them.
///
/// # Errors
/// A `ConfigSizingError` for an unresolved sizable field, and the `ValueError`, `KeyError`,
/// `ConfigurationRefusedError`, `IndexError`, `OverflowError` or `RuntimeError` of the constructor's own checks for a
/// configuration Python refuses, or a field the reader cannot read.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let name = component_name(config)?;
    refuse_unresolved_sized_fields(config, &name, CONFIG_CLASS_NAME, &SIZED_FIELDS)?;
    let heat_pump = Config::from_fields(config)?;
    let construction = construct(&heat_pump, &name)?;
    let has_primary_circuit = GROUPS_WITH_PRIMARY_CIRCUIT.contains(&(construction.group_id as i64));
    Ok(Declaration {
        class_name: CLASS_NAME.to_owned(),
        full_class_name: FULL_CLASS_NAME.to_owned(),
        kind: KIND.to_owned(),
        inputs: declared_inputs(&heat_pump),
        outputs: declared_outputs(&heat_pump, has_primary_circuit),
        default_connections: default_connections(default_connection_groups(&heat_pump)),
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
    use crate::heat_pump::PositionHotWaterStorageInSystemSetup;
    use crate::HeatPumpTwin;

    /// A whole hand-over of a 900 s Generic air/water machine with hot-water preparation and a parallel buffer.
    const EXAMPLE: &str = include_str!("../tests/data/handover_example.json");
    /// A whole hand-over of a 900 s Generic brine/water machine in series, calibrated to stated SCOPs.
    const BRINE_SCOP: &str = include_str!("../tests/data/handover_brine_scop.json");

    /// Every input `__init__` ever marks mandatory, by its Python field name.
    const MANDATORY_INPUTS: &[&str] = &[
        ports::TEMPERATURE_INPUT_PRIMARY,
        ports::TEMPERATURE_AMBIENT,
        ports::ON_OFF_SWITCH_DHW,
        ports::TEMPERATURE_INPUT_SECONDARY_DHW,
        ports::SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS,
        ports::SET_HEATING_TEMPERATURE_SH,
    ];

    /// The inputs `with_domestic_hot_water_preparation` adds.
    const DHW_INPUTS: &[&str] = &[
        ports::ON_OFF_SWITCH_DHW,
        ports::TEMPERATURE_INPUT_SECONDARY_DHW,
        ports::RETURNING_MASS_FLOW_DHW,
        ports::SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS,
    ];

    /// The outputs `with_domestic_hot_water_preparation` adds.
    const DHW_OUTPUTS: &[&str] = &[
        ports::THERMAL_OUTPUT_POWER_DHW,
        ports::ELECTRICAL_INPUT_POWER_DHW,
        ports::TEMPERATURE_INPUT_DHW,
        ports::TEMPERATURE_OUTPUT_DHW,
        ports::MASS_FLOW_OUTPUT_DHW,
        ports::THERMAL_ENERGY_DHW,
        ports::ELECTRICAL_ENERGY_DHW,
        ports::CUMULATIVE_THERMAL_ENERGY_DHW,
        ports::CUMULATIVE_ELECTRICAL_ENERGY_DHW,
        ports::COUNTER_SWITCH_TO_SH,
        ports::COUNTER_SWITCH_TO_DHW,
    ];

    /// The four outputs a liquid-source machine adds, in Python's order.
    const PRIMARY_OUTPUTS: &[&str] = &[
        ports::MASSFLOW_PRIMARY_SIDE,
        ports::BRINE_TEMPERATURE_PRIMARY_IN,
        ports::BRINE_TEMPERATURE_PRIMARY_OUT,
        ports::DELTA_T_HEAT_PUMP_PRIMARY_SIDE,
    ];

    /// Parse one of the committed whole hand-overs.
    fn handover(text: &str) -> Handover {
        Handover::parse(text).expect("a whole hand-over")
    }

    /// The example's realized configuration and simulation parameters, the two things `declare` reads.
    fn config_and_parameters(text: &str) -> (Fields, SimulationParameters) {
        let whole = handover(text);
        let parameters = whole.parameters().expect("whole-component parameters").clone();
        (whole.config, parameters)
    }

    /// The example's configuration with some of its realized values changed.
    fn config_with(base: &str, edits: impl FnOnce(&mut Value)) -> Fields {
        let document: Value = serde_json::from_str(base).expect("a hand-over is JSON");
        let mut config = document["config"].clone();
        edits(&mut config);
        serde_json::from_value(config).expect("a configuration object")
    }

    /// The declaration of a readable configuration, or the panic of a test that expects one.
    fn declared(config: &Fields, parameters: &SimulationParameters) -> Declaration {
        HeatPumpTwin::declare(config, parameters).expect("a declaration")
    }

    /// The declaration of one of the committed examples.
    fn example_declaration(text: &str) -> Declaration {
        let (config, parameters) = config_and_parameters(text);
        declared(&config, &parameters)
    }

    /// One declared input, by its Python field name.
    fn input<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredInput {
        declaration.inputs.iter().find(|port| port.field_name == name).expect("a declared input")
    }

    /// The energy port an output of this name should declare, or `None`.
    fn expected_energy_port(name: &str) -> Option<EnergyPortDeclaration> {
        let electricity = || EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::Electricity);
        match name {
            ports::ELECTRICAL_INPUT_POWER_SH
            | ports::ELECTRICAL_INPUT_POWER_FOR_COOLING
            | ports::ELECTRICAL_INPUT_POWER_BRINE_PUMP
            | ports::ELECTRICAL_INPUT_POWER_HEATING_ROD
            | ports::ELECTRICAL_INPUT_POWER_DHW => Some(electricity()),
            ports::HEAT_FROM_AMBIENT_IN_WATT => {
                Some(EnergyPortDeclaration::new(EnergyRole::Consumption, EnergyBalanceCarrier::AmbientHeat))
            }
            ports::HEAT_TO_AMBIENT_IN_WATT => {
                Some(EnergyPortDeclaration::new(EnergyRole::Production, EnergyBalanceCarrier::AmbientHeat))
            }
            ports::ELECTRICITY_LOST_IN_WATT => {
                Some(EnergyPortDeclaration::new(EnergyRole::Loss, EnergyBalanceCarrier::Electricity))
            }
            _ => None,
        }
    }

    /// Catches a declaration whose port order or names drift from the step's bindings, a unit symbol that no longer
    /// belongs to its member, or a load type no Python enum defines.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_unit_symbols() {
        for text in [EXAMPLE, BRINE_SCOP] {
            let whole = handover(text);
            let parameters = whole.parameters().expect("whole-component parameters").clone();
            let declaration = declared(&whole.config, &parameters);
            let input_names: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
            let output_names: Vec<&str> = declaration.outputs.iter().map(|port| port.field_name.as_str()).collect();
            assert_eq!(input_names, whole.input_names.iter().map(String::as_str).collect::<Vec<_>>());
            assert_eq!(output_names, whole.output_names.iter().map(String::as_str).collect::<Vec<_>>());
            for port in &declaration.inputs {
                assert_eq!(Some(port.unit_value.as_str()), Units::from_wire(&port.unit).map(Units::value));
                assert!(LoadTypes::from_wire(&port.load_type).is_some(), "{} names no load type", port.field_name);
                assert!(!port.allow_unconnected_mandatory, "{} may stay unwired anyway", port.field_name);
            }
            for port in &declaration.outputs {
                assert_eq!(Some(port.unit_value.as_str()), Units::from_wire(&port.unit).map(Units::value));
                assert!(LoadTypes::from_wire(&port.load_type).is_some(), "{} names no load type", port.field_name);
            }
        }
    }

    /// Catches a mandatory flag that stops following Python's `add_input` calls or a mandatory input allowed to stay
    /// unwired; only the two temperatures, the hot-water switch, its supply set point and the fixed-flow set
    /// temperature are mandatory.
    #[test]
    fn only_the_inputs_python_marks_mandatory_are_mandatory() {
        for text in [EXAMPLE, BRINE_SCOP] {
            let declaration = example_declaration(text);
            for port in &declaration.inputs {
                let expected = MANDATORY_INPUTS.contains(&port.field_name.as_str());
                assert_eq!(port.mandatory, expected, "{}", port.field_name);
            }
            assert!(input(&declaration, ports::TEMPERATURE_INPUT_PRIMARY).mandatory);
            assert!(!input(&declaration, ports::REQUESTED_PART_LOAD_RATIO_SH).mandatory);
        }
    }

    /// Catches an output that loses the energy port of the quantity it publishes, or one that gains a port, a
    /// component type or another class's identity that Python never declares.
    #[test]
    fn only_the_energy_flows_declare_a_port_and_no_output_carries_a_component_type() {
        let declaration = example_declaration(BRINE_SCOP);
        let mut ported = 0;
        for output in &declaration.outputs {
            let expected = expected_energy_port(&output.field_name);
            assert_eq!(output.energy_port, expected, "{}", output.field_name);
            assert!(output.component_types().is_empty(), "{}", output.field_name);
            assert!(output.source_component_class.is_none(), "{}", output.field_name);
            if let Some(port) = &output.energy_port {
                assert!(port.environment.is_none(), "{}", output.field_name);
                assert!(!port.negated, "{}", output.field_name);
                ported += 1;
            }
        }
        assert_eq!(ported, 8, "four space-heating, one hot-water and three ambient/loss flows carry a port");
    }

    /// Catches a hot-water input, output or default connection declared without `with_domestic_hot_water_preparation`.
    #[test]
    fn hot_water_ports_and_connections_exist_only_with_hot_water_preparation() {
        let (config, parameters) = config_and_parameters(EXAMPLE);
        let with_dhw = declared(&config, &parameters);
        let without_dhw = declared(
            &config_with(EXAMPLE, |config| config["with_domestic_hot_water_preparation"] = json!(false)),
            &parameters,
        );
        for name in DHW_INPUTS {
            assert!(with_dhw.inputs.iter().any(|port| port.field_name == *name), "{name}");
            assert!(without_dhw.inputs.iter().all(|port| port.field_name != *name), "{name}");
        }
        for name in DHW_OUTPUTS {
            assert!(with_dhw.outputs.iter().any(|port| port.field_name == *name), "{name}");
            assert!(without_dhw.outputs.iter().all(|port| port.field_name != *name), "{name}");
        }
        assert_eq!(with_dhw.outputs.len(), without_dhw.outputs.len() + DHW_OUTPUTS.len());
        for class_name in [source::DHW_CONTROLLER, source::DHW_STORAGE] {
            assert!(with_dhw.default_connections.contains_key(class_name), "{class_name}");
            assert!(!without_dhw.default_connections.contains_key(class_name), "{class_name}");
        }
    }

    /// Catches a fixed-flow set-temperature input declared in a parallel setup without passive cooling, or the
    /// parallel buffer's connections declared in a series/no-storage setup.
    #[test]
    fn storage_position_and_passive_cooling_decide_the_set_temperature_input_and_buffer_connections() {
        let (_, parameters) = config_and_parameters(EXAMPLE);
        let parallel = example_declaration(EXAMPLE);
        assert!(parallel.inputs.iter().all(|port| port.field_name != ports::SET_HEATING_TEMPERATURE_SH));
        assert!(parallel.default_connections.contains_key(source::SPACE_HEATING_STORAGE));
        for position in [
            PositionHotWaterStorageInSystemSetup::Series.value(),
            PositionHotWaterStorageInSystemSetup::NoStorage.value(),
        ] {
            let series = declared(
                &config_with(EXAMPLE, |config| config["position_hot_water_storage_in_system"] = json!(position)),
                &parameters,
            );
            assert!(
                series.inputs.iter().any(|port| port.field_name == ports::SET_HEATING_TEMPERATURE_SH),
                "{position}"
            );
            assert!(!series.default_connections.contains_key(source::SPACE_HEATING_STORAGE), "{position}");
        }
        let passively_cooled = config_with(BRINE_SCOP, |config| {
            config["position_hot_water_storage_in_system"] =
                json!(PositionHotWaterStorageInSystemSetup::Parallel.value());
            config["passive_cooling_with_brine"] = json!(true);
        });
        let (_, brine_parameters) = config_and_parameters(BRINE_SCOP);
        let cooled = declared(&passively_cooled, &brine_parameters);
        assert!(cooled.inputs.iter().any(|port| port.field_name == ports::SET_HEATING_TEMPERATURE_SH));
        assert!(cooled.default_connections.contains_key(source::SPACE_HEATING_STORAGE));
    }

    /// Catches source-circuit outputs on an air-source machine, or their absence on a brine-source machine; hplib's
    /// parameter row, not the configuration's own group field alone, decides them.
    #[test]
    fn only_a_liquid_source_declares_the_primary_circuit_outputs_and_it_declares_them_last() {
        let air = example_declaration(EXAMPLE);
        let brine = example_declaration(BRINE_SCOP);
        assert!(air.outputs.iter().all(|port| !PRIMARY_OUTPUTS.contains(&port.field_name.as_str())));
        assert_eq!(brine.outputs.len(), air.outputs.len() + PRIMARY_OUTPUTS.len());
        let last: Vec<&str> = brine.outputs[brine.outputs.len() - PRIMARY_OUTPUTS.len()..]
            .iter()
            .map(|port| port.field_name.as_str())
            .collect();
        assert_eq!(last, PRIMARY_OUTPUTS);
    }

    /// Catches a default connection whose target is no declared input, and a group that loses Python's creation order.
    #[test]
    fn every_default_connection_fills_a_declared_input_in_its_group_s_order() {
        let (config, parameters) = config_and_parameters(EXAMPLE);
        let declaration = declared(&config, &parameters);
        let heat_pump_config = Config::from_fields(&config).expect("the example's configuration");
        let groups = default_connection_groups(&heat_pump_config);
        let input_names: Vec<&str> = declaration.inputs.iter().map(|port| port.field_name.as_str()).collect();
        assert_eq!(declaration.default_connections.len(), groups.len());
        for group in groups {
            let connections = declaration.default_connections.get(group.source_class).expect("a connection group");
            let pairs: Vec<(&str, &str)> = connections
                .iter()
                .map(|connection| (connection.source_output.as_str(), connection.target_input.as_str()))
                .collect();
            assert_eq!(pairs, group.connections, "{}", group.source_class);
            assert!(pairs.iter().all(|(_, target)| input_names.contains(target)), "{}", group.source_class);
        }
    }

    /// Catches a configured group that disappears or one that is registered although Python's flag is off.
    #[test]
    fn only_the_configured_default_connection_groups_are_registered() {
        let (config, parameters) = config_and_parameters(EXAMPLE);
        let groups_of = |config: &Fields| -> Vec<&'static str> {
            let heat_pump_config = Config::from_fields(config).expect("a configuration");
            default_connection_groups(&heat_pump_config).iter().map(|group| group.source_class).collect()
        };
        assert_eq!(
            groups_of(&config).as_slice(),
            &[
                source::SPACE_HEATING_CONTROLLER,
                source::WEATHER,
                source::SPACE_HEATING_STORAGE,
                source::DHW_CONTROLLER,
                source::DHW_STORAGE,
            ]
        );
        let series_without_dhw = config_with(EXAMPLE, |config| {
            config["position_hot_water_storage_in_system"] =
                json!(PositionHotWaterStorageInSystemSetup::Series.value());
            config["with_domestic_hot_water_preparation"] = json!(false);
        });
        assert_eq!(groups_of(&series_without_dhw), [source::SPACE_HEATING_CONTROLLER, source::WEATHER]);
        let declaration = declared(&series_without_dhw, &parameters);
        assert_eq!(declaration.default_connections.len(), 2);
        assert!(!declaration.default_connections.contains_key(source::SPACE_HEATING_STORAGE));
        assert!(!declaration.default_connections.contains_key(source::DHW_CONTROLLER));
        assert!(!declaration.default_connections.contains_key(source::DHW_STORAGE));
    }

    /// Catches the heat pump being described as dynamic or aggregating: a physics component reads nothing by class
    /// and declares no feeds, channels, signals or carrier check.
    #[test]
    fn a_physics_component_declares_no_dynamic_parts() {
        let declaration = example_declaration(EXAMPLE);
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

    /// Catches a port that changes with the run's resolution or a size that only the step's arithmetic reads.
    #[test]
    fn neither_the_step_length_nor_the_machine_s_size_changes_the_ports() {
        let (config, parameters) = config_and_parameters(EXAMPLE);
        let baseline = declared(&config, &parameters);
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&config, &shorter), baseline, "a 60 s run declares the same ports");
        let bigger = config_with(EXAMPLE, |config| {
            config["set_thermal_output_power_in_watt"] = json!(12_000.0);
            config["flow_temperature_in_celsius"] = json!(50.0);
            config["minimum_thermal_output_power_in_watt"] = json!(2_000.0);
        });
        assert_eq!(declared(&bigger, &parameters), baseline, "another hplib fit declares the same ports");
    }

    /// Catches a configuration whose refusal loses Python's exception class: unresolved sized fields, an unknown
    /// position, an impossible power or flow, a missing hplib row, a mismatched source and an impossible SCOP pair.
    #[test]
    fn a_configuration_python_refuses_keeps_its_exception_class() {
        let (_, parameters) = config_and_parameters(EXAMPLE);
        let cases: Vec<(Fields, &str)> = vec![
            (
                config_with(EXAMPLE, |c| {
                    c["set_thermal_output_power_in_watt"] = json!(hisim_component::component::AUTO_WIRE_SPELLING)
                }),
                "ConfigSizingError",
            ),
            (
                config_with(EXAMPLE, |c| c["heating_reference_temperature_in_celsius"] = Value::Null),
                "ConfigSizingError",
            ),
            (
                config_with(EXAMPLE, |c| c["heating_rod_rated_electrical_power_in_watt"] = json!("   ")),
                "ConfigSizingError",
            ),
            (
                config_with(EXAMPLE, |c| {
                    c.as_object_mut().expect("a config object").remove("set_thermal_output_power_in_watt");
                }),
                "ConfigSizingError",
            ),
            (config_with(EXAMPLE, |c| c["set_thermal_output_power_in_watt"] = json!(0.0)), "ValueError"),
            (config_with(EXAMPLE, |c| c["massflow_nominal_secondary_side_in_kg_per_s"] = json!(-1.0)), "ValueError"),
            (
                config_with(EXAMPLE, |c| {
                    c["position_hot_water_storage_in_system"] =
                        json!(PositionHotWaterStorageInSystemSetup::Series.value());
                    c["massflow_nominal_secondary_side_in_kg_per_s"] = json!(0.0);
                }),
                "ValueError",
            ),
            (config_with(EXAMPLE, |c| c["position_hot_water_storage_in_system"] = json!("UNKNOWN")), "ValueError"),
            (config_with(EXAMPLE, |c| c["model"] = json!("NoSuchModel")), "IndexError"),
            (config_with(EXAMPLE, |c| c["fluid_primary_side"] = json!("brine")), "KeyError"),
            (
                config_with(EXAMPLE, |c| {
                    c["standardized_scop_en14825_w35"] = json!(4.0);
                    c["standardized_scop_en14825_w55"] = json!(5.0);
                }),
                "ConfigurationRefusedError",
            ),
        ];
        for (label, (config, class_name)) in cases.into_iter().enumerate() {
            let error = HeatPumpTwin::declare(&config, &parameters).expect_err("a refused configuration");
            assert_eq!(error.class_name, class_name, "case {label}: {error}");
        }
        let auto = config_with(EXAMPLE, |c| {
            c["set_thermal_output_power_in_watt"] = json!(hisim_component::component::AUTO_WIRE_SPELLING)
        });
        let error = HeatPumpTwin::declare(&auto, &parameters).expect_err("an unresolved size");
        assert!(error.message.contains("set_thermal_output_power_in_watt"), "{error}");
    }
}
