//! `Lib/json/decoder.py`, `Lib/json/encoder.py` and `json.dumps`: a key's JSON, character for character.
//!
//! `CanonicalJson.dumps` of `hisim/caching/keys.py` calls `json.dumps(tree, sort_keys=True,
//! separators=(",", ":"))`; `dataclasses_json`'s `to_json` of the occupancy's key view calls plain
//! `json.dumps(value)`, with default separators and the keys in their order. Python's `json.loads`
//! accepts `NaN`, `Infinity` and `-Infinity`, which a canonical key refuses, and combines UTF-16
//! surrogate escapes before sorting or rendering strings. This module parses into an ordered tree of
//! its own, so no `serde_json` map type or `preserve_order` feature decides a key's order.
//!
//! CPython's `float.__repr__` uses David Gay's shortest digits with round-to-even ties; Rust's
//! `format!("{:?}")`, which `hisim_component::numbers::py_float_repr` uses, breaks some of those ties the
//! other way (`-111275153569243.13` for Python's `-111275153569243.12`). Ryu's shortest digits agree
//! with Python's, so [`py_float_repr`] applies CPython's own fixed-versus-exponent thresholds to them.

use std::cmp::Ordering;

use hisim_component::Refusal;

/// Python's `json.loads` refuses nesting deeper than this before the process runs out of stack.
const MAX_NESTING: usize = 1000;

/// Which `json.dumps` call a rendering stands for.
#[derive(Clone, Copy, PartialEq, Eq)]
enum JsonForm {
    /// `CanonicalJson.dumps`: sorted keys, `separators=(",", ":")`, no non-finite floats.
    CanonicalJson,
    /// `dataclasses_json.to_json`: `json.dumps(value)`, keys in order, default separators.
    ToJson,
}

impl JsonForm {
    /// `json.dumps`' separator between two array items or object members.
    fn item_separator(self) -> &'static str {
        match self {
            Self::CanonicalJson => ",",
            Self::ToJson => ", ",
        }
    }

    /// `json.dumps`' separator between an object key and its value.
    fn key_separator(self) -> &'static str {
        match self {
            Self::CanonicalJson => ":",
            Self::ToJson => ": ",
        }
    }
}

/// One code point of a Python `str`, or an unpaired UTF-16 surrogate `json.loads` keeps from an escape.
#[derive(Clone, Debug, PartialEq, Eq)]
enum PyChar {
    /// A Unicode scalar value, including one combined from a UTF-16 surrogate pair.
    Scalar(char),
    /// A lone surrogate code unit, which Python's `str` holds and `ensure_ascii` writes as `\uXXXX`.
    Surrogate(u16),
}

impl PyChar {
    /// Python's `ord(ch)`: a scalar's code point, or a lone surrogate's own code unit.
    fn code_point(&self) -> u32 {
        match self {
            Self::Scalar(value) => *value as u32,
            Self::Surrogate(unit) => u32::from(*unit),
        }
    }
}

/// A Python `str`, held as code points rather than escaped JSON text so `sort_keys` sees Python's order.
#[derive(Clone, Debug, PartialEq, Eq)]
struct PyString {
    /// The string's code points, in order.
    chars: Vec<PyChar>,
}

/// One value of `json.loads`' tree; an int keeps its decimal text and a float keeps its `f64` bits.
#[derive(Clone, Debug)]
enum Value {
    /// Python's `None`.
    Null,
    /// Python's `True` or `False`.
    Bool(bool),
    /// A Python `int`, as `int.__repr__` writes it.
    Int(String),
    /// A Python `float`, including a non-finite one that a canonical key refuses.
    Float(f64),
    /// A Python `str`.
    Str(PyString),
    /// A Python `list`.
    Array(Vec<Value>),
    /// A Python `dict` or `OrderedDict`: keys in the text's order, with duplicates replaced in place.
    Object(Vec<(PyString, Value)>),
}

/// `CanonicalJson.dumps`: parse one JSON value, sort every mapping's keys, then render without spaces.
///
/// # Errors
/// A `ValueError` for text that is not exactly one JSON value, for a non-finite number, or for
/// nesting too deep to mirror Python's decoder.
pub(crate) fn canonical_json_text(dto_text: &str) -> Result<String, Refusal> {
    let mut value = parse(dto_text)?;
    sort_keys(&mut value);
    render_value(&value, JsonForm::CanonicalJson, 0)
}

