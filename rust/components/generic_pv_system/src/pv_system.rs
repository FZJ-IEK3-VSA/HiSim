//! HiSim's whole `PVSystem` component, mirroring `hisim/components/generic_pv_system/pv_system.py`.
//!
//! [`PvSystemTwin::from_handover`] builds the component from its configuration, the run's simulation parameters, its
//! ports and the weather's key digest alone. It ports `PVSystem.__init__`'s peak power and installation location and
//! what `i_prepare_simulation` does on a cache hit, in its order: resolve the two bundled database files and hash
//! them, build the producer's DTO (`build_calculation_inputs`) and its key (`cache_entry`), find that keyed entry in
//! the run's cache directories and read the three ratio columns, one value per timestep of the run
//! (`hisim_cache::cache_readers::pv_series`). A miss is refused, not computed; the producer is ported later (bead
//! 4fhq.63). Python's preparation also reads the eight weather series of the run's window: they are the producer's
//! payload, which a cache hit does not use, so this component neither reads nor needs them.
//!
//! The step is unchanged from the twin of the step: the AC, DC and solar power of the timestep are its ratio times
//! the peak power, the inverter's loss goes to `HeatToHeatedZoneInWatt` or `HeatLossInWatt` by the location, and the
//! energy output is the AC power times the step length over 3600. Every arithmetic expression keeps Python's order
//! of operations, so an overflow to infinity, a NaN and a negative zero have the same bits. `force_convergence`
//! changes nothing, a timestep past the series' end is Python's `IndexError`, and save and restore do nothing.
//!
//! A configuration with predictive control and a prediction horizon writes a rolling forecast into the simulation
//! repository every step, which a plain Rust component cannot reach: it is refused at construction.

use std::collections::BTreeMap;

use hisim_component::loadtypes::InstallationLocation;
use hisim_component::{
    Component, Declaration, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step, WireEnum,
};

use crate::caching::{lookup_producer, CacheKey};
use crate::calculation::{
    content_hash, database_path, PVLibModuleAndInverterEnum, PvSeriesColumn, PvSeriesInputs, ARTIFACT_KIND,
};
use crate::ports::{PvSystemInputs, PvSystemOutputs};

/// The sim repository key of the weather's series digest, which the PV system declares it reads (D20).
pub const WEATHER_SERIES_ARTIFACT_KEY: &str = "weather_series_artifact_key";

/// The Python attribute of the series of AC-power ratios to the peak power, one per timestep.
pub const AC_POWER_RATIOS_KEY: &str = "ac_power_ratios_for_all_timesteps_output";
/// The Python attribute of the series of DC-power ratios to the peak power, one per timestep.
pub const DC_POWER_RATIOS_KEY: &str = "dc_power_ratios_for_all_timesteps";
/// The Python attribute of the series of solar-power-on-modules ratios to the peak power, one per timestep.
pub const SOLAR_POWER_RATIOS_KEY: &str = "solar_power_ratios_for_all_timesteps";

/// The divisor of `i_simulate`'s `ac_power_in_watt * seconds_per_timestep / 3600`, in s per hour.
pub const SECONDS_PER_HOUR: f64 = 3600.0;

/// `PVSystemConfig`: the realized configuration a whole component's hand-over carries.
///
/// The reader has decoded, sized and validated it before the hand-over was written, so the identity, the sizing law,
/// the share of the rooftop potential and the simulation window are not checked again here. Fields the reports, the
/// costs or the KPIs read are not fields of this record: only what `__init__` and the preparation need is read, so a
/// renamed field fails at construction instead of drifting into a result months later.
#[derive(Debug, Clone, PartialEq)]
pub struct PvSystemConfig {
    /// `power_in_watt`: the resolved array power, in W, which `i_prepare_simulation` turns into a float.
    pub power_in_watt: f64,
    /// `installation_location`: where the inverter stands, which decides where its loss goes.
    pub installation_location: InstallationLocation,
    /// `module_name`: the module's name in the module database.
    pub module_name: String,
    /// `integrate_inverter`: whether the inverter's efficiency is part of the produced series.
    pub integrate_inverter: bool,
    /// `inverter_name`: the inverter's name in the inverter database.
    pub inverter_name: String,
    /// `module_database`: the database the module's parameters come from.
    pub module_database: PVLibModuleAndInverterEnum,
    /// `inverter_database`: the database the inverter's parameters come from.
    pub inverter_database: PVLibModuleAndInverterEnum,
    /// `azimuth`: the array's azimuth from north, in degrees.
    pub azimuth: f64,
    /// `tilt`: the array's tilt against the horizontal, in degrees.
    pub tilt: f64,
    /// `load_module_data`: whether the parameters are fetched from pvlib online instead of bundled files.
    pub load_module_data: bool,
    /// `predictive_control`: whether the step writes a rolling forecast into the simulation repository.
    pub predictive_control: bool,
    /// `prediction_horizon`: the forecast's horizon, in s, or `None`.
    pub prediction_horizon: Option<f64>,
}

