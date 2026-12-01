//! `hisim/components/weather/calculation.py`: the producer that turns one data source's raw file into the full-year
//! frame of twelve columns, and every reader and helper it calls.
//!
//! The pipeline is the Python one, in its order: `read_source_data` (a reader per `WeatherDataSourceEnum`, then
//! `RelativeHumidity.checked`), `resample_to_one_minute` (`interpolate` for hourly sources, an in-place linear
//! interpolation for the sub-hourly ones), `get_extra_radiation` and `get_solarposition` on the one-minute index,
//! `aggregate_to_timestep`, `timestep_labels` and `calculate_daily_average_outside_temperature`.
//!
//! **Exact and tolerant columns.** The labels and the columns read from the file, their linear interpolation, their
//! resampled means, the daily average and Spencer's extraterrestrial irradiance are bit-identical to Python's:
//! pandas 3.1.0 parses floats with a correctly rounded converter (fast_float), so Rust's `str::parse::<f64>` agrees
//! on every shipped file; `resample_mean` reproduces `np.add.reduceat`, and the daily average reproduces numpy's
//! pairwise `mean`. The sun position and the DNI computed from it use numpy's AVX512 `arctan2`, `arcsin`, `arctan`,
//! `tan` and `power`, whose last bits libm's scalar functions do not always share, so those columns agree within
//! D7's relative 1e-9 / absolute 1e-12 tolerance. A tolerant producer computes in memory and writes nothing under
//! Python's cache key.
//!
//! `read_dwd_try_data` reads the `.dat` branch, since no processed `.csv` ships: the direct normal irradiance is
//! computed from the beam horizontal irradiance and the sun position. The `.csv` branch is implemented as well,
//! with its index read from the file's first column.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use chrono::Datelike;
use hisim_component::Refusal;
use serde::Deserialize;

use crate::irradiance;
use crate::resample::{bin_count, linear_interpolate, resample_mean};
use crate::simulation_day::timesteps_per_day;
use crate::solarposition;
use crate::time_index::{local_to_unixtime, standard_offset, LocalTime, TimeIndex, Zone};
use crate::transcendentals::{cos, PI};
use crate::window_offset;
use hisim_component::numpy_reductions::mean as numpy_mean;

/// `WeatherSeriesInputs`: everything the producer depends on, as `dataclasses.asdict` writes it, the data source as
/// its value (`DWD_TRY`, `NSRDB`, `NSRDB_15MIN`, `DWD_10MIN`, `DWD_15MIN`, `ERA5`, `EPW`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WeatherSeriesInputs {
    /// Which reader understands the file.
    pub data_source: String,
    /// `WeatherSourceFiles.content_hash` of the data file(s): key material, unused by the computation.
    pub source_content_hash: String,
    /// The simulated year every reader stamps its raw frame with.
    pub year: i64,
    /// The simulation's step length, in s.
    pub seconds_per_timestep: i64,
    /// The station's latitude, in degrees, from the file's own header.
    pub latitude_in_degrees: f64,
    /// The station's longitude, in degrees, from the file's own header.
    pub longitude_in_degrees: f64,
    /// Where the file is on this machine (the stem of a `.dat` file for the DWD test reference years and NSRDB).
    pub source_path: String,
}

/// The produced frame: one label per row, in the source's standard time as ISO text without a zone
/// (`2021-01-01T00:00:00`), and the twelve columns of `PRODUCED_COLUMNS` in their order.
#[derive(Debug, Clone, PartialEq)]
pub struct ProducedFrame {
    /// `ProducedFrame.INDEX_NAME`'s values, one per row.
    pub labels: Vec<String>,
    /// `(column name, one value per row)`, in the order of `PRODUCED_COLUMNS`.
    pub columns: Vec<(String, Vec<f64>)>,
}

/// `RelativeHumidity.COLUMN`: the humidity's name in the raw and the produced frame.
pub const RELATIVE_HUMIDITY_COLUMN: &str = "relative_humidity_in_percent";

/// The raw columns every reader provides and the producer carries forward to one-minute resolution.
pub const RAW_COLUMNS: [&str; 7] = ["DNI", "T", "DHI", "GHI", "Wspd", "Pressure", RELATIVE_HUMIDITY_COLUMN];

/// The columns of the produced frame, in the order the component and the cached CSV expect them.
pub const PRODUCED_COLUMNS: [&str; 12] = [
    "DNI",
    "DHI",
    "GHI",
    "t_out",
    "altitude",
    "azimuth",
    "apparent_zenith",
    "Wspd",
    "Pressure",
    "DNIextra",
    "t_out_daily_average",
    RELATIVE_HUMIDITY_COLUMN,
];

/// The number of hourly rows of a DWD test reference year, of NSRDB and of an EPW typical year.
const HOURS_PER_YEAR: usize = 8_760;

/// The rows of a 365-day year at quarter-hour resolution.
const QUARTER_HOURS_PER_YEAR: usize = 24 * 4 * 365;

/// The rows of a 365-day year at ten-minute resolution.
const TEN_MINUTES_PER_YEAR: usize = 24 * 6 * 365;

/// The zenith angle at which `calculate_direct_normal_irradiance` clamps the divisor's cosine.
const ZENITH_TOLERANCE_IN_DEGREES: f64 = 87.0;

/// One column of the frame: its name and its values.
type Columns = BTreeMap<&'static str, Vec<f64>>;

/// `WeatherDataSourceEnum` as the producer dispatches on it; the wire spelling is compared by name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DataSource {
    DwdTry,
    Nsrdb,
    Nsrdb15Min,
    Dwd10Min,
    Dwd15Min,
    Era5,
    Epw,
}

impl DataSource {
    /// `WeatherDataSourceEnum`'s values, as `dataclasses.asdict` and `json.dumps` write them.
    fn parse(value: &str) -> Result<Self, Refusal> {
        match value {
            "DWD_TRY" => Ok(Self::DwdTry),
            "NSRDB" => Ok(Self::Nsrdb),
            "NSRDB_15MIN" => Ok(Self::Nsrdb15Min),
            "DWD_10MIN" => Ok(Self::Dwd10Min),
            "DWD_15MIN" => Ok(Self::Dwd15Min),
            "ERA5" => Ok(Self::Era5),
            "EPW" => Ok(Self::Epw),
            _ => Err(Refusal::value_error(format!("Unsupported weather data source: {value}"))),
        }
    }

    /// `SUB_HOURLY_SOURCES`: the readers whose columns are interpolated in place at one minute.
    fn is_sub_hourly(self) -> bool {
        matches!(self, Self::Nsrdb15Min | Self::Dwd10Min | Self::Dwd15Min | Self::Era5)
    }

