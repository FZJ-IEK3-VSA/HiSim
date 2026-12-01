//! `hisim/components/generic_boiler.py`: the generic boiler's controller as a whole component.
//!
//! `GenericBoilerControllerConfig` is read here, in its Python declaration order, from the configuration Python's
//! reader has already decoded, resolved and validated. `__init__` then derives the warm-water aim, refuses an invalid
//! hysteresis, the hot-water supply set temperature, both minimum times in whole steps and the two part-load controls.
//! `i_prepare_simulation` is Python's `pass`; `initial_state` sets both references of the explicit-state lifecycle to
//! the off state with an idle priority timer.
//!
//! One unforced pass (`decide`) picks the operating mode with the diverter valve and the hot-water priority limit,
//! enforces the minimum run and idle times, commands the burner (modulating or on/off) and sets the part-load ratios
//! of both charges and the space-heating remainder of a hot-water step. `publish` writes the state's outputs;
//! `publish_forced` republishes it with the two requested ratios held at the boiler's actual ones above the
//! part-load threshold. [`hisim_component::explicit_state_controller`] owns saving, restoring and forcing.

use hisim_component::numbers::{py_floor, py_max};
use hisim_component::state::StateField;
use hisim_component::{
    Component, Controller, ExplicitStateController, Handover, Kind, Outputs, Refusal, StateRecord, StateValue, Step,
};
use serde_json::Value;

use crate::dual_circuit_system::{
    assertion_refusal, DiverterValve, HeatingMode, HotWaterPriorityLimit, HotWaterPriorityTimer, HysteresisRequest,
    OperatingModeRequest, PriorityLimitRequest, SetTemperatureConfig, SpaceHeatingNeeded,
};
use crate::part_load::{
    NextRequestedRaisingRatio, NextRequestedRatio, PartLoadControl, StartOfStepPartLoadControl,
    DEFAULT_PART_LOAD_BUDGET,
};
use crate::ports::{ControllerInputs, ControllerOutputs};

/// The warm-water temperature a hot-water charge ends at, in °C (`warm_water_temperature_aim_in_celsius`).
pub const WARM_WATER_AIM_IN_CELSIUS: f64 = 60.0;
/// `ASKED_LIFT_OF_A_CHARGE_ABOVE_THE_TARGET_IN_KELVIN`: a small positive lift that still fires the burner, in K.
pub const ASKED_LIFT_OF_A_CHARGE_ABOVE_THE_TARGET_IN_KELVIN: f64 = 0.1;
/// The heating-season input above which space heating runs (`> 0.5`).
pub const HEATING_SEASON_THRESHOLD: f64 = 0.5;
/// `parallel_space_heating_and_dhw_option` of every call the boiler's controller makes: `False`.
pub const PARALLEL_SPACE_HEATING_AND_DHW_OPTION: bool = false;
/// The configuration field `require_valid_hysteresis` names in its refusal.
pub const HYSTERESIS_FIELD_NAME: &str = "hysteresis_water_temperature_offset";
/// `controller_description` of the boiler controller's hysteresis check.
pub const BOILER_CONTROLLER_DESCRIPTION: &str = "The boiler's controller";
/// The first minimum-time field `whole_timesteps` names in its warning.
pub const MINIMUM_RUNTIME_FIELD_NAME: &str = "minimum_runtime_in_seconds";
/// The second minimum-time field `whole_timesteps` names in its warning.
pub const MINIMUM_RESTING_TIME_FIELD_NAME: &str = "minimum_resting_time_in_seconds";
/// A control signal of 0, a lift of 0 K, or a ratio of 0.
pub const NO_COMMAND: f64 = 0.0;
/// A control signal of 1, or a ratio of 1.
pub const FULL_COMMAND: f64 = 1.0;
/// The prefix of the priority timer's three fields inside the controller's state record.
const TIMER_PREFIX: &str = "hot_water_priority_timer.";

/// `GenericBoilerControllerConfig`: the realized fields the controller's step and constructor read.
///
/// `component_id` and `secondary_mode` are not held: no step reads them, and the configuration's generic decoding
/// and validation belong to the reader, which has already resolved the two sized power fields.
#[derive(Debug, Clone, Copy)]
pub struct GenericBoilerControllerConfig {
    /// Whether the controller modulates the burner continuously or switches it on and off.
    pub is_modulating: bool,
    /// The lower end of the boiler's power band, in W.
    pub minimal_thermal_power_in_watt: f64,
    /// The upper end of the boiler's power band, in W.
    pub maximal_thermal_power_in_watt: f64,
    /// The distance below the set temperature at which a modulating burner commands full power, in K.
    pub set_temperature_difference_for_full_power: f64,
    /// The shortest burn once switched on, in s.
    pub minimum_runtime_in_seconds: f64,
    /// The shortest pause once switched off, in s.
    pub minimum_resting_time_in_seconds: f64,
    /// Whether the controller charges a hot-water tank.
    pub with_domestic_hot_water_preparation: bool,
    /// The hysteresis of the two-point controls, in K; strict JSON writes a non-finite value as `null`.
    pub hysteresis_water_temperature_offset: f64,
    /// How long a hot-water charge has priority over space heating, in s; 0 switches the limit off.
    pub maximum_hot_water_priority_time_in_seconds: f64,
    /// How long space heating has the boiler after an interrupted charge, in s.
    pub space_heating_interval_after_hot_water_priority_in_seconds: f64,
}

