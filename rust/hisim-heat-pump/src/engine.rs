//! HiSim's `MoreAdvancedHeatPumpHPLib` step in plain Rust: the twin of the Python component's `i_save_state`,
//! `i_restore_state` and `i_simulate`, and of the hplib result cache they use.
//!
//! The step is a chain of pure functions over frozen values, as in `hisim.components.more_advanced_heat_pump`
//! (`hplib_operation.py`, `backup_rod.py`, `carnot_cop.py`, `seasonal_cop.py`): the temperatures of the step, the run
//! timers, the step's [`HeatPumpOperation`], its energy totals and its switch counters. [`HeatPumpTwin`] holds what
//! lives between calls: the state, the lift `heatpump.hplib_heat_pump.delta_t` (which no save/restore touches), the
//! hplib cache and the one-entry space-heating power-range memo.
//!
//! Every expression keeps Python's order of operations and its `min`/`max`/`round` semantics ([`crate::numbers`]),
//! so the same inputs give the same bits.

use std::collections::HashMap;

use hisim_rust_hydronics::engine as hydronics;

use crate::handover::{Handover, Reader};
use crate::hplib::{carnot_cop, DeltaT, HeatPump, HplibParams, HplibResult, SourceType};
use crate::numbers::{py_floor, py_max, py_min, py_round};
use crate::refusal::Refusal;

/// The time constant of the heat pump's start-up in the fixed-flow mode, in s.
pub const START_UP_TIME_CONSTANT_IN_SECONDS: f64 = 360.0;
/// The lift hplib holds between return and outlet in the parallel mode and on the hot-water side, in K.
pub const NOMINAL_LIFT_IN_KELVIN: f64 = 5.0;
/// The lift that stands for zero in the fixed-flow modes, in K.
pub const VANISHING_LIFT_IN_KELVIN: f64 = 0.00000001;
/// The lowest thermal power a hot-water step modulates down to, in W.
pub const HOT_WATER_MINIMAL_THERMAL_POWER_IN_WATT: f64 = 0.0;
/// The temperature difference across the source circuit of a brine or water source machine, in K.
pub const PRIMARY_SIDE_TEMPERATURE_DIFFERENCE_IN_KELVIN: f64 = 5.0;
/// The decimals hplib's results are cached on: every temperature it is called with is rounded to 0.1 K.
pub const HPLIB_GRID_DECIMALS: usize = 1;
/// The grid hplib's results are cached on, in K.
pub const HPLIB_GRID_IN_KELVIN: f64 = 0.1;
/// The decimals a return temperature's grid index is rounded to before it is floored.
pub const GRID_INDEX_ROUNDING_DECIMALS: usize = 9;
/// Below this weight of the upper grid point the return lies on the lower one.
pub const GRID_POINT_SHARE_TOLERANCE: f64 = 1e-12;

/// The key under which hplib's answers for the published space-heating power range are cached.
pub const POWER_RANGE_OPERATION_MODE: &str = "space_heating_power_range";
/// The operation mode of a space-heating step.
pub const HEATING_BUILDING_OPERATION_MODE: &str = "heating_building";
/// The operation mode of a hot-water step.
pub const HEATING_DHW_OPERATION_MODE: &str = "heating_dhw";
/// The operation mode of a cooling step.
pub const COOLING_BUILDING_OPERATION_MODE: &str = "cooling_building";

/// A number as Python holds it: an `int` stays an `int` in the state snapshot.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Num {
    /// A Python `int`.
    Int(i64),
    /// A Python `float`.
    Float(f64),
}

impl Num {
    /// The value as a float.
    pub fn as_f64(self) -> f64 {
        match self {
            Num::Int(value) => value as f64,
            Num::Float(value) => value,
        }
    }
}

/// The heat pump's state between steps: both tracks of its mode and run timers, its running totals and counters.
#[derive(Debug, Clone, PartialEq)]
pub struct State {
    /// How long the control track has been heating, in s.
    pub time_on_heating: i64,
    /// How long the control track has been off, in s.
    pub time_off: i64,
    /// How long the heat pump has been cooling, in s.
    pub time_on_cooling: i64,
    /// The control mode of the step before: 1 space heating, 2 hot water, -1 cooling, 0 off.
    pub on_off_previous: f64,
    /// How long the published track has been heating, in s.
    pub published_time_on_heating: i64,
    /// How long the published track has been off, in s.
    pub published_time_off: i64,
    /// The published mode of the step before.
    pub published_on_off_previous: f64,
    /// The running total of the heat of both circuits, in Wh.
    pub cumulative_thermal_energy_tot_in_watt_hour: f64,
    /// The running total of the space-heating heat, in Wh.
    pub cumulative_thermal_energy_space_heating_in_watt_hour: f64,
    /// The running total of the hot-water heat, in Wh.
    pub cumulative_thermal_energy_dhw_in_watt_hour: f64,
    /// The running total of all electricity, in Wh.
    pub cumulative_electrical_energy_tot_in_watt_hour: f64,
    /// The running total of the space-heating electricity, in Wh.
    pub cumulative_electrical_energy_space_heating_in_watt_hour: f64,
    /// The running total of the hot-water electricity, in Wh.
    pub cumulative_electrical_energy_dhw_in_watt_hour: f64,
    /// Switches into space heating.
    pub counter_switch_space_heating: i64,
    /// Switches into hot water.
    pub counter_switch_dhw: i64,
    /// Switches from off into any mode.
    pub counter_onoff: i64,
    /// The lift of the water across the machine at the end of the last step, in K.
    pub delta_t_secondary_side: f64,
    /// The temperature difference across the source circuit, in K.
    pub delta_t_primary_side: f64,
}

impl Default for State {
    fn default() -> Self {
        Self {
            time_on_heating: 0,
            time_off: 0,
            time_on_cooling: 0,
            on_off_previous: 0.0,
            published_time_on_heating: 0,
            published_time_off: 0,
            published_on_off_previous: 0.0,
            cumulative_thermal_energy_tot_in_watt_hour: 0.0,
            cumulative_thermal_energy_space_heating_in_watt_hour: 0.0,
            cumulative_thermal_energy_dhw_in_watt_hour: 0.0,
            cumulative_electrical_energy_tot_in_watt_hour: 0.0,
            cumulative_electrical_energy_space_heating_in_watt_hour: 0.0,
            cumulative_electrical_energy_dhw_in_watt_hour: 0.0,
            counter_switch_space_heating: 0,
            counter_switch_dhw: 0,
            counter_onoff: 0,
            delta_t_secondary_side: 0.0,
            delta_t_primary_side: 0.0,
        }
    }
}

/// The names of the state's fields, in the Python dataclass's order.
pub const STATE_FIELDS: &[&str] = &[
    "time_on_heating",
    "time_off",
    "time_on_cooling",
    "on_off_previous",
    "published_time_on_heating",
    "published_time_off",
    "published_on_off_previous",
    "cumulative_thermal_energy_tot_in_watt_hour",
    "cumulative_thermal_energy_space_heating_in_watt_hour",
    "cumulative_thermal_energy_dhw_in_watt_hour",
    "cumulative_electrical_energy_tot_in_watt_hour",
    "cumulative_electrical_energy_space_heating_in_watt_hour",
    "cumulative_electrical_energy_dhw_in_watt_hour",
    "counter_switch_space_heating",
    "counter_switch_dhw",
    "counter_onoff",
    "delta_t_secondary_side",
    "delta_t_primary_side",
];

impl State {
    /// The state a hand-over's attributes hold under `state.` or `previous_state.`.
    pub fn from_reader(reader: &Reader, prefix: &str) -> Self {
        let mut state = State::default();
        let path = |name: &str| format!("{prefix}{name}");
        let integer = |name: &str| reader.integer(&path(name)).unwrap_or(0);
        let float = |name: &str| {
            reader
                .number(&path(name))
                .map(Num::as_f64)
                .unwrap_or(0.0)
        };
        state.time_on_heating = integer("time_on_heating");
        state.time_off = integer("time_off");
        state.time_on_cooling = integer("time_on_cooling");
        state.on_off_previous = float("on_off_previous");
        state.published_time_on_heating = integer("published_time_on_heating");
        state.published_time_off = integer("published_time_off");
        state.published_on_off_previous = float("published_on_off_previous");
        state.cumulative_thermal_energy_tot_in_watt_hour =
            float("cumulative_thermal_energy_tot_in_watt_hour");
        state.cumulative_thermal_energy_space_heating_in_watt_hour =
            float("cumulative_thermal_energy_space_heating_in_watt_hour");
        state.cumulative_thermal_energy_dhw_in_watt_hour =
            float("cumulative_thermal_energy_dhw_in_watt_hour");
        state.cumulative_electrical_energy_tot_in_watt_hour =
            float("cumulative_electrical_energy_tot_in_watt_hour");
        state.cumulative_electrical_energy_space_heating_in_watt_hour =
            float("cumulative_electrical_energy_space_heating_in_watt_hour");
        state.cumulative_electrical_energy_dhw_in_watt_hour =
            float("cumulative_electrical_energy_dhw_in_watt_hour");
        state.counter_switch_space_heating = integer("counter_switch_space_heating");
        state.counter_switch_dhw = integer("counter_switch_dhw");
        state.counter_onoff = integer("counter_onoff");
        state.delta_t_secondary_side = float("delta_t_secondary_side");
        state.delta_t_primary_side = float("delta_t_primary_side");
        state
    }

    /// Set one field of the state by its name; `false` when it is no field.
    pub fn set_field(&mut self, name: &str, value: Num) -> bool {
        match name {
            "time_on_heating" => self.time_on_heating = integer_of(value),
            "time_off" => self.time_off = integer_of(value),
            "time_on_cooling" => self.time_on_cooling = integer_of(value),
            "on_off_previous" => self.on_off_previous = value.as_f64(),
            "published_time_on_heating" => self.published_time_on_heating = integer_of(value),
            "published_time_off" => self.published_time_off = integer_of(value),
            "published_on_off_previous" => self.published_on_off_previous = value.as_f64(),
            "cumulative_thermal_energy_tot_in_watt_hour" => {
                self.cumulative_thermal_energy_tot_in_watt_hour = value.as_f64()
            }
            "cumulative_thermal_energy_space_heating_in_watt_hour" => {
                self.cumulative_thermal_energy_space_heating_in_watt_hour = value.as_f64()
            }
            "cumulative_thermal_energy_dhw_in_watt_hour" => {
                self.cumulative_thermal_energy_dhw_in_watt_hour = value.as_f64()
            }
            "cumulative_electrical_energy_tot_in_watt_hour" => {
                self.cumulative_electrical_energy_tot_in_watt_hour = value.as_f64()
            }
            "cumulative_electrical_energy_space_heating_in_watt_hour" => {
                self.cumulative_electrical_energy_space_heating_in_watt_hour = value.as_f64()
            }
            "cumulative_electrical_energy_dhw_in_watt_hour" => {
                self.cumulative_electrical_energy_dhw_in_watt_hour = value.as_f64()
            }
            "counter_switch_space_heating" => self.counter_switch_space_heating = integer_of(value),
            "counter_switch_dhw" => self.counter_switch_dhw = integer_of(value),
            "counter_onoff" => self.counter_onoff = integer_of(value),
            "delta_t_secondary_side" => self.delta_t_secondary_side = value.as_f64(),
            "delta_t_primary_side" => self.delta_t_primary_side = value.as_f64(),
            _ => return false,
        }
        true
    }

