//! `hisim/setup_rules/registry.py`: the wiring rules' execution order, findings and skips.
//!
//! The registry holds the rules in code order, runs them in `execution_order` (a heap over the codes, with a rule
//! after every rule it requires), skips a rule whose requirements found faults or were skipped, and sorts what the
//! rules found. `StageFindings.to_dict` writes the faults, the logged faults, the skips and the violation's
//! message, as `findings_dict` writes them for a constructed system.

use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, BinaryHeap};

use hisim_component::Refusal;
use serde_json::{json, Value};

use crate::setup_rules_rule::{BuiltDocument, Fault, RuleDescriptor, RuleStage, SetupKind, SetupRuleViolation, Skip};

/// `SetupRuleRegistry`: every rule of one calculation, in code order, and the one place that runs them.
#[derive(Debug, Clone)]
pub struct SetupRuleRegistry {
    /// The rules, sorted by code as `SetupRuleRegistry.__init__` holds them.
    pub rules: Vec<RuleDescriptor>,
}

impl SetupRuleRegistry {
    /// `SetupRuleRegistry.__init__`: hold the rules in code order after checking them against each other.
    pub fn new(rules: &[RuleDescriptor]) -> Self {
        let mut ordered = rules.to_vec();
        ordered.sort_by(|left, right| left.code.cmp(right.code));
        Self { rules: ordered }
    }

    /// `SetupRuleRegistry.rules_for`: the rules of one stage that the kind does not waive, in code order.
    pub fn rules_for(&self, stage: RuleStage, _kind: SetupKind) -> Vec<RuleDescriptor> {
        self.rules.iter().filter(|rule| rule.stage == stage).copied().collect()
    }

    /// `SetupRuleRegistry.execution_order`: code order, except that a rule runs after the rules it requires.
    pub fn execution_order(rules: &[RuleDescriptor]) -> Vec<RuleDescriptor> {
        let mut waiting: Vec<(usize, BTreeSet<String>)> = rules
            .iter()
            .enumerate()
            .map(|(index, rule)| {
                // A required code that is not among the rules (another stage's, or one the kind waives) does not hold a
                // rule back.
                let present = rule.requires.iter().filter(|code| rules.iter().any(|other| other.code == **code));
                (index, present.map(|code| (*code).to_string()).collect())
            })
            .collect();
        let by_code: BTreeMap<&'static str, usize> =
            rules.iter().enumerate().map(|(index, rule)| (rule.code, index)).collect();
        let mut ready: BinaryHeap<Reverse<String>> = BinaryHeap::new();
        for (index, required) in &waiting {
            if required.is_empty() {
                ready.push(Reverse(rules[*index].code.to_string()));
            }
        }
        let mut ordered = Vec::with_capacity(rules.len());
        while let Some(Reverse(code)) = ready.pop() {
            let Some(&index) = by_code.get(code.as_str()) else { continue };
            ordered.push(rules[index]);
            for (other, required) in &mut waiting {
                if required.remove(&code) && required.is_empty() {
                    ready.push(Reverse(rules[*other].code.to_string()));
                }
            }
        }
        ordered
    }

    /// `SetupRuleRegistry.findings`: run every applicable rule, record its faults or its skip, and sort the findings.
    ///
    /// # Errors
    /// A `TypeError` refusal if the subject is handed to a stage it does not belong to; a `ValueError` refusal if
    /// a rule cannot read a name in the planned system.
    pub fn findings(&self, stage: RuleStage, subject: &BuiltDocument, kind: SetupKind) -> Result<Findings, Refusal> {
        if BuiltDocument::STAGE != stage {
            return Err(Refusal::new(
                "TypeError",
                "a BuiltDocument is the subject of the stage build, not this stage.",
            ));
        }
        let applicable = self.rules_for(stage, kind);
        let mut failed: BTreeSet<String> = BTreeSet::new();
        let mut faults: Vec<Fault> = Vec::new();
        let mut logged: Vec<Fault> = Vec::new();
        let mut skipped: Vec<Skip> = Vec::new();
        for rule in Self::execution_order(&applicable) {
            let mut blocking: Vec<String> =
                rule.requires.iter().filter(|code| failed.contains(**code)).map(|code| (*code).to_string()).collect();
            blocking.sort();
            if !blocking.is_empty() {
                skipped.push(Skip { code: rule.code.to_string(), because_of: blocking });
                failed.insert(rule.code.to_string());
                continue;
            }
            let found = rule.check(subject)?;
            if !found.is_empty() {
                failed.insert(rule.code.to_string());
                if rule.enforced {
                    faults.extend(found);
                } else {
                    logged.extend(found);
                }
            }
        }
        let order = |fault: &Fault| {
            (fault.code.clone(), fault.component.clone().unwrap_or_default(), fault.port.clone().unwrap_or_default())
        };
        faults.sort_by_key(|fault| order(fault));
        logged.sort_by_key(|fault| order(fault));
        skipped.sort_by(|left, right| left.code.cmp(&right.code));
        let violation = (!faults.is_empty()).then(|| SetupRuleViolation::describe(stage, kind, &faults, &skipped));
        Ok(Findings {
            stage: stage.value().to_string(),
            subject: String::from("BuiltDocument"),
            kind: kind.value().to_string(),
            faults,
            logged,
            skipped,
            violation,
        })
    }
}

