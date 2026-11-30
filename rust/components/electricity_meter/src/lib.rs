//! HiSim's `ElectricityMeter` as a whole plain Rust component, built from its configuration, the run's simulation
//! parameters and its ports as wired.
//!
//! [`ElectricityMeterTwin`] implements [`hisim_component::Component`]; the PyO3 module `hisim_rust_electricity_meter`
//! (`rust/components/electricity_meter/python`) wraps it for mixed mode, and the Rust loop calls it directly. One
//! module per Python module the component uses:
//!
//! - [`electricity_meter`]: `hisim/components/electricity_meter.py`, `ElectricityMeterConfig`, `__init__`,
//!   `i_simulate`, both sums, the grid exchange, `ElectricityMeterState` and `i_save_state` / `i_restore_state`;
//! - [`dynamic_component`]: `hisim/dynamic_component.py` and `hisim/config/channels.py`, the grown ports, `CHANNELS`,
//!   `get_dynamic_inputs`, `get_channel_inputs` and `get_all_dynamic_outputs`;
//! - [`loadtypes`]: `hisim/loadtypes.py`, `DistrictNames.is_district`, the energy roles and carriers and the two
//!   flow tags a meter reads;
//! - [`ports`]: the twelve fixed outputs, the two district outputs and the wiring-grown inputs bound once.
//!
//! `math.fsum` comes from `hisim_component::numbers`; the inputs and outputs pass through `hisim_component::Outputs`. The
//! channel readings, their factors, the building feeds and the district outputs are derived here, as
//! `ElectricityMeter.__init__` and its first step derive them; a wiring the first step refuses is raised at every
//! step. The hand-over's configuration, simulation parameters and ports are the whole interface: nothing of Python's
//! prepared internals is read.

pub mod dynamic_component;
pub mod electricity_meter;
pub mod loadtypes;
pub mod ports;

#[cfg(test)]
mod tests;

pub use electricity_meter::ElectricityMeterTwin;
