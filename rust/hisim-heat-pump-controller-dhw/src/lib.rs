//! HiSim's hot-water controller `MoreAdvancedHeatPumpHPLibControllerDHW` as a plain Rust twin of its Python step.
//!
//! [`HeatPumpControllerDhwTwin`] implements [`hisim_twin::Twin`]; the Python module
//! `hisim_rust_heat_pump_controller_dhw` (`rust/python/hisim-rust-heat-pump-controller-dhw`) wraps it for mixed
//! mode, and the Rust loop calls it directly. One module per Python module the step uses:
//!
//! - [`controller_dhw`]: `hisim/components/more_advanced_heat_pump/controller_dhw.py`, the component's state
//!   record, its hysteresis (`next_state`), `decide`, `publish` and `initial_state`;
//! - [`explicit_state_controller`]: `hisim/explicit_state_controller.py`, the base class that owns `i_simulate`,
//!   `i_save_state`, `i_restore_state` and the publishing of a forced pass;
//! - [`dual_circuit_system`]: `hisim/components/dual_circuit_system.py`, `HotWaterPriorityTimer` and
//!   `HotWaterPriorityLimit.decide` only, since the module's other classes belong to other components;
//! - [`ports`]: the component's inputs and outputs, bound once from the hand-over.
//!
//! The step refuses nothing: Python validates the configuration before the twin is built. It computes with `+`, `-`,
//! comparisons and Python's `max`, so its results agree with Python bit for bit.

pub mod controller_dhw;
pub mod dual_circuit_system;
pub mod explicit_state_controller;
pub mod ports;

pub use controller_dhw::HeatPumpControllerDhwTwin;
