//! `hisim/energy_system/emitter.py`: the one written style of an energy-system file, in plain Rust.
//!
//! `EnergySystemEmitter.to_document` puts the keys in the order the format declares, drops the empty optional blocks
//! and leaves nothing sorted. `render` writes that document with two-space mappings, block sequences indented under
//! their key, no folding of a long scalar and PyYAML's scalar spellings. The record's annotated writer uses the same
//! document and renderer; only the end-of-line comments differ.

use std::collections::BTreeMap;

use hisim_component::numbers::py_float_repr;
use hisim_component::Refusal;
use serde_json::{Number, Value as JsonValue};

use crate::document::{self, ScalarVocabulary, YamlValue};

/// `EnergySystemEmitter.LINE_WIDTH`: the one million columns at which the canonical style never folds a scalar.
const LINE_WIDTH: usize = 1_000_000;
/// `CanonicalRepresenter.NULL_TEXT`: the spelling of a null in an annotated record.
const NULL_TEXT: &str = "null";
/// `EnergySystemEmitter.LINE_BREAK`: a value spanning lines cannot be written plain.
const LINE_BREAK: char = '\n';
/// `EnergySystemEmitter.must_quote`'s two resolver tags this crate's reader does not construct.
const OTHER_TAGS: [&str; 2] = ["<<", "="];
/// PyYAML's leading indicators which a block plain scalar may not start with.
const LEADING_INDICATORS: &str = "#,[]{}&*!|>'\"%@`";
/// PyYAML's indicators whose leading form depends on the following character.
const CONDITIONAL_INDICATORS: &str = "?:-";

/// One scalar of a canonical document, with the YAML kind it is written as.
#[derive(Debug, Clone, PartialEq)]
pub enum Scalar {
    /// `None`, written `null`.
    Null,
    /// A boolean, written `true` or `false`.
    Bool(bool),
    /// A signed integer, written in decimal.
    Integer(i128),
    /// A float, written as Python's `repr` with PyYAML's exponent spelling.
    Float(f64),
    /// A string, written plain or quoted.
    Text(String),
}

/// One node of a canonical document: a scalar, an ordered mapping or an ordered sequence.
#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    /// One scalar value.
    Scalar(Scalar),
    /// A mapping whose keys keep the order the format declares.
    Mapping(Vec<(String, Node)>),
    /// A sequence whose items keep their written order.
    Sequence(Vec<Node>),
}

/// `CommentedMap` / `CommentedSeq`: one value and the end-of-line comment on its line, if any.
#[derive(Debug, Clone, PartialEq)]
pub struct Node {
    /// The value itself.
    pub value: Value,
    /// The comment written one space after the value or after the key's colon.
    pub comment: Option<String>,
}

impl Node {
    /// A node with no comment.
    #[must_use]
    pub fn new(value: Value) -> Self {
        Self { value, comment: None }
    }

    /// A scalar node.
    #[must_use]
    pub fn scalar(value: Scalar) -> Self {
        Self::new(Value::Scalar(value))
    }

    /// A string node.
    #[must_use]
    pub fn text(value: impl Into<String>) -> Self {
        Self::scalar(Scalar::Text(value.into()))
    }

    /// An ordered mapping node.
    #[must_use]
    pub fn mapping(entries: Vec<(String, Node)>) -> Self {
        Self::new(Value::Mapping(entries))
    }

    /// An ordered sequence node.
    #[must_use]
    pub fn sequence(items: Vec<Node>) -> Self {
        Self::new(Value::Sequence(items))
    }

    /// `AnnotatedEmitter.yaml_add_eol_comment`: attach one comment to this node's line.
    pub fn add_eol_comment(&mut self, comment: impl Into<String>) {
        self.comment = Some(comment.into());
    }

    /// `CommentedMap.__getitem__`, for the writer that attaches a comment to a named field.
    pub fn get_mut(&mut self, key: &str) -> Option<&mut Self> {
        match &mut self.value {
            Value::Mapping(entries) => entries.iter_mut().find(|(name, _)| name == key).map(|(_, node)| node),
            _ => None,
        }
    }