    /// `RelativeHumidity.FILE_COLUMNS`: the column's name in this source's file.
    fn humidity_file_column(self) -> &'static str {
        match self {
            Self::DwdTry => "RF",
            Self::Dwd10Min | Self::Dwd15Min | Self::Era5 => "relative_humidity",
            Self::Nsrdb | Self::Nsrdb15Min | Self::Epw => "Relative Humidity",
        }
    }
}

/// The seven raw columns of one reader's frame, named as `RAW_COLUMNS` names them.
struct RawColumns {
    dni: Vec<f64>,
    t: Vec<f64>,
    dhi: Vec<f64>,
    ghi: Vec<f64>,
    wspd: Vec<f64>,
    pressure: Vec<f64>,
    humidity: Vec<f64>,
}

impl RawColumns {
    /// `raw_data` as a dictionary of series keyed by column name.
    fn into_columns(self) -> Columns {
        BTreeMap::from([
            ("DNI", self.dni),
            ("T", self.t),
            ("DHI", self.dhi),
            ("GHI", self.ghi),
            ("Wspd", self.wspd),
            ("Pressure", self.pressure),
            (RELATIVE_HUMIDITY_COLUMN, self.humidity),
        ])
    }
}

/// A reader's raw frame: the seven columns and the index at the file's own resolution.
struct RawFrame {
    index: TimeIndex,
    columns: Columns,
}

/// A refusal with Python's `FileNotFoundError` class for a file that cannot be read.
fn read_text(path: &str) -> Result<String, Refusal> {
    fs::read_to_string(path).map_err(|error| {
        Refusal::new("FileNotFoundError", format!("The weather source file {path:?} cannot be read: {error}"))
    })
}

/// pandas 3.1.0's C parser converts floats with fast_float (correctly rounded), which is Rust's
/// `str::parse::<f64>`. A field pandas would read as missing becomes a NaN, which the humidity check refuses.
fn parse_float(text: &str) -> Result<f64, Refusal> {
    let trimmed = text.trim();
    if trimmed.is_empty() || matches!(trimmed, "NA" | "N/A" | "NULL" | "null" | "None") {
        return Ok(f64::NAN);
    }
    trimmed
        .parse::<f64>()
        .map_err(|error| Refusal::value_error(format!("The weather value {trimmed:?} is not a float: {error}")))
}

/// Every CSV record of a body, with the quoting and line endings Python's `csv.reader` and `pd.read_csv` accept.
fn csv_records(body: &str) -> Result<Vec<Vec<String>>, Refusal> {
    let mut reader = csv::ReaderBuilder::new().has_headers(false).flexible(true).from_reader(body.as_bytes());
    let mut records = Vec::new();
    for record in reader.records() {
        let record =
            record.map_err(|error| Refusal::value_error(format!("A weather CSV record is not readable: {error}")))?;
        records.push(record.iter().map(str::to_string).collect());
    }
    Ok(records)
}

/// `pd.read_csv(..., skiprows=...)`: the records below `skip_rows` *physical* lines, blanks included where the CSV
/// parser keeps them. A physical line is what pandas' skiprows counts, so blank lines above the header matter.
fn csv_after_skip(text: &str, skip_rows: usize) -> Result<Vec<Vec<String>>, Refusal> {
    let body = text.lines().skip(skip_rows).collect::<Vec<&str>>().join("\n");
    csv_records(&body)
}

/// Blank records are skipped by pandas' `skip_blank_lines`.
fn nonblank(record: &[String]) -> bool {
    !(record.is_empty() || (record.len() == 1 && record[0].trim().is_empty()))
}

/// The non-blank whitespace-separated records of a `.dat` file, below `skip_rows` physical lines.
fn whitespace_records(text: &str, skip_rows: usize) -> Vec<Vec<String>> {
    text.lines()
        .skip(skip_rows)
        .filter(|line| !line.trim().is_empty())
        .map(|line| line.split_whitespace().map(str::to_string).collect())
        .collect()
}

/// Split a table into its column header and its non-blank data rows; a byte order mark is dropped from the names.
fn split_table(records: &[Vec<String>], source: &str) -> Result<(Vec<String>, Vec<Vec<String>>), Refusal> {
    let header = records
        .first()
        .ok_or_else(|| Refusal::value_error(format!("The weather file {source} has no column header.")))?;
    let names: Vec<String> = header.iter().map(|name| name.trim_start_matches('\u{feff}').trim().to_string()).collect();
    let rows: Vec<Vec<String>> = records.iter().skip(1).filter(|row| nonblank(row)).cloned().collect();
    Ok((names, rows))
}

/// One named column of a table, as float64 values in the file's row order.
fn named_column(header: &[String], rows: &[Vec<String>], name: &str, source: &str) -> Result<Vec<f64>, Refusal> {
    let column = header.iter().position(|column| column == name).ok_or_else(|| {
        Refusal::value_error(format!("The weather file {source} has no column {name:?}; it has {header:?}."))
    })?;
    rows.iter()
        .map(|row| {
            let field = row.get(column).ok_or_else(|| {
                Refusal::value_error(format!("A row of the weather file {source} has no column {name:?}."))
            })?;
            parse_float(field)
        })
        .collect()
}

/// `read_station_coordinates`: the longitude and latitude from the second row, under the first row's names.
fn read_station_coordinates(text: &str, source: &str) -> Result<(f64, f64), Refusal> {
    let body = text.lines().take(2).collect::<Vec<&str>>().join("\n");
    let records = csv_records(&body)?;
    let names = records
        .first()
        .ok_or_else(|| Refusal::value_error(format!("The weather file {source} has no column header.")))?;
    let values = records
        .get(1)
        .ok_or_else(|| Refusal::value_error(format!("The weather file {source} has no station metadata row.")))?;
    let mut coordinates = [0.0; 2];
    for (position, name) in ["longitude", "latitude"].iter().enumerate() {
        let column = names.iter().position(|column| column == name).ok_or_else(|| {
            Refusal::value_error(format!("The weather file {source} states no {name:?} in its header."))
        })?;
        let value = values
            .get(column)
            .ok_or_else(|| Refusal::value_error(format!("The weather file {source} has no value for {name:?}.")))?;
        coordinates[position] = parse_float(value)?;
    }
    Ok((coordinates[0], coordinates[1]))
}