    /// The state's values by field name, as Python holds them.
    pub fn entries(&self) -> Vec<(&'static str, Num)> {
        vec![
            ("time_on_heating", Num::Int(self.time_on_heating)),
            ("time_off", Num::Int(self.time_off)),
            ("time_on_cooling", Num::Int(self.time_on_cooling)),
            ("on_off_previous", Num::Float(self.on_off_previous)),
            (
                "published_time_on_heating",
                Num::Int(self.published_time_on_heating),
            ),
            ("published_time_off", Num::Int(self.published_time_off)),
            (
                "published_on_off_previous",
                Num::Float(self.published_on_off_previous),
            ),
            (
                "cumulative_thermal_energy_tot_in_watt_hour",
                Num::Float(self.cumulative_thermal_energy_tot_in_watt_hour),
            ),
            (
                "cumulative_thermal_energy_space_heating_in_watt_hour",
                Num::Float(self.cumulative_thermal_energy_space_heating_in_watt_hour),
            ),
            (
                "cumulative_thermal_energy_dhw_in_watt_hour",
                Num::Float(self.cumulative_thermal_energy_dhw_in_watt_hour),
            ),
            (
                "cumulative_electrical_energy_tot_in_watt_hour",
                Num::Float(self.cumulative_electrical_energy_tot_in_watt_hour),
            ),
            (
                "cumulative_electrical_energy_space_heating_in_watt_hour",
                Num::Float(self.cumulative_electrical_energy_space_heating_in_watt_hour),
            ),
            (
                "cumulative_electrical_energy_dhw_in_watt_hour",
                Num::Float(self.cumulative_electrical_energy_dhw_in_watt_hour),
            ),
            (
                "counter_switch_space_heating",
                Num::Int(self.counter_switch_space_heating),
            ),
            ("counter_switch_dhw", Num::Int(self.counter_switch_dhw)),
            ("counter_onoff", Num::Int(self.counter_onoff)),
            (
                "delta_t_secondary_side",
                Num::Float(self.delta_t_secondary_side),
            ),
            ("delta_t_primary_side", Num::Float(self.delta_t_primary_side)),
        ]
    }
}

/// `int(value)` of a number as a state's integer field holds it.
fn integer_of(value: Num) -> i64 {
    match value {
        Num::Int(value) => value,
        Num::Float(value) => value as i64,
    }
}

/// How long the heat pump has been heating, cooling and off, in s.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RunTimers {
    /// How long the machine has been heating, in s.
    pub time_on_heating_in_seconds: i64,
    /// How long the machine has been cooling, in s.
    pub time_on_cooling_in_seconds: i64,
    /// How long the machine has been off, in s.
    pub time_off_in_seconds: i64,
}

/// The heat pump's mode in a step and its run timers after that step, on one of its two tracks.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ModeTrack {
    /// The mode: 1 space heating, 2 hot water, -1 cooling, 0 off.
    pub on_off: f64,
    /// The run timers after the step in that mode, in s.
    pub timers: RunTimers,
}

/// The temperatures the heat pump reads in one step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StepConditions {
    /// The source temperature on the primary side, in degC.
    pub source_temperature_in_celsius: f64,
    /// The outside air temperature, in degC.
    pub ambient_temperature_in_celsius: f64,
    /// The return temperature of the space-heating circuit, in degC.
    pub space_heating_return_temperature_in_celsius: f64,
    /// The return temperature of the hot-water circuit, in degC.
    pub hot_water_return_temperature_in_celsius: f64,
    /// The space-heating set temperature, in degC, or None where it is not read.
    pub space_heating_set_temperature_in_celsius: Option<f64>,
    /// The hot-water supply temperature the hot-water controller aims at, in degC, or None.
    pub hot_water_supply_set_temperature_in_celsius: Option<f64>,
}

/// One heating circuit's step shared between the compressor and the backup heating rod.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RodAssistedHeating {
    /// The heat the compressor delivers, in W.
    pub compressor_thermal_power_in_watt: f64,
    /// The electricity the compressor draws for it, in W.
    pub compressor_electrical_power_in_watt: f64,
    /// The electricity the backup heating rod draws, in W; it is also the rod's heat.
    pub heating_rod_electrical_power_in_watt: f64,
    /// The fraction of the step the compressor runs at its full output, from 0 to 1.
    pub compressor_running_share: f64,
    /// The circuit's averaged mass flow, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// The circuit's outlet temperature, in degC.
    pub outlet_temperature_in_celsius: f64,
}

impl RodAssistedHeating {
    /// The heat the circuit's water carries, the compressor's and the rod's, in W.
    pub fn thermal_power_in_watt(&self) -> f64 {
        self.compressor_thermal_power_in_watt + self.heating_rod_electrical_power_in_watt
    }

    /// The electricity of the compressor and the rod, in W.
    pub fn electrical_power_in_watt(&self) -> f64 {
        self.compressor_electrical_power_in_watt + self.heating_rod_electrical_power_in_watt
    }

    /// The circuit's coefficient of performance with the rod, heat over electricity; 0 without electricity.
    pub fn cop(&self) -> f64 {
        let electrical_power_in_watt = self.electrical_power_in_watt();
        if electrical_power_in_watt <= 0.0 {
            return 0.0;
        }
        self.thermal_power_in_watt() / electrical_power_in_watt
    }
}

/// The heat pump's powers, outlets and flows in one step, whatever mode it runs in.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatPumpOperation {
    /// The heat the space-heating circuit carries, in W; negative while cooling.
    pub thermal_power_space_heating_in_watt: f64,
    /// The heat the hot-water circuit carries, in W.
    pub thermal_power_hot_water_in_watt: f64,
    /// The compressor's electricity for space heating, in W.
    pub electrical_power_space_heating_in_watt: f64,
    /// The compressor's electricity for hot water, in W.
    pub electrical_power_hot_water_in_watt: f64,
    /// The compressor's electricity for active cooling, in W.
    pub electrical_power_cooling_in_watt: f64,
    /// The brine or well pump's electricity, in W.
    pub electrical_power_brine_pump_in_watt: f64,
    /// The backup heating rod's electricity, in W, in space heating or hot water; also its heat.
    pub electrical_power_heating_rod_in_watt: f64,
    /// The coefficient of performance of heating, dimensionless; 0 while not heating.
    pub cop: f64,
    /// The energy efficiency ratio of cooling, dimensionless.
    pub eer: f64,
    /// The space-heating circuit's outlet temperature, in degC.
    pub outlet_temperature_space_heating_in_celsius: f64,
    /// The hot-water circuit's outlet temperature, in degC.
    pub outlet_temperature_hot_water_in_celsius: f64,
    /// The space-heating circuit's mass flow, in kg/s.
    pub mass_flow_space_heating_in_kg_per_second: f64,
    /// The hot-water circuit's mass flow, in kg/s.
    pub mass_flow_hot_water_in_kg_per_second: f64,
}

impl HeatPumpOperation {
    /// The heat of both circuits, in W.
    pub fn total_thermal_power_in_watt(&self) -> f64 {
        self.thermal_power_hot_water_in_watt + self.thermal_power_space_heating_in_watt
    }

    /// The electricity of the compressor in every mode, of the backup heating rod and of the brine pump, in W.
    pub fn total_electrical_power_in_watt(&self) -> f64 {
        self.electrical_power_hot_water_in_watt
            + self.electrical_power_space_heating_in_watt
            + self.electrical_power_cooling_in_watt
            + self.electrical_power_brine_pump_in_watt
            + self.electrical_power_heating_rod_in_watt
    }

    /// The heat taken from the source, the heat delivered minus the electricity, in W; signed.
    pub fn thermal_power_from_environment_in_watt(&self) -> f64 {
        self.total_thermal_power_in_watt() - self.total_electrical_power_in_watt()
    }

    /// Whether the step cools: the space-heating circuit carries heat to the machine.
    pub fn cools(&self) -> bool {
        self.thermal_power_space_heating_in_watt < 0.0
    }

    /// The heat the machine takes from its source in a step that does not cool, in W, >= 0.
    pub fn heat_from_ambient_in_watt(&self) -> f64 {
        if self.cools() {
            return 0.0;
        }
        py_max(self.thermal_power_from_environment_in_watt(), 0.0)
    }

    /// The heat the machine rejects to its source while it cools, in W, >= 0.
    pub fn heat_to_ambient_in_watt(&self) -> f64 {
        if !self.cools() {
            return 0.0;
        }
        py_max(-self.thermal_power_from_environment_in_watt(), 0.0)
    }

    /// The electricity beyond the heat delivered in a step that does not cool, in W, >= 0.
    pub fn electricity_lost_in_watt(&self) -> f64 {
        if self.cools() {
            return 0.0;
        }
        py_max(-self.thermal_power_from_environment_in_watt(), 0.0)
    }

    /// A step that heats the building; the hot-water circuit idles at its return.
    pub fn space_heating(
        conditions: &StepConditions,
        heating: &RodAssistedHeating,
        electrical_power_brine_pump_in_watt: f64,
        eer: f64,
    ) -> Self {
        Self {
            thermal_power_space_heating_in_watt: heating.thermal_power_in_watt(),
            thermal_power_hot_water_in_watt: 0.0,
            electrical_power_space_heating_in_watt: heating.compressor_electrical_power_in_watt,
            electrical_power_hot_water_in_watt: 0.0,
            electrical_power_cooling_in_watt: 0.0,
            electrical_power_brine_pump_in_watt: heating.compressor_running_share
                * electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt: heating.heating_rod_electrical_power_in_watt,
            cop: heating.cop(),
            eer,
            outlet_temperature_space_heating_in_celsius: heating.outlet_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius: conditions
                .hot_water_return_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second: heating.mass_flow_in_kg_per_second,
            mass_flow_hot_water_in_kg_per_second: 0.0,
        }
    }

    /// A step that heats the hot water; the space-heating circuit idles at its return.
    pub fn hot_water(
        conditions: &StepConditions,
        heating: &RodAssistedHeating,
        electrical_power_brine_pump_in_watt: f64,
        eer: f64,
    ) -> Self {
        Self {
            thermal_power_space_heating_in_watt: 0.0,
            thermal_power_hot_water_in_watt: heating.thermal_power_in_watt(),
            electrical_power_space_heating_in_watt: 0.0,
            electrical_power_hot_water_in_watt: heating.compressor_electrical_power_in_watt,
            electrical_power_cooling_in_watt: 0.0,
            electrical_power_brine_pump_in_watt: heating.compressor_running_share
                * electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt: heating.heating_rod_electrical_power_in_watt,
            cop: heating.cop(),
            eer,
            outlet_temperature_space_heating_in_celsius: conditions
                .space_heating_return_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius: heating.outlet_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second: 0.0,
            mass_flow_hot_water_in_kg_per_second: heating.mass_flow_in_kg_per_second,
        }
    }

    /// A step that cools the building through the space-heating circuit; the hot water idles.
    #[allow(clippy::too_many_arguments)]
    pub fn cooling(
        conditions: &StepConditions,
        thermal_power_in_watt: f64,
        electrical_power_cooling_in_watt: f64,
        electrical_power_brine_pump_in_watt: f64,
        cop: f64,
        eer: f64,
        outlet_temperature_in_celsius: f64,
        mass_flow_in_kg_per_second: f64,
    ) -> Self {
        Self {
            thermal_power_space_heating_in_watt: thermal_power_in_watt,
            thermal_power_hot_water_in_watt: 0.0,
            electrical_power_space_heating_in_watt: 0.0,
            electrical_power_hot_water_in_watt: 0.0,
            electrical_power_cooling_in_watt,
            electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt: 0.0,
            cop,
            eer,
            outlet_temperature_space_heating_in_celsius: outlet_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius: conditions
                .hot_water_return_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second: mass_flow_in_kg_per_second,
            mass_flow_hot_water_in_kg_per_second: 0.0,
        }
    }

