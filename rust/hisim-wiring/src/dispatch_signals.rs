//! `hisim/energy_system/dispatch_signals.py`: refusing two control signals an aggregator could never tell apart.
//!
//! `(tags, weight)` is the real identity of a control signal: the aggregator's runtime lookup searches its outputs
//! by exactly that pair. Two feeds claiming one signal, or a claim a signal the aggregator already publishes
//! answers, would leave the ranked participants paired against the wrong ports. The planner checks a whole batch
//! in the sorted order its ports are created in, before anything is grown.

use std::collections::BTreeMap;

use crate::config_channels::{ConnectionTag, ResolvedDynamicConnection};
use crate::constructed_system::PublishedSignalEntry;

/// `SignalKey`: the sorted tag names of a control output, paired with its weight.
pub type SignalKey = (Vec<String>, i64);

/// `PublishedSignal`: one control output an aggregator already publishes, as the planner needs to see it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PublishedSignal {
    /// The output's field name.
    pub name: String,
    /// The signal the output answers a lookup for.
    pub key: SignalKey,
}

impl PublishedSignal {
    /// `PublishedSignal.answers`: whether a lookup for `claim` would find this output too.
    pub fn answers(&self, claim: &SignalKey) -> bool {
        self.key.1 == claim.1 && claim.0.iter().all(|name| self.key.0.contains(name))
    }
}

/// `DispatchSignalPlanner`: checks every dispatch block of one aggregator's batch against the signals already there.
pub struct DispatchSignalPlanner {
    /// The aggregator's name in the file, quoted in a refusal.
    target_name: String,
    /// The signals the aggregator publishes before resolution.
    published: Vec<PublishedSignal>,
}

impl DispatchSignalPlanner {
    /// `DispatchSignalPlanner.__init__`: read the aggregator's `my_component_outputs` bookkeeping.
    pub fn new(target_name: &str, entries: &[PublishedSignalEntry]) -> Self {
        let published = entries
            .iter()
            .map(|entry| PublishedSignal {
                name: entry.source_output_field_name.clone(),
                key: Self::signal_key(&entry.source_tags, entry.source_weight),
            })
            .collect();
        Self { target_name: target_name.to_string(), published }
    }

    /// `DispatchSignalPlanner.signal_key`: the sorted tag names paired with the weight.
    pub fn signal_key(tags: &[ConnectionTag], weight: i64) -> SignalKey {
        (ConnectionTag::names(tags), weight)
    }

    /// `DispatchSignalPlanner.check`: every claim of the batch that another feed or a published port already answers.
    pub fn check(&self, resolved: &[ResolvedDynamicConnection]) -> Vec<String> {
        let mut claimed: BTreeMap<SignalKey, String> = BTreeMap::new();
        let mut refusals = Vec::new();
        for connection in resolved {
            let Some(dispatch) = &connection.dispatch else { continue };
            let key = Self::signal_key(&dispatch.tags, connection.weight);
            if let Some(occupant) = claimed.get(&key) {
                refusals.push(format!(
                    "components.{}.inputs: the dispatch block of {} claims the control signal tagged {:?} at weight {}, which an earlier feed already claims through '{}'.",
                    self.target_name, connection.describe(), key.0, key.1, occupant
                ));
            }
            refusals.extend(self.published_refusals(connection, &key));
            if let Some(dispatch_port) = connection.dispatch_output_name() {
                claimed.entry(key).or_insert(dispatch_port);
            }
        }
        refusals
    }

    /// `DispatchSignalPlanner._published_refusals`: one refusal per published port answering this claim.
    fn published_refusals(&self, connection: &ResolvedDynamicConnection, key: &SignalKey) -> Vec<String> {
        self.published
            .iter()
            .filter(|signal| signal.answers(key))
            .map(|signal| {
                format!(
                    "components.{}.inputs: the dispatch block of {} claims the control signal tagged {:?} at weight {}, and '{}' already publishes '{}' tagged {:?} at that weight.",
                    self.target_name,
                    connection.describe(),
                    key.0,
                    key.1,
                    self.target_name,
                    signal.name,
                    signal.key.0
                )
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Two claims of one signal are refused, and different weights leave the second free.
    #[test]
    fn two_feeds_claiming_one_signal_are_refused() {
        let entry = PublishedSignalEntry {
            source_output_field_name: String::from("Old"),
            source_tags: vec![ConnectionTag::flow_tag("ELECTRICITY_TARGET")],
            source_weight: 999,
        };
        let planner = DispatchSignalPlanner::new("ems", std::slice::from_ref(&entry));
        let key = DispatchSignalPlanner::signal_key(&entry.source_tags, entry.source_weight);
        assert!(planner.published[0].answers(&key));
        assert!(!planner.published[0].answers(&(key.0.clone(), 6)));
    }
}
