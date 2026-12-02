//! Unit tests of what the component harness cannot name: the bundled database of each enum member, the framing of a
//! content hash, the DTO's key material and its payload, the name and validation of a cache entry, every refusal with
//! Python's exception class, the step's arithmetic on unusual ratios, and the post-processing's properties: no KPI
//! entries, a day's constant production, which result column and name its opex reads, and its capex from the shared
//! device-cost helper.
//!
//! Every hand-over is built from `/task/handover_example.json`'s shape (copied to `tests/handover_example.json`): a
//! realized configuration, the run's simulation parameters with its cache and inputs directories, its ports, and the
//! weather's series digest in the repository. Each test's cache is a fresh temporary directory, so no test depends on
//! the volume a recorded run used. The digests themselves are the harness's, which computes both Python's and Rust's;
//! a test that needs one derives it from the DTO it is testing. Tests that need the build's producer manifest skip
//! when the module was built without one.

use std::cell::RefCell;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use hisim_component::loadtypes::{ComponentType, InstallationLocation, LoadTypes, Units};
use hisim_component::numbers::{py_round, py_sum};
use hisim_component::{
    Component, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step, WireEnum,
};
use hisim_postprocessing::cost_and_emission_computation::capex_computation::SECONDS_PER_YEAR;
use hisim_postprocessing::{
    capital_cost_data, CapexComputationHelperFunctions, CapexCostDataClass, ComponentKpis, ComponentRun,
    KpiTagEnumClass, OpexCostDataClass, OutputColumn, Results,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::caching::{entry_filename, hash_in_filename, metadata_filepath, CacheKey};
use crate::calculation::{
    content_hash, database_path, PVLibModuleAndInverterEnum, PvSeriesColumn, PvSeriesInputs, ARTIFACT_KIND,
    DATABASE_FILE_KEYS, DATABASE_FILE_SUFFIX, DATA_PROCESSED_DIRECTORY, KEY_MATERIAL_FIELDS, PAYLOAD_FIELDS,
    PHOTOVOLTAIC_DIRECTORY,
};
use crate::ports::ELECTRICITY_ENERGY_OUTPUT;
use crate::pv_system::{
    build_calculation_inputs, component_kpi_entries, cost_capex, cost_opex, preparation_key, released_heat_in_watt,
    PvSystemConfig, PvSystemTwin, AC_POWER_RATIOS_KEY, DC_POWER_RATIOS_KEY, SECONDS_PER_HOUR, SOLAR_POWER_RATIOS_KEY,
    WATT_HOUR_TO_KILOWATT_HOUR, WATT_TO_KILOWATT, WEATHER_SERIES_ARTIFACT_KEY,
};

/// Where the run's shipped module and inverter databases lie.
const INPUTS_DIRECTORY: &str = "/workspace/hisim/inputs";
/// The example's seven outputs, in the order of its `output_names`.
const OUTPUT_NAMES: [&str; 7] = [
    "ElectricityOutput",
    "ElectricityEnergyOutput",
    "SolarPowerOnModulesInWatt",
    "DcPowerInWatt",
    "ModuleLossInWatt",
    "HeatToHeatedZoneInWatt",
    "HeatLossInWatt",
];
/// The array's peak power of the small hand-overs, in W.
const PEAK_POWER_IN_WATT: f64 = 10_000.0;
/// The step length of the small hand-overs, in s.
const SECONDS_PER_TIMESTEP: i64 = 900;

/// `/task/handover_example.json`'s shape, as a JSON value a test may change before parsing it as a `Handover`.
fn example() -> Value {
    serde_json::from_str(include_str!("../tests/handover_example.json")).expect("the example parses as JSON")
}

/// Whether this build embedded a producer manifest; a key needs one, a database hash does not.
fn manifest_present() -> bool {
    hisim_cache::producer_manifest().is_ok()
}

/// A fresh, unique temporary directory for one test's cache or database file.
fn temporary_directory(label: &str) -> PathBuf {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let path = std::env::temp_dir().join(format!(
        "hisim-pv-system-test-{}-{}-{label}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir_all(&path).expect("a temporary directory");
    path
}

/// A whole hand-over of a run of `timesteps` steps reading only `directory` as its cache.
fn handover_of(directory: &Path, timesteps: i64) -> Value {
    let mut value = example();
    value["simulation_parameters"]["cache_directories"] = json!([directory.to_string_lossy().to_string()]);
    value["simulation_parameters"]["timesteps"] = json!(timesteps);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(SECONDS_PER_TIMESTEP);
    value["simulation_parameters"]["start_date"] = json!("2021-01-01T00:00:00");
    value["simulation_parameters"]["end_date"] = json!("2021-01-02T00:00:00");
    value["seconds_per_timestep"] = json!(SECONDS_PER_TIMESTEP);
    value["config"]["power_in_watt"] = json!(PEAK_POWER_IN_WATT);
    value
}

/// Parse a hand-over.
fn parse(handover: &Value) -> Handover {
    Handover::parse(&handover.to_string()).expect("a hand-over")
}

/// The key the component derives from a hand-over before looking its entry up.
fn key_of(handover: &Value) -> CacheKey {
    let parsed = parse(handover);
    let config = PvSystemConfig::from_fields(&parsed.config).expect("a configuration");
    let weather = parsed.repository_text(WEATHER_SERIES_ARTIFACT_KEY).expect("the weather's digest");
    preparation_key(&config, parsed.parameters().expect("simulation parameters"), weather).expect("a series key")
}

/// The DTO of one hand-over, as `build_calculation_inputs` derives it.
fn inputs_of(handover: &Value) -> PvSeriesInputs {
    let parsed = parse(handover);
    let config = PvSystemConfig::from_fields(&parsed.config).expect("a configuration");
    let weather = parsed.repository_text(WEATHER_SERIES_ARTIFACT_KEY).expect("the weather's digest");
    build_calculation_inputs(&config, parsed.parameters().expect("simulation parameters"), weather).expect("a DTO")
}

/// Where the named entry lies in a cache directory.
fn entry_path(directory: &Path, key: &CacheKey) -> PathBuf {
    directory.join(entry_filename(&key.artifact_kind, &key.digest).expect("a filename"))
}

/// The CSV Python's producer writes: one row of its three ratio columns per timestep.
fn frame_csv(rows: &[(f64, f64, f64)]) -> String {
    let names: Vec<&str> = PvSeriesColumn::ALL.iter().map(|column| column.python_value()).collect();
    let mut text = format!("{}\n", names.join(","));
    for (ac, dc, solar) in rows {
        text.push_str(&format!("{ac:?},{dc:?},{solar:?}\n"));
    }
    text
}

/// Write a validated entry (data and its `.meta`) of `rows` into `directory` and return its key.
fn write_valid_entry(directory: &Path, handover: &Value, rows: &[(f64, f64, f64)]) -> CacheKey {
    let key = key_of(handover);
    let path = entry_path(directory, &key);
    std::fs::write(&path, frame_csv(rows)).expect("the cache entry");
    std::fs::write(metadata_filepath(&path), key.material.as_bytes()).expect("the entry's metadata");
    key
}

/// A PV system built from a hand-over with a validated entry of the given rows.
fn prepared_twin(rows: &[(f64, f64, f64)]) -> (PvSystemTwin, Handover) {
    let directory = temporary_directory("prepared");
    let value = handover_of(&directory, i64::try_from(rows.len()).expect("a number of rows"));
    write_valid_entry(&directory, &value, rows);
    let parsed = parse(&value);
    let twin = PvSystemTwin::from_handover(&parsed).expect("a prepared PV system");
    (twin, parsed)
}

/// One call of the step with eight unconnected weather inputs, in the harness's order.
fn step(twin: &mut PvSystemTwin, timestep: i64) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep, force_convergence: false }, &[0.0; 8], &mut outputs)?;
    Ok(outputs)
}

