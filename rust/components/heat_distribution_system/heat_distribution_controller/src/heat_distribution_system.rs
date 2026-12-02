//! `hisim/components/heat_distribution_system.py`: the whole heat distribution controller, construction and step.
//!
//! [`HeatDistributionControllerTwin::from_handover`] does what Python's `__init__` and `i_prepare_simulation` do from
//! the component's interface alone: [`HeatDistributionControllerConfig`] reads the realized configuration with
//! [`Fields`], [`HeatDistributionControllerInformation`] derives the emitter circuit's mass flow as the configuration
//! class's sizing fact does, `Controller::initial_state` builds the closed valve, and the ports and the part-load
//! control are declared from the wiring. `i_prepare_simulation` is Python's `pass`. The initial state, whether the
//! run is above the part-load threshold and the actual-ratio input's full name are derived here, not read from a
//! prepared snapshot.
//!
//! One unforced pass decides the valve's mode from the building's theoretical demand, then the state it publishes:
//! 1 heating in season, -1 cooling, 0 for a shut valve or a valve open for heating out of season. A forced pass
//! republishes the last unforced pass's state. [`HeatDistributionControllerTwin`] holds the configuration and ports;
//! its whole memory lives in [`ExplicitStateController`](hisim_component::ExplicitStateController).
//!
//! [`publish`](Controller::publish) writes `State` and then the requested ratio: 1 while cooling, 0 while shut, and
//! otherwise the largest fraction of the step that keeps the buffer's end temperature at or above the room's
//! start-of-step temperature. Python is the master: every comparison keeps its spelling, so a NaN demand leaves an
//! open valve open and a closed valve closed, and the ratio keeps Python's `min`/`max` and order of operations.

use hisim_component::loadtypes::LoadTypes;
use hisim_component::state::StateField;
use hisim_component::{
    Component, Controller, Declaration, ExplicitStateController, Fields, Handover, Kind, Outputs, Refusal,
    SimulationParameters, StateValue, Step, WireEnum,
};
use hisim_config::{FactValues, RunPaths, SizingContext};
use hisim_postprocessing::{CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, OpexCostDataClass};
use serde_json::Value;

use crate::configuration::PhysicsConfig;
use crate::heating_curve::{EmitterDesign, HeatDistributionSystemType};
use crate::part_load::{StartOfStepPartLoadControl, WHOLE_STEP_RATIO};
use crate::ports::{ControllerInputs, ControllerOutputs};

/// `HeatDistributionControllerConfig.component_id`: the configuration's structured identity.
pub const COMPONENT_ID_FIELD: &str = "component_id";
/// `HeatDistributionControllerConfig.heating_system`: the emitter the water circuit feeds.
pub const HEATING_SYSTEM_FIELD: &str = "heating_system";
/// `HeatDistributionControllerConfig.heating_load_of_building_in_watt`: its one sized field, in W.
pub const HEATING_LOAD_FIELD: &str = "heating_load_of_building_in_watt";
/// `HeatDistributionControllerConfig.cooling_enabled`: whether a negative demand may open the valve for cooling.
pub const COOLING_ENABLED_FIELD: &str = "cooling_enabled";

/// The heating-season input above which a valve open for heating publishes 1.
pub const HEATING_SEASON_THRESHOLD: f64 = 0.5;
/// The published `State` of a valve open for cooling.
pub const COOLING_STATE: i64 = -1;
/// The published `State` of a shut valve, or one open for heating outside the heating season.
pub const CLOSED_STATE: i64 = 0;
/// The published `State` of a valve open for heating in the heating season.
pub const HEATING_STATE: i64 = 1;

hisim_component::python_enum! {
    /// `HeatDistributionValveMode`: the modes of the valve, with the strings Python's str enum holds.
    pub enum HeatDistributionValveMode = "HeatDistributionValveMode" {
        Off = ("OFF", "off", ["OFF", "off"]),
        Heating = ("HEATING", "heating", ["HEATING", "heating"]),
        Cooling = ("COOLING", "cooling", ["COOLING", "cooling"]),
    }
}

impl HeatDistributionValveMode {
    /// Python's `HeatDistributionValveMode.OFF`.
    pub const OFF: Self = Self::Off;
    /// Python's `HeatDistributionValveMode.HEATING`.
    pub const HEATING: Self = Self::Heating;
    /// Python's `HeatDistributionValveMode.COOLING`.
    pub const COOLING: Self = Self::Cooling;

