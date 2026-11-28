//! HiSim's space-heating buffer `SimpleHotWaterStorage` as a plain Rust twin of its Python step.
//!
//! [`HotWaterStorageTwin`] implements [`hisim_twin::Twin`]; the Python module `hisim_rust_hot_water_storage`
//! (`rust/python/hisim-rust-hot-water-storage`) wraps it for mixed mode, and the Rust loop calls it directly. One
//! module per Python module the step uses:
//!
//! - [`simple_water_storage`]: `hisim/components/simple_water_storage.py`, the component's step, its base class's
//!   surroundings and calculation helpers, its state dataclass and `StartOfStepNodeStep`;
//! - [`ports`]: the component's inputs and outputs, bound once from the hand-over;
//! - `hisim/hydronics.py`: the shared crate `hisim-hydronics` (`hisim_hydronics::engine`), which holds
//!   `MixedNode.step`, `circuit_power_w`, `UnitConversion.JOULES_PER_WATT_HOUR` and `Water`'s specific heat.
//!   `hisim/components/configuration.py`'s `PhysicsConfig` serves the same water constant, so the mass-mixing path
//!   uses the shared crate's too.
//!
//! The hand-over decides the model once: `heat_exchanger_is_present` and `runs_start_of_step_node` select one of the
//! three steps, and `position_hot_water_storage_in_system` decides whether the four generator inputs exist.

pub mod ports;
pub mod simple_water_storage;

pub use simple_water_storage::HotWaterStorageTwin;

/// The buffer's circuits: the primary generator, the secondary generator and the heat distribution system.
pub const NUMBER_OF_CIRCUITS: usize = 3;
