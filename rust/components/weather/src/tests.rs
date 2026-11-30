//! Unit tests of what the component harness cannot name: every shipped station header and content
//! hash against Python's, the DTO's canonical JSON and key, the classes of every refusal, the
//! validation of a cache entry, and the step's whole-series indexing past the run's window.
//!
//! The hand-overs are built from the shape of a whole component's hand-over (`/task/handover_example.json`):
//! the realized configuration, the run's simulation parameters with its cache directories and its
//! twelve output names, and none of the prepared series. Each test's cache is a fresh temporary
//! directory, so a test never depends on the volume a run records its traces with.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step, WireEnum};
use serde_json::{json, Value};

use crate::caching::{entry_filename, CacheKey};
use crate::calculation::{
    get_coordinates, WeatherDataSourceEnum, WeatherSeriesInputs, WeatherSourceFiles, ARTIFACT_KIND,
};
use crate::weather::{preparation_key, WeatherConfig, LAST_TIMESTEP_WITH_UPDATE};
use crate::WeatherTwin;

/// The repository's weather data, as a realized configuration names it.
const WEATHER_DIRECTORY: &str = "/workspace/hisim/inputs/weather";
/// The twelve columns of the produced frame, in the order `Weather.LIST_ATTRIBUTE_PER_COLUMN` reads.
const FRAME_COLUMNS: [&str; 13] = [
    "standard_time",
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
    "relative_humidity_in_percent",
];

/// One shipped data file per data source, with the values Python's `StationHeader.read`,
/// `WeatherSourceFiles.content_hash` and `CanonicalJson.dumps(WeatherSeriesInputs(...))` give for it.
#[derive(Debug)]
struct ShippedSource {
    /// The data source's wire spelling.
    wire: &'static str,
    /// The path below the weather inputs' directory.
    relative: &'static str,
    /// The station's name, as Python reads it.
    name: &'static str,
    /// Latitude in degrees, as Python's `float()` reads it.
    latitude: f64,
    /// Longitude in degrees, as Python's `float()` reads it.
    longitude: f64,
    /// `WeatherSourceFiles.content_hash` of the data source's candidate files.
    hash: &'static str,
    /// `CanonicalJson.dumps` of the DTO for a 2021 run at 900 s (recorded from Python).
    dto_json: &'static str,
}

