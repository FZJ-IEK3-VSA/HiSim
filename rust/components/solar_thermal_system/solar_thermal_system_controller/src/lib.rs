//! HiSim's solar thermal system's controller `SolarThermalSystemController` as a whole plain-Rust component, built
//! from its interface alone.
//!
//! [`SolarThermalSystemControllerTwin`] implements [`hisim_component::Component`]; the Python module
//! `hisim_rust_solar_thermal_system_controller` (`rust/components/solar_thermal_system/solar_thermal_system_controller/python`)
//! wraps it for mixed mode, and the Rust loop calls it directly. `from_handover` reads only the realized configuration,
//! the run's simulation parameters (`handover.parameters()?`) and its ports as wired. It derives what Python's
//! `__init__` derives: the part-load control with the run's part-load switch and the initial state in both references.
//! Python's `i_prepare_simulation` is a `pass`. The component reads and publishes nothing in the simulation repository.
//!
//! One module per Python module the component uses, so a change there points at its Rust mirror:
//!
//! - [`solar_thermal_system`]: `hisim/components/solar_thermal_system.py`, the realized configuration, the class's
//!   four constants, `SolarThermalSystemControllerState`, the whole component and its step;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadRule` and `PartLoadControl` as far as this controller uses them;
//! - [`ports`]: the inputs and outputs of `__init__`, bound by name once, at construction.
//!
//! Python is the master: every expression keeps Python's operations in their order, its `min`/`max` semantics and its
//! comparisons' spelling, so the same inputs give the same bits. `get_state` and `set_state` stay for debugging, with
//! the kinds Python's frozen state dataclass declares.

pub mod part_load;
pub mod ports;
pub mod solar_thermal_system;

/// The whole component's property tests, built from a whole hand-over of the shape `/task/handover_example.json` gives.
#[cfg(test)]
mod tests;

pub use solar_thermal_system::SolarThermalSystemControllerTwin;
