//! `hisim/explicit_state_controller.py`: the lifecycle of a controller whose whole memory is one immutable state.
//!
//! [`ExplicitStateController`] owns `i_simulate`, `i_save_state` and `i_restore_state`; a controller implements
//! [`Controller`] with `initial_state`, `decide`, `publish` and, where a forced pass publishes something else,
//! `publish_forced`. Two references to the record are the whole memory:
//!
//! * `state_at_step_start`, which every unforced pass decides from;
//! * `state_of_last_free_pass`, the state the last unforced pass decided, which a forced pass republishes and the
//!   next save commits.
//!
//! Save and restore are reference assignments in Python, so `i_restore_state` does nothing: no pass changes the
//! state a step starts from. A step forced from its first pass therefore republishes the state the step before
//! committed. The heat distribution controller does not override `publish_forced`, so a forced pass uses `publish`
//! and still reads this pass's inputs for the part-load ratio.
//!
//! `ExplicitStateController.__init__` sets both references to `initial_state()`, which the whole component derives
//! itself; no prepared snapshot crosses the boundary. `get_state` and `set_state` stay for debugging.

use hisim_twin::{Outputs, Refusal, StateRecord, StateValue, Step};

/// `ControllerStateT`: the interface a controller fills in under [`ExplicitStateController`].
pub trait Controller {
    /// The `NamedTuple` that is the controller's whole memory.
    type State: StateRecord;

    /// `initial_state`: return the state before the first step.
    fn initial_state(&self) -> Self::State;

    /// `decide`: return the state of one unforced pass from the step's inputs and the state at the step's start.
    ///
    /// # Errors
    /// A [`Refusal`] wherever the Python `decide` raises.
    fn decide(&self, step: Step, inputs: &[f64], state: &Self::State) -> Result<Self::State, Refusal>;

    /// `publish`: write the outputs that belong to a state.
    ///
    /// # Errors
    /// A [`Refusal`] wherever the Python `publish` raises.
    fn publish(&self, inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal>;

    /// `publish_forced`: write the outputs of a forced pass; by default exactly those of [`Self::publish`].
    ///
    /// # Errors
    /// A [`Refusal`] wherever the Python `publish_forced` raises.
    fn publish_forced(&self, inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
        self.publish(inputs, outputs, state)
    }
}

/// `ExplicitStateController`: two references to one state record, and the lifecycle that moves between them.
#[derive(Debug)]
pub struct ExplicitStateController<S: StateRecord> {
    /// `state_at_step_start`: the state every unforced pass of the current step decides from.
    pub state_at_step_start: S,
    /// `state_of_last_free_pass`: the state a forced pass republishes and the next save commits.
    pub state_of_last_free_pass: S,
}

impl<S: StateRecord> ExplicitStateController<S> {
    /// The snapshot prefix of the committed state.
    pub const START_PREFIX: &'static str = "state_at_step_start.";
    /// The snapshot prefix of the last free pass's state.
    pub const LAST_FREE_PREFIX: &'static str = "state_of_last_free_pass.";

    /// `ExplicitStateController.__init__`: set both references to the controller's `initial_state()`.
    ///
    /// Python assigns the same immutable record twice, so a snapshot lists it only under the first reference; the
    /// Rust pair copies it, and each reference names its two fields under its own prefix when debugging asks.
    pub fn from_initial_state(initial_state: S) -> Self {
        Self { state_at_step_start: initial_state.clone(), state_of_last_free_pass: initial_state }
    }

    /// `i_simulate`: decide from the state at the step's start and publish, or republish the last free decision.
    ///
    /// # Errors
    /// A [`Refusal`] wherever `decide`, `publish` or `publish_forced` refuses.
    pub fn i_simulate<C: Controller<State = S>>(
        &mut self,
        controller: &C,
        step: Step,
        inputs: &[f64],
        outputs: &mut Outputs,
    ) -> Result<(), Refusal> {
        if step.force_convergence {
            controller.publish_forced(inputs, outputs, &self.state_of_last_free_pass)
        } else {
            let state = controller.decide(step, inputs, &self.state_at_step_start)?;
            self.state_of_last_free_pass = state;
            controller.publish(inputs, outputs, &self.state_of_last_free_pass)
        }
    }

    /// `i_save_state`: commit the state of the last unforced pass as the state the new step starts from.
    pub fn i_save_state(&mut self) {
        self.state_at_step_start = self.state_of_last_free_pass.clone();
    }

    /// `i_restore_state`: do nothing, as no pass changes the state a step starts from.
    pub fn i_restore_state(&mut self) {}

    /// Both references under their snapshot paths, each field in its Python kind.
    pub fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * S::FIELDS.len());
        self.state_at_step_start.push_entries(Self::START_PREFIX, &mut entries);
        self.state_of_last_free_pass.push_entries(Self::LAST_FREE_PREFIX, &mut entries);
        entries
    }

    /// Set one snapshot path; a path outside the two references is ignored, as the twin contract says.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    pub fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        if let Some(name) = path.strip_prefix(Self::START_PREFIX) {
            self.state_at_step_start.set_field(name, value, path)?;
        } else if let Some(name) = path.strip_prefix(Self::LAST_FREE_PREFIX) {
            self.state_of_last_free_pass.set_field(name, value, path)?;
        }
        Ok(())
    }
}
