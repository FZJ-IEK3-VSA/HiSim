//! HiSim's heating curve, `HeatingCurveController`, as a whole plain Rust component built from its interface.
//!
//! [`HeatingCurveTwin`] implements [`hisim_component::Component`]; the PyO3 module `hisim_rust_heating_curve`
//! (`rust/components/heating_curve/python`) wraps it for mixed mode, and the Rust loop calls it directly. One module
//! per Python module the component uses, so a change there points at its Rust mirror:
//!
//! - [`config`]: `HeatingCurveControllerConfig` and `HeatDistributionSystemType` of
//!   `hisim/components/heating_curve.py`, read with `hisim_component::Fields`;
//! - [`heating_curve`]: `HeatingCurveController.__init__` with its finite-temperature and design-day checks,
//!   `EmitterDesign.for_type`, `StatelessComponent.i_prepare_simulation`, `i_simulate`, its two static methods, the
//!   cooling floor and the stateless lifecycle;
//! - [`declaration`]: what `__init__` declares from the realized configuration and the run's parameters alone;
//! - [`ports`]: the component's two inputs and two outputs, bound to their positions once from the hand-over.
//!
//! A whole component's hand-over carries the realized configuration, the run's simulation parameters and its ports
//! as wired, and nothing of Python's internals. The constructor derives the room set temperature, design day,
//! heating threshold and emitter design point from the configuration in Python's order; the sizing laws, wiring and
//! KPI and cost hooks stay Python because a whole component's configuration is already resolved. It refuses a
//! configuration Python declines with the Python exception's class. The curve holds no state, so save and restore
//! do nothing. Under forced convergence it publishes neither output, so the simulator keeps the values of the last
//! free pass.
//!
//! Every expression follows Python's order of operations and its comparison semantics, including the cooling branch
//! before the raise, the two refusals written as negations and `max`'s tie and NaN behaviour, so the published
//! floats have the same bits.

pub mod config;
pub mod declaration;
pub mod heating_curve;
pub mod ports;

#[cfg(test)]
mod tests;

pub use heating_curve::HeatingCurveTwin;
