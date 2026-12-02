//! `hisim/energy_system/executor.py`: the plan of a run in Rust alone (spec §4.10, beads 4fhq.73 and 4fhq.38).
//!
//! [`planned_record_of`] reads a realized record and its parameters (bead 4fhq.71); [`planned_authored_of`] starts one
//! stage earlier, configuring and sizing the authored file (beads 4fhq.36.2–.36.4). Both give [`plan_of_reading`] the
//! same components — names, classes, sized configurations in the hand-over form, and input items — and it asks every
//! component for its declaration (`Component::declare`, bead 4fhq.72), builds the constructed system from the
//! declarations and input items, plans the wiring with the planner the Python harness checks, computes the loop plan
//! and writes every component's whole hand-over, publishers first so a reader's hand-over carries what they published
//! (D20). Besides the plan `hisim.rust_engine.rust_loop.plan_of` writes, the [`PlannedRun`] keeps the declarations,
//! grown proxies and loop plan a run's post-processing needs to describe `all_outputs`. [`run_plan`] runs the plan on
//! the engine and gives every output's series in slot order; [`run_plan_with_components`] also hands the run's native
//! components back for KPIs and costs.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

use hisim_component::{Declaration, Fields, Handover, Refusal, SimulationParameters};
use hisim_config::WrittenConfig;
use hisim_engine::{
    parse_plan, CallbackComponent, Loop, LoopError, LoopHooks, LoopOutput, NativeComponent, Step, TwinRegistry,
    TwinSpec,
};
use hisim_postprocessing::{ComponentIdentity, OutputColumn, Results};
use hisim_wiring::audit::{self, ComponentFacts, LawResolution};
use hisim_wiring::audit_records::AuditRecord;
use hisim_wiring::classes::ClassSpec;
use hisim_wiring::comments::{self, AnnotatedEmitter};
use hisim_wiring::configure::{self, ConfiguredProvenance};
use hisim_wiring::configured_system_with_roots;
use hisim_wiring::constructed_system::{ComponentEntry, ComponentProxy, ConstructedSystem};
use hisim_wiring::document::{self, ScalarVocabulary};
use hisim_wiring::emitter::EnergySystemDocument;
use hisim_wiring::executor::{SimulationParameters as RunParameters, SimulationParametersReader};
use hisim_wiring::loader::EnergySystemFile;
use hisim_wiring::metadata::RunMetadata;
use hisim_wiring::parameters_format::{NormalisedParameters, ParameterFileWriter, ParameterNormalisation};
use hisim_wiring::realized_record_json;
use hisim_wiring::record::{
    self, FactLookup, RealizedConfig, SizingSource, SizingSourceWriter, WrittenBlock, CONFIG_MANIFEST,
};
use hisim_wiring::reference_loop::LoopPlan as WiringLoopPlan;
use hisim_wiring::wiring::WiringPlanner;
use serde_json::{json, Value};

use crate::postprocessing_options::RunOptions;
use crate::rust_loop::{plan_of, Native};
use crate::twins::{whole_handover, PlannedSystem, SystemComponent};

/// `executor.PARAMETERS_FILENAME`: the parameter set a run was given, written beside its record.
const PARAMETERS_FILENAME: &str = "realized.simulation.yaml";
/// `AuditWriter.AUDIT_FILENAME`: the audit companion.
const AUDIT_FILENAME: &str = "realized.audit.yaml";
/// The authored file's name in a refusal's location, as `RawDocument.read` names a file by its basename.
const AUTHORED_ORIGIN: &str = "authored.energy_system.yaml";

/// What a run's parameters leave to the machine it runs on: where the prepared data lies and where the shipped
/// inputs are (`simulation_parameters_of`'s `cache_directories` and `inputs_directory`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Machine {
    /// `SimulationParameters.cache_locations().directories`: the cache directories, read in order.
    pub cache_directories: Vec<String>,
    /// `hisim.utils.get_input_directory()`: the directory of the shipped inputs.
    pub inputs_directory: String,
}

