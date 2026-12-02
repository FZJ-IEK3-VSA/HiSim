//! `hisim/components/loadprofilegenerator_utsp_connector.py`: `UtspLpgConnector`'s construction and step.
//!
//! Built from the configuration, the run's parameters and the ports alone, `build` reads the household's
//! minute profiles itself. A shipped predefined profile comes from the five files below the run's inputs
//! directory, or from the external directory the configuration names; a generator profile comes from the
//! one cache entry of each request, named by the configuration's legacy key. Every profile is cut to the
//! run by `series_of_the_run`, and the households of all requests are summed with Python 3.11's `sum`.
//! Where Python would run the LoadProfileGenerator or discard an unvalidated entry, the component
//! refuses: the generator and its UTSP client stay Python's until bead 4fhq.65.
//!
//! `i_simulate` is unchanged from the accepted twin of the step: it indexes the five series by timestep,
//! publishes the energy over the step and the appliance electricity not released indoors, and runs the
//! warm-water branch when `WarmWaterMassInput` is wired. Every arithmetic expression keeps Python's
//! order of operations, including the multiply-then-divide of the energy and the division of that branch.
//! `i_save_state` and `i_restore_state` are empty, and `force_convergence` is not read.
//!
//! The class's post-processing half is here too: its three residents' KPI entries, its electricity opex and its
//! free-of-cost capex, as `hisim_postprocessing::ComponentKpis` (bead 4fhq.37).

use std::collections::BTreeMap;
use std::path::Path;

use hisim_cache::{LpgResultFiles, MinuteProfile, OccupancySeries, Run};
use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::numbers::{py_float_repr, py_round, py_sum};
use hisim_component::{
    Component, Declaration, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step,
};
use hisim_config::laws::py_repr;
use hisim_config::{FactValues, RunPaths, SizingContext};
use hisim_configuration::EmissionFactorsAndCostsForFuelsConfig;
use hisim_postprocessing::{
    CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass, KpiTagEnumClass, KpiValue,
    OpexCostDataClass,
};
use serde::Deserialize;
use serde_json::{Map, Value};

use crate::base;
use crate::client::CacheEntry;
use crate::configuration::WarmWaterConfig;
use crate::ports::{UtspConnectorInputs, UtspConnectorOutputs, ELECTRICAL_POWER_CONSUMPTION, WATER_CONSUMPTION};
use crate::utils;

hisim_component::python_enum! {
    /// `LpgDataAcquisitionMode` of this Python module: where the occupancy's profile comes from.
    ///
    /// The energy-system codec accepts a member's name as well as its value (`hisim/config/presets.py`), while a
    /// configuration `dataclasses_json` serialized carries the value; both spellings reach a realized configuration,
    /// so the reader accepts both.
    pub enum LpgDataAcquisitionMode = "LpgDataAcquisitionMode" {
        UsePredefinedProfile = (
            "USE_PREDEFINED_PROFILE", "use_predefined_profile", ["USE_PREDEFINED_PROFILE", "use_predefined_profile"]
        ),
        UseUtsp = ("USE_UTSP", "use_utsp", ["USE_UTSP", "use_utsp"]),
        UseLocalLpg = ("USE_LOCAL_LPG", "use_local_lpg", ["USE_LOCAL_LPG", "use_local_lpg"]),
    }
}

/// `utsp_connector_extra`'s key of the series of how many residents are at home, one per timestep.
pub const NUMBER_OF_RESIDENTS_KEY: &str = "number_of_residents";
/// `utsp_connector_extra`'s key of the series of the residents' body heat, in W, one per timestep.
pub const HEATING_BY_RESIDENTS_KEY: &str = "heating_by_residents";
/// `utsp_connector_extra`'s key of the series of the appliances' heat gains, in W, one per timestep.
pub const HEATING_BY_DEVICES_KEY: &str = "heating_by_devices";
/// `utsp_connector_extra`'s key of the series of the appliances' electricity, in W, one per timestep.
pub const ELECTRICITY_CONSUMPTION_KEY: &str = "electricity_consumption";
/// `utsp_connector_extra`'s key of the series of warm water drawn, in l, one per timestep.
pub const WATER_CONSUMPTION_KEY: &str = "water_consumption";

/// `LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE`'s value, `build`'s predefined-mode spelling.
pub const USE_PREDEFINED_PROFILE: &str = LpgDataAcquisitionMode::UsePredefinedProfile.value();
/// `LpgDataAcquisitionMode.USE_LOCAL_LPG`'s value, one of `build`'s two generator modes.
pub const USE_LOCAL_LPG: &str = LpgDataAcquisitionMode::UseLocalLpg.value();
/// `LpgDataAcquisitionMode.USE_UTSP`'s value, the other of `build`'s two generator modes.
pub const USE_UTSP: &str = LpgDataAcquisitionMode::UseUtsp.value();
/// `__init__`'s default when `name_of_predefined_loadprofile` is `None`, in `get_profiles_from_predefined_profile`.
pub const DEFAULT_PREDEFINED_PROFILE: &str = "CHR01 Couple both at Work";

/// `DEFAULT_WW_TEMPERATURE_INPUT` of this Python module, in °C.
pub const DEFAULT_WW_TEMPERATURE_INPUT: f64 = 40.45;
/// `DEFAULT_WW_MASS_INPUT` of this Python module, in kg/s.
pub const DEFAULT_WW_MASS_INPUT: f64 = 9.3;

/// The literal `4180` of `i_simulate`'s `specific_heat = 4180 / 3600`, in J/(kg·K).
pub const WATER_HEAT_CAPACITY_OF_DEMAND_IN_JOULE_PER_KILOGRAM_PER_KELVIN: f64 = 4180.0;
/// The divisor of `specific_heat = 4180 / 3600` and of the step's energy, in s per hour.
pub const SECONDS_PER_HOUR: f64 = 3600.0;
/// `i_simulate`'s `energy_losses = 0`, in Wh.
pub const ENERGY_LOSSES_IN_WATT_HOUR: f64 = 0.0;
/// `datetime.MINYEAR`, the first year `lpg_request_days` can ask the generator for.
const PYTHON_MIN_YEAR: i64 = 1;
/// `datetime.MAX_YEAR`, the last year whose next 1 January `lpg_request_days` can name.
const PYTHON_MAX_YEAR: i64 = 9999;

/// `hisim.config.base.ComponentID`'s fields the occupancy's key view keeps.
#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
pub struct ComponentID {
    /// The instance name, which also prefixes every cache entry's filename.
    pub name: String,
    /// The optional unit; `cache_key_view` keeps it while clearing the building and the address.
    #[serde(default)]
    pub unit: Option<String>,
}

/// `utspclient.helpers.lpgpythonbindings.StrGuid`: the one string field of a catalogue reference's guid.
#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
pub struct StrGuid {
    /// `StrVal`, the guid's text.
    #[serde(rename = "StrVal", default)]
    pub str_val: Option<String>,
}

/// `utspclient.helpers.lpgpythonbindings.JsonReference`: one household or mobility set of the catalogue.
#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
pub struct JsonReference {
    /// `Name`, the catalogue entry's name.
    #[serde(rename = "Name", default)]
    pub name: Option<String>,
    /// `Guid`, the catalogue entry's identifier.
    #[serde(rename = "Guid", default)]
    pub guid: Option<StrGuid>,
}

/// `UtspLpgConnectorConfig.household`: one reference, or one reference per apartment.
#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
#[serde(untagged)]
pub enum LpgHouseholds {
    /// One household of the LoadProfileGenerator's catalogue.
    One(JsonReference),
    /// Several apartments, requested together or one by one when the configuration has no guid.
    Many(Vec<JsonReference>),
}

