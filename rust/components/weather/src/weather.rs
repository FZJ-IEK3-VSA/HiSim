//! HiSim's whole `Weather` component, mirroring `hisim/components/weather/weather.py`.
//!
//! [`WeatherTwin::from_handover`] builds the component from the realized configuration, the run's
//! simulation parameters and its ports alone. It ports `Weather.__init__`'s own check of a set
//! `weather_year` and what `i_prepare_simulation` does on a cache hit, in its order: read the
//! station's header (`get_coordinates`), hash the data files (`WeatherSourceFiles.content_hash`),
//! build the producer DTO (`build_calculation_inputs`) and its key (`series_cache_key`), look the
//! keyed entry up in the run's cache directories (`cache_entry`, `lookup_across`), then read the
//! twelve columns of `Weather.LIST_ATTRIBUTE_PER_COLUMN` and resolve the window's first row
//! (`read_series`, `WindowOffset.resolve`). The repository entries Python publishes for the PV
//! system, the building and the economics are for the run's other components, which read the run's
//! own; this component publishes none of them.
//!
//! The step reads row `window_offset_in_timesteps + timestep` of the **whole** series, so a
//! timestep past the run's window reads the source's next rows and only a row past the series' end
//! raises Python's `IndexError`. Every value passes through unchanged, including a NaN, a subnormal
//! and a negative zero; the pressure alone is multiplied by Python's integer 100 to convert hPa
//! into Pa. Save and restore do nothing, and `last_timestep_with_update` starts at -1.
//!
//! A configuration with `predictive_control` set writes a 24 h forecast into the simulation
//! repository on every step, which a plain Rust component cannot reach: it is refused at
//! construction, as the twin of the step refused it.

use hisim_cache::window_offset::{resolve, Window};
use hisim_component::state::StateField;
use hisim_component::{
    Component, Declaration, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step,
};

use crate::caching::{lookup_producer, CacheKey};
use crate::calculation::{
    get_coordinates, StationHeader, WeatherDataSourceEnum, WeatherSeriesInputs, WeatherSourceFiles, ARTIFACT_KIND,
    INDEX_NAME, LIST_ATTRIBUTE_PER_COLUMN,
};
use crate::ports::WeatherOutputs;

/// `Weather.last_timestep_with_update`: the timestep whose row the step published last, -1 before the first.
pub const LAST_TIMESTEP_WITH_UPDATE: &str = "last_timestep_with_update";
/// `Weather.i_simulate`'s conversion of the pressure series in hPa into the output in Pa.
pub const PASCAL_PER_HECTOPASCAL: f64 = 100.0;
/// `WeatherConfig.location`: the station's label, as the realized configuration spells it.
pub const LOCATION_FIELD: &str = "location";
/// `WeatherConfig.source_path`: the data file, or the stem of a `.dat` file, on this machine.
pub const SOURCE_PATH_FIELD: &str = "source_path";
/// `WeatherConfig.data_source`: the reader of the data file.
pub const DATA_SOURCE_FIELD: &str = "data_source";
/// `WeatherConfig.heating_reference_temperature_in_celsius`: the design day, in °C.
pub const HEATING_REFERENCE_TEMPERATURE_FIELD: &str = "heating_reference_temperature_in_celsius";
/// `WeatherConfig.predictive_control`: whether a step publishes a 24 h temperature forecast.
pub const PREDICTIVE_CONTROL_FIELD: &str = "predictive_control";

/// `WeatherConfig`: the realized configuration a whole component's hand-over carries.
///
/// The reader has decoded, sized and validated it before the hand-over was written, so the identity
/// and the simulation window are not checked again here. `location` and the heating reference
/// temperature are not part of the series' key; they stay in the record so a renamed field fails
/// at construction rather than changing a result months later.
#[derive(Debug, Clone, PartialEq)]
pub struct WeatherConfig {
    /// The station's label, used in the reports and the component's identity.
    pub location: String,
    /// The data file, or the stem of a `.dat` file, as an absolute path.
    pub source_path: String,
    /// Which reader understands the file.
    pub data_source: WeatherDataSourceEnum,
    /// The outside temperature of the design day, in °C.
    pub heating_reference_temperature_in_celsius: f64,
    /// Whether the step writes a 24 h forecast into the simulation repository.
    pub predictive_control: bool,
}

impl WeatherConfig {
    /// Read the realized configuration from the hand-over's `config`, in the dataclass's field order.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing, is not of its declared kind, or names no
    /// member of `WeatherDataSourceEnum`.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            location: fields.str(LOCATION_FIELD)?.to_string(),
            source_path: fields.str(SOURCE_PATH_FIELD)?.to_string(),
            data_source: fields.wire_enum::<WeatherDataSourceEnum>(DATA_SOURCE_FIELD)?,
            heating_reference_temperature_in_celsius: fields.f64_or_nan(HEATING_REFERENCE_TEMPERATURE_FIELD)?,
            predictive_control: fields.bool(PREDICTIVE_CONTROL_FIELD)?,
        })
    }
}

