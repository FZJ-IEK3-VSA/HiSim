//! `hisim/energy_system/aggregator_ports.py`: the three rules that keep an aggregator's grown port set consistent.
//!
//! A participant's `(name, output)` pair must be unique per aggregator, a derived name must be free before any
//! port is created, and afterwards every promised port must exist. The checks run around the single call that
//! grows ports, so a batch with a refusal leaves the aggregator untouched.

use std::collections::{BTreeMap, BTreeSet};

use crate::config_channels::ResolvedDynamicConnection;
use crate::constructed_system::ComponentProxy;

/// `AggregatorPortChecker`: the uniqueness, freedom and existence rules for the ports an aggregator grows.
pub struct AggregatorPortChecker;

impl AggregatorPortChecker {
    /// `check_participant_ports_are_unique`: one refusal per `(name, output)` pair measured twice.
    pub fn check_participant_ports_are_unique(
        target_name: &str,
        resolved: &[ResolvedDynamicConnection],
    ) -> Vec<String> {
        let mut seen: BTreeMap<(String, String), &ResolvedDynamicConnection> = BTreeMap::new();
        let mut refusals = Vec::new();
        for connection in resolved {
            let key = (connection.source_name.clone(), connection.source_output.clone());
            if let Some(previous) = seen.get(&key) {
                refusals.push(format!(
                    "components.{target_name}.inputs: '{target_name}' measures '{}.{}' twice: via {} and via {}.",
                    key.0,
                    key.1,
                    previous.describe(),
                    connection.describe()
                ));
                continue;
            }
            seen.insert(key, connection);
        }
        refusals
    }

    /// `check_port_names_are_free`: one refusal per derived name already used, and the names about to be created.
    pub fn check_port_names_are_free(
        target_name: &str,
        target: &ComponentProxy,
        resolved: &[ResolvedDynamicConnection],
    ) -> (Vec<String>, Vec<String>) {
        let mut existing: BTreeSet<String> = target.inputs.iter().map(|port| port.field_name.clone()).collect();
        existing.extend(target.outputs.iter().map(|port| port.field_name.clone()));
        let mut refusals = Vec::new();
        let mut created = Vec::new();
        for connection in resolved {
            let names = [Some(connection.aggregator_input_name()), connection.dispatch_output_name()];
            for name in names.into_iter().flatten() {
                if existing.contains(&name) {
                    refusals.push(format!(
                        "components.{target_name}.inputs: resolving {} would create the port '{name}' on '{target_name}', which already has a port of that name.",
                        connection.describe()
                    ));
                    continue;
                }
                existing.insert(name.clone());
                created.push(name);
            }
        }
        (refusals, created)
    }

    /// `check_ports_were_created`: one refusal per input or dispatch output the aggregator did not create.
    pub fn check_ports_were_created(
        target_name: &str,
        target: &ComponentProxy,
        resolved: &[ResolvedDynamicConnection],
    ) -> Vec<String> {
        let inputs: BTreeSet<&str> = target.inputs.iter().map(|port| port.field_name.as_str()).collect();
        let outputs: BTreeSet<&str> = target.outputs.iter().map(|port| port.field_name.as_str()).collect();
        let mut refusals = Vec::new();
        for connection in resolved {
            let input_name = connection.aggregator_input_name();
            if !inputs.contains(input_name.as_str()) {
                refusals.push(format!(
                    "components.{target_name}.inputs: '{target_name}' ({}) did not create the input '{input_name}' while resolving {}.",
                    target.full_class_name,
                    connection.describe()
                ));
            }
            if let Some(dispatch_name) = connection.dispatch_output_name() {
                if !outputs.contains(dispatch_name.as_str()) {
                    refusals.push(format!(
                        "components.{target_name}.inputs: '{target_name}' ({}) did not create the dispatch output '{dispatch_name}' while resolving {}.",
                        target.full_class_name,
                        connection.describe()
                    ));
                }
            }
        }
        refusals
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config_channels::{DispatchRule, DynamicConnectionChannel};

    /// Two feeds of one output are refused, and a derived name colliding with a declared port is refused.
    #[test]
    fn a_repeated_participant_and_a_taken_name_are_refused() {
        let connection = ResolvedDynamicConnection {
            source_name: String::from("pv"),
            source_output: String::from("ElectricityOutput"),
            target_name: String::from("meter"),
            component_type: None,
            flow_tags: vec![],
            weight: 999,
            channel: DynamicConnectionChannel {
                key: String::from("production"),
                tags: BTreeSet::new(),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
                dispatch: DispatchRule::Forbidden,
                dispatch_tags: BTreeSet::new(),
            },
            origin: String::from("the feed"),
            dispatch: None,
        };
        let resolved = [connection.clone(), connection.clone()];
        assert_eq!(AggregatorPortChecker::check_participant_ports_are_unique("meter", &resolved).len(), 1);
        let mut target = ComponentProxy {
            file_name: String::from("meter"),
            component_name: String::from("Meter"),
            class_name: String::from("ElectricityMeter"),
            full_class_name: String::from("hisim.ElectricityMeter"),
            kind: String::from("MeterComponent"),
            inputs: vec![crate::constructed_system::InputPort {
                field_name: String::from("ElectricityOutputFrompv"),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
            }],
            outputs: vec![],
            default_connections: BTreeMap::new(),
            declared_feeds: BTreeMap::new(),
            my_component_outputs: vec![],
            channels: vec![],
        };
        let (refusals, created) =
            AggregatorPortChecker::check_port_names_are_free("meter", &target, std::slice::from_ref(&connection));
        assert_eq!(refusals.len(), 1);
        assert!(created.is_empty());
        target.inputs.clear();
        let (refusals, created) =
            AggregatorPortChecker::check_port_names_are_free("meter", &target, std::slice::from_ref(&connection));
        assert!(refusals.is_empty());
        assert_eq!(created, vec![String::from("ElectricityOutputFrompv")]);
        assert_eq!(
            AggregatorPortChecker::check_ports_were_created("meter", &target, std::slice::from_ref(&connection)).len(),
            1
        );
    }
}
