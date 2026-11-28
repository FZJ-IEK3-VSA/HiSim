//! HiSim's AC-coupled battery `Battery` on bslib's `ACBatMod`, as a plain Rust twin of its Python step.
//!
//! [`BatteryTwin`] implements [`hisim_twin::Twin`]; the Python module `hisim_rust_battery`
//! (`rust/python/hisim-rust-battery`) wraps it for mixed mode, and the Rust loop can call it directly. One module
//! per Python module the step uses:
//!
//! - [`advanced_battery_bslib`]: `hisim/components/advanced_battery_bslib.py` — the component's step, its state
//!   dataclass, its charging bounds, its losses and its released-heat outputs;
//! - [`bslib`]: `bslib/bslib.py`'s `ACBatMod` — the conversion losses, the caps, the battery state and the state of
//!   charge of one step, from the parameters the hand-over carries;
//! - [`ports`]: the component's one input and twelve outputs, bound once from the hand-over.
//!
//! The twin refuses a hand-over from any bslib release but 0.7. It never calls into Python: no crate but the PyO3
//! wrapper depends on pyo3.

pub mod advanced_battery_bslib;
pub mod bslib;
pub mod ports;

pub use advanced_battery_bslib::BatteryTwin;
