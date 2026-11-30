//! `PVSystem`'s step in `hisim/components/generic_pv_system/pv_system.py`: the three ratios of one timestep times
//! the peak power, and the seven outputs that close the array's energy balance.
//!
//! `i_prepare_simulation` computes or reads the AC, DC and solar-power ratios of every timestep in one vectorized
//! pvlib run; the hand-over carries them as three series, and `i_simulate` only indexes them by `timestep`. Every
//! arithmetic expression below keeps Python's order of operations, including the multiply-then-divide of the energy
//! and the subtraction of the two losses, so that an overflow to infinity, a NaN and a negative zero have the same
//! bits. `i_save_state` and `i_restore_state` are empty, and `force_convergence` is not read.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};

use crate::ports::{PvSystemInputs, PvSystemOutputs};

/// `pv_system_extra`'s key of the series of AC-power ratios to the peak power, one per timestep.
pub const AC_POWER_RATIOS_KEY: &str = "ac_power_ratios_for_all_timesteps_output";
/// `pv_system_extra`'s key of the series of DC-power ratios to the peak power, one per timestep.
pub const DC_POWER_RATIOS_KEY: &str = "dc_power_ratios_for_all_timesteps";
/// `pv_system_extra`'s key of the series of solar-power-on-modules ratios to the peak power, one per timestep.
pub const SOLAR_POWER_RATIOS_KEY: &str = "solar_power_ratios_for_all_timesteps";

/// The divisor of `i_simulate`'s `ac_power_in_watt * seconds_per_timestep / 3600`, in s per hour.
pub const SECONDS_PER_HOUR: f64 = 3600.0;

/// `PVSystem.i_simulate`, `i_save_state` and `i_restore_state` as a [`Component`].
#[derive(Debug, Clone)]
pub struct PvSystemTwin {
    /// `self.ac_power_ratios_for_all_timesteps_output`: AC power divided by the peak power, one per timestep.
    ac_power_ratios_for_all_timesteps_output: Vec<f64>,
    /// `self.dc_power_ratios_for_all_timesteps`: DC power divided by the peak power, one per timestep.
    dc_power_ratios_for_all_timesteps: Vec<f64>,
    /// `self.solar_power_ratios_for_all_timesteps`: solar power on the modules divided by the peak power.
    solar_power_ratios_for_all_timesteps: Vec<f64>,
    /// `self.peak_power_in_watt`: the array's peak power, in W, as `i_prepare_simulation` resolved it.
    peak_power_in_watt: f64,
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s; Python holds an int.
    seconds_per_timestep: f64,
    /// `self.installation_location.releases_into_heated_zone`: which of the two released-heat outputs carries the
    /// inverter's loss. The hand-over's `releases_into_heated_zone` carries it as a bool.
    releases_into_heated_zone: bool,
    /// The seven outputs, bound to their positions in the hand-over's output list.
    outputs: PvSystemOutputs,
}

impl Component for PvSystemTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        if handover.extra.bool("publishes_a_forecast")? {
            return Err(Refusal::new(
                "NotImplementedError",
                "The PV system's Rust twin cannot publish a rolling forecast into the simulation repository; predictive control with a prediction horizon must run in Python.",
            ));
        }
        // The step reads no weather input. Binding checks that the hand-over declares the eight wired ports; no
        // default is allowed to hide a port Python renamed or dropped.
        let _weather_inputs = PvSystemInputs::bind(handover)?;
        Ok(Self {
            ac_power_ratios_for_all_timesteps_output: ratios(handover, AC_POWER_RATIOS_KEY)?,
            dc_power_ratios_for_all_timesteps: ratios(handover, DC_POWER_RATIOS_KEY)?,
            solar_power_ratios_for_all_timesteps: ratios(handover, SOLAR_POWER_RATIOS_KEY)?,
            peak_power_in_watt: handover.attributes.f64_or_nan("peak_power_in_watt")?,
            seconds_per_timestep: handover.seconds_per_timestep as f64,
            releases_into_heated_zone: handover.extra.bool("releases_into_heated_zone")?,
            outputs: PvSystemOutputs::bind(handover)?,
        })
    }

    fn simulate(&mut self, step: Step, _inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let ac_power_in_watt =
            ratio_at_timestep(&self.ac_power_ratios_for_all_timesteps_output, AC_POWER_RATIOS_KEY, step.timestep)?
                * self.peak_power_in_watt;
        let dc_power_in_watt =
            ratio_at_timestep(&self.dc_power_ratios_for_all_timesteps, DC_POWER_RATIOS_KEY, step.timestep)?
                * self.peak_power_in_watt;
        let solar_power_in_watt =
            ratio_at_timestep(&self.solar_power_ratios_for_all_timesteps, SOLAR_POWER_RATIOS_KEY, step.timestep)?
                * self.peak_power_in_watt;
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

    fn save_state(&mut self) {}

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
/// `releases_into_heated_zone` is `InstallationLocation.releases_into_heated_zone`, which the hand-over's
/// `releases_into_heated_zone` carries as a bool. For example, 120 W of inverter loss give `(120.0, 0.0)` in the
/// heated zone and `(0.0, 120.0)` in an unheated space or outdoors. The unused output is Python's float `0.0`, not
/// a negative zero, and the loss keeps its sign and NaN as it is.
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
            format!("The hand-over's {key} has no timestep {timestep}: it holds {length} timesteps."),
        ));
    }
    Ok(series[index as usize])
}

/// Read one of `pv_system_extra`'s three series of ratios, one value per timestep.
///
/// `Fields` has no reader for an array, so this one looks the key up through `Fields::value` and deserializes it.
/// Strict JSON writes a non-finite float as `null`, which `Option<f64>` reads and this turns back into a NaN, as
/// `handover_json` writes it, as `Fields::f64_or_nan` reads a scalar and as `pv_system_rebuild` reads it back.
///
/// # Errors
/// A `ValueError` refusal if the series is missing or is not an array of numbers and nulls.
fn ratios(handover: &Handover, key: &str) -> Result<Vec<f64>, Refusal> {
    let value = handover.extra.value(key)?;
    let entries: Vec<Option<f64>> = serde_json::from_value(value.clone()).map_err(|error| {
        Refusal::value_error(format!("The hand-over's {key} should be an array of numbers and nulls: {error}."))
    })?;
    // `None` is strict JSON's `null`, the spelling of a NaN; it is not a missing value with a default.
    Ok(entries.into_iter().map(|entry| entry.unwrap_or(f64::NAN)).collect())
}