/// The value of one output by its Python name.
fn output(outputs: &Outputs, name: &str) -> f64 {
    let index = OUTPUT_NAMES.iter().position(|candidate| *candidate == name).expect("a declared output");
    outputs.values()[index].expect("the step set it")
}

/// Assert that an output holds the exact float the step's law gives, including the sign of a zero.
fn assert_bits(outputs: &Outputs, name: &str, expected: f64) {
    assert_eq!(output(outputs, name).to_bits(), expected.to_bits(), "{name}");
}

/// A DTO of round values, for tests of the key material's shape.
fn sample_inputs() -> PvSeriesInputs {
    PvSeriesInputs {
        weather_artifact_key: "weather".to_string(),
        module_database: PVLibModuleAndInverterEnum::CecModuleDatabase,
        module_name: "module".to_string(),
        inverter_database: PVLibModuleAndInverterEnum::CecInverterDatabase,
        inverter_name: "inverter".to_string(),
        integrate_inverter: true,
        load_module_data: false,
        module_database_content_hash: Some("module-hash".to_string()),
        inverter_database_content_hash: Some("inverter-hash".to_string()),
        tilt_in_degrees: 30.0,
        azimuth_in_degrees: 180.0,
        number_of_timesteps: 96,
        window_start: "2021-01-01T00:00:00".to_string(),
        module_database_path: Some("/machine/cec_modules.csv".to_string()),
        inverter_database_path: Some("/machine/cec_inverters.csv".to_string()),
    }
}

/// Each database member names its own bundled file below the inputs directory, except the online-only one; online
/// loading names no file at all. Mixing two databases up would hash the wrong bytes into the key.
#[test]
fn every_database_member_names_its_bundled_file_and_online_loading_names_none() {
    assert_eq!(PVLibModuleAndInverterEnum::MEMBERS.len(), 5);
    assert_eq!(DATABASE_FILE_KEYS.len(), 4);
    for database in PVLibModuleAndInverterEnum::MEMBERS {
        let path = database_path(*database, false, Some(INPUTS_DIRECTORY)).expect("a path or none");
        if let Some(key) = database.bundled_file_key() {
            let expected = Path::new(INPUTS_DIRECTORY)
                .join(PHOTOVOLTAIC_DIRECTORY)
                .join(DATA_PROCESSED_DIRECTORY)
                .join(format!("{key}{DATABASE_FILE_SUFFIX}"));
            assert_eq!(path, Some(expected.to_string_lossy().into_owned()), "{key}");
            assert!(expected.is_file(), "the shipped file {key} exists");
        } else {
            assert_eq!(path, None, "an online-only database has no bundled file");
        }
        assert_eq!(database_path(*database, true, Some(INPUTS_DIRECTORY)).expect("online"), None);
        assert_eq!(database_path(*database, true, None).expect("online without an inputs directory"), None);
    }
    assert_eq!(
        PVLibModuleAndInverterEnum::from_wire("ANTON_DRIESSE_INVERTER_DATABASE"),
        Some(PVLibModuleAndInverterEnum::AntonDriesseInverterDatabase)
    );
}

/// `content_hash` is sha256 of exactly the file's bytes, `None` for no file, and Python's `FileNotFoundError` for a
/// path that names none. The expected digest is computed in the test over a small file's bytes, not read from a run.
#[test]
fn content_hash_is_the_sha256_of_the_files_bytes() {
    let directory = temporary_directory("hash");
    let path = directory.join("small_module_database.csv");
    let bytes: &[u8] = b"Name,Area\nA,1.98\n";
    std::fs::write(&path, bytes).expect("a small database file");
    let expected = format!("{:x}", Sha256::digest(bytes));
    assert_eq!(content_hash(Some(&path.to_string_lossy())).expect("a hash"), Some(expected));
    assert_eq!(content_hash(None).expect("no path"), None);
    let missing = directory.join("no_such_database.csv");
    let refusal = content_hash(Some(&missing.to_string_lossy())).expect_err("no file");
    assert_eq!(refusal.class_name, "FileNotFoundError", "{refusal}");
    assert!(refusal.message.contains("no_such_database.csv"), "{refusal}");
}

