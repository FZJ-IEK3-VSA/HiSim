//! HiSim's heat distribution system `HeatDistribution` as a whole Rust component, in the shared `hisim-component` crate's
//! contract.
//!
//! [`HeatDistributionTwin`] implements [`hisim_component::Component`]; the PyO3 module `hisim_rust_heat_distribution`
//! (`rust/components/heat_distribution_system/heat_distribution/python`) wraps it for mixed mode, and the Rust loop can call it directly. The
//! constructor mirrors Python's `__init__`, `build()` and `i_prepare_simulation` from the realized configuration, the
//! run's simulation parameters and the ports as wired; it reads nothing of Python's internals. The circuit takes its
//! flow from its own constant pump or from its heat generator, relaxes its water towards the room while no water
//! moves, exchanges the building's demand with the water while it flows, and publishes either this pass's values
//! (behind a buffer) or the state of the step before.
//!
//! One module per Python module the component uses:
//! - [`heat_distribution_system`]: `hisim/components/heat_distribution_system.py`, `HeatDistributionConfig`,
//!   `__init__`, `build`, the step, the state record, the position enum and the two heat-exchange functions;
//! - [`configuration`]: `hisim/components/configuration.py`, `PhysicsConfig` for water's properties;
//! - [`heating_curve`]: `hisim/components/heating_curve.py`, `HeatDistributionSystemType`;
//! - [`kpis`]: `heat_distribution_system.py`'s post-processing half, the energy and temperature KPIs, the
//!   maintenance opex and the per-square-metre capex;
//! - `hisim_component::Fields`: the realized configuration's typed reader and its enum wire decoder;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadCommand.requested_ratio`, `publish_actual_ratio` and
//!   `PartLoadRule.validated_ratio`;
//! - [`ports`]: the component's inputs and outputs, bound to their positions once;
//! - [`declaration`]: what `HeatDistribution.__init__` declares from its configuration alone.

pub mod configuration;
pub mod declaration;
pub mod heat_distribution_system;
pub mod heating_curve;
pub mod kpis;
pub mod part_load;
pub mod ports;

pub use heat_distribution_system::HeatDistributionTwin;