impl GenericBoilerControllerConfig {
    /// Read the realized configuration's fields as the types the Python dataclass declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field that is missing or holds another type.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = &handover.config;
        Ok(Self {
            is_modulating: config.bool("is_modulating")?,
            minimal_thermal_power_in_watt: config.f64("minimal_thermal_power_in_watt")?,
            maximal_thermal_power_in_watt: config.f64("maximal_thermal_power_in_watt")?,
            set_temperature_difference_for_full_power: config.f64("set_temperature_difference_for_full_power")?,
            minimum_runtime_in_seconds: config.f64("minimum_runtime_in_seconds")?,
            minimum_resting_time_in_seconds: config.f64("minimum_resting_time_in_seconds")?,
            with_domestic_hot_water_preparation: config.bool("with_domestic_hot_water_preparation")?,
            hysteresis_water_temperature_offset: config.f64_or_nan("hysteresis_water_temperature_offset")?,
            maximum_hot_water_priority_time_in_seconds: config.f64("maximum_hot_water_priority_time_in_seconds")?,
            space_heating_interval_after_hot_water_priority_in_seconds: config
                .f64("space_heating_interval_after_hot_water_priority_in_seconds")?,
        })
    }
}

/// `BurnerTimes`: the whole-timestep rounding rule the controller's minimum times share with the boiler's burner.
#[derive(Debug, Clone, Copy)]
pub struct BurnerTimes;

impl BurnerTimes {
    /// `whole_steps`: return how many whole timesteps a minimum time holds, `math.floor(seconds / step)`.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal for a zero step length, and Python's `ValueError` or `OverflowError` refusal
    /// for a quotient `math.floor` cannot turn into an int.
    pub fn whole_steps(seconds: f64, seconds_per_timestep: f64) -> Result<i64, Refusal> {
        let quotient = python_float_division(seconds, seconds_per_timestep)?;
        let floored = py_floor(quotient);
        if floored.is_nan() {
            return Err(Refusal::value_error("cannot convert float NaN to integer"));
        }
        if floored.is_infinite() {
            return Err(Refusal::new("OverflowError", "cannot convert float infinity to integer"));
        }
        Ok(floored as i64)
    }
}

