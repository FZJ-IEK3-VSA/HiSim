//! The ports of `MoreAdvancedHeatPumpHPLibControllerDHW`
//! (`hisim/components/more_advanced_heat_pump/controller_dhw.py`), bound to their positions in the hand-over's input
//! and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. All three inputs are declared in
//! `__init__` even when nothing feeds them; an unconnected one reads 0.0 in `SingleTimeStepValues`, so no port is
//! optional here.

hisim_component::input_ports! {
    /// The inputs of `__init__`, in the order the Python class declares them.
    pub struct ControllerDhwInputs {
        /// `WaterTemperatureInputFromDHWStorage`: the tank's start-of-step temperature, in °C.
        water_temperature_input: required "WaterTemperatureInputFromDHWStorage",
        /// `DHWStorageTemperatureModifier`: the energy manager's raise of the set temperature, in K.
        storage_temperature_modifier: required "DHWStorageTemperatureModifier",
        /// `SpaceHeatingStateFromController`: 1.0 while space heating asks for the heat pump.
        space_heating_state: required "SpaceHeatingStateFromController",
    }
}

hisim_component::output_ports! {
    /// The three outputs `publish` sets.
    pub struct ControllerDhwOutputs {
        /// `StateDHW`: the commanded hot-water charge, 2.0 or 0.0.
        state_dhw: required "StateDHW",
        /// `SupplyTemperatureSetForDHWInCelsius`: the supply temperature the charge aims at, in °C.
        supply_temperature_set_for_dhw_in_celsius: required "SupplyTemperatureSetForDHWInCelsius",
        /// `ChargesWithoutRaise`: 1.0 for a commanded charge the controller would run without the raise.
        charges_without_raise: required "ChargesWithoutRaise",
    }
}
