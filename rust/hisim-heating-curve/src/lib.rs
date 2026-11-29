//! HiSim's heating curve, `HeatingCurveController`, as a plain Rust twin of its Python step.
//!
//! [`HeatingCurveTwin`] implements [`hisim_twin::Twin`]; the PyO3 module `hisim_rust_heating_curve`
//! (`rust/python/hisim-rust-heating-curve`) wraps it for mixed mode, and the Rust loop calls it directly. One module
//! per Python module the step uses, so a change there points at its Rust mirror:
//!
//! - [`heating_curve`]: `hisim/components/heating_curve.py`, `HeatingCurveController.i_simulate`, its two static
//!   methods, `EmitterDesign`, the cooling floor and the stateless lifecycle;
//! - [`ports`]: the component's two inputs and two outputs, bound to their positions once from the hand-over.
//!
//! The configuration and its sizing laws, `EmitterDesign.for_type`, `__init__` with its checks, the wiring and the
//! KPI and cost hooks stay Python. The hand-over's attributes hold the values the step computes with after
//! `__init__`: the room set temperature, the design day, the heating threshold and the emitter's design point. The
//! curve holds no state, so save and restore do nothing. Under forced convergence it publishes neither output, so
//! the simulator keeps the values of the last free pass.
//!
//! Every expression follows Python's order of operations and its comparison semantics, including the cooling branch
//! before the raise, the two refusals written as negations and `max`'s tie and NaN behaviour, so the published
//! floats have the same bits.

pub mod heating_curve;
pub mod ports;

#[cfg(test)]
mod tests;

pub use heating_curve::HeatingCurveTwin;
