//! The ports of `PVSystem` (`hisim/components/generic_pv_system/pv_system.py`), bound to their positions in the
//! hand-over's input and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. The eight weather inputs are wired
//! to document the dependency on the weather component, but `i_simulate` reads none of them: the component binds
//! them to check that the hand-over declares them, and never asks for a value. All seven outputs are set in every
//! step. A whole component's ports come from the same declarations the Python class makes.

hisim_component::input_ports! {
    /// The eight weather inputs `PVSystem.__init__` declares, in its order.
    pub struct PvSystemInputs {
        /// `TemperatureOutside`: the outside air temperature, in °C.
        t_out: required "TemperatureOutside",
        /// `DirectNormalIrradiance`: the direct normal irradiance, in W/m².
        dni: required "DirectNormalIrradiance",
        /// `DirectNormalIrradianceExtra`: the extra direct normal irradiance, in W/m².
        dni_extra: required "DirectNormalIrradianceExtra",
        /// `DiffuseHorizontalIrradiance`: the diffuse horizontal irradiance, in W/m².
        dhi: required "DiffuseHorizontalIrradiance",
        /// `GlobalHorizontalIrradiance`: the global horizontal irradiance, in W/m².
        ghi: required "GlobalHorizontalIrradiance",
        /// `Azimuth`: the sun's azimuth, in °.
        azimuth: required "Azimuth",
        /// `ApparentZenith`: the sun's apparent zenith, in °.
        apparent_zenith: required "ApparentZenith",
        /// `WindSpeed`: the wind speed, in m/s.
        wind_speed: required "WindSpeed",
    }
}

hisim_component::output_ports! {
    /// The seven outputs `PVSystem.__init__` declares, in its order.
    pub struct PvSystemOutputs {
        /// `ElectricityOutput`: the array's AC power, in W.
        electricity_output: required "ElectricityOutput",
        /// `ElectricityEnergyOutput`: the array's AC energy over the step, in Wh.
        electricity_energy_output: required "ElectricityEnergyOutput",
        /// `SolarPowerOnModulesInWatt`: the sunlight on the modules, in W.
        solar_power_on_modules: required "SolarPowerOnModulesInWatt",
        /// `DcPowerInWatt`: the modules' DC power, in W.
        dc_power: required "DcPowerInWatt",
        /// `ModuleLossInWatt`: the sunlight minus the DC power, in W.
        module_loss: required "ModuleLossInWatt",
        /// `HeatToHeatedZoneInWatt`: the inverter's loss when it stands in the heated zone, in W; 0.0 elsewhere.
        heat_to_heated_zone: required "HeatToHeatedZoneInWatt",
        /// `HeatLossInWatt`: the inverter's loss when it stands outside the heated zone, in W; 0.0 in it.
        heat_loss: required "HeatLossInWatt",
    }
}