/// The DTO's key material is exactly the thirteen fields Python renders, in the dataclass's order, with the weather's
/// digest first and the three payload fields left out. An added or renamed field would silently change the key.
#[test]
fn the_dto_key_material_holds_exactly_the_key_fields() {
    // `dataclasses.fields(PvSeriesInputs)` in its declaration order; the canonical JSON sorts the names.
    assert_eq!(
        KEY_MATERIAL_FIELDS,
        [
            "weather_artifact_key",
            "module_database",
            "module_name",
            "inverter_database",
            "inverter_name",
            "integrate_inverter",
            "load_module_data",
            "module_database_content_hash",
            "inverter_database_content_hash",
            "tilt_in_degrees",
            "azimuth_in_degrees",
            "number_of_timesteps",
            "window_start",
        ]
    );
    let inputs = sample_inputs();
    let value: Value = serde_json::from_str(&inputs.key_material_json()).expect("the DTO is JSON");
    let object = value.as_object().expect("an object");
    let mut expected = KEY_MATERIAL_FIELDS.to_vec();
    expected.sort_unstable();
    let names: Vec<&str> = object.keys().map(String::as_str).collect();
    assert_eq!(names, expected);
    for field in PAYLOAD_FIELDS {
        assert!(!object.contains_key(field), "{field} is payload, not key material");
    }
    assert_eq!(value["weather_artifact_key"], json!("weather"));
    assert_eq!(value["module_database"], json!(PVLibModuleAndInverterEnum::CecModuleDatabase.python_value()));
    assert_eq!(value["inverter_database"], json!(PVLibModuleAndInverterEnum::CecInverterDatabase.python_value()));
    assert_eq!(value["module_database_content_hash"], json!("module-hash"));
    assert_eq!(value["inverter_database_content_hash"], json!("inverter-hash"));
    assert_eq!(value["integrate_inverter"], json!(true));
    assert_eq!(value["load_module_data"], json!(false));
    assert_eq!(value["tilt_in_degrees"], json!(30.0));
    assert_eq!(value["azimuth_in_degrees"], json!(180.0));
    assert_eq!(value["number_of_timesteps"], json!(96));
    assert_eq!(value["window_start"], json!("2021-01-01T00:00:00"));
    assert_eq!(
        PvSeriesColumn::ALL.map(PvSeriesColumn::attribute),
        [AC_POWER_RATIOS_KEY, DC_POWER_RATIOS_KEY, SOLAR_POWER_RATIOS_KEY]
    );
    assert_eq!(
        PvSeriesColumn::ALL.map(PvSeriesColumn::python_value),
        ["output_power", "dc_power_ratio", "solar_power_on_modules_ratio"]
    );

    // An online DTO renders the two hashes as Python's None, and a non-finite geometry has no canonical form.
    let mut online = inputs.clone();
    online.load_module_data = true;
    online.module_database_content_hash = None;
    online.inverter_database_content_hash = None;
    let online: Value = serde_json::from_str(&online.key_material_json()).expect("the online DTO is JSON");
    assert_eq!(online["module_database_content_hash"], Value::Null);
    assert_eq!(online["inverter_database_content_hash"], Value::Null);
    let mut nan = inputs;
    nan.tilt_in_degrees = f64::NAN;
    assert_eq!(nan.key_json().expect_err("a NaN has no key").class_name, "ValueError");
}

/// The databases enter the key by their contents, not by their paths: editing a bundled file changes the DTO's hash
/// while the payload path stays where it was. The weather's digest is read from the sim repository, not from the
/// configuration's old `weather_identity` field (D20).
#[test]
fn the_key_material_follows_the_database_bytes_and_the_published_weather_digest() {
    let directory = temporary_directory("bytes_and_weather");
    let databases = directory.join(PHOTOVOLTAIC_DIRECTORY).join(DATA_PROCESSED_DIRECTORY);
    std::fs::create_dir_all(&databases).expect("a database directory");
    let module_file = databases.join("cec_modules.csv");
    let inverter_file = databases.join("cec_inverters.csv");
    std::fs::write(&module_file, b"Name,Area\nA,1.98\n").expect("a module database");
    std::fs::write(&inverter_file, b"Name,Paco\nI,475\n").expect("an inverter database");
    let mut value = handover_of(&directory, 2);
    value["simulation_parameters"]["inputs_directory"] = json!(directory.to_string_lossy().to_string());
    let before = inputs_of(&value);
    std::fs::write(&module_file, b"Name,Area\nA,2.00\n").expect("an edited module database");
    let after = inputs_of(&value);
    assert_ne!(before.module_database_content_hash, after.module_database_content_hash);
    assert_eq!(before.inverter_database_content_hash, after.inverter_database_content_hash);
    assert_eq!(before.module_database_path, after.module_database_path);

    value["repository"][WEATHER_SERIES_ARTIFACT_KEY] = json!("another-weather");
    value["config"]["weather_identity"] = json!("a different weather altogether");
    assert_eq!(inputs_of(&value).weather_artifact_key, "another-weather");
}

/// `CanonicalJson.dumps` sorts the DTO's keys and renders an integral geometry angle as a Python float, so a
/// configuration written with `tilt=30` and one read as `tilt=30.0` file under one key.
#[test]
fn the_canonical_dto_json_sorts_keys_and_renders_python_floats() {
    if !manifest_present() {
        return;
    }
    let canonical = sample_inputs().key_json().expect("a canonical DTO");
    let value: Value = serde_json::from_str(&canonical).expect("canonical JSON is JSON");
    let mut expected = KEY_MATERIAL_FIELDS.to_vec();
    expected.sort_unstable();
    let mut last = 0;
    for name in expected {
        let at = canonical.find(&format!("\"{name}\":")).expect("the field is rendered");
        assert!(at >= last, "{name} is out of sorted order in {canonical}");
        last = at;
        assert!(value.get(name).is_some());
    }
    assert!(canonical.contains("\"azimuth_in_degrees\":180.0"), "{canonical}");
    assert!(canonical.contains("\"tilt_in_degrees\":30.0"), "{canonical}");
    assert!(canonical.contains("\"number_of_timesteps\":96"), "{canonical}");
}

/// The series' key is the producer's four-part material and its sha256, ending in the DTO's canonical JSON; the
/// weather's digest is its first field, so another weather moves the key (D20).
#[test]
fn the_series_key_is_the_manifest_key_of_its_dto_and_follows_the_weather() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("key");
    let value = handover_of(&directory, 2);
    let key = key_of(&value);
    assert_eq!(key.artifact_kind, ARTIFACT_KIND);
    let canonical = inputs_of(&value).key_json().expect("a canonical DTO");
    assert!(key.material.ends_with(&canonical), "{}", key.material);
    assert_eq!(key.digest, hisim_cache::local::hash_of(&key.material));

    let mut other = value.clone();
    other["repository"][WEATHER_SERIES_ARTIFACT_KEY] = json!("0".repeat(64));
    let other_key = key_of(&other);
    assert_ne!(key.digest, other_key.digest);
    assert!(inputs_of(&other).key_json().expect("a DTO").contains(&"0".repeat(64)));
}

/// A forecasting PV system writes a rolling forecast into the simulation repository every step, which the component
/// cannot reach. Python's condition is `predictive_control and prediction_horizon is not None`.
#[test]
fn predictive_control_with_a_horizon_is_refused_with_not_implemented_error() {
    let directory = temporary_directory("forecast");
    let mut value = handover_of(&directory, 2);
    value["config"]["predictive_control"] = json!(true);
    value["config"]["prediction_horizon"] = json!(86_400);
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("predictive control");
    assert_eq!(refusal.class_name, "NotImplementedError", "{refusal}");
    assert!(refusal.message.contains("forecast"), "{refusal}");
    // Without a horizon Python publishes no forecast; the refusal is then about the key or the entry, not this one.
    value["config"]["prediction_horizon"] = Value::Null;
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("no cache entry");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
}

