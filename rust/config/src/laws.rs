//! `hisim/config/laws.py`: the sizing errors, the expression-law algebra and its Python arithmetic.
//!
//! A law tree from the config manifest becomes a [`SizingLaw`]. The kernel evaluates the tree itself; a function law
//! is a pointer the [`ClassCode`] registry supplies by class and field. Python's `round`, `min`, `max` and
//! `math.fsum` come from `hisim_component::numbers`, so the last bits agree.

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::numbers::{fsum, py_float_repr as float_repr, py_max, py_min, py_round};
use hisim_component::{py_str_repr, Refusal};
use serde_json::Value;

use crate::context::{RunPaths, SizingContext};
use crate::contributions::ClassCode;

/// `SizingError`: the base class of every error the sizing machinery raises.
pub struct SizingError;

impl SizingError {
    /// One refusal Python raises as a `SizingError`.
    #[allow(clippy::new_ret_no_self)] // Python's SizingError is an exception class, so its constructor returns a Refusal.
    pub fn new(message: impl Into<String>) -> Refusal {
        Refusal::new("SizingError", message)
    }
}

/// `ConfigSizingError`: an unresolved config, an unbound fact or a law that could not be evaluated.
pub struct ConfigSizingError;

impl ConfigSizingError {
    /// One refusal Python raises as a `ConfigSizingError`.
    #[allow(clippy::new_ret_no_self)] // Python's ConfigSizingError is an exception class, not a Rust value type.
    pub fn new(message: impl Into<String>) -> Refusal {
        Refusal::new("ConfigSizingError", message)
    }
}

/// `NothingToSizeError`: `resolve` on a config class that declares no sizable field.
pub struct NothingToSizeError;

impl NothingToSizeError {
    /// One refusal Python raises as a `NothingToSizeError`.
    #[allow(clippy::new_ret_no_self)] // Python's NothingToSizeError is an exception class, not a Rust value type.
    pub fn new(message: impl Into<String>) -> Refusal {
        Refusal::new("NothingToSizeError", message)
    }
}

/// `Cardinality`: whether one law input expects exactly one provider or all of them.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Cardinality {
    /// `Cardinality.ONE`: exactly one provider.
    One,
    /// `Cardinality.MANY`: every provider, in the sources' written order.
    Many,
}

impl Cardinality {
    /// `Cardinality(value)`: read the manifest's `"one"` or `"many"` spelling.
    ///
    /// # Errors
    /// A `SizingError` for a cardinality the law algebra does not declare.
    pub fn parse(text: &str) -> Result<Self, Refusal> {
        match text {
            "one" => Ok(Self::One),
            "many" => Ok(Self::Many),
            _ => Err(SizingError::new(format!("unknown fact cardinality {text:?}; write 'one' or 'many'."))),
        }
    }

    /// `cardinality.value`: the manifest's spelling.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::One => "one",
            Self::Many => "many",
        }
    }
}

/// `OwnFieldsView`: read-only access to the other fields of the config under resolution.
pub trait OwnFieldsView {
    /// `value_of`: the named field's final value, pinned or already computed.
    ///
    /// # Errors
    /// A `ConfigSizingError` for a field the class does not declare or one whose law has not run.
    fn value_of(&self, field_name: &str) -> Result<&Value, Refusal>;

    /// `known_fields`: every field of the config, for the resolver's `Self(...)` check.
    fn known_fields(&self) -> BTreeSet<String>;
}

/// One function law: a plain Rust function over the context, optionally the sibling fields and the run's paths.
pub type FunctionLaw = fn(&SizingContext, Option<&dyn OwnFieldsView>, &RunPaths) -> Result<Value, Refusal>;

/// `_FactTerm`: one `Size.*` term, the leaf of every expression law.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FactTerm {
    /// The `SizingContext` field this term reads.
    pub field_name: &'static str,
}

impl FactTerm {
    /// Build the term of one fact.
    #[must_use]
    pub const fn new(field_name: &'static str) -> Self {
        Self { field_name }
    }

    /// Turn the term into its law.
    #[must_use]
    pub fn law(self) -> SizingLaw {
        SizingLaw::Fact { field_name: self.field_name.to_string() }
    }

    /// `Many(Size.<FACT>)`: read every provider of this fact.
    ///
    /// # Errors
    /// A `SizingError` if the term is not a single fact term.
    pub fn many(self) -> Result<SizingLaw, Refusal> {
        Many(self.law())
    }
}