/// `UtspLpgConnectorConfig` as realized for the run, decoded in the dataclass's declared field order.
#[derive(Debug, Clone, Deserialize, PartialEq)]
pub struct UtspLpgConnectorConfig {
    /// The component's structured identity.
    pub component_id: ComponentID,
    /// Where the profile comes from: the shipped files, a local generator or the UTSP.
    pub data_acquisition_mode: String,
    /// The catalogue household, or one reference per apartment.
    pub household: LpgHouseholds,
    /// `EnergyIntensityType`'s wire spelling.
    pub energy_intensity: String,
    /// The residents' commuting distances.
    pub travel_route_set: Option<JsonReference>,
    /// The vehicles available to the residents.
    pub transportation_device_set: Option<JsonReference>,
    /// The charging equipment at home.
    pub charging_station_set: Option<JsonReference>,
    /// Whether the shipped electricity file includes the washing machine and dishwasher.
    pub profile_with_washing_machine_and_dishwasher: bool,
    /// Whether every step writes a 24 h forecast into Python's simulation repository.
    pub predictive_control: bool,
    /// Where Python would write a result file; cleared from the key view.
    pub result_dir_path: String,
    /// One cache directory that wins over the run's directories; cleared from the key view.
    pub cache_dir_path: Option<String>,
    /// The name of the shipped predefined profile.
    pub name_of_predefined_loadprofile: Option<String>,
    /// An external directory of predefined result files.
    pub predefined_loadprofile_filepaths: Option<String>,
    /// The guid of one LoadProfileGenerator request.
    pub guid: String,
    /// The generator's scratch-directory index; cleared from the key view.
    pub calculation_index_for_local_lpg: Option<i64>,
    /// The cars whose profiles Python's other components read.
    pub cars: Option<Vec<String>>,
}

impl JsonReference {
    /// `JsonReference.to_json`: its two fields, in the dataclass's declared order.
    ///
    /// # Errors
    /// A `ValueError` if a string cannot be serialized.
    pub fn to_json_text(&self) -> Result<String, Refusal> {
        let name = base::to_json(&self.name)?;
        let guid = match &self.guid {
            Some(guid) => format!("{{\"StrVal\": {}}}", base::to_json(&guid.str_val)?),
            None => "null".to_string(),
        };
        Ok(format!("{{\"Name\": {name}, \"Guid\": {guid}}}"))
    }
}

impl LpgHouseholds {
    /// `to_json` of one reference, or of a list of them in their given order.
    ///
    /// # Errors
    /// A `ValueError` if a string cannot be serialized.
    pub fn to_json_text(&self) -> Result<String, Refusal> {
        match self {
            Self::One(reference) => reference.to_json_text(),
            Self::Many(references) => {
                let mut texts = Vec::with_capacity(references.len());
                for reference in references {
                    texts.push(reference.to_json_text()?);
                }
                Ok(format!("[{}]", texts.join(", ")))
            }
        }
    }
}

impl UtspLpgConnectorConfig {
    /// Decode the realized configuration from the hand-over's JSON object.
    ///
    /// The reader has already sized and validated every field; this is a decode of `to_json`'s object,
    /// not another sizing or identity check.
    ///
    /// # Errors
    /// A `ValueError` naming a field that is missing or has another JSON kind.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        let mut object = Map::new();
        for (name, value) in fields.entries() {
            object.insert(name.clone(), value.clone());
        }
        serde_json::from_value(Value::Object(object))
            .map_err(|error| Refusal::value_error(format!("The occupancy configuration cannot be read: {error}.")))
    }

    /// `ConfigBase.cache_key_view().to_json()`: the dataclass's fields in order, three of them cleared.
    ///
    /// `result_dir_path`, `cache_dir_path` and `calculation_index_for_local_lpg` only place the run;
    /// `component_id.building`, its path, assembly and display name are cleared by the base view.
    /// Every other field stays key material, in the order the dataclass declares it.
    ///
    /// # Errors
    /// A `ValueError` if a field cannot be written as JSON or the built-in producer manifest is absent.
    pub fn cache_key_view_json(&self) -> Result<String, Refusal> {
        let fields = [
            ("component_id", base::component_id_view_json(&self.component_id.name, self.component_id.unit.as_deref())?),
            ("data_acquisition_mode", base::to_json(&self.data_acquisition_mode)?),
            ("household", self.household.to_json_text()?),
            ("energy_intensity", base::to_json(&self.energy_intensity)?),
            ("travel_route_set", optional_reference_json(&self.travel_route_set)?),
            ("transportation_device_set", optional_reference_json(&self.transportation_device_set)?),
            ("charging_station_set", optional_reference_json(&self.charging_station_set)?),
            (
                "profile_with_washing_machine_and_dishwasher",
                base::to_json(&self.profile_with_washing_machine_and_dishwasher)?,
            ),
            ("predictive_control", base::to_json(&self.predictive_control)?),
            ("result_dir_path", base::to_json("")?),
            ("cache_dir_path", "null".to_string()),
            ("name_of_predefined_loadprofile", base::to_json(&self.name_of_predefined_loadprofile)?),
            ("predefined_loadprofile_filepaths", base::to_json(&self.predefined_loadprofile_filepaths)?),
            ("guid", base::to_json(&self.guid)?),
            ("calculation_index_for_local_lpg", "null".to_string()),
            ("cars", base::to_json(&self.cars)?),
        ];
        base::render_view(&fields)
    }
}

/// `to_json` of an optional catalogue reference: `null` when Python's field is `None`.
///
/// # Errors
/// A `ValueError` if a string cannot be serialized.
fn optional_reference_json(reference: &Option<JsonReference>) -> Result<String, Refusal> {
    match reference {
        Some(reference) => reference.to_json_text(),
        None => Ok("null".to_string()),
    }
}

/// `vary_guids_for_lpg_utsp_requests_if_config_household_is_a_list_and_contains_duplicated_household_types`.
///
/// A list of households without a request guid is requested one household at a time. Python counts the
/// equal references still in a copy, removes the first one after a duplicate, so the first duplicate
/// gets the count and the last one gets `"1"`. Distinct households all get `"1"`.
#[must_use]
pub fn vary_guids_for_lpg_utsp_requests_if_config_household_is_a_list_and_contains_duplicated_household_types(
    households: &[JsonReference],
) -> Vec<String> {
    let mut copied = households.to_vec();
    let mut guids = Vec::with_capacity(households.len());
    for household in households {
        let count = copied.iter().filter(|candidate| *candidate == household).count();
        if count == 1 {
            guids.push("1".to_string());
        } else if count > 1 {
            guids.push(count.to_string());
            if let Some(position) = copied.iter().position(|candidate| candidate == household) {
                copied.remove(position);
            }
        }
    }
    guids
}

/// `minute_profile_cache_entries_of_households`: one request per configuration, apart from a guid-less list.
#[must_use]
pub fn request_configs(config: &UtspLpgConnectorConfig) -> Vec<UtspLpgConnectorConfig> {
    match &config.household {
        LpgHouseholds::Many(households) if config.guid.is_empty() => {
            let guids =
                vary_guids_for_lpg_utsp_requests_if_config_household_is_a_list_and_contains_duplicated_household_types(
                    households,
                );
            households
                .iter()
                .zip(guids)
                .map(|(household, guid)| {
                    let mut request = config.clone();
                    request.household = LpgHouseholds::One(household.clone());
                    request.guid = guid;
                    request
                })
                .collect()
        }
        _ => vec![config.clone()],
    }
}

/// `lpg_request_days`: 1 January of the run's year through 1 January of the next, as the generator reads them.
///
/// # Errors
/// A `ValueError` for an ISO start date Python cannot read, or a year whose next 1 January lies outside
/// `datetime.date`'s calendar.
pub fn lpg_request_days(parameters: &SimulationParameters) -> Result<(String, String), Refusal> {
    let (year, _, _) = parameters.start_date_parts()?;
    let next_year = year.checked_add(1).ok_or_else(|| python_year_refusal(year))?;
    if year < PYTHON_MIN_YEAR || next_year > PYTHON_MAX_YEAR {
        return Err(python_year_refusal(year));
    }
    Ok((format!("{year}-01-01"), format!("{next_year}-01-01")))
}

