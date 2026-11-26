//! The refusals the heat pump's step raises, each with the Python exception class its message starts with.

use std::fmt;

use hisim_rust_hydronics::engine::HydronicsError;

/// A refusal of the step, as the twin raises it: a Python `ValueError` whose message starts with the class name.
#[derive(Debug, Clone, PartialEq)]
pub struct Refusal {
    /// The message the twin raises, class name, colon, message.
    pub message: String,
}

impl Refusal {
    /// A `ValueError`, the class of every refusal of the component itself.
    pub fn value_error(message: impl Into<String>) -> Self {
        Self::named("ValueError", message)
    }

    /// A refusal of a named Python exception class, such as a hydronics subclass of `ValueError`.
    pub fn named(class_name: &str, message: impl Into<String>) -> Self {
        Self {
            message: format!("{}: {}", class_name, message.into()),
        }
    }
}

impl From<HydronicsError> for Refusal {
    fn from(error: HydronicsError) -> Self {
        Self {
            message: error.python_message(),
        }
    }
}

impl fmt::Display for Refusal {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{}", self.message)
    }
}

impl std::error::Error for Refusal {}