/// A bundled database path that names no file is Python's `FileNotFoundError`, raised while the key is built. With
/// online loading there is no file to hash, even when the inputs directory names no database.
#[test]
fn a_database_path_without_a_file_is_refused_with_file_not_found_error() {
    let directory = temporary_directory("no_databases");
    let mut value = handover_of(&directory, 2);
    value["simulation_parameters"]["inputs_directory"] = json!(directory.to_string_lossy().to_string());
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("no database file");
    assert_eq!(refusal.class_name, "FileNotFoundError", "{refusal}");
    assert!(refusal.message.contains("cec_modules.csv"), "{refusal}");

    value["config"]["load_module_data"] = json!(true);
    let inputs = inputs_of(&value);
    assert_eq!(inputs.module_database_path, None);
    assert_eq!(inputs.inverter_database_path, None);
    assert_eq!(inputs.module_database_content_hash, None);
    assert_eq!(inputs.inverter_database_content_hash, None);
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("no cache entry");
    assert_ne!(refusal.class_name, "FileNotFoundError", "{refusal}");
}

/// The weather's digest is the one repository entry the component declares it reads; without it Python's
/// `weather_artifact_key` raises `KeyError`.
#[test]
fn a_handover_without_the_weathers_digest_is_refused_with_key_error() {
    let directory = temporary_directory("no_weather_key");
    let mut value = handover_of(&directory, 2);
    value["repository"].as_object_mut().expect("a repository").remove(WEATHER_SERIES_ARTIFACT_KEY);
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("no weather digest");
    assert_eq!(refusal.class_name, "KeyError", "{refusal}");
    assert!(refusal.message.contains(WEATHER_SERIES_ARTIFACT_KEY), "{refusal}");
}

/// The entry's name takes its digest after the last underscore, and the companion is the whole path plus `.meta`.
#[test]
fn the_entry_name_and_metadata_path_follow_python() {
    assert_eq!(entry_filename(ARTIFACT_KIND, "abc").expect("a name"), "pv_series_abc.cache");
    assert_eq!(hash_in_filename(Path::new("/cache/pv_series_abc.cache")), "abc");
    assert_eq!(hash_in_filename(Path::new("/cache/pv_series.cache")), "series");
    assert_eq!(hash_in_filename(Path::new("/cache/pvseries.cache")), "");
    assert_eq!(
        metadata_filepath(Path::new("/cache/pv_series_abc.cache")),
        PathBuf::from("/cache/pv_series_abc.cache.meta")
    );
    assert_eq!(entry_filename("pv/series", "abc").expect_err("a separator").class_name, "ValueError");
    assert_eq!(CacheKey::for_producer("-not-a-kind", "{}").expect_err("an invalid kind").class_name, "ValueError");
}

/// An entry counts as a hit only when its `.meta` hashes to the digest in its own name; CRLF is read as LF, as
/// Python's text mode reads it. The digest here is computed in the test from the material it writes.
#[test]
fn describes_checks_the_companion_against_the_digest_in_the_name() {
    let directory = temporary_directory("describes");
    let material = "pv_series:code:libraries:{}\nwith a newline";
    let digest = hisim_cache::local::hash_of(material);
    let path = directory.join(entry_filename(ARTIFACT_KIND, &digest).expect("a name"));
    std::fs::write(&path, "output_power\n0.5\n").expect("an entry");
    assert!(!crate::caching::describes(&path), "no companion yet");
    let companion = metadata_filepath(&path);
    std::fs::write(&companion, material.replace('\n', "\r\n")).expect("a companion with CRLF");
    assert!(crate::caching::describes(&path), "universal newlines");
    std::fs::write(&companion, "another key material").expect("a poisoned companion");
    assert!(!crate::caching::describes(&path), "the companion hashes to another name");
}

/// A miss in every cache directory names the artifact kind, the digest and the directories; the component writes
/// nothing where Python would compute and file the series.
#[test]
fn a_missing_entry_is_refused_and_writes_nothing() {
    if !manifest_present() {
        return;
    }
    let first = temporary_directory("empty_first");
    let second = temporary_directory("empty_second");
    let mut value = handover_of(&first, 2);
    value["simulation_parameters"]["cache_directories"] =
        json!([first.to_string_lossy().to_string(), second.to_string_lossy().to_string()]);
    let key = key_of(&value);
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("a missing entry");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(ARTIFACT_KIND), "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(refusal.message.contains(&first.to_string_lossy().to_string()), "{refusal}");
    assert!(refusal.message.contains(&second.to_string_lossy().to_string()), "{refusal}");
    assert_eq!(std::fs::read_dir(&first).expect("a directory").count(), 0);
    assert_eq!(std::fs::read_dir(&second).expect("a directory").count(), 0);
}

/// An entry without its `.meta` companion is not shown to belong to its key: Python discards and recomputes it,
/// while the component refuses and deletes nothing.
#[test]
fn an_entry_without_its_metadata_is_refused() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("without_meta");
    let value = handover_of(&directory, 2);
    let key = key_of(&value);
    let path = entry_path(&directory, &key);
    std::fs::write(&path, frame_csv(&[(0.5, 0.6, 4.6), (0.0, 0.0, 0.0)])).expect("an entry");
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("no metadata");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(path.is_file(), "the component deleted the entry");
}

/// An entry whose metadata hashes to another name is poisoned: Python discards it, the component refuses it and
/// leaves both files in place.
#[test]
fn an_entry_whose_metadata_hashes_to_another_name_is_refused() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("other_meta");
    let value = handover_of(&directory, 2);
    let key = key_of(&value);
    let path = entry_path(&directory, &key);
    std::fs::write(&path, frame_csv(&[(0.5, 0.6, 4.6), (0.0, 0.0, 0.0)])).expect("an entry");
    let companion = metadata_filepath(&path);
    std::fs::write(&companion, "pv_series:another:key:{}").expect("poisoned metadata");
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("poisoned metadata");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(path.is_file(), "the component deleted the entry");
    assert!(companion.is_file(), "the component deleted the metadata");
}

