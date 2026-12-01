//! `hisim/components/weather/calculation.py`: the parts of the weather producer the whole component needs.
//!
//! Python's `Weather.i_prepare_simulation` reads the station's header (`get_coordinates`,
//! `StationHeader.read`), hashes the bytes of every file its reader may open
//! (`WeatherSourceFiles.content_hash`) and builds the frozen DTO `WeatherSeriesInputs`, whose key-material
//! fields name the prepared series' cache key. The producer itself (`produce_weather_series`, the raw
//! readers, the sun position) stays Python's until bead 4fhq.62: this module ports only what the
//! component does before the first step on a cache hit.
//!
//! `hisim_cache::producer_key` computes the canonical JSON and the digest from the producer manifest
//! the build embeds; the DTO here supplies only its own key material, with `source_path` left out as
//! Python's `KeyMaterial.PAYLOAD` leaves it.

use std::collections::BTreeMap;
use std::path::Path;

use hisim_component::{Refusal, WireEnum, WireEnumMember};
use serde_json::json;
use sha2::{Digest, Sha256};

/// `calculation.ARTIFACT_KIND`: the producer's artifact kind, also the prefix of its cache entry.
pub const ARTIFACT_KIND: &str = "weather_series";

/// `ProducedFrame.INDEX_NAME`: the produced frame's index, its first column in the cache file.
pub const INDEX_NAME: &str = "standard_time";

/// `WeatherDataSourceEnum`: which reader understands the configured weather file.
///
/// Every member carries its own name as its serialized value; only member identity matters. The
/// mapping of a data source to its files and its header labels lives beside the enum, as Python's
/// `WeatherSourceFiles.SUFFIXES` and `StationHeader.CSV_COLUMNS` live beside theirs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WeatherDataSourceEnum {
    /// `DWD_TRY`: a DWD test reference year, a `.dat` file and an optional `.csv` beside it.
    DwdTry,
    /// `NSRDB`: an hourly NSRDB export, a `.dat` file.
    Nsrdb,
    /// `NSRDB_15MIN`: a 15-minute NSRDB CSV export.
    Nsrdb15Min,
    /// `DWD_10MIN`: a 10-minute DWD CSV export.
    Dwd10Min,
    /// `DWD_15MIN`: a 15-minute DWD CSV export.
    Dwd15Min,
    /// `ERA5`: an ERA5 CSV export, whose header the DWD exports share.
    Era5,
    /// `EPW`: an EnergyPlus weather file, whose `LOCATION` line states the station.
    Epw,
}

impl WireEnum for WeatherDataSourceEnum {
    const PYTHON_NAME: &'static str = "WeatherDataSourceEnum";
    const MEMBERS: &'static [Self] =
        &[Self::DwdTry, Self::Nsrdb, Self::Nsrdb15Min, Self::Dwd10Min, Self::Dwd15Min, Self::Era5, Self::Epw];

    fn wire_member(self) -> WireEnumMember<Self> {
        let value = match self {
            Self::DwdTry => "DWD_TRY",
            Self::Nsrdb => "NSRDB",
            Self::Nsrdb15Min => "NSRDB_15MIN",
            Self::Dwd10Min => "DWD_10MIN",
            Self::Dwd15Min => "DWD_15MIN",
            Self::Era5 => "ERA5",
            Self::Epw => "EPW",
        };
        WireEnumMember::new(value, value, Self::wire_spellings(self), self)
    }
}

impl WeatherDataSourceEnum {
    /// The one accepted wire spelling of a member: Python writes an enum's value, which is its name.
    fn wire_spellings(self) -> &'static [&'static str] {
        match self {
            Self::DwdTry => &["DWD_TRY"],
            Self::Nsrdb => &["NSRDB"],
            Self::Nsrdb15Min => &["NSRDB_15MIN"],
            Self::Dwd10Min => &["DWD_10MIN"],
            Self::Dwd15Min => &["DWD_15MIN"],
            Self::Era5 => &["ERA5"],
            Self::Epw => &["EPW"],
        }
    }

    /// `WeatherSourceFiles.SUFFIXES`: the suffixes appended to the configured path, in hashing order.
    /// The empty string means the path is the file itself.
    pub fn suffixes(self) -> &'static [&'static str] {
        match self {
            Self::DwdTry => &[".dat", ".csv"],
            Self::Nsrdb => &[".dat"],
            Self::Nsrdb15Min | Self::Dwd10Min | Self::Dwd15Min | Self::Era5 | Self::Epw => &[""],
        }
    }

    /// `StationHeader.CSV_COLUMNS`: the name, latitude and longitude labels of a CSV export's first
    /// two rows, or `None` for a format whose header has another layout.
    pub fn csv_columns(self) -> Option<(&'static str, &'static str, &'static str)> {
        match self {
            Self::Nsrdb15Min => Some(("Location ID", "Latitude", "Longitude")),
            Self::Dwd10Min | Self::Dwd15Min | Self::Era5 => Some(("location", "latitude", "longitude")),
            Self::DwdTry | Self::Nsrdb | Self::Epw => None,
        }
    }
}

