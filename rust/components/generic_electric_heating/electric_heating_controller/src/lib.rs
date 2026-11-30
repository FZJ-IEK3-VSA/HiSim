//! HiSim's direct electric heater's controller `ElectricHeatingController` as a whole plain-Rust component, built from
//! its interface alone.
//!
//! [`ElectricHeatingControllerTwin`] implements [`hisim_component::Component`]; the Python module
//! `hisim_rust_electric_heating_controller` (`rust/components/generic_electric_heating/electric_heating_controller/python`) wraps it for mixed
//! mode, and the Rust loop calls it directly. `from_handover` reads only the realized configuration, the run's
//! simulation parameters through `handover.parameters()?` and its ports as wired. It does itself what Python's
//! `__init__`, `build` and `i_prepare_simulation` (a `pass`) do: the 60 °C warm-water aim, the one hysteresis check,
//! the 75 °C hot-water supply set temperature by default, and the off mode saved as the previous mode.
//!
//! One module per Python module the component uses, so a change there points at its Rust mirror:
//!
//! - [`generic_electric_heating`]: `hisim/components/generic_electric_heating.py`, the configuration, `build`,
//!   `i_simulate`, `determine_operating_mode`, `i_save_state` and `i_restore_state`;
//! - [`dual_circuit_system`]: `hisim/components/dual_circuit_system.py`, `HeatingMode`, `SetTemperatureConfig`,
//!   `DiverterValve` and `DualCircuitHotWater.lift_in_kelvin`;
//! - [`ports`]: the inputs and outputs, bound by name once, at construction.
//!
//! Python is the master: the step keeps Python's comparisons and its order of operations, so a NaN fails every
//! comparison and a hot-water lift is `max(aim - tank, 0.0) + hysteresis` with Python's `max`. The mode is the whole
//! state; `get_state` and `set_state` name it as Python's snapshot does, for debugging.

pub mod dual_circuit_system;
pub mod generic_electric_heating;
pub mod ports;

/// The whole component's construction, its operating points around the thresholds and every refusal it makes.
#[cfg(test)]
mod tests;

pub use generic_electric_heating::ElectricHeatingControllerTwin;
