//! `L2GenericEnergyManagementSystem.__init__`: what the constructor declares, from its realized configuration and the
//! run's simulation parameters alone (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead 4fhq.72).
//!
//! Python's `__init__` adds two optional electricity inputs and eight outputs, then describes eight lists of dynamic
//! default connections. Describing a feed creates no port: the inputs that measure a participant and the dispatch
//! outputs that steer it are grown later, by `connect_with_dynamic_connections_list`, only for participant classes a
//! system actually built. So the declaration holds the named ports, the [`FeedRule::ByClass`] registry of feeds by
//! participant class and the ten `CHANNELS` that make the controller an aggregator, and no published signal or grown
//! port. `Component.__init__` and `DynamicComponent.__init__` add no port and no static default connection; the class
//! inherits `DynamicComponent.resolve_dynamic_connections` and `default_connections_for`, so it has no carrier check
//! and reads a participant by its class alone.
//!
//! The configuration's strategy, offsets, peak-shaving limit, identity and the run's step length decide no port, no
//! feed and no channel: every realized configuration declares the same class-level interface. They are read here only
//! because Python's `__init__` reads them, so a configuration it refuses cannot declare a system.
//!
//! Every port name is a constant of [`crate::ports`]; every load type, unit, tag and dispatch rule is named by a
//! member of the shared crate's enums. A source class's name and output field name are spelled once in `mod source`.

use std::collections::BTreeMap;

use hisim_component::declaration::{
    Declaration, DeclaredChannel, DeclaredFeed, DeclaredInput, DeclaredOutput, FeedRule,
};
use hisim_component::loadtypes::{ComponentType, InandOutputType, LoadTypes, Units};
use hisim_component::{Fields, Refusal, SimulationParameters};

use crate::controller_l2_energy_management_system::EmsConfig;
use crate::dynamic_component::{channel_tag_names, dispatch_tag_names, Channel, CHANNELS, MONITORED_ONLY_WEIGHT};
use crate::ports;

/// `L2GenericEnergyManagementSystem.get_classname()`: the class's `__name__`.
const CLASS_NAME: &str = "L2GenericEnergyManagementSystem";
/// `L2GenericEnergyManagementSystem.get_full_classname()`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str = "hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem";
/// `ComponentKinds.of(L2GenericEnergyManagementSystem).__name__`: the class inherits `cp.L2ControllerComponent`
/// beside `DynamicComponent`, and no other kind base.
const KIND: &str = "L2ControllerComponent";

/// The source classes and output field names of the eight `get_default_connections_from_*` methods of Python's
/// `__init__`, each spelled once. The class names are `get_classname()` and the outputs are the class attributes a
/// `DynamicComponentConnection` reads.
mod source {
    /// `UtspLpgConnector.get_classname()`.
    pub const UTSP_LPG_CONNECTOR: &str = "UtspLpgConnector";
    /// `UtspLpgConnector.ElectricalPowerConsumption`.
    pub const UTSP_ELECTRICAL_POWER_CONSUMPTION: &str = "ElectricalPowerConsumption";

    /// `PVSystem.get_classname()`.
    pub const PV_SYSTEM: &str = "PVSystem";
    /// `PVSystem.ElectricityOutput`.
    pub const PV_ELECTRICITY_OUTPUT: &str = "ElectricityOutput";

    /// `MoreAdvancedHeatPumpHPLib.get_classname()`.
    pub const MORE_ADVANCED_HEAT_PUMP: &str = "MoreAdvancedHeatPumpHPLib";
    /// `MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH`.
    pub const HEAT_PUMP_ELECTRICAL_INPUT_SH: &str = "ElectricalInputPowerSH";
    /// `MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW`.
    pub const HEAT_PUMP_ELECTRICAL_INPUT_DHW: &str = "ElectricalInputPowerDHW";
    /// `MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt`.
    pub const HEAT_PUMP_FULL_LOAD_SPACE_HEATING: &str = "ElectricalPowerAtFullLoadSpaceHeatingInWatt";
    /// `MoreAdvancedHeatPumpHPLib.ElectricalPowerAtMinimumLoadSpaceHeatingInWatt`.
    pub const HEAT_PUMP_MINIMUM_LOAD_SPACE_HEATING: &str = "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt";

