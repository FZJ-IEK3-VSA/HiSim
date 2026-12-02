//! HiSim's hot-water controller `MoreAdvancedHeatPumpHPLibControllerDHW` as a whole plain-Rust component.
//!
//! [`HeatPumpControllerDhwTwin`] implements [`hisim_component::Component`]; the Python module
//! `hisim_rust_heat_pump_controller_dhw` (`rust/components/more_advanced_heat_pump/controller_dhw/python`) wraps it for mixed
//! mode, and the Rust loop calls it directly. The component is built from its interface alone: the realized
//! configuration, `handover.parameters()?` for the run's step length, and the ports as wired. It does what Python's
//! `__init__`, the configuration's `__post_init__` and `i_prepare_simulation` (a `pass`) do, including the two
//! refusals of an invalid configuration. It reads none of Python's prepared internals.
//!
//! One module per Python module the component uses:
//!
//! - [`controller_dhw`]: `hisim/components/more_advanced_heat_pump/controller_dhw.py`, the configuration and its
//!   checks, `__init__`, `initial_state`, the state record, the hysteresis (`next_state`), `decide` and `publish`;
//! - [`kpis`]: `controller_dhw.py`'s post-processing half, the component's KPI entries, opex and capex
//!   (bead 4fhq.37.3);
//! - `hisim_component::explicit_state_controller`: `hisim/explicit_state_controller.py`, the base class that owns
//!   `i_simulate`, `i_save_state`, `i_restore_state` and the publishing of a forced pass;
//! - [`dual_circuit_system`]: `hisim/components/dual_circuit_system.py`, `HotWaterPriorityTimer`,
//!   `HotWaterPriorityLimit.decide` and `HotWaterPriorityLimit.require_valid_times`;
//! - [`declaration`]: what `__init__` declares from the realized configuration and the run's parameters alone;
//! - [`ports`]: the component's inputs and outputs, bound once from the hand-over.
//!
//! The state records declare the int, float and bool kinds Python's dataclasses and `NamedTuple` declare, so
//! `get_state` and `set_state` stay working for debugging. Every expression of the step keeps Python's order of
//! operations, in particular `maximum + raise - charge_end` and `max(interval_left - seconds_per_timestep, 0.0)`.
//! The wiring stays Python; the component reports its KPIs and costs in Rust through [`kpis`].

pub mod controller_dhw;
pub mod declaration;
pub mod dual_circuit_system;
pub mod kpis;
pub mod ports;

pub use controller_dhw::HeatPumpControllerDhwTwin;
