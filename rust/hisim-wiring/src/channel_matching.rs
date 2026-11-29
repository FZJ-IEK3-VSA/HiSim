//! `hisim/energy_system/channel_matching.py`: selecting the channel a feed belongs to, and checking the feed against it.
//!
//! The rule is *most-specific subset*: every channel whose tags are a subset of the feed's effective tags is a
//! candidate, and the candidate with the largest tag set wins. Two equally specific candidates are a refusal, not
//! a choice by declaration order. On top of matching sit the checks against the selected channel: the participant's
//! port types, the dispatch rule, the weight bound to it, and written dispatch tags.

use std::collections::BTreeSet;

use hisim_twin::Refusal;

use crate::channels::{DispatchRule, FeedRequest, MONITORED_ONLY_WEIGHT};
use crate::config_channels::{ConnectionTag, DynamicConnectionChannel};

/// `ChannelMatcher`: selects the most specific channel and validates the feed against it.
pub struct ChannelMatcher;

impl ChannelMatcher {
    /// `ChannelMatcher.match`: the channel with the largest tag set that is a subset of the feed's effective tags.
    ///
    /// # Errors
    /// A `ValueError` refusal at the feed's location if no channel matches, or two tie for the largest tag set.
    pub fn match_channel(
        feed: &FeedRequest,
        channels: &[DynamicConnectionChannel],
        target: &str,
    ) -> Result<DynamicConnectionChannel, Refusal> {
        let feed_tags = feed.effective_tags();
        let candidates: Vec<&DynamicConnectionChannel> =
            channels.iter().filter(|channel| channel.matches(&feed_tags)).collect();
        let Some(widest) = candidates.iter().map(|channel| channel.tags.len()).max() else {
            return Err(Refusal::value_error(format!(
                "{}: the {} carries the tags {:?}, which match no channel of the aggregator {}.",
                feed.location(),
                feed.describe(),
                ConnectionTag::names(&feed_tags.iter().cloned().collect::<Vec<_>>()),
                target
            )));
        };
        let winners: Vec<&&DynamicConnectionChannel> =
            candidates.iter().filter(|channel| channel.tags.len() == widest).collect();
        if winners.len() > 1 {
            return Err(Refusal::value_error(format!(
                "{}: the {} matches {} equally specific channels of the aggregator {}, so which one it belongs to is undecidable.",
                feed.location(),
                feed.describe(),
                winners.len(),
                target
            )));
        }
        let Some(winner) = winners.first() else {
            return Err(Refusal::value_error(format!("{}: no channel won the match.", feed.location())));
        };
        Ok((**winner).clone())
    }

    /// `ChannelMatcher.validate`: every broken check of the feed against the channel it selected, in Python's order.
    pub fn validate(
        feed: &FeedRequest,
        channel: &DynamicConnectionChannel,
        target: &str,
        source_load_type: Option<&str>,
        source_unit: Option<&str>,
    ) -> Vec<String> {
        let mut found = Self::check_port_types(feed, channel, target, source_load_type, source_unit);
        found.extend(Self::check_dispatch_rule(feed, channel, target));
        found.extend(Self::check_dispatch_tags(feed, channel, target));
        found
    }

