//! HiSim's AC-coupled battery `Battery` on bslib's `ACBatMod`, as a whole plain Rust component built from its
//! interface.
//!
//! [`BatteryTwin`] implements [`hisim_component::Component`]; the Python module `hisim_rust_battery`
//! (`rust/components/advanced_battery_bslib/python`) wraps it for mixed mode, and the Rust loop can call it directly. A whole
//! component's hand-over carries the realized configuration, the run's simulation parameters and its ports as
//! wired, and nothing of Python's internals. The constructor does what `Battery.__init__`, `BatteryConfig`'s
//! decoded fields, `BslibChargingParameters.of_battery` and `ACBatMod.__init__` do: it reads the configuration,
//! refuses an impossible size, looks the system up in bslib 0.7's database, scales a generic system by the
//! configured capacity and inverter power, derives the charging bounds, and sets the initial state. It calls
//! `Battery.i_prepare_simulation`, which has nothing to prepare.
//!
//! One module per Python module the component uses:
//!
//! - [`advanced_battery_bslib`]: `hisim/components/advanced_battery_bslib.py` — the configuration, the checks of
//!   `refuse_an_impossible_size` and `BslibChargingParameters`, the state dataclass, the step, the losses and the
//!   released-heat outputs;
//! - [`bslib`]: `bslib/bslib.py`'s `load_parameters` and `ACBatMod`, including the CSV database's row parsing, the
//!   derivation of the model's numbers and the conversion losses, caps, battery state and state of charge of one
//!   step;
//! - [`declaration`]: `Battery.__init__`'s ports, energy ports, component types, feed rule and the absence of default
//!   wiring, as a run without Python reads them from the configuration alone;
//! - [`loadtypes`]: `hisim/loadtypes.py`'s `InstallationLocation`, which decides where the losses go, and the enum
//!   members a declared port names;
//! - [`ports`]: the component's one input and twelve outputs, bound once from the hand-over.
//!
//! `data/bslib_database.csv` is bslib 0.7's database, byte for byte, read with `include_str!`; the copy fixes the
//! release whose equations this crate mirrors. The state record states the float and bool kinds Python's dataclass
//! declares, so `get_state` and `set_state` stay working for debugging. No crate but the PyO3 wrapper depends on
//! pyo3.

pub mod advanced_battery_bslib;
pub mod bslib;
pub mod declaration;
pub mod loadtypes;
pub mod ports;

pub use advanced_battery_bslib::BatteryTwin;
