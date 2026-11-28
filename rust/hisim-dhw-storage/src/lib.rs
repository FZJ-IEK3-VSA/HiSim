//! HiSim's domestic-hot-water tank `SimpleDHWStorage` as a Rust twin of its Python step, in plain Rust.
//!
//! [`DhwStorageTwin`] implements [`hisim_twin::Twin`]: the PyO3 module `hisim_rust_dhw_storage`
//! (`rust/python/hisim-rust-dhw-storage`) wraps it for mixed mode, and a Rust loop can call it directly. The tank is
//! one fully mixed water node with two charging coils, a thermostatic tap valve and a standby loss to the temperature
//! of where the tank stands. Its step is a pure function of the state saved at the start of the timestep and the
//! inputs of this pass, so repeated fixed-point passes give the same answers.
//!
//! One module per Python module the step uses:
//! - [`simple_water_storage`]: `hisim/components/simple_water_storage.py`, the value objects of the tank step, the
//!   mixing valve, the bracketed solve and the [`DhwStorageTwin`] lifecycle;
//! - [`loadtypes`]: `hisim/loadtypes.py`, the `InstallationLocation` that decides where the standby loss goes;
//! - [`ports`]: the tank's inputs and outputs, bound to their positions once.
//!
//! The node step, `circuit_power_w` and the water constants come from `hisim-hydronics`, the checked twin of
//! `hisim/hydronics.py`; nothing here repeats that arithmetic.

pub mod loadtypes;
pub mod ports;
pub mod simple_water_storage;

pub use simple_water_storage::DhwStorageTwin;
