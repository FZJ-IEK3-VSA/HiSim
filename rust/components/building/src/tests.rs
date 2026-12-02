//! Unit tests of what the component harness cannot name: the TABULA lookup, the envelope's scaling law, the
//! conductances, the window geometries, the DTO's key material, the cache entry's validation and the state's kinds.
//!
//! Every hand-over is built from the shape of a whole component's hand-over (`/task/handover_example.json`): the
//! realized configuration, the run's simulation parameters with its inputs and cache directories, its ports as wired
//! and the weather's digest, with none of Python's prepared values. A test that needs a producer key or a cache entry
//! uses a fresh temporary directory and runs only when the build embedded a producer manifest; the digests themselves
//! are the harness's, which computes Python's and the component's side by side.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use hisim_component::channels::DispatchRule;
use hisim_component::declaration::{Declaration, DeclaredOutput, FeedRule, MONITORED_ONLY_WEIGHT};
use hisim_component::loadtypes::{InandOutputType, InstallationLocation, LoadTypes, Units};
use hisim_component::{
    Component, Handover, Outputs, Refusal, SimulationParameters, StateRecord, StateValue, Step, WireEnum,
};
use serde_json::{json, Value};

use crate::building::{
    build, build_solar_gains_inputs, cache_entry, get_conductances, get_windows, share_of_gains_lost_through_windows,
    BuildingState,
};
use crate::caching::{describes, entry_filename, hash_in_filename, metadata_filepath, CacheKey};
use crate::config::BuildingConfig;
use crate::declaration::{
    ELECTRIC_HEATING_CLASS, EMS_CLASS, HEAT_DELIVERED_IN_WATT, HEAT_DISTRIBUTION_CLASS, HEAT_DRAWN_FOR_COOLING_IN_WATT,
    THERMAL_OUTPUT_SH_POWER, UTSP_CLASS, WEATHER_CLASS,
};
use crate::dynamic_component::{get_channel, get_channel_inputs, DEVICE_HEAT_CHANNEL, DEVICE_HEAT_TAG};
use crate::energy_ports::{
    EnergyPortSpec, CHANNEL_ENERGY_PORT, HEAT_RELEASED_INTO_THE_HEATED_ZONE, ROOM_HEAT_LOSS_PORT, SOLAR_GAIN_PORT,
    STORED_ROOM_HEAT_PORT,
};
use crate::information::{BuildingInformation, HousingTable, HOUSING_RELATIVE_PATH, WINDOWS_DIRECTIONS};
use crate::ports;
use crate::solar_gains::{
    SolarGainsInputs, WindowGeometry, ARTIFACT_KIND, KEY_MATERIAL_FIELDS, PAYLOAD_FIELDS, SERIES_COLUMN,
};
use crate::BuildingTwin;

/// A synthetic TABULA row of round numbers, so a scaling or conductance law can be checked without a recorded value.
const SYNTHETIC_ROW: &[(&str, &str)] = &[
    ("Code_BuildingVariant", "TEST.ROW.001"),
    ("A_C_Ref", "100"),
    ("A_Roof_1", "10"),
    ("A_Roof_2", "20"),
    ("A_Wall_1", "10"),
    ("A_Wall_2", "20"),
    ("A_Wall_3", "30"),
    ("A_Floor_1", "10"),
    ("A_Floor_2", "20"),
    ("A_Window_1", "5"),
    ("A_Window_2", "5"),
    ("A_Door_1", "2"),
    ("A_Window_Horizontal", "0"),
    ("A_Window_East", "2"),
    ("A_Window_South", "1"),
    ("A_Window_West", "4"),
    ("A_Window_North", "3"),
    ("A_Estim_Door", "2"),
    ("U_Actual_Roof_1", "1"),
    ("U_Actual_Roof_2", "1"),
    ("U_Actual_Wall_1", "1"),
    ("U_Actual_Wall_2", "1"),
    ("U_Actual_Wall_3", "1"),
    ("U_Actual_Floor_1", "1"),
    ("U_Actual_Floor_2", "1"),
    ("U_Actual_Window_1", "1"),
    ("U_Actual_Window_2", "1"),
    ("U_Actual_Door_1", "1"),
    ("b_Transmission_Roof_1", "1"),
    ("b_Transmission_Roof_2", "1"),
    ("b_Transmission_Wall_1", "1"),
    ("b_Transmission_Wall_2", "1"),
    ("b_Transmission_Wall_3", "1"),
    ("b_Transmission_Floor_1", "1"),
    ("b_Transmission_Floor_2", "1"),
    ("delta_U_ThermalBridging", "0,1"),
    ("n_air_use", "0,4"),
    ("n_air_infiltration", "0,2"),
    ("h_room", "2,5"),
    ("F_w", "0,9"),
    ("F_f", "0,3"),
    ("F_sh_vert", "0,6"),
    ("g_gl_n", "0,6"),
    ("n_Apartment", "1"),
    ("q_h_nd", "42,5"),
];

