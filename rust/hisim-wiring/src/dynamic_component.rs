//! `hisim/dynamic_component.py`: `DynamicComponent.resolve_dynamic_connections`, the growth of an aggregator's ports.
//!
//! One input per resolved feed and one output per dispatch block, named by the format's derived templates. The
//! proxy of the constructed system does exactly this and nothing else: the carrier check the gas and fuel meters
//! add to the hook is not part of a plan (`constructed_system.py`'s docstring).

use hisim_twin::Refusal;

use crate::config_channels::ResolvedDynamicConnection;
use crate::constructed_system::{ComponentProxy, InputPort, OutputPort, PublishedSignalEntry};

/// `DynamicComponent.resolve_dynamic_connections`: create the ports of one aggregator's resolved feeds, in order.
///
/// # Errors
/// A `ValueError` refusal if a dispatch output is asked for by a connection with no dispatch block.
pub fn resolve_dynamic_connections(
    target: &mut ComponentProxy,
    connections: &[ResolvedDynamicConnection],
) -> Result<(), Refusal> {
    for connection in connections {
        add_resolved_dynamic_input(target, connection);
        if connection.dispatch_output_name().is_none() || connection.dispatch.is_none() {
            continue;
        }
        add_resolved_dispatch_output(target, connection)?;
    }
    Ok(())
}

/// `DynamicComponent.add_resolved_dynamic_input`: append the input of one feed, typed by its channel.
pub fn add_resolved_dynamic_input(target: &mut ComponentProxy, connection: &ResolvedDynamicConnection) {
    let label = connection.aggregator_input_name();
    target.inputs.push(InputPort {
        field_name: label,
        load_type: connection.channel.load_type.clone(),
        unit: connection.channel.unit.clone(),
    });
}

/// `DynamicComponent.add_resolved_dispatch_output`: append the output of one feed's dispatch block and its signal.
///
/// # Errors
/// A `ValueError` refusal if the connection carries no dispatch block or derives no output name.
pub fn add_resolved_dispatch_output(
    target: &mut ComponentProxy,
    connection: &ResolvedDynamicConnection,
) -> Result<(), Refusal> {
    let (label, tags) = match (&connection.dispatch, connection.dispatch_output_name()) {
        (Some(dispatch), Some(label)) => (label, dispatch.tags.clone()),
        _ => {
            return Err(Refusal::value_error(format!(
                "The resolved connection {} has no dispatch output to create.",
                connection.describe()
            )))
        }
    };
    target.outputs.push(OutputPort {
        field_name: label.clone(),
        load_type: connection.channel.load_type.clone(),
        unit: connection.channel.unit.clone(),
        source_component_class: None,
    });
    target.my_component_outputs.push(PublishedSignalEntry {
        source_output_field_name: label,
        source_tags: tags,
        source_weight: connection.weight,
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config_channels::{ConnectionTag, DispatchRule, DynamicConnectionChannel, ResolvedDispatch};
    use std::collections::{BTreeMap, BTreeSet};

    /// One feed grows one input and one dispatch output; a measured feed grows only its input.
    #[test]
    fn a_dispatch_block_grows_a_second_port() {
        let channel = DynamicConnectionChannel {
            key: String::from("storage"),
            tags: BTreeSet::new(),
            load_type: String::from("ELECTRICITY"),
            unit: String::from("WATT"),
            dispatch: DispatchRule::Required,
            dispatch_tags: BTreeSet::new(),
        };
        let connection = ResolvedDynamicConnection {
            source_name: String::from("battery-east"),
            source_output: String::from("AcBatteryPowerUsed"),
            target_name: String::from("ems"),
            component_type: None,
            flow_tags: vec![],
            weight: 6,
            channel,
            origin: String::from("the feed"),
            dispatch: Some(ResolvedDispatch {
                target_input: None,
                tags: vec![ConnectionTag::flow_tag("ELECTRICITY_TARGET")],
            }),
        };
        let mut target = ComponentProxy {
            file_name: String::from("ems"),
            component_name: String::from("EmsRuntime"),
            class_name: String::from("Ems"),
            full_class_name: String::from("hisim.Ems"),
            kind: String::from("L2ControllerComponent"),
            inputs: vec![],
            outputs: vec![],
            default_connections: BTreeMap::new(),
            declared_feeds: BTreeMap::new(),
            my_component_outputs: vec![],
            channels: vec![],
        };
        resolve_dynamic_connections(&mut target, std::slice::from_ref(&connection)).expect("grown");
        assert_eq!(target.inputs[0].field_name, "AcBatteryPowerUsedFrombattery_east");
        assert_eq!(target.outputs[0].field_name, "DispatchForbattery_east_AcBatteryPowerUsed");
        assert_eq!(target.outputs[0].source_component_class, None);
        assert_eq!(target.my_component_outputs[0].source_weight, 6);
        let mut measured = connection.clone();
        measured.dispatch = None;
        let mut other = target.clone();
        other.outputs.clear();
        other.my_component_outputs.clear();
        resolve_dynamic_connections(&mut other, std::slice::from_ref(&measured)).expect("grown");
        assert_eq!(other.outputs.len(), 0);
        assert_eq!(other.my_component_outputs.len(), 0);
    }
}