impl PvSystemConfig {
    /// Read the realized configuration from the hand-over's `config`, with Python's field types.
    ///
    /// A non-finite float is strict JSON's `null`; Python's `float()` of it keeps the NaN, and the canonical key
    /// then refuses it. The enums are read by their wire spellings.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing, is not of its declared kind, or names no enum member.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            power_in_watt: fields.f64_or_nan("power_in_watt")?,
            installation_location: fields.wire_enum::<InstallationLocation>("installation_location")?,
            module_name: fields.str("module_name")?.to_string(),
            integrate_inverter: fields.bool("integrate_inverter")?,
            inverter_name: fields.str("inverter_name")?.to_string(),
            module_database: fields.wire_enum::<PVLibModuleAndInverterEnum>("module_database")?,
            inverter_database: fields.wire_enum::<PVLibModuleAndInverterEnum>("inverter_database")?,
            azimuth: fields.f64_or_nan("azimuth")?,
            tilt: fields.f64_or_nan("tilt")?,
            load_module_data: fields.bool("load_module_data")?,
            predictive_control: fields.bool("predictive_control")?,
            prediction_horizon: fields.optional_f64("prediction_horizon")?,
        })
    }
}

/// `PVSystem.build_calculation_inputs`: the DTO the producer is a pure function of.
///
/// Everything the calculation depends on comes from the configuration, the run's parameters and the weather's key
/// digest. The databases enter as the hashes of their contents, not as their paths; the paths travel as payload. The
/// component's name, the array's peak power, its identity, costs and predictive settings are not fields of the DTO.
///
/// # Errors
/// A `FileNotFoundError` refusal if a bundled database path names no file; an `OSError` refusal if one that exists
/// cannot be read; a `ValueError` refusal if the run has no inputs directory for the bundled databases.
pub(crate) fn build_calculation_inputs(
    config: &PvSystemConfig,
    parameters: &SimulationParameters,
    weather_artifact_key: &str,
) -> Result<PvSeriesInputs, Refusal> {
    let inputs_directory = parameters.inputs_directory.as_deref();
    let module_database_path = database_path(config.module_database, config.load_module_data, inputs_directory)?;
    let inverter_database_path = database_path(config.inverter_database, config.load_module_data, inputs_directory)?;
    Ok(PvSeriesInputs {
        weather_artifact_key: weather_artifact_key.to_string(),
        module_database: config.module_database,
        module_name: config.module_name.clone(),
        inverter_database: config.inverter_database,
        inverter_name: config.inverter_name.clone(),
        integrate_inverter: config.integrate_inverter,
        load_module_data: config.load_module_data,
        module_database_content_hash: content_hash(module_database_path.as_deref())?,
        inverter_database_content_hash: content_hash(inverter_database_path.as_deref())?,
        tilt_in_degrees: config.tilt,
        azimuth_in_degrees: config.azimuth,
        number_of_timesteps: parameters.timesteps,
        window_start: parameters.start_date.clone(),
        module_database_path,
        inverter_database_path,
    })
}

/// `PVSystem.cache_entry`'s key: the producer's four-part material and its sha256 digest.
///
/// # Errors
/// A `ValueError` refusal if the build embedded no producer manifest or the DTO has no canonical JSON form.
pub(crate) fn series_cache_key(inputs: &PvSeriesInputs) -> Result<CacheKey, Refusal> {
    CacheKey::for_producer(ARTIFACT_KIND, &inputs.key_json()?)
}

/// `PVSystem.cache_entry`: look the series up under its key in the run's cache directories.
///
/// # Errors
/// A `ValueError` refusal naming the artifact kind, the digest and the directories when no validated entry is
/// found. Python would compute the series and file it; this component refuses.
pub(crate) fn cache_entry(key: &CacheKey, directories: &[String]) -> Result<String, Refusal> {
    lookup_producer(key, directories)
}

/// The three ratio series of one cache entry, one value per timestep of the run.
#[derive(Debug, Clone, PartialEq)]
pub struct PvSeries {
    /// `self.ac_power_ratios_for_all_timesteps_output`: AC power divided by the peak power.
    pub ac_power_ratios_for_all_timesteps_output: Vec<f64>,
    /// `self.dc_power_ratios_for_all_timesteps`: DC power divided by the peak power.
    pub dc_power_ratios_for_all_timesteps: Vec<f64>,
    /// `self.solar_power_ratios_for_all_timesteps`: the sunlight on the modules divided by the peak power.
    pub solar_power_ratios_for_all_timesteps: Vec<f64>,
}

