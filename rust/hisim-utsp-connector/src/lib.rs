//! HiSim's occupancy, `UtspLpgConnector`, as a plain Rust twin of its Python step.
//!
//! [`UtspConnectorTwin`] implements [`hisim_twin::Twin`]; the Python module `hisim_rust_utsp_connector`
//! (`rust/python/hisim-rust-utsp-connector`) wraps it for mixed mode, and the Rust loop calls it directly. One module
//! per Python module the step uses, so a change there points at its Rust mirror:
//!
//! - [`loadprofilegenerator_utsp_connector`][]: `hisim/components/loadprofilegenerator_utsp_connector.py`,
//!   `UtspLpgConnector.i_simulate` up to the forecast, its warm-water branch, `i_save_state` and
//!   `i_restore_state`; the five series the hand-over carries and the step's constants live here;
//! - [`configuration`][]: `hisim/components/configuration.py`, the warm-water temperatures of
//!   `HouseholdWarmWaterDemandConfig` and the water's heat capacity of `PhysicsConfig`;
//! - [`ports`][]: the two warm-water inputs and the eight outputs of `UtspLpgConnector.__init__`, bound once from the
//!   hand-over.
//!
//! The configuration, the wiring, `build` with its fetching, caching and cutting of the LPG's minute profiles, the
//! car profiles `i_prepare_simulation` publishes, and the cost and KPI code stay Python. The hand-over carries what
//! that build resolved: the five series, one value per timestep of the run (`utsp_connector_extra`), and the constants
//! of the warm-water branch (`warm_water`). The step reads its series by timestep, holds no state and ignores
//! `force_convergence`: every pass publishes all eight outputs from the timestep alone. A hand-over whose predictive
//! control publishes a 24 h electricity forecast into the simulation repository is refused, since a twin cannot
//! reach that repository.

pub mod configuration;
pub mod loadprofilegenerator_utsp_connector;
pub mod ports;

#[cfg(test)]
mod tests;

pub use loadprofilegenerator_utsp_connector::UtspConnectorTwin;
