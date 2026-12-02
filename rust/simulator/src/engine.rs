//! The generic fixed-point loop and the traits through which it calls components and hooks.
//!
//! [`Loop`] owns a validated [`LoopPlan`], one runner per component and the hooks. Its caller chooses both the error
//! type `E` and a context `X`: the Python crate uses `PyErr` and a `Python` token, so an exception a callback or a
//! hook raises leaves as the same Python exception; a test can use its own error and an empty context. The context
//! is passed by reference to every call, and the GIL stays held for the whole run in the Python crate.

use std::error::Error;
use std::fmt;
use std::mem::swap;
use std::time::{Duration, Instant};

use hisim_component::{Refusal, Step};

use crate::native::{NativeComponent, TwinRegistry};
use crate::plan::LoopPlan;

/// Wall time between two progress messages, in s (`Simulator.run_timestep_loop`).
pub const PROGRESS_INTERVAL_IN_SECONDS: u64 = 5;

/// One progress message, after a time step has been written to the result.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Progress {
    /// The index of the step just finished.
    pub step: usize,
    /// The passes of the steps since the last progress message.
    pub passes: i64,
    /// The index of the step of the last progress message, 0 before the first one.
    pub last_step: usize,
    /// Whether convergence was forced in the step just finished.
    pub force_convergence: bool,
}

/// The result of a whole run: native-endian row-major `f64` bytes and one pass count per step.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LoopOutput {
    /// `timesteps * number_of_values * 8` bytes, in the plan's slot order.
    pub data: Vec<u8>,
    /// The number of passes of each time step.
    pub pass_counts: Vec<i64>,
}

/// An error of a run, with callback, hook and signal errors kept as the caller's own `E`.
#[derive(Debug, PartialEq, Eq)]
pub enum LoopError<E> {
    /// A native twin's refusal or a loop error, raised as a Python `ValueError` by the Python crate.
    Refusal(Refusal),
    /// An error a callback component raised.
    Callback(E),
    /// An error a hook raised.
    Hook(E),
    /// A pending Python signal, such as Ctrl-C, found at the start of a step.
    Signal(E),
    /// The pass-limit hook returned instead of raising, which the Python loop turns into a `RuntimeError`.
    PassLimitReturned(i64),
}

impl<E: fmt::Display> fmt::Display for LoopError<E> {
    /// Describe the failure, naming the kind of call and the time step where the loop knows it.
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Refusal(refusal) => write!(formatter, "{refusal}"),
            Self::Callback(error) => write!(formatter, "a callback component failed: {error}"),
            Self::Hook(error) => write!(formatter, "a loop hook failed: {error}"),
            Self::Signal(error) => write!(formatter, "a Python signal failed: {error}"),
            Self::PassLimitReturned(timestep) => {
                write!(formatter, "hooks.pass_limit returned at time step {timestep} instead of raising")
            }
        }
    }
}

impl<E: fmt::Debug + fmt::Display> Error for LoopError<E> {}

/// A component the loop calls back into, once per pass, against a value store of its own.
///
/// The loop writes the gathered slots, restores the state, simulates and then reads the output slots back. All five
/// methods receive the caller's context; the Python crate uses it to reach the GIL without re-acquiring it.
pub trait CallbackComponent<X, E> {
    /// Write the gathered slots of the current values into the callback's own value store.
    ///
    /// # Errors
    /// The caller's error if the store cannot be written.
    fn gather(&mut self, context: &X, values: &[f64]) -> Result<(), E>;

    /// Restore the state saved at the start of the time step.
    ///
    /// # Errors
    /// The caller's error if the callback raises.
    fn restore_state(&mut self, context: &X) -> Result<(), E>;

    /// Run one `i_simulate` with the gathered values.
    ///
    /// # Errors
    /// The caller's error if the callback raises.
    fn simulate(&mut self, context: &X, step: Step) -> Result<(), E>;

    /// Read the component's output slots from its own value store into the current values.
    ///
    /// # Errors
    /// The caller's error if an output slot cannot be read as a number.
    fn scatter(&mut self, context: &X, values: &mut [f64]) -> Result<(), E>;

    /// Save the component's state at the start of a time step.
    ///
    /// # Errors
    /// The caller's error if the callback raises.
    fn save_state(&mut self, context: &X) -> Result<(), E>;
}

/// What the loop asks the simulator for: signals, progress, the pass-limit error and the end-of-step checks.
///
/// The defaults do nothing, so a fake loop can implement only the hooks a test observes.
pub trait LoopHooks<X, E> {
    /// Check for a pending signal once per step; the Python crate calls `Python::check_signals`.
    ///
    /// # Errors
    /// The caller's error if a signal handler raises.
    fn check_signals(&mut self, _context: &X, _timestep: i64) -> Result<(), E> {
        Ok(())
    }

    /// Report progress after a step when more than five seconds passed since the last message.
    ///
    /// # Errors
    /// The caller's error if the hook raises.
    fn progress(&mut self, _context: &X, _progress: Progress) -> Result<(), E> {
        Ok(())
    }