/// Whether this build embedded a producer manifest; a key needs one, a TABULA derivation does not.
fn manifest_present() -> bool {
    hisim_cache::producer_manifest().is_ok()
}

/// A fresh, unique temporary directory for one test's cache or shipped data.
fn temporary_directory(label: &str) -> PathBuf {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let path = std::env::temp_dir().join(format!(
        "hisim-building-test-{}-{}-{label}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    std::fs::create_dir_all(&path).expect("a temporary directory");
    path
}

/// The whole hand-over of `/task/handover_example.json`, as a JSON value a test may change.
fn base_handover() -> Value {
    serde_json::from_str(include_str!("../tests/handover_example.json")).expect("a whole hand-over")
}

/// Parse a hand-over's JSON.
fn parse(handover: &Value) -> Handover {
    Handover::parse(&handover.to_string()).expect("a hand-over")
}

/// The realized configuration of one hand-over.
fn config_of(handover: &Value) -> BuildingConfig {
    let parsed = parse(handover);
    BuildingConfig::from_fields(&parsed.config).expect("a configuration")
}

/// The run's simulation parameters of one hand-over.
fn parameters_of(handover: &Value) -> SimulationParameters {
    let parsed = parse(handover);
    parsed.parameters().expect("simulation parameters").clone()
}

/// A hand-over of a short window that reads its cache entries from one temporary directory.
fn window_handover(directory: &Path, timesteps: i64, seconds_per_timestep: i64) -> Value {
    let mut handover = base_handover();
    handover["simulation_parameters"]["cache_directories"] = json!([directory.to_string_lossy().to_string()]);
    handover["simulation_parameters"]["timesteps"] = json!(timesteps);
    handover["simulation_parameters"]["seconds_per_timestep"] = json!(seconds_per_timestep);
    handover["seconds_per_timestep"] = json!(seconds_per_timestep);
    handover
}

/// Write the synthetic TABULA table below a temporary inputs directory and return that directory's path as text.
fn write_tabula_table(directory: &Path) -> String {
    let path = directory.join(HOUSING_RELATIVE_PATH);
    std::fs::create_dir_all(path.parent().expect("the table's directory")).expect("the table's directory");
    let header = SYNTHETIC_ROW.iter().map(|(name, _)| *name).collect::<Vec<_>>().join(";");
    let values = SYNTHETIC_ROW.iter().map(|(_, value)| *value).collect::<Vec<_>>().join(";");
    std::fs::write(path, format!("{header}\n{values}\n")).expect("the TABULA table");
    directory.to_string_lossy().into_owned()
}

/// A hand-over whose TABULA row is the synthetic one and whose conditioned floor area is `target_area`.
fn synthetic_handover(directory: &Path, target_area: f64) -> Value {
    let inputs_directory = write_tabula_table(directory);
    let mut handover = base_handover();
    handover["simulation_parameters"]["inputs_directory"] = json!(inputs_directory);
    handover["config"]["building_code"] = json!("TEST.ROW.001");
    handover["config"]["absolute_conditioned_floor_area_in_m2"] = json!(target_area);
    handover
}

/// The solar-gains key the component derives from a hand-over before looking its entry up.
fn key_of(handover: &Value) -> CacheKey {
    let parsed = parse(handover);
    let config = BuildingConfig::from_fields(&parsed.config).expect("a configuration");
    let parameters = parsed.parameters().expect("simulation parameters").clone();
    let weather_artifact_key = parsed.repository_text("weather_series_artifact_key").expect("the weather digest");
    let information = BuildingInformation::from_config(&config, &parameters).expect("the envelope");
    let (_conductances, windows) = build(&information).expect("the window geometries");
    let dto = build_solar_gains_inputs(&windows, &parameters, weather_artifact_key);
    cache_entry(&dto).expect("a solar-gains key")
}

/// Where the named entry would be in a cache directory.
fn entry_path(directory: &Path, key: &CacheKey) -> PathBuf {
    directory.join(entry_filename(&key.artifact_kind, &key.digest).expect("a filename"))
}

/// Write a validated solar-gains entry and its `.meta` companion, then return its key.
fn write_valid_entry(directory: &Path, handover: &Value, gains: &[f64]) -> CacheKey {
    let key = key_of(handover);
    let path = entry_path(directory, &key);
    let mut text = format!("{SERIES_COLUMN}\n");
    for gain in gains {
        text.push_str(&format!("{gain:?}\n"));
    }
    std::fs::write(&path, text).expect("the cache entry");
    std::fs::write(metadata_filepath(&path), key.material.as_bytes()).expect("the entry's metadata");
    key
}

/// The position of an output in a hand-over's output list.
fn output_position(handover: &Handover, name: &str) -> usize {
    handover.output_names.iter().position(|candidate| candidate == name).expect("a declared output")
}

/// One state value by its snapshot path.
fn state_value(twin: &BuildingTwin, path: &str) -> Option<StateValue> {
    twin.get_state().into_iter().find(|(name, _)| name == path).map(|(_, value)| value)
}

/// A row is found by its code; an unknown code fails with pandas' `IndexError`, not a plausible default row.
#[test]
fn a_tabula_row_is_found_by_its_code_and_an_unknown_code_is_refused() {
    let table = HousingTable::read("/workspace/hisim/inputs").expect("the shipped table");
    let handover = base_handover();
    let config = config_of(&handover);
    let parameters = parameters_of(&handover);
    assert!(table.row_for_code(&config.building_code).is_ok());
    let information = BuildingInformation::from_config(&config, &parameters).expect("the default envelope");
    assert_eq!(information.scaling_factor_according_to_conditioned_living_area, 1.0);
    assert_eq!(
        information.scaled_conditioned_floor_area_in_m2,
        config.absolute_conditioned_floor_area_in_m2.expect("the example states a floor area")
    );
    let refusal = table.row_for_code("NO.SUCH.CODE").expect_err("no row");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");
    assert!(refusal.message.contains("NO.SUCH.CODE"), "{refusal}");
}

/// Twice the conditioned floor area scales every TABULA-sourced envelope area and the thermal capacity by two.
#[test]
fn twice_the_floor_area_twice_every_scaled_area() {
    let directory = temporary_directory("scaling");
    let first_handover = synthetic_handover(&directory, 100.0);
    let first = BuildingInformation::from_config(&config_of(&first_handover), &parameters_of(&first_handover))
        .expect("a house of 100 m2");
    let second_handover = synthetic_handover(&directory, 200.0);
    let second = BuildingInformation::from_config(&config_of(&second_handover), &parameters_of(&second_handover))
        .expect("a house of 200 m2");
    assert_eq!(second.scaled_conditioned_floor_area_in_m2, 2.0 * first.scaled_conditioned_floor_area_in_m2);
    for (name, small, large) in [
        ("floor", first.floor_area_in_m2, second.floor_area_in_m2),
        ("facade", first.facade_area_in_m2, second.facade_area_in_m2),
        ("roof", first.roof_area_in_m2, second.roof_area_in_m2),
        ("window", first.window_area_in_m2, second.window_area_in_m2),
        ("door", first.door_area_in_m2, second.door_area_in_m2),
        ("total", first.building_total_area_in_m2, second.building_total_area_in_m2),
    ] {
        assert_eq!(large, 2.0 * small, "{name} area");
    }
    for (index, (small, large)) in
        first.scaled_window_areas_in_m2.iter().zip(second.scaled_window_areas_in_m2.iter()).enumerate()
    {
        assert_eq!(*large, 2.0 * *small, "window {index}");
    }
    assert_eq!(
        second.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin,
        2.0 * first.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
    );
}

/// An element's conductance is its U-value times its area times its adjustment factor, in that operand order.
#[test]
fn every_conductance_is_a_u_value_times_an_area_times_its_factor() {
    let directory = temporary_directory("conductances");
    let handover = synthetic_handover(&directory, 100.0);
    let information = BuildingInformation::from_config(&config_of(&handover), &parameters_of(&handover))
        .expect("the synthetic envelope");
    for (element, u_value, area, conductance) in [
        (
            "floor",
            information.floor_u_value_in_watt_per_m2_per_kelvin,
            information.floor_area_in_m2,
            information.heat_conductance_floor_in_watt_per_kelvin,
        ),
        (
            "wall",
            information.facade_u_value_in_watt_per_m2_per_kelvin,
            information.facade_area_in_m2,
            information.heat_conductance_facade_in_watt_per_kelvin,
        ),
        (
            "roof",
            information.roof_u_value_in_watt_per_m2_per_kelvin,
            information.roof_area_in_m2,
            information.heat_conductance_roof_in_watt_per_kelvin,
        ),
        (
            "window",
            information.window_u_value_in_watt_per_m2_per_kelvin,
            information.window_area_in_m2,
            information.heat_conductance_window_in_watt_per_kelvin,
        ),
        (
            "door",
            information.door_u_value_in_watt_per_m2_per_kelvin,
            information.door_area_in_m2,
            information.heat_conductance_door_in_watt_per_kelvin,
        ),
    ] {
        let factor = information.element_values.get(element).expect("the element's values").adjustment_factor;
        assert_eq!(conductance, u_value * area * factor, "{element} conductance");
    }
    let conductances = get_conductances(&information).expect("the derived conductances");
    assert_eq!(
        conductances.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin,
        information.heat_conductance_window_in_watt_per_kelvin + information.heat_conductance_door_in_watt_per_kelvin
    );
    assert_eq!(
        conductances.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
        information.effective_mass_area_in_m2
            * information.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
    );
    let opaque = conductances.transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin;
    let internal = conductances.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin;
    assert_eq!(
        conductances.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
        1.0 / (1.0 / opaque - 1.0 / internal)
    );
    assert_eq!(
        conductances.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin,
        information.total_internal_surface_area_in_m2
            * information.heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
    );
    assert_eq!(
        conductances.share_of_gains_lost_through_windows,
        share_of_gains_lost_through_windows(
            &information,
            conductances.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
        )
    );
}

/// The five windows follow TABULA's direction order: south 180°, east 90°, a horizontal roof light without azimuth.
#[test]
fn windows_have_their_direction_and_no_azimuth_when_horizontal() {
    let directory = temporary_directory("windows");
    let handover = synthetic_handover(&directory, 100.0);
    let information = BuildingInformation::from_config(&config_of(&handover), &parameters_of(&handover))
        .expect("the synthetic envelope");
    let (windows, total_area) = get_windows(&information).expect("five windows");
    assert_eq!(information.windows_directions, WINDOWS_DIRECTIONS);
    assert_eq!(windows.len(), WINDOWS_DIRECTIONS.len());
    assert_eq!(windows[0].azimuth_angle_in_degrees, Some(180.0));
    assert_eq!(windows[1].azimuth_angle_in_degrees, Some(90.0));
    assert_eq!(windows[2].azimuth_angle_in_degrees, Some(0.0));
    assert_eq!(windows[3].azimuth_angle_in_degrees, Some(270.0));
    assert_eq!(windows[4].azimuth_angle_in_degrees, None);
    assert_eq!(windows[4].tilt_angle_in_degrees, 0.0);
    for (index, window) in windows.iter().enumerate() {
        assert_eq!(window.area_in_m2, information.scaled_window_areas_in_m2[index]);
        assert_eq!(window.tilt_angle_in_degrees, if index == 4 { 0.0 } else { 90.0 });
        assert_eq!(
            window.frame_area_fraction_reduction_factor,
            information.reduction_factor_for_frame_area_fraction_of_window
        );
    }
    let mut expected_total = 0.0;
    for window in &windows {
        expected_total += window.area_in_m2;
    }
    assert_eq!(total_area, expected_total);
}

/// The DTO's key material is the six fields Python renders; the six weather series are payload and stay out.
#[test]
fn the_dto_holds_only_its_key_material_in_python_field_order() {
    let make_window = |azimuth: Option<f64>, area: f64| WindowGeometry {
        tilt_angle_in_degrees: 90.0,
        azimuth_angle_in_degrees: azimuth,
        area_in_m2: area,
        frame_area_fraction_reduction_factor: 0.3,
        glass_solar_transmittance: 0.6,
        nonperpendicular_reduction_factor: 0.9,
        external_shading_vertical_reduction_factor: 0.6,
    };
    let dto = SolarGainsInputs {
        weather_artifact_key: "0".repeat(64),
        year: 2021,
        seconds_per_timestep: 900,
        timesteps: 96,
        window_start: "2021-01-01T00:00:00".to_string(),
        windows: vec![make_window(Some(180.0), 1.0), make_window(None, 2.0)],
    };
    assert_eq!(
        KEY_MATERIAL_FIELDS,
        ["weather_artifact_key", "year", "seconds_per_timestep", "timesteps", "window_start", "windows"]
    );
    assert_eq!(
        PAYLOAD_FIELDS,
        [
            "azimuth_in_degrees",
            "direct_normal_irradiance_in_watt_per_square_meter",
            "diffuse_horizontal_irradiance_in_watt_per_square_meter",
            "global_horizontal_irradiance_in_watt_per_square_meter",
            "direct_normal_irradiance_extra_in_watt_per_square_meter",
            "apparent_zenith_in_degrees",
        ]
    );
    let text = dto.key_json().expect("the DTO's JSON");
    let value: Value = serde_json::from_str(&text).expect("an object");
    let object = value.as_object().expect("an object");
    let mut keys: Vec<&str> = object.keys().map(String::as_str).collect();
    keys.sort_unstable();
    let mut expected = KEY_MATERIAL_FIELDS.to_vec();
    expected.sort_unstable();
    assert_eq!(keys, expected);
    for payload in PAYLOAD_FIELDS {
        assert!(!text.contains(payload), "{payload} is payload, not key material");
    }
    assert_eq!(value["year"], json!(2021));
    assert_eq!(value["windows"].as_array().expect("an array of windows").len(), 2);
    assert_eq!(value["windows"][0]["azimuth_angle_in_degrees"], json!(180.0));
    assert!(value["windows"][1]["azimuth_angle_in_degrees"].is_null());
    if manifest_present() {
        let canonical = hisim_cache::canonical_json(&text).expect("canonical JSON");
        assert!(canonical.starts_with("{\"seconds_per_timestep\":900,\"timesteps\":96,"), "{canonical}");
        assert!(canonical.contains("\"tilt_angle_in_degrees\":90.0"), "{canonical}");
        assert!(canonical.contains("\"year\":2021"), "{canonical}");
        assert!(!canonical.contains("azimuth_in_degrees"), "{canonical}");
    }
}

/// A non-finite window number has no canonical JSON form and fails with Python's `CacheKeyError`.
#[test]
fn a_non_finite_window_number_is_refused_with_cache_key_error() {
    let window = WindowGeometry {
        tilt_angle_in_degrees: 90.0,
        azimuth_angle_in_degrees: Some(180.0),
        area_in_m2: f64::NAN,
        frame_area_fraction_reduction_factor: 0.3,
        glass_solar_transmittance: 0.6,
        nonperpendicular_reduction_factor: 0.9,
        external_shading_vertical_reduction_factor: 0.6,
    };
    let refusal = window.key_json().expect_err("a NaN has no canonical JSON");
    assert_eq!(refusal.class_name, "CacheKeyError", "{refusal}");
    assert!(refusal.message.contains("area_in_m2"), "{refusal}");
}

/// The device-heat channel sorts by weight, then source component and output, and filters by its tag.
#[test]
fn the_device_heat_channel_sorts_by_weight_then_source() {
    let mut handover = base_handover();
    handover["dynamic_inputs"] = json!([
        {"field_name": "HeatToHeatedZoneInWattFromBattery", "load_type": LoadTypes::Any.name(),
         "unit": Units::Watt.name(),
         "source_object_name": "Z", "source_field_name": "Output", "weight": 2,
         "tags": [DEVICE_HEAT_TAG.qualified_name()]},
        {"field_name": "HeatToHeatedZoneInWattFromDHWStorage", "load_type": LoadTypes::Any.name(),
         "unit": Units::Watt.name(),
         "source_object_name": "A", "source_field_name": "Output", "weight": 1,
         "tags": [DEVICE_HEAT_TAG.qualified_name()]},
        {"field_name": "HeatToHeatedZoneInWattFromPVSystem", "load_type": LoadTypes::Any.name(),
         "unit": Units::Watt.name(),
         "source_object_name": "B", "source_field_name": "Output", "weight": 1,
         "tags": [InandOutputType::ElectricityTarget.qualified_name()]}
    ]);
    let parsed = parse(&handover);
    let ports = parsed.dynamic_ports().expect("ports as wired");
    let inputs = get_channel_inputs(&ports, DEVICE_HEAT_CHANNEL).expect("the channel");
    let names: Vec<&str> = inputs.iter().map(|input| input.field_name.as_str()).collect();
    assert_eq!(names, ["HeatToHeatedZoneInWattFromDHWStorage", "HeatToHeatedZoneInWattFromBattery"]);
    let refusal = get_channel("no_such_channel").expect_err("an undeclared channel");
    assert_eq!(refusal.class_name, "ChannelDeclarationError", "{refusal}");
}

/// An entry's digest comes after the last underscore, and its `.meta` companion's CRLF line endings read as LF.
#[test]
fn an_entry_is_validated_by_its_metadata_after_universal_newlines() {
    let directory = temporary_directory("metadata");
    let material = "building_solar_gains:code:libs:{}\nsecond line\n";
    let digest = hisim_cache::local::hash_of(material);
    let path = directory.join(entry_filename(ARTIFACT_KIND, &digest).expect("a filename"));
    std::fs::write(&path, "data").expect("the entry");
    std::fs::write(metadata_filepath(&path), material.replace('\n', "\r\n")).expect("the CRLF metadata");
    assert_eq!(hash_in_filename(&path), digest);
    assert!(describes(&path));
    std::fs::write(metadata_filepath(&path), "another key").expect("poisoned metadata");
    assert!(!describes(&path));
}

/// A missing entry is refused with Python's `ValueError`, naming the kind, the digest and every directory looked in.
#[test]
fn a_missing_entry_is_refused_naming_its_kind_digest_and_directories() {
    if !manifest_present() {
        return;
    }
    let first = temporary_directory("missing_first");
    let second = temporary_directory("missing_second");
    let mut handover = window_handover(&first, 2, 900);
    handover["simulation_parameters"]["cache_directories"] =
        json!([first.to_string_lossy().to_string(), second.to_string_lossy().to_string()]);
    let key = key_of(&handover);
    let refusal = BuildingTwin::from_handover(&parse(&handover)).expect_err("a missing entry");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(ARTIFACT_KIND), "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(refusal.message.contains(&first.to_string_lossy().to_string()), "{refusal}");
    assert!(refusal.message.contains(&second.to_string_lossy().to_string()), "{refusal}");
    assert_eq!(std::fs::read_dir(&first).expect("a directory").count(), 0);
    assert_eq!(std::fs::read_dir(&second).expect("a directory").count(), 0);
}

/// An entry without its `.meta` companion is not shown to belong to its key; the component refuses and deletes nothing.
#[test]
fn an_entry_without_its_metadata_is_refused_with_value_error() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("without_meta");
    let handover = window_handover(&directory, 2, 900);
    let key = key_of(&handover);
    let path = entry_path(&directory, &key);
    std::fs::write(&path, format!("{SERIES_COLUMN}\n1.0\n2.0\n")).expect("an entry");
    let refusal = BuildingTwin::from_handover(&parse(&handover)).expect_err("no metadata");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(path.is_file(), "the component deleted the entry");
    assert!(!metadata_filepath(&path).is_file(), "a metadata file appeared");
}

/// An entry whose `.meta` hashes to another name is poisoned; the component refuses and leaves both files in place.
#[test]
fn an_entry_whose_metadata_hashes_to_another_name_is_refused_with_value_error() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("other_meta");
    let handover = window_handover(&directory, 2, 900);
    let key = key_of(&handover);
    let path = entry_path(&directory, &key);
    std::fs::write(&path, format!("{SERIES_COLUMN}\n1.0\n2.0\n")).expect("an entry");
    let companion = metadata_filepath(&path);
    std::fs::write(&companion, "building_solar_gains:another:key:{}").expect("poisoned metadata");
    let refusal = BuildingTwin::from_handover(&parse(&handover)).expect_err("poisoned metadata");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(&key.digest), "{refusal}");
    assert!(path.is_file(), "the component deleted the entry");
    assert!(companion.is_file(), "the component deleted the metadata");
}