    /// The mapping's entries, for the writer that walks a record's components and groups.
    #[must_use]
    pub fn as_mapping(&self) -> Option<&[(String, Node)]> {
        match &self.value {
            Value::Mapping(entries) => Some(entries),
            _ => None,
        }
    }

    /// One value of a mapping by key, for the record's concrete check.
    #[must_use]
    pub fn get(&self, key: &str) -> Option<&Self> {
        self.as_mapping()?.iter().find(|(name, _)| name == key).map(|(_, node)| node)
    }

    /// `EnergySystemEmitter.to_document` over a JSON value of a realized configuration.
    ///
    /// # Errors
    /// A `ValueError` refusal for a number that is neither an integer nor a float.
    pub fn from_json(value: &JsonValue) -> Result<Self, Refusal> {
        Self::from_json_ordered(value, &BTreeMap::new())
    }

    /// `ConfigBlockWriter.plain`: a JSON object whose keys keep the order the manifest or the authored file wrote.
    ///
    /// `serde_json::Value::Object` sorts its keys, so [`object_orders`] carries the declaration order of nested
    /// mappings from the two ordered YAML texts the writer already holds. Scalars and sequences need no side table.
    ///
    /// # Errors
    /// A `ValueError` refusal for a number that is neither an integer nor a float.
    pub fn from_json_ordered(value: &JsonValue, orders: &BTreeMap<String, Vec<String>>) -> Result<Self, Refusal> {
        Ok(match value {
            JsonValue::Null => Self::scalar(Scalar::Null),
            JsonValue::Bool(flag) => Self::scalar(Scalar::Bool(*flag)),
            JsonValue::Number(number) => {
                if let Some(integer) = number.as_i64().map(i128::from).or_else(|| number.as_u64().map(i128::from)) {
                    Self::scalar(Scalar::Integer(integer))
                } else if let Some(real) = number.as_f64() {
                    Self::scalar(Scalar::Float(real))
                } else {
                    return Err(Refusal::value_error(format!("the number {number} cannot be written as YAML.")));
                }
            }
            JsonValue::String(text) => Self::text(text.clone()),
            JsonValue::Array(items) => {
                let written =
                    items.iter().map(|item| Self::from_json_ordered(item, orders)).collect::<Result<Vec<_>, _>>()?;
                Self::sequence(written)
            }
            JsonValue::Object(entries) => {
                let order =
                    orders.get(&json_fingerprint(value)).cloned().unwrap_or_else(|| entries.keys().cloned().collect());
                let mut written = Vec::with_capacity(entries.len());
                for key in &order {
                    if let Some(item) = entries.get(key) {
                        written.push((key.clone(), Self::from_json_ordered(item, orders)?));
                    }
                }
                for (key, item) in entries {
                    if !order.contains(key) {
                        written.push((key.clone(), Self::from_json_ordered(item, orders)?));
                    }
                }
                Self::mapping(written)
            }
        })
    }

    /// `EnergySystemEmitter.to_document` over one value of an authored YAML document.
    #[must_use]
    pub fn from_yaml(value: &YamlValue) -> Self {
        match value {
            YamlValue::Null => Self::scalar(Scalar::Null),
            YamlValue::Bool(flag) => Self::scalar(Scalar::Bool(*flag)),
            YamlValue::Integer(integer) => Self::scalar(Scalar::Integer(i128::from(*integer))),
            YamlValue::Real(real) => Self::scalar(Scalar::Float(*real)),
            YamlValue::String(text) | YamlValue::Timestamp(text) => Self::text(text.clone()),
            YamlValue::Sequence(items) => Self::sequence(items.iter().map(Self::from_yaml).collect()),
            YamlValue::Mapping(entries) => {
                Self::mapping(entries.iter().map(|(key, item)| (key.clone(), Self::from_yaml(item))).collect())
            }
        }
    }
}

