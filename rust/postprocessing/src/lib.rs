//! `hisim/postprocessing/` in Rust: what a run hands its post-processing and the KPIs it computes from it (bead
//! 4fhq.37).
//!
//! One module per Python module it mirrors:
//! - [`postprocessing_datatransfer`]: `hisim/postprocessing/postprocessing_datatransfer.py`, the run's result columns
//!   with the output each one belongs to;
//! - [`kpi_computation`]: `hisim/postprocessing/kpi_computation/`, the KPI entries, their tags and sources, and the
//!   helpers a component's KPIs are computed with.
//!
//! A component crate depends on this one to report its KPIs; it depends on `hisim-component` alone otherwise. The
//! oracle is Python: an entry serializes as `KpiEntry.to_dict` writes it, and a helper gives the bits Python's does.

pub mod kpi_computation;
pub mod postprocessing_datatransfer;

pub use kpi_computation::kpi_structure::{
    KpiAddressStep, KpiEntry, KpiHelperClass, KpiSource, KpiTagEnumClass, KpiValue,
};
pub use postprocessing_datatransfer::{OutputColumn, Results};