    /// A step with the machine off: no heat, no electricity, both circuits idle at their returns.
    pub fn idle(conditions: &StepConditions) -> Self {
        Self {
            thermal_power_space_heating_in_watt: 0.0,
            thermal_power_hot_water_in_watt: 0.0,
            electrical_power_space_heating_in_watt: 0.0,
            electrical_power_hot_water_in_watt: 0.0,
            electrical_power_cooling_in_watt: 0.0,
            electrical_power_brine_pump_in_watt: 0.0,
            electrical_power_heating_rod_in_watt: 0.0,
            cop: 0.0,
            eer: 0.0,
            outlet_temperature_space_heating_in_celsius: conditions
                .space_heating_return_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius: conditions
                .hot_water_return_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second: 0.0,
            mass_flow_hot_water_in_kg_per_second: 0.0,
        }
    }
}

/// The heat pump's thermal and electrical energies of one step and its running totals after it, in Wh.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatPumpEnergyTotals {
    /// The heat of both circuits in the step, in Wh.
    pub thermal_total_in_watt_hour: f64,
    /// The heat of the space-heating circuit in the step, in Wh.
    pub thermal_space_heating_in_watt_hour: f64,
    /// The heat of the hot-water circuit in the step, in Wh.
    pub thermal_hot_water_in_watt_hour: f64,
    /// All electricity of the step, in Wh.
    pub electrical_total_in_watt_hour: f64,
    /// The compressor's electricity for space heating in the step, in Wh.
    pub electrical_space_heating_in_watt_hour: f64,
    /// The compressor's electricity for hot water in the step, in Wh.
    pub electrical_hot_water_in_watt_hour: f64,
    /// The running total of the heat of both circuits, in Wh.
    pub cumulative_thermal_total_in_watt_hour: f64,
    /// The running total of the space-heating heat, in Wh.
    pub cumulative_thermal_space_heating_in_watt_hour: f64,
    /// The running total of the hot-water heat, in Wh.
    pub cumulative_thermal_hot_water_in_watt_hour: f64,
    /// The running total of all electricity, in Wh.
    pub cumulative_electrical_total_in_watt_hour: f64,
    /// The running total of the space-heating electricity, in Wh.
    pub cumulative_electrical_space_heating_in_watt_hour: f64,
    /// The running total of the hot-water electricity, in Wh.
    pub cumulative_electrical_hot_water_in_watt_hour: f64,
}

/// How often the heat pump has entered space heating, hot water and operation, since the run began.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct HeatPumpSwitchCounters {
    /// Switches into space heating.
    pub space_heating: i64,
    /// Switches into hot water.
    pub hot_water: i64,
    /// Switches from off into any mode.
    pub on_off: i64,
}

/// The space-heating electricity the compressor would draw at full load and at its minimum load, in W.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpaceHeatingPowerRange {
    /// The compressor's electricity at full load, in W.
    pub full_load_electrical_power_in_watt: f64,
    /// The compressor's electricity at the minimum thermal power, in W.
    pub minimum_load_electrical_power_in_watt: f64,
}

/// The SCOP calibration: the factor on the compressor's COP per application, linear between the two anchors.
#[derive(Debug, Clone, Default)]
pub struct ScopCalibration {
    /// The factors stated per application (`W35`, `W55`).
    factors: Vec<(String, f64)>,
}

/// The heat outlet temperatures the W35 and the W55 factor hold at, in degC: the heat-weighted mean outlets.
pub const SCOP_ANCHOR_W35_IN_CELSIUS: f64 = 28.873002526425555;
/// The heat outlet temperatures the W55 factor holds at, in degC.
pub const SCOP_ANCHOR_W55_IN_CELSIUS: f64 = 40.720605558136214;

impl ScopCalibration {
    /// The calibration the hand-over's factors state; empty calibrates nothing.
    pub fn new(factors: Vec<(String, f64)>) -> Self {
        Self { factors }
    }

    /// The factor for one outlet temperature, degC: linear between the anchors, held outside.
    pub fn factor(&self, outlet_temperature: f64) -> f64 {
        if self.factors.is_empty() {
            return 1.0;
        }
        if self.factors.len() == 1 {
            return self.factors[0].1;
        }
        let factor_of = |application: &str| {
            self.factors
                .iter()
                .find(|(name, _)| name == application)
                .map(|(_, factor)| *factor)
                .unwrap_or(f64::NAN)
        };
        interp2(
            outlet_temperature,
            SCOP_ANCHOR_W35_IN_CELSIUS,
            SCOP_ANCHOR_W55_IN_CELSIUS,
            factor_of("W35"),
            factor_of("W55"),
        )
    }

    /// The calibration applied to a machine's results for one call.
    pub fn apply(&self, results: &mut HplibResult, mode: i32) {
        if self.factors.is_empty() || mode != 1 {
            return;
        }
        let factor = self.factor(results.outlet_temperature_in_celsius);
        results.electrical_power_in_watt /= factor;
        results.cop *= factor;
    }
}

/// `np.interp` of one point through two sample points, as `compiled_base.c`'s `arr_interp` computes it.
fn interp2(x: f64, x0: f64, x1: f64, f0: f64, f1: f64) -> f64 {
    if x.is_nan() {
        return x;
    }
    if x < x0 {
        return f0;
    }
    if x > x1 {
        return f1;
    }
    // The linear search from the second sample point: `x >= x1` puts the point on the last interval's start.
    if x >= x1 {
        return f1;
    }
    if x0 == x {
        return f0;
    }
    let slope = (f1 - f0) / (x1 - x0);
    let mut result = slope * (x - x0) + f0;
    if result.is_nan() {
        result = slope * (x - x1) + f1;
        if result.is_nan() && f0 == f1 {
            result = f0;
        }
    }
    result
}

/// The key of the hplib result cache: the rounded source, return and ambient temperatures, the mode and the
/// operation mode; not the minimal thermal power.
type CacheKey = (u64, u64, u64, i32, &'static str);

/// The key of the space-heating power-range memo: the source, ambient and start-of-step store temperatures.
type PowerRangeKey = (f64, f64, f64);

/// The heat pump component's step: everything `i_simulate`, `i_save_state` and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct HeatPumpTwin {
    /// Whether the machine also heats domestic hot water.
    with_domestic_hot_water_preparation: bool,
    /// Whether the brine circuit may cool the building passively.
    passive_cooling_with_brine: bool,
    /// Whether the space-heating buffer sits parallel to the machine.
    parallel_storage: bool,
    /// Whether the configuration reads the space-heating set temperature.
    reads_space_heating_set_temperature: bool,
    /// Whether the machine is allowed to cycle.
    cycling_mode: bool,
    /// The shortest run once the machine switched on, in s.
    minimum_running_time_in_seconds: Option<f64>,
    /// The shortest pause once the machine switched off, in s.
    minimum_idle_time_in_seconds: Option<f64>,
    /// The lowest thermal power the machine modulates down to, in W.
    minimum_thermal_output_power_in_watt: f64,
    /// The highest supply temperature the hot-water circuit delivers, in degC.
    maximal_dhw_supply_temperature_in_celsius: f64,
    /// The nominal massflow on the secondary side, in kg/s.
    m_dot_ref: f64,
    /// The fixed-flow pump's design flow, in kg/s, when the machine runs a fixed flow.
    fixed_flow_design_flow: Option<f64>,
    /// The electrical power the brine pump draws, in W.
    electrical_input_power_brine_pump_in_watt: f64,
    /// The specific heat capacity of the primary fluid, in J/(kg K), or None.
    specific_heat_capacity_of_primary_fluid: Option<f64>,
    /// The backup heating rod's rated electrical power, in W.
    rod_rated_electrical_power_in_watt: f64,
    /// The machine: hplib's planes and the Carnot-efficiency COP.
    heatpump: HeatPump,
    /// The SCOP calibration applied to every hplib result.
    scop_calibration: ScopCalibration,
    /// The simulation's step length, in s.
    seconds_per_timestep: i64,
    /// The state between steps.
    state: State,
    /// The state at the start of the step, which every pass restores.
    previous_state: State,
    /// hplib's answers at grid points, computed once per run and not part of the state.
    calculation_cache: HashMap<CacheKey, HplibResult>,
    /// The last space-heating power range computed, with the temperatures it was computed at.
    space_heating_power_range_memo: Option<(PowerRangeKey, SpaceHeatingPowerRange)>,
    /// The input names, in the order the twin is called with.
    input_names: Vec<String>,
    /// The output names, in the order the step answers with.
    output_names: Vec<String>,
    /// The index of each input in the call's values.
    input_index: HashMap<String, usize>,
    /// The index of each output in the step's answer.
    output_index: HashMap<String, usize>,
    /// Whether each input is connected.
    connected_inputs: HashMap<String, bool>,
}