/// The reading the two paths hand the planner: the file's own names, the run's parameters and every component.
#[derive(Debug, Clone, PartialEq)]
pub struct SystemReading {
    /// The energy-system file's `name`.
    pub name: String,
    /// The energy-system file's `setup_kind` value.
    pub setup_kind: String,
    /// `SimulationParametersReader.read`, without the two entries the [`Machine`] supplies.
    pub parameters: Value,
    /// Every component in file order, as a realized record's reading would give it.
    pub components: Vec<SystemComponent>,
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
    Ok(planned_record_of(record_text, parameters_text, path_roots_json, machine, declared_elsewhere)?.plan)
}

/// A system planned for a pure Rust run, from a realized record or an authored file, with what the loop plan itself
/// does not carry: the output descriptions and the run's post-processing options.
///
/// The JSON plan the Python harness compares has exactly Python's keys, so it cannot hold `all_outputs`' descriptions.
/// [`PlannedRun::output_columns`] computes them from the declarations and the grown proxies beside the plan.
#[derive(Debug)]
pub struct PlannedRun {
    /// The loop plan with every component native, in `rust_loop.plan_of`'s spelling.
    pub(crate) plan: Value,
    /// The system's components, in file order.
    pub(crate) components: Vec<SystemComponent>,
    /// Every component's declaration, by its name in the file.
    pub(crate) declarations: BTreeMap<String, Declaration>,
    /// Every component's proxy after feed resolution grew its ports, in file order.
    pub(crate) proxies: Vec<ComponentProxy>,
    /// The wiring crate's loop plan, whose output slots are in each proxy's output order.
    pub(crate) loop_plan: WiringLoopPlan,
    /// The run's parameters, with the machine's cache and inputs directories.
    pub(crate) parameters: SimulationParameters,
    /// The four post-processing options a pure Rust run mirrors, plus `PLOT_SANKEY`'s implication.
    pub(crate) options: RunOptions,
}

impl PlannedRun {
    /// `Simulator.all_outputs` as `KpiGenerator` reads it: one output column per registered slot, in slot order.
    ///
    /// A constructed output's flags come from its declaration; a grown dispatch output carries none, as Python's
    /// `DynamicComponent.add_component_output` declares none. Every output's building label comes from its owning
    /// component's structured identity. A slot named twice or a gap in the slots is refused, so no output reaches the
    /// results twice and none is dropped.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing declaration or identity, mismatched plan lists, a skipped or repeated
    /// slot, or slots that are not exactly `0..number_of_values`.
    pub fn output_columns(&self) -> Result<Vec<OutputColumn>, Refusal> {
        if self.components.len() != self.proxies.len() || self.proxies.len() != self.loop_plan.components.len() {
            return Err(Refusal::value_error(format!(
                "The planned record holds {} components, {} grown proxies and {} loop components.",
                self.components.len(),
                self.proxies.len(),
                self.loop_plan.components.len()
            )));
        }
        let mut by_slot = BTreeMap::new();
        for ((component, proxy), plan_component) in
            self.components.iter().zip(&self.proxies).zip(&self.loop_plan.components)
        {
            let config: Fields = serde_json::from_value(component.config.clone()).map_err(|error| {
                Refusal::value_error(format!("The configuration of {} is not an object: {error}.", component.name))
            })?;
            let identity = ComponentIdentity::from_configuration(&config, &proxy.component_name)?;
            let declaration = self.declarations.get(&component.name).ok_or_else(|| {
                Refusal::value_error(format!("The planned record holds no declaration of {}.", component.name))
            })?;
            if proxy.outputs.len() != plan_component.output_slots.len() {
                return Err(Refusal::value_error(format!(
                    "{} holds {} outputs, its loop plan names {} slots.",
                    component.name,
                    proxy.outputs.len(),
                    plan_component.output_slots.len()
                )));
            }
            for (output, slot) in proxy.outputs.iter().zip(&plan_component.output_slots) {
                let slot = usize::try_from(*slot).map_err(|_| {
                    Refusal::value_error(format!(
                        "The output {}.{} has the skipped slot {slot}.",
                        component.name, output.field_name
                    ))
                })?;
                let flags = declaration
                    .outputs
                    .iter()
                    .find(|declared| declared.field_name == output.field_name)
                    .map_or_else(Vec::new, |declared| declared.postprocessing_flags.clone());
                let column = OutputColumn {
                    component_name: proxy.component_name.clone(),
                    building_label: identity.building_label.clone(),
                    field_name: output.field_name.clone(),
                    load_type: output.load_type.clone(),
                    unit: output.unit.clone(),
                    postprocessing_flags: flags,
                };
                if by_slot.insert(slot, column).is_some() {
                    return Err(Refusal::value_error(format!("Two outputs of the plan share slot {slot}.")));
                }
            }
        }
        for (expected, &slot) in by_slot.keys().enumerate() {
            if slot != expected {
                return Err(Refusal::value_error(format!(
                    "The plan's slots skip {expected}: the next output is in slot {slot}."
                )));
            }
        }
        if by_slot.len() != self.loop_plan.number_of_values {
            return Err(Refusal::value_error(format!(
                "The plan has {} values, its outputs describe {} slots.",
                self.loop_plan.number_of_values,
                by_slot.len()
            )));
        }
        Ok(by_slot.into_values().collect())
    }