/// `Weather.__init__`'s own check of the run's `weather_year`, shared by the constructor of the step and by the
/// declaration: Python has not implemented selecting a year from the weather file yet.
///
/// # Errors
/// A `WeatherYearNotImplementedError` refusal naming the selected year and the run's calendar year.
pub(crate) fn refuse_a_set_weather_year(parameters: &SimulationParameters) -> Result<(), Refusal> {
    if let Some(weather_year) = parameters.weather_year {
        return Err(Refusal::new(
            "WeatherYearNotImplementedError",
            format!(
                "The simulation parameters set weather_year={weather_year}, but selecting a weather year from the data file and remapping it onto the calendar year {} is not implemented yet (hisim-weather-year-wps1.3, roadmap/weather_year.md). Leave weather_year unset to lay the file onto the calendar year by position, as every run so far has.",
                parameters.year
            ),
        ));
    }
    Ok(())
}

/// One of `Weather`'s twelve series over the source's whole year, one value per row.
#[derive(Debug, Clone)]
struct Series {
    /// The Python attribute's name (`Weather.LIST_ATTRIBUTE_PER_COLUMN`), for a row's refusal.
    name: &'static str,
    /// The values of the series, from the source's first row to its last.
    values: Vec<f64>,
}

impl Series {
    /// The value Python's `series[row]` reads, including Python's indexing from the end for a
    /// negative row.
    ///
    /// # Errors
    /// The `IndexError` Python's list indexing raises when the row lies past either end.
    fn at(&self, row: i64) -> Result<f64, Refusal> {
        let length = i64::try_from(self.values.len()).unwrap_or(i64::MAX);
        let index = if row < 0 { length.checked_add(row).unwrap_or(-1) } else { row };
        usize::try_from(index).ok().and_then(|position| self.values.get(position).copied()).ok_or_else(|| {
            Refusal::new(
                "IndexError",
                format!(
                    "list index out of range: {}[{row}] with {} rows over the source's year.",
                    self.name,
                    self.values.len()
                ),
            )
        })
    }
}

/// The twelve series `Weather.read_series` fills, over the source's whole year, and the row of the
/// run's first timestep.
///
/// Fields keep the Python attribute names of `Weather.LIST_ATTRIBUTE_PER_COLUMN`. Their order below
/// is the order `i_simulate` reads them in, which decides which `IndexError` a short series names.
#[derive(Debug, Clone)]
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
    /// `Weather.window_offset_in_timesteps`: the row timestep 0 reads, found among the CSV's labels.
    window_offset_in_timesteps: i64,
}

impl WeatherSeries {
    /// `Weather.read_series`: keep the twelve columns of the entry's frame and the window's offset.
    ///
    /// `hisim_cache::csv::read_csv` reads the columns by their header names and the index as the
    /// rows' standard-time labels; `WindowOffset.resolve` finds the row of the run's start among
    /// them and checks that the window's last timestep lies on the run's even grid.
    ///
    /// # Errors
    /// A `KeyError` naming a column the file lacks; a `ValueError` naming an unreadable field or
    /// an unreadable window start; a `WindowOffsetError` when the labels do not cover the window.
    fn read(path: &str, config: &WeatherConfig, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        let columns: Vec<&'static str> = LIST_ATTRIBUTE_PER_COLUMN.iter().map(|(column, _)| *column).collect();
        let frame = hisim_cache::csv::read_csv(path, &columns, Some(INDEX_NAME))?;
        let timesteps = usize::try_from(parameters.timesteps).map_err(|_| {
            Refusal::value_error(format!(
                "The run has {} timesteps, which is not a number of rows.",
                parameters.timesteps
            ))
        })?;
        let window = Window::new(path, &parameters.start_date, timesteps, parameters.seconds_per_timestep)?;
        let source = format!("The weather series of {} ({})", config.source_path, config.data_source.value());
        let offset = resolve(&frame.labels, frame.labels_have_time_zone, &window, &source)?;
        let offset = i64::try_from(offset).map_err(|_| {
            Refusal::value_error(format!(
                "The weather series of {path} starts at row {offset}, which is not a Python row."
            ))
        })?;
        Self::from_frame(frame.values, offset)
    }

