//! `MoreAdvancedHeatPumpHPLibControllerDHW` of
//! `hisim/components/more_advanced_heat_pump/controller_dhw.py`: the hot-water controller's step, with its state
//! record, its hysteresis (`next_state`), `decide`, `publish` and `initial_state`.
//!
//! The configuration's validation, the wiring, the preparation, the KPI and the cost code stay Python; this module
//! reads the validated fields from the hand-over. The lifecycle (`i_simulate`, `i_save_state`, `i_restore_state`)
//! lives in [`crate::explicit_state_controller`], the priority limit in [`crate::dual_circuit_system`].
//!
//! Every expression keeps Python's order of operations, in particular
//! `maximum + raise - charge_end` and `max(interval_left - seconds_per_timestep, 0.0)`.

use hisim_twin::state::StateField;
use hisim_twin::{Handover, Kind, Outputs, Refusal, StateRecord, StateValue, Step, Twin};
use serde_json::Value;

use crate::dual_circuit_system::{HotWaterPriorityLimit, HotWaterPriorityTimer, PriorityLimitRequest};
use crate::explicit_state_controller::{
    ControllerLogic, ExplicitStateController, STATE_AT_STEP_START_PREFIX, STATE_OF_LAST_FREE_PASS_PREFIX,
};
use crate::ports::{ControllerDhwInputs, ControllerDhwOutputs};

/// The prefix of the timer's three fields inside the controller's state record.
const TIMER_PREFIX: &str = "hot_water_priority_timer.";

/// A path whose presence in the hand-over means the snapshot walked both state references separately.
const LAST_FREE_PASS_CHARGE_PATH: &str = "state_of_last_free_pass.charge";

/// `MoreAdvancedHeatPumpHPLibControllerDHWConfig`: the five fields the step reads.
#[derive(Debug, Clone, Copy)]
pub struct DhwControllerConfig {
    /// The tank temperature below which a charge starts, in °C.
    pub t_min_dhw_storage_in_celsius: f64,
    /// The set temperature without the energy manager's raise, in °C.
    pub t_max_dhw_storage_in_celsius: f64,
    /// How far below the target a charge ends, in K.
    pub charge_end_below_target_in_kelvin: f64,
    /// How long a charge has priority over space heating, in s; 0 switches the limit off.
    pub maximum_hot_water_priority_time_in_seconds: f64,
    /// How long space heating has the heat pump after an interrupted charge, in s.
    pub space_heating_interval_after_hot_water_priority_in_seconds: f64,
}

impl DhwControllerConfig {
    /// Read the validated configuration from the hand-over.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field that is missing or holds no number.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = &handover.config;
        Ok(Self {
            t_min_dhw_storage_in_celsius: config.f64("t_min_dhw_storage_in_celsius")?,
            t_max_dhw_storage_in_celsius: config.f64("t_max_dhw_storage_in_celsius")?,
            charge_end_below_target_in_kelvin: config.f64("charge_end_below_target_in_kelvin")?,
            maximum_hot_water_priority_time_in_seconds: config.f64("maximum_hot_water_priority_time_in_seconds")?,
            space_heating_interval_after_hot_water_priority_in_seconds: config
                .f64("space_heating_interval_after_hot_water_priority_in_seconds")?,
        })
    }
}

/// `HeatPumpDhwState`: the hot-water states, with the signal values the controller publishes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatPumpDhwState {
    /// `OFF`: no hot-water charge.
    Off = 0,
    /// `ON`: a hot-water charge.
    On = 2,
}

impl HeatPumpDhwState {
    /// The signal value `state.commanded_charge.value` publishes, 0.0 or 2.0.
    pub fn value(self) -> f64 {
        (self as i64) as f64
    }

    /// `HeatPumpDhwState(value)`: the enum member of a snapshot's int.
    ///
    /// # Errors
    /// A `ValueError` refusal for an int that is neither 0 nor 2.
    fn from_number(value: i64, path: &str) -> Result<Self, Refusal> {
        match value {
            0 => Ok(Self::Off),
            2 => Ok(Self::On),
            other => Err(Refusal::value_error(format!("{other} is not a valid HeatPumpDhwState for {path}."))),
        }
    }
}

impl StateField for HeatPumpDhwState {
    const KIND: Kind = Kind::Int;