/// The seven data sources, including ERA5, which shares a shipped CSV's header layout with the DWD
/// exports but ships no file of its own. Recorded with `python -c` from the Python calculation module.
const SHIPPED: &[ShippedSource] = &[
    ShippedSource {
        wire: "DWD_TRY",
        relative: "test-reference-years_1995-2012_1-location/data_processed/aachen_center",
        name: "Aachen Innenstadt",
        latitude: 50.76922839713459,
        longitude: 6.0983619036603,
        hash: "aaafcf2795b85b7a5871360ce85397b77fa21c2a22948450aa0bd07eb7db8063",
        dto_json: "{\"data_source\":\"DWD_TRY\",\"latitude_in_degrees\":50.76922839713459,\"longitude_in_degrees\":6.0983619036603,\"seconds_per_timestep\":900,\"source_content_hash\":\"aaafcf2795b85b7a5871360ce85397b77fa21c2a22948450aa0bd07eb7db8063\",\"year\":2021}",
    },
    ShippedSource {
        wire: "NSRDB",
        relative: "NSRDB/Madrid/Madrid",
        name: "Madrid",
        latitude: 40.45,
        longitude: -3.7,
        hash: "56777a95471bd75d3c3eb485b9f289cab5bf2147d34631dca4d11b72b97d6270",
        dto_json: "{\"data_source\":\"NSRDB\",\"latitude_in_degrees\":40.45,\"longitude_in_degrees\":-3.7,\"seconds_per_timestep\":900,\"source_content_hash\":\"56777a95471bd75d3c3eb485b9f289cab5bf2147d34631dca4d11b72b97d6270\",\"year\":2021}",
    },
    ShippedSource {
        wire: "NSRDB_15MIN",
        relative: "NSRDB_15min/Paris/403286_48.85_2.34_2019.csv",
        name: "403286",
        latitude: 48.85,
        longitude: 2.34,
        hash: "d39ccb57b6f5542ec6517f784697f4462130a5253e3109f940084d3e38faf7bb",
        dto_json: "{\"data_source\":\"NSRDB_15MIN\",\"latitude_in_degrees\":48.85,\"longitude_in_degrees\":2.34,\"seconds_per_timestep\":900,\"source_content_hash\":\"d39ccb57b6f5542ec6517f784697f4462130a5253e3109f940084d3e38faf7bb\",\"year\":2021}",
    },
    ShippedSource {
        wire: "DWD_10MIN",
        relative: "dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv",
        name: "AACHEN",
        latitude: 50.775,
        longitude: 6.083,
        hash: "8d82b577645ed16b4c821bf4f001235c5666b34924a07ffba77541505e0b2ada",
        dto_json: "{\"data_source\":\"DWD_10MIN\",\"latitude_in_degrees\":50.775,\"longitude_in_degrees\":6.083,\"seconds_per_timestep\":900,\"source_content_hash\":\"8d82b577645ed16b4c821bf4f001235c5666b34924a07ffba77541505e0b2ada\",\"year\":2021}",
    },
    ShippedSource {
        wire: "DWD_15MIN",
        relative: "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv",
        name: "Duesseldorf",
        latitude: 51.296,
        longitude: 6.7686,
        hash: "7cb438944016182dfb59366d0ee5914d604073afa3403c169caf50ca3fc84ab7",
        dto_json: "{\"data_source\":\"DWD_15MIN\",\"latitude_in_degrees\":51.296,\"longitude_in_degrees\":6.7686,\"seconds_per_timestep\":900,\"source_content_hash\":\"7cb438944016182dfb59366d0ee5914d604073afa3403c169caf50ca3fc84ab7\",\"year\":2021}",
    },
    ShippedSource {
        wire: "ERA5",
        relative: "dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv",
        name: "AACHEN",
        latitude: 50.775,
        longitude: 6.083,
        hash: "8d82b577645ed16b4c821bf4f001235c5666b34924a07ffba77541505e0b2ada",
        dto_json: "{\"data_source\":\"ERA5\",\"latitude_in_degrees\":50.775,\"longitude_in_degrees\":6.083,\"seconds_per_timestep\":900,\"source_content_hash\":\"8d82b577645ed16b4c821bf4f001235c5666b34924a07ffba77541505e0b2ada\",\"year\":2021}",
    },
    ShippedSource {
        wire: "EPW",
        relative: "EPW/Denver_Intl_AP/725650TYCST.epw",
        name: "DENVER INTL AP",
        latitude: 39.83,
        longitude: -104.65,
        hash: "49e8fdeb9d572617768df3a475835af13054eb6d85391dd30842c28d1aad6aea",
        dto_json: "{\"data_source\":\"EPW\",\"latitude_in_degrees\":39.83,\"longitude_in_degrees\":-104.65,\"seconds_per_timestep\":900,\"source_content_hash\":\"49e8fdeb9d572617768df3a475835af13054eb6d85391dd30842c28d1aad6aea\",\"year\":2021}",
    },
];

/// The absolute path of one shipped data file.
fn source_path(case: &ShippedSource) -> String {
    format!("{WEATHER_DIRECTORY}/{}", case.relative)
}

/// Whether this build embedded a producer manifest; a key needs one, a header or a hash does not.
fn manifest_present() -> bool {
    hisim_cache::producer_manifest().is_ok()
}

