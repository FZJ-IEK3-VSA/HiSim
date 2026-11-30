//! `hisim/component_wrapper.py`: `ComponentWrapper.register_component_outputs`, the rule that gives an output its slot.
//!
//! Outputs are registered component by component in the order added, each in the order the component holds them.
//! A dynamic output whose `source_component_class` names a class no component added *before* it has keeps the slot
//! -1 and takes no number; a component's own class does not count.

use std::collections::BTreeSet;

use hisim_component::Refusal;

use crate::wired_system::WiredComponent;

/// `ComponentOutput.global_index` as constructed: the slot of an output registration skipped.
const SKIPPED_OUTPUT_SLOT: i64 = -1;

/// The slots registration gave the outputs, and how many values a step holds as a result.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RegisteredOutputs {
    /// `number_of_values`: the number of slots given, one per registered output.
    pub number_of_values: usize,
    /// The slot of every output of every component; -1 for a skipped dynamic output.
    pub output_slots: Vec<Vec<i64>>,
}

/// `ComponentWrapper.register_component_outputs`: give every output the next slot, or skip it.
///
/// Python holds the class names of the components wrapped so far in `wrapped_class_names_so_far`, adds a component's
/// class only after its outputs were registered, and leaves a skipped output's `global_index` at -1.
///
/// # Errors
/// A `ValueError` refusal if the number of registered outputs exceeds the plan's integer range.
pub fn register_component_outputs(components: &[WiredComponent]) -> Result<RegisteredOutputs, Refusal> {
    let mut number_of_values: usize = 0;
    let mut classes_so_far: BTreeSet<&str> = BTreeSet::new();
    let mut output_slots = Vec::with_capacity(components.len());
    for component in components {
        let mut component_slots = Vec::with_capacity(component.outputs.len());
        for output in &component.outputs {
            match &output.source_component_class {
                Some(source_class) if !classes_so_far.contains(source_class.as_str()) => {
                    component_slots.push(SKIPPED_OUTPUT_SLOT)
                }
                _ => {
                    let slot = i64::try_from(number_of_values).map_err(|_| {
                        Refusal::value_error(format!(
                            "The {number_of_values} registered outputs exceed the plan's integer range."
                        ))
                    })?;
                    component_slots.push(slot);
                    number_of_values += 1;
                }
            }
        }
        output_slots.push(component_slots);
        classes_so_far.insert(component.class_name.as_str());
    }
    Ok(RegisteredOutputs { number_of_values, output_slots })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wired_system::{WiredInput, WiredOutput};

    /// A component with outputs and a class name, for the registration tests.
    fn component(class_name: &str, source_classes: &[Option<&str>]) -> WiredComponent {
        WiredComponent {
            name: String::from("C"),
            class_name: String::from(class_name),
            kind: String::from("PhysicsComponent"),
            outputs: source_classes
                .iter()
                .enumerate()
                .map(|(index, source)| WiredOutput {
                    field_name: format!("Out{index}"),
                    source_component_class: source.map(String::from),
                })
                .collect(),
            inputs: Vec::<WiredInput>::new(),
        }
    }

    /// A dynamic output naming a class no earlier component has keeps slot -1 and takes no number; so does one
    /// naming the component's own class.
    #[test]
    fn skipped_outputs_keep_slot_minus_one_and_take_no_number() {
        let components = vec![
            component("AClass", &[None, Some("BClass"), Some("AClass")]),
            component("BClass", &[Some("BClass"), Some("AClass"), None]),
            component("CClass", &[Some("BClass"), None]),
        ];
        let registered = register_component_outputs(&components).expect("registered");
        assert_eq!(registered.number_of_values, 5);
        assert_eq!(registered.output_slots, vec![vec![0, -1, -1], vec![-1, 1, 2], vec![3, 4]]);
    }
}