    /// Pair the frame's columns, in `LIST_ATTRIBUTE_PER_COLUMN` order, with the attributes they fill.
    ///
    /// # Errors
    /// A `KeyError` refusal if the frame holds fewer columns than the twelve the component reads.
    fn from_frame(values: Vec<Vec<f64>>, offset: i64) -> Result<Self, Refusal> {
        let mut columns = values.into_iter();
        Ok(Self {
            dni_list: take_column(&mut columns, "dni_list")?,
            dhi_list: take_column(&mut columns, "dhi_list")?,
            ghi_list: take_column(&mut columns, "ghi_list")?,
            temperature_list: take_column(&mut columns, "temperature_list")?,
            altitude_list: take_column(&mut columns, "altitude_list")?,
            azimuth_list: take_column(&mut columns, "azimuth_list")?,
            apparent_zenith_list: take_column(&mut columns, "apparent_zenith_list")?,
            wind_speed_list: take_column(&mut columns, "wind_speed_list")?,
            pressure_list: take_column(&mut columns, "pressure_list")?,
            dniextra_list: take_column(&mut columns, "dniextra_list")?,
            daily_average_outside_temperature_list_in_celsius: take_column(
                &mut columns,
                "daily_average_outside_temperature_list_in_celsius",
            )?,
            relative_humidity_list_in_percent: take_column(&mut columns, "relative_humidity_list_in_percent")?,
            window_offset_in_timesteps: offset,
        })
    }