/// Python's `ValueError` for a year outside `datetime.date`'s calendar.
fn python_year_refusal(year: i64) -> Refusal {
    Refusal::value_error(format!("The run's year {year} has no next 1 January in Python's calendar."))
}

/// `minute_profile_key_material`: the key view's JSON, what the entry holds, its version and the year.
///
/// `hisim_cache::lpg_minute_profile_key` computes the material and `CacheEntryMetadata.hash_of`'s digest.
///
/// # Errors
/// A `ValueError` for a start date Python cannot read, a key view that is not one JSON value, a missing
/// producer manifest or a year outside Python's calendar.
fn minute_profile_key_material(
    config: &UtspLpgConnectorConfig,
    parameters: &SimulationParameters,
) -> Result<(String, String), Refusal> {
    let view = config.cache_key_view_json()?;
    let (year, _, _) = parameters.start_date_parts()?;
    hisim_cache::lpg_minute_profile_key(&view, year)
}

/// `minute_profile_cache_entries_of_households`: one legacy key and one cache entry per request.
///
/// # Errors
/// A `ValueError` for a configuration or date Python cannot key, or a component name with a separator.
pub fn minute_profile_cache_entries_of_households(
    config: &UtspLpgConnectorConfig,
    parameters: &SimulationParameters,
) -> Result<Vec<CacheEntry>, Refusal> {
    let mut entries = Vec::new();
    for request in request_configs(config) {
        let (key_material, digest) = minute_profile_key_material(&request, parameters)?;
        entries.push(utils::get_cache_entry(
            &config.component_id.name,
            &key_material,
            &digest,
            parameters,
            config.cache_dir_path.as_deref(),
        )?);
    }
    Ok(entries)
}

/// The `ValueError` naming every request whose entry is missing and the directories that were read.
fn missing_entries_refusal(
    missing: &[&CacheEntry],
    config: &UtspLpgConnectorConfig,
    parameters: &SimulationParameters,
) -> Refusal {
    let digests = missing.iter().map(|entry| entry.digest.as_str()).collect::<Vec<&str>>().join(", ");
    let directories = utils::cache_directories(parameters, config.cache_dir_path.as_deref());
    let looked_in = if directories.is_empty() {
        "no cache directories".to_string()
    } else {
        format!("[{}]", directories.join(", "))
    };
    Refusal::value_error(format!(
        "The occupancy's minute-profile cache entries are missing and the LoadProfileGenerator cannot run here; \
         missing key digests: {digests}; directories looked in: {looked_in}."
    ))
}

/// `get_profiles_from_predefined_profile`: the shipped files, or an external directory's five files.
///
/// A `None` name takes Python's default CHR01 name; an external directory whose basename does not name
/// the profile gets the profile name joined to it, and Python raises a `ValueError` when that directory
/// does not exist or is empty.
///
/// # Errors
/// A `ValueError` for a missing inputs directory or a bad external directory; a `KeyError` for a shipped
/// profile name that is not in `HISIMPATH["occupancy"]` or lacks one of the five files.
fn get_profiles_from_predefined_profile(
    config: &UtspLpgConnectorConfig,
    parameters: &SimulationParameters,
) -> Result<LpgResultFiles, Refusal> {
    let name = match &config.name_of_predefined_loadprofile {
        Some(name) => name.clone(),
        None => DEFAULT_PREDEFINED_PROFILE.to_string(),
    };
    match &config.predefined_loadprofile_filepaths {
        Some(directory) => external_profile_files(directory, &name, config.profile_with_washing_machine_and_dishwasher),
        None => {
            let inputs_directory = parameters.inputs_directory.as_deref().ok_or_else(|| {
                Refusal::value_error("The simulation parameters name no inputs_directory for the shipped profile.")
            })?;
            utils::occupancy_files(inputs_directory, &name, config.profile_with_washing_machine_and_dishwasher)
        }
    }
}

/// `os.path.basename` on POSIX: the text after the last slash, empty for a trailing slash.
fn python_basename(path: &str) -> &str {
    path.rsplit_once('/').map_or(path, |(_, tail)| tail)
}

/// The five result files of an external predefined profile, with Python's name check and two refusals.
///
/// # Errors
/// A `ValueError` when the directory does not exist or holds no files; an `OSError` when it cannot be
/// listed. The component reads only: it does not create the directory or discard an invalid one.
fn external_profile_files(
    parent: &str,
    name: &str,
    with_washing_machine_and_dishwasher: bool,
) -> Result<LpgResultFiles, Refusal> {
    let clean_basename = python_basename(parent).replace('_', " ").to_lowercase();
    let clean_target = name.replace('_', " ").to_lowercase();
    let directory = if clean_basename.trim().contains(clean_target.trim()) {
        parent.to_string()
    } else {
        utils::joined(parent, name)
    };
    let path = Path::new(&directory);
    if !path.is_dir() {
        return Err(Refusal::value_error(format!("External path of loadprofle {directory} doesn´t exist!")));
    }
    let mut files = std::fs::read_dir(path).map_err(|error| {
        Refusal::new("OSError", format!("The external profile directory {directory} cannot be listed: {error}."))
    })?;
    match files.next() {
        None => {
            return Err(Refusal::value_error("Something in name or path of external predefinded loadprofile is wrong!"))
        }
        Some(entry) => {
            entry.map_err(|error| {
                Refusal::new(
                    "OSError",
                    format!("The external profile directory {directory} cannot be listed: {error}."),
                )
            })?;
        }
    }
    let electricity = if with_washing_machine_and_dishwasher {
        "SumProfiles.HH1.Electricity.csv"
    } else {
        "SumProfiles.NoFlex.HH1.Electricity.csv"
    };
    Ok(LpgResultFiles {
        electricity: utils::joined(&directory, electricity),
        warm_water: utils::joined(&directory, "SumProfiles.HH1.Warm Water.csv"),
        inner_device_heat_gains: utils::joined(&directory, "SumProfiles.HH1.Inner Device Heat Gains.csv"),
        high_activity: utils::joined(&directory, "BodilyActivityLevel.High.HH1.json"),
        low_activity: utils::joined(&directory, "BodilyActivityLevel.Low.HH1.json"),
    })
}

/// `UtspLpgConnector.read_minute_profile` of a shipped profile, as `hisim-cache` reads its five files.
///
/// The cache reader ports the two activity JSONs, the three `;`-separated CSV columns and
/// `common_start_time`; the generator's content-in-a-string branch is not needed for a shipped profile.
///
/// # Errors
/// A `ValueError`, `TypeError` or `KeyError` named by that reader for an unreadable result file.
fn read_minute_profile(result_files: &LpgResultFiles) -> Result<MinuteProfile, Refusal> {
    hisim_cache::read_minute_profile(result_files)
}

/// `UtspLpgConnector.series_of_the_run`: one household's profile cut to the run's window and timestep.
///
/// # Errors
/// A `ValueError` or `WindowOffsetError` named by `hisim-cache`'s reader for a step or window the profile
/// cannot serve.
fn series_of_the_run(
    parameters: &SimulationParameters,
    minute_profile: &MinuteProfile,
) -> Result<OccupancySeries, Refusal> {
    let run = Run::new(&parameters.start_date, &parameters.end_date, parameters.seconds_per_timestep)?;
    hisim_cache::series_of_the_run(&run, minute_profile)
}