    /// A snapshot's string as the mode it stands for: a Python str enum's value, not its member name.
    pub fn from_value(value: &str) -> Option<Self> {
        Self::MEMBERS.iter().copied().find(|member| member.python_value() == value)
    }
}

impl StateField for HeatDistributionValveMode {
    const KIND: Kind = Kind::Str;

    fn to_state_value(self) -> StateValue {
        StateValue::Str(self.value().to_string())
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Str(text) => Self::from_value(text).ok_or_else(|| {
                Refusal::value_error(format!(
                    "The state value {path} should be a HeatDistributionValveMode, got {text:?}."
                ))
            }),
            other => Err(Refusal::value_error(format!("The state value {path} should be a str, got {other:?}."))),
        }
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        let text = value.as_str().ok_or_else(|| {
            Refusal::value_error(format!("The snapshot's {path} should be a valve mode string, got {value}."))
        })?;
        Self::from_value(text).ok_or_else(|| {
            Refusal::value_error(format!("The snapshot's {path} should be a valve mode string, got {text:?}."))
        })
    }
}

hisim_component::state_record! {
    /// `HeatDistributionControllerState`: the controller's whole memory, a `NamedTuple` in Python.
    pub struct HeatDistributionControllerState {
        /// The valve's mode: closed, open for heating or open for cooling, as a Python str.
        valve_mode: HeatDistributionValveMode,
        /// The published `State`: 1 heating, -1 cooling, 0 shut or heating out of season.
        state: i64,
    }
}

/// `HeatDistributionControllerConfig`: the three realized fields of the configuration class.
///
/// `component_id` belongs to the configuration reader, which decoded and validated it before the hand-over was
/// written; the component reads its name from the hand-over's `component_name`. The one sized field is resolved, so
/// the heating load is a number (a strict-JSON `null` is a NaN) and the emitter is one of the enum's spellings.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatDistributionControllerConfig {
    /// `heating_system`: the emitter the water circuit feeds.
    pub heating_system: HeatDistributionSystemType,
    /// `heating_load_of_building_in_watt`: the resolved heating load of the building, in W.
    pub heating_load_of_building_in_watt: f64,
    /// `cooling_enabled`: whether a negative demand may open the valve for cooling.
    pub cooling_enabled: bool,
}

impl HeatDistributionControllerConfig {
    /// `HeatDistributionControllerConfig.sizing_facts`: the emitter circuit's mass flow, emitter and cooling flag.
    ///
    /// Reuses [`HeatDistributionControllerInformation`], the same derivation the component's step uses.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field, or a `ZeroDivisionError` for an emitter whose
    /// design lift is zero.
    pub fn sizing_facts(fields: &Fields, _ctx: &SizingContext, _paths: &RunPaths) -> Result<FactValues, Refusal> {
        let config = Self::from_fields(fields)?;
        let information = HeatDistributionControllerInformation::new(&config)?;
        Ok(vec![
            (
                String::from("water_mass_flow_rate_in_kg_per_second"),
                Value::from(information.water_mass_flow_rate_in_kg_per_second),
            ),
            (String::from("heat_distribution_system_type"), Value::String(String::from(config.heating_system.value()))),
            (String::from("heat_distribution_cooling_enabled"), Value::Bool(config.cooling_enabled)),
        ])
    }

    /// Read the realized configuration in the dataclass's field order, each field as the type it declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field, or for a heating system the enum has no member of.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            heating_system: fields.wire_enum::<HeatDistributionSystemType>(HEATING_SYSTEM_FIELD)?,
            heating_load_of_building_in_watt: fields.f64_or_nan(HEATING_LOAD_FIELD)?,
            cooling_enabled: fields.bool(COOLING_ENABLED_FIELD)?,
        })
    }
}

/// `HeatDistributionControllerInformation`: the emitter type and the mass flow its sizing fact contributes.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatDistributionControllerInformation {
    /// `heat_distribution_system_type`: the configuration's emitter type.
    pub heat_distribution_system_type: HeatDistributionSystemType,
    /// `water_mass_flow_rate_in_kg_per_second`: the flow that carries the heating load at the design lift, in kg/s.
    pub water_mass_flow_rate_in_kg_per_second: f64,
}

