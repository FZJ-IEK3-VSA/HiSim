//! `HeatingMode`, `SetTemperatureConfig`, `DiverterValve` and `DualCircuitHotWater.lift_in_kelvin` of
//! `hisim/components/dual_circuit_system.py`, the shared rules the district heating controller's diverter valve uses.
//!
//! The other classes of that Python module belong to other components and are not mirrored here. Python is the master:
//! every comparison keeps its spelling, because a NaN fails every comparison, and every lift keeps Python's order of
//! operations (`max(aim - storage, 0.0) + hysteresis`). `require_valid_hysteresis` is the one check the controller's
//! `build` calls, with its exact refusal text.

use hisim_component::numbers::{py_float_repr, py_max};
use hisim_component::state::StateField;
use hisim_component::{Kind, Refusal, StateValue};
use serde_json::Value;

/// `HeatingMode` (`dual_circuit_system.py`): the valve's four modes, with the numbers the controller publishes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatingMode {
    /// `OFF`: neither circuit asks for heat.
    Off = 0,
    /// `SPACE_HEATING`: the space-heating circuit alone asks for heat.
    SpaceHeating = 1,
    /// `DOMESTIC_HOT_WATER`: the hot-water tank alone is charged.
    DomesticHotWater = 2,
    /// `SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL`: both circuits ask for heat.
    SpaceHeatingAndDomesticHotWaterInParallel = 3,
}

impl HeatingMode {
    /// `HeatingMode.value`: the number the step publishes and the snapshot holds, 0 to 3.
    pub fn value(self) -> i64 {
        self as i64
    }

    /// `DiverterValve.CHARGING_MODES`: whether a hot-water charge is running in this mode, so the latch applies.
    pub fn is_charging(self) -> bool {
        matches!(self, Self::DomesticHotWater | Self::SpaceHeatingAndDomesticHotWaterInParallel)
    }

    /// `HeatingMode(value)`: the member of a snapshot's int.
    ///
    /// # Errors
    /// A `ValueError` refusal for a number that names no mode.
    fn from_number(value: i64, path: &str) -> Result<Self, Refusal> {
        match value {
            0 => Ok(Self::Off),
            1 => Ok(Self::SpaceHeating),
            2 => Ok(Self::DomesticHotWater),
            3 => Ok(Self::SpaceHeatingAndDomesticHotWaterInParallel),
            other => Err(Refusal::value_error(format!("{other} is not a valid HeatingMode for {path}."))),
        }
    }
}

impl StateField for HeatingMode {
    const KIND: Kind = Kind::Int;

    fn to_state_value(self) -> StateValue {
        StateValue::Int(self.value())
    }

    fn from_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Int(number) => Self::from_number(*number, path),
            StateValue::Float(number) if number.fract() == 0.0 => Self::from_number(*number as i64, path),
            other => {
                Err(Refusal::value_error(format!("The state value {path} should be a HeatingMode, got {other:?}.")))
            }
        }
    }

    fn from_json(value: &Value, path: &str) -> Result<Self, Refusal> {
        Self::from_number(<i64 as StateField>::from_json(value, path)?, path)
    }
}

/// `SetTemperatureConfig`: the set temperatures and the hysteresis, in °C (an offset is the same in K).
#[derive(Debug, Clone, Copy)]
pub struct SetTemperatureConfig {
    /// The heating curve's space-heating supply set temperature, in °C.
    pub set_temperature_space_heating_in_celsius: f64,
    /// The warm-water temperature a charge ends at, in °C, or `None` where Python leaves it unset.
    pub set_temperature_dhw_in_celsius: Option<f64>,
    /// The width of the hysteresis band, in K, or `None` where Python leaves it unset.
    pub hysteresis_water_temperature_offset_in_celsius: Option<f64>,
}

