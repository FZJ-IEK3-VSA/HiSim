//! `hisim/postprocessing/` in Rust: what a run hands its post-processing and the KPIs it computes from it (bead
//! 4fhq.37).
//!
//! One module per Python module it mirrors:
//! - [`component`]: `hisim/component.py`'s post-processing half, the KPI and cost methods every twin implements;
//! - [`postprocessing_datatransfer`]: `hisim/postprocessing/postprocessing_datatransfer.py`, the run's result columns
//!   with the output each one belongs to;
//! - [`cost_and_emission_computation`]: `hisim/postprocessing/cost_and_emission_computation/`, the capex helpers;
//! - [`kpi_computation`]: `hisim/postprocessing/kpi_computation/`, the KPI entries, their tags and sources, the
//!   helpers a component's KPIs are computed with, a building's general and cost KPIs, the generator that gathers
//!   every building's collection and sorts it by tag;
//! - [`postprocessing_main`]: `hisim/postprocessing/postprocessing_main.py`'s `all_kpis.json` writer.
//!
//! A component crate depends on this one to report its KPIs; it depends on `hisim-component` alone otherwise. The
//! oracle is Python: an entry serializes as `KpiEntry.to_dict` writes it, and a helper gives the bits Python's does.

pub mod component;
pub mod cost_and_emission_computation;
pub mod kpi_computation;
pub mod postprocessing_datatransfer;
pub mod postprocessing_main;

pub use component::{
    capital_cost_data, component_kpi_entries, CapexCostDataClass, ComponentIdentity, ComponentKpis, ComponentRun,
    OpexCostDataClass,
};
pub use cost_and_emission_computation::capex_computation::CapexComputationHelperFunctions;
pub use cost_and_emission_computation::opex_and_capex_cost_calculation::{
    capex_calculation, opex_calculation, ComponentRole, CostTable, CostedComponent, TableInputs,
};
pub use kpi_computation::compute_kpis::{KpiGenerator, KpiGeneratorInputs, SortedKpiCollection};
pub use kpi_computation::kpi_address::{KpiAddress, ALL_KPIS_FILE_NAME};
pub use kpi_computation::kpi_preparation::{ComponentKpiEntries, KpiPreparation, UnsortedKpiCollection};
pub use kpi_computation::kpi_structure::{
    KpiAddressStep, KpiEntry, KpiHelperClass, KpiSource, KpiTagEnumClass, KpiValue,
};
pub use postprocessing_datatransfer::{OutputColumn, Results};
pub use postprocessing_main::{write_kpis_to_json_file, write_kpis_to_json_file_in_result_directory};