/// `EnergySystemFile` in the shape the emitter reads after a record has been realized.
#[derive(Debug, Clone)]
pub struct EnergySystemDocument {
    /// The file's schema version.
    pub schema_version: i64,
    /// The file's name.
    pub name: String,
    /// The setup kind's value, not its Python member name.
    pub setup_kind: String,
    /// The optional description.
    pub description: Option<String>,
    /// The ungrouped components, in file order.
    pub components: Vec<(String, Node)>,
    /// The imports of a version-4 file, in written order.
    pub imports: Vec<(String, Node)>,
    /// The surviving groups, in written order.
    pub groups: Vec<(String, Node)>,
    /// The surviving variants, in written order.
    pub variants: Vec<(String, Node)>,
    /// A realized record's reproduction block, in the order `RunMetadata.collect` writes it.
    pub metadata: Vec<(String, JsonValue)>,
}

/// `CanonicalDumper` and `EnergySystemEmitter`: the canonical shape and the one renderer of it.
pub struct EnergySystemEmitter;

impl EnergySystemEmitter {
    /// `EnergySystemEmitter.LINE_WIDTH`, exposed for a reader that checks the writer never folds a scalar.
    pub const LINE_WIDTH: usize = LINE_WIDTH;

    /// `EnergySystemEmitter.to_document`: the document with its keys in the canonical order.
    ///
    /// # Errors
    /// A `ValueError` refusal for a metadata value that cannot be written as YAML.
    pub fn to_document(model: &EnergySystemDocument) -> Result<Node, Refusal> {
        let mut entries: Vec<(String, Node)> = vec![
            (String::from("schema_version"), Node::scalar(Scalar::Integer(i128::from(model.schema_version)))),
            (String::from("name"), Node::text(model.name.clone())),
            (String::from("setup_kind"), Node::text(model.setup_kind.clone())),
        ];
        if let Some(description) = &model.description {
            entries.push((String::from("description"), Node::text(description.clone())));
        }
        entries.push((String::from("components"), Self::components(&model.components)));
        insert_block(&mut entries, "imports", &model.imports);
        if !model.groups.is_empty() {
            entries.push((String::from("groups"), Self::groups(&model.groups)));
        }
        if !model.variants.is_empty() {
            entries.push((String::from("variants"), Self::variants(&model.variants)));
        }
        let metadata = model
            .metadata
            .iter()
            .map(|(key, value)| Ok((key.clone(), Node::from_json(value)?)))
            .collect::<Result<Vec<_>, Refusal>>()?;
        entries.push((String::from("metadata"), Node::mapping(metadata)));
        Ok(Node::mapping(entries))
    }

    /// `EnergySystemEmitter.entry`: one component's keys in the canonical order.
    #[must_use]
    pub fn entry(body: &[(String, Node)]) -> Node {
        Node::mapping(canonicalize(body, ENTRY_KEYS))
    }

    /// A block of components whose own entries are canonicalized.
    fn components(entries: &[(String, Node)]) -> Node {
        let written =
            entries.iter().map(|(name, node)| (name.clone(), Self::entry(node.as_mapping().unwrap_or(&[])))).collect();
        Node::mapping(written)
    }

    /// `EnergySystemEmitter._group`: a group's flag first, then its components.
    fn groups(groups: &[(String, Node)]) -> Node {
        let written = groups
            .iter()
            .map(|(name, node)| {
                let body = canonicalize(node.as_mapping().unwrap_or(&[]), &["enabled", "components"]);
                let body = body
                    .into_iter()
                    .map(|(key, value)| {
                        if key == "components" {
                            (key, Self::components(value.as_mapping().unwrap_or(&[])))
                        } else {
                            (key, value)
                        }
                    })
                    .collect();
                (name.clone(), Node::mapping(body))
            })
            .collect();
        Node::mapping(written)
    }

