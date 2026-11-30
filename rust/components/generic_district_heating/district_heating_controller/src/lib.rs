//! HiSim's district heating connection's controller `DistrictHeatingController` as a whole plain-Rust component.
//!
//! [`DistrictHeatingControllerTwin`] implements [`hisim_component::Component`]; the Python module
//! `hisim_rust_district_heating_controller` (`rust/components/generic_district_heating/district_heating_controller/python`) wraps it for mixed
//! mode, and the Rust loop calls it directly. It is built from its interface alone: the realized configuration,
//! `handover.parameters()?` for the run's parameters, and the ports as wired. It does itself what Python's `__init__`,
//! `build` and `i_prepare_simulation` (a `pass`) do: hold the configuration and the run's parameters, set the warm-water
//! aim to 60 °C, refuse an invalid hysteresis, start in mode `OFF` with both references to the mode equal, and bind the
//! declared ports. No prepared Python internals are read.
//!
//! One module per Python module the component uses:
//!
//! - [`generic_district_heating`]: `hisim/components/generic_district_heating.py`, the configuration, `build`,
//!   `i_simulate`, `determine_operating_mode`, `i_save_state` and `i_restore_state`;
//! - [`dual_circuit_system`]: `hisim/components/dual_circuit_system.py`, `HeatingMode`, `SetTemperatureConfig`,
//!   `DiverterValve` and `DualCircuitHotWater.lift_in_kelvin`;
//! - [`ports`]: the inputs and outputs of `__init__`, bound by name once, at construction.
//!
//! The component's whole memory is its mode: a save copies it into `previous_controller_mode`, a restore copies it
//! back, so every pass of a timestep decides from the mode the timestep began with. A forced pass returns before it
//! reads an input, publishes nothing and changes no mode. Python's operations keep their order and their spelling of
//! comparisons, so a NaN fails every comparison here as it does there. The cost, KPI and report code stays Python's.

pub mod dual_circuit_system;
pub mod generic_district_heating;
pub mod ports;

#[cfg(test)]
mod tests;

pub use generic_district_heating::DistrictHeatingControllerTwin;
