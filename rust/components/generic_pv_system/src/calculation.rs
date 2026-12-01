//! `hisim/components/generic_pv_system/calculation.py`: the parts of the PV producer a cache hit needs.
//!
//! `PVSystem.i_prepare_simulation` names the two bundled databases, hashes their bytes (`content_hash`), builds the
//! frozen DTO `PvSeriesInputs` and hashes its canonical JSON into the producer's cache key. The producer itself
//! (`produce_pv_series`, pvlib), the eight weather series it consumes and the three columns of its produced frame
//! stay Python's until bead 4fhq.63: on a cache hit the component reads the frame from the entry by key.
//!
//! `hisim_cache::producer_key` computes the canonical JSON and the digest from the producer manifest the build
//! embeds; this module supplies only the DTO's own key material. The three payload fields of Python's DTO -- the two
//! database paths and the weather series -- travel with it but are excluded from hashing, as `KeyMaterial.PAYLOAD`
//! marks them. A whole component never reads the weather series at all, so only the two paths are carried here.

use std::path::Path;

use hisim_component::{Refusal, WireEnum, WireEnumMember};
use serde_json::json;
use sha2::{Digest, Sha256};

/// `calculation.ARTIFACT_KIND`: the producer's artifact kind, also the prefix of its cache entry.
pub const ARTIFACT_KIND: &str = "pv_series";

/// `utils.HISIMPATH["photovoltaic"]`'s directory below the run's inputs directory.
pub const PHOTOVOLTAIC_DIRECTORY: &str = "photovoltaic";
/// The processed database files' directory below the photovoltaic inputs.
pub const DATA_PROCESSED_DIRECTORY: &str = "data_processed";
/// The extension of every bundled module and inverter database file.
pub const DATABASE_FILE_SUFFIX: &str = ".csv";

/// `PVLibModuleAndInverterEnum`: which pvlib module or inverter database the configuration names.
///
/// Each member carries its own name as its value, so a realized configuration spells the database explicitly. The
/// pvlib database keys themselves are hard-coded at the producer's call sites; no ordinal is needed here.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PVLibModuleAndInverterEnum {
    /// `SANDIA_MODULE_DATABASE`: the Sandia module table.
    SandiaModuleDatabase,
    /// `SANDIA_INVERTER_DATABASE`: the Sandia inverter table.
    SandiaInverterDatabase,
    /// `CEC_MODULE_DATABASE`: the CEC module table.
    CecModuleDatabase,
    /// `CEC_INVERTER_DATABASE`: the CEC inverter table.
    CecInverterDatabase,
    /// `ANTON_DRIESSE_INVERTER_DATABASE`: an online-only inverter database.
    AntonDriesseInverterDatabase,
}

impl WireEnum for PVLibModuleAndInverterEnum {
    const PYTHON_NAME: &'static str = "PVLibModuleAndInverterEnum";
    const MEMBERS: &'static [Self] = &[
        Self::SandiaModuleDatabase,
        Self::SandiaInverterDatabase,
        Self::CecModuleDatabase,
        Self::CecInverterDatabase,
        Self::AntonDriesseInverterDatabase,
    ];

    fn wire_member(self) -> WireEnumMember<Self> {
        let value = match self {
            Self::SandiaModuleDatabase => "SANDIA_MODULE_DATABASE",
            Self::SandiaInverterDatabase => "SANDIA_INVERTER_DATABASE",
            Self::CecModuleDatabase => "CEC_MODULE_DATABASE",
            Self::CecInverterDatabase => "CEC_INVERTER_DATABASE",
            Self::AntonDriesseInverterDatabase => "ANTON_DRIESSE_INVERTER_DATABASE",
        };
        WireEnumMember::new(value, value, Self::wire_spellings(self), self)
    }
}

/// `calculation.DATABASE_FILE_KEYS`: the key in `utils.HISIMPATH["photovoltaic"]` of each database's bundled file.
///
/// A database missing from this mapping has no bundled file and can only be read online; the producer refuses it in
/// that case, as it always has. The order is the Python mapping's order.
pub const DATABASE_FILE_KEYS: [(PVLibModuleAndInverterEnum, &str); 4] = [
    (PVLibModuleAndInverterEnum::SandiaModuleDatabase, "sandia_modules_new"),
    (PVLibModuleAndInverterEnum::CecModuleDatabase, "cec_modules"),
    (PVLibModuleAndInverterEnum::SandiaInverterDatabase, "sandia_inverters"),
    (PVLibModuleAndInverterEnum::CecInverterDatabase, "cec_inverters"),
];

