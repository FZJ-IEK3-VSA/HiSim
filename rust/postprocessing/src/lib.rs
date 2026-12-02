//! `hisim/postprocessing/` in Rust: what a run hands its post-processing and the KPIs it computes from it (bead
//! 4fhq.37).
//!
//! One module per Python module it mirrors:
//! - [`component`]: `hisim/component.py`'s post-processing half, the KPI and cost methods every twin implements;
//! - [`postprocessing_datatransfer`]: `hisim/postprocessing/postprocessing_datatransfer.py`, the run's result columns
//!   with the output each one belongs to;
//! - [`cost_and_emission_computation`]: `hisim/postprocessing/cost_and_emission_computation/`, the capex helpers;
//! - [`kpi_computation`]: `hisim/postprocessing/kpi_computation/`, the KPI entries, their tags and sources, the
//!   helpers a component's KPIs are computed with, and a building's general and cost KPIs.
//!
//! A component crate depends on this one to report its KPIs; it depends on `hisim-component` alone otherwise. The
//! oracle is Python: an entry serializes as `KpiEntry.to_dict` writes it, and a helper gives the bits Python's does.

pub mod component;
pub mod cost_and_emission_computation;
pub mod kpi_computation;
pub mod postprocessing_datatransfer;

pub use component::{
    capital_cost_data, component_kpi_entries, CapexCostDataClass, ComponentKpis, ComponentRun, OpexCostDataClass,
};
pub use cost_and_emission_computation::capex_computation::CapexComputationHelperFunctions;
pub use kpi_computation::kpi_preparation::KpiPreparation;
pub use kpi_computation::kpi_structure::{
    KpiAddressStep, KpiEntry, KpiHelperClass, KpiSource, KpiTagEnumClass, KpiValue,
};
pub use postprocessing_datatransfer::{OutputColumn, Results};