    /// `Simulator.prepare_post_processing`: the engine's row-major results as one `Results` frame in slot order.
    ///
    /// # Errors
    /// A `ValueError` refusal if the run's bytes do not hold one row of `number_of_values` float64 values per step,
    /// the step count does not fit a `usize`, or the output descriptions disagree with the plan.
    pub fn results_of(&self, output: &LoopOutput) -> Result<Results, Refusal> {
        let timesteps = usize::try_from(self.parameters.timesteps).map_err(|_| {
            Refusal::value_error(format!("The run's {} steps do not fit this machine.", self.parameters.timesteps))
        })?;
        let expected = timesteps.checked_mul(self.loop_plan.number_of_values).ok_or_else(|| {
            Refusal::value_error("The plan's steps and values overflow the result's length.".to_string())
        })?;
        let (chunks, rest) = output.data.as_chunks::<8>();
        if !rest.is_empty() || chunks.len() != expected {
            return Err(Refusal::value_error(format!(
                "The run holds {} float64 values, the plan asks for {expected}.",
                chunks.len()
            )));
        }
        let rows: Vec<f64> = chunks.iter().map(|chunk| f64::from_ne_bytes(*chunk)).collect();
        let slots: Vec<usize> = (0..self.loop_plan.number_of_values).collect();
        Results::from_rows(
            self.output_columns()?,
            &slots,
            &rows,
            self.loop_plan.number_of_values,
            self.parameters.seconds_per_timestep,
        )
    }
}

/// A realized record planned for a pure Rust run: its parameters, declarations, wiring and whole hand-overs.
///
/// # Errors
/// The record reader's refusals; a `NotImplementedError` refusal for a class no Rust component mirrors or one that
/// does not declare and has no declaration given; a component's refusal of its configuration; the planner's first
/// refusal; a `KeyError` refusal for a repository entry nobody publishes; the post-processing options' refusal.
pub fn planned_record_of(
    record_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    machine: &Machine,
    declared_elsewhere: &BTreeMap<String, Declaration>,
) -> Result<PlannedRun, Refusal> {
    let options = RunOptions::of_parameters(parameters_text)?;
    let reading: Value = serde_json::from_str(&realized_record_json(record_text, parameters_text, path_roots_json)?)
        .map_err(|error| Refusal::value_error(format!("The record's reading is not JSON: {error}.")))?;
    let text = |key: &str| reading[key].as_str().unwrap_or_default().to_string();
    let system = SystemReading {
        name: text("name"),
        setup_kind: text("setup_kind"),
        parameters: reading["simulation_parameters"].clone(),
        components: record_components(&reading)?,
    };
    plan_of_reading(system, options, machine, declared_elsewhere)
}

/// `build_energy_system` of an authored file: configure, size and plan it, with every component native.
///
/// No declaration is handed in: every component's Rust type declares its own ports from its sized configuration.
///
/// # Errors
/// The reader's, configurator's, sizing kernel's, declaration's or planner's refusal; a `KeyError` refusal for a
/// repository entry nobody publishes.
pub fn plan_of_authored(
    file_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    machine: &Machine,
) -> Result<Value, Refusal> {
    Ok(planned_authored_of(file_text, parameters_text, path_roots_json, machine)?.plan)
}