impl PVLibModuleAndInverterEnum {
    /// The one accepted wire spelling of a member: Python writes an enum's value, which is its name.
    fn wire_spellings(self) -> &'static [&'static str] {
        match self {
            Self::SandiaModuleDatabase => &["SANDIA_MODULE_DATABASE"],
            Self::SandiaInverterDatabase => &["SANDIA_INVERTER_DATABASE"],
            Self::CecModuleDatabase => &["CEC_MODULE_DATABASE"],
            Self::CecInverterDatabase => &["CEC_INVERTER_DATABASE"],
            Self::AntonDriesseInverterDatabase => &["ANTON_DRIESSE_INVERTER_DATABASE"],
        }
    }

    /// `DATABASE_FILE_KEYS.get(database)`: the key of the database's bundled file, or `None` for an online-only one.
    pub fn bundled_file_key(self) -> Option<&'static str> {
        DATABASE_FILE_KEYS.iter().find(|(database, _)| *database == self).map(|(_, key)| *key)
    }
}

/// `PvSeriesColumn`: the three columns of the frame the producer writes, in its order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PvSeriesColumn {
    /// `AC_POWER_RATIO = "output_power"`: AC power divided by the array's peak power.
    AcPowerRatio,
    /// `DC_POWER_RATIO = "dc_power_ratio"`: DC power divided by the same peak power.
    DcPowerRatio,
    /// `SOLAR_POWER_ON_MODULES_RATIO`: the sunlight on the modules divided by the same peak power.
    SolarPowerOnModulesRatio,
}

impl PvSeriesColumn {
    /// Every column, in the order the producer writes the frame.
    pub const ALL: [Self; 3] = [Self::AcPowerRatio, Self::DcPowerRatio, Self::SolarPowerOnModulesRatio];

    /// The column's name in the cached CSV, as `Enum.value` gives it.
    pub fn python_value(self) -> &'static str {
        match self {
            Self::AcPowerRatio => "output_power",
            Self::DcPowerRatio => "dc_power_ratio",
            Self::SolarPowerOnModulesRatio => "solar_power_on_modules_ratio",
        }
    }

    /// The PV component's attribute `hisim_cache::cache_readers::pv_series` files this column under.
    pub fn attribute(self) -> &'static str {
        match self {
            Self::AcPowerRatio => "ac_power_ratios_for_all_timesteps_output",
            Self::DcPowerRatio => "dc_power_ratios_for_all_timesteps",
            Self::SolarPowerOnModulesRatio => "solar_power_ratios_for_all_timesteps",
        }
    }
}

/// `PVSystem.database_path`: the bundled file a module or inverter database is read from on this machine.
///
/// `DATABASE_FILE_KEYS` decides which file belongs to which database, `utils.HISIMPATH["photovoltaic"]` resolves it
/// below the run's inputs directory. There is no path when the parameters are fetched from pvlib online
/// (`load_module_data`) or the database has no bundled file at all, in which case the producer would refuse it.
///
/// # Errors
/// A `ValueError` refusal if the parameters carry no inputs directory and a bundled database needs one.
pub fn database_path(
    database: PVLibModuleAndInverterEnum,
    load_module_data: bool,
    inputs_directory: Option<&str>,
) -> Result<Option<String>, Refusal> {
    if load_module_data {
        return Ok(None);
    }
    let Some(file_key) = database.bundled_file_key() else {
        return Ok(None);
    };
    let directory = inputs_directory.ok_or_else(|| {
        Refusal::value_error(
            "The simulation parameters name no inputs_directory for the bundled photovoltaic databases.",
        )
    })?;
    let path = Path::new(directory)
        .join(PHOTOVOLTAIC_DIRECTORY)
        .join(DATA_PROCESSED_DIRECTORY)
        .join(format!("{file_key}{DATABASE_FILE_SUFFIX}"));
    Ok(Some(path.to_string_lossy().into_owned()))
}

/// `calculation.content_hash`: sha256 of a database file's bytes, so the key names the data and not the machine.
///
/// `None` is the online case, where what decides the parameters is the pvlib version, which the key's third-party
/// fingerprint already pins. A path that names no file is Python's `FileNotFoundError`: a silently skipped hash
/// would file two different databases under one key.
///
/// # Errors
/// A `FileNotFoundError` refusal if the path names no file, an `OSError` refusal if the file cannot be read.
pub fn content_hash(path: Option<&str>) -> Result<Option<String>, Refusal> {
    let Some(path) = path else {
        return Ok(None);
    };
    if !Path::new(path).is_file() {
        return Err(Refusal::new(
            "FileNotFoundError",
            format!(
                "The photovoltaic database {path:?} names no file that exists, so its contents cannot enter the \
                 cache key that stands for them."
            ),
        ));
    }
    let bytes = std::fs::read(path).map_err(|error| {
        Refusal::new("OSError", format!("The photovoltaic database {path:?} cannot be read: {error}."))
    })?;
    let digest = Sha256::digest(bytes);
    Ok(Some(format!("{digest:x}")))
}

