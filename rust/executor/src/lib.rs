//! A realized energy-system record run in Rust alone (spec §4.10, bead 4fhq.73): read, declare, wire, plan, build
//! every component from its configuration and run the loop with every component native.
//!
//! One module per Python module it mirrors:
//! - [`executor`]: `hisim/energy_system/executor.py` after sizing, the record into the plan and the plan into a run;
//! - [`twins`]: `hisim/rust_engine/twins.py`, a whole component's hand-over written from the wired system;
//! - [`rust_loop`]: `hisim/rust_engine/rust_loop.py`'s `plan_of`, the engine's plan with every component native.
//!
//! The oracle is Python: the plan equals the one `plan_of` writes for the same system built by Python, and the run's
//! series equal Python's run of the record (`tests/test_rust_executor.py`).

pub mod executor;
pub mod rust_loop;
pub mod twins;

pub use executor::{plan_of_record, run_plan, Machine};