/// A UTC index at 1 January 00:00 of `year`, one row every `period_seconds`.
fn utc_index(year: i64, period_seconds: i64, len: usize) -> Result<TimeIndex, Refusal> {
    Ok(TimeIndex {
        start_unixtime: local_to_unixtime(Zone::Utc, LocalTime::new(year as i32, 1, 1, 0, 0, 0))?,
        period_seconds,
        len,
        zone: Zone::Utc,
    })
}

/// An hourly index labelled at the middle of each hour, 1 January 00:30 of `year` in `zone`.
fn hourly_index(year: i64, zone: Zone, len: usize) -> Result<TimeIndex, Refusal> {
    Ok(TimeIndex {
        start_unixtime: local_to_unixtime(zone, LocalTime::new(year as i32, 1, 1, 0, 30, 0))?,
        period_seconds: 3_600,
        len,
        zone,
    })
}

/// `read_epw_data`'s fixed UTC offset: `datetime.timezone(timedelta(hours=float(header["Time Zone"])))` in seconds.
fn epw_zone_offset(first_line: &[String]) -> Result<i32, Refusal> {
    let value = first_line.get(8).ok_or_else(|| {
        Refusal::value_error(
            "The weather file (EPW) does not start with a LOCATION line of 10 fields, as the EPW format requires."
                .to_string(),
        )
    })?;
    let hours = parse_float(value)?;
    // timedelta rounds to whole microseconds, half to even; an EPW's offset is a whole number of minutes.
    let microseconds = (hours * 3_600_000_000.0).round_ties_even() as i64;
    Ok((microseconds / 1_000_000) as i32)
}

/// Python's `str[a:b]` slice on Unicode scalar values, which the DWD `.dat` coordinate lines are read with.
fn char_slice(line: &str, start: usize, end: usize) -> String {
    line.chars().skip(start).take(end.saturating_sub(start)).collect()
}

/// `calculate_direct_normal_irradiance_in_watt_per_square_meter`: a direct horizontal irradiance divided by the
/// cosine of the apparent zenith, clamped at `zenith_tol_in_degrees` first.
///
/// The zenith comes from `get_solarposition` on the raw index; `math.radians` is a multiplication by `pi / 180` and
/// `math.cos` is libm's. A NaN result is the `ValueError` Python raises for a gap in the file.
fn calculate_direct_normal_irradiance(
    direct_horizontal: &[f64],
    index: &TimeIndex,
    longitude: f64,
    latitude: f64,
) -> Result<Vec<f64>, Refusal> {
    let position = solarposition::get_solarposition(index, latitude, longitude);
    let mut dni = Vec::with_capacity(direct_horizontal.len());
    for (&irradiance, &zenith) in direct_horizontal.iter().zip(&position.apparent_zenith) {
        let clamped = if zenith > ZENITH_TOLERANCE_IN_DEGREES { ZENITH_TOLERANCE_IN_DEGREES } else { zenith };
        dni.push(irradiance / cos(clamped * (PI / 180.0)));
    }
    let missing = dni.iter().position(|value| value.is_nan());
    if let Some(row) = missing {
        return Err(Refusal::value_error(format!(
            "The direct normal irradiance is NaN at {row} of {} timesteps (lat={latitude}, lon={longitude}); a NaN \
             irradiance points at a gap in the weather file.",
            dni.len()
        )));
    }
    Ok(dni)
}

/// `read_dwd_try_data`: the hourly test reference year, from its `.dat` file or a processed `.csv` beside it.
fn read_dwd_try_data(filepath: &str, year: i64) -> Result<RawFrame, Refusal> {
    let dat_path = format!("{filepath}.dat");
    let text = read_text(&dat_path)?;
    let lines: Vec<&str> = text.lines().collect();
    let latitude_line = lines
        .get(1)
        .ok_or_else(|| Refusal::value_error(format!("The weather file {dat_path} has no latitude line.")))?;
    let longitude_line = lines
        .get(2)
        .ok_or_else(|| Refusal::value_error(format!("The weather file {dat_path} has no longitude line.")))?;
    let latitude = parse_float(&char_slice(latitude_line, 20, 37))?;
    let longitude = parse_float(&char_slice(longitude_line, 15, 30))?;
    let csv_path = format!("{filepath}.csv");
    if Path::new(&csv_path).is_file() {
        return read_dwd_try_csv(&csv_path);
    }
    let records = whitespace_records(&text, 31);
    let (header, all_rows) = split_table(&records, &dat_path)?;
    let rows = take_rows(&all_rows, HOURS_PER_YEAR, &dat_path)?;
    let t = named_column(&header, rows, "t", &dat_path)?;
    let pressure = named_column(&header, rows, "p", &dat_path)?;
    let wspd = named_column(&header, rows, "WG", &dat_path)?;
    let dhi = named_column(&header, rows, "D", &dat_path)?;
    let beam = named_column(&header, rows, "B", &dat_path)?;
    let humidity = named_column(&header, rows, "RF", &dat_path)?;
    let ghi = dhi.iter().zip(&beam).map(|(diffuse, direct)| diffuse + direct).collect();
    let index = hourly_index(year, Zone::Berlin, HOURS_PER_YEAR)?;
    let dni = calculate_direct_normal_irradiance(&beam, &index, longitude, latitude)?;
    Ok(RawFrame { index, columns: RawColumns { dni, t, dhi, ghi, wspd, pressure, humidity }.into_columns() })
}

/// The `.dat`-less branch of `read_dwd_try_data`: a processed `;`-separated CSV whose DNI is already computed.
fn read_dwd_try_csv(csv_path: &str) -> Result<RawFrame, Refusal> {
    let text = read_text(csv_path)?;
    let mut reader =
        csv::ReaderBuilder::new().has_headers(false).flexible(true).delimiter(b';').from_reader(text.as_bytes());
    let mut records: Vec<Vec<String>> = Vec::new();
    for record in reader.records() {
        let record =
            record.map_err(|error| Refusal::value_error(format!("A weather CSV record is not readable: {error}")))?;
        records.push(record.iter().map(|field| field.replace(',', ".")).collect());
    }
    let (header, rows) = split_table(&records, csv_path)?;
    let mut columns = Columns::new();
    for (name, file_name) in [
        ("DNI", "DNI"),
        ("T", "T"),
        ("DHI", "DHI"),
        ("GHI", "GHI"),
        ("Wspd", "Wspd"),
        ("Pressure", "Pressure"),
        (RELATIVE_HUMIDITY_COLUMN, "RF"),
    ] {
        columns.insert(name, named_column(&header, &rows, file_name, csv_path)?);
    }
    let stamps = rows
        .iter()
        .map(|row| parse_timestamp(row.first().map(String::as_str).unwrap_or("")))
        .collect::<Result<Vec<i64>, Refusal>>()?;
    let start =
        *stamps.first().ok_or_else(|| Refusal::value_error(format!("The weather file {csv_path} has no rows.")))?;
    Ok(RawFrame {
        index: TimeIndex { start_unixtime: start, period_seconds: 3_600, len: stamps.len(), zone: Zone::Berlin },
        columns,
    })
}