/// A fresh, unique temporary directory for one test's cache or header file.
fn temporary_directory(label: &str) -> PathBuf {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let path = std::env::temp_dir().join(format!(
        "hisim-weather-test-{}-{}-{label}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir_all(&path).expect("a temporary directory");
    path
}

/// A hand-over of the example's shape: Aachen's test reference year, a June week at 900 s and one
/// cache directory on the volume the recorded runs name.
fn base_handover() -> Value {
    json!({
        "twin": "weather",
        "class": "hisim.components.weather.Weather",
        "component_name": "Weather",
        "config_class": "hisim.components.weather.config.WeatherConfig",
        "config": {
            "component_id": {"name": "Weather", "building": null, "unit": null},
            "location": "Aachen",
            "source_path": format!("{WEATHER_DIRECTORY}/test-reference-years_1995-2012_1-location/data_processed/aachen_center"),
            "data_source": "DWD_TRY",
            "heating_reference_temperature_in_celsius": -7.0,
            "predictive_control": false
        },
        "seconds_per_timestep": 900,
        "input_names": [],
        "connected_inputs": [],
        "output_names": [
            "TemperatureOutside", "DirectNormalIrradiance", "DirectNormalIrradianceExtra",
            "DiffuseHorizontalIrradiance", "GlobalHorizontalIrradiance", "Altitude", "Azimuth",
            "ApparentZenith", "WindSpeed", "Pressure", "RelativeHumidity",
            "DailyAverageOutsideTemperatures"
        ],
        "simulation_parameters": {
            "start_date": "2021-06-14T00:00:00",
            "end_date": "2021-06-21T00:00:00",
            "seconds_per_timestep": 900,
            "year": 2021,
            "timesteps": 672,
            "country": "DE",
            "weather_year": null,
            "part_load_above_seconds": 600.0,
            "surplus_control": true,
            "multiple_buildings": false,
            "cache_directories": ["/home/agent/hisim-cache"]
        },
        "attributes": {},
        "state_paths": [],
        "state_types": {}
    })
}

/// A hand-over of a short window read from one temporary cache directory.
fn window_handover(directory: &Path, start_date: &str, timesteps: i64, seconds_per_timestep: i64) -> Value {
    let mut handover = base_handover();
    handover["simulation_parameters"]["start_date"] = json!(start_date);
    handover["simulation_parameters"]["timesteps"] = json!(timesteps);
    handover["simulation_parameters"]["seconds_per_timestep"] = json!(seconds_per_timestep);
    handover["simulation_parameters"]["cache_directories"] = json!([directory.to_string_lossy().to_string()]);
    handover["seconds_per_timestep"] = json!(seconds_per_timestep);
    handover
}

/// Parse a hand-over.
fn parse(handover: &Value) -> Handover {
    Handover::parse(&handover.to_string()).expect("a hand-over")
}

/// The key the component derives from a hand-over before looking its entry up.
fn key_of(handover: &Value) -> CacheKey {
    let parsed = parse(handover);
    let config = WeatherConfig::from_fields(&parsed.config).expect("a configuration");
    preparation_key(&config, parsed.parameters().expect("simulation parameters")).expect("a series key")
}

/// Where the named entry would be in a cache directory.
fn entry_path(directory: &Path, key: &CacheKey) -> PathBuf {
    directory.join(entry_filename(&key.artifact_kind, &key.digest).expect("a filename"))
}

/// One row of the frame in its CSV column order; `base` is the row's outside temperature, and every
/// other value is one of the next eleven numbers, in the step's output order.
fn csv_row(base: f64) -> [f64; 12] {
    [
        base + 1.0,  // DNI
        base + 3.0,  // DHI
        base + 4.0,  // GHI
        base,        // t_out
        base + 5.0,  // altitude
        base + 6.0,  // azimuth
        base + 8.0,  // apparent_zenith
        base + 7.0,  // Wspd
        base + 9.0,  // Pressure
        base + 2.0,  // DNIextra
        base + 10.0, // t_out_daily_average
        base + 11.0, // relative_humidity_in_percent
    ]
}

/// The CSV Python's producer writes into a cache entry: one row per 15 minutes of 1 January 2021.
fn frame_csv(rows: &[[f64; 12]]) -> String {
    let mut text = format!("{}\n", FRAME_COLUMNS.join(","));
    for (index, row) in rows.iter().enumerate() {
        let minutes = index * 15;
        text.push_str(&format!("2021-01-01 {:02}:{:02}:00", minutes / 60, minutes % 60));
        for value in row {
            text.push(',');
            text.push_str(&format!("{value:?}"));
        }
        text.push('\n');
    }
    text
}

/// Write a validated entry (data and its `.meta`) of `rows` into `directory` and return its key.
fn write_valid_entry(directory: &Path, handover: &Value, rows: &[[f64; 12]]) -> CacheKey {
    let key = key_of(handover);
    let path = entry_path(directory, &key);
    std::fs::write(&path, frame_csv(rows)).expect("the cache entry");
    let companion = PathBuf::from(format!("{}.meta", path.display()));
    std::fs::write(companion, key.material.as_bytes()).expect("the entry's metadata");
    key
}

/// A weather built from a hand-over with a validated entry at the start of the source's year.
fn prepared_twin(rows: &[[f64; 12]]) -> (WeatherTwin, Handover) {
    let directory = temporary_directory("prepared");
    let value = window_handover(&directory, "2021-01-01T00:00:00", 2, 900);
    write_valid_entry(&directory, &value, rows);
    let parsed = parse(&value);
    let weather = WeatherTwin::from_handover(&parsed).expect("a prepared weather");
    (weather, parsed)
}

/// One unforced or forced call of the component; the weather has no inputs.
fn call(
    weather: &mut WeatherTwin,
    handover: &Handover,
    timestep: i64,
    force_convergence: bool,
) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    weather.simulate(Step { timestep, force_convergence }, &[], &mut outputs)?;
    Ok(outputs)
}

/// One output's value by name; `None` for one the step left unset.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> Option<f64> {
    let position = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[position]
}

