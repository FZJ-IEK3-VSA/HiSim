//! HiSim's domestic-hot-water tank `SimpleDHWStorage` as a whole Rust component, in plain Rust.
//!
//! [`DhwStorageTwin`] implements [`hisim_component::Component`]: the PyO3 module `hisim_rust_dhw_storage`
//! (`rust/components/simple_water_storage/simple_dhw_storage/python`) wraps it for mixed mode, and a Rust loop can call it directly. It is built
//! from the component's interface alone — its realized configuration, the run's simulation parameters and its ports
//! as wired — and derives everything Python's `__init__`, `build()` and `i_prepare_simulation` derive: the water
//! mass, heat capacity, loss coefficient, tap and mains temperatures, the step length, the initial state, the
//! surrounding-temperature input of the installation location and the refusal of a coil wired by half.
//!
//! The tank is one fully mixed water node with two charging coils, a thermostatic tap valve and a standby loss to
//! the temperature of where it stands. Its step is a pure function of the state saved at the start of the timestep
//! and the inputs of this pass, so repeated fixed-point passes give the same answers.
//!
//! One module per Python module the component uses:
//! - [`simple_water_storage`]: `hisim/components/simple_water_storage.py`, the configuration, the construction, the
//!   value objects of the tank step, the mixing valve, the bracketed solve, the module's own `IllinoisSide` enum
//!   (declared with `hisim_component::python_enum!`) and the [`DhwStorageTwin`] lifecycle;
//! - [`configuration`]: `hisim/components/configuration.py`, the warm-water demand's temperature constants;
//! - [`declaration`]: `SimpleDHWStorage.__init__` and `SimpleWaterStorage`'s port, default-connection and
//!   energy-port declarations, from the realized configuration and the run's simulation parameters;
//! - [`kpis`]: `SimpleDHWStorage`'s KPI entries, opex and capex, and the two `SimpleWaterStorage` methods its KPI
//!   method calls (bead 4fhq.37.3);
//! - `hisim_component::loadtypes`: `hisim/loadtypes.py`'s `InstallationLocation`, load types, units and energy-port
//!   members, generated once for every crate; `hisim_component::channels` holds `DispatchRule` for aggregators,
//!   which this physics component declares no channels for;
//! - `hisim_component::Fields`: the realized configuration's typed reader and its enum wire decoder;
//! - `hisim_component::SimulationParameters`: `hisim/simulationparameters.py`'s run parameters, already validated;
//! - [`ports`]: the tank's inputs and outputs, bound to their positions once.
//!
//! The node step, `circuit_power_w` and the water constants come from `hisim-hydronics`, the checked twin of
//! `hisim/hydronics.py`; nothing here repeats that arithmetic.

pub mod configuration;
pub mod declaration;
pub mod kpis;
pub mod ports;
pub mod simple_water_storage;

pub use simple_water_storage::DhwStorageTwin;
