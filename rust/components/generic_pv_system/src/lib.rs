//! HiSim's `PVSystem` as a plain Rust whole component (D18, D19 and D20 of the engine spec).
//!
//! [`PvSystemTwin`] implements [`hisim_component::Component`]; the Python module `hisim_rust_pv_system`
//! (`rust/components/generic_pv_system/python`) wraps it for mixed mode, and the Rust loop calls it directly. It is
//! built from the component's interface alone: the realized `PVSystemConfig`, the run's
//! [`hisim_component::SimulationParameters`], its ports and the one sim repository entry it declares it reads, the
//! weather's series key digest. Before its first step it resolves the peak power and where the inverter's loss goes,
//! hashes the two bundled databases, builds the key of the produced series from the producer manifest the build
//! embedded, finds Python's cache entry by that key in the run's cache directories, in order, and reads the three
//! ratio columns. A miss is refused, not computed; the producer (`produce_pv_series`, pvlib) stays Python's
//! (bead 4fhq.63). The component writes and deletes no file.
//!
//! One Rust module per Python module it mirrors:
//!
//! - [`pv_system`]: `hisim/components/generic_pv_system/pv_system.py`, `__init__`, `i_prepare_simulation` on a cache
//!   hit, `build_calculation_inputs`, `cache_entry`, `i_simulate`, `released_heat_in_watt`, `i_save_state`,
//!   `i_restore_state`, and the three post-processing methods that report its KPIs and costs;
//! - [`calculation`]: `hisim/components/generic_pv_system/calculation.py`, the databases, `content_hash`,
//!   `PvSeriesInputs`, `PvSeriesColumn` and `PVLibModuleAndInverterEnum`;
//! - [`config`]: `hisim/components/generic_pv_system/config.py`, the rooftop power law, module table and
//!   peak-power contribution;
//! - [`caching`]: `hisim/caching/keys.py`, `client.py` and `local.py`, the key, the entry's name and its validation;
//! - [`ports`]: the eight weather inputs and the seven outputs `PVSystem.__init__` declares, bound once by name;
//! - [`declaration`]: what `PVSystem.__init__` declares, from the configuration and the run's parameters alone.
//!
//! `InstallationLocation` and its `releases_into_heated_zone` come from `hisim_component::loadtypes`, the generated
//! mirror of `hisim/loadtypes.py`; the enums of the component's own Python module stay in [`calculation`], declared
//! with `hisim_component::python_enum!`.
//!
//! The eight weather inputs are wired but no step reads them: the prepared series is keyed by the weather's own digest
//! and carries everything the step needs. After a run, the twin reports no KPI entries of its own, its opex (the
//! negative production and the capex's maintenance) and its capex (per kW, written back into the configuration). The
//! configuration's sizing, the reports and the rolling forecast of a predictive controller stay Python's.

pub mod caching;
pub mod calculation;
pub mod config;
pub mod declaration;
pub mod ports;
pub mod pv_system;

#[cfg(test)]
mod tests;

pub use pv_system::PvSystemTwin;
