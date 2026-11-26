//! The error a twin raises where its Python component raises, named by the Python exception class.

use std::fmt;

/// A refusal of a twin: the Python exception class it stands for and its message.
///
/// The PyO3 layer raises it as a Python `ValueError` whose message is `"<class>: <message>"`, for example
/// `ValueError("NegativeMassFlowError: mass_flow_kg_per_s must be >= 0 kg/s, got -1.0.")`, so a test compares the
/// Python and the Rust refusal by class and message.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Refusal {
    /// The Python exception class's name, such as `ValueError` or `NegativeMassFlowError`.
    pub class_name: String,
    /// The message, without the class name.
    pub message: String,
}

impl Refusal {
    /// A refusal of the named Python exception class.
    pub fn new(class_name: &str, message: impl Into<String>) -> Self {
        Self {
            class_name: class_name.to_string(),
            message: message.into(),
        }
    }

    /// A refusal Python raises as a plain `ValueError`.
    pub fn value_error(message: impl Into<String>) -> Self {
        Self::new("ValueError", message)
    }

    /// The text the twin raises: the class name, a colon, a space and the message.
    pub fn python_message(&self) -> String {
        format!("{}: {}", self.class_name, self.message)
    }
}

impl fmt::Display for Refusal {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.python_message())
    }
}

impl std::error::Error for Refusal {}

#[cfg(test)]
mod tests {
    use super::*;

    /// A message without its class name would not let a test tell a hydronics refusal from a plain ValueError.
    #[test]
    fn the_python_message_starts_with_the_class_name() {
        let refusal = Refusal::new("NegativeMassFlowError", "mass_flow_kg_per_s must be >= 0 kg/s, got -1.0.");
        assert_eq!(
            refusal.python_message(),
            "NegativeMassFlowError: mass_flow_kg_per_s must be >= 0 kg/s, got -1.0."
        );
        assert_eq!(Refusal::value_error("x").class_name, "ValueError");
    }
}
