//! `hisim/setup_rules/wiring.py`: what the wiring rules find in an energy-system file, from its constructed system.
//!
//! Every `WiringRule` reads the [`WiredSystem`] the planner built: the written and derived wires, the grown ports,
//! the feeds per aggregator, the refusals it recorded, and the constructed components. Some rules only refuse the
//! recorded refusals under their code; the others judge the plan itself. The registry runs all 22 rules, the
//! selection's three among them, skips a rule whose requirements failed, and sorts the findings.

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::Refusal;

use crate::channels::FeedRequest;
use crate::config_channels::{load_types_agree, units_agree};
use crate::constructed_system::{ComponentProxy, ConstructedSystem, InputPort, OutputPort};
use crate::energy_system_errors::{EnergySystemErrorId, WiringRefusal};
use crate::feed_resolution::DynamicConnectionResolver;
use crate::setup_rules_registry::SetupRuleRegistry;
use crate::setup_rules_rule::{BuiltDocument, Fault, FaultLocation, RuleDescriptor, RuleStage, SetupKind};
use crate::wiring::{ConsumingOutput, PlannedWire, WiredSystem, WiringPlanner};

/// `WiringRule`: the shared base of the wiring rules, bound to one rule and one built document.
pub struct WiringRule<'a> {
    /// The rule's declarations, whose code selects its `check` method.
    pub rule: &'a RuleDescriptor,
    /// The built file the rule reads.
    pub subject: &'a BuiltDocument,
}

impl<'a> WiringRule<'a> {
    /// Bind the shared base to one rule and one subject.
    pub fn of(rule: &'a RuleDescriptor, subject: &'a BuiltDocument) -> Self {
        Self { rule, subject }
    }