/// A validated entry feeds all seven outputs: each power is its ratio times the peak power, the energy multiplies
/// before it divides, and the inverter's loss goes where the inverter stands. A hit in a later cache directory is
/// used, and the installation location is not key material.
#[test]
fn a_validated_entry_feeds_every_output_and_the_location_picks_the_loss() {
    if !manifest_present() {
        return;
    }
    let first = temporary_directory("empty_first_hit");
    let second = temporary_directory("entry_second_hit");
    let rows = [(0.5, 0.6, 4.6), (0.0, 0.0, 0.0)];
    let mut value = handover_of(&second, 2);
    value["simulation_parameters"]["cache_directories"] =
        json!([first.to_string_lossy().to_string(), second.to_string_lossy().to_string()]);
    write_valid_entry(&second, &value, &rows);
    value["config"]["installation_location"] = json!("heated_zone");
    // The location is not a DTO field, so the entry written for an unheated space is still the one this run reads.
    let mut twin = PvSystemTwin::from_handover(&parse(&value)).expect("a prepared PV system");
    let outputs = step(&mut twin, 0).expect("publishes");
    let ac = 0.5 * PEAK_POWER_IN_WATT;
    let dc = 0.6 * PEAK_POWER_IN_WATT;
    let solar = 4.6 * PEAK_POWER_IN_WATT;
    assert_eq!(outputs.values().iter().filter(|value| value.is_some()).count(), OUTPUT_NAMES.len());
    assert_bits(&outputs, "ElectricityOutput", ac);
    assert_bits(&outputs, "ElectricityEnergyOutput", ac * SECONDS_PER_TIMESTEP as f64 / 3600.0);
    assert_bits(&outputs, "SolarPowerOnModulesInWatt", solar);
    assert_bits(&outputs, "DcPowerInWatt", dc);
    assert_bits(&outputs, "ModuleLossInWatt", solar - dc);
    assert_bits(&outputs, "HeatToHeatedZoneInWatt", dc - ac);
    assert_bits(&outputs, "HeatLossInWatt", 0.0);

    value["config"]["installation_location"] = json!("unheated_space");
    let mut unheated = PvSystemTwin::from_handover(&parse(&value)).expect("the same entry");
    let outputs = step(&mut unheated, 0).expect("publishes");
    assert_bits(&outputs, "HeatToHeatedZoneInWatt", 0.0);
    assert_bits(&outputs, "HeatLossInWatt", dc - ac);
    assert_eq!(std::fs::read_dir(&first).expect("a directory").count(), 0);
}

/// A file whose series is not one value per timestep of the run is Python's `ValueError` naming both lengths.
#[test]
fn a_series_of_another_length_is_refused_with_value_error() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("wrong_length");
    let value = handover_of(&directory, 3);
    write_valid_entry(&directory, &value, &[(0.5, 0.6, 4.6), (0.0, 0.0, 0.0)]);
    let refusal = PvSystemTwin::from_handover(&parse(&value)).expect_err("a short series");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains('2'), "{refusal}");
    assert!(refusal.message.contains('3'), "{refusal}");
}

/// Python indexes a list past its end with an `IndexError`, and a negative timestep from the series' end. A twin
/// that panicked, refused with another class or published outputs before refusing would fail here.
#[test]
fn a_timestep_past_a_series_is_an_index_error_and_negative_timesteps_wrap() {
    if !manifest_present() {
        return;
    }
    let rows = [(0.0, 0.0, 0.0), (0.5, 0.6, 4.6), (0.25, 0.25, 0.25)];
    let (mut twin, _) = prepared_twin(&rows);
    let last = step(&mut twin, -1).expect("Python's last timestep");
    assert_bits(&last, "ElectricityOutput", 0.25 * PEAK_POWER_IN_WATT);

    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    let error = twin
        .simulate(Step { timestep: 3, force_convergence: false }, &[0.0; 8], &mut outputs)
        .expect_err("past the end");
    assert_eq!(error.class_name, "IndexError", "{error}");
    assert!(error.message.contains(AC_POWER_RATIOS_KEY), "{error}");
    assert!(outputs.values().iter().all(Option::is_none), "nothing is published on a refusal");
    assert_eq!(step(&mut twin, -4).expect_err("before the start").class_name, "IndexError");
}

/// The inverter's loss goes to one output or the other; the unused one is Python's positive 0.0, and the loss keeps
/// the sign of its zero. A branch on the wrong location, or a `-0.0` written for the unused output, would fail.
#[test]
fn released_heat_in_watt_follows_the_location() {
    assert_eq!(released_heat_in_watt(true, 120.0), (120.0, 0.0));
    assert_eq!(released_heat_in_watt(false, 120.0), (0.0, 120.0));
    let (heated, lost) = released_heat_in_watt(true, -0.0);
    assert_eq!(heated.to_bits(), (-0.0_f64).to_bits());
    assert_eq!(lost.to_bits(), 0.0_f64.to_bits());
    let (heated, lost) = released_heat_in_watt(false, -0.0);
    assert_eq!(heated.to_bits(), 0.0_f64.to_bits());
    assert_eq!(lost.to_bits(), (-0.0_f64).to_bits());
    assert!(released_heat_in_watt(true, f64::NAN).0.is_nan());
    assert!(InstallationLocation::HeatedZone.releases_into_heated_zone());
    assert!(!InstallationLocation::UnheatedSpace.releases_into_heated_zone());
    assert!(!InstallationLocation::Outdoors.releases_into_heated_zone());
}

/// The step holds no state, reads no input and ignores `force_convergence`: repeated and forced passes with any
/// weather values give the same seven outputs, and save, restore and state paths do nothing.
#[test]
fn the_step_is_stateless_and_ignores_inputs_and_forced_passes() {
    if !manifest_present() {
        return;
    }
    let (mut twin, _) = prepared_twin(&[(0.0, 0.0, 0.0), (0.5, 0.6, 4.6)]);
    let mut free = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 1, force_convergence: false }, &[0.0; 8], &mut free).expect("a free pass");
    twin.save_state();
    let mut forced = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(
        Step { timestep: 1, force_convergence: true },
        &[f64::NAN, 1.0e300, -0.0, 25.0, 900.0, 180.0, 45.0, 3.5],
        &mut forced,
    )
    .expect("a forced pass");
    twin.restore_state();
    let mut again = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 1, force_convergence: false }, &[0.0; 8], &mut again).expect("a restored pass");
    for (have, want) in forced.values().iter().zip(free.values()).chain(again.values().iter().zip(free.values())) {
        assert_eq!(have.map(f64::to_bits), want.map(f64::to_bits), "a pass left a value behind");
    }
    assert!(twin.get_state().is_empty());
    assert!(twin.set_state("state.no_such_field", &StateValue::Float(1.0)).is_ok());
}