/// A timestamp of a processed CSV's index, read in UTC as `pd.to_datetime(..., utc=True)` does.
fn parse_timestamp(text: &str) -> Result<i64, Refusal> {
    let trimmed = text.trim();
    if let Ok(stamped) = chrono::DateTime::parse_from_rfc3339(trimmed) {
        return Ok(stamped.timestamp());
    }
    for format in ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"] {
        if let Ok(naive) = chrono::NaiveDateTime::parse_from_str(trimmed, format) {
            return Ok(naive.and_utc().timestamp());
        }
    }
    Err(Refusal::value_error(format!("The timestamp {trimmed:?} of a processed weather CSV is not a datetime.")))
}

/// `read_nsrdb_data`: the hourly NSRDB `.dat`, labelled at :30 in Europe/Berlin.
fn read_nsrdb_data(filepath: &str, year: i64) -> Result<RawFrame, Refusal> {
    let path = format!("{filepath}.dat");
    let text = read_text(&path)?;
    let records = csv_after_skip(&text, 11)?;
    let (header, all_rows) = split_table(&records, &path)?;
    // `data.drop(data.index[8761:8772])` leaves the 8760 hourly rows of the file.
    let rows = take_rows(&all_rows, HOURS_PER_YEAR, &path)?;
    let columns = RawColumns {
        dni: named_column(&header, rows, "DNI", &path)?,
        t: named_column(&header, rows, "Temperature", &path)?,
        dhi: named_column(&header, rows, "DHI", &path)?,
        ghi: named_column(&header, rows, "GHI", &path)?,
        wspd: named_column(&header, rows, "Wind Speed", &path)?,
        pressure: named_column(&header, rows, "Pressure", &path)?,
        humidity: named_column(&header, rows, "Relative Humidity", &path)?,
    };
    Ok(RawFrame { index: hourly_index(year, Zone::Berlin, HOURS_PER_YEAR)?, columns: columns.into_columns() })
}

/// `read_nsrdb_15min_data`: the quarter-hourly NSRDB export, in UTC.
fn read_nsrdb_15min_data(filepath: &str, year: i64) -> Result<RawFrame, Refusal> {
    let text = read_text(filepath)?;
    let records = csv_after_skip(&text, 2)?;
    let (header, all_rows) = split_table(&records, filepath)?;
    let rows = take_rows(&all_rows, QUARTER_HOURS_PER_YEAR, filepath)?;
    let columns = RawColumns {
        dni: named_column(&header, rows, "DNI", filepath)?,
        t: named_column(&header, rows, "Temperature", filepath)?,
        dhi: named_column(&header, rows, "DHI", filepath)?,
        ghi: named_column(&header, rows, "GHI", filepath)?,
        wspd: named_column(&header, rows, "Wind Speed", filepath)?,
        pressure: named_column(&header, rows, "Pressure", filepath)?,
        humidity: named_column(&header, rows, "Relative Humidity", filepath)?,
    };
    Ok(RawFrame { index: utc_index(year, 900, QUARTER_HOURS_PER_YEAR)?, columns: columns.into_columns() })
}

/// `read_dwd_10min_data`: the ten-minute DWD export, in UTC, its DNI computed from `GHI - DHI`.
fn read_dwd_10min_data(filepath: &str, year: i64) -> Result<RawFrame, Refusal> {
    let text = read_text(filepath)?;
    let records = csv_after_skip(&text, 2)?;
    let (longitude, latitude) = read_station_coordinates(&text, filepath)?;
    let (header, all_rows) = split_table(&records, filepath)?;
    let rows = take_rows(&all_rows, TEN_MINUTES_PER_YEAR, filepath)?;
    let dwd = DwdColumns::read(&header, rows, filepath)?;
    let direct_horizontal: Vec<f64> = dwd.ghi.iter().zip(&dwd.dhi).map(|(global, diffuse)| global - diffuse).collect();
    let index = utc_index(year, 600, TEN_MINUTES_PER_YEAR)?;
    let dni = calculate_direct_normal_irradiance(&direct_horizontal, &index, longitude, latitude)?;
    Ok(RawFrame {
        index,
        columns: RawColumns {
            dni,
            t: dwd.t,
            dhi: dwd.dhi,
            ghi: dwd.ghi,
            wspd: dwd.wspd,
            pressure: dwd.pressure,
            humidity: dwd.humidity,
        }
        .into_columns(),
    })
}

/// `read_dwd_15min_data`: the quarter-hourly DWD export, in UTC, one index row per row of the file.
fn read_dwd_15min_data(filepath: &str, year: i64) -> Result<RawFrame, Refusal> {
    let text = read_text(filepath)?;
    let records = csv_after_skip(&text, 2)?;
    let (longitude, latitude) = read_station_coordinates(&text, filepath)?;
    let (header, rows) = split_table(&records, filepath)?;
    let dwd = DwdColumns::read(&header, &rows, filepath)?;
    let direct_horizontal: Vec<f64> = dwd.ghi.iter().zip(&dwd.dhi).map(|(global, diffuse)| global - diffuse).collect();
    let index = utc_index(year, 900, rows.len())?;
    let dni = calculate_direct_normal_irradiance(&direct_horizontal, &index, longitude, latitude)?;
    Ok(RawFrame {
        index,
        columns: RawColumns {
            dni,
            t: dwd.t,
            dhi: dwd.dhi,
            ghi: dwd.ghi,
            wspd: dwd.wspd,
            pressure: dwd.pressure,
            humidity: dwd.humidity,
        }
        .into_columns(),
    })
}

/// The columns of the shared DWD CSV layout, by the names its third line declares.
struct DwdColumns {
    t: Vec<f64>,
    pressure: Vec<f64>,
    wspd: Vec<f64>,
    dhi: Vec<f64>,
    ghi: Vec<f64>,
    humidity: Vec<f64>,
}

impl DwdColumns {
    /// Read the six columns the DWD ten- and fifteen-minute readers take.
    fn read(header: &[String], rows: &[Vec<String>], source: &str) -> Result<Self, Refusal> {
        Ok(Self {
            t: named_column(header, rows, "temperature", source)?,
            pressure: named_column(header, rows, "pressure", source)?,
            wspd: named_column(header, rows, "wind_speed", source)?,
            dhi: named_column(header, rows, "diffuse_irradiance", source)?,
            ghi: named_column(header, rows, "global_irradiance", source)?,
            humidity: named_column(header, rows, "relative_humidity", source)?,
        })
    }
}