/// `dataclasses_json.to_json`'s `json.dumps(value)`: keys in order, `", "` and `": "` separators.
///
/// # Errors
/// A `ValueError` for text that is not exactly one JSON value or for nesting too deep to decode.
pub(crate) fn legacy_json_text(value_text: &str) -> Result<String, Refusal> {
    let value = parse(value_text)?;
    render_value(&value, JsonForm::ToJson, 0)
}

/// `tests/rust_references/cache_keys.py::legacy_json`: a value's `to_json` form as a Python module gives it.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the module was built without one, or for text
/// that is not exactly one JSON value.
pub fn legacy_json(value_text: &str) -> Result<String, Refusal> {
    crate::producer_manifest::manifest()?;
    legacy_json_text(value_text)
}

/// `json.loads(..., parse_constant=...)`: one JSON value and nothing but whitespace after it.
fn parse(text: &str) -> Result<Value, Refusal> {
    let mut parser = Parser::new(text);
    let value = parser.parse_value(0)?;
    parser.skip_whitespace();
    if parser.position != parser.text.len() {
        return Err(parser.error("extra data after the one JSON value"));
    }
    Ok(value)
}

/// `json.dumps(sort_keys=True)`: sort by the keys' Python code points, not by their escaped spelling.
fn sort_keys(value: &mut Value) {
    match value {
        Value::Array(items) => {
            for item in items {
                sort_keys(item);
            }
        }
        Value::Object(entries) => {
            for (_, item) in entries.iter_mut() {
                sort_keys(item);
            }
            entries.sort_by(|left, right| py_string_cmp(&left.0, &right.0));
        }
        Value::Null | Value::Bool(_) | Value::Int(_) | Value::Float(_) | Value::Str(_) => {}
    }
}

/// Python's `str.__lt__` for two keys; an astral code point sorts above U+E000 even though its UTF-16 lead does not.
fn py_string_cmp(left: &PyString, right: &PyString) -> Ordering {
    for (left_char, right_char) in left.chars.iter().zip(&right.chars) {
        match left_char.code_point().cmp(&right_char.code_point()) {
            Ordering::Equal => {}
            other => return other,
        }
    }
    left.chars.len().cmp(&right.chars.len())
}

/// A byte reader of one JSON text, whose position always lies on a UTF-8 character boundary.
struct Parser<'a> {
    /// `json.loads`' text.
    text: &'a str,
    /// The byte offset of the next character.
    position: usize,
}

impl<'a> Parser<'a> {
    /// A reader at the first byte of one JSON text.
    fn new(text: &'a str) -> Self {
        Self { text, position: 0 }
    }

    /// The next byte without consuming it.
    fn peek_byte(&self) -> Option<u8> {
        self.text.as_bytes().get(self.position).copied()
    }

    /// The next Unicode character, consuming its UTF-8 bytes.
    fn next_char(&mut self) -> Option<char> {
        let value = self.text.get(self.position..)?.chars().next()?;
        self.position += value.len_utf8();
        Some(value)
    }

    /// Whether the remaining text begins with one Python JSON literal or non-finite constant.
    fn starts_with(&self, token: &str) -> bool {
        self.text.get(self.position..).is_some_and(|rest| rest.starts_with(token))
    }

