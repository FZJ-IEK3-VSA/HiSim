//! `DistrictHeatingControllerConfig`, `DistrictHeatingController.build`, `i_simulate`, `determine_operating_mode`,
//! `i_save_state` and `i_restore_state` of `hisim/components/generic_district_heating.py`, as a whole component.
//!
//! The configuration is realized: the reader decoded it and validated its generic fields before the hand-over was
//! written, so `from_handover` reads the three fields the component uses with [`hisim_component::Fields`], at their declared
//! types, and ports the one check `build` makes (the hysteresis) and nothing above it. `build` sets the warm-water aim
//! to 60 °C, refuses an invalid hysteresis and starts in mode `OFF`, saved as the previous mode. Python's
//! `i_prepare_simulation` is a `pass`.
//!
//! The step reads the distribution water, the heating curve's set temperature and, with hot water, the tank's
//! start-of-step temperature; it decides the mode from the mode before, computes the two lifts and publishes them, the
//! hot-water supply set temperature and the mode's value. A forced pass returns before any of that. Every expression
//! keeps Python's order and its comparisons' spelling; [`hisim_component::numbers::py_max`] is Python's `max`.

use hisim_component::numbers::py_max;
use hisim_component::state::StateField;
use hisim_component::{Component, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step};

use crate::dual_circuit_system::{
    DiverterValve, DualCircuitHotWater, HeatingMode, HysteresisRequest, LiftRequest, OperatingModeRequest,
    SetTemperatureConfig,
};
use crate::ports::DistrictHeatingControllerPorts;

/// `build`'s warm-water aim, in °C: the temperature a hot-water charge aims at. Python sets it to 60.0 in `build`.
pub const WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS: f64 = 60.0;

/// The configuration field `build` names in its hysteresis refusal.
pub const HYSTERESIS_FIELD_NAME: &str = "hysteresis_water_temperature_offset_in_celsius";

/// `build`'s description of the controller in its hysteresis refusal.
pub const CONTROLLER_DESCRIPTION: &str = "The district heating controller";

/// `DistrictHeatingControllerConfig`: the three realized fields the component reads.
///
/// `component_id` belongs to the identity the reader has already decoded and checked; the component neither reads nor
/// re-checks it. The other generic checks (a string's `float()`, the simulation window) stay with the reader too.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DistrictHeatingControllerConfig {
    /// Whether the connection also prepares domestic hot water, in which case the controller reads the tank.
    pub with_domestic_hot_water_preparation: bool,
    /// Width of the hysteresis band on the water temperature, in K.
    pub hysteresis_water_temperature_offset_in_celsius: f64,
    /// Whether space heating and hot water may be served in the same step.
    pub parallel_space_heating_and_dhw_option: bool,
}

impl DistrictHeatingControllerConfig {
    /// Read the realized configuration, each field at the type its class declares, in its declaration order.
    ///
    /// Strict JSON writes a non-finite float as `null`; [`hisim_component::Fields::f64_or_nan`] reads that as a NaN, which
    /// `require_valid_hysteresis` then refuses with Python's message.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first field that is missing or holds another type.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = &handover.config;
        Ok(Self {
            with_domestic_hot_water_preparation: config.bool("with_domestic_hot_water_preparation")?,
            hysteresis_water_temperature_offset_in_celsius: config
                .f64_or_nan("hysteresis_water_temperature_offset_in_celsius")?,
            parallel_space_heating_and_dhw_option: config.bool("parallel_space_heating_and_dhw_option")?,
        })
    }
}

/// `DistrictHeatingControllerTwin`: `hisim/components/generic_district_heating.py`'s `DistrictHeatingController` as a
/// whole Rust component.
///
/// Its whole memory is `controller_mode` and `previous_controller_mode`, both `HeatingMode::Off` after `build`. A save
/// copies the former into the latter and a restore copies it back, so every pass of a timestep decides from the mode
/// the timestep began with. The run's parameters are held as Python's `__init__` holds them; this component's step
/// reads no value from them.
#[derive(Debug, Clone)]
pub struct DistrictHeatingControllerTwin {
    /// `self.config`: the realized configuration.
    pub config: DistrictHeatingControllerConfig,
    /// `self.warm_water_temperature_aim_in_celsius`: `build`'s 60 °C aim, in °C.
    pub warm_water_temperature_aim_in_celsius: f64,
    /// `self.my_simulation_parameters`: the run's parameters `__init__` holds.
    pub my_simulation_parameters: SimulationParameters,
    /// `self.controller_mode`: the mode the step decides and publishes.
    pub controller_mode: HeatingMode,
    /// `self.previous_controller_mode`: the mode saved at the start of the timestep.
    pub previous_controller_mode: HeatingMode,
    /// The inputs and outputs of `__init__`, bound to their positions once.
    pub ports: DistrictHeatingControllerPorts,
}

