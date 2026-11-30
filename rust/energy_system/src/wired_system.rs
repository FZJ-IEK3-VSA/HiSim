//! `tests/rust_references/wired_system.py`: the wired system's JSON and `plan_from_wired_system`, the plan computed
//! from it alone.
//!
//! The *wired system* is the step length and every component in the order added, with its name, class name, kind,
//! outputs (field name and the class a dynamic output stands for, or null) and inputs (field name and the component
//! and output it reads, or null). A run without Python computes its loop plan from exactly that. Every field is
//! required and checked by type: a renamed or mistyped one fails loudly instead of reading as a default.

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::Refusal;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::component::{python_repr, Kind, CONVERGENCE_THRESHOLD};
use crate::component_wrapper::register_component_outputs;
use crate::reference_loop::{ComponentPlan, LoopPlan};
use crate::simulator;

/// `wired_system_of`: the step length and every component of the built and connected simulator.
///
/// Deserializing is strict too: a missing `null`-able field is a refusal, not an implicit `None`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "Value")]
pub struct WiredSystem {
    /// `seconds_per_timestep`: the step length in seconds, which sets the pass limit.
    pub seconds_per_timestep: i64,
    /// Every component, in the order it was added to the simulator.
    pub components: Vec<WiredComponent>,
}

/// Deserialize a wired system through the strict reader, so `Deserialize` and `parse` refuse the same fields.
impl TryFrom<Value> for WiredSystem {
    type Error = Refusal;

    fn try_from(value: Value) -> Result<Self, Self::Error> {
        Self::from_fields(Fields::object(value, "wired_system")?)
    }
}

/// `component_entry`: one component of the wired system.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WiredComponent {
    /// `component_name`: the component's name, used to key an input's source output.
    pub name: String,
    /// `get_classname`: the class name a dynamic output stands for.
    pub class_name: String,
    /// `ComponentKinds.of`: one of the five kind base class names.
    pub kind: String,
    /// The component's outputs, in the order it holds them.
    pub outputs: Vec<WiredOutput>,
    /// The component's inputs, in the order it declares them.
    pub inputs: Vec<WiredInput>,
}

/// One output of a component of the wired system.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WiredOutput {
    /// The output's field name.
    pub field_name: String,
    /// The class name of the component this dynamic output stands for, or `None` for most outputs.
    pub source_component_class: Option<String>,
}

/// One input of a component of the wired system.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WiredInput {
    /// The input's field name.
    pub field_name: String,
    /// The component and output the input reads, or `None` for an input that stayed unconnected.
    pub source: Option<WiredSource>,
}

/// `source_of`: the output an input reads, by its component's name and its field name.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WiredSource {
    /// The name of the component holding the output.
    pub component: String,
    /// The field name of the output.
    pub output: String,
}

impl WiredSystem {
    /// `wired_system_of`'s JSON, read strictly: every field must be present and of the declared type.
    ///
    /// # Errors
    /// A `ValueError` refusal if the text is not JSON, an object lacks a field, or a field has the wrong type; the
    /// message names the field's path in the wired system.
    pub fn parse(json: &str) -> Result<Self, Refusal> {
        serde_json::from_str(json)
            .map_err(|error| Refusal::value_error(format!("The wired system is not readable: {error}.")))
    }

    /// `plan_from_wired_system`: the loop plan this wired system describes.
    ///
    /// # Errors
    /// A `ValueError` refusal if a kind is unknown, an input reads an output no component has, or a limit overflows.
    pub fn loop_plan(&self) -> Result<LoopPlan, Refusal> {
        plan_from_wired_system(self)
    }

    /// Read the wired system from one strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        let seconds_per_timestep = fields.integer("seconds_per_timestep")?;
        let entries = fields.array("components")?;
        let mut components = Vec::with_capacity(entries.len());
        for (position, entry) in entries.into_iter().enumerate() {
            let path = format!("components[{position}]");
            components.push(WiredComponent::from_fields(Fields::object(entry, &path)?)?);
        }
        Ok(Self { seconds_per_timestep, components })
    }
}

