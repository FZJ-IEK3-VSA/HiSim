//! The heat pump's ports, by the Python attribute names of `MoreAdvancedHeatPumpHPLib.__init__` (without the
//! `_channel` suffix), bound to their positions in the hand-over once.
//!
//! The ports a configuration declares only sometimes are separate groups, each bound only when the configuration
//! declares it: the hot-water ports with hot-water preparation, the source circuit's outputs for a brine or water
//! source, and the space-heating set temperature for a fixed-flow or passively cooled machine. A step reads such a
//! group only where Python reads those attributes, so the twin's `Option` is `Some` exactly where Python's attribute
//! exists. Every Python field name is written once here: `=> CONSTANT` makes it both the constant the declaration
//! names and the field the step binds.

hisim_component::input_ports! {
    /// The inputs every configuration declares.
    pub struct HeatPumpInputs {
        /// `RequestedPartLoadRatioSh`.
        requested_part_load_ratio_space_heating: required "RequestedPartLoadRatioSh" => REQUESTED_PART_LOAD_RATIO_SH,
        /// `OnOffSwitchSH`.
        on_off_switch_space_heating: required "OnOffSwitchSH" => ON_OFF_SWITCH_SH,
        /// `SpaceHeatingStorageTemperatureAtStartOfStepInCelsius`.
        space_heating_storage_start_temperature: required "SpaceHeatingStorageTemperatureAtStartOfStepInCelsius" =>
            SPACE_HEATING_STORAGE_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS,
        /// `TemperatureInputPrimary`.
        t_in_primary: required "TemperatureInputPrimary" => TEMPERATURE_INPUT_PRIMARY,
        /// `TemperatureInputSecondarySH`.
        t_in_secondary_space_heating: required "TemperatureInputSecondarySH" => TEMPERATURE_INPUT_SECONDARY_SH,
        /// `ReturningMassFlowSH`.
        mass_flow_input_space_heating: required "ReturningMassFlowSH" => RETURNING_MASS_FLOW_SH,
        /// `TemperatureAmbient`.
        t_amb: required "TemperatureAmbient" => TEMPERATURE_AMBIENT,
    }
}

hisim_component::input_ports! {
    /// The hot-water inputs, declared with hot-water preparation.
    pub struct HeatPumpDhwInputs {
        /// `OnOffSwitchDHW`.
        on_off_switch_dhw: required "OnOffSwitchDHW" => ON_OFF_SWITCH_DHW,
        /// `TemperatureInputSecondaryDHW`.
        t_in_secondary_dhw: required "TemperatureInputSecondaryDHW" => TEMPERATURE_INPUT_SECONDARY_DHW,
        /// `ReturningMassFlowDHW`.
        mass_flow_input_dhw: required "ReturningMassFlowDHW" => RETURNING_MASS_FLOW_DHW,
        /// `SupplyTemperatureSetForDHWInCelsius`.
        supply_temperature_set_for_dhw_in_celsius: required "SupplyTemperatureSetForDHWInCelsius" =>
            SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS,
    }
}

hisim_component::input_ports! {
    /// The space-heating set temperature, declared with a storage in series, none, or passive cooling.
    pub struct HeatPumpSetTemperatureInput {
        /// `SetHeatingTemperatureSH`.
        set_heating_temperature: required "SetHeatingTemperatureSH" => SET_HEATING_TEMPERATURE_SH,
    }
}