    /// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname()`.
    pub const HEAT_PUMP_CONTROLLER_SH: &str = "MoreAdvancedHeatPumpHPLibControllerSpaceHeating";
    /// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.OwnNeedElectricalPowerInWatt`.
    pub const CONTROLLER_OWN_NEED_ELECTRICAL_POWER: &str = "OwnNeedElectricalPowerInWatt";

    /// `MoreAdvancedHeatPumpHPLibControllerDHW.get_classname()`.
    pub const HEAT_PUMP_CONTROLLER_DHW: &str = "MoreAdvancedHeatPumpHPLibControllerDHW";
    /// `MoreAdvancedHeatPumpHPLibControllerDHW.ChargesWithoutRaise`.
    pub const CONTROLLER_CHARGES_WITHOUT_RAISE: &str = "ChargesWithoutRaise";

    /// `Battery.get_classname()`.
    pub const BATTERY: &str = "Battery";
    /// `Battery.AcBatteryPowerUsed`.
    pub const BATTERY_AC_POWER_USED: &str = "AcBatteryPowerUsed";
    /// `Battery.MaximumChargingPowerInWatt`.
    pub const BATTERY_MAXIMUM_CHARGING_POWER: &str = "MaximumChargingPowerInWatt";
    /// `Battery.MinimumChargingPowerInWatt`.
    pub const BATTERY_MINIMUM_CHARGING_POWER: &str = "MinimumChargingPowerInWatt";

    /// `ElectricHeating.get_classname()`.
    pub const ELECTRIC_HEATING: &str = "ElectricHeating";
    /// `ElectricHeating.ElectricOutputShPower`.
    pub const HEATER_ELECTRIC_OUTPUT_SH: &str = "ElectricOutputShPower";
    /// `ElectricHeating.ElectricOutputDhwPower`.
    pub const HEATER_ELECTRIC_OUTPUT_DHW: &str = "ElectricOutputDhwPower";

    /// `SolarThermalSystem.get_classname()`.
    pub const SOLAR_THERMAL_SYSTEM: &str = "SolarThermalSystem";
    /// `SolarThermalSystem.ElectricityConsumptionOutput`.
    pub const SOLAR_THERMAL_ELECTRICITY_CONSUMPTION: &str = "ElectricityConsumptionOutput";
}

/// `L2GenericEnergyManagementSystem.DEFAULT_WEIGHTS`: the rank of each kind the controller dispatches to, lowest
/// first. 999 (`MONITORED_ONLY_WEIGHT`) is never a rank; it marks a participant the controller only measures.
const DEFAULT_WEIGHTS: &[(ComponentType, i64)] = &[
    (ComponentType::Residents, 1),
    (ComponentType::HeatPumpBuilding, 2),
    (ComponentType::ElectricHeatingSh, 2),
    (ComponentType::HeatPumpDhw, 3),
    (ComponentType::ElectricHeatingDhw, 3),
    (ComponentType::SolarThermalSystem, 4),
    (ComponentType::Battery, 6),
];

/// What a `DynamicComponentConnection`'s `source_weight` is: either the rank of the participant's kind in
/// `DEFAULT_WEIGHTS`, or the monitored-only weight of a measurement that is never dispatched to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum FeedWeight {
    /// `self.DEFAULT_WEIGHTS[lt.ComponentType.<kind>]`.
    Rank(ComponentType),
    /// `DynamicConnectionChannel.MONITORED_ONLY_WEIGHT`.
    Monitored,
}

impl FeedWeight {
    /// Python's dictionary lookup: a kind with no rank is a `KeyError`, as a declaration of a feed it cannot rank
    /// would be.
    ///
    /// # Errors
    /// A `KeyError` refusal for a component type that has no default weight.
    fn value(self) -> Result<i64, Refusal> {
        match self {
            Self::Monitored => Ok(MONITORED_ONLY_WEIGHT),
            Self::Rank(kind) => DEFAULT_WEIGHTS
                .iter()
                .find(|(member, _)| *member == kind)
                .map(|(_, rank)| *rank)
                .ok_or_else(|| Refusal::new("KeyError", kind.qualified_name().to_string())),
        }
    }
}