/// A Python float division, which refuses a zero divisor instead of returning an infinity or a NaN.
///
/// # Errors
/// A `ZeroDivisionError` refusal when the denominator is 0.0, including a negative zero.
fn python_float_division(numerator: f64, denominator: f64) -> Result<f64, Refusal> {
    if denominator == NO_COMMAND {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    Ok(numerator / denominator)
}

impl StateField for HeatingMode {
    const KIND: Kind = Kind::Int;

    fn to_state_value(self) -> StateValue {
        StateValue::Int(self.value())
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        let number = i64::from_state_value(value, path)?;
        Self::from_number(number).ok_or_else(|| {
            Refusal::value_error(format!("The state value {path} should be a HeatingMode, got {number}."))
        })
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        let number = i64::from_json(value, path)?;
        Self::from_number(number).ok_or_else(|| {
            Refusal::value_error(format!("The hand-over's {path} should be a HeatingMode, got {number}."))
        })
    }
}

/// `GenericBoilerControllerState`: the controller's whole memory, a `NamedTuple` in Python.
#[derive(Debug, Clone, PartialEq)]
pub struct GenericBoilerControllerState {
    /// The operating mode: off, space heating or a hot-water charge.
    pub mode: HeatingMode,
    /// Where a hot-water charge stands against its maximum priority time.
    pub hot_water_priority_timer: HotWaterPriorityTimer,
    /// The step the burner was last switched on; Python never changes it after `initial_state`.
    pub activation_timestep: i64,
    /// The step the burner was last switched off; Python never changes it after `initial_state`.
    pub deactivation_timestep: i64,
    /// The fraction of the boiler's maximal thermal power, from 0 to 1.
    pub control_signal: f64,
    /// The lift the boiler is asked for, in K.
    pub temperature_delta_in_kelvin: f64,
    /// The fraction of the step the hot-water charge runs, from 0 to 1.
    pub requested_part_load_ratio_dhw: f64,
    /// The fraction of the step the space-heating charge runs, from 0 to 1.
    pub requested_part_load_ratio_sh: f64,
    /// The buffer temperature a space-heating charge aims at, in °C.
    pub target_temperature_sh_in_celsius: f64,
    /// The control signal of a space-heating charge in the rest of a hot-water step, from 0 to 1.
    pub control_signal_for_space_heating_remainder: f64,
    /// The lift of that charge, in K.
    pub temperature_delta_for_space_heating_remainder_in_kelvin: f64,
}

impl GenericBoilerControllerState {
    /// `initial_state`: off, an idle priority timer, no switching steps and every command and ratio 0.
    pub fn initial() -> Self {
        Self {
            mode: HeatingMode::Off,
            hot_water_priority_timer: HotWaterPriorityTimer::idle(),
            activation_timestep: 0,
            deactivation_timestep: 0,
            control_signal: NO_COMMAND,
            temperature_delta_in_kelvin: NO_COMMAND,
            requested_part_load_ratio_dhw: NO_COMMAND,
            requested_part_load_ratio_sh: NO_COMMAND,
            target_temperature_sh_in_celsius: NO_COMMAND,
            control_signal_for_space_heating_remainder: NO_COMMAND,
            temperature_delta_for_space_heating_remainder_in_kelvin: NO_COMMAND,
        }
    }
}

impl StateRecord for GenericBoilerControllerState {
    const FIELDS: &'static [(&'static str, Kind)] = &[
        ("mode", Kind::Int),
        ("hot_water_priority_timer.charge_time_in_seconds", Kind::Float),
        ("hot_water_priority_timer.space_heating_interval_left_in_seconds", Kind::Float),
        ("hot_water_priority_timer.charge_interrupted", Kind::Bool),
        ("activation_timestep", Kind::Int),
        ("deactivation_timestep", Kind::Int),
        ("control_signal", Kind::Float),
        ("temperature_delta_in_kelvin", Kind::Float),
        ("requested_part_load_ratio_dhw", Kind::Float),
        ("requested_part_load_ratio_sh", Kind::Float),
        ("target_temperature_sh_in_celsius", Kind::Float),
        ("control_signal_for_space_heating_remainder", Kind::Float),
        ("temperature_delta_for_space_heating_remainder_in_kelvin", Kind::Float),
    ];

    fn push_entries(&self, prefix: &str, entries: &mut Vec<(String, StateValue)>) {
        entries.push((format!("{prefix}mode"), self.mode.to_state_value()));
        self.hot_water_priority_timer.push_entries(&format!("{prefix}{TIMER_PREFIX}"), entries);
        entries.push((format!("{prefix}activation_timestep"), self.activation_timestep.to_state_value()));
        entries.push((format!("{prefix}deactivation_timestep"), self.deactivation_timestep.to_state_value()));
        entries.push((format!("{prefix}control_signal"), self.control_signal.to_state_value()));
        entries
            .push((format!("{prefix}temperature_delta_in_kelvin"), self.temperature_delta_in_kelvin.to_state_value()));
        entries.push((
            format!("{prefix}requested_part_load_ratio_dhw"),
            self.requested_part_load_ratio_dhw.to_state_value(),
        ));
        entries.push((
            format!("{prefix}requested_part_load_ratio_sh"),
            self.requested_part_load_ratio_sh.to_state_value(),
        ));
        entries.push((
            format!("{prefix}target_temperature_sh_in_celsius"),
            self.target_temperature_sh_in_celsius.to_state_value(),
        ));
        entries.push((
            format!("{prefix}control_signal_for_space_heating_remainder"),
            self.control_signal_for_space_heating_remainder.to_state_value(),
        ));
        entries.push((
            format!("{prefix}temperature_delta_for_space_heating_remainder_in_kelvin"),
            self.temperature_delta_for_space_heating_remainder_in_kelvin.to_state_value(),
        ));
    }

    fn set_field(&mut self, name: &str, value: &StateValue, path: &str) -> Result<bool, Refusal> {
        if let Some(timer_field) = name.strip_prefix(TIMER_PREFIX) {
            return self.hot_water_priority_timer.set_field(timer_field, value, path);
        }
        match name {
            "mode" => self.mode = HeatingMode::from_state_value(value, path)?,
            "activation_timestep" => self.activation_timestep = i64::from_state_value(value, path)?,
            "deactivation_timestep" => self.deactivation_timestep = i64::from_state_value(value, path)?,
            "control_signal" => self.control_signal = f64::from_state_value(value, path)?,
            "temperature_delta_in_kelvin" => {
                self.temperature_delta_in_kelvin = f64::from_state_value(value, path)?;
            }
            "requested_part_load_ratio_dhw" => {
                self.requested_part_load_ratio_dhw = f64::from_state_value(value, path)?;
            }
            "requested_part_load_ratio_sh" => {
                self.requested_part_load_ratio_sh = f64::from_state_value(value, path)?;
            }
            "target_temperature_sh_in_celsius" => {
                self.target_temperature_sh_in_celsius = f64::from_state_value(value, path)?;
            }
            "control_signal_for_space_heating_remainder" => {
                self.control_signal_for_space_heating_remainder = f64::from_state_value(value, path)?;
            }
            "temperature_delta_for_space_heating_remainder_in_kelvin" => {
                self.temperature_delta_for_space_heating_remainder_in_kelvin = f64::from_state_value(value, path)?;
            }
            _ => return Ok(false),
        }
        Ok(true)
    }
}

