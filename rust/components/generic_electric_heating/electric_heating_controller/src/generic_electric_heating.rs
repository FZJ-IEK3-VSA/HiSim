//! `hisim/components/generic_electric_heating.py`: the direct electric heater's controller as a whole component.
//!
//! `ElectricHeatingControllerConfig` is read here, in its Python declaration order, from the configuration the reader
//! has already decoded, resolved and validated. `build` derives the warm-water aim, refuses an invalid hysteresis,
//! derives the hot-water supply set temperature and starts in the off mode with the same mode saved as the previous
//! one. `i_prepare_simulation` is Python's `pass`. One unforced pass reads the tank's start-of-step temperature and
//! the heating season, picks the mode through the diverter valve and publishes the lift, the constant supply set
//! temperature and the mode's number. A forced pass publishes nothing and keeps the mode. The whole memory is the
//! mode: `i_save_state` copies it to `previous_controller_mode`, `i_restore_state` copies it back.

use hisim_component::state::StateField;
use hisim_component::{Component, Handover, Kind, Outputs, Refusal, SimulationParameters, StateValue, Step};
use serde_json::Value;

use crate::dual_circuit_system::{
    assertion_refusal, DiverterValve, DualCircuitHotWater, HeatingMode, HysteresisRequest, LiftRequest,
    OperatingModeRequest, SetTemperatureConfig, NO_LIFT_IN_KELVIN,
};
use crate::ports::{ControllerInputs, ControllerOutputs};

/// `warm_water_temperature_aim_in_celsius`: the warm-water temperature a hot-water charge ends at, in °C.
pub const WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS: f64 = 60.0;
/// `water_temperature_input_sh_in_celsius=0`: the electric heater has no space-heating water, in °C.
pub const ARTIFICIAL_SPACE_HEATING_WATER_TEMPERATURE_IN_CELSIUS: f64 = 0.0;
/// `set_temperature_space_heating_in_celsius=60`: the artificial set temperature the heater passes, in °C.
pub const ARTIFICIAL_SPACE_HEATING_SET_TEMPERATURE_IN_CELSIUS: f64 = 60.0;
/// The heating-season input above which space heating runs (`> 0.5`).
pub const HEATING_SEASON_THRESHOLD: f64 = 0.5;
/// The configuration field `require_valid_hysteresis` names in its refusal.
pub const HYSTERESIS_FIELD_NAME: &str = "hysteresis_water_temperature_offset";
/// `controller_description` of the electric heater controller's hysteresis check.
pub const ELECTRIC_HEATER_CONTROLLER_DESCRIPTION: &str = "The electric heater's controller";
/// `determine_operating_mode`'s last branch, which Python's four modes cannot reach.
pub const UNKNOWN_MODE_MESSAGE: &str = "Electric Heating Controller control_signal unknown.";

/// `ElectricHeatingControllerConfig`: the realized fields the constructor and the step read.
///
/// `component_id` is not held: no step reads it, and the configuration's generic decoding and validation belong to
/// the reader, which has already decoded it.
#[derive(Debug, Clone, Copy)]
pub struct ElectricHeatingControllerConfig {
    /// Whether the appliance also prepares domestic hot water, which also declares the tank's temperature input.
    pub with_domestic_hot_water_preparation: bool,
    /// The width of the hot-water hysteresis band, in K; strict JSON writes a non-finite value as `null`.
    pub hysteresis_water_temperature_offset: f64,
    /// Whether space heating and hot water may be served in one step.
    pub parallel_space_heating_and_dhw_option: bool,
}

impl ElectricHeatingControllerConfig {
    /// Read the realized configuration's fields as the types the Python dataclass declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field that is missing or holds another type.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = &handover.config;
        Ok(Self {
            with_domestic_hot_water_preparation: config.bool("with_domestic_hot_water_preparation")?,
            hysteresis_water_temperature_offset: config.f64_or_nan("hysteresis_water_temperature_offset")?,
            parallel_space_heating_and_dhw_option: config.bool("parallel_space_heating_and_dhw_option")?,
        })
    }
}

impl StateField for HeatingMode {
    const KIND: Kind = Kind::Int;

    fn to_state_value(self) -> StateValue {
        StateValue::Int(self.value())
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        let number = i64::from_state_value(value, path)?;
        // Python's last `else` in `determine_operating_mode` is unreachable from the four modes; a debug snapshot is
        // the only way to hold another number, and the step then raises this ValueError.
        Self::from_number(number).ok_or_else(|| Refusal::value_error(UNKNOWN_MODE_MESSAGE))
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        let number = i64::from_json(value, path)?;
        Self::from_number(number).ok_or_else(|| {
            Refusal::value_error(format!("The hand-over's {path} should be a HeatingMode, got {number}."))
        })
    }
}