/// `get_result_lists_by_summing_over_value_dict`: read every validated entry and sum its households.
///
/// # Errors
/// A `ValueError`, `TypeError` or `WindowOffsetError` named by `hisim-cache`'s occupancy reader.
fn get_result_lists_by_summing_over_value_dict(
    paths: &[String],
    parameters: &SimulationParameters,
) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    hisim_cache::occupancy_series(paths, &parameters.start_date, &parameters.end_date, parameters.seconds_per_timestep)
}

/// `build`'s `self.max_hot_water_demand = max(self.water_consumption)`, with Python's `>` comparison.
///
/// The step does not read this attribute, but `build` raises on a run whose water series is empty.
///
/// # Errors
/// A `ValueError` for an empty water series, as Python's `max()` raises.
fn max_hot_water_demand(series: &BTreeMap<String, Vec<f64>>) -> Result<f64, Refusal> {
    let water = series
        .get(WATER_CONSUMPTION_KEY)
        .ok_or_else(|| Refusal::value_error(format!("The occupancy has no {WATER_CONSUMPTION_KEY} series.")))?;
    let mut values = water.iter().copied();
    let Some(mut maximum) = values.next() else {
        return Err(Refusal::value_error("max() arg is an empty sequence"));
    };
    for value in values {
        if value > maximum {
            maximum = value;
        }
    }
    Ok(maximum)
}

/// `UtspLpgConnector.build`: the five series of the run, from the shipped profile or the cache entries.
///
/// The car profiles, flexibility and the forecast Python's other components read are not derived here.
/// A configuration that publishes the forecast is refused before this function runs.
///
/// # Errors
/// A `ValueError` for a missing or unvalidated cache entry, a bad external directory, a mode Python does
/// not know, a file that cannot be read or a window the profile cannot serve; a `KeyError` for a shipped
/// profile file Python's `HISIMPATH` lacks.
fn build(
    config: &UtspLpgConnectorConfig,
    parameters: &SimulationParameters,
) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    let series = match config.data_acquisition_mode.as_str() {
        USE_PREDEFINED_PROFILE => {
            let result_files = get_profiles_from_predefined_profile(config, parameters)?;
            let minute_profile = read_minute_profile(&result_files)?;
            series_of_the_run(parameters, &minute_profile)?.as_f64_map()
        }
        USE_LOCAL_LPG | USE_UTSP => {
            let entries = minute_profile_cache_entries_of_households(config, parameters)?;
            let missing: Vec<&CacheEntry> = entries.iter().filter(|entry| !entry.exists).collect();
            if !missing.is_empty() {
                return Err(missing_entries_refusal(&missing, config, parameters));
            }
            let paths: Vec<String> = entries.into_iter().map(|entry| entry.path).collect();
            get_result_lists_by_summing_over_value_dict(&paths, parameters)?
        }
        other => {
            return Err(Refusal::value_error(format!(
                "The occupancy's data_acquisition_mode {other:?} is not one Python's build reads."
            )))
        }
    };
    let _max_hot_water_demand = max_hot_water_demand(&series)?;
    Ok(series)
}

/// The two `DEFAULT_WW_*` constants of `hisim/components/loadprofilegenerator_utsp_connector.py`.
///
/// The step reads them where it has drawn warm water but the storage has published nothing yet (both
/// warm-water inputs read 0.0), which happens in the first pass of timestep 0.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WarmWaterDefaults {
    /// `DEFAULT_WW_TEMPERATURE_INPUT`: the placeholder supply temperature, in °C.
    pub default_ww_temperature_input_in_celsius: f64,
    /// `DEFAULT_WW_MASS_INPUT`: the placeholder mass flow, in kg/s.
    pub default_ww_mass_input_in_kg_per_second: f64,
}

impl WarmWaterDefaults {
    /// Python's two module constants, pinned against Python by a unit test.
    #[must_use]
    pub fn constants() -> Self {
        Self {
            default_ww_temperature_input_in_celsius: DEFAULT_WW_TEMPERATURE_INPUT,
            default_ww_mass_input_in_kg_per_second: DEFAULT_WW_MASS_INPUT,
        }
    }
}

/// What the warm-water branch of one call reads: the timestep's water draw and the two storage inputs.
#[derive(Debug, Clone, Copy)]
pub struct WarmWaterBranchRequest {
    /// `self.water_consumption[timestep]`: the warm water drawn, in l.
    pub water_consumption_in_liter: f64,
    /// `stsv.get_input_value(self.ww_mass_input_channel)`: the storage's mass flow, in kg/s.
    pub ww_mass_input_in_kg_per_second: f64,
    /// `stsv.get_input_value(self.ww_temperature_input_channel)`: the storage's supply temperature, in °C.
    pub ww_temperature_input_in_celsius: f64,
}

/// The three local values the warm-water branch leaves at the end of the step, published nowhere.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WarmWaterBranchResult {
    /// Python's `ww_temperature_output`: the water going back to the storage, in °C.
    pub ww_temperature_output_in_celsius: f64,
    /// Python's `ww_mass_input`: the mass flow the storage must send, in kg/s.
    pub ww_mass_input_in_kg_per_second: f64,
    /// Python's `energy_discharged`: the demand plus the losses, in Wh.
    pub energy_discharged_in_watt_hour: f64,
}

/// `UtspLpgConnector.i_simulate`'s warm-water branch: return its three local values, with the mass flow the
/// storage must send in kg/s, from the water drawn in l and the storage's mass flow and supply temperature.
///
/// A branch exists only where `WarmWaterMassInput` is wired; the caller decides that. The demand is
/// `specific_heat * water * (ww_temperature_demand - freshwater_temperature)`, with `specific_heat = 4180 / 3600`.
/// Where demand is positive and both inputs read zero, the supply temperature and mass flow take Python's
/// placeholders. The positive-demand branch divides by the water's heat capacity times the difference
/// between the supply and the return (`freshwater_temperature + temperature_difference_cold`); the
/// otherwise branch leaves the supply temperature as it is and sets the other two values to zero.
///
/// # Errors
/// A `ZeroDivisionError` refusal where Python's float division raises one: a divisor equal to zero of
/// either sign, including when the demand is infinite. A NaN demand skips the division, and a NaN or an
/// infinite divisor is no refusal: IEEE division gives a NaN or a zero, as in Python.
pub fn warm_water_branch(
    config: &WarmWaterConfig,
    defaults: &WarmWaterDefaults,
    request: &WarmWaterBranchRequest,
) -> Result<WarmWaterBranchResult, Refusal> {
    let ww_temperature_demand = config.ww_temperature_demand_in_celsius;
    let mut ww_mass_input = request.ww_mass_input_in_kg_per_second;
    let mut ww_temperature_input = request.ww_temperature_input_in_celsius;
    let freshwater_temperature = config.freshwater_temperature_in_celsius;
    let temperature_difference_cold = config.temperature_difference_cold_in_kelvin;
    let energy_losses = ENERGY_LOSSES_IN_WATT_HOUR;
    let specific_heat = WATER_HEAT_CAPACITY_OF_DEMAND_IN_JOULE_PER_KILOGRAM_PER_KELVIN / SECONDS_PER_HOUR;
    let ww_energy_demand =
        specific_heat * request.water_consumption_in_liter * (ww_temperature_demand - freshwater_temperature);

    if ww_energy_demand > 0.0 && (ww_mass_input == 0.0 && ww_temperature_input == 0.0) {
        // The storage has not published yet: Python's placeholder values for the first pass of timestep 0.
        ww_temperature_input = defaults.default_ww_temperature_input_in_celsius;
        // Python's placeholder mass flow is dead: the division below overwrites it on this very branch, but the
        // assignment is part of the step and stays where Python puts it.
        #[allow(unused_assignments)] // the mirrored Python assignment is overwritten before it is read, by design
        {
            ww_mass_input = defaults.default_ww_mass_input_in_kg_per_second;
        }
    }

    if ww_energy_demand > 0.0 {
        let energy_discharged = ww_energy_demand + energy_losses;
        let ww_temperature_output = freshwater_temperature + temperature_difference_cold;
        let divisor = config.specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin
            * (ww_temperature_input - ww_temperature_output);
        if divisor == 0.0 {
            return Err(Refusal::new(
                "ZeroDivisionError",
                format!(
                    "float division by zero: {} Wh over a {} divisor, with a {} °C supply and a {} °C return.",
                    py_float_repr(ww_energy_demand),
                    py_float_repr(divisor),
                    py_float_repr(ww_temperature_input),
                    py_float_repr(ww_temperature_output)
                ),
            ));
        }
        ww_mass_input = energy_discharged / divisor;
        Ok(WarmWaterBranchResult {
            ww_temperature_output_in_celsius: ww_temperature_output,
            ww_mass_input_in_kg_per_second: ww_mass_input,
            energy_discharged_in_watt_hour: energy_discharged,
        })
    } else {
        Ok(WarmWaterBranchResult {
            ww_temperature_output_in_celsius: ww_temperature_input,
            ww_mass_input_in_kg_per_second: 0.0,
            energy_discharged_in_watt_hour: 0.0,
        })
    }
}

