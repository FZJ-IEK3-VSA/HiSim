//! An energy-system file run in Rust alone (spec §4.10, beads 4fhq.73 and 4fhq.38): read, configure, size, declare,
//! wire, plan, build every component from its configuration and run the loop with every component native.
//!
//! One module per Python module or stage it mirrors:
//! - [`authored`]: `build_energy_system`, from an authored file through configuring and sizing to the components a
//!   realized record would give the planner;
//! - [`executor`]: `hisim/energy_system/executor.py` after sizing, the shared later steps, the plan and the run;
//! - [`twins`]: `hisim/rust_engine/twins.py`, a whole component's hand-over written from the wired system;
//! - [`rust_loop`]: `hisim/rust_engine/rust_loop.py`'s `plan_of`, the engine's plan with every component native;
//! - [`postprocessing_options`]: `hisim/postprocessingoptions.py`, the four options a pure Rust run mirrors;
//! - [`postprocessing`]: `hisim/postprocessing/postprocessing_main.py`'s `PostProcessor.run`, the components' KPIs,
//!   the two cost tables, `KpiGenerator` and the text of `all_kpis.json`.
//!
//! [`executor`] also joins the stages that write a run's two records (bead 4fhq.36.5): it configures and sizes an
//! authored file as [`authored`] does, builds the audit from both and renders the realized record and the parameter
//! record through `hisim-wiring`'s writers.
//!
//! The oracle is Python: both plans equal the one `plan_of` writes for the same system built by Python, the run's
//! series equal Python's run of the record (`tests/test_rust_executor.py`), the whole run writes Python's
//! `all_kpis.json` (`tests/test_rust_pure_run.py`) and the two records are Python's byte for byte
//! (`tests/rust_twins/test_realized_records.py`).

pub mod authored;
pub mod executor;
pub mod postprocessing;
pub mod postprocessing_options;
pub mod rust_loop;
pub mod twins;

pub use authored::build_energy_system;
pub use executor::{
    parameters_text, plan_of_authored, plan_of_record, planned_authored_of, planned_record_of,
    realized_parameters_text, realized_record_text, run_plan, run_plan_with_components, write_parameters,
    write_records, Machine, PlannedRun,
};
pub use postprocessing::{
    all_kpis_of_authored, all_kpis_of_planned, all_kpis_of_record, postprocess_finished_run, PostProcessedRun,
};