/// Every shipped format's station header must give Python's name and coordinate bits; a reader that
/// took a column by position would read Düsseldorf's longitude as its latitude.
#[test]
fn every_shipped_station_header_matches_python() {
    for case in SHIPPED {
        let source = WeatherDataSourceEnum::from_wire(case.wire).expect("a data source");
        let header = get_coordinates(&source_path(case), source).expect("a station header");
        assert_eq!(header.name, case.name, "{}", case.wire);
        assert_eq!(header.latitude.to_bits(), case.latitude.to_bits(), "{} latitude", case.wire);
        assert_eq!(header.longitude.to_bits(), case.longitude.to_bits(), "{} longitude", case.wire);
    }
}

/// The content hash covers every candidate file's suffix and bytes in `SUFFIXES` order, `absent`
/// included: these are Python's digests of the shipped files.
#[test]
fn every_content_hash_matches_python() {
    for case in SHIPPED {
        let source = WeatherDataSourceEnum::from_wire(case.wire).expect("a data source");
        let hash = WeatherSourceFiles::content_hash(source, &source_path(case)).expect("a content hash");
        assert_eq!(hash, case.hash, "{}", case.wire);
    }
}

/// A data source whose candidate files are all absent is refused with Python's `FileNotFoundError`,
/// naming every path it looked for.
#[test]
fn no_data_file_is_refused_with_file_not_found_error() {
    let directory = temporary_directory("no_data_file");
    let missing = directory.join("no_such_station");
    let source = WeatherDataSourceEnum::from_wire("DWD_TRY").expect("a data source");
    let refusal = WeatherSourceFiles::content_hash(source, &missing.to_string_lossy()).expect_err("no file");
    assert_eq!(refusal.class_name, "FileNotFoundError", "{refusal}");
    assert!(refusal.message.contains("no_such_station.dat"), "{refusal}");
    assert!(refusal.message.contains("no_such_station.csv"), "{refusal}");

    let mut handover = base_handover();
    handover["config"]["source_path"] = json!(missing.to_string_lossy());
    let parsed = parse(&handover);
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("no data file");
    assert_eq!(refusal.class_name, "FileNotFoundError", "{refusal}");
}

