//! `hisim/part_load.py`: the part of the heat distribution controller that commands a fraction of a coarse step.
//!
//! Only the pieces this controller calls are mirrored: `PartLoadRule.validated_ratio`,
//! `StartOfStepPartLoadRule.lowering_ratio`, and `StartOfStepPartLoadControl`'s `store_is_wired`, `runs_fractions`,
//! `publish_lowering` and `actual_ratio`. A start-of-step store publishes its end temperature without the circuit, so
//! the lowering rule solves the line from that temperature to the end temperature for the largest ratio that keeps
//! the store at or above the floor. The control reads the actual ratio twice where the rule runs - once in
//! `actual_ratio`, once inside `lowering_ratio` - and both checks refuse a ratio outside [0, 1]. The generator's
//! raising rule, the budget and the forced pass's held ratio belong to other controllers and are left alone.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{Handover, InputPort, OutputPort, Outputs, Refusal, SimulationParameters};

use crate::ports::{PartLoadInputs, PartLoadOutputs};
use hisim_component::ComponentInput;

/// The requested ratio of a device that does not run: nothing of the step.
pub const NO_RUN_RATIO: f64 = 0.0;
/// The requested ratio of a device that runs the whole step.
pub const WHOLE_STEP_RATIO: f64 = 1.0;

/// `PartLoadRule`: the pure arithmetic shared by the part-load rules.
#[derive(Debug, Clone, Copy)]
pub struct PartLoadRule;

impl PartLoadRule {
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
}

/// The name `lowering_ratio` gives the actual ratio in its own check.
const LOWERING_RATIO_ACTUAL_NAME: &str = "The start-of-step part-load rule's actual ratio";

/// The keyword-only arguments of `StartOfStepPartLoadRule.lowering_ratio`, all temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct LoweringRatio {
    /// The fraction of the step the circuit ran, from 0 to 1.
    pub actual_ratio: f64,
    /// The store's end temperature in this pass, in °C.
    pub end_temperature_in_celsius: f64,
    /// The store's end temperature without this circuit, in °C.
    pub end_temperature_without_circuit_in_celsius: f64,
    /// The lowest end temperature the circuit may leave the store at, in °C.
    pub floor_temperature_in_celsius: f64,
}

/// `StartOfStepPartLoadRule`: the exact rule for a circuit that lowers a start-of-step store.
#[derive(Debug, Clone, Copy)]
pub struct StartOfStepPartLoadRule;

impl StartOfStepPartLoadRule {
    /// `lowering_ratio`: return the largest requested ratio that keeps the store's end at or above the floor.
    ///
    /// The cases, the first that applies deciding: the store ends at or below the floor without the circuit (0),
    /// the circuit ran nothing or took nothing (1), and otherwise the ratio on the line from the store's end
    /// temperature without the circuit, clamped to [0, 1].
    ///
    /// # Errors
    /// A `ValueError` refusal if the actual ratio lies outside [0, 1] or is NaN.
    pub fn lowering_ratio(request: &LoweringRatio) -> Result<f64, Refusal> {
        let actual_ratio = PartLoadRule::validated_ratio(request.actual_ratio, LOWERING_RATIO_ACTUAL_NAME)?;
        if request.end_temperature_without_circuit_in_celsius <= request.floor_temperature_in_celsius {
            return Ok(NO_RUN_RATIO);
        }
        let fall_in_kelvin = request.end_temperature_without_circuit_in_celsius - request.end_temperature_in_celsius;
        if actual_ratio == 0.0 || fall_in_kelvin <= 0.0 {
            return Ok(WHOLE_STEP_RATIO);
        }
        let allowed_in_kelvin =
            request.end_temperature_without_circuit_in_celsius - request.floor_temperature_in_celsius;
        Ok(py_min(WHOLE_STEP_RATIO, py_max(NO_RUN_RATIO, actual_ratio * allowed_in_kelvin / fall_in_kelvin)))
    }
}

