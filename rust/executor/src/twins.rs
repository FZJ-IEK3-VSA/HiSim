//! `hisim/rust_engine/twins.py`: the whole hand-over a component is built from, written by Rust from the wired system.
//!
//! Python writes a whole component's hand-over from the constructed, connected and prepared component
//! (`TwinSpec.handover` with `whole=True`): its names, configuration, ports as wired, the run's simulation parameters
//! and the repository entries it reads, and for a `DynamicComponent` its grown ports and what each input reads
//! (`ports_as_wired`). A run without Python has no component to read them from; [`whole_handover`] writes the same JSON
//! from the realized record's entry, the component's declaration, the planner's grown proxy and the planned wires.

use std::collections::BTreeMap;

use hisim_component::declaration::EnergyPortDeclaration;
use hisim_component::{Declaration, Refusal};
use hisim_engine::TwinSpec;
use hisim_wiring::constructed_system::ComponentProxy;
use hisim_wiring::wiring::PlannedWire;
use serde_json::{json, Map, Value};

/// One component of a run's reading, as `tests/rust_references/realized_record.py` writes it: the names, the
/// classes, the realized configuration in the hand-over's spelling and the input items. A realized record gives these
/// directly; an authored file gives the same after configuring and sizing.
#[derive(Debug, Clone, PartialEq)]
pub struct SystemComponent {
    /// The component's key in the file.
    pub name: String,
    /// `component_name`: the runtime name its outputs and wires carry.
    pub runtime_name: String,
    /// The component's class, `module.ClassName`.
    pub class_path: String,
    /// The configuration's class, `module.ClassName`.
    pub config_class: String,
    /// The realized configuration, as `config.to_json()` writes it.
    pub config: Value,
    /// The input items, as the constructed system writes them.
    pub items: Vec<Value>,
}

/// What the planner knows of the system once it planned it: every grown proxy and every wire.
pub struct PlannedSystem<'a> {
    /// The grown proxies, in file order.
    pub proxies: &'a [ComponentProxy],
    /// The planned wires.
    pub wires: &'a [PlannedWire],
    /// Every component's declaration, by its name in the file.
    pub declarations: &'a BTreeMap<String, Declaration>,
}

impl PlannedSystem<'_> {
    /// The wire into one input of a component, by the component's name in the file, or `None` for an open input.
    fn wire_into(&self, target: &str, input: &str) -> Option<&PlannedWire> {
        self.wires.iter().find(|wire| wire.target_name == target && wire.target_input == input)
    }

    /// The proxy of a component by its runtime name.
    fn proxy_by_runtime_name(&self, runtime_name: &str) -> Option<&ComponentProxy> {
        self.proxies.iter().find(|proxy| proxy.component_name == runtime_name)
    }

    /// `_energy_port_entry(source.energy_port)`: the energy port a source output declares, or `None` for an output
    /// that declares none, such as a dispatch output feed resolution grew.
    fn energy_port_of(&self, source_file_name: &str, output: &str) -> Option<&EnergyPortDeclaration> {
        let declaration = self.declarations.get(source_file_name)?;
        declaration.outputs.iter().find(|port| port.field_name == output)?.energy_port.as_ref()
    }
}

/// `TwinSpec.handover` of a whole component: the interface alone (configuration, simulation parameters, ports as
/// wired), the repository entries it reads, and no attributes, state paths, state kinds or extra.
///
/// # Errors
/// A `KeyError` refusal, as `TwinSpec.repository_reads` raises it, for an entry the component reads that no component
/// published before it; a `ValueError` refusal for a planner whose proxy of the component is missing.
pub fn whole_handover(
    spec: &TwinSpec,
    component: &SystemComponent,
    planned: &PlannedSystem<'_>,
    simulation_parameters: &Value,
    repository: &BTreeMap<String, Value>,
) -> Result<Value, Refusal> {
    let proxy = planned.proxies.iter().find(|proxy| proxy.file_name == component.name).ok_or_else(|| {
        Refusal::value_error(format!("The planned system holds no component named '{}'.", component.name))
    })?;
    let mut handover = json!({
        "twin": spec.name,
        "class": component.class_path,
        "component_name": component.runtime_name,
        "config_class": component.config_class,
        "config": component.config,
        "seconds_per_timestep": simulation_parameters["seconds_per_timestep"],
        "input_names": proxy.inputs.iter().map(|port| port.field_name.as_str()).collect::<Vec<_>>(),
        "connected_inputs": proxy
            .inputs
            .iter()
            .map(|port| planned.wire_into(&component.name, &port.field_name).is_some())
            .collect::<Vec<_>>(),
        "output_names": proxy.outputs.iter().map(|port| port.field_name.as_str()).collect::<Vec<_>>(),
        "simulation_parameters": simulation_parameters,
        "repository": repository_reads(spec, component, repository)?,
        "attributes": {},
        "state_paths": [],
        "state_types": {},
    });
    if spec.dynamic {
        let object = handover.as_object_mut().ok_or_else(|| Refusal::value_error("a hand-over is an object"))?;
        object.extend(ports_as_wired(component, proxy, planned));
    }
    Ok(handover)
}