/// `UtspLpgConnector.i_simulate`, `i_save_state` and `i_restore_state` as a [`Component`].
#[derive(Debug, Clone)]
pub struct UtspConnectorTwin {
    /// `self.number_of_residents`: how many residents are at home, one value per timestep.
    number_of_residents: Vec<f64>,
    /// `self.heating_by_residents`: their body heat, in W, one value per timestep.
    heating_by_residents: Vec<f64>,
    /// `self.heating_by_devices`: the appliances' heat gains, in W, one value per timestep.
    heating_by_devices: Vec<f64>,
    /// `self.electricity_consumption`: the appliances' electricity, in W, one value per timestep.
    electricity_consumption: Vec<f64>,
    /// `self.water_consumption`: the warm water drawn, in l, one value per timestep.
    water_consumption: Vec<f64>,
    /// The warm-water branch's temperatures and the water's heat capacity, from `configuration.py`.
    warm_water_config: WarmWaterConfig,
    /// The warm-water branch's placeholders, from this component's module.
    warm_water_defaults: WarmWaterDefaults,
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s; Python holds an int.
    seconds_per_timestep: f64,
    /// The two warm-water inputs, bound to their positions and their wiring.
    inputs: UtspConnectorInputs,
    /// The eight outputs, bound to their positions in the hand-over's output list.
    outputs: UtspConnectorOutputs,
}

/// `HouseholdWarmWaterDemandConfig.temperature_difference_hot`, in K: the tap's approach difference.
///
/// The shared configuration crate holds the fuel and device cost tables, and this crate's [`WarmWaterConfig`] holds
/// the four constants the step reads; neither holds this one, which only the warm-water KPI reads. It is stated
/// here, beside the function that uses it, and pinned against Python's class by a unit test.
const TEMPERATURE_DIFFERENCE_HOT_IN_KELVIN: f64 = 5.0;

/// The density of water at 40 °C, in kg/l, as `get_component_kpi_entries` states it.
const DENSITY_WATER_AT_40_DEGREE_CELSIUS_IN_KG_PER_LITER: f64 = 0.992;

/// `get_component_kpi_entries`' warm-water energy, in kWh, from the volume drawn in l.
///
/// Python's `PhysicsConfig.get_properties_for_energy_carrier(LoadTypes.WATER)` divides water's specific heat
/// (4180 J/(kg·K), the step's [`WATER_HEAT_CAPACITY_OF_DEMAND_IN_JOULE_PER_KILOGRAM_PER_KELVIN`]) by 3600 to get
/// Wh/(kg·K). The water goes from `freshwater_temperature` to `ww_temperature_demand` less
/// `temperature_difference_hot`; every multiplication stays in Python's left-to-right order.
#[must_use]
fn warm_water_energy_in_kilowatt_hour(water_consumption_in_liter: f64) -> f64 {
    let warm_water = WarmWaterConfig::constants();
    let drain_water_temperature = warm_water.freshwater_temperature_in_celsius;
    let warm_water_temperature = warm_water.ww_temperature_demand_in_celsius - TEMPERATURE_DIFFERENCE_HOT_IN_KELVIN;
    let specific_heat_capacity_in_watthour_per_kilogram_per_celsius =
        WATER_HEAT_CAPACITY_OF_DEMAND_IN_JOULE_PER_KILOGRAM_PER_KELVIN / SECONDS_PER_HOUR;
    1e-3 * specific_heat_capacity_in_watthour_per_kilogram_per_celsius
        * water_consumption_in_liter
        * DENSITY_WATER_AT_40_DEGREE_CELSIUS_IN_KG_PER_LITER
        * (warm_water_temperature - drain_water_temperature)
}

/// `UtspLpgConnector`'s three post-processing methods.
///
/// The Python class declares `cost_relevance = FREE_OF_COST` but not `MODELS_NO_DEVICE`, so the trait's flag stays
/// `false` and all three methods answer. Its static `get_cost_capex` returns the shared default capex data class
/// without calling `CapexComputationHelperFunctions` and without writing anything back into the configuration.
impl ComponentKpis for UtspConnectorTwin {
    /// `get_component_kpi_entries`: the residents' electricity, warm water and warm-water energy, in that order.
    ///
    /// The loop over `all_outputs` reads this component's columns. Electricity integrates the watt series with
    /// `KpiHelperClass.compute_total_energy_from_power_timeseries` (`Series.sum()`, which skips NaN); the water
    /// volume is Python's builtin `sum` of the litre column, rounded to one decimal. An output the component does
    /// not have leaves its entry's value `None`, as Python's optional local does.
    ///
    /// # Errors
    /// A `ValueError` refusal only if the run's outputs cannot be read; the loop itself computes no refusal.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        let time_resolution_in_seconds = run.simulation_parameters().seconds_per_timestep as f64;
        let mut electricity_consumption_in_kilowatt_hour: Option<f64> = None;
        let mut water_consumption_in_liter: Option<f64> = None;
        let mut water_consumption_in_kilowatt_hour: Option<f64> = None;
        for (output, column) in run.own_outputs() {
            if output.field_name == ELECTRICAL_POWER_CONSUMPTION && output.unit == Units::Watt.name() {
                electricity_consumption_in_kilowatt_hour = Some(
                    KpiHelperClass::compute_total_energy_from_power_timeseries(column, time_resolution_in_seconds),
                );
            }
            if output.field_name == WATER_CONSUMPTION && output.unit == Units::Liter.name() {
                let liters = py_round(py_sum(column), 1);
                water_consumption_in_liter = Some(liters);
                // Python's `if occupancy_total_water_consumption_in_liter is not None` inside this very branch.
                water_consumption_in_kilowatt_hour = Some(warm_water_energy_in_kilowatt_hour(liters));
            }
        }
        let description = run.component_name();
        Ok(vec![
            KpiEntry::new(
                "Residents' total electricity consumption",
                "kWh",
                electricity_consumption_in_kilowatt_hour.map(KpiValue::Number),
                KpiTagEnumClass::Residents,
                description,
            ),
            KpiEntry::new(
                "Residents' total warm water consumption",
                "l",
                water_consumption_in_liter.map(KpiValue::Number),
                KpiTagEnumClass::Residents,
                description,
            ),
            KpiEntry::new(
                "Residents' total warm water energy consumption",
                "kWh",
                water_consumption_in_kilowatt_hour.map(KpiValue::Number),
                KpiTagEnumClass::Residents,
                description,
            ),
        ])
    }

    /// `get_cost_opex`: the electricity the residents bought, its cost and its CO2, with no maintenance.
    ///
    /// Python's loop looks for the electricity power output of `self.config.component_id.name` and integrates it
    /// with the same `KpiHelperClass` helper as the electricity KPI. The price and the footprint come from the
    /// shared fuel table of the run's year and country.
    ///
    /// # Errors
    /// `KeyError` from the shared fuel table for a country or year it does not hold, and the `AttributeError`
    /// of [`ComponentRun::configured_component_id_name`].
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        let component_id_name = run.configured_component_id_name()?;
        let time_resolution_in_seconds = run.simulation_parameters().seconds_per_timestep as f64;
        let mut consumption_in_kwh = 0.0;
        for (output, column) in run.results().of_component(&component_id_name) {
            if output.is(LoadTypes::Electricity, Units::Watt) && output.field_name == ELECTRICAL_POWER_CONSUMPTION {
                consumption_in_kwh =
                    KpiHelperClass::compute_total_energy_from_power_timeseries(column, time_resolution_in_seconds);
            }
        }
        let parameters = run.simulation_parameters();
        let factors = EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(parameters.year, &parameters.country)?;
        Ok(OpexCostDataClass {
            opex_energy_cost_in_euro: consumption_in_kwh * factors.electricity_costs_in_euro_per_kwh,
            opex_maintenance_cost_in_euro: 0.0,
            co2_footprint_in_kg: consumption_in_kwh * factors.electricity_footprint_in_kg_per_kwh,
            total_consumption_in_kwh: consumption_in_kwh,
            loadtype: LoadTypes::Electricity,
            consumption_for_space_heating_in_kwh: 0.0,
            consumption_for_domestic_hot_water_in_kwh: 0.0,
            kpi_tag: Some(KpiTagEnumClass::Residents),
        })
    }

    /// `get_cost_capex`: the default zero cost data class, as the Python static method returns. Python does not
    /// overwrite the configuration here, so neither does this method.
    fn get_cost_capex(_config: &mut Fields, _parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        Ok(CapexCostDataClass::get_default_capex_cost_data_class())
    }
}