/// A validated entry builds the whole component: every output is set, the solar gain is the file's first row and the
/// two paths outside the state pair keep Python's bool and int kinds.
#[test]
fn a_validated_entry_feeds_the_step_and_the_state_keeps_its_kinds() {
    if !manifest_present() {
        return;
    }
    let directory = temporary_directory("validated");
    let handover = window_handover(&directory, 2, 900);
    write_valid_entry(&directory, &handover, &[1.0, 2.0]);
    let parsed = parse(&handover);
    let mut twin = BuildingTwin::from_handover(&parsed).expect("a whole building");
    assert_eq!(state_value(&twin, "internal_heat_gain_inputs_checked"), Some(StateValue::Bool(false)));
    assert_eq!(state_value(&twin, "window_open"), Some(StateValue::Int(0)));
    let inputs = vec![0.0; parsed.input_names.len()];
    let mut outputs = Outputs::new(parsed.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect("a step");
    assert!(outputs.values().iter().all(Option::is_some));
    assert_eq!(outputs.values()[output_position(&parsed, "SolarGainThroughWindows")], Some(1.0));
    assert_eq!(state_value(&twin, "internal_heat_gain_inputs_checked"), Some(StateValue::Bool(true)));
    assert_eq!(state_value(&twin, "window_open"), Some(StateValue::Int(0)));
    assert_eq!(twin.get_state().len(), 2 * BuildingState::FIELDS.len() + 2);
    assert_eq!(
        twin.set_state("window_open", &StateValue::Float(0.5)).expect_err("not an int").class_name,
        "ValueError"
    );
    twin.set_state("state.indoor_air_temperature_in_celsius", &StateValue::Float(19.5)).expect("a float");
    twin.save_state();
    twin.set_state("state.indoor_air_temperature_in_celsius", &StateValue::Float(30.0)).expect("a float");
    twin.restore_state();
    assert_eq!(state_value(&twin, "state.indoor_air_temperature_in_celsius"), Some(StateValue::Float(19.5)));
}

/// Declare a building from the realized configuration and parameters of one hand-over, without any prepared data.
fn declaration_of(handover: &Value) -> Result<Declaration, Refusal> {
    let parsed = parse(handover);
    let parameters = parsed.parameters().expect("simulation parameters");
    BuildingTwin::declare(&parsed.config, parameters)
}

/// The outputs a source class's Python constants name, as far as the building's default connections read them.
fn source_output_names(class_name: &str) -> &'static [&'static str] {
    match class_name {
        WEATHER_CLASS => &[
            ports::ALTITUDE,
            ports::AZIMUTH,
            ports::APPARENT_ZENITH,
            ports::DIRECT_NORMAL_IRRADIANCE,
            ports::DIRECT_NORMAL_IRRADIANCE_EXTRA,
            ports::DIFFUSE_HORIZONTAL_IRRADIANCE,
            ports::GLOBAL_HORIZONTAL_IRRADIANCE,
            ports::TEMPERATURE_OUTSIDE,
        ],
        UTSP_CLASS => &[ports::HEATING_BY_RESIDENTS, ports::HEATING_BY_DEVICES],
        HEAT_DISTRIBUTION_CLASS => {
            &[ports::THERMAL_POWER_DELIVERED, HEAT_DELIVERED_IN_WATT, HEAT_DRAWN_FOR_COOLING_IN_WATT]
        }
        ELECTRIC_HEATING_CLASS => &[THERMAL_OUTPUT_SH_POWER],
        EMS_CLASS => &[ports::BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN],
        _ => &[],
    }
}

