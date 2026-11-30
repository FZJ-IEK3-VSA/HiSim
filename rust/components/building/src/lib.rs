//! HiSim's `Building` as a Rust twin of its Python step, in plain Rust: the 5R1C thermal zone of EN ISO 13790.
//!
//! [`BuildingTwin`] implements [`hisim_component::Component`]. The Python module `hisim_rust_building`
//! (`rust/components/building/python`) wraps it for mixed mode, and the Rust loop calls the trait directly. One
//! module per Python module the step reads, so a change in Python points at its Rust mirror:
//!
//! - [`building`]: `hisim/components/building/building.py`, the component's step, its state, the heat losses and
//!   every equation of the Crank-Nicolson solve and the theoretical demand;
//! - [`information`]: `hisim/components/building/information.py`, the four `BuildingInformation` values the step
//!   reads (the configuration and `build()` compute them, the hand-over carries their results);
//! - [`dynamic_component`]: `hisim/dynamic_component.py`, the device-heat channel's inputs in summation order;
//! - [`ports`]: the input and output names of `Building.__init__`.
//!
//! The solar-gain series and the names of the dynamic inputs come from the hand-over's `building_extra`; the twin
//! never computes solar gains, wiring, conductances, KPIs or costs. Every expression keeps Python's order of
//! operations and its `max` semantics ([`hisim_component::numbers`]), so the same inputs give the same bits.

pub mod building;
pub mod dynamic_component;
pub mod information;
pub mod ports;

pub use building::BuildingTwin;