impl HeatDistributionControllerInformation {
    /// `HeatDistributionControllerInformation.__init__`: derive the emitter's design point and the mass flow.
    ///
    /// `sizing_facts` builds this information from a resolved configuration and contributes the mass flow, the
    /// emitter type and `cooling_enabled` to the components around it; the controller's step reads only the last.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal if an emitter's design lift is zero, where Python's float division raises.
    pub fn new(config: &HeatDistributionControllerConfig) -> Result<Self, Refusal> {
        let emitter_design = EmitterDesign::for_type(config.heating_system);
        Ok(Self {
            heat_distribution_system_type: config.heating_system,
            water_mass_flow_rate_in_kg_per_second: Self::water_mass_flow_rate_for(
                config.heating_load_of_building_in_watt,
                &emitter_design,
            )?,
        })
    }

    /// `water_mass_flow_rate_for`: the flow that carries the heating load at the emitter's design temperature lift.
    ///
    /// For example, 7000 W through a floor heating designed for 35/28 °C (7 K) needs 7000 / (4180 x 7) kg/s. The
    /// multiplication of the specific heat capacity by the lift stays in Python's order inside the divisor.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal for a divisor of zero, where Python's float division raises.
    pub fn water_mass_flow_rate_for(heating_load_in_watt: f64, emitter_design: &EmitterDesign) -> Result<f64, Refusal> {
        let specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin =
            PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water)?
                .specific_heat_capacity_in_joule_per_kg_per_kelvin;
        let lift_in_kelvin =
            emitter_design.maximal_supply_temperature_in_celsius - emitter_design.maximal_return_temperature_in_celsius;
        let divisor_in_joule_per_kg = specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin * lift_in_kelvin;
        if divisor_in_joule_per_kg == 0.0 {
            return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
        }
        Ok(heating_load_in_watt / divisor_in_joule_per_kg)
    }
}

/// `HeatDistributionController`: the controller's configuration, ports and part-load control.
#[derive(Debug)]
pub struct HeatDistributionController {
    /// `hsd_controller_config` (and `config`): the realized configuration the step reads `cooling_enabled` from.
    pub config: HeatDistributionControllerConfig,
    /// The emitter circuit's facts derived from that configuration.
    pub information: HeatDistributionControllerInformation,
    /// The controller's own inputs.
    inputs: ControllerInputs,
    /// The controller's own output.
    outputs: ControllerOutputs,
    /// `part_load`: the part of the controller that commands the circuit's fraction.
    pub part_load: StartOfStepPartLoadControl,
}

