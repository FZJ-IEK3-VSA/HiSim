//! `hisim/part_load.py`: the part of the solar pump's controller that commands a fraction of a coarse step.
//!
//! The solar pump charges a step-mean store, the hot-water cylinder, so `PartLoadRule.next_part_load_ratio` and
//! `PartLoadControl` decide its requested ratio. `publish` writes the target first and then the requested ratio of an
//! unforced pass; `publish_held` writes the actual ratio on the requested port of a forced pass above the threshold
//! only. The device side (`PartLoadCommand`), the start-of-step rules and their control belong to other components and
//! are left alone.
//!
//! Construction is from the whole component's interface: `runs_part_load` is
//! `SimulationParameters.runs_part_load()` and the name of an invalid actual ratio is Python's
//! `ComponentInput.fullname`, `"<component name> # <field name>"`, with the suffix `actual_ratio` gives it.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{ComponentInput, Handover, InputPort, OutputPort, Outputs, Refusal, SimulationParameters};

use crate::ports::{input_value, PartLoadInputs, PartLoadOutputs};

/// The requested ratio of a device that does not run: nothing of the step.
pub const NO_RUN_RATIO: f64 = 0.0;
/// The requested ratio of a device that runs the whole step.
pub const WHOLE_STEP_RATIO: f64 = 1.0;

/// The name `PartLoadRule.next_part_load_ratio` gives the actual ratio in its own check.
const RULE_ACTUAL_RATIO_NAME: &str = "The part-load rule's actual ratio";
/// The suffix `PartLoadControl.actual_ratio` appends to the input's full name in its refusal.
const ACTUAL_RATIO_SUFFIX: &str = " (actual ratio)";

/// The keyword-only values of `PartLoadRule.next_part_load_ratio`, the temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct NextPartLoadRatio {
    /// The fraction of the step the device reports it ran, from 0 to 1.
    pub actual_ratio: f64,
    /// The store's temperature at the start of the step, in °C.
    pub start_temperature_in_celsius: f64,
    /// The store's end temperature as the controller reads it in this pass, in °C.
    pub end_temperature_in_celsius: f64,
    /// The store temperature at which the controller ends the device's charge, in °C.
    pub target_temperature_in_celsius: f64,
}

/// `PartLoadRule`: the pure arithmetic of a step-mean store's requested ratio.
#[derive(Debug, Clone, Copy)]
pub struct PartLoadRule;

impl PartLoadRule {
    /// `TARGET_BAND_IN_KELVIN`: how far above its target a store may end and keep its ratio, in K.
    pub const TARGET_BAND_IN_KELVIN: f64 = 0.05;

    /// `aim_temperature_in_celsius`: return the middle of the target band above the target, in °C.
    pub fn aim_temperature_in_celsius(target_temperature_in_celsius: f64) -> f64 {
        target_temperature_in_celsius + Self::TARGET_BAND_IN_KELVIN / 2.0
    }

    /// `validated_ratio`: return a part-load ratio as a float after checking that it lies from 0 to 1.
    ///
    /// # Errors
    /// A `ValueError` refusal naming `name` and Python's `repr` of the ratio when it is NaN or outside [0, 1].
    pub fn validated_ratio(value: f64, name: &str) -> Result<f64, Refusal> {
        let ratio = value;
        // Python's `not 0.0 <= ratio <= 1.0`: a NaN fails both comparisons, and is refused.
        if !(0.0..=1.0).contains(&ratio) {
            return Err(Refusal::value_error(format!(
                "{name}: a part-load ratio is a fraction from 0 to 1, not {}.",
                py_float_repr(ratio)
            )));
        }
        Ok(ratio)
    }

    /// `next_part_load_ratio`: return the requested ratio of a step-mean store, the first case deciding.
    ///
    /// A store that starts at or above its target needs no heat; one that ends inside the target band keeps the
    /// actual ratio; one whose temperature did not rise, or whose device ran nothing while it ended too cold, gets
    /// the whole step. Otherwise the rule follows the line from the start temperature through the actual ratio.
    ///
    /// # Errors
    /// A `ValueError` refusal if the actual ratio lies outside [0, 1] or is NaN.
    pub fn next_part_load_ratio(request: &NextPartLoadRatio) -> Result<f64, Refusal> {
        let actual_ratio = Self::validated_ratio(request.actual_ratio, RULE_ACTUAL_RATIO_NAME)?;
        if request.start_temperature_in_celsius >= request.target_temperature_in_celsius {
            return Ok(NO_RUN_RATIO);
        }
        let deviation_in_kelvin = request.end_temperature_in_celsius - request.target_temperature_in_celsius;
        if (0.0..=Self::TARGET_BAND_IN_KELVIN).contains(&deviation_in_kelvin) {
            return Ok(actual_ratio);
        }
        let rise_in_kelvin = request.end_temperature_in_celsius - request.start_temperature_in_celsius;
        if rise_in_kelvin <= 0.0 {
            return Ok(WHOLE_STEP_RATIO);
        }
        if actual_ratio == 0.0 && deviation_in_kelvin < 0.0 {
            return Ok(WHOLE_STEP_RATIO);
        }
        let needed_in_kelvin = Self::aim_temperature_in_celsius(request.target_temperature_in_celsius)
            - request.start_temperature_in_celsius;
        Ok(py_min(1.0, py_max(0.0, actual_ratio * needed_in_kelvin / rise_in_kelvin)))
    }
}