/// An authored file configured, sized and planned for a pure Rust run, with what post-processing needs beside the plan.
///
/// # Errors
/// The reader's, configurator's, sizing kernel's, declaration's or planner's refusal; a `KeyError` refusal for a
/// repository entry nobody publishes; the post-processing options' refusal.
pub fn planned_authored_of(
    file_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    machine: &Machine,
) -> Result<PlannedRun, Refusal> {
    let options = RunOptions::of_parameters(parameters_text)?;
    let reading = crate::authored::build_energy_system(file_text, parameters_text, path_roots_json)?;
    plan_of_reading(reading, options, machine, &BTreeMap::new())
}

/// The later steps of `wire_energy_system` and `rust_loop.plan_of`, shared by the record and authored paths.
fn plan_of_reading(
    reading: SystemReading,
    options: RunOptions,
    machine: &Machine,
    declared_elsewhere: &BTreeMap<String, Declaration>,
) -> Result<PlannedRun, Refusal> {
    let simulation_parameters = with_machine(&reading.parameters, machine)?;
    let parameters: SimulationParameters = serde_json::from_value(simulation_parameters.clone())
        .map_err(|error| Refusal::value_error(format!("The run's parameters are not readable: {error}.")))?;
    let registry = TwinRegistry::standard();
    let specs =
        reading.components.iter().map(|component| spec_of(&registry, component)).collect::<Result<Vec<_>, _>>()?;
    let mut declarations = BTreeMap::new();
    for (component, spec) in reading.components.iter().zip(&specs) {
        declarations.insert(component.name.clone(), declare(spec, component, &parameters, declared_elsewhere)?);
    }
    let system = constructed_system(&reading, &declarations, parameters.seconds_per_timestep)?;
    let mut planner = WiringPlanner::new(&system)?;
    let wiring = planner.plan(&system)?;
    if let Some(first) = planner.refusals.first() {
        return Err(Refusal::value_error(first.message()));
    }
    let loop_plan = wiring.wired_system.loop_plan()?;
    let proxies = planner.components.proxies().to_vec();
    let planned = PlannedSystem { proxies: &proxies, wires: &wiring.wires, declarations: &declarations };
    let natives = handovers_in_publisher_order(&reading.components, &specs, &planned, &simulation_parameters)?;
    let plan = plan_of(&loop_plan, parameters.timesteps, parameters.seconds_per_timestep, natives)?;
    Ok(PlannedRun { plan, components: reading.components, declarations, proxies, loop_plan, parameters, options })
}

