//! `SimpleDHWStorage.__init__` and the part of `SimpleWaterStorage` it calls: what the component declares from its
//! realized configuration and the run's simulation parameters alone (`hisim_component::Declaration`).
//!
//! Python declares eight inputs and twenty-three outputs in a fixed order, whatever the installation location: the
//! location picks the temperature input the step reads, not which inputs exist. The primary coil's two mandatory
//! inputs are the only ones Python marks as allowed to stay unwired; the secondary coil's two are optional. Four
//! outputs declare an `EnergyPort`; the other nineteen declare none. No output stands for another component or
//! carries a `ComponentType` postprocessing flag. The base class adds the three surrounding-temperature default
//! connections before `__init__` adds the six generator groups. The tank is neither a `DynamicComponent` nor an
//! aggregator, so it declares no feeds, channels, published signals or carrier check.
//!
//! A configuration Python's constructor refuses is refused here too: an unresolved sized field, an unknown location
//! spelling, a tank without water, or constants the tank's node step cannot integrate with. The declaration itself
//! is a class constant; the location, the volume, the loss coefficient and the step length do not change it.

use std::collections::BTreeMap;

use hisim_component::declaration::{
    Declaration, DeclaredInput, DeclaredOutput, DefaultConnection, EnergyPortDeclaration, FeedRule,
};
use hisim_component::{Fields, Refusal, SimulationParameters};
use serde_json::Value;

use crate::loadtypes::{EnergyCarrier, EnergyRole, EnvironmentNode, LoadType, Unit};
use crate::ports;
use crate::simple_water_storage::{build, SimpleDHWStorageConfig, LOCATION_FIELD, VOLUME_FIELD};

/// `SimpleDHWStorage.get_classname()`, also the name of the kind's physics component.
const CLASS_NAME: &str = "SimpleDHWStorage";
/// `SimpleDHWStorage.get_full_classname()` and `SimpleDHWStorageConfig.MAIN_CLASS`.
const FULL_CLASS_NAME: &str = "hisim.components.simple_water_storage.SimpleDHWStorage";
/// The configuration class Python names in a sizing refusal.
const CONFIG_CLASS_NAME: &str = "SimpleDHWStorageConfig";
/// `ComponentKinds.of(SimpleDHWStorage).__name__`, from `SimpleWaterStorage(cp.PhysicsComponent)`.
const KIND: &str = "PhysicsComponent";
/// `_AutoSize.WIRE_SPELLING`: an unresolved sizable field's wire value.
const AUTO_WIRE_SPELLING: &str = "AUTO";

/// The source classes and output field names of `SimpleWaterStorage`'s and `SimpleDHWStorage`'s default connections.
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

    /// `MoreAdvancedHeatPumpHPLib.get_classname()`.
    pub const MORE_ADVANCED_HEAT_PUMP: &str = "MoreAdvancedHeatPumpHPLib";
    /// `MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW`.
    pub const HEAT_PUMP_TEMPERATURE_DHW: &str = "TemperatureOutputDHW";
    /// `MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW`.
    pub const HEAT_PUMP_MASS_FLOW_DHW: &str = "MassFlowOutputDHW";

    /// `GenericBoiler.get_classname()`.
    pub const GENERIC_BOILER: &str = "GenericBoiler";
    /// `GenericBoiler.WaterOutputTemperatureDhw`.
    pub const BOILER_TEMPERATURE_DHW: &str = "WaterOutputTemperatureDhw";
    /// `GenericBoiler.WaterOutputMassFlowDhw`.
    pub const BOILER_MASS_FLOW_DHW: &str = "WaterOutputMassFlowDhw";

    /// `DistrictHeating.get_classname()`.
    pub const DISTRICT_HEATING: &str = "DistrictHeating";
    /// `DistrictHeating.WaterOutputDhwTemperature`.
    pub const DISTRICT_HEATING_TEMPERATURE_DHW: &str = "WaterOutputDhwTemperature";
    /// `DistrictHeating.WaterOutputDhwMassFlowRate`.
    pub const DISTRICT_HEATING_MASS_FLOW_DHW: &str = "WaterOutputDhwMassFlowRate";

    /// `UtspLpgConnector.get_classname()`.
    pub const UTSP_LPG_CONNECTOR: &str = "UtspLpgConnector";
    /// `UtspLpgConnector.WaterConsumption`.
    pub const UTSP_WATER_CONSUMPTION: &str = "WaterConsumption";

    /// `SolarThermalSystem.get_classname()`.
    pub const SOLAR_THERMAL_SYSTEM: &str = "SolarThermalSystem";
    /// `SolarThermalSystem.WaterTemperatureOutput`.
    pub const SOLAR_THERMAL_TEMPERATURE: &str = "WaterTemperatureOutput";
    /// `SolarThermalSystem.WaterMassFlowOutput`.
    pub const SOLAR_THERMAL_MASS_FLOW: &str = "WaterMassFlowOutput";

    /// `ElectricHeating.get_classname()`.
    pub const ELECTRIC_HEATING: &str = "ElectricHeating";
    /// `ElectricHeating.WaterOutputDhwTemperature`.
    pub const ELECTRIC_HEATING_TEMPERATURE_DHW: &str = "WaterOutputDhwTemperature";
    /// `ElectricHeating.WaterOutputDhwMassFlowRate`.
    pub const ELECTRIC_HEATING_MASS_FLOW_DHW: &str = "WaterOutputDhwMassFlowRate";
}

