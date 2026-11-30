//! `hisim/part_load.py`: the two parts of the boiler's controller that command fractions of a coarse step.
//!
//! The hot-water charge uses a step-mean store, so `PartLoadRule.next_part_load_ratio` and `PartLoadControl` decide
//! its requested ratio. The space-heating charge uses a start-of-step store, so
//! `StartOfStepPartLoadRule.raising_ratio` and `StartOfStepPartLoadControl` decide its ratio, at most a budget when
//! only the rest of a hot-water step is left. Both controls hold their requested ratio at the boiler's actual one in
//! a forced pass (`publish_held`). The device side (`PartLoadCommand`), the lowering rule and both `publish` methods
//! belong to other components and are left alone.
//!
//! Construction is from the whole component's interface: `runs_part_load` is
//! `SimulationParameters.runs_part_load()`, whether the buffer is wired comes from `connected_inputs`, and the
//! refusal's name for an actual ratio is Python's `ComponentInput.fullname`, `"<component name> # <field name>"`.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{ComponentInput, Handover, InputPort, OutputPort, Outputs, Refusal, SimulationParameters};

use crate::ports::{DhwPartLoadInputs, DhwPartLoadOutputs, SpaceHeatingPartLoadInputs, SpaceHeatingPartLoadOutputs};

/// `next_requested_raising_ratio`'s default budget: the whole step, a fraction of 1.
pub const DEFAULT_PART_LOAD_BUDGET: f64 = 1.0;

/// The name `PartLoadRule.next_part_load_ratio` gives the actual ratio in its own check.
const PART_LOAD_RULE_ACTUAL_NAME: &str = "The part-load rule's actual ratio";
/// The name `StartOfStepPartLoadRule.raising_ratio` gives the actual ratio in its own check.
const RAISING_RATIO_ACTUAL_NAME: &str = "The start-of-step part-load rule's actual ratio";
/// The name `next_requested_raising_ratio` gives its budget in its check.
const BUDGET_NAME: &str = "The part-load budget";
/// `actual_ratio`'s suffix after the input's `ComponentInput.fullname`.
const ACTUAL_RATIO_SUFFIX: &str = " (actual ratio)";

/// The keyword-only values of `PartLoadRule.next_part_load_ratio`, all temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct NextPartLoadRatio {
    /// The fraction of the step the device reports it ran.
    pub actual_ratio: f64,
    /// The store's temperature at the start of the step, standing in for its end temperature at ratio 0.
    pub start_temperature_in_celsius: f64,
    /// The store's end temperature as the controller reads it in this pass.
    pub end_temperature_in_celsius: f64,
    /// The store temperature at which the controller ends the device's charge.
    pub target_temperature_in_celsius: f64,
}

/// `PartLoadRule`: the pure arithmetic of a step-mean store's requested ratio.
#[derive(Debug, Clone, Copy)]
pub struct PartLoadRule;

impl PartLoadRule {
    /// `TARGET_BAND_IN_KELVIN`: how far above its target a store may end and keep the ratio, in K.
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
        let actual_ratio = Self::validated_ratio(request.actual_ratio, PART_LOAD_RULE_ACTUAL_NAME)?;
        if request.start_temperature_in_celsius >= request.target_temperature_in_celsius {
            return Ok(0.0);
        }
        let deviation_in_kelvin = request.end_temperature_in_celsius - request.target_temperature_in_celsius;
        if (0.0..=Self::TARGET_BAND_IN_KELVIN).contains(&deviation_in_kelvin) {
            return Ok(actual_ratio);
        }
        let rise_in_kelvin = request.end_temperature_in_celsius - request.start_temperature_in_celsius;
        if rise_in_kelvin <= 0.0 {
            return Ok(1.0);
        }
        if actual_ratio == 0.0 && deviation_in_kelvin < 0.0 {
            return Ok(1.0);
        }
        let needed_in_kelvin = Self::aim_temperature_in_celsius(request.target_temperature_in_celsius)
            - request.start_temperature_in_celsius;
        Ok(py_min(1.0, py_max(0.0, actual_ratio * needed_in_kelvin / rise_in_kelvin)))
    }
}

