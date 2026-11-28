//! HiSim's `Weather.i_simulate`, `i_save_state` and `i_restore_state` in plain Rust, mirroring
//! `hisim/components/weather/weather.py`.
//!
//! The step reads row `timestep` of twelve series over the run's window and publishes one output per series, once per
//! timestep. Python indexes the whole year's series at `window_offset_in_timesteps + timestep`; `weather_extra` hands
//! over the window starting at that row, so the offset is gone. Save and restore do nothing, and the only state the
//! step keeps is `last_timestep_with_update`, an integer outside any state record. A pass at the timestep it last
//! published and any forced pass set no output and leave that integer alone.
//!
//! Every series value passes through unchanged, including a NaN (strict JSON's `null`), a huge value whose pressure
//! overflows to an infinity, a subnormal and a negative zero. The pressure alone is multiplied by 100, a float times
//! Python's integer `100`, to convert hPa into Pa.

use hisim_twin::state::StateField;
use hisim_twin::{Handover, Kind, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::Value;

use crate::ports::WeatherOutputs;

/// `Weather.last_timestep_with_update`: the timestep whose row the step published last, -1 before the first step.
pub const LAST_TIMESTEP_WITH_UPDATE: &str = "last_timestep_with_update";

/// `Weather.i_simulate`'s conversion of the pressure series in hPa into the output in Pa.
pub const PASCAL_PER_HECTOPASCAL: f64 = 100.0;

/// `weather_extra`'s flag that predictive control publishes the 24 h temperature forecast every step.
pub const PUBLISHES_A_FORECAST: &str = "publishes_a_forecast";

/// One of `Weather`'s twelve series over the run's window, one value per timestep.
///
/// `Fields` reads a scalar number or a `null` standing for a NaN, but has no reader for a series; this reads the
/// array through `Fields::value` and each row through the same rule, without another copy of the JSON values.
#[derive(Debug)]
struct Series {
    /// The Python attribute's name (`Weather.LIST_ATTRIBUTE_PER_COLUMN`), for the refusal of a row past the window.
    name: &'static str,
    /// The values of the series from the run's first timestep to its last.
    values: Vec<f64>,
}

impl Series {
    /// Read one series from `weather_extra`, with strict JSON's `null` read as a NaN.
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing, is not an array, or holds a row that is neither a number nor
    /// `null`. A missing or mistyped row is not defaulted: Python's preparation produces a float for every row.
    fn read(handover: &Handover, name: &'static str) -> Result<Self, Refusal> {
        let value = handover.extra.value(name)?;
        let rows = value.as_array().ok_or_else(|| {
            Refusal::value_error(format!("The hand-over's {name} should be an array of numbers or nulls, got {value}."))
        })?;
        let mut values = Vec::with_capacity(rows.len());
        for (row, entry) in rows.iter().enumerate() {
            let number = match entry {
                Value::Null => f64::NAN,
                other => other.as_f64().ok_or_else(|| {
                    Refusal::value_error(format!(
                        "The hand-over's {name}[{row}] should be a number or null, got {other}."
                    ))
                })?,
            };
            values.push(number);
        }
        Ok(Self { name, values })
    }

    /// The value Python's `series[window_offset_in_timesteps + timestep]` reads, as the window's row `timestep`.
    ///
    /// # Errors
    /// The `IndexError` Python's list indexing raises when the row lies past the run's window.
    fn at(&self, row: usize) -> Result<f64, Refusal> {
        self.values.get(row).copied().ok_or_else(|| {
            Refusal::new(
                "IndexError",
                format!(
                    "list index out of range: {}[{row}] with {} rows over the run's window.",
                    self.name,
                    self.values.len()
                ),
            )
        })
    }
}

/// The twelve series `Weather.i_prepare_simulation` reads, as `weather_extra` hands over their run's window.
///
/// The fields keep the Python attribute names of `Weather.LIST_ATTRIBUTE_PER_COLUMN`. Their order below is the
/// order `i_simulate` reads them in, which also decides which `IndexError` a row past the window names first.
#[derive(Debug)]
struct WeatherSeries {
    /// Outside air temperature, in °C.
    temperature_list: Series,
    /// Direct normal irradiance, in W/m².
    dni_list: Series,
    /// Extraterrestrial direct normal irradiance, in W/m².
    dniextra_list: Series,
    /// Diffuse horizontal irradiance, in W/m².
    dhi_list: Series,
    /// Global horizontal irradiance, in W/m².
    ghi_list: Series,
    /// The sun's altitude, in degrees.
    altitude_list: Series,
    /// The sun's azimuth, in degrees.
    azimuth_list: Series,
    /// Wind speed, in m/s.
    wind_speed_list: Series,
    /// The sun's apparent zenith, in degrees.
    apparent_zenith_list: Series,
    /// Air pressure, in hPa; the output is in Pa.
    pressure_list: Series,
    /// The day's mean outside temperature, in °C.
    daily_average_outside_temperature_list_in_celsius: Series,
    /// Outside relative humidity, in percent.
    relative_humidity_list_in_percent: Series,
}

impl WeatherSeries {
    /// Read the twelve series of `weather_extra` over the run's window, once at construction.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first series that is missing, is not an array, or holds a value of another
    /// kind than a number or `null`.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        Ok(Self {
            temperature_list: Series::read(handover, "temperature_list")?,
            dni_list: Series::read(handover, "dni_list")?,
            dniextra_list: Series::read(handover, "dniextra_list")?,
            dhi_list: Series::read(handover, "dhi_list")?,
            ghi_list: Series::read(handover, "ghi_list")?,
            altitude_list: Series::read(handover, "altitude_list")?,
            azimuth_list: Series::read(handover, "azimuth_list")?,
            wind_speed_list: Series::read(handover, "wind_speed_list")?,
            apparent_zenith_list: Series::read(handover, "apparent_zenith_list")?,
            pressure_list: Series::read(handover, "pressure_list")?,
            daily_average_outside_temperature_list_in_celsius: Series::read(
                handover,
                "daily_average_outside_temperature_list_in_celsius",
            )?,
            relative_humidity_list_in_percent: Series::read(handover, "relative_humidity_list_in_percent")?,
        })
    }

    /// The twelve values `Weather.i_simulate` reads at one timestep, gathered before anything is published.
    ///
    /// Python publishes as it indexes, but a row past the window must leave the simulator's outputs untouched, so
    /// the reads happen first and a refusal sets no output. Every read is a lookup of the same row of a series.
    ///
    /// # Errors
    /// An `IndexError` refusal if the timestep is negative or the first short series has no row for it.
    fn row(&self, timestep: i64) -> Result<WeatherRow, Refusal> {
        let row = usize::try_from(timestep).map_err(|_| {
            Refusal::new(
                "IndexError",
                format!("list index out of range: a weather window has no row for timestep {timestep}."),
            )
        })?;
        Ok(WeatherRow {
            temperature: self.temperature_list.at(row)?,
            dni: self.dni_list.at(row)?,
            dni_extra: self.dniextra_list.at(row)?,
            dhi: self.dhi_list.at(row)?,
            ghi: self.ghi_list.at(row)?,
            altitude: self.altitude_list.at(row)?,
            azimuth: self.azimuth_list.at(row)?,
            wind_speed: self.wind_speed_list.at(row)?,
            apparent_zenith: self.apparent_zenith_list.at(row)?,
            pressure: self.pressure_list.at(row)?,
            daily_average_outside_temperature: self.daily_average_outside_temperature_list_in_celsius.at(row)?,
            relative_humidity: self.relative_humidity_list_in_percent.at(row)?,
        })
    }
}