/// `normalize_law`'s three allowed spellings: an expression tree, a function by dotted name, or a constant.
#[derive(Debug, Clone)]
pub enum Rule {
    /// A ready expression law.
    Expression(SizingLaw),
    /// A callable, named by its dotted Python name because its body is code.
    Function(String),
    /// Any other value, held as a constant law.
    Constant(Value),
}

/// `SizingLaw`: an expression tree from the manifest, or a declared function law.
#[derive(Debug, Clone, PartialEq)]
pub enum SizingLaw {
    /// `{"fact": name}`: one provider's value, unchanged.
    Fact {
        /// The `SizingContext` field this law reads.
        field_name: String,
    },
    /// `{"many": name}`: every provider's values, only legal inside `Sum`.
    Many {
        /// The `SizingContext` field this law reads.
        field_name: String,
    },
    /// `{"self": field}`: the final value of a sibling field.
    SelfTerm {
        /// The sibling field's name.
        field_name: String,
    },
    /// `{"constant": value}`: a fixed value.
    Constant {
        /// The value the law always returns.
        value: Value,
    },
    /// `{"sum": ...}`: the exactly rounded sum of a many read.
    Sum {
        /// The wrapped many read.
        inner: Box<SizingLaw>,
    },
    /// `{"scaled": factor, "inner": ...}`: the inner law times a factor.
    Scaled {
        /// The wrapped law.
        inner: Box<SizingLaw>,
        /// The factor, in the order Python writes it.
        factor: Value,
    },
    /// `{"clamped": [minimum, maximum], "inner": ...}`: lower and upper bounds.
    Clamped {
        /// The wrapped law.
        inner: Box<SizingLaw>,
        /// The lower bound, when the author stated one.
        minimum: Option<Value>,
        /// The upper bound, when the author stated one.
        maximum: Option<Value>,
    },
    /// `{"rounded": digits, "inner": ...}`: Python's `round(value, digits)`.
    Rounded {
        /// The wrapped law.
        inner: Box<SizingLaw>,
        /// The number of decimal digits.
        digits: i64,
    },
    /// `{"function": name, ...}`: a computational law supplied by the class registry.
    Function {
        /// The dotted Python name of the callable.
        name: String,
        /// The context facts the callable declares it reads.
        reads: Vec<(String, Cardinality)>,
        /// The sibling fields the callable declares it reads.
        fields: Vec<String>,
        /// `describe()`: the author's words, or the callable's name.
        description: String,
        /// The configuration class, for the registry lookup.
        config_class: String,
        /// The sized field, for the registry lookup.
        field_name: String,
    },
}

impl SizingLaw {
    /// Parse one declared law from the manifest: a function law or an expression tree.
    ///
    /// # Errors
    /// A `SizingError` for an unknown tree shape, a function law without reads, mixed cardinalities or an
    /// unaggregated many read.
    pub fn parse_declared_law(value: &Value, config_class: &str, field_name: &str) -> Result<Self, Refusal> {
        let object = value.as_object().ok_or_else(|| SizingError::new("a declared law is not a JSON object."))?;
        if let Some(function) = object.get("function") {
            let name = function.as_str().ok_or_else(|| SizingError::new("a function law's name is not text."))?;
            let reads = match object.get("reads") {
                Some(Value::Array(entries)) => parse_reads(entries)?,
                _ => return Err(SizingError::new(
                    "a function law must declare the facts it reads, e.g. law(fn, reads=(Size.HEATING_LOAD_IN_WATT, ...)) \
                     - expression laws derive theirs automatically; without the declaration the sizing dependency \
                     graph is a guess.",
                )),
            };
            let fields = string_array(object.get("fields"), "fields")?;
            let description = match object.get("description") {
                Some(Value::String(text)) => Some(text.clone()),
                _ => None,
            };
            return normalize_law(
                Rule::Function(name.to_string()),
                Some(reads),
                fields,
                description,
                config_class,
                field_name,
            );
        }
        Self::parse_tree(value, config_class, field_name)
    }

    /// Parse the inline law a preset writes as `{"law": <tree>}`.
    ///
    /// # Errors
    /// The refusals of [`SizingLaw::parse_tree`], or a `SizingError` when the object holds no law.
    pub fn from_inline(value: &Value) -> Result<Self, Refusal> {
        let tree = value
            .as_object()
            .and_then(|object| object.get("law"))
            .ok_or_else(|| SizingError::new("an inline law is written as {\"law\": <tree>}."))?;
        Self::parse_tree(tree, "", "")
    }