impl WiredComponent {
    /// Read one component from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        let name = fields.string("name")?;
        let class_name = fields.string("class_name")?;
        let kind = fields.string("kind")?;
        let outputs = fields.objects("outputs", WiredOutput::from_fields)?;
        let inputs = fields.objects("inputs", WiredInput::from_fields)?;
        Ok(Self { name, class_name, kind, outputs, inputs })
    }
}

impl WiredOutput {
    /// Read one output from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        Ok(Self {
            field_name: fields.string("field_name")?,
            source_component_class: fields.nullable_string("source_component_class")?,
        })
    }
}

impl WiredInput {
    /// Read one input from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        let field_name = fields.string("field_name")?;
        let source = match fields.nullable_object("source")? {
            None => None,
            Some(mut source) => {
                Some(WiredSource { component: source.string("component")?, output: source.string("output")? })
            }
        };
        Ok(Self { field_name, source })
    }
}

/// `plan_from_wired_system`: the loop plan computed from a wired system alone.
///
/// The slots come from registration in the order added, the input sources from the outputs named by the inputs, the
/// evaluation order from `Simulator.evaluation_positions` over the kinds and the positions of the components whose
/// outputs the inputs read, and the limits from the step length and the simulator's constants.
///
/// # Errors
/// A `ValueError` refusal if a kind is none of the simulator's, an input reads an output no component of the system
/// has, or the step length's pass limit overflows.
pub fn plan_from_wired_system(wired_system: &WiredSystem) -> Result<LoopPlan, Refusal> {
    let entries = &wired_system.components;
    let names: Vec<String> = entries.iter().map(|entry| entry.kind.clone()).collect();
    let kinds = kinds_of_names(&names)?;
    let registration = register_component_outputs(entries)?;
    let output_at = output_slots_by_name(entries, &registration.output_slots);
    let InputSources { slots: input_sources, positions: sources } = input_sources_and_sources(entries, &output_at)?;
    let order = simulator::evaluation_order_of(&kinds, &sources)?;
    let components: Vec<ComponentPlan> = entries
        .iter()
        .zip(registration.output_slots)
        .zip(input_sources)
        .enumerate()
        .map(|(position, ((entry, output_slots), input_sources))| ComponentPlan {
            name: entry.name.clone(),
            kind: kinds[position],
            output_slots,
            input_sources,
        })
        .collect();
    Ok(LoopPlan {
        number_of_values: registration.number_of_values,
        components,
        evaluation_order: order.positions,
        physics_cycles: order.physics_cycles,
        l2_cycles: order.l2_cycles,
        maximum_passes: simulator::maximum_passes_for_step_length(wired_system.seconds_per_timestep)?,
        convergence_threshold: CONVERGENCE_THRESHOLD,
        forced_after_passes: simulator::FORCED_CONVERGENCE_AFTER_PASSES,
    })
}

/// `plan_from_wired_system`'s check that every kind is one of `Simulator.EVALUATION_ORDER_OF_KINDS`.
///
/// Python collects the unknown kinds into a sorted set and names them all in one refusal, so this does too.
pub(crate) fn kinds_of_names(names: &[String]) -> Result<Vec<Kind>, Refusal> {
    let unknown: BTreeSet<&str> =
        names.iter().map(String::as_str).filter(|name| Kind::from_name(name).is_err()).collect();
    if !unknown.is_empty() {
        let quoted: Vec<String> = unknown.iter().map(|name| python_repr(name)).collect();
        return Err(Refusal::value_error(format!(
            "The wired system names kinds the simulator does not evaluate: [{}].",
            quoted.join(", ")
        )));
    }
    names.iter().map(|name| Kind::from_name(name)).collect()
}

/// `plan_from_wired_system`'s `output_at`: the position and slot of every output, keyed by component and field name.
///
/// A key written twice is overwritten by the later output, as Python's dictionary comprehension does.
fn output_slots_by_name(entries: &[WiredComponent], slots: &[Vec<i64>]) -> BTreeMap<(String, String), (usize, i64)> {
    let mut output_at = BTreeMap::new();
    for (position, (entry, component_slots)) in entries.iter().zip(slots).enumerate() {
        for (output, &slot) in entry.outputs.iter().zip(component_slots) {
            output_at.insert((entry.name.clone(), output.field_name.clone()), (position, slot));
        }
    }
    output_at
}