    fn to_state_value(self) -> StateValue {
        StateValue::Int(self as i64)
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Int(number) => Self::from_number(*number, path),
            StateValue::Float(number) if number.fract() == 0.0 => Self::from_number(*number as i64, path),
            other => Err(Refusal::value_error(format!(
                "The state value {path} should be a HeatPumpDhwState, got {other:?}."
            ))),
        }
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        Self::from_number(i64::from_json(value, path)?, path)
    }
}

/// `HeatPumpDhwControllerState`: the whole memory of the hot-water controller, one immutable record.
#[derive(Debug, Clone, PartialEq)]
pub struct HeatPumpDhwControllerState {
    /// The controller's own hysteresis decision, which stays ON through a priority interruption.
    pub charge: HeatPumpDhwState,
    /// The hot-water signal the controller commands: `charge`, or OFF on a step yielded to space heating.
    pub commanded_charge: HeatPumpDhwState,
    /// Where a charge stands against its maximum priority time.
    pub hot_water_priority_timer: HotWaterPriorityTimer,
    /// The hot-water supply temperature the charge aims at, `t_max` plus the raise, in °C.
    pub supply_temperature_set_for_dhw_in_celsius: f64,
    /// The hysteresis decision without the raise: whether the controller would charge on its own.
    pub charge_without_raise: HeatPumpDhwState,
}

/// Read one scalar field of the state record from the hand-over's attributes.
///
/// # Errors
/// A `ValueError` refusal if the path is missing or its value does not fit the field's kind.
fn state_field<T: StateField>(handover: &Handover, prefix: &str, name: &str) -> Result<T, Refusal> {
    let path = format!("{prefix}{name}");
    T::from_json(handover.attributes.value(&path)?, &path)
}

impl StateRecord for HeatPumpDhwControllerState {
    const FIELDS: &'static [(&'static str, Kind)] = &[
        ("charge", Kind::Int),
        ("commanded_charge", Kind::Int),
        ("hot_water_priority_timer.charge_time_in_seconds", Kind::Float),
        ("hot_water_priority_timer.space_heating_interval_left_in_seconds", Kind::Float),
        ("hot_water_priority_timer.charge_interrupted", Kind::Bool),
        ("supply_temperature_set_for_dhw_in_celsius", Kind::Float),
        ("charge_without_raise", Kind::Int),
    ];

    fn from_attributes(handover: &Handover, prefix: &str) -> Result<Self, Refusal> {
        handover.check_state_kinds(prefix, Self::FIELDS)?;
        let timer_prefix = format!("{prefix}{TIMER_PREFIX}");
        Ok(Self {
            charge: state_field(handover, prefix, "charge")?,
            commanded_charge: state_field(handover, prefix, "commanded_charge")?,
            hot_water_priority_timer: HotWaterPriorityTimer::from_attributes(handover, &timer_prefix)?,
            supply_temperature_set_for_dhw_in_celsius: state_field(
                handover,
                prefix,
                "supply_temperature_set_for_dhw_in_celsius",
            )?,
            charge_without_raise: state_field(handover, prefix, "charge_without_raise")?,
        })
    }

    fn push_entries(&self, prefix: &str, entries: &mut Vec<(String, StateValue)>) {
        entries.push((format!("{prefix}charge"), self.charge.to_state_value()));
        entries.push((format!("{prefix}commanded_charge"), self.commanded_charge.to_state_value()));
        self.hot_water_priority_timer.push_entries(&format!("{prefix}{TIMER_PREFIX}"), entries);
        entries.push((
            format!("{prefix}supply_temperature_set_for_dhw_in_celsius"),
            self.supply_temperature_set_for_dhw_in_celsius.to_state_value(),
        ));
        entries.push((format!("{prefix}charge_without_raise"), self.charge_without_raise.to_state_value()));
    }

    fn set_field(&mut self, name: &str, value: &StateValue, path: &str) -> Result<bool, Refusal> {
        if let Some(timer_field) = name.strip_prefix(TIMER_PREFIX) {
            return self.hot_water_priority_timer.set_field(timer_field, value, path);
        }
        match name {
            "charge" => self.charge = HeatPumpDhwState::from_state_value(value, path)?,
            "commanded_charge" => self.commanded_charge = HeatPumpDhwState::from_state_value(value, path)?,
            "supply_temperature_set_for_dhw_in_celsius" => {
                self.supply_temperature_set_for_dhw_in_celsius = f64::from_state_value(value, path)?;
            }
            "charge_without_raise" => {
                self.charge_without_raise = HeatPumpDhwState::from_state_value(value, path)?;
            }
            _ => return Ok(false),
        }
        Ok(true)
    }
}