impl HeatPumpTwin {
    /// The twin a hand-over describes.
    pub fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = &handover.config;
        let attributes = Reader::new(&handover.attributes);
        let group_id = config.group_id;
        let parameters = Reader::new(&handover.hplib_parameters);
        let hplib_params = HplibParams {
            group_id: parameters.float_or("Group", group_id as f64),
            p1_p_el_h: parameters.float("p1_P_el_h [1/°C]"),
            p2_p_el_h: parameters.float("p2_P_el_h [1/°C]"),
            p3_p_el_h: parameters.float("p3_P_el_h [-]"),
            p4_p_el_h: parameters.float("p4_P_el_h [1/°C]"),
            p1_cop: parameters.float("p1_COP [-]"),
            p2_cop: parameters.float("p2_COP [-]"),
            p3_cop: parameters.float("p3_COP [-]"),
            p4_cop: parameters.float("p4_COP [-]"),
            p_el_ref: parameters.float("P_el_h_ref [W]"),
            p_th_ref: parameters.float("P_th_h_ref [W]"),
            p1_eer: parameters.float("p1_EER [-]"),
            p2_eer: parameters.float("p2_EER [-]"),
            p3_eer: parameters.float("p3_EER [-]"),
            p4_eer: parameters.float("p4_EER [-]"),
            p1_p_el_c: parameters.float("p1_P_el_c [1/°C]"),
            p2_p_el_c: parameters.float("p2_P_el_c [1/°C]"),
            p3_p_el_c: parameters.float("p3_P_el_c [-]"),
            p4_p_el_c: parameters.float("p4_P_el_c [1/°C]"),
            p_el_col_ref: parameters.float("P_el_c_ref [W]"),
            cp: attributes.float_or("heatpump.hplib_heat_pump.cp", 4200.0),
        };
        let source_type = SourceType::of_name(
            attributes
                .string("heatpump.source_type")
                .unwrap_or(if group_id == 1 || group_id == 4 {
                    "air"
                } else {
                    "brine"
                }),
        );
        let delta_t = match attributes
            .number("heatpump.hplib_heat_pump.delta_t")
            .unwrap_or(Num::Float(5.0))
        {
            Num::Int(value) => DeltaT::int(value),
            Num::Float(value) => DeltaT::float(value),
        };
        let heatpump = HeatPump {
            params: hplib_params,
            source_type,
            delta_t,
        };
        let position = config.position_hot_water_storage_in_system.clone();
        let parallel_storage = position == "PARALLEL";
        let reads_space_heating_set_temperature =
            !parallel_storage || config.passive_cooling_with_brine;
        let m_dot_ref = config.massflow_nominal_secondary_side_in_kg_per_s;
        let fixed_flow_design_flow = attributes
            .value("fixed_flow_pump.design_mass_flow_in_kg_per_second")
            .and_then(|value| value.as_f64());
        let electrical_input_power_brine_pump_in_watt = attributes
            .value("electrical_input_power_brine_pump_in_watt")
            .and_then(|value| value.as_f64())
            .or(config.electrical_input_power_brine_pump_in_watt)
            .unwrap_or(0.0);
        let rod_rated_electrical_power_in_watt = attributes
            .value("backup_heating_rod.rated_electrical_power_in_watt")
            .and_then(|value| value.as_f64())
            .unwrap_or(0.0);
        let input_index = handover
            .input_names
            .iter()
            .enumerate()
            .map(|(index, name)| (name.clone(), index))
            .collect();
        let output_index = handover
            .output_names
            .iter()
            .enumerate()
            .map(|(index, name)| (name.clone(), index))
            .collect();
        let connected_inputs = handover
            .input_names
            .iter()
            .zip(handover.connected_inputs.iter().copied())
            .map(|(name, connected)| (name.clone(), connected))
            .collect();
        Ok(Self {
            with_domestic_hot_water_preparation: config.with_domestic_hot_water_preparation,
            passive_cooling_with_brine: config.passive_cooling_with_brine,
            parallel_storage,
            reads_space_heating_set_temperature,
            cycling_mode: config.cycling_mode,
            minimum_running_time_in_seconds: config.minimum_running_time_in_seconds,
            minimum_idle_time_in_seconds: config.minimum_idle_time_in_seconds,
            minimum_thermal_output_power_in_watt: config.minimum_thermal_output_power_in_watt,
            maximal_dhw_supply_temperature_in_celsius: config
                .maximal_dhw_supply_temperature_in_celsius,
            m_dot_ref,
            fixed_flow_design_flow,
            electrical_input_power_brine_pump_in_watt,
            specific_heat_capacity_of_primary_fluid: config
                .specific_heat_capacity_of_primary_fluid,
            rod_rated_electrical_power_in_watt,
            heatpump,
            scop_calibration: ScopCalibration::new(handover.scop_calibration_factors.clone()),
            seconds_per_timestep: handover.seconds_per_timestep,
            state: State::from_reader(&attributes, "state."),
            previous_state: State::from_reader(&attributes, "previous_state."),
            calculation_cache: HashMap::new(),
            space_heating_power_range_memo: None,
            input_names: handover.input_names.clone(),
            output_names: handover.output_names.clone(),
            input_index,
            output_index,
            connected_inputs,
        })
    }

    /// The state between steps.
    pub fn state(&self) -> &State {
        &self.state
    }

    /// The input names, in the order the twin is called with.
    pub fn input_names(&self) -> Vec<String> {
        self.input_names.clone()
    }

    /// The output names, in the order the step answers with.
    pub fn output_names(&self) -> Vec<String> {
        self.output_names.clone()
    }

    /// `i_save_state`: keep a copy of the state at the start of a time step.
    pub fn save_state(&mut self) {
        self.previous_state = self.state.clone();
    }

    /// `i_restore_state`: restore the state saved at the start of the time step.
    pub fn restore_state(&mut self) {
        self.state = self.previous_state.clone();
    }

    /// The state under the snapshot's dotted paths: `state.*`, `previous_state.*` and the hplib lift.
    pub fn get_state(&self) -> Vec<(String, Num)> {
        let mut entries = Vec::new();
        for (name, value) in self.state.entries() {
            entries.push((format!("state.{name}"), value));
        }
        for (name, value) in self.previous_state.entries() {
            entries.push((format!("previous_state.{name}"), value));
        }
        entries.push((
            "heatpump.hplib_heat_pump.delta_t".to_string(),
            if self.heatpump.delta_t.is_int {
                Num::Int(self.heatpump.delta_t.value as i64)
            } else {
                Num::Float(self.heatpump.delta_t.value)
            },
        ));
        entries
    }

    /// Set the state from a snapshot's dotted paths; paths the twin does not model are ignored.
    pub fn set_state_entry(&mut self, path: &str, value: Num) {
        if let Some(name) = path.strip_prefix("state.") {
            self.state.set_field(name, value);
        } else if let Some(name) = path.strip_prefix("previous_state.") {
            self.previous_state.set_field(name, value);
        } else if path == "heatpump.hplib_heat_pump.delta_t" {
            self.heatpump.delta_t = match value {
                Num::Int(value) => DeltaT::int(value),
                Num::Float(value) => DeltaT::float(value),
            };
        }
    }

    /// One `i_simulate`: the inputs in the hand-over's order in, the outputs in its order out.
    pub fn simulate(
        &mut self,
        _timestep: i64,
        inputs: &[f64],
        _force_convergence: bool,
    ) -> Result<Vec<Option<f64>>, Refusal> {
        let mut outputs = vec![None; self.output_index.len()];
        let conditions = self.step_conditions(inputs);
        let power_range = self.space_heating_power_range_in_watt(&conditions, inputs)?;
        self.publish(
            &mut outputs,
            "ElectricalPowerAtFullLoadSpaceHeatingInWatt",
            power_range.full_load_electrical_power_in_watt,
        );
        self.publish(
            &mut outputs,
            "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt",
            power_range.minimum_load_electrical_power_in_watt,
        );
        let timers = RunTimers {
            time_on_heating_in_seconds: self.state.time_on_heating,
            time_on_cooling_in_seconds: self.state.time_on_cooling,
            time_off_in_seconds: self.state.time_off,
        };
        let on_off_space_heating = self.input("OnOffSwitchSH", inputs);
        let on_off_dhw = if self.with_domestic_hot_water_preparation {
            self.input("OnOffSwitchDHW", inputs)
        } else {
            0.0
        };
        let mut on_off = if on_off_dhw != 0.0 {
            on_off_dhw
        } else {
            on_off_space_heating
        };
        if self.cycling_mode {
            let (Some(minimum_running_time_in_seconds), Some(minimum_idle_time_in_seconds)) = (
                self.minimum_running_time_in_seconds,
                self.minimum_idle_time_in_seconds,
            ) else {
                return Err(Refusal::value_error(
                    "When the cycling mode is true, the minimum running time and minimum idle time of the heat \
                     pump must be given an integer value.",
                ));
            };
            on_off = on_off_after_minimum_times(
                on_off,
                self.state.on_off_previous,
                &timers,
                minimum_running_time_in_seconds,
                minimum_idle_time_in_seconds,
            );
        }
        let actual_ratio =
            self.space_heating_actual_ratio(inputs, on_off, on_off_space_heating)?;
        let operation =
            self.operation_in_mode(on_off, &conditions, &timers, actual_ratio)?;
        let actual_ratio =
            validated_ratio(actual_ratio, "the heat pump's space-heating charge (actual ratio)")?;
        self.publish(&mut outputs, "ActualPartLoadRatioSh", actual_ratio);
        let seconds_per_timestep = self.seconds_per_timestep;
        let published_on_off = published_mode(on_off, actual_ratio);
        let published_timers = RunTimers {
            time_on_heating_in_seconds: self.state.published_time_on_heating,
            time_on_cooling_in_seconds: self.state.time_on_cooling,
            time_off_in_seconds: self.state.published_time_off,
        };
        let control = ModeTrack {
            on_off,
            timers: advanced_run_timers(on_off, &timers, seconds_per_timestep)?,
        };
        let published = ModeTrack {
            on_off: published_on_off,
            timers: advanced_run_timers(published_on_off, &published_timers, seconds_per_timestep)?,
        };
        self.publish_operation(
            &mut outputs,
            &conditions,
            &operation,
            &control,
            &published,
        )?;
        Ok(outputs)
    }

    /// One input's value, 0.0 when it is not in the call's values.
    fn input(&self, name: &str, inputs: &[f64]) -> f64 {
        self.input_index
            .get(name)
            .and_then(|index| inputs.get(*index))
            .copied()
            .unwrap_or(0.0)
    }

    /// Whether an input is connected.
    fn connected(&self, name: &str) -> bool {
        self.connected_inputs.get(name).copied().unwrap_or(false)
    }

    /// Set an output by name; a name the component does not have is ignored.
    fn publish(&self, outputs: &mut [Option<f64>], name: &str, value: f64) {
        if let Some(index) = self.output_index.get(name) {
            outputs[*index] = Some(value);
        }
    }

    /// The temperatures the heat pump reads in this step.
    fn step_conditions(&self, inputs: &[f64]) -> StepConditions {
        StepConditions {
            source_temperature_in_celsius: self.input("TemperatureInputPrimary", inputs),
            ambient_temperature_in_celsius: self.input("TemperatureAmbient", inputs),
            space_heating_return_temperature_in_celsius: self
                .input("TemperatureInputSecondarySH", inputs),
            hot_water_return_temperature_in_celsius: if self
                .with_domestic_hot_water_preparation
            {
                self.input("TemperatureInputSecondaryDHW", inputs)
            } else {
                0.0
            },
            space_heating_set_temperature_in_celsius: if self
                .reads_space_heating_set_temperature
            {
                Some(self.input("SetHeatingTemperatureSH", inputs))
            } else {
                None
            },
            hot_water_supply_set_temperature_in_celsius: if self
                .with_domestic_hot_water_preparation
            {
                Some(self.input("SupplyTemperatureSetForDHWInCelsius", inputs))
            } else {
                None
            },
        }
    }

    /// The compressor's space-heating electricity at full and at minimum load at the step's start temperatures.
    fn space_heating_power_range_in_watt(
        &mut self,
        conditions: &StepConditions,
        inputs: &[f64],
    ) -> Result<SpaceHeatingPowerRange, Refusal> {
        let start_temperature_in_celsius = if self.connected(
            "SpaceHeatingStorageTemperatureAtStartOfStepInCelsius",
        ) {
            self.input(
                "SpaceHeatingStorageTemperatureAtStartOfStepInCelsius",
                inputs,
            )
        } else {
            conditions.space_heating_return_temperature_in_celsius
        };
        let key = (
            conditions.source_temperature_in_celsius,
            conditions.ambient_temperature_in_celsius,
            start_temperature_in_celsius,
        );
        if let Some((memo_key, power_range)) = self.space_heating_power_range_memo {
            if memo_key == key {
                return Ok(power_range);
            }
        }
        let lift_of_the_step_in_kelvin = self.heatpump.delta_t;
        self.heatpump.delta_t = DeltaT::float(NOMINAL_LIFT_IN_KELVIN);
        let results = self.hplib_result(
            conditions,
            start_temperature_in_celsius,
            1,
            POWER_RANGE_OPERATION_MODE,
            self.minimum_thermal_output_power_in_watt,
        )?;
        self.heatpump.delta_t = lift_of_the_step_in_kelvin;
        let full_load = self.rod_assisted_heating(
            conditions,
            &results,
            1.0,
            results.mass_flow_in_kg_per_second,
            start_temperature_in_celsius,
            results.outlet_temperature_in_celsius,
        )?;
        let power_range = SpaceHeatingPowerRange {
            full_load_electrical_power_in_watt: full_load.compressor_electrical_power_in_watt,
            minimum_load_electrical_power_in_watt: minimum_load_electrical_power_in_watt(
                full_load.compressor_electrical_power_in_watt,
                full_load.compressor_thermal_power_in_watt,
                self.minimum_thermal_output_power_in_watt,
            )?,
        };
        self.space_heating_power_range_memo = Some((key, power_range));
        Ok(power_range)
    }

    /// One heating circuit's step shared between the compressor and the backup heating rod.
    fn rod_assisted_heating(
        &self,
        conditions: &StepConditions,
        results: &HplibResult,
        part_load_ratio: f64,
        mass_flow_in_kg_per_second: f64,
        return_temperature_in_celsius: f64,
        required_outlet_temperature_in_celsius: f64,
    ) -> Result<RodAssistedHeating, Refusal> {
        let maximal_outlet_in_celsius = self
            .heatpump
            .maximal_outlet_temperature_in_celsius(
                conditions.source_temperature_in_celsius,
                conditions.ambient_temperature_in_celsius,
            );
        let mut compressor_cop = results.cop;
        if required_outlet_temperature_in_celsius > maximal_outlet_in_celsius {
            compressor_cop = self.compressor_cop_at_outlet(
                conditions.source_temperature_in_celsius,
                maximal_outlet_in_celsius,
            );
        }
        backup_heating_rod_heating(
            part_load_ratio,
            mass_flow_in_kg_per_second,
            return_temperature_in_celsius,
            required_outlet_temperature_in_celsius,
            results.thermal_power_in_watt,
            maximal_outlet_in_celsius,
            compressor_cop,
            self.rod_rated_electrical_power_in_watt,
        )
    }

    /// The compressor's calibrated COP of heating at a source and an outlet temperature.
    fn compressor_cop_at_outlet(
        &self,
        source_temperature_in_celsius: f64,
        outlet_temperature_in_celsius: f64,
    ) -> f64 {
        carnot_cop(
            self.heatpump.source_type,
            source_temperature_in_celsius,
            outlet_temperature_in_celsius,
        ) * self.scop_calibration.factor(outlet_temperature_in_celsius)
    }

    /// The actual ratio, the fraction of the step the space-heating charge runs.
    fn space_heating_actual_ratio(
        &self,
        inputs: &[f64],
        on_off: f64,
        on_off_space_heating: f64,
    ) -> Result<f64, Refusal> {
        if on_off == 1.0 && on_off_space_heating == 1.0 {
            if !self.connected("RequestedPartLoadRatioSh") {
                return Ok(1.0);
            }
            return validated_ratio(
                self.input("RequestedPartLoadRatioSh", inputs),
                "the heat pump's space-heating charge",
            );
        }
        if on_off == 1.0 {
            return Ok(1.0);
        }
        Ok(0.0)
    }

    /// The heat pump's powers, outlets and flows for one step in the mode `on_off` selects.
    fn operation_in_mode(
        &mut self,
        on_off: f64,
        conditions: &StepConditions,
        timers: &RunTimers,
        space_heating_part_load_ratio: f64,
    ) -> Result<HeatPumpOperation, Refusal> {
        if on_off == 1.0 {
            return self.space_heating(conditions, timers, space_heating_part_load_ratio);
        }
        if on_off == 2.0 {
            return self.hot_water(conditions, timers);
        }
        if on_off == -1.0 {
            return if self.passive_cooling_with_brine {
                self.passive_cooling(conditions)
            } else {
                self.active_cooling(conditions)
            };
        }
        if on_off == 0.0 {
            return Ok(HeatPumpOperation::idle(conditions));
        }
        Err(Refusal::value_error(
            "Unknown mode for Advanced HPLib On_Off.",
        ))
    }

    /// A space-heating step at a part-load ratio.
    fn space_heating(
        &mut self,
        conditions: &StepConditions,
        timers: &RunTimers,
        part_load_ratio: f64,
    ) -> Result<HeatPumpOperation, Refusal> {
        if self.parallel_storage {
            return self.space_heating_at_hplib_flow(conditions, part_load_ratio);
        }
        self.space_heating_at_fixed_flow(conditions, timers, part_load_ratio)
    }

    /// A hot-water step.
    fn hot_water(
        &mut self,
        conditions: &StepConditions,
        timers: &RunTimers,
    ) -> Result<HeatPumpOperation, Refusal> {
        self.heatpump.delta_t = DeltaT::float(NOMINAL_LIFT_IN_KELVIN);
        if self.parallel_storage {
            return self.hot_water_at_hplib_flow(conditions);
        }
        self.hot_water_at_fixed_flow(conditions, timers)
    }

    /// A space-heating step with a parallel storage: hplib's flow and outlet, the heat that flow carries.
    fn space_heating_at_hplib_flow(
        &mut self,
        conditions: &StepConditions,
        part_load_ratio: f64,
    ) -> Result<HeatPumpOperation, Refusal> {
        self.heatpump.delta_t = DeltaT::float(NOMINAL_LIFT_IN_KELVIN);
        let return_in_celsius = conditions.space_heating_return_temperature_in_celsius;
        let results = self.hplib_result(
            conditions,
            return_in_celsius,
            1,
            HEATING_BUILDING_OPERATION_MODE,
            self.minimum_thermal_output_power_in_watt,
        )?;
        let heating = self.rod_assisted_heating(
            conditions,
            &results,
            part_load_ratio,
            results.mass_flow_in_kg_per_second,
            return_in_celsius,
            results.outlet_temperature_in_celsius,
        )?;
        Ok(HeatPumpOperation::space_heating(
            conditions,
            &heating,
            self.electrical_input_power_brine_pump_in_watt,
            results.eer,
        ))
    }

    /// A space-heating step in the fixed-flow mode: the nominal flow, the outlet from the target power.
    fn space_heating_at_fixed_flow(
        &mut self,
        conditions: &StepConditions,
        timers: &RunTimers,
        part_load_ratio: f64,
    ) -> Result<HeatPumpOperation, Refusal> {
        let Some(set_temperature_in_celsius) =
            conditions.space_heating_set_temperature_in_celsius
        else {
            return Err(Refusal::named(
                "AssertionError",
                "the fixed-flow modes read the space-heating set temperature",
            ));
        };
        let Some(design_mass_flow_in_kg_per_second) = self.fixed_flow_design_flow else {
            return Err(Refusal::named(
                "AssertionError",
                "the fixed-flow modes require a nominal flow, checked when built",
            ));
        };
        let return_in_celsius = conditions.space_heating_return_temperature_in_celsius;
        let mut lift_in_kelvin = py_min(
            set_temperature_in_celsius - return_in_celsius,
            NOMINAL_LIFT_IN_KELVIN,
        );
        if lift_in_kelvin == 0.0 {
            lift_in_kelvin = VANISHING_LIFT_IN_KELVIN;
        }
        self.heatpump.delta_t = DeltaT::float(lift_in_kelvin);
        let results = self.hplib_result(
            conditions,
            return_in_celsius,
            1,
            HEATING_BUILDING_OPERATION_MODE,
            self.minimum_thermal_output_power_in_watt,
        )?;
        let pumped = fixed_flow_operating_point(
            design_mass_flow_in_kg_per_second,
            return_in_celsius,
            self.heatpump.delta_t.value,
            self.minimum_thermal_output_power_in_watt,
            timers.time_on_heating_in_seconds as f64,
        );
        let heating = self.rod_assisted_heating(
            conditions,
            &results,
            part_load_ratio,
            pumped.0,
            return_in_celsius,
            pumped.1,
        )?;
        self.heatpump.delta_t = DeltaT::float(heating.outlet_temperature_in_celsius - return_in_celsius);
        Ok(HeatPumpOperation::space_heating(
            conditions,
            &heating,
            self.electrical_input_power_brine_pump_in_watt,
            results.eer,
        ))
    }

    /// A hot-water step with a parallel storage: hplib's flow, its outlet capped, the heat the flow carries.
    fn hot_water_at_hplib_flow(
        &mut self,
        conditions: &StepConditions,
    ) -> Result<HeatPumpOperation, Refusal> {
        let return_in_celsius = conditions.hot_water_return_temperature_in_celsius;
        let results = self.hplib_result(
            conditions,
            return_in_celsius,
            1,
            HEATING_DHW_OPERATION_MODE,
            HOT_WATER_MINIMAL_THERMAL_POWER_IN_WATT,
        )?;
        let Some(set_supply_in_celsius) =
            conditions.hot_water_supply_set_temperature_in_celsius
        else {
            return Err(Refusal::named(
                "AssertionError",
                "a hot-water step reads the hot-water set temperature",
            ));
        };
        let outlet_in_celsius = hydronics::capped_hot_water_supply_temperature_c(
            results.outlet_temperature_in_celsius,
            return_in_celsius,
            self.maximal_dhw_supply_temperature_in_celsius,
            set_supply_in_celsius,
        )?;
        let heating = self.rod_assisted_heating(
            conditions,
            &results,
            1.0,
            results.mass_flow_in_kg_per_second,
            return_in_celsius,
            outlet_in_celsius,
        )?;
        Ok(HeatPumpOperation::hot_water(
            conditions,
            &heating,
            self.electrical_input_power_brine_pump_in_watt,
            results.eer,
        ))
    }

    /// A hot-water step in the fixed-flow mode: the nominal flow, a 5 K target lift, the outlet capped.
    fn hot_water_at_fixed_flow(
        &mut self,
        conditions: &StepConditions,
        timers: &RunTimers,
    ) -> Result<HeatPumpOperation, Refusal> {
        let Some(design_mass_flow_in_kg_per_second) = self.fixed_flow_design_flow else {
            return Err(Refusal::named(
                "AssertionError",
                "the fixed-flow modes require a nominal flow, checked when built",
            ));
        };
        let return_in_celsius = conditions.hot_water_return_temperature_in_celsius;
        let results = self.hplib_result(
            conditions,
            return_in_celsius,
            1,
            HEATING_DHW_OPERATION_MODE,
            HOT_WATER_MINIMAL_THERMAL_POWER_IN_WATT,
        )?;
        let pumped = fixed_flow_operating_point(
            design_mass_flow_in_kg_per_second,
            return_in_celsius,
            self.heatpump.delta_t.value,
            HOT_WATER_MINIMAL_THERMAL_POWER_IN_WATT,
            timers.time_on_heating_in_seconds as f64,
        );
        let Some(set_supply_in_celsius) =
            conditions.hot_water_supply_set_temperature_in_celsius
        else {
            return Err(Refusal::named(
                "AssertionError",
                "a hot-water step reads the hot-water set temperature",
            ));
        };
        let outlet_in_celsius = hydronics::capped_hot_water_supply_temperature_c(
            pumped.1,
            return_in_celsius,
            self.maximal_dhw_supply_temperature_in_celsius,
            set_supply_in_celsius,
        )?;
        let heating = self.rod_assisted_heating(
            conditions,
            &results,
            1.0,
            pumped.0,
            return_in_celsius,
            outlet_in_celsius,
        )?;
        Ok(HeatPumpOperation::hot_water(
            conditions,
            &heating,
            self.electrical_input_power_brine_pump_in_watt,
            results.eer,
        ))
    }

    /// A passive cooling step through the brine: the nominal flow cooled by up to 5 K, no compressor.
    fn passive_cooling(
        &mut self,
        conditions: &StepConditions,
    ) -> Result<HeatPumpOperation, Refusal> {
        let Some(set_temperature_in_celsius) =
            conditions.space_heating_set_temperature_in_celsius
        else {
            return Err(Refusal::named(
                "AssertionError",
                "passive cooling reads the space-heating set temperature",
            ));
        };
        let return_in_celsius = conditions.space_heating_return_temperature_in_celsius;
        let mass_flow_in_kg_per_second = self.m_dot_ref;
        let mut lift_in_kelvin = py_min(
            return_in_celsius - set_temperature_in_celsius,
            NOMINAL_LIFT_IN_KELVIN,
        );
        if lift_in_kelvin == 0.0 {
            lift_in_kelvin = VANISHING_LIFT_IN_KELVIN;
        }
        self.heatpump.delta_t = DeltaT::float(lift_in_kelvin);
        let outlet_in_celsius = return_in_celsius - self.heatpump.delta_t.value;
        let thermal_power_in_watt = hydronics::circuit_power_w(
            mass_flow_in_kg_per_second,
            outlet_in_celsius,
            return_in_celsius,
        )?;
        self.heatpump.delta_t = DeltaT::float(outlet_in_celsius - return_in_celsius);
        Ok(HeatPumpOperation::cooling(
            conditions,
            thermal_power_in_watt,
            0.0,
            self.electrical_input_power_brine_pump_in_watt,
            0.0,
            1.0,
            outlet_in_celsius,
            mass_flow_in_kg_per_second,
        ))
    }

    /// An active cooling step: hplib's flow and outlet in cooling mode, the electricity at its EER.
    fn active_cooling(
        &mut self,
        conditions: &StepConditions,
    ) -> Result<HeatPumpOperation, Refusal> {
        self.heatpump.delta_t = DeltaT::float(NOMINAL_LIFT_IN_KELVIN);
        let return_in_celsius = conditions.space_heating_return_temperature_in_celsius;
        let results = self.hplib_result(
            conditions,
            return_in_celsius,
            2,
            COOLING_BUILDING_OPERATION_MODE,
            self.minimum_thermal_output_power_in_watt,
        )?;
        let thermal_power_in_watt = hydronics::circuit_power_w(
            results.mass_flow_in_kg_per_second,
            results.outlet_temperature_in_celsius,
            return_in_celsius,
        )?;
        let electrical_power_cooling_in_watt =
            active_cooling_electrical_power_in_watt(thermal_power_in_watt, results.eer)?;
        Ok(HeatPumpOperation::cooling(
            conditions,
            thermal_power_in_watt,
            electrical_power_cooling_in_watt,
            self.electrical_input_power_brine_pump_in_watt,
            results.cop,
            results.eer,
            results.outlet_temperature_in_celsius,
            results.mass_flow_in_kg_per_second,
        ))
    }

    /// hplib's answer at the step's source and ambient temperatures and one circuit's return.
    fn hplib_result(
        &mut self,
        conditions: &StepConditions,
        return_temperature_in_celsius: f64,
        mode: i32,
        operation_mode: &'static str,
        minimal_thermal_power_in_watt: f64,
    ) -> Result<HplibResult, Refusal> {
        let cells_per_kelvin = 1.0 / HPLIB_GRID_IN_KELVIN;
        let lower_index = py_floor(py_round(
            return_temperature_in_celsius * cells_per_kelvin,
            GRID_INDEX_ROUNDING_DECIMALS,
        ));
        let share_of_upper = return_temperature_in_celsius * cells_per_kelvin - lower_index;
        let lower = self.cached_hplib_result_at_grid_point(
            conditions,
            lower_index / cells_per_kelvin,
            mode,
            operation_mode,
            minimal_thermal_power_in_watt,
        )?;
        if share_of_upper <= GRID_POINT_SHARE_TOLERANCE {
            return Ok(lower);
        }
        let upper = self.cached_hplib_result_at_grid_point(
            conditions,
            (lower_index + 1.0) / cells_per_kelvin,
            mode,
            operation_mode,
            minimal_thermal_power_in_watt,
        )?;
        Ok(HplibResult::interpolated(&lower, &upper, share_of_upper))
    }

    /// hplib's result at one point of its 0.1 K grid, from the cache or computed and cached.
    fn cached_hplib_result_at_grid_point(
        &mut self,
        conditions: &StepConditions,
        return_temperature_in_celsius: f64,
        mode: i32,
        operation_mode: &'static str,
        minimal_thermal_power_in_watt: f64,
    ) -> Result<HplibResult, Refusal> {
        let source_on_grid_in_celsius =
            py_round(conditions.source_temperature_in_celsius, HPLIB_GRID_DECIMALS);
        let return_on_grid_in_celsius =
            py_round(return_temperature_in_celsius, HPLIB_GRID_DECIMALS);
        let ambient_on_grid_in_celsius =
            py_round(conditions.ambient_temperature_in_celsius, HPLIB_GRID_DECIMALS);
        let key = (
            source_on_grid_in_celsius.to_bits(),
            return_on_grid_in_celsius.to_bits(),
            ambient_on_grid_in_celsius.to_bits(),
            mode,
            operation_mode,
        );
        if let Some(cached) = self.calculation_cache.get(&key) {
            return Ok(*cached);
        }
        let results = self.hplib_result_computed(
            source_on_grid_in_celsius,
            return_on_grid_in_celsius,
            ambient_on_grid_in_celsius,
            mode,
            minimal_thermal_power_in_watt,
        )?;
        self.calculation_cache.insert(key, results);
        Ok(results)
    }

    /// The machine's result at one operating point, with the stated SCOP's calibration applied.
    fn hplib_result_computed(
        &self,
        source_on_grid_in_celsius: f64,
        return_temperature_in_celsius: f64,
        ambient_on_grid_in_celsius: f64,
        mode: i32,
        minimal_thermal_power_in_watt: f64,
    ) -> Result<HplibResult, Refusal> {
        let mut results = self.heatpump.simulate(
            source_on_grid_in_celsius,
            return_temperature_in_celsius,
            ambient_on_grid_in_celsius,
            mode,
            minimal_thermal_power_in_watt,
        )?;
        self.scop_calibration.apply(&mut results, mode);
        Ok(results)
    }

    /// Publish the step's circuits, powers, energies, totals and counters, and store them in the state.
    fn publish_operation(
        &mut self,
        outputs: &mut [Option<f64>],
        conditions: &StepConditions,
        operation: &HeatPumpOperation,
        control: &ModeTrack,
        published: &ModeTrack,
    ) -> Result<(), Refusal> {
        let totals = stepped_energy_totals(operation, &self.state, self.seconds_per_timestep);
        let counters = switch_counters(published.on_off, &self.state);
        if matches!(
            self.heatpump.group_id() as i64,
            2 | 3 | 5 | 6
        ) {
            self.publish_primary_side(outputs, published.on_off, conditions, operation)?;
        }
        self.publish(
            outputs,
            "ThermalOutputPowerSH",
            operation.thermal_power_space_heating_in_watt,
        );
        self.publish(
            outputs,
            "ThermalOutputPowerTotalHeatpump",
            operation.total_thermal_power_in_watt(),
        );
        self.publish(
            outputs,
            "ElectricalInputPowerSH",
            operation.electrical_power_space_heating_in_watt,
        );
        self.publish(
            outputs,
            "ElectricalInputPowerForCooling",
            operation.electrical_power_cooling_in_watt,
        );
        self.publish(
            outputs,
            "ElectricalInputPowerBrinePump",
            operation.electrical_power_brine_pump_in_watt,
        );
        self.publish(
            outputs,
            "ElectricalInputPowerHeatingRod",
            operation.electrical_power_heating_rod_in_watt,
        );
        self.publish(
            outputs,
            "ElectricalInputPowerTotalHeatpump",
            operation.total_electrical_power_in_watt(),
        );
        self.publish(outputs, "COP", operation.cop);
        self.publish(outputs, "EER", operation.eer);
        self.publish(outputs, "OnOffStateHeatpump", published.on_off);
        self.publish(
            outputs,
            "TemperatureInputSH",
            conditions.space_heating_return_temperature_in_celsius,
        );
        self.publish(
            outputs,
            "TemperatureOutputSH",
            operation.outlet_temperature_space_heating_in_celsius,
        );
        self.publish(
            outputs,
            "MassFlowOutputSH",
            operation.mass_flow_space_heating_in_kg_per_second,
        );
        self.publish(
            outputs,
            "TimeOnHeating",
            published.timers.time_on_heating_in_seconds as f64,
        );
        self.publish(
            outputs,
            "TimeOnCooling",
            published.timers.time_on_cooling_in_seconds as f64,
        );
        self.publish(outputs, "TimeOff", published.timers.time_off_in_seconds as f64);
        self.publish(
            outputs,
            "ThermalPowerInputFromEnvironment",
            operation.thermal_power_from_environment_in_watt(),
        );
        self.publish(
            outputs,
            "HeatFromAmbientInWatt",
            operation.heat_from_ambient_in_watt(),
        );
        self.publish(
            outputs,
            "HeatToAmbientInWatt",
            operation.heat_to_ambient_in_watt(),
        );
        self.publish(
            outputs,
            "ElectricityLostInWatt",
            operation.electricity_lost_in_watt(),
        );
        self.publish(
            outputs,
            "ThermalPowerDeliveredForSpaceHeating",
            py_max(operation.thermal_power_space_heating_in_watt, 0.0),
        );
        self.publish(
            outputs,
            "ThermalPowerDrawnForCooling",
            py_max(-operation.thermal_power_space_heating_in_watt, 0.0),
        );
        self.publish(
            outputs,
            "ThermalEnergyTotal",
            totals.thermal_total_in_watt_hour,
        );
        self.publish(
            outputs,
            "ThermalEnergySH",
            totals.thermal_space_heating_in_watt_hour,
        );
        self.publish(
            outputs,
            "ElectricalEnergyTotal",
            totals.electrical_total_in_watt_hour,
        );
        self.publish(
            outputs,
            "ElectricalEnergySH",
            totals.electrical_space_heating_in_watt_hour,
        );
        self.publish(
            outputs,
            "CumulativeThermalEnergyTotal",
            totals.cumulative_thermal_total_in_watt_hour,
        );
        self.publish(
            outputs,
            "CumulativeThermalEnergySH",
            totals.cumulative_thermal_space_heating_in_watt_hour,
        );
        self.publish(
            outputs,
            "CumulativeElectricalEnergyTotal",
            totals.cumulative_electrical_total_in_watt_hour,
        );
        self.publish(
            outputs,
            "CumulativeElectricalEnergySH",
            totals.cumulative_electrical_space_heating_in_watt_hour,
        );
        self.publish(outputs, "CounterOnOff", counters.on_off as f64);
        self.publish(
            outputs,
            "DeltaTHeatpumpSecondarySide",
            self.heatpump.delta_t.value,
        );
        if self.with_domestic_hot_water_preparation {
            self.publish(
                outputs,
                "ThermalOutputPowerDHW",
                operation.thermal_power_hot_water_in_watt,
            );
            self.publish(
                outputs,
                "ElectricalInputPowerDHW",
                operation.electrical_power_hot_water_in_watt,
            );
            self.publish(
                outputs,
                "TemperatureInputDHW",
                conditions.hot_water_return_temperature_in_celsius,
            );
            self.publish(
                outputs,
                "TemperatureOutputDHW",
                operation.outlet_temperature_hot_water_in_celsius,
            );
            self.publish(
                outputs,
                "MassFlowOutputDHW",
                operation.mass_flow_hot_water_in_kg_per_second,
            );
            self.publish(
                outputs,
                "ThermalEnergyDHW",
                totals.thermal_hot_water_in_watt_hour,
            );
            self.publish(
                outputs,
                "ElectricalEnergyDHW",
                totals.electrical_hot_water_in_watt_hour,
            );
            self.publish(
                outputs,
                "CumulativeThermalEnergyDHW",
                totals.cumulative_thermal_hot_water_in_watt_hour,
            );
            self.publish(
                outputs,
                "CumulativeElectricalEnergyDHW",
                totals.cumulative_electrical_hot_water_in_watt_hour,
            );
            self.publish(outputs, "CounterSwitchToDHW", counters.hot_water as f64);
            self.publish(
                outputs,
                "CounterSwitchToSH",
                counters.space_heating as f64,
            );
        }
        self.state.time_on_heating = control.timers.time_on_heating_in_seconds;
        self.state.time_on_cooling = control.timers.time_on_cooling_in_seconds;
        self.state.time_off = control.timers.time_off_in_seconds;
        self.state.on_off_previous = control.on_off;
        self.state.published_time_on_heating = published.timers.time_on_heating_in_seconds;
        self.state.published_time_off = published.timers.time_off_in_seconds;
        self.state.published_on_off_previous = published.on_off;
        self.state.cumulative_thermal_energy_tot_in_watt_hour =
            totals.cumulative_thermal_total_in_watt_hour;
        self.state.cumulative_thermal_energy_space_heating_in_watt_hour =
            totals.cumulative_thermal_space_heating_in_watt_hour;
        self.state.cumulative_thermal_energy_dhw_in_watt_hour =
            totals.cumulative_thermal_hot_water_in_watt_hour;
        self.state.cumulative_electrical_energy_tot_in_watt_hour =
            totals.cumulative_electrical_total_in_watt_hour;
        self.state.cumulative_electrical_energy_space_heating_in_watt_hour =
            totals.cumulative_electrical_space_heating_in_watt_hour;
        self.state.cumulative_electrical_energy_dhw_in_watt_hour =
            totals.cumulative_electrical_hot_water_in_watt_hour;
        self.state.counter_switch_space_heating = counters.space_heating;
        self.state.counter_switch_dhw = counters.hot_water;
        self.state.counter_onoff = counters.on_off;
        self.state.delta_t_secondary_side = self.heatpump.delta_t.value;
        Ok(())
    }

    /// Publish the brine or water source circuit of a machine with a primary circuit of its own.
    fn publish_primary_side(
        &mut self,
        outputs: &mut [Option<f64>],
        on_off: f64,
        conditions: &StepConditions,
        operation: &HeatPumpOperation,
    ) -> Result<(), Refusal> {
        let Some(specific_heat_capacity_of_primary_fluid) =
            self.specific_heat_capacity_of_primary_fluid
        else {
            return Err(Refusal::value_error(
                "specific heat capacity on primary side has to be a value not none!",
            ));
        };
        let mut temperature_difference_primary_side =
            PRIMARY_SIDE_TEMPERATURE_DIFFERENCE_IN_KELVIN;
        let mut m_dot_water_primary = operation.thermal_power_from_environment_in_watt()
            / (specific_heat_capacity_of_primary_fluid * temperature_difference_primary_side);
        if on_off == 0.0 {
            temperature_difference_primary_side = 0.0;
            m_dot_water_primary = 0.0;
        }
        let t_out_primary =
            conditions.source_temperature_in_celsius - temperature_difference_primary_side;
        self.state.delta_t_primary_side = temperature_difference_primary_side;
        self.publish(outputs, "MassflowPrimarySide", m_dot_water_primary);
        self.publish(
            outputs,
            "BrineTemperaturePrimaryIn",
            conditions.source_temperature_in_celsius,
        );
        self.publish(outputs, "BrineTemperaturePrimaryOut", t_out_primary);
        self.publish(
            outputs,
            "DeltaTHeatpumpPrimarySide",
            temperature_difference_primary_side,
        );
        Ok(())
    }
}

