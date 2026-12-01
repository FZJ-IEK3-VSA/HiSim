//! `hisim/energy_system/executor.py` after sizing: a realized record run in Rust alone (spec §4.10, bead 4fhq.73).
//!
//! [`plan_of_record`] reads the record and its parameters (bead 4fhq.71), asks every component for its declaration
//! (`Component::declare`, bead 4fhq.72), builds the constructed system from the declarations and the record's input
//! items, plans the wiring with the planner the Python harness checks, computes the loop plan and writes every
//! component's whole hand-over, publishers first so a reader's hand-over carries what they published (D20). The result
//! is the plan `hisim.rust_engine.rust_loop.plan_of` writes for the same system with every component native. [`run_plan`]
//! runs it on the engine and gives every output's series in slot order.

use std::collections::BTreeMap;

use hisim_component::{Declaration, Fields, Handover, Refusal, SimulationParameters};
use hisim_engine::{
    parse_plan, CallbackComponent, Loop, LoopError, LoopHooks, LoopOutput, Step, TwinRegistry, TwinSpec,
};
use hisim_wiring::constructed_system::{ComponentEntry, ConstructedSystem};
use hisim_wiring::realized_record_json;
use hisim_wiring::wiring::WiringPlanner;
use serde_json::{json, Value};

use crate::rust_loop::{plan_of, Native};
use crate::twins::{whole_handover, PlannedSystem, RecordComponent};

/// What a run's parameters leave to the machine it runs on: where the prepared data lies and where the shipped
/// inputs are (`simulation_parameters_of`'s `cache_directories` and `inputs_directory`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Machine {
    /// `SimulationParameters.cache_locations().directories`: the cache directories, read in order.
    pub cache_directories: Vec<String>,
    /// `hisim.utils.get_input_directory()`: the directory of the shipped inputs.
    pub inputs_directory: String,
}

/// The loop plan of a realized record with every component native, as `rust_loop.plan_of` writes it.
///
/// `declared_elsewhere` holds declarations by the component's name in the file, used only for a component whose
/// Rust type does not declare yet (`NotImplementedError`), so a run can be checked before every declaration exists.
///
/// # Errors
/// The record reader's refusals; a `NotImplementedError` refusal for a class no Rust component mirrors or one that
/// does not declare and has no declaration given; a component's refusal of its configuration; the planner's first
/// refusal; a `KeyError` refusal for a repository entry nobody publishes.
pub fn plan_of_record(
    record_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    machine: &Machine,
    declared_elsewhere: &BTreeMap<String, Declaration>,
) -> Result<Value, Refusal> {
    let reading: Value = serde_json::from_str(&realized_record_json(record_text, parameters_text, path_roots_json)?)
        .map_err(|error| Refusal::value_error(format!("The record's reading is not JSON: {error}.")))?;
    let components = record_components(&reading)?;
    let simulation_parameters = with_machine(&reading["simulation_parameters"], machine)?;
    let parameters: SimulationParameters = serde_json::from_value(simulation_parameters.clone())
        .map_err(|error| Refusal::value_error(format!("The run's parameters are not readable: {error}.")))?;
    let registry = TwinRegistry::standard();
    let specs = components.iter().map(|component| spec_of(&registry, component)).collect::<Result<Vec<_>, _>>()?;
    let mut declarations = BTreeMap::new();
    for (component, spec) in components.iter().zip(&specs) {
        declarations.insert(component.name.clone(), declare(spec, component, &parameters, declared_elsewhere)?);
    }
    let system = constructed_system(&reading, &components, &declarations, parameters.seconds_per_timestep)?;
    let mut planner = WiringPlanner::new(&system)?;
    let wiring = planner.plan(&system)?;
    if let Some(first) = planner.refusals.first() {
        return Err(Refusal::value_error(first.message()));
    }
    let loop_plan = wiring.wired_system.loop_plan()?;
    let planned =
        PlannedSystem { proxies: planner.components.proxies(), wires: &wiring.wires, declarations: &declarations };
    let natives = handovers_in_publisher_order(&components, &specs, &planned, &simulation_parameters)?;
    plan_of(&loop_plan, parameters.timesteps, parameters.seconds_per_timestep, natives)
}

