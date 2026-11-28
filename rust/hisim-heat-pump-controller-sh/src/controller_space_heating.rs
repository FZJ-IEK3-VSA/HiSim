//! `hisim/components/more_advanced_heat_pump/controller_space_heating.py`: the space-heating controller's step.
//!
//! One unforced pass decides heating, off or (in control mode 2) cooling on the buffer's start-of-step
//! temperature against a hysteresis band around the heating curve's flow temperature, then commands the fraction
//! of the step the space-heating charge runs and publishes the buffer temperature the charge aims at and the
//! electricity of the controller's own need without the energy manager's raise. [`HeatPumpControllerShTwin`] holds
//! the configuration and ports; its whole memory lives in [`ExplicitStateController`](crate::explicit_state_controller::ExplicitStateController).
//!
//! Python is the master: the target, the band, the part-load ratio and PV mode keep Python's operations in their
//! order, and Python's `min`/`max` semantics, so the same inputs give the same bits.

use hisim_twin::numbers::{py_float_repr, py_max, py_min};
use hisim_twin::state::StateField;
use hisim_twin::{Handover, Kind, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::Value;

use crate::explicit_state_controller::{Controller, ExplicitStateController};
use crate::part_load::{PartLoadRule, StartOfStepPartLoadControl};
use crate::ports::{ControllerInputs, ControllerOutputs};

/// `SHARE_OF_UPPER_OFFSET_IN_TARGET`: the share of the band's upper offset the target lies above the supply,
/// dimensionless.
pub const SHARE_OF_UPPER_OFFSET_IN_TARGET: f64 = 0.5;
/// The heating-season input above which the machine may heat (`> 0.5`).
pub const HEATING_SEASON_THRESHOLD: f64 = 0.5;
/// The storage temperature modifier of the own-need decision, in K.
pub const NO_RAISE_IN_KELVIN: f64 = 0.0;
/// Zero electrical power, in W: the target outside PV mode and the full-load floor.
pub const ZERO_POWER_IN_WATT: f64 = 0.0;
/// Control mode 1: heating and off.
pub const ON_OFF_CONTROL_MODE: i64 = 1;
/// Control mode 2: heating, cooling and off.
pub const HEATING_COOLING_OFF_CONTROL_MODE: i64 = 2;

/// `HeatPumpSpaceHeatingMode`: the modes of the controller, with the `State_SH` values it publishes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(i64)]
pub enum HeatPumpSpaceHeatingMode {
    /// `COOLING = -1`: cooling through the floor, only in control mode 2.
    Cooling = -1,
    /// `OFF = 0`: neither heating nor cooling.
    Off = 0,
    /// `HEATING = 1`: heating.
    Heating = 1,
}

impl HeatPumpSpaceHeatingMode {
    /// Python's `HeatPumpSpaceHeatingMode.COOLING`.
    pub const COOLING: Self = Self::Cooling;
    /// Python's `HeatPumpSpaceHeatingMode.OFF`.
    pub const OFF: Self = Self::Off;
    /// Python's `HeatPumpSpaceHeatingMode.HEATING`.
    pub const HEATING: Self = Self::Heating;

    /// `mode.value`: the int Python publishes as `State_SH`.
    pub fn value(self) -> i64 {
        self as i64
    }

    /// Python's `repr` of the enum member, for the refusal of control mode 1's impossible cooling state.
    pub fn python_repr(self) -> &'static str {
        match self {
            Self::Cooling => "<HeatPumpSpaceHeatingMode.COOLING: -1>",
            Self::Off => "<HeatPumpSpaceHeatingMode.OFF: 0>",
            Self::Heating => "<HeatPumpSpaceHeatingMode.HEATING: 1>",
        }
    }

    /// A snapshot's or hand-over's int as the mode it stands for.
    fn from_number(number: i64) -> Option<Self> {
        match number {
            -1 => Some(Self::COOLING),
            0 => Some(Self::OFF),
            1 => Some(Self::HEATING),
            _ => None,
        }
    }
}