    /// `json.decoder.WHITESPACE`: skip spaces, tabs, newlines and carriage returns.
    fn skip_whitespace(&mut self) {
        while matches!(self.peek_byte(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.position += 1;
        }
    }

    /// `JSONDecodeError` with the byte where Python's scanner stopped.
    fn error(&self, reason: &str) -> Refusal {
        Refusal::value_error(format!("The JSON text is not one value: {reason} at byte {}.", self.position))
    }

    /// Consume one expected byte after the whitespace Python allows before it.
    fn expect_byte(&mut self, expected: u8) -> Result<(), Refusal> {
        self.skip_whitespace();
        if self.peek_byte() == Some(expected) {
            self.position += 1;
            Ok(())
        } else {
            Err(self.error(&format!("expected {} after whitespace", expected as char)))
        }
    }

    /// Consume one of `true`, `false`, `null`, `NaN`, `Infinity` or `-Infinity`.
    fn literal(&mut self, token: &str, value: Value) -> Result<Value, Refusal> {
        if self.starts_with(token) {
            self.position += token.len();
            Ok(value)
        } else {
            Err(self.error(&format!("expected the literal {token}")))
        }
    }

    /// `JSONDecoder.scan_once`: one JSON value, with Python's bare non-finite constants accepted.
    fn parse_value(&mut self, depth: usize) -> Result<Value, Refusal> {
        if depth > MAX_NESTING {
            return Err(self.error("nesting deeper than Python's JSON decoder allows"));
        }
        self.skip_whitespace();
        match self.peek_byte() {
            Some(b'{') => self.parse_object(depth),
            Some(b'[') => self.parse_array(depth),
            Some(b'"') => Ok(Value::Str(self.parse_string()?)),
            Some(b't') => self.literal("true", Value::Bool(true)),
            Some(b'f') => self.literal("false", Value::Bool(false)),
            Some(b'n') => self.literal("null", Value::Null),
            Some(b'N') => self.literal("NaN", Value::Float(f64::NAN)),
            Some(b'I') => self.literal("Infinity", Value::Float(f64::INFINITY)),
            Some(b'-') if self.starts_with("-Infinity") => self.literal("-Infinity", Value::Float(f64::NEG_INFINITY)),
            Some(b'-' | b'0'..=b'9') => self.parse_number(),
            _ => Err(self.error("expected a JSON value")),
        }
    }

    /// `JSONObject`: keys in the text's order; a duplicate replaces the first entry's value, as Python's dict does.
    fn parse_object(&mut self, depth: usize) -> Result<Value, Refusal> {
        self.expect_byte(b'{')?;
        let mut entries: Vec<(PyString, Value)> = Vec::new();
        self.skip_whitespace();
        if self.peek_byte() == Some(b'}') {
            self.position += 1;
            return Ok(Value::Object(entries));
        }
        loop {
            let key = self.parse_string()?;
            self.expect_byte(b':')?;
            self.skip_whitespace();
            let value = self.parse_value(depth + 1)?;
            if let Some(existing) = entries.iter_mut().find(|(name, _)| *name == key) {
                existing.1 = value;
            } else {
                entries.push((key, value));
            }
            self.skip_whitespace();
            match self.peek_byte() {
                Some(b',') => self.position += 1,
                Some(b'}') => {
                    self.position += 1;
                    break;
                }
                _ => return Err(self.error("expected ',' or '}' in an object")),
            }
        }
        Ok(Value::Object(entries))
    }

    /// `JSONArray`: one value per element, in the text's order.
    fn parse_array(&mut self, depth: usize) -> Result<Value, Refusal> {
        self.expect_byte(b'[')?;
        let mut items = Vec::new();
        self.skip_whitespace();
        if self.peek_byte() == Some(b']') {
            self.position += 1;
            return Ok(Value::Array(items));
        }
        loop {
            items.push(self.parse_value(depth + 1)?);
            self.skip_whitespace();
            match self.peek_byte() {
                Some(b',') => self.position += 1,
                Some(b']') => {
                    self.position += 1;
                    break;
                }
                _ => return Err(self.error("expected ',' or ']' in an array")),
            }
        }
        Ok(Value::Array(items))
    }

    /// `NUMBER_RE`: an int keeps its decimal text; a float is parsed with serde_json's round-trip reader.
    fn parse_number(&mut self) -> Result<Value, Refusal> {
        let start = self.position;
        if self.peek_byte() == Some(b'-') {
            self.position += 1;
        }
        match self.peek_byte() {
            Some(b'0') => self.position += 1,
            Some(b'1'..=b'9') => self.take_digits()?,
            _ => return Err(self.error("expected the integer digits of a number")),
        }
        let mut is_float = false;
        if self.peek_byte() == Some(b'.') {
            is_float = true;
            self.position += 1;
            self.take_digits()?;
        }
        if matches!(self.peek_byte(), Some(b'e' | b'E')) {
            is_float = true;
            self.position += 1;
            if matches!(self.peek_byte(), Some(b'+' | b'-')) {
                self.position += 1;
            }
            self.take_digits()?;
        }
        let token = self.text.get(start..self.position).ok_or_else(|| self.error("a number ended outside the text"))?;
        if is_float {
            Ok(Value::Float(parse_float(token)?))
        } else {
            Ok(Value::Int(normalize_int(token)))
        }
    }

    /// Consume one or more decimal digits, as a fraction or exponent must hold.
    fn take_digits(&mut self) -> Result<(), Refusal> {
        let start = self.position;
        while matches!(self.peek_byte(), Some(b'0'..=b'9')) {
            self.position += 1;
        }
        if self.position == start {
            Err(self.error("expected one or more decimal digits"))
        } else {
            Ok(())
        }
    }

    /// `py_scanstring`: escapes, unescaped control characters and UTF-16 surrogate pairs as Python reads them.
    fn parse_string(&mut self) -> Result<PyString, Refusal> {
        self.expect_byte(b'"')?;
        let mut chars = Vec::new();
        loop {
            let Some(value) = self.next_char() else {
                return Err(self.error("an unterminated string"));
            };
            match value {
                '"' => return Ok(PyString { chars }),
                '\\' => {
                    let Some(escape) = self.next_char() else {
                        return Err(self.error("a string ends after a backslash"));
                    };
                    match escape {
                        '"' => chars.push(PyChar::Scalar('"')),
                        '\\' => chars.push(PyChar::Scalar('\\')),
                        '/' => chars.push(PyChar::Scalar('/')),
                        'b' => chars.push(PyChar::Scalar('\u{8}')),
                        'f' => chars.push(PyChar::Scalar('\u{c}')),
                        'n' => chars.push(PyChar::Scalar('\n')),
                        'r' => chars.push(PyChar::Scalar('\r')),
                        't' => chars.push(PyChar::Scalar('\t')),
                        'u' => {
                            let code = self.take_hex4()?;
                            self.push_unicode_escape(&mut chars, code)?;
                        }
                        _ => return Err(self.error("an unknown string escape")),
                    }
                }
                control if (control as u32) < 0x20 => {
                    return Err(self.error("an unescaped control character in a string"));
                }
                scalar => chars.push(PyChar::Scalar(scalar)),
            }
        }
    }

    /// Consume one `\uXXXX` escape's four hexadecimal digits.
    fn take_hex4(&mut self) -> Result<u16, Refusal> {
        let digits = self
            .text
            .get(self.position..)
            .and_then(|rest| rest.get(..4))
            .ok_or_else(|| self.error("a \\u escape has no four digits"))?;
        let code = hex4(digits).ok_or_else(|| self.error("a \\u escape is not four hexadecimal digits"))?;
        self.position += 4;
        Ok(code)
    }

    /// The low surrogate of a pair immediately following a high-surrogate escape, without consuming it yet.
    fn peek_low_surrogate(&self) -> Option<u16> {
        let rest = self.text.get(self.position..)?.strip_prefix("\\u")?;
        let low = hex4(rest.get(..4)?)?;
        (0xDC00..=0xDFFF).contains(&low).then_some(low)
    }

    /// `py_scanstring`'s combination of a high and low surrogate escape into one astral code point.
    fn push_unicode_escape(&mut self, chars: &mut Vec<PyChar>, code: u16) -> Result<(), Refusal> {
        if (0xD800..=0xDBFF).contains(&code) {
            if let Some(low) = self.peek_low_surrogate() {
                self.position += 6;
                let scalar = 0x1_0000 + ((u32::from(code) - 0xD800) << 10) + (u32::from(low) - 0xDC00);
                let value = char::from_u32(scalar)
                    .ok_or_else(|| self.error("a surrogate pair is not a Unicode scalar value"))?;
                chars.push(PyChar::Scalar(value));
                return Ok(());
            }
            chars.push(PyChar::Surrogate(code));
            return Ok(());
        }
        if (0xDC00..=0xDFFF).contains(&code) {
            chars.push(PyChar::Surrogate(code));
            return Ok(());
        }
        let value =
            char::from_u32(u32::from(code)).ok_or_else(|| self.error("a \\u escape is not a Unicode scalar value"))?;
        chars.push(PyChar::Scalar(value));
        Ok(())
    }
}

/// `int(token)` of a JSON integer token, whose only spelling change is `-0` becoming `0`.
fn normalize_int(token: &str) -> String {
    if token == "-0" {
        "0".to_string()
    } else {
        token.to_string()
    }
}

/// `float(token)` with serde_json's `float_roundtrip` reader; an overflowing decimal is Python's infinity.
fn parse_float(token: &str) -> Result<f64, Refusal> {
    match serde_json::from_str::<f64>(token) {
        Ok(value) => Ok(value),
        Err(serde_error) => token.parse::<f64>().map_err(|parse_error| {
            Refusal::value_error(format!(
                "The JSON number {token:?} is not a Python float: {serde_error}; {parse_error}."
            ))
        }),
    }
}

/// Four ASCII hexadecimal digits of a `\uXXXX` escape.
fn hex4(digits: &str) -> Option<u16> {
    if digits.len() != 4 || !digits.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return None;
    }
    u16::from_str_radix(digits, 16).ok()
}

