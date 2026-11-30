//! The device-heat channel's inputs, mirroring `DynamicComponent.get_channel_inputs` of `hisim/dynamic_component.py`.
//!
//! The building grows one input per output a device releases into the heated zone. `get_dynamic_inputs` sorts them
//! by (weight, source component, source output) and `get_channel_inputs` returns the ports in that summation order;
//! `building_extra` records their names in that same order under `device_heat_input_names`. The twin binds each name
//! to its position once, at construction, and adds them one by one in that order in `i_simulate`.

use hisim_component::{Handover, InputPort, Refusal};

/// The hand-over extra that names the channel's inputs in summation order.
const DEVICE_HEAT_INPUT_NAMES: &str = "device_heat_input_names";

/// Read the device-heat channel's input names from the hand-over's extra.
///
/// `Fields` has no reader for an array of strings, so this one deserializes the array after looking its key up
/// through `Fields::value`. A hand-over without the extra is a refusal, not an empty channel: an empty channel and
/// a missing one look the same in the sum but mean different wirings.
///
/// # Errors
/// A `ValueError` refusal if the extra is missing or is not an array of strings.
pub fn device_heat_input_names(handover: &Handover) -> Result<Vec<String>, Refusal> {
    let value = handover.extra.value(DEVICE_HEAT_INPUT_NAMES)?;
    serde_json::from_value(value.clone()).map_err(|error| {
        Refusal::value_error(format!(
            "The hand-over's {DEVICE_HEAT_INPUT_NAMES} should be an array of strings: {error}."
        ))
    })
}

/// Bind the device-heat channel's inputs to their positions, in the channel's summation order.
///
/// `InputPort::bind` takes a `'static` name, while a dynamic input's name reaches the twin only in the hand-over;
/// the handful of names is therefore held for the lifetime of the run, as Python holds the ports themselves.
///
/// # Errors
/// A `ValueError` refusal if the hand-over declares no input of one of the names.
pub fn channel_inputs(handover: &Handover, names: &[String]) -> Result<Vec<InputPort>, Refusal> {
    names
        .iter()
        .map(|name| {
            let held: &'static str = Box::leak(name.clone().into_boxed_str());
            InputPort::bind(handover, held)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn example() -> Handover {
        Handover::parse(include_str!("../tests/handover_example.json")).expect("parses")
    }

    /// The device-heat sum follows the hand-over's order, not the order of the component's inputs.
    #[test]
    fn the_channel_binds_its_names_in_summation_order() {
        let handover = example();
        let names = device_heat_input_names(&handover).expect("four names");
        assert_eq!(names.len(), 4);
        let ports = channel_inputs(&handover, &names).expect("binds");
        let mut inputs = vec![0.0; handover.input_names.len()];
        for (port, value) in ports.iter().zip([1.0, 10.0, 100.0, 1000.0]) {
            let index = handover.input_names.iter().position(|name| name == port.name).expect("declared");
            inputs[index] = value;
        }
        let mut sum = 0.0;
        for port in ports {
            sum += port.value(&inputs);
        }
        assert_eq!(sum, 1111.0);
    }

    /// A name the hand-over does not declare fails with that name, instead of being read as zero.
    #[test]
    fn an_undeclared_channel_input_fails_with_its_name() {
        let handover = example();
        let error = channel_inputs(&handover, &["NoSuchDeviceHeatInput".to_string()]).expect_err("missing");
        assert!(error.message.contains("NoSuchDeviceHeatInput"), "{error}");
    }
}