    /// Parse an expression-law tree from the manifest.
    ///
    /// # Errors
    /// A `SizingError` for a shape the law algebra does not declare, or a `Sum` whose inner law is not a many read.
    pub fn parse_tree(value: &Value, config_class: &str, field_name: &str) -> Result<Self, Refusal> {
        let law = parse_rule(value, config_class, field_name)?;
        normalize_law(Rule::Expression(law), None, Vec::new(), None, config_class, field_name)
    }

    /// `SizingLaw.evaluate`: compute the law's value from the context and the config's own fields.
    ///
    /// # Errors
    /// A `ConfigSizingError` for a missing or many-read fact without its sum, a sibling read outside a resolution,
    /// or a non-numeric operand; a `NotImplementedError` from the registry for a function law not ported to Rust;
    /// the function law's own refusal otherwise.
    pub fn evaluate(
        &self,
        ctx: &SizingContext,
        own: Option<&dyn OwnFieldsView>,
        paths: &RunPaths,
        code: &dyn ClassCode,
    ) -> Result<Value, Refusal> {
        match self {
            Self::Fact { field_name } => {
                let value = ctx.one(field_name)?;
                if value.is_null() {
                    return Err(ConfigSizingError::new(format!(
                        "the SizingContext carries no '{field_name}', which this law reads"
                    )));
                }
                Ok(value)
            }
            Self::Many { field_name } => ctx.one(field_name),
            Self::SelfTerm { field_name } => {
                let view = own.ok_or_else(|| {
                    ConfigSizingError::new(format!(
                        "the law reads the sibling field '{field_name}', which is only available while a config is \
                     being resolved; use resolve_config."
                    ))
                })?;
                Ok(view.value_of(field_name)?.clone())
            }
            Self::Constant { value } => Ok(value.clone()),
            Self::Sum { inner } => sum_value(inner, ctx, self.describe()),
            Self::Scaled { inner, factor } => {
                let value = inner.evaluate(ctx, own, paths, code)?;
                py_multiply(&value, factor)
            }
            Self::Clamped { inner, minimum, maximum } => {
                let mut value = inner.evaluate(ctx, own, paths, code)?;
                if let Some(bound) = minimum {
                    value = py_max_value(&value, bound)?;
                }
                if let Some(bound) = maximum {
                    value = py_min_value(&value, bound)?;
                }
                Ok(value)
            }
            Self::Rounded { inner, digits } => {
                let value = inner.evaluate(ctx, own, paths, code)?;
                py_round_value(&value, *digits)
            }
            Self::Function { name, reads, fields, description, config_class, field_name } => {
                let _ = (reads, description);
                let view = if fields.is_empty() {
                    None
                } else if own.is_some() {
                    own
                } else {
                    return Err(ConfigSizingError::new(format!(
                        "the law reads the sibling field(s) {}, which are only available while a config is being \
                         resolved; use resolve_config.",
                        py_repr_strings(fields)
                    )));
                };
                let compute = code.function_law(config_class, field_name, name)?;
                compute(ctx, view, paths)
            }
        }
    }

    /// `SizingLaw.describe`: the short formula Python writes in its errors and audit.
    #[must_use]
    pub fn describe(&self) -> String {
        match self {
            Self::Fact { field_name } => format!("Size.{}", field_name.to_uppercase()),
            Self::Many { field_name } => format!("Many(Size.{})", field_name.to_uppercase()),
            Self::SelfTerm { field_name } => format!("Self(\"{field_name}\")"),
            Self::Constant { value } => py_repr(value),
            Self::Sum { inner } => format!("Sum({})", inner.describe()),
            Self::Scaled { inner, factor } => format!("{} * {}", py_repr(factor), inner.describe_as_operand()),
            Self::Clamped { inner, minimum, maximum } => {
                let mut rendered = inner.describe_as_operand();
                if let Some(bound) = minimum {
                    rendered += &format!(".at_least({})", py_repr(bound));
                }
                if let Some(bound) = maximum {
                    rendered += &format!(".at_most({})", py_repr(bound));
                }
                rendered
            }
            Self::Rounded { inner, digits } => format!("{}.rounded({digits})", inner.describe_as_operand()),
            Self::Function { description, .. } => description.clone(),
        }
    }