/// One source class and the outputs its component declares, for a reader of a default connection.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct SourceClass {
    /// `get_classname()` of the source component.
    class_name: &'static str,
    /// The source outputs its `__init__` declares.
    outputs: &'static [&'static str],
}

/// The source classes whose outputs the tank's default connections read.
const SOURCE_CLASSES: &[SourceClass] = &[
    SourceClass {
        class_name: source::BUILDING,
        outputs: &[source::BUILDING_INDOOR_AIR_AT_START_OF_STEP, source::BUILDING_UNHEATED_CELLAR],
    },
    SourceClass { class_name: source::WEATHER, outputs: &[source::WEATHER_TEMPERATURE_OUTSIDE] },
    SourceClass {
        class_name: source::MORE_ADVANCED_HEAT_PUMP,
        outputs: &[source::HEAT_PUMP_TEMPERATURE_DHW, source::HEAT_PUMP_MASS_FLOW_DHW],
    },
    SourceClass {
        class_name: source::GENERIC_BOILER,
        outputs: &[source::BOILER_TEMPERATURE_DHW, source::BOILER_MASS_FLOW_DHW],
    },
    SourceClass {
        class_name: source::DISTRICT_HEATING,
        outputs: &[source::DISTRICT_HEATING_TEMPERATURE_DHW, source::DISTRICT_HEATING_MASS_FLOW_DHW],
    },
    SourceClass { class_name: source::UTSP_LPG_CONNECTOR, outputs: &[source::UTSP_WATER_CONSUMPTION] },
    SourceClass {
        class_name: source::SOLAR_THERMAL_SYSTEM,
        outputs: &[source::SOLAR_THERMAL_TEMPERATURE, source::SOLAR_THERMAL_MASS_FLOW],
    },
    SourceClass {
        class_name: source::ELECTRIC_HEATING,
        outputs: &[source::ELECTRIC_HEATING_TEMPERATURE_DHW, source::ELECTRIC_HEATING_MASS_FLOW_DHW],
    },
];

/// One of the tank's four `EnergyPort`s, before it is written with the declaration's member-name strings.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct EnergyPortSpec {
    /// The `EnergyRole` of the port.
    role: EnergyRole,
    /// The `EnergyBalanceCarrier` of the port.
    carrier: EnergyCarrier,
    /// The boundary node of the port, or `None` for a component peer.
    environment: Option<EnvironmentNode>,
}

impl EnergyPortSpec {
    /// An energy port as Python constructs it: its role, carrier and optional boundary node, never negated.
    const fn new(role: EnergyRole, carrier: EnergyCarrier, environment: Option<EnvironmentNode>) -> Self {
        Self { role, carrier, environment }
    }

    /// `energy_port_entry`: the port as the declaration writes it.
    fn declared(self) -> EnergyPortDeclaration {
        EnergyPortDeclaration {
            role: self.role.member_name().to_owned(),
            carrier: self.carrier.member_name().to_owned(),
            environment: self.environment.map(EnvironmentNode::member_name).map(str::to_owned),
            negated: false,
        }
    }
}