/// `Weather.LIST_ATTRIBUTE_PER_COLUMN`'s columns and the attributes they fill, in the producer's order.
///
/// The components' attribute names are kept in [`crate::weather::WeatherSeries`]; this list is the
/// reading order of the cache file's twelve columns, looked up by header name rather than position.
pub const LIST_ATTRIBUTE_PER_COLUMN: [(&str, &str); 12] = [
    ("DNI", "dni_list"),
    ("DHI", "dhi_list"),
    ("GHI", "ghi_list"),
    ("t_out", "temperature_list"),
    ("altitude", "altitude_list"),
    ("azimuth", "azimuth_list"),
    ("apparent_zenith", "apparent_zenith_list"),
    ("Wspd", "wind_speed_list"),
    ("Pressure", "pressure_list"),
    ("DNIextra", "dniextra_list"),
    ("t_out_daily_average", "daily_average_outside_temperature_list_in_celsius"),
    ("relative_humidity_in_percent", "relative_humidity_list_in_percent"),
];

/// `StationHeader`: the station's name and coordinates, read by label from a weather file's header.
#[derive(Debug, Clone, PartialEq)]
pub struct StationHeader {
    /// The station's name, as the file spells it.
    pub name: String,
    /// Latitude, in degrees, Python's `float()` of the header's text.
    pub latitude: f64,
    /// Longitude, in degrees, Python's `float()` of the header's text.
    pub longitude: f64,
}

/// `StationHeader.DAT_LABELS`: the German labels of a `.dat` header (place, latitude, longitude).
const DAT_LABELS: (&str, &str, &str) = ("Ort", "Breitengrad", "Längengrad");
/// `StationHeader.EPW_LABELS`: the fields of the `LOCATION` line the component reads.
const EPW_LABELS: (&str, &str, &str) = ("City", "Latitude", "Longitude");
/// `StationHeader.EPW_LOCATION_FIELDS`: the ten fields of an EPW file's first line, in the format's order.
const EPW_LOCATION_FIELDS: [&str; 10] =
    ["LOCATION", "City", "State", "Country", "Data Source", "WMO", "Latitude", "Longitude", "Time Zone", "Elevation"];
/// `StationHeader.DAT_HEADER_LINES`: how many lines of a `.dat` file the station block is looked for in.
const DAT_HEADER_LINES: usize = 3;
/// The UTF-8 byte-order mark `open(..., encoding="utf-8-sig")` drops from a `.dat` file's first line.
const BYTE_ORDER_MARK: char = '\u{feff}';

impl StationHeader {
    /// `StationHeader.read`: read the station's name, latitude and longitude from the header.
    ///
    /// The EPW format states them in its `LOCATION` line, the four CSV exports in a first row of
    /// column names over a second row of values, and the `.dat` formats in `label : value` lines at
    /// the top of `<source_path>.dat`. A header that lacks one of its three labels is refused with
    /// Python's `ValueError`, naming the label and the labels the file does carry.
    ///
    /// # Errors
    /// A `ValueError` refusal if the file cannot be read as text, its EPW `LOCATION` line has another
    /// shape, a label is missing, or a coordinate's text is not a Python float.
    pub fn read(filepath: &str, source_enum: WeatherDataSourceEnum) -> Result<Self, Refusal> {
        let (header, path, labels) = if source_enum == WeatherDataSourceEnum::Epw {
            (Self::read_epw_header(filepath)?, filepath.to_string(), EPW_LABELS)
        } else if let Some(columns) = source_enum.csv_columns() {
            (Self::read_csv_header(filepath)?, filepath.to_string(), columns)
        } else {
            let path = format!("{filepath}.dat");
            (Self::read_dat_header(&path)?, path, DAT_LABELS)
        };
        let (name_label, latitude_label, longitude_label) = labels;
        for label in [name_label, latitude_label, longitude_label] {
            if !header.contains_key(label) {
                let found: Vec<&str> = header.keys().map(String::as_str).collect();
                return Err(Refusal::value_error(format!(
                    "The weather file {path} ({}) states no '{label}' in its header; it has {found:?}.",
                    source_enum.python_value()
                )));
            }
        }
        let Some(name) = header.get(name_label) else {
            return Err(Refusal::value_error(format!("The weather file {path} has no {name_label:?} in its header.")));
        };
        let Some(latitude_text) = header.get(latitude_label) else {
            return Err(Refusal::value_error(format!(
                "The weather file {path} has no {latitude_label:?} in its header."
            )));
        };
        let Some(longitude_text) = header.get(longitude_label) else {
            return Err(Refusal::value_error(format!(
                "The weather file {path} has no {longitude_label:?} in its header."
            )));
        };
        Ok(Self {
            name: name.clone(),
            latitude: python_float(latitude_text, &path, latitude_label)?,
            longitude: python_float(longitude_text, &path, longitude_label)?,
        })
    }

