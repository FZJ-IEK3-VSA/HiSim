//! `UtspLpgConnector`'s step in `hisim/components/loadprofilegenerator_utsp_connector.py`: the five LPG
//! series' values of one timestep, the electricity's energy over the step and the appliance electricity not released
//! indoors, published on eight outputs.
//!
//! `build` reads, caches and cuts the generator's minute profiles; the hand-over carries the five series it leaves on
//! the component, and `i_simulate` only indexes them by `timestep`. Before any output, and only where
//! `WarmWaterMassInput` is wired, the step runs a warm-water branch whose results it publishes nowhere: it computes
//! the warm water's energy demand and divides it by the difference between the storage's supply and the return
//! temperature. Every arithmetic expression below keeps Python's order of operations, including the multiply-then-
//! divide of the energy and the division of the warm-water branch, so an overflow to infinity, a NaN and a negative
//! zero have the same bits. `i_save_state` and `i_restore_state` are empty, and `force_convergence` is not read.
//!
//! `HouseholdWarmWaterDemandConfig`'s temperatures and `PhysicsConfig`'s heat capacity are in [`WarmWaterConfig`];
//! the placeholder the branch reads before the storage has published is in [`WarmWaterDefaults`]. Both come from the
//! hand-over's `warm_water` object, so a constant changed in Python changes the twin's arithmetic without a change
//! here. The two constants of the demand's `specific_heat = 4180 / 3600` are literals of this Python step and are
//! named below.

use hisim_twin::numbers::py_float_repr;
use hisim_twin::{Fields, Handover, Outputs, Refusal, StateValue, Step, Twin};

use crate::configuration::WarmWaterConfig;
use crate::ports::{UtspConnectorInputs, UtspConnectorOutputs};

/// `utsp_connector_extra`'s key of the series of how many residents are at home, one per timestep.
pub const NUMBER_OF_RESIDENTS_KEY: &str = "number_of_residents";
/// `utsp_connector_extra`'s key of the series of the residents' body heat, in W, one per timestep.
pub const HEATING_BY_RESIDENTS_KEY: &str = "heating_by_residents";
/// `utsp_connector_extra`'s key of the series of the appliances' heat gains, in W, one per timestep.
pub const HEATING_BY_DEVICES_KEY: &str = "heating_by_devices";
/// `utsp_connector_extra`'s key of the series of the appliances' electricity consumption, in W, one per timestep.
pub const ELECTRICITY_CONSUMPTION_KEY: &str = "electricity_consumption";
/// `utsp_connector_extra`'s key of the series of warm water drawn, in l, one per timestep.
pub const WATER_CONSUMPTION_KEY: &str = "water_consumption";
/// `utsp_connector_extra`'s key of the object holding the warm-water branch's constants.
pub const WARM_WATER_KEY: &str = "warm_water";

/// The literal `4180` of `i_simulate`'s `specific_heat = 4180 / 3600`, in J/(kg·K).
///
/// Python writes the numerator as an integer literal of the step, independently of `PhysicsConfig`'s water heat
/// capacity (which the hand-over's `warm_water` carries for the branch's divisor). The twin keeps that literal and
/// reads the hand-over's value only where Python reads the configuration.
pub const WATER_HEAT_CAPACITY_OF_DEMAND_IN_JOULE_PER_KILOGRAM_PER_KELVIN: f64 = 4180.0;

/// The divisor of `specific_heat = 4180 / 3600` and of the step's `electricity * seconds_per_timestep / 3600`:
/// seconds per hour, in s.
pub const SECONDS_PER_HOUR: f64 = 3600.0;

/// `i_simulate`'s `energy_losses = 0`, in Wh, added to the warm water's energy demand before the division.
pub const ENERGY_LOSSES_IN_WATT_HOUR: f64 = 0.0;

/// The two `DEFAULT_WW_*` constants of `hisim/components/loadprofilegenerator_utsp_connector.py`.
///
/// The step reads them where it has drawn warm water but the storage has published nothing yet (both warm-water
/// inputs read 0.0), which happens in the first pass of timestep 0. The hand-over's `warm_water` carries them.
#[derive(Debug, Clone, Copy)]
pub struct WarmWaterDefaults {
    /// `DEFAULT_WW_TEMPERATURE_INPUT`: the placeholder supply temperature, in °C.
    pub default_ww_temperature_input_in_celsius: f64,
    /// `DEFAULT_WW_MASS_INPUT`: the placeholder mass flow, in kg/s.
    pub default_ww_mass_input_in_kg_per_second: f64,
}

impl WarmWaterDefaults {
    /// Read the two placeholders from the hand-over's `warm_water` object.
    ///
    /// # Errors
    /// A `ValueError` refusal if a placeholder is missing or is neither a number nor `null`.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            default_ww_temperature_input_in_celsius: fields.f64_or_nan("default_ww_temperature_input_in_celsius")?,
            default_ww_mass_input_in_kg_per_second: fields.f64_or_nan("default_ww_mass_input_in_kg_per_second")?,
        })
    }
}

