//! The ports of `UtspLpgConnector` (`hisim/components/loadprofilegenerator_utsp_connector.py`), bound to their
//! positions in the hand-over's input and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. Both warm-water inputs are always
//! declared, but the simulator may leave either unwired: `ww_mass_input.is_connected()` decides whether the step runs
//! its warm-water branch, and an unwired input reads 0.0 (the twin contract). All eight outputs are set in every
//! step, in the order `i_simulate` sets them.

hisim_component::input_ports! {
    /// The two optional warm-water inputs `UtspLpgConnector.__init__` declares, in its order.
    pub struct UtspConnectorInputs {
        /// `WarmWaterMassInput`: the storage's mass flow, in kg/s; its wiring selects the warm-water branch.
        ww_mass_input: required "WarmWaterMassInput",
        /// `WarmWaterTemperatureInput`: the storage's supply temperature, in °C.
        ww_temperature_input: required "WarmWaterTemperatureInput",
    }
}

hisim_component::output_ports! {
    /// The eight outputs `UtspLpgConnector.__init__` declares, in its order.
    pub struct UtspConnectorOutputs {
        /// `NumberOfResidents`: how many residents are at home in this timestep.
        number_of_residents: required "NumberOfResidents",
        /// `HeatingByResidents`: their body heat, in W.
        heating_by_residents: required "HeatingByResidents",
        /// `HeatingByDevices`: the appliances' heat released into the building, in W.
        heating_by_devices: required "HeatingByDevices",
        /// `ElectricalPowerConsumption`: the appliances' electricity consumption, in W.
        electricity_output: required "ElectricalPowerConsumption",
        /// `ElectricalEnergyConsumption`: that electricity over the step, in Wh.
        electricity_energy_output: required "ElectricalEnergyConsumption",
        /// `WaterConsumption`: the warm water drawn, in l.
        water_consumption: required "WaterConsumption",
        /// `BodyHeatToBuildingInWatt`: the residents' body heat once more, in W.
        body_heat_to_building: required "BodyHeatToBuildingInWatt",
        /// `ApplianceElectricityNotReleasedIndoorsInWatt`: the electricity that does not heat the building, in W.
        appliance_electricity_not_released_indoors: required "ApplianceElectricityNotReleasedIndoorsInWatt",
    }
}