hisim_component::output_ports! {
    /// The outputs every configuration declares.
    pub struct HeatPumpOutputs {
        /// `ActualPartLoadRatioSh`.
        actual_part_load_ratio_space_heating: required "ActualPartLoadRatioSh" => ACTUAL_PART_LOAD_RATIO_SH,
        /// `ElectricalPowerAtFullLoadSpaceHeatingInWatt`.
        electrical_power_at_full_load: required "ElectricalPowerAtFullLoadSpaceHeatingInWatt" =>
            ELECTRICAL_POWER_AT_FULL_LOAD_SPACE_HEATING_IN_WATT,
        /// `ElectricalPowerAtMinimumLoadSpaceHeatingInWatt`.
        electrical_power_at_minimum_load: required "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt" =>
            ELECTRICAL_POWER_AT_MINIMUM_LOAD_SPACE_HEATING_IN_WATT,
        /// `ThermalOutputPowerSH`.
        p_th_space_heating: required "ThermalOutputPowerSH" => THERMAL_OUTPUT_POWER_SH,
        /// `ElectricalInputPowerSH`.
        p_el_space_heating: required "ElectricalInputPowerSH" => ELECTRICAL_INPUT_POWER_SH,
        /// `ElectricalInputPowerForCooling`.
        p_el_cooling: required "ElectricalInputPowerForCooling" => ELECTRICAL_INPUT_POWER_FOR_COOLING,
        /// `ElectricalInputPowerBrinePump`.
        p_el_brine_pump: required "ElectricalInputPowerBrinePump" => ELECTRICAL_INPUT_POWER_BRINE_PUMP,
        /// `ElectricalInputPowerHeatingRod`.
        p_el_heating_rod: required "ElectricalInputPowerHeatingRod" => ELECTRICAL_INPUT_POWER_HEATING_ROD,
        /// `COP`.
        cop: required "COP" => COP,
        /// `EER`.
        eer: required "EER" => EER,
        /// `OnOffStateHeatpump`.
        heatpump_state: required "OnOffStateHeatpump" => HEAT_PUMP_ON_OFF_STATE,
        /// `TemperatureInputSH`.
        t_in_space_heating: required "TemperatureInputSH" => TEMPERATURE_INPUT_SH,
        /// `TemperatureOutputSH`.
        t_out_space_heating: required "TemperatureOutputSH" => TEMPERATURE_OUTPUT_SH,
        /// `MassFlowOutputSH`.
        m_dot_space_heating: required "MassFlowOutputSH" => MASS_FLOW_OUTPUT_SH,
        /// `TimeOnHeating`.
        time_on_heating: required "TimeOnHeating" => TIME_ON_HEATING,
        /// `TimeOnCooling`.
        time_on_cooling: required "TimeOnCooling" => TIME_ON_COOLING,
        /// `TimeOff`.
        time_off: required "TimeOff" => TIME_OFF,
        /// `ThermalPowerInputFromEnvironment`.
        thermal_power_from_environment: required "ThermalPowerInputFromEnvironment" =>
            THERMAL_POWER_INPUT_FROM_ENVIRONMENT,
        /// `HeatFromAmbientInWatt`.
        heat_from_ambient: required "HeatFromAmbientInWatt" => HEAT_FROM_AMBIENT_IN_WATT,
        /// `HeatToAmbientInWatt`.
        heat_to_ambient: required "HeatToAmbientInWatt" => HEAT_TO_AMBIENT_IN_WATT,
        /// `ElectricityLostInWatt`.
        electricity_lost: required "ElectricityLostInWatt" => ELECTRICITY_LOST_IN_WATT,
        /// `ThermalPowerDeliveredForSpaceHeating`.
        thermal_power_delivered_for_space_heating: required "ThermalPowerDeliveredForSpaceHeating" =>
            THERMAL_POWER_DELIVERED_FOR_SPACE_HEATING,
        /// `ThermalPowerDrawnForCooling`.
        thermal_power_drawn_for_cooling: required "ThermalPowerDrawnForCooling" =>
            THERMAL_POWER_DRAWN_FOR_COOLING,
        /// `ThermalEnergySH`.
        thermal_energy_hp_space_heating: required "ThermalEnergySH" => THERMAL_ENERGY_SH,
        /// `ElectricalEnergySH`.
        electrical_energy_hp_space_heating: required "ElectricalEnergySH" => ELECTRICAL_ENERGY_SH,
        /// `CumulativeThermalEnergySH`.
        cumulative_hp_thermal_energy_space_heating: required "CumulativeThermalEnergySH" =>
            CUMULATIVE_THERMAL_ENERGY_SH,
        /// `CumulativeElectricalEnergySH`.
        cumulative_hp_electrical_energy_space_heating: required "CumulativeElectricalEnergySH" =>
            CUMULATIVE_ELECTRICAL_ENERGY_SH,
        /// `CounterOnOff`.
        counter_on_off: required "CounterOnOff" => COUNTER_ON_OFF,
        /// `ElectricalInputPowerTotalHeatpump`.
        p_el_tot: required "ElectricalInputPowerTotalHeatpump" => ELECTRICAL_INPUT_POWER_TOTAL_HEAT_PUMP,
        /// `ThermalOutputPowerTotalHeatpump`.
        p_th_tot: required "ThermalOutputPowerTotalHeatpump" => THERMAL_OUTPUT_POWER_TOTAL_HEAT_PUMP,
        /// `ThermalEnergyTotal`.
        thermal_energy_hp_tot: required "ThermalEnergyTotal" => THERMAL_ENERGY_TOTAL,
        /// `ElectricalEnergyTotal`.
        electrical_energy_hp_tot: required "ElectricalEnergyTotal" => ELECTRICAL_ENERGY_TOTAL,
        /// `CumulativeThermalEnergyTotal`.
        cumulative_hp_thermal_energy_tot: required "CumulativeThermalEnergyTotal" =>
            CUMULATIVE_THERMAL_ENERGY_TOTAL,
        /// `CumulativeElectricalEnergyTotal`.
        cumulative_hp_electrical_energy_tot: required "CumulativeElectricalEnergyTotal" =>
            CUMULATIVE_ELECTRICAL_ENERGY_TOTAL,
        /// `DeltaTHeatpumpSecondarySide`.
        delta_t_hp_secondary_side: required "DeltaTHeatpumpSecondarySide" => DELTA_T_HEAT_PUMP_SECONDARY_SIDE,
    }
}