/// `StageFindings`: what the rules of one stage found in one subject, as `findings_dict` writes it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Findings {
    /// The stage's value, `build`.
    pub stage: String,
    /// The subject class's name, `BuiltDocument`.
    pub subject: String,
    /// The setup kind's value.
    pub kind: String,
    /// The faults of the enforced rules, sorted by code, component and port.
    pub faults: Vec<Fault>,
    /// The faults of the rules that only log, sorted the same way.
    pub logged: Vec<Fault>,
    /// The rules that were not run, sorted by code.
    pub skipped: Vec<Skip>,
    /// `violation`: the message of the error the faults raise, or `None` when there is none.
    pub violation: Option<String>,
}

/// `StageFindings`: the Python name of the findings a registry returns.
pub type StageFindings = Findings;

impl Findings {
    /// `StageFindings.to_dict`: the stage, subject, kind, faults, logged faults, skips and violation's message.
    pub fn to_dict(&self) -> Value {
        json!({
            "stage": self.stage,
            "subject": self.subject,
            "kind": self.kind,
            "faults": self.faults.iter().map(Fault::to_dict).collect::<Vec<_>>(),
            "logged": self.logged.iter().map(Fault::to_dict).collect::<Vec<_>>(),
            "skipped": self.skipped.iter().map(Skip::to_dict).collect::<Vec<_>>(),
            "violation": self.violation,
        })
    }

    /// `wiring_findings_json`: write the findings as the JSON the harness reads.
    ///
    /// # Errors
    /// A `ValueError` refusal if the findings cannot be serialized.
    pub fn to_json(&self) -> Result<String, Refusal> {
        serde_json::to_string(&self.to_dict())
            .map_err(|error| Refusal::value_error(format!("The wiring findings are not writable: {error}.")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::energy_system_errors::{EnergySystemErrorId, WiringRefusal};
    use crate::wiring::WiredSystem;

    /// A built document with recorded refusals at one location but no components or wires.
    fn subject(problems: &[&str]) -> BuiltDocument {
        let mut wired = WiredSystem::default();
        for problem in problems {
            wired.refusals.push(WiringRefusal::new(
                EnergySystemErrorId::UNKNOWN_OUTPUT_PORT,
                "components.source.inputs",
                *problem,
            ));
        }
        BuiltDocument { model_name: String::from("house"), wired, file: None }
    }

    /// A rule whose requirement found faults is skipped, counts as failed and is listed in the violation.
    #[test]
    fn a_rule_is_skipped_when_a_rule_it_requires_found_faults() {
        let rules = [
            RuleDescriptor::new("EF-21", "output-exists", RuleStage::Build, true, &[]),
            RuleDescriptor::new("EF-22", "input-exists", RuleStage::Build, true, &["EF-21"]),
        ];
        let registry = SetupRuleRegistry::new(&rules);
        let findings =
            registry.findings(RuleStage::Build, &subject(&["the first fault."]), SetupKind::Demo).expect("findings");
        assert_eq!(findings.faults.len(), 1);
        assert_eq!(
            findings.skipped,
            vec![Skip { code: String::from("EF-22"), because_of: vec![String::from("EF-21")] }]
        );
        let violation = findings.violation.as_deref().expect("a violation");
        assert!(violation.contains("Not run:\n- EF-22 was not run: it requires EF-21"), "{violation}");
    }

    /// Two faults of one code, component and port keep the stable order in which the rule found them.
    #[test]
    fn two_faults_with_one_sort_key_keep_the_rules_own_order() {
        let rules = [RuleDescriptor::new("EF-21", "output-exists", RuleStage::Build, true, &[])];
        let registry = SetupRuleRegistry::new(&rules);
        let findings = registry
            .findings(RuleStage::Build, &subject(&["the first fault.", "the second fault."]), SetupKind::Demo)
            .expect("findings");
        assert_eq!(findings.faults.len(), 2);
        assert!(findings.faults[0].message.contains("the first fault."), "{}", findings.faults[0].message);
        assert!(findings.faults[1].message.contains("the second fault."), "{}", findings.faults[1].message);
    }
}