impl DistrictHeatingControllerTwin {
    /// `__init__` and `build`: hold the configuration and the run's parameters, set the aim, refuse an invalid
    /// hysteresis, start in `OFF` with the previous mode equal to it, and bind the ports the configuration declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a configuration `build` refuses, a hand-over that lacks a value of the interface, or
    /// a declared port the wiring does not name.
    pub fn from_interface(handover: &Handover) -> Result<Self, Refusal> {
        let config = DistrictHeatingControllerConfig::from_handover(handover)?;
        let my_simulation_parameters = handover.parameters()?.clone();
        let warm_water_temperature_aim_in_celsius = WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS;
        DiverterValve::require_valid_hysteresis(&HysteresisRequest {
            hysteresis_in_kelvin: config.hysteresis_water_temperature_offset_in_celsius,
            set_temperature_in_celsius: warm_water_temperature_aim_in_celsius,
            field_name: HYSTERESIS_FIELD_NAME,
            controller_description: CONTROLLER_DESCRIPTION,
        })?;
        let controller_mode = HeatingMode::Off;
        let previous_controller_mode = controller_mode;
        let ports = DistrictHeatingControllerPorts::bind(handover, config.with_domestic_hot_water_preparation)?;
        Ok(Self {
            config,
            warm_water_temperature_aim_in_celsius,
            my_simulation_parameters,
            controller_mode,
            previous_controller_mode,
            ports,
        })
    }

    /// `i_prepare_simulation`: Python's preparation is `pass`, so nothing follows the construction.
    pub fn i_prepare_simulation(&self) {}

    /// `determine_operating_mode`: set the mode from the mode before, then return the hot-water and space-heating
    /// lifts of that mode, in Python's order.
    ///
    /// The last `else` of Python's chain is kept as its `ValueError`: it is unreachable from the four modes, but a
    /// mode outside them must not silently publish zero lifts.
    ///
    /// # Errors
    /// A `ValueError` refusal for an unknown mode; an `AssertionError` refusal where Python asserts that a hot-water
    /// mode has a tank temperature.
    pub fn determine_operating_mode(
        &mut self,
        is_heating_season: bool,
        sh_current_temperature_deg_c: f64,
        sh_set_temperature_deg_c: f64,
        dhw_current_temperature_deg_c: Option<f64>,
    ) -> Result<(f64, f64), Refusal> {
        self.controller_mode = DiverterValve::determine_operating_mode(&OperatingModeRequest {
            with_domestic_hot_water_preparation: self.config.with_domestic_hot_water_preparation,
            current_controller_mode: self.controller_mode,
            is_heating_season,
            water_temperature_input_sh_in_celsius: sh_current_temperature_deg_c,
            water_temperature_input_dhw_in_celsius: if self.config.with_domestic_hot_water_preparation {
                dhw_current_temperature_deg_c
            } else {
                None
            },
            set_temperatures: SetTemperatureConfig {
                set_temperature_space_heating_in_celsius: sh_set_temperature_deg_c,
                set_temperature_dhw_in_celsius: Some(self.warm_water_temperature_aim_in_celsius),
                hysteresis_water_temperature_offset_in_celsius: Some(
                    self.config.hysteresis_water_temperature_offset_in_celsius,
                ),
            },
            parallel_space_heating_and_dhw_option: self.config.parallel_space_heating_and_dhw_option,
        })?;
        self.lifts(sh_current_temperature_deg_c, sh_set_temperature_deg_c, dhw_current_temperature_deg_c)
    }

    /// The two lifts Python computes after the mode: space heating's `float(max(set - water, 0.0))`, hot water's
    /// `lift_in_kelvin`, and 0.0 for a circuit the mode does not ask for. `float()` is a no-op on Rust's `f64`.
    ///
    /// # Errors
    /// A `ValueError` refusal for a mode outside the four, or an `AssertionError` refusal without a tank temperature
    /// where Python asserts one.
    fn lifts(
        &self,
        sh_current_temperature_deg_c: f64,
        sh_set_temperature_deg_c: f64,
        dhw_current_temperature_deg_c: Option<f64>,
    ) -> Result<(f64, f64), Refusal> {
        let space_heating_lift = || py_max(sh_set_temperature_deg_c - sh_current_temperature_deg_c, 0.0);
        if self.controller_mode == HeatingMode::SpaceHeating {
            Ok((0.0, space_heating_lift()))
        } else if self.controller_mode == HeatingMode::DomesticHotWater {
            Ok((self.hot_water_lift(dhw_current_temperature_deg_c)?, 0.0))
        } else if self.controller_mode == HeatingMode::Off {
            Ok((0.0, 0.0))
        } else if self.controller_mode == HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel {
            Ok((self.hot_water_lift(dhw_current_temperature_deg_c)?, space_heating_lift()))
        } else {
            Err(Refusal::value_error("District Heating Controller control_signal unknown."))
        }
    }