    /// `EnergySystemEmitter._variant`: the selected option first, then every option's components.
    fn variants(variants: &[(String, Node)]) -> Node {
        let written = variants
            .iter()
            .map(|(name, node)| {
                let body = canonicalize(node.as_mapping().unwrap_or(&[]), &["selected", "options"]);
                let body = body
                    .into_iter()
                    .map(|(key, value)| {
                        if key != "options" {
                            return (key, value);
                        }
                        let options = value
                            .as_mapping()
                            .unwrap_or(&[])
                            .iter()
                            .map(|(option, body)| {
                                let body = canonicalize(body.as_mapping().unwrap_or(&[]), &["components"]);
                                let body = body
                                    .into_iter()
                                    .map(|(key, components)| {
                                        if key == "components" {
                                            (key, Self::components(components.as_mapping().unwrap_or(&[])))
                                        } else {
                                            (key, components)
                                        }
                                    })
                                    .collect();
                                (option.clone(), Node::mapping(body))
                            })
                            .collect();
                        (key, Node::mapping(options))
                    })
                    .collect();
                (name.clone(), Node::mapping(body))
            })
            .collect();
        Node::mapping(written)
    }

    /// `EnergySystemEmitter.render`: the text of one canonical document, ending in a newline.
    ///
    /// # Errors
    /// A `ValueError` refusal if a string's implicit resolver or a number cannot be rendered.
    pub fn render(document: &Node) -> Result<String, Refusal> {
        let mut text = String::new();
        match &document.value {
            Value::Mapping(entries) => emit_mapping(entries, 0, None, &mut text)?,
            _ => return Err(Refusal::value_error("the canonical document is not a mapping.")),
        }
        Ok(text)
    }

    /// `EnergySystemEmitter.must_quote`: whether a string needs quotes to survive a round trip.
    ///
    /// The plain scalar's own syntax is included: ruamel's emitter and PyYAML's canonical dumper both refuse a plain
    /// spelling with a `: `, a leading indicator or a line break, even when the resolver reads it as a string.
    ///
    /// # Errors
    /// A `ValueError` refusal if a compiled-in resolver pattern is malformed.
    pub fn must_quote(text: &str) -> Result<bool, Refusal> {
        if text.is_empty() || text.contains(LINE_BREAK) || OTHER_TAGS.contains(&text) {
            return Ok(true);
        }
        Ok(!document::plain_scalar_is_string(text)? || !allows_block_plain(text))
    }
}

/// `ConfigBlockWriter.plain`'s declaration order of nested mappings, from the manifest and the authored document.
///
/// JSON is a subset of YAML, so the ordered YAML reader gives the manifest's nested object keys without making every
/// crate in the workspace change how its `serde_json::Map` sorts. An object is recognized by a fingerprint of its
/// sorted keys and values; the first written order of an object with that content wins.
///
/// # Errors
/// An `EnergySystemFormatError` refusal if the manifest is not one ordered YAML document.
pub fn object_orders(
    manifest_text: &str,
    authored: &[(String, YamlValue)],
) -> Result<BTreeMap<String, Vec<String>>, Refusal> {
    let manifest = document::parse_text(manifest_text, "config_manifest.json", ScalarVocabulary::Safe)?;
    let mut orders = BTreeMap::new();
    collect_yaml_orders(&manifest, &mut orders);
    collect_yaml_orders(&YamlValue::Mapping(authored.to_vec()), &mut orders);
    Ok(orders)
}

/// Record every nested mapping's written key order by its content fingerprint.
fn collect_yaml_orders(value: &YamlValue, orders: &mut BTreeMap<String, Vec<String>>) {
    match value {
        YamlValue::Mapping(entries) => {
            let keys: Vec<String> = entries.iter().map(|(key, _)| key.clone()).collect();
            orders.entry(yaml_fingerprint(value)).or_insert(keys);
            for (_, item) in entries {
                collect_yaml_orders(item, orders);
            }
        }
        YamlValue::Sequence(items) => {
            for item in items {
                collect_yaml_orders(item, orders);
            }
        }
        _ => {}
    }
}

