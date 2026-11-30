//! `hisim/energy_system/channel_matching.py`: selecting the channel a feed belongs to, and checking the feed against it.
//!
//! The rule is *most-specific subset*: every channel whose tags are a subset of the feed's effective tags is a
//! candidate, and the candidate with the largest tag set wins. Two equally specific candidates are a refusal, not
//! a choice by declaration order. Every matching or validation fault is appended to the caller's refusals, so one
//! feed can report several of them and planning can go on with the next feed.

use std::collections::BTreeSet;

use crate::channels::{DispatchRule, FeedRequest, MONITORED_ONLY_WEIGHT};
use crate::config_channels::{ConnectionTag, DynamicConnectionChannel};
use crate::energy_system_errors::{python_str_list, EnergySystemErrorId, WiringRefusal};

/// `ChannelMatcher.match_and_validate`'s arguments, gathered into one named value as Python's keyword arguments are.
pub struct ChannelMatchRequest<'a> {
    /// The feed to classify and check.
    pub feed: &'a FeedRequest,
    /// The aggregator's declared channels.
    pub channels: &'a [DynamicConnectionChannel],
    /// The human-readable description of the aggregator, used in messages.
    pub target: &'a str,
    /// The participant port's two type names and the unit's symbol, when the caller knows them.
    pub source: Option<SourcePortTypes<'a>>,
}

/// `source_load_type`, `source_unit` and the unit's symbol a mismatch message writes.
#[derive(Debug, Clone, Copy)]
pub struct SourcePortTypes<'a> {
    /// The load type's member name.
    pub load_type: &'a str,
    /// The unit's member name, which compatibility compares.
    pub unit: &'a str,
    /// `source_unit.value`: the symbol a message writes.
    pub unit_value: &'a str,
}

/// `ChannelMatcher`: selects the most specific channel and validates the feed against it.
pub struct ChannelMatcher;

impl ChannelMatcher {
    /// `ChannelMatcher.match`: the channel with the largest tag set that is a subset of the feed's effective tags.
    pub fn match_channel(
        request: &ChannelMatchRequest<'_>,
        refusals: &mut Vec<WiringRefusal>,
    ) -> Option<DynamicConnectionChannel> {
        let feed = request.feed;
        let feed_tags = feed.effective_tags();
        let candidates: Vec<&DynamicConnectionChannel> =
            request.channels.iter().filter(|channel| channel.matches(&feed_tags)).collect();
        let Some(widest) = candidates.iter().map(|channel| channel.tags.len()).max() else {
            refusals.push(Self::no_channel_match(request, &feed_tags));
            return None;
        };
        let winners: Vec<&&DynamicConnectionChannel> =
            candidates.iter().filter(|channel| channel.tags.len() == widest).collect();
        if winners.len() > 1 {
            refusals.push(Self::ambiguous_channel_match(request, &winners));
            return None;
        }
        let winner = winners.first().copied()?;
        Some((**winner).clone())
    }

    /// `ChannelMatcher._no_channel_match`: the `EF-28` refusal of a feed no channel takes.
    fn no_channel_match(request: &ChannelMatchRequest<'_>, feed_tags: &BTreeSet<ConnectionTag>) -> WiringRefusal {
        let names = ConnectionTag::names(&feed_tags.iter().cloned().collect::<Vec<_>>());
        WiringRefusal::new(
            EnergySystemErrorId::NO_CHANNEL_MATCH,
            request.feed.location(),
            format!(
                "the {} carries the tags {}, which match no channel of the aggregator {}.",
                request.feed.describe(),
                python_str_list(&names),
                request.target
            ),
        )
        .with_alternatives(request.channels.iter().map(|channel| channel.describe()), "channels", None)
    }

    /// `ChannelMatcher._ambiguous_channel_match`: the `EF-28` refusal of two equally specific channels.
    fn ambiguous_channel_match(
        request: &ChannelMatchRequest<'_>,
        winners: &[&&DynamicConnectionChannel],
    ) -> WiringRefusal {
        WiringRefusal::new(
            EnergySystemErrorId::NO_CHANNEL_MATCH,
            request.feed.location(),
            format!(
                "the {} matches {} equally specific channels of the aggregator {}, so which one it belongs to is undecidable.",
                request.feed.describe(),
                winners.len(),
                request.target
            ),
        )
        .with_alternatives(winners.iter().map(|channel| channel.describe()), "channels", None)
        .with_remedy(
            "Channel tag sets must be nested, never overlapping: give the feed a tag that tells them apart, or redesign the aggregator's channels.",
        )
    }

    /// `ChannelMatcher.validate`: every broken check of the feed against the channel it selected, in Python's order.
    pub fn validate(request: &ChannelMatchRequest<'_>, channel: &DynamicConnectionChannel) -> Vec<WiringRefusal> {
        let mut found = Self::check_port_types(request, channel);
        found.extend(Self::check_dispatch_rule(request, channel));
        found.extend(Self::check_dispatch_tags(request, channel));
        found
    }