/// The keyword-only values of `determine_operating_mode`.
#[derive(Debug, Clone, Copy)]
pub struct ModeDecision<'a> {
    /// The state at the start of the step.
    pub state: &'a GenericBoilerControllerState,
    /// The index of the timestep, from 0.
    pub timestep: i64,
    /// Whether the heating curve names a heating day.
    pub is_heating_season: bool,
    /// The buffer's start-of-step temperature, in °C.
    pub buffer_start_temperature_in_celsius: f64,
    /// The tank's start-of-step temperature, in °C; `None` without hot-water preparation.
    pub tank_start_temperature_in_celsius: Option<f64>,
    /// The heating curve's supply temperature, in °C.
    pub supply_temperature_set_in_celsius: f64,
}

/// The keyword-only values of `burner_command`.
#[derive(Debug, Clone, Copy)]
pub struct BurnerCommand {
    /// The operating mode decided in this pass.
    pub mode: HeatingMode,
    /// The buffer's start-of-step temperature, in °C.
    pub buffer_start_temperature_in_celsius: f64,
    /// The tank's start-of-step temperature, in °C, or `None` without a tank.
    pub tank_start_temperature_in_celsius: Option<f64>,
    /// The heating curve's supply temperature, in °C.
    pub supply_temperature_set_in_celsius: f64,
}

/// The keyword-only values of `limit_hot_water_priority`.
#[derive(Debug, Clone, Copy)]
pub struct PriorityDecision {
    /// The priority timer at the start of the step.
    pub timer: HotWaterPriorityTimer,
    /// The mode the diverter valve picked.
    pub requested_mode: HeatingMode,
    /// Whether the space-heating circuit asks for heat.
    pub space_heating_requested: bool,
}

/// The keyword-only values of `space_heating_charge`.
#[derive(Debug, Clone, Copy)]
pub struct SpaceHeatingChargeRequest {
    /// The operating mode decided in this pass.
    pub mode: HeatingMode,
    /// Whether the heating curve names a heating day.
    pub is_heating_season: bool,
    /// The buffer's start-of-step temperature, in °C.
    pub buffer_start_temperature_in_celsius: f64,
    /// The heating curve's supply temperature, the charge's target, in °C.
    pub supply_temperature_set_in_celsius: f64,
    /// The hot-water part-load ratio decided in this pass.
    pub requested_hot_water_ratio: f64,
    /// The control signal `burner_command` gave.
    pub control_signal: f64,
    /// The lift `burner_command` asked for, in K.
    pub temperature_delta_in_kelvin: f64,
}

/// The five values `space_heating_charge` returns, named so a reader cannot swap the two signals or lifts.
#[derive(Debug, Clone, Copy)]
pub struct SpaceHeatingChargeResult {
    /// The fraction of the step the space-heating charge runs.
    pub requested_space_heating_ratio: f64,
    /// The control signal for the boiler, possibly full power for a buffer at its target.
    pub control_signal: f64,
    /// The lift for the boiler, possibly the small positive lift for a buffer at its target, in K.
    pub temperature_delta_in_kelvin: f64,
    /// The control signal of a charge in the rest of a hot-water step.
    pub remainder_signal: f64,
    /// The lift of that remainder charge, in K.
    pub remainder_lift_in_kelvin: f64,
}

/// `GenericBoilerController`: the configuration, the values `__init__` derives, the step length and the ports.
///
/// It holds no memory of its own: the whole memory of a step lives in [`GenericBoilerControllerState`] and the two
/// references of [`ExplicitStateController`].
#[derive(Debug, Clone)]
pub struct GenericBoilerController {
    /// The realized configuration's fields the constructor and step read.
    pub config: GenericBoilerControllerConfig,
    /// The warm-water temperature a hot-water charge ends at, in °C.
    pub warm_water_temperature_aim_in_celsius: f64,
    /// The hot-water supply set temperature, the warm-water aim plus the hysteresis, in °C.
    pub hot_water_supply_temperature_set_in_celsius: f64,
    /// The minimum runtime in whole timesteps, rounded down.
    pub minimum_runtime_in_timesteps: i64,
    /// The minimum resting time in whole timesteps, rounded down.
    pub minimum_resting_time_in_timesteps: i64,
    /// `my_simulation_parameters.seconds_per_timestep`, the float the timer's arithmetic uses, in s.
    pub seconds_per_timestep: f64,
    /// The controller's own inputs, bound to their positions.
    pub inputs: ControllerInputs,
    /// The controller's own outputs, bound to their positions.
    pub outputs: ControllerOutputs,
    /// `dhw_part_load`: the hot-water charge's part-load control.
    pub dhw_part_load: PartLoadControl,
    /// `space_heating_part_load`: the space-heating charge's part-load control.
    pub space_heating_part_load: StartOfStepPartLoadControl,
}