/// A participant's declared output, through the shared constructor.
type SourceOutput = DeclaredOutput;

/// One output of another component, with the port its quantity declares.
fn source_output(field_name: &str, energy_port: Option<EnergyPortSpec>) -> SourceOutput {
    let output = DeclaredOutput::new(field_name, LoadTypes::Heating, Units::Watt);
    match energy_port {
        Some(port) => output.with_energy_port(port.declaration()),
        None => output,
    }
}

/// A participant's declaration, with nothing a building's feed rule reads besides its outputs and class name.
fn source_declaration(class_name: &str, outputs: Vec<DeclaredOutput>) -> Declaration {
    Declaration {
        class_name: class_name.to_string(),
        full_class_name: format!("hisim.components.{class_name}"),
        kind: "PhysicsComponent".to_string(),
        inputs: Vec::new(),
        outputs,
        default_connections: BTreeMap::new(),
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::ByClass,
        aggregator: false,
        channels: Vec::new(),
        published_signals: Vec::new(),
        carrier_check: None,
    }
}

/// A configuration's flags and envelope pick no named ports: two buildings of different flags declare the same, and
/// the declaration needs neither the solar-gain cache nor a wired dynamic input.
#[test]
fn no_configuration_flag_changes_a_named_port() {
    let handover = base_handover();
    let declaration = declaration_of(&handover).expect("a declaration without prepared data");
    let mut changed = handover.clone();
    let windows = handover["config"]["enable_opening_windows"].as_bool().expect("a flag");
    changed["config"]["enable_opening_windows"] = json!(!windows);
    changed["config"]["technical_room_location"] = json!(InstallationLocation::HeatedZone.value());
    changed["config"]["building_heat_capacity_class"] = json!("heavy");
    assert_eq!(declaration_of(&changed).expect("another declaration"), declaration);
}