/// `read_era5_data`: the hourly ERA5 export, in UTC, `DHI = GHI - direct_irradiance` and the DNI from the direct.
fn read_era5_data(filepath: &str, year: i64) -> Result<RawFrame, Refusal> {
    let text = read_text(filepath)?;
    let records = csv_after_skip(&text, 2)?;
    let (longitude, latitude) = read_station_coordinates(&text, filepath)?;
    let (header, all_rows) = split_table(&records, filepath)?;
    let rows = take_rows(&all_rows, HOURS_PER_YEAR, filepath)?;
    let t = named_column(&header, rows, "temperature", filepath)?;
    let pressure = named_column(&header, rows, "pressure", filepath)?;
    let wspd = named_column(&header, rows, "wind_speed", filepath)?;
    let ghi = named_column(&header, rows, "global_irradiance", filepath)?;
    let direct = named_column(&header, rows, "direct_irradiance", filepath)?;
    let humidity = named_column(&header, rows, "relative_humidity", filepath)?;
    let dhi = ghi.iter().zip(&direct).map(|(global, beam)| global - beam).collect();
    let index = utc_index(year, 3_600, HOURS_PER_YEAR)?;
    let dni = calculate_direct_normal_irradiance(&direct, &index, longitude, latitude)?;
    Ok(RawFrame { index, columns: RawColumns { dni, t, dhi, ghi, wspd, pressure, humidity }.into_columns() })
}

/// `EpwRecord.COLUMNS`: the zero-based positions of the fields a record takes, in `RAW_COLUMNS`' order.
const EPW_POSITIONS: [(usize, &str); 7] =
    [(14, "DNI"), (6, "T"), (15, "DHI"), (13, "GHI"), (21, "Wspd"), (9, "Pressure"), (8, RELATIVE_HUMIDITY_COLUMN)];

/// `read_epw_data`: the 8760 hourly records below an EPW's eight header lines, in the station's fixed UTC offset.
fn read_epw_data(filepath: &str, year: i64) -> Result<RawFrame, Refusal> {
    let text = read_text(filepath)?;
    let all_records = csv_records(&text)?;
    let first_line = all_records
        .first()
        .ok_or_else(|| Refusal::value_error(format!("The weather file {filepath} (EPW) has no LOCATION line.")))?;
    if first_line.len() != 10 || first_line.first().map(String::as_str) != Some("LOCATION") {
        return Err(Refusal::value_error(format!(
            "The weather file {filepath} (EPW) does not start with a LOCATION line of 10 fields, as the EPW format \
             requires; its first line is {first_line:?}."
        )));
    }
    let zone = Zone::Fixed(epw_zone_offset(first_line)?);
    let rows: Vec<Vec<String>> = csv_after_skip(&text, 8)?.into_iter().filter(|row| nonblank(row)).collect();
    if rows.len() != HOURS_PER_YEAR {
        return Err(Refusal::value_error(format!(
            "The weather file {filepath} (EPW) holds {} records below its 8 header lines; a typical meteorological \
             year holds {HOURS_PER_YEAR}, one per hour.",
            rows.len()
        )));
    }
    check_epw_stamps(&rows, filepath)?;
    let mut columns = Columns::new();
    for (position, name) in EPW_POSITIONS {
        let mut values = Vec::with_capacity(rows.len());
        for row in &rows {
            let field = row
                .get(position)
                .ok_or_else(|| Refusal::value_error(format!("An EPW record of {filepath} has no field {position}.")))?;
            let value = parse_float(field)?;
            values.push(if name == "Pressure" { value / 100.0 } else { value });
        }
        columns.insert(name, values);
    }
    Ok(RawFrame { index: hourly_index(year, zone, HOURS_PER_YEAR)?, columns })
}

/// The EPW records' month, day and hour stamps must be the hours of a 365-day year in order.
fn check_epw_stamps(rows: &[Vec<String>], filepath: &str) -> Result<(), Refusal> {
    for (position, row) in rows.iter().enumerate() {
        let month = epw_integer(row, 1, filepath)?;
        let day = epw_integer(row, 2, filepath)?;
        let hour = epw_integer(row, 3, filepath)?;
        let day_of_year = chrono::NaiveDate::from_ymd_opt(2021, month as u32, day as u32)
            .map(|date| i64::from(date.ordinal()))
            .ok_or_else(|| Refusal::value_error(format!("An EPW record of {filepath} has no valid date.")))?;
        if day_of_year * 24 + hour != position as i64 + 25 {
            return Err(Refusal::value_error(format!(
                "The records of the weather file {filepath} (EPW) are not the hours of a 365-day year in order: \
                 a record's month, day and hour do not match its position in the file."
            )));
        }
    }
    Ok(())
}

/// One integer field of an EPW record.
fn epw_integer(row: &[String], position: usize, filepath: &str) -> Result<i64, Refusal> {
    row.get(position)
        .ok_or_else(|| Refusal::value_error(format!("An EPW record of {filepath} has no field {position}.")))?
        .trim()
        .parse::<i64>()
        .map_err(|error| Refusal::value_error(format!("An EPW record of {filepath} has a non-integer field: {error}")))
}

/// Take the `expected` data rows of a file, refusing a short one as pandas' index assignment does.
fn take_rows<'a>(rows: &'a [Vec<String>], expected: usize, source: &str) -> Result<&'a [Vec<String>], Refusal> {
    if rows.len() < expected {
        return Err(Refusal::value_error(format!(
            "The weather file {source} holds {} data rows, its reader needs {expected}.",
            rows.len()
        )));
    }
    Ok(&rows[..expected])
}

