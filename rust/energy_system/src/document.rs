//! `hisim/energy_system/document.py`: `RawDocument` and `StrictYamlLoader` for a realized record.
//!
//! A record is read with PyYAML's YAML 1.1 implicit resolvers, with `StrictYamlLoader`'s one deliberate restriction:
//! only `true` and `false` are booleans in an energy-system file, while `yes`, `no`, `on` and `off` stay strings. The
//! simulation-parameters file uses the unrestricted `yaml.safe_load` table. `yaml-rust2` supplies the YAML scanner and
//! parser events; the scalar resolver below applies PyYAML's resolver order and constructors to *plain* scalars, so a
//! float needs a dot and a signed exponent, a quoted scalar is always a string, and every digit of a decimal reaches
//! the same `f64`. Mapping order and duplicate keys are decided here, before any component is read.

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::Refusal;
use regex::Regex;
use serde_json::{Map, Number, Value};
use yaml_rust2::parser::{Event, EventReceiver, Parser, Tag};
use yaml_rust2::scanner::TScalarStyle;

use crate::component::python_repr;
use crate::energy_system_errors::{refusal, EnergySystemErrorId, ENERGY_SYSTEM_FORMAT_ERROR};

/// `PyYAML`'s integer resolver, with YAML 1.1's binary, octal, hexadecimal and sexagesimal spellings.
const INTEGER_PATTERN: &str = r"^(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)$";
/// `PyYAML`'s float resolver: a dot is required, and an exponent must carry an explicit sign.
const FLOAT_PATTERN: &str = r"^(?:[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$";
/// `PyYAML`'s timestamp resolver, for the plain dates and datetimes a parameter file may carry.
const TIMESTAMP_PATTERN: &str = r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt]|[ \t]+)[0-9]{1,2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]*)?(?:[ \t]*(?:Z|[-+][0-9]{1,2}(?::[0-9]{2})?))?)$";

/// The two implicit-resolver tables a reader needs: the record's strict one and the parameter file's safe one.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ScalarVocabulary {
    /// `StrictYamlLoader`: `true`/`false` are booleans, `yes`/`no`/`on`/`off` are strings.
    Strict,
    /// `yaml.SafeLoader`: PyYAML's whole YAML 1.1 boolean vocabulary.
    Safe,
}

/// A plain value of a YAML document, before it is interpreted as a component or a configuration.
#[derive(Debug, Clone, PartialEq)]
pub enum YamlValue {
    /// `None`, written `null`, `~`, or by leaving a value out.
    Null,
    /// A boolean of the vocabulary the document was read with.
    Bool(bool),
    /// A YAML 1.1 integer, including its octal, binary, hexadecimal and sexagesimal spellings.
    Integer(i64),
    /// A YAML 1.1 float, parsed by Rust's correctly rounded decimal-to-`f64` conversion.
    Real(f64),
    /// A string, whether written plain, quoted, or in a block style.
    String(String),
    /// An unquoted date or datetime, which PyYAML hands on as a `datetime.date` or `datetime.datetime`.
    Timestamp(String),
    /// A YAML sequence, in written order.
    Sequence(Vec<YamlValue>),
    /// A YAML mapping, in written order; keys are the scalars as written.
    Mapping(Mapping),
}

/// A YAML mapping in written order, so a record's components keep their file order.
pub type Mapping = Vec<(String, YamlValue)>;

impl YamlValue {
    /// The mapping's entries, or `None` when the value is of another kind.
    pub fn as_mapping(&self) -> Option<&Mapping> {
        match self {
            Self::Mapping(entries) => Some(entries),
            _ => None,
        }
    }

    /// One value of a mapping by key, or `None` when the key is absent or this is no mapping.
    pub fn get(&self, key: &str) -> Option<&YamlValue> {
        self.as_mapping()?.iter().find(|(name, _)| name == key).map(|(_, value)| value)
    }