/// `EnergyPort(STORED_CHANGE, DOMESTIC_HOT_WATER_HEAT)` on `ThermalEnergyIncreaseInStorage`.
const STORED_CHANGE_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::StoredChange, EnergyCarrier::DomesticHotWaterHeat, None);
/// `EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE` on `HeatToHeatedZoneInWatt`.
const HEAT_TO_ZONE_PORT: EnergyPortSpec = EnergyPortSpec::new(EnergyRole::Production, EnergyCarrier::RoomHeat, None);
/// `EnergyPort(LOSS, DOMESTIC_HOT_WATER_HEAT)` on `HeatLossInWatt`.
const HEAT_LOSS_PORT: EnergyPortSpec = EnergyPortSpec::new(EnergyRole::Loss, EnergyCarrier::DomesticHotWaterHeat, None);
/// `EnergyPort(PRODUCTION, DOMESTIC_HOT_WATER_HEAT, HOT_WATER_USE)` on `ThermalPowerConsumptionDHW`.
const TAP_HEAT_PORT: EnergyPortSpec = EnergyPortSpec::new(
    EnergyRole::Production,
    EnergyCarrier::DomesticHotWaterHeat,
    Some(EnvironmentNode::HotWaterUse),
);

/// One `ComponentInput` of the tank, with the quantity and the two wiring flags Python gives it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct InputSpec {
    /// The Python field name, shared with the step's port bindings.
    field_name: &'static str,
    /// The `LoadTypes` member of the input.
    load_type: LoadType,
    /// The `Units` member of the input.
    unit: Unit,
    /// Whether the input must be wired.
    mandatory: bool,
    /// Whether a mandatory input may stay unwired after all.
    allow_unconnected_mandatory: bool,
}

impl InputSpec {
    /// One input as `add_input` and `__init__`'s later mutation leave it.
    const fn new(
        field_name: &'static str,
        load_type: LoadType,
        unit: Unit,
        mandatory: bool,
        allow_unconnected_mandatory: bool,
    ) -> Self {
        Self { field_name, load_type, unit, mandatory, allow_unconnected_mandatory }
    }

    /// The input as `declaration_of` writes it.
    fn declared(self) -> DeclaredInput {
        DeclaredInput {
            field_name: self.field_name.to_owned(),
            load_type: self.load_type.member_name().to_owned(),
            unit: self.unit.member_name().to_owned(),
            unit_value: self.unit.symbol().to_owned(),
            mandatory: self.mandatory,
            allow_unconnected_mandatory: self.allow_unconnected_mandatory,
        }
    }
}

/// The inputs in `SimpleDHWStorage.__init__`'s creation order, after the base class's three temperature inputs.
const INPUTS: &[InputSpec] = &[
    InputSpec::new(ports::WATER_CONSUMPTION, LoadType::WarmWater, Unit::Liter, true, false),
    InputSpec::new(ports::INDOOR_AIR_TEMPERATURE_IN_CELSIUS, LoadType::Temperature, Unit::Celsius, true, false),
    InputSpec::new(ports::UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS, LoadType::Temperature, Unit::Celsius, true, false),
    InputSpec::new(ports::OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS, LoadType::Temperature, Unit::Celsius, true, false),
    InputSpec::new(ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR, LoadType::Temperature, Unit::Celsius, true, true),
    InputSpec::new(ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR, LoadType::WarmWater, Unit::KgPerSec, true, true),
    InputSpec::new(
        ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR,
        LoadType::Temperature,
        Unit::Celsius,
        false,
        false,
    ),
    InputSpec::new(
        ports::WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR,
        LoadType::WarmWater,
        Unit::KgPerSec,
        false,
        false,
    ),
];

/// One `ComponentOutput` of the tank, with its quantity and its energy port where it declares one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct OutputSpec {
    /// The Python field name, shared with the step's port bindings.
    field_name: &'static str,
    /// The `LoadTypes` member of the output.
    load_type: LoadType,
    /// The `Units` member of the output.
    unit: Unit,
    /// The output's `energy_port`, or `None`.
    energy_port: Option<EnergyPortSpec>,
}

impl OutputSpec {
    /// An output that declares no energy port.
    const fn new(field_name: &'static str, load_type: LoadType, unit: Unit) -> Self {
        Self { field_name, load_type, unit, energy_port: None }
    }

    /// An output that declares an energy port.
    const fn with_energy_port(
        field_name: &'static str,
        load_type: LoadType,
        unit: Unit,
        energy_port: EnergyPortSpec,
    ) -> Self {
        Self { field_name, load_type, unit, energy_port: Some(energy_port) }
    }