/// `RelativeHumidity.checked`: refuse a humidity series with a missing value or one outside 0 to 100 percent.
fn checked_humidity(frame: &RawFrame, inputs: &WeatherSeriesInputs, source: DataSource) -> Result<(), Refusal> {
    let file_column = source.humidity_file_column();
    let humidity = frame.columns.get(RELATIVE_HUMIDITY_COLUMN).ok_or_else(|| {
        Refusal::value_error(format!(
            "The weather file {:?} ({}) has no relative humidity column {file_column:?}.",
            inputs.source_path, inputs.data_source
        ))
    })?;
    let outside: Vec<usize> = humidity
        .iter()
        .enumerate()
        .filter(|(_, value)| value.is_nan() || !(0.0..=100.0).contains(*value))
        .map(|(row, _)| row)
        .collect();
    if let Some(&first) = outside.first() {
        let instant = frame.index.unixtime_i64(first);
        let label = crate::time_index::iso_label(instant + standard_offset(frame.index.zone, instant)?)?;
        return Err(Refusal::value_error(format!(
            "The relative humidity column {file_column:?} of the weather file {:?} ({}) is missing or outside \
             0.0 to 100.0 % at {} of {} rows, the first at {label} with {}.",
            inputs.source_path,
            inputs.data_source,
            outside.len(),
            humidity.len(),
            humidity[first]
        )));
    }
    Ok(())
}

/// `read_source_data`: the reader its data source names, then `RelativeHumidity.checked`.
fn read_source_data(inputs: &WeatherSeriesInputs) -> Result<RawFrame, Refusal> {
    let source = DataSource::parse(&inputs.data_source)?;
    let path = &inputs.source_path;
    let year = inputs.year;
    let frame = match source {
        DataSource::Nsrdb => read_nsrdb_data(path, year)?,
        DataSource::DwdTry => read_dwd_try_data(path, year)?,
        DataSource::Nsrdb15Min => read_nsrdb_15min_data(path, year)?,
        DataSource::Dwd10Min => read_dwd_10min_data(path, year)?,
        DataSource::Dwd15Min => read_dwd_15min_data(path, year)?,
        DataSource::Era5 => read_era5_data(path, year)?,
        DataSource::Epw => read_epw_data(path, year)?,
    };
    checked_humidity(&frame, inputs, source)?;
    Ok(frame)
}

/// `interpolate`: pad an hourly series at the year's first midnight and the end of its last hour, then interpolate
/// to one minute. The humidity is padded with its first sample, the other columns with zero.
fn interpolate(
    values: &[f64],
    year: i64,
    zone: Zone,
    pad_start_with_first_sample: bool,
) -> Result<(TimeIndex, Vec<f64>), Refusal> {
    let start = local_to_unixtime(zone, LocalTime::new(year as i32, 1, 1, 0, 0, 0))?;
    let end_of_last_hour = start + 1_800 + ((values.len() - 1) as i64) * 3_600 + 29 * 60;
    let end_of_year = local_to_unixtime(zone, LocalTime::new(year as i32, 12, 31, 23, 59, 0))?;
    let end = end_of_last_hour.min(end_of_year);
    let len = (end - start) / 60 + 1;
    let first = *values.first().ok_or_else(|| Refusal::value_error("An hourly weather series has no rows."))?;
    let last = *values.last().ok_or_else(|| Refusal::value_error("An hourly weather series has no rows."))?;
    let mut padded = Vec::with_capacity(values.len() + 2);
    padded.push(if pad_start_with_first_sample { first } else { 0.0 });
    padded.extend_from_slice(values);
    padded.push(last);
    let mut positions = Vec::with_capacity(values.len() + 2);
    positions.push(0usize);
    positions.extend((0..values.len()).map(|row| 30 + row * 60));
    positions.push(len as usize - 1);
    let index = TimeIndex { start_unixtime: start, period_seconds: 60, len: len as usize, zone };
    Ok((index, linear_interpolate(&padded, &positions, len as usize)))
}

/// `resample_to_one_minute`: sub-hourly columns are interpolated between their own samples, hourly ones padded.
fn resample_to_one_minute(raw: &RawFrame, inputs: &WeatherSeriesInputs) -> Result<(TimeIndex, Columns), Refusal> {
    let source = DataSource::parse(&inputs.data_source)?;
    let raw_len = raw.index.len;
    let minutes_per_sample = (raw.index.period_seconds / 60) as usize;
    let mut one_minute = Columns::new();
    let index = if source.is_sub_hourly() {
        let len = (raw_len - 1) * minutes_per_sample + 1;
        let positions: Vec<usize> = (0..raw_len).map(|row| row * minutes_per_sample).collect();
        for name in RAW_COLUMNS {
            let values = raw
                .columns
                .get(name)
                .ok_or_else(|| Refusal::value_error(format!("The raw weather frame has no column {name}.")))?;
            one_minute.insert(name, linear_interpolate(values, &positions, len));
        }
        raw.index.one_minute(raw.index.start_unixtime, len)
    } else {
        let mut padded_index = None;
        for name in RAW_COLUMNS {
            let values = raw
                .columns
                .get(name)
                .ok_or_else(|| Refusal::value_error(format!("The raw weather frame has no column {name}.")))?;
            let (index, interpolated) =
                interpolate(values, inputs.year, raw.index.zone, name == RELATIVE_HUMIDITY_COLUMN)?;
            one_minute.insert(name, interpolated);
            padded_index = Some(index);
        }
        padded_index.ok_or_else(|| Refusal::value_error("The raw weather frame has no columns."))?
    };
    Ok((index, one_minute))
}

/// `aggregate_to_timestep`: a resample mean of every column unless the step is 60 s, in which case only the wind
/// speed is resampled (a no-op on an already-minutely series).
fn aggregate_to_timestep(columns: &Columns, seconds_per_timestep: i64) -> Result<Columns, Refusal> {
    if seconds_per_timestep <= 0 {
        return Err(Refusal::value_error(format!("The timestep {seconds_per_timestep} s cannot be resampled.")));
    }
    if seconds_per_timestep != 60 {
        return Ok(columns.iter().map(|(name, series)| (*name, resample_mean(series, seconds_per_timestep))).collect());
    }
    let mut aggregated: Columns = columns.iter().map(|(name, series)| (*name, series.clone())).collect();
    let wind = columns.get("Wspd").ok_or_else(|| Refusal::value_error("The weather frame has no Wspd column."))?;
    aggregated.insert("Wspd", resample_mean(wind, seconds_per_timestep));
    Ok(aggregated)
}

/// `timestep_labels`: one label per produced row, the start of its resampling bin in the source's standard time.
fn timestep_labels(one_minute: &TimeIndex, seconds_per_timestep: i64) -> Result<Vec<String>, Refusal> {
    let len = bin_count(one_minute.len, seconds_per_timestep);
    window_offset::standard_time_labels(&one_minute.bins(seconds_per_timestep, len))
}