    /// Python's `type(value).__name__`, for a wrong-kind message.
    pub fn type_name(&self) -> &'static str {
        match self {
            Self::Null => "NoneType",
            Self::Bool(_) => "bool",
            Self::Integer(_) => "int",
            Self::Real(_) => "float",
            Self::String(_) => "str",
            Self::Timestamp(_) => "datetime",
            Self::Sequence(_) => "list",
            Self::Mapping(_) => "dict",
        }
    }

    /// Python's `repr` of a scalar; containers are abbreviated because only wrong-kind messages print them.
    pub fn python_repr(&self) -> String {
        match self {
            Self::Null => String::from("None"),
            Self::Bool(true) => String::from("True"),
            Self::Bool(false) => String::from("False"),
            Self::Integer(value) => value.to_string(),
            Self::Real(value) => format!("{value:?}"),
            Self::String(value) | Self::Timestamp(value) => python_repr(value),
            Self::Sequence(_) => String::from("[...]"),
            Self::Mapping(_) => String::from("{...}"),
        }
    }

    /// The value in the JSON a whole configuration's hand-over carries, unchanged except for its YAML type.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` refusal if a float is not finite: JSON cannot carry an infinity or a NaN.
    pub fn to_json(&self, location: &str) -> Result<Value, Refusal> {
        match self {
            Self::Null => Ok(Value::Null),
            Self::Bool(value) => Ok(Value::Bool(*value)),
            Self::Integer(value) => Ok(Value::Number(Number::from(*value))),
            Self::Real(value) => Number::from_f64(*value).map(Value::Number).ok_or_else(|| {
                refusal(
                    ENERGY_SYSTEM_FORMAT_ERROR,
                    EnergySystemErrorId::MALFORMED_BLOCK,
                    location,
                    format!("the float {value:?} has no JSON representation."),
                )
            }),
            Self::String(value) | Self::Timestamp(value) => Ok(Value::String(value.clone())),
            Self::Sequence(values) => {
                let mut written = Vec::with_capacity(values.len());
                for (index, value) in values.iter().enumerate() {
                    written.push(value.to_json(&format!("{location}[{index}]"))?);
                }
                Ok(Value::Array(written))
            }
            Self::Mapping(entries) => {
                let mut written = Map::new();
                for (key, value) in entries {
                    written.insert(key.clone(), value.to_json(&format!("{location}.{key}"))?);
                }
                Ok(Value::Object(written))
            }
        }
    }
}

/// `EnergySystemEmitter.must_quote`: whether PyYAML's implicit resolver reads one plain scalar as a string.
///
/// The written form of a record is checked with PyYAML's own resolver before a string is written plain. This is the
/// strict shape of that check on the text alone; the emitter also applies the plain-style rules and the two tags of
/// the resolver this crate does not construct (`merge` and `value`).
///
/// # Errors
/// A `ValueError` refusal if a compiled-in resolver pattern is malformed.
pub fn plain_scalar_is_string(text: &str) -> Result<bool, Refusal> {
    let resolver = ScalarResolver::new()?;
    Ok(matches!(resolver.resolve_plain(text, ScalarVocabulary::Safe)?, YamlValue::String(resolved) if resolved == text))
}

/// `RawDocument.read`: parse one document and refuse one whose top level is not a mapping.
///
/// # Errors
/// An `EnergySystemFormatError: EF-02`, `EF-03` or `EF-07` refusal for a duplicate key, invalid YAML, a document that
/// is not a mapping, or a scalar the implicit resolver cannot construct.
pub fn read(text: &str, origin: &str, vocabulary: ScalarVocabulary) -> Result<Mapping, Refusal> {
    let document = parse_text(text, origin, vocabulary)?;
    match document {
        YamlValue::Mapping(entries) => Ok(entries),
        _ => Err(refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            origin,
            "the document is not a mapping of top-level keys.",
        )),
    }
}

/// `RawDocument.parse_text`: parse one document under the named resolver table, keeping its mapping order.
///
/// # Errors
/// An `EnergySystemFormatError: EF-02` or `EF-03` refusal for a duplicate key, invalid YAML or a malformed anchor.
pub fn parse_text(text: &str, origin: &str, vocabulary: ScalarVocabulary) -> Result<YamlValue, Refusal> {
    let mut sink = EventSink::default();
    Parser::new_from_str(text).load(&mut sink, false).map_err(|problem| {
        refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            origin,
            format!("the document is not valid YAML ({problem})."),
        )
    })?;
    let documents = sink.events.iter().filter(|event| matches!(event, Event::DocumentStart)).count();
    if documents > 1 {
        return Err(refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            origin,
            "the document is not valid YAML (expected a single document).",
        ));
    }
    let resolver = ScalarResolver::new()?;
    let mut reader =
        NodeReader { events: &sink.events, position: 0, anchors: BTreeMap::new(), resolver: &resolver, vocabulary };
    for (index, event) in sink.events.iter().enumerate() {
        match event {
            Event::StreamStart | Event::DocumentStart => continue,
            Event::StreamEnd | Event::DocumentEnd => return Ok(YamlValue::Null),
            _ => {
                reader.position = index;
                return reader.read_node(origin);
            }
        }
    }
    Ok(YamlValue::Null)
}

