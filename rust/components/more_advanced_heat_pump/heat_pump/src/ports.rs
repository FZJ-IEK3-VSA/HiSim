//! The heat pump's ports, by the Python attribute names of `MoreAdvancedHeatPumpHPLib.__init__` (without the
//! `_channel` suffix), bound to their positions in the hand-over once.
//!
//! The ports a configuration declares only sometimes are separate groups, each bound only when the configuration
//! declares it: the hot-water ports with hot-water preparation, the source circuit's outputs for a brine or water
//! source. A step reads such a group only where Python reads those attributes, so the twin's `Option` is `Some`
//! exactly where Python's attribute exists.

hisim_component::input_ports! {
    /// The inputs every configuration declares.
    pub struct HeatPumpInputs {
        /// `RequestedPartLoadRatioSh`.
        requested_part_load_ratio_space_heating: required "RequestedPartLoadRatioSh",
        /// `OnOffSwitchSH`.
        on_off_switch_space_heating: required "OnOffSwitchSH",
        /// `SpaceHeatingStorageTemperatureAtStartOfStepInCelsius`.
        space_heating_storage_start_temperature: required "SpaceHeatingStorageTemperatureAtStartOfStepInCelsius",
        /// `TemperatureInputPrimary`.
        t_in_primary: required "TemperatureInputPrimary",
        /// `TemperatureInputSecondarySH`.
        t_in_secondary_space_heating: required "TemperatureInputSecondarySH",
        /// `ReturningMassFlowSH`.
        mass_flow_input_space_heating: required "ReturningMassFlowSH",
        /// `TemperatureAmbient`.
        t_amb: required "TemperatureAmbient",
    }
}

hisim_component::input_ports! {
    /// The hot-water inputs, declared with hot-water preparation.
    pub struct HeatPumpDhwInputs {
        /// `OnOffSwitchDHW`.
        on_off_switch_dhw: required "OnOffSwitchDHW",
        /// `TemperatureInputSecondaryDHW`.
        t_in_secondary_dhw: required "TemperatureInputSecondaryDHW",
        /// `ReturningMassFlowDHW`.
        mass_flow_input_dhw: required "ReturningMassFlowDHW",
        /// `SupplyTemperatureSetForDHWInCelsius`.
        supply_temperature_set_for_dhw_in_celsius: required "SupplyTemperatureSetForDHWInCelsius",
    }
}

