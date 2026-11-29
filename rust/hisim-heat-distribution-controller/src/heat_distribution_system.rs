//! `hisim/components/heat_distribution_system.py`: the heat distribution controller's step.
//!
//! One unforced pass decides the valve's mode from the building's theoretical demand, then the state it publishes:
//! 1 heating in season, -1 cooling, 0 for a shut valve or a valve open for heating out of season. A forced pass
//! republishes the last unforced pass's state. [`HeatDistributionControllerTwin`] holds the configuration and ports;
//! its whole memory lives in [`ExplicitStateController`](crate::explicit_state_controller::ExplicitStateController).
//!
//! [`publish`](Controller::publish) writes `State` and then the requested ratio: 1 while cooling, 0 while shut, and
//! otherwise the largest fraction of the step that keeps the buffer's end temperature at or above the room's
//! start-of-step temperature. Python is the master: every comparison keeps its spelling, so a NaN demand leaves an
//! open valve open and a closed valve closed, and the ratio keeps Python's `min`/`max` and order of operations.

use hisim_twin::state::StateField;
use hisim_twin::{Handover, Kind, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::Value;

use crate::explicit_state_controller::{Controller, ExplicitStateController};
use crate::part_load::{StartOfStepPartLoadControl, WHOLE_STEP_RATIO};
use crate::ports::{ControllerInputs, ControllerOutputs};

/// The heating-season input above which a valve open for heating publishes 1.
pub const HEATING_SEASON_THRESHOLD: f64 = 0.5;
/// The published `State` of a valve open for cooling.
pub const COOLING_STATE: i64 = -1;
/// The published `State` of a shut valve, or one open for heating outside the heating season.
pub const CLOSED_STATE: i64 = 0;
/// The published `State` of a valve open for heating in the heating season.
pub const HEATING_STATE: i64 = 1;

/// `HeatDistributionValveMode`: the modes of the valve, with the strings Python's str enum holds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatDistributionValveMode {
    /// `OFF = "off"`: the valve is closed.
    Off,
    /// `HEATING = "heating"`: the valve is open for heating.
    Heating,
    /// `COOLING = "cooling"`: the valve is open for cooling.
    Cooling,
}

impl HeatDistributionValveMode {
    /// Python's `HeatDistributionValveMode.OFF`.
    pub const OFF: Self = Self::Off;
    /// Python's `HeatDistributionValveMode.HEATING`.
    pub const HEATING: Self = Self::Heating;
    /// Python's `HeatDistributionValveMode.COOLING`.
    pub const COOLING: Self = Self::Cooling;

    /// `mode.value`: the string Python's snapshot holds, one of "off", "heating" and "cooling".
    pub fn value(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::Heating => "heating",
            Self::Cooling => "cooling",
        }
    }

    /// A snapshot's or hand-over's string as the mode it stands for.
    pub fn from_value(value: &str) -> Option<Self> {
        match value {
            "off" => Some(Self::OFF),
            "heating" => Some(Self::HEATING),
            "cooling" => Some(Self::COOLING),
            _ => None,
        }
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
            Refusal::value_error(format!("The hand-over's {path} should be a valve mode string, got {value}."))
        })?;
        Self::from_value(text).ok_or_else(|| {
            Refusal::value_error(format!("The hand-over's {path} should be a valve mode string, got {text:?}."))
        })
    }
}

hisim_twin::state_record! {
    /// `HeatDistributionControllerState`: the controller's whole memory, a `NamedTuple` in Python.
    pub struct HeatDistributionControllerState {
        /// The valve's mode: closed, open for heating or open for cooling, as a Python str.
        valve_mode: HeatDistributionValveMode,
        /// The published `State`: 1 heating, -1 cooling, 0 shut or heating out of season.
        state: i64,
    }
}

/// `HeatDistributionController`: the controller's configuration, ports and part-load control.
#[derive(Debug)]
pub struct HeatDistributionController {
    /// `cooling_enabled`: whether the configuration lets a negative demand open the valve for cooling.
    cooling_enabled: bool,
    /// The controller's own inputs.
    inputs: ControllerInputs,
    /// The controller's own output.
    outputs: ControllerOutputs,
    /// `part_load`: the part of the controller that commands the circuit's fraction.
    part_load: StartOfStepPartLoadControl,
}

impl HeatDistributionController {
    /// Build the controller from the hand-over's configuration, attributes, ports and the class's extra.
    ///
    /// # Errors
    /// A `ValueError` refusal if a value or port is missing or of the wrong type.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        Ok(Self {
            cooling_enabled: handover.config.bool("cooling_enabled")?,
            inputs: ControllerInputs::bind(handover)?,
            outputs: ControllerOutputs::bind(handover)?,
            part_load: StartOfStepPartLoadControl::from_handover(handover)?,
        })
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
        let valve_mode =
            Self::next_valve_mode(state.valve_mode, theoretical_thermal_building_demand_in_watt, self.cooling_enabled)?;
        Ok(HeatDistributionControllerState { valve_mode, state: Self::valve_state(valve_mode, is_heating_season) })
    }

    fn publish(&self, inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
        outputs.set(self.outputs.state, state.state as f64);
        self.publish_fraction(inputs, outputs, state.state)
    }
}

/// HiSim's heat distribution controller as a Rust twin of its Python step.
pub struct HeatDistributionControllerTwin {
    /// The controller's configuration, ports, part-load control and its `decide`/`publish` laws.
    controller: HeatDistributionController,
    /// The explicit-state lifecycle: the two references to the controller's one state record.
    lifecycle: ExplicitStateController<HeatDistributionControllerState>,
}

impl Twin for HeatDistributionControllerTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let controller = HeatDistributionController::from_handover(handover)?;
        let lifecycle = ExplicitStateController::from_handover(handover, controller.initial_state())?;
        Ok(Self { controller, lifecycle })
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