impl Component for UtspConnectorTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = UtspLpgConnectorConfig::from_fields(&handover.config)?;
        if config.predictive_control {
            return Err(Refusal::new(
                "NotImplementedError",
                concat!(
                    "The occupancy's Rust component cannot publish a 24 h electricity forecast into the ",
                    "simulation repository; predictive control must run in Python."
                ),
            ));
        }
        let series = build(&config, parameters)?;
        Ok(Self {
            number_of_residents: series_from(&series, NUMBER_OF_RESIDENTS_KEY)?,
            heating_by_residents: series_from(&series, HEATING_BY_RESIDENTS_KEY)?,
            heating_by_devices: series_from(&series, HEATING_BY_DEVICES_KEY)?,
            electricity_consumption: series_from(&series, ELECTRICITY_CONSUMPTION_KEY)?,
            water_consumption: series_from(&series, WATER_CONSUMPTION_KEY)?,
            warm_water_config: WarmWaterConfig::constants(),
            warm_water_defaults: WarmWaterDefaults::constants(),
            seconds_per_timestep: parameters.seconds_per_timestep as f64,
            inputs: UtspConnectorInputs::bind(handover)?,
            outputs: UtspConnectorOutputs::bind(handover)?,
        })
    }

    /// `UtspLpgConnector.__init__`'s declaration, from the realized configuration and the run's simulation
    /// parameters.
    ///
    /// # Errors
    /// A `ValueError` refusal for a field the configuration reader cannot read or an unknown acquisition mode, and
    /// the `KeyError` of a predefined profile whose name the shipped inputs do not carry.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if self.inputs.ww_mass_input.is_connected() {
            // The branch runs before any output and publishes nothing; its division can refuse the step. Python reads
            // the two storage inputs before it indexes the water series.
            let ww_mass_input_in_kg_per_second = self.inputs.ww_mass_input.value(inputs);
            let ww_temperature_input_in_celsius = self.inputs.ww_temperature_input.value(inputs);
            let water_consumption_in_liter =
                series_at_timestep(&self.water_consumption, WATER_CONSUMPTION_KEY, step.timestep)?;
            let _branch = warm_water_branch(
                &self.warm_water_config,
                &self.warm_water_defaults,
                &WarmWaterBranchRequest {
                    water_consumption_in_liter,
                    ww_mass_input_in_kg_per_second,
                    ww_temperature_input_in_celsius,
                },
            )?;
        }

        // Python indexes each series again at every `set_output_value`; keep that order, including the body heat's
        // second read of `heating_by_residents` and the repeated reads of the two electricity series.
        let ports = self.outputs;
        let timestep = step.timestep;
        outputs.set(
            ports.number_of_residents,
            series_at_timestep(&self.number_of_residents, NUMBER_OF_RESIDENTS_KEY, timestep)?,
        );
        outputs.set(
            ports.heating_by_residents,
            series_at_timestep(&self.heating_by_residents, HEATING_BY_RESIDENTS_KEY, timestep)?,
        );
        outputs.set(
            ports.heating_by_devices,
            series_at_timestep(&self.heating_by_devices, HEATING_BY_DEVICES_KEY, timestep)?,
        );
        outputs.set(
            ports.electricity_output,
            series_at_timestep(&self.electricity_consumption, ELECTRICITY_CONSUMPTION_KEY, timestep)?,
        );
        outputs.set(
            ports.body_heat_to_building,
            series_at_timestep(&self.heating_by_residents, HEATING_BY_RESIDENTS_KEY, timestep)?,
        );
        outputs.set(
            ports.appliance_electricity_not_released_indoors,
            series_at_timestep(&self.electricity_consumption, ELECTRICITY_CONSUMPTION_KEY, timestep)?
                - series_at_timestep(&self.heating_by_devices, HEATING_BY_DEVICES_KEY, timestep)?,
        );
        outputs.set(
            ports.electricity_energy_output,
            series_at_timestep(&self.electricity_consumption, ELECTRICITY_CONSUMPTION_KEY, timestep)?
                * self.seconds_per_timestep
                / SECONDS_PER_HOUR,
        );
        outputs.set(
            ports.water_consumption,
            series_at_timestep(&self.water_consumption, WATER_CONSUMPTION_KEY, timestep)?,
        );
        Ok(())
    }

    fn save_state(&mut self) {}

    fn restore_state(&mut self) {}

    fn get_state(&self) -> Vec<(String, StateValue)> {
        Vec::new()
    }

    fn set_state(&mut self, _path: &str, _value: &StateValue) -> Result<(), Refusal> {
        Ok(())
    }
}

/// One of the five series `build` leaves on the component, by its Python attribute name.
///
/// # Errors
/// A `ValueError` if the reader did not produce the series, instead of a defaulted empty one.
fn series_from(series: &BTreeMap<String, Vec<f64>>, key: &str) -> Result<Vec<f64>, Refusal> {
    series.get(key).cloned().ok_or_else(|| Refusal::value_error(format!("The occupancy's run series have no {key}.")))
}

/// Python's `series[timestep]`, including its indexing of negative timesteps from the end of the series.
///
/// # Errors
/// An `IndexError` refusal when the timestep lies outside the series, as Python's list indexing raises.
fn series_at_timestep(series: &[f64], key: &str, timestep: i64) -> Result<f64, Refusal> {
    let length = series.len() as i64;
    let index = if timestep < 0 { timestep + length } else { timestep };
    if index < 0 || index >= length {
        return Err(Refusal::new(
            "IndexError",
            format!("The occupancy's {key} has no timestep {timestep}: it holds {length} timesteps."),
        ));
    }
    Ok(series[index as usize])
}