/// The operating signal after the heat pump's minimum running and idle times, in cycling mode.
pub fn on_off_after_minimum_times(
    on_off: f64,
    on_off_previous: f64,
    timers: &RunTimers,
    minimum_running_time_in_seconds: f64,
    minimum_idle_time_in_seconds: f64,
) -> f64 {
    if on_off_previous == 1.0
        && (timers.time_on_heating_in_seconds as f64) < minimum_running_time_in_seconds
    {
        if on_off == 0.0 {
            return 1.0;
        }
    } else if on_off_previous == 2.0
        && (timers.time_on_heating_in_seconds as f64) < minimum_running_time_in_seconds
    {
        if on_off == 0.0 {
            return 2.0;
        }
    } else if on_off_previous == -1.0
        && (timers.time_on_cooling_in_seconds as f64) < minimum_running_time_in_seconds
    {
        return -1.0;
    } else if on_off_previous == 0.0
        && (timers.time_off_in_seconds as f64) < minimum_idle_time_in_seconds
    {
        return 0.0;
    }
    on_off
}

/// The heating, cooling and off timers after a step in a mode.
pub fn advanced_run_timers(
    on_off: f64,
    timers: &RunTimers,
    seconds_per_timestep: i64,
) -> Result<RunTimers, Refusal> {
    if on_off == 1.0 || on_off == 2.0 {
        return Ok(RunTimers {
            time_on_heating_in_seconds: timers.time_on_heating_in_seconds + seconds_per_timestep,
            time_on_cooling_in_seconds: 0,
            time_off_in_seconds: 0,
        });
    }
    if on_off == -1.0 {
        return Ok(RunTimers {
            time_on_heating_in_seconds: 0,
            time_on_cooling_in_seconds: timers.time_on_cooling_in_seconds + seconds_per_timestep,
            time_off_in_seconds: 0,
        });
    }
    if on_off == 0.0 {
        return Ok(RunTimers {
            time_on_heating_in_seconds: 0,
            time_on_cooling_in_seconds: 0,
            time_off_in_seconds: timers.time_off_in_seconds + seconds_per_timestep,
        });
    }
    Err(Refusal::value_error(
        "Unknown mode for Advanced HPLib On_Off.",
    ))
}

