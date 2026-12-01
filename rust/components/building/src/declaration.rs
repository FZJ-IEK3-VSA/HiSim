//! `Building.__init__`: the ports, static default connections, channel and feed rule it declares, from its realized
//! configuration and the run's parameters alone (`tests/rust_references/declarations.py`'s `declaration_of`).
//!
//! Every port name is a constant of [`crate::ports`]; every load type, unit, energy port and tag is named by a
//! member or constructor of the shared crate. The declaration holds the *named* ports only: the inputs the wiring
//! grows for the device-heat channel arrive through the channel and the [`FeedRule`], never through `inputs`.
//! The building has no registered feed by participant class and publishes no dispatch signal; its one channel
//! forbids dispatch.

use std::collections::BTreeMap;

use hisim_component::declaration::{
    Declaration, DeclaredChannel, DeclaredInput, DeclaredOutput, DefaultConnection, FeedRule,
};
use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::Refusal;

use crate::dynamic_component::{
    channel_tag_names, dispatch_tag_names, get_channel, DynamicConnectionChannel, CHANNELS, DEVICE_HEAT_CHANNEL,
};
use crate::energy_ports::{
    EnergyPortSpec, HEAT_RELEASED_INTO_THE_HEATED_ZONE, ROOM_HEAT_LOSS_PORT, SOLAR_GAIN_PORT, STORED_ROOM_HEAT_PORT,
};
use crate::ports;

/// `Building.get_classname`.
const CLASS_NAME: &str = "Building";
/// `Building.get_full_classname`.
const FULL_CLASS_NAME: &str = "hisim.components.building.building.Building";
/// `ComponentKinds.of(Building).__name__`: the class inherits `cp.PhysicsComponent` beside `DynamicComponent`.
const KIND: &str = "PhysicsComponent";

/// `Weather.get_classname`, the source of the eight weather connections.
pub(crate) const WEATHER_CLASS: &str = "Weather";
/// `UtspLpgConnector.get_classname`, the source of the occupancy's two gains.
pub(crate) const UTSP_CLASS: &str = "UtspLpgConnector";
/// `HeatDistribution.get_classname`, the source of the distribution system's three connections.
pub(crate) const HEAT_DISTRIBUTION_CLASS: &str = "HeatDistribution";
/// `ElectricHeating.get_classname`, the source of the electric heater's two connections.
pub(crate) const ELECTRIC_HEATING_CLASS: &str = "ElectricHeating";
/// `L2GenericEnergyManagementSystem.get_classname`, the source of the setpoint modifier.
pub(crate) const EMS_CLASS: &str = "L2GenericEnergyManagementSystem";

/// `HeatDistribution.HeatDeliveredInWatt`, the heat the zone receives.
pub(crate) const HEAT_DELIVERED_IN_WATT: &str = "HeatDeliveredInWatt";
/// `HeatDistribution.HeatDrawnForCoolingInWatt`, the heat a cooling device removes.
pub(crate) const HEAT_DRAWN_FOR_COOLING_IN_WATT: &str = "HeatDrawnForCoolingInWatt";
/// `ElectricHeating.ThermalOutputShPower`, its one space-heating output.
pub(crate) const THERMAL_OUTPUT_SH_POWER: &str = "ThermalOutputShPower";

/// The fifteen named inputs of `Building.__init__`, in the order its `add_input` calls create them.
fn inputs() -> Vec<DeclaredInput> {
    vec![
        DeclaredInput::new(ports::THERMAL_POWER_DELIVERED, LoadTypes::Heating, Units::Watt, false),
        DeclaredInput::new(ports::THERMAL_POWER_CHP, LoadTypes::Heating, Units::Watt, false),
        DeclaredInput::new(ports::HEAT_RECEIVED_IN_WATT, LoadTypes::Heating, Units::Watt, false),
        DeclaredInput::new(ports::HEAT_REMOVED_BY_COOLING_IN_WATT, LoadTypes::Cooling, Units::Watt, false),
        DeclaredInput::new(ports::ALTITUDE, LoadTypes::Any, Units::Degrees, true),
        DeclaredInput::new(ports::AZIMUTH, LoadTypes::Any, Units::Degrees, true),
        DeclaredInput::new(ports::APPARENT_ZENITH, LoadTypes::Any, Units::Degrees, true),
        DeclaredInput::new(ports::DIRECT_NORMAL_IRRADIANCE, LoadTypes::Irradiance, Units::WattPerSquareMeter, true),
        DeclaredInput::new(
            ports::DIRECT_NORMAL_IRRADIANCE_EXTRA,
            LoadTypes::Irradiance,
            Units::WattPerSquareMeter,
            true,
        ),
        DeclaredInput::new(
            ports::DIFFUSE_HORIZONTAL_IRRADIANCE,
            LoadTypes::Irradiance,
            Units::WattPerSquareMeter,
            true,
        ),
        DeclaredInput::new(ports::GLOBAL_HORIZONTAL_IRRADIANCE, LoadTypes::Irradiance, Units::WattPerSquareMeter, true),
        DeclaredInput::new(ports::TEMPERATURE_OUTSIDE, LoadTypes::Temperature, Units::Celsius, true),
        DeclaredInput::new(ports::HEATING_BY_RESIDENTS, LoadTypes::Heating, Units::Watt, false),
        DeclaredInput::new(ports::HEATING_BY_DEVICES, LoadTypes::Heating, Units::Watt, false),
        DeclaredInput::new(
            ports::BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN,
            LoadTypes::Temperature,
            Units::Kelvin,
            false,
        ),
    ]
}