impl StateField for HeatPumpSpaceHeatingMode {
    const KIND: Kind = Kind::Int;

    fn to_state_value(self) -> StateValue {
        StateValue::Int(self.value())
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        let number = i64::from_state_value(value, path)?;
        Self::from_number(number).ok_or_else(|| {
            Refusal::value_error(format!("The state value {path} should be a HeatPumpSpaceHeatingMode, got {number}."))
        })
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        let number = i64::from_json(value, path)?;
        Self::from_number(number).ok_or_else(|| {
            Refusal::value_error(format!("The hand-over's {path} should be a HeatPumpSpaceHeatingMode, got {number}."))
        })
    }
}

hisim_twin::state_record! {
    /// `HeatPumpSpaceHeatingControllerState`: the controller's whole memory, a `NamedTuple` in Python.
    pub struct HeatPumpSpaceHeatingControllerState {
        /// The hysteresis decision; its int value is published as `State_SH`.
        mode: HeatPumpSpaceHeatingMode,
        /// The fraction of the step the charge is to run, from 0 to 1.
        requested_part_load_ratio_sh: f64,
        /// The buffer temperature the charge aims at, in °C.
        target_temperature_sh_in_celsius: f64,
        /// The hysteresis decision at the switch points without the energy manager's raise.
        mode_without_raise: HeatPumpSpaceHeatingMode,
        /// The ratio that would end the buffer at the target without the raise, from 0 to 1.
        part_load_ratio_without_raise_sh: f64,
        /// The space-heating electricity of the own need in this step, in W.
        own_need_electrical_power_in_watt: f64,
    }
}

/// The `"on"` and `"off"` strings of Python's `summer_heating_mode` and `summer_cooling_mode`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SummerMode {
    /// `"on"`: heating is in season, or it is warm enough to cool.
    On,
    /// `"off"`: heating is out of season, or it is too cold to cool.
    Off,
}

/// The keyword-only arguments of `mode_after_decision`.
#[derive(Debug, Clone, Copy)]
pub struct ModeDecision<'a> {
    /// The mode at the start of the step.
    pub mode: HeatPumpSpaceHeatingMode,
    /// The inputs of this pass, which the season and cooling conditions read.
    pub inputs: &'a [f64],
    /// The buffer's start-of-step temperature, in °C.
    pub water_temperature_input_in_celsius: f64,
    /// The heating curve's flow temperature, in °C.
    pub set_heating_flow_temperature_in_celsius: f64,
    /// The energy manager's raise of the band, in K; 0 for the own need.
    pub storage_temperature_modifier: f64,
}

/// The keyword-only arguments of `space_heating_target_temperature_in_celsius`.
#[derive(Debug, Clone, Copy)]
pub struct TargetTemperature {
    /// The heating curve's supply temperature, in °C.
    pub supply_temperature_set_in_celsius: f64,
    /// The energy manager's raise of the buffer, in K.
    pub storage_temperature_modifier_in_kelvin: f64,
    /// The upper half of the hysteresis band, in K.
    pub upper_temperature_offset_in_kelvin: f64,
}

/// The arguments of `heating_switch_temperatures_in_celsius`, all temperatures in °C or K.
#[derive(Debug, Clone, Copy)]
pub struct HeatingBand {
    /// The heating curve's flow temperature, in °C.
    pub set_heating_flow_temperature_in_celsius: f64,
    /// The upper half of the band, in K.
    pub upper_temperature_offset_for_state_conditions_in_celsius: f64,
    /// The lower half of the band, in K.
    pub lower_temperature_offset_for_state_conditions_in_celsius: f64,
    /// The energy manager's raise of the band, in K.
    pub storage_temperature_modifier: f64,
}

/// The two switch points `heating_switch_temperatures_in_celsius` returns, in °C.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SwitchTemperatures {
    /// The water temperature at which an idle machine starts heating, in °C.
    pub switch_on_in_celsius: f64,
    /// The water temperature at which a heating machine stops, in °C.
    pub switch_off_in_celsius: f64,
}

