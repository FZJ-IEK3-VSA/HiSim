//! Unit tests of the laws, branches and refusals of the whole weather component that the component
//! harness cannot name: the station header's labels in every shipped format, the content hash's byte
//! order, the DTO's key material, the key's four parts and its sha256 digest, every refusal with
//! Python's class and the part of its message a caller reads, the validation of a cache entry, which
//! branch an infinity, a NaN, a `-0.0` or a subnormal takes, and the step's whole-series indexing
//! past the run's window.
//!
//! Every expected number below follows from the law the function implements, worked out from round
//! inputs in the test or its comment: a station header states 50 degrees north and 6 degrees west,
//! the content hash is sha256 of every candidate's suffix, NUL, bytes (or `absent`) and NUL in
//! `SUFFIXES` order, a DTO's canonical JSON holds its six key-material fields with sorted keys, and
//! the step's only arithmetic is the pressure's conversion from hPa to Pa by 100. No value here was
//! copied from a Python run. `tests/rust_twins/test_weather.py` builds both implementations from the
//! shipped stations, compares their outputs and their key digests live on every case and replays
//! recorded traces, so bit-for-bit agreement with Python is the harness's job, not a unit test's.
//! Fixed external values (the sha256 of a known text) name their source on the line that states them.
//!
//! The hand-overs are built from the shape of a whole component's hand-over (`/task/handover_example.json`):
//! the realized configuration, the run's simulation parameters with its cache directories and its
//! twelve output names, and none of the prepared series. Each test writes its own station header and
//! its own cache entry into a fresh temporary directory, so no test depends on a shipped data file
//! or on the volume a run recorded its traces with.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step, WireEnum};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::caching::{entry_filename, CacheKey};
use crate::calculation::{
    get_coordinates, WeatherDataSourceEnum, WeatherSeriesInputs, WeatherSourceFiles, ARTIFACT_KIND,
};
use crate::weather::{preparation_key, WeatherConfig, LAST_TIMESTEP_WITH_UPDATE, PASCAL_PER_HECTOPASCAL};
use crate::WeatherTwin;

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

/// sha256 of the three ASCII bytes `abc`, the known text of the test's weather file.
const HASH_OF_ABC: &str = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"; // source: sha256("abc"), also `hisim_cache::local::hash_of("abc")`

/// The round station every header below states: 50 degrees north, 6 degrees west.
const STATION: &str = "Test Station";
/// The station's latitude in degrees, written as `50.0` in every header.
const LATITUDE: f64 = 50.0;
/// The station's longitude in degrees, written as `-6.0` in every header.
const LONGITUDE: f64 = -6.0;

/// One shipped header layout: the data source's wire spelling, the file's stem below a test
/// directory, the suffix a reader opens, and the header's text. Latitude and longitude are written
/// in the opposite order from `StationHeader`'s fields, so a reader that took a column or a line by
/// position would return the -6.0 longitude as the 50.0 latitude.
struct HeaderLayout {
    /// The data source's wire spelling.
    wire: &'static str,
    /// The file's stem below the test directory; the reader appends `suffix` to it.
    stem: &'static str,
    /// The suffix of the file a reader of this data source opens.
    suffix: &'static str,
    /// The header's text, with round coordinates.
    text: &'static str,
}

/// The seven data sources' header layouts, including ERA5, which ships no file of its own but shares
/// the DWD exports' CSV header. Two `.dat` layouts carry a byte order mark and CRLF line endings,
/// which Python's text reader drops before it pairs labels with values.
const HEADER_LAYOUTS: &[HeaderLayout] = &[
    HeaderLayout {
        wire: "DWD_TRY",
        stem: "dwd_try",
        suffix: ".dat",
        text: "Längengrad : -6.0\nOrt : Test Station\nBreitengrad : 50.0\n",
    },
    HeaderLayout {
        wire: "NSRDB",
        stem: "nsrdb",
        suffix: ".dat",
        text: "\u{feff}Längengrad : -6.0\r\nOrt : Test Station\r\nBreitengrad : 50.0\r\n",
    },
    HeaderLayout {
        wire: "NSRDB_15MIN",
        stem: "nsrdb_15min.csv",
        suffix: "",
        text: "Longitude,Location ID,Latitude\n-6.0,Test Station,50.0\n",
    },
    HeaderLayout {
        wire: "DWD_10MIN",
        stem: "dwd_10min.csv",
        suffix: "",
        text: "longitude,location,latitude\n-6.0,Test Station,50.0\n",
    },
    HeaderLayout {
        wire: "DWD_15MIN",
        stem: "dwd_15min.csv",
        suffix: "",
        text: "longitude,location,latitude\n-6.0,Test Station,50.0\n",
    },
    HeaderLayout {
        wire: "ERA5",
        stem: "era5.csv",
        suffix: "",
        text: "longitude,location,latitude\n-6.0,Test Station,50.0\n",
    },
    HeaderLayout {
        wire: "EPW",
        stem: "denver.epw",
        suffix: "",
        text: "LOCATION,Test Station,ST,COUNTRY,TMY3,000000,50.0,-6.0,-7.0,0.0\r\n",
    },
];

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