/// The realized record's components, in file order.
///
/// # Errors
/// A `ValueError` refusal for a reading without its components or with a component lacking a field.
fn record_components(reading: &Value) -> Result<Vec<RecordComponent>, Refusal> {
    let entries = reading["components"]
        .as_array()
        .ok_or_else(|| Refusal::value_error("The record's reading holds no components."))?;
    entries
        .iter()
        .map(|entry| {
            let text = |key: &str| {
                entry[key].as_str().map(str::to_string).ok_or_else(|| {
                    Refusal::value_error(format!("A component of the record's reading has no {key}: {entry}."))
                })
            };
            Ok(RecordComponent {
                name: text("name")?,
                runtime_name: text("runtime_name")?,
                class_path: text("class")?,
                config_class: text("config_class")?,
                config: entry["config"].clone(),
                items: entry["items"].as_array().cloned().unwrap_or_default(),
            })
        })
        .collect()
}

/// `simulation_parameters_of`: the record's parameters with the machine's two entries.
///
/// # Errors
/// A `ValueError` refusal if the reading's parameters are not an object.
fn with_machine(parameters: &Value, machine: &Machine) -> Result<Value, Refusal> {
    let mut parameters = parameters
        .as_object()
        .cloned()
        .ok_or_else(|| Refusal::value_error("The record's reading holds no simulation parameters."))?;
    parameters.insert("cache_directories".into(), json!(machine.cache_directories));
    parameters.insert("inputs_directory".into(), json!(machine.inputs_directory));
    Ok(Value::Object(parameters))
}

/// The registered twin that mirrors a record component's class.
///
/// # Errors
/// A `NotImplementedError` refusal for a class no Rust component mirrors: the run cannot fall back to Python.
fn spec_of<'a>(registry: &'a TwinRegistry, component: &RecordComponent) -> Result<&'a TwinSpec, Refusal> {
    registry.for_class(&component.class_path).ok_or_else(|| {
        Refusal::new(
            "NotImplementedError",
            format!(
                "{} is a {}, which no Rust component mirrors: a run without Python cannot build it.",
                component.name, component.class_path
            ),
        )
    })
}

/// The component's declaration from its realized configuration, or the one given for a type that does not declare.
///
/// # Errors
/// The component's refusal of its configuration, or its `NotImplementedError` when no declaration is given instead.
fn declare(
    spec: &TwinSpec,
    component: &RecordComponent,
    parameters: &SimulationParameters,
    declared_elsewhere: &BTreeMap<String, Declaration>,
) -> Result<Declaration, Refusal> {
    let config: Fields = serde_json::from_value(component.config.clone()).map_err(|error| {
        Refusal::value_error(format!("The configuration of {} is not an object: {error}.", component.name))
    })?;
    match spec.declare(&config, parameters) {
        Err(refusal) if refusal.class_name == "NotImplementedError" => {
            declared_elsewhere.get(&component.name).cloned().ok_or(refusal)
        }
        declared => declared,
    }
}

/// `constructed_system_of`: every component's entry from its declaration, its default feeds from every participant
/// (`Declaration::feeds_from`, by the participant's name in the file) and its input items.
///
/// # Errors
/// A `ValueError` refusal if an entry does not read back through the constructed system's strict reader.
fn constructed_system(
    reading: &Value,
    components: &[RecordComponent],
    declarations: &BTreeMap<String, Declaration>,
    seconds_per_timestep: i64,
) -> Result<ConstructedSystem, Refusal> {
    let mut entries = Vec::with_capacity(components.len());
    for component in components {
        let declaration = &declarations[&component.name];
        let default_feeds = components
            .iter()
            .map(|participant| {
                let feeds =
                    declaration.feeds_from(&declarations[&participant.name], participant.name == component.name);
                (participant.name.clone(), feeds)
            })
            .collect();
        let names = (component.name.as_str(), component.runtime_name.as_str());
        entries.push(ComponentEntry::from_declaration(names, declaration, &default_feeds, &component.items)?);
    }
    let text = |key: &str| reading[key].as_str().unwrap_or_default().to_string();
    Ok(ConstructedSystem {
        name: text("name"),
        setup_kind: text("setup_kind"),
        seconds_per_timestep,
        components: entries,
    })
}