    /// `StationHeader.read_csv_header`: pair the column names of the first row with the second row's
    /// values, as `dict(zip(names, values))` does.
    ///
    /// # Errors
    /// A `ValueError` refusal if the file cannot be read as UTF-8 text.
    pub fn read_csv_header(filepath: &str) -> Result<BTreeMap<String, String>, Refusal> {
        let text = read_utf8(filepath)?;
        let mut rows = csv_rows(&text, 2).into_iter();
        let names = rows.next().unwrap_or_default();
        let values = rows.next().unwrap_or_default();
        let mut header = BTreeMap::new();
        for (name, value) in names.into_iter().zip(values) {
            header.insert(name, value);
        }
        Ok(header)
    }

    /// `StationHeader.read_dat_header`: read the `label : value` lines at the top of a `.dat` file,
    /// dropping a byte order mark before the first label and the whitespace around each part.
    ///
    /// # Errors
    /// A `ValueError` refusal if the file cannot be read as UTF-8 text.
    pub fn read_dat_header(filepath: &str) -> Result<BTreeMap<String, String>, Refusal> {
        let text = read_utf8(filepath)?;
        let text = text.strip_prefix(BYTE_ORDER_MARK).unwrap_or(&text);
        let text = text.replace("\r\n", "\n").replace('\r', "\n");
        let mut header = BTreeMap::new();
        for line in text.lines().take(DAT_HEADER_LINES) {
            if let Some((label, value)) = line.split_once(':') {
                header.insert(label.trim().to_string(), value.trim().to_string());
            }
        }
        Ok(header)
    }

    /// `StationHeader.read_epw_header`: read the ten fields of the first line's `LOCATION` record.
    ///
    /// # Errors
    /// A `ValueError` refusal if the file cannot be read as UTF-8 text, or its first line is not a
    /// `LOCATION` line of ten fields.
    pub fn read_epw_header(filepath: &str) -> Result<BTreeMap<String, String>, Refusal> {
        let text = read_utf8(filepath)?;
        let values: Vec<String> = csv_rows(&text, 1)
            .into_iter()
            .next()
            .unwrap_or_default()
            .into_iter()
            .map(|value| value.trim().to_string())
            .collect();
        if values.len() != EPW_LOCATION_FIELDS.len() || values.first().map(String::as_str) != Some("LOCATION") {
            return Err(Refusal::value_error(format!(
                "The weather file {filepath} (EPW) does not start with a LOCATION line of {} fields, as the EPW format requires; its first line is {values:?}.",
                EPW_LOCATION_FIELDS.len()
            )));
        }
        Ok(EPW_LOCATION_FIELDS.iter().zip(values).map(|(field, value)| ((*field).to_string(), value)).collect())
    }
}

/// `get_coordinates`: read the station header of a weather data file.
///
/// # Errors
/// A `ValueError` refusal if the header cannot be read or lacks one of its labels.
pub fn get_coordinates(filepath: &str, source_enum: WeatherDataSourceEnum) -> Result<StationHeader, Refusal> {
    StationHeader::read(filepath, source_enum)
}

/// `WeatherSourceFiles`: which files one configured source path stands for, and their content hash.
pub struct WeatherSourceFiles;

impl WeatherSourceFiles {
    /// `WeatherSourceFiles.ABSENT`: what a suffix contributes when no file of that name exists.
    pub const ABSENT: &'static str = "absent";

    /// `WeatherSourceFiles.candidates`: the `(suffix, path)` pairs the reader may open, in order.
    pub fn candidates(data_source: WeatherDataSourceEnum, source_path: &str) -> Vec<(&'static str, String)> {
        data_source.suffixes().iter().map(|suffix| (*suffix, format!("{source_path}{suffix}"))).collect()
    }