/// Write a `.dat` station header of round coordinates and return the stem a hand-over names as its
/// source. The optional `.csv` is absent, so `absent` is part of the station's content hash.
fn round_source(directory: &Path) -> String {
    let stem = directory.join("station");
    std::fs::write(format!("{}.dat", stem.display()), "Ort : Test Station\nBreitengrad : 50.0\nLängengrad : -6.0\n")
        .expect("a station header");
    stem.to_string_lossy().into_owned()
}

/// Whether this build embedded a producer manifest; a key needs one, a header or a hash does not.
fn manifest_present() -> bool {
    hisim_cache::producer_manifest().is_ok()
}

/// `hashlib.sha256(bytes).hexdigest()` of a byte string, worked out in the test from the hash's law.
fn sha256_hex(bytes: &[u8]) -> String {
    let mut digest = Sha256::new();
    digest.update(bytes);
    format!("{:x}", digest.finalize())
}

/// A hand-over of the example's shape: a station of round coordinates, a June week at 900 s and one
/// cache directory on the volume the recorded runs name.
fn base_handover() -> Value {
    let source_path = round_source(&temporary_directory("source"));
    json!({
        "twin": "weather",
        "class": "hisim.components.weather.Weather",
        "component_name": "Weather",
        "config_class": "hisim.components.weather.config.WeatherConfig",
        "config": {
            "component_id": {"name": "Weather", "building": null, "unit": null},
            "location": "Aachen",
            "source_path": source_path,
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

/// A DTO of round inputs; its `source_path` is payload, not key material.
fn round_inputs(source_path: &str) -> WeatherSeriesInputs {
    WeatherSeriesInputs {
        data_source: WeatherDataSourceEnum::DwdTry,
        source_content_hash: HASH_OF_ABC.to_string(),
        year: 2021,
        seconds_per_timestep: 900,
        latitude_in_degrees: LATITUDE,
        longitude_in_degrees: LONGITUDE,
        source_path: source_path.to_string(),
    }
}

/// Every shipped header layout gives the station its labels state, not the fields' positions: with
/// longitude written before latitude in a `.dat` block or a CSV row, a reader that took the second
/// field as the latitude would return -6.0 instead of 50.0 and key the series under another station.
#[test]
fn every_header_layout_reads_its_station_by_label() {
    let directory = temporary_directory("headers");
    for case in HEADER_LAYOUTS {
        let path = directory.join(format!("{}{}", case.stem, case.suffix));
        std::fs::write(&path, case.text).expect("a header file");
        let source = WeatherDataSourceEnum::from_wire(case.wire).expect("a data source");
        let stem = directory.join(case.stem).to_string_lossy().into_owned();
        let header = get_coordinates(&stem, source).expect("a station header");
        assert_eq!(header.name, STATION, "{}", case.wire);
        assert_eq!(header.latitude, LATITUDE, "{} latitude", case.wire);
        assert_eq!(header.longitude, LONGITUDE, "{} longitude", case.wire);
    }
}

/// `WeatherSourceFiles.content_hash` is sha256 of one byte string: for every candidate in `SUFFIXES`
/// order, its suffix, a NUL, the file's bytes (or `absent` when it has no file) and a NUL. A hash that
/// skipped an absent optional `.csv`, hashed only the bytes, or reversed two candidates would not be
/// sha256 of that exact string, or would not change when one byte or an absent marker changes.
#[test]
fn the_content_hash_is_the_sha256_of_its_candidates_in_order() {
    let directory = temporary_directory("content_hash");
    let stem = directory.join("station");
    let stem_text = stem.to_string_lossy().into_owned();
    let dat = format!("{}.dat", stem.display());
    let csv = format!("{}.csv", stem.display());
    std::fs::write(&dat, "abc").expect("a data file");
    let dwd_try = WeatherDataSourceEnum::from_wire("DWD_TRY").expect("a data source");

    // `.dat` holds "abc", the optional `.csv` is absent: sha256(".dat\0abc\0.csv\0absent\0").
    let first = WeatherSourceFiles::content_hash(dwd_try, &stem_text).expect("a content hash");
    assert_eq!(
        first,
        "b9e0bb1739e549f0ae9cc32e31729d1bbdd9a8c31d6ecac4f2ca33eedd9d52f3" // source: sha256 of the bytes `.dat\0abc\0.csv\0absent\0`
    );
    assert_eq!(first, sha256_hex(b".dat\0abc\0.csv\0absent\0"));

    // A source whose only suffix is empty hashes NUL, its bytes and NUL; the same bytes under a
    // `.dat` suffix give another digest, so the suffix is part of the hash.
    let epw = directory.join("station.epw");
    let epw_text = epw.to_string_lossy().into_owned();
    std::fs::write(&epw, "abc").expect("a data file");
    assert_eq!(
        WeatherSourceFiles::content_hash(WeatherDataSourceEnum::Epw, &epw_text).expect("a content hash"),
        sha256_hex(b"\0abc\0")
    );
    assert_eq!(
        WeatherSourceFiles::content_hash(WeatherDataSourceEnum::Nsrdb, &stem_text).expect("a content hash"),
        sha256_hex(b".dat\0abc\0")
    );

    // An empty optional file is not an absent one; swapping the two candidates' bytes changes the
    // digest to that of the swapped byte string, and one changed byte changes it again.
    std::fs::write(&csv, "").expect("an empty data file");
    let with_empty_csv = WeatherSourceFiles::content_hash(dwd_try, &stem_text).expect("a content hash");
    assert_ne!(with_empty_csv, first, "an empty .csv is not the absent marker");
    std::fs::write(&dat, "xyz").expect("a data file");
    std::fs::write(&csv, "abc").expect("a data file");
    let swapped = WeatherSourceFiles::content_hash(dwd_try, &stem_text).expect("a content hash");
    assert_eq!(swapped, sha256_hex(b".dat\0xyz\0.csv\0abc\0"), "the candidates are hashed in SUFFIXES order");
    assert_ne!(swapped, first);
    std::fs::write(&csv, "abd").expect("a data file");
    assert_ne!(WeatherSourceFiles::content_hash(dwd_try, &stem_text).expect("a content hash"), swapped);
}

/// A source whose candidate files are all absent must refuse with Python's `FileNotFoundError`,
/// naming every path it looked for: hashing empty bytes or reporting a `ValueError` would hide a
/// misspelled source path from the caller. Both the hash and construction take that branch.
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

/// The DTO's canonical JSON is its six key-material fields with the keys sorted, the enum by its wire
/// value and `source_path` left out: a DTO that serialized the path, wrote the enum by its Python name
/// or kept the fields' declaration order would key another entry. A different path must give the same
/// JSON, because the path is the payload that pairs with the content hash.
#[test]
fn the_dto_json_holds_its_six_key_fields_in_sorted_order() {
    if !manifest_present() {
        return;
    }
    let expected = format!(
        "{{\"data_source\":\"DWD_TRY\",\"latitude_in_degrees\":50.0,\"longitude_in_degrees\":-6.0,\
         \"seconds_per_timestep\":900,\"source_content_hash\":\"{HASH_OF_ABC}\",\"year\":2021}}"
    );
    assert_eq!(round_inputs("/one/station").key_json().expect("a canonical DTO"), expected);
    assert_eq!(
        round_inputs("/another/station").key_json().expect("a canonical DTO"),
        expected,
        "source_path is payload, not key material"
    );
}

/// A non-finite coordinate has no canonical JSON form: `json.dumps` would write a bare `NaN` token,
/// so the DTO must refuse with Python's `ValueError` naming the offending field. Defaulting such a
/// coordinate would file a whole year's series under a station that does not exist.
#[test]
fn a_non_finite_coordinate_is_refused_with_value_error() {
    if !manifest_present() {
        return;
    }
    let mut nan = round_inputs("/one/station");
    nan.latitude_in_degrees = f64::NAN;
    let refusal = nan.key_json().expect_err("no canonical form");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("latitude_in_degrees"), "{refusal}");
    let mut infinite = round_inputs("/one/station");
    infinite.longitude_in_degrees = f64::INFINITY;
    let refusal = infinite.key_json().expect_err("no canonical form");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("longitude_in_degrees"), "{refusal}");
}

/// A key's material is the artifact kind, the producer's two fingerprints and the DTO's canonical
/// JSON, in that order, and its digest is sha256 of those bytes: a key that omitted a fingerprint,
/// hashed the DTO alone or admitted `source_path` would file the series under another name. The year
/// is key material, the path is not, and the key a hand-over derives obeys the same law.
#[test]
fn the_series_key_is_the_manifest_key_of_its_dto() {
    if !manifest_present() {
        return;
    }
    let dto_json = round_inputs("/one/station").key_json().expect("a canonical DTO");
    let key = CacheKey::for_producer(ARTIFACT_KIND, &dto_json).expect("a series key");
    assert_eq!(key.artifact_kind, ARTIFACT_KIND);
    let parts: Vec<&str> = key.material.splitn(4, ':').collect();
    assert_eq!(parts.len(), 4, "{}", key.material);
    assert_eq!(parts[0], ARTIFACT_KIND);
    assert!(!parts[1].is_empty() && !parts[2].is_empty(), "the two fingerprints are part of the key");
    assert_eq!(parts[3], dto_json);
    assert_eq!(key.digest, sha256_hex(key.material.as_bytes()));

    let same_path = CacheKey::for_producer(ARTIFACT_KIND, &round_inputs("/another/station").key_json().expect("a DTO"))
        .expect("a series key");
    assert_eq!(same_path.digest, key.digest, "source_path is payload, not key material");
    let mut other_year = round_inputs("/one/station");
    other_year.year = 2022;
    let other = CacheKey::for_producer(ARTIFACT_KIND, &other_year.key_json().expect("a DTO")).expect("a series key");
    assert_ne!(other.digest, key.digest, "the year is key material");

    let from_handover = key_of(&base_handover());
    assert_eq!(from_handover.artifact_kind, ARTIFACT_KIND);
    assert_eq!(from_handover.digest, sha256_hex(from_handover.material.as_bytes()));
}

/// A set `weather_year` selects a year from the data file, which this twin does not implement: it
/// must refuse at construction with Python's `WeatherYearNotImplementedError` naming that year,
/// rather than silently laying the file onto the calendar year by position.
#[test]
fn a_weather_year_is_refused_with_its_python_class() {
    let mut handover = base_handover();
    handover["simulation_parameters"]["weather_year"] = json!(2015);
    let parsed = parse(&handover);
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("a weather year");
    assert_eq!(refusal.class_name, "WeatherYearNotImplementedError", "{refusal}");
    assert!(refusal.message.contains("weather_year=2015"), "{refusal}");
}

/// A forecasting weather writes a 24 h forecast into the simulation repository, which no plain Rust
/// component can reach: construction must refuse with `NotImplementedError` naming the forecast,
/// before any cache entry is looked up.
#[test]
fn predictive_control_is_refused_with_not_implemented_error() {
    let mut handover = base_handover();
    handover["config"]["predictive_control"] = json!(true);
    let parsed = parse(&handover);
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("predictive control");
    assert_eq!(refusal.class_name, "NotImplementedError", "{refusal}");
    assert!(refusal.message.contains("forecast"), "{refusal}");
}

/// A header that lacks one of its three labels is refused with Python's `ValueError`, naming the
/// label and the labels the file does carry; a reader that defaulted a missing coordinate would key a
/// series under a station that does not exist. Every layout takes that branch: a `.dat` with a byte
/// order mark, a CSV export whose first row names no longitude, and an EPW whose LOCATION line is
/// one field short.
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

    let csv_stem = directory.join("dwd_10min.csv");
    let csv_text = csv_stem.to_string_lossy().into_owned();
    std::fs::write(&csv_stem, "location,latitude\nAACHEN,50.0\n").expect("a header file");
    let source = WeatherDataSourceEnum::from_wire("DWD_10MIN").expect("a data source");
    let refusal = get_coordinates(&csv_text, source).expect_err("a missing label");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("longitude"), "{refusal}");

    let epw = directory.join("short.epw");
    let epw_text = epw.to_string_lossy().into_owned();
    std::fs::write(&epw, "LOCATION,AACHEN,ST,COUNTRY,TMY3,000000,50.0,6.0\n").expect("an EPW file");
    let refusal = get_coordinates(&epw_text, WeatherDataSourceEnum::Epw).expect_err("a short LOCATION line");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("LOCATION"), "{refusal}");
}