/// The products, the two differences and the energy keep IEEE semantics on ratios Python would never compute in a
/// real run: a negative zero, a subnormal, an overflow to infinity and `inf - inf`. Every expected value follows
/// from the step's law applied to the round peak power of 10 000 W and 900 s steps.
#[test]
fn unusual_ratios_keep_ieee_bits() {
    if !manifest_present() {
        return;
    }
    let huge = 1.0e300;
    let overflow = 1.7e308;
    let rows = [
        (0.5, 0.6, 4.6),
        (-0.0, 0.0, 0.0),
        (huge, huge, huge),
        (5e-324, 5e-324, 0.0),
        (1.0, -0.0, 0.0),
        (-overflow, overflow, overflow),
    ];
    let (mut twin, _) = prepared_twin(&rows);
    let normal = step(&mut twin, 0).expect("a step");
    assert_bits(&normal, "ElectricityOutput", 0.5 * PEAK_POWER_IN_WATT);
    assert_bits(&normal, "DcPowerInWatt", 0.6 * PEAK_POWER_IN_WATT);
    assert_bits(&normal, "SolarPowerOnModulesInWatt", 4.6 * PEAK_POWER_IN_WATT);
    assert_bits(&normal, "HeatLossInWatt", 0.6 * PEAK_POWER_IN_WATT - 0.5 * PEAK_POWER_IN_WATT);
    assert_bits(&normal, "ModuleLossInWatt", 4.6 * PEAK_POWER_IN_WATT - 0.6 * PEAK_POWER_IN_WATT);
    assert_bits(&normal, "ElectricityEnergyOutput", 0.5 * PEAK_POWER_IN_WATT * 900.0 / 3600.0);

    let negative_zero = step(&mut twin, 1).expect("a step");
    assert_bits(&negative_zero, "ElectricityOutput", -0.0 * PEAK_POWER_IN_WATT);
    assert_bits(&negative_zero, "ElectricityEnergyOutput", -0.0 * PEAK_POWER_IN_WATT * 900.0 / 3600.0);
    assert_bits(&negative_zero, "HeatLossInWatt", 0.0 - (-0.0 * PEAK_POWER_IN_WATT));

    let large = step(&mut twin, 2).expect("a step");
    assert_bits(&large, "ElectricityOutput", huge * PEAK_POWER_IN_WATT);
    assert_bits(&large, "DcPowerInWatt", huge * PEAK_POWER_IN_WATT);
    assert_bits(&large, "SolarPowerOnModulesInWatt", huge * PEAK_POWER_IN_WATT);
    assert_bits(&large, "HeatLossInWatt", 0.0);
    assert_bits(&large, "ModuleLossInWatt", 0.0);
    assert_bits(&large, "ElectricityEnergyOutput", huge * PEAK_POWER_IN_WATT * 900.0 / 3600.0);

    let subnormal = step(&mut twin, 3).expect("a step");
    assert_bits(&subnormal, "ElectricityOutput", 5e-324 * PEAK_POWER_IN_WATT);
    assert_bits(&subnormal, "ModuleLossInWatt", 0.0 - 5e-324 * PEAK_POWER_IN_WATT);

    let dc_zero = step(&mut twin, 4).expect("a step");
    assert_bits(&dc_zero, "DcPowerInWatt", -0.0 * PEAK_POWER_IN_WATT);
    assert_bits(&dc_zero, "HeatLossInWatt", -0.0 * PEAK_POWER_IN_WATT - 1.0 * PEAK_POWER_IN_WATT);
    assert_bits(&dc_zero, "ElectricityEnergyOutput", 1.0 * PEAK_POWER_IN_WATT * 900.0 / 3600.0);

    let infinities = step(&mut twin, 5).expect("a step");
    assert_bits(&infinities, "ElectricityOutput", -overflow * PEAK_POWER_IN_WATT);
    assert_bits(&infinities, "DcPowerInWatt", overflow * PEAK_POWER_IN_WATT);
    assert_bits(&infinities, "SolarPowerOnModulesInWatt", overflow * PEAK_POWER_IN_WATT);
    assert_bits(&infinities, "HeatLossInWatt", f64::INFINITY);
    assert!(output(&infinities, "ModuleLossInWatt").is_nan(), "inf - inf");
    assert_bits(&infinities, "ElectricityEnergyOutput", f64::NEG_INFINITY);
}

/// The hours of the test day: its energy is a constant power times this many hours.
const HOURS_PER_DAY: i64 = 24;
/// A constant AC power of the test day, in W.
const KPI_CONSTANT_POWER_IN_WATT: f64 = 1000.0;
/// An investment whose daily share over its lifetime is one euro in a 365-day year.
const KPI_INVESTMENT_IN_EURO: f64 = 3650.0;
/// The test array's embodied CO2, in kg.
const KPI_FOOTPRINT_IN_KG: f64 = 1000.0;
/// The test array's lifetime, in years.
const KPI_LIFETIME_IN_YEARS: f64 = 10.0;
/// A maintenance rate whose daily share in a 365-day year is one euro.
const KPI_MAINTENANCE_IN_EURO_PER_YEAR: f64 = 365.0;
/// The test array's subsidy, as a percentage of its investment.
const KPI_SUBSIDY_PERCENTAGE: f64 = 0.0;

/// The five capex fields `CapexComputationHelperFunctions` reads, in Python's order, as one test array holds them.
fn kpi_figures() -> [Option<f64>; 5] {
    [
        Some(KPI_INVESTMENT_IN_EURO),
        Some(KPI_FOOTPRINT_IN_KG),
        Some(KPI_LIFETIME_IN_YEARS),
        Some(KPI_MAINTENANCE_IN_EURO_PER_YEAR),
        Some(KPI_SUBSIDY_PERCENTAGE),
    ]
}

/// A configuration whose identity's plain name, array power and five capex figures the test chooses.
fn kpi_config(component_id_name: &str, power_in_watt: f64, figures: [Option<f64>; 5]) -> Fields {
    let [investment, footprint, lifetime, maintenance, subsidy] = figures;
    serde_json::from_value(json!({
        "component_id": {"name": component_id_name, "building": null, "unit": null},
        "power_in_watt": power_in_watt,
        "investment_costs_in_euro": investment,
        "device_co2_footprint_in_kg": footprint,
        "lifetime_in_years": lifetime,
        "maintenance_costs_in_euro_per_year": maintenance,
        "subsidy_as_percentage_of_investment_costs": subsidy,
    }))
    .expect("a configuration")
}

/// One day of 900 s steps in Germany in 2021; the capex helper's duration follows the number of steps.
fn kpi_parameters(timesteps: i64) -> SimulationParameters {
    serde_json::from_value(json!({
        "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
        "seconds_per_timestep": SECONDS_PER_TIMESTEP, "year": 2021, "timesteps": timesteps,
        "country": "DE", "weather_year": null, "part_load_above_seconds": 0.0,
        "surplus_control": false, "multiple_buildings": false
    }))
    .expect("simulation parameters")
}

/// One result column, described as the oracle describes `all_outputs`.
fn kpi_output(component_name: &str, field_name: &str, load_type: LoadTypes, unit: Units) -> OutputColumn {
    OutputColumn {
        component_name: component_name.into(),
        building_label: String::new(),
        field_name: field_name.into(),
        load_type: load_type.name().into(),
        unit: unit.name().into(),
        postprocessing_flags: Vec::new(),
    }
}

/// The one output `get_cost_opex` reads: `ElectricityEnergyOutput` of electricity, in Wh.
fn correct_output(component_name: &str) -> OutputColumn {
    kpi_output(component_name, ELECTRICITY_ENERGY_OUTPUT, LoadTypes::Electricity, Units::WattHour)
}