/// The sun's gain, the four losses of the heated zone and its stored heat carry the ports their quantities are; every
/// other output declares none, and no postprocessing flag names a `ComponentType`.
#[test]
fn every_output_carries_the_port_its_quantity_is() {
    let declaration = declaration_of(&base_handover()).expect("a declaration");
    let mut solar = 0;
    let mut losses = 0;
    let mut stored = 0;
    for output in &declaration.outputs {
        let expected = match output.field_name.as_str() {
            ports::SOLAR_GAIN_THROUGH_WINDOWS => {
                solar += 1;
                Some(SOLAR_GAIN_PORT.declaration())
            }
            ports::VENTILATION_LOSS_IN_WATT
            | ports::TRANSMISSION_LOSS_WINDOWS_AND_DOORS_IN_WATT
            | ports::TRANSMISSION_LOSS_OPAQUE_IN_WATT
            | ports::GAINS_LOST_THROUGH_WINDOWS_IN_WATT => {
                losses += 1;
                Some(ROOM_HEAT_LOSS_PORT.declaration())
            }
            ports::THERMAL_MASS_STORED_ENERGY_INCREASE_IN_WATT_HOUR => {
                stored += 1;
                Some(STORED_ROOM_HEAT_PORT.declaration())
            }
            _ => None,
        };
        assert_eq!(output.energy_port, expected, "the port of {}", output.field_name);
        assert!(output.component_types().is_empty(), "a component type on {}", output.field_name);
    }
    assert_eq!((solar, losses, stored), (1, 4, 1), "every energy-port output was checked");
}

