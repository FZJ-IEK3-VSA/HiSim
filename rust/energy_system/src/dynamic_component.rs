//! `hisim/dynamic_component.py`: `DynamicComponent.resolve_dynamic_connections`, the growth of an aggregator's ports.
//!
//! One input per resolved feed and one output per dispatch block, named by the format's derived templates. The
//! proxy of the constructed system first runs the gas and fuel meters' `ComponentProxy.check_carriers`, which
//! raises a `ValueError` on the first feed of a carrier the meter does not price; the resolver records that as
//! `EF-30`.

use hisim_component::Refusal;

use crate::config_channels::ResolvedDynamicConnection;
use crate::constructed_system::{ComponentProxy, GrownInput, InputPort, OutputPort, PublishedSignalEntry};

/// `DynamicComponent.resolve_dynamic_connections`: check the carriers, then grow the ports of a resolved batch.
///
/// # Errors
/// A `ValueError` refusal with the meter's own message when a feed carries another carrier.
pub fn resolve_dynamic_connections(
    target: &mut ComponentProxy,
    connections: &[ResolvedDynamicConnection],
) -> Result<(), Refusal> {
    target.check_carriers(connections)?;
    for connection in connections {
        add_resolved_dynamic_input(target, connection);
        if connection.dispatch_output_name().is_none() || connection.dispatch.is_none() {
            continue;
        }
        add_resolved_dispatch_output(target, connection)?;
    }
    Ok(())
}

/// `DynamicComponent.add_resolved_dynamic_input`: append the mandatory input of one feed, typed by its channel, and
/// record it as `my_component_inputs` does.
pub fn add_resolved_dynamic_input(target: &mut ComponentProxy, connection: &ResolvedDynamicConnection) {
    let label = connection.aggregator_input_name();
    target.my_component_inputs.push(GrownInput {
        field_name: label.clone(),
        source_output: connection.source_output.clone(),
        tags: connection.tags(),
        weight: connection.weight,
    });
    target.inputs.push(InputPort {
        field_name: label,
        load_type: connection.channel.load_type.clone(),
        unit: connection.channel.unit.clone(),
        unit_value: connection.channel.unit_value.clone(),
        mandatory: true,
        allow_unconnected_mandatory: false,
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
        unit_value: connection.channel.unit_value.clone(),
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
    use crate::constructed_system::CarrierCheck;
    use std::collections::{BTreeMap, BTreeSet};

    /// One resolved feed on a dispatching electricity channel, with an electricity source port.
    fn resolved_connection() -> ResolvedDynamicConnection {
        ResolvedDynamicConnection {
            source_name: String::from("battery-east"),
            source_output: String::from("AcBatteryPowerUsed"),
            source_port: OutputPort {
                field_name: String::from("AcBatteryPowerUsed"),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
                unit_value: String::from("W"),
                source_component_class: None,
            },
            target_name: String::from("ems"),
            component_type: None,
            flow_tags: vec![],
            weight: 6,
            channel: DynamicConnectionChannel {
                key: String::from("storage"),
                tags: BTreeSet::new(),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
                unit_value: String::from("W"),
                dispatch: DispatchRule::Required,
                dispatch_tags: BTreeSet::new(),
            },
            origin: String::from("the feed"),
            dispatch: Some(ResolvedDispatch {
                target_input: None,
                tags: vec![ConnectionTag::flow_tag("ELECTRICITY_TARGET")],
            }),
        }
    }

    /// An empty aggregator proxy with the fields the growth reads.
    fn proxy(carrier_check: Option<CarrierCheck>) -> ComponentProxy {
        ComponentProxy {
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
            my_component_inputs: Vec::new(),
            channels: vec![],
            carrier_check,
        }
    }

    /// One feed grows one input and one dispatch output; a measured feed grows only its input.
    #[test]
    fn a_dispatch_block_grows_a_second_port() {
        let connection = resolved_connection();
        let mut target = proxy(None);
        resolve_dynamic_connections(&mut target, std::slice::from_ref(&connection)).expect("grown");
        assert_eq!(target.inputs[0].field_name, "AcBatteryPowerUsedFrombattery_east");
        assert!(target.inputs[0].mandatory && !target.inputs[0].allow_unconnected_mandatory);
        assert_eq!(target.outputs[0].field_name, "DispatchForbattery_east_AcBatteryPowerUsed");
        assert_eq!(target.outputs[0].unit_value, "W");
        assert_eq!(target.outputs[0].source_component_class, None);
        assert_eq!(target.my_component_outputs[0].source_weight, 6);
        let mut measured = connection.clone();
        measured.dispatch = None;
        let mut other = proxy(None);
        resolve_dynamic_connections(&mut other, std::slice::from_ref(&measured)).expect("grown");
        assert_eq!(other.outputs.len(), 0);
        assert_eq!(other.my_component_outputs.len(), 0);
    }

    /// A meter configured for gas refuses an electricity feed before it grows any port.
    #[test]
    fn a_meter_refuses_another_carrier_before_growing_a_port() {
        let check = CarrierCheck {
            parameter: String::from("gas_loadtype"),
            configured: String::from("GAS"),
            also_accepted: vec![],
        };
        let mut target = proxy(Some(check));
        let refusal = resolve_dynamic_connections(&mut target, &[resolved_connection()]).expect_err("another carrier");
        assert_eq!(
            refusal.message,
            "the feed 'battery-east.AcBatteryPowerUsed' carries 'ELECTRICITY', but this meter is configured to measure and price 'GAS' (gas_loadtype); configure the meter for the carrier it meters, or feed it the matching source."
        );
        assert!(target.inputs.is_empty());
    }
}