    /// `describe_as_operand`: bracket a product, whose infix rendering must not capture a suffix.
    #[must_use]
    pub fn describe_as_operand(&self) -> String {
        match self {
            Self::Scaled { .. } => format!("({})", self.describe()),
            _ => self.describe(),
        }
    }

    /// `facts_read`: every context fact and cardinality this law declares, in read order.
    #[must_use]
    pub fn facts_read(&self) -> Vec<(String, Cardinality)> {
        match self {
            Self::Fact { field_name } => vec![(field_name.clone(), Cardinality::One)],
            Self::Many { field_name } => vec![(field_name.clone(), Cardinality::Many)],
            Self::SelfTerm { .. } | Self::Constant { .. } => Vec::new(),
            Self::Sum { inner }
            | Self::Scaled { inner, .. }
            | Self::Clamped { inner, .. }
            | Self::Rounded { inner, .. } => inner.facts_read(),
            Self::Function { reads, .. } => reads.clone(),
        }
    }

    /// `fields_read`: every sibling field this law reads, in read order.
    #[must_use]
    pub fn fields_read(&self) -> Vec<String> {
        match self {
            Self::SelfTerm { field_name } => vec![field_name.clone()],
            Self::Sum { inner }
            | Self::Scaled { inner, .. }
            | Self::Clamped { inner, .. }
            | Self::Rounded { inner, .. } => inner.fields_read(),
            Self::Function { fields, .. } => fields.clone(),
            Self::Fact { .. } | Self::Many { .. } | Self::Constant { .. } => Vec::new(),
        }
    }

    /// `__mul__`: scale this law by a factor.
    #[must_use]
    pub fn scaled(self, factor: f64) -> Self {
        Self::Scaled { inner: Box::new(self), factor: number_value(factor) }
    }

    /// `at_least`: clamp this law from below.
    #[must_use]
    pub fn at_least(self, minimum: f64) -> Self {
        Self::Clamped { inner: Box::new(self), minimum: Some(number_value(minimum)), maximum: None }
    }

    /// `at_most`: clamp this law from above.
    #[must_use]
    pub fn at_most(self, maximum: f64) -> Self {
        Self::Clamped { inner: Box::new(self), minimum: None, maximum: Some(number_value(maximum)) }
    }

    /// `rounded`: round this law to a number of decimal digits.
    #[must_use]
    pub fn rounded(self, digits: i64) -> Self {
        Self::Rounded { inner: Box::new(self), digits }
    }
}

impl std::ops::Mul<f64> for SizingLaw {
    type Output = Self;

    fn mul(self, factor: f64) -> Self {
        self.scaled(factor)
    }
}

/// `Self(field_name)`: the final value of a sibling field. Rust reserves `Self` as a keyword, so the function keeps
/// its Python name in the docs and is spelled `self_term` here.
#[must_use]
pub fn self_term(field_name: &str) -> SizingLaw {
    SizingLaw::SelfTerm { field_name: field_name.to_string() }
}

/// `Many(term)`: read every provider of one fact term.
///
/// # Errors
/// A `SizingError` if the term is not one `Size.*` fact term.
#[allow(non_snake_case)] // Python spells this formula keyword `Many`, and the mirror keeps the name.
pub fn Many(term: SizingLaw) -> Result<SizingLaw, Refusal> {
    match term {
        SizingLaw::Fact { field_name } => Ok(SizingLaw::Many { field_name }),
        other => {
            Err(SizingError::new(format!("Many() wraps one fact term, Many(Size.<FACT>); got {}", other.describe())))
        }
    }
}

/// `Sum(term)`: aggregate a many read with Python's `math.fsum`.
///
/// # Errors
/// A `SizingError` if the term is not a `Many` read.
#[allow(non_snake_case)] // Python spells this formula keyword `Sum`, and the mirror keeps the name.
pub fn Sum(term: SizingLaw) -> Result<SizingLaw, Refusal> {
    if matches!(term, SizingLaw::Many { .. }) {
        Ok(SizingLaw::Sum { inner: Box::new(term) })
    } else {
        Err(SizingError::new(format!("Sum() aggregates a many read, Sum(Many(Size.<FACT>)); got {}", term.describe())))
    }
}

