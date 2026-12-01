//! `Battery.__init__`'s declaration (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead 4fhq.72): what the
//! constructor adds to the component from its realized configuration and the run's simulation parameters alone.
//!
//! Python's `__init__` adds one mandatory input (the energy manager's set point) and twelve outputs; five outputs
//! carry an `EnergyPort` and two carry `ComponentType.BATTERY` among their postprocessing flags. It registers no
//! `add_default_connections`, no dynamic feeds, no channels and no published signals: `Battery` inherits
//! `PhysicsComponent`, not `DynamicComponent`, so a wired system reads its ports by name. The installation location
//! decides which of the two released-heat outputs carries the losses in a step, not which ports exist, and the step
//! length decides no port, so every configuration declares the same ports.
//!
//! A declaration is given only after the constructor's checks: the two sizes, the location's wire spelling, bslib's
//! system id and the charging bounds of the model it builds. Their refusals keep Python's exception classes, so a
//! configuration `Battery.__init__` refuses cannot declare a system.

use std::collections::BTreeMap;

use hisim_component::declaration::{DeclaredInput, DeclaredOutput, EnergyPortDeclaration};
use hisim_component::{Declaration, FeedRule, Fields, Refusal, SimulationParameters};

use crate::advanced_battery_bslib::{refuse_an_impossible_size, BatteryConfig, BslibChargingParameters};
use crate::bslib::{ACBatMod, CustomSizes};
use crate::loadtypes::{ComponentType, EnergyBalanceCarrier, EnergyRole, LoadType, Unit};
use crate::ports::{
    AC_BATTERY_POWER_USED, CELL_LOSS_IN_WATT, CHARGING_POWER, DC_BATTERY_POWER_USED, DISCHARGING_POWER,
    HEAT_LOSS_IN_WATT, HEAT_TO_HEATED_ZONE_IN_WATT, INVERTER_LOSS_IN_WATT, LOADING_POWER_INPUT,
    MAXIMUM_CHARGING_POWER_IN_WATT, MINIMUM_CHARGING_POWER_IN_WATT, STATE_OF_CHARGE,
    STORED_ENERGY_INCREASE_IN_WATT_HOUR,
};

/// `Battery.get_classname`: the class's `__name__`.
const CLASS_NAME: &str = "Battery";

/// `Battery.get_full_classname`: `__module__ + "." + __name__`.
const FULL_CLASS_NAME: &str = "hisim.components.advanced_battery_bslib.Battery";

/// `ComponentKinds.of(Battery).__name__`: `Battery` inherits `PhysicsComponent` and no other kind base.
const KIND: &str = "PhysicsComponent";

/// One `add_input` of `Battery.__init__`.
fn declared_input(name: &str, load_type: LoadType, unit: Unit) -> DeclaredInput {
    DeclaredInput {
        field_name: name.to_string(),
        load_type: load_type.member_name().to_string(),
        unit: unit.member_name().to_string(),
        unit_value: unit.symbol().to_string(),
        mandatory: true,
        allow_unconnected_mandatory: false,
    }
}

/// One `add_output` of `Battery.__init__`, with the port and the `ComponentType` tags it declares.
fn declared_output(
    name: &str,
    load_type: LoadType,
    unit: Unit,
    energy_port: Option<EnergyPortDeclaration>,
    component_types: &[ComponentType],
) -> DeclaredOutput {
    DeclaredOutput {
        field_name: name.to_string(),
        load_type: load_type.member_name().to_string(),
        unit: unit.member_name().to_string(),
        unit_value: unit.symbol().to_string(),
        source_component_class: None,
        energy_port,
        component_types: component_types.iter().map(|tag| tag.qualified_name().to_string()).collect(),
    }
}

/// One `EnergyPort` of `Battery.__init__`: an output's role and carrier, with no environment peer.
fn energy_port(role: EnergyRole, carrier: EnergyBalanceCarrier, negated: bool) -> Option<EnergyPortDeclaration> {
    Some(EnergyPortDeclaration {
        role: role.member_name().to_string(),
        carrier: carrier.member_name().to_string(),
        environment: None,
        negated,
    })
}

