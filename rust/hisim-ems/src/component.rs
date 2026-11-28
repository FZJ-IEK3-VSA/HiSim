//! The port names and Python string repr of the energy manager's wiring refusal, mirroring `hisim/component.py`.
//!
//! `distribute_available_surplus_electricity_iterative` prints the ranked inputs' `ComponentInput.fullname` and the
//! ranked outputs' `ComponentOutput.full_name` when their lengths disagree. Both are `<object name> # <field name>`,
//! and Python's `repr` of the list quotes every name. Nothing else of `component.py` takes part in the step: the
//! step's input and output values are the twin's `inputs` slice and `Outputs`.

/// `ComponentInput.fullname` and `ComponentOutput.full_name`: the owning component's name, `" # "`, the field name.
pub fn full_name(component_name: &str, field_name: &str) -> String {
    format!("{component_name} # {field_name}")
}

/// Python's `repr` of a list of strings, as the f-strings of a refusal print it.
///
/// Python uses single quotes unless the string has a single quote but no double quote, and escapes backslashes,
/// the quote it chose and the common control characters. Port names are identifiers, but a wiring may grow one
/// from a name that carries a quote.
pub fn python_names<'a>(names: impl IntoIterator<Item = &'a str>) -> String {
    let mut text = String::from("[");
    for (index, name) in names.into_iter().enumerate() {
        if index > 0 {
            text.push_str(", ");
        }
        text.push_str(&python_string(name));
    }
    text.push(']');
    text
}

/// Python's `repr` of one string: the quote it chooses, the escapes it uses and the characters it keeps.
///
/// A `KeyError`'s message is the `repr` of its key, so a missing battery pairing uses this spelling too.
pub fn python_string(value: &str) -> String {
    let quote = if value.contains('\'') && !value.contains('"') { '"' } else { '\'' };
    let mut text = String::new();
    text.push(quote);
    for character in value.chars() {
        match character {
            '\\' => text.push_str("\\\\"),
            '\n' => text.push_str("\\n"),
            '\r' => text.push_str("\\r"),
            '\t' => text.push_str("\\t"),
            character if character == quote => {
                text.push('\\');
                text.push(character);
            }
            character if character.is_control() => text.push_str(&format!("\\x{:02x}", character as u32)),
            character => text.push(character),
        }
    }
    text.push(quote);
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A refusal prints `<component> # <field>` and Python's list repr, not Rust's Debug form.
    #[test]
    fn full_names_and_python_lists_follow_python() {
        assert_eq!(full_name("EMS", "PV"), "EMS # PV");
        assert_eq!(python_names(["EMS # PV", "EMS # HP"]), "['EMS # PV', 'EMS # HP']");
        assert_eq!(python_names([]), "[]");
        assert_eq!(python_names(["it's"]), "[\"it's\"]");
        assert_eq!(python_names(["a\\b"]), "['a\\\\b']");
    }
}
