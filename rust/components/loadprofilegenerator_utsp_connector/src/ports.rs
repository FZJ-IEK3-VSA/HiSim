//! The ports of `UtspLpgConnector` (`hisim/components/loadprofilegenerator_utsp_connector.py`), bound to their
//! positions in the hand-over's input and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. Both warm-water inputs are always
//! declared, but the simulator may leave either unwired: `ww_mass_input.is_connected()` decides whether the step runs
//! its warm-water branch, and an unwired input reads 0.0 (the twin contract). All eight outputs are set in every
//! step, in the order `i_simulate` sets them.
//!
//! Each port's Python field name is written once, in the declarations below: `=> CONSTANT` makes it both the field
//! the step binds and the constant `Component::declare` names, so the two cannot drift apart.

hisim_component::input_ports! {
    /// The two optional warm-water inputs `UtspLpgConnector.__init__` declares, in its order.
    pub struct UtspConnectorInputs {
        /// `WW_MassInput`: the storage's mass flow, in kg/s; its wiring selects the warm-water branch.
        ww_mass_input: required "WarmWaterMassInput" => WW_MASS_INPUT,
        /// `WW_TemperatureInput`: the storage's supply temperature, in °C.
        ww_temperature_input: required "WarmWaterTemperatureInput" => WW_TEMPERATURE_INPUT,
    }
}

hisim_component::output_ports! {
    /// The eight outputs `UtspLpgConnector.__init__` declares, in its order.
    pub struct UtspConnectorOutputs {
        /// `NumberOfResidents`: how many residents are at home in this timestep.
        number_of_residents: required "NumberOfResidents" => NUMBER_OF_RESIDENTS,
        /// `HeatingByResidents`: their body heat, in W.
        heating_by_residents: required "HeatingByResidents" => HEATING_BY_RESIDENTS,
        /// `HeatingByDevices`: the appliances' heat released into the building, in W.
        heating_by_devices: required "HeatingByDevices" => HEATING_BY_DEVICES,
        /// `ElectricalPowerConsumption`: the appliances' electricity consumption, in W.
        electricity_output: required "ElectricalPowerConsumption" => ELECTRICAL_POWER_CONSUMPTION,
        /// `ElectricalEnergyConsumption`: that electricity over the step, in Wh.
        electricity_energy_output: required "ElectricalEnergyConsumption" => ELECTRICAL_ENERGY_CONSUMPTION,
        /// `WaterConsumption`: the warm water drawn, in l.
        water_consumption: required "WaterConsumption" => WATER_CONSUMPTION,
        /// `BodyHeatToBuildingInWatt`: the residents' body heat once more, in W.
        body_heat_to_building: required "BodyHeatToBuildingInWatt" => BODY_HEAT_TO_BUILDING_IN_WATT,
        /// `ApplianceElectricityNotReleasedIndoorsInWatt`: the electricity that does not heat the building, in W.
        appliance_electricity_not_released_indoors: required "ApplianceElectricityNotReleasedIndoorsInWatt" => APPLIANCE_ELECTRICITY_NOT_RELEASED_INDOORS_IN_WATT,
    }
}