/// `dataclasses.fields(PvSeriesInputs)`: its key-material field names, in the dataclass's declaration order.
///
/// The weather's digest comes first, which is what makes a change to the weather move this producer's key. The
/// canonical JSON sorts the names, but the declaration order is what a reader of the Python DTO checks.
pub const KEY_MATERIAL_FIELDS: [&str; 13] = [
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
];

/// The three payload fields of the Python DTO, which `CanonicalJson` skips (`KeyMaterial.PAYLOAD`).
pub const PAYLOAD_FIELDS: [&str; 3] = ["module_database_path", "inverter_database_path", "weather_series"];

/// `PvSeriesInputs`: everything `produce_pv_series` depends on, and nothing else in its key material.
///
/// Three fields of the Python DTO are payload, not key material: `module_database_path` and `inverter_database_path`
/// are carried here but left out of [`Self::key_json`], and `weather_series` (the eight weather series over the run's
/// window) is not carried at all, because a cache hit never reads them. Everything else is key material. The array's
/// peak power, its identity, its costs and the predictive-control flag are deliberately not fields of the DTO.
#[derive(Debug, Clone, PartialEq)]
pub struct PvSeriesInputs {
    /// The digest of the weather producer's cache key, published by the weather component (D20).
    pub weather_artifact_key: String,
    /// Which module database the module parameters come from.
    pub module_database: PVLibModuleAndInverterEnum,
    /// The module's name in that database.
    pub module_name: String,
    /// Which inverter database the inverter parameters come from.
    pub inverter_database: PVLibModuleAndInverterEnum,
    /// The inverter's name in that database.
    pub inverter_name: String,
    /// Whether the inverter's efficiency is part of the result.
    pub integrate_inverter: bool,
    /// Whether the parameters are fetched from pvlib online instead of the bundled files.
    pub load_module_data: bool,
    /// `content_hash` of the bundled module database, or `None` online.
    pub module_database_content_hash: Option<String>,
    /// `content_hash` of the bundled inverter database, or `None` online.
    pub inverter_database_content_hash: Option<String>,
    /// Tilt of the array against the horizontal, in degrees, as Python's `float()`.
    pub tilt_in_degrees: f64,
    /// Azimuth of the array from north, in degrees, as Python's `float()`.
    pub azimuth_in_degrees: f64,
    /// How many timesteps the produced series covers; also the entry's number of rows.
    pub number_of_timesteps: i64,
    /// The run's first instant, ISO 8601 without a time zone.
    pub window_start: String,
    /// Where the module database is on this machine: payload, not key material.
    pub module_database_path: Option<String>,
    /// Where the inverter database is on this machine: payload, not key material.
    pub inverter_database_path: Option<String>,
}

impl PvSeriesInputs {
    /// `CanonicalJson.dumps`' input: the DTO's key material as one JSON object, the enums by their values.
    ///
    /// The two database paths are payload and are left out, as is the weather series, which this component never
    /// reads. Floats are rendered with a `.0` for an integral value: Python's `float()` of a configuration's int
    /// `30` and of a YAML file's `30.0` must give one key.
    pub fn key_material_json(&self) -> String {
        json!({
            "weather_artifact_key": &self.weather_artifact_key,
            "module_database": self.module_database.python_value(),
            "module_name": &self.module_name,
            "inverter_database": self.inverter_database.python_value(),
            "inverter_name": &self.inverter_name,
            "integrate_inverter": self.integrate_inverter,
            "load_module_data": self.load_module_data,
            "module_database_content_hash": &self.module_database_content_hash,
            "inverter_database_content_hash": &self.inverter_database_content_hash,
            "tilt_in_degrees": self.tilt_in_degrees,
            "azimuth_in_degrees": self.azimuth_in_degrees,
            "number_of_timesteps": self.number_of_timesteps,
            "window_start": &self.window_start,
        })
        .to_string()
    }

    /// `CanonicalJson.dumps(PvSeriesInputs(...))`: the canonical JSON of the DTO's key material.
    ///
    /// Keys are sorted, enums are their values and floats use Python's `repr`, as
    /// [`hisim_cache::canonical_json`] computes them.
    ///
    /// # Errors
    /// A `ValueError` refusal if the build embedded no producer manifest, a geometry is not finite, or the DTO has
    /// no canonical JSON form.
    pub fn key_json(&self) -> Result<String, Refusal> {
        for (name, value) in
            [("tilt_in_degrees", self.tilt_in_degrees), ("azimuth_in_degrees", self.azimuth_in_degrees)]
        {
            if !value.is_finite() {
                return Err(Refusal::value_error(format!(
                    "DTO field {name:?} holds the non-finite float {value:?}, which has no canonical JSON form."
                )));
            }
        }
        hisim_cache::canonical_json(&self.key_material_json())
    }
}