impl GenericBoilerController {
    /// `__init__` from the whole component's interface: read the configuration, check the hysteresis, derive the
    /// supply set temperature and the minimum times, then bind the ports and build both part-load controls.
    ///
    /// The warnings `whole_timesteps` logs for a time shorter than one step are not part of the result, so they are
    /// not reproduced. Python's default connections belong to the wiring layer and the hand-over has applied them.
    ///
    /// # Errors
    /// A `ValueError` refusal for an invalid hysteresis, a missing simulation parameter, a missing port, or a
    /// hot-water configuration without the tank's start-temperature input.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = GenericBoilerControllerConfig::from_handover(handover)?;
        let parameters = handover.parameters()?;
        let warm_water_temperature_aim_in_celsius = WARM_WATER_AIM_IN_CELSIUS;
        DiverterValve::require_valid_hysteresis(&HysteresisRequest {
            hysteresis_in_kelvin: config.hysteresis_water_temperature_offset,
            set_temperature_in_celsius: warm_water_temperature_aim_in_celsius,
            field_name: HYSTERESIS_FIELD_NAME,
            controller_description: BOILER_CONTROLLER_DESCRIPTION,
        })?;
        let hot_water_supply_temperature_set_in_celsius =
            warm_water_temperature_aim_in_celsius + config.hysteresis_water_temperature_offset;
        let seconds_per_timestep = parameters.seconds_per_timestep as f64;
        let minimum_runtime_in_timesteps =
            Self::whole_timesteps(MINIMUM_RUNTIME_FIELD_NAME, config.minimum_runtime_in_seconds, seconds_per_timestep)?;
        let minimum_resting_time_in_timesteps = Self::whole_timesteps(
            MINIMUM_RESTING_TIME_FIELD_NAME,
            config.minimum_resting_time_in_seconds,
            seconds_per_timestep,
        )?;
        let inputs = ControllerInputs::bind(handover)?;
        if config.with_domestic_hot_water_preparation && inputs.water_temperature_dhw_input.is_none() {
            return Err(Refusal::value_error(format!(
                "The hand-over of {} has no input WaterTemperatureInputFromDHWStorage; it has {:?}.",
                handover.component_name, handover.input_names
            )));
        }
        let outputs = ControllerOutputs::bind(handover)?;
        let dhw_part_load =
            PartLoadControl::from_handover(handover, parameters, config.with_domestic_hot_water_preparation)?;
        let space_heating_part_load = StartOfStepPartLoadControl::from_handover(handover, parameters)?;
        Ok(Self {
            config,
            warm_water_temperature_aim_in_celsius,
            hot_water_supply_temperature_set_in_celsius,
            minimum_runtime_in_timesteps,
            minimum_resting_time_in_timesteps,
            seconds_per_timestep,
            inputs,
            outputs,
            dhw_part_load,
            space_heating_part_load,
        })
    }

    /// `i_prepare_simulation`: Python's preparation is `pass`, so nothing follows the construction.
    pub fn i_prepare_simulation(&self) {}

    /// `whole_timesteps`: a minimum time in whole timesteps, rounded down by [`BurnerTimes::whole_steps`].
    ///
    /// Python names `field_name` only in a warning when the time is shorter than a step; the warning is not part of
    /// the component's result.
    ///
    /// # Errors
    /// A refusal of [`BurnerTimes::whole_steps`] for a zero step length or a non-finite quotient.
    pub fn whole_timesteps(field_name: &str, seconds: f64, seconds_per_timestep: f64) -> Result<i64, Refusal> {
        let _ = field_name;
        BurnerTimes::whole_steps(seconds, seconds_per_timestep)
    }

    /// `determine_operating_mode`: return the step's mode and the priority timer at its end.
    ///
    /// An interrupted charge stays latched while space heating has the boiler. The priority limit may hand a
    /// hot-water step to space heating, and the minimum run and rest times may hold the mode at the step's start.
    ///
    /// # Errors
    /// An `AssertionError` refusal where Python asserts a tank or set temperature its constructor always provides.
    pub fn determine_operating_mode(
        &self,
        request: &ModeDecision<'_>,
    ) -> Result<(HeatingMode, HotWaterPriorityTimer), Refusal> {
        let timer = request.state.hot_water_priority_timer;
        let current_controller_mode =
            if timer.charge_interrupted { HeatingMode::DomesticHotWater } else { request.state.mode };
        let requested_mode = DiverterValve::determine_operating_mode(&OperatingModeRequest {
            with_domestic_hot_water_preparation: self.config.with_domestic_hot_water_preparation,
            current_controller_mode,
            is_heating_season: request.is_heating_season,
            water_temperature_input_sh_in_celsius: request.buffer_start_temperature_in_celsius,
            water_temperature_input_dhw_in_celsius: request.tank_start_temperature_in_celsius,
            set_temperatures: SetTemperatureConfig {
                set_temperature_space_heating_in_celsius: request.supply_temperature_set_in_celsius,
                set_temperature_dhw_in_celsius: Some(self.warm_water_temperature_aim_in_celsius),
                hysteresis_water_temperature_offset_in_celsius: Some(self.config.hysteresis_water_temperature_offset),
            },
            parallel_space_heating_and_dhw_option: PARALLEL_SPACE_HEATING_AND_DHW_OPTION,
        })?;
        let space_heating_requested = DiverterValve::space_heating_needed(&SpaceHeatingNeeded {
            is_heating_season: request.is_heating_season,
            water_temperature_in_celsius: request.buffer_start_temperature_in_celsius,
            set_temperature_in_celsius: request.supply_temperature_set_in_celsius,
            hysteresis_in_kelvin: self.config.hysteresis_water_temperature_offset,
        });
        let (mode, timer) =
            self.limit_hot_water_priority(&PriorityDecision { timer, requested_mode, space_heating_requested });
        let mode = self.enforce_minimum_run_and_idle_times(request.state, mode, request.timestep);
        Ok((mode, timer))
    }

    /// `burner_command`: return the control signal and the lift the boiler is commanded in `mode`.
    ///
    /// Space heating lifts to the heating curve's supply temperature, a hot-water charge to the hot-water supply set
    /// temperature (at least 0 K); a modulating controller scales the signal with the distance to that temperature.
    ///
    /// # Errors
    /// An `AssertionError` refusal for a hot-water mode without a tank temperature, a `ValueError` for an unknown
    /// mode, or a `ZeroDivisionError` from `modulate_power`.
    pub fn burner_command(&self, request: &BurnerCommand) -> Result<(f64, f64), Refusal> {
        match request.mode {
            HeatingMode::SpaceHeating => {
                let mut control_signal = FULL_COMMAND;
                if self.config.is_modulating {
                    control_signal = self.modulate_power(
                        request.buffer_start_temperature_in_celsius,
                        request.supply_temperature_set_in_celsius,
                    )?;
                }
                Ok((
                    control_signal,
                    request.supply_temperature_set_in_celsius - request.buffer_start_temperature_in_celsius,
                ))
            }
            HeatingMode::DomesticHotWater => {
                let tank_start_temperature_in_celsius =
                    request.tank_start_temperature_in_celsius.ok_or_else(assertion_refusal)?;
                let mut control_signal = FULL_COMMAND;
                if self.config.is_modulating {
                    control_signal = self.modulate_power(
                        tank_start_temperature_in_celsius,
                        self.hot_water_supply_temperature_set_in_celsius,
                    )?;
                }
                Ok((
                    control_signal,
                    py_max(
                        self.hot_water_supply_temperature_set_in_celsius - tank_start_temperature_in_celsius,
                        NO_COMMAND,
                    ),
                ))
            }
            HeatingMode::Off => Ok((NO_COMMAND, NO_COMMAND)),
            HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel => {
                Err(Refusal::value_error("Controller mode unknown."))
            }
        }
    }

    /// `limit_hot_water_priority`: hand a hot-water step to space heating once its maximum priority time is up.
    pub fn limit_hot_water_priority(&self, request: &PriorityDecision) -> (HeatingMode, HotWaterPriorityTimer) {
        let (charges, timer) = HotWaterPriorityLimit::decide(&PriorityLimitRequest {
            timer: request.timer,
            charge_requested: request.requested_mode == HeatingMode::DomesticHotWater,
            space_heating_requested: request.space_heating_requested,
            maximum_priority_time_in_seconds: self.config.maximum_hot_water_priority_time_in_seconds,
            space_heating_interval_in_seconds: self.config.space_heating_interval_after_hot_water_priority_in_seconds,
            seconds_per_timestep: self.seconds_per_timestep,
        });
        if request.requested_mode == HeatingMode::DomesticHotWater && !charges {
            return (HeatingMode::SpaceHeating, timer);
        }
        (request.requested_mode, timer)
    }

    /// `enforce_minimum_run_and_idle_times`: hold the mode at the start of a step while a minimum time runs.
    pub fn enforce_minimum_run_and_idle_times(
        &self,
        state: &GenericBoilerControllerState,
        mode: HeatingMode,
        timestep: i64,
    ) -> HeatingMode {
        if state.mode != HeatingMode::Off
            && state.activation_timestep + self.minimum_runtime_in_timesteps > timestep
            && mode == HeatingMode::Off
        {
            return state.mode;
        }
        if state.mode == HeatingMode::Off
            && state.deactivation_timestep + self.minimum_resting_time_in_timesteps > timestep
            && mode != HeatingMode::Off
        {
            return HeatingMode::Off;
        }
        mode
    }

    /// `space_heating_charge`: return the space-heating ratio and the commands of its two special cases.
    ///
    /// A buffer at or above its target that its draw would empty runs its fraction at full power and a small lift;
    /// the rest of a hot-water step may run a space-heating charge at most that rest, also at full power.
    ///
    /// # Errors
    /// A `ValueError` refusal when a part-load ratio or the budget lies outside [0, 1].
    pub fn space_heating_charge(
        &self,
        inputs: &[f64],
        request: &SpaceHeatingChargeRequest,
    ) -> Result<SpaceHeatingChargeResult, Refusal> {
        let part = &self.space_heating_part_load;
        let mut control_signal = request.control_signal;
        let mut temperature_delta_in_kelvin = request.temperature_delta_in_kelvin;
        let mut remainder_signal = NO_COMMAND;
        let mut remainder_lift_in_kelvin = NO_COMMAND;
        let requested_space_heating_ratio;
        if request.mode == HeatingMode::SpaceHeating {
            requested_space_heating_ratio = part.next_requested_raising_ratio(
                inputs,
                &NextRequestedRaisingRatio {
                    device_runs: true,
                    target_temperature_in_celsius: request.supply_temperature_set_in_celsius,
                    budget: DEFAULT_PART_LOAD_BUDGET,
                },
            )?;
            let charges_a_buffer_at_its_target = temperature_delta_in_kelvin <= NO_COMMAND;
            if part.runs_fractions() && requested_space_heating_ratio > NO_COMMAND && charges_a_buffer_at_its_target {
                control_signal = FULL_COMMAND;
                temperature_delta_in_kelvin = ASKED_LIFT_OF_A_CHARGE_ABOVE_THE_TARGET_IN_KELVIN;
            }
        } else {
            let rest_of_a_hot_water_step = request.mode == HeatingMode::DomesticHotWater
                && part.runs_fractions()
                && request.is_heating_season
                && request.requested_hot_water_ratio < FULL_COMMAND;
            requested_space_heating_ratio = part.next_requested_raising_ratio(
                inputs,
                &NextRequestedRaisingRatio {
                    device_runs: rest_of_a_hot_water_step,
                    target_temperature_in_celsius: request.supply_temperature_set_in_celsius,
                    budget: FULL_COMMAND - request.requested_hot_water_ratio,
                },
            )?;
            if requested_space_heating_ratio > NO_COMMAND {
                remainder_signal = FULL_COMMAND;
                remainder_lift_in_kelvin = py_max(
                    request.supply_temperature_set_in_celsius - request.buffer_start_temperature_in_celsius,
                    ASKED_LIFT_OF_A_CHARGE_ABOVE_THE_TARGET_IN_KELVIN,
                );
            }
        }
        Ok(SpaceHeatingChargeResult {
            requested_space_heating_ratio,
            control_signal,
            temperature_delta_in_kelvin,
            remainder_signal,
            remainder_lift_in_kelvin,
        })
    }

    /// `modulate_power`: return the fraction of maximal power a modulating burner commands, at least its minimum.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal for a zero maximal power or a zero full-power temperature difference where
    /// Python's float division raises.
    pub fn modulate_power(
        &self,
        water_temperature_input_in_celsius: f64,
        set_heating_flow_temperature_in_celsius: f64,
    ) -> Result<f64, Refusal> {
        let minimal_percentage = python_float_division(
            self.config.minimal_thermal_power_in_watt,
            self.config.maximal_thermal_power_in_watt,
        )?;
        let full_power_temperature_in_celsius =
            set_heating_flow_temperature_in_celsius - self.config.set_temperature_difference_for_full_power;
        if water_temperature_input_in_celsius < full_power_temperature_in_celsius {
            return Ok(FULL_COMMAND);
        }
        if water_temperature_input_in_celsius < set_heating_flow_temperature_in_celsius {
            let quotient = python_float_division(
                self.config.set_temperature_difference_for_full_power
                    - (set_heating_flow_temperature_in_celsius - water_temperature_input_in_celsius),
                self.config.set_temperature_difference_for_full_power,
            )?;
            let linear_fit = FULL_COMMAND - quotient;
            return Ok(py_max(minimal_percentage, linear_fit));
        }
        if water_temperature_input_in_celsius <= set_heating_flow_temperature_in_celsius {
            return Ok(minimal_percentage);
        }
        Ok(minimal_percentage)
    }

    /// The tank's start-of-step temperature when the configuration declares its input, in °C.
    fn tank_start_temperature(&self, inputs: &[f64]) -> Option<f64> {
        if !self.config.with_domestic_hot_water_preparation {
            return None;
        }
        self.inputs.water_temperature_dhw_input.map(|port| port.value(inputs))
    }
}

