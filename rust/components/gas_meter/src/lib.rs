//! HiSim's `GasMeter` as a whole plain Rust component, built from its realized configuration, the run's simulation
//! parameters and its ports as wired (D18 of the engine spec).
//!
//! [`GasMeterTwin`] implements [`hisim_component::Component`]; the PyO3 module `hisim_rust_gas_meter`
//! (`rust/components/gas_meter/python`) wraps it for mixed mode, and the Rust loop calls it directly. The constructor
//! does what Python's `GasMeter.__init__` and `i_prepare_simulation` (which is empty) do: read the configuration as
//! the dataclass declares it, refuse a gas that is neither natural gas nor green hydrogen, hold the step length and
//! the Wh one step of 1 kg/s of that gas carries, and start both references of the state at zero. The channels are
//! derived from the grown inputs' tags, weights and own units at the first step: gas burned and gas produced, each
//! as an energy per step in Wh or as a mass flow in kg/s. A wiring whose input unit disagrees with its channel's is
//! refused where Python raises, at the step, with Python's class and message.
//!
//! One Rust module per Python module the component uses:
//!
//! - [`gas_meter`]: `hisim/components/gas_meter.py`, `GasMeterConfig`, `__init__`, `sort_inputs_by_channel`,
//!   `i_simulate`, `GasMeterState` and `i_save_state` / `i_restore_state`;
//! - [`dynamic_component`]: `hisim/dynamic_component.py` and `hisim/config/channels.py`, the grown ports,
//!   `GasMeter.CHANNELS`, `get_channel`, `get_channel_inputs` and `get_dynamic_inputs`;
//! - [`loadtypes`]: `hisim/loadtypes.py`, `LoadTypes`, `Units`, `EnergyBalanceCarrier` and the three wiring tags;
//! - [`energy_port`]: `hisim/energy_port.py`, `carrier_of_fuel`, `lower_heating_value_in_joule_per_kg` and
//!   `kilowatt_hours_per_step`;
//! - [`configuration`]: `hisim/components/configuration.py`, `PhysicsConfig` of natural gas and green hydrogen;
//! - [`ports`]: the seven fixed outputs and one grown input bound to its position once.
//!
//! Every channel sum is Python 3.11's built-in `sum`: the integer `0` plus each value left to right in plain
//! floating point. Reports, costs and KPIs stay Python's. The hand-over's configuration, simulation parameters and
//! ports are the whole interface: nothing of Python's prepared internals is read.

pub mod configuration;
pub mod dynamic_component;
pub mod energy_port;
pub mod gas_meter;
pub mod loadtypes;
pub mod ports;

#[cfg(test)]
mod tests;

pub use gas_meter::GasMeterTwin;