    /// The twelve values `Weather.i_simulate` reads at one timestep, gathered before anything is
    /// published.
    ///
    /// Python publishes as it indexes, but a row past the series' end must leave the simulator's
    /// outputs untouched, so the reads happen first and a refusal sets no output.
    ///
    /// # Errors
    /// An `IndexError` refusal if the first short series has no row for `offset + timestep`.
    fn row(&self, timestep: i64) -> Result<WeatherRow, Refusal> {
        let row = self.window_offset_in_timesteps.checked_add(timestep).ok_or_else(|| {
            Refusal::new("IndexError", format!("list index out of range: no row for timestep {timestep}."))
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

/// `Weather.read_series`'s next column of the frame, under the attribute it fills.
///
/// # Errors
/// A `KeyError` refusal if the frame holds fewer than twelve columns.
fn take_column(columns: &mut impl Iterator<Item = Vec<f64>>, name: &'static str) -> Result<Series, Refusal> {
    let values = columns.next().ok_or_else(|| {
        Refusal::new("KeyError", format!("The weather series from the cache file has no column {name:?}."))
    })?;
    Ok(Series { name, values })
}

/// The twelve values of one row of the source's year, named by the quantity each publishes.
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

/// `Weather.build_calculation_inputs`: the DTO the producer is a pure function of.
///
/// Everything the calculation depends on is taken from the configuration, the run's parameters and
/// the station header; the data file enters as the hash of its contents rather than as its path.
/// The component's name, its location label, the design day, the predictive-control flag and the
/// run's window are not fields of the DTO and therefore not part of its key.
///
/// # Errors
/// A `FileNotFoundError` refusal if none of the source's files exists; an `OSError` refusal if one
/// that exists cannot be read.
fn build_calculation_inputs(
    config: &WeatherConfig,
    parameters: &SimulationParameters,
    location: &StationHeader,
) -> Result<WeatherSeriesInputs, Refusal> {
    Ok(WeatherSeriesInputs {
        data_source: config.data_source,
        source_content_hash: WeatherSourceFiles::content_hash(config.data_source, &config.source_path)?,
        year: parameters.year,
        seconds_per_timestep: parameters.seconds_per_timestep,
        latitude_in_degrees: location.latitude,
        longitude_in_degrees: location.longitude,
        source_path: config.source_path.clone(),
    })
}

/// `Weather.series_cache_key`: the key of the prepared series under the producer's artifact kind.
///
/// # Errors
/// A `ValueError` refusal if the build embedded no producer manifest or the DTO has no canonical
/// JSON form.
fn series_cache_key(inputs: &WeatherSeriesInputs) -> Result<CacheKey, Refusal> {
    CacheKey::for_producer(ARTIFACT_KIND, &inputs.key_json()?)
}

/// `Weather.cache_entry`: look the series up under its key in the run's cache directories.
///
/// # Errors
/// A `ValueError` refusal naming the artifact kind, the digest and the directories when no
/// validated entry is found. Python would compute the series and file it; this component refuses.
fn cache_entry(key: &CacheKey, directories: &[String]) -> Result<String, Refusal> {
    lookup_producer(key, directories)
}

/// What `i_prepare_simulation` derives on a cache hit, up to and including the series' key.
///
/// # Errors
/// A `ValueError` refusal for an unreadable header or key; a `FileNotFoundError` refusal when no
/// data file exists.
pub(crate) fn preparation_key(config: &WeatherConfig, parameters: &SimulationParameters) -> Result<CacheKey, Refusal> {
    let location = get_coordinates(&config.source_path, config.data_source)?;
    series_cache_key(&build_calculation_inputs(config, parameters, &location)?)
}

/// `Weather.i_prepare_simulation` on a cache hit: find the entry by its key, read its twelve whole
/// series and resolve the run's first row.
///
/// # Errors
/// Every refusal of the station header, the content hash, the key, the entry lookup, the CSV's
/// columns and the window's labels, with Python's exception class.
fn i_prepare_simulation(
    config: &WeatherConfig,
    parameters: &SimulationParameters,
) -> Result<(WeatherSeries, String), Refusal> {
    let key = preparation_key(config, parameters)?;
    let path = cache_entry(&key, &parameters.cache_directories)?;
    Ok((WeatherSeries::read(&path, config, parameters)?, key.digest))
}

/// `Weather.SERIES_ARTIFACT_KEY`: the sim repository key the weather publishes its series' key digest under, which the
/// PV and the building put into their own cache keys (D20 of the engine spec).
pub const SERIES_ARTIFACT_KEY: &str = "weather_series_artifact_key";

/// `Weather` as a whole Rust component: the preparation, the whole series and the step.
#[derive(Debug)]
pub struct WeatherTwin {
    /// The twelve series over the source's whole year and the row the run's timestep 0 reads.
    series: WeatherSeries,
    /// The digest of the series' cache key, which `i_prepare_simulation` publishes under [`SERIES_ARTIFACT_KEY`].
    series_artifact_key: String,
    /// `Weather.last_timestep_with_update`: the last timestep whose row was published, -1 before the first.
    last_timestep_with_update: i64,
    /// The twelve outputs, bound to their positions in the call's output list once, at construction.
    outputs: WeatherOutputs,
}

impl WeatherTwin {
    /// `Weather.i_simulate`: publish the twelve outputs in the step's order, with the pressure
    /// converted into Pa.
    ///
    /// The series are read into `row` first; the pressure's product by 100 is the only arithmetic
    /// in the step and follows Python's `self.pressure_list[row] * 100` exactly.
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

/// `Weather.MODELS_NO_DEVICE`: it stands for no device, so it reports no KPIs and costs nothing.
impl hisim_postprocessing::ComponentKpis for WeatherTwin {
    const MODELS_NO_DEVICE: bool = true;
}

impl Component for WeatherTwin {
    /// Build the whole weather from its configuration, the run's parameters and its ports.
    ///
    /// `Weather.__init__` refuses a set `weather_year`; a `predictive_control` weather writes into
    /// the simulation repository every step and is refused at construction. Nothing of Python's
    /// prepared series, attributes or state is read from the hand-over: the component finds its
    /// series by the producer's key and reads Python's cache entry itself.
    ///
    /// # Errors
    /// A `WeatherYearNotImplementedError` refusal for a set weather year; a `NotImplementedError`
    /// refusal for predictive control; a `ValueError` refusal for a missing configuration field,
    /// a port or a missing cache entry; a `FileNotFoundError` refusal for a missing data file.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = WeatherConfig::from_fields(&handover.config)?;
        refuse_a_set_weather_year(parameters)?;
        if config.predictive_control {
            return Err(Refusal::new(
                "NotImplementedError",
                format!(
                    "The weather {} writes the 24 h temperature forecast into the simulation repository every step, which a Rust component cannot reach.",
                    handover.component_name
                ),
            ));
        }
        let outputs = WeatherOutputs::bind(handover)?;
        let (series, series_artifact_key) = i_prepare_simulation(&config, parameters)?;
        Ok(Self { series, series_artifact_key, last_timestep_with_update: -1, outputs })
    }

    /// `Weather.__init__` declares the same twelve outputs in every configuration; the declaration reads the realized
    /// configuration and the run's parameters, including Python's own check of a set `weather_year`.
    ///
    /// # Errors
    /// A `WeatherYearNotImplementedError` refusal for a set weather year; a `ValueError` refusal for a missing or
    /// mistyped configuration field or an unknown data source.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    /// `Weather.i_simulate`: publish one row of the source's year on the first free pass of a new
    /// timestep.
    ///
    /// # Errors
    /// An `IndexError` refusal for a row past the series' end, with no output published and the
    /// remembered timestep left as it was.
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

    /// `Weather.i_restore_state`: nothing to restore; `last_timestep_with_update` survives every
    /// pass of a timestep.
    fn restore_state(&mut self) {}

    /// `last_timestep_with_update` under its snapshot path, as Python's `int`.
    fn published(&self) -> Vec<(String, serde_json::Value)> {
        vec![(SERIES_ARTIFACT_KEY.to_string(), serde_json::Value::String(self.series_artifact_key.clone()))]
    }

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
