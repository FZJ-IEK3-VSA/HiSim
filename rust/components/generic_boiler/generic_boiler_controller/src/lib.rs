//! HiSim's generic boiler's controller `GenericBoilerController` as a whole plain-Rust component, built from its
//! interface alone.
//!
//! [`GenericBoilerControllerTwin`] implements [`hisim_component::Component`]; the Python module
//! `hisim_rust_generic_boiler_controller` (`rust/components/generic_boiler/generic_boiler_controller/python`) wraps it for mixed
//! mode, and the Rust loop calls it directly. `from_handover` reads only the realized configuration, the run's
//! simulation parameters (`handover.parameters()?`) and its ports as wired. It derives what Python's `__init__`
//! derives: the warm-water aim, the hysteresis check, the hot-water supply set temperature, the two minimum times in
//! whole steps, the two part-load controls and `initial_state`. Python's `i_prepare_simulation` is `pass`. The
//! lifecycle (`i_simulate`, `i_save_state`, `i_restore_state`) lives in
//! [`hisim_component::explicit_state_controller`].
//!
//! One module per Python module the component uses, so a change there points at its Rust mirror:
//!
//! - [`generic_boiler`]: `hisim/components/generic_boiler.py`, the realized configuration, `BurnerTimes.whole_steps`,
//!   `GenericBoilerControllerState`, `GenericBoilerController` and its decisions and outputs;
//! - [`dual_circuit_system`]: `hisim/components/dual_circuit_system.py`, `HeatingMode`, `SetTemperatureConfig`,
//!   `DiverterValve`, `HotWaterPriorityTimer` and `HotWaterPriorityLimit.decide`;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadRule` and both part-load controls as far as this controller uses
//!   them, including their construction from the run's parameters and the ports as wired;
//! - [`ports`]: the inputs and outputs, bound by name once, at construction.
//!
//! Python is the master: every expression keeps Python's operations in their order and its `min`/`max` semantics, so
//! the same inputs give the same bits. `get_state` and `set_state` stay for debugging, with the kinds Python's
//! `NamedTuple` and `HotWaterPriorityTimer` declare.

pub mod dual_circuit_system;
pub mod generic_boiler;
pub mod part_load;
pub mod ports;

/// The whole component's construction tests, built from `/task/handover_example.json`'s shape.
#[cfg(test)]
mod tests;

pub use generic_boiler::GenericBoilerControllerTwin;