/// `PVSystem.i_prepare_simulation` on a cache hit: read the three columns of the entry's frame.
///
/// `hisim_cache::cache_readers::pv_series` looks the columns up by their header names and refuses a length that is
/// not the run's number of timesteps, as Python's check of the AC series does.
///
/// # Errors
/// A `ValueError` refusal if the run's number of timesteps is not a number of rows or a series has another length;
/// a `KeyError` for a missing column; a `ValueError` for a field that is not a number.
pub(crate) fn read_series(path: &str, timesteps: i64) -> Result<PvSeries, Refusal> {
    let count = usize::try_from(timesteps).map_err(|_| {
        Refusal::value_error(format!("The run has {timesteps} timesteps, which is not a number of rows."))
    })?;
    let mut columns = hisim_cache::cache_readers::pv_series(path, count)?;
    Ok(PvSeries {
        ac_power_ratios_for_all_timesteps_output: take_column(&mut columns, PvSeriesColumn::AcPowerRatio, path)?,
        dc_power_ratios_for_all_timesteps: take_column(&mut columns, PvSeriesColumn::DcPowerRatio, path)?,
        solar_power_ratios_for_all_timesteps: take_column(
            &mut columns,
            PvSeriesColumn::SolarPowerOnModulesRatio,
            path,
        )?,
    })
}

/// The reader's column under the PV component's attribute it fills.
///
/// # Errors
/// A `KeyError` refusal if the reader did not return the column, naming the CSV column's own name.
fn take_column(
    columns: &mut BTreeMap<String, Vec<f64>>,
    column: PvSeriesColumn,
    path: &str,
) -> Result<Vec<f64>, Refusal> {
    columns.remove(column.attribute()).ok_or_else(|| {
        Refusal::new("KeyError", format!("The PV series from {path} has no column {:?}.", column.python_value()))
    })
}

/// What `i_prepare_simulation` derives on a cache hit, up to and including the series' key.
///
/// # Errors
/// Every refusal of the database hashes, the DTO and the embedded producer manifest.
pub(crate) fn preparation_key(
    config: &PvSystemConfig,
    parameters: &SimulationParameters,
    weather_artifact_key: &str,
) -> Result<CacheKey, Refusal> {
    series_cache_key(&build_calculation_inputs(config, parameters, weather_artifact_key)?)
}

/// `PVSystem.i_prepare_simulation` on a cache hit: find the entry by its key and read its three series.
///
/// # Errors
/// Every refusal of the database hashes, the key, the entry lookup and the frame's columns.
pub(crate) fn i_prepare_simulation(
    config: &PvSystemConfig,
    parameters: &SimulationParameters,
    weather_artifact_key: &str,
) -> Result<PvSeries, Refusal> {
    let key = preparation_key(config, parameters, weather_artifact_key)?;
    let path = cache_entry(&key, &parameters.cache_directories)?;
    read_series(&path, parameters.timesteps)
}

/// `PVSystem.i_simulate`, `i_save_state` and `i_restore_state` as a whole [`Component`].
#[derive(Debug, Clone)]
pub struct PvSystemTwin {
    /// The three prepared ratio series, indexed by timestep.
    series: PvSeries,
    /// `self.peak_power_in_watt`: `float(power_in_watt)`, the array's peak power in W.
    peak_power_in_watt: f64,
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s; Python holds an int.
    seconds_per_timestep: f64,
    /// `self.installation_location.releases_into_heated_zone`: which released-heat output carries the inverter's loss.
    releases_into_heated_zone: bool,
    /// The seven outputs, bound to their positions in the hand-over's output list.
    outputs: PvSystemOutputs,
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for PvSystemTwin {}

impl Component for PvSystemTwin {
    /// Build the whole PV system from its configuration, the run's parameters and its ports.
    ///
    /// `PVSystem.__init__` resolves the peak power and where the inverter stands; `i_prepare_simulation` derives the
    /// key and reads Python's cache entry. A predictive controller with a horizon publishes a rolling forecast into
    /// the simulation repository every step, which a plain Rust component cannot reach, so it is refused here.
    ///
    /// # Errors
    /// A `NotImplementedError` refusal for a forecasting PV system; a `KeyError` for a missing repository entry;
    /// a `ValueError` for a missing configuration field, a port, a missing key manifest or a missing cache entry;
    /// a `FileNotFoundError` for a database that names no file.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = PvSystemConfig::from_fields(&handover.config)?;
        if config.predictive_control && config.prediction_horizon.is_some() {
            return Err(Refusal::new(
                "NotImplementedError",
                "The PV system's Rust component cannot publish a rolling forecast into the simulation repository; predictive control with a prediction horizon must run in Python.",
            ));
        }
        // The step reads no weather input. Binding checks that the hand-over declares the eight wired ports; no
        // default is allowed to hide a port Python renamed or dropped.
        let _weather_inputs = PvSystemInputs::bind(handover)?;
        let outputs = PvSystemOutputs::bind(handover)?;
        let weather_artifact_key = handover.repository_text(WEATHER_SERIES_ARTIFACT_KEY)?;
        let series = i_prepare_simulation(&config, parameters, weather_artifact_key)?;
        Ok(Self {
            series,
            peak_power_in_watt: config.power_in_watt,
            seconds_per_timestep: parameters.seconds_per_timestep as f64,
            releases_into_heated_zone: config.installation_location.releases_into_heated_zone(),
            outputs,
        })
    }