/// The plan's `input_sources` and `Simulator.evaluation_order_of`'s sources of every component.
struct InputSources {
    /// The slot each input reads, in the order the component declares them; `None` for an unconnected input.
    slots: Vec<Vec<Option<i64>>>,
    /// For every component, the positions of the components whose outputs its inputs read, skipped ones included.
    positions: Vec<BTreeSet<usize>>,
}

/// The slot an input reads and the positions of the components whose outputs the inputs read, skipped outputs
/// included.
///
/// # Errors
/// A `ValueError` refusal naming the input and the output it reads if no component of the system has that output.
fn input_sources_and_sources(
    entries: &[WiredComponent],
    output_at: &BTreeMap<(String, String), (usize, i64)>,
) -> Result<InputSources, Refusal> {
    let mut input_sources = Vec::with_capacity(entries.len());
    let mut sources = Vec::with_capacity(entries.len());
    for entry in entries {
        let mut component_sources = Vec::with_capacity(entry.inputs.len());
        let mut positions = BTreeSet::new();
        for component_input in &entry.inputs {
            let Some(source) = &component_input.source else {
                component_sources.push(None);
                continue;
            };
            let key = (source.component.clone(), source.output.clone());
            let &(position, slot) = output_at.get(&key).ok_or_else(|| {
                Refusal::value_error(format!(
                    "The input {} # {} reads {} # {}, which no component has.",
                    entry.name, component_input.field_name, key.0, key.1
                ))
            })?;
            component_sources.push(Some(slot));
            positions.insert(position);
        }
        input_sources.push(component_sources);
        sources.push(positions);
    }
    Ok(InputSources { slots: input_sources, positions: sources })
}

/// A strict reader for one object of the wired system's JSON, with the path a refusal names.
struct Fields {
    /// The object's fields, consumed one by one so a parsed value needs no clone.
    object: Map<String, Value>,
    /// The path of this object, such as `components[0].outputs[1]`.
    path: String,
}

impl Fields {
    /// Read one JSON object at the given path.
    fn object(value: Value, path: &str) -> Result<Self, Refusal> {
        match value {
            Value::Object(object) => Ok(Self { object, path: String::from(path) }),
            other => Err(wrong_type(path, "an object", &other)),
        }
    }

    /// The path of one of this object's fields.
    fn path_of(&self, key: &str) -> String {
        format!("{}.{key}", self.path)
    }

    /// Take one field out of the object; a missing field is a refusal, not a default.
    fn field(&mut self, key: &str) -> Result<Value, Refusal> {
        self.object
            .remove(key)
            .ok_or_else(|| Refusal::value_error(format!("The wired system's {} has no field {key}.", self.path)))
    }

    /// Take a field that must be a string.
    fn string(&mut self, key: &str) -> Result<String, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::String(text) => Ok(text),
            other => Err(wrong_type(&path, "a string", &other)),
        }
    }

    /// Take a field that must be an integer (a JSON int, or a float with an integral value).
    fn integer(&mut self, key: &str) -> Result<i64, Refusal> {
        let path = self.path_of(key);
        let value = self.field(key)?;
        integral(&value).ok_or_else(|| wrong_type(&path, "an integer", &value))
    }

    /// Take a field that must be `null` or a string.
    fn nullable_string(&mut self, key: &str) -> Result<Option<String>, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::Null => Ok(None),
            Value::String(text) => Ok(Some(text)),
            other => Err(wrong_type(&path, "a string or null", &other)),
        }
    }

    /// Take a field that must be `null` or an object.
    fn nullable_object(&mut self, key: &str) -> Result<Option<Fields>, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::Null => Ok(None),
            Value::Object(object) => Ok(Some(Self { object, path })),
            other => Err(wrong_type(&path, "an object or null", &other)),
        }
    }

    /// Take a field that must be an array, returning its values.
    fn array(&mut self, key: &str) -> Result<Vec<Value>, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::Array(values) => Ok(values),
            other => Err(wrong_type(&path, "an array", &other)),
        }
    }

    /// Take an array field and parse each of its objects with `read`, naming the element's path.
    fn objects<T>(&mut self, key: &str, read: fn(Fields) -> Result<T, Refusal>) -> Result<Vec<T>, Refusal> {
        let values = self.array(key)?;
        let path = self.path_of(key);
        let mut parsed = Vec::with_capacity(values.len());
        for (index, value) in values.into_iter().enumerate() {
            let element_path = format!("{path}[{index}]");
            parsed.push(read(Fields::object(value, &element_path)?)?);
        }
        Ok(parsed)
    }
}

