//! `hisim/utils.py`: `HISIMPATH["occupancy"]`, `get_input_directory` and `get_cache_entry`.
//!
//! The shipped profiles lie below the run's inputs directory, which `simulation_parameters` carries as
//! `hisim.utils.get_input_directory()`. The three semicolon-separated sum profiles and two activity
//! JSONs of CHR01 are the ones `UtspLpgConnector.get_profiles_from_predefined_profile` reads. A cache
//! entry is looked up in the one directory the configuration names, or in the run's directories in order.

use std::path::Path;

use hisim_cache::LpgResultFiles;
use hisim_component::{Refusal, SimulationParameters};

use crate::client::{self, CacheEntry};

/// `HISIMPATH["occupancy"]`'s CHR01 key, the shipped profile every predefined run of HiSim reads.
pub const CHR01_PROFILE: &str = "CHR01 Couple both at Work";
/// `HISIMPATH["occupancy"]`'s other key, which has no device-heat-gain profile.
pub const AVG_PROFILE: &str = "AVG";
/// `HISIMPATH["inputs"]`'s subdirectory of the shipped load profiles.
const LOADPROFILES_DIRECTORY: &str = "loadprofiles";
/// The shipped CHR01 profile's directory below `loadprofiles`.
const CHR01_DIRECTORY: &str = "predefined_lpg_household_chr01";
/// The shipped WHY reference profile's directory below `loadprofiles`.
const WHY_DIRECTORY: &str = "WHY_reference_data";
/// `data_processed` of the shipped CHR01 profile.
const PROCESSED_DIRECTORY: &str = "data_processed";
/// The high-activity file of every shipped profile.
const HIGH_ACTIVITY_FILE: &str = "BodilyActivityLevel.High.HH1.json";
/// The low-activity file of every shipped profile.
const LOW_ACTIVITY_FILE: &str = "BodilyActivityLevel.Low.HH1.json";
/// The electricity file with the washing machine and dishwasher.
const ELECTRICITY_FILE: &str = "SumProfiles.HH1.Electricity.csv";
/// The electricity file without the washing machine and dishwasher.
const ELECTRICITY_NO_FLEX_FILE: &str = "SumProfiles.NoFlex.HH1.Electricity.csv";
/// The warm-water sum profile.
const WARM_WATER_FILE: &str = "SumProfiles.HH1.Warm Water.csv";
/// The devices' heat-gain sum profile.
const INNER_DEVICE_HEAT_GAINS_FILE: &str = "SumProfiles.HH1.Inner Device Heat Gains.csv";

/// `os.path.join`: one file below a directory, as a UTF-8 path string.
#[must_use]
pub fn joined(directory: &str, filename: &str) -> String {
    Path::new(directory).join(filename).to_string_lossy().into_owned()
}

/// One of `HISIMPATH["occupancy"]`'s files, resolved below the run's inputs directory.
fn file(directory: &Path, filename: &str) -> String {
    directory.join(filename).to_string_lossy().into_owned()
}

/// The `KeyError` Python's dictionary lookup of a missing profile key raises.
fn missing_profile_key(key: &str) -> Refusal {
    Refusal::new("KeyError", format!("HISIMPATH['occupancy'] has no key {key:?}."))
}

/// `utils.HISIMPATH["occupancy"][name]` below the run's `inputs_directory`.
///
/// The electricity file follows `profile_with_washing_machine_and_dishwasher`. The AVG reference data
/// has neither that appliance-free file nor a device-heat-gain file, so Python's dictionary lookups
/// raise `KeyError` for those two keys; the refusal keeps that order.
///
/// # Errors
/// A `KeyError` naming a profile or one of its missing file keys.
pub fn occupancy_files(
    inputs_directory: &str,
    name: &str,
    with_washing_machine_and_dishwasher: bool,
) -> Result<LpgResultFiles, Refusal> {
    let loadprofiles = Path::new(inputs_directory).join(LOADPROFILES_DIRECTORY);
    match name {
        CHR01_PROFILE => {
            let directory = loadprofiles.join(CHR01_DIRECTORY).join(PROCESSED_DIRECTORY);
            let electricity =
                if with_washing_machine_and_dishwasher { ELECTRICITY_FILE } else { ELECTRICITY_NO_FLEX_FILE };
            Ok(LpgResultFiles {
                electricity: file(&directory, electricity),
                warm_water: file(&directory, WARM_WATER_FILE),
                inner_device_heat_gains: file(&directory, INNER_DEVICE_HEAT_GAINS_FILE),
                high_activity: file(&directory, HIGH_ACTIVITY_FILE),
                low_activity: file(&directory, LOW_ACTIVITY_FILE),
            })
        }
        AVG_PROFILE => {
            if !with_washing_machine_and_dishwasher {
                return Err(missing_profile_key("electricity_consumption_without_washing_machine_and_dishwasher"));
            }
            let directory = loadprofiles.join(WHY_DIRECTORY);
            Err(Refusal::new(
                "KeyError",
                format!("HISIMPATH['occupancy'] has no key 'heating_by_devices' in {}.", directory.display()),
            ))
        }
        _ => Err(missing_profile_key(name)),
    }
}

/// `utils.get_cache_entry`: the directory the configuration names wins over the run's ordered list.
#[must_use]
pub fn cache_directories(parameters: &SimulationParameters, cache_dir_path: Option<&str>) -> Vec<String> {
    match cache_dir_path {
        Some(directory) => vec![directory.to_string()],
        None => parameters.cache_directories.clone(),
    }
}

/// `utils.get_cache_entry`: look one key's entry up in those directories, without creating or deleting one.
///
/// # Errors
/// A `ValueError` for a component key with a path separator; a `UnicodeDecodeError` for metadata that
/// is not UTF-8.
pub fn get_cache_entry(
    component_key: &str,
    key_material: &str,
    digest: &str,
    parameters: &SimulationParameters,
    cache_dir_path: Option<&str>,
) -> Result<CacheEntry, Refusal> {
    let directories = cache_directories(parameters, cache_dir_path);
    client::lookup_across(component_key, key_material, digest, &directories)
}