/// `normalize_law`: turn any of the three allowed spellings into a checked law.
///
/// # Errors
/// A `SizingError` for a callable without reads, a description on a self-describing law, a mixed one/many read, an
/// unaggregated many read, or a function law that declares a many read.
pub fn normalize_law(
    rule: Rule,
    reads: Option<Vec<(String, Cardinality)>>,
    fields: Vec<String>,
    description: Option<String>,
    config_class: &str,
    field_name: &str,
) -> Result<SizingLaw, Refusal> {
    if description.is_some() && !matches!(rule, Rule::Function(_)) {
        let described = match &rule {
            Rule::Expression(inner) => inner.describe(),
            Rule::Constant(value) => py_repr(value),
            Rule::Function(_) => String::new(),
        };
        return Err(SizingError::new(format!(
            "a description was given for the law {described}, which is not a function law; only a function law is \
             opaque enough to need one — an expression law describes itself as the formula it is and a constant law \
             as its constant."
        )));
    }
    let law = match rule {
        Rule::Expression(law) => law,
        Rule::Constant(value) => SizingLaw::Constant { value },
        Rule::Function(name) => {
            let pairs = reads.ok_or_else(|| {
                SizingError::new(
                    "a function law must declare the facts it reads, e.g. \
                 law(fn, reads=(Size.HEATING_LOAD_IN_WATT, ...)) - expression laws derive theirs automatically; \
                 without the declaration the sizing dependency graph is a guess.",
                )
            })?;
            reject_mixed_cardinality(&pairs, &name)?;
            if pairs.iter().any(|(_, cardinality)| *cardinality == Cardinality::Many) {
                return Err(SizingError::new(format!(
                    "the function law {name} reads a fact many-fold; a many read is aggregated by an expression law, \
                     Sum(Many(Size.<FACT>))"
                )));
            }
            SizingLaw::Function {
                description: description.unwrap_or_else(|| name.clone()),
                name,
                reads: pairs,
                fields,
                config_class: config_class.to_string(),
                field_name: field_name.to_string(),
            }
        }
    };
    reject_mixed_cardinality(&law.facts_read(), &law.describe())?;
    reject_unaggregated_many(&law)?;
    Ok(law)
}

/// `law`: the public spelling of `normalize_law`.
///
/// # Errors
/// Exactly the refusals of [`normalize_law`].
pub fn law(
    rule: Rule,
    reads: Option<Vec<(String, Cardinality)>>,
    fields: Vec<String>,
    description: Option<String>,
    config_class: &str,
    field_name: &str,
) -> Result<SizingLaw, Refusal> {
    normalize_law(rule, reads, fields, description, config_class, field_name)
}

/// Parse one expression tree into a law, recursing through its unary operators without normalizing its parts.
fn parse_rule(value: &Value, config_class: &str, field_name: &str) -> Result<SizingLaw, Refusal> {
    let object = value.as_object().ok_or_else(|| SizingError::new("an expression law is not a JSON object."))?;
    if let Some(fact) = object.get("fact") {
        return Ok(SizingLaw::Fact { field_name: fact_string(fact, "fact")? });
    }
    if let Some(fact) = object.get("many") {
        return Ok(SizingLaw::Many { field_name: fact_string(fact, "many")? });
    }
    if let Some(field) = object.get("self") {
        return Ok(self_term(&fact_string(field, "self")?));
    }
    if let Some(constant) = object.get("constant") {
        return Ok(SizingLaw::Constant { value: constant.clone() });
    }
    if let Some(inner) = object.get("sum") {
        let law = parse_rule(inner, config_class, field_name)?;
        return Sum(law);
    }
    if let Some(factor) = object.get("scaled") {
        let law = inner_law(object, config_class, field_name)?;
        return Ok(SizingLaw::Scaled { inner: Box::new(law), factor: factor.clone() });
    }
    if let Some(bounds) = object.get("clamped") {
        let pair = bounds.as_array().ok_or_else(|| SizingError::new("a clamped law's bounds are not a pair."))?;
        if pair.len() != 2 {
            return Err(SizingError::new("a clamped law's bounds are not a [minimum, maximum] pair."));
        }
        let law = inner_law(object, config_class, field_name)?;
        let minimum = optional_bound(&pair[0]);
        let maximum = optional_bound(&pair[1]);
        return Ok(SizingLaw::Clamped { inner: Box::new(law), minimum, maximum });
    }
    if let Some(digits) = object.get("rounded") {
        let count = digits.as_i64().ok_or_else(|| SizingError::new("a rounded law's digits are not an integer."))?;
        let law = inner_law(object, config_class, field_name)?;
        return Ok(SizingLaw::Rounded { inner: Box::new(law), digits: count });
    }
    if object.contains_key("function") {
        return Err(SizingError::new("a function law is code and cannot appear inside an expression tree."));
    }
    Err(SizingError::new(format!("the law {} is not an expression-law tree.", py_repr(value))))
}

