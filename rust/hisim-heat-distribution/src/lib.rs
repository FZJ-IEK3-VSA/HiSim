//! HiSim's heat distribution system `HeatDistribution` as a plain Rust twin of its Python step, in the shared
//! `hisim-twin` crate's contract.
//!
//! [`HeatDistributionTwin`] implements [`hisim_twin::Twin`]; the PyO3 module `hisim_rust_heat_distribution`
//! (`rust/python/hisim-rust-heat-distribution`) wraps it for mixed mode, and the Rust loop can call it directly. The
//! circuit takes its flow from its own constant pump or from its heat generator, relaxes its water towards the room
//! while no water moves, exchanges the building's demand with the water while it flows, and publishes either this
//! pass's values (behind a buffer) or the state of the step before.
//!
//! One module per Python module the step uses:
//! - [`heat_distribution_system`]: `hisim/components/heat_distribution_system.py`, the step, the state record, the
//!   position enum and the two heat-exchange functions;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadCommand.requested_ratio`, `publish_actual_ratio` and
//!   `PartLoadRule.validated_ratio`;
//! - [`ports`]: the component's inputs and outputs, bound to their positions once.

pub mod heat_distribution_system;
pub mod part_load;
pub mod ports;

pub use heat_distribution_system::HeatDistributionTwin;