/// One `DynamicComponentConnection` of a `get_default_connections_from_*` list, before it is bound to a participant.
#[derive(Debug, Clone, Copy)]
struct FeedSpec {
    /// `source_class_name`, the class's `get_classname()`.
    source_class_name: &'static str,
    /// `source_component_field_name`, the output of the participant the feed reads.
    source_output: &'static str,
    /// `source_tags`, in Python's order.
    tags: &'static [&'static str],
    /// `source_weight`.
    weight: FeedWeight,
    /// `source_load_type`.
    load_type: LoadTypes,
    /// `source_unit`.
    unit: Units,
}

/// The tag of a feed's first element: the participant's `ComponentType`, then the flow's `InandOutputType`.
macro_rules! tags {
    ($kind:expr, $flow:expr) => {
        &[$kind.qualified_name(), $flow.qualified_name()]
    };
}

/// The eight `add_dynamic_default_connections` calls of `__init__`, in their order, each list in its order.
///
/// Describing a feed creates no port. The `target_output` a steered participant asks for and the
/// `allow_unconnected_mandatory` flag of the heat pump's DHW feed belong to the wiring that grows the ports later,
/// not to what the constructor declares.
const DEFAULT_FEEDS: &[FeedSpec] = &[
    FeedSpec {
        source_class_name: source::UTSP_LPG_CONNECTOR,
        source_output: source::UTSP_ELECTRICAL_POWER_CONSUMPTION,
        tags: tags!(ComponentType::Residents, InandOutputType::ElectricityConsumptionEmsControlled),
        weight: FeedWeight::Rank(ComponentType::Residents),
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::PV_SYSTEM,
        source_output: source::PV_ELECTRICITY_OUTPUT,
        tags: tags!(ComponentType::Pv, InandOutputType::ElectricityProduction),
        weight: FeedWeight::Monitored,
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::MORE_ADVANCED_HEAT_PUMP,
        source_output: source::HEAT_PUMP_ELECTRICAL_INPUT_SH,
        tags: tags!(ComponentType::HeatPumpBuilding, InandOutputType::ElectricityConsumptionEmsControlled),
        weight: FeedWeight::Rank(ComponentType::HeatPumpBuilding),
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::MORE_ADVANCED_HEAT_PUMP,
        source_output: source::HEAT_PUMP_ELECTRICAL_INPUT_DHW,
        tags: tags!(ComponentType::HeatPumpDhw, InandOutputType::ElectricityConsumptionEmsControlled),
        weight: FeedWeight::Rank(ComponentType::HeatPumpDhw),
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::MORE_ADVANCED_HEAT_PUMP,
        source_output: source::HEAT_PUMP_FULL_LOAD_SPACE_HEATING,
        tags: tags!(ComponentType::HeatPumpBuilding, InandOutputType::FullLoadElectricity),
        weight: FeedWeight::Monitored,
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::MORE_ADVANCED_HEAT_PUMP,
        source_output: source::HEAT_PUMP_MINIMUM_LOAD_SPACE_HEATING,
        tags: tags!(ComponentType::HeatPumpBuilding, InandOutputType::MinimumLoadElectricity),
        weight: FeedWeight::Monitored,
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::HEAT_PUMP_CONTROLLER_SH,
        source_output: source::CONTROLLER_OWN_NEED_ELECTRICAL_POWER,
        tags: tags!(ComponentType::HeatPumpBuilding, InandOutputType::OwnNeedElectricity),
        weight: FeedWeight::Monitored,
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::HEAT_PUMP_CONTROLLER_DHW,
        source_output: source::CONTROLLER_CHARGES_WITHOUT_RAISE,
        tags: tags!(ComponentType::HeatPumpDhw, InandOutputType::OwnNeedCharge),
        weight: FeedWeight::Monitored,
        load_type: LoadTypes::Any,
        unit: Units::Binary,
    },
    FeedSpec {
        source_class_name: source::BATTERY,
        source_output: source::BATTERY_AC_POWER_USED,
        tags: tags!(ComponentType::Battery, InandOutputType::ElectricityConsumptionEmsControlled),
        weight: FeedWeight::Rank(ComponentType::Battery),
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::BATTERY,
        source_output: source::BATTERY_MAXIMUM_CHARGING_POWER,
        tags: tags!(ComponentType::Battery, InandOutputType::MaximumChargingPower),
        weight: FeedWeight::Monitored,
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::BATTERY,
        source_output: source::BATTERY_MINIMUM_CHARGING_POWER,
        tags: tags!(ComponentType::Battery, InandOutputType::MinimumChargingPower),
        weight: FeedWeight::Monitored,
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::ELECTRIC_HEATING,
        source_output: source::HEATER_ELECTRIC_OUTPUT_SH,
        tags: tags!(ComponentType::ElectricHeatingSh, InandOutputType::ElectricityConsumptionEmsControlled),
        weight: FeedWeight::Rank(ComponentType::ElectricHeatingSh),
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::ELECTRIC_HEATING,
        source_output: source::HEATER_ELECTRIC_OUTPUT_DHW,
        tags: tags!(ComponentType::ElectricHeatingDhw, InandOutputType::ElectricityConsumptionEmsControlled),
        weight: FeedWeight::Rank(ComponentType::ElectricHeatingDhw),
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
    FeedSpec {
        source_class_name: source::SOLAR_THERMAL_SYSTEM,
        source_output: source::SOLAR_THERMAL_ELECTRICITY_CONSUMPTION,
        tags: tags!(ComponentType::SolarThermalSystem, InandOutputType::ElectricityConsumptionEmsControlled),
        weight: FeedWeight::Rank(ComponentType::SolarThermalSystem),
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
    },
];

/// The two `add_input` calls of `L2GenericEnergyManagementSystem.__init__`, in Python's order.
fn declared_inputs() -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(ports::ELECTRICITY_TO_ELECTROLYZER_UNUSED, LoadTypes::Electricity, Units::Watt, false),
        DeclaredInput::new(ports::ELECTRICITY_TO_BUILDING_FROM_DISTRICT, LoadTypes::Electricity, Units::Watt, false),
    ]
}