/// A result set of the given output columns and their values, in `all_outputs`' order.
fn kpi_results(columns: Vec<(OutputColumn, Vec<f64>)>) -> Results {
    let (outputs, values): (Vec<_>, Vec<_>) = columns.into_iter().unzip();
    Results::new(outputs, values, SECONDS_PER_TIMESTEP).expect("a result set")
}

/// The number of 900 s steps in one day.
fn day_timesteps() -> i64 {
    HOURS_PER_DAY * SECONDS_PER_HOUR as i64 / SECONDS_PER_TIMESTEP
}

/// The `ElectricityEnergyOutput` of a constant AC power over a day: power times the step's fraction of an hour, in Wh.
fn day_energy_column(power_in_watt: f64) -> Vec<f64> {
    let timesteps = usize::try_from(day_timesteps()).expect("a whole number of steps per day");
    vec![power_in_watt * SECONDS_PER_TIMESTEP as f64 / SECONDS_PER_HOUR; timesteps]
}

/// The negative production `get_cost_opex` reports for one run's results and one configured identity.
fn kpi_consumption(
    runtime_name: &str,
    configured_name: &str,
    results: &Results,
    parameters: &SimulationParameters,
) -> f64 {
    let config = RefCell::new(kpi_config(configured_name, PEAK_POWER_IN_WATT, kpi_figures()));
    let run = ComponentRun::new(runtime_name, &config, parameters, results);
    cost_opex::<PvSystemTwin>(&run).expect("the opex").total_consumption_in_kwh
}

/// `PVSystem` reports no KPI entries of its own and does not declare `MODELS_NO_DEVICE`: it is a real device, whose
/// three post-processing methods answer instead of taking the deviceless defaults.
#[test]
fn the_pv_system_reports_no_entries_and_is_a_device() {
    const { assert!(!<PvSystemTwin as ComponentKpis>::MODELS_NO_DEVICE) };
    let config = RefCell::new(kpi_config("PVSystem", PEAK_POWER_IN_WATT, kpi_figures()));
    let parameters = kpi_parameters(day_timesteps());
    let results = kpi_results(vec![(correct_output("PVSystem"), day_energy_column(KPI_CONSTANT_POWER_IN_WATT))]);
    let run = ComponentRun::new("PVSystem", &config, &parameters, &results);
    assert!(component_kpi_entries(&run).is_empty());
}

/// A component that declares `MODELS_NO_DEVICE` reports nothing and costs nothing, unlike the PV system.
#[test]
fn a_deviceless_component_costs_nothing() {
    /// A component that models no device.
    struct Deviceless;
    impl ComponentKpis for Deviceless {
        const MODELS_NO_DEVICE: bool = true;
    }

    let parameters = kpi_parameters(day_timesteps());
    let results = kpi_results(Vec::new());
    let config = RefCell::new(Fields::default());
    let run = ComponentRun::new("Deviceless", &config, &parameters, &results);
    assert!(Deviceless.get_component_kpi_entries(&run).expect("no entries").is_empty());
    assert_eq!(
        Deviceless.get_cost_opex(&run).expect("zero opex"),
        OpexCostDataClass::get_default_opex_cost_data_class()
    );
    assert_eq!(
        capital_cost_data::<Deviceless>(&mut Fields::default(), &parameters).expect("zero capex"),
        CapexCostDataClass::get_default_capex_cost_data_class()
    );
}

/// A constant 1 kW over a day produces 24 kWh, reported as a negative consumption; the maintenance is the configured
/// yearly rate's share of the one-day run, rounded as the shared capex helper rounds it.
#[test]
fn a_constant_days_production_is_negative_and_maintenance_comes_from_capex() {
    let column = day_energy_column(KPI_CONSTANT_POWER_IN_WATT);
    assert_eq!(py_sum(&column), KPI_CONSTANT_POWER_IN_WATT * HOURS_PER_DAY as f64);
    let results = kpi_results(vec![(correct_output("PVSystem"), column)]);
    let parameters = kpi_parameters(day_timesteps());
    let config = RefCell::new(kpi_config("PVSystem", PEAK_POWER_IN_WATT, kpi_figures()));
    let run = ComponentRun::new("PVSystem", &config, &parameters, &results);
    let opex = cost_opex::<PvSystemTwin>(&run).expect("the opex");

    let energy_in_kwh = KPI_CONSTANT_POWER_IN_WATT * HOURS_PER_DAY as f64 * WATT_HOUR_TO_KILOWATT_HOUR;
    assert_eq!(opex.total_consumption_in_kwh, -energy_in_kwh);
    assert_eq!(opex.opex_energy_cost_in_euro, 0.0);
    assert_eq!(opex.co2_footprint_in_kg, 0.0);
    assert_eq!(opex.loadtype, LoadTypes::Electricity);
    assert_eq!(opex.consumption_for_space_heating_in_kwh, 0.0);
    assert_eq!(opex.consumption_for_domestic_hot_water_in_kwh, 0.0);
    assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::RooftopPv));
    let fraction_of_year = parameters.duration_in_seconds() / SECONDS_PER_YEAR;
    assert_eq!(opex.opex_maintenance_cost_in_euro, py_round(KPI_MAINTENANCE_IN_EURO_PER_YEAR * fraction_of_year, 2));
}

/// Production exists only when the component has the electricity-energy output it reads, and Python compares an
/// output's owner with `config.component_id.name` rather than the runtime name (`component_id.key`).
#[test]
fn only_the_configured_components_energy_output_counts_as_production() {
    let parameters = kpi_parameters(day_timesteps());
    let day = day_energy_column(KPI_CONSTANT_POWER_IN_WATT);
    let wrong_outputs = vec![
        (kpi_output("Other", ELECTRICITY_ENERGY_OUTPUT, LoadTypes::Electricity, Units::WattHour), day.clone()),
        (kpi_output("PVSystem", "ElectricityOutput", LoadTypes::Electricity, Units::WattHour), day.clone()),
        (kpi_output("PVSystem", ELECTRICITY_ENERGY_OUTPUT, LoadTypes::Heating, Units::WattHour), day.clone()),
        (kpi_output("PVSystem", ELECTRICITY_ENERGY_OUTPUT, LoadTypes::Electricity, Units::Watt), day.clone()),
    ];
    let results = kpi_results(wrong_outputs);
    assert_eq!(kpi_consumption("PVSystem", "PVSystem", &results, &parameters), 0.0);

    let results = kpi_results(vec![(correct_output("PVSystem"), day.clone())]);
    let energy_in_kwh = KPI_CONSTANT_POWER_IN_WATT * HOURS_PER_DAY as f64 * WATT_HOUR_TO_KILOWATT_HOUR;
    // The runtime name may be an assembly address while the configured identity's name stays plain.
    assert_eq!(kpi_consumption("BUI1_pv-east-PVSystem", "PVSystem", &results, &parameters), -energy_in_kwh);
    // The reverse: an output of the runtime name is not the configured identity's output.
    assert_eq!(kpi_consumption("PVSystem", "Other", &results, &parameters), 0.0);

    // Python's loop over all outputs keeps the last matching column's builtin sum.
    let doubled: Vec<f64> = day.iter().map(|energy| energy * 2.0).collect();
    let results = kpi_results(vec![(correct_output("PVSystem"), day), (correct_output("PVSystem"), doubled)]);
    assert_eq!(kpi_consumption("PVSystem", "PVSystem", &results, &parameters), -(2.0 * energy_in_kwh));
}

