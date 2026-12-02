//! HiSim's space-heating buffer `SimpleHotWaterStorage` as a whole Rust component, in plain Rust.
//!
//! [`HotWaterStorageTwin`] implements [`hisim_component::Component`]; the Python module `hisim_rust_hot_water_storage`
//! (`rust/components/simple_water_storage/simple_hot_water_storage/python`) wraps it for mixed mode, and the Rust loop calls it directly. It is
//! built from the component's interface alone — its realized configuration, the run's simulation parameters and its
//! ports as wired — and derives everything Python's `__init__`, `build()` and `i_prepare_simulation` derive: the water
//! mass, the cylinder's surface, the loss coefficient, the heat capacity, the mixing factors, the step length, the
//! model switch, the initial state, the surrounding-temperature input of the installation location and the refusal of
//! a secondary charging circuit wired by half. The configuration's generic decoding, validation and sizing belong to
//! Python's reader and are not repeated here.
//!
//! One module per Python module the component uses:
//!
//! - [`simple_water_storage`]: `hisim/components/simple_water_storage.py`, the configuration, the construction, the
//!   component's step, its base class's surroundings and calculation helpers, its state dataclass, its own
//!   `PositionHotWaterStorageInSystemSetup` enum and `StartOfStepNodeStep`;
//! - [`declaration`]: `SimpleHotWaterStorage.__init__` and the parts of `SimpleWaterStorage` it calls, stated from
//!   the realized configuration and the run's simulation parameters alone;
//! - [`kpis`]: `simple_water_storage.py`'s post-processing half, the standby heat loss KPI, the maintenance opex and
//!   the per-litre capex, with the two base-class functions the KPI method calls;
//! - [`ports`]: the component's inputs and outputs, bound once from the hand-over, whose Python field names are also
//!   the constants the declaration names;
//! - `hisim/loadtypes.py`: the shared `hisim_component::loadtypes` mirror, generated from the Python, names
//!   `InstallationLocation`, every load type, unit and energy-port member, and the tags a declaration writes;
//! - `hisim/hydronics.py`: the shared crate `hisim-hydronics` (`hisim_hydronics::engine`), which holds
//!   `MixedNode.step`, `MixedNode.check_constants`, `circuit_power_w`, `UnitConversion.JOULES_PER_WATT_HOUR` and
//!   `Water`'s specific heat and density. `hisim/components/configuration.py`'s `PhysicsConfig` serves the same
//!   water constant, so the mass-mixing path uses the shared crate's too;
//! - `hisim/simulationparameters.py`: the shared `hisim_component::SimulationParameters` record, which carries the step
//!   length and the part-load threshold and decides whether the buffer runs part load.
//!
//! The configuration and the run's parameters decide the model once, at construction:
//! `heat_exchanger_is_present` and `runs_part_load()` select one of the three steps, and
//! `position_hot_water_storage_in_system` decides whether the four generator inputs exist.

pub mod declaration;
pub mod kpis;
pub mod ports;
pub mod simple_water_storage;

pub use simple_water_storage::HotWaterStorageTwin;

/// The buffer's circuits: the primary generator, the secondary generator and the heat distribution system.
pub const NUMBER_OF_CIRCUITS: usize = 3;