    /// `WeatherSourceFiles.content_hash`: sha256 over every candidate file, in `SUFFIXES` order.
    ///
    /// Each candidate contributes its suffix, a NUL byte, the file's bytes (or `absent` when the
    /// path names no file) and a NUL byte. A `.csv` beside a DWD test reference year is optional,
    /// so its absence is part of the hash. No file at all is Python's `FileNotFoundError`, naming
    /// every candidate.
    ///
    /// # Errors
    /// A `FileNotFoundError` refusal if no candidate exists; an `OSError` refusal if a file that
    /// exists cannot be read.
    pub fn content_hash(data_source: WeatherDataSourceEnum, source_path: &str) -> Result<String, Refusal> {
        let candidates = Self::candidates(data_source, source_path);
        let mut digest = Sha256::new();
        let mut found = false;
        for (suffix, path) in &candidates {
            digest.update(suffix.as_bytes());
            digest.update([0]);
            if Path::new(path).is_file() {
                found = true;
                let bytes = std::fs::read(path).map_err(|error| {
                    Refusal::new("OSError", format!("The weather data file {path} cannot be read: {error}."))
                })?;
                digest.update(&bytes);
            } else {
                digest.update(Self::ABSENT.as_bytes());
            }
            digest.update([0]);
        }
        if !found {
            let looked_for: Vec<&str> = candidates.iter().map(|(_, path)| path.as_str()).collect();
            return Err(Refusal::new(
                "FileNotFoundError",
                format!(
                    "The weather source {source_path:?} for data source {} names no file that exists; looked for: {}.",
                    data_source.python_value(),
                    looked_for.join(", ")
                ),
            ));
        }
        Ok(format!("{:x}", digest.finalize()))
    }
}

/// `WeatherSeriesInputs`: everything the producer depends on, and nothing else.
///
/// `source_path` is the payload that pairs with `source_content_hash`; it travels with the DTO but
/// is excluded from its key material, as Python's `KeyMaterial.PAYLOAD` marks it. The run's window
/// is not a field: the produced frame covers the source's whole year.
#[derive(Debug, Clone, PartialEq)]
pub struct WeatherSeriesInputs {
    /// Which reader understands the file and therefore which columns and resampling apply.
    pub data_source: WeatherDataSourceEnum,
    /// `WeatherSourceFiles.content_hash` of the file or files behind `source_path`.
    pub source_content_hash: String,
    /// The simulated year.
    pub year: i64,
    /// The simulation's step length, in s.
    pub seconds_per_timestep: i64,
    /// The station's latitude in degrees, read from its own header.
    pub latitude_in_degrees: f64,
    /// The station's longitude in degrees, read from its own header.
    pub longitude_in_degrees: f64,
    /// Where the file is on this machine: payload, not key material.
    pub source_path: String,
}

impl WeatherSeriesInputs {
    /// `CanonicalJson.dumps`: the canonical JSON of the DTO's key-material fields, keys sorted and
    /// the enum by its value, as `hisim_cache::canonical_json` computes it.
    ///
    /// # Errors
    /// A `ValueError` refusal if the build embedded no producer manifest, a coordinate is not
    /// finite, or the DTO has no canonical JSON form.
    pub fn key_json(&self) -> Result<String, Refusal> {
        for (name, value) in
            [("latitude_in_degrees", self.latitude_in_degrees), ("longitude_in_degrees", self.longitude_in_degrees)]
        {
            if !value.is_finite() {
                return Err(Refusal::value_error(format!(
                    "DTO field {name:?} holds the non-finite float {value:?}, which has no canonical JSON form."
                )));
            }
        }
        let dto = json!({
            "data_source": self.data_source.python_value(),
            "source_content_hash": self.source_content_hash,
            "year": self.year,
            "seconds_per_timestep": self.seconds_per_timestep,
            "latitude_in_degrees": self.latitude_in_degrees,
            "longitude_in_degrees": self.longitude_in_degrees,
        });
        hisim_cache::canonical_json(&dto.to_string())
    }
}

/// `float()` of a header's coordinate text: Python strips surrounding whitespace, accepts
/// underscores between digits, and refuses anything else with a `ValueError`.
fn python_float(text: &str, filepath: &str, label: &str) -> Result<f64, Refusal> {
    let trimmed = text.trim();
    let characters: Vec<char> = trimmed.chars().collect();
    let mut without_underscores = String::with_capacity(trimmed.len());
    for (position, &character) in characters.iter().enumerate() {
        if character == '_' {
            let surrounded = position > 0
                && characters.get(position + 1).is_some_and(|next| next.is_ascii_digit())
                && characters[position - 1].is_ascii_digit();
            if !surrounded {
                return Err(not_a_float(text, filepath, label));
            }
        } else {
            without_underscores.push(character);
        }
    }
    without_underscores.parse::<f64>().map_err(|_| not_a_float(text, filepath, label))
}