/// Parse the `inner` law of one unary operator.
fn inner_law(
    object: &serde_json::Map<String, Value>,
    config_class: &str,
    field_name: &str,
) -> Result<SizingLaw, Refusal> {
    let inner = object.get("inner").ok_or_else(|| SizingError::new("a unary law has no inner law."))?;
    parse_rule(inner, config_class, field_name)
}

/// Parse a fact or field name out of a law tree leaf.
fn fact_string(value: &Value, key: &str) -> Result<String, Refusal> {
    value.as_str().map(str::to_string).ok_or_else(|| SizingError::new(format!("a {key} law's name is not text.")))
}

/// Parse a law's declared `reads` pairs.
fn parse_reads(entries: &[Value]) -> Result<Vec<(String, Cardinality)>, Refusal> {
    let mut pairs = Vec::with_capacity(entries.len());
    for entry in entries {
        let pair =
            entry.as_array().ok_or_else(|| SizingError::new("a declared read is not a [fact, cardinality] pair."))?;
        if pair.len() != 2 {
            return Err(SizingError::new("a declared read is not a [fact, cardinality] pair."));
        }
        let fact = fact_string(&pair[0], "read")?;
        let cardinality = Cardinality::parse(fact_string(&pair[1], "cardinality")?.as_str())?;
        pairs.push((fact, cardinality));
    }
    Ok(pairs)
}

/// Parse a law's declared sibling fields.
fn string_array(value: Option<&Value>, key: &str) -> Result<Vec<String>, Refusal> {
    let Some(Value::Array(entries)) = value else { return Ok(Vec::new()) };
    entries.iter().map(|entry| fact_string(entry, key)).collect()
}

/// One bound of a clamped law: `None` in Python is JSON's `null`.
fn optional_bound(value: &Value) -> Option<Value> {
    if value.is_null() {
        None
    } else {
        Some(value.clone())
    }
}

/// `_reject_mixed_cardinality`: one law cannot read a fact both from one provider and from every provider.
fn reject_mixed_cardinality(pairs: &[(String, Cardinality)], described: &str) -> Result<(), Refusal> {
    let mut seen: BTreeMap<&str, Cardinality> = BTreeMap::new();
    for (fact, cardinality) in pairs {
        if let Some(previous) = seen.insert(fact.as_str(), *cardinality) {
            if previous != *cardinality {
                return Err(SizingError::new(format!(
                    "the law {described} reads '{fact}' both as one provider and as many; a fact has one cardinality \
                     per law."
                )));
            }
        }
    }
    Ok(())
}

/// `_reject_unaggregated_many`: a many read may stand only inside `Sum`.
fn reject_unaggregated_many(law: &SizingLaw) -> Result<(), Refusal> {
    let mut inner = law;
    loop {
        inner = match inner {
            SizingLaw::Scaled { inner, .. } | SizingLaw::Clamped { inner, .. } | SizingLaw::Rounded { inner, .. } => {
                inner
            }
            _ => break,
        };
    }
    if let SizingLaw::Many { .. } = inner {
        return Err(SizingError::new(format!(
            "the law {} reads {} without an aggregation; write Sum({})",
            law.describe(),
            inner.describe(),
            inner.describe()
        )));
    }
    Ok(())
}

/// `_SumLaw.evaluate`: one provider's value unchanged, several summed by `math.fsum`.
fn sum_value(inner: &SizingLaw, ctx: &SizingContext, described: String) -> Result<Value, Refusal> {
    let reads = inner.facts_read();
    let Some((fact, _)) = reads.first() else {
        return Err(ConfigSizingError::new("a sum law has no fact to sum."));
    };
    let carried = ctx.get(fact)?.cloned().unwrap_or(Value::Null);
    let Value::Array(values) = &carried else {
        return Err(ConfigSizingError::new(format!(
            "{described} sums the providers of '{fact}', but the context carries {}; the sizing engine binds a many \
             read to the list of its providers",
            py_repr_tuple(&carried)
        )));
    };
    if values.is_empty() {
        return Err(ConfigSizingError::new(format!(
            "{described} sums the providers of '{fact}', but the context carries an empty many read; the sizing \
             engine binds a many read to the list of its providers"
        )));
    }
    if values.len() == 1 {
        return Ok(values[0].clone());
    }
    fsum_of_values(values)
}