/// The eight `add_output` calls of `L2GenericEnergyManagementSystem.__init__`, in Python's order.
///
/// A controller decides but moves no energy, so none of its outputs declares an energy port; none carries a
/// `ComponentType` postprocessing flag or stands for a dynamic participant.
fn declared_outputs() -> Vec<DeclaredOutput> {
    vec![
        DeclaredOutput::new(ports::TOTAL_ELECTRICITY_TO_OR_FROM_GRID, LoadTypes::Electricity, Units::Watt),
        DeclaredOutput::new(ports::TOTAL_ELECTRICITY_CONSUMPTION, LoadTypes::Electricity, Units::Watt),
        DeclaredOutput::new(ports::BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN, LoadTypes::Temperature, Units::Kelvin),
        DeclaredOutput::new(
            ports::DOMESTIC_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER,
            LoadTypes::Temperature,
            Units::Celsius,
        ),
        DeclaredOutput::new(
            ports::SPACE_HEATING_WATER_STORAGE_TEMPERATURE_MODIFIER,
            LoadTypes::Temperature,
            Units::Celsius,
        ),
        DeclaredOutput::new(ports::PEAK_SHAVING_STATUS, LoadTypes::Any, Units::Any),
        DeclaredOutput::new(
            ports::ELECTRICITY_TO_BUILDING_FROM_DISTRICT_EMS_OUTPUT,
            LoadTypes::Electricity,
            Units::Watt,
        ),
        DeclaredOutput::new(ports::HEAT_PUMP_ELECTRICAL_POWER_TARGET_IN_WATT, LoadTypes::Electricity, Units::Watt),
    ]
}