/// `json.encoder.py_encode_basestring_ascii`: `ensure_ascii`, lower-case hex and UTF-16 surrogate pairs.
fn encode_py_string_ascii(value: &PyString) -> String {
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

/// `json.dumps`' rendering of one value, with the form's separators and non-finite rule.
fn render_value(value: &Value, form: JsonForm, depth: usize) -> Result<String, Refusal> {
    if depth > MAX_NESTING {
        return Err(Refusal::value_error("The JSON tree is nested too deeply to render.".to_string()));
    }
    match value {
        Value::Null => Ok("null".to_string()),
        Value::Bool(true) => Ok("true".to_string()),
        Value::Bool(false) => Ok("false".to_string()),
        Value::Int(text) => Ok(text.clone()),
        Value::Float(number) => render_float(*number, form),
        Value::Str(text) => Ok(encode_py_string_ascii(text)),
        Value::Array(items) => render_array(items, form, depth + 1),
        Value::Object(entries) => render_object(entries, form, depth + 1),
    }
}

/// `json.encoder._floatstr`: bare `NaN`/`Infinity` tokens, which `CanonicalJson.dumps` refuses.
fn render_float(value: f64, form: JsonForm) -> Result<String, Refusal> {
    if value.is_nan() {
        return non_finite_number("NaN", form);
    }
    if value.is_infinite() {
        return non_finite_number(if value.is_sign_negative() { "-Infinity" } else { "Infinity" }, form);
    }
    py_float_repr(value)
}

/// A canonical key has no non-finite form; `json.dumps` of a legacy value writes Python's bare token.
fn non_finite_number(token: &str, form: JsonForm) -> Result<String, Refusal> {
    if form == JsonForm::CanonicalJson {
        Err(Refusal::value_error(format!(
            "The DTO holds the non-finite number {token}, which has no canonical JSON form."
        )))
    } else {
        Ok(token.to_string())
    }
}

/// `json.dumps` of a Python `list`.
fn render_array(items: &[Value], form: JsonForm, depth: usize) -> Result<String, Refusal> {
    let mut text = String::from("[");
    for (index, item) in items.iter().enumerate() {
        if index > 0 {
            text.push_str(form.item_separator());
        }
        text.push_str(&render_value(item, form, depth)?);
    }
    text.push(']');
    Ok(text)
}

/// `json.dumps` of a Python `dict` or `OrderedDict`, in the tree's order.
fn render_object(entries: &[(PyString, Value)], form: JsonForm, depth: usize) -> Result<String, Refusal> {
    let mut text = String::from("{");
    for (index, (key, value)) in entries.iter().enumerate() {
        if index > 0 {
            text.push_str(form.item_separator());
        }
        text.push_str(&encode_py_string_ascii(key));
        text.push_str(form.key_separator());
        text.push_str(&render_value(value, form, depth)?);
    }
    text.push('}');
    Ok(text)
}

/// `float.__repr__`: Python's shortest round-trip digits, exponent below 1e-4 and from 1e16 up.
///
/// # Errors
/// A `ValueError` if Ryu's internal shortest decimal cannot be read, which a finite `f64` should never do.
fn py_float_repr(value: f64) -> Result<String, Refusal> {
    if !value.is_finite() {
        return Err(float_repr_refusal("a non-finite value has no finite float repr"));
    }
    let mut buffer = ryu::Buffer::new();
    let shortest = buffer.format_finite(value);
    let parts = shortest_decimal(shortest).ok_or_else(|| float_repr_refusal("the shortest decimal has no digits"))?;
    python_float_text(&parts)
}

/// A refusal for a failure of Ryu's internal decimal text, never for a valid finite float.
fn float_repr_refusal(reason: &str) -> Refusal {
    Refusal::value_error(format!("Python's float repr cannot be built: {reason}."))
}

/// The significant digits and decimal point of Ryu's shortest decimal: `0.digits * 10^decpt`.
struct ShortestDecimal {
    /// Whether Python's `repr` starts with a minus sign.
    negative: bool,
    /// The significant digits, without leading or trailing zeros.
    digits: String,
    /// `format_float_short`'s `decpt`: the position of the decimal point before the digits.
    decpt: i32,
}

/// Parse `ryu::Buffer::format_finite`'s fixed or scientific text into CPython's digits and `decpt`.
fn shortest_decimal(text: &str) -> Option<ShortestDecimal> {
    let (negative, body) = match text.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, text),
    };
    let (mantissa, exponent) = match body.split_once(['e', 'E']) {
        Some((digits, power)) => (digits, power.parse::<i32>().ok()?),
        None => (body, 0),
    };
    let (integer, fraction) = match mantissa.split_once('.') {
        Some((left, right)) => (left, right),
        None => (mantissa, ""),
    };
    let raw = format!("{integer}{fraction}");
    let leading = i32::try_from(raw.bytes().take_while(|byte| *byte == b'0').count()).ok()?;
    let digits = raw.trim_start_matches('0').trim_end_matches('0');
    if digits.is_empty() {
        return Some(ShortestDecimal { negative, digits: "0".to_string(), decpt: 0 });
    }
    let decpt = i32::try_from(integer.len()).ok()?.checked_add(exponent)?.checked_sub(leading)?;
    Some(ShortestDecimal { negative, digits: digits.to_string(), decpt })
}

