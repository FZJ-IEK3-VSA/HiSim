//! HiSim's heat pump `MoreAdvancedHeatPumpHPLib` as a whole Rust component, in plain Rust.
//!
//! [`heat_pump::HeatPumpTwin`] implements [`hisim_component::Component`]; `from_handover` builds it from the realized
//! configuration, the run's simulation parameters and its ports, deriving what Python's `__init__` and
//! `i_prepare_simulation` do. The Python module `hisim_rust_heat_pump`
//! (`rust/components/more_advanced_heat_pump/heat_pump/python`) wraps it for mixed mode, and the Rust loop calls it directly. One module per
//! Python module, so a change there points at its Rust mirror:
//!
//! - [`heat_pump`]: `heat_pump.py`, the construction, step, state and hplib result cache;
//! - [`kpis`]: `heat_pump.py`'s post-processing half, the KPI entries, opex and capex;
//! - [`hplib_operation`]: `hplib_operation.py`, the values a step passes between its functions;
//! - [`backup_rod`]: `backup_rod.py`, the backup heating rod;
//! - [`declaration`]: what `MoreAdvancedHeatPumpHPLib.__init__` declares from its configuration alone;
//! - [`carnot_cop`]: `carnot_cop.py`, the Carnot-efficiency COP and the heat pump that applies it;
//! - [`seasonal_cop`]: `seasonal_cop.py`, EN 14825's rating and the SCOP calibration;
//! - [`hplib`]: the hplib library's database, generic fit and heat pump;
//! - [`minpack`]: SciPy's MINPACK `lmdif` for hplib's one-parameter fit;
//! - [`pumps`]: `hisim/subcomponents/pumps.py`, the fixed-flow pump;
//! - [`ports`]: the component's inputs and outputs.

pub mod backup_rod;
pub mod carnot_cop;
pub mod declaration;
pub mod heat_pump;
pub mod hplib;
pub mod hplib_operation;
pub mod kpis;
pub mod minpack;
pub mod ports;
pub mod pumps;
pub mod seasonal_cop;

pub use heat_pump::HeatPumpTwin;