/// The twelve values of one row of the weather's window, named by the quantity each publishes.
#[derive(Debug, Clone, Copy)]
struct WeatherRow {
    /// Outside air temperature, in °C.
    temperature: f64,
    /// Direct normal irradiance, in W/m².
    dni: f64,
    /// Extraterrestrial direct normal irradiance, in W/m².
    dni_extra: f64,
    /// Diffuse horizontal irradiance, in W/m².
    dhi: f64,
    /// Global horizontal irradiance, in W/m².
    ghi: f64,
    /// The sun's altitude, in degrees.
    altitude: f64,
    /// The sun's azimuth, in degrees.
    azimuth: f64,
    /// Wind speed, in m/s.
    wind_speed: f64,
    /// The sun's apparent zenith, in degrees.
    apparent_zenith: f64,
    /// Air pressure, in hPa.
    pressure: f64,
    /// The day's mean outside temperature, in °C.
    daily_average_outside_temperature: f64,
    /// Outside relative humidity, in percent.
    relative_humidity: f64,
}

/// `Weather` as a twin: the step that publishes one row of the weather's twelve series once per timestep.
#[derive(Debug)]
pub struct WeatherTwin {
    /// The twelve series over the run's window, as `weather_extra` hands them over.
    series: WeatherSeries,
    /// `Weather.last_timestep_with_update`: the last timestep whose row was published, -1 before the first.
    last_timestep_with_update: i64,
    /// The twelve outputs, bound to their positions in the call's output list once, at construction.
    outputs: WeatherOutputs,
}

