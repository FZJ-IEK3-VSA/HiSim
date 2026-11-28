//! HiSim's `ElectricityMeter` as a plain Rust twin of its Python step.
//!
//! [`ElectricityMeterTwin`] implements [`hisim_twin::Twin`]; the PyO3 module `hisim_rust_electricity_meter`
//! (`rust/python/hisim-rust-electricity-meter`) wraps it for mixed mode, and the Rust loop calls it directly. One
//! module per Python module the step uses:
//!
//! - [`electricity_meter`]: `hisim/components/electricity_meter.py`, `i_simulate`, both sums, the grid exchange,
//!   `ElectricityMeterState` and `i_save_state` / `i_restore_state`;
//! - [`loadtypes`]: `hisim/loadtypes.py`, `DistrictNames.is_district`, which adds a district meter's two outputs;
//! - [`ports`]: the twelve fixed outputs, the two district outputs and the wiring-grown inputs bound once.
//!
//! `math.fsum` comes from `hisim_twin::numbers`; the inputs and outputs pass through `hisim_twin::Outputs`. The
//! channel readings, their factors, the building feeds and the district flag come from the hand-over
//! (`hisim.rust_engine.twins.meter_extra`), as does a wiring's refusal: the twin derives nothing from the wiring.

pub mod electricity_meter;
pub mod loadtypes;
pub mod ports;

#[cfg(test)]
mod tests;

pub use electricity_meter::ElectricityMeterTwin;