/// `format_float_short`'s `case 'r'`: fixed from `decpt` -3 through 16, scientific outside that range.
fn python_float_text(parts: &ShortestDecimal) -> Result<String, Refusal> {
    let mut text = if parts.negative { "-".to_string() } else { String::new() };
    if parts.digits == "0" {
        text.push_str("0.0");
        return Ok(text);
    }
    if parts.decpt <= -4 || parts.decpt > 16 {
        let first = parts.digits.chars().next().ok_or_else(|| float_repr_refusal("no significant digit"))?;
        let rest = parts.digits.get(1..).ok_or_else(|| float_repr_refusal("the digits end too soon"))?;
        let exponent = parts.decpt.checked_sub(1).ok_or_else(|| float_repr_refusal("the exponent overflows"))?;
        let magnitude = exponent.checked_abs().ok_or_else(|| float_repr_refusal("the exponent has no magnitude"))?;
        text.push(first);
        if !rest.is_empty() {
            text.push('.');
            text.push_str(rest);
        }
        text.push('e');
        text.push(if exponent < 0 { '-' } else { '+' });
        text.push_str(&format!("{magnitude:02}"));
        return Ok(text);
    }
    if parts.decpt <= 0 {
        let zeros = parts.decpt.checked_neg().ok_or_else(|| float_repr_refusal("the decimal point overflows"))?;
        text.push_str("0.");
        text.push_str(&"0".repeat(usize::try_from(zeros).map_err(|_| float_repr_refusal("too many zeros"))?));
        text.push_str(&parts.digits);
        return Ok(text);
    }
    let digit_count = i32::try_from(parts.digits.len()).map_err(|_| float_repr_refusal("too many digits"))?;
    if parts.decpt >= digit_count {
        let zeros =
            usize::try_from(parts.decpt - digit_count).map_err(|_| float_repr_refusal("too many trailing zeros"))?;
        text.push_str(&parts.digits);
        text.push_str(&"0".repeat(zeros));
        text.push_str(".0");
        return Ok(text);
    }
    let at = usize::try_from(parts.decpt).map_err(|_| float_repr_refusal("the decimal point is negative"))?;
    let left = parts.digits.get(..at).ok_or_else(|| float_repr_refusal("the integer part is missing"))?;
    let right = parts.digits.get(at..).ok_or_else(|| float_repr_refusal("the fractional part is missing"))?;
    text.push_str(left);
    text.push('.');
    text.push_str(right);
    Ok(text)
}

