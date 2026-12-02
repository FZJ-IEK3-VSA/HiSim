//! HiSim's fixed-point timestep loop in plain Rust, without a dependency on Python.
//!
//! Python builds a [`LoopPlan`] once and hands it to [`Loop`]. The loop owns the step values as one vector of
//! `f64`s, saves every component's state in the order added, evaluates each pass in the plan's evaluation order and
//! calls a component either through [`CallbackComponent`] or through a native [`hisim_component::Component`]. Callback and
//! hook errors are generic, so a Python exception travels through the loop unchanged; the loop's own failures are
//! [`Refusal`]s, which the Python crate raises as `ValueError`s.
//!
//! The modules:
//! - [`plan`]: the JSON loop plan and its validation;
//! - [`native`]: the object-safe twin wrapper, the twin registry and a native component's gather/scatter;
//! - [`engine`]: the callback and hook traits, the loop and its result and error types.

pub mod engine;
pub mod native;
pub mod plan;

pub use engine::{CallbackComponent, Loop, LoopError, LoopHooks, LoopOutput, Progress, PROGRESS_INTERVAL_IN_SECONDS};
pub use hisim_component::{Refusal, Step};
pub use native::{NativeComponent, PostprocessingCode, TwinObject, TwinRegistry, TwinSpec};
pub use plan::{parse_plan, ComponentPlan, LoopPlan, NativePlan};

/// The names of the twins this loop runs natively, for the engine module's `native_twins()`.
///
/// A fresh registry answers, so the list and the constructors the loop uses cannot drift apart.
pub fn native_twins() -> Vec<&'static str> {
    TwinRegistry::standard().names().collect()
}

#[cfg(test)]
mod tests;