/// The DTO's key material is the six fields Python renders, sorted keys, the enum by value and the
/// source path left out; these are Python's `CanonicalJson.dumps` of the shipped sources' DTOs.
#[test]
fn every_key_dto_matches_python() {
    if !manifest_present() {
        return;
    }
    for case in SHIPPED {
        let source = WeatherDataSourceEnum::from_wire(case.wire).expect("a data source");
        let path = source_path(case);
        let hash = WeatherSourceFiles::content_hash(source, &path).expect("a content hash");
        let inputs = WeatherSeriesInputs {
            data_source: source,
            source_content_hash: hash,
            year: 2021,
            seconds_per_timestep: 900,
            latitude_in_degrees: case.latitude,
            longitude_in_degrees: case.longitude,
            source_path: path,
        };
        assert_eq!(inputs.key_json().expect("a canonical DTO"), case.dto_json, "{}", case.wire);
    }
}

/// The series' key is the producer's four-part material and its sha256, ending in the DTO's JSON.
#[test]
fn the_series_key_is_the_manifest_key_of_its_dto() {
    if !manifest_present() {
        return;
    }
    let key = key_of(&base_handover());
    assert_eq!(key.artifact_kind, ARTIFACT_KIND);
    assert!(key.material.ends_with(SHIPPED[0].dto_json), "{}", key.material);
    assert_eq!(key.digest, hisim_cache::local::hash_of(&key.material));
}

/// A set weather year is refused by `Weather.__init__` with its own Python exception class.
#[test]
fn a_weather_year_is_refused_with_its_python_class() {
    let mut handover = base_handover();
    handover["simulation_parameters"]["weather_year"] = json!(2015);
    let parsed = parse(&handover);
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("a weather year");
    assert_eq!(refusal.class_name, "WeatherYearNotImplementedError", "{refusal}");
    assert!(refusal.message.contains("weather_year=2015"), "{refusal}");
}

/// A forecasting weather writes into the simulation repository, which no plain Rust component can
/// reach: it is refused at construction, before any entry is looked up.
#[test]
fn predictive_control_is_refused_with_not_implemented_error() {
    let mut handover = base_handover();
    handover["config"]["predictive_control"] = json!(true);
    let parsed = parse(&handover);
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("predictive control");
    assert_eq!(refusal.class_name, "NotImplementedError", "{refusal}");
    assert!(refusal.message.contains("forecast"), "{refusal}");
}

/// A `.dat` header with a byte order mark but no longitude label is refused as Python refuses it.
#[test]
fn a_header_without_a_label_is_refused_with_value_error() {
    let directory = temporary_directory("header");
    let stem = directory.join("station");
    std::fs::write(format!("{}.dat", stem.display()), "\u{feff}Ort : Aachen\nBreitengrad : 50.0\n")
        .expect("a header file");
    let mut handover = base_handover();
    handover["config"]["source_path"] = json!(stem.to_string_lossy());
    let parsed = parse(&handover);
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("a missing label");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("Längengrad"), "{refusal}");
}

/// A miss in every cache directory names the artifact kind, Python's digest and the directories;
/// the component writes nothing where Python would compute and file the series.
#[test]
fn a_missing_entry_is_refused_and_writes_nothing() {
    if !manifest_present() {
        return;
    }
    let first = temporary_directory("empty_first");
    let second = temporary_directory("empty_second");
    let mut handover = window_handover(&first, "2021-01-01T00:00:00", 2, 900);
    handover["simulation_parameters"]["cache_directories"] = json!([first.to_string_lossy(), second.to_string_lossy()]);
    let key = key_of(&handover);
    let refusal = WeatherTwin::from_handover(&parse(&handover)).expect_err("a missing entry");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(ARTIFACT_KIND), "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(refusal.message.contains(&first.to_string_lossy().to_string()), "{refusal}");
    assert!(refusal.message.contains(&second.to_string_lossy().to_string()), "{refusal}");
    assert_eq!(std::fs::read_dir(&first).expect("a directory").count(), 0);
    assert_eq!(std::fs::read_dir(&second).expect("a directory").count(), 0);
}

