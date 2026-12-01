//! HiSim's solar thermal system collector circuit, `SolarThermalSystem`, as a whole plain Rust component.
//!
//! [`SolarThermalSystemTwin`] implements [`hisim_component::Component`] from the component's interface alone: the
//! realized configuration, the run's simulation parameters and its ports as wired. It derives what Python's
//! `__init__` and `i_prepare_simulation` derive -- the state, the collector's area, curve and pump, the part-load
//! command and the empty plane-of-array key -- and then steps, saves and restores as Python's `i_simulate`,
//! `i_save_state` and `i_restore_state` do. It reads no attributes, state kinds, state paths, extra, sim repository
//! entry or prepared cache data of the hand-over.
//!
//! One module per Python module the component uses:
//! - [`solar_thermal_system`]: `hisim/components/solar_thermal_system.py`, the configuration, the efficiency curve,
//!   the state, the constructor and the step;
//! - [`pvlib_irradiance`]: `pvlib/irradiance.py` and `pvlib/tools.py`, the two calls the collector makes;
//! - [`pumps`]: `hisim/subcomponents/pumps.py`, `FixedLiftPump` and `PumpedWater`;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadCommand` and `PartLoadRule.validated_ratio`;
//! - [`ports`]: the input and output positions of `SolarThermalSystem.__init__`.
//!
//! The water's heat capacity and `FluidStream` come from `hisim-hydronics`, the twin of `hisim/hydronics.py`.

pub mod part_load;
pub mod ports;
pub mod pumps;
pub mod pvlib_irradiance;
pub mod solar_thermal_system;

#[cfg(test)]
mod tests;

pub use solar_thermal_system::SolarThermalSystemTwin;
