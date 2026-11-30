//! `hisim/components/dual_circuit_system.py`: the diverter valve, the operating modes and the hot-water priority
//! limit the generic boiler's controller calls.
//!
//! `DiverterValve.require_valid_hysteresis` is the one configuration check the component's own `__init__` makes;
//! the reader has already validated the rest of the realized configuration. `HotWaterPriorityLimit.decide` returns
//! whether a charge runs in a step and the timer at its end; `HotWaterPriorityTimer` is a frozen dataclass nested in
//! the controller's state record, whose three fields appear under `hot_water_priority_timer.` in a snapshot.
//! Python's `DualCircuitHotWater` and the priority times' configuration check belong elsewhere and are not mirrored.

use hisim_component::numbers::{py_float_repr, py_max};
use hisim_component::Refusal;

hisim_component::state_record! {
    /// `HotWaterPriorityTimer`: where a hot-water charge stands against its maximum priority time, in s.
    pub struct HotWaterPriorityTimer {
        /// How long the charge has had priority since it started or resumed, in s.
        charge_time_in_seconds: f64,
        /// How much of the space-heating interval after an interruption is left, in s.
        space_heating_interval_left_in_seconds: f64,
        /// Whether a charge waits for its interval to end.
        charge_interrupted: bool,
    }
}

// Python's frozen dataclass is replaced, never changed in place: a decision copies the timer it is given.
impl Copy for HotWaterPriorityTimer {}

impl HotWaterPriorityTimer {
    /// `HotWaterPriorityTimer()`: the idle timer of a controller with no charge running.
    pub fn idle() -> Self {
        Self { charge_time_in_seconds: 0.0, space_heating_interval_left_in_seconds: 0.0, charge_interrupted: false }
    }
}

/// `HeatingMode`: the dual-circuit generator's operating modes, published as their numbers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(i64)]
pub enum HeatingMode {
    /// `OFF = 0`: neither circuit is heated.
    Off = 0,
    /// `SPACE_HEATING = 1`: the space-heating circuit is heated.
    SpaceHeating = 1,
    /// `DOMESTIC_HOT_WATER = 2`: the hot-water tank is charged.
    DomesticHotWater = 2,
    /// `SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL = 3`: both circuits at once.
    SpaceHeatingAndDomesticHotWaterInParallel = 3,
}

impl HeatingMode {
    /// `mode.value`: the int Python publishes as `OperatingMode`.
    pub fn value(self) -> i64 {
        self as i64
    }

    /// A snapshot's int as the mode it stands for.
    pub fn from_number(number: i64) -> Option<Self> {
        match number {
            0 => Some(Self::Off),
            1 => Some(Self::SpaceHeating),
            2 => Some(Self::DomesticHotWater),
            3 => Some(Self::SpaceHeatingAndDomesticHotWaterInParallel),
            _ => None,
        }
    }
}

/// `SetTemperatureConfig`: the two set temperatures and the hysteresis of the diverter valve, in °C.
#[derive(Debug, Clone, Copy)]
pub struct SetTemperatureConfig {
    /// The heating curve's supply temperature, in °C.
    pub set_temperature_space_heating_in_celsius: f64,
    /// The warm-water aim, in °C; `None` for a generator without a tank.
    pub set_temperature_dhw_in_celsius: Option<f64>,
    /// The hysteresis of the two-point controls, in K; Python asserts it is not `None`.
    pub hysteresis_water_temperature_offset_in_celsius: Option<f64>,
}

/// The keyword-only values of `DiverterValve.determine_operating_mode`.
#[derive(Debug, Clone, Copy)]
pub struct OperatingModeRequest {
    /// Whether the generator has a hot-water tank at all.
    pub with_domestic_hot_water_preparation: bool,
    /// The controller's mode at the start of the step, or the latched hot-water mode after an interruption.
    pub current_controller_mode: HeatingMode,
    /// Whether the day is in the heating season.
    pub is_heating_season: bool,
    /// The buffer's start-of-step temperature, in °C.
    pub water_temperature_input_sh_in_celsius: f64,
    /// The tank's start-of-step temperature, in °C; `None` without hot-water preparation.
    pub water_temperature_input_dhw_in_celsius: Option<f64>,
    /// The set temperatures and the hysteresis.
    pub set_temperatures: SetTemperatureConfig,
    /// Whether both circuits may be heated at once; the boiler's controller always passes `False`.
    pub parallel_space_heating_and_dhw_option: bool,
}