    /// `ChannelMatcher.match_and_validate`: match a feed to a channel and check it in one call.
    ///
    /// # Errors
    /// The first matching or validation refusal, at the feed's location.
    pub fn match_and_validate(
        feed: &FeedRequest,
        channels: &[DynamicConnectionChannel],
        target: &str,
        source_load_type: Option<&str>,
        source_unit: Option<&str>,
    ) -> Result<DynamicConnectionChannel, Refusal> {
        let channel = Self::match_channel(feed, channels, target)?;
        let found = Self::validate(feed, &channel, target, source_load_type, source_unit);
        match found.into_iter().next() {
            Some(first) => Err(Refusal::value_error(first)),
            None => Ok(channel),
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
    fn check_port_types(
        feed: &FeedRequest,
        channel: &DynamicConnectionChannel,
        target: &str,
        source_load_type: Option<&str>,
        source_unit: Option<&str>,
    ) -> Vec<String> {
        let mut found = Vec::new();
        if let Some(load_type) = source_load_type {
            if !channel.accepts_load_type(load_type) {
                found.push(format!(
                    "{}: the {} feeds a '{}' output into the channel {} of the aggregator {}, which carries '{}'.",
                    feed.location(),
                    feed.describe(),
                    load_type,
                    channel.describe(),
                    target,
                    channel.load_type
                ));
            }
        }
        if let Some(unit) = source_unit {
            if !channel.accepts_unit(unit) {
                found.push(format!(
                    "{}: the {} feeds an output in '{}' into the channel {} of the aggregator {}, which is in '{}'.",
                    feed.location(),
                    feed.describe(),
                    unit,
                    channel.describe(),
                    target,
                    channel.unit
                ));
            }
        }
        found
    }

    /// `ChannelMatcher._check_dispatch_rule`: the presence of a dispatch block and the weight that belongs to it.
    fn check_dispatch_rule(feed: &FeedRequest, channel: &DynamicConnectionChannel, target: &str) -> Vec<String> {
        let monitored_only = feed.monitored_only();
        let mut found = Vec::new();
        if feed.has_dispatch && monitored_only {
            found.push(format!(
                "{}: the {} uses the reserved monitored-only weight {MONITORED_ONLY_WEIGHT} and therefore cannot carry a dispatch block.",
                feed.location(), feed.describe()
            ));
        }
        if feed.has_dispatch && channel.dispatch == DispatchRule::Forbidden {
            found.push(format!(
                "{}: the {} carries a dispatch block, but the channel {} of the aggregator {target} never sends a signal back.",
                feed.location(), feed.describe(), channel.describe()
            ));
        }
        if !feed.has_dispatch && channel.dispatch == DispatchRule::Required {
            found.push(format!(
                "{}: the {} has no dispatch block, but the channel {} of the aggregator {target} dispatches to every participant on it.",
                feed.location(), feed.describe(), channel.describe()
            ));
        }
        if channel.dispatch == DispatchRule::Forbidden && !monitored_only {
            found.push(format!(
                "{}: the {} carries a dispatch rank, but the channel {} of the aggregator {target} forbids dispatch.",
                feed.location(),
                feed.describe(),
                channel.describe()
            ));
        }
        if channel.dispatch == DispatchRule::Required && monitored_only {
            found.push(format!(
                "{}: the {} uses the reserved monitored-only weight {MONITORED_ONLY_WEIGHT}, but the channel {} of the aggregator {target} needs a real rank.",
                feed.location(), feed.describe(), channel.describe()
            ));
        }
        found
    }

    /// `ChannelMatcher._check_dispatch_tags`: written dispatch tags must equal the channel's.
    fn check_dispatch_tags(feed: &FeedRequest, channel: &DynamicConnectionChannel, target: &str) -> Vec<String> {
        let Some(written) = &feed.dispatch_tags else { return Vec::new() };
        let written: BTreeSet<ConnectionTag> = written.iter().cloned().collect();
        if written == channel.dispatch_tags {
            return Vec::new();
        }
        vec![format!(
            "{}: the {} declares the dispatch tags {:?}, but the channel {} of the aggregator {target} dispatches with {:?}.",
            feed.location(),
            feed.describe(),
            ConnectionTag::names(&written.iter().cloned().collect::<Vec<_>>()),
            channel.describe(),
            ConnectionTag::names(&channel.dispatch_tags.iter().cloned().collect::<Vec<_>>())
        )]
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::channels::ConnectionTag;

    /// A channel with two matching tags beats one with a single matching tag, but a tie is undecidable.
    #[test]
    fn the_most_specific_channel_wins_and_a_tie_is_refused() {
        let generic = DynamicConnectionChannel {
            key: String::from("consumption"),
            tags: [ConnectionTag::flow_tag("ELECTRICITY_CONSUMPTION_UNCONTROLLED")].into_iter().collect(),
            load_type: String::from("ELECTRICITY"),
            unit: String::from("WATT"),
            dispatch: DispatchRule::Forbidden,
            dispatch_tags: BTreeSet::new(),
        };
        let mut storage = generic.clone();
        storage.key = String::from("storage");
        storage.tags.insert(ConnectionTag::component_type("BATTERY"));
        let feed = FeedRequest {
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
        };
        let channel =
            ChannelMatcher::match_channel(&feed, &[generic.clone(), storage.clone()], "'meter'").expect("a channel");
        assert_eq!(channel.key, "storage");
        let mut tied = storage.clone();
        tied.key = String::from("another");
        assert!(ChannelMatcher::match_channel(&feed, &[storage, tied], "'meter'").is_err());
    }

    /// A feed on a required channel without a dispatch block is refused by the rule check.
    #[test]
    fn a_required_channel_needs_a_dispatch_block() {
        let channel = DynamicConnectionChannel {
            key: String::from("storage"),
            tags: [ConnectionTag::component_type("BATTERY")].into_iter().collect(),
            load_type: String::from("ELECTRICITY"),
            unit: String::from("WATT"),
            dispatch: DispatchRule::Required,
            dispatch_tags: [ConnectionTag::flow_tag("ELECTRICITY_TARGET")].into_iter().collect(),
        };
        let feed = FeedRequest {
            consumer: String::from("ems"),
            source: String::from("battery"),
            output: Some(String::from("Power")),
            component_type: Some(ConnectionTag::component_type("BATTERY")),
            flow_tags: vec![],
            weight: 2,
            dispatch_target_input: None,
            dispatch_tags: None,
            has_dispatch: false,
            origin: String::from("the feed"),
        };
        let found = ChannelMatcher::validate(&feed, &channel, "'ems'", Some("ELECTRICITY"), Some("WATT"));
        assert_eq!(found.len(), 1);
        assert!(found[0].contains("has no dispatch block"), "{}", found[0]);
    }
}