/// One value of a mapping in written order, by its key as the YAML document wrote it.
pub fn get<'a>(mapping: &'a [(String, YamlValue)], key: &str) -> Option<&'a YamlValue> {
    mapping.iter().find(|(name, _)| name == key).map(|(_, value)| value)
}

/// `RawDocument.mapping`: an absent or null block is an empty mapping; a present wrong-kind block is refused.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` refusal when the value is present but is no mapping.
pub fn mapping<'a>(value: Option<&'a YamlValue>, location: &str) -> Result<&'a [(String, YamlValue)], Refusal> {
    match value {
        None | Some(YamlValue::Null) => Ok(&[]),
        Some(YamlValue::Mapping(entries)) => Ok(entries),
        Some(other) => Err(malformed(location, other, "a mapping")),
    }
}

/// `RawDocument.string`: a non-empty string, or `None` for an absent optional one.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` refusal for a missing required, blank or non-string value.
pub fn string(value: Option<&YamlValue>, location: &str, required: bool) -> Result<Option<String>, Refusal> {
    match value {
        None | Some(YamlValue::Null) if !required => Ok(None),
        None | Some(YamlValue::Null) => Err(malformed_value(location, &YamlValue::Null, "a non-empty string")),
        Some(text) => required_string(text, location).map(Some),
    }
}

/// A present string, refused when blank or of another kind; no absent value can reach this helper.
fn required_string(value: &YamlValue, location: &str) -> Result<String, Refusal> {
    match value {
        YamlValue::String(text) if !text.trim().is_empty() => Ok(text.clone()),
        other => Err(malformed(location, other, "a non-empty string")),
    }
}

/// `RawDocument.string_tuple`: a list of non-empty strings; an absent optional list is empty.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` refusal when a required list is absent or any item is not a string.
pub fn string_tuple(value: Option<&YamlValue>, location: &str, required: bool) -> Result<Vec<String>, Refusal> {
    match value {
        None | Some(YamlValue::Null) if !required => Ok(Vec::new()),
        None | Some(YamlValue::Null) => Err(malformed_value(location, &YamlValue::Null, "a list of names")),
        Some(YamlValue::Sequence(items)) => items.iter().map(|item| required_string(item, location)).collect(),
        Some(other) => Err(malformed(location, other, "a list of names")),
    }
}

/// `RawDocument.integer`: an integer that is not a boolean, as an aggregator feed's weight requires.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` refusal for an absent, boolean or non-integer value.
pub fn integer(value: Option<&YamlValue>, location: &str) -> Result<i64, Refusal> {
    match value {
        Some(YamlValue::Integer(weight)) => Ok(*weight),
        Some(other) => Err(malformed(location, other, "an integer")),
        None => Err(malformed_value(location, &YamlValue::Null, "an integer")),
    }
}

/// `RawDocument.malformed`: the one refusal for a value of the wrong YAML kind.
pub fn malformed(location: &str, value: &YamlValue, expected: &str) -> Refusal {
    malformed_value(location, value, expected)
}

/// The shared shape of `RawDocument.malformed`, with one value to print.
fn malformed_value(location: &str, value: &YamlValue, expected: &str) -> Refusal {
    refusal(
        ENERGY_SYSTEM_FORMAT_ERROR,
        EnergySystemErrorId::MALFORMED_BLOCK,
        location,
        format!("expected {expected}, but found {} {}.", value.type_name(), value.python_repr()),
    )
}

/// A refusal of a construct the run without Python has not converted, with a message that says so.
pub fn not_implemented(location: impl Into<String>, problem: impl Into<String>) -> Refusal {
    Refusal::new("NotImplementedError", format!("not implemented at {}: {}.", location.into(), problem.into()))
}

/// PyYAML's implicit-resolver patterns, compiled once per document rather than once per scalar.
struct ScalarResolver {
    /// The float pattern, tried before the integer pattern for a digit, sign or dot.
    float: Regex,
    /// The integer pattern, including non-decimal and sexagesimal spellings.
    integer: Regex,
    /// The timestamp pattern, tried last for a scalar starting with a digit.
    timestamp: Regex,
}