/// The keyword-only arguments of `conditions_on_off`.
#[derive(Debug, Clone, Copy)]
pub struct ConditionsOnOff {
    /// The mode at the start of the step.
    pub mode: HeatPumpSpaceHeatingMode,
    /// The buffer's start-of-step temperature, in °C.
    pub water_temperature_input_in_celsius: f64,
    /// The heating curve's flow temperature, in °C.
    pub set_heating_flow_temperature_in_celsius: f64,
    /// Whether the heating season is on.
    pub summer_heating_mode: SummerMode,
    /// The energy manager's raise of the band, in K.
    pub storage_temperature_modifier: f64,
    /// The upper half of the band, in K.
    pub upper_temperature_offset_for_state_conditions_in_celsius: f64,
    /// The lower half of the band, in K.
    pub lower_temperature_offset_for_state_conditions_in_celsius: f64,
}

/// The keyword-only arguments of `conditions_heating_cooling_off`.
#[derive(Debug, Clone, Copy)]
pub struct ConditionsHeatingCoolingOff {
    /// The mode at the start of the step.
    pub mode: HeatPumpSpaceHeatingMode,
    /// The buffer's start-of-step temperature, in °C.
    pub water_temperature_input_in_celsius: f64,
    /// The heating curve's flow temperature, in °C; also the cooling set temperature.
    pub set_heating_flow_temperature_in_celsius: f64,
    /// Whether the heating season is on.
    pub summer_heating_mode: SummerMode,
    /// Whether it is warm enough to cool.
    pub summer_cooling_mode: SummerMode,
    /// The energy manager's raise of the heating band, in K.
    pub storage_temperature_modifier: f64,
    /// The upper half of the band, in K.
    pub upper_temperature_offset_for_state_conditions_in_celsius: f64,
    /// The lower half of the band, in K.
    pub lower_temperature_offset_for_state_conditions_in_celsius: f64,
}

/// The arguments of `heating_is_due`.
#[derive(Debug, Clone, Copy)]
pub struct HeatingDue {
    /// The buffer's start-of-step temperature, in °C.
    pub water_temperature_input_in_celsius: f64,
    /// The switch-on point of the band, in °C.
    pub switch_on_temperature_in_celsius: f64,
    /// Whether the heating season is on.
    pub summer_heating_mode: SummerMode,
}

/// The keyword-only arguments of `pv_mode_part_load_ratio`.
#[derive(Debug, Clone, Copy)]
pub struct PvModeRatios {
    /// The own need's ratio, without the raise, from 0 to 1.
    pub own_part_load_ratio: f64,
    /// The energy manager's power target, in W; 0 outside PV mode.
    pub electrical_power_target_in_watt: f64,
    /// The heat pump's full-load space-heating electricity, in W.
    pub full_load_electrical_power_in_watt: f64,
    /// The ratio that ends the buffer at its raised target, from 0 to 1.
    pub raised_part_load_ratio: f64,
}

/// The fields of the configuration and of `__init__` the step reads.
#[derive(Debug, Clone, Copy)]
pub struct SpaceHeatingControllerConfig {
    /// Which control law runs: 1 is heating/off, 2 adds a cooling state.
    pub mode: i64,
    /// How far the water may rise above the flow temperature before heating ends, in K.
    pub upper_temperature_offset_for_state_conditions_in_celsius: f64,
    /// How far it may fall below that flow temperature before heating starts, in K.
    pub lower_temperature_offset_for_state_conditions_in_celsius: f64,
    /// The building's set temperature, which floors the band, in °C.
    pub set_heating_temperature_for_building_in_celsius: f64,
    /// The daily outside temperature below which control mode 2 does not cool, in °C; `None` allows any weather.
    pub set_cooling_threshold_outside_temperature_in_celsius: Option<f64>,
}