/// The mode the heat pump ran in, for its published state, timers, counters and KPIs only.
pub fn published_mode(on_off: f64, actual_ratio: f64) -> f64 {
    if on_off == 1.0 && actual_ratio == 0.0 {
        return 0.0;
    }
    on_off
}

/// The electricity a compressor draws at its minimum thermal power, at its full-load COP, in W.
pub fn minimum_load_electrical_power_in_watt(
    full_load_electrical_power_in_watt: f64,
    full_load_thermal_power_in_watt: f64,
    minimum_thermal_power_in_watt: f64,
) -> Result<f64, Refusal> {
    if full_load_electrical_power_in_watt < 0.0 || minimum_thermal_power_in_watt < 0.0 {
        return Err(Refusal::value_error(format!(
            "The heat pump's full-load electricity and minimum thermal power must not be negative, got {} W and \
             {} W.",
            hydronics::python_float_repr(full_load_electrical_power_in_watt),
            hydronics::python_float_repr(minimum_thermal_power_in_watt)
        )));
    }
    if full_load_thermal_power_in_watt <= 0.0 {
        return Ok(full_load_electrical_power_in_watt);
    }
    let share_of_full_load = py_min(
        1.0,
        minimum_thermal_power_in_watt / full_load_thermal_power_in_watt,
    );
    Ok(share_of_full_load * full_load_electrical_power_in_watt)
}

