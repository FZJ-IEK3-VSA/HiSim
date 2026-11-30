//! The ports of `ElectricHeatingController` (`hisim/components/generic_electric_heating.py`), bound to their positions
//! in the hand-over's input and output lists once, at construction.
//!
//! The fields keep the Python channel attribute names without the `_channel` suffix. All three outputs are declared in
//! every configuration, and so is the heating season's input; the tank's start-of-step temperature input is declared
//! only with domestic hot-water preparation, so it is optional here and is read only in that configuration.

hisim_component::input_ports! {
    /// The inputs `__init__` declares, in the order the Python class declares them.
    pub struct ControllerInputs {
        /// `WaterTemperatureInputFromWarmWaterStorage`: the tank's start-of-step temperature, in °C; only with hot water.
        water_temperature_input_channel_dhw: optional "WaterTemperatureInputFromWarmWaterStorage",
        /// `HeatingSeason`: 1 on a day of the heating season, 0 otherwise, as the heating curve publishes it.
        heating_season_channel: required "HeatingSeason",
    }
}

hisim_component::output_ports! {
    /// The three outputs `i_simulate` sets, in the order the Python class declares them.
    pub struct ControllerOutputs {
        /// `DeltaTemperatureNeededForDHW`: the lift a hot-water charge asks for, in K.
        delta_temperature_for_dhw_to_electric_heating_channel: required "DeltaTemperatureNeededForDHW",
        /// `SupplyTemperatureSetForDHWInCelsius`: the constant hot-water supply set temperature, in °C.
        supply_temperature_set_for_dhw_in_celsius_channel: required "SupplyTemperatureSetForDHWInCelsius",
        /// `HeatingMode`: the operating mode's number, 0 to 3.
        heating_mode_output_channel: required "HeatingMode",
    }
}