/// The keyword-only values of `DiverterValve.space_heating_needed`.
#[derive(Debug, Clone, Copy)]
pub struct SpaceHeatingNeeded {
    /// Whether the day is in the heating season.
    pub is_heating_season: bool,
    /// The buffer's start-of-step temperature, in °C.
    pub water_temperature_in_celsius: f64,
    /// The heating curve's supply temperature, in °C.
    pub set_temperature_in_celsius: f64,
    /// The controller's hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
}

/// The keyword-only values of `DiverterValve.hot_water_charge_needed`.
#[derive(Debug, Clone, Copy)]
pub struct HotWaterChargeNeeded {
    /// The controller's mode at the start of the step, which latches a running charge.
    pub controller_mode: HeatingMode,
    /// The tank's start-of-step temperature, in °C.
    pub storage_temperature_in_celsius: f64,
    /// The warm-water temperature a charge ends at, in °C.
    pub set_temperature_in_celsius: f64,
    /// The controller's hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
}

/// The keyword-only values of `DiverterValve.require_valid_hysteresis`.
#[derive(Debug, Clone, Copy)]
pub struct HysteresisRequest {
    /// The configured hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
    /// The warm-water temperature a charge ends at, in °C.
    pub set_temperature_in_celsius: f64,
    /// The configuration field the hysteresis comes from, for the refusal's message.
    pub field_name: &'static str,
    /// Which controller is built, for the refusal's message.
    pub controller_description: &'static str,
}

/// `DiverterValve`: the two-point controls that pick a dual-circuit generator's operating mode.
#[derive(Debug, Clone, Copy)]
pub struct DiverterValve;

impl DiverterValve {
    /// `determine_operating_mode`: return the mode the valve picks from the two stores' start temperatures.
    ///
    /// Without the parallel option a hot-water charge has priority over space heating; with it both may run at
    /// once. Python's bare assertions refuse a missing set temperature or tank value.
    ///
    /// # Errors
    /// An `AssertionError` refusal where Python asserts a value the controller's constructor always provides.
    pub fn determine_operating_mode(request: &OperatingModeRequest) -> Result<HeatingMode, Refusal> {
        let hysteresis =
            request.set_temperatures.hysteresis_water_temperature_offset_in_celsius.ok_or_else(assertion_refusal)?;
        let needs_space_heating = Self::space_heating_needed(&SpaceHeatingNeeded {
            is_heating_season: request.is_heating_season,
            water_temperature_in_celsius: request.water_temperature_input_sh_in_celsius,
            set_temperature_in_celsius: request.set_temperatures.set_temperature_space_heating_in_celsius,
            hysteresis_in_kelvin: hysteresis,
        });
        let mut needs_dhw_heating = false;
        if request.with_domestic_hot_water_preparation {
            let storage_temperature_in_celsius =
                request.water_temperature_input_dhw_in_celsius.ok_or_else(assertion_refusal)?;
            let set_temperature_in_celsius =
                request.set_temperatures.set_temperature_dhw_in_celsius.ok_or_else(assertion_refusal)?;
            needs_dhw_heating = Self::hot_water_charge_needed(&HotWaterChargeNeeded {
                controller_mode: request.current_controller_mode,
                storage_temperature_in_celsius,
                set_temperature_in_celsius,
                hysteresis_in_kelvin: hysteresis,
            });
        }
        if !request.parallel_space_heating_and_dhw_option {
            if needs_dhw_heating {
                return Ok(HeatingMode::DomesticHotWater);
            }
            if needs_space_heating {
                return Ok(HeatingMode::SpaceHeating);
            }
            return Ok(HeatingMode::Off);
        }
        if needs_dhw_heating && needs_space_heating {
            return Ok(HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel);
        }
        if needs_dhw_heating {
            return Ok(HeatingMode::DomesticHotWater);
        }
        if needs_space_heating {
            return Ok(HeatingMode::SpaceHeating);
        }
        Ok(HeatingMode::Off)
    }

    /// `space_heating_needed`: return whether space heating asks for heat in the heating season, below set plus
    /// hysteresis, in Python's order of the sum.
    pub fn space_heating_needed(request: &SpaceHeatingNeeded) -> bool {
        request.is_heating_season
            && request.water_temperature_in_celsius < request.set_temperature_in_celsius + request.hysteresis_in_kelvin
    }

