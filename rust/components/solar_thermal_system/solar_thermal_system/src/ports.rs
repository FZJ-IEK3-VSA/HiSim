//! `SolarThermalSystem.__init__`'s inputs and outputs, by their Python field names, bound to the hand-over's positions once.
//!
//! Every port exists in every configuration. Which inputs are wired decides whether a requested part-load ratio is read
//! or requests the whole step; the values of unwired inputs still arrive in the call's list, as 0.0. The collector's
//! `WaterMassFlowInput` is declared but its step does not read it: the solar pump owns the loop's flow.

hisim_component::input_ports! {
    /// The ten inputs `SolarThermalSystem` and its `PartLoadCommand` declare, in their declaration order.
    pub struct SolarThermalSystemInputs {
        /// `t_out_channel`: the outside air temperature, in °C.
        t_out: required "TemperatureOutsideDegC",
        /// `dhi_channel`: the diffuse horizontal irradiance, in W/m².
        dhi: required "DiffuseHorizontalIrradianceWM2",
        /// `ghi_channel`: the global horizontal irradiance, in W/m².
        ghi: required "GlobalHorizontalIrradianceWM2",
        /// `azimuth_channel`: the sun's azimuth, in degrees clockwise from north.
        azimuth: required "Azimuth",
        /// `apparent_zenith_channel`: the sun's apparent zenith, in degrees.
        apparent_zenith: required "ApparentZenith",
        /// `water_temperature_input_channel`: the storage's step mean, the collector's inlet, in °C.
        water_temperature_input: required "TemperatureCollectorInletDegC",
        /// `water_mass_flow_input_channel`: the loop's flow back from the tank, in kg/s; declared, not read.
        water_mass_flow_input: required "WaterMassFlowInput",
        /// `inlet_temperature_at_start_of_step_input_channel`: the tank's start-of-step temperature, in °C.
        inlet_temperature_at_start_of_step: required "TemperatureCollectorInletAtStartOfStepInCelsius",
        /// `control_signal_channel`: the controller's on/off signal for the solar pump.
        control_signal: required "ControlSignal",
        /// `part_load_command.requested_ratio_channel`: the fraction of the step the pump is to run.
        requested_part_load_ratio: required "RequestedPartLoadRatio",
    }
}

hisim_component::output_ports! {
    /// The ten outputs `SolarThermalSystem` and its `PartLoadCommand` declare, in their declaration order.
    pub struct SolarThermalSystemOutputs {
        /// `part_load_command.actual_ratio_channel`: the fraction of the step the pump ran.
        actual_part_load_ratio: required "ActualPartLoadRatio",
        /// `thermal_power_w_output_channel`: the heat the collector's water carries, in W.
        thermal_power: required "ThermalPowerOutput",
        /// `thermal_energy_wh_output_channel`: that heat over the step, in Wh.
        thermal_energy: required "ThermalEnergyOutput",
        /// `water_mass_flow_kg_s_output_channel`: the circuit's mass flow, in kg/s.
        water_mass_flow: required "WaterMassFlowOutput",
        /// `sensor_temperature_at_start_of_step_output_channel`: the collector's sensor at the step's start, in °C.
        sensor_temperature_at_start_of_step: required "CollectorSensorTemperatureAtStartOfStepInCelsius",
        /// `water_temperature_deg_c_output_channel`: the circuit's supply temperature, in °C.
        water_temperature: required "WaterTemperatureOutput",
        /// `electricity_consumption_output_channel`: the solar pump's electricity, in W.
        electricity_consumption: required "ElectricityConsumptionOutput",
        /// `solar_power_on_collector_channel`: the irradiance on the plane times the area, in W.
        solar_power_on_collector: required "SolarPowerOnCollector",
        /// `collector_heat_loss_channel`: the solar power the collector does not deliver, in W.
        collector_heat_loss: required "CollectorHeatLoss",
        /// `solar_pump_heat_loss_channel`: the pump's electricity, which leaves to outdoors, in W.
        solar_pump_heat_loss: required "SolarPumpHeatLoss",
    }
}