/// `Battery.__init__`'s twelve `add_output` calls, in Python's order.
fn declared_outputs() -> Vec<DeclaredOutput> {
    let electricity = LoadType::Electricity;
    let watt = Unit::Watt;
    let carrier = EnergyBalanceCarrier::Electricity;
    vec![
        declared_output(AC_BATTERY_POWER_USED, electricity, watt, None, &[ComponentType::Battery]),
        declared_output(DC_BATTERY_POWER_USED, electricity, watt, None, &[]),
        declared_output(STATE_OF_CHARGE, LoadType::Any, Unit::Any, None, &[]),
        declared_output(CHARGING_POWER, electricity, watt, energy_port(EnergyRole::Consumption, carrier, false), &[]),
        declared_output(DISCHARGING_POWER, electricity, watt, energy_port(EnergyRole::Production, carrier, true), &[]),
        declared_output(MAXIMUM_CHARGING_POWER_IN_WATT, electricity, watt, None, &[]),
        declared_output(MINIMUM_CHARGING_POWER_IN_WATT, electricity, watt, None, &[]),
        declared_output(
            STORED_ENERGY_INCREASE_IN_WATT_HOUR,
            electricity,
            Unit::WattHour,
            energy_port(EnergyRole::StoredChange, carrier, false),
            &[ComponentType::Battery],
        ),
        declared_output(INVERTER_LOSS_IN_WATT, electricity, watt, None, &[]),
        declared_output(CELL_LOSS_IN_WATT, electricity, watt, None, &[]),
        declared_output(
            HEAT_TO_HEATED_ZONE_IN_WATT,
            LoadType::Heating,
            watt,
            energy_port(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat, false),
            &[],
        ),
        declared_output(HEAT_LOSS_IN_WATT, LoadType::Heating, watt, energy_port(EnergyRole::Loss, carrier, false), &[]),
    ]
}

/// `Component::declare` for `BatteryTwin`: state the ports Python's `__init__` declares.
///
/// The configuration's fields are read with [`Fields`] and the location with its enum reader; the constructor's own
/// checks then run in `Battery.__init__`'s order, so a configuration Python refuses is refused here too. The run's
/// simulation parameters decide no port of a battery, but a whole component declares from them just as it builds
/// from them.
///
/// # Errors
/// A `ValueError` refusal for a size that is not a finite number above 0, an unknown location or system id, a bslib
/// system whose charging bounds are not finite, or a missing or mistyped configuration field.
pub fn declare(config: &Fields, _parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
    let identity = config.fields("component_id")?;
    let component_name = identity.str("name")?;
    let battery = BatteryConfig::from_fields(config)?;
    let (capacity, inverter_power) = refuse_an_impossible_size(&battery, component_name)?;
    let sizes = CustomSizes { p_inv_custom: inverter_power, e_bat_custom: capacity };
    let model = ACBatMod::from_system(&battery.system_id, &sizes)?;
    BslibChargingParameters::of_battery(&model, &battery.system_id)?;
    Ok(Declaration {
        class_name: CLASS_NAME.to_string(),
        full_class_name: FULL_CLASS_NAME.to_string(),
        kind: KIND.to_string(),
        inputs: vec![declared_input(LOADING_POWER_INPUT, LoadType::Electricity, Unit::Watt)],
        outputs: declared_outputs(),
        default_connections: BTreeMap::new(),
        default_feeds: BTreeMap::new(),
        feed_rule: FeedRule::ByClass,
        aggregator: false,
        channels: Vec::new(),
        published_signals: Vec::new(),
        carrier_check: None,
    })
}

#[cfg(test)]
mod tests {
    use hisim_component::Handover;
    use serde_json::{json, Value};

    use super::*;

    /// A real whole hand-over of a 900 s generic battery in an unheated space, as Python writes it.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The example's realized configuration and simulation parameters, the two things `declare` reads.
    fn example() -> (Fields, SimulationParameters) {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let parameters = handover.parameters().expect("a whole hand-over").clone();
        (handover.config, parameters)
    }

    /// The example's configuration with some of its realized values changed.
    fn config_with(edits: impl FnOnce(&mut Value)) -> Fields {
        let handover: Value = serde_json::from_str(EXAMPLE).expect("the example is JSON");
        let mut config = handover["config"].clone();
        edits(&mut config);
        serde_json::from_value(config).expect("a configuration object")
    }

    /// The declaration of a readable configuration, or the panic of a test that expects one.
    fn declared(config: &Fields, parameters: &SimulationParameters) -> Declaration {
        declare(config, parameters).expect("a declaration")
    }