/// The keyword-only values of `PartLoadControl.next_requested_ratio`, both temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct NextRequestedRatio {
    /// Whether the controller has its device running in this pass.
    pub device_runs: bool,
    /// The store's temperature at the start of the step.
    pub start_temperature_in_celsius: f64,
    /// The store temperature at which the controller ends the charge.
    pub target_temperature_in_celsius: f64,
}

/// `PartLoadControl`: the part of the controller that commands the hot-water charge's requested ratio.
///
/// It keeps no state. `controls_a_store` is Python's mandatory flag for the two inputs, which the wiring layer has
/// already applied; the step reads the values and the threshold, never the flag.
#[derive(Debug, Clone)]
pub struct PartLoadControl {
    /// `runs_part_load`: whether the simulation is above the part-load threshold.
    pub runs_part_load: bool,
    /// `controls_a_store`: whether the controller is configured with a hot-water tank.
    pub controls_a_store: bool,
    /// `end_temperature_channel`.
    pub end_temperature: InputPort,
    /// `actual_ratio_channel`.
    pub actual_ratio: InputPort,
    /// `requested_ratio_channel`.
    pub requested_ratio: OutputPort,
    /// `target_channel`.
    pub target: OutputPort,
    /// The name `actual_ratio` gives the ratio in its refusal, built once from `ComponentInput.fullname`.
    pub actual_ratio_name: String,
}

impl PartLoadControl {
    /// `PartLoadControl.__init__`: hold the run's part-load switch and bind the two inputs and two outputs.
    ///
    /// # Errors
    /// A `ValueError` refusal for a port the hand-over lacks.
    pub fn from_handover(
        handover: &Handover,
        parameters: &SimulationParameters,
        controls_a_store: bool,
    ) -> Result<Self, Refusal> {
        let runs_part_load = parameters.runs_part_load();
        let inputs = DhwPartLoadInputs::bind(handover)?;
        let outputs = DhwPartLoadOutputs::bind(handover)?;
        let fullname = ComponentInput::new(&handover.component_name, inputs.actual_ratio.name).fullname;
        Ok(Self {
            runs_part_load,
            controls_a_store,
            end_temperature: inputs.end_temperature,
            actual_ratio: inputs.actual_ratio,
            requested_ratio: outputs.requested_ratio,
            target: outputs.target,
            actual_ratio_name: format!("{fullname}{ACTUAL_RATIO_SUFFIX}"),
        })
    }

    /// `next_requested_ratio`: return the requested ratio of an unforced pass without publishing it.
    ///
    /// A device that does not run gets 0.0; one at or below the threshold gets 1.0; above the threshold the rule
    /// reads the actual ratio and the store's end temperature in this pass.
    ///
    /// # Errors
    /// A `ValueError` refusal when the actual ratio lies outside [0, 1] or is NaN.
    pub fn next_requested_ratio(&self, inputs: &[f64], request: &NextRequestedRatio) -> Result<f64, Refusal> {
        if !request.device_runs {
            return Ok(0.0);
        }
        if !self.runs_part_load {
            return Ok(1.0);
        }
        PartLoadRule::next_part_load_ratio(&NextPartLoadRatio {
            actual_ratio: self.actual_ratio(inputs)?,
            start_temperature_in_celsius: request.start_temperature_in_celsius,
            end_temperature_in_celsius: self.end_temperature.value(inputs),
            target_temperature_in_celsius: request.target_temperature_in_celsius,
        })
    }

    /// `publish_held`: in a forced pass above the threshold, publish the actual ratio on the requested port.
    ///
    /// At and below the threshold the output keeps the value `publish` gave it, as Python does.
    ///
    /// # Errors
    /// A `ValueError` refusal when the actual ratio lies outside [0, 1] or is NaN.
    pub fn publish_held(&self, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if self.runs_part_load {
            outputs.set(self.requested_ratio, self.actual_ratio(inputs)?);
        }
        Ok(())
    }