/// Python writes the builtin `sum(...)`, whose NaN propagates; a `Series.sum()` or a `nansum` would skip it.
#[test]
fn a_nan_in_the_energy_column_is_not_skipped() {
    let mut column = day_energy_column(KPI_CONSTANT_POWER_IN_WATT);
    column[0] = f64::NAN;
    assert!(py_sum(&column).is_nan());
    let results = kpi_results(vec![(correct_output("PVSystem"), column)]);
    let parameters = kpi_parameters(day_timesteps());
    assert!(kpi_consumption("PVSystem", "PVSystem", &results, &parameters).is_nan());
}

/// With no capex figures of its own, a PV array is costed per kW of installed power by the shared device-cost helper,
/// under the generated rooftop-PV tag; its five rounded figures are written back into the configuration.
#[test]
fn capex_is_costed_per_kilowatt_and_written_back_into_the_configuration() {
    let parameters = kpi_parameters(day_timesteps());
    let mut unset = kpi_config("PVSystem", PEAK_POWER_IN_WATT, [None; 5]);
    let expected = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
        &parameters,
        ComponentType::Pv,
        Units::Kilowatt,
        PEAK_POWER_IN_WATT * WATT_TO_KILOWATT,
        &unset,
        Some(KpiTagEnumClass::RooftopPv),
    )
    .expect("the table's capex");
    let capex = cost_capex(&mut unset, &parameters).expect("the PV capex");
    assert_eq!(capex, expected);
    assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::RooftopPv));
    let written = [
        ("investment_costs_in_euro", capex.capex_investment_cost_in_euro),
        ("device_co2_footprint_in_kg", capex.device_co2_footprint_in_kg),
        ("lifetime_in_years", capex.lifetime_in_years),
        ("maintenance_costs_in_euro_per_year", capex.maintenance_costs_in_euro_per_year),
        ("subsidy_as_percentage_of_investment_costs", capex.subsidy_as_percentage_of_investment_costs),
    ];
    for (field, figure) in written {
        assert_eq!(unset.f64(field).expect("a written capex figure"), figure, "{field}");
    }
}

/// A configuration with its own figures prorates the two one-time figures over its lifetime and the simulated
/// fraction of a year; the yearly maintenance uses that fraction alone. A second call reads the written figures.
#[test]
fn configured_capex_figures_prorate_over_the_simulated_period() {
    let parameters = kpi_parameters(day_timesteps());
    let mut config = kpi_config("PVSystem", PEAK_POWER_IN_WATT, kpi_figures());
    let capex = cost_capex(&mut config, &parameters).expect("the configured capex");
    let fraction_of_year = parameters.duration_in_seconds() / SECONDS_PER_YEAR;
    assert_eq!(capex.capex_investment_cost_in_euro, KPI_INVESTMENT_IN_EURO);
    assert_eq!(capex.device_co2_footprint_in_kg, KPI_FOOTPRINT_IN_KG);
    assert_eq!(capex.lifetime_in_years, KPI_LIFETIME_IN_YEARS);
    assert_eq!(
        capex.capex_investment_cost_for_simulated_period_in_euro,
        py_round((KPI_INVESTMENT_IN_EURO / KPI_LIFETIME_IN_YEARS) * fraction_of_year, 2)
    );
    assert_eq!(
        capex.device_co2_footprint_for_simulated_period_in_kg,
        py_round((KPI_FOOTPRINT_IN_KG / KPI_LIFETIME_IN_YEARS) * fraction_of_year, 2)
    );
    assert_eq!(capex.maintenance_costs_in_euro_per_year, KPI_MAINTENANCE_IN_EURO_PER_YEAR);
    assert_eq!(
        capex.maintenance_cost_per_simulated_period_in_euro,
        py_round(KPI_MAINTENANCE_IN_EURO_PER_YEAR * fraction_of_year, 2)
    );
    assert_eq!(capex.subsidy_as_percentage_of_investment_costs, KPI_SUBSIDY_PERCENTAGE);
    assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::RooftopPv));
    assert_eq!(cost_capex(&mut config, &parameters).expect("a second capex"), capex);
}

/// A missing identity, a mixed set of capex figures and an unresolved array size refuse with Python's classes.
#[test]
fn kpi_refusals_use_pythons_exception_classes() {
    let parameters = kpi_parameters(day_timesteps());
    let results = kpi_results(vec![(correct_output("PVSystem"), day_energy_column(KPI_CONSTANT_POWER_IN_WATT))]);
    let without_identity: Fields = serde_json::from_value(json!({
        "power_in_watt": PEAK_POWER_IN_WATT,
        "investment_costs_in_euro": null, "device_co2_footprint_in_kg": null,
        "lifetime_in_years": null, "maintenance_costs_in_euro_per_year": null,
        "subsidy_as_percentage_of_investment_costs": null
    }))
    .expect("a configuration without an identity");
    let config = RefCell::new(without_identity);
    let run = ComponentRun::new("PVSystem", &config, &parameters, &results);
    assert_eq!(cost_opex::<PvSystemTwin>(&run).expect_err("no identity").class_name, "AttributeError");

    let mut nameless = kpi_config("PVSystem", PEAK_POWER_IN_WATT, kpi_figures());
    nameless.set("component_id", json!({}));
    let config = RefCell::new(nameless);
    let run = ComponentRun::new("PVSystem", &config, &parameters, &results);
    assert_eq!(cost_opex::<PvSystemTwin>(&run).expect_err("no identity name").class_name, "AttributeError");

    let mut mixed = kpi_config("PVSystem", PEAK_POWER_IN_WATT, [Some(KPI_INVESTMENT_IN_EURO), None, None, None, None]);
    assert_eq!(cost_capex(&mut mixed, &parameters).expect_err("mixed capex fields").class_name, "ValueError");

    let mut unresolved = kpi_config("PVSystem", PEAK_POWER_IN_WATT, [None; 5]);
    unresolved.set("power_in_watt", json!("AUTO"));
    assert_eq!(cost_capex(&mut unresolved, &parameters).expect_err("an AUTO size").class_name, "ConfigSizingError");
}