/// `dynamic_default_connections`: the registry `add_dynamic_default_connections` fills, by participant class.
///
/// No feed declares an energy port: the controller measures and dispatches electricity, it does not receive energy
/// from a participant. A feed's `allow_unconnected_mandatory` flag and its `target_output` are not part of a
/// declared feed; the wiring reads them when it grows the ports.
///
/// # Errors
/// A `KeyError` refusal if a feed asks for the rank of a component type `DEFAULT_WEIGHTS` does not hold.
fn declared_default_feeds() -> Result<BTreeMap<String, Vec<DeclaredFeed>>, Refusal> {
    let mut by_class: BTreeMap<String, Vec<DeclaredFeed>> = BTreeMap::new();
    for spec in DEFAULT_FEEDS {
        by_class.entry(spec.source_class_name.to_string()).or_default().push(DeclaredFeed {
            source_class_name: spec.source_class_name.to_string(),
            source_output: spec.source_output.to_string(),
            tags: spec.tags.iter().map(|tag| (*tag).to_string()).collect(),
            weight: spec.weight.value()?,
            load_type: spec.load_type.name().to_string(),
            unit: spec.unit.name().to_string(),
            energy_port: None,
        });
    }
    Ok(by_class)
}

/// One `DynamicConnectionChannel`, as `tests/rust_references/constructed_system.py`'s `channel_entry` writes it.
fn declared_channel(channel: &Channel) -> DeclaredChannel {
    DeclaredChannel {
        key: channel.key.to_string(),
        tags: channel_tag_names(channel),
        load_type: channel.load_type.name().to_string(),
        unit: channel.unit.name().to_string(),
        unit_value: channel.unit.value().to_string(),
        dispatch: channel.dispatch.name().to_string(),
        dispatch_tags: dispatch_tag_names(channel),
    }
}

/// What a constructed `L2GenericEnergyManagementSystem` declares, before the wiring grows any port.
///
/// The class declares `CHANNELS` and inherits `DynamicComponent.resolve_dynamic_connections`, so it is an
/// aggregator. It inherits `default_connections_for` too, so [`FeedRule::ByClass`] describes its feeds; it overrides
/// no resolution hook, so it has no carrier check. `my_component_outputs` is empty until a feed grows a dispatch
/// output, so it publishes no signal yet.
///
/// # Errors
/// A `KeyError` refusal for a feed whose participant kind has no default weight.
fn declared() -> Result<Declaration, Refusal> {
    Ok(Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: declared_inputs(),
        outputs: declared_outputs(),
        default_connections: BTreeMap::new(),
        default_feeds: declared_default_feeds()?,
        feed_rule: FeedRule::ByClass,
        aggregator: true,
        channels: CHANNELS.iter().map(declared_channel).collect(),
        published_signals: Vec::new(),
        carrier_check: None,
    })
}

/// `Component::declare` for [`crate::EmsTwin`]: read the realized configuration, then state the declaration.
///
/// Python's `__init__` reads the component's identity (through `get_component_name`), the strategy, the
/// peak-shaving limit and its three set-temperature offsets; the base `Component.__init__` checks the identity's
/// derived key. [`Fields`] is the one reader of those values, and its readers refuse a missing or mistyped field with
/// Python's `ValueError`; the reader's own validation of a `ComponentID`'s spelling is not repeated here, and no
/// configuration refuses a port. The run's simulation parameters decide nothing this class declares, but a whole
/// component declares from them just as it builds from them.
///
/// # Errors
/// A `ValueError` refusal for a missing or mistyped configuration field, and a `KeyError` for an unranked feed.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let identity = config.fields("component_id")?;
    let _component_name = identity.str("name")?;
    let _config = EmsConfig::from_fields(config)?;
    let _limit_to_shave = config.f64_or_nan("limit_to_shave")?;
    declared()
}

#[cfg(test)]
mod tests {
    use hisim_component::channels::DispatchRule;
    use hisim_component::{Component, Handover, WireEnum};
    use serde_json::{json, Value};

    use super::*;
    use crate::ports::{EmsInputs, EmsOutputs};
    use crate::EmsTwin;