    /// The output as `declaration_of` writes it. A `DISPLAY_IN_WEBTOOL` postprocessing flag is not a
    /// `ComponentType`, so no output carries a component type; no static output stands for another component.
    fn declared(self) -> DeclaredOutput {
        DeclaredOutput {
            field_name: self.field_name.to_owned(),
            load_type: self.load_type.member_name().to_owned(),
            unit: self.unit.member_name().to_owned(),
            unit_value: self.unit.symbol().to_owned(),
            source_component_class: None,
            energy_port: self.energy_port.map(EnergyPortSpec::declared),
            component_types: Vec::new(),
        }
    }
}

/// The outputs in `SimpleDHWStorage.__init__`'s creation order, including the base class's three surroundings ones.
const OUTPUTS: &[OutputSpec] = &[
    OutputSpec::new(
        ports::STEP_MEAN_WATER_TEMPERATURE_TO_HEAT_GENERATOR_IN_CELSIUS,
        LoadType::Temperature,
        Unit::Celsius,
    ),
    OutputSpec::new(
        ports::STEP_MEAN_WATER_TEMPERATURE_TO_SECONDARY_HEAT_GENERATOR_IN_CELSIUS,
        LoadType::Temperature,
        Unit::Celsius,
    ),
    OutputSpec::new(ports::WATER_MASS_FLOW_RATE_TO_HEAT_GENERATOR, LoadType::WarmWater, Unit::KgPerSec),
    OutputSpec::new(ports::WATER_MASS_FLOW_RATE_TO_SECONDARY_HEAT_GENERATOR, LoadType::WarmWater, Unit::KgPerSec),
    OutputSpec::new(ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR_OUTPUT, LoadType::Temperature, Unit::Celsius),
    OutputSpec::new(
        ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR_OUTPUT,
        LoadType::Temperature,
        Unit::Celsius,
    ),
    OutputSpec::new(ports::WATER_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS, LoadType::Temperature, Unit::Celsius),
    OutputSpec::new(ports::WATER_TEMPERATURE_AT_END_OF_STEP_IN_CELSIUS, LoadType::Temperature, Unit::Celsius),
    OutputSpec::new(ports::STANDBY_TEMPERATURE_LOSS, LoadType::Temperature, Unit::Celsius),
    OutputSpec::new(ports::THERMAL_ENERGY_IN_STORAGE, LoadType::Heating, Unit::WattHour),
    OutputSpec::new(ports::THERMAL_ENERGY_FROM_HEAT_GENERATOR, LoadType::Heating, Unit::WattHour),
    OutputSpec::new(ports::THERMAL_ENERGY_FROM_SECONDARY_HEAT_GENERATOR, LoadType::Heating, Unit::WattHour),
    OutputSpec::new(ports::THERMAL_ENERGY_CONSUMPTION_DHW, LoadType::Heating, Unit::WattHour),
    OutputSpec::new(ports::THERMAL_ENERGY_UNMET_DHW_IN_WATT_HOUR, LoadType::Heating, Unit::WattHour),
    OutputSpec::with_energy_port(
        ports::THERMAL_ENERGY_INCREASE_IN_STORAGE,
        LoadType::Heating,
        Unit::WattHour,
        STORED_CHANGE_PORT,
    ),
    OutputSpec::new(ports::SURROUNDING_TEMPERATURE_IN_CELSIUS, LoadType::Temperature, Unit::Celsius),
    OutputSpec::with_energy_port(ports::HEAT_TO_HEATED_ZONE_IN_WATT, LoadType::Heating, Unit::Watt, HEAT_TO_ZONE_PORT),
    OutputSpec::with_energy_port(ports::HEAT_LOSS_IN_WATT, LoadType::Heating, Unit::Watt, HEAT_LOSS_PORT),
    OutputSpec::with_energy_port(ports::THERMAL_POWER_CONSUMPTION_DHW, LoadType::Heating, Unit::Watt, TAP_HEAT_PORT),
    OutputSpec::new(ports::THERMAL_POWER_FROM_HEAT_GENERATOR, LoadType::Heating, Unit::Watt),
    OutputSpec::new(ports::THERMAL_POWER_FROM_SECONDARY_HEAT_GENERATOR, LoadType::Heating, Unit::Watt),
    OutputSpec::new(ports::WATER_MASS_FLOW_RATE_OF_DHW, LoadType::WarmWater, Unit::KgPerSec),
    OutputSpec::new(ports::HOT_WATER_MASS_FLOW_RATE_FROM_STORAGE_IN_KG_PER_SECOND, LoadType::WarmWater, Unit::KgPerSec),
];

