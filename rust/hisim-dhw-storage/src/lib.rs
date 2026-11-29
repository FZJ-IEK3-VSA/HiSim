//! HiSim's domestic-hot-water tank `SimpleDHWStorage` as a whole Rust component, in plain Rust.
//!
//! [`DhwStorageTwin`] implements [`hisim_twin::Twin`]: the PyO3 module `hisim_rust_dhw_storage`
//! (`rust/python/hisim-rust-dhw-storage`) wraps it for mixed mode, and a Rust loop can call it directly. It is built
//! from the component's interface alone — its realized configuration, the run's simulation parameters and its ports
//! as wired — and derives everything Python's `__init__`, `build()` and `i_prepare_simulation` derive: the water
//! mass, heat capacity, loss coefficient, tap and mains temperatures, the step length, the initial state, the
//! surrounding-temperature input of the installation location and the refusal of a coil wired by half.
//!
//! The tank is one fully mixed water node with two charging coils, a thermostatic tap valve and a standby loss to
//! the temperature of where it stands. Its step is a pure function of the state saved at the start of the timestep
//! and the inputs of this pass, so repeated fixed-point passes give the same answers.
//!
//! One module per Python module the component uses:
//! - [`simple_water_storage`]: `hisim/components/simple_water_storage.py`, the configuration, the construction, the
//!   value objects of the tank step, the mixing valve, the bracketed solve and the [`DhwStorageTwin`] lifecycle;
//! - [`loadtypes`]: `hisim/loadtypes.py`, the `InstallationLocation` that decides where the standby loss goes;
//! - [`configuration`]: `hisim/components/configuration.py`, the warm-water demand's temperature constants;
//! - [`sizing`]: `hisim/config/sizing.py`, the decoding and the checks of the configuration's sizable fields;
//! - [`simulationparameters`]: `hisim/simulationparameters.py`, the step length's validation, which the shared
//!   `hisim_twin::SimulationParameters` record does not carry;
//! - [`ports`]: the tank's inputs and outputs, bound to their positions once.
//!
//! The node step, `circuit_power_w` and the water constants come from `hisim-hydronics`, the checked twin of
//! `hisim/hydronics.py`; nothing here repeats that arithmetic.

pub mod configuration;
pub mod loadtypes;
pub mod ports;
pub mod simple_water_storage;
pub mod simulationparameters;
pub mod sizing;

pub use simple_water_storage::DhwStorageTwin;