/// The sizing half of `UtspLpgConnectorConfig`: the occupancy identity this configuration contributes.
impl UtspLpgConnectorConfig {
    /// `identity`: the acquisition mode, households, sets, appliance flag, profile and request guid, joined by `/`.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped identity field.
    pub fn identity(fields: &Fields) -> Result<String, Refusal> {
        let mode = fields.str("data_acquisition_mode")?;
        let households = fields.value("household")?;
        let households = match households {
            Value::Array(entries) => entries.iter().map(reference_name).collect::<Vec<_>>().join("+"),
            other => reference_name(other),
        };
        let parts = [
            mode.to_string(),
            households,
            fields.str("energy_intensity")?.to_string(),
            reference_name(fields.value("travel_route_set")?),
            reference_name(fields.value("transportation_device_set")?),
            reference_name(fields.value("charging_station_set")?),
            String::from(if fields.bool("profile_with_washing_machine_and_dishwasher")? {
                "with-appliances"
            } else {
                "no-appliances"
            }),
            truthy_text(fields.value("name_of_predefined_loadprofile")?),
            basename_of_value(fields.value("predefined_loadprofile_filepaths")?),
            truthy_text(fields.value("guid")?),
        ];
        Ok(parts.join("/"))
    }

    /// `UtspLpgConnectorConfig.identity_facts`: provide `identity` as the `occupancy_identity` fact.
    ///
    /// # Errors
    /// The refusals of [`UtspLpgConnectorConfig::identity`].
    pub fn identity_facts(fields: &Fields, _ctx: &SizingContext, _paths: &RunPaths) -> Result<FactValues, Refusal> {
        Ok(vec![(String::from("occupancy_identity"), Value::String(Self::identity(fields)?))])
    }
}

/// `_reference_name`: a catalogue reference's `Name`, or `-` for `None`.
fn reference_name(reference: &Value) -> String {
    match reference {
        Value::Null => String::from("-"),
        Value::String(text) => text.clone(),
        Value::Object(entries) => {
            entries.get("Name").and_then(Value::as_str).map_or_else(|| py_repr(reference), str::to_string)
        }
        other => py_repr(other),
    }
}

/// `str(value) if value else "-"`, for the profile name and the request guid.
fn truthy_text(value: &Value) -> String {
    let truthy = match value {
        Value::Null => false,
        Value::Bool(flag) => *flag,
        Value::Number(number) => number.as_f64().is_some_and(|number| number != 0.0),
        Value::String(text) => !text.is_empty(),
        Value::Array(entries) => !entries.is_empty(),
        Value::Object(entries) => !entries.is_empty(),
    };
    if !truthy {
        return String::from("-");
    }
    match value {
        Value::String(text) => text.clone(),
        other => py_repr(other),
    }
}

/// `os.path.basename(str(value)) if value else "-"`, for the predefined profile's file paths.
fn basename_of_value(value: &Value) -> String {
    if let Value::Null = value {
        return String::from("-");
    }
    let text = truthy_text(value);
    if text == "-" {
        return text;
    }
    text.rsplit('/').next().map_or_else(|| text.clone(), str::to_string)
}

#[cfg(test)]
mod kpi_tests {
    use std::cell::RefCell;

    use hisim_component::{Fields, Handover, SimulationParameters};
    use hisim_postprocessing::{
        CapexCostDataClass, ComponentKpis, ComponentRun, KpiTagEnumClass, KpiValue, OutputColumn, Results,
    };
    use serde_json::json;

    use super::*;

    /// The run's component name, which is also the configuration's `component_id.name` in these tests.
    const NAME: &str = "UTSPConnector";
    /// A day of 900 s steps.
    const STEPS: usize = 96;
    const SECONDS_PER_TIMESTEP: i64 = 900;

    /// One column of `all_outputs`, with the member names the oracle writes.
    fn output(component_name: &str, field_name: &str, load_type: LoadTypes, unit: Units) -> OutputColumn {
        OutputColumn {
            component_name: component_name.into(),
            building_label: String::new(),
            field_name: field_name.into(),
            load_type: load_type.name().into(),
            unit: unit.name().into(),
            postprocessing_flags: Vec::new(),
        }
    }

