//! `hisim/config/`: the declarative sizing kernel, in plain Rust.
//!
//! Python is the master. The modules mirror the Python modules one for one: [`laws`] is `laws.py`, [`context`] is
//! `context.py`, [`contributions`] is `contributions.py`, [`sizing`] is `sizing.py`, [`engine`] is `engine.py` and
//! [`report`] is `report.py`. [`sizing_bridge`] mirrors `hisim/energy_system/sizing_bridge.py`: it translates a
//! configured system's written blocks into a component's hand-over form, runs the engine and renders its answer.
//! `sized_handover` gives a resolved configuration back in the hand-over `Fields` form a planner declares from.
//!
//! Laws are data from `rust/energy_system/config_manifest.json`; only a function law and a contribution are code. The
//! kernel asks a [`ClassCode`] registry for that code and names no component itself.

pub mod context;
pub mod contributions;
pub mod engine;
pub mod laws;
pub mod report;
pub mod sizing;
pub mod sizing_bridge;

pub use context::{RunPaths, Size, SizingContext};
pub use contributions::{ClassCode, Contribution, DeclaredContribution, FactContribution, FactValues};
pub use engine::{parse_sources, resolve_all, SizingFactEngine, SourceReference, Sources};
pub use laws::{Cardinality, FunctionLaw, OwnFieldsView, Rule, SizingLaw};
pub use report::{FactLookupRecord, LookupMode, ResolutionReport};
pub use sizing::{ClassSpec, WrittenConfig};
pub use sizing_bridge::sized_handover;