/// What the warm-water branch of one call reads: the timestep's water draw and the two storage inputs.
///
/// A struct with named fields keeps two temperatures and a mass flow from being swapped at the call.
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
///
/// Python assigns them but no output reads them; the branch's refusal of a zero divisor is the only way it changes
/// what a caller sees. The twin keeps them so the branch can be read and tested on its own.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WarmWaterBranchResult {
    /// Python's `ww_temperature_output`: the water going back to the storage, in °C.
    pub ww_temperature_output_in_celsius: f64,
    /// Python's `ww_mass_input`: the mass flow the storage must send, in kg/s.
    pub ww_mass_input_in_kg_per_second: f64,
    /// Python's `energy_discharged`: the demand plus the losses, in Wh.
    pub energy_discharged_in_watt_hour: f64,
}

/// `UtspLpgConnector.i_simulate`'s warm-water branch: return its three local values, with the mass flow the storage
/// must send in kg/s, from the water drawn in l and the storage's mass flow and supply temperature.
///
/// A branch exists only where `WarmWaterMassInput` is wired; the caller decides that. The demand is
/// `specific_heat * water * (ww_temperature_demand - freshwater_temperature)`, with `specific_heat = 4180 / 3600`.
/// Where the demand is positive and both inputs read zero, the supply temperature and the mass flow take Python's
/// placeholders. Then the positive-demand branch divides by the water's heat capacity times the difference between
/// the supply and the return (`freshwater_temperature + temperature_difference_cold`); the otherwise branch leaves
/// the supply temperature as it is and sets the mass flow and the discharged energy to zero. Nothing is published.
///
/// # Errors
/// A `ZeroDivisionError` refusal where Python's float division raises one: a divisor equal to zero of either sign,
/// including when the demand is infinite. A NaN demand skips the division, and a NaN or an infinite divisor is no
/// refusal: IEEE division gives a NaN or a zero, as in Python.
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

/// `UtspLpgConnector.i_simulate`, `i_save_state` and `i_restore_state` as a [`Twin`].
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

impl Twin for UtspConnectorTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        if handover.extra.bool("publishes_a_forecast")? {
            return Err(Refusal::new(
                "NotImplementedError",
                concat!(
                    "The occupancy's Rust twin cannot publish a 24 h electricity forecast into the simulation ",
                    "repository; predictive control must run in Python."
                ),
            ));
        }
        let warm_water = handover.extra.fields(WARM_WATER_KEY)?;
        Ok(Self {
            number_of_residents: series(handover, NUMBER_OF_RESIDENTS_KEY)?,
            heating_by_residents: series(handover, HEATING_BY_RESIDENTS_KEY)?,
            heating_by_devices: series(handover, HEATING_BY_DEVICES_KEY)?,
            electricity_consumption: series(handover, ELECTRICITY_CONSUMPTION_KEY)?,
            water_consumption: series(handover, WATER_CONSUMPTION_KEY)?,
            warm_water_config: WarmWaterConfig::from_fields(&warm_water)?,
            warm_water_defaults: WarmWaterDefaults::from_fields(&warm_water)?,
            seconds_per_timestep: handover.seconds_per_timestep as f64,
            inputs: UtspConnectorInputs::bind(handover)?,
            outputs: UtspConnectorOutputs::bind(handover)?,
        })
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
            format!("The hand-over's {key} has no timestep {timestep}: it holds {length} timesteps."),
        ));
    }
    Ok(series[index as usize])
}

/// Read one of `utsp_connector_extra`'s five series, one value per timestep of the run.
///
/// `Fields` has no reader for an array, so this one looks the key up through `Fields::value` and deserializes it.
/// Strict JSON writes a non-finite float as `null`, which `Option<f64>` reads and this turns back into a NaN, as
/// `handover_json` writes it, as `Fields::f64_or_nan` reads a scalar and as `utsp_connector_rebuild` reads it back.
///
/// # Errors
/// A `ValueError` refusal if the series is missing or is not an array of numbers and nulls.
fn series(handover: &Handover, key: &str) -> Result<Vec<f64>, Refusal> {
    let value = handover.extra.value(key)?;
    let entries: Vec<Option<f64>> = serde_json::from_value(value.clone()).map_err(|error| {
        Refusal::value_error(format!("The hand-over's {key} should be an array of numbers and nulls: {error}."))
    })?;
    // `None` is strict JSON's `null`, the spelling of a NaN; it is not a missing value with a default.
    Ok(entries.into_iter().map(|entry| entry.unwrap_or(f64::NAN)).collect())
}
