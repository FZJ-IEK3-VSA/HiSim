//! `hisim/energy_system/errors.py`: the catalogue identifiers, a wiring refusal and its message.
//!
//! The planner records a [`WiringRefusal`] for every connection it cannot make and goes on. A rule turns it into a
//! fault whose message is [`CatalogueRefusal::message`]: `EnergySystemCatalogueError.build_message` sorts and dedups
//! the alternatives, puts the `difflib.get_close_matches` hint before the valid values, and ends with the remedy.

use std::collections::BTreeSet;

use hisim_component::Refusal;

use crate::component::python_repr;
use crate::difflib::get_close_matches;

/// `EnergySystemFormatError`: the exception class for what the document alone decides.
pub const ENERGY_SYSTEM_FORMAT_ERROR: &str = "EnergySystemFormatError";
/// `EnergySystemClassBindingError`: the class the binding rules raise for what the classes decide.
pub const ENERGY_SYSTEM_CLASS_BINDING_ERROR: &str = "EnergySystemClassBindingError";
/// `EnergySystemRecordError`: the exception class for a record that is not a reproduction.
pub const ENERGY_SYSTEM_RECORD_ERROR: &str = "EnergySystemRecordError";

/// `EnergySystemErrorId`: one stable `EF-nn` identifier of the energy-system catalogue.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct EnergySystemErrorId(&'static str);