/// A content fingerprint of a JSON object, independent of `serde_json::Map`'s key order.
fn json_fingerprint(value: &JsonValue) -> String {
    match value {
        JsonValue::Null => String::from("null"),
        JsonValue::Bool(flag) => flag.to_string(),
        JsonValue::Number(number) => number_fingerprint(number),
        JsonValue::String(text) => string_fingerprint(text),
        JsonValue::Array(items) => {
            format!("a[{}]", items.iter().map(json_fingerprint).collect::<Vec<_>>().join(","))
        }
        JsonValue::Object(entries) => {
            let mut sorted: Vec<(&String, &JsonValue)> = entries.iter().collect();
            sorted.sort_by(|left, right| left.0.cmp(right.0));
            let body = sorted
                .iter()
                .map(|(key, item)| format!("{}={}", string_fingerprint(key), json_fingerprint(item)))
                .collect::<Vec<_>>()
                .join(";");
            format!("o{{{body}}}")
        }
    }
}

/// The same content fingerprint of one ordered YAML value, so manifest and JSON objects find the same order.
fn yaml_fingerprint(value: &YamlValue) -> String {
    match value {
        YamlValue::Null => String::from("null"),
        YamlValue::Bool(flag) => flag.to_string(),
        YamlValue::Integer(integer) => integer.to_string(),
        YamlValue::Real(real) => py_float_repr(*real),
        YamlValue::String(text) | YamlValue::Timestamp(text) => string_fingerprint(text),
        YamlValue::Sequence(items) => {
            format!("a[{}]", items.iter().map(yaml_fingerprint).collect::<Vec<_>>().join(","))
        }
        YamlValue::Mapping(entries) => {
            let mut sorted: Vec<(&String, &YamlValue)> = entries.iter().map(|(key, item)| (key, item)).collect();
            sorted.sort_by(|left, right| left.0.cmp(right.0));
            let body = sorted
                .iter()
                .map(|(key, item)| format!("{}={}", string_fingerprint(key), yaml_fingerprint(item)))
                .collect::<Vec<_>>()
                .join(";");
            format!("o{{{body}}}")
        }
    }
}

/// Python's decimal spelling of a JSON number, shared by the two fingerprints.
fn number_fingerprint(number: &Number) -> String {
    if let Some(integer) = number.as_i64() {
        return integer.to_string();
    }
    if let Some(integer) = number.as_u64() {
        return integer.to_string();
    }
    number.as_f64().map_or_else(|| number.to_string(), py_float_repr)
}

/// A string's fingerprint, length-prefixed so separators inside the text cannot make two objects collide.
fn string_fingerprint(text: &str) -> String {
    format!("s{}:{text}", text.len())
}

/// `ComponentEntry.ENTRY_KEYS`, followed by the keys of a version-4 site and its binding verbs.
const ENTRY_KEYS: &[&str] = &[
    "class",
    "preset",
    "constructor",
    "config",
    "inputs",
    "sizing_sources",
    "order",
    "ports",
    "bind",
    "optional-bind",
    "none",
    "observes",
];

/// `EnergySystemEmitter.to_document`'s optional top-level blocks, omitted when empty.
fn insert_block(entries: &mut Vec<(String, Node)>, key: &str, block: &[(String, Node)]) {
    if !block.is_empty() {
        entries.push((String::from(key), Node::mapping(block.to_vec())));
    }
}

/// Put the keys the format declares first, then every unclassified key in the order it was written.
fn canonicalize(body: &[(String, Node)], keys: &[&str]) -> Vec<(String, Node)> {
    let mut written = Vec::with_capacity(body.len());
    for key in keys {
        if let Some((_, node)) = body.iter().find(|(name, _)| name == key) {
            written.push(((*key).to_string(), node.clone()));
        }
    }
    for (key, node) in body {
        if !keys.contains(&key.as_str()) {
            written.push((key.clone(), node.clone()));
        }
    }
    written
}