/// Every default connection names an output the source class declares and an input the building declares.
#[test]
fn every_default_connection_names_a_declared_output_and_input() {
    let declaration = declaration_of(&base_handover()).expect("a declaration");
    let input_names: Vec<&str> = declaration.inputs.iter().map(|input| input.field_name.as_str()).collect();
    assert_eq!(declaration.default_connections.len(), 5, "one list per get_default_connections_from_*");
    for (class_name, connections) in &declaration.default_connections {
        let source_outputs = source_output_names(class_name);
        assert!(!source_outputs.is_empty(), "an unexpected source class {class_name}");
        for connection in connections {
            assert!(
                source_outputs.contains(&connection.source_output.as_str()),
                "{class_name} declares no output {}",
                connection.source_output
            );
            assert!(
                input_names.contains(&connection.target_input.as_str()),
                "the building declares no input {}",
                connection.target_input
            );
        }
    }
}

/// The building's rule reads another component's room-heat port once, skips an output a static connection already
/// reads, carries the channel's port and tag, and never reads itself or a feed registered by class.
#[test]
fn the_feed_rule_reads_room_heat_of_other_components_only_once() {
    let declaration = declaration_of(&base_handover()).expect("a declaration");
    assert!(matches!(declaration.feed_rule, FeedRule::HeatReleasedIntoTheHeatedZone { .. }));
    assert!(declaration.default_feeds.is_empty(), "the building registers no feed by class");
    let source = source_declaration(
        UTSP_CLASS,
        vec![
            source_output(ports::HEATING_BY_RESIDENTS, Some(HEAT_RELEASED_INTO_THE_HEATED_ZONE)),
            source_output("HeatToHeatedZoneInWatt", Some(HEAT_RELEASED_INTO_THE_HEATED_ZONE)),
            source_output("AnOrdinaryOutput", None),
        ],
    );
    let feeds = declaration.feeds_from(&source, false);
    assert_eq!(feeds.len(), 1, "the residents' heat is read by a static connection already");
    assert_eq!(feeds[0].source_output, "HeatToHeatedZoneInWatt");
    assert_eq!(feeds[0].tags, vec![DEVICE_HEAT_TAG.qualified_name().to_string()]);
    assert_eq!(feeds[0].weight, MONITORED_ONLY_WEIGHT);
    assert_eq!(feeds[0].energy_port, Some(CHANNEL_ENERGY_PORT.declaration()));
    assert!(declaration.feeds_from(&source, true).is_empty(), "the building never reads itself");
    assert_eq!(declaration.channels.len(), 1);
    let channel = &declaration.channels[0];
    assert_eq!(channel.key, DEVICE_HEAT_CHANNEL);
    assert_eq!(channel.tags, vec![DEVICE_HEAT_TAG.qualified_name().to_string()]);
    assert_eq!(channel.load_type, LoadTypes::Any.name());
    assert_eq!(channel.unit, Units::Watt.name());
    assert_eq!(channel.unit_value, Units::Watt.value());
    assert_eq!(channel.dispatch, DispatchRule::Forbidden.name());
    assert!(channel.dispatch_tags.is_empty());
    assert!(declaration.published_signals.is_empty());
    assert!(declaration.carrier_check.is_none());
}