/// `decide`'s `tank_start_temperature_in_celsius or 0.0`: Python's truth test also turns a negative zero into +0.0.
fn python_or_zero(value: Option<f64>) -> f64 {
    match value {
        Some(number) if number != NO_COMMAND => number,
        _ => NO_COMMAND,
    }
}

impl Controller for GenericBoilerController {
    type State = GenericBoilerControllerState;

    /// `initial_state`: the off state with an idle priority timer and every command and ratio 0.
    fn initial_state(&self) -> Self::State {
        Self::State::initial()
    }

    /// `decide`: build the state of one unforced pass from the inputs and the state at the step's start.
    ///
    /// # Errors
    /// A `ValueError` refusal wherever a part-load rule or the burner command refuses.
    fn decide(&self, step: Step, inputs: &[f64], state: &Self::State) -> Result<Self::State, Refusal> {
        let buffer_start_temperature_in_celsius = self.inputs.water_temperature_space_heating_input.value(inputs);
        let tank_start_temperature_in_celsius = self.tank_start_temperature(inputs);
        let supply_temperature_set_in_celsius = self.inputs.supply_temperature_set.value(inputs);
        let is_heating_season = self.inputs.heating_season.value(inputs) > HEATING_SEASON_THRESHOLD;
        let (mode, timer) = self.determine_operating_mode(&ModeDecision {
            state,
            timestep: step.timestep,
            is_heating_season,
            buffer_start_temperature_in_celsius,
            tank_start_temperature_in_celsius,
            supply_temperature_set_in_celsius,
        })?;
        let (control_signal, temperature_delta_in_kelvin) = self.burner_command(&BurnerCommand {
            mode,
            buffer_start_temperature_in_celsius,
            tank_start_temperature_in_celsius,
            supply_temperature_set_in_celsius,
        })?;
        let requested_hot_water_ratio = self.dhw_part_load.next_requested_ratio(
            inputs,
            &NextRequestedRatio {
                device_runs: mode == HeatingMode::DomesticHotWater,
                start_temperature_in_celsius: python_or_zero(tank_start_temperature_in_celsius),
                target_temperature_in_celsius: self.warm_water_temperature_aim_in_celsius,
            },
        )?;
        let charge = self.space_heating_charge(
            inputs,
            &SpaceHeatingChargeRequest {
                mode,
                is_heating_season,
                buffer_start_temperature_in_celsius,
                supply_temperature_set_in_celsius,
                requested_hot_water_ratio,
                control_signal,
                temperature_delta_in_kelvin,
            },
        )?;
        Ok(Self::State {
            mode,
            hot_water_priority_timer: timer,
            activation_timestep: state.activation_timestep,
            deactivation_timestep: state.deactivation_timestep,
            control_signal: charge.control_signal,
            temperature_delta_in_kelvin: charge.temperature_delta_in_kelvin,
            requested_part_load_ratio_dhw: requested_hot_water_ratio,
            requested_part_load_ratio_sh: charge.requested_space_heating_ratio,
            target_temperature_sh_in_celsius: supply_temperature_set_in_celsius,
            control_signal_for_space_heating_remainder: charge.remainder_signal,
            temperature_delta_for_space_heating_remainder_in_kelvin: charge.remainder_lift_in_kelvin,
        })
    }