impl WeatherTwin {
    /// `Weather.i_simulate`: publish the twelve outputs in the step's order, with the pressure converted into Pa.
    ///
    /// The series are read into `row` first; the pressure's product by 100 is the only arithmetic in the step and
    /// follows Python's `self.pressure_list[row] * 100` exactly.
    fn publish(&self, row: WeatherRow, outputs: &mut Outputs) {
        outputs.set(self.outputs.air_temperature, row.temperature);
        outputs.set(self.outputs.dni, row.dni);
        outputs.set(self.outputs.dni_extra, row.dni_extra);
        outputs.set(self.outputs.dhi, row.dhi);
        outputs.set(self.outputs.ghi, row.ghi);
        outputs.set(self.outputs.altitude, row.altitude);
        outputs.set(self.outputs.azimuth, row.azimuth);
        outputs.set(self.outputs.wind_speed, row.wind_speed);
        outputs.set(self.outputs.apparent_zenith, row.apparent_zenith);
        outputs.set(self.outputs.pressure, row.pressure * PASCAL_PER_HECTOPASCAL);
        outputs.set(self.outputs.daily_average_outside_temperature, row.daily_average_outside_temperature);
        outputs.set(self.outputs.relative_humidity, row.relative_humidity);
    }
}

impl Twin for WeatherTwin {
    /// Build the weather's twin from its hand-over, refusing a weather that publishes a 24 h forecast.
    ///
    /// # Errors
    /// A `NotImplementedError` refusal if `publishes_a_forecast` is true, since a twin cannot write the forecast
    /// into the simulation repository; a `ValueError` refusal if a series, the state path, its kind or a port is
    /// missing or of the wrong kind.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        if handover.extra.bool(PUBLISHES_A_FORECAST)? {
            return Err(Refusal::new(
                "NotImplementedError",
                format!(
                    "The weather {} writes the 24 h temperature forecast into the simulation repository every step, which a Rust twin cannot reach.",
                    handover.component_name
                ),
            ));
        }
        handover.check_state_kinds("", &[(LAST_TIMESTEP_WITH_UPDATE, Kind::Int)])?;
        Ok(Self {
            series: WeatherSeries::from_handover(handover)?,
            last_timestep_with_update: handover.attributes.i64(LAST_TIMESTEP_WITH_UPDATE)?,
            outputs: WeatherOutputs::bind(handover)?,
        })
    }

    /// `Weather.i_simulate`: publish one row of the window on the first free pass of a new timestep.
    ///
    /// # Errors
    /// An `IndexError` refusal for a timestep past the window, with no output published and the remembered timestep
    /// left as it was.
    fn simulate(&mut self, step: Step, _inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if self.last_timestep_with_update == step.timestep {
            return Ok(());
        }
        if step.force_convergence {
            return Ok(());
        }
        let row = self.series.row(step.timestep)?;
        self.publish(row, outputs);
        self.last_timestep_with_update = step.timestep;
        Ok(())
    }

    /// `Weather.i_save_state`: nothing to save, as Python's method does nothing.
    fn save_state(&mut self) {}

    /// `Weather.i_restore_state`: nothing to restore; `last_timestep_with_update` survives every pass of a timestep.
    fn restore_state(&mut self) {}

    /// `last_timestep_with_update` under its snapshot path, as Python's `int`.
    fn get_state(&self) -> Vec<(String, StateValue)> {
        vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), self.last_timestep_with_update.to_state_value())]
    }

    /// Set `last_timestep_with_update`; any other path is ignored, as the twin contract says.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit Python's `int`, such as 0.5.
    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        if path == LAST_TIMESTEP_WITH_UPDATE {
            self.last_timestep_with_update = i64::from_state_value(value, path)?;
        }
        Ok(())
    }
}
