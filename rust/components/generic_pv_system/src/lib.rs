//! HiSim's `PVSystem` as a plain Rust twin of its Python step, in `hisim/components/generic_pv_system/`.
//!
//! [`PvSystemTwin`] implements [`hisim_component::Component`]; the Python module `hisim_rust_pv_system`
//! (`rust/components/generic_pv_system/python`) wraps it for mixed mode, and the Rust loop calls it directly. One module per
//! Python module the step uses, so a change there points at its Rust mirror:
//!
//! - [`pv_system`]: `hisim/components/generic_pv_system/pv_system.py`, `PVSystem.i_simulate` up to the forecast,
//!   `PVSystem.released_heat_in_watt`, `i_save_state` and `i_restore_state`;
//! - [`ports`]: the eight weather inputs and the seven outputs of `PVSystem.__init__`, bound once from the hand-over.
//!
//! The configuration, the wiring, the cost and KPI hooks and `i_prepare_simulation` with pvlib stay Python. The
//! hand-over carries what that preparation resolved: three series of ratios to the array's peak power, one value per
//! timestep (`pv_system_extra`), the peak power itself (`attributes.peak_power_in_watt`) and where the inverter's
//! loss goes (`releases_into_heated_zone`). The step reads no input, holds no state and ignores `force_convergence`:
//! every pass publishes all seven outputs from the timestep alone. A hand-over whose predictive control publishes a
//! rolling forecast into the simulation repository is refused, since a twin cannot reach that repository.

pub mod ports;
pub mod pv_system;

#[cfg(test)]
mod tests;

pub use pv_system::PvSystemTwin;