/// The keyword-only values of `DiverterValve.determine_operating_mode`.
#[derive(Debug, Clone, Copy)]
pub struct OperatingModeRequest {
    /// Whether the generator has a hot-water tank at all.
    pub with_domestic_hot_water_preparation: bool,
    /// The controller's mode at the start of the step.
    pub current_controller_mode: HeatingMode,
    /// Whether the day is in the heating season.
    pub is_heating_season: bool,
    /// The space-heating water temperature, here the distribution water's, in °C.
    pub water_temperature_input_sh_in_celsius: f64,
    /// The tank's start-of-step temperature, in °C, or `None` without a tank.
    pub water_temperature_input_dhw_in_celsius: Option<f64>,
    /// The set temperatures and the hysteresis.
    pub set_temperatures: SetTemperatureConfig,
    /// Whether both circuits may be heated in one step.
    pub parallel_space_heating_and_dhw_option: bool,
}

/// The keyword-only values of `DiverterValve.space_heating_needed`.
#[derive(Debug, Clone, Copy)]
pub struct SpaceHeatingRequest {
    /// Whether the day is in the heating season.
    pub is_heating_season: bool,
    /// The space-heating water temperature, in °C.
    pub water_temperature_in_celsius: f64,
    /// The space-heating set temperature, in °C.
    pub set_temperature_in_celsius: f64,
    /// The hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
}

/// The keyword-only values of `DiverterValve.hot_water_charge_needed`.
#[derive(Debug, Clone, Copy)]
pub struct HotWaterChargeRequest {
    /// The controller's mode at the start of the step.
    pub controller_mode: HeatingMode,
    /// The tank's start-of-step temperature, in °C.
    pub storage_temperature_in_celsius: f64,
    /// The warm-water temperature a charge ends at, in °C.
    pub set_temperature_in_celsius: f64,
    /// The hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
}

/// The keyword-only values of `DiverterValve.require_valid_hysteresis`.
#[derive(Debug, Clone, Copy)]
pub struct HysteresisRequest {
    /// The configured hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
    /// The warm-water temperature a charge ends at, in °C.
    pub set_temperature_in_celsius: f64,
    /// The configuration field the hysteresis comes from, for the refusal's text.
    pub field_name: &'static str,
    /// Which controller is built, for the refusal's text.
    pub controller_description: &'static str,
}

/// The keyword-only values of `DualCircuitHotWater.lift_in_kelvin`.
#[derive(Debug, Clone, Copy)]
pub struct LiftRequest {
    /// The warm-water temperature the controller aims at, in °C.
    pub aim_temperature_in_celsius: f64,
    /// The tank's start-of-step temperature, in °C.
    pub storage_temperature_in_celsius: f64,
    /// The hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
}

/// `DiverterValve`: the two-point hot-water charge and the decision which circuits a dual-circuit generator serves.
pub struct DiverterValve;

impl DiverterValve {
    /// `DiverterValve.determine_operating_mode`: the mode for this step from the two water temperatures and the mode
    /// before. Without the parallel option a hot-water charge has priority; with it both needs give the parallel mode.
    ///
    /// Python's three `assert ... is not None` checks remain: where the controller always supplies the value they pass,
    /// but a caller that does not gets the same `AssertionError`.
    ///
    /// # Errors
    /// An `AssertionError` refusal for a set temperature or a tank temperature Python asserts is present.
    pub fn determine_operating_mode(request: &OperatingModeRequest) -> Result<HeatingMode, Refusal> {
        let hysteresis_in_kelvin =
            request.set_temperatures.hysteresis_water_temperature_offset_in_celsius.ok_or_else(|| {
                Refusal::new(
                    "AssertionError",
                    "set_temperatures.hysteresis_water_temperature_offset_in_celsius is None.",
                )
            })?;
        let needs_space_heating = Self::space_heating_needed(&SpaceHeatingRequest {
            is_heating_season: request.is_heating_season,
            water_temperature_in_celsius: request.water_temperature_input_sh_in_celsius,
            set_temperature_in_celsius: request.set_temperatures.set_temperature_space_heating_in_celsius,
            hysteresis_in_kelvin,
        });
        let mut needs_dhw_heating = false;
        if request.with_domestic_hot_water_preparation {
            let storage_temperature_in_celsius = request
                .water_temperature_input_dhw_in_celsius
                .ok_or_else(|| Refusal::new("AssertionError", "water_temperature_input_dhw_in_celsius is None."))?;
            let set_temperature_in_celsius =
                request.set_temperatures.set_temperature_dhw_in_celsius.ok_or_else(|| {
                    Refusal::new("AssertionError", "set_temperatures.set_temperature_dhw_in_celsius is None.")
                })?;
            needs_dhw_heating = Self::hot_water_charge_needed(&HotWaterChargeRequest {
                controller_mode: request.current_controller_mode,
                storage_temperature_in_celsius,
                set_temperature_in_celsius,
                hysteresis_in_kelvin,
            });
        }
        let mut mode = HeatingMode::Off;
        if !request.parallel_space_heating_and_dhw_option {
            if needs_dhw_heating {
                mode = HeatingMode::DomesticHotWater;
            } else if needs_space_heating {
                mode = HeatingMode::SpaceHeating;
            }
        } else if needs_dhw_heating && needs_space_heating {
            mode = HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel;
        } else if needs_dhw_heating {
            mode = HeatingMode::DomesticHotWater;
        } else if needs_space_heating {
            mode = HeatingMode::SpaceHeating;
        }
        Ok(mode)
    }