    /// `publish`: write the commands, both part-load ratios and their targets that belong to `state`.
    ///
    /// # Errors
    /// This step's outputs cannot refuse.
    fn publish(&self, _inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
        outputs.set(self.outputs.control_signal_to_generic_boiler, state.control_signal);
        outputs.set(self.outputs.operating_mode, state.mode.value() as f64);
        outputs.set(self.outputs.temperature_delta, state.temperature_delta_in_kelvin);
        outputs.set(
            self.outputs.supply_temperature_set_for_dhw_in_celsius,
            self.hot_water_supply_temperature_set_in_celsius,
        );
        outputs.set(self.dhw_part_load.requested_ratio, state.requested_part_load_ratio_dhw);
        outputs.set(self.dhw_part_load.target, self.warm_water_temperature_aim_in_celsius);
        outputs.set(self.space_heating_part_load.requested_ratio, state.requested_part_load_ratio_sh);
        if let Some(target) = self.space_heating_part_load.target {
            outputs.set(target, state.target_temperature_sh_in_celsius);
        }
        outputs.set(
            self.outputs.control_signal_for_space_heating_remainder,
            state.control_signal_for_space_heating_remainder,
        );
        outputs.set(
            self.outputs.temperature_delta_for_space_heating_remainder,
            state.temperature_delta_for_space_heating_remainder_in_kelvin,
        );
        Ok(())
    }

