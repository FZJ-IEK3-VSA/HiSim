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
//! committed. `ExplicitStateController.__init__` sets both references to the controller's `initial_state()`, which a
//! whole component derives from its configuration; no prepared snapshot or `state_types` crosses the boundary.
//! `get_state` and `set_state` list and set the record's fields under their dotted paths for debugging.

use crate::refusal::Refusal;
use crate::state::StateRecord;
use crate::{Outputs, StateValue, Step};

/// `ControllerStateT`: the interface a controller fills in under Python's `ExplicitStateController`.
pub trait Controller {
    /// The `NamedTuple` that is the controller's whole memory.
    type State: StateRecord;

    /// `initial_state`: return the state before the first step, as the component's `__init__` sets it.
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

/// `hisim/explicit_state_controller.py`'s `ExplicitStateController`: two references to one state record, and
/// Python's lifecycle that moves between them.
#[derive(Debug, Clone, PartialEq)]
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

    /// `hisim/explicit_state_controller.py`'s `ExplicitStateController.__init__`: set both references to the
    /// controller's `initial_state()`.
    ///
    /// Python assigns the same immutable record twice, so a snapshot lists it only under the first reference; the
    /// Rust pair copies it, and each reference names its fields under its own prefix when debugging asks.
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

    /// Both references under Python's snapshot paths, each field in its Python kind.
    pub fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * S::FIELDS.len());
        self.push_entries(&mut entries);
        entries
    }

    /// Append both references under Python's snapshot paths.
    pub fn push_entries(&self, entries: &mut Vec<(String, StateValue)>) {
        self.state_at_step_start.push_entries(Self::START_PREFIX, entries);
        self.state_of_last_free_pass.push_entries(Self::LAST_FREE_PREFIX, entries);
    }

    /// Set one snapshot path; a path outside the two references is ignored, as the twin contract says.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    pub fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.set(path, value)?;
        Ok(())
    }

    /// Set one state value by its dotted path; `Ok(false)` for a path this controller does not model.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    pub fn set(&mut self, path: &str, value: &StateValue) -> Result<bool, Refusal> {
        if let Some(name) = path.strip_prefix(Self::START_PREFIX) {
            return self.state_at_step_start.set_field(name, value, path);
        }
        if let Some(name) = path.strip_prefix(Self::LAST_FREE_PREFIX) {
            return self.state_of_last_free_pass.set_field(name, value, path);
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use std::cell::Cell;

    use super::*;

    crate::state_record! {
        /// One integer field of an example controller's `NamedTuple`.
        struct ExampleState {
            /// The decision's number.
            decision: i64,
        }
    }

    /// A controller whose decisions are numbered, so a test sees which state a pass published.
    struct CountingController {
        decisions: Cell<i64>,
        published: Cell<i64>,
    }

    impl Controller for CountingController {
        type State = ExampleState;

        fn initial_state(&self) -> Self::State {
            ExampleState { decision: 10 }
        }

        fn decide(&self, _step: Step, _inputs: &[f64], state: &Self::State) -> Result<Self::State, Refusal> {
            self.decisions.set(self.decisions.get() + 1);
            Ok(ExampleState { decision: state.decision + 1 })
        }

        fn publish(&self, _inputs: &[f64], _outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
            self.published.set(state.decision);
            Ok(())
        }
    }

    fn controller() -> (ExplicitStateController<ExampleState>, CountingController, Outputs) {
        let mut state = ExplicitStateController::from_initial_state(ExampleState { decision: 10 });
        state.state_of_last_free_pass = ExampleState { decision: 20 };
        let logic = CountingController { decisions: Cell::new(0), published: Cell::new(-1) };
        (state, logic, Outputs::new(1))
    }

    /// A forced pass must not decide and must publish the last free decision, not the step-start state.
    #[test]
    fn a_forced_pass_republishes_the_last_free_decision() {
        let (mut state, logic, mut outputs) = controller();
        state.i_simulate(&logic, Step { timestep: 0, force_convergence: true }, &[], &mut outputs).expect("publishes");
        assert_eq!(logic.decisions.get(), 0);
        assert_eq!(logic.published.get(), 20);
        assert_eq!(state.state_at_step_start.decision, 10);
        assert_eq!(state.state_of_last_free_pass.decision, 20);
    }

    /// Repeated free passes decide from the step-start state; restore changes nothing; save commits the last decision.
    #[test]
    fn free_passes_decide_from_the_step_start_and_save_commits_them() {
        let (mut state, logic, mut outputs) = controller();
        for _ in 0..3 {
            state.i_restore_state();
            state
                .i_simulate(&logic, Step { timestep: 0, force_convergence: false }, &[], &mut outputs)
                .expect("decides");
        }
        assert_eq!(logic.decisions.get(), 3);
        assert_eq!(logic.published.get(), 11);
        assert_eq!(state.state_at_step_start.decision, 10);
        state.i_save_state();
        assert_eq!(state.state_at_step_start.decision, 11);

        // A step forced from its first pass republishes the decision the step before committed.
        state.i_restore_state();
        state.i_simulate(&logic, Step { timestep: 1, force_convergence: true }, &[], &mut outputs).expect("publishes");
        assert_eq!(logic.decisions.get(), 3);
        assert_eq!(logic.published.get(), 11);
    }

    /// Both references keep Python's dotted paths and kinds, and a path outside them is ignored.
    #[test]
    fn get_state_and_set_state_follow_the_two_references() {
        let (mut state, _logic, _outputs) = controller();
        let entries = state.get_state();
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].0, "state_at_step_start.decision");
        assert_eq!(entries[0].1, StateValue::Int(10));
        assert_eq!(entries[1].0, "state_of_last_free_pass.decision");
        assert_eq!(entries[1].1, StateValue::Int(20));
        state.set_state("state_at_step_start.decision", &StateValue::Int(7)).expect("an int fits");
        state.set_state("no.such.path", &StateValue::Int(8)).expect("unknown paths are ignored");
        assert_eq!(state.state_at_step_start.decision, 7);
        assert!(state.set("state_at_step_start.decision", &StateValue::Float(0.5)).is_err());
    }
}