    /// `actual_ratio`: return the ratio the device reports it ran with, validated with the input's full name.
    ///
    /// # Errors
    /// A `ValueError` refusal when the ratio lies outside [0, 1] or is NaN.
    pub fn actual_ratio(&self, inputs: &[f64]) -> Result<f64, Refusal> {
        PartLoadRule::validated_ratio(self.actual_ratio.value(inputs), &self.actual_ratio_name)
    }
}

/// The keyword-only values of `StartOfStepPartLoadRule.raising_ratio`, all temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct RaisingRatio {
    /// The fraction of the step the generator reports it ran.
    pub actual_ratio: f64,
    /// The store's end temperature in this pass.
    pub end_temperature_in_celsius: f64,
    /// The store's end temperature without this circuit.
    pub end_temperature_without_circuit_in_celsius: f64,
    /// The temperature the charge aims at.
    pub target_temperature_in_celsius: f64,
}

/// `StartOfStepPartLoadRule`: the exact rule for a circuit that raises a start-of-step store.
#[derive(Debug, Clone, Copy)]
pub struct StartOfStepPartLoadRule;

impl StartOfStepPartLoadRule {
    /// `raising_ratio`: return the requested ratio that ends the store at the aim, the first case deciding.
    ///
    /// The cases are: the store ends at or above the target without the circuit (0), the store ends inside the
    /// target band (the actual ratio), the circuit ran nothing or brought nothing (1), and otherwise the ratio on
    /// the line from the store's end temperature without the circuit, clamped to [0, 1].
    ///
    /// # Errors
    /// A `ValueError` refusal if the actual ratio lies outside [0, 1] or is NaN.
    pub fn raising_ratio(request: &RaisingRatio) -> Result<f64, Refusal> {
        let actual_ratio = PartLoadRule::validated_ratio(request.actual_ratio, RAISING_RATIO_ACTUAL_NAME)?;
        if request.end_temperature_without_circuit_in_celsius >= request.target_temperature_in_celsius {
            return Ok(0.0);
        }
        let deviation_in_kelvin = request.end_temperature_in_celsius - request.target_temperature_in_celsius;
        if (0.0..=PartLoadRule::TARGET_BAND_IN_KELVIN).contains(&deviation_in_kelvin) {
            return Ok(actual_ratio);
        }
        let rise_in_kelvin = request.end_temperature_in_celsius - request.end_temperature_without_circuit_in_celsius;
        if actual_ratio == 0.0 || rise_in_kelvin <= 0.0 {
            return Ok(1.0);
        }
        let needed_in_kelvin = PartLoadRule::aim_temperature_in_celsius(request.target_temperature_in_celsius)
            - request.end_temperature_without_circuit_in_celsius;
        Ok(py_min(1.0, py_max(0.0, actual_ratio * needed_in_kelvin / rise_in_kelvin)))
    }
}

/// The keyword-only values of `StartOfStepPartLoadControl.next_requested_raising_ratio`.
#[derive(Debug, Clone, Copy)]
pub struct NextRequestedRaisingRatio {
    /// Whether the controller has its device running in this pass.
    pub device_runs: bool,
    /// The buffer temperature a charge aims at, in °C.
    pub target_temperature_in_celsius: f64,
    /// The largest fraction of the step left to this device.
    pub budget: f64,
}

/// `StartOfStepPartLoadControl`: the part of the controller that commands the space-heating charge's ratio.
///
/// It keeps no state. Whether the simulation runs part load comes from the run's parameters, and whether the buffer's
/// two end-temperature inputs are connected comes from the ports as wired.
#[derive(Debug, Clone)]
pub struct StartOfStepPartLoadControl {
    /// `runs_part_load`: whether the simulation is above the part-load threshold.
    pub runs_part_load: bool,
    /// `end_temperature_channel`.
    pub end_temperature: InputPort,
    /// `end_temperature_without_circuit_channel`.
    pub end_temperature_without_circuit: InputPort,
    /// `actual_ratio_channel`.
    pub actual_ratio: InputPort,
    /// `requested_ratio_channel`.
    pub requested_ratio: OutputPort,
    /// `target_channel`; this controller names a target output, and `publish` checks it as Python does.
    pub target: Option<OutputPort>,
    /// The name `actual_ratio` gives the ratio in its refusal, built once from `ComponentInput.fullname`.
    pub actual_ratio_name: String,
}

