//! HiSim's weather `Weather` as a plain Rust twin of its Python step.
//!
//! [`WeatherTwin`] implements [`hisim_twin::Twin`]; the Python module `hisim_rust_weather`
//! (`rust/python/hisim-rust-weather`) wraps it for mixed mode, and the Rust loop calls it directly. One module per
//! Python module the step uses, so a change there points at its Rust mirror:
//!
//! - [`weather`]: `hisim/components/weather/weather.py`, `i_simulate`, `i_save_state` and `i_restore_state`, the
//!   twelve series over the run's window and the timestep the step last published;
//! - [`ports`]: the twelve outputs `Weather.__init__` declares, bound by name once, at construction.
//!
//! Preparation stays in Python: `weather_extra` hands over each series already cut to the run's window, so the step
//! reads row `timestep` of the window instead of row `window_offset_in_timesteps + timestep` of the source's year.
//! The step has no inputs, does not change anything a save or restore would copy, and publishes each of its twelve
//! outputs once per timestep: the pressure series is in hPa and its output in Pa, so only that value is multiplied.
//! A hand-over of a weather that publishes the 24 h temperature forecast into the simulation repository is refused
//! at construction, since a twin cannot reach that repository.

pub mod ports;
pub mod weather;

#[cfg(test)]
mod tests;

pub use weather::WeatherTwin;
