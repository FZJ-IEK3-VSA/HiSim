//! `json.encoder.py_encode_basestring_ascii`: one Python `str` as `json.dumps` writes it by default.
//!
//! `ensure_ascii=True` leaves ASCII printable characters alone, writes JSON's short escapes for a quote, a backslash
//! and the named controls, spells every other non-ASCII code point as a lower-case `\\uXXXX` escape, and writes a
//! code point beyond the BMP as a UTF-16 surrogate pair. Python's `str` can also hold a lone surrogate read from a
//! `\\uXXXX` escape; [`PyChar::Surrogate`] keeps one so a JSON key's code points survive `json.loads` and back.
//!
//! This is the one JSON string encoder of the Rust crates: `hisim-cache` renders canonical and legacy keys with it,
//! and `hisim-postprocessing` renders `all_kpis.json` with it.

/// One code point of a Python `str`, or an unpaired UTF-16 surrogate `json.loads` keeps from an escape.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PyChar {
    /// A Unicode scalar value, including one combined from a UTF-16 surrogate pair.
    Scalar(char),
    /// A lone surrogate code unit, which Python's `str` holds and `ensure_ascii` writes as `\uXXXX`.
    Surrogate(u16),
}

impl PyChar {
    /// Python's `ord(ch)`: a scalar's code point, or a lone surrogate's own code unit.
    #[must_use]
    pub fn code_point(&self) -> u32 {
        match self {
            Self::Scalar(value) => *value as u32,
            Self::Surrogate(unit) => u32::from(*unit),
        }
    }
}

/// A Python `str`, held as code points rather than escaped JSON text so `sort_keys` sees Python's order.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct PyString {
    /// The string's code points, in order.
    pub chars: Vec<PyChar>,
}

impl From<&str> for PyString {
    /// A Rust UTF-8 string has only Unicode scalar values; Python's `str` holds the same code points.
    fn from(value: &str) -> Self {
        Self { chars: value.chars().map(PyChar::Scalar).collect() }
    }
}

/// `json.encoder.py_encode_basestring_ascii`: `ensure_ascii`, lower-case hex and UTF-16 surrogate pairs.
#[must_use]
pub fn encode_py_string_ascii(value: &PyString) -> String {
    let mut text = String::from("\"");
    for unit in &value.chars {
        match unit {
            PyChar::Surrogate(code) => text.push_str(&format!("\\u{code:04x}")),
            PyChar::Scalar(scalar) => {
                let code = *scalar as u32;
                match *scalar {
                    '"' => text.push_str("\\\""),
                    '\\' => text.push_str("\\\\"),
                    '\u{8}' => text.push_str("\\b"),
                    '\u{c}' => text.push_str("\\f"),
                    '\n' => text.push_str("\\n"),
                    '\r' => text.push_str("\\r"),
                    '\t' => text.push_str("\\t"),
                    _ if code < 0x20 => text.push_str(&format!("\\u{code:04x}")),
                    _ if code < 0x7f => text.push(*scalar),
                    _ if code <= 0xFFFF => text.push_str(&format!("\\u{code:04x}")),
                    _ => {
                        let offset = code - 0x1_0000;
                        let high = 0xD800 | (offset >> 10);
                        let low = 0xDC00 | (offset & 0x3FF);
                        text.push_str(&format!("\\u{high:04x}\\u{low:04x}"));
                    }
                }
            }
        }
    }
    text.push('"');
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A non-ASCII BMP code point is one lower-case escape, and an astral code point its UTF-16 pair.
    #[test]
    fn ensure_ascii_escapes_one_code_point_at_a_time() {
        assert_eq!(encode_py_string_ascii(&PyString::from("°C")), "\"\\u00b0C\"");
        assert_eq!(encode_py_string_ascii(&PyString::from("😀")), "\"\\ud83d\\ude00\"");
    }

    /// JSON's short escapes stand for their control characters, and a quote ends no string early.
    #[test]
    fn json_s_short_escapes_are_written_for_the_controls() {
        let text = "\"\\/\u{8}\u{c}\n\r\t\u{0}";
        assert_eq!(encode_py_string_ascii(&PyString::from(text)), r#""\"\\/\b\f\n\r\t\u0000""#);
    }

    /// A lone surrogate Python read from an escape survives as its own code unit, not a replacement character.
    #[test]
    fn a_lone_surrogate_is_kept_as_its_own_escape() {
        let value = PyString { chars: vec![PyChar::Surrogate(0xD800), PyChar::Scalar('a')] };
        assert_eq!(encode_py_string_ascii(&value), "\"\\ud800a\"");
        assert_eq!(value.chars[0].code_point(), 0xD800);
    }
}