/// 2^53: the largest integer a JSON float still represents exactly, as `hisim_component::Fields::i64` reads it.
const LARGEST_EXACT_INTEGER_IN_F64: f64 = 9.007_199_254_740_992e15;

/// A JSON number's integral value: a Python `int`, or a float whose value is a whole number.
fn integral(value: &Value) -> Option<i64> {
    value.as_i64().or_else(|| {
        value
            .as_f64()
            .filter(|number| number.fract() == 0.0 && number.abs() < LARGEST_EXACT_INTEGER_IN_F64)
            .map(|number| number as i64)
    })
}

/// The refusal for a field of the wrong JSON type, naming its path and the value that was read.
fn wrong_type(path: &str, expected: &str, value: &Value) -> Refusal {
    Refusal::value_error(format!("The wired system's {path} should be {expected}, got {value}."))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::loop_plan_json;

    /// One component of a hand-made wired system, as the Python test writes it.
    fn component(
        name: &str,
        kind: &str,
        outputs: &[(&str, Option<&str>)],
        inputs: &[(&str, Option<(&str, &str)>)],
    ) -> WiredComponent {
        WiredComponent {
            name: String::from(name),
            class_name: format!("{name}Class"),
            kind: String::from(kind),
            outputs: outputs
                .iter()
                .map(|&(field_name, source_class)| WiredOutput {
                    field_name: String::from(field_name),
                    source_component_class: source_class.map(String::from),
                })
                .collect(),
            inputs: inputs
                .iter()
                .map(|&(field_name, source)| WiredInput {
                    field_name: String::from(field_name),
                    source: source.map(|(component, output)| WiredSource {
                        component: String::from(component),
                        output: String::from(output),
                    }),
                })
                .collect(),
        }
    }

    /// The wired system of `test_an_output_standing_for_a_component_added_later_gets_no_slot`.
    fn skipped_outputs_system() -> WiredSystem {
        WiredSystem {
            seconds_per_timestep: 900,
            components: vec![
                component(
                    "Ems",
                    "L2ControllerComponent",
                    &[
                        ("ForBattery", Some("BatteryClass")),
                        ("ForMeter", Some("MeterClass")),
                        ("Own", Some("EmsClass")),
                        ("Plain", None),
                    ],
                    &[],
                ),
                component(
                    "Meter",
                    "MeterComponent",
                    &[("Total", None), ("ForEms", Some("EmsClass"))],
                    &[("Load", Some(("Ems", "Plain")))],
                ),
                component(
                    "Battery",
                    "PhysicsComponent",
                    &[("Charge", None)],
                    &[("Set", Some(("Ems", "ForBattery"))), ("Free", None)],
                ),
            ],
        }
    }

    /// A skipped dynamic output keeps slot -1, takes no number, and an input reads that slot; the plan's limits
    /// follow the step length and the constants.
    #[test]
    fn the_plan_of_skipped_outputs_and_unconnected_inputs() {
        let plan = skipped_outputs_system().loop_plan().expect("a plan");
        assert_eq!(plan.number_of_values, 4);
        assert_eq!(
            plan.components.iter().map(|entry| entry.output_slots.clone()).collect::<Vec<_>>(),
            vec![vec![-1, -1, -1, 0], vec![1, 2], vec![3]]
        );
        assert_eq!(
            plan.components.iter().map(|entry| entry.input_sources.clone()).collect::<Vec<_>>(),
            vec![Vec::<Option<i64>>::new(), vec![Some(0)], vec![Some(-1), None]]
        );
        assert_eq!(plan.maximum_passes, 1500);
        assert_eq!(plan.convergence_threshold, 0.0001);
        assert_eq!(plan.forced_after_passes, 10);
    }

    /// A renamed field of the JSON fails with its path, instead of reading as a default.
    #[test]
    fn a_missing_field_is_refused_with_its_path() {
        let json = r#"{"seconds_per_timestep": 60, "components": [{"name": "S", "class_name": "SClass", "kind": "DataSourceComponent", "outputs": [{"field_name": "Value"}], "inputs": []}]}"#;
        let refusal = WiredSystem::parse(json).expect_err("a missing field");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("components[0].outputs[0]"), "{}", refusal.message);
        assert!(refusal.message.contains("source_component_class"), "{}", refusal.message);
        assert!(loop_plan_json(json).expect_err("a missing field").message.contains("source_component_class"));
    }

    /// A field of the wrong type is refused with the value that was read.
    #[test]
    fn a_mistyped_field_is_refused_with_the_value() {
        let json = r#"{"seconds_per_timestep": "900", "components": []}"#;
        let refusal = loop_plan_json(json).expect_err("a mistyped field");
        assert!(refusal.message.contains("seconds_per_timestep"), "{}", refusal.message);
        assert!(refusal.message.contains("an integer"), "{}", refusal.message);
        assert!(refusal.message.contains("\"900\""), "{}", refusal.message);
        let not_json = loop_plan_json("not json").expect_err("no JSON");
        assert!(not_json.message.starts_with("The wired system is not readable:"), "{}", not_json.message);
    }

    /// An unknown kind is refused with its Python `repr`, including the empty name.
    #[test]
    fn an_unknown_kind_is_refused_with_its_repr() {
        let mut system = WiredSystem { seconds_per_timestep: 60, components: Vec::new() };
        system.components.push(component("Odd", "", &[("Value", None)], &[]));
        let refusal = system.loop_plan().expect_err("an unknown kind");
        assert!(refusal.message.contains("''"), "{}", refusal.message);
        system.components[0].kind = String::from("Component");
        assert!(system.loop_plan().expect_err("an unknown kind").message.contains("'Component'"));
    }

    /// An input reading an output nobody has is refused naming both the input and the output.
    #[test]
    fn an_input_reading_an_output_nobody_has_is_refused_naming_both() {
        let system = WiredSystem {
            seconds_per_timestep: 60,
            components: vec![component(
                "Heater",
                "PhysicsComponent",
                &[("Heat", None)],
                &[("Set", Some(("Controller", "Signal")))],
            )],
        };
        let refusal = system.loop_plan().expect_err("a dangling input");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("Heater # Set"), "{}", refusal.message);
        assert!(refusal.message.contains("Controller # Signal"), "{}", refusal.message);
    }

    /// A Rust caller using `serde_json::from_str` directly gets the same strict refusal as `parse`.
    #[test]
    fn direct_deserialization_refuses_a_missing_nullable_field() {
        let json = r#"{"seconds_per_timestep": 60, "components": [{"name": "S", "class_name": "SClass", "kind": "DataSourceComponent", "outputs": [{"field_name": "V"}], "inputs": []}]}"#;
        let error = serde_json::from_str::<WiredSystem>(json).expect_err("a missing field");
        assert!(error.to_string().contains("source_component_class"), "{error}");
    }

    /// Python writes `seconds_per_timestep` as an int, but an integral JSON float is the same step length.
    #[test]
    fn an_integral_json_float_is_the_same_step_length() {
        let json = r#"{"seconds_per_timestep": 900.0, "components": []}"#;
        assert_eq!(WiredSystem::parse(json).expect("parses").seconds_per_timestep, 900);
    }

    /// The public JSON function writes exactly the keys `loop_plan_of` compares.
    #[test]
    fn loop_plan_json_writes_the_plan_keys() {
        let json = serde_json::to_string(&skipped_outputs_system()).expect("a wired system");
        let plan: Value = serde_json::from_str(&loop_plan_json(&json).expect("a plan")).expect("a value");
        let keys: BTreeSet<String> = plan.as_object().expect("an object").keys().cloned().collect();
        assert_eq!(keys.len(), 8);
        for key in [
            "number_of_values",
            "components",
            "evaluation_order",
            "physics_cycles",
            "l2_cycles",
            "maximum_passes",
            "convergence_threshold",
            "forced_after_passes",
        ] {
            assert!(keys.contains(key), "{key}");
        }
    }
}