impl EnergySystemErrorId {
    /// `UNSUPPORTED_FORMAT`: a file whose suffix the reader does not accept.
    pub const UNSUPPORTED_FORMAT: Self = Self("EF-00");
    /// `SCHEMA_VERSION`: a document that declares no supported schema version.
    pub const SCHEMA_VERSION: Self = Self("EF-01");
    /// `DUPLICATE_KEY`: one mapping writes the same key twice.
    pub const DUPLICATE_KEY: Self = Self("EF-02");
    /// `TOP_LEVEL_SHAPE`: invalid YAML, a document that is no mapping, or a wrong top-level shape.
    pub const TOP_LEVEL_SHAPE: Self = Self("EF-03");
    /// `UNRESOLVABLE_PATH_VARIABLE`: a `${var}` reference names no registered root.
    pub const UNRESOLVABLE_PATH_VARIABLE: Self = Self("EF-04");
    /// `WILDCARD_OR_RELATIVE_REFERENCE`: a written reference is not `<component>.<member>`.
    pub const WILDCARD_OR_RELATIVE_REFERENCE: Self = Self("EF-06");
    /// `MALFORMED_BLOCK`: a value of the wrong kind, or one a class cannot deserialize.
    pub const MALFORMED_BLOCK: Self = Self("EF-07");
    /// `INVALID_NAME`: a name that breaks the format's identifier rule.
    pub const INVALID_NAME: Self = Self("EF-08");
    /// `METADATA_ON_A_PLAIN_RUN`: an authored file carries a generated record's metadata.
    pub const METADATA_ON_A_PLAIN_RUN: Self = Self("EF-09");
    /// `CLASS_NOT_IMPORTABLE`: a `class` spelling that names no configurable component.
    pub const CLASS_NOT_IMPORTABLE: Self = Self("EF-10");
    /// `NO_CONFIGURATION_SOURCE`: an entry states neither a preset, a constructor nor a `config` block.
    pub const NO_CONFIGURATION_SOURCE: Self = Self("EF-12");
    /// `UNKNOWN_PRESET`: an entry names a preset its configuration class does not declare.
    pub const UNKNOWN_PRESET: Self = Self("EF-13");
    /// `NESTED_GROUP`: a component entry carries a group's keys.
    pub const NESTED_GROUP: Self = Self("EF-50");
    /// `NOT_IN_V1`: a cut construct of the assembly design, refused by name.
    pub const NOT_IN_V1: Self = Self("EF-73");
    /// `UNKNOWN_ENTRY_KEY`: a component entry carries a key the format does not have.
    pub const UNKNOWN_ENTRY_KEY: Self = Self("EF-18");
    /// `UNDECODABLE_VALUE`: a value no enum of the field admits.
    pub const UNDECODABLE_VALUE: Self = Self("EF-1A");
    /// `UNKNOWN_CONFIG_FIELD`: a `config` block names a field the configuration class lacks.
    pub const UNKNOWN_CONFIG_FIELD: Self = Self("EF-17");
    /// `UNCLASSIFIABLE_INPUT_ITEM`: an input item fits none of the three written shapes.
    pub const UNCLASSIFIABLE_INPUT_ITEM: Self = Self("EF-19");
    /// `RECORD_NOT_CONCRETE`: a generated record still names a builder or asks to be sized.
    pub const RECORD_NOT_CONCRETE: Self = Self("EF-60");
    /// `RERUN_NOT_REPRODUCED`: a record left a field to be sized again.
    pub const RERUN_NOT_REPRODUCED: Self = Self("EF-61");
    /// `UNKNOWN_OUTPUT_PORT`: a wire or feed names an output the component does not declare.
    pub const UNKNOWN_OUTPUT_PORT: Self = Self("EF-21");
    /// `UNKNOWN_INPUT_PORT`: a wire names an input the component does not declare.
    pub const UNKNOWN_INPUT_PORT: Self = Self("EF-22");
    /// `NO_DECLARED_DEFAULTS`: a bare item has no declared defaults to expand through.
    pub const NO_DECLARED_DEFAULTS: Self = Self("EF-23");
    /// `DUPLICATE_FEED`: one participant output enters an aggregator twice.
    pub const DUPLICATE_FEED: Self = Self("EF-25");
    /// `DUPLICATE_WIRE`: one input is fed by two wires.
    pub const DUPLICATE_WIRE: Self = Self("EF-26");
    /// `NOT_AN_AGGREGATOR`: feeds were addressed at a component with no channels.
    pub const NOT_AN_AGGREGATOR: Self = Self("EF-27");
    /// `NO_CHANNEL_MATCH`: a feed matches no channel, or two equally specific ones.
    pub const NO_CHANNEL_MATCH: Self = Self("EF-28");
    /// `DISPATCH_RULE_VIOLATED`: a feed breaks its channel's dispatch rule.
    pub const DISPATCH_RULE_VIOLATED: Self = Self("EF-29");
    /// `UNKNOWN_TAG`: a tag name belongs to neither tag enumeration.
    pub const UNKNOWN_TAG: Self = Self("EF-2A");
    /// `AMBIGUOUS_DISPATCH_SIGNAL`: two feeds, or a feed and a published signal, claim one signal.
    pub const AMBIGUOUS_DISPATCH_SIGNAL: Self = Self("EF-2B");
    /// `PORT_TYPE_MISMATCH`: two ends disagree on load type, unit or carrier.
    pub const PORT_TYPE_MISMATCH: Self = Self("EF-30");
    /// `UNCONNECTED_MANDATORY_INPUT`: a mandatory input no wire feeds.
    pub const UNCONNECTED_MANDATORY_INPUT: Self = Self("EF-31");
    /// `PORT_NAME_COLLISION`: a derived port name is already taken.
    pub const PORT_NAME_COLLISION: Self = Self("EF-32");
    /// `COMPONENT_CONSTRUCTION_FAILED`: a component's constructor raised.
    pub const COMPONENT_CONSTRUCTION_FAILED: Self = Self("EF-33");
    /// `UNCONSUMED_SOURCE`: a component nobody reads, only logged.
    pub const UNCONSUMED_SOURCE: Self = Self("EF-34");
    /// `UNMETERED_OUTPUT`: a metered consumer's output the need leaves out, only logged.
    pub const UNMETERED_OUTPUT: Self = Self("EF-35");
    /// `CARRIER_MISMATCH`: a consuming output's energy port carries another carrier.
    pub const CARRIER_MISMATCH: Self = Self("EF-7M");
    /// `METER_FEEDS`: a consuming output its meter declares no feed or several feeds for.
    pub const METER_FEEDS: Self = Self("EF-7N");
    /// `OBSERVER_SELECTION`: an observer's selection found no feed or no matching output.
    pub const OBSERVER_SELECTION: Self = Self("EF-7S");
    /// `DOUBLE_COUNT`: two aggregators observe one flow while one reads the other.
    pub const DOUBLE_COUNT: Self = Self("EF-7T");
    /// `ACTUATION`: a controllable output is ranked by no controller or several.
    pub const ACTUATION: Self = Self("EF-7U");
    /// `WEIGHT_COLLISION`: a derived weight reaches another kind's base weight.
    pub const WEIGHT_COLLISION: Self = Self("EF-7V");