/// One `add_default_connections` call, with its list in declaration order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct DefaultConnectionGroup {
    /// The source class Python keys `default_connections` by.
    source_class: &'static str,
    /// Each `(source_output, target_input)` of one `ComponentConnection` list.
    connections: &'static [(&'static str, &'static str)],
}

/// `SimpleWaterStorage.add_surrounding_temperature_inputs`' two calls, then `SimpleDHWStorage.__init__`'s six.
const DEFAULT_CONNECTION_GROUPS: &[DefaultConnectionGroup] = &[
    DefaultConnectionGroup {
        source_class: source::BUILDING,
        connections: &[
            (source::BUILDING_INDOOR_AIR_AT_START_OF_STEP, ports::INDOOR_AIR_TEMPERATURE_IN_CELSIUS),
            (source::BUILDING_UNHEATED_CELLAR, ports::UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS),
        ],
    },
    DefaultConnectionGroup {
        source_class: source::WEATHER,
        connections: &[(source::WEATHER_TEMPERATURE_OUTSIDE, ports::OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS)],
    },
    DefaultConnectionGroup {
        source_class: source::MORE_ADVANCED_HEAT_PUMP,
        connections: &[
            (source::HEAT_PUMP_TEMPERATURE_DHW, ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR),
            (source::HEAT_PUMP_MASS_FLOW_DHW, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR),
        ],
    },
    DefaultConnectionGroup {
        source_class: source::GENERIC_BOILER,
        connections: &[
            (source::BOILER_TEMPERATURE_DHW, ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR),
            (source::BOILER_MASS_FLOW_DHW, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR),
        ],
    },
    DefaultConnectionGroup {
        source_class: source::DISTRICT_HEATING,
        connections: &[
            (source::DISTRICT_HEATING_TEMPERATURE_DHW, ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR),
            (source::DISTRICT_HEATING_MASS_FLOW_DHW, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR),
        ],
    },
    DefaultConnectionGroup {
        source_class: source::UTSP_LPG_CONNECTOR,
        connections: &[(source::UTSP_WATER_CONSUMPTION, ports::WATER_CONSUMPTION)],
    },
    DefaultConnectionGroup {
        source_class: source::SOLAR_THERMAL_SYSTEM,
        connections: &[
            (source::SOLAR_THERMAL_TEMPERATURE, ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR),
            (source::SOLAR_THERMAL_MASS_FLOW, ports::WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR),
        ],
    },
    DefaultConnectionGroup {
        source_class: source::ELECTRIC_HEATING,
        connections: &[
            (source::ELECTRIC_HEATING_TEMPERATURE_DHW, ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR),
            (source::ELECTRIC_HEATING_MASS_FLOW_DHW, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR),
        ],
    },
];

/// `Component.get_component_name()`: the identity's name, which only Python's refusal messages need.
///
/// A declaration's port field names do not carry the instance name, so the identity's optional building and unit
/// parts, which Python joins into the key, do not contribute anything to the declaration itself.
///
/// # Errors
/// A `ValueError` refusal if the configuration has no `component_id` object or no name under it, as `Fields` reads
/// a nested object and a string.
fn component_name(config: &Fields) -> Result<String, Refusal> {
    let identity = config.fields("component_id")?;
    Ok(identity.str("name")?.to_owned())
}

/// `Component.__init__`'s central sizing check: a sizable field that is missing, `AUTO`, `None` or blank has not
/// been resolved. `Fields`' readers handle the types of concrete values; this is the sizing rule, not a reader.
///
/// # Errors
/// A `ConfigSizingError` refusal naming the unresolved fields, where Python refuses to construct the component.
fn refuse_unresolved_sized_fields(config: &Fields, component_name: &str) -> Result<(), Refusal> {
    let mut unresolved = Vec::new();
    for field_name in [VOLUME_FIELD, LOCATION_FIELD] {
        let needs_sizing = if !config.contains(field_name) {
            true
        } else {
            match config.value(field_name)? {
                Value::Null => true,
                Value::String(text) => text == AUTO_WIRE_SPELLING || text.trim().is_empty(),
                _ => false,
            }
        };
        if needs_sizing {
            unresolved.push(field_name);
        }
    }
    if unresolved.is_empty() {
        return Ok(());
    }
    Err(Refusal::new(
        "ConfigSizingError",
        format!(
            "The config of component '{component_name}' ({CONFIG_CLASS_NAME}) still requires sizing in {} \
             field(s): {}. Call .resolve(ctx) with a SizingContext or set the fields explicitly.",
            unresolved.len(),
            unresolved.join(", ")
        ),
    ))
}