/// An entry without its `.meta` companion is not shown to belong to its key: Python discards and
/// recomputes it, while the component refuses and deletes nothing.
#[test]
fn an_entry_without_its_metadata_is_refused() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("without_meta");
    let handover = window_handover(&directory, "2021-01-01T00:00:00", 2, 900);
    let key = key_of(&handover);
    let path = entry_path(&directory, &key);
    std::fs::write(&path, frame_csv(&[csv_row(1.0), csv_row(21.0), csv_row(41.0), csv_row(61.0)])).expect("an entry");
    let refusal = WeatherTwin::from_handover(&parse(&handover)).expect_err("no metadata");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(path.is_file(), "the component deleted the entry");
}

/// An entry whose metadata hashes to another name is poisoned: Python discards it, the component
/// refuses it and leaves both files in place.
#[test]
fn an_entry_whose_metadata_hashes_to_another_name_is_refused() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("other_meta");
    let handover = window_handover(&directory, "2021-01-01T00:00:00", 2, 900);
    let key = key_of(&handover);
    let path = entry_path(&directory, &key);
    std::fs::write(&path, frame_csv(&[csv_row(1.0), csv_row(21.0)])).expect("an entry");
    let companion = PathBuf::from(format!("{}.meta", path.display()));
    std::fs::write(&companion, "weather_series:another:key:{}").expect("poisoned metadata");
    let refusal = WeatherTwin::from_handover(&parse(&handover)).expect_err("poisoned metadata");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(path.is_file(), "the component deleted the entry");
    assert!(companion.is_file(), "the component deleted the metadata");
}

/// A validated entry feeds every output, and only the pressure is scaled from hPa into Pa.
#[test]
fn a_validated_entry_feeds_every_output_and_only_pressure_is_scaled() {
    if !manifest_present() {
        return;
    }
    let rows = [csv_row(1.0), csv_row(21.0), csv_row(41.0), csv_row(61.0)];
    let (mut weather, handover) = prepared_twin(&rows);
    let first = call(&mut weather, &handover, 0, false).expect("publishes");
    let expected = [
        ("TemperatureOutside", 1.0),
        ("DirectNormalIrradiance", 2.0),
        ("DirectNormalIrradianceExtra", 3.0),
        ("DiffuseHorizontalIrradiance", 4.0),
        ("GlobalHorizontalIrradiance", 5.0),
        ("Altitude", 6.0),
        ("Azimuth", 7.0),
        ("ApparentZenith", 9.0),
        ("WindSpeed", 8.0),
        ("Pressure", 1000.0),
        ("RelativeHumidity", 12.0),
        ("DailyAverageOutsideTemperatures", 11.0),
    ];
    for (name, value) in expected {
        assert_eq!(output(&handover, &first, name), Some(value), "{name}");
    }
}