/// The realized record's components, in file order.
///
/// # Errors
/// A `ValueError` refusal for a reading without its components or with a component lacking a field.
fn record_components(reading: &Value) -> Result<Vec<SystemComponent>, Refusal> {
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
            Ok(SystemComponent {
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

/// `simulation_parameters_of`: the run's parameters with the machine's two entries.
///
/// # Errors
/// A `ValueError` refusal if the reading's parameters are not an object.
fn with_machine(parameters: &Value, machine: &Machine) -> Result<Value, Refusal> {
    let mut parameters = parameters
        .as_object()
        .cloned()
        .ok_or_else(|| Refusal::value_error("The system's reading holds no simulation parameters."))?;
    parameters.insert("cache_directories".into(), json!(machine.cache_directories));
    parameters.insert("inputs_directory".into(), json!(machine.inputs_directory));
    Ok(Value::Object(parameters))
}

/// The registered twin that mirrors one component's class.
///
/// # Errors
/// A `NotImplementedError` refusal for a class no Rust component mirrors: the run cannot fall back to Python.
fn spec_of<'a>(registry: &'a TwinRegistry, component: &SystemComponent) -> Result<&'a TwinSpec, Refusal> {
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
    component: &SystemComponent,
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
    reading: &SystemReading,
    declarations: &BTreeMap<String, Declaration>,
    seconds_per_timestep: i64,
) -> Result<ConstructedSystem, Refusal> {
    let mut entries = Vec::with_capacity(reading.components.len());
    for component in &reading.components {
        let declaration = &declarations[&component.name];
        let default_feeds = reading
            .components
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
    Ok(ConstructedSystem {
        name: reading.name.clone(),
        setup_kind: reading.setup_kind.clone(),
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
    components: &[SystemComponent],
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
    Ok(run_plan_with_components(plan)?.0)
}

/// The engine's run of a plan with its native components handed back afterwards, in the order added.
///
/// `PostProcessor.run` reads the components the simulator stepped, so this entry point consumes the loop after its
/// run instead of dropping the twins or rebuilding them from their hand-overs.
///
/// # Errors
/// The plan's refusal, a component's refusal, or the loop's pass-limit error.
pub fn run_plan_with_components(plan: &Value) -> Result<(LoopOutput, Vec<NativeComponent>), Refusal> {
    let parsed = parse_plan(&plan.to_string())?;
    let callbacks: Vec<Option<NoCallback>> = parsed.components.iter().map(|_| None).collect();
    let mut engine = Loop::new(parsed, callbacks, Quiet)?;
    let output = engine.run(&()).map_err(|error| match error {
        LoopError::Refusal(refusal) => refusal,
        other => Refusal::new("RuntimeError", other.to_string()),
    })?;
    let components = engine.native_components_after_run();
    Ok((output, components))
}

/// `write_records`: the realized record of one authored file, configured and sized in Rust.
///
/// This is the join of the three stages: `hisim-wiring` reads, binds and configures the file, `hisim-config` sizes it
/// and reports every fact lookup, and `hisim-wiring` realizes the document and renders its comments. Neither crate
/// depends on the other in the writing direction, so the join belongs here.
///
/// # Errors
/// A refusal of the reader, class binder, configurator, sizing kernel or record writer, with its Python class.
pub fn realized_record_text(file_text: &str, path_roots_json: &str, version: &str) -> Result<String, Refusal> {
    let authored = document::read(file_text, AUTHORED_ORIGIN, ScalarVocabulary::Strict)?;
    let configured = configured_system_with_roots(file_text, path_roots_json)?;
    let bindings: Vec<&ClassSpec> = configured.bindings.iter().collect();
    let provenance = configure::configured_provenance(&configured.model, &bindings, &configured.entries)?;
    let authored_sources = authored_sources_of(&configured.model)?;
    let model = &configured.model;
    let outcome = crate::authored::size_configured_system(&configured, path_roots_json)?;
    let configs = outcome.configs;
    let lookups = fact_lookups(&outcome.report);
    if configs.len() != provenance.len() {
        return Err(Refusal::value_error("one resolved configuration is needed for every configured component."));
    }
    let realized = realized_configs(&configs);
    let sources = SizingSourceWriter::new(&lookups);
    let enum_names = enum_names(CONFIG_MANIFEST)?;
    let facts = component_facts(&AuditInputs {
        provenance: &provenance,
        configs: &configs,
        sources: &sources,
        authored_sources: &authored_sources,
        enum_names: &enum_names,
    })?;
    let audit = audit::build_audit(&model.name, &facts);
    // Python names the file it read; the text alone does not, so a shipped file's place is assumed (bead 4fhq.36.6).
    let source_energy_system = format!("energy_systems/{}.energy_system.yaml", model.name);
    let metadata = RunMetadata::collect(version, &source_energy_system, "");
    let record = record::realize(&authored, &realized, &lookups, metadata)?;
    comments::render_record(&record, Some(&audit), None, version)
}

/// `write_parameters`: the text `realized.simulation.yaml` carries, from a parameters file's text.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` for a parameter file Python's reader refuses.
pub fn realized_parameters_text(parameters_text: &str) -> Result<String, Refusal> {
    let parameters = SimulationParametersReader::read(parameters_text)?;
    parameters_record_text(&parameters)
}

/// `ParameterFileWriter.text(ParameterNormalisation.normalise(parameters), RUN_HEADER)`.
///
/// # Errors
/// A `ValueError` refusal for a date or a step length the file name cannot name.
pub fn parameters_text(normalised: &NormalisedParameters) -> Result<String, Refusal> {
    ParameterFileWriter::text(normalised, Some(ParameterFileWriter::RUN_HEADER))
}

/// `executor.write_parameters`: write the run's parameters beside its realized record.
///
/// # Errors
/// An `OSError` refusal if the file cannot be written, or the reader's and writer's refusals.
pub fn write_parameters(parameters: &RunParameters, result_directory: &Path) -> Result<String, Refusal> {
    let path = result_directory.join(PARAMETERS_FILENAME);
    write_text(&path, &parameters_record_text(parameters)?)
}

/// `executor.write_records`: write the record, its audit and the parameters of one run.
///
/// Python's `write_records` also writes the wire log, `component_connections.json`, from the wired simulator; the
/// Rust wiring does not write it yet, so the answer holds the record's, the audit's and the parameters' paths only.
///
/// # Errors
/// An `OSError` refusal if a file cannot be written, or the record writer's refusals.
pub fn write_records(
    record: &EnergySystemDocument,
    audit: &AuditRecord,
    parameters: &RunParameters,
    result_directory: &Path,
    version: &str,
) -> Result<(String, String, String), Refusal> {
    fs::create_dir_all(result_directory).map_err(|problem| {
        Refusal::new(
            "OSError",
            format!("the result directory {} cannot be created: {problem}.", result_directory.display()),
        )
    })?;
    let record_path = result_directory.join(AnnotatedEmitter::RECORD_FILENAME);
    let audit_path = result_directory.join(AUDIT_FILENAME);
    let record_path = comments::write_record(record, Some(audit), &record_path, version)?;
    let audit_path = audit::write_audit(audit, &audit_path)?;
    let parameters_path = write_parameters(parameters, result_directory)?;
    Ok((record_path, audit_path, parameters_path))
}

/// The reduced parameters of one run, rendered with the run's own header.
fn parameters_record_text(parameters: &RunParameters) -> Result<String, Refusal> {
    parameters_text(&ParameterNormalisation::normalise(parameters))
}

/// Write one artifact and return its path, refusing with Python's `OSError`.
fn write_text(path: &Path, text: &str) -> Result<String, Refusal> {
    fs::write(path, text).map_err(|problem| {
        Refusal::new("OSError", format!("the file at {} cannot be written: {problem}.", path.display()))
    })?;
    Ok(path.to_string_lossy().to_string())
}

/// The authored `sizing_sources` of every entry in the written shape the record and its audit keep, by consumer.
///
/// # Errors
/// A `ValueError` refusal for a source that is neither one reference nor a list of them, which the reader refuses
/// first.
fn authored_sources_of(model: &EnergySystemFile) -> Result<BTreeMap<String, Vec<(String, SizingSource)>>, Refusal> {
    let mut by_component = BTreeMap::new();
    for entry in &model.components {
        if entry.sizing_sources.is_empty() {
            continue;
        }
        let mut sources = Vec::with_capacity(entry.sizing_sources.len());
        for (fact, reference) in &entry.sizing_sources {
            let source = match reference {
                Value::String(text) => SizingSource::One(text.clone()),
                Value::Array(items) => SizingSource::Many(
                    items.iter().map(|item| item.as_str().map(str::to_owned)).collect::<Option<Vec<_>>>().ok_or_else(
                        || {
                            Refusal::value_error(format!(
                                "a sizing source of {} is not a list of references.",
                                entry.name
                            ))
                        },
                    )?,
                ),
                other => {
                    return Err(Refusal::value_error(format!(
                        "the sizing source {fact} of {} is {other}, neither a reference nor a list of them.",
                        entry.name
                    )))
                }
            };
            sources.push((fact.clone(), source));
        }
        by_component.insert(entry.name.clone(), sources);
    }
    Ok(by_component)
}

/// `ResolutionReport.lookups_by_consumer` as the record writer's ordered fact lookups.
fn fact_lookups(report: &hisim_config::ResolutionReport) -> Vec<FactLookup> {
    report
        .lookups_by_consumer()
        .into_iter()
        .flat_map(|(consumer, records)| {
            records.into_iter().map(move |record| FactLookup {
                consumer: consumer.clone(),
                fact: record.fact,
                source: record.source,
                many: record.many,
            })
        })
        .collect()
}

/// `ConfigBlockWriter.block` of every resolved configuration, in the class's field order.
fn realized_configs(configs: &[WrittenConfig]) -> Vec<RealizedConfig> {
    configs
        .iter()
        .map(|config| RealizedConfig {
            name: config.name.clone(),
            config: WrittenBlock::from_written_entries(config.written.clone()),
        })
        .collect()
}

/// The facts `AuditBuilder` needs from configuring, sizing and the authored file.
struct AuditInputs<'a> {
    /// Each entry's origin and overrides.
    provenance: &'a [ConfiguredProvenance],
    /// The resolved configurations, carrying their sizing records.
    configs: &'a [WrittenConfig],
    /// The run's lookups grouped by consumer.
    sources: &'a SizingSourceWriter,
    /// The author's own sizing sources by consumer.
    authored_sources: &'a BTreeMap<String, Vec<(String, SizingSource)>>,
    /// Enum member names by their member values, from the manifest.
    enum_names: &'a BTreeMap<String, String>,
}

/// `build_audit`'s per-component facts, in file order.
fn component_facts(input: &AuditInputs) -> Result<Vec<ComponentFacts>, Refusal> {
    if input.provenance.len() != input.configs.len() {
        return Err(Refusal::value_error("one provenance and one resolved configuration are needed for every entry."));
    }
    let empty = Vec::new();
    let mut facts = Vec::with_capacity(input.provenance.len());
    for (provenance, config) in input.provenance.iter().zip(input.configs) {
        let written = input.authored_sources.get(&provenance.name).unwrap_or(&empty);
        let sized_fields = config
            .sizing_record
            .iter()
            .map(|entry| LawResolution {
                field: entry.field.clone(),
                law: entry.law.clone(),
                inputs: entry
                    .inputs
                    .iter()
                    .map(|(source, value)| (source.clone(), written_value(value, input.enum_names)))
                    .collect(),
                value: written_value(&entry.value, input.enum_names),
            })
            .collect();
        facts.push(ComponentFacts {
            name: provenance.name.clone(),
            class_path: provenance.class_path.clone(),
            built_from: provenance.built_from.clone(),
            overrides: provenance.overrides.clone(),
            sized_fields,
            added_sizing_sources: input.sources.added_facts(&provenance.name, written),
        });
    }
    Ok(facts)
}

/// `ConfigBlockWriter.plain` of one sizing input: an enum member's value becomes the name a comment quotes.
fn written_value(value: &Value, enum_names: &BTreeMap<String, String>) -> Value {
    match value {
        Value::String(text) => Value::String(enum_names.get(text).cloned().unwrap_or_else(|| text.clone())),
        Value::Array(items) => Value::Array(items.iter().map(|item| written_value(item, enum_names)).collect()),
        Value::Object(entries) => {
            Value::Object(entries.iter().map(|(key, item)| (key.clone(), written_value(item, enum_names))).collect())
        }
        _ => value.clone(),
    }
}

/// Every unambiguous enum member value in the manifest, by the name `ConfigBlockWriter.plain` writes.
///
/// An approximation: Python's sizing inputs are enum members and `plain` writes their names, while the Rust sizing
/// kernel hands its inputs on as JSON values without their type. A string input is taken for the member whose value it
/// equals when exactly one member of the manifest has that value; a plain string that happens to equal one would be
/// written as the member's name. Bead 4fhq.36.6 types the kernel's facts so the writer needs no guess.
fn enum_names(manifest_text: &str) -> Result<BTreeMap<String, String>, Refusal> {
    let manifest: Value = serde_json::from_str(manifest_text)
        .map_err(|problem| Refusal::value_error(format!("the config manifest is not readable: {problem}")))?;
    let classes =
        manifest.as_object().ok_or_else(|| Refusal::value_error("the config manifest is not an object of classes."))?;
    let mut candidates: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for class in classes.values() {
        let fields = class
            .get("fields")
            .and_then(Value::as_array)
            .ok_or_else(|| Refusal::value_error("a class of the config manifest has no fields."))?;
        for field in fields {
            if let Some(members) = field.get("enum").and_then(Value::as_object) {
                for (name, value) in members {
                    if let Some(text) = value.as_str() {
                        candidates.entry(text.to_string()).or_default().insert(name.clone());
                    }
                }
            }
        }
    }
    let mut names = BTreeMap::new();
    for (value, candidates) in candidates {
        let mut candidates = candidates.into_iter();
        if let (Some(name), None) = (candidates.next(), candidates.next()) {
            names.insert(value, name);
        }
    }
    Ok(names)
}