/// The keyword-only values of `next_state`.
#[derive(Debug, Clone, Copy)]
pub struct NextStateRequest {
    /// The state before the decision.
    pub state: HeatPumpDhwState,
    /// The tank's start-of-step temperature, in °C.
    pub storage_temperature_in_celsius: f64,
    /// The energy manager's raise of the set temperature, in K.
    pub raise_in_kelvin: f64,
    /// The tank temperature below which a charge starts, in °C.
    pub minimum_temperature_in_celsius: f64,
    /// The set temperature without a raise, in °C.
    pub maximum_temperature_in_celsius: f64,
    /// How far below the target a charge ends, in K.
    pub charge_end_below_target_in_kelvin: f64,
}

/// `MoreAdvancedHeatPumpHPLibControllerDHW`: the configuration, the step length and the ports `decide` and `publish`
/// read, with no memory of its own.
#[derive(Debug, Clone, Copy)]
pub struct HeatPumpDhwController {
    /// The validated configuration fields the step reads.
    pub config: DhwControllerConfig,
    /// `my_simulation_parameters.seconds_per_timestep`, in s, as the float the timer's arithmetic uses.
    pub seconds_per_timestep: f64,
    /// The controller's three inputs, bound to their positions.
    pub inputs: ControllerDhwInputs,
    /// The controller's three outputs, bound to their positions.
    pub outputs: ControllerDhwOutputs,
}

impl HeatPumpDhwController {
    /// `initial_state`: no charge, an idle priority timer and `t_max` as the set temperature, in °C.
    pub fn initial_state(&self) -> HeatPumpDhwControllerState {
        HeatPumpDhwControllerState {
            charge: HeatPumpDhwState::Off,
            commanded_charge: HeatPumpDhwState::Off,
            hot_water_priority_timer: HotWaterPriorityTimer::idle(),
            supply_temperature_set_for_dhw_in_celsius: self.config.t_max_dhw_storage_in_celsius,
            charge_without_raise: HeatPumpDhwState::Off,
        }
    }

    /// Return the hot-water state after one decision on the tank's start-of-step temperature.
    ///
    /// The transitions are applied in Python's order, the last that applies winning: below `t_min` ON; at or above
    /// `t_max + raise - charge_end` OFF; with a raise above 0 and below `t_max - charge_end` ON; else the old state.
    pub fn next_state(request: &NextStateRequest) -> HeatPumpDhwState {
        let mut next_state = request.state;
        if request.storage_temperature_in_celsius < request.minimum_temperature_in_celsius {
            next_state = HeatPumpDhwState::On;
        }
        if request.storage_temperature_in_celsius
            >= request.maximum_temperature_in_celsius + request.raise_in_kelvin
                - request.charge_end_below_target_in_kelvin
        {
            next_state = HeatPumpDhwState::Off;
        }
        if request.raise_in_kelvin > 0.0
            && request.storage_temperature_in_celsius
                < request.maximum_temperature_in_celsius - request.charge_end_below_target_in_kelvin
        {
            next_state = HeatPumpDhwState::On;
        }
        next_state
    }
}

