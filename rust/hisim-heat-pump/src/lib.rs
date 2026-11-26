//! HiSim's heat pump `MoreAdvancedHeatPumpHPLib` as a Rust twin of its Python step, in plain Rust.
//!
//! [`heat_pump::HeatPumpTwin`] implements [`hisim_twin::Twin`]; the Python module `hisim_rust_heat_pump`
//! (`rust/python/hisim-rust-heat-pump`) wraps it for mixed mode, and the Rust loop calls it directly. One module per
//! Python module of `hisim/components/more_advanced_heat_pump/`, so a change there points at its Rust mirror:
//!
//! - [`heat_pump`]: `heat_pump.py`, the component's step, its state and the hplib result cache;
//! - [`hplib_operation`]: `hplib_operation.py`, the values a step passes between its functions;
//! - [`backup_rod`]: `backup_rod.py`, the backup heating rod;
//! - [`carnot_cop`]: `carnot_cop.py`, the Carnot-efficiency COP and the heat pump that applies it;
//! - [`seasonal_cop`]: `seasonal_cop.py`, the SCOP calibration;
//! - [`hplib`]: the hplib library's heat pump;
//! - [`ports`]: the component's inputs and outputs.

pub mod backup_rod;
pub mod carnot_cop;
pub mod heat_pump;
pub mod hplib;
pub mod hplib_operation;
pub mod ports;
pub mod seasonal_cop;

pub use heat_pump::HeatPumpTwin;
