//! The twelve outputs of `Weather` (`hisim/components/weather/weather.py`), bound to their positions in
//! the hand-over's `output_names` once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_output` suffix. The weather declares
//! no inputs and no port that only some configurations declare, so every output is required. The
//! `Weather_Temperature_Forecast_24h` class constant names a key in the simulation repository, not
//! an output; a configuration that writes that key is refused by the component's constructor.

hisim_component::output_ports! {
    /// The outputs every `Weather` declares, in the order of `Weather.__init__`.
    pub struct WeatherOutputs {
        /// `air_temperature_output`: the outside air temperature, in °C.
        air_temperature: required "TemperatureOutside",
        /// `dni_output`: the direct normal irradiance, in W/m².
        dni: required "DirectNormalIrradiance",
        /// `dni_extra_output`: the extraterrestrial direct normal irradiance, in W/m².
        dni_extra: required "DirectNormalIrradianceExtra",
        /// `dhi_output`: the diffuse horizontal irradiance, in W/m².
        dhi: required "DiffuseHorizontalIrradiance",
        /// `ghi_output`: the global horizontal irradiance, in W/m².
        ghi: required "GlobalHorizontalIrradiance",
        /// `altitude_output`: the sun's altitude, in degrees.
        altitude: required "Altitude",
        /// `azimuth_output`: the sun's azimuth, in degrees.
        azimuth: required "Azimuth",
        /// `apparent_zenith_output`: the sun's apparent zenith, in degrees.
        apparent_zenith: required "ApparentZenith",
        /// `wind_speed_output`: the wind speed, in m/s.
        wind_speed: required "WindSpeed",
        /// `pressure_output`: the air pressure, in Pa (the series is in hPa).
        pressure: required "Pressure",
        /// `relative_humidity_output`: the outside relative humidity, in percent.
        relative_humidity: required "RelativeHumidity",
        /// `daily_average_outside_temperature_output`: the day's mean outside temperature, in °C.
        daily_average_outside_temperature: required "DailyAverageOutsideTemperatures",
    }
}