    /// Raise the simulator's error for a step that exceeded the pass limit.
    ///
    /// # Errors
    /// The caller's error; a hook that returns makes the loop raise its own pass-limit error instead.
    fn pass_limit(&mut self, _context: &X, _timestep: i64, _current: &[f64], _previous: &[f64]) -> Result<(), E> {
        Ok(())
    }

    /// Check the converged row once per step, with every component's `i_doublecheck`.
    ///
    /// # Errors
    /// The caller's error if the hook raises.
    fn doublecheck(&mut self, _context: &X, _timestep: i64, _row: &[f64]) -> Result<(), E> {
        Ok(())
    }
}

/// One component's runner: either a callback supplied by the caller or a native twin built from the plan.
enum Runner<C> {
    /// A component called back once per pass.
    Callback(C),
    /// A twin the loop calls without crossing into Python, boxed so a callback's runner stays small.
    Native(Box<NativeComponent>),
}

/// The loop over every time step of a validated plan.
pub struct Loop<C, H> {
    /// The plan, with its pass limits, slot lists and evaluation order.
    plan: LoopPlan,
    /// One runner per component, in the order added.
    runners: Vec<Runner<C>>,
    /// The simulator's hooks.
    hooks: H,
}

/// The result of one time step, before the loop writes its row and decides about progress.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct StepResult {
    /// The pass counter after its last pass grew.
    passes: i64,
    /// The force flag after the last pass's end, even when no further pass uses it.
    force_convergence: bool,
}

impl<C, H> Loop<C, H> {
    /// Build a loop from its plan, one optional callback per component and the hooks.
    ///
    /// A callback must be present exactly when the plan does not run that component natively. Native twins are
    /// constructed here, once, from their hand-overs in the plan.
    ///
    /// # Errors
    /// A `ValueError` refusal if the plan is invalid, the callback list does not fit it, a native twin is unknown,
    /// or a twin refuses its hand-over.
    pub fn new(plan: LoopPlan, callbacks: Vec<Option<C>>, hooks: H) -> Result<Self, Refusal> {
        let registry = TwinRegistry::standard();
        plan.validate(&registry)?;
        if callbacks.len() != plan.components.len() {
            return Err(Refusal::value_error(format!(
                "The plan has {} components, the loop was given {}.",
                plan.components.len(),
                callbacks.len()
            )));
        }
        let mut runners = Vec::with_capacity(plan.components.len());
        for (entry, callback) in plan.components.iter().zip(callbacks) {
            let runner = match (&entry.native, callback) {
                (None, Some(callback)) => Runner::Callback(callback),
                (Some(native), None) => {
                    let spec = registry.spec(&native.twin)?;
                    let twin = registry.construct(&native.twin, &native.handover)?;
                    Runner::Native(Box::new(NativeComponent::new(
                        spec,
                        twin,
                        &native.handover,
                        entry.input_sources.clone(),
                        entry.output_slots.clone(),
                    )?))
                }
                _ => {
                    return Err(Refusal::value_error(format!(
                        "The component {} must be given as a callback exactly when the plan does not run it natively.",
                        entry.name
                    )))
                }
            };
            runners.push(runner);
        }
        Ok(Self { plan, runners, hooks })
    }

    /// Hand the loop's native components back after a run, in the order they were added.
    ///
    /// Python's post-processing reads the very components the simulator stepped: their state is the last converged
    /// state and their configuration is the object the cost methods write to. Callbacks are not handed back.
    #[must_use]
    pub fn native_components_after_run(self) -> Vec<NativeComponent> {
        self.runners
            .into_iter()
            .filter_map(|runner| match runner {
                Runner::Native(component) => Some(*component),
                Runner::Callback(_) => None,
            })
            .collect()
    }

    /// Run every time step and return the rows as bytes and the pass counts as integers.
    ///
    /// # Errors
    /// A [`LoopError`] carrying a callback's, hook's or signal's own error unchanged, a native twin's refusal, or
    /// the loop's error when a pass-limit hook returns.
    pub fn run<E, X>(&mut self, context: &X) -> Result<LoopOutput, LoopError<E>>
    where
        C: CallbackComponent<X, E>,
        H: LoopHooks<X, E>,
    {
        let mut data = Vec::with_capacity(self.plan.row_byte_length().map_err(LoopError::Refusal)?);
        let mut pass_counts = Vec::with_capacity(self.plan.timesteps);
        let mut converged_before = vec![0.0; self.plan.number_of_values];
        let mut values = vec![0.0; self.plan.number_of_values];
        let mut previous = vec![0.0; self.plan.number_of_values];
        let mut last_message = Instant::now();
        let mut last_step = 0usize;
        let mut passes_since_message = 0i64;
        for step in 0..self.plan.timesteps {
            let timestep = i64::try_from(step).map_err(|_| {
                LoopError::Refusal(Refusal::value_error(format!(
                    "The time step {step} is outside the engine's integer range."
                )))
            })?;
            self.hooks.check_signals(context, timestep).map_err(LoopError::Signal)?;
            let result = self.step(timestep, context, &converged_before, &mut values, &mut previous)?;
            for &value in &values {
                data.extend_from_slice(&value.to_ne_bytes());
            }
            pass_counts.push(result.passes);
            swap(&mut values, &mut converged_before);
            passes_since_message = passes_since_message.checked_add(result.passes).ok_or_else(|| {
                LoopError::Refusal(Refusal::value_error(
                    "The passes since the last progress message overflowed.".to_string(),
                ))
            })?;
            if last_message.elapsed() > Duration::from_secs(PROGRESS_INTERVAL_IN_SECONDS) && step != 0 {
                let progress = Progress {
                    step,
                    passes: passes_since_message,
                    last_step,
                    force_convergence: result.force_convergence,
                };
                self.hooks.progress(context, progress).map_err(LoopError::Hook)?;
                last_message = Instant::now();
                last_step = step;
                passes_since_message = 0;
            }
        }
        Ok(LoopOutput { data, pass_counts })
    }