    /// Every identifier the wiring rules and the planner record, in the catalogue's order.
    pub const ALL: &'static [Self] = &[
        Self::UNKNOWN_OUTPUT_PORT,
        Self::UNKNOWN_INPUT_PORT,
        Self::NO_DECLARED_DEFAULTS,
        Self::DUPLICATE_FEED,
        Self::DUPLICATE_WIRE,
        Self::NOT_AN_AGGREGATOR,
        Self::NO_CHANNEL_MATCH,
        Self::DISPATCH_RULE_VIOLATED,
        Self::UNKNOWN_TAG,
        Self::AMBIGUOUS_DISPATCH_SIGNAL,
        Self::PORT_TYPE_MISMATCH,
        Self::UNCONNECTED_MANDATORY_INPUT,
        Self::PORT_NAME_COLLISION,
        Self::COMPONENT_CONSTRUCTION_FAILED,
        Self::UNCONSUMED_SOURCE,
        Self::UNMETERED_OUTPUT,
        Self::CARRIER_MISMATCH,
        Self::METER_FEEDS,
        Self::OBSERVER_SELECTION,
        Self::DOUBLE_COUNT,
        Self::ACTUATION,
        Self::WEIGHT_COLLISION,
    ];

    /// The identifier's value, the two-letter family and two characters, as a message writes it.
    pub fn value(&self) -> &'static str {
        self.0
    }

    /// `EnergySystemErrorId(value)`: the member with this value, when the wiring catalogue has it.
    pub fn of(value: &str) -> Option<Self> {
        Self::ALL.iter().copied().find(|identifier| identifier.value() == value)
    }
}

/// `CatalogueRefusal`: the parts of one catalogue message, recorded instead of raised.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CatalogueRefusal {
    /// The stable identifier that opens the message.
    pub error_id: EnergySystemErrorId,
    /// The dotted key path of the offending element.
    pub location: String,
    /// One sentence naming what is wrong.
    pub problem: String,
    /// The closed set of acceptable values, when one exists.
    pub alternatives: Vec<String>,
    /// The noun `Valid <label>` is written with, `values` by default.
    pub alternatives_label: String,
    /// The written value a `Did you mean` hint is computed from.
    pub offending_value: Option<String>,
    /// An optional closing sentence telling the author what to do.
    pub remedy: Option<String>,
}

/// `WiringRefusal`: one connection the wiring could not make, recorded where it was found.
pub type WiringRefusal = CatalogueRefusal;

impl CatalogueRefusal {
    /// `CatalogueRefusal(error_id, location, problem)`: a refusal without alternatives or a remedy.
    pub fn new(error_id: EnergySystemErrorId, location: impl Into<String>, problem: impl Into<String>) -> Self {
        Self {
            error_id,
            location: location.into(),
            problem: problem.into(),
            alternatives: Vec::new(),
            alternatives_label: String::from("values"),
            offending_value: None,
            remedy: None,
        }
    }

    /// Attach the closed set of acceptable values, its label, and the written value to compare with them.
    pub fn with_alternatives<S, I>(mut self, alternatives: I, label: &str, offending_value: Option<&str>) -> Self
    where
        S: Into<String>,
        I: IntoIterator<Item = S>,
    {
        self.alternatives = alternatives.into_iter().map(Into::into).collect();
        self.alternatives_label = label.to_string();
        self.offending_value = offending_value.map(str::to_string);
        self
    }

    /// Attach the closing instruction Python's `remedy` writes last.
    pub fn with_remedy(mut self, remedy: impl Into<String>) -> Self {
        self.remedy = Some(remedy.into());
        self
    }

    /// `CatalogueRefusal.message`: the complete catalogue message of this refusal.
    pub fn message(&self) -> String {
        EnergySystemCatalogueError::build_message(self)
    }

    /// `CatalogueRefusal.component`: the component a `components.<name>...` location names.
    pub fn component(&self) -> Option<&str> {
        let mut steps = self.location.split('.');
        if steps.next() == Some("components") {
            return steps.next();
        }
        None
    }
}

/// `EnergySystemCatalogueError`: the message discipline shared by every catalogue refusal.
pub struct EnergySystemCatalogueError;

impl EnergySystemCatalogueError {
    /// How many close matches a `Did you mean` hint offers at most.
    pub const MAXIMUM_SUGGESTIONS: usize = 3;

    /// `difflib`'s default cutoff, below which no candidate is offered at all.
    pub const SUGGESTION_CUTOFF: f64 = 0.6;