/// The electricity an actively cooling heat pump draws for the heat its circuit removes, in W.
pub fn active_cooling_electrical_power_in_watt(
    thermal_power_in_watt: f64,
    eer: f64,
) -> Result<f64, Refusal> {
    if eer.is_nan() || eer <= 0.0 {
        return Err(Refusal::value_error(format!(
            "An actively cooling heat pump needs an energy efficiency ratio above 0 to book its electricity, got \
             {} for a thermal power of {} W.",
            hydronics::python_float_repr(eer),
            hydronics::python_float_repr(thermal_power_in_watt)
        )));
    }
    Ok(-thermal_power_in_watt / eer)
}

/// One heating circuit's step shared between the compressor and the rod: the compressor's most and the rod's rest.
#[allow(clippy::too_many_arguments)]
pub fn backup_heating_rod_heating(
    part_load_ratio: f64,
    mass_flow_in_kg_per_second: f64,
    return_temperature_in_celsius: f64,
    required_outlet_temperature_in_celsius: f64,
    compressor_thermal_capacity_in_watt: f64,
    compressor_maximal_outlet_temperature_in_celsius: f64,
    compressor_cop: f64,
    rated_electrical_power_in_watt: f64,
) -> Result<RodAssistedHeating, Refusal> {
    let heat_per_kelvin_in_watt_per_kelvin =
        mass_flow_in_kg_per_second * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
    let full_load_heat_in_watt = heat_per_kelvin_in_watt_per_kelvin
        * py_max(
            required_outlet_temperature_in_celsius - return_temperature_in_celsius,
            0.0,
        );
    let requested_heat_in_watt = part_load_ratio * full_load_heat_in_watt;
    let mass_flow_averaged_in_kg_per_second = part_load_ratio * mass_flow_in_kg_per_second;
    if requested_heat_in_watt <= 0.0 {
        return Ok(RodAssistedHeating {
            compressor_thermal_power_in_watt: 0.0,
            compressor_electrical_power_in_watt: 0.0,
            heating_rod_electrical_power_in_watt: 0.0,
            compressor_running_share: 0.0,
            mass_flow_in_kg_per_second: mass_flow_averaged_in_kg_per_second,
            outlet_temperature_in_celsius: return_temperature_in_celsius,
        });
    }
    let compressor_maximal_heat_in_watt = py_max(
        py_min(
            compressor_thermal_capacity_in_watt,
            heat_per_kelvin_in_watt_per_kelvin
                * (py_min(
                    compressor_maximal_outlet_temperature_in_celsius,
                    required_outlet_temperature_in_celsius,
                ) - return_temperature_in_celsius),
        ),
        0.0,
    );
    let compressor_heat_in_watt = py_min(requested_heat_in_watt, compressor_maximal_heat_in_watt);
    let rod_heat_in_watt = py_min(
        requested_heat_in_watt - compressor_heat_in_watt,
        rated_electrical_power_in_watt,
    );
    let outlet_in_celsius = if compressor_heat_in_watt + rod_heat_in_watt < requested_heat_in_watt {
        return_temperature_in_celsius
            + (compressor_heat_in_watt + rod_heat_in_watt)
                / (mass_flow_averaged_in_kg_per_second * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K)
    } else {
        required_outlet_temperature_in_celsius
    };
    let carried_heat_in_watt = hydronics::circuit_power_w(
        mass_flow_averaged_in_kg_per_second,
        outlet_in_celsius,
        return_temperature_in_celsius,
    )?;
    let compressor_heat_in_watt = py_max(carried_heat_in_watt - rod_heat_in_watt, 0.0);
    if compressor_heat_in_watt > 0.0 && (compressor_cop.is_nan() || compressor_cop <= 0.0) {
        return Err(Refusal::value_error(format!(
            "A running compressor needs a coefficient of performance above 0 to book its electricity, got {} for \
             {} W of heat.",
            hydronics::python_float_repr(compressor_cop),
            hydronics::python_float_repr(compressor_heat_in_watt)
        )));
    }
    Ok(RodAssistedHeating {
        compressor_thermal_power_in_watt: compressor_heat_in_watt,
        compressor_electrical_power_in_watt: if compressor_heat_in_watt != 0.0 {
            compressor_heat_in_watt / compressor_cop
        } else {
            0.0
        },
        heating_rod_electrical_power_in_watt: rod_heat_in_watt,
        compressor_running_share: if compressor_maximal_heat_in_watt > 0.0 {
            py_min(compressor_heat_in_watt / compressor_maximal_heat_in_watt, 1.0)
        } else {
            0.0
        },
        mass_flow_in_kg_per_second: mass_flow_averaged_in_kg_per_second,
        outlet_temperature_in_celsius: outlet_in_celsius,
    })
}

/// The flow and the outlet temperature of a circuit the heat pump runs at a fixed flow.
///
/// Returns the nominal flow in kg/s and the supply temperature in degC.
pub fn fixed_flow_operating_point(
    design_mass_flow_in_kg_per_second: f64,
    return_temperature_in_celsius: f64,
    lift_in_kelvin: f64,
    minimal_thermal_power_in_watt: f64,
    time_on_heating_in_seconds: f64,
) -> (f64, f64) {
    let thermal_power_at_lift_in_watt = design_mass_flow_in_kg_per_second
        * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K
        * lift_in_kelvin;
    let target_power_in_watt = if thermal_power_at_lift_in_watt <= minimal_thermal_power_in_watt {
        minimal_thermal_power_in_watt
    } else {
        thermal_power_at_lift_in_watt
    };
    let target_power_in_watt = target_power_in_watt
        * (1.0 - (-time_on_heating_in_seconds / START_UP_TIME_CONSTANT_IN_SECONDS).exp());
    let supply_temperature_in_celsius = if design_mass_flow_in_kg_per_second <= 0.0 {
        return_temperature_in_celsius
    } else {
        return_temperature_in_celsius
            + target_power_in_watt
                / (design_mass_flow_in_kg_per_second * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K)
    };
    (
        design_mass_flow_in_kg_per_second,
        supply_temperature_in_celsius,
    )
}