impl ScalarResolver {
    /// Compile PyYAML's three type patterns for this reading.
    ///
    /// # Errors
    /// A `ValueError` refusal if a compiled-in pattern is malformed; that is a defect of the reader, not a document.
    fn new() -> Result<Self, Refusal> {
        Ok(Self {
            float: compile(FLOAT_PATTERN, "float")?,
            integer: compile(INTEGER_PATTERN, "integer")?,
            timestamp: compile(TIMESTAMP_PATTERN, "timestamp")?,
        })
    }

    /// `SafeConstructor`'s resolution of one plain scalar, in PyYAML's resolver order.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` refusal when a matching number cannot be constructed.
    fn resolve_plain(&self, text: &str, vocabulary: ScalarVocabulary) -> Result<YamlValue, Refusal> {
        if let Some(value) = resolve_bool(text, vocabulary) {
            return Ok(YamlValue::Bool(value));
        }
        if is_null(text) {
            return Ok(YamlValue::Null);
        }
        if self.float.is_match(text) {
            return construct_float(text);
        }
        if self.integer.is_match(text) {
            return construct_integer(text);
        }
        if self.timestamp.is_match(text) {
            return Ok(YamlValue::Timestamp(text.to_string()));
        }
        Ok(YamlValue::String(text.to_string()))
    }

    /// `SafeConstructor` for an explicitly tagged scalar, where the tag outranks the scalar's spelling.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-03` refusal for a tag the safe loader does not construct.
    fn resolve_tagged(&self, text: &str, tag: &Tag, location: &str) -> Result<YamlValue, Refusal> {
        if tag.handle != "tag:yaml.org,2002:" {
            return Err(refusal(
                ENERGY_SYSTEM_FORMAT_ERROR,
                EnergySystemErrorId::TOP_LEVEL_SHAPE,
                location,
                format!("the tag {}{} is not a core YAML tag.", tag.handle, tag.suffix),
            ));
        }
        match tag.suffix.as_str() {
            "str" => Ok(YamlValue::String(text.to_string())),
            "null" => Ok(YamlValue::Null),
            "bool" => resolve_bool(text, ScalarVocabulary::Safe)
                .map(YamlValue::Bool)
                .ok_or_else(|| malformed_value(location, &YamlValue::String(text.to_string()), "a boolean")),
            "int" => construct_integer(text),
            "float" => construct_float(text),
            "timestamp" => Ok(YamlValue::Timestamp(text.to_string())),
            _ => Err(refusal(
                ENERGY_SYSTEM_FORMAT_ERROR,
                EnergySystemErrorId::TOP_LEVEL_SHAPE,
                location,
                format!("the tag {} is not constructed by the safe loader.", tag.suffix),
            )),
        }
    }
}

/// Compile one of PyYAML's fixed resolver patterns.
fn compile(pattern: &str, label: &str) -> Result<Regex, Refusal> {
    Regex::new(pattern).map_err(|problem| Refusal::value_error(format!("the {label} resolver is malformed: {problem}")))
}

/// PyYAML's boolean constructor: the whole YAML 1.1 table for `safe_load`, only `true`/`false` for a record.
fn resolve_bool(text: &str, vocabulary: ScalarVocabulary) -> Option<bool> {
    match text {
        "true" | "True" | "TRUE" => Some(true),
        "false" | "False" | "FALSE" => Some(false),
        "yes" | "Yes" | "YES" | "no" | "No" | "NO" | "on" | "On" | "ON" | "off" | "Off" | "OFF"
            if vocabulary == ScalarVocabulary::Safe =>
        {
            Some(matches!(text, "yes" | "Yes" | "YES" | "on" | "On" | "ON"))
        }
        _ => None,
    }
}

/// PyYAML's null resolver: an empty scalar, `~`, or one of the three spellings of `null`.
fn is_null(text: &str) -> bool {
    matches!(text, "" | "~" | "null" | "Null" | "NULL")
}