/// The step reads row `offset + timestep` of the whole series, so a timestep past the window reads
/// the source's next rows and only a row past the series' end raises Python's `IndexError`.
#[test]
fn timesteps_past_the_window_read_the_whole_series() {
    if !manifest_present() {
        return;
    }
    let rows = [csv_row(1.0), csv_row(21.0), csv_row(41.0), csv_row(61.0)];
    let (mut weather, handover) = prepared_twin(&rows);
    let third = call(&mut weather, &handover, 2, false).expect("the next row");
    assert_eq!(output(&handover, &third, "TemperatureOutside"), Some(41.0));
    let fourth = call(&mut weather, &handover, 3, false).expect("the next row");
    assert_eq!(output(&handover, &fourth, "TemperatureOutside"), Some(61.0));
    let mut outputs = Outputs::new(handover.output_names.len());
    let refusal = weather
        .simulate(Step { timestep: 4, force_convergence: false }, &[], &mut outputs)
        .expect_err("past the series");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");
    assert!(outputs.values().iter().all(Option::is_none), "a refused step published {outputs:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(3))]);
}

/// A window starting at 00:30 reads row 2 at timestep 0, and ends its series at row 3.
#[test]
fn a_window_later_in_the_year_keeps_its_offset() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("offset");
    let handover = window_handover(&directory, "2021-01-01T00:30:00", 2, 900);
    let rows = [csv_row(1.0), csv_row(21.0), csv_row(41.0), csv_row(61.0)];
    write_valid_entry(&directory, &handover, &rows);
    let parsed = parse(&handover);
    let mut weather = WeatherTwin::from_handover(&parsed).expect("a prepared weather");
    let first = call(&mut weather, &parsed, 0, false).expect("row 2");
    assert_eq!(output(&parsed, &first, "TemperatureOutside"), Some(41.0));
    let second = call(&mut weather, &parsed, 1, false).expect("row 3");
    assert_eq!(output(&parsed, &second, "Pressure"), Some(7000.0));
    let refusal = call(&mut weather, &parsed, 2, false).expect_err("row 4 is past the series");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");
}

/// A second pass of a timestep, a forced pass, save and restore, and the state path's Python `int`.
#[test]
fn repeated_and_forced_passes_set_nothing_and_save_and_restore_do_nothing() {
    if !manifest_present() {
        return;
    }
    let rows = [csv_row(1.0), csv_row(21.0), csv_row(41.0), csv_row(61.0)];
    let (mut weather, handover) = prepared_twin(&rows);
    let forced = call(&mut weather, &handover, 0, true).expect("a forced pass");
    assert!(forced.values().iter().all(Option::is_none), "a forced pass published {forced:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(-1))]);
    let first = call(&mut weather, &handover, 0, false).expect("publishes");
    assert_eq!(output(&handover, &first, "Pressure"), Some(1000.0));
    weather.save_state();
    weather.restore_state();
    let repeated = call(&mut weather, &handover, 0, false).expect("a second pass");
    assert!(repeated.values().iter().all(Option::is_none), "a second pass published {repeated:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(0))]);
    weather.set_state(LAST_TIMESTEP_WITH_UPDATE, &StateValue::Int(2)).expect("an int fits");
    let repeated = call(&mut weather, &handover, 2, false).expect("a repeated timestep");
    assert!(repeated.values().iter().all(Option::is_none));
    weather.set_state("state.no_such_field", &StateValue::Float(2.0)).expect("an unknown path is ignored");
    let refusal = weather.set_state(LAST_TIMESTEP_WITH_UPDATE, &StateValue::Float(0.5)).expect_err("no int");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
}

/// A NaN, a subnormal, a signed zero and a huge pressure keep their bits through the CSV read; only
/// the pressure overflows to infinity, as Python's multiplication by 100 does.
#[test]
fn unusual_values_keep_their_bits_and_the_pressure_overflows() {
    if !manifest_present() {
        return;
    }
    let mut special = csv_row(1.0);
    special[0] = f64::NAN;
    special[3] = 5e-324;
    special[8] = 1.7e308;
    special[11] = -0.0;
    let rows = [special, csv_row(21.0)];
    let (mut weather, handover) = prepared_twin(&rows);
    let first = call(&mut weather, &handover, 0, false).expect("publishes");
    assert!(output(&handover, &first, "DirectNormalIrradiance").expect("published").is_nan());
    assert_eq!(output(&handover, &first, "TemperatureOutside").expect("published").to_bits(), (5e-324_f64).to_bits());
    assert_eq!(output(&handover, &first, "Pressure"), Some(f64::INFINITY));
    assert_eq!(output(&handover, &first, "RelativeHumidity").expect("published").to_bits(), (-0.0_f64).to_bits());
}