/// A technical room outdoors and a location that names no enum member are refused as `BuildingConfig` refuses them;
/// the latter is the shared enum reader's `ValueError`, not a spelling check of its own.
#[test]
fn a_refused_technical_room_location_is_refused_with_value_error() {
    let mut outdoors = base_handover();
    outdoors["config"]["technical_room_location"] = json!(InstallationLocation::Outdoors.value());
    outdoors["config"]["component_id"]["name"] = json!("it's BUI1");
    let refusal = declaration_of(&outdoors).expect_err("an outdoors technical room");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    // The name is quoted as Python's `!r` quotes it: double quotes around a name that holds a single one.
    let expected_start =
        format!("The building \"it's BUI1\" has technical_room_location '{}'", InstallationLocation::Outdoors.value());
    assert!(refusal.message.starts_with(&expected_start), "{refusal}");

    let mut unknown = base_handover();
    unknown["config"]["technical_room_location"] = json!("cellar");
    let refusal = declaration_of(&unknown).expect_err("an unknown location");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(<InstallationLocation as WireEnum>::PYTHON_NAME), "{refusal}");
}

/// An envelope Python cannot derive refuses with its exception class, before the declaration states any port.
#[test]
fn an_envelope_python_cannot_derive_is_refused_with_its_exception_class() {
    let mut unknown_code = base_handover();
    unknown_code["config"]["building_code"] = json!("NO.SUCH.CODE");
    let refusal = declaration_of(&unknown_code).expect_err("an unknown TABULA code");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");

    let mut two_targets = base_handover();
    two_targets["config"]["total_base_area_in_m2"] = json!(100.0);
    let refusal = declaration_of(&two_targets).expect_err("two area targets");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("Only one variable"), "{refusal}");
}

/// A missing configuration field is refused by `Fields`, naming the field rather than defaulting it.
#[test]
fn a_missing_configuration_field_is_refused_by_fields() {
    let mut handover = base_handover();
    handover["config"].as_object_mut().expect("a configuration object").remove("building_code");
    let refusal = declaration_of(&handover).expect_err("a missing building code");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("building_code"), "{refusal}");
}