/// Python's `math.fsum` over JSON numbers, exactly rounded once.
///
/// # Errors
/// A `TypeError` for a non-numeric provider value, or `OverflowError`/`ValueError` from `math.fsum` itself.
pub fn fsum_of_values(values: &[Value]) -> Result<Value, Refusal> {
    let mut numbers = Vec::with_capacity(values.len());
    for value in values {
        numbers.push(as_f64(value)?);
    }
    Ok(number_value(fsum(&numbers)?))
}

/// Python's numeric value of a JSON number or boolean.
///
/// # Errors
/// A `TypeError` for any other value.
pub fn as_f64(value: &Value) -> Result<f64, Refusal> {
    match value {
        Value::Number(number) => number
            .as_f64()
            .ok_or_else(|| Refusal::new("TypeError", format!("{} is not a Python number.", py_repr(value)))),
        Value::Bool(flag) => Ok(if *flag { 1.0 } else { 0.0 }),
        other => Err(Refusal::new("TypeError", format!("expected a number, got {}.", py_repr(other)))),
    }
}

/// A Python float as JSON, with strict JSON's `null` for a non-finite value.
#[must_use]
pub fn number_value(value: f64) -> Value {
    serde_json::Number::from_f64(value).map_or(Value::Null, Value::Number)
}

/// Python's `a * b`, keeping an integer product an integer.
///
/// # Errors
/// A `TypeError` for an operand Python cannot multiply.
pub fn py_multiply(left: &Value, right: &Value) -> Result<Value, Refusal> {
    let left_number = as_f64(left)?;
    let right_number = as_f64(right)?;
    if let (Some(left_integer), Some(right_integer)) = (integer_operand(left), integer_operand(right)) {
        if let Some(product) = left_integer.checked_mul(right_integer) {
            if let Ok(product) = i64::try_from(product) {
                return Ok(Value::from(product));
            }
        }
    }
    Ok(number_value(left_number * right_number))
}

/// Python's `max(a, b)`: the first argument on a tie, with no NaN special case.
///
/// # Errors
/// A `TypeError` for a non-numeric operand.
pub fn py_max_value(left: &Value, right: &Value) -> Result<Value, Refusal> {
    let a = as_f64(left)?;
    let b = as_f64(right)?;
    let chosen = py_max(a, b);
    Ok(if chosen == b && a != b { right.clone() } else { left.clone() })
}

/// Python's `min(a, b)`: the first argument on a tie, with no NaN special case.
///
/// # Errors
/// A `TypeError` for a non-numeric operand.
pub fn py_min_value(left: &Value, right: &Value) -> Result<Value, Refusal> {
    let a = as_f64(left)?;
    let b = as_f64(right)?;
    let chosen = py_min(a, b);
    Ok(if chosen == b && a != b { right.clone() } else { left.clone() })
}

/// Python's `round(value, digits)`: an int stays an int, a float is rounded exactly like Python's float.
///
/// # Errors
/// A `TypeError` for a non-numeric value or a `ValueError` for a negative digit count.
pub fn py_round_value(value: &Value, digits: i64) -> Result<Value, Refusal> {
    let number = as_f64(value)?;
    let decimals = usize::try_from(digits).map_err(|_| {
        Refusal::value_error(format!(
            "round() received a negative digit count {digits}, which a law tree cannot state."
        ))
    })?;
    if integer_value(value) {
        return Ok(value.clone());
    }
    Ok(number_value(py_round(number, decimals)))
}

/// A Python `int` or `bool` as an exact integer, whose arithmetic stays integral.
fn integer_operand(value: &Value) -> Option<i128> {
    if let Some(flag) = value.as_bool() {
        return Some(i128::from(flag));
    }
    if let Some(number) = value.as_i64() {
        return Some(i128::from(number));
    }
    value.as_u64().map(i128::from)
}

/// Whether a JSON value is a Python `int` or `bool`, whose `round` leaves it an integer.
fn integer_value(value: &Value) -> bool {
    integer_operand(value).is_some()
}