impl ControllerLogic<HeatPumpDhwControllerState> for HeatPumpDhwController {
    fn decide(&self, _step: Step, inputs: &[f64], state: &HeatPumpDhwControllerState) -> HeatPumpDhwControllerState {
        let raise_in_kelvin = self.inputs.storage_temperature_modifier.value(inputs);
        let storage_temperature_in_celsius = self.inputs.water_temperature_input.value(inputs);
        let charge = Self::next_state(&NextStateRequest {
            state: state.charge,
            storage_temperature_in_celsius,
            raise_in_kelvin,
            minimum_temperature_in_celsius: self.config.t_min_dhw_storage_in_celsius,
            maximum_temperature_in_celsius: self.config.t_max_dhw_storage_in_celsius,
            charge_end_below_target_in_kelvin: self.config.charge_end_below_target_in_kelvin,
        });
        let charge_without_raise = Self::next_state(&NextStateRequest {
            state: state.charge_without_raise,
            storage_temperature_in_celsius,
            raise_in_kelvin: 0.0,
            minimum_temperature_in_celsius: self.config.t_min_dhw_storage_in_celsius,
            maximum_temperature_in_celsius: self.config.t_max_dhw_storage_in_celsius,
            charge_end_below_target_in_kelvin: self.config.charge_end_below_target_in_kelvin,
        });
        let (charges, timer) = HotWaterPriorityLimit::decide(&PriorityLimitRequest {
            timer: state.hot_water_priority_timer,
            charge_requested: charge == HeatPumpDhwState::On,
            space_heating_requested: self.inputs.space_heating_state.value(inputs) == 1.0,
            maximum_priority_time_in_seconds: self.config.maximum_hot_water_priority_time_in_seconds,
            space_heating_interval_in_seconds: self.config.space_heating_interval_after_hot_water_priority_in_seconds,
            seconds_per_timestep: self.seconds_per_timestep,
        });
        HeatPumpDhwControllerState {
            charge,
            commanded_charge: if charges { charge } else { HeatPumpDhwState::Off },
            hot_water_priority_timer: timer,
            supply_temperature_set_for_dhw_in_celsius: self.config.t_max_dhw_storage_in_celsius + raise_in_kelvin,
            charge_without_raise,
        }
    }

    fn publish(&self, outputs: &mut Outputs, state: &HeatPumpDhwControllerState) {
        outputs.set(self.outputs.state_dhw, state.commanded_charge.value());
        outputs.set(
            self.outputs.supply_temperature_set_for_dhw_in_celsius,
            state.supply_temperature_set_for_dhw_in_celsius,
        );
        let charges_on_its_own =
            state.commanded_charge == HeatPumpDhwState::On && state.charge_without_raise == HeatPumpDhwState::On;
        outputs.set(self.outputs.charges_without_raise, if charges_on_its_own { 1.0 } else { 0.0 });
    }
}

/// The hot-water controller's Rust twin: the controller's rule and the explicit-state lifecycle it runs under.
#[derive(Debug, Clone)]
pub struct HeatPumpControllerDhwTwin {
    /// `MoreAdvancedHeatPumpHPLibControllerDHW`: its configuration, step length and ports.
    controller: HeatPumpDhwController,
    /// `ExplicitStateController`: the two references to its one state record.
    state: ExplicitStateController<HeatPumpDhwControllerState>,
}

impl Twin for HeatPumpControllerDhwTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let controller = HeatPumpDhwController {
            config: DhwControllerConfig::from_handover(handover)?,
            seconds_per_timestep: handover.seconds_per_timestep as f64,
            inputs: ControllerDhwInputs::bind(handover)?,
            outputs: ControllerDhwOutputs::bind(handover)?,
        };
        let mut state = ExplicitStateController::new(controller.initial_state());
        // The attributes are the component's snapshot after __init__. Both references point at one record then, so
        // the snapshot names only state_at_step_start.*; a snapshot taken later names both separately.
        state.state_at_step_start = HeatPumpDhwControllerState::from_attributes(handover, STATE_AT_STEP_START_PREFIX)?;
        if handover.attributes.contains(LAST_FREE_PASS_CHARGE_PATH) {
            state.state_of_last_free_pass =
                HeatPumpDhwControllerState::from_attributes(handover, STATE_OF_LAST_FREE_PASS_PREFIX)?;
        } else {
            state.state_of_last_free_pass = state.state_at_step_start.clone();
        }
        Ok(Self { controller, state })
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        self.state.i_simulate(&self.controller, step, inputs, outputs);
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.i_save_state();
    }

    fn restore_state(&mut self) {
        self.state.i_restore_state();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * HeatPumpDhwControllerState::FIELDS.len());
        self.state.push_entries(&mut entries);
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.state.set(path, value)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A 40/60 °C band with the default 2 K charge end, as `next_state` receives it.
    fn request(state: HeatPumpDhwState, tank: f64, raise_in_kelvin: f64) -> NextStateRequest {
        NextStateRequest {
            state,
            storage_temperature_in_celsius: tank,
            raise_in_kelvin,
            minimum_temperature_in_celsius: 40.0,
            maximum_temperature_in_celsius: 60.0,
            charge_end_below_target_in_kelvin: 2.0,
        }
    }

    fn example_twin() -> HeatPumpControllerDhwTwin {
        let handover =
            Handover::parse(include_str!("../tests/handover_example.json")).expect("the example hand-over parses");
        HeatPumpControllerDhwTwin::from_handover(&handover).expect("the example hand-over builds")
    }

    /// Below t_min the first transition switches a charge on, strictly: at t_min it does not.
    #[test]
    fn below_the_minimum_starts_a_charge() {
        assert_eq!(
            HeatPumpDhwController::next_state(&request(HeatPumpDhwState::Off, 39.99, 0.0)),
            HeatPumpDhwState::On
        );
        assert_eq!(
            HeatPumpDhwController::next_state(&request(HeatPumpDhwState::Off, 40.0, 0.0)),
            HeatPumpDhwState::Off
        );
        assert_eq!(HeatPumpDhwController::next_state(&request(HeatPumpDhwState::On, 40.0, 0.0)), HeatPumpDhwState::On);
    }

    /// At or above t_max + raise - charge_end the second transition ends the charge, with the raise in the target.
    #[test]
    fn at_the_charge_end_the_second_transition_ends_the_charge() {
        assert_eq!(HeatPumpDhwController::next_state(&request(HeatPumpDhwState::On, 57.99, 0.0)), HeatPumpDhwState::On);
        assert_eq!(HeatPumpDhwController::next_state(&request(HeatPumpDhwState::On, 58.0, 0.0)), HeatPumpDhwState::Off);
        assert_eq!(
            HeatPumpDhwController::next_state(&request(HeatPumpDhwState::On, 67.99, 10.0)),
            HeatPumpDhwState::On
        );
        assert_eq!(
            HeatPumpDhwController::next_state(&request(HeatPumpDhwState::On, 68.0, 10.0)),
            HeatPumpDhwState::Off
        );
    }

    /// A raise above zero starts a charge below the unraised charge end, strictly below it.
    #[test]
    fn a_raise_starts_a_charge_below_the_unraised_charge_end() {
        assert_eq!(
            HeatPumpDhwController::next_state(&request(HeatPumpDhwState::Off, 57.99, 10.0)),
            HeatPumpDhwState::On
        );
        assert_eq!(
            HeatPumpDhwController::next_state(&request(HeatPumpDhwState::Off, 58.0, 10.0)),
            HeatPumpDhwState::Off
        );
        assert_eq!(HeatPumpDhwController::next_state(&request(HeatPumpDhwState::On, 58.0, 10.0)), HeatPumpDhwState::On);
        assert_eq!(
            HeatPumpDhwController::next_state(&request(HeatPumpDhwState::Off, 50.0, 0.0)),
            HeatPumpDhwState::Off
        );
    }

    /// The second transition wins over the first where both apply: a target below t_min, here a negative raise.
    #[test]
    fn the_later_transition_wins_over_the_earlier_one() {
        let mut conflicting = request(HeatPumpDhwState::Off, 39.0, -30.0);
        assert_eq!(HeatPumpDhwController::next_state(&conflicting), HeatPumpDhwState::Off);
        // The third transition keeps a charge on below t_min with a raise, where the second does not apply.
        conflicting.raise_in_kelvin = 5.0;
        assert_eq!(HeatPumpDhwController::next_state(&conflicting), HeatPumpDhwState::On);
    }

    /// The example hand-over's initial state is the one `initial_state` builds, under all fourteen paths.
    #[test]
    fn the_handover_builds_the_initial_state_under_both_references() {
        let twin = example_twin();
        assert_eq!(twin.state.state_at_step_start, twin.controller.initial_state());
        assert_eq!(twin.state.state_of_last_free_pass, twin.controller.initial_state());
        let entries = twin.get_state();
        assert_eq!(entries.len(), 14);
        assert_eq!(entries[0], ("state_at_step_start.charge".to_string(), StateValue::Int(0)));
        assert_eq!(entries[7], ("state_of_last_free_pass.charge".to_string(), StateValue::Int(0)));
        assert!(entries.iter().any(|(path, value)| {
            path == "state_at_step_start.hot_water_priority_timer.charge_interrupted"
                && *value == StateValue::Bool(false)
        }));
        assert!(entries.iter().any(|(path, value)| {
            path == "state_of_last_free_pass.supply_temperature_set_for_dhw_in_celsius"
                && *value == StateValue::Float(60.0)
        }));
    }

    /// A forced pass republishes the last free decision, not a decision from its own inputs, and changes no state.
    #[test]
    fn a_forced_pass_republishes_the_last_free_decision() {
        let mut twin = example_twin();
        let mut outputs = Outputs::new(3);
        twin.simulate(Step { timestep: 0, force_convergence: false }, &[39.0, 10.0, 0.0], &mut outputs)
            .expect("a free pass");
        assert_eq!(outputs.values(), &[Some(2.0), Some(70.0), Some(1.0)]);
        let free_outputs = outputs.clone();
        let free_state = twin.get_state();

        outputs.clear();
        twin.simulate(Step { timestep: 0, force_convergence: true }, &[70.0, 0.0, 0.0], &mut outputs)
            .expect("a forced pass");
        assert_eq!(outputs.values(), free_outputs.values());
        assert_eq!(twin.get_state(), free_state);

        twin.save_state();
        twin.restore_state();
        assert_eq!(twin.state.state_at_step_start.charge, HeatPumpDhwState::On);
        assert_eq!(twin.state.state_at_step_start.supply_temperature_set_for_dhw_in_celsius, 70.0);
        outputs.clear();
        twin.simulate(Step { timestep: 1, force_convergence: true }, &[70.0, 0.0, 0.0], &mut outputs)
            .expect("a step forced from its first pass");
        assert_eq!(outputs.values(), free_outputs.values());
    }

    /// A nested state path sets one field of one reference; an unknown path is ignored, as the contract says.
    #[test]
    fn set_state_reaches_a_nested_timer_field_and_ignores_unknown_paths() {
        let mut twin = example_twin();
        twin.set_state(
            "state_of_last_free_pass.hot_water_priority_timer.charge_time_in_seconds",
            &StateValue::Float(1800.0),
        )
        .expect("a float field");
        twin.set_state("enable_logging", &StateValue::Bool(true)).expect("an unknown path");
        assert_eq!(twin.state.state_of_last_free_pass.hot_water_priority_timer.charge_time_in_seconds, 1800.0);
        assert_eq!(twin.state.state_at_step_start.hot_water_priority_timer.charge_time_in_seconds, 0.0);
        assert!(twin.set_state("state_at_step_start.charge", &StateValue::Int(1)).is_err());
        assert!(twin.set_state("state_at_step_start.charge", &StateValue::Float(0.5)).is_err());
    }

    /// Every path the twin reports is declared in the hand-over with the Python kind it holds.
    #[test]
    fn get_state_matches_the_handover_state_types() {
        let handover =
            Handover::parse(include_str!("../tests/handover_example.json")).expect("the example hand-over parses");
        let twin = HeatPumpControllerDhwTwin::from_handover(&handover).expect("the example hand-over builds");
        for (path, value) in twin.get_state() {
            let kind = match value {
                StateValue::Bool(_) => Kind::Bool,
                StateValue::Int(_) => Kind::Int,
                StateValue::Float(_) => Kind::Float,
            };
            assert_eq!(handover.state_types.get(&path), Some(&kind), "{path}");
        }
    }

    /// `publish` sets all three outputs; its own-need flag needs both the commanded and the unraised charge ON.
    #[test]
    fn publish_writes_the_commanded_charge_and_its_own_need() {
        let twin = example_twin();
        let mut outputs = Outputs::new(3);
        let mut state = twin.controller.initial_state();
        state.commanded_charge = HeatPumpDhwState::On;
        state.supply_temperature_set_for_dhw_in_celsius = 65.0;
        twin.controller.publish(&mut outputs, &state);
        assert_eq!(outputs.values(), &[Some(2.0), Some(65.0), Some(0.0)]);
        state.charge_without_raise = HeatPumpDhwState::On;
        twin.controller.publish(&mut outputs, &state);
        assert_eq!(outputs.values(), &[Some(2.0), Some(65.0), Some(1.0)]);
        state.commanded_charge = HeatPumpDhwState::Off;
        twin.controller.publish(&mut outputs, &state);
        assert_eq!(outputs.values(), &[Some(0.0), Some(65.0), Some(0.0)]);
    }
}
