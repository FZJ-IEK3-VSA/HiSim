//! HiSim's occupancy, `UtspLpgConnector`, as a whole plain Rust component.
//!
//! [`UtspConnectorTwin`] implements [`hisim_component::Component`]; the Python module `hisim_rust_utsp_connector`
//! (`rust/components/loadprofilegenerator_utsp_connector/python`) wraps it for mixed mode, and the Rust loop calls it directly.
//! It is built from the realized configuration, the simulation parameters and the ports as wired, and
//! derives before its first step what Python's `__init__` (`build`) derived: in the predefined mode the
//! five shipped result files below the run's inputs directory, in the generator modes the cache entries
//! named by each request's legacy key. Every household's minute profile is cut to the run and the
//! households are summed as Python sums them. A missing or unvalidated entry is refused rather than
//! recomputed, because the LoadProfileGenerator and the UTSP client are still Python's.
//!
//! One module per Python module the component uses, so a change there points at its Rust mirror:
//!
//! - [`loadprofilegenerator_utsp_connector`][]: `hisim/components/loadprofilegenerator_utsp_connector.py`,
//!   the configuration, `build`, the profile sources, the legacy key, `i_simulate`, the warm-water branch,
//!   `i_save_state` and `i_restore_state`, and the class's KPI entries, opex and capex as `ComponentKpis`;
//! - [`configuration`][]: `hisim/components/configuration.py`, the warm-water temperatures and the water's
//!   heat capacity;
//! - [`base`][]: `hisim/config/base.py`'s `cache_key_view` and `dataclasses_json`'s `to_json` spelling;
//! - [`utils`][]: `hisim/utils.py`'s `HISIMPATH["occupancy"]`, `get_input_directory` and `get_cache_entry`;
//! - [`client`][] and [`local`][]: `hisim/caching/client.py` and `hisim/caching/local.py`, the read walk and
//!   the `.cache.meta` validation of a legacy entry;
//! - [`ports`][]: the two warm-water inputs and the eight outputs of `UtspLpgConnector.__init__`;
//! - [`declaration`][]: what `UtspLpgConnector.__init__` declares, from the configuration alone (bead 4fhq.72).
//!
//! The car profiles, the flexibility and the reports stay Python's; the step holds no state and ignores
//! `force_convergence`. A configuration whose predictive control writes a 24 h forecast into Python's
//! simulation repository is refused at construction, because the component cannot reach that repository.

pub mod base;
pub mod client;
pub mod configuration;
pub mod declaration;
pub mod loadprofilegenerator_utsp_connector;
pub mod local;
pub mod ports;
pub mod utils;

#[cfg(test)]
mod tests;

pub use loadprofilegenerator_utsp_connector::UtspConnectorTwin;