/// `SafeConstructor.construct_yaml_int`: underscores removed, then the sign, radix and sexagesimal base applied.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` refusal if the integer does not fit the JSON hand-over's `i64`.
fn construct_integer(text: &str) -> Result<YamlValue, Refusal> {
    let clean = text.replace('_', "");
    let (sign, body) = split_sign(&clean);
    let magnitude = if body == "0" {
        Ok(0)
    } else if let Some(digits) = body.strip_prefix("0b") {
        i64::from_str_radix(digits, 2)
    } else if let Some(digits) = body.strip_prefix("0x") {
        i64::from_str_radix(digits, 16)
    } else if body.starts_with('0') {
        i64::from_str_radix(body, 8)
    } else if body.contains(':') {
        sexagesimal_integer(body)
    } else {
        body.parse::<i64>()
    }
    .map_err(|problem| {
        refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::MALFORMED_BLOCK,
            "document",
            format!("the integer '{text}' cannot be read into a hand-over: {problem}."),
        )
    })?;
    Ok(YamlValue::Integer(sign * magnitude))
}

/// `SafeConstructor.construct_yaml_int` for `1:20:30`, summing least-significant part first in base sixty.
fn sexagesimal_integer(body: &str) -> Result<i64, std::num::ParseIntError> {
    let mut value = 0_i64;
    let mut base = 1_i64;
    for part in body.split(':').rev() {
        let digit = part.parse::<i64>()?;
        value += digit * base;
        base *= 60;
    }
    Ok(value)
}

/// `SafeConstructor.construct_yaml_float`: lowercased, underscores removed, then sign, sexagesimal and `f64` parsing.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` refusal when a matching float cannot be constructed.
fn construct_float(text: &str) -> Result<YamlValue, Refusal> {
    let clean = text.replace('_', "").to_lowercase();
    let (integer_sign, body) = split_sign(&clean);
    let sign = integer_sign as f64;
    let value = match body {
        ".inf" => sign * f64::INFINITY,
        ".nan" => f64::NAN,
        _ if body.contains(':') => sign * sexagesimal_float(body)?,
        _ => {
            sign * normalize_float_body(body).parse::<f64>().map_err(|problem| {
                refusal(
                    ENERGY_SYSTEM_FORMAT_ERROR,
                    EnergySystemErrorId::MALFORMED_BLOCK,
                    "document",
                    format!("the float '{text}' cannot be read: {problem}."),
                )
            })?
        }
    };
    Ok(YamlValue::Real(value))
}

/// `SafeConstructor.construct_yaml_float` for `1:20.5`, summing least-significant part first in base sixty.
fn sexagesimal_float(body: &str) -> Result<f64, Refusal> {
    let mut value = 0.0;
    let mut base = 1.0;
    for part in body.split(':').rev() {
        let digit = normalize_float_body(part).parse::<f64>().map_err(|problem| {
            Refusal::value_error(format!("the sexagesimal float '{body}' cannot be read: {problem}"))
        })?;
        value += digit * base;
        base *= 60.0;
    }
    Ok(value)
}

/// Give a mantissa ending in a dot the zero Rust's `f64` parser asks for; a leading dot gets its zero too.
fn normalize_float_body(body: &str) -> String {
    let (mantissa, exponent) = match body.find(['e', 'E']) {
        Some(index) => (&body[..index], &body[index..]),
        None => (body, ""),
    };
    let filled = if mantissa.ends_with('.') {
        format!("{mantissa}0")
    } else if mantissa.starts_with('.') {
        format!("0{mantissa}")
    } else {
        mantissa.to_string()
    };
    format!("{filled}{exponent}")
}

/// Split a leading `+` or `-` off a number, PyYAML's constructors do before they choose a radix.
fn split_sign(text: &str) -> (i64, &str) {
    match text.as_bytes().first() {
        Some(b'-') => (-1, &text[1..]),
        Some(b'+') => (1, &text[1..]),
        _ => (1, text),
    }
}

/// The low-level parser's event sink; a document is built from the events so scalar styles stay visible.
#[derive(Default)]
struct EventSink {
    /// Every event of the one document, in parser order.
    events: Vec<Event>,
}

impl EventReceiver for EventSink {
    /// Collect one parser event, including its scalar style, anchor id and tag.
    fn on_event(&mut self, event: Event) {
        self.events.push(event);
    }
}

