//! The loop plan Python hands the engine once, deserialized from strict JSON and validated before a run.
//!
//! A slot is a position in the step's flat value vector. Each component keeps its output slots and the slots its
//! inputs read; an unconnected input is `null` and contributes no gathered slot. Only the plan's evaluation order
//! changes which component runs first in a pass: state is saved in the order the components were added.

use std::collections::BTreeSet;
use std::mem::size_of;

use hisim_component::{Handover, Refusal};
use serde::Deserialize;

use crate::native::TwinRegistry;

/// One component of a plan that the loop runs as a native twin, with the twin's hand-over as JSON.
#[derive(Debug, Clone, Deserialize)]
pub struct NativePlan {
    /// The registered name of the twin, such as `heat_pump`.
    pub twin: String,
    /// The hand-over the twin was built from, in the shape of `hisim_component::Handover`.
    pub handover: Handover,
}

/// One component of a plan, in the order it was added to the simulator.
#[derive(Debug, Clone, Deserialize)]
pub struct ComponentPlan {
    /// The component's name, used in construction errors.
    pub name: String,
    /// The component's kind base class's name; the loop does not branch on it.
    pub kind: String,
    /// The slots of the component's outputs, in the order it declares them.
    pub output_slots: Vec<usize>,
    /// The slot each input reads, in the order it declares them; `None` for an unconnected input.
    pub input_sources: Vec<Option<usize>>,
    /// The twin's name and hand-over when the loop runs this component natively, `None` for a callback.
    pub native: Option<NativePlan>,
}

impl ComponentPlan {
    /// The slots a callback reads: connected input sources and its own output slots, ascending and without repeats.
    ///
    /// A native component does not use this list: it gathers its inputs in their declared order instead.
    pub fn gathered_slots(&self) -> Vec<usize> {
        let mut slots = BTreeSet::new();
        slots.extend(self.output_slots.iter().copied());
        slots.extend(self.input_sources.iter().flatten().copied());
        slots.into_iter().collect()
    }

    /// Check this component's slots and, for a native one, its twin and hand-over against the plan.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the component if a slot is outside the plan, the native twin is not
    /// registered, the hand-over's inputs disagree, or its ports do not match the plan's input and output lists.
    pub fn validate(&self, position: usize, number_of_values: usize, registry: &TwinRegistry) -> Result<(), Refusal> {
        for &slot in &self.output_slots {
            if slot >= number_of_values {
                return Err(Refusal::value_error(format!(
                    "The output slot {slot} of component {} at position {position} is outside 0..{number_of_values}.",
                    self.name
                )));
            }
        }
        for &slot in self.input_sources.iter().flatten() {
            if slot >= number_of_values {
                return Err(Refusal::value_error(format!(
                    "The input slot {slot} of component {} at position {position} is outside 0..{number_of_values}.",
                    self.name
                )));
            }
        }
        let Some(native) = &self.native else {
            return Ok(());
        };
        if !registry.contains(&native.twin) {
            return Err(Refusal::value_error(format!(
                "The plan names the native twin {} for component {}, which is not registered; registered: {:?}.",
                native.twin,
                self.name,
                registry.names().collect::<Vec<_>>()
            )));
        }
        let handover = &native.handover;
        if handover.connected_inputs.len() != handover.input_names.len() {
            return Err(Refusal::value_error(format!(
                "The hand-over of component {} names {} inputs but says for {} whether they are connected.",
                self.name,
                handover.input_names.len(),
                handover.connected_inputs.len()
            )));
        }
        if self.input_sources.len() != handover.input_names.len() {
            return Err(Refusal::value_error(format!(
                "Component {} has {} input sources, its native twin's hand-over names {} inputs.",
                self.name,
                self.input_sources.len(),
                handover.input_names.len()
            )));
        }
        if self.output_slots.len() != handover.output_names.len() {
            return Err(Refusal::value_error(format!(
                "Component {} has {} output slots, its native twin's hand-over names {} outputs.",
                self.name,
                self.output_slots.len(),
                handover.output_names.len()
            )));
        }
        Ok(())
    }
}

