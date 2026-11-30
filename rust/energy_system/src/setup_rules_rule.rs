//! `hisim/setup_rules/rule.py`: one named setup rule, its fault, a skip and the violation's message.
//!
//! A rule's `CODE`, `NAME`, `ENFORCED`, `REQUIRES` and stage are held in a [`RuleDescriptor`]. `SetupRule.fault`
//! ends a message with the pointer to the rule; `Skip` names the rules whose faults held another back; and
//! `SetupRuleViolation.describe` lists every refusing fault, then every skip. Faults are reported without their
//! `file` field, as `findings_dict` deletes it.

use hisim_component::Refusal;
use serde_json::{json, Value};

use crate::wiring::WiredSystem;

/// `RuleStage`: when a setup rule runs, in the order of a calculation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RuleStage {
    /// `LOAD`: before any component class is imported.
    Load,
    /// `BUILD`: on the built, wired system before the first step.
    Build,
    /// `AFTER_RUN`: on the result table in post-processing.
    AfterRun,
}

impl RuleStage {
    /// The word a JSON report and the command line spell.
    pub fn value(&self) -> &'static str {
        match self {
            Self::Load => "load",
            Self::Build => "build",
            Self::AfterRun => "after_run",
        }
    }

    /// `RuleStage.position`: the place of the stage in a calculation, zero for `LOAD`.
    pub fn position(&self) -> usize {
        match self {
            Self::Load => 0,
            Self::Build => 1,
            Self::AfterRun => 2,
        }
    }
}

/// `SetupKind`: the one word a setup declares about itself, from which the rules decide what runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SetupKind {
    /// A demonstration or a test rig.
    Demo,
    /// A building people live in.
    Residential,
    /// A building people work in.
    Commercial,
    /// A system without a building.
    Plant,
}

impl SetupKind {
    /// The lowercase word the file spells and a violation's headline writes.
    pub fn value(&self) -> &'static str {
        match self {
            Self::Demo => "demo",
            Self::Residential => "residential",
            Self::Commercial => "commercial",
            Self::Plant => "plant",
        }
    }

    /// `SetupKind(value)`: read the kind a constructed system declares.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value is none of the four kinds.
    pub fn from_value(value: &str) -> Result<Self, Refusal> {
        match value {
            "demo" => Ok(Self::Demo),
            "residential" => Ok(Self::Residential),
            "commercial" => Ok(Self::Commercial),
            "plant" => Ok(Self::Plant),
            _ => Err(Refusal::value_error(format!("'{value}' is not a valid SetupKind."))),
        }
    }
}

/// `SetupRule`: the class-scoped declarations of one rule, all of the wiring family at the `BUILD` stage.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RuleDescriptor {
    /// `CODE`: the stable `EF-nn` identifier.
    pub code: &'static str,
    /// `NAME`: the rule's readable kebab-case name.
    pub name: &'static str,
    /// `STAGE`: when the rule runs.
    pub stage: RuleStage,
    /// `ENFORCED`: whether its faults refuse the run or are only logged.
    pub enforced: bool,
    /// `REQUIRES`: the codes of rules that must have found no fault before this one runs.
    pub requires: &'static [&'static str],
}

/// `SetupRule`: the Python name of the class-scoped declaration of one rule.
pub type SetupRule = RuleDescriptor;

impl RuleDescriptor {
    /// Declare one rule with its class-scoped fields.
    pub const fn new(
        code: &'static str,
        name: &'static str,
        stage: RuleStage,
        enforced: bool,
        requires: &'static [&'static str],
    ) -> Self {
        Self { code, name, stage, enforced, requires }
    }

    /// `SetupRule.pointer`: the command every fault's message points to.
    pub fn pointer(&self) -> String {
        format!("see: hisim setup-rules show {}", self.code)
    }

    /// `SetupRule.fault`: fill in the rule's code, name and stage, and end the message with its pointer.
    pub fn fault(&self, message: impl Into<String>, location: FaultLocation) -> Fault {
        Fault {
            code: self.code.to_string(),
            name: self.name.to_string(),
            stage: self.stage.value().to_string(),
            message: format!("{}; {}", message.into(), self.pointer()),
            component: location.component,
            port: location.port,
            key_path: location.key_path,
            file: location.file,
        }
    }

    /// `SetupRule.check`: run the rule's `check` method on a built document.
    pub fn check(&self, subject: &BuiltDocument) -> Result<Vec<Fault>, Refusal> {
        crate::setup_rules_wiring::check(self, subject)
    }
}