/// One pass over parser events, building values and rejecting duplicate keys with their dotted paths.
struct NodeReader<'a> {
    /// The parser's events.
    events: &'a [Event],
    /// The next event to read.
    position: usize,
    /// Values of anchors already defined, by the parser's anchor id.
    anchors: BTreeMap<usize, YamlValue>,
    /// PyYAML's implicit-resolver patterns.
    resolver: &'a ScalarResolver,
    /// The boolean vocabulary of this document.
    vocabulary: ScalarVocabulary,
}

impl NodeReader<'_> {
    /// Read the value at the next event, at the named dotted location.
    ///
    /// # Errors
    /// An `EnergySystemFormatError` refusal for invalid YAML, an unknown anchor or a scalar that cannot be built.
    fn read_node(&mut self, location: &str) -> Result<YamlValue, Refusal> {
        let Some(event) = self.events.get(self.position).cloned() else {
            return Err(invalid_document(location));
        };
        self.position += 1;
        let (value, anchor) = match event {
            Event::Scalar(text, style, anchor, tag) => {
                let value = self.scalar(&text, style, tag, location)?;
                (value, anchor)
            }
            Event::Alias(anchor) => (self.alias(anchor, location)?, 0),
            Event::SequenceStart(anchor, tag) => (self.read_sequence(anchor, tag, location)?, anchor),
            Event::MappingStart(anchor, tag) => (self.read_mapping(anchor, tag, location)?, anchor),
            _ => return Err(invalid_document(location)),
        };
        if anchor > 0 {
            self.anchors.insert(anchor, value.clone());
        }
        Ok(value)
    }

    /// Resolve one scalar: a quoted or block scalar is a string; a plain scalar goes through PyYAML's resolvers.
    fn scalar(&self, text: &str, style: TScalarStyle, tag: Option<Tag>, location: &str) -> Result<YamlValue, Refusal> {
        if let Some(tag) = tag {
            return self.resolver.resolve_tagged(text, &tag, location);
        }
        if style == TScalarStyle::Plain {
            return self.resolver.resolve_plain(text, self.vocabulary);
        }
        Ok(YamlValue::String(text.to_string()))
    }

    /// Read a sequence until its end event, numbering the locations as the document's errors do.
    fn read_sequence(&mut self, _anchor: usize, tag: Option<Tag>, location: &str) -> Result<YamlValue, Refusal> {
        check_container_tag(tag.as_ref(), "seq", location)?;
        let mut values = Vec::new();
        loop {
            match self.events.get(self.position) {
                Some(Event::SequenceEnd) => {
                    self.position += 1;
                    return Ok(YamlValue::Sequence(values));
                }
                Some(_) => {
                    let item_location = format!("{location}[{}]", values.len());
                    values.push(self.read_node(&item_location)?);
                }
                None => return Err(invalid_document(location)),
            }
        }
    }

    /// Read a mapping until its end event, rejecting a repeated scalar key before its value is constructed.
    fn read_mapping(&mut self, _anchor: usize, tag: Option<Tag>, location: &str) -> Result<YamlValue, Refusal> {
        check_container_tag(tag.as_ref(), "map", location)?;
        let mut entries = Mapping::new();
        let mut seen = BTreeSet::new();
        loop {
            match self.events.get(self.position).cloned() {
                Some(Event::MappingEnd) => {
                    self.position += 1;
                    return Ok(YamlValue::Mapping(entries));
                }
                Some(Event::Scalar(key, _, _, _)) => {
                    self.position += 1;
                    if !seen.insert(key.clone()) {
                        return Err(refusal(
                            ENERGY_SYSTEM_FORMAT_ERROR,
                            EnergySystemErrorId::DUPLICATE_KEY,
                            format!("{location}.{key}"),
                            format!("the key '{key}' is written twice in the same block."),
                        ));
                    }
                    let value = self.read_node(&format!("{location}.{key}"))?;
                    entries.push((key, value));
                }
                None => return Err(invalid_document(location)),
                Some(_) => {
                    return Err(refusal(
                        ENERGY_SYSTEM_FORMAT_ERROR,
                        EnergySystemErrorId::MALFORMED_BLOCK,
                        location,
                        "a mapping key must be a scalar.",
                    ));
                }
            }
        }
    }

    /// `SafeConstructor` for an alias: the anchor's value, copied as PyYAML's constructor copies it.
    fn alias(&self, anchor: usize, location: &str) -> Result<YamlValue, Refusal> {
        self.anchors.get(&anchor).cloned().ok_or_else(|| {
            refusal(
                ENERGY_SYSTEM_FORMAT_ERROR,
                EnergySystemErrorId::TOP_LEVEL_SHAPE,
                location,
                format!("the alias of anchor {anchor} names no value."),
            )
        })
    }
}