    /// One day in `country` at 900 s steps.
    fn parameters(country: &str) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
            "seconds_per_timestep": SECONDS_PER_TIMESTEP, "year": 2021, "timesteps": STEPS,
            "country": country, "weather_year": null, "part_load_above_seconds": 0.0,
            "surplus_control": false, "multiple_buildings": false
        }))
        .expect("the parameters are readable")
    }

    /// A realized configuration whose identity carries `name`.
    fn config(name: &str) -> RefCell<Fields> {
        RefCell::new(serde_json::from_value(json!({"component_id": {"name": name}})).expect("a configuration"))
    }

    /// The finished run a post-processing method reads.
    fn run<'a>(
        config: &'a RefCell<Fields>,
        parameters: &'a SimulationParameters,
        results: &'a Results,
    ) -> ComponentRun<'a> {
        ComponentRun::new(NAME, config, parameters, results)
    }

    /// The twin with no series: none of the three post-processing methods reads a step value from `self`.
    fn twin() -> UtspConnectorTwin {
        let handover = Handover::parse(include_str!("../tests/handover_example.json")).expect("a readable hand-over");
        UtspConnectorTwin {
            number_of_residents: Vec::new(),
            heating_by_residents: Vec::new(),
            heating_by_devices: Vec::new(),
            electricity_consumption: Vec::new(),
            water_consumption: Vec::new(),
            warm_water_config: WarmWaterConfig::constants(),
            warm_water_defaults: WarmWaterDefaults::constants(),
            seconds_per_timestep: SECONDS_PER_TIMESTEP as f64,
            inputs: UtspConnectorInputs::bind(&handover).expect("the example binds its inputs"),
            outputs: UtspConnectorOutputs::bind(&handover).expect("the example binds its outputs"),
        }
    }

    /// A results frame of `columns` under `outputs`.
    fn results(outputs: Vec<OutputColumn>, columns: Vec<Vec<f64>>) -> Results {
        Results::new(outputs, columns, SECONDS_PER_TIMESTEP).expect("one column per output")
    }

    /// The three entries always exist, carry the residents' tag and this component's name, but have a value only
    /// where the component has the field and unit each one reads; another component's column or the same field in
    /// another unit gives no value.
    #[test]
    fn an_entry_has_a_value_only_where_the_component_has_the_output_it_reads() {
        let (config, parameters, twin) = (config(NAME), parameters("DE"), twin());
        let expected_names = [
            "Residents' total electricity consumption",
            "Residents' total warm water consumption",
            "Residents' total warm water energy consumption",
        ];
        let expected_units = ["kWh", "l", "kWh"];

        let other_component = results(
            vec![output("Weather", ELECTRICAL_POWER_CONSUMPTION, LoadTypes::Electricity, Units::Watt)],
            vec![vec![1000.0; STEPS]],
        );
        let entries = twin.get_component_kpi_entries(&run(&config, &parameters, &other_component)).unwrap();
        assert_eq!(entries.len(), 3);
        for (index, entry) in entries.iter().enumerate() {
            assert_eq!(entry.name, expected_names[index]);
            assert_eq!(entry.unit, expected_units[index]);
            assert_eq!(entry.value, None);
            assert_eq!(entry.tag, Some(KpiTagEnumClass::Residents));
            assert_eq!(entry.description.as_deref(), Some(NAME));
        }

        let electricity_only = results(
            vec![
                output(NAME, ELECTRICAL_POWER_CONSUMPTION, LoadTypes::Electricity, Units::Watt),
                output(NAME, ELECTRICAL_POWER_CONSUMPTION, LoadTypes::Electricity, Units::WattHour),
                output(NAME, WATER_CONSUMPTION, LoadTypes::WarmWater, Units::KgPerSec),
            ],
            vec![vec![1000.0; STEPS], vec![0.0; STEPS], vec![0.0; STEPS]],
        );
        let entries = twin.get_component_kpi_entries(&run(&config, &parameters, &electricity_only)).unwrap();
        assert!(matches!(entries[0].value, Some(KpiValue::Number(value)) if value > 0.0));
        assert_eq!(entries[1].value, None);
        assert_eq!(entries[2].value, None);

        let water_only =
            results(vec![output(NAME, WATER_CONSUMPTION, LoadTypes::WarmWater, Units::Liter)], vec![vec![10.0; STEPS]]);
        let entries = twin.get_component_kpi_entries(&run(&config, &parameters, &water_only)).unwrap();
        assert_eq!(entries[0].value, None);
        assert_eq!(entries[1].value, Some(KpiValue::Number(10.0 * STEPS as f64)));
        assert!(matches!(entries[2].value, Some(KpiValue::Number(value)) if value > 0.0));
    }

    /// A constant 1 kW over a day of 96 quarter-hours is 24 kWh, in the electricity entry and in the opex; the
    /// opex prices that energy with the shared table of the run's year and country and reports no maintenance.
    #[test]
    fn a_constant_power_over_a_day_is_the_power_times_24_h() {
        let (config, parameters, twin) = (config(NAME), parameters("DE"), twin());
        let day = results(
            vec![output(NAME, ELECTRICAL_POWER_CONSUMPTION, LoadTypes::Electricity, Units::Watt)],
            vec![vec![1000.0; STEPS]],
        );
        let entries = twin.get_component_kpi_entries(&run(&config, &parameters, &day)).unwrap();
        assert_eq!(entries[0].value, Some(KpiValue::Number(24.0)));

        let opex = twin.get_cost_opex(&run(&config, &parameters, &day)).unwrap();
        assert_eq!(opex.total_consumption_in_kwh, 24.0);
        let factors = EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(2021, "DE").unwrap();
        assert_eq!(opex.opex_energy_cost_in_euro, 24.0 * factors.electricity_costs_in_euro_per_kwh);
        assert_eq!(opex.co2_footprint_in_kg, 24.0 * factors.electricity_footprint_in_kg_per_kwh);
        assert_eq!(opex.opex_maintenance_cost_in_euro, 0.0);
        assert_eq!(opex.consumption_for_space_heating_in_kwh, 0.0);
        assert_eq!(opex.consumption_for_domestic_hot_water_in_kwh, 0.0);
        assert_eq!(opex.loadtype, LoadTypes::Electricity);
        assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::Residents));
    }

    /// The warm-water energy is proportional to the volume drawn, and the volume behind the entries is the builtin
    /// sum of the draws rounded to one decimal.
    #[test]
    fn warm_water_energy_is_its_volume_times_its_heat_capacity_density_and_lift() {
        // No water takes no energy, and the energy grows in proportion to the volume drawn.
        assert_eq!(warm_water_energy_in_kilowatt_hour(0.0), 0.0);
        let energy_of_200_liters = warm_water_energy_in_kilowatt_hour(200.0);
        assert!(energy_of_200_liters > 0.0, "warm water is heated above the fresh water it is drawn from");
        assert_eq!(warm_water_energy_in_kilowatt_hour(400.0), 2.0 * energy_of_200_liters);

        let (config, parameters, twin) = (config(NAME), parameters("DE"), twin());
        let draws = vec![1.234; STEPS];
        let frame =
            results(vec![output(NAME, WATER_CONSUMPTION, LoadTypes::WarmWater, Units::Liter)], vec![draws.clone()]);
        let entries = twin.get_component_kpi_entries(&run(&config, &parameters, &frame)).unwrap();
        let liters = py_round(py_sum(&draws), 1);
        assert_eq!(entries[1].value, Some(KpiValue::Number(liters)));
        assert_ne!(liters, py_sum(&draws), "the volume is rounded to one decimal");
        assert_eq!(entries[2].value, Some(KpiValue::Number(warm_water_energy_in_kilowatt_hour(liters))));
    }

    /// The occupancy buys no device: its capex is the shared zero cost data class, its configuration is left as
    /// Python leaves it, and it does not declare `MODELS_NO_DEVICE` (its three methods answer for themselves).
    #[test]
    fn a_free_of_cost_occupancy_costs_nothing_and_overwrites_nothing() {
        let models_no_device: bool = <UtspConnectorTwin as ComponentKpis>::MODELS_NO_DEVICE;
        assert!(!models_no_device);
        let mut config = config(NAME).into_inner();
        let before = config.clone();
        let parameters = parameters("DE");
        let capex = UtspConnectorTwin::get_cost_capex(&mut config, &parameters).unwrap();
        assert_eq!(capex, CapexCostDataClass::get_default_capex_cost_data_class());
        assert_eq!(capex.maintenance_cost_per_simulated_period_in_euro, 0.0);
        assert_eq!(config.entries().collect::<Vec<_>>(), before.entries().collect::<Vec<_>>());
    }

    /// Python's opex loop compares an output's owner with `config.component_id.name`, not with the runtime name
    /// its KPI loop uses, and the fuel table refuses an unknown country with `KeyError`.
    #[test]
    fn opex_reads_the_configured_identity_and_refuses_an_unknown_country() {
        let (german_parameters, twin) = (parameters("DE"), twin());
        let day = results(
            vec![output(NAME, ELECTRICAL_POWER_CONSUMPTION, LoadTypes::Electricity, Units::Watt)],
            vec![vec![1000.0; STEPS]],
        );
        let entries = twin.get_component_kpi_entries(&run(&config("AnotherName"), &german_parameters, &day)).unwrap();
        assert_eq!(entries[0].value, Some(KpiValue::Number(24.0)), "the KPI loop reads the runtime name");
        let opex = twin.get_cost_opex(&run(&config("AnotherName"), &german_parameters, &day)).unwrap();
        assert_eq!(opex.total_consumption_in_kwh, 0.0, "the opex loop reads component_id.name");

        let refusal = twin.get_cost_opex(&run(&config(NAME), &parameters("NO_SUCH_COUNTRY"), &day)).unwrap_err();
        assert_eq!(refusal.class_name, "KeyError");
        let malformed = RefCell::new(Fields::default());
        let refusal = twin.get_cost_opex(&run(&malformed, &german_parameters, &day)).unwrap_err();
        assert_eq!(refusal.class_name, "AttributeError");
    }
}

#[cfg(test)]
mod sizing_tests {
    use super::*;
    use hisim_component::Fields;

    /// The identity joins its ten parts with `/`; a list of households joins their names with `+`, and empty
    /// catalogue references and fields are written as `-`.
    #[test]
    fn the_occupancy_identity_names_every_part_of_the_profile() {
        let fields: Fields = serde_json::from_value(serde_json::json!({
            "data_acquisition_mode": "use_local_lpg",
            "household": [{"Name": "A"}, {"Name": "B"}],
            "energy_intensity": "EnergySaving",
            "travel_route_set": null,
            "transportation_device_set": null,
            "charging_station_set": null,
            "profile_with_washing_machine_and_dishwasher": true,
            "name_of_predefined_loadprofile": null,
            "predefined_loadprofile_filepaths": null,
            "guid": "",
        }))
        .expect("a configuration");
        let facts = UtspLpgConnectorConfig::identity_facts(
            &fields,
            &SizingContext::default(),
            &RunPaths::new("/inputs", "/results", "/inputs/cache", "/work"),
        )
        .expect("an identity fact");
        let identity = facts[0].1.as_str().expect("text");
        let parts: Vec<&str> = identity.split('/').collect();
        assert_eq!(parts.len(), 10);
        assert_eq!(parts[0], "use_local_lpg");
        assert_eq!(parts[1], "A+B");
        assert_eq!(parts[3], "-");
        assert_eq!(parts[6], "with-appliances");
        assert_eq!(parts[9], "-");
    }
}