/// `ElectricHeatingController`: its configuration, the run's parameters, the values `build` derives, its ports and
/// its whole memory, the mode and the mode saved at the start of the timestep.
#[derive(Debug, Clone)]
pub struct ElectricHeatingControllerTwin {
    /// `self.config`: the realized configuration's fields the constructor and the step read.
    pub config: ElectricHeatingControllerConfig,
    /// `self.my_simulation_parameters`: the run's parameters the whole component is built with.
    pub my_simulation_parameters: SimulationParameters,
    /// `warm_water_temperature_aim_in_celsius`: the warm-water temperature a charge ends at, in °C.
    pub warm_water_temperature_aim_in_celsius: f64,
    /// `hot_water_supply_temperature_set_in_celsius`: the aim plus the hysteresis, in °C.
    pub hot_water_supply_temperature_set_in_celsius: f64,
    /// The controller's inputs, bound to their positions in the hand-over once.
    pub inputs: ControllerInputs,
    /// The controller's outputs, bound to their positions in the hand-over once.
    pub outputs: ControllerOutputs,
    /// `controller_mode`: the mode of the current pass.
    pub controller_mode: HeatingMode,
    /// `previous_controller_mode`: the mode the timestep began with.
    pub previous_controller_mode: HeatingMode,
}

impl ElectricHeatingControllerTwin {
    /// `__init__` and `build` from the whole component's interface: read the configuration and the run's parameters,
    /// check the hysteresis, derive the supply set temperature, bind the ports and start in the off mode.
    ///
    /// Python's default connections belong to the wiring layer, which the hand-over has already applied.
    ///
    /// # Errors
    /// A `ValueError` refusal for an invalid hysteresis, a missing simulation parameter, a missing port, or a
    /// hot-water configuration without the tank's start-temperature input.
    fn build(handover: &Handover) -> Result<Self, Refusal> {
        let config = ElectricHeatingControllerConfig::from_handover(handover)?;
        let my_simulation_parameters = handover.parameters()?.clone();
        let warm_water_temperature_aim_in_celsius = WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS;
        DiverterValve::require_valid_hysteresis(&HysteresisRequest {
            hysteresis_in_kelvin: config.hysteresis_water_temperature_offset,
            set_temperature_in_celsius: warm_water_temperature_aim_in_celsius,
            field_name: HYSTERESIS_FIELD_NAME,
            controller_description: ELECTRIC_HEATER_CONTROLLER_DESCRIPTION,
        })?;
        let hot_water_supply_temperature_set_in_celsius =
            warm_water_temperature_aim_in_celsius + config.hysteresis_water_temperature_offset;
        let inputs = ControllerInputs::bind(handover)?;
        if config.with_domestic_hot_water_preparation && inputs.water_temperature_input_channel_dhw.is_none() {
            return Err(Refusal::value_error(format!(
                "The hand-over of {} has no input WaterTemperatureInputFromWarmWaterStorage; it has {:?}.",
                handover.component_name, handover.input_names
            )));
        }
        let outputs = ControllerOutputs::bind(handover)?;
        Ok(Self {
            config,
            my_simulation_parameters,
            warm_water_temperature_aim_in_celsius,
            hot_water_supply_temperature_set_in_celsius,
            inputs,
            outputs,
            controller_mode: HeatingMode::Off,
            previous_controller_mode: HeatingMode::Off,
        })
    }

    /// `i_prepare_simulation`: Python's preparation is `pass`, so nothing follows the construction.
    fn i_prepare_simulation(&self) {}

    /// The tank's start-of-step temperature when the configuration declares its input, in °C; `None` otherwise.
    ///
    /// # Errors
    /// A `ValueError` refusal if the input the constructor required is missing after all.
    fn tank_temperature_in_celsius(&self, inputs: &[f64]) -> Result<Option<f64>, Refusal> {
        if !self.config.with_domestic_hot_water_preparation {
            return Ok(None);
        }
        let port = self.inputs.water_temperature_input_channel_dhw.ok_or_else(|| {
            Refusal::value_error("The controller has no input WaterTemperatureInputFromWarmWaterStorage.".to_string())
        })?;
        Ok(Some(port.value(inputs)))
    }