/// `component.default_connections`: one list per source class, each in declaration order.
///
/// # Errors
/// A `ValueError` refusal if a group names a source class or output this crate does not describe, rather than a
/// connection to a port no such Python class declares.
fn declared_default_connections() -> Result<BTreeMap<String, Vec<DefaultConnection>>, Refusal> {
    let mut by_class = BTreeMap::new();
    for group in DEFAULT_CONNECTION_GROUPS {
        let source_class = SOURCE_CLASSES
            .iter()
            .find(|candidate| candidate.class_name == group.source_class)
            .ok_or_else(|| Refusal::value_error(format!("No described outputs of {}.", group.source_class)))?;
        let mut connections = Vec::with_capacity(group.connections.len());
        for &(source_output, target_input) in group.connections {
            if !source_class.outputs.contains(&source_output) {
                return Err(Refusal::value_error(format!(
                    "{} declares no output {source_output}.",
                    group.source_class
                )));
            }
            connections.push(DefaultConnection {
                source_output: source_output.to_owned(),
                target_input: target_input.to_owned(),
            });
        }
        // Python's `add_default_connections` assigns the whole list to its source class's key.
        by_class.insert(group.source_class.to_owned(), connections);
    }
    Ok(by_class)
}

/// The declaration every realized configuration of this class gives.
///
/// # Errors
/// A `ValueError` refusal if a default connection names a source class or output this crate does not describe.
fn declared() -> Result<Declaration, Refusal> {
    Ok(Declaration {
        class_name: CLASS_NAME.to_owned(),
        full_class_name: FULL_CLASS_NAME.to_owned(),
        kind: KIND.to_owned(),
        inputs: INPUTS.iter().copied().map(InputSpec::declared).collect(),
        outputs: OUTPUTS.iter().copied().map(OutputSpec::declared).collect(),
        default_connections: declared_default_connections()?,
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::ByClass,
        aggregator: false,
        channels: Vec::new(),
        published_signals: Vec::new(),
        carrier_check: None,
    })
}

