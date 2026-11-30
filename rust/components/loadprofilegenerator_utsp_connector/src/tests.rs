//! Unit tests of what the whole occupancy derives beyond the component harness: the legacy key view's
//! JSON and digest for three configurations, the guids and keys of a list of households, Python's warm-water
//! constants and calendar days, and every refusal the component gives where Python computes a profile.
//!
//! The expected JSON texts and digests were computed with Python's `UtspLpgConnectorConfig.from_dict`,
//! `cache_key_view().to_json()`, `minute_profile_key_material` and `CacheEntryMetadata.hash_of`.
//! The hand-overs are built from `/task/handover_example.json`'s shape.

use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

use hisim_component::{Component, Handover, Refusal, SimulationParameters};
use serde_json::{json, Value};

use crate::configuration::WarmWaterConfig;
use crate::loadprofilegenerator_utsp_connector::{
    lpg_request_days, request_configs,
    vary_guids_for_lpg_utsp_requests_if_config_household_is_a_list_and_contains_duplicated_household_types,
    warm_water_branch, JsonReference, StrGuid, UtspConnectorTwin, UtspLpgConnectorConfig, WarmWaterBranchRequest,
    WarmWaterDefaults, DEFAULT_WW_MASS_INPUT, DEFAULT_WW_TEMPERATURE_INPUT,
};

/// A recorded whole hand-over of the cached CHR01 profile, a 900 s January week at both ports unwired.
const EXAMPLE: &str = include_str!("../tests/handover_example.json");
/// The digest of the example configuration's one missing cache entry, as Python files it.
const EXAMPLE_DIGEST: &str = "5bf03f00a52678ab72fd1fd65bbe9740c30535522875584cfb7f914adce54a83";
/// The digests of three requests of a list of three equal households, as Python varies their guids.
const VARIED_DIGESTS: [&str; 3] = [
    "1fb3b8c55c4d9b301cd151cd713eefb71304d9757843279e4f5c621ec9d09adb",
    "0fd29e29ac1f7dcaf58b93c9027c626ba07e43626dc44269135aa0d74fa7c456",
    "e6b319725f6d4fc81a60ffaacf88a47739d8bb6c1016e7cafffbdfdee910e972",
];
/// `cache_key_view().to_json()` of the example's one-household configuration.
const VIEW_ONE: &str = r#"{"component_id": {"name": "UTSPConnector", "building": null, "unit": null}, "data_acquisition_mode": "use_local_lpg", "household": {"Name": "CHR01 Couple both at Work", "Guid": {"StrVal": "516a33ab-79e1-4221-853b-967fc11cc85a"}}, "energy_intensity": "EnergySaving", "travel_route_set": {"Name": "Travel Route Set for 10km Commuting Distance", "Guid": {"StrVal": "ca46be86-9cc7-47b5-9769-abff78ceca7a"}}, "transportation_device_set": {"Name": "Bus and one 30 km/h Car", "Guid": {"StrVal": "6ac74bd0-bacd-4b39-b84a-dc7ae16702c9"}}, "charging_station_set": {"Name": "Charging At Home with 11 kW", "Guid": {"StrVal": "78dae308-24c4-45cc-8bdf-b001d61f45c2"}}, "profile_with_washing_machine_and_dishwasher": true, "predictive_control": false, "result_dir_path": "", "cache_dir_path": null, "name_of_predefined_loadprofile": "CHR01 Couple both at Work", "predefined_loadprofile_filepaths": null, "guid": "", "calculation_index_for_local_lpg": null, "cars": null}"#;
/// `cache_key_view().to_json()` of a list of three equal households.
const VIEW_LIST: &str = r#"{"component_id": {"name": "UTSPConnector", "building": null, "unit": null}, "data_acquisition_mode": "use_local_lpg", "household": [{"Name": "CHR01 Couple both at Work", "Guid": {"StrVal": "516a33ab-79e1-4221-853b-967fc11cc85a"}}, {"Name": "CHR01 Couple both at Work", "Guid": {"StrVal": "516a33ab-79e1-4221-853b-967fc11cc85a"}}, {"Name": "CHR01 Couple both at Work", "Guid": {"StrVal": "516a33ab-79e1-4221-853b-967fc11cc85a"}}], "energy_intensity": "EnergySaving", "travel_route_set": {"Name": "Travel Route Set for 10km Commuting Distance", "Guid": {"StrVal": "ca46be86-9cc7-47b5-9769-abff78ceca7a"}}, "transportation_device_set": {"Name": "Bus and one 30 km/h Car", "Guid": {"StrVal": "6ac74bd0-bacd-4b39-b84a-dc7ae16702c9"}}, "charging_station_set": {"Name": "Charging At Home with 11 kW", "Guid": {"StrVal": "78dae308-24c4-45cc-8bdf-b001d61f45c2"}}, "profile_with_washing_machine_and_dishwasher": true, "predictive_control": false, "result_dir_path": "", "cache_dir_path": null, "name_of_predefined_loadprofile": "CHR01 Couple both at Work", "predefined_loadprofile_filepaths": null, "guid": "", "calculation_index_for_local_lpg": null, "cars": null}"#;
/// `cache_key_view().to_json()` of another mode, name, unit, guid and car list, with the cleared fields set.
const VIEW_OTHER: &str = r#"{"component_id": {"name": "OtherOccupancy", "building": null, "unit": "APT2"}, "data_acquisition_mode": "use_utsp", "household": {"Name": "CHR01 Couple both at Work", "Guid": {"StrVal": "516a33ab-79e1-4221-853b-967fc11cc85a"}}, "energy_intensity": "EnergySaving", "travel_route_set": {"Name": "Travel Route Set for 10km Commuting Distance", "Guid": {"StrVal": "ca46be86-9cc7-47b5-9769-abff78ceca7a"}}, "transportation_device_set": {"Name": "Bus and one 30 km/h Car", "Guid": {"StrVal": "6ac74bd0-bacd-4b39-b84a-dc7ae16702c9"}}, "charging_station_set": {"Name": "Charging At Home with 11 kW", "Guid": {"StrVal": "78dae308-24c4-45cc-8bdf-b001d61f45c2"}}, "profile_with_washing_machine_and_dishwasher": true, "predictive_control": true, "result_dir_path": "", "cache_dir_path": null, "name_of_predefined_loadprofile": "AVG", "predefined_loadprofile_filepaths": null, "guid": "request-7", "calculation_index_for_local_lpg": null, "cars": ["Car1", "Car2"]}"#;