/// The nineteen outputs of `Building.__init__` and the five of `add_energy_port_outputs`, in creation order.
///
/// The shared constructor gives every output no dynamic participant, no component type and no energy port; the six
/// quantities of the balance add their port through [`crate::energy_ports`].
fn outputs() -> Vec<DeclaredOutput> {
    let output = |name: &str, load_type: LoadTypes, unit: Units| DeclaredOutput::new(name, load_type, unit);
    vec![
        output(ports::TEMPERATURE_MEAN_THERMAL_MASS, LoadTypes::Temperature, Units::Celsius),
        output(ports::TEMPERATURE_INTERNAL_SURFACE, LoadTypes::Temperature, Units::Celsius),
        output(ports::TEMPERATURE_INDOOR_AIR, LoadTypes::Temperature, Units::Celsius),
        output(ports::TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS, LoadTypes::Temperature, Units::Celsius),
        output(ports::TOTAL_THERMAL_POWER_TO_RESIDENCE, LoadTypes::Heating, Units::Watt),
        output(ports::SOLAR_GAIN_THROUGH_WINDOWS, LoadTypes::Heating, Units::Watt)
            .with_energy_port(SOLAR_GAIN_PORT.declaration()),
        output(ports::INTERNAL_HEAT_GAINS_FROM_OCCUPANCY, LoadTypes::Heating, Units::Watt),
        output(ports::THEORETICAL_THERMAL_BUILDING_DEMAND, LoadTypes::Heating, Units::Watt),
        output(ports::THEORETICAL_THERMAL_ENERGY_BUILDING_DEMAND, LoadTypes::Heating, Units::WattHour),
        output(ports::THEORETICAL_HEATING_DEMAND, LoadTypes::Heating, Units::Watt),
        output(ports::THEORETICAL_HEATING_ENERGY_DEMAND, LoadTypes::Heating, Units::WattHour),
        output(ports::THEORETICAL_COOLING_DEMAND, LoadTypes::Cooling, Units::Watt),
        output(ports::THEORETICAL_COOLING_ENERGY_DEMAND, LoadTypes::Cooling, Units::WattHour),
        output(ports::HEAT_FLUX_TO_THERMAL_MASS, LoadTypes::Heating, Units::Watt),
        output(ports::HEAT_FLUX_TO_INTERNAL_SURFACE, LoadTypes::Heating, Units::Watt),
        output(ports::TOTAL_THERMAL_MASS_HEAT_FLUX, LoadTypes::Heating, Units::Watt),
        output(ports::OPEN_WINDOW, LoadTypes::Any, Units::Timesteps),
        output(ports::TEMPERATURE_UNHEATED_CELLAR_IN_CELSIUS, LoadTypes::Temperature, Units::Celsius),
        output(ports::HEAT_RELEASED_BY_DEVICES_IN_WATT, LoadTypes::Heating, Units::Watt),
        output(ports::VENTILATION_LOSS_IN_WATT, LoadTypes::Heating, Units::Watt)
            .with_energy_port(ROOM_HEAT_LOSS_PORT.declaration()),
        output(ports::TRANSMISSION_LOSS_WINDOWS_AND_DOORS_IN_WATT, LoadTypes::Heating, Units::Watt)
            .with_energy_port(ROOM_HEAT_LOSS_PORT.declaration()),
        output(ports::TRANSMISSION_LOSS_OPAQUE_IN_WATT, LoadTypes::Heating, Units::Watt)
            .with_energy_port(ROOM_HEAT_LOSS_PORT.declaration()),
        output(ports::GAINS_LOST_THROUGH_WINDOWS_IN_WATT, LoadTypes::Heating, Units::Watt)
            .with_energy_port(ROOM_HEAT_LOSS_PORT.declaration()),
        output(ports::THERMAL_MASS_STORED_ENERGY_INCREASE_IN_WATT_HOUR, LoadTypes::Heating, Units::WattHour)
            .with_energy_port(STORED_ROOM_HEAT_PORT.declaration()),
    ]
}