    /// The five outputs of `Battery.__init__` that carry an `EnergyPort`.
    const PORTED_OUTPUTS: [&str; 5] = [
        CHARGING_POWER,
        DISCHARGING_POWER,
        STORED_ENERGY_INCREASE_IN_WATT_HOUR,
        HEAT_TO_HEATED_ZONE_IN_WATT,
        HEAT_LOSS_IN_WATT,
    ];

    /// The names of the outputs `Battery.i_simulate` sets, in the order `BatteryOutputs::bind` binds them.
    const STEP_OUTPUTS: [&str; 12] = [
        AC_BATTERY_POWER_USED,
        DC_BATTERY_POWER_USED,
        STATE_OF_CHARGE,
        CHARGING_POWER,
        DISCHARGING_POWER,
        MAXIMUM_CHARGING_POWER_IN_WATT,
        MINIMUM_CHARGING_POWER_IN_WATT,
        STORED_ENERGY_INCREASE_IN_WATT_HOUR,
        INVERTER_LOSS_IN_WATT,
        CELL_LOSS_IN_WATT,
        HEAT_TO_HEATED_ZONE_IN_WATT,
        HEAT_LOSS_IN_WATT,
    ];

    /// One declared output, by its Python field name.
    fn output<'a>(declaration: &'a Declaration, name: &str) -> &'a DeclaredOutput {
        declaration.outputs.iter().find(|output| output.field_name == name).expect("a declared output")
    }

    /// The set point is the one mandatory input, and every output the step sets is declared under its own name with
    /// the unit's symbol; a missing or renamed port would leave the Rust loop with a wire it cannot place.
    #[test]
    fn the_declared_ports_are_the_step_s_ports_with_their_unit_symbols() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.inputs.len(), 1, "the energy manager's set point is the only input");
        let set_point = &declaration.inputs[0];
        assert_eq!(set_point.field_name, LOADING_POWER_INPUT);
        assert_eq!(set_point.load_type, LoadType::Electricity.member_name());
        assert_eq!(set_point.unit, Unit::Watt.member_name());
        assert_eq!(set_point.unit_value, Unit::Watt.symbol());
        assert!(set_point.mandatory);
        assert!(!set_point.allow_unconnected_mandatory);

        let names: Vec<&str> = declaration.outputs.iter().map(|output| output.field_name.as_str()).collect();
        assert_eq!(names, STEP_OUTPUTS, "the declaration keeps Python's order");
        for port in &declaration.outputs {
            let symbol = [Unit::Watt, Unit::WattHour, Unit::Any]
                .into_iter()
                .find(|unit| unit.member_name() == port.unit)
                .map(Unit::symbol);
            assert_eq!(Some(port.unit_value.as_str()), symbol, "{} names its unit's symbol", port.field_name);
            assert!(port.source_component_class.is_none(), "no output stands for a dynamic participant");
        }
    }

    /// The five outputs that carry an energy quantity declare its role and carrier; the outputs that only report a
    /// state, a limit or a loss declare no port, and only the two postprocessing outputs carry the battery's type.
    #[test]
    fn only_the_energy_flows_declare_a_port_and_only_the_flagged_outputs_a_component_type() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        let port = |name: &str, role: EnergyRole, carrier: EnergyBalanceCarrier, negated: bool| {
            let expected = energy_port(role, carrier, negated);
            assert_eq!(output(&declaration, name).energy_port, expected, "{name} declares its quantity's port");
        };
        port(CHARGING_POWER, EnergyRole::Consumption, EnergyBalanceCarrier::Electricity, false);
        port(DISCHARGING_POWER, EnergyRole::Production, EnergyBalanceCarrier::Electricity, true);
        port(STORED_ENERGY_INCREASE_IN_WATT_HOUR, EnergyRole::StoredChange, EnergyBalanceCarrier::Electricity, false);
        port(HEAT_TO_HEATED_ZONE_IN_WATT, EnergyRole::Production, EnergyBalanceCarrier::RoomHeat, false);
        port(HEAT_LOSS_IN_WATT, EnergyRole::Loss, EnergyBalanceCarrier::Electricity, false);
        for name in STEP_OUTPUTS.into_iter().filter(|name| !PORTED_OUTPUTS.contains(name)) {
            assert!(output(&declaration, name).energy_port.is_none(), "{name} declares no port");
        }
        for name in STEP_OUTPUTS {
            let expected = if [AC_BATTERY_POWER_USED, STORED_ENERGY_INCREASE_IN_WATT_HOUR].contains(&name) {
                vec![ComponentType::Battery.qualified_name().to_string()]
            } else {
                Vec::new()
            };
            assert_eq!(output(&declaration, name).component_types, expected, "{name} keeps its postprocessing flags");
        }
    }

    /// `Battery` is a physics component, not an aggregator: it registers no static default connection and no feed,
    /// so a wiring planner has nothing to grow on it and the by-class rule reads nothing from any participant.
    #[test]
    fn a_physics_component_registers_no_default_wiring_or_channels() {
        let (config, parameters) = example();
        let declaration = declared(&config, &parameters);
        assert_eq!(declaration.class_name, CLASS_NAME);
        assert_eq!(declaration.full_class_name, FULL_CLASS_NAME);
        assert_eq!(declaration.kind, KIND);
        assert!(declaration.default_connections.is_empty());
        assert!(declaration.default_feeds.is_empty());
        assert_eq!(declaration.feed_rule, FeedRule::ByClass);
        assert!(!declaration.aggregator);
        assert!(declaration.channels.is_empty());
        assert!(declaration.published_signals.is_empty());
        assert!(declaration.carrier_check.is_none());
        assert!(declaration.feeds_from(&declaration, true).is_empty(), "the empty registry is read even from itself");
    }

    /// The location decides which heat output carries the losses, not which ports exist, and neither the run's step
    /// length nor the size of the device changes a declaration.
    #[test]
    fn no_configuration_or_resolution_changes_the_ports() {
        let (config, parameters) = example();
        let baseline = declared(&config, &parameters);
        for location in ["heated_zone", "HEATED_ZONE", "unheated_space", "UNHEATED_SPACE", "outdoors", "OUTDOORS"] {
            let config = config_with(|value| value["installation_location"] = json!(location));
            assert_eq!(declared(&config, &parameters), baseline, "{location} declares the same ports");
        }
        let bigger = config_with(|value| {
            value["custom_battery_capacity_generic_in_kilowatt_hour"] = json!(20.0);
            value["custom_pv_inverter_power_generic_in_watt"] = json!(10000.0);
            value["system_id"] = json!("S2");
        });
        assert_eq!(declared(&bigger, &parameters), baseline, "another bslib system declares the same ports");
        let mut shorter = parameters.clone();
        shorter.seconds_per_timestep = 60;
        shorter.timesteps *= 15;
        assert_eq!(declared(&config, &shorter), baseline, "a 60 s run declares the same ports");
    }

    /// Every check `Battery.__init__` makes before it adds a port refuses with Python's `ValueError`: a size that is
    /// not finite and above 0, an unknown location, an unknown bslib system, a system with non-finite charging
    /// bounds and a missing configuration field.
    #[test]
    fn a_configuration_python_refuses_is_refused_with_its_exception_class() {
        let (_, parameters) = example();
        let mut refused = Vec::new();
        for (field, value) in [
            ("custom_battery_capacity_generic_in_kilowatt_hour", json!(0.0)),
            ("custom_battery_capacity_generic_in_kilowatt_hour", json!(-1.0)),
            ("custom_battery_capacity_generic_in_kilowatt_hour", Value::Null),
            ("custom_pv_inverter_power_generic_in_watt", json!(0.0)),
            ("custom_pv_inverter_power_generic_in_watt", json!(-5.0)),
        ] {
            refused.push(config_with(|config| config[field] = value));
        }
        refused.push(config_with(|config| config["installation_location"] = json!("cellar")));
        refused.push(config_with(|config| config["system_id"] = json!("NO_SUCH_SYSTEM")));
        refused.push(config_with(|config| config["system_id"] = json!("S3")));
        refused.push(config_with(|config| {
            config.as_object_mut().expect("an object").remove("system_id");
        }));
        for config in &refused {
            let error = declare(config, &parameters).expect_err("a refused configuration");
            assert_eq!(error.class_name, "ValueError", "{error}");
        }
    }

    /// A size refusal names the configuration's own component identity, as `Battery.refuse_an_impossible_size`
    /// writes it from `config.component_id.name`.
    #[test]
    fn a_size_refusal_names_the_configured_identity_and_field() {
        let (_, parameters) = example();
        let config = config_with(|config| {
            config["component_id"]["name"] = json!("BatteryEast");
            config["custom_battery_capacity_generic_in_kilowatt_hour"] = json!(0.0);
        });
        let error = declare(&config, &parameters).expect_err("a refused size");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.starts_with("BatteryEast: the bslib battery's custom_battery_capacity_"), "{error}");
    }
}
