//! HiSim's heat pump `MoreAdvancedHeatPumpHPLib` as a Rust twin of its Python step, in plain Rust.
//!
//! [`engine::HeatPumpTwin`] implements [`hisim_twin::Twin`]; the Python module `hisim_rust_heat_pump`
//! (`rust/python/hisim-rust-heat-pump`) wraps it for mixed mode, and the Rust loop calls it directly.
//!
//! - [`engine`]: the component's step, its state and the hplib result cache;
//! - [`hplib`]: the hplib library's `HeatPump` and the Carnot-efficiency COP;
//! - [`ports`]: the component's inputs and outputs.

pub mod engine;
pub mod hplib;
pub mod ports;

pub use engine::HeatPumpTwin;