    /// A real whole hand-over of a 900 s energy manager wired to a heat-pump household.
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

    /// The two declared inputs, in the order `__init__` adds them.
    const INPUT_PORT_NAMES: [&str; 2] =
        [ports::ELECTRICITY_TO_ELECTROLYZER_UNUSED, ports::ELECTRICITY_TO_BUILDING_FROM_DISTRICT];

    /// The eight declared outputs, in the order `__init__` adds them and `EmsOutputs::bind` binds them.
    const OUTPUT_PORT_NAMES: [&str; 8] = [
        ports::TOTAL_ELECTRICITY_TO_OR_FROM_GRID,
        ports::TOTAL_ELECTRICITY_CONSUMPTION,
        ports::BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN,
        ports::DOMESTIC_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER,
        ports::SPACE_HEATING_WATER_STORAGE_TEMPERATURE_MODIFIER,
        ports::PEAK_SHAVING_STATUS,
        ports::ELECTRICITY_TO_BUILDING_FROM_DISTRICT_EMS_OUTPUT,
        ports::HEAT_PUMP_ELECTRICAL_POWER_TARGET_IN_WATT,
    ];

    /// The shared `Units` enum's symbol of one of a declared port's member names.
    fn symbol_of(member_name: &str) -> Option<&'static str> {
        Units::from_wire(member_name).map(Units::value)
    }

    /// The named ports are the step's static ports, in Python's order, each with the unit's symbol; a missing or
    /// renamed port would leave the Rust loop with a wire it cannot place, and a wrong unit would mislabel a result.
    #[test]
    fn the_declared_ports_are_the_step_s_static_ports_with_their_unit_symbols() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let handover = Handover::parse(EXAMPLE).expect("parses");
        EmsInputs::bind(&handover).expect("both static inputs bind");
        EmsOutputs::bind(&handover).expect("all eight static outputs bind");

        let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
        assert_eq!(input_names, INPUT_PORT_NAMES);
        for input in &declaration.inputs {
            assert_eq!(input.load_type, LoadTypes::Electricity.name());
            assert_eq!(input.unit, Units::Watt.name());
            assert_eq!(Some(input.unit_value.as_str()), symbol_of(&input.unit));
            assert!(!input.mandatory, "{} is declared with mandatory=False", input.field_name);
            assert!(!input.allow_unconnected_mandatory);
        }

        let output_names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
        assert_eq!(output_names, OUTPUT_PORT_NAMES, "the declaration keeps Python's order");
        for output in &declaration.outputs {
            assert_eq!(Some(output.unit_value.as_str()), symbol_of(&output.unit), "{}", output.field_name);
            assert!(output.source_component_class.is_none(), "no output stands for a participant");
            assert!(output.energy_port.is_none(), "a controller moves no energy");
            assert!(output.component_types().is_empty(), "no output is flagged for postprocessing");
        }
        let temperature = &declaration.outputs[2];
        assert_eq!(temperature.load_type, LoadTypes::Temperature.name());
        assert_eq!(temperature.unit, Units::Kelvin.name());
        let peak_shaving = &declaration.outputs[5];
        assert_eq!(peak_shaving.load_type, LoadTypes::Any.name());
        assert_eq!(peak_shaving.unit, Units::Any.name());
    }

    /// An aggregator's declaration names its class, kind, channels, feed rule and the parts it does not declare.
    #[test]
    fn an_l2_controller_declares_channels_and_no_static_wiring() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.class_name, CLASS_NAME);
        assert_eq!(declaration.full_class_name, FULL_CLASS_NAME);
        assert_eq!(declaration.kind, KIND);
        assert!(declaration.default_connections.is_empty(), "__init__ calls no add_default_connections");
        assert_eq!(declaration.feed_rule, FeedRule::ByClass, "the class inherits default_connections_for");
        assert!(declaration.aggregator, "it declares CHANNELS and resolves feeds");
        assert!(declaration.published_signals.is_empty(), "no feed has grown a dispatch output yet");
        assert!(declaration.carrier_check.is_none(), "only the gas and fuel meters check a carrier");
        assert!(declaration.feeds_from(&declaration, true).is_empty(), "no feed is registered for its own class");
    }

    /// Every channel of `CHANNELS` is declared in order, with its tags and dispatch tags sorted by qualified name,
    /// its unit's symbol and its dispatch rule's member name; a channel that forbids dispatch sends no tag back.
    #[test]
    fn channels_are_declared_in_order_with_sorted_tags_and_their_unit_symbols() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.channels.len(), CHANNELS.len());
        for (entry, channel) in declaration.channels.iter().zip(CHANNELS) {
            assert_eq!(entry.key, channel.key);
            let mut tags = entry.tags.clone();
            tags.sort();
            assert_eq!(entry.tags, tags, "{} writes sorted tag names", channel.key);
            assert_eq!(entry.tags, channel_tag_names(channel));
            let mut dispatch_tags = entry.dispatch_tags.clone();
            dispatch_tags.sort();
            assert_eq!(entry.dispatch_tags, dispatch_tags);
            assert_eq!(entry.dispatch_tags, dispatch_tag_names(channel));
            assert_eq!(entry.load_type, channel.load_type.name());
            assert_eq!(entry.unit, channel.unit.name());
            assert_eq!(entry.unit_value, channel.unit.value());
            assert_eq!(entry.dispatch, channel.dispatch.name());
            if channel.dispatch == DispatchRule::Forbidden {
                assert!(entry.dispatch_tags.is_empty());
            }
        }
        let storage = declaration.channels.iter().find(|entry| entry.key == crate::dynamic_component::STORAGE_CHANNEL);
        let storage = storage.expect("the storage channel");
        assert_eq!(storage.tags[0], ComponentType::Battery.qualified_name());
        assert_eq!(storage.dispatch_tags, [InandOutputType::ElectricityTarget.qualified_name()]);
        let own_charge = declaration
            .channels
            .iter()
            .find(|entry| entry.key == crate::dynamic_component::HOT_WATER_OWN_CHARGE_CHANNEL)
            .expect("the hot-water own-charge channel");
        assert_eq!(own_charge.unit, Units::Binary.name());
        assert_eq!(own_charge.unit_value, Units::Binary.value());
    }

    /// A feed names an output its participant class declares, carries tags of the shared enums that fit one of the
    /// controller's channels, and is ranked by its participant kind or monitored only, in Python's order per class.
    #[test]
    fn every_feed_reads_a_declared_output_on_a_declared_channel_at_its_kind_s_weight() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let feed_count: usize = declaration.default_feeds.values().map(Vec::len).sum();
        assert_eq!(feed_count, DEFAULT_FEEDS.len(), "one feed per described feed, nothing else");
        let mut read_so_far: BTreeMap<&str, usize> = BTreeMap::new();
        for spec in DEFAULT_FEEDS {
            let position = read_so_far.entry(spec.source_class_name).or_insert(0);
            let feeds = &declaration.default_feeds[spec.source_class_name];
            let feed = &feeds[*position];
            *position += 1;
            {
                assert_eq!(feed.source_output, spec.source_output, "{} keeps Python's order", spec.source_class_name);
                assert_eq!(feed.source_class_name, spec.source_class_name);
                assert!(feed.energy_port.is_none(), "the controller receives no energy");
                assert_eq!(feed.load_type, spec.load_type.name(), "{} keeps its load type", feed.source_output);
                assert_eq!(feed.unit, spec.unit.name(), "{} keeps its unit", feed.source_output);
                assert_eq!(
                    feed.tags,
                    spec.tags.iter().map(|tag| (*tag).to_string()).collect::<Vec<_>>(),
                    "{} keeps its tags in Python's order",
                    feed.source_output
                );
                assert_eq!(
                    feed.weight,
                    spec.weight.value().expect("a rank"),
                    "{} keeps its weight",
                    feed.source_output
                );
                let own_charge_signal = feed.tags[1] == InandOutputType::OwnNeedCharge.qualified_name();
                assert_eq!(
                    (feed.load_type.as_str(), feed.unit.as_str()),
                    if own_charge_signal {
                        (LoadTypes::Any.name(), Units::Binary.name())
                    } else {
                        (LoadTypes::Electricity.name(), Units::Watt.name())
                    },
                    "only the hot-water controller's own-charge signal is ANY/BINARY"
                );
                assert!(feed.tags.len() == 2, "a feed carries its participant kind and its flow tag");
                for tag in &feed.tags {
                    let (enumeration, member) = tag.split_once('.').expect("a qualified name");
                    assert!(
                        (enumeration == ComponentType::PYTHON_NAME && ComponentType::from_wire(member).is_some())
                            || (enumeration == InandOutputType::PYTHON_NAME
                                && InandOutputType::from_wire(member).is_some()),
                        "{tag} names a member of a shared enum"
                    );
                }
                assert!(
                    CHANNELS
                        .iter()
                        .any(|channel| channel.tags.iter().all(|tag| feed.tags.iter().any(|own| own == tag))),
                    "{} fits one of the controller's channels",
                    feed.source_output
                );
                match spec.weight {
                    FeedWeight::Monitored => {
                        assert_eq!(feed.weight, MONITORED_ONLY_WEIGHT, "{} is only measured", feed.source_output);
                    }
                    FeedWeight::Rank(kind) => {
                        let (_, rank) =
                            DEFAULT_WEIGHTS.iter().find(|(member, _)| *member == kind).expect("a ranked kind");
                        assert_eq!(feed.weight, *rank, "{} is ranked by its kind", feed.source_output);
                        assert_eq!(
                            feed.tags[0],
                            kind.qualified_name(),
                            "{} is tagged with the kind its rank belongs to",
                            feed.source_output
                        );
                    }
                }
            }
        }
        // The by-class rule reads exactly the registry of the participant's class, from another declaration too.
        let mut battery = declaration.clone();
        battery.class_name = source::BATTERY.to_string();
        assert_eq!(declaration.feeds_from(&battery, false), declaration.default_feeds[source::BATTERY]);
    }

    /// No realized configuration or step length changes a class-level declaration.
    #[test]
    fn the_strategy_offsets_identity_and_resolution_change_no_declaration() {
        let (config, parameters) = example();
        let baseline = EmsTwin::declare(&config, &parameters).expect("declares through the trait");
        let other = config_with(|config| {
            config["component_id"]["name"] = json!("EMS_SecondBuilding");
            config["strategy"] = json!("peak_shaving_from_grid");
            config["limit_to_shave"] = json!(500.0);
            config["building_indoor_temperature_offset_in_kelvin"] = json!(1.5);
            config["domestic_hot_water_storage_temperature_offset_value"] = json!(5.0);
            config["space_heating_water_storage_temperature_offset_value"] = json!(7.5);
        });
        assert_eq!(declared(&other, &parameters), baseline);
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&config, &shorter), baseline);
    }

    /// Every field `__init__` reads is required and typed: a configuration Python could not build a component from
    /// is refused with Python's `ValueError`, and no other configuration is refused.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters) = example();
        let mut refused = Vec::new();
        for field in [
            "component_id",
            "strategy",
            "limit_to_shave",
            "building_indoor_temperature_offset_in_kelvin",
            "domestic_hot_water_storage_temperature_offset_value",
            "space_heating_water_storage_temperature_offset_value",
        ] {
            refused.push(config_with(|config| {
                config.as_object_mut().expect("an object").remove(field);
            }));
        }
        for field in ["limit_to_shave", "building_indoor_temperature_offset_in_kelvin"] {
            refused.push(config_with(|config| config[field] = json!("not a number")));
        }
        refused.push(config_with(|config| config["strategy"] = json!(17)));
        refused.push(config_with(|config| config["component_id"] = json!("not an identity")));
        refused.push(config_with(|config| config["component_id"]["name"] = json!(17)));
        for config in &refused {
            let error = declare(config, &parameters).expect_err("a refused configuration");
            assert_eq!(error.class_name, "ValueError", "{error}");
        }
    }
}