    /// `hot_water_charge_needed`: return whether a two-point control with a latch asks for a charge.
    ///
    /// A charge starts below the set temperature less hysteresis; one already running in a charging mode goes on
    /// until the tank reaches the set temperature.
    pub fn hot_water_charge_needed(request: &HotWaterChargeNeeded) -> bool {
        if request.storage_temperature_in_celsius < request.set_temperature_in_celsius - request.hysteresis_in_kelvin {
            return true;
        }
        let charging = matches!(
            request.controller_mode,
            HeatingMode::DomesticHotWater | HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel
        );
        charging && request.storage_temperature_in_celsius < request.set_temperature_in_celsius
    }

    /// `require_valid_hysteresis`: refuse a hysteresis outside `0 < hysteresis < set temperature`.
    ///
    /// Python's finite check runs first, so `h <= 0.0 || h >= aim` is its negated range check for every finite
    /// value, including a negative zero; a NaN or an infinity is already refused by `is_finite`.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's message, naming the field, the aim and the value's `repr`.
    pub fn require_valid_hysteresis(request: &HysteresisRequest) -> Result<(), Refusal> {
        let hysteresis = request.hysteresis_in_kelvin;
        if !hysteresis.is_finite() || hysteresis <= 0.0 || hysteresis >= request.set_temperature_in_celsius {
            return Err(Refusal::value_error(format!(
                "{} needs {} above 0 K and below its {} °C warm-water set temperature, got {} K: a hot-water charge \
                 starts at the set temperature less this hysteresis, so a negative value charges above the set \
                 temperature, 0 starts and ends a charge at one point, and a value at or above the set temperature \
                 never starts one.",
                request.controller_description,
                request.field_name,
                py_float_repr(request.set_temperature_in_celsius),
                py_float_repr(hysteresis)
            )));
        }
        Ok(())
    }
}

/// The keyword-only values of `HotWaterPriorityLimit.decide`.
#[derive(Debug, Clone, Copy)]
pub struct PriorityLimitRequest {
    /// The timer at the start of the step.
    pub timer: HotWaterPriorityTimer,
    /// Whether the controller's own charge rule asks for a charge in this step.
    pub charge_requested: bool,
    /// Whether the space-heating circuit asks for heat in this step.
    pub space_heating_requested: bool,
    /// How long a charge has priority before it is interrupted, in s; 0 switches the limit off.
    pub maximum_priority_time_in_seconds: f64,
    /// How long space heating has the boiler after an interruption, in s.
    pub space_heating_interval_in_seconds: f64,
    /// The step length, in s.
    pub seconds_per_timestep: f64,
}

/// `HotWaterPriorityLimit`: the maximum time a hot-water charge has priority over space heating.
#[derive(Debug, Clone, Copy)]
pub struct HotWaterPriorityLimit;

impl HotWaterPriorityLimit {
    /// `decide`: return whether the charge runs in this step, and the timer at the step's end.
    ///
    /// The first rule that applies wins: a switched-off limit or no charge requested gives the requested decision
    /// and the idle timer; space heating asking while an interval runs or the charge has had its maximum time gives
    /// no charge and the interval less one step; otherwise the charge runs and its priority time grows by one step.
    pub fn decide(request: &PriorityLimitRequest) -> (bool, HotWaterPriorityTimer) {
        let timer = request.timer;
        if request.maximum_priority_time_in_seconds <= 0.0 || !request.charge_requested {
            return (request.charge_requested, HotWaterPriorityTimer::idle());
        }
        if request.space_heating_requested
            && (timer.space_heating_interval_left_in_seconds > 0.0
                || timer.charge_time_in_seconds >= request.maximum_priority_time_in_seconds)
        {
            let interval_left_in_seconds = if timer.space_heating_interval_left_in_seconds > 0.0 {
                timer.space_heating_interval_left_in_seconds
            } else {
                request.space_heating_interval_in_seconds
            };
            return (
                false,
                HotWaterPriorityTimer {
                    charge_time_in_seconds: 0.0,
                    space_heating_interval_left_in_seconds: py_max(
                        interval_left_in_seconds - request.seconds_per_timestep,
                        0.0,
                    ),
                    charge_interrupted: true,
                },
            );
        }
        (
            true,
            HotWaterPriorityTimer {
                charge_time_in_seconds: timer.charge_time_in_seconds + request.seconds_per_timestep,
                space_heating_interval_left_in_seconds: 0.0,
                charge_interrupted: false,
            },
        )
    }
}

/// Python's bare `assert` of a value the component's constructor always provides.
pub(crate) fn assertion_refusal() -> Refusal {
    Refusal::new("AssertionError", "")
}