/// A miss in every cache directory must be refused with `ValueError` naming the artifact kind, the
/// digest and both directories, and must write nothing: Python would compute and file the series, but
/// a Rust weather that wrote a partial entry would have later runs read it as Python's.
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
/// recomputes it, while the component must refuse with `ValueError` naming the digest and delete
/// nothing. Accepting it would read a series that may have been written for another key.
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

/// An entry whose metadata hashes to another name is poisoned: the component must refuse with
/// `ValueError` naming the digest and leave both files in place. Python discards and recomputes it;
/// a lookup that checked only the data file's existence would read a series computed from other inputs.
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

/// A validated entry's first row feeds every output by its column name, and only the pressure is
/// scaled: `csv_row(1.0)` writes 10 hPa in the `Pressure` column, so 10 × 100 = 1000 Pa, while the
/// other eleven values pass through. A reader that took the columns by position would misplace the
/// DNI, the apparent zenith or the humidity, and one that scaled another column would change them.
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
        ("Pressure", 10.0 * PASCAL_PER_HECTOPASCAL),
        ("RelativeHumidity", 12.0),
        ("DailyAverageOutsideTemperatures", 11.0),
    ];
    for (name, value) in expected {
        assert_eq!(output(&handover, &first, name), Some(value), "{name}");
    }
}