impl HeatDistributionController {
    /// `HeatDistributionController.__init__`: hold the configuration, derive its facts and declare the ports.
    ///
    /// Python calls `initial_state` from `ExplicitStateController.__init__` before it declares any port and leaves
    /// `i_prepare_simulation` empty; [`HeatDistributionControllerTwin::from_handover`] builds both references from
    /// that initial state. The original component name and the input's field name give the actual-ratio input its
    /// full name, as `ComponentInput` does.
    ///
    /// # Errors
    /// A `ValueError` refusal if a configuration field, the simulation parameters or a port is missing or of the
    /// wrong type, or a `ZeroDivisionError` for an emitter whose design lift is zero.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = HeatDistributionControllerConfig::from_fields(&handover.config)?;
        let information = HeatDistributionControllerInformation::new(&config)?;
        let inputs = ControllerInputs::bind(handover)?;
        let part_load = StartOfStepPartLoadControl::from_handover(handover, parameters)?;
        let outputs = ControllerOutputs::bind(handover)?;
        Ok(Self { config, information, inputs, outputs, part_load })
    }

    /// `next_valve_mode`: return the valve's mode for this pass, from its mode, the demand and the cooling option.
    ///
    /// An open valve closes on a demand of exactly 0 (both signs of zero), and otherwise stays in its mode. A closed
    /// valve opens for heating above 0 W and for cooling below 0 W where cooling is enabled. A NaN demand fails
    /// every comparison, so both modes stay as they are.
    ///
    /// # Errors
    /// A `ValueError` refusal if the valve is open for cooling although cooling is not enabled.
    pub fn next_valve_mode(
        mode: HeatDistributionValveMode,
        theoretical_thermal_building_demand_in_watt: f64,
        cooling_enabled: bool,
    ) -> Result<HeatDistributionValveMode, Refusal> {
        match mode {
            HeatDistributionValveMode::COOLING if !cooling_enabled => Err(Refusal::value_error(
                "The heat distribution valve is open for cooling, but cooling is not enabled.",
            )),
            HeatDistributionValveMode::HEATING | HeatDistributionValveMode::COOLING => {
                if theoretical_thermal_building_demand_in_watt == 0.0 {
                    Ok(HeatDistributionValveMode::OFF)
                } else {
                    Ok(mode)
                }
            }
            HeatDistributionValveMode::OFF => {
                if theoretical_thermal_building_demand_in_watt > 0.0 {
                    Ok(HeatDistributionValveMode::HEATING)
                } else if theoretical_thermal_building_demand_in_watt < 0.0 && cooling_enabled {
                    Ok(HeatDistributionValveMode::COOLING)
                } else {
                    Ok(mode)
                }
            }
        }
    }

    /// `valve_state`: return the valve's published state: 1 heating in season, -1 cooling, 0 for no flow.
    pub fn valve_state(mode: HeatDistributionValveMode, is_heating_season: bool) -> i64 {
        match mode {
            HeatDistributionValveMode::HEATING => {
                if is_heating_season {
                    HEATING_STATE
                } else {
                    CLOSED_STATE
                }
            }
            HeatDistributionValveMode::COOLING => COOLING_STATE,
            HeatDistributionValveMode::OFF => CLOSED_STATE,
        }
    }

    /// `publish_fraction`: publish the requested ratio for this pass's valve state.
    ///
    /// Cooling runs the whole step; heating uses the floor rule from this pass's buffer temperatures; a shut valve
    /// runs nothing. The room's start-of-step temperature is read even while the valve is shut, as Python passes it
    /// to `publish_lowering` before that method decides whether the device runs.
    ///
    /// # Errors
    /// A `ValueError` refusal when the floor rule reads an actual ratio outside [0, 1] or NaN.
    fn publish_fraction(&self, inputs: &[f64], outputs: &mut Outputs, state: i64) -> Result<(), Refusal> {
        if state == COOLING_STATE {
            outputs.set(self.part_load.requested_ratio, WHOLE_STEP_RATIO);
            return Ok(());
        }
        let floor_temperature_in_celsius = self.inputs.room_temperature_at_start_of_step.value(inputs);
        self.part_load.publish_lowering(inputs, outputs, state == HEATING_STATE, floor_temperature_in_celsius)?;
        Ok(())
    }
}

impl Controller for HeatDistributionController {
    type State = HeatDistributionControllerState;

    fn initial_state(&self) -> Self::State {
        HeatDistributionControllerState { valve_mode: HeatDistributionValveMode::OFF, state: CLOSED_STATE }
    }

    fn decide(&self, _step: Step, inputs: &[f64], state: &Self::State) -> Result<Self::State, Refusal> {
        let theoretical_thermal_building_demand_in_watt = self.inputs.theoretical_thermal_building_demand.value(inputs);
        let is_heating_season = self.inputs.heating_season.value(inputs) > HEATING_SEASON_THRESHOLD;
        let valve_mode = Self::next_valve_mode(
            state.valve_mode,
            theoretical_thermal_building_demand_in_watt,
            self.config.cooling_enabled,
        )?;
        Ok(HeatDistributionControllerState { valve_mode, state: Self::valve_state(valve_mode, is_heating_season) })
    }

    fn publish(&self, inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
        outputs.set(self.outputs.state, state.state as f64);
        self.publish_fraction(inputs, outputs, state.state)
    }
}

/// HiSim's heat distribution controller as a whole Rust component, built from its interface alone.
#[derive(Debug)]
pub struct HeatDistributionControllerTwin {
    /// The controller's configuration, ports, part-load control and its `decide`/`publish` laws.
    pub(crate) controller: HeatDistributionController,
    /// The explicit-state lifecycle: the two references to the controller's one state record.
    pub(crate) lifecycle: ExplicitStateController<HeatDistributionControllerState>,
    /// `my_simulation_parameters`: the run's parameters `Component.__init__` holds.
    pub(crate) parameters: SimulationParameters,
}