    /// `PVSystem.__init__`'s declaration, from the realized configuration and the run's simulation parameters.
    ///
    /// # Errors
    /// A `ConfigSizingError` refusal for a configuration with unresolved sized fields, and the `ValueError`,
    /// `TypeError` and `KeyError` refusals of the configuration's constructor, its enum readers and the component
    /// name's syntax.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    /// `PVSystem.i_simulate`: publish the seven outputs from the timestep's three ratios.
    ///
    /// # Errors
    /// An `IndexError` refusal for a timestep past the series' end, publishing nothing.
    fn simulate(&mut self, step: Step, _inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let ac_power_in_watt = ratio_at_timestep(
            &self.series.ac_power_ratios_for_all_timesteps_output,
            AC_POWER_RATIOS_KEY,
            step.timestep,
        )? * self.peak_power_in_watt;
        let dc_power_in_watt =
            ratio_at_timestep(&self.series.dc_power_ratios_for_all_timesteps, DC_POWER_RATIOS_KEY, step.timestep)?
                * self.peak_power_in_watt;
        let solar_power_in_watt = ratio_at_timestep(
            &self.series.solar_power_ratios_for_all_timesteps,
            SOLAR_POWER_RATIOS_KEY,
            step.timestep,
        )? * self.peak_power_in_watt;
        let inverter_loss_in_watt = dc_power_in_watt - ac_power_in_watt;
        let (heat_to_heated_zone_in_watt, heat_loss_in_watt) =
            released_heat_in_watt(self.releases_into_heated_zone, inverter_loss_in_watt);

        let ports = self.outputs;
        outputs.set(ports.electricity_output, ac_power_in_watt);
        outputs.set(ports.solar_power_on_modules, solar_power_in_watt);
        outputs.set(ports.dc_power, dc_power_in_watt);
        outputs.set(ports.module_loss, solar_power_in_watt - dc_power_in_watt);
        outputs.set(ports.heat_to_heated_zone, heat_to_heated_zone_in_watt);
        outputs.set(ports.heat_loss, heat_loss_in_watt);
        outputs.set(ports.electricity_energy_output, ac_power_in_watt * self.seconds_per_timestep / SECONDS_PER_HOUR);
        Ok(())
    }

    /// `PVSystem.i_save_state`: nothing to save, as Python's method does nothing.
    fn save_state(&mut self) {}

    /// `PVSystem.i_restore_state`: nothing to restore.
    fn restore_state(&mut self) {}

    fn get_state(&self) -> Vec<(String, StateValue)> {
        Vec::new()
    }

    fn set_state(&mut self, _path: &str, _value: &StateValue) -> Result<(), Refusal> {
        Ok(())
    }
}

/// `PVSystem.released_heat_in_watt`: the inverter's loss on the output of its location, the other at 0.0, in W.
///
/// `releases_into_heated_zone` is `InstallationLocation.releases_into_heated_zone`. For example, 120 W of inverter
/// loss give `(120.0, 0.0)` in the heated zone and `(0.0, 120.0)` in an unheated space or outdoors. The unused
/// output is Python's float `0.0`, not a negative zero, and the loss keeps its sign and NaN as it is.
pub fn released_heat_in_watt(releases_into_heated_zone: bool, inverter_loss_in_watt: f64) -> (f64, f64) {
    if releases_into_heated_zone {
        (inverter_loss_in_watt, 0.0)
    } else {
        (0.0, inverter_loss_in_watt)
    }
}

/// Python's `series[timestep]`, including its indexing of negative timesteps from the end of the series.
///
/// The three series are indexed one after another in `i_simulate`, so the first one without that timestep decides
/// which refusal the step raises.
///
/// # Errors
/// An `IndexError` refusal when the timestep lies outside the series, as Python's list indexing raises.
fn ratio_at_timestep(series: &[f64], key: &str, timestep: i64) -> Result<f64, Refusal> {
    let length = series.len() as i64;
    let index = if timestep < 0 { timestep + length } else { timestep };
    if index < 0 || index >= length {
        return Err(Refusal::new(
            "IndexError",
            format!("The PV series {key} has no timestep {timestep}: it holds {length} timesteps."),
        ));
    }
    Ok(series[index as usize])
}
