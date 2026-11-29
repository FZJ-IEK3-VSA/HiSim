//! The lifecycle of an `ExplicitStateController`, mirroring `hisim/explicit_state_controller.py`.
//!
//! An explicit-state controller keeps its whole memory in one immutable record held by two references:
//! [`ExplicitStateController::state_at_step_start`], the state every unforced pass decides from, and
//! [`ExplicitStateController::state_of_last_free_pass`], the state the last unforced pass decided. A forced pass
//! decides nothing and republishes the last free decision; `i_save_state` commits it as the next step's start state,
//! and `i_restore_state` does nothing. The controller supplies [`ControllerLogic::decide`] and
//! [`ControllerLogic::publish`] only; [`ControllerLogic::publish_forced`] has the base class's default, which
//! publishes.
//!
//! `__init__` is [`ExplicitStateController::new`]: both references begin at the record the whole component derives
//! from its configuration, not from a prepared snapshot. The records are listed and set by dotted path through
//! [`StateRecord`], so `get_state` and `set_state` stay comparable with Python's for debugging. This module is the
//! hot-water controller's copy: the space-heating controller has its own.

use hisim_twin::{Outputs, Refusal, StateRecord, StateValue, Step};

/// The snapshot path prefix of the state every unforced pass decides from.
pub const STATE_AT_STEP_START_PREFIX: &str = "state_at_step_start.";
/// The snapshot path prefix of the state the last unforced pass decided.
pub const STATE_OF_LAST_FREE_PASS_PREFIX: &str = "state_of_last_free_pass.";

/// What a controller implements; the base class owns the lifecycle around it.
pub trait ControllerLogic<S> {
    /// `decide`: return the next state from the state at the start of the step and this pass's inputs.
    fn decide(&self, step: Step, inputs: &[f64], state: &S) -> S;

    /// `publish`: write the outputs that belong to `state`.
    fn publish(&self, outputs: &mut Outputs, state: &S);

    /// `publish_forced`: write the outputs of a forced pass; by default exactly [`Self::publish`]'s.
    fn publish_forced(&self, outputs: &mut Outputs, state: &S) {
        self.publish(outputs, state);
    }
}

/// `ExplicitStateController`: the two references an explicit-state controller keeps to its one state record.
#[derive(Debug, Clone, PartialEq)]
pub struct ExplicitStateController<S> {
    /// `state_at_step_start`: the state every unforced pass of the current step decides from.
    pub state_at_step_start: S,
    /// `state_of_last_free_pass`: the state the last unforced pass decided, which a forced pass republishes.
    pub state_of_last_free_pass: S,
}

impl<S: Clone> ExplicitStateController<S> {
    /// `__init__`: set both references to `initial_state`.
    pub fn new(initial_state: S) -> Self {
        Self { state_at_step_start: initial_state.clone(), state_of_last_free_pass: initial_state }
    }

    /// `i_simulate`: decide from the state at the start of the step and publish, or republish in a forced pass.
    pub fn i_simulate<C: ControllerLogic<S>>(
        &mut self,
        controller: &C,
        step: Step,
        inputs: &[f64],
        outputs: &mut Outputs,
    ) {
        if step.force_convergence {
            controller.publish_forced(outputs, &self.state_of_last_free_pass);
        } else {
            self.state_of_last_free_pass = controller.decide(step, inputs, &self.state_at_step_start);
            controller.publish(outputs, &self.state_of_last_free_pass);
        }
    }

    /// `i_save_state`: commit the state of the last unforced pass as the state the new step starts from.
    pub fn i_save_state(&mut self) {
        self.state_at_step_start = self.state_of_last_free_pass.clone();
    }

    /// `i_restore_state`: do nothing, since no pass changes the state at the start of the step.
    pub fn i_restore_state(&self) {}
}

impl<S: StateRecord> ExplicitStateController<S> {
    /// Append both references under the snapshot's dotted paths.
    pub fn push_entries(&self, entries: &mut Vec<(String, StateValue)>) {
        self.state_at_step_start.push_entries(STATE_AT_STEP_START_PREFIX, entries);
        self.state_of_last_free_pass.push_entries(STATE_OF_LAST_FREE_PASS_PREFIX, entries);
    }

    /// Set one state value by its dotted path; `Ok(false)` for a path this controller does not model.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    pub fn set(&mut self, path: &str, value: &StateValue) -> Result<bool, Refusal> {
        if let Some(name) = path.strip_prefix(STATE_AT_STEP_START_PREFIX) {
            return self.state_at_step_start.set_field(name, value, path);
        }
        if let Some(name) = path.strip_prefix(STATE_OF_LAST_FREE_PASS_PREFIX) {
            return self.state_of_last_free_pass.set_field(name, value, path);
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use std::cell::Cell;

    use super::*;

    /// A controller whose decisions are numbered, so a test sees which state a pass published.
    struct CountingController {
        decisions: Cell<i64>,
        published: Cell<i64>,
    }

    impl ControllerLogic<i64> for CountingController {
        fn decide(&self, _step: Step, _inputs: &[f64], state: &i64) -> i64 {
            self.decisions.set(self.decisions.get() + 1);
            state + 1
        }

        fn publish(&self, _outputs: &mut Outputs, state: &i64) {
            self.published.set(*state);
        }
    }

    fn controller() -> (ExplicitStateController<i64>, CountingController, Outputs) {
        let mut state = ExplicitStateController::new(10);
        state.state_of_last_free_pass = 20;
        let logic = CountingController { decisions: Cell::new(0), published: Cell::new(-1) };
        (state, logic, Outputs::new(1))
    }

    /// A forced pass must not decide and must publish the last free decision, not the step-start state.
    #[test]
    fn a_forced_pass_republishes_the_last_free_decision() {
        let (mut state, logic, mut outputs) = controller();
        state.i_simulate(&logic, Step { timestep: 0, force_convergence: true }, &[], &mut outputs);
        assert_eq!(logic.decisions.get(), 0);
        assert_eq!(logic.published.get(), 20);
        assert_eq!(state.state_at_step_start, 10);
        assert_eq!(state.state_of_last_free_pass, 20);
    }

    /// Repeated free passes decide from the step-start state; restore changes nothing; save commits the last decision.
    #[test]
    fn free_passes_decide_from_the_step_start_and_save_commits_them() {
        let (mut state, logic, mut outputs) = controller();
        for _ in 0..3 {
            state.i_restore_state();
            state.i_simulate(&logic, Step { timestep: 0, force_convergence: false }, &[], &mut outputs);
        }
        assert_eq!(logic.decisions.get(), 3);
        assert_eq!(logic.published.get(), 11);
        assert_eq!(state.state_at_step_start, 10);
        state.i_save_state();
        assert_eq!(state.state_at_step_start, 11);

        // A step forced from its first pass republishes the decision the step before committed.
        state.i_restore_state();
        state.i_simulate(&logic, Step { timestep: 1, force_convergence: true }, &[], &mut outputs);
        assert_eq!(logic.decisions.get(), 3);
        assert_eq!(logic.published.get(), 11);
    }
}