/// Everything the loop needs for a whole run, deserialized from the plan's JSON.
#[derive(Debug, Clone, Deserialize)]
pub struct LoopPlan {
    /// One value per output of the run.
    pub number_of_values: usize,
    /// How many time steps the loop runs.
    pub timesteps: usize,
    /// The simulation's step length, in s; kept in the plan as Python writes it.
    pub seconds_per_timestep: i64,
    /// The pass counter above which the loop asks the simulator for its pass-limit error.
    pub maximum_passes: i64,
    /// How far a value may move in one pass and still count as converged.
    pub convergence_threshold: f64,
    /// The pass counter above which convergence is forced from the next pass on.
    pub forced_after_passes: i64,
    /// Positions of the components in the order one pass evaluates them.
    pub evaluation_order: Vec<usize>,
    /// The components in the order added, which is the order of `save_state` and `doublecheck`.
    pub components: Vec<ComponentPlan>,
}

impl LoopPlan {
    /// The slots every callback component reads, precomputed once in the order the components were added.
    pub fn gathered_slots(&self) -> Vec<Vec<usize>> {
        self.components.iter().map(ComponentPlan::gathered_slots).collect()
    }

    /// The number of bytes of the run's row-major native-endian `f64` result.
    ///
    /// # Errors
    /// A `ValueError` refusal if the plan's dimensions or the run's byte count overflow a `usize`.
    pub fn row_byte_length(&self) -> Result<usize, Refusal> {
        if i64::try_from(self.timesteps).is_err() || i64::try_from(self.number_of_values).is_err() {
            return Err(Refusal::value_error(format!(
                "The plan's {} steps of {} values exceed the engine's integer range.",
                self.timesteps, self.number_of_values
            )));
        }
        self.timesteps
            .checked_mul(self.number_of_values)
            .and_then(|values| values.checked_mul(size_of::<f64>()))
            .ok_or_else(|| {
                Refusal::value_error(format!(
                    "The plan's {} steps of {} values overflow the result's byte length.",
                    self.timesteps, self.number_of_values
                ))
            })
    }

    /// Check every slot, the evaluation order, the native twins and the plan's dimensions.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the first value that is out of range, the first position that makes the
    /// evaluation order no permutation, or the first native component whose twin or hand-over does not fit.
    pub fn validate(&self, registry: &TwinRegistry) -> Result<(), Refusal> {
        self.row_byte_length()?;
        for (position, component) in self.components.iter().enumerate() {
            component.validate(position, self.number_of_values, registry)?;
        }
        if self.evaluation_order.len() != self.components.len() {
            return Err(Refusal::value_error(format!(
                "The evaluation order has {} positions for {} components.",
                self.evaluation_order.len(),
                self.components.len()
            )));
        }
        let mut seen = vec![false; self.components.len()];
        for &position in &self.evaluation_order {
            match seen.get_mut(position) {
                Some(flag) if !*flag => *flag = true,
                Some(_) => {
                    return Err(Refusal::value_error(format!(
                        "The evaluation order names component {position} more than once."
                    )))
                }
                None => {
                    return Err(Refusal::value_error(format!(
                        "The evaluation order names component {position}, but the plan has {} components.",
                        self.components.len()
                    )))
                }
            }
        }
        Ok(())
    }
}

/// Deserialize a plan's JSON text, requiring every field the loop needs.
///
/// # Errors
/// A `ValueError` refusal if the text is not JSON, lacks a field, or holds a value of the wrong type.
pub fn parse_plan(json: &str) -> Result<LoopPlan, Refusal> {
    serde_json::from_str(json).map_err(|error| Refusal::value_error(format!("The loop plan is not readable: {error}.")))
}