/// `CanonicalRepresenter.represent_canonical_null`, `bool`, `int`, `float` and `str` in one place.
fn render_scalar(value: &Scalar, indent: usize) -> Result<String, Refusal> {
    Ok(match value {
        Scalar::Null => String::from(NULL_TEXT),
        Scalar::Bool(flag) => String::from(if *flag { "true" } else { "false" }),
        Scalar::Integer(integer) => integer.to_string(),
        Scalar::Float(real) => float_text(*real),
        Scalar::Text(text) => render_text(text, indent)?,
    })
}

/// PyYAML's `represent_float`: Python's `repr` with the dot an exponent needs and its three non-finite spellings.
fn float_text(value: f64) -> String {
    let written = py_float_repr(value);
    match written.as_str() {
        "nan" => String::from(".nan"),
        "inf" => String::from(".inf"),
        "-inf" => String::from("-.inf"),
        _ if written.contains('e') && !written.contains('.') => written.replacen('e', ".0e", 1),
        _ => written,
    }
}

/// `CanonicalRepresenter.represent_canonical_string`: plain, single-quoted or double-quoted.
fn render_text(text: &str, indent: usize) -> Result<String, Refusal> {
    if !EnergySystemEmitter::must_quote(text)? {
        return Ok(text.to_string());
    }
    if needs_double_quotes(text) {
        return serde_json::to_string(text)
            .map_err(|problem| Refusal::value_error(format!("the string {text:?} cannot be quoted: {problem}")));
    }
    let mut quoted = String::from("'");
    for (index, line) in text.split(LINE_BREAK).enumerate() {
        if index > 0 {
            quoted.push_str("\n\n");
            quoted.push_str(&" ".repeat(indent + 2));
        }
        quoted.push_str(&line.replace('\'', "''"));
    }
    quoted.push('\'');
    Ok(quoted)
}

/// A control character other than a line break needs YAML's double-quoted spelling.
fn needs_double_quotes(text: &str) -> bool {
    text.chars().any(|character| character != LINE_BREAK && character.is_control())
}

/// `yaml.emitter.Emitter.analyze_scalar` for the block plain style, with `allow_unicode=True`.
fn allows_block_plain(text: &str) -> bool {
    if text.is_empty() || text.starts_with("---") || text.starts_with("...") {
        return false;
    }
    let characters: Vec<char> = text.chars().collect();
    let first = characters[0];
    if LEADING_INDICATORS.contains(first) {
        return false;
    }
    let followed_by_whitespace = characters.get(1).is_none_or(|next| is_yaml_space(*next));
    if CONDITIONAL_INDICATORS.contains(first) && followed_by_whitespace {
        return false;
    }
    for (index, &character) in characters.iter().enumerate() {
        if character == LINE_BREAK || is_yaml_control(character) {
            return false;
        }
        let preceded_by_whitespace = index == 0 || is_yaml_space(characters[index - 1]);
        let followed_by_space = characters.get(index + 1).is_none_or(is_yaml_space_char);
        if index > 0 && character == '#' && preceded_by_whitespace {
            return false;
        }
        if index > 0 && character == ':' && followed_by_space {
            return false;
        }
        if character == ' ' && (index == 0 || index + 1 == characters.len()) {
            return false;
        }
        let break_before = index > 0 && is_yaml_break(characters[index - 1]);
        let break_after = is_yaml_break(*characters.get(index + 1).unwrap_or(&' '));
        if character == ' ' && (break_before || break_after) {
            return false;
        }
        if is_yaml_break(character) && index > 0 && characters[index - 1] == ' ' {
            return false;
        }
    }
    true
}

/// PyYAML's whitespace set for a plain scalar's neighbor checks.
fn is_yaml_space(character: char) -> bool {
    character == '\0' || character == ' ' || character == '\t' || is_yaml_break(character)
}

/// The same set as a function, for `Option::is_none_or`.
fn is_yaml_space_char(character: &char) -> bool {
    is_yaml_space(*character)
}