hisim_component::output_ports! {
    /// The hot-water outputs, declared with hot-water preparation.
    pub struct HeatPumpDhwOutputs {
        /// `ThermalOutputPowerDHW`.
        p_th_dhw: required "ThermalOutputPowerDHW" => THERMAL_OUTPUT_POWER_DHW,
        /// `ElectricalInputPowerDHW`.
        p_el_dhw: required "ElectricalInputPowerDHW" => ELECTRICAL_INPUT_POWER_DHW,
        /// `TemperatureInputDHW`.
        t_in_dhw: required "TemperatureInputDHW" => TEMPERATURE_INPUT_DHW,
        /// `TemperatureOutputDHW`.
        t_out_dhw: required "TemperatureOutputDHW" => TEMPERATURE_OUTPUT_DHW,
        /// `MassFlowOutputDHW`.
        m_dot_dhw: required "MassFlowOutputDHW" => MASS_FLOW_OUTPUT_DHW,
        /// `ThermalEnergyDHW`.
        thermal_energy_hp_dhw: required "ThermalEnergyDHW" => THERMAL_ENERGY_DHW,
        /// `ElectricalEnergyDHW`.
        electrical_energy_hp_dhw: required "ElectricalEnergyDHW" => ELECTRICAL_ENERGY_DHW,
        /// `CumulativeThermalEnergyDHW`.
        cumulative_hp_thermal_energy_dhw: required "CumulativeThermalEnergyDHW" => CUMULATIVE_THERMAL_ENERGY_DHW,
        /// `CumulativeElectricalEnergyDHW`.
        cumulative_hp_electrical_energy_dhw: required "CumulativeElectricalEnergyDHW" =>
            CUMULATIVE_ELECTRICAL_ENERGY_DHW,
        /// `CounterSwitchToSH`.
        counter_switch_space_heating: required "CounterSwitchToSH" => COUNTER_SWITCH_TO_SH,
        /// `CounterSwitchToDHW`.
        counter_switch_dhw: required "CounterSwitchToDHW" => COUNTER_SWITCH_TO_DHW,
    }
}

hisim_component::output_ports! {
    /// The source circuit's outputs, declared for a brine or water source.
    pub struct HeatPumpPrimaryOutputs {
        /// `MassflowPrimarySide`.
        m_dot_water_primary: required "MassflowPrimarySide" => MASSFLOW_PRIMARY_SIDE,
        /// `BrineTemperaturePrimaryIn`.
        temp_brine_primary_side_in: required "BrineTemperaturePrimaryIn" => BRINE_TEMPERATURE_PRIMARY_IN,
        /// `BrineTemperaturePrimaryOut`.
        temp_brine_primary_side_out: required "BrineTemperaturePrimaryOut" => BRINE_TEMPERATURE_PRIMARY_OUT,
        /// `DeltaTHeatpumpPrimarySide`.
        temperature_difference_primary_side: required "DeltaTHeatpumpPrimarySide" =>
            DELTA_T_HEAT_PUMP_PRIMARY_SIDE,
    }
}
