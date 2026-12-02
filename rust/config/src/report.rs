//! `hisim/config/report.py`: the structured record of every decision one engine run makes.
//!
//! The kernel fills a [`ResolutionReport`] as it sweeps; `to_dict` writes `ResolutionReport.to_dict`'s JSON shape,
//! and `render` writes the human-readable block a no-progress error includes.

use hisim_component::Refusal;
use serde_json::{json, Value};

use crate::laws::{py_repr, py_repr_strings};

/// `LookupMode`: how one fact lookup found its provider.
pub struct LookupMode;

impl LookupMode {
    /// Exactly one config in the resolved set declares the fact.
    pub const UNIQUE: &'static str = "UNIQUE";
    /// The consumer's `sources` mapping named the provider.
    pub const EXPLICIT: &'static str = "EXPLICIT";
    /// The seed context provided the fact under `<seed>`.
    pub const SEED: &'static str = "SEED";
}

/// `FactLookupRecord`: one successful fact lookup.
#[derive(Debug, Clone, PartialEq)]
pub struct FactLookupRecord {
    /// The config instance that read the fact.
    pub consumer: String,
    /// The fact's `SizingContext` field name.
    pub fact: String,
    /// The provider instance that answered, one of several for a many read.
    pub source: String,
    /// The value the provider contributed.
    pub value: Value,
    /// `UNIQUE`, `EXPLICIT` or `SEED`.
    pub mode: String,
    /// Every declared provider, sorted, before the mode picked one.
    pub candidates: Vec<String>,
    /// Whether this lookup is one of a `Sum(Many(...))` read.
    pub many: bool,
}

impl FactLookupRecord {
    /// `ResolutionReport.to_dict`'s entry for one lookup: `many` appears only when it is true.
    #[must_use]
    pub fn to_dict(&self) -> Value {
        let mut entry = json!({
            "consumer": self.consumer,
            "fact": self.fact,
            "source": self.source,
            "value": self.value,
            "mode": self.mode,
            "candidates": self.candidates,
        });
        if self.many {
            entry["many"] = Value::Bool(true);
        }
        entry
    }
}

/// `ContributionRecord`: one fact a config contributed to the provider pool.
#[derive(Debug, Clone, PartialEq)]
pub struct ContributionRecord {
    /// The config instance that computed the fact.
    pub producer: String,
    /// The fact's `SizingContext` field name.
    pub fact: String,
    /// The value it computed, `null` included.
    pub value: Value,
}

impl ContributionRecord {
    /// `ResolutionReport.to_dict`'s entry for one contribution.
    #[must_use]
    pub fn to_dict(&self) -> Value {
        json!({"producer": self.producer, "fact": self.fact, "value": self.value})
    }
}

/// `SweepRecord`: what one sweep resolved, contributed and waited for.
#[derive(Debug, Clone, PartialEq)]
pub struct SweepRecord {
    /// The one-based sweep number.
    pub number: i64,
    /// The configs that resolved, in the file's order.
    pub resolved: Vec<String>,
    /// The facts contributed during the sweep.
    pub contributed: Vec<ContributionRecord>,
    /// Each still-unresolved config and the facts it missed, sorted by name.
    pub waiting: Vec<(String, Vec<String>)>,
}

/// `ResolutionReport`: every decision of one engine run, in the order it was made.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ResolutionReport {
    /// One record per sweep that made progress.
    pub sweeps: Vec<SweepRecord>,
    /// One record per fact and provider a resolved config actually read.
    pub lookups: Vec<FactLookupRecord>,
    /// `(producer, fact)` of facts nobody read, sorted.
    pub unconsumed: Vec<(String, String)>,
}

impl ResolutionReport {
    /// `ResolutionReport.to_dict`: the report as the audit artifact's JSON object.
    #[must_use]
    pub fn to_dict(&self) -> Value {
        json!({
            "sweeps": self.sweeps.iter().map(|sweep| json!({
                "number": sweep.number,
                "resolved": sweep.resolved,
                "contributed": sweep.contributed.iter().map(ContributionRecord::to_dict).collect::<Vec<_>>(),
                "waiting": sweep.waiting.iter().map(|(consumer, missing)| (consumer.clone(), missing.clone()))
                    .collect::<std::collections::BTreeMap<_, _>>(),
            })).collect::<Vec<_>>(),
            "lookups": self.lookups.iter().map(FactLookupRecord::to_dict).collect::<Vec<_>>(),
            "unconsumed": self.unconsumed.iter().map(|(producer, fact)| json!({"producer": producer, "fact": fact}))
                .collect::<Vec<_>>(),
        })
    }

