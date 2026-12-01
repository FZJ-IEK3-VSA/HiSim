//! The weather producer of `hisim/components/weather/calculation.py` (`produce_weather_series`), the Rust twin that
//! computes a cache miss itself (D19 of `roadmap/rust_ideas/renovisor_rust_engine_spec.md`).
//!
//! The producer turns one data source's raw file into the full-year frame the weather caches under its key: read the
//! file with its source's reader, bring every column to one minute, compute the sun position and the extraterrestrial
//! irradiance, aggregate to the step length, add the daily average temperature, and label every row in the source's
//! standard time. Its oracle is Python's producer, compared column by column by
//! `tests/rust_producers/test_weather_series.py`.
//!
//! The crate lies beside the weather component's (`rust/components/weather/`), as `calculation.py` lies beside
//! `weather.py` in the Python package `hisim/components/weather/`: the component finds and reads the cached frame,
//! this crate makes it. One module per Python module it mirrors:
//!
//! - [`calculation`]: `hisim/components/weather/calculation.py` -- the readers, the producer and its refusals;
//! - [`solarposition`]: `pvlib/solarposition.py` -- `get_solarposition`, `spa_python`;
//! - [`spa`]: `pvlib/spa.py` -- the NREL SPA in numpy (`nrel_numpy`);
//! - [`irradiance`]: `pvlib/irradiance.py` -- `get_extra_radiation` (Spencer);
//! - [`window_offset`]: `hisim/window_offset.py` -- `WindowOffset.standard_time_labels`;
//! - [`simulation_day`]: `hisim/simulation_day.py` -- `SimulationDay.timesteps_per_day`;
//! - [`resample`], [`time_index`]: the pandas operations reproduced below the bits, numpy's sums coming from
//!   `hisim_component::numpy_reductions`;
//! - [`transcendentals`]: the libm and numpy scalar functions every other module calls, with their property tables.

pub mod calculation;
pub mod irradiance;
pub mod resample;
pub mod simulation_day;
pub mod solarposition;
pub mod spa;
pub mod time_index;
pub mod transcendentals;
pub mod window_offset;

pub use calculation::{produce_weather_series, produce_weather_series_json, ProducedFrame, WeatherSeriesInputs};