/// The keyword-only values of `PartLoadControl.publish` and of `next_requested_ratio`, the temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct NextRequestedRatio {
    /// Whether the controller has its device running in this pass.
    pub device_runs: bool,
    /// The store's temperature at the start of the step, in °C.
    pub start_temperature_in_celsius: f64,
    /// The store temperature at which the controller ends the device's charge, in °C.
    pub target_temperature_in_celsius: f64,
}

/// `PartLoadControl`: the part of the controller that commands the solar pump's requested part-load ratio.
///
/// It keeps no state. `runs_part_load` comes from the run's simulation parameters; the four channels come from the
/// ports as wired; the name of an invalid actual ratio comes from the component's name and the input's field name.
#[derive(Debug, Clone)]
pub struct PartLoadControl {
    /// `runs_part_load`: whether the run's steps are longer than the part-load threshold.
    pub runs_part_load: bool,
    /// `end_temperature_channel`: the store's end-of-step temperature, in °C.
    pub end_temperature: InputPort,
    /// `actual_ratio_channel`: the fraction of the step the collector reports its pump ran.
    pub actual_ratio: InputPort,
    /// `requested_ratio_channel`: the fraction of the step the pump is to run.
    pub requested_ratio: OutputPort,
    /// `target_channel`: the store temperature above which the pump stops, in °C.
    pub target: OutputPort,
    /// The name `actual_ratio` gives the ratio in its refusal, built once from `ComponentInput.fullname`.
    actual_ratio_name: String,
}

impl PartLoadControl {
    /// `PartLoadControl.__init__`: hold the run's part-load switch and bind the two inputs and two outputs.
    ///
    /// Python adds the end-temperature input, the actual-ratio input, the requested-ratio output and the target
    /// output in that order, and names the actual-ratio input from the controller's runtime name.
    ///
    /// # Errors
    /// A `ValueError` refusal for a port the hand-over lacks.
    pub fn from_handover(handover: &Handover, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        let runs_part_load = parameters.runs_part_load();
        let inputs = PartLoadInputs::bind(handover)?;
        let outputs = PartLoadOutputs::bind(handover)?;
        let fullname = ComponentInput::new(&handover.component_name, inputs.actual_ratio.name).fullname;
        Ok(Self {
            runs_part_load,
            end_temperature: inputs.end_temperature,
            actual_ratio: inputs.actual_ratio,
            requested_ratio: outputs.requested_ratio,
            target: outputs.target,
            actual_ratio_name: format!("{fullname}{ACTUAL_RATIO_SUFFIX}"),
        })
    }

    /// `publish`: publish the target and the requested ratio of an unforced pass, and return the requested ratio.
    ///
    /// Python writes the target before it asks `next_requested_ratio` for the ratio, so the target is set even where
    /// a later read refuses.
    ///
    /// # Errors
    /// A `ValueError` refusal where `next_requested_ratio` reads an actual ratio outside [0, 1].
    pub fn publish(&self, inputs: &[f64], outputs: &mut Outputs, request: &NextRequestedRatio) -> Result<f64, Refusal> {
        outputs.set(self.target, request.target_temperature_in_celsius);
        let requested_ratio = self.next_requested_ratio(inputs, request)?;
        outputs.set(self.requested_ratio, requested_ratio);
        Ok(requested_ratio)
    }

    /// `next_requested_ratio`: return the requested ratio of an unforced pass without publishing it.
    ///
    /// A device that does not run gets 0.0 and one at or below the threshold gets 1.0, neither reading the actual
    /// ratio. Above the threshold the rule reads the actual ratio first and the store's end temperature afterwards.
    ///
    /// # Errors
    /// A `ValueError` refusal when the actual ratio lies outside [0, 1] or is NaN.
    pub fn next_requested_ratio(&self, inputs: &[f64], request: &NextRequestedRatio) -> Result<f64, Refusal> {
        if !request.device_runs {
            return Ok(NO_RUN_RATIO);
        }
        if !self.runs_part_load {
            return Ok(WHOLE_STEP_RATIO);
        }
        PartLoadRule::next_part_load_ratio(&NextPartLoadRatio {
            actual_ratio: self.actual_ratio(inputs)?,
            start_temperature_in_celsius: request.start_temperature_in_celsius,
            end_temperature_in_celsius: input_value(self.end_temperature, inputs),
            target_temperature_in_celsius: request.target_temperature_in_celsius,
        })
    }

    /// `publish_held`: publish the requested-ratio output of a forced pass above the threshold, the actual ratio.
    ///
    /// At and below the threshold the output keeps the value the last unforced pass gave it, as Python does, so a
    /// forced pass publishes nothing there. The target output keeps its value either way.
    ///
    /// # Errors
    /// A `ValueError` refusal when the actual ratio lies outside [0, 1] or is NaN.
    pub fn publish_held(&self, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if self.runs_part_load {
            outputs.set(self.requested_ratio, self.actual_ratio(inputs)?);
        }
        Ok(())
    }

    /// `actual_ratio`: return the ratio the collector reports it ran with, validated with the input's full name.
    ///
    /// # Errors
    /// A `ValueError` refusal when the ratio lies outside [0, 1] or is NaN.
    pub fn actual_ratio(&self, inputs: &[f64]) -> Result<f64, Refusal> {
        PartLoadRule::validated_ratio(input_value(self.actual_ratio, inputs), &self.actual_ratio_name)
    }
}