/// The `ValueError` of a header's coordinate text that does not name a Python float.
fn not_a_float(text: &str, filepath: &str, label: &str) -> Refusal {
    Refusal::value_error(format!(
        "The weather file {filepath} states {label} as {text:?}, which does not name a float."
    ))
}

/// `open(filepath, encoding="utf-8")`: read a header as text.
///
/// A missing file is Python's `FileNotFoundError` from `open`, before the content hash is built.
fn read_utf8(filepath: &str) -> Result<String, Refusal> {
    let bytes = std::fs::read(filepath).map_err(|error| {
        let class = if error.kind() == std::io::ErrorKind::NotFound { "FileNotFoundError" } else { "OSError" };
        Refusal::new(class, format!("The weather file {filepath} cannot be read as a header: {error}."))
    })?;
    String::from_utf8(bytes).map_err(|error| {
        Refusal::new("UnicodeDecodeError", format!("The weather file {filepath} is not UTF-8 text: {error}."))
    })
}

/// The first `limit` rows of a CSV file as `csv.reader` reads them, with universal newlines,
/// quoted fields and doubled quotes. An empty line is an empty row, as it is in Python.
fn csv_rows(text: &str, limit: usize) -> Vec<Vec<String>> {
    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let mut rows: Vec<Vec<String>> = Vec::new();
    let mut row: Vec<String> = Vec::new();
    let mut field = String::new();
    let mut in_quotes = false;
    let mut at_start = true;
    let mut characters = normalized.chars().peekable();
    while let Some(character) = characters.next() {
        if in_quotes {
            if character == '"' && characters.peek() == Some(&'"') {
                field.push('"');
                characters.next();
            } else if character == '"' {
                in_quotes = false;
            } else {
                field.push(character);
            }
        } else if character == '"' && at_start {
            in_quotes = true;
            at_start = false;
        } else if character == ',' {
            row.push(std::mem::take(&mut field));
            at_start = true;
        } else if character == '\n' {
            if row.is_empty() && field.is_empty() {
                rows.push(Vec::new());
            } else {
                row.push(std::mem::take(&mut field));
                rows.push(std::mem::take(&mut row));
            }
            at_start = true;
            if rows.len() >= limit {
                return rows;
            }
        } else {
            field.push(character);
            at_start = false;
        }
    }
    if !row.is_empty() || !field.is_empty() {
        row.push(field);
        rows.push(row);
    }
    rows.truncate(limit);
    rows
}

#[cfg(test)]
mod tests {
    //! The CSV header reader's quoting and line endings, which the shipped files do not all show.

    use super::*;

    /// A quoted comma, a doubled quote and CRLF line endings must not shift the header's labels.
    #[test]
    fn csv_rows_read_quotes_and_universal_newlines() {
        let rows = csv_rows("a,\"b,c\",\"d\"\"e\"\r\n1,2,3\r\n", 2);
        assert_eq!(rows, vec![vec!["a", "b,c", "d\"e"], vec!["1", "2", "3"]]);
        assert_eq!(csv_rows("", 2), Vec::<Vec<String>>::new());
    }

    /// Python's `float()` strips whitespace, accepts underscores between digits, parses a decimal
    /// correctly rounded to the nearest double and keeps a NaN's bits: a header reader that split the
    /// text at its decimal point, or added an integer part to a fractional one, would key the series
    /// under coordinates whose last bits differ from the station's.
    #[test]
    fn a_coordinate_text_is_read_as_python_reads_it() {
        assert_eq!(python_float("  51.25\t", "weather.dat", "Breitengrad").expect("a float"), 51.25);
        assert_eq!(python_float("-1_0.5", "weather.dat", "Breitengrad").expect("a float"), -10.5);
        assert_eq!(python_float("nan", "weather.dat", "Breitengrad").expect("a float").to_bits(), f64::NAN.to_bits());
        // 2^53 + 1 lies halfway between two doubles; round-to-even gives 2^53, not 2^53 + 2.
        assert_eq!(
            python_float("9007199254740993", "weather.dat", "Breitengrad").expect("a float"),
            (2.0_f64).powi(53)
        );
        let refusal = not_a_float("1__0", "weather.dat", "Breitengrad");
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("1__0"), "{refusal}");
    }
}
