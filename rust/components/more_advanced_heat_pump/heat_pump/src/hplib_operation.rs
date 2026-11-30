//! The values one step of the heat pump passes between its functions, mirroring `hplib_operation.py`: hplib's
//! answer at an operating point, the step's temperatures, the run timers and mode tracks, the step's operation, its
//! energy totals and switch counters, and the space-heating power range.

use hisim_component::numbers::py_max;

use crate::backup_rod::RodAssistedHeating;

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

/// The operating point of a cooling step: `HeatPumpOperation.cooling`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CoolingPoint {
    /// The heat the circuit moves, negative while cooling, in W.
    pub thermal_power_in_watt: f64,
    /// The compressor's electricity for cooling, in W.
    pub electrical_power_cooling_in_watt: f64,
    /// The brine pump's electricity, in W.
    pub electrical_power_brine_pump_in_watt: f64,
    /// The COP hplib reports at the point.
    pub cop: f64,
    /// The EER at the point.
    pub eer: f64,
    /// The circuit's outlet temperature, in degC.
    pub outlet_temperature_in_celsius: f64,
    /// The circuit's flow, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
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
            electrical_power_brine_pump_in_watt: heating.compressor_running_share * electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt: heating.heating_rod_electrical_power_in_watt,
            cop: heating.cop(),
            eer,
            outlet_temperature_space_heating_in_celsius: heating.outlet_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius: conditions.hot_water_return_temperature_in_celsius,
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
            electrical_power_brine_pump_in_watt: heating.compressor_running_share * electrical_power_brine_pump_in_watt,
            electrical_power_heating_rod_in_watt: heating.heating_rod_electrical_power_in_watt,
            cop: heating.cop(),
            eer,
            outlet_temperature_space_heating_in_celsius: conditions.space_heating_return_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius: heating.outlet_temperature_in_celsius,
            mass_flow_space_heating_in_kg_per_second: 0.0,
            mass_flow_hot_water_in_kg_per_second: heating.mass_flow_in_kg_per_second,
        }
    }

    /// A step that cools the building through the space-heating circuit; the hot water idles.
    pub fn cooling(conditions: &StepConditions, point: &CoolingPoint) -> Self {
        let CoolingPoint {
            thermal_power_in_watt,
            electrical_power_cooling_in_watt,
            electrical_power_brine_pump_in_watt,
            cop,
            eer,
            outlet_temperature_in_celsius,
            mass_flow_in_kg_per_second,
        } = *point;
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
            outlet_temperature_hot_water_in_celsius: conditions.hot_water_return_temperature_in_celsius,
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
            outlet_temperature_space_heating_in_celsius: conditions.space_heating_return_temperature_in_celsius,
            outlet_temperature_hot_water_in_celsius: conditions.hot_water_return_temperature_in_celsius,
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

/// The machine's answer at one operating point, the numbers the heat pump computes with.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HplibResult {
    /// The water temperature leaving the heat pump's secondary side, in degC (hplib's `T_out`).
    pub outlet_temperature_in_celsius: f64,
    /// The secondary side's mass flow, in kg/s (hplib's `m_dot`).
    pub mass_flow_in_kg_per_second: f64,
    /// The machine's thermal power, in W (hplib's `P_th`).
    pub thermal_power_in_watt: f64,
    /// The machine's electrical power, in W (hplib's `P_el`).
    pub electrical_power_in_watt: f64,
    /// The coefficient of performance, dimensionless (`COP`).
    pub cop: f64,
    /// The energy efficiency ratio of cooling, dimensionless (`EER`).
    pub eer: f64,
}

impl HplibResult {
    /// The linear interpolation between hplib's results at two neighbouring return temperatures.
    pub fn interpolated(lower: &HplibResult, upper: &HplibResult, share_of_upper: f64) -> HplibResult {
        fn between(lower_value: f64, upper_value: f64, share_of_upper: f64) -> f64 {
            lower_value + share_of_upper * (upper_value - lower_value)
        }
        HplibResult {
            outlet_temperature_in_celsius: between(
                lower.outlet_temperature_in_celsius,
                upper.outlet_temperature_in_celsius,
                share_of_upper,
            ),
            mass_flow_in_kg_per_second: between(
                lower.mass_flow_in_kg_per_second,
                upper.mass_flow_in_kg_per_second,
                share_of_upper,
            ),
            thermal_power_in_watt: between(lower.thermal_power_in_watt, upper.thermal_power_in_watt, share_of_upper),
            electrical_power_in_watt: between(
                lower.electrical_power_in_watt,
                upper.electrical_power_in_watt,
                share_of_upper,
            ),
            cop: between(lower.cop, upper.cop, share_of_upper),
            eer: between(lower.eer, upper.eer, share_of_upper),
        }
    }
}