/// `Component::declare`: reproduce the refusals of Python's `__init__`, then state its class-constant declaration.
///
/// `SimpleDHWStorage.__init__` reads its sized configuration, builds the tank and only then declares ports, so its
/// build refusals come first. The declaration itself does not depend on the location, the volume, the loss
/// coefficient or the step length.
///
/// # Errors
/// A `ConfigSizingError` for an unresolved sized field, a `ValueError` for an unknown location spelling or a tank
/// without water, and the hydronics refusals of constants the tank's node step cannot integrate with.
pub(crate) fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let name = component_name(config)?;
    refuse_unresolved_sized_fields(config, &name)?;
    let tank_config = SimpleDHWStorageConfig::from_fields(config)?;
    build(&tank_config, parameters.seconds_per_timestep as f64, &name)?;
    declared()
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::Component;

    use crate::DhwStorageTwin;

    /// A recorded whole hand-over of this component, with an unheated-cellar tank at 900 s.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The hand-over's JSON, whose config and simulation parameters a test may change.
    fn example_json() -> Value {
        serde_json::from_str(EXAMPLE).expect("a hand-over")
    }

    /// Call `DhwStorageTwin::declare` with two JSON objects of the example's shape.
    fn declare_with(config: &Value, parameters: &Value) -> Result<Declaration, Refusal> {
        let config: Fields = serde_json::from_value(config.clone()).expect("a configuration");
        let parameters: SimulationParameters = serde_json::from_value(parameters.clone()).expect("parameters");
        DhwStorageTwin::declare(&config, &parameters)
    }

    /// The declaration of the example's untouched configuration and parameters.
    fn example_declaration() -> Declaration {
        let example = example_json();
        declare_with(&example["config"], &example["simulation_parameters"]).expect("declares")
    }

    /// The symbol of a declared unit's member name, from the one place this crate states units.
    fn symbol_of(member_name: &str) -> &'static str {
        [Unit::Celsius, Unit::Liter, Unit::KgPerSec, Unit::WattHour, Unit::Watt]
            .into_iter()
            .find(|unit| unit.member_name() == member_name)
            .expect("a declared unit")
            .symbol()
    }

    /// Catches a declaration whose port order or names drift from the step's bindings, a unit symbol that no longer
    /// belongs to its member, or a declaration that wrongly changes with the installation location or the resolution.
    #[test]
    fn the_ports_follow_the_bindings_and_no_configuration_changes_them() {
        let example = example_json();
        let mut declarations = Vec::new();
        for location in ["HEATED_ZONE", "unheated_space", "OUTDOORS"] {
            for seconds_per_timestep in [900, 60] {
                let mut changed = example.clone();
                changed["config"][LOCATION_FIELD] = serde_json::json!(location);
                changed["simulation_parameters"]["seconds_per_timestep"] = serde_json::json!(seconds_per_timestep);
                let declaration =
                    declare_with(&changed["config"], &changed["simulation_parameters"]).expect("declares");

                let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
                let output_names: Vec<&str> =
                    declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
                assert_eq!(input_names.as_slice(), ports::INPUT_PORT_NAMES);
                assert_eq!(output_names.as_slice(), ports::OUTPUT_PORT_NAMES);
                for input in &declaration.inputs {
                    assert_eq!(input.unit_value, symbol_of(&input.unit));
                    assert!(
                        (input.unit == Unit::Celsius.member_name()
                            && input.load_type == LoadType::Temperature.member_name())
                            || (input.unit != Unit::Celsius.member_name()
                                && input.load_type == LoadType::WarmWater.member_name()),
                        "{} is not declared with its quantity's load type",
                        input.field_name
                    );
                }
                for output in &declaration.outputs {
                    assert_eq!(output.unit_value, symbol_of(&output.unit));
                }
                declarations.push(declaration);
            }
        }
        assert!(declarations.windows(2).all(|pair| pair[0] == pair[1]), "the declaration is a class constant");
    }

    /// Catches a mandatory or unwired-coil flag that stops following Python's two charging circuits: the primary
    /// coil's mandatory inputs may stay unwired, the optional secondary coil's are not mandatory.
    #[test]
    fn only_the_primary_coil_may_be_unwired_and_only_the_secondary_coil_is_optional() {
        let primary = [ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR];
        let secondary = [
            ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR,
            ports::WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR,
        ];
        for input in &example_declaration().inputs {
            let name = input.field_name.as_str();
            let is_primary = primary.contains(&name);
            let is_secondary = secondary.contains(&name);
            assert_eq!(input.mandatory, !is_secondary, "{name}");
            assert_eq!(input.allow_unconnected_mandatory, is_primary, "{name}");
        }
    }

    /// Catches an output that loses the energy port of the quantity it publishes, or one that gains a port, a
    /// component type or another class's identity that Python never declares.
    #[test]
    fn the_four_energy_ports_name_the_quantity_of_their_output() {
        let expected = [
            (ports::THERMAL_ENERGY_INCREASE_IN_STORAGE, STORED_CHANGE_PORT),
            (ports::HEAT_TO_HEATED_ZONE_IN_WATT, HEAT_TO_ZONE_PORT),
            (ports::HEAT_LOSS_IN_WATT, HEAT_LOSS_PORT),
            (ports::THERMAL_POWER_CONSUMPTION_DHW, TAP_HEAT_PORT),
        ];
        let declaration = example_declaration();
        for output in &declaration.outputs {
            let name = output.field_name.as_str();
            let port = expected.iter().find(|(port_name, _)| *port_name == name).map(|(_, port)| port);
            assert_eq!(output.energy_port, port.copied().map(EnergyPortSpec::declared), "{name}");
            assert!(output.component_types.is_empty(), "{name}");
            assert!(output.source_component_class.is_none(), "{name}");
        }
        assert_eq!(declaration.outputs.iter().filter(|output| output.energy_port.is_some()).count(), expected.len());
    }

    /// Catches a default connection that names an undeclared target input or an output its source class does not
    /// declare, and a generator that stops supplying a whole coil in Python's creation order.
    #[test]
    fn every_default_connection_reads_a_declared_input_and_an_output_of_its_source_class() {
        let declaration = example_declaration();
        let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        assert_eq!(declaration.default_connections.len(), DEFAULT_CONNECTION_GROUPS.len());
        for group in DEFAULT_CONNECTION_GROUPS {
            let source_class = SOURCE_CLASSES
                .iter()
                .find(|candidate| candidate.class_name == group.source_class)
                .expect("a described source class");
            let connections = declaration.default_connections.get(group.source_class).expect("a connection group");
            assert_eq!(connections.len(), group.connections.len(), "{}", group.source_class);
            for (declared, (source_output, target_input)) in connections.iter().zip(group.connections) {
                assert_eq!(declared.source_output, *source_output);
                assert_eq!(declared.target_input, *target_input);
                assert!(input_names.contains(&declared.target_input.as_str()), "{}", declared.target_input);
                assert!(
                    source_class.outputs.contains(&declared.source_output.as_str()),
                    "{} declares no {}",
                    group.source_class,
                    declared.source_output
                );
            }
        }

        let primary = [ports::WATER_TEMPERATURE_FROM_HEAT_GENERATOR, ports::WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR];
        let secondary = [
            ports::WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR,
            ports::WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR,
        ];
        for (class_name, coil) in [
            (source::MORE_ADVANCED_HEAT_PUMP, primary),
            (source::GENERIC_BOILER, primary),
            (source::DISTRICT_HEATING, primary),
            (source::ELECTRIC_HEATING, primary),
            (source::SOLAR_THERMAL_SYSTEM, secondary),
        ] {
            let targets: Vec<&str> = declaration.default_connections[class_name]
                .iter()
                .map(|connection| connection.target_input.as_str())
                .collect();
            assert_eq!(targets.as_slice(), coil, "{class_name}");
        }
    }

    /// Catches the tank being described as a dynamic component or an aggregator: it declares neither feeds nor
    /// channels nor signals, and reads participants by class with no carrier check.
    #[test]
    fn the_tank_declares_no_dynamic_parts() {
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
    }

    /// Catches a configuration whose refusal loses Python's exception class: unresolved sizable fields, an unknown
    /// location spelling, a tank without water and constants the node step cannot integrate with.
    #[test]
    fn a_configuration_python_refuses_keeps_its_exception_class() {
        let example = example_json();
        let parameters = example["simulation_parameters"].clone();
        let base_config = example["config"].clone();
        let mut cases: Vec<(&str, Value, Value, &str)> = Vec::new();

        let mut auto_volume = base_config.clone();
        auto_volume[VOLUME_FIELD] = serde_json::json!(AUTO_WIRE_SPELLING);
        cases.push(("an AUTO volume", auto_volume, parameters.clone(), "ConfigSizingError"));

        let mut none_volume = base_config.clone();
        none_volume[VOLUME_FIELD] = serde_json::json!(null);
        cases.push(("a null volume", none_volume, parameters.clone(), "ConfigSizingError"));

        let mut auto_location = base_config.clone();
        auto_location[LOCATION_FIELD] = serde_json::json!(AUTO_WIRE_SPELLING);
        cases.push(("an AUTO location", auto_location, parameters.clone(), "ConfigSizingError"));

        let mut blank_location = base_config.clone();
        blank_location[LOCATION_FIELD] = serde_json::json!("   ");
        cases.push(("a blank location", blank_location, parameters.clone(), "ConfigSizingError"));

        let mut missing_location = base_config.clone();
        missing_location.as_object_mut().expect("a config object").remove(LOCATION_FIELD);
        cases.push(("a missing location", missing_location, parameters.clone(), "ConfigSizingError"));

        let mut unknown_location = base_config.clone();
        unknown_location[LOCATION_FIELD] = serde_json::json!("cellar");
        cases.push(("an unknown location", unknown_location, parameters.clone(), "ValueError"));

        let mut no_water = base_config.clone();
        no_water[VOLUME_FIELD] = serde_json::json!(0.0);
        cases.push(("a tank without water", no_water, parameters.clone(), "ValueError"));

        let mut negative_loss = base_config.clone();
        negative_loss["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"] = serde_json::json!(-0.36);
        cases.push((
            "a negative loss coefficient",
            negative_loss,
            parameters.clone(),
            "NegativeHeatLossCoefficientError",
        ));

        let mut zero_step = parameters.clone();
        zero_step["seconds_per_timestep"] = serde_json::json!(0);
        cases.push(("a zero step length", base_config, zero_step, "NonPositiveTimestepError"));

        for (label, config, parameters, class_name) in cases {
            let error = declare_with(&config, &parameters).expect_err(label);
            assert_eq!(error.class_name, class_name, "{label}: {error}");
        }
    }
}
