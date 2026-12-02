//! HiSim's weather `Weather` as a plain Rust whole component (D18, D19 of the engine spec).
//!
//! [`WeatherTwin`] implements [`hisim_component::Component`]; the Python module `hisim_rust_weather`
//! (`rust/components/weather/python`) wraps it for mixed mode, and the Rust loop calls it directly.
//! It is built from the component's interface alone: the realized `WeatherConfig`, the run's
//! [`hisim_component::SimulationParameters`] and its ports. Before its first step it reads the station
//! header of its data file, hashes the files its reader may open, computes the key of the produced
//! series from the producer manifest the build embedded and finds Python's cache entry by that key
//! in the run's cache directories, in order; a miss is refused, not computed. It then reads the
//! entry's twelve whole series and the row of the run's first timestep. One Rust module per Python
//! module it mirrors:
//!
//! - [`weather`]: `hisim/components/weather/weather.py`, `__init__`, `i_prepare_simulation` on a
//!   cache hit, `build_calculation_inputs`, `series_cache_key`, `cache_entry`, `read_series`,
//!   `i_simulate`, `i_save_state` and `i_restore_state`;
//! - [`calculation`]: `hisim/components/weather/calculation.py`, `WeatherDataSourceEnum`,
//!   `WeatherSourceFiles`, `StationHeader`, `get_coordinates` and `WeatherSeriesInputs`;
//! - [`config`]: `hisim/components/weather/config.py`, `WeatherConfig.identity` and its sizing contributions;
//! - [`caching`]: `hisim/caching/keys.py`, `client.py` and `local.py`, the key, the entry's name
//!   and its metadata check, over [`hisim_cache`]'s canonical JSON, key and CSV readers;
//! - [`ports`]: the twelve outputs `Weather.__init__` declares, bound by name once;
//! - [`declaration`]: the ports, class, kind and absence of default wiring that a run without Python reads from the
//!   realized configuration and the simulation parameters alone.
//!
//! The producer, the raw data readers, the sun position and the reports stay Python's (bead
//! 4fhq.62). The repository entries Python publishes during preparation are for the run's other
//! components, which read the run's own; this component publishes none and writes no file.

pub mod caching;
pub mod calculation;
pub mod config;
pub mod declaration;
pub mod ports;
pub mod weather;

#[cfg(test)]
mod tests;

pub use weather::WeatherTwin;