/// One parsed example hand-over, before a test changes its configuration or parameters.
fn example() -> Value {
    serde_json::from_str(EXAMPLE).expect("the recorded example is JSON")
}

/// Decode the example's simulation parameters.
fn parameters_of(value: &Value) -> SimulationParameters {
    serde_json::from_value(value["simulation_parameters"].clone()).expect("the example carries parameters")
}

/// Build the component from one hand-over's JSON value.
fn twin_from(value: &Value) -> Result<UtspConnectorTwin, Refusal> {
    let handover = Handover::parse(&value.to_string()).expect("a readable hand-over");
    UtspConnectorTwin::from_handover(&handover)
}

/// Decode one hand-over's configuration into its typed fields.
fn config_of(value: &Value) -> UtspLpgConnectorConfig {
    let handover = Handover::parse(&value.to_string()).expect("a readable hand-over");
    UtspLpgConnectorConfig::from_fields(&handover.config).expect("the realized configuration decodes")
}

/// A unique temporary directory for one test; only a unit test writes files.
fn temporary_directory(name: &str) -> PathBuf {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let path = std::env::temp_dir().join(format!(
        "hisim-utsp-test-{}-{}-{name}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir_all(&path).expect("the temporary directory can be created");
    path
}

/// Read the example's household reference as a typed catalogue reference.
fn household_reference() -> JsonReference {
    serde_json::from_value(example()["config"]["household"].clone()).expect("a catalogue reference")
}

/// A hand-over of the predefined mode with one external profile directory.
fn with_external_profile(directory: &str) -> Value {
    let mut value = example();
    value["config"]["data_acquisition_mode"] = json!("use_predefined_profile");
    value["config"]["predefined_loadprofile_filepaths"] = json!(directory);
    value
}

/// A hand-over of the generator mode whose only cache directory is `directory`.
fn with_cache_directory(directory: &str) -> Value {
    let mut value = example();
    value["config"]["data_acquisition_mode"] = json!("use_local_lpg");
    value["config"]["cache_dir_path"] = json!(null);
    value["simulation_parameters"]["cache_directories"] = json!([directory]);
    value
}

/// Three configurations' key views and digests are Python's, including the cleared fields and nested order.
#[test]
fn key_views_and_digests_match_python() {
    let mut duplicates = example();
    let household = duplicates["config"]["household"].clone();
    duplicates["config"]["household"] = json!([household.clone(), household.clone(), household]);
    let mut other = example();
    other["config"]["component_id"] = json!({"name": "OtherOccupancy", "building": "BUI1", "unit": "APT2"});
    other["config"]["data_acquisition_mode"] = json!("use_utsp");
    other["config"]["name_of_predefined_loadprofile"] = json!("AVG");
    other["config"]["guid"] = json!("request-7");
    other["config"]["cars"] = json!(["Car1", "Car2"]);
    other["config"]["result_dir_path"] = json!("/tmp/results");
    other["config"]["cache_dir_path"] = json!("/tmp/cache");
    other["config"]["calculation_index_for_local_lpg"] = json!(5);
    other["config"]["predictive_control"] = json!(true);

    let cases: [(&str, Value, &str, &str); 3] = [
        ("one household", example(), VIEW_ONE, EXAMPLE_DIGEST),
        (
            "list with duplicates",
            duplicates,
            VIEW_LIST,
            "8b96441d7570da0d8cfd69ceddc34f288bc7d04fb33eb2ade22e9372e3634577",
        ),
        (
            "another mode and name",
            other,
            VIEW_OTHER,
            "c67ab4ef587e668bb4e3272b05c6b6d9f98e13c01b45eaa8f6ea3378c7e059d3",
        ),
    ];
    for (label, value, expected_view, expected_digest) in cases {
        let view = config_of(&value).cache_key_view_json().expect("the key view renders");
        assert_eq!(view, expected_view, "{label}: Python's to_json order");
        let (material, digest) = hisim_cache::lpg_minute_profile_key(&view, 2021).expect("the legacy key computes");
        assert_eq!(
            material,
            format!("{expected_view}:lpg_minute_profiles:version=2:lpg_request=2021-01-01..2022-01-01"),
            "{label}"
        );
        assert_eq!(digest, expected_digest, "{label}: Python's sha256 of the material");
    }
}

/// A guid-less list becomes one request per household, with Python's varied guids and request digests.
#[test]
fn request_guids_and_digests_match_python() {
    let mut value = example();
    let household = value["config"]["household"].clone();
    value["config"]["household"] = json!([household.clone(), household.clone(), household]);
    let requests = request_configs(&config_of(&value));
    let guids: Vec<&str> = requests.iter().map(|request| request.guid.as_str()).collect();
    assert_eq!(guids, ["3", "2", "1"], "Python's duplicate count and removal");
    for (request, expected) in requests.iter().zip(VARIED_DIGESTS) {
        let view = request.cache_key_view_json().expect("a request's key view renders");
        let (_, digest) = hisim_cache::lpg_minute_profile_key(&view, 2021).expect("a request's key computes");
        assert_eq!(digest, expected);
    }

    let first = household_reference();
    let second = JsonReference {
        name: Some("CHR02 Couple both at Work".to_string()),
        guid: Some(StrGuid { str_val: Some("another-guid".to_string()) }),
    };
    let third =
        JsonReference { name: Some("CHR03".to_string()), guid: Some(StrGuid { str_val: Some("third".to_string()) }) };
    let vary = vary_guids_for_lpg_utsp_requests_if_config_household_is_a_list_and_contains_duplicated_household_types;
    assert_eq!(vary(&[first.clone(), second.clone(), third]), ["1", "1", "1"]);
    assert_eq!(vary(&[first.clone(), second.clone(), first]), ["2", "1", "1"]);
}

/// Python's four configuration constants, two module defaults and the branch's zero-divisor class.
#[test]
fn warm_water_constants_and_lpg_days_match_python() {
    let config = WarmWaterConfig::constants();
    assert_eq!(config.ww_temperature_demand_in_celsius.to_bits(), 45.0_f64.to_bits());
    assert_eq!(config.freshwater_temperature_in_celsius.to_bits(), 10.0_f64.to_bits());
    assert_eq!(config.temperature_difference_cold_in_kelvin.to_bits(), 6.0_f64.to_bits());
    assert_eq!(config.specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin.to_bits(), 4180.0_f64.to_bits());
    let defaults = WarmWaterDefaults::constants();
    assert_eq!(defaults.default_ww_temperature_input_in_celsius.to_bits(), DEFAULT_WW_TEMPERATURE_INPUT.to_bits());
    assert_eq!(defaults.default_ww_mass_input_in_kg_per_second.to_bits(), DEFAULT_WW_MASS_INPUT.to_bits());
    assert_eq!(DEFAULT_WW_TEMPERATURE_INPUT.to_bits(), 40.45_f64.to_bits());
    assert_eq!(DEFAULT_WW_MASS_INPUT.to_bits(), 9.3_f64.to_bits());

    let refusal = warm_water_branch(
        &config,
        &defaults,
        &WarmWaterBranchRequest {
            water_consumption_in_liter: 1.0,
            ww_mass_input_in_kg_per_second: 0.1,
            ww_temperature_input_in_celsius: 16.0,
        },
    )
    .expect_err("a supply at the return's temperature divides by zero");
    assert_eq!(refusal.class_name, "ZeroDivisionError");
    let parameters = parameters_of(&example());
    assert_eq!(
        lpg_request_days(&parameters).expect("the example's year has a next 1 January"),
        ("2021-01-01".to_string(), "2022-01-01".to_string())
    );
}

/// Predictive control writes Python's simulation repository every step: the component refuses at construction.
#[test]
fn predictive_control_is_refused_with_pythons_not_implemented_error() {
    let mut value = example();
    value["config"]["predictive_control"] = json!(true);
    let refusal = twin_from(&value).expect_err("the forecast cannot be published");
    assert_eq!(refusal.class_name, "NotImplementedError");
    assert!(refusal.message.contains("forecast"), "{refusal}");
}

/// An external profile directory that does not exist or is empty is Python's `ValueError`.
#[test]
fn bad_external_profile_directories_are_value_errors() {
    let root = temporary_directory("external");
    let missing = root.join("CHR01_Couple_both_at_Work_missing").to_string_lossy().into_owned();
    let refusal = twin_from(&with_external_profile(&missing)).expect_err("the directory does not exist");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("doesn´t exist"), "{refusal}");

    let empty = root.join("CHR01_Couple_both_at_Work_empty").to_string_lossy().into_owned();
    std::fs::create_dir_all(&empty).expect("the test can make an empty directory");
    let refusal = twin_from(&with_external_profile(&empty)).expect_err("the directory is empty");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("wrong"), "{refusal}");
    let _ = std::fs::remove_dir_all(&root);
}