    /// Run one time step from the row the step before converged to.
    ///
    /// # Errors
    /// A [`LoopError`] if a callback, hook or native twin fails, or if the pass-limit hook returns.
    fn step<E, X>(
        &mut self,
        timestep: i64,
        context: &X,
        converged_before: &[f64],
        values: &mut [f64],
        previous: &mut [f64],
    ) -> Result<StepResult, LoopError<E>>
    where
        C: CallbackComponent<X, E>,
        H: LoopHooks<X, E>,
    {
        self.save_states(context)?;
        values.copy_from_slice(converged_before);
        previous.copy_from_slice(converged_before);
        let mut passes = 0i64;
        let mut force_convergence = false;
        loop {
            self.pass(timestep, context, values, force_convergence)?;
            let converged = self.is_converged(values, previous);
            if passes > self.plan.forced_after_passes {
                force_convergence = true;
            }
            if passes > self.plan.maximum_passes {
                self.hooks.pass_limit(context, timestep, values, previous).map_err(LoopError::Hook)?;
                return Err(LoopError::PassLimitReturned(timestep));
            }
            previous.copy_from_slice(values);
            passes = passes.checked_add(1).ok_or_else(|| {
                LoopError::Refusal(Refusal::value_error(format!(
                    "The pass counter of time step {timestep} overflowed."
                )))
            })?;
            if converged {
                break;
            }
        }
        self.hooks.doublecheck(context, timestep, values).map_err(LoopError::Hook)?;
        Ok(StepResult { passes, force_convergence })
    }

    /// Save every component's state in the order added.
    ///
    /// # Errors
    /// A [`LoopError::Callback`] if a callback raises.
    fn save_states<E, X>(&mut self, context: &X) -> Result<(), LoopError<E>>
    where
        C: CallbackComponent<X, E>,
    {
        for runner in &mut self.runners {
            match runner {
                Runner::Callback(callback) => callback.save_state(context).map_err(LoopError::Callback)?,
                Runner::Native(native) => native.save_state(),
            }
        }
        Ok(())
    }

    /// Evaluate one pass in the plan's evaluation order.
    ///
    /// # Errors
    /// A [`LoopError`] if one of the calls fails.
    fn pass<E, X>(&mut self, timestep: i64, context: &X, values: &mut [f64], force: bool) -> Result<(), LoopError<E>>
    where
        C: CallbackComponent<X, E>,
        H: LoopHooks<X, E>,
    {
        let step = Step { timestep, force_convergence: force };
        for index in 0..self.plan.evaluation_order.len() {
            let position = self.plan.evaluation_order[index];
            self.call(position, context, step, values)?;
        }
        Ok(())
    }

    /// Call one component: gather, restore, simulate and scatter for a callback; restore and step for a twin.
    ///
    /// # Errors
    /// A [`LoopError`] if the callback or the twin fails.
    fn call<E, X>(&mut self, position: usize, context: &X, step: Step, values: &mut [f64]) -> Result<(), LoopError<E>>
    where
        C: CallbackComponent<X, E>,
    {
        match &mut self.runners[position] {
            Runner::Callback(callback) => {
                callback.gather(context, values).map_err(LoopError::Callback)?;
                callback.restore_state(context).map_err(LoopError::Callback)?;
                callback.simulate(context, step).map_err(LoopError::Callback)?;
                callback.scatter(context, values).map_err(LoopError::Callback)?;
            }
            Runner::Native(native) => native.call(step, values).map_err(LoopError::Refusal)?,
        }
        Ok(())
    }

    /// Python's convergence test: `abs(previous - current) > threshold` for no slot, so a NaN counts as converged.
    fn is_converged(&self, values: &[f64], previous: &[f64]) -> bool {
        !previous.iter().zip(values).any(|(&before, &now)| (before - now).abs() > self.plan.convergence_threshold)
    }
}
