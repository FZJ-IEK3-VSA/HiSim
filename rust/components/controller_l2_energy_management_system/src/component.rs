//! Python's `repr` of the names and counts the energy manager's wiring refusals print, mirroring the strings
//! `hisim/component.py` and the pairing methods of `controller_l2_energy_management_system.py` format.
//!
//! `ComponentInput.fullname` and `ComponentOutput.full_name` are `hisim_component::ComponentInput`, which joins the
//! owning component's name and a port's field name with `" # "`. What is left here is Python's `repr` of a list of
//! strings (`f"{missing}"`, `f"{[input.fullname for input in inputs_sorted]}"`) and of a list of integers
//! (`f"{[len(found[key]) for key in missing]}"`), so a refusal carries the same message as Python's.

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

/// Python's `repr` of a list of integers, as a battery-pairing refusal prints its counts.
pub fn python_ints(counts: &[usize]) -> String {
    let mut text = String::from("[");
    for (index, count) in counts.iter().enumerate() {
        if index > 0 {
            text.push_str(", ");
        }
        text.push_str(&count.to_string());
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
    use hisim_component::ComponentInput;

    /// A refusal prints `<component> # <field>` and Python's list repr, not Rust's Debug form.
    #[test]
    fn full_names_and_python_lists_follow_python() {
        assert_eq!(ComponentInput::new("EMS", "PV").fullname, "EMS # PV",);
        assert_eq!(python_names(["EMS # PV", "EMS # HP"]), "['EMS # PV', 'EMS # HP']");
        assert_eq!(python_names([]), "[]");
        assert_eq!(python_names(["it's"]), "[\"it's\"]");
        assert_eq!(python_names(["a\\b"]), "['a\\\\b']");
        assert_eq!(python_ints(&[]), "[]");
        assert_eq!(python_ints(&[0, 2]), "[0, 2]");
    }
}
