//! `hisim/config/contributions.py`: a config class's declared sizing-fact outputs.
//!
//! A [`FactContribution`] names the facts a class computes and the Rust function that computes them. The class code is
//! supplied by a [`ClassCode`] registry: the kernel itself never names a component.

use std::collections::BTreeSet;

use hisim_component::{Fields, Refusal};
use serde::Deserialize;
use serde_json::Value;

use crate::context::{RunPaths, SizingContext};
use crate::laws::{py_repr_strings, FunctionLaw, SizingError};

/// One contribution's computed facts, in the order the Python function's mapping writes them.
pub type FactValues = Vec<(String, Value)>;

/// One contribution: a resolved configuration and a fact view in, the declared facts out.
pub type Contribution = fn(&Fields, &SizingContext, &RunPaths) -> Result<FactValues, Refusal>;

/// `SIZING_CONTRIBUTIONS`: one entry of the config manifest's `contributions` list.
#[derive(Debug, Clone, Deserialize)]
pub struct DeclaredContribution {
    /// The facts this contribution computes, in declaration order.
    pub facts: Vec<String>,
    /// The facts the computation itself reads; a readiness condition of the engine.
    #[serde(default)]
    pub reads: Vec<String>,
    /// The dotted Python name of the computation, which a registry binds to Rust code.
    pub function: String,
}

/// The registry of a class's sizing code, indexed by its configuration class and the manifest's names.
pub trait ClassCode {
    /// One field's function law, by the field and the dotted Python name the manifest states.
    ///
    /// # Errors
    /// A `NotImplementedError` when this class's law has not been ported.
    fn function_law(&self, config_class: &str, field: &str, function_name: &str) -> Result<FunctionLaw, Refusal>;

    /// One contribution, by its position in the class's `SIZING_CONTRIBUTIONS` tuple and dotted name.
    ///
    /// # Errors
    /// A `NotImplementedError` when this class's contribution has not been ported.
    fn contribution(&self, config_class: &str, position: usize, function_name: &str) -> Result<Contribution, Refusal>;
}

/// `FactContribution`: which facts a resolved config computes, from what, with which function.
#[derive(Debug, Clone)]
pub struct FactContribution {
    /// The static fact names, in declaration order.
    pub facts: Vec<String>,
    /// The facts the computation needs before it runs.
    pub reads: Vec<String>,
    /// The Rust function that computes exactly `facts`.
    pub compute: Contribution,
}

impl FactContribution {
    /// `FactContribution.CLASS_ATTRIBUTE`: the Python class attribute holding the declarations.
    pub const CLASS_ATTRIBUTE: &'static str = "SIZING_CONTRIBUTIONS";

    /// Build one contribution from its manifest declaration and the registry's code.
    ///
    /// # Errors
    /// A `NotImplementedError` from the registry, or a `SizingError` for a fact no `SizingContext` declares.
    pub fn from_declaration(
        declaration: &DeclaredContribution,
        config_class: &str,
        position: usize,
        code: &dyn ClassCode,
    ) -> Result<Self, Refusal> {
        let compute = code.contribution(config_class, position, &declaration.function)?;
        Self::new(declaration.facts.clone(), declaration.reads.clone(), compute)
    }

    /// `FactContribution.__post_init__`: every fact must be a `SizingContext` field.
    ///
    /// # Errors
    /// A `SizingError` naming the unknown facts.
    pub fn new(facts: Vec<String>, reads: Vec<String>, compute: Contribution) -> Result<Self, Refusal> {
        let known: BTreeSet<&str> = SizingContext::FACT_NAMES.iter().copied().collect();
        let unknown: Vec<String> = facts.iter().filter(|fact| !known.contains(fact.as_str())).cloned().collect();
        if !unknown.is_empty() {
            return Err(SizingError::new(format!(
                "FactContribution declares unknown fact(s) {}; every fact must be a SizingContext field (add the \
                 field and its Size term first).",
                py_repr_strings(&unknown)
            )));
        }
        Ok(Self { facts, reads, compute })
    }
}

/// `declared_facts_of`: every fact one class declares, deduplicated and in declaration order.
#[must_use]
pub fn declared_facts_of(declarations: &[DeclaredContribution]) -> Vec<String> {
    let mut ordered = Vec::new();
    for contribution in declarations {
        for fact in &contribution.facts {
            if !ordered.contains(fact) {
                ordered.push(fact.clone());
            }
        }
    }
    ordered
}

/// Python's `set(computed) != set(contribution.facts)`, rendered for the engine's `SizingError`.
#[must_use]
pub fn computed_facts_message(class_name: &str, instance: &str, computed: &[String], declared: &[String]) -> String {
    format!(
        "{class_name} '{instance}' computed the facts {} but declared {}; output names are static per class, so the \
         dependency graph stays checkable up front.",
        py_repr_strings(computed),
        py_repr_strings(declared)
    )
}
