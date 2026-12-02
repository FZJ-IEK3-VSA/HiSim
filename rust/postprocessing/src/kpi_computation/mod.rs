//! `hisim/postprocessing/kpi_computation/`: the KPIs of a run.
//!
//! - [`kpi_structure`]: `kpi_structure.py`, a KPI entry, its tag and source, and `KpiHelperClass`;
//! - [`kpi_preparation`]: `kpi_preparation.py`'s general KPIs, its cost and emission entries, and the component
//!   entries one building's collection begins with;
//! - [`kpi_address`]: `kpi_address.py`, the collection key of an address and the name of `all_kpis.json`;
//! - [`compute_kpis`]: `compute_kpis.py`'s `KpiGenerator`, which builds and tag-sorts every building's collection.

pub mod compute_kpis;
pub mod kpi_address;
pub mod kpi_preparation;
pub mod kpi_structure;
