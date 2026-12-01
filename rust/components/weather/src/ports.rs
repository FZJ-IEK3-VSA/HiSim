//! The twelve outputs of `Weather` (`hisim/components/weather/weather.py`), bound to their positions in
//! the hand-over's `output_names` once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_output` suffix. The weather declares
//! no inputs and no port that only some configurations declare, so every output is required. The
//! `Weather_Temperature_Forecast_24h` class constant names a key in the simulation repository, not
//! an output: a forecasting configuration changes what the step writes there, not what `__init__`
//! declares, even though the Rust twin refuses to step such a configuration.
//!
//! Each port's Python field name is written once, in the declaration below: `=> CONSTANT` makes it
//! both a constant the declaration of ports uses and the field the step binds, so `Component::declare`
//! and `WeatherOutputs::bind` cannot drift apart.

hisim_component::output_ports! {
    /// The outputs every `Weather` declares, in the order of `Weather.__init__`.
    pub struct WeatherOutputs {
        /// `air_temperature_output`: the outside air temperature, in °C.
        air_temperature: required "TemperatureOutside" => TEMPERATURE_OUTSIDE,
        /// `dni_output`: the direct normal irradiance, in W/m².
        dni: required "DirectNormalIrradiance" => DIRECT_NORMAL_IRRADIANCE,
        /// `dni_extra_output`: the extraterrestrial direct normal irradiance, in W/m².
        dni_extra: required "DirectNormalIrradianceExtra" => DIRECT_NORMAL_IRRADIANCE_EXTRA,
        /// `dhi_output`: the diffuse horizontal irradiance, in W/m².
        dhi: required "DiffuseHorizontalIrradiance" => DIFFUSE_HORIZONTAL_IRRADIANCE,
        /// `ghi_output`: the global horizontal irradiance, in W/m².
        ghi: required "GlobalHorizontalIrradiance" => GLOBAL_HORIZONTAL_IRRADIANCE,
        /// `altitude_output`: the sun's altitude, in degrees.
        altitude: required "Altitude" => ALTITUDE,
        /// `azimuth_output`: the sun's azimuth, in degrees.
        azimuth: required "Azimuth" => AZIMUTH,
        /// `apparent_zenith_output`: the sun's apparent zenith, in degrees.
        apparent_zenith: required "ApparentZenith" => APPARENT_ZENITH,
        /// `wind_speed_output`: the wind speed, in m/s.
        wind_speed: required "WindSpeed" => WIND_SPEED,
        /// `pressure_output`: the air pressure, in Pa (the series is in hPa).
        pressure: required "Pressure" => PRESSURE,
        /// `relative_humidity_output`: the outside relative humidity, in percent.
        relative_humidity: required "RelativeHumidity" => RELATIVE_HUMIDITY,
        /// `daily_average_outside_temperature_output`: the day's mean outside temperature, in °C.
        daily_average_outside_temperature: required "DailyAverageOutsideTemperatures" => DAILY_AVERAGE_OUTSIDE_TEMPERATURES,
    }
}

/// The twelve output names in `Weather.__init__`'s order, for the declaration and a hand-over's port list.
pub const OUTPUT_NAMES: [&str; 12] = [
    TEMPERATURE_OUTSIDE,
    DIRECT_NORMAL_IRRADIANCE,
    DIRECT_NORMAL_IRRADIANCE_EXTRA,
    DIFFUSE_HORIZONTAL_IRRADIANCE,
    GLOBAL_HORIZONTAL_IRRADIANCE,
    ALTITUDE,
    AZIMUTH,
    APPARENT_ZENITH,
    WIND_SPEED,
    PRESSURE,
    RELATIVE_HUMIDITY,
    DAILY_AVERAGE_OUTSIDE_TEMPERATURES,
];
