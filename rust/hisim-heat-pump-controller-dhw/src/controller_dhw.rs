//! `MoreAdvancedHeatPumpHPLibControllerDHW` and its configuration of
//! `hisim/components/more_advanced_heat_pump/controller_dhw.py`: the whole hot-water controller, built from its
//! interface alone. The configuration's `__post_init__` reads and validates its five fields, `__init__` holds the
//! configuration and the run's step length, and `initial_state` builds the two references of the explicit-state
//! controller. `i_prepare_simulation` is Python's `pass`. The step's state record, its hysteresis (`next_state`),
//! `decide`, `publish` and the lifecycle stay as the accepted twin of the step had them.
//!
//! The state record declares the kinds of Python's `NamedTuple` and `HotWaterPriorityTimer` fields itself; no
//! prepared snapshot crosses the boundary. The lifecycle (`i_simulate`, `i_save_state`, `i_restore_state`) lives in
//! [`crate::explicit_state_controller`], the priority limit and its configuration check in
//! [`crate::dual_circuit_system`]. The wiring, the KPI and the cost code stay Python; the ports are bound as wired.
//!
//! Every expression keeps Python's order of operations, in particular
//! `maximum + raise - charge_end` and `max(interval_left - seconds_per_timestep, 0.0)`.

use hisim_twin::numbers::py_float_repr;
use hisim_twin::state::StateField;
use hisim_twin::{Handover, Kind, Outputs, Refusal, StateRecord, StateValue, Step, Twin};
use serde_json::Value;

use crate::dual_circuit_system::{
    HotWaterPriorityLimit, HotWaterPriorityTimer, PriorityLimitRequest, PriorityTimesRequest,
};
use crate::explicit_state_controller::{ControllerLogic, ExplicitStateController};
use crate::ports::{ControllerDhwInputs, ControllerDhwOutputs};

/// The prefix of the timer's three fields inside the controller's state record.
const TIMER_PREFIX: &str = "hot_water_priority_timer.";

/// The `controller_description` the DHW configuration's `__post_init__` passes to `require_valid_times`.
const HOT_WATER_CONTROLLER_DESCRIPTION: &str = "The heat pump's hot-water controller";