/// An explicit container tag must be the safe loader's core `!!seq` or `!!map` tag.
fn check_container_tag(tag: Option<&Tag>, expected: &str, location: &str) -> Result<(), Refusal> {
    match tag {
        None => Ok(()),
        Some(tag) if tag.handle == "tag:yaml.org,2002:" && tag.suffix == expected => Ok(()),
        Some(tag) => Err(refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            location,
            format!("the tag {}{} is not a core YAML tag.", tag.handle, tag.suffix),
        )),
    }
}

/// The refusal for a parser event stream that ended inside a value.
fn invalid_document(location: &str) -> Refusal {
    refusal(
        ENERGY_SYSTEM_FORMAT_ERROR,
        EnergySystemErrorId::TOP_LEVEL_SHAPE,
        location,
        "the document is not valid YAML (the value is incomplete).",
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The record's strict table keeps an enum-like bare word a string but still reads `true` as a boolean.
    #[test]
    fn strict_booleans_leave_the_yaml_1_1_surprises_as_strings() {
        let document = parse_text("yes: yes\nflag: true\n", "record", ScalarVocabulary::Strict).expect("valid YAML");
        assert_eq!(document.get("yes"), Some(&YamlValue::String(String::from("yes"))));
        assert_eq!(document.get("flag"), Some(&YamlValue::Bool(true)));
        let safe = parse_text("yes: yes\n", "parameters", ScalarVocabulary::Safe).expect("valid YAML");
        assert_eq!(safe.get("yes"), Some(&YamlValue::Bool(true)));
    }

    /// A plain scalar is typed by PyYAML's resolver, while quoting always keeps it a string.
    #[test]
    fn a_plain_float_needs_a_dot_but_quotes_keep_the_text() {
        let document = parse_text(
            "text: 1e3\nsigned: 1.0e+3\nquoted: '1.0'\nwhole: 20\nlong: 8558.827420000001\n",
            "record",
            ScalarVocabulary::Strict,
        )
        .expect("valid YAML");
        assert_eq!(document.get("text"), Some(&YamlValue::String(String::from("1e3"))));
        assert_eq!(document.get("signed"), Some(&YamlValue::Real(1000.0)));
        assert_eq!(document.get("quoted"), Some(&YamlValue::String(String::from("1.0"))));
        assert_eq!(document.get("whole"), Some(&YamlValue::Integer(20)));
        assert_eq!(document.get("long"), Some(&YamlValue::Real(8558.827420000001)));
    }

    /// A decimal with more digits than the significand holds reaches the correctly rounded binary value.
    #[test]
    fn every_digit_of_a_float_reaches_its_f64() {
        let text = "8558.827420000001";
        let value = parse_text(&format!("x: {text}"), "record", ScalarVocabulary::Strict).expect("valid YAML");
        let json = value.get("x").and_then(|scalar| scalar.to_json("x").ok()).expect("a JSON number");
        assert_eq!(json.as_f64(), Some(text.parse::<f64>().expect("a decimal float")));
        assert_eq!(json.to_string(), text);
    }

    /// The composed document checks duplicate keys before their values would be overwritten.
    #[test]
    fn a_duplicate_key_is_refused_with_its_location() {
        let refusal = read("a:\n  x: 1\n  x: 2\n", "record", ScalarVocabulary::Strict).expect_err("duplicate");
        assert_eq!(refusal.class_name, ENERGY_SYSTEM_FORMAT_ERROR);
        assert!(refusal.message.starts_with("EF-02 at record.a.x"), "{}", refusal.message);
    }

    /// A flow sequence left open is invalid YAML, and a bare list is no top-level mapping.
    #[test]
    fn invalid_yaml_and_a_non_mapping_document_are_both_ef_03() {
        let invalid = read("components: [\n", "record", ScalarVocabulary::Strict).expect_err("invalid YAML");
        let shape = read("- one\n- two\n", "record", ScalarVocabulary::Strict).expect_err("no mapping");
        for error in [invalid, shape] {
            assert_eq!(error.class_name, ENERGY_SYSTEM_FORMAT_ERROR);
            assert!(error.message.starts_with("EF-03 at record"), "{}", error.message);
        }
    }
}