/// `SetupRule.fault`'s keyword-only location fields, gathered into one named value.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct FaultLocation {
    /// The component's name in the file, when the fault has one.
    pub component: Option<String>,
    /// The input or output name, when the fault has one.
    pub port: Option<String>,
    /// The keys and indices from the file's top level to the value.
    pub key_path: Vec<String>,
    /// The file's path; a constructed system has none.
    pub file: Option<String>,
}

/// `Fault`: one finding of one setup rule, with its message and location.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Fault {
    /// The rule's stable code.
    pub code: String,
    /// The rule's readable name.
    pub name: String,
    /// The stage's value, `build` for every wiring rule.
    pub stage: String,
    /// The message, ending with the pointer to the rule.
    pub message: String,
    /// The component's name in the file, or `None`.
    pub component: Option<String>,
    /// The input or output name, or `None`.
    pub port: Option<String>,
    /// The keys and indices from the file's top level to the value.
    pub key_path: Vec<String>,
    /// The file's path, `None` for a constructed system.
    pub file: Option<String>,
}

impl Fault {
    /// `Fault.to_dict`: the fault as `findings_dict` writes it, without the `file` field.
    pub fn to_dict(&self) -> Value {
        json!({
            "code": self.code,
            "name": self.name,
            "stage": self.stage,
            "message": self.message,
            "component": self.component,
            "port": self.port,
            "key_path": self.key_path,
        })
    }

    /// `Fault.log_line`: one line with the code, name, location and message, as a rule that only logs reports it.
    pub fn log_line(&self) -> String {
        let path = self.key_path.join(".");
        let located: Vec<String> = [
            self.file.as_deref().map(|file| format!("file={file}")),
            (!path.is_empty()).then_some(format!("key_path={path}")),
            self.component.as_deref().map(|component| format!("component={component}")),
            self.port.as_deref().map(|port| format!("port={port}")),
        ]
        .into_iter()
        .flatten()
        .collect();
        let where_ = if located.is_empty() { String::new() } else { format!(" [{}]", located.join(", ")) };
        format!("{} {}{}: {}", self.code, self.name, where_, self.message)
    }
}

/// `Skip`: a rule the registry did not run because a rule it requires found faults or was itself skipped.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Skip {
    /// The skipped rule's code.
    pub code: String,
    /// The codes of the required rules that held it back, in code order.
    pub because_of: Vec<String>,
}

impl Skip {
    /// `Skip.to_dict`: `{"code": ..., "because_of": [...]}` as a JSON report writes it.
    pub fn to_dict(&self) -> Value {
        json!({"code": self.code, "because_of": self.because_of})
    }

    /// `Skip.line`: the sentence a violation and the log write for one skipped rule.
    pub fn line(&self) -> String {
        format!(
            "{} was not run: it requires {}, which found faults or was not run",
            self.code,
            self.because_of.join(", ")
        )
    }
}

/// `BuiltDocument`: the built file, the subject every wiring rule reads.
#[derive(Debug, Clone)]
pub struct BuiltDocument {
    /// `model.name`: the energy system's name, quoted by an open-input message.
    pub model_name: String,
    /// `wired`: the planned wires, grown components, created ports, feeds and recorded refusals.
    pub wired: WiredSystem,
    /// The file's path; a constructed system has none and no source map to append to a refusal.
    pub file: Option<String>,
}

impl BuiltDocument {
    /// `BuiltDocument.STAGE`: the stage whose rule subject this is.
    pub const STAGE: RuleStage = RuleStage::Build;
}

/// `SetupRuleViolation.describe`: the message of the error a stage's faults and skips raise together.
pub struct SetupRuleViolation;

impl SetupRuleViolation {
    /// One headline, one line per fault, then one line per skipped rule, as Python writes them.
    pub fn describe(stage: RuleStage, kind: SetupKind, faults: &[Fault], skipped: &[Skip]) -> String {
        let count = format!("{} fault{}", faults.len(), if faults.len() == 1 { "" } else { "s" });
        let mut lines = vec![format!("The {} rules refuse this {} setup ({}):", stage.value(), kind.value(), count)];
        lines.extend(faults.iter().map(|fault| format!("- {} {}: {}", fault.code, fault.name, fault.message)));
        if !skipped.is_empty() {
            lines.push(String::from("Not run:"));
            lines.extend(skipped.iter().map(|skip| format!("- {}", skip.line())));
        }
        lines.join("\n")
    }
}