/// The step's thermal and electrical energies in Wh and the running totals after the step.
pub fn stepped_energy_totals(
    operation: &HeatPumpOperation,
    state: &State,
    seconds_per_timestep: i64,
) -> HeatPumpEnergyTotals {
    let seconds_per_hour = hydronics::JOULES_PER_WATT_HOUR;
    let step = seconds_per_timestep as f64;
    let thermal_total_in_watt_hour =
        operation.total_thermal_power_in_watt() * step / seconds_per_hour;
    let thermal_space_heating_in_watt_hour =
        operation.thermal_power_space_heating_in_watt * step / seconds_per_hour;
    let thermal_hot_water_in_watt_hour =
        operation.thermal_power_hot_water_in_watt * step / seconds_per_hour;
    let electrical_total_in_watt_hour =
        operation.total_electrical_power_in_watt() * step / seconds_per_hour;
    let electrical_space_heating_in_watt_hour =
        operation.electrical_power_space_heating_in_watt * step / seconds_per_hour;
    let electrical_hot_water_in_watt_hour =
        operation.electrical_power_hot_water_in_watt * step / seconds_per_hour;
    HeatPumpEnergyTotals {
        thermal_total_in_watt_hour,
        thermal_space_heating_in_watt_hour,
        thermal_hot_water_in_watt_hour,
        electrical_total_in_watt_hour,
        electrical_space_heating_in_watt_hour,
        electrical_hot_water_in_watt_hour,
        cumulative_thermal_total_in_watt_hour: state.cumulative_thermal_energy_tot_in_watt_hour
            + thermal_total_in_watt_hour.abs(),
        cumulative_thermal_space_heating_in_watt_hour: state
            .cumulative_thermal_energy_space_heating_in_watt_hour
            + thermal_space_heating_in_watt_hour.abs(),
        cumulative_thermal_hot_water_in_watt_hour: state
            .cumulative_thermal_energy_dhw_in_watt_hour
            + thermal_hot_water_in_watt_hour.abs(),
        cumulative_electrical_total_in_watt_hour: state
            .cumulative_electrical_energy_tot_in_watt_hour
            + electrical_total_in_watt_hour.abs(),
        cumulative_electrical_space_heating_in_watt_hour: state
            .cumulative_electrical_energy_space_heating_in_watt_hour
            + electrical_space_heating_in_watt_hour.abs(),
        cumulative_electrical_hot_water_in_watt_hour: state
            .cumulative_electrical_energy_dhw_in_watt_hour
            + electrical_hot_water_in_watt_hour.abs(),
    }
}

/// The space-heating, hot-water and on/off switch counters after a step, on the published track.
pub fn switch_counters(on_off: f64, state: &State) -> HeatPumpSwitchCounters {
    let previous = state.published_on_off_previous;
    HeatPumpSwitchCounters {
        space_heating: state.counter_switch_space_heating
            + i64::from(previous != on_off && on_off == 1.0),
        hot_water: state.counter_switch_dhw + i64::from(previous != on_off && on_off == 2.0),
        on_off: state.counter_onoff + i64::from(previous == 0.0 && on_off != 0.0),
    }
}

/// A part-load ratio after checking that it lies from 0 to 1.
fn validated_ratio(value: f64, name: &str) -> Result<f64, Refusal> {
    if value.is_nan() || value < 0.0 || value > 1.0 {
        return Err(Refusal::value_error(format!(
            "{name}: a part-load ratio is a fraction from 0 to 1, not {}.",
            hydronics::python_float_repr(value)
        )));
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn example_twin() -> HeatPumpTwin {
        let handover =
            crate::handover::Handover::parse(include_str!("../tests/handover_example.json"))
                .expect("the example hand-over parses");
        HeatPumpTwin::from_handover(&handover).expect("the example twin builds")
    }

    fn example_conditions() -> StepConditions {
        StepConditions {
            source_temperature_in_celsius: 0.0,
            ambient_temperature_in_celsius: 0.0,
            space_heating_return_temperature_in_celsius: 45.0,
            hot_water_return_temperature_in_celsius: 50.0,
            space_heating_set_temperature_in_celsius: None,
            hot_water_supply_set_temperature_in_celsius: Some(60.0),
        }
    }

    #[test]
    fn the_hplib_cache_ignores_the_minimal_thermal_power() {
        let mut twin = example_twin();
        let conditions = example_conditions();
        let first = twin
            .hplib_result(
                &conditions,
                45.0,
                1,
                HEATING_BUILDING_OPERATION_MODE,
                0.0,
            )
            .expect("hplib answers");
        let second = twin
            .hplib_result(
                &conditions,
                45.0,
                1,
                HEATING_BUILDING_OPERATION_MODE,
                15000.0,
            )
            .expect("hplib answers");
        assert_eq!(first, second, "the cached answer is the one computed first");
        assert_eq!(twin.calculation_cache.len(), 1);
        // A fresh twin asks hplib with the minimal thermal power and books the raised capacity.
        let mut other = example_twin();
        let with_minimum = other
            .hplib_result(
                &conditions,
                45.0,
                1,
                HEATING_BUILDING_OPERATION_MODE,
                15000.0,
            )
            .expect("hplib answers");
        // The compressor is raised towards the minimum power, as far as its maximum allows.
        assert!(with_minimum.thermal_power_in_watt > first.thermal_power_in_watt);
        assert!(with_minimum.thermal_power_in_watt <= 15000.0);
        assert_ne!(first.thermal_power_in_watt, with_minimum.thermal_power_in_watt);
    }

    #[test]
    fn the_return_temperature_is_interpolated_between_grid_points() {
        let mut twin = example_twin();
        let conditions = example_conditions();
        let lower = twin
            .hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 0.0)
            .expect("hplib answers");
        let upper = twin
            .hplib_result(&conditions, 45.1, 1, HEATING_BUILDING_OPERATION_MODE, 0.0)
            .expect("hplib answers");
        let between = twin
            .hplib_result(&conditions, 45.04, 1, HEATING_BUILDING_OPERATION_MODE, 0.0)
            .expect("hplib answers");
        let share = 0.4;
        assert_eq!(
            between.thermal_power_in_watt,
            lower.thermal_power_in_watt
                + share * (upper.thermal_power_in_watt - lower.thermal_power_in_watt)
        );
        assert_eq!(
            between.outlet_temperature_in_celsius,
            lower.outlet_temperature_in_celsius
                + share * (upper.outlet_temperature_in_celsius - lower.outlet_temperature_in_celsius)
        );
        // Both grid points are cached, and the same return again takes the cache.
        assert_eq!(twin.calculation_cache.len(), 2);
    }

    #[test]
    fn save_and_restore_copy_the_state_and_leave_the_lift_alone() {
        let mut twin = example_twin();
        let before = twin.state().clone();
        twin.state.time_on_heating = 900;
        twin.state.counter_onoff = 3;
        twin.heatpump.delta_t = DeltaT::float(4.5);
        twin.save_state();
        twin.state.time_on_heating = 1800;
        twin.restore_state();
        assert_eq!(twin.state(), &before_with(&before, 900, 3));
        assert_eq!(twin.heatpump.delta_t.value, 4.5);
    }

    fn before_with(before: &State, time_on_heating: i64, counter_onoff: i64) -> State {
        let mut state = before.clone();
        state.time_on_heating = time_on_heating;
        state.counter_onoff = counter_onoff;
        state
    }

    #[test]
    fn the_state_paths_hold_pythons_types() {
        let mut twin = example_twin();
        let entries = twin.get_state();
        let entry = |path: &str| {
            entries
                .iter()
                .find(|(name, _)| name == path)
                .map(|(_, value)| *value)
                .unwrap_or(Num::Float(f64::NAN))
        };
        assert_eq!(entry("state.time_on_heating"), Num::Int(0));
        assert_eq!(entry("state.on_off_previous"), Num::Float(0.0));
        assert_eq!(
            entry("heatpump.hplib_heat_pump.delta_t"),
            Num::Int(5),
            "the lift starts as Python's int 5"
        );
        twin.set_state_entry("state.time_on_heating", Num::Int(600));
        twin.set_state_entry("heatpump.hplib_heat_pump.delta_t", Num::Float(4.0));
        twin.set_state_entry("state.unknown_field", Num::Int(1));
        assert_eq!(twin.state().time_on_heating, 600);
        assert_eq!(twin.heatpump.delta_t, DeltaT::float(4.0));
    }

    #[test]
    fn mode_timers_grow_and_restart() {
        let timers = RunTimers {
            time_on_heating_in_seconds: 600,
            time_on_cooling_in_seconds: 0,
            time_off_in_seconds: 0,
        };
        assert_eq!(
            advanced_run_timers(1.0, &timers, 60).unwrap(),
            RunTimers {
                time_on_heating_in_seconds: 660,
                time_on_cooling_in_seconds: 0,
                time_off_in_seconds: 0,
            }
        );
        assert!(advanced_run_timers(0.5, &timers, 60).is_err());
    }

    #[test]
    fn a_minimum_running_time_keeps_the_mode() {
        let timers = RunTimers {
            time_on_heating_in_seconds: 300,
            time_on_cooling_in_seconds: 0,
            time_off_in_seconds: 0,
        };
        assert_eq!(on_off_after_minimum_times(0.0, 1.0, &timers, 600.0, 600.0), 1.0);
        assert_eq!(on_off_after_minimum_times(2.0, 1.0, &timers, 600.0, 600.0), 2.0);
    }

    #[test]
    fn a_ratio_of_zero_publishes_as_off() {
        assert_eq!(published_mode(1.0, 0.0), 0.0);
        assert_eq!(published_mode(1.0, 0.3), 1.0);
        assert_eq!(published_mode(2.0, 0.0), 2.0);
    }

    #[test]
    fn the_interpolation_follows_numpy() {
        // np.interp through the two SCOP anchors.
        let x0 = SCOP_ANCHOR_W35_IN_CELSIUS;
        let x1 = SCOP_ANCHOR_W55_IN_CELSIUS;
        assert_eq!(interp2(x0, x0, x1, 2.0, 3.0), 2.0);
        assert_eq!(interp2(x1, x0, x1, 2.0, 3.0), 3.0);
        assert_eq!(interp2(x0 - 1.0, x0, x1, 2.0, 3.0), 2.0);
        assert_eq!(interp2(x1 + 1.0, x0, x1, 2.0, 3.0), 3.0);
        let middle = interp2((x0 + x1) / 2.0, x0, x1, 2.0, 3.0);
        assert!((middle - 2.5).abs() < 1e-15);
        assert!(interp2(f64::NAN, x0, x1, 2.0, 3.0).is_nan());
    }

    #[test]
    fn the_start_up_ramp_grows_towards_the_target() {
        let (flow, supply) = fixed_flow_operating_point(0.333, 40.0, 5.0, 1500.0, 600.0);
        assert_eq!(flow, 0.333);
        let target = 0.333 * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K * 5.0;
        let share = 1.0 - (-600.0_f64 / 360.0).exp();
        assert!((supply - (40.0 + target * share / (0.333 * 4180.0))).abs() < 1e-12);
    }
}