#[cfg(test)]
mod tests {
    //! Python 3.11's `json.dumps` spellings, and every `ValueError` a key function can raise.

    use super::*;

    /// A Python `json.dumps` string holding JSON's escapes, controls and non-ASCII on both sides of the BMP.
    const UNUSUAL_TEXT: &str = r#"{"z": "\"\\/\b\f\n\r\t\u0000\u0001\u001f\u007f\u00e9\u00fc\u2028\u2029\ud7ff\ue000\uffff\ud83d\ude00\udbff\udfff", "a": ["\\", "/", "\u00e9", "\ud83d\ude00", "\udbff\udfff", "\ue000", "\uffff", null, true]}"#;

    /// `float.__repr__` of the boundary, subnormal, integral, negative-zero and tie cases of the spec.
    #[test]
    fn python_float_repr_uses_python_digits_and_exponent_thresholds() {
        let cases: [(f64, &str); 23] = [
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (5e-324, "5e-324"),
            (-5e-324, "-5e-324"),
            (f64::MAX, "1.7976931348623157e+308"),
            (1e-7, "1e-07"),
            (1e-5, "1e-05"),
            (1e16, "1e+16"),
            (1e17, "1e+17"),
            (0.1, "0.1"),
            (0.30000000000000004, "0.30000000000000004"),
            (123456789.12345679, "123456789.12345679"),
            (2.5e-05, "2.5e-05"),
            (1e22, "1e+22"),
            (1e21, "1e+21"),
            (100.0, "100.0"),
            (4.35, "4.35"),
            (1.0, "1.0"),
            (1234567890123456.0, "1234567890123456.0"),
            (0.0001, "0.0001"),
            (1e15, "1000000000000000.0"),
            (f64::MIN_POSITIVE, "2.2250738585072014e-308"),
            (-1e-5, "-1e-05"),
        ];
        for (value, expected) in cases {
            assert_eq!(py_float_repr(value).expect("a finite float has a repr"), expected);
        }
    }