impl HeatDistributionControllerTwin {
    /// The run's simulation parameters the component was built with.
    pub fn simulation_parameters(&self) -> &SimulationParameters {
        &self.parameters
    }

    /// `i_prepare_simulation`: Python's method is empty, so a whole component prepares nothing after construction.
    fn i_prepare_simulation(&self) {}
}

/// `HeatDistributionController`'s post-processing methods (bead 4fhq.37.3). The Python class overrides all three:
/// `get_component_kpi_entries` answers `[]` without walking `all_outputs`, `get_cost_opex` answers
/// `OpexCostDataClass.get_default_opex_cost_data_class()` without calling `calc_maintenance_cost`, and the static
/// `get_cost_capex` answers `CapexCostDataClass.get_default_capex_cost_data_class()` without writing anything back
/// into the configuration. It does not declare `MODELS_NO_DEVICE`, so the trait's `false` stays and these three
/// overrides, rather than the deviceless defaults, answer.
impl ComponentKpis for HeatDistributionControllerTwin {
    /// `get_component_kpi_entries`: no entries of its own, whatever the run's outputs hold.
    fn get_component_kpi_entries(&self, _run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        Ok(Vec::new())
    }

    /// `get_cost_opex`: the zero default, with no load type but `ANY` and no KPI tag.
    fn get_cost_opex(&self, _run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        Ok(OpexCostDataClass::get_default_opex_cost_data_class())
    }

    /// `get_cost_capex`: the zero default, whose lifetime is one year. Python's method takes the configuration and
    /// the simulation parameters but reads neither, so the configuration is left as it was.
    fn get_cost_capex(_config: &mut Fields, _parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        Ok(CapexCostDataClass::get_default_capex_cost_data_class())
    }
}

impl Component for HeatDistributionControllerTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?.clone();
        let controller = HeatDistributionController::from_handover(handover)?;
        let lifecycle = ExplicitStateController::from_initial_state(controller.initial_state());
        let twin = Self { controller, lifecycle, parameters };
        twin.i_prepare_simulation();
        Ok(twin)
    }

    /// `HeatDistributionController.__init__`'s declaration, from the realized configuration and the run's
    /// simulation parameters alone.
    ///
    /// # Errors
    /// A `ConfigSizingError` for an unresolved sized field, a `ValueError` for a field the configuration reader
    /// cannot read, and the other refusals of Python's constructor for a configuration it refuses.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        self.lifecycle.i_simulate(&self.controller, step, inputs, outputs)
    }

    fn save_state(&mut self) {
        self.lifecycle.i_save_state();
    }

    fn restore_state(&mut self) {
        self.lifecycle.i_restore_state();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        self.lifecycle.get_state()
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.lifecycle.set_state(path, value)
    }
}

#[cfg(test)]
mod sizing_tests {
    use super::*;
    use crate::heating_curve::{EmitterDesign, HeatDistributionSystemType};

    /// The mass-flow fact is the same derivation the component's step uses, and the other two are the author's choices.
    #[test]
    fn sizing_facts_reuse_the_circuit_s_mass_flow_and_carry_the_author_s_choices() {
        let fields: Fields = serde_json::from_value(serde_json::json!({
            "heating_system": "FLOORHEATING",
            "heating_load_of_building_in_watt": 7000.0,
            "cooling_enabled": false,
        }))
        .expect("a configuration");
        let facts = HeatDistributionControllerConfig::sizing_facts(
            &fields,
            &SizingContext::default(),
            &RunPaths::new("/inputs", "/results", "/inputs/cache", "/work"),
        )
        .expect("three facts");
        let design = EmitterDesign::for_type(HeatDistributionSystemType::Floorheating);
        let expected =
            HeatDistributionControllerInformation::water_mass_flow_rate_for(7000.0, &design).expect("a flow");
        assert_eq!(facts[0].0, "water_mass_flow_rate_in_kg_per_second");
        assert_eq!(facts[0].1.as_f64(), Some(expected));
        assert_eq!(facts[1].1, Value::String(String::from("FLOORHEATING")));
        assert_eq!(facts[2].1, Value::Bool(false));
    }
}