impl SpaceHeatingControllerConfig {
    /// Read the step's parameters from the attributes, which hold what `build()` set on the component.
    ///
    /// The cooling threshold comes from the configuration: the step reads it on `heatpump_controller_config` and
    /// the hand-over writes Python's `None` as `null`. `build()` refuses a control law other than 1 or 2 when the
    /// component is built, so the twin refuses such a hand-over at construction.
    ///
    /// # Errors
    /// A `ValueError` refusal if a value is missing, of the wrong kind, or describes another control law.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let mode = handover.attributes.i64("mode")?;
        if mode != ON_OFF_CONTROL_MODE && mode != HEATING_COOLING_OFF_CONTROL_MODE {
            return Err(Refusal::value_error(format!(
                "{}: the space-heating controller's mode must be 1 (on/off) or 2 (heating, cooling, off), got {mode}.",
                handover.component_name
            )));
        }
        Ok(Self {
            mode,
            upper_temperature_offset_for_state_conditions_in_celsius: handover
                .attributes
                .f64("upper_temperature_offset_for_state_conditions_in_celsius")?,
            lower_temperature_offset_for_state_conditions_in_celsius: handover
                .attributes
                .f64("lower_temperature_offset_for_state_conditions_in_celsius")?,
            set_heating_temperature_for_building_in_celsius: handover
                .attributes
                .f64("set_heating_temperature_for_building_in_celsius")?,
            set_cooling_threshold_outside_temperature_in_celsius: handover
                .config
                .optional_f64("set_cooling_threshold_outside_temperature_in_celsius")?,
        })
    }
}

/// `MoreAdvancedHeatPumpHPLibControllerSpaceHeating`: the controller's configuration, ports and part-load control.
#[derive(Debug)]
pub struct SpaceHeatingController {
    /// The component's runtime name, which a refusal of control mode 1's cooling state names.
    component_name: String,
    /// The step's parameters.
    config: SpaceHeatingControllerConfig,
    /// The controller's own inputs.
    inputs: ControllerInputs,
    /// The controller's own outputs.
    outputs: ControllerOutputs,
    /// `space_heating_part_load`: the part of the controller that commands and holds the requested ratio.
    space_heating_part_load: StartOfStepPartLoadControl,
}