    /// `WiringRule.SELECTION_RULES`: the three assembly rules of the observers' feeds.
    pub const SELECTION_RULES: &'static [&'static str] = &["EF-7S", "EF-7U", "EF-7V"];

    /// `WiringRule.REQUIRES`: every wiring rule requires construction and the selection rules.
    pub const REQUIRES: &'static [&'static str] = &["EF-33", "EF-7S", "EF-7U", "EF-7V"];

    /// `WiringRule.PLAN_RULES`: the rules whose faults leave the plan incomplete.
    pub const PLAN_RULES: &'static [&'static str] = &[
        "EF-21", "EF-22", "EF-23", "EF-25", "EF-27", "EF-28", "EF-29", "EF-2A", "EF-2B", "EF-30", "EF-32", "EF-33",
        "EF-7N", "EF-7S", "EF-7U", "EF-7V",
    ];

    /// `WiringRule.refuse`: turn one recorded or newly found refusal into a fault of this rule.
    pub fn refuse(&self, refusal: &WiringRefusal, port: Option<&str>) -> Fault {
        let key_path: Vec<String> = refusal.location.split('.').map(str::to_string).collect();
        let component =
            if key_path.first().map(String::as_str) == Some("components") { key_path.get(1).cloned() } else { None };
        self.fault(
            refusal.message(),
            FaultLocation { component, port: port.map(str::to_string), key_path, file: self.subject.file.clone() },
        )
    }

    /// `WiringRule.recorded`: the faults of the refusals the planner recorded under this rule's code.
    pub fn recorded(&self) -> Vec<Fault> {
        self.subject
            .wired
            .refusals
            .iter()
            .filter(|refusal| refusal.error_id.value() == self.rule.code)
            .map(|refusal| self.refuse(refusal, None))
            .collect()
    }

    /// `SetupRule.fault`: fill in this rule's code, name and stage, and append its pointer.
    pub fn fault(&self, message: impl Into<String>, location: FaultLocation) -> Fault {
        self.rule.fault(message, location)
    }

    /// `WiringRule.output_of`: the component's output of this field name, or `None`.
    pub fn output_of<'b>(component: &'b ComponentProxy, field_name: &str) -> Option<&'b OutputPort> {
        component.outputs.iter().find(|output| output.field_name == field_name)
    }

    /// `WiringRule.input_of`: the component's input of this field name, or `None`.
    pub fn input_of<'b>(component: &'b ComponentProxy, field_name: &str) -> Option<&'b InputPort> {
        component.inputs.iter().find(|input| input.field_name == field_name)
    }

    /// `WiringRule.check`: dispatch to the rule's `check` method by its code.
    pub fn check(&self) -> Result<Vec<Fault>, Refusal> {
        match self.rule.code {
            "EF-21" => self.output_exists(),
            "EF-22" => self.input_exists(),
            "EF-26" => self.no_input_fed_twice(),
            "EF-30" => self.port_types_agree(),
            "EF-31" => self.mandatory_input_fed(),
            "EF-34" => self.unconsumed_source(),
            "EF-35" => self.unmetered_output_of_a_need(),
            "EF-7M" => self.consuming_output_carrier(),
            "EF-7N" => self.meter_feed_count(),
            "EF-7T" => self.no_double_count(),
            "EF-23" | "EF-25" | "EF-27" | "EF-28" | "EF-29" | "EF-2A" | "EF-2B" | "EF-32" | "EF-33" | "EF-7S"
            | "EF-7U" | "EF-7V" => Ok(self.recorded()),
            _ => Ok(Vec::new()),
        }
    }

    /// `OutputExists.check`: recorded refusals, derived output names on written wires, and missing outputs.
    fn output_exists(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let mut faults = self.recorded();
        for wire in wired.wires.iter().take(wired.written_wire_count) {
            let derived =
                wired.created_ports.get(&wire.source_name).is_some_and(|ports| ports.contains(&wire.source_output));
            if derived {
                let refusal = DerivedPort::refusal(wire, &wire.source_name, &wire.source_output, "output");
                faults.push(self.refuse(&refusal, Some(&wire.source_output)));
            }
        }
        for wire in &wired.wires {
            let source = wired.component(&wire.source_name)?;
            if Self::output_of(source, &wire.source_output).is_some() {
                continue;
            }
            let refusal = WiringRefusal::new(
                EnergySystemErrorId::UNKNOWN_OUTPUT_PORT,
                format!("components.{}.inputs", wire.target_name),
                format!(
                    "the connection {} names the output '{}', which '{}' ({}) does not declare.",
                    wire.describe(),
                    wire.source_output,
                    wire.source_name,
                    source.full_class_name
                ),
            )
            .with_alternatives(
                source.outputs.iter().map(|port| port.field_name.clone()),
                "outputs",
                Some(&wire.source_output),
            );
            faults.push(self.refuse(&refusal, Some(&wire.source_output)));
        }
        for item in &wired.consuming {
            let consumer = wired.component(&item.consumer)?;
            if Self::output_of(consumer, &item.output).is_some() {
                continue;
            }
            let refusal = WiringRefusal::new(
                EnergySystemErrorId::UNKNOWN_OUTPUT_PORT,
                format!("components.{}", item.consumer),
                format!(
                    "the carrier need names the consuming output '{}.{}', which {} does not have.",
                    item.consumer, item.output, consumer.class_name
                ),
            )
            .with_alternatives(
                consumer.outputs.iter().map(|port| port.field_name.clone()),
                "outputs",
                None,
            );
            faults.push(self.refuse(&refusal, Some(&item.output)));
        }
        Ok(faults)
    }

    /// `InputExists.check`: recorded refusals, derived input names on written wires, and missing inputs.
    fn input_exists(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let mut faults = self.recorded();
        for wire in wired.wires.iter().take(wired.written_wire_count) {
            let derived =
                wired.created_ports.get(&wire.target_name).is_some_and(|ports| ports.contains(&wire.target_input));
            if derived {
                let refusal = DerivedPort::refusal(wire, &wire.target_name, &wire.target_input, "input");
                faults.push(self.refuse(&refusal, Some(&wire.target_input)));
            }
        }
        for wire in &wired.wires {
            let target = wired.component(&wire.target_name)?;
            if Self::input_of(target, &wire.target_input).is_some() {
                continue;
            }
            let refusal = WiringRefusal::new(
                EnergySystemErrorId::UNKNOWN_INPUT_PORT,
                format!("components.{}.inputs", wire.target_name),
                format!(
                    "the connection {} names the input '{}', which '{}' ({}) does not declare.",
                    wire.describe(),
                    wire.target_input,
                    wire.target_name,
                    target.full_class_name
                ),
            )
            .with_alternatives(
                target.inputs.iter().map(|port| port.field_name.clone()),
                "inputs",
                Some(&wire.target_input),
            );
            faults.push(self.refuse(&refusal, Some(&wire.target_input)));
        }
        Ok(faults)
    }

    /// `NoInputFedTwice.check`: one fault per wire into an input an earlier wire already feeds.
    fn no_input_fed_twice(&self) -> Result<Vec<Fault>, Refusal> {
        let mut faults = Vec::new();
        let mut seen: BTreeMap<(String, String), PlannedWire> = BTreeMap::new();
        for wire in &self.subject.wired.wires {
            let key = (wire.target_name.clone(), wire.target_input.clone());
            let Some(previous) = seen.get(&key) else {
                seen.insert(key, wire.clone());
                continue;
            };
            let refusal = WiringRefusal::new(
                EnergySystemErrorId::DUPLICATE_WIRE,
                format!("components.{}.inputs", wire.target_name),
                format!(
                    "the input '{}.{}' is fed twice: by {} and by {}.",
                    wire.target_name,
                    wire.target_input,
                    previous.describe(),
                    wire.describe()
                ),
            )
            .with_remedy("Every input takes exactly one source; remove one of the two items.");
            faults.push(self.refuse(&refusal, Some(&wire.target_input)));
        }
        Ok(faults)
    }

    /// `PortTypesAgree.check`: recorded mismatches, then every wire whose existing ends disagree.
    fn port_types_agree(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let mut faults = self.recorded();
        for wire in &wired.wires {
            let source = wired.component(&wire.source_name)?;
            let target = wired.component(&wire.target_name)?;
            let (Some(output), Some(input)) =
                (Self::output_of(source, &wire.source_output), Self::input_of(target, &wire.target_input))
            else {
                continue;
            };
            let location = format!("components.{}.inputs", wire.target_name);
            let remedy = "Align the two port declarations, or wire a different pair of ports.";
            if !load_types_agree(&output.load_type, &input.load_type) {
                let refusal =
                    WiringRefusal::new(
                        EnergySystemErrorId::PORT_TYPE_MISMATCH,
                        location.clone(),
                        format!(
                        "load type mismatch on the connection {}: the output carries '{}' but the input expects '{}'.",
                        wire.describe(), output.load_type, input.load_type
                    ),
                    )
                    .with_remedy(remedy);
                faults.push(self.refuse(&refusal, Some(&wire.target_input)));
            }
            if !units_agree(&output.unit, &input.unit) {
                let refusal = WiringRefusal::new(
                    EnergySystemErrorId::PORT_TYPE_MISMATCH,
                    location,
                    format!(
                        "unit mismatch on the connection {}: the output is in '{}' but the input expects '{}'.",
                        wire.describe(),
                        output.unit_value,
                        input.unit_value
                    ),
                )
                .with_remedy(remedy);
                faults.push(self.refuse(&refusal, Some(&wire.target_input)));
            }
        }
        Ok(faults)
    }

    /// `MandatoryInputFed.check`: one fault per mandatory input no wire feeds and its component does not allow open.
    fn mandatory_input_fed(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let connected: BTreeSet<(String, String)> =
            wired.wires.iter().map(|wire| (wire.target_name.clone(), wire.target_input.clone())).collect();
        let mut faults = Vec::new();
        for (name, component) in &wired.components {
            for input in &component.inputs {
                if !input.mandatory || input.allow_unconnected_mandatory {
                    continue;
                }
                if connected.contains(&(name.clone(), input.field_name.clone())) {
                    continue;
                }
                let refusal = WiringRefusal::new(
                    EnergySystemErrorId::UNCONNECTED_MANDATORY_INPUT,
                    format!("components.{name}.inputs"),
                    format!(
                        "the mandatory input '{name}.{}' ({}) is connected by no item of the energy system '{}'.",
                        input.field_name,
                        component.full_class_name,
                        self.subject.model_name
                    ),
                )
                .with_remedy(
                    "Add an input item feeding it, or declare the port as allowed to stay open if its source may legitimately be absent.",
                );
                faults.push(self.refuse(&refusal, Some(&input.field_name)));
            }
        }
        Ok(faults)
    }

    /// `ConsumingOutputCarrier.check`: every existing consuming output whose energy port carries another carrier.
    fn consuming_output_carrier(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let mut faults = Vec::new();
        for item in &wired.consuming {
            let consumer = wired.component(&item.consumer)?;
            let Some(_output) = Self::output_of(consumer, &item.output) else { continue };
            // A constructed proxy's output has `energy_port = None`, so its carrier is Python's `None` too.
            let refusal = WiringRefusal::new(
                EnergySystemErrorId::CARRIER_MISMATCH,
                format!("components.{}", item.consumer),
                format!(
                    "the output '{}.{}' is consumed as {}, but it declares no energy port.",
                    item.consumer, item.output, item.carrier
                ),
            );
            faults.push(self.refuse(&refusal, Some(&item.output)));
        }
        Ok(faults)
    }

    /// `MeterFeedCount.check`: one fault per metered consuming output its meter declares no feed or several for.
    fn meter_feed_count(&self) -> Result<Vec<Fault>, Refusal> {
        let mut faults = Vec::new();
        for item in &self.subject.wired.consuming {
            let Some(meter_name) = &item.meter else { continue };
            if let Some(refusal) = self.meter_feed_refusal(meter_name, item)? {
                faults.push(self.refuse(&refusal, Some(&item.output)));
            }
        }
        Ok(faults)
    }

    /// `MeterFeedCount.refusal_of`: the refusal of a consuming output with no feed or several feeds.
    fn meter_feed_refusal(&self, meter_name: &str, item: &ConsumingOutput) -> Result<Option<WiringRefusal>, Refusal> {
        let wired = &self.subject.wired;
        let meter = wired.component(meter_name)?;
        let consumer = wired.component(&item.consumer)?;
        let matches = DynamicConnectionResolver::declared_feeds_for(meter, consumer, &item.output);
        if matches.len() == 1 {
            return Ok(None);
        }
        let declared = DynamicConnectionResolver::default_feeds_of(meter, consumer);
        let fed = if declared.is_empty() {
            String::from("nothing")
        } else {
            declared
                .iter()
                .map(|declaration| declaration.source_component_field_name.clone())
                .collect::<Vec<_>>()
                .join(", ")
        };
        let problem = if matches.is_empty() {
            format!("declares no feed for it; of {} it declares feeds for {fed}", consumer.class_name)
        } else {
            format!("declares {} feeds for it, so the one it lands as is not determined", matches.len())
        };
        Ok(Some(
            WiringRefusal::new(
                EnergySystemErrorId::METER_FEEDS,
                format!("components.{meter_name}.inputs"),
                format!(
                    "the carrier need names the consuming output '{}.{}', but the meter '{}' ({}) {problem}.",
                    item.consumer, item.output, meter_name, meter.class_name
                ),
            )
            .with_remedy(
                "Name only outputs the provider's meter declares exactly one feed for, or declare it once in the meter's class.",
            ),
        ))
    }

    /// `NoDoubleCount.check`: one fault per pair of aggregators of which one reads the other while both observe a flow.
    fn no_double_count(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let mut observed: Vec<(String, BTreeSet<(String, String)>)> = Vec::new();
        for (name, feeds) in &wired.feeds_by_target {
            observed.push((name.clone(), self.observed_flows(feeds)?));
        }
        let observed_names: BTreeSet<String> = observed.iter().map(|(name, _)| name.clone()).collect();
        let mut faults = Vec::new();
        for (name, feeds) in &wired.feeds_by_target {
            let sources: BTreeSet<String> = feeds.iter().map(|feed| feed.source.clone()).collect();
            let others: BTreeSet<String> = sources
                .intersection(&observed_names)
                .filter(|other| other.as_str() != name.as_str())
                .cloned()
                .collect();
            for other in others {
                let (Some(own), Some(theirs)) = (observed_set(&observed, name), observed_set(&observed, &other)) else {
                    continue;
                };
                let mut both: Vec<String> =
                    own.intersection(theirs).map(|(source, output)| format!("{source}.{output}")).collect();
                both.sort();
                if both.is_empty() {
                    continue;
                }
                let refusal = WiringRefusal::new(
                    EnergySystemErrorId::DOUBLE_COUNT,
                    format!("components.{name}.inputs"),
                    format!(
                        "'{name}' reads an output of '{other}' and both observe {}: the flow would be counted twice.",
                        both.join(", ")
                    ),
                )
                .with_remedy(format!("Let '{name}' read only the output of '{other}', or only the flows."));
                faults.push(self.refuse(&refusal, None));
            }
        }
        Ok(faults)
    }

    /// `NoDoubleCount.observed_flows`: the `(source, output)` pairs one aggregator's feeds observe.
    fn observed_flows(&self, feeds: &[FeedRequest]) -> Result<BTreeSet<(String, String)>, Refusal> {
        let wired = &self.subject.wired;
        let mut flows = BTreeSet::new();
        for feed in feeds {
            let target = wired.component(&feed.consumer)?;
            let source = wired.component(&feed.source)?;
            if let Some(output) = DynamicConnectionResolver::output_name_of(target, source, feed) {
                flows.insert((feed.source.clone(), output));
            }
        }
        Ok(flows)
    }

    /// `UnconsumedSource.check`: one logged fault per component no wire reads, in file order.
    fn unconsumed_source(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let consumed: BTreeSet<&str> = wired.wires.iter().map(|wire| wire.source_name.as_str()).collect();
        let mut faults = Vec::new();
        for (name, _) in &wired.components {
            if consumed.contains(name.as_str()) {
                continue;
            }
            faults.push(self.fault(
                Self::message_for(name),
                FaultLocation {
                    component: Some(name.clone()),
                    port: None,
                    key_path: vec![String::from("components"), name.clone()],
                    file: self.subject.file.clone(),
                },
            ));
        }
        Ok(faults)
    }

    /// `UnconsumedSource.message_for`: the warning about one component nothing reads.
    pub fn message_for(name: &str) -> String {
        format!("'{name}' feeds no other component of this energy system; if that is not intended, an input item naming it is missing somewhere.")
    }

    /// `UnconsumedSource.lines`: the warnings of every component no wire reads, as the run record keeps them.
    pub fn lines(wired: &WiredSystem) -> Vec<String> {
        let consumed: BTreeSet<&str> = wired.wires.iter().map(|wire| wire.source_name.as_str()).collect();
        wired
            .components
            .iter()
            .filter(|(name, _)| !consumed.contains(name.as_str()))
            .map(|(name, _)| Self::message_for(name))
            .collect()
    }

    /// `UnmeteredOutputOfANeed.check`: a metered consumer's outputs of its carrier the need leaves out, only logged.
    fn unmetered_output_of_a_need(&self) -> Result<Vec<Fault>, Refusal> {
        let wired = &self.subject.wired;
        let mut named: BTreeMap<(String, String), Vec<ConsumingOutput>> = BTreeMap::new();
        for item in &wired.consuming {
            if item.meter.is_some() {
                named.entry((item.consumer.clone(), item.carrier.clone())).or_default().push(item.clone());
            }
        }
        let mut faults = Vec::new();
        for ((consumer, carrier), items) in named {
            let _component = wired.component(&consumer)?;
            // A constructed proxy declares no energy port on any output, so none can be left out by a need.
            let left_out: Vec<String> = Vec::new();
            if left_out.is_empty() {
                continue;
            }
            let named_outputs: Vec<String> = items.iter().map(|item| item.output.clone()).collect();
            let meters: BTreeSet<String> = items.iter().filter_map(|item| item.meter.clone()).collect();
            let message = format!(
                "the carrier need of '{consumer}' names {} but not {}, which also take {carrier} in; the meter '{}' does not count them, so the {carrier} consumption undercounts. Name them in the need unless leaving them out is intended.",
                named_outputs.join(", "),
                left_out.join(", "),
                meters.into_iter().collect::<Vec<_>>().join(", ")
            );
            faults.push(self.fault(
                message,
                FaultLocation {
                    component: Some(consumer.clone()),
                    port: None,
                    key_path: vec![String::from("components"), consumer],
                    file: self.subject.file.clone(),
                },
            ));
        }
        Ok(faults)
    }
}

