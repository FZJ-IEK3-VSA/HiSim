//! `hisim/components/dual_circuit_system.py`: the operating modes, the diverter valve's two-point controls, its
//! hysteresis check and the hot-water lift the direct electric heater's controller calls.
//!
//! The valve decides from the mode at the start of a step and two water temperatures whether to heat the space-heating
//! circuit, the hot-water tank, both at once or neither. `DualCircuitHotWater.lift_in_kelvin` is the lift a charging
//! mode asks the appliance for. Python's hot-water priority limit, its timer and the priority times' validation belong
//! to other components and are not mirrored here.

use hisim_component::numbers::{py_float_repr, py_max};
use hisim_component::Refusal;

/// `0.0`, the floor of a hot-water lift in `max(...)`, and the lift of a mode that does not charge, in K.
pub const NO_LIFT_IN_KELVIN: f64 = 0.0;

/// The lower bound of `require_valid_hysteresis`'s range, in K: Python's `0.0 < hysteresis`.
pub const MINIMUM_HYSTERESIS_IN_KELVIN: f64 = 0.0;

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
    /// `mode.value`: the int the controller publishes as `OperatingMode` and a snapshot shows as `controller_mode`.
    pub fn value(self) -> i64 {
        self as i64
    }

    /// A snapshot's int as the mode it stands for; `None` for a number Python's enum does not name.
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
    /// The space-heating circuit's set temperature, in °C.
    pub set_temperature_space_heating_in_celsius: f64,
    /// The warm-water aim, in °C; Python declares it `Optional` and asserts it is set with a tank.
    pub set_temperature_dhw_in_celsius: Option<f64>,
    /// The hysteresis of the two-point controls, in K; Python asserts it is not `None`.
    pub hysteresis_water_temperature_offset_in_celsius: Option<f64>,
}

/// The keyword-only values of `DiverterValve.determine_operating_mode`.
#[derive(Debug, Clone, Copy)]
pub struct OperatingModeRequest {
    /// Whether the appliance has a hot-water tank at all.
    pub with_domestic_hot_water_preparation: bool,
    /// The controller's mode at the start of the step, which latches a running charge.
    pub current_controller_mode: HeatingMode,
    /// Whether the day is in the heating season.
    pub is_heating_season: bool,
    /// The space-heating water temperature, in °C; the electric heater passes 0 because it has none.
    pub water_temperature_input_sh_in_celsius: f64,
    /// The tank's start-of-step temperature, in °C; `None` without hot-water preparation.
    pub water_temperature_input_dhw_in_celsius: Option<f64>,
    /// The set temperatures and the hysteresis.
    pub set_temperatures: SetTemperatureConfig,
    /// Whether both circuits may be heated at once.
    pub parallel_space_heating_and_dhw_option: bool,
}

/// The keyword-only values of `DiverterValve.space_heating_needed`.
#[derive(Debug, Clone, Copy)]
pub struct SpaceHeatingNeeded {
    /// Whether the day is in the heating season.
    pub is_heating_season: bool,
    /// The space-heating water temperature, in °C.
    pub water_temperature_in_celsius: f64,
    /// The space-heating circuit's set temperature, in °C.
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

/// The keyword-only values of `DualCircuitHotWater.lift_in_kelvin`.
#[derive(Debug, Clone, Copy)]
pub struct LiftRequest {
    /// The warm-water temperature a charge aims at, in °C.
    pub aim_temperature_in_celsius: f64,
    /// The tank's start-of-step temperature, in °C.
    pub storage_temperature_in_celsius: f64,
    /// The controller's hysteresis, in K.
    pub hysteresis_in_kelvin: f64,
}

/// `DiverterValve`: the two-point controls that pick a dual-circuit generator's operating mode.
#[derive(Debug, Clone, Copy)]
pub struct DiverterValve;

impl DiverterValve {
    /// `CHARGING_MODES`: the modes in which a hot-water charge is running, so its latch keeps it going up to the aim.
    pub const CHARGING_MODES: [HeatingMode; 2] =
        [HeatingMode::DomesticHotWater, HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel];

    /// `determine_operating_mode`: return the mode the valve picks from the two circuits' start temperatures.
    ///
    /// Without the parallel option a hot-water charge has priority over space heating; with it both may run at once.
    /// Python's bare assertions refuse a missing set temperature or tank value.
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

    /// `space_heating_needed`: return whether space heating asks for heat in the heating season, below set plus
    /// hysteresis, with Python's order of the sum. A NaN fails the comparison.
    pub fn space_heating_needed(request: &SpaceHeatingNeeded) -> bool {
        request.is_heating_season
            && request.water_temperature_in_celsius < request.set_temperature_in_celsius + request.hysteresis_in_kelvin
    }

    /// `hot_water_charge_needed`: return whether a two-point control with a latch asks for a charge.
    ///
    /// A charge starts below the set temperature less the hysteresis; one already running in a charging mode goes on
    /// until the tank reaches the set temperature. A NaN fails every comparison.
    pub fn hot_water_charge_needed(request: &HotWaterChargeNeeded) -> bool {
        if request.storage_temperature_in_celsius < request.set_temperature_in_celsius - request.hysteresis_in_kelvin {
            return true;
        }
        Self::CHARGING_MODES.contains(&request.controller_mode)
            && request.storage_temperature_in_celsius < request.set_temperature_in_celsius
    }

    /// `require_valid_hysteresis`: refuse a hysteresis outside `0 < hysteresis < set temperature`.
    ///
    /// Python's finite check runs first, so `h <= 0.0 || h >= aim` is its negated range check for every finite value,
    /// including a negative zero; a NaN or an infinity is already refused by `is_finite`.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's message, naming the field, the aim and the value's `repr`.
    pub fn require_valid_hysteresis(request: &HysteresisRequest) -> Result<(), Refusal> {
        let hysteresis = request.hysteresis_in_kelvin;
        if !hysteresis.is_finite()
            || hysteresis <= MINIMUM_HYSTERESIS_IN_KELVIN
            || hysteresis >= request.set_temperature_in_celsius
        {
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

/// `DualCircuitHotWater`: the hot-water rules a dual-circuit generator and its controller share.
#[derive(Debug, Clone, Copy)]
pub struct DualCircuitHotWater;

impl DualCircuitHotWater {
    /// `lift_in_kelvin`: the tank's distance below the warm-water aim plus the hysteresis, in K.
    ///
    /// Python's `max(aim - storage, 0.0)` keeps the first argument on a tie and does no NaN handling, so a NaN tank
    /// gives a NaN lift and a tank above the aim still gets the hysteresis as its lift.
    pub fn lift_in_kelvin(request: &LiftRequest) -> f64 {
        py_max(request.aim_temperature_in_celsius - request.storage_temperature_in_celsius, NO_LIFT_IN_KELVIN)
            + request.hysteresis_in_kelvin
    }
}

/// Python's bare `assert` of a value the component's constructor always provides.
pub(crate) fn assertion_refusal() -> Refusal {
    Refusal::new("AssertionError", "")
}