/// `TwinSpec.repository_reads`: the entries the component declares it reads, as the run's repository holds them.
///
/// # Errors
/// A `KeyError` refusal naming the component and the key, in Python's words, for an entry nobody published yet.
fn repository_reads(
    spec: &TwinSpec,
    component: &SystemComponent,
    repository: &BTreeMap<String, Value>,
) -> Result<Value, Refusal> {
    let mut entries = Map::new();
    for key in spec.reads {
        let entry = repository.get(*key).ok_or_else(|| {
            Refusal::new(
                "KeyError",
                format!(
                    "{} reads the simulation repository entry '{key}', which no component has published yet: the \
                     publisher must be added and prepared before it.",
                    component.runtime_name
                ),
            )
        })?;
        entries.insert((*key).to_string(), entry.clone());
    }
    Ok(Value::Object(entries))
}

/// `ports_as_wired`: a `DynamicComponent`'s grown inputs and outputs in the order they grew, and what every input
/// reads.
fn ports_as_wired(
    component: &SystemComponent,
    proxy: &ComponentProxy,
    planned: &PlannedSystem<'_>,
) -> Map<String, Value> {
    let mut ports = Map::new();
    ports.insert("dynamic_inputs".into(), Value::Array(dynamic_inputs(component, proxy, planned)));
    ports.insert("dynamic_outputs".into(), Value::Array(dynamic_outputs(proxy)));
    ports.insert("input_sources".into(), Value::Array(input_sources(component, proxy, planned)));
    ports
}

/// `dynamic_inputs`: each grown input's name, its own load type and unit, the source it reads, its weight and tags.
fn dynamic_inputs(component: &SystemComponent, proxy: &ComponentProxy, planned: &PlannedSystem<'_>) -> Vec<Value> {
    proxy
        .my_component_inputs
        .iter()
        .map(|grown| {
            let port = proxy.inputs.iter().find(|port| port.field_name == grown.field_name);
            let source = planned.wire_into(&component.name, &grown.field_name);
            json!({
                "field_name": grown.field_name,
                "load_type": port.map(|port| port.load_type.as_str()),
                "unit": port.map(|port| port.unit.as_str()),
                "source_object_name": source.map(|wire| wire.source_runtime_name.as_str()),
                "source_field_name": grown.source_output,
                "weight": grown.weight,
                "tags": grown.tags.iter().map(|tag| tag.0.as_str()).collect::<Vec<_>>(),
            })
        })
        .collect()
}

/// `dynamic_outputs`: each published signal and grown dispatch output with its load type, unit, weight and tags; a
/// template names a grown output, so it has no prefix, and no default connection grew it.
fn dynamic_outputs(proxy: &ComponentProxy) -> Vec<Value> {
    proxy
        .my_component_outputs
        .iter()
        .map(|signal| {
            let port = proxy.outputs.iter().find(|port| port.field_name == signal.source_output_field_name);
            json!({
                "field_name": signal.source_output_field_name,
                "load_type": port.map(|port| port.load_type.as_str()),
                "unit": port.map(|port| port.unit.as_str()),
                "weight": signal.source_weight,
                "tags": signal.source_tags.iter().map(|tag| tag.0.as_str()).collect::<Vec<_>>(),
                "source_component_class": Value::Null,
                "name_prefix": Value::Null,
                "grown_by_a_default_connection": false,
            })
        })
        .collect()
}

/// `input_sources`: for every input, the source component and output it was wired to, that output's load type and
/// unit, and its energy port; all `None` for an open input.
fn input_sources(component: &SystemComponent, proxy: &ComponentProxy, planned: &PlannedSystem<'_>) -> Vec<Value> {
    proxy
        .inputs
        .iter()
        .map(|port| {
            let Some(wire) = planned.wire_into(&component.name, &port.field_name) else {
                return json!({"source_object_name": null, "source_field_name": null, "load_type": null,
                              "unit": null, "energy_port": null});
            };
            let source_port = planned
                .proxy_by_runtime_name(&wire.source_runtime_name)
                .and_then(|source| source.outputs.iter().find(|output| output.field_name == wire.source_output));
            json!({
                "source_object_name": wire.source_runtime_name,
                "source_field_name": wire.source_output,
                "load_type": source_port.map(|output| output.load_type.as_str()),
                "unit": source_port.map(|output| output.unit.as_str()),
                "energy_port": planned.energy_port_of(&wire.source_name, &wire.source_output),
            })
        })
        .collect()
}
