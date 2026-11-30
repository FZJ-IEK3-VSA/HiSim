//! HiSim's district heating substation `DistrictHeating` as a whole plain Rust component, in the shared
//! `hisim-component` crate's contract.
//!
//! [`DistrictHeatingTwin`] implements [`hisim_component::Component`]; the PyO3 module `hisim_rust_district_heating`
//! (`rust/components/generic_district_heating/district_heating/python`) wraps it for mixed mode, and the Rust loop can call it directly. The
//! constructor mirrors Python's `__init__` and its `i_prepare_simulation` (which is `pass`) from the realized
//! configuration, the run's simulation parameters and the ports as wired; it reads nothing of the Python component's
//! prepared attributes, state paths, state kinds or extras. The substation keeps no state between steps: save and
//! restore do nothing. In a step it reads the controller's mode, runs the hot-water circuit on its fixed-lift pump
//! and the space-heating circuit on the distribution system's flow, and publishes both circuits' heat and the heat
//! drawn from the network.
//!
//! One module per Python module the component uses:
//! - [`generic_district_heating`]: `hisim/components/generic_district_heating.py`, `DistrictHeatingConfig`,
//!   `__init__`, the step, `SpaceHeatingCircuit`, the hot-water and space-heating circuits and the publication;
//! - [`dual_circuit_system`]: `hisim/components/dual_circuit_system.py`, `HeatingMode`, the diverter valve's
//!   charging modes and `DualCircuitHotWater.return_temperature_in_celsius`;
//! - [`pumps`]: `hisim/subcomponents/pumps.py`, `FixedLiftPump`, `PumpedWater` and `PumpOperatingPoint`;
//! - [`ports`]: the component's inputs and outputs, bound to their positions once;
//! - `hisim-hydronics`: `hisim/hydronics.py`, `FluidStream.idle`, `FluidStream.carrying`,
//!   `throttled_supply_temperature_c`, water's specific heat and the joules per watt hour.

pub mod dual_circuit_system;
pub mod generic_district_heating;
pub mod ports;
pub mod pumps;

#[cfg(test)]
mod tests;

pub use generic_district_heating::DistrictHeatingTwin;

use hisim_component::Refusal;

/// Python's float `/` of two values, which raises `ZeroDivisionError` on an exact zero denominator.
///
/// Every division the substation and its pump write is a division of Python floats; Rust's division would quietly
/// give an infinity or a NaN where Python stops the step. `hisim-component` has no such helper, so the crate keeps one
/// here and every ported division whose denominator can vary calls it.
///
/// # Errors
/// A `ZeroDivisionError` refusal if the denominator is `0.0` (of either sign).
pub(crate) fn py_div(numerator: f64, denominator: f64) -> Result<f64, Refusal> {
    if denominator == 0.0 {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    Ok(numerator / denominator)
}