    /// `determine_operating_mode`: set `controller_mode` through the diverter valve and return the hot-water lift.
    ///
    /// Python's four branches are paired here by their identical bodies. Its last `else` (an unknown mode) cannot be
    /// reached from the four modes; `HeatingMode::from_state_value` raises its `ValueError` for a snapshot instead.
    ///
    /// # Errors
    /// An `AssertionError` refusal where Python asserts a tank temperature the constructor always provides, or a
    /// `ValueError` for a mode the snapshot holds that Python's enum does not name.
    pub fn determine_operating_mode(
        &mut self,
        is_heating_season: bool,
        dhw_current_temperature_deg_c: Option<f64>,
    ) -> Result<f64, Refusal> {
        self.controller_mode = DiverterValve::determine_operating_mode(&OperatingModeRequest {
            with_domestic_hot_water_preparation: self.config.with_domestic_hot_water_preparation,
            current_controller_mode: self.controller_mode,
            is_heating_season,
            water_temperature_input_sh_in_celsius: ARTIFICIAL_SPACE_HEATING_WATER_TEMPERATURE_IN_CELSIUS,
            water_temperature_input_dhw_in_celsius: if self.config.with_domestic_hot_water_preparation {
                dhw_current_temperature_deg_c
            } else {
                None
            },
            set_temperatures: SetTemperatureConfig {
                set_temperature_space_heating_in_celsius: ARTIFICIAL_SPACE_HEATING_SET_TEMPERATURE_IN_CELSIUS,
                set_temperature_dhw_in_celsius: Some(self.warm_water_temperature_aim_in_celsius),
                hysteresis_water_temperature_offset_in_celsius: Some(self.config.hysteresis_water_temperature_offset),
            },
            parallel_space_heating_and_dhw_option: self.config.parallel_space_heating_and_dhw_option,
        })?;
        match self.controller_mode {
            HeatingMode::SpaceHeating | HeatingMode::Off => Ok(NO_LIFT_IN_KELVIN),
            HeatingMode::DomesticHotWater | HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel => {
                self.hot_water_lift_in_kelvin(dhw_current_temperature_deg_c)
            }
        }
    }

    /// `DualCircuitHotWater.lift_in_kelvin` for a charging mode, with Python's assert of the tank's temperature.
    ///
    /// # Errors
    /// An `AssertionError` refusal where Python asserts a value the constructor always provides.
    fn hot_water_lift_in_kelvin(&self, dhw_current_temperature_deg_c: Option<f64>) -> Result<f64, Refusal> {
        let storage_temperature_in_celsius = dhw_current_temperature_deg_c.ok_or_else(assertion_refusal)?;
        Ok(DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
            aim_temperature_in_celsius: self.warm_water_temperature_aim_in_celsius,
            storage_temperature_in_celsius,
            hysteresis_in_kelvin: self.config.hysteresis_water_temperature_offset,
        }))
    }
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for ElectricHeatingControllerTwin {}

impl Component for ElectricHeatingControllerTwin {
    /// Build from the realized configuration, `handover.parameters()?` and the ports as wired, then prepare.
    ///
    /// # Errors
    /// A `ValueError` refusal wherever the constructor refuses.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let twin = Self::build(handover)?;
        twin.i_prepare_simulation();
        Ok(twin)
    }

    /// `i_simulate`: under forced convergence return before reading an input; otherwise decide the mode and publish
    /// the lift, the constant supply set temperature and the mode's number as a float.
    ///
    /// # Errors
    /// A refusal where `determine_operating_mode` refuses.
    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if step.force_convergence {
            return Ok(());
        }
        let water_temperature_input_from_warm_water_storage_in_celsius = self.tank_temperature_in_celsius(inputs)?;
        let is_heating_season = self.inputs.heating_season_channel.value(inputs) > HEATING_SEASON_THRESHOLD;
        let delta_temperature_for_dhw_in_celsius = self
            .determine_operating_mode(is_heating_season, water_temperature_input_from_warm_water_storage_in_celsius)?;
        outputs.set(
            self.outputs.delta_temperature_for_dhw_to_electric_heating_channel,
            delta_temperature_for_dhw_in_celsius,
        );
        outputs.set(
            self.outputs.supply_temperature_set_for_dhw_in_celsius_channel,
            self.hot_water_supply_temperature_set_in_celsius,
        );
        outputs.set(self.outputs.heating_mode_output_channel, self.controller_mode.value() as f64);
        Ok(())
    }

    /// `i_save_state`: copy the mode into `previous_controller_mode`.
    fn save_state(&mut self) {
        self.previous_controller_mode = self.controller_mode;
    }

    /// `i_restore_state`: copy the mode the timestep began with back into `controller_mode`.
    fn restore_state(&mut self) {
        self.controller_mode = self.previous_controller_mode;
    }

    /// The mode under the two names Python's snapshot gives it, as an int.
    fn get_state(&self) -> Vec<(String, StateValue)> {
        vec![
            ("controller_mode".to_string(), self.controller_mode.to_state_value()),
            ("previous_controller_mode".to_string(), self.previous_controller_mode.to_state_value()),
        ]
    }

    /// Set one of the two modes from a snapshot; a path the controller does not model is ignored, as the contract
    /// says.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value is not an int or names no mode of Python's enum.
    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        match path {
            "controller_mode" => self.controller_mode = HeatingMode::from_state_value(value, path)?,
            "previous_controller_mode" => {
                self.previous_controller_mode = HeatingMode::from_state_value(value, path)?;
            }
            _ => {}
        }
        Ok(())
    }
}