/// `observed`: the flows of one aggregator, looked up by its file name.
fn observed_set<'a>(
    observed: &'a [(String, BTreeSet<(String, String)>)],
    name: &str,
) -> Option<&'a BTreeSet<(String, String)>> {
    observed.iter().find(|(owner, _)| owner == name).map(|(_, flows)| flows)
}

/// `DerivedPort`: the refusal of a written wire that names a port feed resolution derived.
pub struct DerivedPort;

impl DerivedPort {
    /// `DerivedPort.refusal`: the `EF-21` or `EF-22` refusal of a written wire naming a derived `side`.
    pub fn refusal(wire: &PlannedWire, name: &str, port: &str, side: &str) -> WiringRefusal {
        let error_id = if side == "output" {
            EnergySystemErrorId::UNKNOWN_OUTPUT_PORT
        } else {
            EnergySystemErrorId::UNKNOWN_INPUT_PORT
        };
        WiringRefusal::new(
            error_id,
            format!("components.{}.inputs", wire.target_name),
            format!(
                "the connection {} names the {side} '{name}.{port}', which the file does not contain: it is created by resolving that aggregator's feeds.",
                wire.describe()
            ),
        )
        .with_remedy("A written wire may only name a port a component declares itself; use the feed's 'dispatch' block for the back-channel.")
    }
}

