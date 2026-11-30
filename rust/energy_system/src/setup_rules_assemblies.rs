//! `hisim/setup_rules/assemblies.py`: the three selection rules of the wiring rules' execution order.
//!
//! `SelectionRule` reads the built document and refuses the refusals the observer's selection recorded. A
//! constructed system has no imports, so no selection runs and these rules find nothing; they still take part in
//! the registry's execution order and in the skips a refused selection would cause.

use crate::setup_rules_rule::{RuleDescriptor, RuleStage};

/// `SelectionRule`: the shared base of `ObserverSelection`, `ActuationSelection` and `WeightFree`.
pub struct SelectionRule;

impl SelectionRule {
    /// `SelectionRule.REQUIRES`: every selection rule requires the components to have been constructed.
    pub const REQUIRES: &'static [&'static str] = &["EF-33"];
}

/// `ObserverSelection`: `EF-7S`, an observer that selected no feed or a selector that named no output.
pub const OBSERVER_SELECTION: RuleDescriptor =
    RuleDescriptor::new("EF-7S", "observer-selection", RuleStage::Build, true, SelectionRule::REQUIRES);

/// `ActuationSelection`: `EF-7U`, a controllable output ranked by no controller or several.
pub const ACTUATION_SELECTION: RuleDescriptor =
    RuleDescriptor::new("EF-7U", "actuation-selection", RuleStage::Build, true, &["EF-33", "EF-7S", "EF-7V"]);

/// `WeightFree`: `EF-7V`, a derived weight that reaches another kind's base weight.
pub const WEIGHT_FREE: RuleDescriptor =
    RuleDescriptor::new("EF-7V", "weight-free", RuleStage::Build, true, SelectionRule::REQUIRES);

/// `WiringRule.SELECTION_RULES`' three assembly rules, in code order.
pub const SELECTION_RULES: &[RuleDescriptor] = &[OBSERVER_SELECTION, ACTUATION_SELECTION, WEIGHT_FREE];
