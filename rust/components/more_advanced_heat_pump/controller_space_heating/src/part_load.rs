//! `hisim/part_load.py`: the part of the space-heating controller that commands a fraction of a coarse step.
//!
//! Only the pieces this controller uses are mirrored: `PartLoadRule.aim_temperature_in_celsius` and
//! `PartLoadRule.validated_ratio`, `StartOfStepPartLoadRule.raising_ratio`, and `StartOfStepPartLoadControl`'s
//! `store_is_wired`, `runs_fractions`, `next_requested_raising_ratio`, `publish_held` and `actual_ratio`. The
//! step-mean-store rule and the lowering rule belong to other controllers and are left alone.
//!
//! A start-of-step store publishes its end temperature without the device's circuit, so the raising rule solves the
//! line from that temperature to the end temperature for the ratio that lands at the aim, the middle of the target
//! band. The control reads the actual ratio twice where the rule runs - once in `actual_ratio`, once inside
//! `raising_ratio` - and both checks refuse a ratio outside [0, 1].
//!
//! `StartOfStepPartLoadControl.__init__` is construction from the whole component's interface: `runs_part_load` is
//! the run's `SimulationParameters.runs_part_load()`, whether the store is wired comes from `connected_inputs`, and
//! the refusal's name for the actual ratio is Python's `ComponentInput.fullname`, `"<component name> # <field name>"`.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{ComponentInput, Handover, InputPort, OutputPort, Outputs, Refusal};

use crate::ports::{PartLoadInputs, PartLoadOutputs};

/// `PartLoadRule`: the pure arithmetic shared by the part-load rules.
#[derive(Debug, Clone, Copy)]
pub struct PartLoadRule;

impl PartLoadRule {
    /// `TARGET_BAND_IN_KELVIN`: how far above its target a store may end the step and keep the ratio, in K.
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
        if !(0.0..=1.0).contains(&ratio) {
            return Err(Refusal::value_error(format!(
                "{name}: a part-load ratio is a fraction from 0 to 1, not {}.",
                py_float_repr(ratio)
            )));
        }
        Ok(ratio)
    }
}

/// The name `raising_ratio` gives the actual ratio in its own check.
const RAISING_RATIO_ACTUAL_NAME: &str = "The start-of-step part-load rule's actual ratio";
/// The name `next_requested_raising_ratio` gives its default budget in its check.
const BUDGET_NAME: &str = "The part-load budget";
/// `next_requested_raising_ratio`'s default budget: the whole step, a fraction of 1.
pub const DEFAULT_PART_LOAD_BUDGET: f64 = 1.0;

/// The keyword-only arguments of `StartOfStepPartLoadRule.raising_ratio`, all temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct RaisingRatio {
    /// The fraction of the step the generator ran, from 0 to 1.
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

/// `StartOfStepPartLoadControl`: the part of an L1 controller that commands and holds a requested ratio.
///
/// It keeps no state. Whether the simulation runs part load at all comes from the run's parameters, whether the
/// buffer's two end-temperature inputs are connected comes from the ports as wired, and the full name of the
/// actual-ratio input is built from the component name and that port's field name.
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
    /// `target_channel`; this controller always names a target output, and `publish` checks it as Python does.
    pub target: Option<OutputPort>,
    /// The name `actual_ratio` gives the ratio in its refusal, built once from `ComponentInput.fullname`.
    pub(crate) actual_ratio_name: String,
}

impl StartOfStepPartLoadControl {
    /// `StartOfStepPartLoadControl.__init__`: derive the part-load threshold and the input's full name, then bind
    /// the three inputs and the requested-ratio and target outputs Python declares.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over has no simulation parameters or lacks a required port.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let runs_part_load = handover.parameters()?.runs_part_load();
        let inputs = PartLoadInputs::bind(handover)?;
        let outputs = PartLoadOutputs::bind(handover)?;
        let fullname = ComponentInput::new(&handover.component_name, inputs.actual_ratio.name).fullname;
        Ok(Self {
            runs_part_load,
            end_temperature: inputs.end_temperature,
            end_temperature_without_circuit: inputs.end_temperature_without_circuit,
            actual_ratio: inputs.actual_ratio,
            requested_ratio: outputs.requested_ratio,
            target: outputs.target,
            actual_ratio_name: format!("{fullname} (actual ratio)"),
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
    /// store the ratio comes from [`StartOfStepPartLoadRule::raising_ratio`], capped by the default budget of 1.
    ///
    /// # Errors
    /// A `ValueError` refusal when the rule reads an actual ratio outside [0, 1] or NaN.
    pub fn next_requested_raising_ratio(
        &self,
        inputs: &[f64],
        device_runs: bool,
        target_temperature_in_celsius: f64,
    ) -> Result<f64, Refusal> {
        if !device_runs {
            return Ok(0.0);
        }
        let mut requested_ratio = 1.0;
        if self.runs_fractions() {
            let actual_ratio = self.actual_ratio(inputs)?;
            let end_temperature_in_celsius = self.end_temperature.value(inputs);
            let end_temperature_without_circuit_in_celsius = self.end_temperature_without_circuit.value(inputs);
            requested_ratio = StartOfStepPartLoadRule::raising_ratio(&RaisingRatio {
                actual_ratio,
                end_temperature_in_celsius,
                end_temperature_without_circuit_in_celsius,
                target_temperature_in_celsius,
            })?;
        }
        let budget = PartLoadRule::validated_ratio(DEFAULT_PART_LOAD_BUDGET, BUDGET_NAME)?;
        Ok(py_min(requested_ratio, budget))
    }

    /// `publish_held`: in a forced pass above the threshold, publish the actual ratio on the requested port.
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