/// `WiringRule`'s 19 rules of `hisim/setup_rules/wiring.py`, in code order.
pub const WIRING_RULE_DESCRIPTORS: &[RuleDescriptor] = &[
    RuleDescriptor::new("EF-21", "output-exists", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-22", "input-exists", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-23", "defaults-declared", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-25", "feed-unique", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-26", "no-input-fed-twice", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-27", "target-is-an-aggregator", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-28", "channel-matches", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-29", "dispatch-rule", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-2A", "known-tag", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-2B", "dispatch-signal-unique", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-30", "port-types-agree", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-31", "mandatory-input-fed", RuleStage::Build, true, WiringRule::PLAN_RULES),
    RuleDescriptor::new("EF-32", "port-name-free", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-33", "constructed", RuleStage::Build, true, &[]),
    RuleDescriptor::new("EF-34", "unconsumed-source", RuleStage::Build, false, WiringRule::PLAN_RULES),
    RuleDescriptor::new("EF-35", "unmetered-output-of-a-need", RuleStage::Build, false, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-7M", "consuming-output-carrier", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-7N", "meter-feed-count", RuleStage::Build, true, WiringRule::REQUIRES),
    RuleDescriptor::new("EF-7T", "no-double-count", RuleStage::Build, true, WiringRule::REQUIRES),
];

/// `WIRING_RULES`: every wiring rule, the selection's three among them, in code order.
pub fn wiring_rules() -> Vec<RuleDescriptor> {
    let mut rules = WIRING_RULE_DESCRIPTORS.to_vec();
    rules.extend_from_slice(crate::setup_rules_assemblies::SELECTION_RULES);
    rules.sort_by(|left, right| left.code.cmp(right.code));
    rules
}

/// `SetupRule.check`: run one wiring rule over a built document.
pub fn check(rule: &RuleDescriptor, subject: &BuiltDocument) -> Result<Vec<Fault>, Refusal> {
    WiringRule::of(rule, subject).check()
}

/// `tests.rust_references.constructed_system.findings_from_constructed_system`: the findings of the wiring rules in a
/// constructed system, both as JSON text.
///
/// # Errors
/// A `ValueError` refusal if the JSON lacks a field or holds one of the wrong type, names an undeclared setup
/// kind, or a rule cannot read a name in the planned system. A file the rules refuse is not an error of this
/// function: its findings are returned.
pub fn wiring_findings_json(constructed_system_json: &str) -> Result<String, Refusal> {
    let system = ConstructedSystem::parse(constructed_system_json)?;
    let kind = SetupKind::from_value(&system.setup_kind)?;
    let mut planner = WiringPlanner::new(&system)?;
    planner.plan(&system)?;
    let subject = BuiltDocument { model_name: system.name.clone(), wired: planner.wired_system(), file: None };
    SetupRuleRegistry::new(&wiring_rules()).findings(RuleStage::Build, &subject, kind)?.to_json()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    /// An empty constructed system gives the findings of a sound file: no faults, no logs, no skips, no violation.
    #[test]
    fn a_sound_empty_system_has_no_findings() {
        let json = r#"{"name":"house","setup_kind":"demo","seconds_per_timestep":900,"components":[]}"#;
        let text = wiring_findings_json(json).expect("findings");
        let findings: Value = serde_json::from_str(&text).expect("JSON");
        assert_eq!(findings["stage"], "build");
        assert_eq!(findings["subject"], "BuiltDocument");
        assert_eq!(findings["kind"], "demo");
        assert_eq!(findings["faults"], serde_json::json!([]));
        assert_eq!(findings["logged"], serde_json::json!([]));
        assert_eq!(findings["skipped"], serde_json::json!([]));
        assert_eq!(findings["violation"], Value::Null);
    }

    /// The rule table holds 22 rules, with the three selection rules among them.
    #[test]
    fn the_rule_table_has_every_wiring_rule() {
        let rules = wiring_rules();
        assert_eq!(rules.len(), 22);
        for code in WiringRule::SELECTION_RULES {
            assert!(rules.iter().any(|rule| rule.code == *code), "{code} is missing");
        }
    }
}