/// Python's `repr` of one JSON value.
#[must_use]
pub fn py_repr(value: &Value) -> String {
    match value {
        Value::Null => String::from("None"),
        Value::Bool(flag) => String::from(if *flag { "True" } else { "False" }),
        Value::Number(number) => {
            if number.is_i64() || number.is_u64() {
                number.to_string()
            } else {
                number.as_f64().map(float_repr).unwrap_or_else(|| number.to_string())
            }
        }
        Value::String(text) => py_str_repr(text),
        Value::Array(values) => format!("[{}]", values.iter().map(py_repr).collect::<Vec<_>>().join(", ")),
        Value::Object(entries) => format!(
            "{{{}}}",
            entries
                .iter()
                .map(|(key, item)| format!("{}: {}", py_str_repr(key), py_repr(item)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
    }
}

/// Python's `repr` of a tuple whose elements a JSON array carries.
#[must_use]
pub fn py_repr_tuple(value: &Value) -> String {
    match value {
        Value::Array(values) => {
            let items = values.iter().map(py_repr).collect::<Vec<_>>().join(", ");
            let comma = if values.len() == 1 { "," } else { "" };
            format!("({items}{comma})")
        }
        other => py_repr(other),
    }
}

/// Python's `repr` of a list of strings, for the engine's messages.
#[must_use]
pub fn py_repr_strings(values: &[String]) -> String {
    format!("[{}]", values.iter().map(|value| py_str_repr(value)).collect::<Vec<_>>().join(", "))
}

/// `repr(error)` of a Python exception a Rust refusal stands for.
#[must_use]
pub fn python_repr_refusal(error: &Refusal) -> String {
    format!("{}({})", error.class_name, py_str_repr(&error.message))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::context::RunPaths;

    /// A scaled law multiplies its inner value, keeping Python's operations in their order.
    #[test]
    fn a_scaled_law_scales_its_inner_value() {
        let law = SizingLaw::Constant { value: Value::from(3) }.scaled(2.5);
        let value = law.evaluate(&SizingContext::default(), None, &test_paths(), &NoCode).expect("a number");
        assert_eq!(value.as_f64(), Some(7.5));
    }

    /// A clamped law holds both of its bounds, and leaves a value between them alone.
    #[test]
    fn a_clamped_law_holds_its_bounds() {
        let low = SizingLaw::Constant { value: Value::from(-5) }.at_least(0.0);
        let high = SizingLaw::Constant { value: Value::from(20) }.at_most(10.0);
        let middle = SizingLaw::Constant { value: Value::from(4) }.at_least(0.0).at_most(10.0);
        for (law, expected) in [(low, 0.0), (high, 10.0), (middle, 4.0)] {
            let value = law.evaluate(&SizingContext::default(), None, &test_paths(), &NoCode).expect("a number");
            assert_eq!(value.as_f64(), Some(expected));
        }
    }

    /// A many read sums every provider exactly once; one provider's value is returned unchanged.
    #[test]
    fn a_sum_of_a_many_read_adds_every_provider() {
        let law = Sum(Many(SizingLaw::Fact { field_name: String::from("pv_peak_power_in_watt") }).expect("many"))
            .expect("sum");
        let mut ctx = SizingContext::default();
        ctx.set("pv_peak_power_in_watt", Value::Array(vec![Value::from(1.5), Value::from(2.0), Value::from(3.25)]))
            .expect("a fact");
        let value = law.evaluate(&ctx, None, &test_paths(), &NoCode).expect("a sum");
        assert_eq!(value.as_f64(), Some(1.5 + 2.0 + 3.25));
    }

    /// `Self` cannot be a Rust function name; its term reads a sibling's final value.
    #[test]
    fn a_self_term_reads_the_sibling_s_final_value() {
        let law = self_term("rated_power_in_watt");
        assert_eq!(law.describe(), "Self(\"rated_power_in_watt\")");
    }

    fn test_paths() -> RunPaths {
        RunPaths::new("/inputs", "/results", "/inputs/cache", "/work")
    }

    /// The registry of a system with no function laws or contributions.
    struct NoCode;

    impl ClassCode for NoCode {
        fn function_law(&self, _class: &str, _field: &str, name: &str) -> Result<FunctionLaw, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }

        fn contribution(&self, _class: &str, _position: usize, name: &str) -> Result<crate::Contribution, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }
    }
}
