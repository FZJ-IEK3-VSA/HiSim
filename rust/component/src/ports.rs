//! A component's inputs and outputs, bound to their positions in the call's value lists once, at construction.
//!
//! Python passes a step's inputs as a list in the order of the hand-over's `input_names` and expects the outputs in
//! the order of `output_names`. A twin declares its ports with [`input_ports!`](crate::input_ports) and
//! [`output_ports!`](crate::output_ports), which bind each port's name to its position, so a step reads
//! `self.inputs.ambient_temperature.value(inputs)` instead of looking a name up in every call. A port the Python
//! component always declares is `required` (binding fails without it); one it declares only in some
//! configurations, such as the hot-water inputs, is `optional` and binds to `None` when absent.

use crate::handover::Handover;
use crate::refusal::Refusal;

/// One input of the component: its position in the inputs and whether it is connected.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct InputPort {
    /// The input's Python field name.
    pub name: &'static str,
    /// Its position in the inputs `simulate` receives.
    index: usize,
    /// Whether an output feeds it; an unconnected input reads 0.0, and a component may branch on the difference.
    connected: bool,
}

impl InputPort {
    /// Bind an input the component always declares.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over has no input of that name.
    pub fn bind(handover: &Handover, name: &'static str) -> Result<Self, Refusal> {
        Self::bind_optional(handover, name).ok_or_else(|| {
            Refusal::value_error(format!(
                "The hand-over of {} has no input {name}; it has {:?}.",
                handover.component_name, handover.input_names
            ))
        })
    }

    /// Bind an input the component declares only in some configurations; `None` when it is absent.
    pub fn bind_optional(handover: &Handover, name: &'static str) -> Option<Self> {
        let index = handover.input_names.iter().position(|candidate| candidate == name)?;
        Some(Self { name, index, connected: handover.connected_inputs[index] })
    }

    /// The input's value in this call.
    pub fn value(self, inputs: &[f64]) -> f64 {
        inputs[self.index]
    }

    /// Whether an output feeds the input (Python's `source_output is not None`).
    pub fn is_connected(self) -> bool {
        self.connected
    }
}

/// One output of the component: its position in the outputs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct OutputPort {
    /// The output's Python field name.
    pub name: &'static str,
    /// Its position in the outputs `simulate` answers with.
    index: usize,
}

impl OutputPort {
    /// Bind an output the component always declares.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over has no output of that name.
    pub fn bind(handover: &Handover, name: &'static str) -> Result<Self, Refusal> {
        Self::bind_optional(handover, name).ok_or_else(|| {
            Refusal::value_error(format!(
                "The hand-over of {} has no output {name}; it has {:?}.",
                handover.component_name, handover.output_names
            ))
        })
    }

    /// Bind an output the component declares only in some configurations; `None` when it is absent.
    pub fn bind_optional(handover: &Handover, name: &'static str) -> Option<Self> {
        let index = handover.output_names.iter().position(|candidate| candidate == name)?;
        Some(Self { name, index })
    }
}

/// The outputs one call sets, in the order of the hand-over's `output_names`; `None` for one it leaves unset.
#[derive(Debug, Clone, PartialEq)]
pub struct Outputs {
    /// One value per output.
    values: Vec<Option<f64>>,
}

impl Outputs {
    /// Unset outputs for a component with `count` outputs.
    pub fn new(count: usize) -> Self {
        Self { values: vec![None; count] }
    }

    /// Set an output's value (Python's `stsv.set_output_value`).
    pub fn set(&mut self, port: OutputPort, value: f64) {
        self.values[port.index] = Some(value);
    }

    /// Set an output the component declares only in some configurations.
    ///
    /// # Errors
    /// A `ValueError` refusal if this configuration does not declare it, where Python would fail on the missing
    /// attribute.
    pub fn set_declared(&mut self, port: Option<OutputPort>, name: &str, value: f64) -> Result<(), Refusal> {
        let port = port.ok_or_else(|| {
            Refusal::value_error(format!("The step sets the output {name}, which this configuration does not declare."))
        })?;
        self.set(port, value);
        Ok(())
    }

    /// Unset every output, before the next call.
    pub fn clear(&mut self) {
        self.values.fill(None);
    }

    /// The values, in the order of `output_names`.
    pub fn values(&self) -> &[Option<f64>] {
        &self.values
    }
}