    /// The `lookups` part of `to_dict`, which a sized system's answer reports.
    #[must_use]
    pub fn lookups_json(&self) -> Vec<Value> {
        self.lookups.iter().map(FactLookupRecord::to_dict).collect()
    }

    /// `SizingSourceWriter.__init__`'s view of the report: its lookups grouped by consumer, in resolution order.
    ///
    /// A consumer first appears where its first lookup does; within a consumer the lookups keep their resolution
    /// order, so a record's `sizing_sources` block can be written from exactly the facts the run read.
    #[must_use]
    pub fn lookups_by_consumer(&self) -> Vec<(String, Vec<FactLookupRecord>)> {
        let mut grouped: Vec<(String, Vec<FactLookupRecord>)> = Vec::new();
        for lookup in &self.lookups {
            match grouped.iter_mut().find(|(consumer, _)| consumer == &lookup.consumer) {
                Some((_, entries)) => entries.push(lookup.clone()),
                None => grouped.push((lookup.consumer.clone(), vec![lookup.clone()])),
            }
        }
        grouped
    }

    /// `render`: the whole run as an indented human-readable block.
    #[must_use]
    pub fn render(&self) -> String {
        let mut lines = Vec::new();
        for sweep in &self.sweeps {
            let resolved = if sweep.resolved.is_empty() { "<nothing>".to_string() } else { sweep.resolved.join(", ") };
            lines.push(format!("sweep {}: resolved {resolved}", sweep.number));
            for contribution in &sweep.contributed {
                lines.push(format!(
                    "  contributed {}={} by '{}'",
                    contribution.fact,
                    py_repr(&contribution.value),
                    contribution.producer
                ));
            }
            for (consumer, missing) in &sweep.waiting {
                lines.push(format!("  waiting: '{consumer}' on {}", py_repr_strings(missing)));
            }
        }
        for lookup in &self.lookups {
            let candidates = if lookup.candidates.len() > 1 {
                let mut sorted = lookup.candidates.clone();
                sorted.sort();
                format!(" of candidates {}", py_repr_strings(&sorted))
            } else {
                String::new()
            };
            let many = if lookup.many { " (one of a many read)" } else { "" };
            lines.push(format!(
                "lookup: '{}' read {}={} from '{}' [{}]{candidates}{many}",
                lookup.consumer,
                lookup.fact,
                py_repr(&lookup.value),
                lookup.source,
                lookup.mode
            ));
        }
        for (producer, fact) in &self.unconsumed {
            lines.push(format!("unconsumed: '{producer}' provided {fact}, which nobody read"));
        }
        lines.join("\n")
    }
}

/// A report whose only view is its lookups, for a caller that serializes the audit artifact itself.
///
/// # Errors
/// A `ValueError` if the JSON cannot be written.
pub fn report_json(report: &ResolutionReport) -> Result<String, Refusal> {
    serde_json::to_string(&report.to_dict())
        .map_err(|problem| Refusal::value_error(format!("the resolution report is not writable: {problem}")))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Grouping by consumer keeps the first consumer and the lookups within it in resolution order.
    #[test]
    fn lookups_by_consumer_keep_the_resolution_order() {
        let lookup = |consumer: &str, fact: &str| FactLookupRecord {
            consumer: String::from(consumer),
            fact: String::from(fact),
            source: String::from("provider"),
            value: json!(1.0),
            mode: String::from(LookupMode::UNIQUE),
            candidates: vec![String::from("provider")],
            many: false,
        };
        let report = ResolutionReport {
            lookups: vec![lookup("battery", "power"), lookup("unit", "load"), lookup("battery", "capacity")],
            ..ResolutionReport::default()
        };
        let grouped = report.lookups_by_consumer();
        assert_eq!(grouped.iter().map(|(name, _)| name.as_str()).collect::<Vec<_>>(), ["battery", "unit"]);
        assert_eq!(grouped[0].1.iter().map(|entry| entry.fact.as_str()).collect::<Vec<_>>(), ["power", "capacity"]);
        assert_eq!(grouped[1].1[0].fact, "load");
    }

    /// A many read's extra key appears only when `many` is set, as `to_dict` writes it.
    #[test]
    fn a_lookup_reports_many_only_for_a_many_read() {
        let mut lookup = FactLookupRecord {
            consumer: String::from("battery"),
            fact: String::from("pv_peak_power_in_watt"),
            source: String::from("pv"),
            value: Value::from(10.0),
            mode: String::from(LookupMode::UNIQUE),
            candidates: vec![String::from("pv")],
            many: false,
        };
        assert!(lookup.to_dict().get("many").is_none());
        lookup.many = true;
        assert_eq!(lookup.to_dict().get("many"), Some(&Value::Bool(true)));
    }
}