/// The line breaks PyYAML's scalar analyzer names.
fn is_yaml_break(character: char) -> bool {
    matches!(character, '\n' | '\r' | '\u{85}' | '\u{2028}' | '\u{2029}')
}

/// A control character that PyYAML's emitter writes only in a double-quoted scalar.
fn is_yaml_control(character: char) -> bool {
    character.is_control() && character != LINE_BREAK
}

/// Write one mapping at `indent`; `first_prefix` puts its first key on a sequence item's dash line.
fn emit_mapping(
    entries: &[(String, Node)],
    indent: usize,
    first_prefix: Option<&str>,
    text: &mut String,
) -> Result<(), Refusal> {
    let spaces = " ".repeat(indent);
    for (index, (key, node)) in entries.iter().enumerate() {
        let prefix = if index == 0 { first_prefix.unwrap_or(&spaces) } else { &spaces };
        text.push_str(prefix);
        text.push_str(&render_text(key, indent)?);
        text.push(':');
        emit_value(node, indent, text)?;
    }
    Ok(())
}

/// Write one sequence at `indent`; `first_prefix` puts its first dash on an enclosing dash line.
fn emit_sequence(items: &[Node], indent: usize, first_prefix: Option<&str>, text: &mut String) -> Result<(), Refusal> {
    let spaces = " ".repeat(indent);
    for (index, item) in items.iter().enumerate() {
        let prefix = if index == 0 { first_prefix.unwrap_or(&spaces) } else { &spaces };
        text.push_str(prefix);
        text.push_str("- ");
        match &item.value {
            Value::Scalar(scalar) => {
                text.push_str(&render_scalar(scalar, indent + 2)?);
                push_comment(item, text);
                text.push('\n');
            }
            Value::Mapping(entries) if entries.is_empty() => {
                text.push_str("{}");
                push_comment(item, text);
                text.push('\n');
            }
            Value::Sequence(nested) if nested.is_empty() => {
                text.push_str("[]");
                push_comment(item, text);
                text.push('\n');
            }
            Value::Mapping(entries) => emit_mapping(entries, indent + 2, Some(""), text)?,
            Value::Sequence(nested) => emit_sequence(nested, indent + 2, Some(""), text)?,
        }
    }
    Ok(())
}

/// `CanonicalDumper.increase_indent`: a block sequence's dashes sit one level under their key.
fn emit_value(node: &Node, indent: usize, text: &mut String) -> Result<(), Refusal> {
    match &node.value {
        Value::Scalar(scalar) => {
            text.push(' ');
            text.push_str(&render_scalar(scalar, indent)?);
            push_comment(node, text);
            text.push('\n');
        }
        Value::Mapping(entries) if entries.is_empty() => {
            text.push_str(" {}");
            push_comment(node, text);
            text.push('\n');
        }
        Value::Sequence(items) if items.is_empty() => {
            text.push_str(" []");
            push_comment(node, text);
            text.push('\n');
        }
        Value::Mapping(entries) => {
            push_comment(node, text);
            text.push('\n');
            emit_mapping(entries, indent + 2, None, text)?;
        }
        Value::Sequence(items) => {
            push_comment(node, text);
            text.push('\n');
            emit_sequence(items, indent + 2, None, text)?;
        }
    }
    Ok(())
}