impl SpaceHeatingController {
    /// Build the controller from the hand-over's attributes, ports and the class's extra.
    ///
    /// # Errors
    /// A `ValueError` refusal if a value or port is missing or of the wrong type.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        Ok(Self {
            component_name: handover.component_name.clone(),
            config: SpaceHeatingControllerConfig::from_handover(handover)?,
            inputs: ControllerInputs::bind(handover)?,
            outputs: ControllerOutputs::bind(handover)?,
            space_heating_part_load: StartOfStepPartLoadControl::from_handover(handover)?,
        })
    }

    /// `mode_after_decision`: return the mode after one decision of the configured control law.
    ///
    /// The heating season is read for both laws; control mode 2 also reads the daily outside temperature for its
    /// cooling condition. `decide` calls this twice, with the modifier and without it for the own need.
    ///
    /// # Errors
    /// A `ValueError` refusal for a control law other than 1 or 2, or a day exactly at the cooling threshold.
    pub fn mode_after_decision(&self, request: &ModeDecision<'_>) -> Result<HeatPumpSpaceHeatingMode, Refusal> {
        let summer_heating_mode = if self.inputs.heating_season.value(request.inputs) > HEATING_SEASON_THRESHOLD {
            SummerMode::On
        } else {
            SummerMode::Off
        };
        if self.config.mode == ON_OFF_CONTROL_MODE {
            return self.conditions_on_off(&ConditionsOnOff {
                mode: request.mode,
                water_temperature_input_in_celsius: request.water_temperature_input_in_celsius,
                set_heating_flow_temperature_in_celsius: request.set_heating_flow_temperature_in_celsius,
                summer_heating_mode,
                storage_temperature_modifier: request.storage_temperature_modifier,
                upper_temperature_offset_for_state_conditions_in_celsius: self
                    .config
                    .upper_temperature_offset_for_state_conditions_in_celsius,
                lower_temperature_offset_for_state_conditions_in_celsius: self
                    .config
                    .lower_temperature_offset_for_state_conditions_in_celsius,
            });
        }
        if self.config.mode == HEATING_COOLING_OFF_CONTROL_MODE {
            let daily_average_outside_temperature_in_celsius =
                self.inputs.daily_avg_outside_temperature_input.value(request.inputs);
            let summer_cooling_mode = self.summer_cooling_condition(daily_average_outside_temperature_in_celsius)?;
            return self.conditions_heating_cooling_off(&ConditionsHeatingCoolingOff {
                mode: request.mode,
                water_temperature_input_in_celsius: request.water_temperature_input_in_celsius,
                set_heating_flow_temperature_in_celsius: request.set_heating_flow_temperature_in_celsius,
                summer_heating_mode,
                summer_cooling_mode,
                storage_temperature_modifier: request.storage_temperature_modifier,
                upper_temperature_offset_for_state_conditions_in_celsius: self
                    .config
                    .upper_temperature_offset_for_state_conditions_in_celsius,
                lower_temperature_offset_for_state_conditions_in_celsius: self
                    .config
                    .lower_temperature_offset_for_state_conditions_in_celsius,
            });
        }
        Err(Refusal::value_error(format!(
            "The space-heating controller's mode must be 1 or 2, got {}.",
            self.config.mode
        )))
    }

    /// `pv_mode_part_load_ratio`: return the requested ratio from the own need, the PV target and the raised ratio.
    ///
    /// Outside PV mode (a target of 0) the raised ratio stands. In PV mode the heat pump runs at least its own
    /// need's ratio and at most the target's share of its full load, capped by the raised ratio.
    ///
    /// # Errors
    /// A `ValueError` refusal for a ratio outside [0, 1], a negative target, or a target with a full load <= 0 W.
    pub fn pv_mode_part_load_ratio(ratios: &PvModeRatios) -> Result<f64, Refusal> {
        PartLoadRule::validated_ratio(ratios.own_part_load_ratio, "The own need's part-load ratio")?;
        PartLoadRule::validated_ratio(ratios.raised_part_load_ratio, "The raised part-load ratio")?;
        if ratios.electrical_power_target_in_watt < ZERO_POWER_IN_WATT {
            return Err(Refusal::value_error(format!(
                "The energy manager's power target must not be negative, got {} W.",
                py_float_repr(ratios.electrical_power_target_in_watt)
            )));
        }
        if ratios.electrical_power_target_in_watt == ZERO_POWER_IN_WATT {
            return Ok(ratios.raised_part_load_ratio);
        }
        if ratios.full_load_electrical_power_in_watt <= ZERO_POWER_IN_WATT {
            return Err(Refusal::value_error(format!(
                "A power target of {} W needs a full-load electricity above 0 W to turn into a ratio, got {} W.",
                py_float_repr(ratios.electrical_power_target_in_watt),
                py_float_repr(ratios.full_load_electrical_power_in_watt)
            )));
        }
        let target_ratio = ratios.electrical_power_target_in_watt / ratios.full_load_electrical_power_in_watt;
        Ok(py_max(ratios.own_part_load_ratio, py_min(target_ratio, ratios.raised_part_load_ratio)))
    }

    /// `space_heating_target_temperature_in_celsius`: return the buffer temperature a charge aims at, in °C.
    pub fn space_heating_target_temperature_in_celsius(request: &TargetTemperature) -> f64 {
        request.supply_temperature_set_in_celsius
            + request.storage_temperature_modifier_in_kelvin
            + SHARE_OF_UPPER_OFFSET_IN_TARGET * request.upper_temperature_offset_in_kelvin
    }

    /// `heating_switch_temperatures_in_celsius`: return the band's switch-on and switch-off points, in °C.
    ///
    /// The switch-on point is never below the building's set temperature, and the switch-off point is at least
    /// `upper` above it, so a flow request below the room setpoint cannot make the machine toggle every step.
    pub fn heating_switch_temperatures_in_celsius(&self, band: &HeatingBand) -> SwitchTemperatures {
        let switch_on_without_modifier_in_celsius = py_max(
            band.set_heating_flow_temperature_in_celsius
                - band.lower_temperature_offset_for_state_conditions_in_celsius,
            self.config.set_heating_temperature_for_building_in_celsius,
        );
        let switch_off_without_modifier_in_celsius =
            py_max(band.set_heating_flow_temperature_in_celsius, switch_on_without_modifier_in_celsius)
                + band.upper_temperature_offset_for_state_conditions_in_celsius;
        SwitchTemperatures {
            switch_on_in_celsius: switch_on_without_modifier_in_celsius + band.storage_temperature_modifier,
            switch_off_in_celsius: switch_off_without_modifier_in_celsius + band.storage_temperature_modifier,
        }
    }

    /// `heating_is_due`: return whether an idle machine starts heating below the switch-on point in season.
    pub fn heating_is_due(due: &HeatingDue) -> bool {
        due.water_temperature_input_in_celsius < due.switch_on_temperature_in_celsius
            && due.summer_heating_mode == SummerMode::On
    }

    /// `conditions_on_off`: return control mode 1's mode after one decision on the buffer's start temperature.
    ///
    /// # Errors
    /// A `ValueError` refusal for a cooling state, which control mode 1 never decides.
    pub fn conditions_on_off(&self, conditions: &ConditionsOnOff) -> Result<HeatPumpSpaceHeatingMode, Refusal> {
        let switch = self.heating_switch_temperatures_in_celsius(&HeatingBand {
            set_heating_flow_temperature_in_celsius: conditions.set_heating_flow_temperature_in_celsius,
            upper_temperature_offset_for_state_conditions_in_celsius: conditions
                .upper_temperature_offset_for_state_conditions_in_celsius,
            lower_temperature_offset_for_state_conditions_in_celsius: conditions
                .lower_temperature_offset_for_state_conditions_in_celsius,
            storage_temperature_modifier: conditions.storage_temperature_modifier,
        });
        if conditions.mode == HeatPumpSpaceHeatingMode::HEATING {
            let heating_ends = conditions.water_temperature_input_in_celsius > switch.switch_off_in_celsius
                || conditions.summer_heating_mode == SummerMode::Off;
            return Ok(if heating_ends { HeatPumpSpaceHeatingMode::OFF } else { conditions.mode });
        }
        if conditions.mode == HeatPumpSpaceHeatingMode::OFF {
            let heating_starts = Self::heating_is_due(&HeatingDue {
                water_temperature_input_in_celsius: conditions.water_temperature_input_in_celsius,
                switch_on_temperature_in_celsius: switch.switch_on_in_celsius,
                summer_heating_mode: conditions.summer_heating_mode,
            });
            return Ok(if heating_starts { HeatPumpSpaceHeatingMode::HEATING } else { conditions.mode });
        }
        Err(Refusal::value_error(format!(
            "{}: control mode 1 has no mode {}.",
            self.component_name,
            conditions.mode.python_repr()
        )))
    }

    /// `conditions_heating_cooling_off`: return control mode 2's mode after one decision.
    pub fn conditions_heating_cooling_off(
        &self,
        conditions: &ConditionsHeatingCoolingOff,
    ) -> Result<HeatPumpSpaceHeatingMode, Refusal> {
        // The storage modifier raises the heating band only; the cooling set points stay as Python leaves them.
        let cooling_set_temperature = conditions.set_heating_flow_temperature_in_celsius;
        let switch = self.heating_switch_temperatures_in_celsius(&HeatingBand {
            set_heating_flow_temperature_in_celsius: conditions.set_heating_flow_temperature_in_celsius,
            upper_temperature_offset_for_state_conditions_in_celsius: conditions
                .upper_temperature_offset_for_state_conditions_in_celsius,
            lower_temperature_offset_for_state_conditions_in_celsius: conditions
                .lower_temperature_offset_for_state_conditions_in_celsius,
            storage_temperature_modifier: conditions.storage_temperature_modifier,
        });
        if conditions.mode == HeatPumpSpaceHeatingMode::HEATING {
            let heating_ends = conditions.water_temperature_input_in_celsius >= switch.switch_off_in_celsius
                || conditions.summer_heating_mode == SummerMode::Off;
            return Ok(if heating_ends { HeatPumpSpaceHeatingMode::OFF } else { conditions.mode });
        }
        if conditions.mode == HeatPumpSpaceHeatingMode::COOLING {
            let cooling_ends = conditions.water_temperature_input_in_celsius
                <= cooling_set_temperature - conditions.lower_temperature_offset_for_state_conditions_in_celsius
                || conditions.summer_cooling_mode == SummerMode::Off;
            return Ok(if cooling_ends { HeatPumpSpaceHeatingMode::OFF } else { conditions.mode });
        }
        if Self::heating_is_due(&HeatingDue {
            water_temperature_input_in_celsius: conditions.water_temperature_input_in_celsius,
            switch_on_temperature_in_celsius: switch.switch_on_in_celsius,
            summer_heating_mode: conditions.summer_heating_mode,
        }) {
            return Ok(HeatPumpSpaceHeatingMode::HEATING);
        }
        let cooling_is_due = conditions.water_temperature_input_in_celsius
            > (cooling_set_temperature + conditions.upper_temperature_offset_for_state_conditions_in_celsius)
            && conditions.summer_cooling_mode == SummerMode::On;
        Ok(if cooling_is_due { HeatPumpSpaceHeatingMode::COOLING } else { conditions.mode })
    }

    /// `summer_cooling_condition`: return `"on"` or `"off"` for control mode 2's daily outside temperature.
    ///
    /// # Errors
    /// A `ValueError` refusal for a day equal to the threshold, or a NaN day (which Python's comparisons reject).
    pub fn summer_cooling_condition(
        &self,
        daily_average_outside_temperature_in_celsius: f64,
    ) -> Result<SummerMode, Refusal> {
        match self.config.set_cooling_threshold_outside_temperature_in_celsius {
            None => Ok(SummerMode::On),
            Some(threshold) if daily_average_outside_temperature_in_celsius > threshold => Ok(SummerMode::On),
            Some(threshold) if daily_average_outside_temperature_in_celsius < threshold => Ok(SummerMode::Off),
            Some(threshold) => Err(Refusal::value_error(format!(
                "daily average temperature {}°Cor cooling threshold temperature {}°C is not acceptable.",
                py_float_repr(daily_average_outside_temperature_in_celsius),
                py_float_repr(threshold)
            ))),
        }
    }
}