    /// `DualCircuitHotWater.lift_in_kelvin` for the tank temperature Python asserts is present in a hot-water mode.
    ///
    /// # Errors
    /// An `AssertionError` refusal if the tank's temperature is missing.
    fn hot_water_lift(&self, dhw_current_temperature_deg_c: Option<f64>) -> Result<f64, Refusal> {
        let storage_temperature_in_celsius = dhw_current_temperature_deg_c
            .ok_or_else(|| Refusal::new("AssertionError", "dhw_current_temperature_deg_c is None."))?;
        Ok(DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
            aim_temperature_in_celsius: self.warm_water_temperature_aim_in_celsius,
            storage_temperature_in_celsius,
            hysteresis_in_kelvin: self.config.hysteresis_water_temperature_offset_in_celsius,
        }))
    }
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for DistrictHeatingControllerTwin {}

impl Component for DistrictHeatingControllerTwin {
    /// Build the whole component from the configuration, the run's parameters and its ports as wired.
    ///
    /// # Errors
    /// A [`Refusal`] for a configuration `build` refuses or a missing interface value.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let twin = Self::from_interface(handover)?;
        twin.i_prepare_simulation();
        Ok(twin)
    }

    /// `i_simulate`: under `force_convergence` return at once, publishing nothing and keeping the mode. Otherwise read
    /// the three or four inputs in Python's order, decide the mode and the lifts, and publish the lifts, the hot-water
    /// supply set temperature (with hot water) and the mode's value.
    ///
    /// # Errors
    /// A [`Refusal`] wherever the Python step raises.
    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if step.force_convergence {
            return Ok(());
        }
        let water_temperature_input_from_heat_distibution_in_celsius =
            self.ports.inputs.water_temperature_input_channel_sh.value(inputs);
        let heating_flow_temperature_from_heat_distribution_in_celsius =
            self.ports.inputs.supply_temperature_set_channel.value(inputs);
        let water_temperature_input_from_warm_water_storage_in_celsius =
            self.ports.hot_water_inputs.map(|ports| ports.water_temperature_input_channel_dhw.value(inputs));
        let is_heating_season = self.ports.inputs.heating_season_channel.value(inputs) > 0.5;
        let (delta_temperature_for_dhw_in_celsius, delta_temperature_for_space_heating_in_celsius) = self
            .determine_operating_mode(
                is_heating_season,
                water_temperature_input_from_heat_distibution_in_celsius,
                heating_flow_temperature_from_heat_distribution_in_celsius,
                water_temperature_input_from_warm_water_storage_in_celsius,
            )?;
        outputs.set(
            self.ports.outputs.delta_temperature_for_dhw_to_district_heating_channel,
            delta_temperature_for_dhw_in_celsius,
        );
        outputs.set(
            self.ports.outputs.delta_temperature_for_sh_to_district_heating_channel,
            delta_temperature_for_space_heating_in_celsius,
        );
        if let Some(water_temperature_input_from_warm_water_storage_in_celsius) =
            water_temperature_input_from_warm_water_storage_in_celsius
        {
            let supply_temperature_set_for_dhw_in_celsius =
                self.ports.hot_water_outputs.map(|ports| ports.supply_temperature_set_for_dhw_in_celsius_channel);
            outputs.set_declared(
                supply_temperature_set_for_dhw_in_celsius,
                "SupplyTemperatureSetForDHWInCelsius",
                water_temperature_input_from_warm_water_storage_in_celsius + delta_temperature_for_dhw_in_celsius,
            )?;
        }
        outputs.set(self.ports.outputs.heating_mode_output_channel, self.controller_mode.value() as f64);
        Ok(())
    }

    /// `i_save_state`: `self.previous_controller_mode = self.controller_mode`.
    fn save_state(&mut self) {
        self.previous_controller_mode = self.controller_mode;
    }

    /// `i_restore_state`: `self.controller_mode = self.previous_controller_mode`.
    fn restore_state(&mut self) {
        self.controller_mode = self.previous_controller_mode;
    }

    /// The component's two modes under the names Python's snapshot gives them, as ints.
    fn get_state(&self) -> Vec<(String, StateValue)> {
        vec![
            ("controller_mode".to_string(), self.controller_mode.to_state_value()),
            ("previous_controller_mode".to_string(), self.previous_controller_mode.to_state_value()),
        ]
    }

    /// Set one of the two modes; a path the component does not model is ignored, as the contract says.
    ///
    /// # Errors
    /// A `ValueError` refusal for a value that names no `HeatingMode` or is no integral number.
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