/// `yaml_add_eol_comment(..., column=0)`: one space and the comment, at the end of the value's line.
fn push_comment(node: &Node, text: &mut String) {
    if let Some(comment) = &node.comment {
        text.push_str(" # ");
        text.push_str(comment);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A string PyYAML's resolver reads as another type, and one whose plain syntax would break, are both quoted.
    #[test]
    fn a_string_that_would_not_round_trip_is_quoted() {
        for text in ["yes", "12", "2021-01-01", "a: b", "a # b", "- x", "<<", ""] {
            assert_eq!(render_text(text, 0).expect("a scalar"), format!("'{text}'"), "{text}");
        }
        assert_eq!(render_text("Aachen/DWD", 0).expect("a plain string"), "Aachen/DWD");
        assert_eq!(render_text("a [b]", 0).expect("a plain string"), "a [b]");
    }

    /// PyYAML writes a float's shortest decimal, and inserts the dot an exponent needs.
    #[test]
    fn a_float_keeps_python_s_digits_and_pyyaml_s_exponent() {
        assert_eq!(float_text(7780.752200000001), "7780.752200000001");
        assert_eq!(float_text(1e20), "1.0e+20");
        assert_eq!(render_scalar(&Scalar::Float(-0.0), 0).expect("a scalar"), "-0.0");
    }

    /// A block sequence's dashes and the keys inside its items are indented one level under their key.
    #[test]
    fn sequences_and_their_mappings_keep_the_canonical_indentation() {
        let document = Node::mapping(vec![(
            String::from("inputs"),
            Node::sequence(vec![
                Node::text("weather"),
                Node::mapping(vec![
                    (String::from("from"), Node::text("battery.Power")),
                    (String::from("tags"), Node::sequence(vec![Node::text("ELECTRICITY")])),
                    (String::from("dispatch"), Node::mapping(vec![])),
                ]),
            ]),
        )]);
        let rendered = EnergySystemEmitter::render(&document).expect("a document");
        assert_eq!(
            rendered,
            "inputs:\n  - weather\n  - from: battery.Power\n    tags:\n      - ELECTRICITY\n    dispatch: {}\n"
        );
    }

    /// A comment attached to a container follows its key's colon, one after a scalar follows the value.
    #[test]
    fn a_comment_follows_the_value_or_the_container_s_key() {
        let mut config = Node::mapping(vec![(String::from("size"), Node::scalar(Scalar::Float(2.0)))]);
        config.add_eol_comment("built from preset: small");
        let document = Node::mapping(vec![(String::from("config"), config)]);
        assert_eq!(
            EnergySystemEmitter::render(&document).expect("a document"),
            "config: # built from preset: small\n  size: 2.0\n"
        );
    }

    /// A nested configuration object keeps the manifest's declaration order rather than a JSON map's sorted order.
    #[test]
    fn a_nested_object_keeps_the_manifest_s_key_order() {
        let orders = object_orders(crate::record::CONFIG_MANIFEST, &[]).expect("the manifest's orders");
        assert!(orders.values().any(|order| order == &vec![String::from("Name"), String::from("Guid")]));
        let object: JsonValue = serde_json::from_str(r#"{"Guid":{"StrVal":"x"},"Name":"unit"}"#).expect("an object");
        let mut orders = BTreeMap::new();
        orders.insert(json_fingerprint(&object), vec![String::from("Name"), String::from("Guid")]);
        let node = Node::from_json_ordered(&object, &orders).expect("an ordered node");
        let rendered =
            EnergySystemEmitter::render(&Node::mapping(vec![(String::from("household"), node)])).expect("text");
        assert!(rendered.find("Name:").expect("Name") < rendered.find("Guid:").expect("Guid"), "{rendered}");
    }

    /// The canonical document puts the format's keys first and leaves the optional blocks out.
    #[test]
    fn a_document_writes_the_declared_key_order_and_drops_empty_blocks() {
        let model = EnergySystemDocument {
            schema_version: 3,
            name: String::from("Example"),
            setup_kind: String::from("demo"),
            description: None,
            components: vec![(String::from("unit"), Node::mapping(vec![(String::from("class"), Node::text("X"))]))],
            imports: vec![],
            groups: vec![],
            variants: vec![],
            metadata: vec![(String::from("hisim_version"), JsonValue::String(String::from("test")))],
        };
        let rendered = EnergySystemEmitter::render(&EnergySystemEmitter::to_document(&model).expect("a document"))
            .expect("the text");
        assert_eq!(rendered, "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  unit:\n    class: X\nmetadata:\n  hisim_version: test\n");
    }
}
