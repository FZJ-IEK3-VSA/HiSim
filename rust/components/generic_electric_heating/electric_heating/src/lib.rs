//! HiSim's direct electric heater `ElectricHeating` as a whole Rust component, in the shared `hisim-component` contract.
//!
//! [`ElectricHeatingTwin`] implements [`hisim_component::Component`]; the PyO3 module `hisim_rust_electric_heating`
//! (`rust/components/generic_electric_heating/electric_heating/python`) wraps it for mixed mode, and the Rust loop can call it directly. The
//! constructor mirrors Python's `__init__` and `i_prepare_simulation` from the realized configuration, the run's
//! simulation parameters and the ports as wired; it reads nothing of Python's internals. The heater keeps no state:
//! its hot-water circuit's pump is built once, and every step reads its inputs, runs the hot-water circuit or idles
//! it, covers the building's demand and publishes the heat and the electricity, which equals it.
//!
//! One module per Python module the component uses:
//! - [`generic_electric_heating`]: `hisim/components/generic_electric_heating.py`, `ElectricHeatingConfig`,
//!   `__init__`, the configuration's realized fields, the step and its helpers;
//! - [`dual_circuit_system`]: `hisim/components/dual_circuit_system.py`, `HeatingMode`,
//!   `DiverterValve.CHARGING_MODES` and `DualCircuitHotWater.return_temperature_in_celsius`;
//! - [`pumps`]: `hisim/subcomponents/pumps.py`, `ControllerLiftPump` and `PumpedWater`;
//! - [`ports`]: the component's inputs and outputs, bound to their positions once.
//!
//! `hisim/hydronics.py`'s circuits and constants come from the shared `hisim-hydronics` crate.

pub mod dual_circuit_system;
pub mod generic_electric_heating;
pub mod ports;
pub mod pumps;

/// The whole component, re-exported at the crate root for the Python extension module.
pub use generic_electric_heating::ElectricHeatingTwin;