    /// `EnergySystemCatalogueError.build_message`: assemble the identifier, location, problem, hint, values and remedy.
    pub fn build_message(refusal: &CatalogueRefusal) -> String {
        let mut parts = vec![format!("{} at {}: {}", refusal.error_id.value(), refusal.location, refusal.problem)];
        if !refusal.alternatives.is_empty() {
            let ordered = sorted_unique(&refusal.alternatives);
            let hint = Self::suggest(refusal.offending_value.as_deref(), &ordered);
            if !hint.is_empty() {
                parts.push(format!("Did you mean: {hint}?"));
            }
            parts.push(format!("Valid {}: {}.", refusal.alternatives_label, ordered.join(", ")));
        }
        if let Some(remedy) = &refusal.remedy {
            if !remedy.is_empty() {
                parts.push(remedy.clone());
            }
        }
        parts.join(" ")
    }

    /// `EnergySystemCatalogueError.suggest`: `difflib.get_close_matches` over the sorted, deduplicated alternatives.
    pub fn suggest(offending_value: Option<&str>, candidates: &[String]) -> String {
        let Some(word) = offending_value else { return String::new() };
        if word.is_empty() {
            return String::new();
        }
        get_close_matches(word, candidates, Self::MAXIMUM_SUGGESTIONS, Self::SUGGESTION_CUTOFF).join(", ")
    }
}

/// `sorted(set(alternatives))`: Python's sorted, deduplicated list of the valid values.
fn sorted_unique(alternatives: &[String]) -> Vec<String> {
    let ordered: BTreeSet<String> = alternatives.iter().cloned().collect();
    ordered.into_iter().collect()
}

/// Python's `str` of a list of strings, `['a', 'b']`, each item quoted as Python's `repr` quotes it.
pub fn python_str_list(values: &[String]) -> String {
    let written: Vec<String> = values.iter().map(|value| python_repr(value)).collect();
    format!("[{}]", written.join(", "))
}

/// `EnergySystemCatalogueError`: one hard error of the reading stage, as a Python exception's class and message.
///
/// The message starts with the identifier and names the offending location, so the harness can read both without
/// parsing prose: `EnergySystemClassBindingError: EF-10 at components.boiler.class: ...`.
pub fn refusal(
    class_name: &str,
    error_id: EnergySystemErrorId,
    location: impl Into<String>,
    problem: impl Into<String>,
) -> Refusal {
    let message = CatalogueRefusal::new(error_id, location, problem).message();
    Refusal::new(class_name, message)
}

/// An `EnergySystemFormatError` whose closed set of acceptable values Python lists after the problem.
pub fn format_refusal_with_alternatives(
    error_id: EnergySystemErrorId,
    location: impl Into<String>,
    problem: impl Into<String>,
    alternatives: &[String],
    alternatives_label: &str,
    offending_value: Option<&str>,
) -> Refusal {
    let message = CatalogueRefusal::new(error_id, location, problem)
        .with_alternatives(alternatives.iter().cloned(), alternatives_label, offending_value)
        .message();
    Refusal::new(ENERGY_SYSTEM_FORMAT_ERROR, message)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A `Did you mean` hint with tied candidates takes the last-sorting names, after sorting and deduping.
    #[test]
    fn a_hint_with_equal_scores_keeps_python_s_tie_order() {
        let refusal = CatalogueRefusal::new(
            EnergySystemErrorId::UNKNOWN_TAG,
            "components.meter.inputs",
            "'ABCD' is not a flow tag.",
        )
        .with_alternatives(["ABZD", "ABCE", "ABDE", "ABXD", "ABYD", "ABZD"], "flow tags", Some("ABCD"));
        assert_eq!(
            refusal.message(),
            "EF-2A at components.meter.inputs: 'ABCD' is not a flow tag. Did you mean: ABZD, ABYD, ABXD? Valid flow tags: ABCE, ABDE, ABXD, ABYD, ABZD."
        );
    }

    /// A missing written value gives no hint, but the valid values and the remedy are still written.
    #[test]
    fn a_missing_offending_value_still_lists_alternatives_and_a_remedy() {
        let refusal =
            CatalogueRefusal::new(EnergySystemErrorId::NO_CHANNEL_MATCH, "components.meter.inputs", "no channel.")
                .with_alternatives(["b", "a", "b"], "channels", None)
                .with_remedy("Write a channel's tags.");
        assert_eq!(
            refusal.message(),
            "EF-28 at components.meter.inputs: no channel. Valid channels: a, b. Write a channel's tags."
        );
        assert_eq!(EnergySystemErrorId::of("EF-30"), Some(EnergySystemErrorId::PORT_TYPE_MISMATCH));
    }
}
