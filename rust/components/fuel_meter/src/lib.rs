//! HiSim's `FuelMeter` as a whole plain Rust component, built from its configuration, the run's simulation parameters
//! and its ports as wired.
//!
//! [`FuelMeterTwin`] implements [`hisim_component::Component`]; the PyO3 module `hisim_rust_fuel_meter`
//! (`rust/components/fuel_meter/python`) wraps it for mixed mode, and the Rust loop calls it directly. One module per
//! Python module the component uses:
//!
//! - [`fuel_meter`]: `hisim/components/fuel_meter.py`, `FuelMeterConfig`, `__init__`, `i_simulate`, Python's `sum`,
//!   `FuelMeterState` and `i_save_state` / `i_restore_state`;
//! - [`dynamic_component`]: `hisim/dynamic_component.py` and `hisim/config/channels.py`, the grown ports, `CHANNELS`,
//!   `get_channel`, `get_channel_inputs` and `get_dynamic_inputs`;
//! - [`loadtypes`]: `hisim/loadtypes.py`, `LoadTypes`, the channel's watt-hour unit and its heat-consumption tag;
//! - [`ports`]: the two fixed outputs and the wiring-grown inputs bound once.
//!
//! The channel and its summation order are derived here, as `FuelMeter`'s first step derives them; a wiring the step
//! refuses is raised at every step. The hand-over's configuration, simulation parameters and ports are the whole
//! interface: nothing of Python's prepared internals is read. The reports and the metered exchanges stay Python's.

pub mod dynamic_component;
pub mod fuel_meter;
pub mod loadtypes;
pub mod ports;

#[cfg(test)]
mod tests;

pub use fuel_meter::FuelMeterTwin;