/// Declare a struct of a component's input ports and its `bind` function.
///
/// A port written `... "Name" => CONSTANT` also gets a module constant `CONSTANT = "Name"`, so the component's
/// declaration (`Component::declare`) names the port with the same spelling the step binds.
///
/// ```
/// use hisim_component::{input_ports, Handover};
/// input_ports! {
///     /// The heat pump's inputs.
///     pub struct HeatPumpInputs {
///         /// The space-heating controller's mode.
///         on_off_space_heating: required "OnOffSwitchSH" => ON_OFF_SWITCH_SH,
///         /// The hot-water controller's mode, declared only with hot-water preparation.
///         on_off_dhw: optional "OnOffSwitchDHW",
///     }
/// }
/// assert_eq!(ON_OFF_SWITCH_SH, "OnOffSwitchSH");
/// ```
#[macro_export]
macro_rules! input_ports {
    ($(#[$meta:meta])* $vis:vis struct $name:ident { $($(#[$field_meta:meta])* $field:ident : $presence:ident $port:literal $(=> $constant:ident)?),* $(,)? }) => {
        $($(
            #[doc = concat!("The port name `", $port, "`, for the component's declaration.")]
            pub const $constant: &str = $port;
        )?)*

        $(#[$meta])*
        #[derive(Debug, Clone, Copy)]
        $vis struct $name {
            $($(#[$field_meta])* pub $field: $crate::__port_type!(InputPort, $presence),)*
        }

        impl $name {
            /// Bind every port to its position in the hand-over's inputs.
            ///
            /// # Errors
            /// A `ValueError` refusal for the first required input the hand-over lacks.
            pub fn bind(handover: &$crate::Handover) -> Result<Self, $crate::Refusal> {
                Ok(Self { $($field: $crate::__port_bind!(InputPort, $presence, handover, $port),)* })
            }
        }
    };
}

/// Declare a struct of a component's output ports and its `bind` function, as [`input_ports!`](crate::input_ports).
#[macro_export]
macro_rules! output_ports {
    ($(#[$meta:meta])* $vis:vis struct $name:ident { $($(#[$field_meta:meta])* $field:ident : $presence:ident $port:literal $(=> $constant:ident)?),* $(,)? }) => {
        $($(
            #[doc = concat!("The port name `", $port, "`, for the component's declaration.")]
            pub const $constant: &str = $port;
        )?)*

        $(#[$meta])*
        #[derive(Debug, Clone, Copy)]
        $vis struct $name {
            $($(#[$field_meta])* pub $field: $crate::__port_type!(OutputPort, $presence),)*
        }

        impl $name {
            /// Bind every port to its position in the hand-over's outputs.
            ///
            /// # Errors
            /// A `ValueError` refusal for the first required output the hand-over lacks.
            pub fn bind(handover: &$crate::Handover) -> Result<Self, $crate::Refusal> {
                Ok(Self { $($field: $crate::__port_bind!(OutputPort, $presence, handover, $port),)* })
            }
        }
    };
}

/// The field type of a port: the port, or an `Option` of it for an optional one.
#[doc(hidden)]
#[macro_export]
macro_rules! __port_type {
    ($port:ident, required) => { $crate::$port };
    ($port:ident, optional) => { Option<$crate::$port> };
}

/// The binding of a port: required ones fail without it, optional ones become `None`.
#[doc(hidden)]
#[macro_export]
macro_rules! __port_bind {
    ($port:ident, required, $handover:expr, $name:literal) => {
        $crate::$port::bind($handover, $name)?
    };
    ($port:ident, optional, $handover:expr, $name:literal) => {
        $crate::$port::bind_optional($handover, $name)
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    crate::input_ports! {
        /// Two inputs of the example hand-over and one it lacks.
        struct ExampleInputs {
            /// Always declared.
            ambient: required "TemperatureAmbient",
            /// Declared with hot-water preparation.
            dhw: optional "OnOffSwitchDHW",
            /// Never declared.
            missing: optional "NoSuchInput",
        }
    }

    crate::output_ports! {
        /// One output of the example hand-over.
        struct ExampleOutputs {
            /// Always declared.
            cop: required "COP",
        }
    }

    fn example() -> Handover {
        Handover::parse(include_str!("../tests/handover_example.json")).expect("parses")
    }

    /// A port bound to the wrong position would feed the step another input's value.
    #[test]
    fn ports_read_the_value_at_their_names_position() {
        let handover = example();
        let ports = ExampleInputs::bind(&handover).expect("binds");
        let position = handover.input_names.iter().position(|name| name == "TemperatureAmbient").expect("declared");
        let mut inputs = vec![0.0; handover.input_names.len()];
        inputs[position] = -3.5;
        assert_eq!(ports.ambient.value(&inputs), -3.5);
        assert!(ports.missing.is_none());
        assert_eq!(ports.dhw.is_some(), handover.input_names.iter().any(|name| name == "OnOffSwitchDHW"));
    }

    /// A required port the hand-over lacks must fail at construction, naming the port.
    #[test]
    fn a_missing_required_port_fails_with_its_name() {
        let error = InputPort::bind(&example(), "NoSuchInput").expect_err("missing");
        assert!(error.message.contains("NoSuchInput"), "{error}");
    }

    /// An output set through its port must land at its position; the others stay unset.
    #[test]
    fn outputs_land_at_their_position_and_clear() {
        let handover = example();
        let ports = ExampleOutputs::bind(&handover).expect("binds");
        let mut outputs = Outputs::new(handover.output_names.len());
        outputs.set(ports.cop, 3.25);
        let position = handover.output_names.iter().position(|name| name == "COP").expect("declared");
        assert_eq!(outputs.values()[position], Some(3.25));
        assert_eq!(outputs.values().iter().filter(|value| value.is_some()).count(), 1);
        assert!(outputs.set_declared(None, "NoSuchOutput", 1.0).is_err());
        outputs.clear();
        assert!(outputs.values().iter().all(Option::is_none));
    }
}