/// The step reads row `offset + timestep` of the whole series, so a timestep past the window still
/// reads the source's next rows and only a row past the series' end raises Python's `IndexError`,
/// with no output published and the remembered timestep left as it was: a step that clamped its row
/// to the run's window would go stale instead of following Python's list indexing.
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

/// A window starting at 00:30 reads row 2 at timestep 0 and ends its series at row 3: the offset must
/// be added to every timestep, so an offset found only for the run's first row would publish
/// January's midnight again. Row 3's 70 hPa becomes 70 × 100 = 7000 Pa.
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
    assert_eq!(output(&parsed, &second, "Pressure"), Some(70.0 * PASCAL_PER_HECTOPASCAL));
    let refusal = call(&mut weather, &parsed, 2, false).expect_err("row 4 is past the series");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");
}

/// A second pass of a timestep, a forced pass, save and restore, and the state path's Python `int`:
/// only the first free pass of a new timestep publishes, so a step that published on every pass or
/// forgot a forced pass would overwrite the row, and a state that were not an `int` would not be the
/// snapshot Python restores.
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
    assert_eq!(output(&handover, &first, "Pressure"), Some(10.0 * PASCAL_PER_HECTOPASCAL));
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

/// A NaN, an infinity, a subnormal and a signed zero keep their bits through the CSV read, because
/// the step copies every value unchanged: cleaning or clamping them would change the series the
/// producer wrote. The one arithmetic, Python's `pressure * 100`, takes a huge hPa to infinity and a
/// NaN pressure to NaN, so the pressure alone need not keep its input's bits.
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
    let mut infinite = csv_row(21.0);
    infinite[1] = f64::INFINITY;
    infinite[8] = f64::NAN;
    let rows = [special, infinite];
    let (mut weather, handover) = prepared_twin(&rows);

    let first = call(&mut weather, &handover, 0, false).expect("publishes");
    assert!(output(&handover, &first, "DirectNormalIrradiance").expect("published").is_nan());
    assert_eq!(output(&handover, &first, "TemperatureOutside").expect("published").to_bits(), (5e-324_f64).to_bits());
    assert_eq!(output(&handover, &first, "Pressure"), Some(f64::INFINITY));
    assert_eq!(output(&handover, &first, "RelativeHumidity").expect("published").to_bits(), (-0.0_f64).to_bits());

    let second = call(&mut weather, &handover, 1, false).expect("publishes the next row");
    assert_eq!(output(&handover, &second, "DiffuseHorizontalIrradiance"), Some(f64::INFINITY));
    assert!(output(&handover, &second, "Pressure").expect("published").is_nan());
}