/// `MoreAdvancedHeatPumpHPLibControllerDHWConfig`: the five fields the component reads.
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
    /// `__post_init__`: read the realized configuration, then check the charge end and the two priority times.
    ///
    /// Strict JSON writes a non-finite float as `null`; [`hisim_twin::Fields::f64_or_nan`] reads it as a NaN, which
    /// Python's `math.isfinite` checks then refuse. The band is `t_max - t_min`, in Python's order of operations.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field that is missing or holds no number, for a charge end outside
    /// `0 < end < band`, or for the priority times [`HotWaterPriorityLimit::require_valid_times`] refuses.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = &handover.config;
        let realized = Self {
            t_min_dhw_storage_in_celsius: config.f64_or_nan("t_min_dhw_storage_in_celsius")?,
            t_max_dhw_storage_in_celsius: config.f64_or_nan("t_max_dhw_storage_in_celsius")?,
            charge_end_below_target_in_kelvin: config.f64_or_nan("charge_end_below_target_in_kelvin")?,
            maximum_hot_water_priority_time_in_seconds: config
                .f64_or_nan("maximum_hot_water_priority_time_in_seconds")?,
            space_heating_interval_after_hot_water_priority_in_seconds: config
                .f64_or_nan("space_heating_interval_after_hot_water_priority_in_seconds")?,
        };
        realized.post_init()
    }

    /// `MoreAdvancedHeatPumpHPLibControllerDHWConfig.__post_init__`: refuse a charge end outside the band or
    /// priority times that cannot bound a charge, in Python's order of checks.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the offending value; the charge end is checked before the priority times.
    #[allow(clippy::neg_cmp_op_on_partial_ord)] // Python's negated range check refuses a NaN band; a split range would not
    pub fn post_init(self) -> Result<Self, Refusal> {
        let band_in_kelvin = self.t_max_dhw_storage_in_celsius - self.t_min_dhw_storage_in_celsius;
        let end_in_kelvin = self.charge_end_below_target_in_kelvin;
        if !end_in_kelvin.is_finite() || !(0.0 < end_in_kelvin && end_in_kelvin < band_in_kelvin) {
            return Err(Refusal::value_error(format!(
                "The heat pump's hot-water controller needs charge_end_below_target_in_kelvin above 0 K and below \
                 its {} K band (t_max_dhw_storage_in_celsius - t_min_dhw_storage_in_celsius), got {} K: at 0 K the \
                 capped supply never brings the tank to the end of the charge, and at the band or above the charge \
                 ends where it starts.",
                py_float_repr(band_in_kelvin),
                py_float_repr(end_in_kelvin)
            )));
        }
        HotWaterPriorityLimit::require_valid_times(&PriorityTimesRequest {
            maximum_priority_time_in_seconds: self.maximum_hot_water_priority_time_in_seconds,
            space_heating_interval_in_seconds: self.space_heating_interval_after_hot_water_priority_in_seconds,
            controller_description: HOT_WATER_CONTROLLER_DESCRIPTION,
        })?;
        Ok(self)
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

    /// The whole component builds this record from its configuration, never from a prepared snapshot.
    ///
    /// # Errors
    /// Always a `ValueError` refusal: [`StateRecord`] keeps this method for twins of the step, but a whole
    /// component's hand-over carries no initial state values to read.
    fn from_attributes(_handover: &Handover, _prefix: &str) -> Result<Self, Refusal> {
        Err(Refusal::value_error(
            "A whole hot-water controller derives its state from its configuration; it never reads a prepared \
             snapshot.",
        ))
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
    /// `__init__`: hold the validated configuration, the step length from the run's parameters and the ports as
    /// wired. Python's `add_default_connections` belongs to the wiring layer, which the hand-over has already run.
    ///
    /// # Errors
    /// A `ValueError` refusal for a configuration the Python class refuses, a hand-over without simulation
    /// parameters, or a port whose name or position the declarations do not know.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = DhwControllerConfig::from_handover(handover)?;
        let seconds_per_timestep = handover.parameters()?.seconds_per_timestep as f64;
        let inputs = ControllerDhwInputs::bind(handover)?;
        let outputs = ControllerDhwOutputs::bind(handover)?;
        Ok(Self { config, seconds_per_timestep, inputs, outputs })
    }

    /// `i_prepare_simulation`: Python's preparation is `pass`, so nothing follows the construction.
    pub fn i_prepare_simulation(&self) {}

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

/// The hot-water controller's whole Rust component: the controller's rule and the explicit-state lifecycle it
/// runs under, both built from the configuration, the run's parameters and the ports.
#[derive(Debug, Clone)]
pub struct HeatPumpControllerDhwTwin {
    /// `MoreAdvancedHeatPumpHPLibControllerDHW`: its configuration, step length and ports.
    controller: HeatPumpDhwController,
    /// `ExplicitStateController`: the two references to its one state record.
    state: ExplicitStateController<HeatPumpDhwControllerState>,
}

impl Twin for HeatPumpControllerDhwTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let controller = HeatPumpDhwController::from_handover(handover)?;
        controller.i_prepare_simulation();
        // `ExplicitStateController.__init__` points both references at the record `initial_state` derives from
        // `t_max`; `i_prepare_simulation` changes neither.
        let state = ExplicitStateController::new(controller.initial_state());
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
    use serde_json::json;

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

    /// Strict JSON writes every non-finite configuration float as `null`, as Python's `handover_json` does.
    fn config_number(value: f64) -> Value {
        if value.is_finite() {
            json!(value)
        } else {
            Value::Null
        }
    }

    /// A whole hand-over built from `/task/handover_example.json`'s shape: configuration overrides and a step length.
    fn handover_from_example(overrides: &[(&str, f64)], seconds_per_timestep: i64) -> Handover {
        let mut value: Value =
            serde_json::from_str(include_str!("../tests/handover_example.json")).expect("the example parses as JSON");
        for (name, number) in overrides {
            value["config"][*name] = config_number(*number);
        }
        value["seconds_per_timestep"] = json!(seconds_per_timestep);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(seconds_per_timestep);
        Handover::parse(&value.to_string()).expect("the whole hand-over parses")
    }

    /// Build the whole component from a hand-over of the example's shape.
    fn twin_from_example(
        overrides: &[(&str, f64)],
        seconds_per_timestep: i64,
    ) -> Result<HeatPumpControllerDhwTwin, Refusal> {
        let handover = handover_from_example(overrides, seconds_per_timestep);
        HeatPumpControllerDhwTwin::from_handover(&handover)
    }

    /// The refusal of a configuration built from a hand-over of the example's shape.
    fn refusal_of(overrides: &[(&str, f64)]) -> Refusal {
        twin_from_example(overrides, 900).expect_err("an invalid configuration is refused")
    }

    /// The example's standard 40/60 °C configuration at 900 s.
    fn example_twin() -> HeatPumpControllerDhwTwin {
        twin_from_example(&[], 900).expect("the example hand-over builds")
    }

    /// The default configuration, for the checks that call `__post_init__` without a hand-over.
    fn default_config() -> DhwControllerConfig {
        DhwControllerConfig {
            t_min_dhw_storage_in_celsius: 40.0,
            t_max_dhw_storage_in_celsius: 60.0,
            charge_end_below_target_in_kelvin: 2.0,
            maximum_hot_water_priority_time_in_seconds: 900.0,
            space_heating_interval_after_hot_water_priority_in_seconds: 900.0,
        }
    }

    /// One configuration and the values Python's stand-in derives from its whole hand-over.
    #[derive(Debug, Clone, Copy)]
    struct DerivedValuesCase {
        /// The harness's name for the configuration.
        name: &'static str,
        /// The configuration fields that replace the example's standard ones.
        overrides: &'static [(&'static str, f64)],
        /// The run's step length, in s.
        seconds_per_timestep: i64,
        /// The five realized configuration fields, in Python's declaration order.
        config: [f64; 5],
        /// The step length the component holds, in s.
        seconds: f64,
        /// The initial hot-water supply temperature, in °C.
        initial_supply: f64,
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

    /// The whole hand-over builds `initial_state` itself, under all fourteen paths of both references.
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

    /// The Rust record states the kinds Python's `NamedTuple` and `HotWaterPriorityTimer` declare, without a
    /// hand-over's state kinds; `get_state` reports them under both references.
    #[test]
    fn get_state_reports_the_kinds_the_python_dataclasses_declare() {
        let declared: &[(&str, Kind)] = &[
            ("charge", Kind::Int),
            ("commanded_charge", Kind::Int),
            ("hot_water_priority_timer.charge_time_in_seconds", Kind::Float),
            ("hot_water_priority_timer.space_heating_interval_left_in_seconds", Kind::Float),
            ("hot_water_priority_timer.charge_interrupted", Kind::Bool),
            ("supply_temperature_set_for_dhw_in_celsius", Kind::Float),
            ("charge_without_raise", Kind::Int),
        ];
        assert_eq!(HeatPumpDhwControllerState::FIELDS, declared);
        let twin = example_twin();
        let entries = twin.get_state();
        assert_eq!(entries.len(), 2 * declared.len());
        for (path, value) in entries {
            let name = path
                .strip_prefix("state_at_step_start.")
                .or_else(|| path.strip_prefix("state_of_last_free_pass."))
                .expect("one of the two references");
            let kind =
                declared.iter().find(|(field, _)| *field == name).map(|(_, kind)| *kind).expect("a declared field");
            assert_eq!(value.kind(), kind, "{path}");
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

    /// The constructor's derived values, recorded from Python's `component_from_handover` followed by
    /// `i_prepare_simulation` for the harness's standard, 60 s and narrow-band configurations: the five config
    /// fields, the step length, and the initial state's `t_max` (60.0, 60.0 and 55.0 °C respectively).
    #[test]
    fn the_constructor_derives_the_values_python_computes() {
        let standard = [40.0, 60.0, 2.0, 900.0, 900.0];
        let narrow: &[(&str, f64)] = &[
            ("t_min_dhw_storage_in_celsius", 45.0),
            ("t_max_dhw_storage_in_celsius", 55.0),
            ("charge_end_below_target_in_kelvin", 1.5),
            ("maximum_hot_water_priority_time_in_seconds", 1800.0),
            ("space_heating_interval_after_hot_water_priority_in_seconds", 1000.0),
        ];
        let cases = [
            DerivedValuesCase {
                name: "standard_900s",
                overrides: &[],
                seconds_per_timestep: 900,
                config: standard,
                seconds: 900.0,
                initial_supply: 60.0,
            },
            DerivedValuesCase {
                name: "standard_60s",
                overrides: &[],
                seconds_per_timestep: 60,
                config: standard,
                seconds: 60.0,
                initial_supply: 60.0,
            },
            DerivedValuesCase {
                name: "narrow_band_900s",
                overrides: narrow,
                seconds_per_timestep: 900,
                config: [45.0, 55.0, 1.5, 1800.0, 1000.0],
                seconds: 900.0,
                initial_supply: 55.0,
            },
        ];
        for case in cases {
            let twin = twin_from_example(case.overrides, case.seconds_per_timestep).expect(case.name);
            let config = twin.controller.config;
            assert_eq!(
                [
                    config.t_min_dhw_storage_in_celsius,
                    config.t_max_dhw_storage_in_celsius,
                    config.charge_end_below_target_in_kelvin,
                    config.maximum_hot_water_priority_time_in_seconds,
                    config.space_heating_interval_after_hot_water_priority_in_seconds,
                ],
                case.config,
                "{}",
                case.name
            );
            assert_eq!(twin.controller.seconds_per_timestep, case.seconds, "{}", case.name);
            let expected_initial = HeatPumpDhwControllerState {
                charge: HeatPumpDhwState::Off,
                commanded_charge: HeatPumpDhwState::Off,
                hot_water_priority_timer: HotWaterPriorityTimer::idle(),
                supply_temperature_set_for_dhw_in_celsius: case.initial_supply,
                charge_without_raise: HeatPumpDhwState::Off,
            };
            assert_eq!(twin.controller.initial_state(), expected_initial, "{}", case.name);
            assert_eq!(twin.state.state_at_step_start, expected_initial, "{}", case.name);
            assert_eq!(twin.state.state_of_last_free_pass, expected_initial, "{}", case.name);
        }
    }

    /// A whole component takes its step length from `simulation_parameters`, as Python's stand-in does, not from
    /// the common hand-over's step length.
    #[test]
    fn the_step_length_comes_from_the_simulation_parameters() {
        let mut value: Value =
            serde_json::from_str(include_str!("../tests/handover_example.json")).expect("the example parses as JSON");
        value["seconds_per_timestep"] = json!(900);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
        let handover = Handover::parse(&value.to_string()).expect("the whole hand-over parses");
        let twin = HeatPumpControllerDhwTwin::from_handover(&handover).expect("the hand-over builds");
        assert_eq!(twin.controller.seconds_per_timestep, 60.0);
    }

    /// A hand-over without the run's parameters is not the interface of a whole component.
    #[test]
    fn a_handover_without_simulation_parameters_is_refused() {
        let mut value: Value =
            serde_json::from_str(include_str!("../tests/handover_example.json")).expect("the example parses as JSON");
        value.as_object_mut().expect("an object").remove("simulation_parameters");
        let handover = Handover::parse(&value.to_string()).expect("the hand-over parses");
        let refusal = HeatPumpControllerDhwTwin::from_handover(&handover).expect_err("a missing interface value");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
    }

    /// `__post_init__`'s first refusal: a charge end not strictly above 0 K and strictly below the band.
    #[test]
    fn every_charge_end_outside_the_band_is_refused() {
        let cases: &[(f64, &str)] = &[
            (0.0, "got 0.0 K"),
            (-1.0, "got -1.0 K"),
            (20.0, "got 20.0 K"),
            (25.0, "got 25.0 K"),
            (f64::NAN, "got nan K"),
        ];
        for (end, spelling) in cases {
            let refusal = refusal_of(&[("charge_end_below_target_in_kelvin", *end)]);
            assert_eq!(refusal.class_name, "ValueError", "{end}");
            assert!(refusal.message.contains("charge_end_below_target_in_kelvin"), "{refusal}");
            assert!(refusal.message.contains(*spelling), "{refusal}");
        }
    }

    /// The first refusal keeps Python's exact message and is checked before the priority times.
    #[test]
    fn the_charge_end_refusal_keeps_pythons_message_and_comes_first() {
        let refusal = refusal_of(&[("charge_end_below_target_in_kelvin", 0.0)]);
        assert_eq!(
            refusal.message,
            "The heat pump's hot-water controller needs charge_end_below_target_in_kelvin above 0 K and below its \
             20.0 K band (t_max_dhw_storage_in_celsius - t_min_dhw_storage_in_celsius), got 0.0 K: at 0 K the \
             capped supply never brings the tank to the end of the charge, and at the band or above the charge ends \
             where it starts."
        );
        let both = refusal_of(&[
            ("charge_end_below_target_in_kelvin", 0.0),
            ("maximum_hot_water_priority_time_in_seconds", -1.0),
        ]);
        assert!(both.message.contains("charge_end_below_target_in_kelvin"), "{both}");
        assert!(!both.message.contains("needs maximum_hot_water_priority_time_in_seconds"), "{both}");
    }

    /// `math.isfinite`'s branch keeps Python's spelling of `inf` and `-inf` where a configuration is built directly.
    #[test]
    fn a_non_finite_charge_end_keeps_pythons_spelling() {
        for end in [f64::INFINITY, f64::NEG_INFINITY, f64::NAN] {
            let mut config = default_config();
            config.charge_end_below_target_in_kelvin = end;
            let refusal = config.post_init().expect_err("a non-finite charge end is refused");
            assert_eq!(refusal.class_name, "ValueError");
            assert!(refusal.message.contains(&format!("got {} K", py_float_repr(end))), "{refusal}");
        }
    }

    /// `__post_init__`'s second refusal, reached through the whole component: every invalid pair of priority times.
    #[test]
    fn every_invalid_pair_of_priority_times_refuses_the_component() {
        let cases: &[(&str, f64, &str)] = &[
            ("maximum_hot_water_priority_time_in_seconds", -1.0, "got -1.0 s and 900.0 s"),
            ("maximum_hot_water_priority_time_in_seconds", f64::NAN, "got nan s and 900.0 s"),
            ("maximum_hot_water_priority_time_in_seconds", f64::INFINITY, "got nan s and 900.0 s"),
            ("space_heating_interval_after_hot_water_priority_in_seconds", 0.0, "got 900.0 s and 0.0 s"),
            ("space_heating_interval_after_hot_water_priority_in_seconds", -60.0, "got 900.0 s and -60.0 s"),
            ("space_heating_interval_after_hot_water_priority_in_seconds", f64::NAN, "got 900.0 s and nan s"),
            ("space_heating_interval_after_hot_water_priority_in_seconds", f64::INFINITY, "got 900.0 s and nan s"),
        ];
        for &(field, value, spelling) in cases {
            let refusal = refusal_of(&[(field, value)]);
            assert_eq!(refusal.class_name, "ValueError", "{field}={value}");
            assert!(refusal.message.contains("maximum_hot_water_priority_time_in_seconds"), "{refusal}");
            assert!(refusal.message.contains(spelling), "{refusal}");
        }
    }

    /// The configuration checks accept a charge end just inside the band, absolute priority without an interval,
    /// and both of the harness's shorter step lengths.
    #[test]
    fn the_configuration_checks_accept_their_boundaries() {
        let narrow_band: &[(&str, f64)] = &[
            ("t_min_dhw_storage_in_celsius", 45.0),
            ("t_max_dhw_storage_in_celsius", 55.0),
            ("charge_end_below_target_in_kelvin", 9.9),
        ];
        assert!(twin_from_example(narrow_band, 900).is_ok());
        assert!(twin_from_example(
            &[
                ("maximum_hot_water_priority_time_in_seconds", 0.0),
                ("space_heating_interval_after_hot_water_priority_in_seconds", 0.0),
            ],
            60
        )
        .is_ok());
        assert!(twin_from_example(&[], 60).is_ok());
    }

    /// A missing configuration field fails at construction instead of gaining a default Python does not use here.
    #[test]
    fn a_missing_configuration_field_is_refused() {
        let mut value: Value =
            serde_json::from_str(include_str!("../tests/handover_example.json")).expect("the example parses as JSON");
        value["config"].as_object_mut().expect("a configuration object").remove("t_min_dhw_storage_in_celsius");
        let handover = Handover::parse(&value.to_string()).expect("the hand-over parses");
        let refusal = HeatPumpControllerDhwTwin::from_handover(&handover).expect_err("a missing configuration field");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("t_min_dhw_storage_in_celsius"), "{refusal}");
    }

    /// The state record is built from the configuration; the trait's snapshot reader is a refusal, not a read.
    #[test]
    fn the_state_record_does_not_read_a_prepared_snapshot() {
        let handover = handover_from_example(&[], 900);
        let refusal = <HeatPumpDhwControllerState as StateRecord>::from_attributes(&handover, "state_at_step_start.")
            .expect_err("a whole component has no prepared state");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("configuration"), "{refusal}");
    }
}