    /// `publish_forced`: republish the last free state with both requested ratios held at the actual ones.
    ///
    /// # Errors
    /// A `ValueError` refusal where `publish_held` reads an actual ratio outside [0, 1].
    fn publish_forced(&self, inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
        self.publish(inputs, outputs, state)?;
        self.dhw_part_load.publish_held(inputs, outputs)?;
        self.space_heating_part_load.publish_held(inputs, outputs)
    }
}

/// The generic boiler's controller's whole Rust component: its rule and the explicit-state lifecycle it runs under.
#[derive(Debug, Clone)]
pub struct GenericBoilerControllerTwin {
    /// `GenericBoilerController`: the configuration, the derived values and the ports.
    pub(crate) controller: GenericBoilerController,
    /// `ExplicitStateController`: the two references to its one state record.
    pub(crate) state: ExplicitStateController<GenericBoilerControllerState>,
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for GenericBoilerControllerTwin {}

impl Component for GenericBoilerControllerTwin {
    /// Build from the component's interface alone, then set both state references to `initial_state`.
    ///
    /// # Errors
    /// A `ValueError` refusal wherever the constructor refuses.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let controller = GenericBoilerController::from_handover(handover)?;
        controller.i_prepare_simulation();
        let state = ExplicitStateController::from_initial_state(controller.initial_state());
        Ok(Self { controller, state })
    }

    /// `i_simulate`: decide from the step-start state and publish, or republish the last free decision when forced.
    ///
    /// # Errors
    /// A `ValueError` refusal wherever `decide`, `publish` or `publish_forced` refuses.
    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        self.state.i_simulate(&self.controller, step, inputs, outputs)
    }

    /// `i_save_state`: commit the state of the last unforced pass.
    fn save_state(&mut self) {
        self.state.i_save_state();
    }

    /// `i_restore_state`: do nothing, as no pass changes the state a step starts from.
    fn restore_state(&mut self) {
        self.state.i_restore_state();
    }

    /// Both state references under Python's dotted paths, each field in its Python kind.
    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * <GenericBoilerControllerState as StateRecord>::FIELDS.len());
        self.state.push_entries(&mut entries);
        entries
    }

    /// Set one snapshot path; a path the controller does not model is ignored, as the contract says.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.state.set(path, value)?;
        Ok(())
    }
}
