//! HiSim's space-heating controller `MoreAdvancedHeatPumpHPLibControllerSpaceHeating` as a whole plain-Rust
//! component, built from its interface alone.
//!
//! [`HeatPumpControllerShTwin`] implements [`hisim_component::Component`]; the Python module
//! `hisim_rust_heat_pump_controller_sh` (`rust/components/more_advanced_heat_pump/controller_space_heating/python`) wraps it for mixed mode,
//! and the Rust loop calls it directly. Its `from_handover` reads only the realized configuration, the run's
//! simulation parameters (`handover.parameters()?`) and its ports as wired. It does what Python's `__init__` and
//! `build()` do: hold the configuration, refuse a control law other than 1 or 2 and control mode 2 with an emitter
//! other than floor heating, and bind the inputs and outputs. Python's `i_prepare_simulation` is `pass`; the two
//! references of the explicit-state lifecycle start at `initial_state`. No prepared internals cross the boundary.
//!
//! One module per Python module the component uses, so a change there points at its Rust mirror:
//!
//! - [`controller_space_heating`]: `hisim/components/more_advanced_heat_pump/controller_space_heating.py`, the
//!   configuration and its checks, the mode, the state record, the two hysteresis laws, the target, the PV-mode
//!   ratio and the outputs;
//! - [`kpis`]: the same Python module's post-processing half, the class's KPI entries, opex and capex;
//! - `hisim_component::explicit_state_controller`: `hisim/explicit_state_controller.py`, the lifecycle of a controller
//!   whose whole memory is one immutable record held by two references;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadRule` and `StartOfStepPartLoadRule`/`StartOfStepPartLoadControl`
//!   as far as this controller uses them, including the construction of the part-load threshold and port names;
//! - [`declaration`]: `__init__`'s ports, default connections and the feed rule, as a run without Python reads them
//!   from the configuration and the simulation parameters alone;
//! - [`heating_curve`]: `hisim/components/heating_curve.py`, `HeatDistributionSystemType`'s wire names;
//! - `hisim_component::ComponentInput`: `hisim/component.py`, an input's full name;
//! - [`ports`]: the ten inputs and four outputs, bound by name once, at construction.
//!
//! Python is the master: every expression keeps its operations in Python's order and its `min`/`max` semantics, so
//! the same inputs give the same bits. `get_state` and `set_state` stay for debugging, with the kinds Python's
//! `NamedTuple` declares.

pub mod controller_space_heating;
pub mod declaration;
pub mod heating_curve;
pub mod kpis;
pub mod part_load;
pub mod ports;

#[cfg(test)]
mod tests;

pub use controller_space_heating::HeatPumpControllerShTwin;