/// A miss names the digest of every request Python would file and the directory the component looked in.
#[test]
fn a_missing_entry_names_every_digest_and_the_directories() {
    let root = temporary_directory("missing");
    let directory = root.to_string_lossy().into_owned();
    let mut value = with_cache_directory(&directory);
    let household = value["config"]["household"].clone();
    value["config"]["household"] = json!([household.clone(), household.clone(), household]);
    let refusal = twin_from(&value).expect_err("no entry of the three requests exists");
    assert_eq!(refusal.class_name, "ValueError");
    for digest in VARIED_DIGESTS {
        assert!(refusal.message.contains(digest), "{digest} is missing from {refusal}");
    }
    assert!(refusal.message.contains(&directory), "{refusal}");
    let _ = std::fs::remove_dir_all(&root);
}

/// An entry without its `.cache.meta` companion is a miss and Python's `ValueError`; nothing is deleted.
#[test]
fn an_entry_without_metadata_is_refused_and_left_in_place() {
    let root = temporary_directory("no_meta");
    let filename = format!("UTSPConnector_{EXAMPLE_DIGEST}.cache");
    let data = root.join(&filename);
    std::fs::write(&data, b"[]").expect("the test can write a temporary entry");
    let directory = root.to_string_lossy().into_owned();
    let refusal = twin_from(&with_cache_directory(&directory)).expect_err("the companion is missing");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains(EXAMPLE_DIGEST), "{refusal}");
    assert!(data.is_file(), "the component deleted nothing");
    assert!(!root.join(format!("{filename}.meta")).exists(), "the test wrote no companion");
    let _ = std::fs::remove_dir_all(&root);
}

/// An entry whose metadata hashes to another name is a miss, and both files stay where they are.
#[test]
fn an_entry_with_another_keys_metadata_is_refused_and_left_in_place() {
    let root = temporary_directory("other_meta");
    let filename = format!("UTSPConnector_{EXAMPLE_DIGEST}.cache");
    let data = root.join(&filename);
    let metadata = root.join(format!("{filename}.meta"));
    std::fs::write(&data, b"[]").expect("the test can write a temporary entry");
    std::fs::write(&metadata, b"another key material").expect("the test can write a temporary companion");
    let directory = root.to_string_lossy().into_owned();
    let refusal = twin_from(&with_cache_directory(&directory)).expect_err("the companion names another key");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains(EXAMPLE_DIGEST), "{refusal}");
    assert!(data.is_file(), "the component deleted no data");
    assert!(metadata.is_file(), "the component deleted no metadata");
    let _ = std::fs::remove_dir_all(&root);
}