    /// CPython's dtoa breaks shortest-decimal ties to even; Rust's `format!("{:?}")` rounds them up.
    #[test]
    fn python_float_repr_breaks_ties_as_cpython_does() {
        let cases: [(u64, &str); 4] = [
            (14040338048714897096, "-111275153569243.12"),
            (14059219268800671845, "-1997107851181081.2"),
            (4836085424095405545, "2056655888558458.2"),
            (14025755045254482080, "-11815244629156.312"),
        ];
        for (bits, expected) in cases {
            assert_eq!(py_float_repr(f64::from_bits(bits)).expect("a finite float has a repr"), expected);
        }
    }

    /// `ensure_ascii` escapes by code point, writes lower-case hex, leaves `/` alone and pairs astral characters.
    #[test]
    fn strings_render_as_python_encodes_them() {
        let expected_canonical = r#"{"a":["\\","/","\u00e9","\ud83d\ude00","\udbff\udfff","\ue000","\uffff",null,true],"z":"\"\\/\b\f\n\r\t\u0000\u0001\u001f\u007f\u00e9\u00fc\u2028\u2029\ud7ff\ue000\uffff\ud83d\ude00\udbff\udfff"}"#;
        let expected_legacy = r#"{"z": "\"\\/\b\f\n\r\t\u0000\u0001\u001f\u007f\u00e9\u00fc\u2028\u2029\ud7ff\ue000\uffff\ud83d\ude00\udbff\udfff", "a": ["\\", "/", "\u00e9", "\ud83d\ude00", "\udbff\udfff", "\ue000", "\uffff", null, true]}"#;
        assert_eq!(canonical_json_text(UNUSUAL_TEXT).expect("the text is JSON"), expected_canonical);
        assert_eq!(legacy_json_text(UNUSUAL_TEXT).expect("the text is JSON"), expected_legacy);
        assert_eq!(canonical_json_text(r#"{"a":"\/"}"#).expect("a slash can be escaped"), r#"{"a":"/"}"#);
        assert_eq!(
            canonical_json_text("{\"é\":\"😀\"}").expect("direct UTF-8 is JSON"),
            r#"{"\u00e9":"\ud83d\ude00"}"#
        );
        assert_eq!(canonical_json_text(r#"{"\ud800":1}"#).expect("a lone surrogate is kept"), r#"{"\ud800":1}"#);
    }

    /// `sort_keys` compares code points, so U+E000 comes before U+1F600 despite its larger UTF-16 lead unit.
    #[test]
    fn canonical_keys_sort_by_python_code_points_not_escaped_text() {
        let text = r#"{"\ud83d\ude00":1,"\ue000":2,"\uffff":3,"a":4,"\u007f":5}"#;
        let expected = r#"{"a":4,"\u007f":5,"\ue000":2,"\uffff":3,"\ud83d\ude00":1}"#;
        assert_eq!(canonical_json_text(text).expect("the text is JSON"), expected);
    }

    /// An int stays an int, a float a float, and Python's dict keeps a duplicate key's last value in its first place.
    #[test]
    fn numbers_and_duplicate_keys_follow_python_decoding() {
        let numbers =
            "[1,1.0,-0.0,5e-324,0.0001,1e-05,1e+16,1234567890123456.0,18446744073709551615,-9223372036854775808,-0]";
        let expected =
            "[1,1.0,-0.0,5e-324,0.0001,1e-05,1e+16,1234567890123456.0,18446744073709551615,-9223372036854775808,0]";
        assert_eq!(canonical_json_text(numbers).expect("the numbers are JSON"), expected);
        let duplicate = r#"{"a": 1, "b": 2, "a": 3}"#;
        assert_eq!(canonical_json_text(duplicate).expect("duplicates are JSON"), r#"{"a":3,"b":2}"#);
        assert_eq!(legacy_json_text(duplicate).expect("duplicates are JSON"), r#"{"a": 3, "b": 2}"#);
        assert_eq!(
            canonical_json_text(r#"{"\ud83d\ude00":1,"😀":2}"#).expect("a surrogate pair matches its scalar"),
            r#"{"\ud83d\ude00":2}"#
        );
    }

    /// `CanonicalJson` refuses every non-finite float, including an overflowing decimal Python reads as infinity.
    #[test]
    fn a_non_finite_number_has_no_canonical_form() {
        for text in [r#"{"a": NaN}"#, r#"{"a": [1, Infinity]}"#, r#"{"a": -Infinity}"#, "[1e400]", "[-1e400]"] {
            let refusal = canonical_json_text(text).expect_err("a canonical key refuses non-finite numbers");
            assert_eq!(refusal.class_name, "ValueError", "{text}");
            assert!(refusal.message.contains("non-finite"), "{}", refusal.message);
        }
        assert_eq!(canonical_json_text(r#"["NaN"]"#).expect("a string is not a number"), r#"["NaN"]"#);
    }

    /// Plain `json.dumps` writes Python's bare non-finite tokens where a canonical key refuses them.
    #[test]
    fn a_legacy_value_keeps_python_non_finite_tokens() {
        let text = "[NaN, Infinity, -Infinity, 1e400, -1e400]";
        assert_eq!(
            legacy_json_text(text).expect("Python's parser accepts the tokens"),
            "[NaN, Infinity, -Infinity, Infinity, -Infinity]"
        );
    }

    /// Text that is not exactly one JSON value is a `ValueError`, in either rendering.
    #[test]
    fn text_that_is_not_exactly_one_json_value_is_refused() {
        for text in
            ["{", r#"{"a": 1} x"#, "", "01", "1.", r#"{"a": "\q"}"#, "{\"a\": \"\u{0}\"}", "[-NaN]", "[+Infinity]"]
        {
            let refusal = canonical_json_text(text).expect_err("the text is not one JSON value");
            assert_eq!(refusal.class_name, "ValueError", "{text:?}");
            assert!(refusal.message.contains("not one value"), "{}", refusal.message);
        }
        let refusal = legacy_json_text("{} 1").expect_err("trailing data is not one value");
        assert_eq!(refusal.class_name, "ValueError");
    }
}
