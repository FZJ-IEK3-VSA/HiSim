//! The ports of `Battery` (`hisim/components/advanced_battery_bslib.py`), bound to their positions in the hand-over's
//! input and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. The battery always declares one input
//! and twelve outputs, and `Battery.i_simulate` sets every one of the outputs in every step. Each port's Python field
//! name is written once, in the declarations below: the macros make both a constant the declaration of ports uses
//! and the field the step binds, so `Component::declare` and `BatteryOutputs::bind` cannot drift apart.
//!
//! An input or output the configuration declares only sometimes would be `optional` here and bound exactly when
//! Python's `__init__` declares it; `Battery.__init__` declares all of these in every configuration.

/// Declare the battery's input ports and the constants of their Python field names from one spelling of each name.
macro_rules! battery_input_ports {
    ($(#[$meta:meta])* pub struct $name:ident {
        $($(#[$field_meta:meta])* $field:ident: $presence:ident $port:literal => $constant:ident),* $(,)?
    }) => {
        $($(#[$field_meta])* pub const $constant: &str = $port;)*
        hisim_component::input_ports! {
            $(#[$meta])*
            pub struct $name {
                $($(#[$field_meta])* $field: $presence $port,)*
            }
        }
    };
}

/// Declare the battery's output ports and the constants of their Python field names from one spelling of each name.
macro_rules! battery_output_ports {
    ($(#[$meta:meta])* pub struct $name:ident {
        $($(#[$field_meta:meta])* $field:ident: $presence:ident $port:literal => $constant:ident),* $(,)?
    }) => {
        $($(#[$field_meta])* pub const $constant: &str = $port;)*
        hisim_component::output_ports! {
            $(#[$meta])*
            pub struct $name {
                $($(#[$field_meta])* $field: $presence $port,)*
            }
        }
    };
}

battery_input_ports! {
    /// The one input `Battery.__init__` declares.
    pub struct BatteryInputs {
        /// `loading_power_input_channel`: the energy manager's set point, in W; positive to charge, negative to
        /// discharge. An unconnected input reads 0.0, as `stsv.get_input_value` gives.
        loading_power_input: required "LoadingPowerInput" => LOADING_POWER_INPUT,
    }
}

battery_output_ports! {
    /// The twelve outputs `Battery.__init__` declares, every one set in every step.
    pub struct BatteryOutputs {
        /// `ac_battery_power_channel`: the AC power bslib used, in W.
        ac_battery_power: required "AcBatteryPowerUsed" => AC_BATTERY_POWER_USED,
        /// `dc_battery_power_channel`: the DC power at the cells, in W.
        dc_battery_power: required "DcBatteryPowerUsed" => DC_BATTERY_POWER_USED,
        /// `state_of_charge_channel`: the state of charge at the end of the step.
        state_of_charge: required "StateOfCharge" => STATE_OF_CHARGE,
        /// `charging_power_channel`: the positive AC power, in W, or the int zero.
        charging_power: required "ChargingPower" => CHARGING_POWER,
        /// `discharging_power_channel`: the negative AC power, in W, or the int zero.
        discharging_power: required "DischargingPower" => DISCHARGING_POWER,
        /// `maximum_charging_power_channel`: the largest AC power the battery takes in the step, in W.
        maximum_charging_power: required "MaximumChargingPowerInWatt" => MAXIMUM_CHARGING_POWER_IN_WATT,
        /// `minimum_charging_power_channel`: the converter's smallest AC charging power, in W.
        minimum_charging_power: required "MinimumChargingPowerInWatt" => MINIMUM_CHARGING_POWER_IN_WATT,
        /// `stored_energy_increase_channel`: the cells' energy increase over the step, in Wh.
        stored_energy_increase: required "StoredEnergyIncreaseInWattHour" => STORED_ENERGY_INCREASE_IN_WATT_HOUR,
        /// `inverter_loss_channel`: the AC power minus the DC power, in W.
        inverter_loss: required "InverterLossInWatt" => INVERTER_LOSS_IN_WATT,
        /// `cell_loss_channel`: the DC power minus the stored energy's increase in W, in W.
        cell_loss: required "CellLossInWatt" => CELL_LOSS_IN_WATT,
        /// `heat_to_heated_zone_channel`: the losses as room heat, in W, or 0.0.
        heat_to_heated_zone: required "HeatToHeatedZoneInWatt" => HEAT_TO_HEATED_ZONE_IN_WATT,
        /// `heat_loss_channel`: the losses out of the house, in W, or 0.0.
        heat_loss: required "HeatLossInWatt" => HEAT_LOSS_IN_WATT,
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::{Handover, OutputPort, Outputs};

    use super::*;

    /// A real hand-over of a 900 s generic battery in an unheated space.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The set point is the only input; binding it to another position would feed the step another value.
    #[test]
    fn the_set_point_binds_to_its_name() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = BatteryInputs::bind(&handover).expect("binds");
        assert_eq!(inputs.loading_power_input.value(&[1234.5]), 1234.5);
        assert!(inputs.loading_power_input.is_connected());
    }

    /// Every one of the twelve outputs the step sets must have a port at its recorded position.
    #[test]
    fn every_output_binds_and_lands_at_its_position() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let outputs = BatteryOutputs::bind(&handover).expect("binds");
        let ports = [
            outputs.ac_battery_power,
            outputs.dc_battery_power,
            outputs.state_of_charge,
            outputs.charging_power,
            outputs.discharging_power,
            outputs.maximum_charging_power,
            outputs.minimum_charging_power,
            outputs.stored_energy_increase,
            outputs.inverter_loss,
            outputs.cell_loss,
            outputs.heat_to_heated_zone,
            outputs.heat_loss,
        ];
        let names = [
            AC_BATTERY_POWER_USED,
            DC_BATTERY_POWER_USED,
            STATE_OF_CHARGE,
            CHARGING_POWER,
            DISCHARGING_POWER,
            MAXIMUM_CHARGING_POWER_IN_WATT,
            MINIMUM_CHARGING_POWER_IN_WATT,
            STORED_ENERGY_INCREASE_IN_WATT_HOUR,
            INVERTER_LOSS_IN_WATT,
            CELL_LOSS_IN_WATT,
            HEAT_TO_HEATED_ZONE_IN_WATT,
            HEAT_LOSS_IN_WATT,
        ];
        let mut values = Outputs::new(handover.output_names.len());
        for (number, port) in ports.into_iter().enumerate() {
            assert_eq!(port.name, names[number], "the declaration and the step must name one port");
            let position = handover.output_names.iter().position(|name| name == port.name).expect("declared");
            assert_eq!(position, number, "{} is out of order", port.name);
            values.set(port, number as f64);
            assert_eq!(values.values()[position], Some(number as f64));
        }
        assert_eq!(values.values().iter().filter(|value| value.is_some()).count(), 12);
    }

    /// A hand-over that lacks an output Python always declares must fail at construction.
    #[test]
    fn a_missing_output_fails_at_construction() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let error = OutputPort::bind(&handover, "NoSuchOutput").expect_err("missing");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("NoSuchOutput"), "{error}");
    }
}