    /// `DiverterValve.space_heating_needed`: in the heating season, while the water is below the set temperature plus
    /// the hysteresis. A NaN fails the comparison, and outside the season Python does not evaluate it.
    pub fn space_heating_needed(request: &SpaceHeatingRequest) -> bool {
        request.is_heating_season
            && request.water_temperature_in_celsius < request.set_temperature_in_celsius + request.hysteresis_in_kelvin
    }

    /// `DiverterValve.hot_water_charge_needed`: a charge starts below the switch-on point (the set temperature less
    /// the hysteresis) and, while the mode before is one of `CHARGING_MODES`, goes on up to the set temperature.
    pub fn hot_water_charge_needed(request: &HotWaterChargeRequest) -> bool {
        if request.storage_temperature_in_celsius < request.set_temperature_in_celsius - request.hysteresis_in_kelvin {
            return true;
        }
        request.controller_mode.is_charging()
            && request.storage_temperature_in_celsius < request.set_temperature_in_celsius
    }

    /// `DiverterValve.require_valid_hysteresis`: refuse a hysteresis that is not finite, not above 0 K or not below
    /// the warm-water set temperature, naming the field, the controller and the value.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's exact message for such a hysteresis.
    pub fn require_valid_hysteresis(request: &HysteresisRequest) -> Result<(), Refusal> {
        let hysteresis_in_kelvin = request.hysteresis_in_kelvin;
        let set_temperature_in_celsius = request.set_temperature_in_celsius;
        // Python's `not math.isfinite(h) or not 0.0 < h < set`: a NaN fails both comparisons, so it is refused here.
        let finite = hysteresis_in_kelvin.is_finite();
        let above_zero = 0.0 < hysteresis_in_kelvin;
        let below_set_temperature = hysteresis_in_kelvin < set_temperature_in_celsius;
        if !finite || !above_zero || !below_set_temperature {
            return Err(Refusal::value_error(format!(
                "{} needs {} above 0 K and below its {} °C \
                 warm-water set temperature, got {} K: a hot-water charge starts at the set \
                 temperature less this hysteresis, so a negative value charges above the set temperature, 0 starts \
                 and ends a charge at one point, and a value at or above the set temperature never starts one.",
                request.controller_description,
                request.field_name,
                py_float_repr(set_temperature_in_celsius),
                py_float_repr(hysteresis_in_kelvin)
            )));
        }
        Ok(())
    }
}

/// `DualCircuitHotWater`: the hot-water rules a dual-circuit generator and its controller share.
pub struct DualCircuitHotWater;

impl DualCircuitHotWater {
    /// `DualCircuitHotWater.lift_in_kelvin`: the tank's distance below the aim plus the hysteresis, in K. Python's
    /// `max` keeps the first argument on a tie and on a NaN, and the addition comes after it.
    pub fn lift_in_kelvin(request: &LiftRequest) -> f64 {
        py_max(request.aim_temperature_in_celsius - request.storage_temperature_in_celsius, 0.0)
            + request.hysteresis_in_kelvin
    }
}