/// One list of `ComponentConnection`s, in the order its `get_default_connections_from_*` builds them.
fn connections(entries: &[(&str, &str)]) -> Vec<DefaultConnection> {
    entries
        .iter()
        .map(|(source_output, target_input)| DefaultConnection {
            source_output: (*source_output).to_string(),
            target_input: (*target_input).to_string(),
        })
        .collect()
}

/// The five `add_default_connections` of `Building.__init__`, keyed by the source's class name.
fn default_connections() -> BTreeMap<String, Vec<DefaultConnection>> {
    BTreeMap::from([
        (
            WEATHER_CLASS.to_string(),
            connections(&[
                (ports::ALTITUDE, ports::ALTITUDE),
                (ports::AZIMUTH, ports::AZIMUTH),
                (ports::APPARENT_ZENITH, ports::APPARENT_ZENITH),
                (ports::DIRECT_NORMAL_IRRADIANCE, ports::DIRECT_NORMAL_IRRADIANCE),
                (ports::DIRECT_NORMAL_IRRADIANCE_EXTRA, ports::DIRECT_NORMAL_IRRADIANCE_EXTRA),
                (ports::DIFFUSE_HORIZONTAL_IRRADIANCE, ports::DIFFUSE_HORIZONTAL_IRRADIANCE),
                (ports::GLOBAL_HORIZONTAL_IRRADIANCE, ports::GLOBAL_HORIZONTAL_IRRADIANCE),
                (ports::TEMPERATURE_OUTSIDE, ports::TEMPERATURE_OUTSIDE),
            ]),
        ),
        (
            UTSP_CLASS.to_string(),
            connections(&[
                (ports::HEATING_BY_RESIDENTS, ports::HEATING_BY_RESIDENTS),
                (ports::HEATING_BY_DEVICES, ports::HEATING_BY_DEVICES),
            ]),
        ),
        (
            HEAT_DISTRIBUTION_CLASS.to_string(),
            connections(&[
                (ports::THERMAL_POWER_DELIVERED, ports::THERMAL_POWER_DELIVERED),
                (HEAT_DELIVERED_IN_WATT, ports::HEAT_RECEIVED_IN_WATT),
                (HEAT_DRAWN_FOR_COOLING_IN_WATT, ports::HEAT_REMOVED_BY_COOLING_IN_WATT),
            ]),
        ),
        (
            ELECTRIC_HEATING_CLASS.to_string(),
            connections(&[
                (THERMAL_OUTPUT_SH_POWER, ports::THERMAL_POWER_DELIVERED),
                (THERMAL_OUTPUT_SH_POWER, ports::HEAT_RECEIVED_IN_WATT),
            ]),
        ),
        (
            EMS_CLASS.to_string(),
            connections(&[(
                ports::BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN,
                ports::BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN,
            )]),
        ),
    ])
}

/// One `DynamicConnectionChannel`, as `tests/rust_references/constructed_system.py`'s `channel_entry` writes it.
fn declared_channel(channel: &DynamicConnectionChannel) -> DeclaredChannel {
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

/// What a constructed `Building` declares, before the wiring grows any port.
///
/// # Errors
/// A `ChannelDeclarationError` if the class no longer declares its device-heat channel, as Python's `get_channel`
/// refuses a key no channel carries.
pub fn declaration() -> Result<Declaration, Refusal> {
    let channel = get_channel(DEVICE_HEAT_CHANNEL)?;
    Ok(Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: inputs(),
        outputs: outputs(),
        default_connections: default_connections(),
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::HeatReleasedIntoTheHeatedZone {
            energy_port: HEAT_RELEASED_INTO_THE_HEATED_ZONE.declaration(),
            tags: channel_tag_names(channel),
            channel_energy_port: channel.energy_port.map(EnergyPortSpec::declaration),
        },
        aggregator: true,
        channels: CHANNELS.iter().map(declared_channel).collect(),
        published_signals: Vec::new(),
        carrier_check: None,
    })
}