/// `calculate_daily_average_outside_temperature`: a day's numpy mean held over its timesteps, with the loop's
/// off-by-one: the timestep at a block boundary takes the average of the block before it, and the first timestep
/// has no earlier block to belong to.
fn calculate_daily_average_outside_temperature(
    temperature_list: &[f64],
    seconds_per_timestep: i64,
) -> Result<Vec<f64>, Refusal> {
    let timestep_24h = timesteps_per_day(seconds_per_timestep)?;
    if temperature_list.is_empty() {
        return Ok(Vec::new());
    }
    let blocks = (temperature_list.len() - 1) / timestep_24h + 1;
    let complete_blocks = blocks.min(temperature_list.len() / timestep_24h);
    let mut block_average = vec![0.0; blocks];
    for block in 0..complete_blocks {
        block_average[block] = numpy_mean(&temperature_list[block * timestep_24h..(block + 1) * timestep_24h]);
    }
    if blocks > complete_blocks {
        block_average[complete_blocks] = numpy_mean(&temperature_list[complete_blocks * timestep_24h..]);
    }
    Ok((0..temperature_list.len()).map(|row| block_average[row.saturating_sub(1) / timestep_24h]).collect())
}

/// `produce_weather_series`: the full-year frame of one data source's file.
///
/// # Errors
/// Every refusal of Python's producer with its exception class: `FileNotFoundError` for a missing file, `ValueError`
/// for an unsupported data source, a humidity outside 0 to 100 %, an EPW short of a year, a step that does not
/// divide a day, or a file without a column a reader needs.
pub fn produce_weather_series(inputs: &WeatherSeriesInputs) -> Result<ProducedFrame, Refusal> {
    let raw_data = read_source_data(inputs)?;
    let (one_minute_index, one_minute) = resample_to_one_minute(&raw_data, inputs)?;
    let dni_extra = irradiance::get_extra_radiation(&one_minute_index)?;
    let solar_position =
        solarposition::get_solarposition(&one_minute_index, inputs.latitude_in_degrees, inputs.longitude_in_degrees);
    let mut columns = one_minute;
    columns.insert("DNIextra", dni_extra);
    columns.insert("altitude", solar_position.elevation);
    columns.insert("azimuth", solar_position.azimuth);
    columns.insert("apparent_zenith", solar_position.apparent_zenith);
    let per_timestep = aggregate_to_timestep(&columns, inputs.seconds_per_timestep)?;
    let labels = timestep_labels(&one_minute_index, inputs.seconds_per_timestep)?;
    let temperature = per_timestep.get("T").ok_or_else(|| Refusal::value_error("The frame has no T column."))?;
    let daily_average = calculate_daily_average_outside_temperature(temperature, inputs.seconds_per_timestep)?;
    let mut produced = per_timestep;
    produced.insert("t_out_daily_average", daily_average);
    let series: Vec<(String, Vec<f64>)> = PRODUCED_COLUMNS
        .iter()
        .map(|&name| {
            let key = if name == "t_out" { "T" } else { name };
            let values = produced
                .remove(key)
                .ok_or_else(|| Refusal::value_error(format!("The produced frame has no column {key}.")))?;
            Ok((name.to_string(), values))
        })
        .collect::<Result<_, Refusal>>()?;
    Ok(ProducedFrame { labels, columns: series })
}