impl Controller for SpaceHeatingController {
    type State = HeatPumpSpaceHeatingControllerState;

    fn initial_state(&self) -> Self::State {
        HeatPumpSpaceHeatingControllerState {
            mode: HeatPumpSpaceHeatingMode::OFF,
            requested_part_load_ratio_sh: 0.0,
            target_temperature_sh_in_celsius: 0.0,
            mode_without_raise: HeatPumpSpaceHeatingMode::OFF,
            part_load_ratio_without_raise_sh: 1.0,
            own_need_electrical_power_in_watt: 0.0,
        }
    }

    fn decide(&self, _step: Step, inputs: &[f64], state: &Self::State) -> Result<Self::State, Refusal> {
        let water_temperature_input_in_celsius = self.inputs.water_temperature_input.value(inputs);
        let heating_flow_temperature_from_heat_distribution_system = self.inputs.supply_temperature_set.value(inputs);
        let storage_temperature_modifier = self.inputs.simple_hot_water_storage_temperature_modifier.value(inputs);
        let mode = self.mode_after_decision(&ModeDecision {
            mode: state.mode,
            inputs,
            water_temperature_input_in_celsius,
            set_heating_flow_temperature_in_celsius: heating_flow_temperature_from_heat_distribution_system,
            storage_temperature_modifier,
        })?;
        let mode_without_raise = self.mode_after_decision(&ModeDecision {
            mode: state.mode_without_raise,
            inputs,
            water_temperature_input_in_celsius,
            set_heating_flow_temperature_in_celsius: heating_flow_temperature_from_heat_distribution_system,
            storage_temperature_modifier: NO_RAISE_IN_KELVIN,
        })?;
        let target_temperature_in_celsius = Self::space_heating_target_temperature_in_celsius(&TargetTemperature {
            supply_temperature_set_in_celsius: heating_flow_temperature_from_heat_distribution_system,
            storage_temperature_modifier_in_kelvin: storage_temperature_modifier,
            upper_temperature_offset_in_kelvin: self.config.upper_temperature_offset_for_state_conditions_in_celsius,
        });
        let mut requested_part_load_ratio = self.space_heating_part_load.next_requested_raising_ratio(
            inputs,
            mode == HeatPumpSpaceHeatingMode::HEATING,
            target_temperature_in_celsius,
        )?;
        let own_part_load_ratio = if mode_without_raise == HeatPumpSpaceHeatingMode::HEATING {
            state.part_load_ratio_without_raise_sh
        } else {
            0.0
        };
        let full_load_electrical_power_in_watt =
            self.inputs.electrical_power_at_full_load_space_heating_in_watt.value(inputs);
        if mode == HeatPumpSpaceHeatingMode::HEATING {
            requested_part_load_ratio = Self::pv_mode_part_load_ratio(&PvModeRatios {
                own_part_load_ratio,
                electrical_power_target_in_watt: self
                    .inputs
                    .electrical_power_target_from_energy_manager_in_watt
                    .value(inputs),
                full_load_electrical_power_in_watt,
                raised_part_load_ratio: requested_part_load_ratio,
            })?;
        }
        let target_without_raise_in_celsius = Self::space_heating_target_temperature_in_celsius(&TargetTemperature {
            supply_temperature_set_in_celsius: heating_flow_temperature_from_heat_distribution_system,
            storage_temperature_modifier_in_kelvin: NO_RAISE_IN_KELVIN,
            upper_temperature_offset_in_kelvin: self.config.upper_temperature_offset_for_state_conditions_in_celsius,
        });
        let part_load_ratio_without_raise_sh =
            self.space_heating_part_load.next_requested_raising_ratio(inputs, true, target_without_raise_in_celsius)?;
        Ok(HeatPumpSpaceHeatingControllerState {
            mode,
            requested_part_load_ratio_sh: requested_part_load_ratio,
            target_temperature_sh_in_celsius: target_temperature_in_celsius,
            mode_without_raise,
            part_load_ratio_without_raise_sh,
            own_need_electrical_power_in_watt: own_part_load_ratio * full_load_electrical_power_in_watt,
        })
    }

    fn publish(&self, _inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
        outputs.set(self.outputs.state, state.mode.value() as f64);
        outputs.set(self.space_heating_part_load.requested_ratio, state.requested_part_load_ratio_sh);
        if let Some(target) = self.space_heating_part_load.target {
            outputs.set(target, state.target_temperature_sh_in_celsius);
        }
        outputs.set(self.outputs.own_need_electrical_power_in_watt, state.own_need_electrical_power_in_watt);
        Ok(())
    }

    fn publish_forced(&self, inputs: &[f64], outputs: &mut Outputs, state: &Self::State) -> Result<(), Refusal> {
        self.publish(inputs, outputs, state)?;
        self.space_heating_part_load.publish_held(inputs, outputs)
    }
}

/// HiSim's space-heating controller as a Rust twin of its Python step.
pub struct HeatPumpControllerShTwin {
    /// The controller's configuration, ports, part-load control and its `decide`/`publish` laws.
    controller: SpaceHeatingController,
    /// The explicit-state lifecycle: the two references to the controller's one state record.
    lifecycle: ExplicitStateController<HeatPumpSpaceHeatingControllerState>,
}

impl Twin for HeatPumpControllerShTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let controller = SpaceHeatingController::from_handover(handover)?;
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