impl StartOfStepPartLoadControl {
    /// `StartOfStepPartLoadControl.__init__`: hold the run's part-load switch and bind the three inputs and two
    /// outputs Python declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a port the hand-over lacks.
    pub fn from_handover(handover: &Handover, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        let runs_part_load = parameters.runs_part_load();
        let inputs = SpaceHeatingPartLoadInputs::bind(handover)?;
        let outputs = SpaceHeatingPartLoadOutputs::bind(handover)?;
        let fullname = ComponentInput::new(&handover.component_name, inputs.actual_ratio.name).fullname;
        Ok(Self {
            runs_part_load,
            end_temperature: inputs.end_temperature,
            end_temperature_without_circuit: inputs.end_temperature_without_circuit,
            actual_ratio: inputs.actual_ratio,
            requested_ratio: outputs.requested_ratio,
            target: outputs.target,
            actual_ratio_name: format!("{fullname}{ACTUAL_RATIO_SUFFIX}"),
        })
    }

    /// `store_is_wired`: return whether a store feeds both end-temperature inputs.
    pub fn store_is_wired(&self) -> bool {
        self.end_temperature.is_connected() && self.end_temperature_without_circuit.is_connected()
    }

    /// `runs_fractions`: return whether this control sets fractions below 1.
    pub fn runs_fractions(&self) -> bool {
        self.runs_part_load && self.store_is_wired()
    }

    /// `next_requested_raising_ratio`: return the ratio of a raising device, without publishing it.
    ///
    /// A device that does not run gets 0.0; one that runs whole steps gets 1.0. Above the threshold with a wired
    /// store the ratio comes from [`StartOfStepPartLoadRule::raising_ratio`], capped by the validated budget.
    ///
    /// # Errors
    /// A `ValueError` refusal when the rule reads an invalid actual ratio or the budget is not a fraction.
    pub fn next_requested_raising_ratio(
        &self,
        inputs: &[f64],
        request: &NextRequestedRaisingRatio,
    ) -> Result<f64, Refusal> {
        if !request.device_runs {
            return Ok(0.0);
        }
        let mut requested_ratio = 1.0;
        if self.runs_fractions() {
            requested_ratio = StartOfStepPartLoadRule::raising_ratio(&RaisingRatio {
                actual_ratio: self.actual_ratio(inputs)?,
                end_temperature_in_celsius: self.end_temperature.value(inputs),
                end_temperature_without_circuit_in_celsius: self.end_temperature_without_circuit.value(inputs),
                target_temperature_in_celsius: request.target_temperature_in_celsius,
            })?;
        }
        let budget = PartLoadRule::validated_ratio(request.budget, BUDGET_NAME)?;
        Ok(py_min(requested_ratio, budget))
    }

    /// `publish_held`: in a forced pass above the threshold with a wired store, publish the actual ratio.
    ///
    /// # Errors
    /// A `ValueError` refusal when the actual ratio lies outside [0, 1] or is NaN.
    pub fn publish_held(&self, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if self.runs_fractions() {
            outputs.set(self.requested_ratio, self.actual_ratio(inputs)?);
        }
        Ok(())
    }

    /// `actual_ratio`: return the ratio the device reports it ran with, validated with the input's full name.
    ///
    /// # Errors
    /// A `ValueError` refusal when the ratio lies outside [0, 1] or is NaN.
    pub fn actual_ratio(&self, inputs: &[f64]) -> Result<f64, Refusal> {
        PartLoadRule::validated_ratio(self.actual_ratio.value(inputs), &self.actual_ratio_name)
    }
}