/// Read the inputs' JSON text and produce the frame.
///
/// # Errors
/// A `ValueError` refusal if the text is not `WeatherSeriesInputs`; then every refusal of
/// [`produce_weather_series`].
pub fn produce_weather_series_json(inputs_json: &str) -> Result<ProducedFrame, Refusal> {
    let inputs: WeatherSeriesInputs = serde_json::from_str(inputs_json)
        .map_err(|error| Refusal::value_error(format!("The weather producer's inputs are not readable: {error}.")))?;
    produce_weather_series(&inputs)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A small set of inputs whose source path is deliberately not a readable file.
    fn inputs(data_source: &str, source_path: &str) -> WeatherSeriesInputs {
        WeatherSeriesInputs {
            data_source: data_source.to_string(),
            source_content_hash: "a hash".to_string(),
            year: 2021,
            seconds_per_timestep: 900,
            latitude_in_degrees: 50.77,
            longitude_in_degrees: 6.08,
            source_path: source_path.to_string(),
        }
    }

    /// The twelve produced names are the seven raw columns, the air temperature's new name, the sun position, the
    /// extraterrestrial irradiance and the daily average.
    #[test]
    fn the_produced_columns_have_the_names_the_component_reads() {
        assert_eq!(PRODUCED_COLUMNS.len(), 12);
        assert_eq!(PRODUCED_COLUMNS[0], "DNI");
        assert_eq!(PRODUCED_COLUMNS[3], "t_out");
        assert_eq!(PRODUCED_COLUMNS[9], "DNIextra");
        assert_eq!(PRODUCED_COLUMNS[10], "t_out_daily_average");
        assert_eq!(PRODUCED_COLUMNS[11], RELATIVE_HUMIDITY_COLUMN);
        for name in RAW_COLUMNS.iter().filter(|name| **name != "T") {
            assert!(PRODUCED_COLUMNS.contains(name), "{name} is carried forward");
        }
    }

    /// Rust's parse is pandas 3.1.0's correctly rounded conversion: a decimal that is halfway between two doubles
    /// goes to the even one, and pandas' missing-value spellings become NaN.
    #[test]
    fn the_csv_float_parse_is_correctly_rounded() {
        assert_eq!(parse_float("0.1").expect("a float"), 1.0 / 10.0);
        assert_eq!(parse_float("1.5").expect("a float"), 3.0 / 2.0);
        assert_eq!(parse_float("1e3").expect("a float"), 1_000.0);
        // 2^53 + 1 is not representable; the nearest double is 2^53.
        assert_eq!(parse_float("9007199254740993").expect("a float"), 9_007_199_254_740_992.0);
        assert!(parse_float("").expect("a missing value").is_nan());
        assert!(parse_float(" NA ").expect("a missing value").is_nan());
        let refusal = parse_float("not a number").expect_err("a refusal");
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("not a number"), "{refusal}");
    }

    /// An unsupported data source is a ValueError that names it, raised before any file is opened.
    #[test]
    fn an_unsupported_data_source_is_refused_before_a_file_is_opened() {
        let error = DataSource::parse("GRIB").expect_err("a refusal");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("GRIB"));
        let error = produce_weather_series(&inputs("GRIB", "/no/such/file")).expect_err("a refusal");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("GRIB"));
    }

    /// A reader whose file is absent raises Python's FileNotFoundError, not a ValueError, and names
    /// the path it could not open: a caller could not otherwise tell a misspelled source path from a
    /// broken reader.
    #[test]
    fn a_missing_file_is_a_file_not_found_error() {
        let error = produce_weather_series(&inputs("NSRDB", "/no/such/weather_stem")).expect_err("a refusal");
        assert_eq!(error.class_name, "FileNotFoundError", "{error}");
        assert!(error.message.contains("weather_stem"), "{error}");
        let error = produce_weather_series(&inputs("ERA5", "/no/such/weather.csv")).expect_err("a refusal");
        assert_eq!(error.class_name, "FileNotFoundError", "{error}");
        assert!(error.message.contains("weather.csv"), "{error}");
    }

    /// A humidity outside 0 to 100 % is a ValueError naming the file column and the number of offending rows.
    #[test]
    fn a_humidity_outside_its_range_is_refused() {
        let frame = RawFrame {
            index: TimeIndex { start_unixtime: 0, period_seconds: 3_600, len: 3, zone: Zone::Utc },
            columns: BTreeMap::from([(RELATIVE_HUMIDITY_COLUMN, vec![50.0, 120.0, 50.0])]),
        };
        let error = checked_humidity(&frame, &inputs("ERA5", "a.csv"), DataSource::Era5).expect_err("a refusal");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("relative_humidity"), "{}", error.message);
        assert!(error.message.contains("1 of 3"), "{}", error.message);
        let mut without = RawFrame { index: frame.index.clone(), columns: Columns::new() };
        without.columns.remove(RELATIVE_HUMIDITY_COLUMN);
        let error = checked_humidity(&without, &inputs("ERA5", "a.csv"), DataSource::Era5).expect_err("a refusal");
        assert_eq!(error.class_name, "ValueError", "{error}");
        assert!(error.message.contains("relative humidity column"), "{error}");
    }

    /// An EPW with fewer than 8760 records is a ValueError naming the record count, before its stamps are read.
    #[test]
    fn an_epw_short_of_a_year_is_refused() {
        let path = std::env::temp_dir().join(format!("hisim_weather_short_epw_{}.epw", std::process::id()));
        let mut text = String::from("LOCATION,CITY,ST,COUNTRY,TMY3,725650,39.83,-104.65,-7.0,1650.0\n");
        for _ in 1..8 {
            text.push_str("HEADER,1,2,3,4,5,6,7,8,9,10\n");
        }
        let record = vec!["0"; 35].join(",");
        for _ in 0..HOURS_PER_YEAR - 24 {
            text.push_str(&record);
            text.push('\n');
        }
        fs::write(&path, text).expect("a written test file");
        let error = produce_weather_series(&inputs("EPW", path.to_str().expect("a path"))).expect_err("a refusal");
        let _ = fs::remove_file(&path);
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("8736"), "{}", error.message);
    }

    /// An input JSON that is not a WeatherSeriesInputs is a ValueError naming the inputs as unreadable,
    /// with the producer's public entry point; a caller whose JSON lacks a field needs that message.
    #[test]
    fn unreadable_inputs_are_a_value_error() {
        let error = produce_weather_series_json("{}").expect_err("a refusal");
        assert_eq!(error.class_name, "ValueError", "{error}");
        assert!(error.message.contains("inputs are not readable"), "{error}");
    }

    /// The daily average holds a day's mean over its timesteps, with the loop's off-by-one at a block boundary and
    /// an incomplete last block averaged over what it has.
    #[test]
    fn the_daily_average_keeps_the_off_by_one() {
        let mut temperatures = vec![0.0; 96];
        temperatures.extend(vec![2.0; 96]);
        let averages = calculate_daily_average_outside_temperature(&temperatures, 900).expect("averages");
        assert_eq!(averages.len(), temperatures.len());
        assert_eq!(averages[0], 0.0);
        assert_eq!(averages[95], 0.0);
        assert_eq!(averages[96], 0.0, "the timestep at the boundary belongs to the block before it");
        assert_eq!(averages[97], 2.0);
        assert_eq!(averages[191], 2.0);
        temperatures.push(4.0);
        let averages = calculate_daily_average_outside_temperature(&temperatures, 900).expect("averages");
        assert_eq!(averages.len(), 193);
        assert_eq!(averages[192], 2.0, "the last timestep still reads the complete block's mean");
        let refusal = calculate_daily_average_outside_temperature(&temperatures, 700).expect_err("a refusal");
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("700"), "{refusal}");
    }

    /// The hourly padding puts a zero at midnight, the samples at :30 of each hour, and the last sample at the end
    /// of the last hour; halfway between two samples is their mean.
    #[test]
    fn the_hourly_padding_and_interpolation_follow_the_samples() {
        let (index, values) = interpolate(&[2.0, 6.0], 2021, Zone::Utc, false).expect("a series");
        assert_eq!(index.period_seconds, 60);
        assert_eq!(values.len(), 120);
        assert_eq!(values[0], 0.0);
        assert_eq!(values[30], 2.0);
        assert_eq!(values[60], 4.0);
        assert_eq!(values[90], 6.0);
        assert_eq!(values[119], 6.0);
        let (_, humidity) = interpolate(&[2.0, 6.0], 2021, Zone::Utc, true).expect("a series");
        assert_eq!(humidity[0], 2.0, "the humidity is padded with its first sample");
    }

    /// At a one-minute step only the wind speed is resampled; at a longer step every column is.
    #[test]
    fn the_aggregation_resamples_all_columns_or_only_the_wind() {
        let mut columns = Columns::new();
        columns.insert("T", vec![3.0; 30]);
        columns.insert("Wspd", vec![5.0; 30]);
        let minutely = aggregate_to_timestep(&columns, 60).expect("a frame");
        assert_eq!(minutely["T"], vec![3.0; 30]);
        assert_eq!(minutely["Wspd"], vec![5.0; 30]);
        let quarter_hourly = aggregate_to_timestep(&columns, 900).expect("a frame");
        assert_eq!(quarter_hourly["T"], vec![3.0, 3.0]);
        assert_eq!(quarter_hourly["Wspd"], vec![5.0, 5.0]);
        let refusal = aggregate_to_timestep(&columns, 0).expect_err("a refusal");
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("0 s"), "{refusal}");
    }

    /// A resampled frame's labels are one per bin, evenly spaced in the source's standard time.
    #[test]
    fn the_labels_are_one_per_bin() {
        let index = TimeIndex {
            start_unixtime: local_to_unixtime(Zone::Utc, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a date"),
            period_seconds: 60,
            len: 31,
            zone: Zone::Utc,
        };
        let labels = timestep_labels(&index, 900).expect("labels");
        assert_eq!(labels, ["2021-01-01T00:00:00", "2021-01-01T00:15:00", "2021-01-01T00:30:00"]);
    }
}