/// Every component's native entry in file order, the hand-overs written publishers first: a component is written
/// once every entry it reads is in the repository, and a publisher is built to give its entries (D20).
///
/// # Errors
/// A `KeyError` refusal for the first component whose read nobody publishes, or a publisher's own refusal.
fn handovers_in_publisher_order(
    components: &[RecordComponent],
    specs: &[&TwinSpec],
    planned: &PlannedSystem<'_>,
    simulation_parameters: &Value,
) -> Result<Vec<Native>, Refusal> {
    let mut repository: BTreeMap<String, Value> = BTreeMap::new();
    let mut natives: Vec<Option<Native>> = vec![None; components.len()];
    while let Some(position) = next_writable(specs, &natives, &repository) {
        let (component, spec) = (&components[position], specs[position]);
        let handover = whole_handover(spec, component, planned, simulation_parameters, &repository)?;
        if !spec.publishes.is_empty() {
            let built = Handover::parse(&handover.to_string())?;
            repository.extend(spec.published_after_construction(&built)?);
        }
        natives[position] = Some(Native { twin: spec.name.to_string(), handover });
    }
    let mut written = Vec::with_capacity(components.len());
    for (position, native) in natives.into_iter().enumerate() {
        match native {
            Some(native) => written.push(native),
            // No publisher gives what this component reads: its hand-over names the missing entry.
            None => {
                whole_handover(specs[position], &components[position], planned, simulation_parameters, &repository)?;
            }
        }
    }
    Ok(written)
}

/// The first component in file order not written yet whose reads are all published, or `None`.
fn next_writable(
    specs: &[&TwinSpec],
    natives: &[Option<Native>],
    repository: &BTreeMap<String, Value>,
) -> Option<usize> {
    (0..specs.len()).find(|&position| {
        natives[position].is_none() && specs[position].reads.iter().all(|key| repository.contains_key(*key))
    })
}

/// A component the loop never calls back: every component of a run without Python is native.
enum NoCallback {}

impl CallbackComponent<(), Refusal> for NoCallback {
    fn gather(&mut self, _context: &(), _values: &[f64]) -> Result<(), Refusal> {
        match *self {}
    }

    fn restore_state(&mut self, _context: &()) -> Result<(), Refusal> {
        match *self {}
    }

    fn simulate(&mut self, _context: &(), _step: Step) -> Result<(), Refusal> {
        match *self {}
    }

    fn scatter(&mut self, _context: &(), _values: &mut [f64]) -> Result<(), Refusal> {
        match *self {}
    }

    fn save_state(&mut self, _context: &()) -> Result<(), Refusal> {
        match *self {}
    }
}

/// The loop's hooks of a run without Python: no signals, no progress messages, the loop's own pass-limit error.
struct Quiet;

impl LoopHooks<(), Refusal> for Quiet {}

/// Run a plan of native components on the engine: every value of every step, in slot order, and the pass counts.
///
/// # Errors
/// The plan's refusal, a component's refusal, or the loop's pass-limit error.
pub fn run_plan(plan: &Value) -> Result<LoopOutput, Refusal> {
    let plan = parse_plan(&plan.to_string())?;
    let callbacks: Vec<Option<NoCallback>> = plan.components.iter().map(|_| None).collect();
    let mut engine = Loop::new(plan, callbacks, Quiet)?;
    engine.run(&()).map_err(|error| match error {
        LoopError::Refusal(refusal) => refusal,
        other => Refusal::new("RuntimeError", other.to_string()),
    })
}