    /// `ChannelMatcher.match_and_validate`: match a feed to a channel and append every check of it in one call.
    pub fn match_and_validate(
        request: &ChannelMatchRequest<'_>,
        refusals: &mut Vec<WiringRefusal>,
    ) -> Option<DynamicConnectionChannel> {
        let channel = Self::match_channel(request, refusals)?;
        let found = Self::validate(request, &channel);
        if found.is_empty() {
            Some(channel)
        } else {
            refusals.extend(found);
            None
        }
    }

    /// `ChannelMatcher.resolved_dispatch_tags`: the channel's dispatch tags plus the participant's kind, by name.
    pub fn resolved_dispatch_tags(feed: &FeedRequest, channel: &DynamicConnectionChannel) -> Vec<ConnectionTag> {
        let mut combined: Vec<ConnectionTag> = channel.dispatch_tags.iter().cloned().collect();
        if let Some(component_type) = &feed.component_type {
            if !combined.contains(component_type) {
                combined.push(component_type.clone());
            }
        }
        combined.sort_by_key(|tag| tag.name().to_string());
        combined
    }

    /// `ChannelMatcher._check_port_types`: an output of a differing concrete load type or unit is a mismatch.
    fn check_port_types(request: &ChannelMatchRequest<'_>, channel: &DynamicConnectionChannel) -> Vec<WiringRefusal> {
        let Some(source) = request.source else { return Vec::new() };
        let feed = request.feed;
        let location = feed.location();
        let mut found = Vec::new();
        if !channel.accepts_load_type(source.load_type) {
            found.push(WiringRefusal::new(
                EnergySystemErrorId::PORT_TYPE_MISMATCH,
                location.clone(),
                format!(
                    "the {} feeds a '{}' output into the channel {} of the aggregator {}, which carries '{}'.",
                    feed.describe(),
                    source.load_type,
                    channel.describe(),
                    request.target,
                    channel.load_type
                ),
            ));
        }
        if !channel.accepts_unit(source.unit) {
            found.push(WiringRefusal::new(
                EnergySystemErrorId::PORT_TYPE_MISMATCH,
                location,
                format!(
                    "the {} feeds an output in '{}' into the channel {} of the aggregator {}, which is in '{}'.",
                    feed.describe(),
                    source.unit_value,
                    channel.describe(),
                    request.target,
                    channel.unit_value
                ),
            ));
        }
        found
    }

    /// `ChannelMatcher._check_dispatch_rule`: the presence of a dispatch block and the weight that belongs to it.
    fn check_dispatch_rule(
        request: &ChannelMatchRequest<'_>,
        channel: &DynamicConnectionChannel,
    ) -> Vec<WiringRefusal> {
        let feed = request.feed;
        let location = feed.location();
        let target = request.target;
        let monitored_only = feed.monitored_only();
        let described = feed.describe();
        let described_channel = channel.describe();
        let mut found = Vec::new();
        if feed.has_dispatch && monitored_only {
            found.push(WiringRefusal::new(
                EnergySystemErrorId::DISPATCH_RULE_VIOLATED,
                location.clone(),
                format!(
                    "the {described} uses the reserved monitored-only weight {MONITORED_ONLY_WEIGHT} and therefore cannot carry a dispatch block."
                ),
            ));
        }
        if feed.has_dispatch && channel.dispatch == DispatchRule::Forbidden {
            found.push(WiringRefusal::new(
                EnergySystemErrorId::DISPATCH_RULE_VIOLATED,
                location.clone(),
                format!(
                    "the {described} carries a dispatch block, but the channel {described_channel} of the aggregator {target} never sends a signal back."
                ),
            ));
        }
        if !feed.has_dispatch && channel.dispatch == DispatchRule::Required {
            found.push(WiringRefusal::new(
                EnergySystemErrorId::DISPATCH_RULE_VIOLATED,
                location.clone(),
                format!(
                    "the {described} has no dispatch block, but the channel {described_channel} of the aggregator {target} dispatches to every participant on it and needs an output to write to."
                ),
            ));
        }
        if channel.dispatch == DispatchRule::Forbidden && !monitored_only {
            found.push(
                WiringRefusal::new(
                    EnergySystemErrorId::DISPATCH_RULE_VIOLATED,
                    location.clone(),
                    format!(
                        "the {described} carries a dispatch rank, but the channel {described_channel} of the aggregator {target} forbids dispatch, so the participant could never be served."
                    ),
                )
                .with_remedy(format!("Give it the reserved monitored-only weight {MONITORED_ONLY_WEIGHT}.")),
            );
        }
        if channel.dispatch == DispatchRule::Required && monitored_only {
            found.push(WiringRefusal::new(
                EnergySystemErrorId::DISPATCH_RULE_VIOLATED,
                location,
                format!(
                    "the {described} uses the reserved monitored-only weight {MONITORED_ONLY_WEIGHT}, but the channel {described_channel} of the aggregator {target} dispatches to every participant and needs a real rank."
                ),
            ));
        }
        found
    }