hisim_component::output_ports! {
    /// The outputs every configuration declares.
    pub struct HeatPumpOutputs {
        /// `ActualPartLoadRatioSh`.
        actual_part_load_ratio_space_heating: required "ActualPartLoadRatioSh",
        /// `ElectricalPowerAtFullLoadSpaceHeatingInWatt`.
        electrical_power_at_full_load: required "ElectricalPowerAtFullLoadSpaceHeatingInWatt",
        /// `ElectricalPowerAtMinimumLoadSpaceHeatingInWatt`.
        electrical_power_at_minimum_load: required "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt",
        /// `ThermalOutputPowerSH`.
        p_th_space_heating: required "ThermalOutputPowerSH",
        /// `ElectricalInputPowerSH`.
        p_el_space_heating: required "ElectricalInputPowerSH",
        /// `ElectricalInputPowerForCooling`.
        p_el_cooling: required "ElectricalInputPowerForCooling",
        /// `ElectricalInputPowerBrinePump`.
        p_el_brine_pump: required "ElectricalInputPowerBrinePump",
        /// `ElectricalInputPowerHeatingRod`.
        p_el_heating_rod: required "ElectricalInputPowerHeatingRod",
        /// `COP`.
        cop: required "COP",
        /// `EER`.
        eer: required "EER",
        /// `OnOffStateHeatpump`.
        heatpump_state: required "OnOffStateHeatpump",
        /// `TemperatureInputSH`.
        t_in_space_heating: required "TemperatureInputSH",
        /// `TemperatureOutputSH`.
        t_out_space_heating: required "TemperatureOutputSH",
        /// `MassFlowOutputSH`.
        m_dot_space_heating: required "MassFlowOutputSH",
        /// `TimeOnHeating`.
        time_on_heating: required "TimeOnHeating",
        /// `TimeOnCooling`.
        time_on_cooling: required "TimeOnCooling",
        /// `TimeOff`.
        time_off: required "TimeOff",
        /// `ThermalPowerInputFromEnvironment`.
        thermal_power_from_environment: required "ThermalPowerInputFromEnvironment",
        /// `HeatFromAmbientInWatt`.
        heat_from_ambient: required "HeatFromAmbientInWatt",
        /// `HeatToAmbientInWatt`.
        heat_to_ambient: required "HeatToAmbientInWatt",
        /// `ElectricityLostInWatt`.
        electricity_lost: required "ElectricityLostInWatt",
        /// `ThermalPowerDeliveredForSpaceHeating`.
        thermal_power_delivered_for_space_heating: required "ThermalPowerDeliveredForSpaceHeating",
        /// `ThermalPowerDrawnForCooling`.
        thermal_power_drawn_for_cooling: required "ThermalPowerDrawnForCooling",
        /// `ThermalEnergySH`.
        thermal_energy_hp_space_heating: required "ThermalEnergySH",
        /// `ElectricalEnergySH`.
        electrical_energy_hp_space_heating: required "ElectricalEnergySH",
        /// `CumulativeThermalEnergySH`.
        cumulative_hp_thermal_energy_space_heating: required "CumulativeThermalEnergySH",
        /// `CumulativeElectricalEnergySH`.
        cumulative_hp_electrical_energy_space_heating: required "CumulativeElectricalEnergySH",
        /// `CounterOnOff`.
        counter_on_off: required "CounterOnOff",
        /// `ElectricalInputPowerTotalHeatpump`.
        p_el_tot: required "ElectricalInputPowerTotalHeatpump",
        /// `ThermalOutputPowerTotalHeatpump`.
        p_th_tot: required "ThermalOutputPowerTotalHeatpump",
        /// `ThermalEnergyTotal`.
        thermal_energy_hp_tot: required "ThermalEnergyTotal",
        /// `ElectricalEnergyTotal`.
        electrical_energy_hp_tot: required "ElectricalEnergyTotal",
        /// `CumulativeThermalEnergyTotal`.
        cumulative_hp_thermal_energy_tot: required "CumulativeThermalEnergyTotal",
        /// `CumulativeElectricalEnergyTotal`.
        cumulative_hp_electrical_energy_tot: required "CumulativeElectricalEnergyTotal",
        /// `DeltaTHeatpumpSecondarySide`.
        delta_t_hp_secondary_side: required "DeltaTHeatpumpSecondarySide",
    }
}

hisim_component::output_ports! {
    /// The hot-water outputs, declared with hot-water preparation.
    pub struct HeatPumpDhwOutputs {
        /// `ThermalOutputPowerDHW`.
        p_th_dhw: required "ThermalOutputPowerDHW",
        /// `ElectricalInputPowerDHW`.
        p_el_dhw: required "ElectricalInputPowerDHW",
        /// `TemperatureInputDHW`.
        t_in_dhw: required "TemperatureInputDHW",
        /// `TemperatureOutputDHW`.
        t_out_dhw: required "TemperatureOutputDHW",
        /// `MassFlowOutputDHW`.
        m_dot_dhw: required "MassFlowOutputDHW",
        /// `ThermalEnergyDHW`.
        thermal_energy_hp_dhw: required "ThermalEnergyDHW",
        /// `ElectricalEnergyDHW`.
        electrical_energy_hp_dhw: required "ElectricalEnergyDHW",
        /// `CumulativeThermalEnergyDHW`.
        cumulative_hp_thermal_energy_dhw: required "CumulativeThermalEnergyDHW",
        /// `CumulativeElectricalEnergyDHW`.
        cumulative_hp_electrical_energy_dhw: required "CumulativeElectricalEnergyDHW",
        /// `CounterSwitchToSH`.
        counter_switch_space_heating: required "CounterSwitchToSH",
        /// `CounterSwitchToDHW`.
        counter_switch_dhw: required "CounterSwitchToDHW",
    }
}

hisim_component::output_ports! {
    /// The source circuit's outputs, declared for a brine or water source.
    pub struct HeatPumpPrimaryOutputs {
        /// `MassflowPrimarySide`.
        m_dot_water_primary: required "MassflowPrimarySide",
        /// `BrineTemperaturePrimaryIn`.
        temp_brine_primary_side_in: required "BrineTemperaturePrimaryIn",
        /// `BrineTemperaturePrimaryOut`.
        temp_brine_primary_side_out: required "BrineTemperaturePrimaryOut",
        /// `DeltaTHeatpumpPrimarySide`.
        temperature_difference_primary_side: required "DeltaTHeatpumpPrimarySide",
    }
}