/// `StartOfStepPartLoadControl`: the part of an L1 controller that commands a circuit's requested ratio.
///
/// It keeps no state. `runs_part_load` follows from the run's simulation parameters, whether the buffer's two
/// end-temperature inputs are connected follows from the wiring, and the actual-ratio input's full name follows from
/// the component's name and its port, exactly as Python's `__init__` derives them.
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
    /// `actual_ratio_channel.fullname`: `"<component name> # <field name>"`.
    pub actual_ratio_input_fullname: String,
    /// The name `actual_ratio` gives the ratio in its refusal, derived once from that full name.
    actual_ratio_name: String,
}

impl StartOfStepPartLoadControl {
    /// `StartOfStepPartLoadControl.__init__`: hold the run's part-load switch and declare the four ports.
    ///
    /// `runs_part_load` is `controller.my_simulation_parameters.runs_part_load()`, the three inputs and the output
    /// are added in Python's order, and `ComponentInput` names the actual-ratio input from the component's runtime
    /// name and its field name. The refusal's name keeps Python's `f"{fullname} (actual ratio)"` spelling.
    ///
    /// # Errors
    /// A `ValueError` refusal if a required port is missing from the hand-over.
    pub fn from_handover(handover: &Handover, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        let runs_part_load = parameters.runs_part_load();
        let inputs = PartLoadInputs::bind(handover)?;
        let outputs = PartLoadOutputs::bind(handover)?;
        let fullname = ComponentInput::new(&handover.component_name, inputs.actual_ratio.name).fullname;
        Ok(Self {
            runs_part_load,
            end_temperature: inputs.end_temperature,
            end_temperature_without_circuit: inputs.end_temperature_without_circuit,
            actual_ratio: inputs.actual_ratio,
            requested_ratio: outputs.requested_ratio,
            actual_ratio_name: format!("{fullname} (actual ratio)"),
            actual_ratio_input_fullname: fullname,
        })
    }

    /// The name `StartOfStepPartLoadControl.actual_ratio` gives the ratio in its refusal.
    pub fn actual_ratio_name(&self) -> &str {
        &self.actual_ratio_name
    }

    /// `store_is_wired`: return whether a store feeds both end-temperature inputs.
    pub fn store_is_wired(&self) -> bool {
        self.end_temperature.is_connected() && self.end_temperature_without_circuit.is_connected()
    }

    /// `runs_fractions`: return whether this control sets fractions below 1.
    pub fn runs_fractions(&self) -> bool {
        self.runs_part_load && self.store_is_wired()
    }

    /// `publish_lowering`: publish the requested ratio of a circuit that lowers the store, and return it.
    ///
    /// A circuit that does not run gets 0.0; one that runs whole steps gets 1.0. Above the threshold with a wired
    /// store the ratio comes from [`StartOfStepPartLoadRule::lowering_ratio`] on this pass's temperatures.
    ///
    /// # Errors
    /// A `ValueError` refusal when the rule reads an actual ratio outside [0, 1] or NaN.
    pub fn publish_lowering(
        &self,
        inputs: &[f64],
        outputs: &mut Outputs,
        device_runs: bool,
        floor_temperature_in_celsius: f64,
    ) -> Result<f64, Refusal> {
        let mut requested_ratio = NO_RUN_RATIO;
        if device_runs {
            requested_ratio = WHOLE_STEP_RATIO;
            if self.runs_fractions() {
                requested_ratio = StartOfStepPartLoadRule::lowering_ratio(&LoweringRatio {
                    actual_ratio: self.actual_ratio(inputs)?,
                    end_temperature_in_celsius: self.end_temperature.value(inputs),
                    end_temperature_without_circuit_in_celsius: self.end_temperature_without_circuit.value(inputs),
                    floor_temperature_in_celsius,
                })?;
            }
        }
        outputs.set(self.requested_ratio, requested_ratio);
        Ok(requested_ratio)
    }

    /// `actual_ratio`: return the ratio the circuit reports it ran with, validated with the input's full name.
    ///
    /// # Errors
    /// A `ValueError` refusal when the ratio lies outside [0, 1] or is NaN.
    pub fn actual_ratio(&self, inputs: &[f64]) -> Result<f64, Refusal> {
        PartLoadRule::validated_ratio(self.actual_ratio.value(inputs), &self.actual_ratio_name)
    }
}
