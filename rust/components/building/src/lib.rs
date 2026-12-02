//! HiSim's `Building` as a whole Rust component, in plain Rust: the 5R1C thermal zone of EN ISO 13790.
//!
//! [`BuildingTwin`] implements [`hisim_component::Component`]. The Python module `hisim_rust_building`
//! (`rust/components/building/python`) wraps it for mixed mode, and the Rust loop calls the trait directly. It is
//! built from the component's interface alone: the realized configuration, the run's simulation parameters, its
//! ports as wired and the one sim repository entry it declares it reads (D18–D20 of the engine spec). Before its
//! first step it derives the whole envelope from the TABULA row the configuration names, checks the floor's
//! adjustment factor, computes the conductances and window geometries, builds its initial state, finds its solar
//! gains by the producer's key in the run's cache directories and derives its device-heat channel.
//!
//! One Rust module per Python module the component reads, so a change in Python points at its Rust mirror:
//!
//! - [`building`]: `hisim/components/building/building.py`, `build()`, `get_building_params`, `get_conductances`,
//!   `get_windows`, the solar-gains lookup and every equation of the Crank-Nicolson solve and the theoretical demand;
//! - [`config`]: `hisim/components/building/config.py`, the realized `BuildingConfig`'s fields;
//! - [`declaration`]: `Building.__init__`'s ports, static default connections, channel and feed rule;
//! - [`information`]: `hisim/components/building/information.py`, `BuildingInformation` and its derivation pipeline;
//! - [`kpis`]: `building.py`'s post-processing half, the KPI entries, opex and capex, and the degree-hours helpers;
//! - [`energy_ports`]: `hisim/energy_port.py`, the constant ports of `__init__` and of the channel, stated with the
//!   shared enum members;
//! - [`solar_gains`]: `hisim/components/building/solar_gains.py`, the producer's DTO and window geometry;
//! - [`caching`]: `hisim/caching/keys.py`, `client.py` and `local.py`, the key and the validated cache entry;
//! - [`dynamic_component`]: `hisim/dynamic_component.py`, the device-heat channel's inputs in summation order;
//! - [`ports`]: the input and output names of `Building.__init__`.
//!
//! The producer of the solar gains and the reports stay Python's; the building reports its costs and KPIs in Rust
//! ([`kpis`], bead 4fhq.37.3). The ports and default connections come from the configuration alone
//! ([`declaration`]), while the wiring grows the channel's inputs.
//! Python is the master: every expression of the step keeps Python's order of operations and its `max` semantics
//! ([`hisim_component::numbers`]), so the same inputs give the same bits. Every enum member of `hisim/loadtypes.py`
//! and `hisim/config/channels.py` comes from `hisim_component::loadtypes` and `hisim_component::channels`.

pub mod building;
pub mod caching;
pub mod config;
pub mod declaration;
pub mod dynamic_component;
pub mod energy_ports;
pub mod information;
pub mod kpis;
pub mod ports;
pub mod solar_gains;

#[cfg(test)]
mod tests;

pub use building::BuildingTwin;