    /// `ChannelMatcher._check_dispatch_tags`: written dispatch tags must equal the channel's.
    fn check_dispatch_tags(
        request: &ChannelMatchRequest<'_>,
        channel: &DynamicConnectionChannel,
    ) -> Vec<WiringRefusal> {
        let Some(written) = &request.feed.dispatch_tags else { return Vec::new() };
        let written: BTreeSet<ConnectionTag> = written.iter().cloned().collect();
        if written == channel.dispatch_tags {
            return Vec::new();
        }
        let written_names = ConnectionTag::names(&written.iter().cloned().collect::<Vec<_>>());
        let channel_names = ConnectionTag::names(&channel.dispatch_tags.iter().cloned().collect::<Vec<_>>());
        vec![WiringRefusal::new(
            EnergySystemErrorId::DISPATCH_RULE_VIOLATED,
            request.feed.location(),
            format!(
                "the {} declares the dispatch tags {}, but the channel {} of the aggregator {} dispatches with {}.",
                request.feed.describe(),
                python_str_list(&written_names),
                channel.describe(),
                request.target,
                python_str_list(&channel_names)
            ),
        )
        .with_remedy("Omit 'dispatch.tags' to inherit the channel's tags.")]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A channel of one channel, used by the two matching tests.
    fn channel(key: &str, dispatch: DispatchRule) -> DynamicConnectionChannel {
        DynamicConnectionChannel {
            key: key.to_string(),
            tags: [ConnectionTag::flow_tag("ELECTRICITY_CONSUMPTION_UNCONTROLLED")].into_iter().collect(),
            load_type: String::from("ELECTRICITY"),
            unit: String::from("WATT"),
            unit_value: String::from("W"),
            dispatch,
            dispatch_tags: BTreeSet::new(),
        }
    }

    /// One written feed on a production channel.
    fn feed() -> FeedRequest {
        FeedRequest {
            consumer: String::from("meter"),
            source: String::from("battery"),
            output: Some(String::from("Power")),
            component_type: Some(ConnectionTag::component_type("BATTERY")),
            flow_tags: vec![
                ConnectionTag::flow_tag("ELECTRICITY_CONSUMPTION_UNCONTROLLED"),
                ConnectionTag::flow_tag("MASS_FLOW"),
            ],
            weight: MONITORED_ONLY_WEIGHT,
            dispatch_target_input: None,
            dispatch_tags: None,
            has_dispatch: false,
            origin: String::from("the feed"),
        }
    }

    /// A channel with two matching tags beats one with a single matching tag, but a tie is undecidable.
    #[test]
    fn the_most_specific_channel_wins_and_a_tie_is_refused() {
        let generic = channel("consumption", DispatchRule::Forbidden);
        let mut storage = generic.clone();
        storage.key = String::from("storage");
        storage.tags.insert(ConnectionTag::component_type("BATTERY"));
        let written = feed();
        let request = ChannelMatchRequest {
            feed: &written,
            channels: &[generic.clone(), storage.clone()],
            target: "'meter'",
            source: None,
        };
        let mut refusals = Vec::new();
        let winner = ChannelMatcher::match_channel(&request, &mut refusals).expect("a channel");
        assert_eq!(winner.key, "storage");
        assert!(refusals.is_empty());
        let mut tied = storage.clone();
        tied.key = String::from("another");
        let request =
            ChannelMatchRequest { feed: &written, channels: &[storage, tied], target: "'meter'", source: None };
        assert!(ChannelMatcher::match_channel(&request, &mut refusals).is_none());
        assert_eq!(refusals.len(), 1);
    }

    /// A feed on a required channel without a dispatch block is refused by the rule check.
    #[test]
    fn a_required_channel_needs_a_dispatch_block() {
        let channel = channel("storage", DispatchRule::Required);
        let written = feed();
        let request = ChannelMatchRequest {
            feed: &written,
            channels: std::slice::from_ref(&channel),
            target: "'ems'",
            source: Some(SourcePortTypes { load_type: "ELECTRICITY", unit: "WATT", unit_value: "W" }),
        };
        let found = ChannelMatcher::validate(&request, &channel);
        assert_eq!(found.len(), 2);
        assert!(found[0].message().contains("has no dispatch block"), "{}", found[0].message());
        assert!(found[1].message().contains("needs a real rank"), "{}", found[1].message());
    }
}
