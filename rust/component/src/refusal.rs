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
        Self { class_name: class_name.to_string(), message: message.into() }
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

/// Python's `repr` of a `str`, as an f-string's `{name!r}` writes it into a message.
///
/// Single quotes, unless the text holds a single quote and no double quote; a backslash, the chosen quote, `\t`,
/// `\n` and `\r` are escaped, and every other ASCII control character as `\xNN`. Example: `BUI1` is written
/// `'BUI1'`, `it's` is written `"it's"`. A printable character beyond ASCII stays as it is, as in Python 3.
#[must_use]
pub fn py_str_repr(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut repr = String::with_capacity(text.len() + 2);
    repr.push(quote);
    for character in text.chars() {
        match character {
            '\\' => repr.push_str("\\\\"),
            '\t' => repr.push_str("\\t"),
            '\n' => repr.push_str("\\n"),
            '\r' => repr.push_str("\\r"),
            _ if character == quote => {
                repr.push('\\');
                repr.push(character);
            }
            _ if character.is_ascii_control() => repr.push_str(&format!("\\x{:02x}", u32::from(character))),
            _ => repr.push(character),
        }
    }
    repr.push(quote);
    repr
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
        assert_eq!(refusal.python_message(), "NegativeMassFlowError: mass_flow_kg_per_s must be >= 0 kg/s, got -1.0.");
        assert_eq!(Refusal::value_error("x").class_name, "ValueError");
    }

    /// Each case is what Python's `repr` of the same text prints: the quote it picks, and the escapes of a
    /// backslash, its own quote and a control character.
    #[test]
    fn a_string_s_repr_follows_python() {
        assert_eq!(py_str_repr("BUI1"), "'BUI1'");
        assert_eq!(py_str_repr("it's"), "\"it's\"");
        assert_eq!(py_str_repr("say \"it's\""), "'say \"it\\'s\"'");
        assert_eq!(py_str_repr("a\\b\tc\nd"), "'a\\\\b\\tc\\nd'");
        assert_eq!(py_str_repr("\u{1}"), "'\\x01'");
        assert_eq!(py_str_repr("Wärme"), "'Wärme'");
    }
}
